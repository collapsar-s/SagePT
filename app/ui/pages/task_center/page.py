"""任务中心页面 —— 任务列表 ↔ 任务详情。"""

from __future__ import annotations

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QStackedWidget, QVBoxLayout, QWidget

from ...widgets.button import SecondaryButton
from ...components.dialog import ConfirmDialog
from ...components.page import PageHeader
from ..base import BasePage
from ....services import services
from ....infrastructure.rpc.client import CoreUnavailable
from .detail_view import TaskDetailView
from .list_view import TaskListView
from .authorization_dialog import AuthorizationBaselineDialog
from .execution_plan_dialog import ExecutionPlanDialog

#: 这些动作改变任务自身状态或对外发包，先确认再动手；
#: 重试 / 重新执行是"派生新任务"，直接执行（「暂停 / 恢复」已撤，急停由取消承担）
_CONFIRM_MESSAGES: dict[str, str] = {
    # 「安全门禁」（授权范围校验）已随「安全策略」模块整体删除 ——
    # 原来的文案承诺"越界一律拒绝"，而这道栅栏现在不存在了，必须改成事实。
    "开始执行": "将对任务声明的目标**真实发包探测**，网络流量会真实抵达目标；"
               "执行日志与结果会留档，可在任务详情与发现结果中查看。",
    "取消": "取消会**真的停下**（★ 2026-10-25 起：执行器收到取消信号即不再发起新探测），"
           "任务不会消失（留档可追溯），已探到的部分结果保留；只能通过「重试」派生新任务继续。",
    # 「暂停」已撤（★ 2026-10-25 任务调度与控制批）：它是幽灵动作。
}


class TaskCenterPage(BasePage):
    """任务中心。

    SagePT 的统一执行管理中心：AI 助手 / MCP 客户端 / Agent / 工作流 / 信息探测 /
    漏洞验证 / 人工产生的执行最终都汇入这里；旧版本定时任务的历史也保留在这里，
    由任务中心统一调度与追溯。

    任务来源共 8 类（设计方案 §6.1.6，见 `specs/tasks.py` 的 `SOURCE_ENUM`；
    `mcp` 于 2026-10-17 升为独立来源 —— 外部 AI 干的活要能一眼看出来）。
    """

    page_key = "task_center"

    def __init__(self, window: QWidget | None = None):
        super().__init__(window, scroll=False)

        self.stack = QStackedWidget()
        self.add(self.stack, 1)

        # ---------------- 列表视图 ----------------
        self.list_view = QWidget()
        list_lay = QVBoxLayout(self.list_view)
        list_lay.setContentsMargins(0, 0, 0, 0)
        list_lay.setSpacing(16)

        export_btn = SecondaryButton("导出当前页", icon="download")
        # 服务端分页后不再把当前页冒充成“筛选出的全部任务”。
        export_btn.clicked.connect(lambda: self.task_list.export_filtered(self.toast))
        baseline_btn = SecondaryButton("授权基线", icon="shield-check")
        baseline_btn.clicked.connect(lambda: self.open_baseline_dialog())
        plan_btn = SecondaryButton("执行计划", icon="list")
        plan_btn.clicked.connect(lambda: self.open_plan_dialog())
        self.header = PageHeader(
            "任务中心",
            description="所有异步执行的统一入口：统一调度、状态管理、结果追溯。",
            actions=[plan_btn, baseline_btn, export_btn],
        )
        list_lay.addWidget(self.header)

        self.task_list = TaskListView(window)
        self.task_list.openRequested.connect(self.open_task)
        self.task_list.openWithTabRequested.connect(
            lambda task_id, tab: self.open_task(task_id, tab=tab)
        )
        self.task_list.controlRequested.connect(self._on_task_control)
        self.task_list.batchRequested.connect(self._on_batch_control)
        list_lay.addWidget(self.task_list, 1)

        # ---------------- 详情视图 ----------------
        self.detail_view = TaskDetailView(window)
        self.detail_view.backRequested.connect(self.show_list)
        self.detail_view.actionRequested.connect(self._on_task_control)
        self.detail_view.taskLinkRequested.connect(self.open_task)
        self.detail_view.originLinkRequested.connect(self._on_open_origin)
        self.detail_view.approvalDecisionRequested.connect(
            self._on_approval_decision
        )
        self.detail_view.baselineRequested.connect(
            lambda project_id="": self.open_baseline_dialog(project_id=project_id)
        )

        # 核心事件常成批到达（进度、日志、审计）。短窗口合并同一批刷新；
        # 最后一条事件仍会触发一次，状态和日志不会停在旧画面。
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(120)
        self._refresh_timer.timeout.connect(self._refresh_from_core)

        self.stack.addWidget(self.list_view)
        self.stack.addWidget(self.detail_view)

    # -----------------------------------------------------------------
    def open_task(self, task_id: str, *, tab: str | None = None) -> None:
        """打开任务详情。

        `tab` 给**页签名**（如「执行日志」）—— 跨页跳转用（项目详情的
        「日志」按钮要直接落到执行日志）。不给则沿用上次停留的页签。
        """
        self.detail_view.load(task_id, tab=tab)
        self.stack.setCurrentWidget(self.detail_view)

    def show_list(self) -> None:
        self.stack.setCurrentWidget(self.list_view)
        self.task_list.refresh()

    def _on_open_origin(self, channel: str, root_ref: str) -> None:
        """从任务来源卡片跳回来源页面；编号不存在时不猜、不造页面。"""
        router = getattr(self.window_ref, "router", None)
        if channel == "workflow" and root_ref:
            if router is not None and router.navigate("workflow"):
                page = router.page("workflow")
                if hasattr(page, "open_run"):
                    page.open_run(root_ref)
                    return
        elif channel == "ai" and root_ref:
            try:
                session = services.chat.session(root_ref)
                if session is not None:
                    if router is not None and router.navigate("ai_assistant"):
                        page = router.page("ai_assistant")
                        if hasattr(page, "open_session"):
                            page.open_session(root_ref)
                            return
                run = services.agent.trace(root_ref)
                if run is not None:
                    if router is not None and router.navigate("agents"):
                        page = router.page("agents")
                        if hasattr(page, "open_run_trace"):
                            page.open_run_trace(root_ref)
                            return
            except CoreUnavailable:
                pass
        self.toast("该来源没有可打开的页面，来源编号已保留在概览卡片中")

    def _on_task_control(self, task_id: str, action: str) -> None:
        """单个控制动作：确认 → 后台 → 如实回话 → 刷新。

        按钮的可用性已经按状态过滤过，但**不构成放行** —— 最终裁决在
        后台状态机（比如任务状态刚被别处改掉，后台会拒绝并说明）。
        「开始执行」会让软件真实对外发包，必须先确认。
        """
        message = _CONFIRM_MESSAGES.get(action)
        if message is not None and not self._confirm(
            f"确定{action}该任务吗？", message
        ):
            return

        result = services.task.control(task_id=task_id, action=action)
        if not result.ok:
            self.toast(result.message, icon="alert-triangle")
            return

        self.toast(result.message, icon="check-circle")
        self._refresh_task(task_id)

        # 重试 / 重新执行派生了新任务：直接跳过去，省得在列表里找
        derived = result.data.get("derived_task_id")
        if derived:
            self.open_task(derived)

    def _on_approval_decision(self, approval_id: str, approve: bool) -> None:
        if not approval_id:
            self.toast("缺少审批单编号", icon="alert-triangle")
            return
        result = services.task.decide_approval(
            approval_id=approval_id, approve=approve,
            reason="界面审批" if approve else "界面拒绝",
        )
        if not result.ok:
            self.toast(result.message, icon="alert-triangle")
            return
        self.toast(result.message, icon="check-circle")
        cur = self.detail_view.current_task_id()
        self.task_list.refresh()
        if cur and self.stack.currentWidget() is self.detail_view:
            self.detail_view.load(cur)

    def open_baseline_dialog(self, *, project_id: str = "") -> None:
        dialog = AuthorizationBaselineDialog(
            self.window_ref, project_id=project_id,
        )
        dialog.changed.connect(self._on_baseline_changed)
        dialog.exec()

    def _on_baseline_changed(self) -> None:
        self.task_list.refresh()
        cur = self.detail_view.current_task_id()
        if cur and self.stack.currentWidget() is self.detail_view:
            self.detail_view.load(cur)

    def open_plan_dialog(self, *, project_id: str = "") -> None:
        dialog = ExecutionPlanDialog(self.window_ref, project_id=project_id)
        dialog.changed.connect(self._on_plan_changed)
        dialog.exec()

    def _on_plan_changed(self) -> None:
        self.task_list.refresh()
        cur = self.detail_view.current_task_id()
        if cur and self.stack.currentWidget() is self.detail_view:
            self.detail_view.load(cur)

    def _on_batch_control(self, action: str) -> None:
        """批量控制：逐条发指令（后台没有批量指令），结果如实汇总。"""
        ids = self.task_list.selected_task_ids()
        if not ids:
            self.toast("请先勾选任务（按住 Ctrl 可多选）", icon="alert-triangle")
            return
        message = _CONFIRM_MESSAGES.get(action)
        if message is not None and not self._confirm(
            f"确定对选中的 {len(ids)} 个任务执行「{action}」吗？",
            message + " 只有当前状态允许该操作的任务会成功，其余会如实报告失败原因。",
        ):
            return

        ok_count = 0
        failed: list[str] = []
        for tid in ids:
            result = services.task.control(task_id=tid, action=action)
            if result.ok:
                ok_count += 1
            else:
                failed.append(result.message)
        if failed:
            self.toast(
                f"成功 {ok_count}/{len(ids)} 条；失败：{'；'.join(failed)}",
                icon="alert-triangle",
            )
        else:
            self.toast(f"已对 {ok_count} 个任务执行「{action}」", icon="check-circle")
        self.task_list.refresh()

    def on_core_events(self) -> None:
        """核心事件流说"有变化" → 刷新列表与正在看的详情。

        取代了先前的 1.5 秒轮询（P0-4 的临时实现，见 2026-09-19 事件流批次）：
        事件驱动只在真有变化时取数，没有任务在跑时零开销。

        ⚠️ 2026-09-21 起事件源从 `WatchTasks`（只管任务）改成**全量事件流**
        （`SubscribeEvents`，见 `app/ui/events.py`）。所以这里**不再假设
        "来了事件就是任务变了"** —— 但刷新本身仍然是安全的：这里只重取
        任务列表与当前详情，一次 RPC，且只在**本页可见**时做。
        """
        if not self.isVisible():
            return
        self._refresh_timer.start()

    def _refresh_from_core(self) -> None:
        if not self.isVisible():
            return
        self.task_list.refresh()
        cur = self.detail_view.current_task_id()
        if not (cur and self.stack.currentWidget() is self.detail_view):
            return
        # ★ 2026-10-26「实时输出」批：**停在「执行日志」页签**且任务还在跑时，
        # 只增量取日志、不整页重载 —— 整页重载会重建日志框（滚动位置回到顶部，
        # 每 1.5 秒被弹一次），而且要把全量结果与全量日志再搬一遍。
        # 其他页签（概览 / 输出 / 错误）照旧整页重载：那几块的内容（进度、状态、
        # 产出）只有重载才更新，为了追日志跳过它等于让进度条冻住。
        if (self.task_list.status_of(cur) == "运行中"
                and self.detail_view.is_running()
                and self.detail_view.on_logs_tab()):
            self.detail_view.follow_logs()
            return
        self.detail_view.load(cur)

    # -----------------------------------------------------------------
    def _confirm(self, title: str, message: str) -> bool:
        dialog = ConfirmDialog(title, message, parent=self.window_ref)
        return bool(dialog.exec())

    def _refresh_task(self, task_id: str) -> None:
        """列表必刷；详情若正显示这条任务也重载（按钮亮灭跟着新状态走）。"""
        self.task_list.refresh()
        if self.detail_view.current_task_id() == task_id:
            self.detail_view.load(task_id)

    def set_tab(self, _index: int) -> None:
        """任务中心没有页面级 Tab。"""

    def on_enter(self) -> None:
        if self.stack.currentWidget() is self.list_view:
            self.task_list.refresh()
