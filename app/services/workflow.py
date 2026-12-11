"""工作流抽屉 —— 工作流列表、定义、画布节点、执行记录。

对应设计方案 §3.8 的「工作台 · 工作流」一行：
页面代码 `app/ui/pages/workflow/`，主要 Core 模块 `workflow/` `task/`。

## 与任务中心的关系

工作流跑起来会产生**任务**，任务最终汇入任务中心 ——
所以 `runs()`（执行记录）与 `services.task` 描述的是同一批执行的两个视角：
这里是"某个工作流跑过几次"，那里是"整个平台跑了哪些任务"。

## 节点类型为什么不在这里

节点类型（10 类）与分类属于**产品规格**，不是后端记录，白名单里走的是
`SpecProvider`。当前工作流编辑器直接从规格常量读取（见设计方案 §3.9.2 登记的 P0-4），
本抽屉因此**不提供** `node_types()` / `node_categories()` —— 不建用不上的方法。
"""

from __future__ import annotations

import json
from typing import Any

from .base import Service
from ..infrastructure.providers.specs import composite as composite_spec


def copy_name(origin: str, existing: set[str]) -> str:
    """给副本起一个**不与现有工作流重名**的名字。

    规则：`原名 · 副本`；再撞就 `原名 · 副本 2`、`原名 · 副本 3`…
    为什么不用"复制时弹框起名"：复制要的是"快"——点一下就有一个可以放心
    乱改的副本，改名是复制**之后**的事（改名入口第三批已接上）。
    而核心**没有**重名校验（CreateWorkflow 不拒），两个同名在列表里
    谁是谁就说不清了 —— 所以在源头把名字做唯一。
    """
    if f"{origin} · 副本" not in existing:
        return f"{origin} · 副本"
    n = 2
    while f"{origin} · 副本 {n}" in existing:
        n += 1
    return f"{origin} · 副本 {n}"


#: 画布上的节点顺序 → 图的边。
#:
#: ⚠️ **2026-10-09（真分支批②）起画布有连线编辑了**：调用方把显式连线
#:    （含「是/否」标注）一起交进来，这里原样序列化 —— 不再强行连链。
#:    `edges=None`（缺省）时**保持旧语义**：按顺序连成一条链 ——
#:    综合探测等"只有节点顺序、没有连线概念"的调用方什么都不用改。
def build_definition(nodes: list[dict[str, Any]],
                     edges: list | None = None) -> str:
    """把画布上的节点拼成一份工作流定义（JSON 文本）。

    这件事为什么在**服务层**：界面只该交出"我在屏幕上有什么"（节点字典），
    而"屏幕形状 → 落库形状"的翻译属于编排。放界面里会让界面懂落库结构，
    放命令层又会让命令层懂界面形状（命令层只负责把参数发出去）。

    ## 两条不能省的细节

    1. **工具要翻回代号**：下拉里显示的是能力名（"端口"），落库要的是工具代号
       （"内置 portscan"）。翻译表与它的出处同文件（`specs/recon.py`），
       认不得的显示名**保留节点原有的代号**，不覆盖成空 ——
       否则"打开一张图、什么都不改、点保存"会把这个节点的工具抹掉。
    2. **`config` 里的其他键原样带走**：本批不认识的配置项（将来的节点参数）
       不能因为"界面没有这个字段"就被丢掉。

    ## 连线（edges）的口径

    · `None` → 按节点顺序连链（旧语义，兼容既有调用方）；
    · 传了 → **原样落库**（`[from, to]` 或 `[from, to, 标注]`），标注的合法性
      （是/否、两条一是一否）由**核心校验**把关 —— 这里只搬运，不写第二份判据。
    """
    from ..infrastructure.providers.specs import recon as recon_spec
    from ..infrastructure.providers.specs import workflows as wf_spec

    out_nodes: list[dict[str, Any]] = []
    for node in nodes:
        node_id = str(node.get("id", "") or "")
        if not node_id:
            continue
        node_type = str(node.get("type", "") or "")
        title = str(node.get("title", "") or "")
        config = dict(node.get("config") or {})
        for prop in node.get("props", []):
            label = prop.get("label")
            value = prop.get("value")
            if label == "节点名称":
                title = str(value or title)
            elif label == "工具":
                code = recon_spec.tool_code(str(value or ""))
                if code:
                    config["tool"] = code
            elif label == "条件表达式":
                config["expression"] = str(value or "")
            elif label == "取值表达式":
                # 条件节点与数据转换节点用**同一个 config 键**（expression），
                # 但语义不同：前者是"判断"，后者是"取值/模板"。区别由节点类型定，
                # 不由键名定（见 core 的 nodes.go）。
                config["expression"] = str(value or "")
            elif label == "存成变量名":
                config["key"] = str(value or "")
            elif label == "技能":
                # 技能节点（2026-10-11 技能批）：下拉里显示的是技能名，
                # 落库要的是**技能 id**（稳定标识，技能改名不断引用）。
                # id 对照随 prop 的 `data` 键带来（node_props 造表时写入）；
                # 对照里没有的名字**保留原配置** —— 与「工具」「汇聚策略」
                # 同一条口径：打开什么都不改就保存，不许把已有配置抹掉。
                data = prop.get("data") or {}
                code = str(data.get(str(value or "")) or "")
                if code:
                    config["skill"] = code
            elif label == "目标":
                # 空 = 用「运行」时填的目标。**空值要真的写空**，
                # 否则"清掉节点里的目标"这个动作在保存后不生效（旧值还在）。
                config["target"] = str(value or "")
            elif label == "端口":
                # 存文本（"80,443"）：核心的 toIntList 两种都收，
                # 存文本让"界面上看到什么、库里就是什么"。
                config["ports"] = str(value or "")
            elif label == "遍历清单":
                config["over"] = str(value or "")
            elif label == "最大次数":
                # 存文本即可：核心按"正整数"校验（toFloat 认数字与数字文本）。
                # 能折成 int 就折（落库干净），折不动原样存（让核心报人话）。
                text = str(value or "").strip()
                try:
                    config["max_iterations"] = int(text)
                except ValueError:
                    config["max_iterations"] = text
            elif label == "截断策略":
                code = wf_spec.loop_policy_code(str(value or ""))
                if code:
                    config["truncate_policy"] = code
            elif label == "工具（循环体）":
                code = recon_spec.tool_code(str(value or ""))
                if code:
                    config["tool"] = code
            elif label == "请求地址":
                config["url"] = str(value or "")
            elif label == "请求方法":
                # 空值 = 用引擎缺省（GET）。存显示值本身（就是大写代号，无需翻译）。
                config["method"] = str(value or "")
            elif label == "请求头":
                config["headers"] = str(value or "")
            elif label == "请求体":
                config["body"] = str(value or "")
            elif label == "汇聚策略":
                # 汇聚策略（P1-⑤）：显示名翻回代号再落库（翻译表唯一出处
                # 在 specs/workflows.py）。认不得的显示名**保留原配置**——
                # 与"工具"同一条口径：打开就保存不许把已有配置抹掉。
                code = wf_spec.join_strategy_code(str(value or ""))
                if code:
                    config["join_strategy"] = code
        entry: dict[str, Any] = {"id": node_id, "type": node_type,
                                 "title": title, "config": config}
        # 画布摆放坐标（自由画布批③）：**随节点一起回写** —— 它是定义 JSON 的
        # 正式字段（核心 Node.Position），随保存 / 导出 / 导入全程带着走。
        # 旧图没有坐标（None）就不写：空着 = 界面下次打开时自动排布。
        pos = node.get("position")
        if isinstance(pos, dict) and pos.get("x") is not None:
            entry["position"] = {"x": int(pos.get("x", 0) or 0),
                                 "y": int(pos.get("y", 0) or 0)}
        # 节点宽度（2026-10-12）：使用者拖右缘改的宽。与 position 同一条纪律 ——
        # 定义 JSON 的正式字段（proto WorkflowNode.width），随保存 / 导出全程带。
        # 0 / 缺席 = 没拖过（界面按内容自适应宽），不写这个键。
        width = int(node.get("width") or 0)
        if width > 0:
            entry["width"] = width
        out_nodes.append(entry)

    if edges is None:
        edges = [[out_nodes[i]["id"], out_nodes[i + 1]["id"]]
                 for i in range(len(out_nodes) - 1)]
    else:
        # 显式连线原样搬运成列表（容忍元组 / dict 两种来源 —— 画布内存态是
        # dict，定义文件读回是 list）。读不懂的边不静默丢：原样带出去，
        # 让核心校验去拒绝，而不是保存时悄悄消失。
        norm_edges: list[list[str]] = []
        for edge in edges:
            if isinstance(edge, dict):
                entry = [str(edge.get("from", "") or ""),
                         str(edge.get("to", "") or "")]
                label = str(edge.get("label", "") or "")
                if label:
                    entry.append(label)
                norm_edges.append(entry)
            elif isinstance(edge, (list, tuple)):
                norm_edges.append([str(v) for v in edge])
            else:
                norm_edges.append([str(edge)])
        edges = norm_edges
    return json.dumps({"nodes": out_nodes, "edges": edges}, ensure_ascii=False)


class WorkflowService(Service):
    """工作流抽屉。"""

    def list(self, *, keyword: str = "", status: str = "") -> list[dict[str, Any]]:
        """工作流列表（「我的工作流」页与设计器选工作流时共用）。"""
        return self.provider.workflow_list(keyword=keyword, status=status)

    def get(self, workflow_id: str) -> dict[str, Any] | None:
        """单个工作流的定义（名称 / 状态 / 版本 …）。"""
        return self.provider.workflow(workflow_id)

    def nodes(self, workflow_id: str) -> list[dict[str, Any]]:
        """画布上的节点（含位置与属性）。"""
        return self.provider.workflow_nodes(workflow_id)

    # ------------------------------------------------------------------
    # 循环截断的覆盖摘要（§5.6.4②，2026-10-26）—— 弹窗与项目报告共用，
    # 不许两处各写一份（漂移的覆盖说明比没有更糟）。

    @staticmethod
    def loop_coverage(node: dict[str, Any]) -> dict[str, Any] | None:
        """循环节点的覆盖摘要；非循环节点 / 没截断且不是续跑 → None。

        字段：covered / total / policy / skipped（剩余项原文，分批续跑的
        原料）/ skipped_truncated（剩余项被信封帽 200 截，一键续跑不可用）/
        continued（本运行本身是一次续跑）。
        """
        out = node.get("output")
        if not isinstance(out, dict) or "truncated" not in out:
            return None
        if not out.get("truncated") and not out.get("continued"):
            return None
        skipped = out.get("skipped") or []
        return {
            "node_id": str(node.get("id", "")),
            "node_name": str(node.get("name", "")),
            "covered": out.get("covered", 0),
            "total": out.get("total", 0),
            "policy": str(out.get("policy", "")),
            "skipped": skipped if isinstance(skipped, list) else [],
            "skipped_truncated": bool(out.get("skipped_truncated")),
            "continued": bool(out.get("continued")),
        }

    def runs(
        self, *, keyword: str = "", status: str = "", trigger: str = "",
        project_id: str = "", workflow_id: str = "",
    ) -> list[dict[str, Any]]:
        """执行记录（执行编号 / 工作流 / 触发方式 / 状态 / 进度 / 耗时）。

        `project_id` 给项目详情的「工作流」页签用（工作流不绑项目，
        那一页列的是"在这个项目上跑过的运行"）。
        """
        return self.provider.workflow_runs(
            keyword=keyword, status=status, trigger=trigger,
            project_id=project_id, workflow_id=workflow_id,
        )

    def run_detail(self, run_id: str) -> dict[str, Any] | None:
        """一次运行的逐节点明细（执行记录点「详情」）。"""
        return self.provider.workflow_run_detail(run_id)

    def draft(self, description: str) -> dict[str, Any]:
        """一句话生成流程草稿（P2-⑥）：只生成，存不存、跑不跑都是人的动作。"""
        return self.provider.workflow_draft(description)

    def stats(self) -> list[dict[str, Any]]:
        """列表页顶部的统计卡（总数 / 已启用 / 已停用 / 累计执行）。

        ⚠️ 与列表**分两次取数**：统计卡回答"现在一共有多少"，
        列表回答"按当前筛选还有哪些"。两件事搅在一起的话，
        筛一下统计卡就跟着变 —— 那不是统计，是筛选结果的复读。
        """
        return self.provider.workflow_stats()

    def run_stats(self) -> list[dict[str, Any]]:
        """执行记录页顶部的统计卡（总数 / 运行中 / 已完成 / 失败取消）。

        与 `stats()` 分开：两张卡回答的是**两个页面**的问题，
        合成一个方法只会让"哪个页面该用哪个"变得靠猜。
        """
        return self.provider.workflow_run_stats()

    # ------------------------------------------------------------------ 写
    def create(self, *, name: str, description: str = "") -> Any:
        """新建一个工作流（空画布、草稿态）并返回结果。

        建出来是**全局模板**（不绑项目）——本批界面没有项目选择器。
        """
        from ..infrastructure import commands as command_layer

        return command_layer.current().create_workflow(name=name, description=description)

    # ------------------------------------------------------------------ 模板（清尾 P0-4）
    def templates(self) -> list[dict[str, Any]]:
        """「从模板新建」的选择列表（取数收口在 specs/wf_templates.py）。"""
        from ..infrastructure.providers.specs import wf_templates

        return wf_templates.template_rows()

    def create_from_template(self, template_key: str, *, name: str = "") -> Any:
        """从模板建一条**草稿**：建空工作流 → 存模板定义（核心校验在其中）。

        模板是底稿不是实体：不启用、不挂进"一键综合探测"那条产品链路，
        建完停在草稿态等使用者改。定义没存进去 → **删掉刚建的空壳**
        （与 `ensure_preset` 同一条补偿纪律 —— 别让"越点越脏"的空壳留在库里）；
        删除也失败就算了，保存失败的原始原因才是根因。
        """
        from ..infrastructure import commands as command_layer
        from ..infrastructure.providers.specs import wf_templates

        tpl = wf_templates.template(template_key)
        if tpl is None:
            from ..infrastructure.commands import CommandResult

            return CommandResult.failure(f"没有叫「{template_key}」的工作流模板")
        created = self.create(name=name or tpl.name)
        if not created.ok:
            return created
        workflow_id = str(created.data.get("id", "") or "")
        version = int(created.data.get("version", 1))
        saved = command_layer.current().save_workflow(
            workflow_id=workflow_id, definition=tpl.definition(), version=version)
        if not saved.ok:
            command_layer.current().delete_workflow(workflow_id=workflow_id)
            return saved
        return saved

    def validate(self, *, nodes: list[dict[str, Any]],
                 edges: list | None = None) -> Any:
        """保存前预检：把画布现状拼成定义，交给核心校验（不落库）。

        `edges` 与 `build_definition` 同口径：`None` = 按顺序连链；
        传了 = 画布上的显式连线（含「是/否」标注）。
        """
        from ..infrastructure import commands as command_layer

        return command_layer.current().validate_workflow(
            definition=build_definition(nodes, edges))

    def validate_definition(self, *, definition: str) -> Any:
        """校验**一份现成的定义 JSON**（导入预检用 —— 图不在画布上）。

        与 `validate` 走的是**同一个 rpc、同一份校验本体**：导入的图能不能
        进这台机器，判据和保存画布上的图完全一致，没有第二份判据。
        """
        from ..infrastructure import commands as command_layer

        return command_layer.current().validate_workflow(definition=definition)

    def import_definition(self, *, name: str, definition: str,
                          overwrite_id: str = "", overwrite_version: int = 0,
                          final_name: str = "") -> Any:
        """把文件里的定义导入本机（P0-② 的第三段：真导入）。

        ## 两条路，各自口径

        · **覆盖**（`overwrite_id` 非空）：把本地那条的定义替换成文件里的
          （走 `save_workflow`，版本号 +1）。**执行记录保留**、仍指向它 ——
          运行记录存的是当时的定义快照，不会被这次覆盖改写。
        · **导入为新**：`create` → `save`；**save 失败就删掉刚建的空壳**
          （与 `create_from_template` 同一条补偿纪律 —— 别让"越点越脏"的
          空壳留在库里）。删除也失败就算了：保存失败的原始原因才是根因。

        校验不在这里做 —— 调用方（页面编排）必须在**问冲突之前**先用
        `validate_definition` 预检过；这里再校验一遍是重复判据。
        """
        from ..infrastructure import commands as command_layer

        if overwrite_id:
            return command_layer.current().save_workflow(
                workflow_id=overwrite_id, definition=definition,
                version=overwrite_version)
        created = self.create(name=final_name or name)
        if not created.ok:
            return created
        workflow_id = str(created.data.get("id", "") or "")
        version = int(created.data.get("version", 1))
        saved = command_layer.current().save_workflow(
            workflow_id=workflow_id, definition=definition, version=version)
        if not saved.ok:
            command_layer.current().delete_workflow(workflow_id=workflow_id)
            return saved
        return saved

    def save(self, *, workflow_id: str, nodes: list[dict[str, Any]],
             version: int, edges: list | None = None) -> Any:
        """保存画布上的定义（**必须先通过校验**，核心会把关）。

        `version` 是打开这张图时读到的版本号，用来发现"期间有人在别处改过"。
        保存成功后要把返回的 `data["version"]` 记回界面，下一次保存用它。
        `edges` 是画布上的显式连线（真分支批②）：不传 = 按顺序连链（旧语义）。
        """
        from ..infrastructure import commands as command_layer

        return command_layer.current().save_workflow(
            workflow_id=workflow_id,
            definition=build_definition(nodes, edges),
            version=version,
        )

    def run(self, *, workflow_id: str, project_name: str = "",
            target: str = "", ports_text: str = "", project_id: str = "",
            loop_overrides: dict[str, list] | None = None) -> Any:
        """跑一次工作流（**真的跑**：核心会建运行记录并异步调度）。

        为什么要有项目与目标这两项：
          · 项目 —— 工具节点产生的任务必须挂在项目下（工作流本身是全局模板）；
          · 目标 —— 节点没写目标时用它（同一个流程要对不同目标反复跑的情形）。

        `project_id` 与 `loop_overrides` 是**分批续跑**（§5.6.4②）用的：
        续跑时手里已有上一轮的项目编号与被截断的剩余项，直接传、不再绕名字解析。

        ⚠️ 返回 `CommandResult.data` 里带 `run_id`：界面据此告诉使用者
        "已经开跑，去执行记录看进度"，而不是只说一句"已开始"。
        """
        from ..infrastructure import commands as command_layer

        return command_layer.current().run_workflow(
            workflow_id=workflow_id,
            project_name=project_name,
            target=target,
            ports_text=ports_text,
            project_id=project_id,
            loop_overrides=loop_overrides,
        )

    def dry_run(self, *, workflow_id: str, target: str = "",
                ports_text: str = "") -> Any:
        """试运行一张图（**同步**、**零副作用**）：只验数据流，不动外部世界。

        与 `run` 的两个差别，弹窗上都会写明：
          · **不问项目** —— 试运行不建任务，没有"挂在哪个项目下"的问题；
          · **不切执行记录** —— 试运行不是一次运行，执行记录页不会多出条目。

        工具节点的产出是核心按登记字段表生成的**占位值**（带 `simulated`
        标记）。条件节点的"会走 / 不会走"结论基于占位产出 —— 结果弹窗
        会把这句话写在看得到的地方，不让人把占位当成真扫描结果。
        """
        from ..infrastructure import commands as command_layer

        return command_layer.current().dry_run_workflow(
            workflow_id=workflow_id,
            target=target,
            ports_text=ports_text,
        )

    def rerun(self, *, workflow_id: str, run: dict[str, Any]) -> Any:
        """重跑：**复用这条运行原有的项目与目标**，不重新问一遍。

        为什么复用而不是再问一次：重跑的意思就是"照上次那样再来一次"。
        上次跑在项目 A、目标是 X，这次默默换成项目 B，那就是另一个实验了。

        项目可能已经不在了（被删 / 归档）—— 那种情况**如实说**，
        而不是让使用者对着"请选择项目"发懵。
        """
        from ..infrastructure.commands import CommandResult

        project_id = str(run.get("project_id", "") or "")
        project_name = ""
        if project_id:
            for row in self.provider.projects():
                if str(row.get("id", "")) == project_id:
                    project_name = str(row.get("name", ""))
                    break
        if project_id and not project_name:
            return CommandResult.failure(
                "这条运行所属的项目已经不在了（被删或归档），无法照原样重跑 —— 请直接点「运行」重新选")
        return self.run(
            workflow_id=workflow_id,
            project_name=project_name,
            target=str(run.get("target", "") or ""),
            ports_text=str(run.get("ports_text", "") or ""),
        )

    def cancel_run(self, *, run_id: str) -> Any:
        """取消一次运行（已交给执行器的任务仍会自己跑完）。"""
        from ..infrastructure import commands as command_layer

        return command_layer.current().cancel_workflow_run(run_id=run_id)

    # ------------------------------------------------------------------
    # 管理（第三批）：改名 / 启停 / 删除 / 清理记录
    # ------------------------------------------------------------------
    def rename(self, *, workflow_id: str, name: str) -> Any:
        """改名（走命令层；空名字在那里挡住，不留到核心）。"""
        from ..infrastructure import commands as command_layer

        return command_layer.current().rename_workflow(
            workflow_id=workflow_id, name=name)

    def set_status(self, *, workflow_id: str, action: str) -> Any:
        """启用 / 停用。`action` 是**菜单上的动作词**（启用 / 停用），
        动作 → 落库代号的翻译在命令层（唯一一处）。"""
        from ..infrastructure import commands as command_layer

        return command_layer.current().set_workflow_status(
            workflow_id=workflow_id, action=action)

    def delete(self, *, workflow_id: str) -> Any:
        """删掉一条工作流。

        ⚠️ **不先在服务层查"有没有在跑的运行"再删**：那是核心的判据
        （它数得准，而且数的时候删的人可能刚点了一次运行）。
        服务层插一道自己的检查 = 第二份会漂移的判据。
        有在跑的，核心会拒绝并说清原因，界面原样转述即可。
        """
        from ..infrastructure import commands as command_layer

        return command_layer.current().delete_workflow(workflow_id=workflow_id)

    def purge_runs(self, *, workflow_id: str = "") -> Any:
        """清理**已结束**的执行记录（在跑的不动）。`workflow_id` 空 = 全部。

        ⚠️ 这个方法**不做确认**：确认是界面的事（要弹给使用者看、说清范围），
        服务层再确认一次就成了"两次弹窗"，而漏掉哪次都一样危险。
        """
        from ..infrastructure import commands as command_layer

        return command_layer.current().purge_workflow_runs(workflow_id=workflow_id)

    # ------------------------------------------------------------------
    # 复制 / 预置流程（第四批）
    # ------------------------------------------------------------------
    def duplicate(self, *, workflow_id: str) -> Any:
        """复制一条工作流（名字自动解析成不冲突的「原名 · 副本」）。

        ⚠️ 名字在**这里**解析、不在命令层：命令层只有一个 client，
        查不了"现在都叫什么"；而避免重名需要整张列表。
        """
        from ..infrastructure import commands as command_layer

        origin = self.get(workflow_id) or {}
        origin_name = str(origin.get("name", "") or "")
        if not origin_name:
            from ..infrastructure.commands import CommandResult

            return CommandResult.failure("没能读到这条工作流，无法复制")
        existing = {str(row.get("name", "")) for row in self.list()}
        new_name = copy_name(origin_name, existing)
        return command_layer.current().duplicate_workflow(
            workflow_id=workflow_id, new_name=new_name)

    def find_preset(self) -> str:
        """找预置流程的 id（找不到返回空串，**不创建**）。

        查（只读）与建（有副作用）分成两个方法：列表页刷新时只需要"在不在"，
        每次刷新都顺手建一条，等于"看一眼页面就往库里塞数据"。
        """
        for row in self.list(keyword=composite_spec.PRESET_NAME):
            if str(row.get("name", "")) == composite_spec.PRESET_NAME:
                return str(row.get("id", "") or "")
        return ""

    def ensure_preset(self) -> Any:
        """预置流程 get-or-create：有就返回它的 id，没有就建一条并启用。

        为什么建完要**启用**：预置流程是"系统保证可用的"，停在草稿态
        等于系统自己欠着一步没做完。（"启用不会自动执行" —— 预置流程
        也只有手动这一条路，见页签说明。）

        ⚠️ 定义**直接落 JSON**（不经 `build_definition`）：预置定义有自己的
        唯一出处（`specs/composite.py`），画布节点字典那条路是给画布用的 ——
        让预置流程也走画布形状，等于要为它凭空造一份假节点字典。
        """
        from ..infrastructure import commands as command_layer

        existing_id = self.find_preset()
        if existing_id:
            from ..infrastructure.commands import CommandResult

            return CommandResult.success("预置流程已就绪", id=existing_id)

        created = self.create(name=composite_spec.PRESET_NAME)
        if not created.ok:
            return created
        workflow_id = str(created.data.get("id", "") or "")
        version = int(created.data.get("version", 1))
        saved = command_layer.current().save_workflow(
            workflow_id=workflow_id,
            definition=composite_spec.build_preset_definition(),
            version=version,
        )
        if not saved.ok:
            # 补偿（反向对照实测踩到）：定义没存进去就**删掉刚建的空壳** ——
            # 否则库里留一条草稿态的空"综合探测"，下次进来 find_preset
            # 还认得它、跳过重建，使用者对着一条空流程发懵（"越点越脏"的
            # 变体）。删除也失败就算了 —— 保存失败的原始原因才是根因，
            # 别让补偿错误盖掉它。
            command_layer.current().delete_workflow(workflow_id=workflow_id)
            return saved
        enabled = self.set_status(workflow_id=workflow_id, action="启用")
        if not enabled.ok:
            command_layer.current().delete_workflow(workflow_id=workflow_id)
            return enabled
        return enabled

    def run_preset(self, *, project_name: str, target: str,
                   ports_text: str = "") -> Any:
        """一键综合探测：确保预置流程存在 → 照它跑一次。

        三步里任何一步失败都**原样向上**（命令层的失败信息已经说清是哪一步，
        这里再包装只会把"哪步坏了"糊掉）。
        """
        ready = self.ensure_preset()
        if not ready.ok:
            return ready
        workflow_id = str(ready.data.get("id", "") or "")
        return self.run(
            workflow_id=workflow_id,
            project_name=project_name,
            target=target,
            ports_text=ports_text,
        )
