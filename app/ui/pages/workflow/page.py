"""工作流页面 —— 工作流设计 / 我的工作流 / 执行记录。"""

from __future__ import annotations

from PyQt6.QtWidgets import QHBoxLayout, QStackedWidget, QVBoxLayout, QWidget

from ...widgets.base import stretch_spacer
from ...widgets.button import PrimaryButton
from ...components.page import PageHeader
from ...widgets.tabs import Tabs
from ....infrastructure.providers.specs.workflows import RUN_STATUS_TONE
from ....services import services
from ..base import BasePage
from . import dialogs as dialogs_module
from . import list_view as list_view_module
from .design_view import WorkflowDesignView
from .list_view import WorkflowListView
from .run_view import WorkflowRunView

TAB_TITLES = ["工作流设计", "我的工作流", "执行记录"]


class WorkflowPage(BasePage):
    """工作流。

    对应参考设计图 A-06：页头 + 三个页面级 Tab。
    工作流设计为三栏（节点库 / 画布 / 节点配置），左右两栏可收起。
    """

    page_key = "workflow"

    def __init__(self, window: QWidget | None = None):
        super().__init__(window, scroll=False)

        create_btn = PrimaryButton("新建工作流", icon="plus")
        create_btn.clicked.connect(self._on_create)
        self.header = PageHeader(
            "工作流",
            # ⚠️ 这里曾写"支持手动 / AI / 定时 / 任务 / 项目触发" —— 那是**产品规格**，
            #    不是现状：平台现在只有**手动**这一条真路（定时 / 事件触发尚未实现）。
            #    页头是最先被读到的一句话，说成"都支持"会让人去找不存在的定时设置。
            description="把多个安全操作编排成固定流程，画好点「运行」执行"
                        "（当前为手动触发；定时 / 事件触发尚未实现）。",
            actions=[create_btn],
        )
        self.add(self.header)

        # Tab 行 + 右侧操作
        tab_row = QWidget()
        tab_lay = QHBoxLayout(tab_row)
        tab_lay.setContentsMargins(0, 0, 0, 0)
        tab_lay.setSpacing(12)

        self.tabs = Tabs(TAB_TITLES, current=0)
        self.tabs.changed.connect(self._on_tab_changed)
        tab_lay.addWidget(self.tabs, 1)
        tab_lay.addWidget(stretch_spacer())
        self.add(tab_row)

        self.stack = QStackedWidget()
        self.stack.setObjectName("TabStack")
        self.add(self.stack, 1)

        self.design_view = WorkflowDesignView(window)
        # 画布上的「运行」与列表行的「运行」都进 `_on_run` —— **同一条编排**。
        self.design_view.canvas.runRequested.connect(
            lambda: self._on_run(self.design_view.canvas.workflow_id()))
        # 「试运行」目前只有画布一个入口：先验后跑，验证的是"这张图"本身，
        # 从列表对一条没打开的图试运行反而多一步加载 —— 刻意不铺第二个入口。
        self.design_view.canvas.dryRunRequested.connect(
            lambda: self._on_dry_run(self.design_view.canvas.workflow_id()))
        # 「AI 生成」目前也只有画布一个入口（P2-⑥）：草稿生成完直接放进
        # 当前画布 —— 从列表页生成反而多一步"装哪张图"的问答。
        self.design_view.canvas.draftRequested.connect(self._on_ai_draft)
        self.list_view = WorkflowListView(window)
        self.list_view.openRequested.connect(self.open_design)
        # 列表页的「新建工作流」与本页页头的那个按钮**走同一条路**（下面这个方法）——
        # 两处各写一份的话，迟早出现"一个能建、一个点了没反应"。
        self.list_view.createRequested.connect(self._on_create)
        self.list_view.templateCreateRequested.connect(self._on_create_from_template)
        self.list_view.runRequested.connect(self._on_run)
        self.list_view.renameRequested.connect(self._on_rename)
        self.list_view.toggleStatusRequested.connect(self._on_toggle_status)
        self.list_view.deleteRequested.connect(self._on_delete)
        self.list_view.copyRequested.connect(self._on_duplicate)
        self.list_view.exportRequested.connect(self._on_export_definition)
        self.list_view.importRequested.connect(self._on_import_definition)
        self.run_view = WorkflowRunView(window)
        self.run_view.detailRequested.connect(self._on_run_detail)
        self.run_view.moreActionRequested.connect(self._on_run_more_action)
        self.run_view.purgeRequested.connect(self._on_purge_runs)
        self.design_view.canvas.viewRunsRequested.connect(self._on_view_runs)
        for view in (self.design_view, self.list_view, self.run_view):
            self.stack.addWidget(view)

    # -----------------------------------------------------------------
    def _on_create(self) -> None:
        """新建工作流：问个名字 → 调核心建一条空画布 → 直接进设计器。

        ⚠️ **先问名字再建，不做"先建一条未命名、以后再改"**：名字是使用者给的，
        至少每一条都是他要的。（第三批起删除已经接上，建错了能清掉 ——
        但"随手建一条再删"仍比"想好名字再建"多绕一圈，这里维持先问。）

        ⚠️ 这里**经模块属性**调 `ask_workflow_name`（而不是直接调 import 进来的
        那个名字）：端到端脚本要能按模块替换它。写成 `ask_workflow_name(...)`
        的话，替换 `list_view.ask_workflow_name` **对这里不生效** ——
        真弹窗在离屏环境里点不掉，会把整条验收卡死（本批实测踩到过一次）。
        """
        name = list_view_module.ask_workflow_name(self.window_ref)
        if not name:
            return  # 取消：什么都不做，也不提示（与其它弹窗同一口径）
        result = services.workflow.create(name=name)
        self.toast(result.message)
        if not result.ok:
            return
        self.list_view.refresh()
        workflow_id = str(result.data.get("id", "") or "")
        if workflow_id:
            self.open_design(workflow_id)

    def _on_create_from_template(self) -> None:
        """从模板新建（清尾 P0-4）：选模板 → 问名字（预填模板名）→ 建草稿 → 进设计器。

        ⚠️ 与 `_on_create` 同两条纪律：弹窗**经模块属性**调（离屏验收要能替换）；
        名字先问再建（不做"先建未命名、以后再改"）。
        """
        templates = services.workflow.templates()
        if not templates:
            self.toast("没有可用的模板")
            return
        picked = dialogs_module.ask_choose_template(self.window_ref, templates=templates)
        if not picked:
            return  # 取消：什么都不做，也不提示
        name = list_view_module.ask_workflow_name(
            self.window_ref, initial=str(picked.get("name", "")))
        if not name:
            return
        result = services.workflow.create_from_template(
            str(picked.get("key", "")), name=name)
        self.toast(result.message)
        if not result.ok:
            return
        self.list_view.refresh()
        workflow_id = str(result.data.get("id", "") or "")
        if workflow_id:
            self.open_design(workflow_id)

    def _on_export_definition(self, workflow_id: str, name: str) -> None:
        """导出定义（P0-②）：问路径（exporter 唯一出口）→ 写 JSON 文件。

        导出的是"这张图"（定义），**不含**运行记录 / 版本号 / 启停状态 ——
        那些是这台机器上的历史与状态，跟着文件走会在别的机器上变成假话。
        文件格式（kind/version）的唯一出处 = `specs/workflows.py`。
        """
        import json as _json
        from datetime import datetime as _dt

        from ...components import exporter as exporter_module
        from ....infrastructure.providers.specs.workflows import (
            export_payload,
            EXPORT_FORMATS,
        )

        if not workflow_id:
            self.toast("先选中一条工作流，再导出它的定义")
            return
        workflow = services.workflow.get(workflow_id) or {}
        raw = str(workflow.get("definition", "") or "")
        if not raw:
            self.toast("读不到这条工作流的定义 —— 核心没连上或它已被删除")
            return
        try:
            definition = _json.loads(raw)
        except ValueError:
            self.toast("这条工作流的定义读不出来（不是合法 JSON）—— 如实导不了")
            return
        payload = export_payload(
            name=str(workflow.get("name", "")) or name,
            description=str(workflow.get("description", "")),
            definition=definition,
            exported_at=_dt.now().strftime("%Y-%m-%d %H:%M:%S"),
        )
        picked = exporter_module.ask_save_path(
            self.window_ref, str(payload["name"]) or "工作流定义",
            formats=EXPORT_FORMATS,
        )
        if not picked:
            return  # 取消：什么都不做，也不提示
        path, _fmt = picked
        try:
            exporter_module.write_text(
                path, _json.dumps(payload, ensure_ascii=False, indent=2))
        except OSError as exc:
            self.toast(f"导出失败：写不进文件（{exc}）")
            return
        self.toast(
            f"已导出「{payload['name']}」的定义 —— "
            f"{exporter_module.display_path(path)}")

    def _on_import_definition(self) -> None:
        """导入定义（P0-②）：选文件 → 预检 → 撞名先问 → 真导入。

        ## 三段式（每一段失败都停在那里，不往下滑）

        ① **预检**：文件形状（specs 里的分层判据）+ 核心校验本体
           （`validate_definition` —— 与保存画布上的图同一份判据）；
           有问题弹**完整问题清单**（复用校验清单弹窗），不建任何东西。
        ② **冲突**：本地已有同名 → 弹窗问（覆盖 / 自动改名 / 取消），
           2026-10-06 拍板的口径就是"每次问，不替使用者决定"。
        ③ **导入**：走 `services.workflow.import_definition` —— 新建路线
           带补偿（save 失败删空壳），覆盖路线走 save（版本 +1、记录保留）。
        """
        import json as _json
        from pathlib import Path as _Path

        from ....infrastructure.providers.specs.workflows import (
            import_avoidance_name as _avoidance,
            parse_export_file,
        )

        picked = dialogs_module.ask_open_path(self.window_ref)
        if not picked:
            return
        try:
            raw = _Path(picked).read_text(encoding="utf-8")
        except OSError as exc:
            self.toast(f"读不了这个文件（{exc}）")
            return
        payload, parse_error = parse_export_file(raw)
        if payload is None:
            self.toast(f"导入停在了预检：{parse_error}")
            return
        name = str(payload["name"]).strip()
        definition_obj = payload["definition"]
        definition = _json.dumps(definition_obj, ensure_ascii=False)

        # 预检第二段：核心校验本体（与保存同一份判据）。有 error 级问题就
        # 弹完整清单 —— "导进去再改"不如"先看清楚哪里不行"。
        precheck = services.workflow.validate_definition(definition=definition)
        if not precheck.ok:
            self.toast(f"导入停在了预检：{precheck.message}")
            return
        issues = list(precheck.data.get("issues") or [])
        if any(i.get("level") == "error" for i in issues):
            dialogs_module.show_validation_report(
                self.window_ref, saved=False, issues=issues)
            return

        # 冲突段：本地已有同名 → 弹窗问（覆盖 / 自动改名 / 取消）
        existing = [r for r in services.workflow.list() if r["name"] == name]
        overwrite_id, overwrite_version, final_name = "", 0, name
        if existing:
            choice = dialogs_module.ask_import_conflict(self.window_ref, name=name)
            if choice is None:
                return  # 取消：什么都不做
            if choice == dialogs_module.ImportConflictDialog.COVER:
                # ⚠️ 列表行的键是 `id`（`_id` 是 list_view 行内部另加的）——
                #    拿错键会静默拿到空串，被下面的守卫拦成"做不了"。
                overwrite_id = str(existing[0].get("id", "") or "")
                overwrite_version = int((services.workflow.get(overwrite_id)
                                         or {}).get("version", 0) or 0)
                if not overwrite_id or not overwrite_version:
                    self.toast("没拿到本地那条的版本号 —— 覆盖做不了，请刷新列表后再试")
                    return
            else:  # 自动改名
                final_name = _avoidance(name, [r["name"] for r in
                                               services.workflow.list()])
        result = services.workflow.import_definition(
            name=name, definition=definition,
            overwrite_id=overwrite_id, overwrite_version=overwrite_version,
            final_name=final_name)
        if not result.ok:
            self.toast(result.message)
            return
        self.list_view.refresh()
        if overwrite_id:
            self.toast(f"已覆盖「{name}」的定义（版本 +1，执行记录保留）")
        else:
            self.toast(result.message)

    def _on_tab_changed(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        view = self.stack.currentWidget()
        refresh = getattr(view, "refresh", None)
        if callable(refresh):
            refresh()

    def open_design(self, workflow_id: str) -> None:
        self.tabs.set_current(0)
        self.stack.setCurrentIndex(0)
        self.design_view.load(workflow_id)

    # -----------------------------------------------------------------
    # 运行（两个入口共用一段编排）
    # -----------------------------------------------------------------
    def _on_run(self, workflow_id: str) -> None:
        """跑一次：问项目与目标 → 调核心 → 切到执行记录看进度。

        ⚠️ 三道前置都在这里挡住并**说清是哪一种**（不是笼统的"操作失败"）：
        · 没有工作流 —— 画布还没加载 / 还没保存过，运行什么都不知道；
        · 没有项目 —— 工具节点产生的任务没有地方挂（这是产品事实）；
        · 取消弹窗 —— 什么都不做，也不提示（与其它弹窗同一口径）。
        """
        if not workflow_id:
            self.toast("先新建或打开一个工作流，再点「运行」")
            return
        workflow = services.workflow.get(workflow_id) or {}
        # 目标 / 端口从画布节点配置**带入**：引擎本来就是节点值优先、弹窗值只是
        # 兜底顺位 —— 页面先前不传，人填了节点目标弹窗却空着，看着像配置没被
        # 读到（真机验收反馈，2026-10-07）。凑不出唯一值就空着，弹窗照旧问。
        defaults = self.design_view.canvas.target_defaults()
        options = dialogs_module.ask_run_options(
            self.window_ref, workflow_name=str(workflow.get("name", "")),
            default_target=defaults["target"], default_ports=defaults["ports"],
            input_schema=list(workflow.get("input_schema") or []),
            inputs_declared=bool(workflow.get("inputs_declared")),
            requires_project=bool(workflow.get("requires_project", True)))
        if options is None:
            return
        result = services.workflow.run(
            workflow_id=workflow_id,
            project_name=options.get("project", ""),
            target=options.get("target", ""),
            ports_text=options.get("ports", ""),
            inputs=options.get("inputs"),
        )
        self.toast(result.message)
        if not result.ok:
            return
        # 运行是**异步**的（核心立即返回，调度在它自己的协程里跑）——
        # 所以这里**不说"已完成"**，而是直接把人带到执行记录看进度。
        # 这句提示与执行记录页一起构成"运行真的开始了"的证据。
        self.run_view.refresh()
        self.tabs.set_current(2)
        self.stack.setCurrentIndex(2)
        self.run_view.refresh()

    def _on_ai_draft(self) -> None:
        """「AI 生成」入口（P2-⑥）：一句话生成可编辑草稿，放进当前画布。

        弹窗经模块属性调（离屏验收点不掉模态框 —— 全弹窗同一条纪律）。
        生成是**只读**动作：放进画布停在未保存态，存不存、跑不跑都是人的动作。
        """
        dialogs_module.ask_ai_draft(self.window_ref, canvas=self.design_view.canvas)

    def _on_dry_run(self, workflow_id: str) -> None:
        """试运行：问目标（可选）→ 核心同步模拟 → 结果弹窗。

        与 `_on_run` 的两个差别都在弹窗里说清了：
        · 不问项目 —— 试运行不建任务，没有"挂哪个项目"的问题；
        · 不切执行记录 —— 试运行不是一次运行，执行记录页不会多出条目。

        ⚠️ "图会失败"**不是错误路径**：结果弹窗会把哪一步失败、为什么
        原样摆出来 —— 这正是试运行的价值（真跑之前发现问题）。
        """
        if not workflow_id:
            self.toast("先新建或打开一个工作流，再点「试运行」")
            return
        workflow = services.workflow.get(workflow_id) or {}
        # 目标 / 端口从画布节点配置**带入**：引擎本来就是节点值优先、弹窗值只是
        # 兜底顺位 —— 页面先前不传，人填了节点目标弹窗却空着，看着像配置没被
        # 读到（真机验收反馈，2026-10-07）。凑不出唯一值就空着，弹窗照旧问。
        defaults = self.design_view.canvas.target_defaults()
        options = dialogs_module.ask_dry_run_options(
            self.window_ref, workflow_name=str(workflow.get("name", "")),
            default_target=defaults["target"], default_ports=defaults["ports"],
            input_schema=list(workflow.get("input_schema") or []),
            inputs_declared=bool(workflow.get("inputs_declared")))
        if options is None:
            return
        result = services.workflow.dry_run(
            workflow_id=workflow_id,
            target=options.get("target", ""),
            ports_text=options.get("ports", ""),
            inputs=options.get("inputs"),
        )
        self.toast(result.message)
        if not result.ok:
            return
        dialogs_module.show_dry_run_result(self.window_ref, result.data)

    def _on_run_detail(self, run_id: str) -> None:
        """看一次运行的逐节点明细。读不到就如实说，不弹一个空窗。"""
        if not run_id:
            self.toast("没能打开这条执行记录：执行编号缺失")
            return
        run = services.workflow.run_detail(run_id)
        if not run:
            self.toast("读不到这条执行记录的明细：它可能已被清理，或核心没连上")
            return
        # 状态中文名 → 色调：详情窗里的徽标要用（色调表与运行列表**同一个出处**）
        run["status_tone"] = RUN_STATUS_TONE.get(str(run.get("status", "")), "neutral")
        # 续跑回调闭包捕获这份 run（项目/目标/工作流编号都从它来）——
        # 不做模块级暂存（弹窗期间这份引用就是事实，过期自洽）。
        dialogs_module.show_run_detail(
            self.window_ref, run,
            on_continue=lambda nid, sk, _run=run: self._continue_loop_run(_run, nid, sk),
            on_stop=lambda cancel_tasks, rid=run_id: self._stop_run(rid, cancel_tasks),
            on_resume=lambda sid, rid=run_id: self._resume_from_step(rid, sid),
            on_rerun=lambda rid=run_id: self._rerun(rid),
            on_open_task=self._open_task_center,
        )

    def _stop_run(self, run_id: str, cancel_tasks: bool) -> None:
        result = services.workflow.stop_run(run_id=run_id, cancel_tasks=cancel_tasks)
        self.toast(result.message)
        self.run_view.refresh()

    def _resume_from_step(self, run_id: str, step_id: str) -> None:
        preview = services.workflow.preview_resume(run_id=run_id, step_id=step_id)
        if not preview.ok:
            self.toast(preview.message)
            return
        warnings = list(preview.data.get("warnings") or [])
        confirm = False
        if warnings:
            from PyQt6.QtWidgets import QMessageBox

            answer = QMessageBox.question(
                self.window_ref, "确认继续",
                "\n".join(warnings) + "\n\n仍然从这一步继续吗？")
            confirm = answer == QMessageBox.StandardButton.Yes
            if not confirm:
                return
        result = services.workflow.resume_run(
            run_id=run_id, step_id=step_id, confirm=confirm)
        self.toast(result.message)
        if result.ok:
            self.run_view.refresh()

    def _open_task_center(self, task_id: str) -> None:
        router = getattr(self.window_ref, "router", None)
        if task_id and router is not None and router.navigate("task_center"):
            router.page("task_center").open_task(task_id)
            return
        self.toast(f"任务 {task_id}：请在任务中心查看")

    def _continue_loop_run(self, run: dict, node_id: str, skipped: list) -> None:
        """复盘弹窗「分批续跑剩余项」（§5.6.4②）：照上一轮的项目与目标，
        只把该循环节点的清单换成剩余项再跑一轮。

        与「重跑此流程」同一纪律：复用上一轮的项目与目标（续跑的意思就是
        "把上次没跑完的那部分跑掉"，换目标就是另一个实验）。剩余项仍超过
        max_iterations 会再次按策略截断 —— 链式续跑直到跑完。
        """
        workflow_id = str(run.get("workflow_id", "") or "")
        if not workflow_id:
            self.toast("这条执行记录找不到对应的工作流（可能已删除），无法续跑")
            return
        import json

        run_inputs = None
        try:
            parsed = json.loads(str(run.get("input_raw", "") or "{}"))
            if isinstance(parsed, dict):
                run_inputs = parsed
        except ValueError:
            run_inputs = None
        result = services.workflow.run(
            workflow_id=workflow_id,
            project_id=str(run.get("project_id", "") or ""),
            target=str(run.get("target", "") or ""),
            loop_overrides={node_id: skipped},
            inputs=run_inputs,
        )
        self.toast(result.message)
        if result.ok:
            self.run_view.refresh()

    def _on_run_more_action(self, run_id: str, action: str) -> None:
        """执行记录「更多」菜单的三项。"""
        if action == "查看节点日志":
            # 与「详情」是同一件事 —— 不再各指一处（同一个窗、同一份数据）
            self._on_run_detail(run_id)
            return
        if action in ("停止流程", "停止并取消任务"):
            result = services.workflow.stop_run(
                run_id=run_id, cancel_tasks=(action == "停止并取消任务"))
            self.toast(result.message)
            self.run_view.refresh()
            return
        if action == "重跑此流程":
            self._rerun(run_id)
            return
        self.toast(f"「{action}」：这条操作还没有对应动作")

    def _rerun(self, run_id: str) -> None:
        """重跑：**复用这条运行原有的项目与目标**，不重新问一遍。

        为什么复用而不是弹窗：重跑的意思就是"照上次那样再来一次"。
        上次跑在项目 A、目标是 X，这次却默默换成项目 B，那是另一个实验。
        """
        run = services.workflow.run_detail(run_id)
        if not run:
            self.toast("读不到这条执行记录，无法重跑")
            return
        workflow_id = str(run.get("workflow_id", "") or "")
        if not workflow_id:
            self.toast("这条执行记录找不到对应的工作流，无法重跑")
            return
        result = services.workflow.rerun(workflow_id=workflow_id, run=run)
        self.toast(result.message)
        if result.ok:
            self.run_view.refresh()

    # -----------------------------------------------------------------
    # 管理（第三批）：改名 / 启停 / 删除 / 清理记录 / 看某张图的记录
    # -----------------------------------------------------------------
    def _on_rename(self, workflow_id: str, current_name: str) -> None:
        """改名：预填现在的名字 → 调核心 → 列表与画布标题都跟上。"""
        name = list_view_module.ask_workflow_name(
            self.window_ref, title="编辑信息", initial=current_name)
        if not name:
            return  # 取消 / 空名：什么都不做（空名的拒绝在命令层，这里到不了）
        result = services.workflow.rename(workflow_id=workflow_id, name=name)
        self.toast(result.message)
        if not result.ok:
            return
        self.list_view.refresh()
        # 正开着的就是这条 → 画布标题跟上。⚠️ **不重载画布**：重载会把
        # 使用者手上没保存的改动抹掉（改名只动了名字，图没变，没有理由重载）。
        if self.design_view.canvas.workflow_id() == workflow_id:
            self.design_view.canvas.rename_display(name)

    def _on_toggle_status(self, workflow_id: str, action: str) -> None:
        """启用 / 停用。`action` 是目标状态（「启用」/「停用」）。

        「启用不会自动执行」这句话不用在这里再补一遍：它已经钉在两处 ——
        画布上"已启用"徽标旁的常驻提示，与命令层成功提示的结尾。
        """
        result = services.workflow.set_status(workflow_id=workflow_id, action=action)
        self.toast(result.message)
        if not result.ok:
            return
        self.list_view.refresh()
        # 画布上的状态徽标与提示也要跟上（同样不重载画布）
        new_status = str(result.data.get("status", "") or "")
        if new_status and self.design_view.canvas.workflow_id() == workflow_id:
            self.design_view.canvas.refresh_status(new_status)

    def _on_delete(self, workflow_id: str, name: str) -> None:
        """删除：先确认（说清"记录会保留"）→ 调核心 → 列表刷新。"""
        if not dialogs_module.confirm_workflow_delete(self.window_ref, name=name):
            return
        result = services.workflow.delete(workflow_id=workflow_id)
        self.toast(result.message)
        if not result.ok:
            return
        self.list_view.refresh()
        # 正开着的就是这条 → 画布回到"没打开"的样子。否则它会继续编辑一条
        # 已经不存在的工作流：下一次保存会得到"工作流不存在"—— 话是诚实的，
        # 但界面先误导了人，那不行。
        if self.design_view.canvas.workflow_id() == workflow_id:
            self.design_view.canvas.reset()

    def _on_duplicate(self, workflow_id: str, _name: str) -> None:
        """复制：**不弹窗**（名字自动解析成不冲突的「原名 · 副本」，服务层负责）。

        为什么与其它管理动作不同、不先确认：复制**不破坏任何东西**
        （原样不动、只是多一条），确认弹窗在这里是纯粹的摩擦。
        """
        result = services.workflow.duplicate(workflow_id=workflow_id)
        self.toast(result.message)
        if not result.ok:
            return
        self.list_view.refresh()

    def _on_purge_runs(self) -> None:
        """清理已结束的执行记录。范围（全部工作流）在确认弹窗里说清。"""
        if not dialogs_module.confirm_purge_runs(self.window_ref):
            return
        result = services.workflow.purge_runs()
        self.toast(result.message)
        self.run_view.refresh()

    def _on_view_runs(self, workflow_name: str) -> None:
        """从画布「查看执行记录」跳过来：预填搜索框（它匹配的就是工作流名）。"""
        self.tabs.set_current(2)
        self.stack.setCurrentIndex(2)
        if workflow_name:
            self.run_view.set_search_text(workflow_name)
        else:
            self.run_view.refresh()

    # -----------------------------------------------------------------
    def set_tab(self, index: int) -> None:
        if 0 <= index < self.tabs.count():
            self.tabs.set_current(index)
            self.stack.setCurrentIndex(index)

    def open_run(self, run_id: str) -> None:
        """跨页跳转：切到「执行记录」并打开这条运行的详情。

        供项目详情的「工作流」页签使用（那里的「详情」要能看到逐节点明细）——
        与本页自己的「详情」走**同一个** `_on_run_detail`，
        不新写一条"只读一遍"的路（两条路迟早长得不一样）。
        """
        self.tabs.set_current(2)
        self.stack.setCurrentIndex(2)
        self.run_view.refresh()
        self._on_run_detail(run_id)

    def on_enter(self) -> None:
        view = self.stack.currentWidget()
        refresh = getattr(view, "refresh", None)
        if callable(refresh):
            refresh()

    def on_core_events(self) -> None:
        """核心有变化 → 只刷新**当前这一页**。

        ⚠️ 工作流必须实现这个钩子：运行是异步的，进度只有靠事件驱动才会自己动。
        不实现的话，执行记录页会停在打开那一刻的样子 —— "点了运行，界面上一直是
        运行中，其实早就完了"，使用者只能靠来回切页签刷新。

        ⚠️ 画布**不刷新**：它可能正被编辑（拖了节点还没保存），
        来一个事件就把画布重建成库里的样子，等于把使用者手上的改动抹掉。
        画布只在「打开 / 保存」时加载（`open_design` / `load`）。
        """
        view = self.stack.currentWidget()
        if view is self.design_view:
            return
        refresh = getattr(view, "refresh", None)
        if callable(refresh):
            refresh()
