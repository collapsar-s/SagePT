"""工作流模板注册表（工作流清尾 P0-4，2026-09-27）——「从模板新建」的唯一出处。

## 与「综合探测」预置流程的关系

「综合探测」（`specs/composite.py`）是**产品功能**：信息探测页签的
「一键综合探测」按它跑，get-or-create 由 `services.workflow.ensure_preset`
负责 —— 它**不进**本注册表（那是一对一绑定，动了会破坏那条链路）。

本注册表是**模板库**：「我的工作流 → 从模板新建」从这里取条目，
使用者挑一条 → 以它为底稿建一条**草稿**，改完自己保存。
模板是底稿不是实体：**浏览列表页不会偷偷往库里建数据**
（`find_preset` 的文档注释同一条纪律）—— 建不建、何时建，由使用者点出来。

## 模板的纪律（与 composite.py 同一条，单测盯着）

* 工具代号一律经 `recon.tool_code()` 翻译（不手写）—— 手写会在能力清单
  改代号那天静默失效；
* 条件门引用的必须是**图里真实存在的上游节点**（保存时核心会查，
  模板自己先过）；引用字段用所有工具信封都有的 `count`（number，见
  `core/internal/tools/schema.go` 的 baseToolOutput）；
* 漏洞扫描（内置 vulnscan）**不进模板** —— 约定见 specs/recon.py 的注释。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

#: 全部工具产出信封的公共计数字段（条件门的引用对象 —— 各工具语义不同，
#: 端口是"开放端口数"、子域名是"发现的子域名数"）。
_COUNT_FIELD = "output.count"


def _node(node_id: str, node_type: str, title: str,
          config: dict[str, Any] | None = None) -> dict[str, Any]:
    node: dict[str, Any] = {"id": node_id, "type": node_type, "title": title}
    if config:
        node["config"] = config
    return node


@dataclass(frozen=True)
class WorkflowTemplate:
    """一条模板。`key` 是程序内部标识（选模板的查找键），`name` 是人看的名字。"""

    key: str
    name: str
    description: str
    #: (节点清单, 边清单) 的构造器 —— frozen dataclass 里存函数，构建时才翻译工具代号
    build: Any

    def definition(self) -> str:
        """模板定义 JSON（形状与画布保存的**完全一致** —— 核心只有一种图）。"""
        return self.build()


def _build_subdomain_survey() -> str:
    """子域名摸底：开始 → 子域名 → 「有子域名」门 → DNS 解析 → 结束。

    先字典枚举子域名；一个都没有就停在门上（执行记录显示「已跳过」），
    不让 DNS 对着空结果跑。
    """
    from . import recon as recon_spec

    sub_code = recon_spec.tool_code("子域名")
    dns_code = recon_spec.tool_code("DNS")
    if not sub_code or not dns_code:
        raise RuntimeError("模板「子域名摸底」用到的能力（子域名 / DNS）在能力清单里找不到了")

    scan, gate, dns = "tpl_sub_scan", "tpl_sub_gate", "tpl_sub_dns"
    definition = {
        "nodes": [
            _node("tpl_sub_start", "start", "开始"),
            _node(scan, "tool", "子域名收集", {"tool": sub_code}),
            _node(gate, "condition", "有子域名",
                  {"expression": f"{{{{{scan}.{_COUNT_FIELD}}}}} > 0"}),
            _node(dns, "tool", "DNS 解析", {"tool": dns_code}),
            _node("tpl_sub_end", "end", "结束"),
        ],
        "edges": [
            ["tpl_sub_start", scan],
            [scan, gate],
            [gate, dns],
            [dns, "tpl_sub_end"],
        ],
    }
    return json.dumps(definition, ensure_ascii=False)


def _build_web_survey() -> str:
    """Web 服务摸底：开始 → 端口 → 「有开放端口」门 → HTTP → 「有 Web 端点」门 → 指纹 → 内容发现 → 结束。

    两道门串两级：端口没开就停在第一道；开了但没 Web 端点就停在第二道 ——
    指纹与目录发现对"没有 HTTP 服务的目标"跑没有意义。
    """
    from . import recon as recon_spec

    port_code = recon_spec.tool_code("端口")
    http_code = recon_spec.tool_code("HTTP")
    fp_code = recon_spec.tool_code("指纹")
    dir_code = recon_spec.tool_code("内容发现")
    if not (port_code and http_code and fp_code and dir_code):
        raise RuntimeError("模板「Web 服务摸底」用到的能力（端口 / HTTP / 指纹 / 内容发现）在能力清单里找不到了")

    scan, gate1 = "tpl_web_scan", "tpl_web_gate1"
    probe, gate2 = "tpl_web_http", "tpl_web_gate2"
    fp, dirs = "tpl_web_fp", "tpl_web_dir"
    definition = {
        "nodes": [
            _node("tpl_web_start", "start", "开始"),
            _node(scan, "tool", "端口扫描", {"tool": port_code}),
            _node(gate1, "condition", "有开放端口",
                  {"expression": f"{{{{{scan}.{_COUNT_FIELD}}}}} > 0"}),
            _node(probe, "tool", "HTTP 探测", {"tool": http_code}),
            _node(gate2, "condition", "有 Web 端点",
                  {"expression": f"{{{{{probe}.{_COUNT_FIELD}}}}} > 0"}),
            _node(fp, "tool", "指纹识别", {"tool": fp_code}),
            _node(dirs, "tool", "目录发现", {"tool": dir_code}),
            _node("tpl_web_end", "end", "结束"),
        ],
        "edges": [
            ["tpl_web_start", scan],
            [scan, gate1],
            [gate1, probe],
            [probe, gate2],
            [gate2, fp],
            [fp, dirs],
            [dirs, "tpl_web_end"],
        ],
    }
    return json.dumps(definition, ensure_ascii=False)


def _build_alive_survey() -> str:
    """存活确认探测：开始 → IP 存活 → 「有存活主机」门 → 端口扫描 → 结束。

    先 ICMP 存活探测；对确认活着的目标再扫常用端口 —— 省掉对死目标的空扫。
    """
    from . import recon as recon_spec

    ip_code = recon_spec.tool_code("IP")
    port_code = recon_spec.tool_code("端口")
    if not ip_code or not port_code:
        raise RuntimeError("模板「存活确认探测」用到的能力（IP / 端口）在能力清单里找不到了")

    ping, gate, scan = "tpl_alive_ping", "tpl_alive_gate", "tpl_alive_scan"
    definition = {
        "nodes": [
            _node("tpl_alive_start", "start", "开始"),
            _node(ping, "tool", "存活探测", {"tool": ip_code}),
            _node(gate, "condition", "有存活主机",
                  {"expression": f"{{{{{ping}.{_COUNT_FIELD}}}}} > 0"}),
            _node(scan, "tool", "端口扫描", {"tool": port_code}),
            _node("tpl_alive_end", "end", "结束"),
        ],
        "edges": [
            ["tpl_alive_start", ping],
            [ping, gate],
            [gate, scan],
            [scan, "tpl_alive_end"],
        ],
    }
    return json.dumps(definition, ensure_ascii=False)


#: 模板清单（**顺序即界面选择列表的顺序**）。加模板 = 加一个构造器 + 进这个元组，
#: 单测会逐条过"工具代号 / 条件引用 / 无漏洞扫描"三关。
TEMPLATES: tuple[WorkflowTemplate, ...] = (
    WorkflowTemplate(
        key="web-survey", name="Web 服务摸底",
        description="端口 → HTTP 探测 → 指纹 → 目录发现，两道门挡住没有 Web 服务的目标；拿到一块 Web 资产时先用它。",
        build=_build_web_survey,
    ),
    WorkflowTemplate(
        key="subdomain-survey", name="子域名摸底",
        description="子域名枚举 → 有结果才做 DNS 解析；从主域往外铺资产面的第一步。",
        build=_build_subdomain_survey,
    ),
    WorkflowTemplate(
        key="alive-survey", name="存活确认探测",
        description="ICMP 存活探测 → 有活主机才扫端口；对一段网段先收窄再扫，省掉对死目标的空扫。",
        build=_build_alive_survey,
    ),
)


def template_rows() -> list[dict[str, Any]]:
    """模板选择列表的行（界面只用这一形状，不认识 WorkflowTemplate 类型）。"""
    return [
        {"key": t.key, "name": t.name, "description": t.description}
        for t in TEMPLATES
    ]


def template(key: str) -> WorkflowTemplate | None:
    """按 key 取模板；认不得返回 None（调用方如实说"没有这个模板"，不猜）。"""
    return next((t for t in TEMPLATES if t.key == key), None)


__all__ = ["TEMPLATES", "WorkflowTemplate", "template", "template_rows"]
