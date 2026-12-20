"""综合探测 · 预置流程定义（**唯一出处**）。

对应设计方案 §5.6 的"综合扫描工作流"：把"对一批目标做一轮综合探测"
固化成一条预置工作流 —— 使用者在「信息探测 → 综合探测」页签填一个目标，
后台按这张图跑：端口 → （有开放端口才继续）→ 指纹，逐节点留痕、结果进执行记录。

## 为什么定义在 Python 规格里、而不是一次迁移灌进库

1. **随代码走**：预置流程是"产品内置的能力"，改流程 = 改代码 + 走验收；
   迁移灌库的话，改一次流程就要写一次"改已有数据"的迁移（本项目红线：
   不改已执行的迁移文件）—— 那条路会把"改预置流程"变成高危操作。
2. **按需落地**：库里没有它也能正常用（页签只显示"还没创建"）；
   第一次点「一键综合探测」才 get-or-create（`services.workflow.ensure_preset`）。
   删掉它也不坏：下次进来会重建 —— "预置"的意思是"系统保证有"，不是"不许删"。

## 为什么没有漏洞扫描节点（**沿用既有约定，不是漏加**）

`specs/recon.py` 的能力清单注释里写明：工作流的工具节点只列**探测能力**
那 8 个内置工具；漏洞扫描（`内置 vulnscan`）由**漏洞中心**发起
（它要读 POC 库、按规则发载荷），不适合被工作流随手当普通工具调。
这条约定在先，本定义遵守 —— 将来要放开，先改那份约定，再回来加节点。
"""

from __future__ import annotations

import json
from typing import Any

#: 预置流程的名字（get-or-create 的**查找键** —— 用户改了名就会出现第二条，
#: 下次进来会重建一条新的；这是"预置 = 系统保证有"语义的直接后果，见文件头）。
PRESET_NAME = "综合探测"

#: 节点编号（**稳定命名**，不叫 n1/n2）：表达式里要引用 `{{wf_scan.output.count}}`，
#: 有语义的 id 让这张图在执行记录与画布上都读得懂。
NODE_START = "wf_start"
NODE_SCAN = "wf_scan"
NODE_GATE = "wf_gate"
NODE_FINGERPRINT = "wf_fp"
NODE_END = "wf_end"


def _node(node_id: str, node_type: str, title: str, config: dict[str, Any] | None = None) -> dict[str, Any]:
    node: dict[str, Any] = {"id": node_id, "type": node_type, "title": title}
    if config:
        node["config"] = config
    return node


def build_preset_definition() -> str:
    """预置流程的定义 JSON（形状与画布保存的**完全一致** —— 核心只有一种图）。

    流程：开始 → 端口扫描 → 「有开放端口」门 → 指纹 → 结束。

    · **条件节点是"门"**（画布是顺序流，`canvas.py` 的既有语义）：
      端口没扫到东西就停在这儿，后面的指纹对空目标跑没有意义 ——
      执行记录里它显示「已跳过」，原因写着"条件不成立"。
    · 工具代号经 `recon.tool_code` 取（**不手写**）：手写会在能力清单
      改代号的那天静默失效，而 `tool_code` 认不得就给空串 ——
      空串会在保存时被核心的"工具必须登记"校验当场拦下，藏不住。
    """
    from . import recon as recon_spec

    port_code = recon_spec.tool_code("端口")
    fp_code = recon_spec.tool_code("指纹")
    if not port_code or not fp_code:
        # 能力清单被改坏（"端口"/"指纹"改了名）→ 宁可炸在构造处，
        # 也不落库一张"工具为空"的图让使用者对着保存报错发懵。
        raise RuntimeError("预置流程用到的能力（端口 / 指纹）在能力清单里找不到了")

    definition = {
        "nodes": [
            _node(NODE_START, "start", "开始"),
            _node(NODE_SCAN, "tool", "端口扫描", {"tool": port_code}),
            # 门：扫到开放端口才继续（count = 开放端口数，Output Schema 批起对端口类为真值）
            _node(NODE_GATE, "condition", "有开放端口",
                  {"expression": f"{{{{{NODE_SCAN}.output.count}}}} > 0"}),
            _node(NODE_FINGERPRINT, "tool", "指纹识别", {"tool": fp_code}),
            _node(NODE_END, "end", "结束"),
        ],
        "edges": [
            [NODE_START, NODE_SCAN],
            [NODE_SCAN, NODE_GATE],
            [NODE_GATE, NODE_FINGERPRINT],
            [NODE_FINGERPRINT, NODE_END],
        ],
    }
    return json.dumps(definition, ensure_ascii=False)


__all__ = ["PRESET_NAME", "build_preset_definition",
           "NODE_START", "NODE_SCAN", "NODE_GATE", "NODE_FINGERPRINT", "NODE_END"]
