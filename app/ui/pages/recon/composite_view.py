"""信息探测 · 综合探测 —— 预置流程的发起与运行记录。

对应设计方案 §5.6 的"综合扫描工作流"：把"对目标做一轮综合探测"固化成
一条**预置工作流**（定义唯一出处 = `specs/composite.py`），本页签负责两件事：

1. **发起**：填目标 → 一键运行（预置流程 get-or-create，见
   `services.workflow.ensure_preset`）；
2. **看结果**：这条流程的执行记录 —— **复用**工作流的运行记录与逐节点明细
   （详情跳到工作流页的 `_on_run_detail`），**不另做一套"第二次实现"**：
   同一次运行在工作流页签与本页签都能看到，是同一份数据的两个入口。
"""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ...widgets.badge import make_badge_spec
from ...widgets.base import stretch_spacer
from ...widgets.button import PrimaryButton, SecondaryButton
from ...components.card import Card, CardHeader
from ...components.table import Column
from ...components.table_page import TablePage
from ...widgets.inputs import TextInput
from ....infrastructure.providers import backend as backend_state
from ....services import services
from ....services.session import ALL_PROJECTS
from ....infrastructure.providers.specs.composite import PRESET_NAME
from ....infrastructure.providers.specs.workflows import RUN_STATUS_TONE
from ...theme import tokens


class _PresetRunsView(TablePage):
    """预置流程的执行记录（**只看这一条流程的**，按 workflow_id 下推过滤）。"""

    EXPORT_COLUMNS = [
        ("id", "执行编号"),
        ("status", "状态"),
        ("progress", "进度"),
        ("started", "开始时间"),
        ("cost", "耗时"),
    ]
    EXPORT_TITLE = "综合探测执行记录"

    detailRequested = pyqtSignal(str)

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window
        self._preset_id = ""
        export_btn = SecondaryButton("导出记录", icon="download")
        super().__init__(
            self._columns(),
            stat_specs=self._stats(),
            placeholder="搜索执行编号...",
            search_width=200,
            buttons=[export_btn],
            row_height=48,
            parent=parent,
        )
        self.filterChanged.connect(self.refresh)
        self.actionTriggered.connect(self._on_action)
        export_btn.clicked.connect(lambda: self.export_filtered(self._notify))
        self.refresh()

    @staticmethod
    def _columns() -> list[Column]:
        # 与工作流页的执行记录**同款但更短**：这里不需要"工作流"列
        # （全是同一条流程）与"触发方式"列（全是手动）—— 列是给"有变化的
        # 信息"留的，恒定值占了宽度反而稀释重点。
        return [
            Column("id", "执行编号", kind="icon_text", stretch=True),
            Column("status", "状态", kind="badge", width=100),
            Column("progress", "进度", kind="muted", width=96, align="center"),
            Column("started", "开始时间", kind="muted", width=160),
            Column("cost", "耗时", kind="muted", width=100),
            Column("actions", "操作", kind="actions", width=76, actions=["详情"]),
        ]

    def set_preset(self, workflow_id: str) -> None:
        self._preset_id = workflow_id

    def _stats(self) -> list[dict[str, Any]]:
        runs = self._runs()
        counts: dict[str, int] = {}
        for row in runs:
            counts[row["status"]] = counts.get(row["status"], 0) + 1
        return [
            {"label": "已跑次数", "value": str(len(runs)), "icon": "play-circle",
             "tone": "primary"},
            {"label": "运行中", "value": str(counts.get("运行中", 0)), "icon": "refresh",
             "tone": "info"},
            {"label": "已完成", "value": str(counts.get("已完成", 0)), "icon": "check-circle",
             "tone": "success"},
            {"label": "失败 / 取消", "value": str(
                counts.get("失败", 0) + counts.get("已取消", 0)), "icon": "x-circle",
             "tone": "danger"},
        ]

    def _runs(self) -> list[dict[str, Any]]:
        """这条预置流程的执行记录。流程还没建（id 空）时**不发起查询** ——
        查了也是空，还多一次网络往返；界面直接按"没跑过"显示。"""
        if not self._preset_id:
            return []
        return services.workflow.runs(
            keyword=self.search_text(),
            status=self.filter_value("status"),
            workflow_id=self._preset_id,
        )

    def refresh(self) -> None:
        # 空态语义（验收③ 纪律）：核心已连时空列表是**真实状态**，
        # 不是「功能未完成开发」（TablePage 的默认空态文本是那句 —— 不覆盖就会误报）。
        # 两种空各说各的：流程还没建（点开始会自动建）vs 建了还没跑过。
        if backend_state.BACKEND_READY:
            if not self._preset_id:
                self.set_empty_text(
                    "还没有预置流程",
                    "点上方「开始综合探测」，系统会自动创建并运行一次。",
                )
            else:
                self.set_empty_text(
                    "这条流程还没跑过",
                    "填好目标，点上方「开始综合探测」。",
                )
        self.set_stats(self._stats())
        rows = self._runs()
        self.set_rows([{
            "id": {"text": row["id"], "icon": "play-circle",
                   "color": tokens.tone(
                       RUN_STATUS_TONE.get(row["status"], "neutral"))[0]},
            "status": make_badge_spec(
                row["status"], RUN_STATUS_TONE.get(row["status"], "neutral")
            ),
            "progress": row["progress"],
            "started": row["started"],
            "cost": row["cost"],
            "actions": ["详情"],
            "_id": row["id"],
        } for row in rows])

    def _on_action(self, index: int, action: str) -> None:
        row = self.row(index)
        if action == "详情":
            self.detailRequested.emit(row.get("_id", ""))
            return
        self._notify(f"「{row.get('_id', '')}」：这条操作还没有对应动作")

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)


class CompositeView(QWidget):
    """综合探测页签：发起区 + 预置流程的执行记录。"""

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.window_ref = window

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        # ── 发起卡 ────────────────────────────────────────────────────────
        launch = Card()
        launch_lay = QVBoxLayout(launch)
        launch_lay.setContentsMargins(16, 12, 16, 14)
        launch_lay.setSpacing(10)
        launch_lay.addWidget(CardHeader(
            "一键综合探测",
            icon="radar",
            subtitle=f"按预置流程「{PRESET_NAME}」自动执行：端口扫描 → "
                     "有开放端口才继续 → 指纹识别。逐节点留痕，结果在下方执行记录。",
        ))

        form_row = QWidget()
        form = QHBoxLayout(form_row)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(12)
        self._target = TextInput(placeholder="目标（域名 / IP / 网段）")
        self._ports = TextInput(placeholder="端口（如 80,443，留空 = 常用端口）")
        run_btn = PrimaryButton("开始综合探测", icon="play")
        run_btn.clicked.connect(self.run_preset)
        form.addWidget(self._target, 1)
        form.addWidget(self._ports, 1)
        form.addWidget(stretch_spacer())
        form.addWidget(run_btn)
        launch_lay.addWidget(form_row)

        # 项目说明：预置流程也是工作流，"跑一次"要落到某个项目上
        # （工具节点产生的任务挂在项目下）—— 取顶栏当前项目，这里说清楚。
        # ⚠️ 文案**每次刷新时重算**（`_update_project_hint`）：停留在本页期间
        #    顶栏切了项目，这里还写着旧项目的话，与"跑起来落在哪"对不上。
        self._project_hint = self._muted_label("")
        launch_lay.addWidget(self._project_hint)
        lay.addWidget(launch)

        # ── 执行记录 ─────────────────────────────────────────────────────
        self.runs_view = _PresetRunsView(window)
        self.runs_view.detailRequested.connect(self._open_run_detail)
        lay.addWidget(self.runs_view, 1)

        self.refresh()

    # ------------------------------------------------------------------
    def _update_project_hint(self) -> None:
        """把"本次运行属于哪个项目"说清楚（顶栏当前项目的如实转述）。

        「全部项目」或未选择时**如实说不能开始**：综合探测是写入类操作，
        要落到一个具体项目上（核心侧也是这么强制的）——先拦在界面上，
        免得点下去才收到一条底层报错。
        """
        project_now = services.session.current_project()
        if project_now and project_now != ALL_PROJECTS:
            self._project_hint.setText(f"本次运行属于项目「{project_now}」")
        elif project_now == ALL_PROJECTS:
            self._project_hint.setText(
                "当前是「全部项目」视角 —— 综合探测要落到一个具体项目上，"
                "请先在顶栏选择具体项目，否则无法开始")
        else:
            self._project_hint.setText(
                "本次运行还未选定项目 —— 请先在顶栏选择项目，否则无法开始")

    def refresh(self) -> None:
        """页签进入 / 核心事件时刷新。⚠️ 只**查**预置流程在不在，不**建**：
        每次看一眼页面就往库里塞数据，是"越点越脏"的另一种形态；
        创建只发生在使用者真的点「开始综合探测」那一刻。"""
        self._update_project_hint()
        self.runs_view.set_preset(services.workflow.find_preset())
        self.runs_view.refresh()

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)

    def run_preset(self) -> None:
        """一键综合探测（**编排都在这**，无弹窗 —— 端到端可直接驱动）。"""
        target = self._target.text().strip()
        if not target:
            self._notify("请先填写这次探测的目标")
            return
        project_now = services.session.current_project()
        if not project_now or project_now == ALL_PROJECTS:
            # 写入类操作要落到具体项目：核心侧同样会拒（单点强制在核心），
            # 界面这层是"提前少走一趟"+把原因说人话。
            self._notify(
                "请先在顶栏选择一个具体项目"
                + ("（当前是「全部项目」视角）" if project_now == ALL_PROJECTS else "")
            )
            return
        result = services.workflow.run_preset(
            project_name=project_now,
            target=target,
            ports_text=self._ports.text().strip(),
        )
        self._notify(result.message)
        if result.ok:
            self.runs_view.set_preset(services.workflow.find_preset())
            self.runs_view.refresh()

    def _open_run_detail(self, run_id: str) -> None:
        """看逐节点明细：**跳到工作流页**打开同一个详情窗 ——
        与工作流页自己的「详情」是同一条路（`WorkflowPage.open_run`），
        不在本页签再弹一份只能看一半的简化版。"""
        router = getattr(self.window_ref, "router", None)
        navigate = getattr(self.window_ref, "navigate", None)
        if router is None:
            self._notify("没能打开执行记录详情")
            return
        if callable(navigate):
            navigate("workflow")
        else:
            router.navigate("workflow")
        page = router.page("workflow")
        if page is not None and hasattr(page, "open_run"):
            page.open_run(run_id)
            return
        self._notify("没能打开执行记录详情：工作流模块未就绪")

    @staticmethod
    def _muted_label(text: str) -> QWidget:
        label = QLabel(text)
        label.setObjectName("MutedLabel")
        label.setWordWrap(True)
        return label


__all__ = ["CompositeView"]
