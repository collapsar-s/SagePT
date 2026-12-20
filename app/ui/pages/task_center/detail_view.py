"""任务中心 · 任务详情视图。

内部 Tab：概览 / 执行日志 / 输出结果 / 错误信息。
任务控制（取消 / 重试等）按任务状态决定可用性——「暂停 / 恢复」已撤（★ 2026-10-25 任务调度与控制批：后台是幽灵动作，急停由取消承担）。
"""

from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ...widgets.badge import StatusBadge
from ...widgets.base import IconBox, stretch_spacer
from ...widgets.button import GhostButton, SecondaryButton
from ...widgets.empty_state import EmptyState
from ...components.card import Card
from ...components.code_block import CodeBlock
from ...components.descriptions import Descriptions
from ...components.log_view import LogView
from ...components.page import ScrollPane
from ...widgets.tabs import Tabs
from ....services import services
from ....infrastructure.providers.specs.tasks import (
    STATUS_TONE,
    TYPE_ICON,
    available_actions,
    log_line_tone,
)
from ...theme import tokens

TAB_TITLES = ["概览", "执行日志", "输出结果", "错误信息"]

#: 日志跟随最多在界面上保留多少行（★ 2026-10-26「实时输出」批）。
#:
#: 为什么要有上限：外挂工具（nmap -v）能往 stdout 刷几万行、全端口扫描也有
#: 上百条进度行。界面把它们全塞进一个富文本表格，滚动与重排都会卡；
#: 而"看最近发生了什么"只需要尾巴。超出部分**如实说明已省略多少行**
#: （完整日志在库里，导出与任务记录读的是全量）。
_KEEP_LOG_ROWS = 5000

_ACTION_ICON = {
    # ⚠️ 「暂停」「恢复」已撤（★ 2026-10-25 任务调度与控制批）。
    "开始执行": "play-circle",
    "取消": "close", "重试": "refresh", "重新执行": "play-circle",
}


def clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


def _meta_pair(label: str, value: str, *, mono: bool = False) -> QWidget:
    """元信息的一段：「浅色小标签 + 正文值」。

    为什么不把四段拼成一个字符串：36 位的任务编号会把后面三段挤到视线之外，
    读者得自己在一长串里找分隔点。拆成"标签 + 值"之后，扫一眼就知道
    每一段是什么。
    """
    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(5)

    tag = QLabel(label)
    tag.setObjectName("DetailMetaLabel")
    lay.addWidget(tag, 0, Qt.AlignmentFlag.AlignVCenter)

    text = QLabel(value)
    text.setObjectName("DetailCode" if mono else "DetailMeta")
    lay.addWidget(text, 0, Qt.AlignmentFlag.AlignVCenter)
    return box


def _meta_sep() -> QLabel:
    sep = QLabel("·")
    sep.setObjectName("DetailMetaSep")
    return sep


class TaskDetailView(ScrollPane):
    """单个任务的详情。"""

    backRequested = pyqtSignal()
    actionRequested = pyqtSignal(str, str)  # task_id, action

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(margins=(0, 0, 0, 0), parent=parent)
        self.window_ref = window
        self._detail: dict[str, Any] | None = None
        self._tab_index = 0
        # ---- 日志跟随状态（★ 2026-10-26「实时输出」批）----
        self._log_view: LogView | None = None
        #: "following" 运行中在追 / "disconnected" core 断了 / "done" 任务已结束
        self._follow_state = "done"
        #: 已经拿到的最大 seq（增量取的分界；重载详情时从已加载的日志里取）
        self._last_seq = 0
        #: 界面上省略掉的最早行数（超过 _KEEP_LOG_ROWS 时才有）
        self._omitted_rows = 0
        self._log_summary: QLabel | None = None
        self._follow_label: QLabel | None = None
        self._builders: list[Callable[[], list[QWidget]]] = [
            self._tab_overview,
            self._tab_logs,
            self._tab_output,
            self._tab_error,
        ]
        self._build()

    # -----------------------------------------------------------------
    def _build(self) -> None:
        self.add(self._build_header())
        self.tabs = Tabs(TAB_TITLES, current=0)
        self.tabs.changed.connect(self._render_tab)
        self.add(self.tabs)

        self._body = QWidget()
        self._body_lay = QVBoxLayout(self._body)
        self._body_lay.setContentsMargins(0, 0, 0, 0)
        self._body_lay.setSpacing(16)
        self.add(self._body, 1)

    def _build_header(self) -> QWidget:
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        back = GhostButton("返回任务列表", icon="chevron-left")
        back.clicked.connect(self.backRequested.emit)
        lay.addWidget(back, 0, Qt.AlignmentFlag.AlignTop)

        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 2, 0, 0)
        text_box.setSpacing(6)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(10)
        self._title = QLabel("—")
        self._title.setObjectName("DetailTitle")
        title_row.addWidget(self._title, 0, Qt.AlignmentFlag.AlignVCenter)
        self._badges = QWidget()
        self._badges_lay = QHBoxLayout(self._badges)
        self._badges_lay.setContentsMargins(0, 0, 0, 0)
        self._badges_lay.setSpacing(6)
        title_row.addWidget(self._badges, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addWidget(stretch_spacer())
        text_box.addLayout(title_row)

        self._meta_row = QWidget()
        self._meta_lay = QHBoxLayout(self._meta_row)
        self._meta_lay.setContentsMargins(0, 0, 0, 0)
        self._meta_lay.setSpacing(10)
        text_box.addWidget(self._meta_row)
        lay.addLayout(text_box, 1)

        # 任务控制：按状态决定可用性
        self._actions_box = QWidget()
        self._actions_lay = QHBoxLayout(self._actions_box)
        self._actions_lay.setContentsMargins(0, 2, 0, 0)
        self._actions_lay.setSpacing(8)
        lay.addWidget(self._actions_box, 0, Qt.AlignmentFlag.AlignTop)
        return box

    def _rebuild_actions(self, task: dict[str, Any]) -> None:
        while self._actions_lay.count():
            item = self._actions_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

        actions = available_actions(task["status"])
        for action in actions:
            primary = action in ("重试", "重新执行")
            btn = SecondaryButton(action, icon=_ACTION_ICON.get(action))
            if primary:
                btn.setProperty("role", "primary")
                btn.style().unpolish(btn)
                btn.style().polish(btn)
            btn.clicked.connect(
                lambda _=False, a=action, t=task["id"]: self.actionRequested.emit(t, a)
            )
            self._actions_lay.addWidget(btn)

        if not actions:
            hint = QLabel("该状态下暂无可用操作")
            hint.setObjectName("DetailMeta")
            self._actions_lay.addWidget(hint)

    # -----------------------------------------------------------------
    def _rebuild_meta(self, task: dict[str, Any]) -> None:
        """标题下方那行元信息。

        编号只显示前 8 位（够用来口头指认），**完整编号挂在悬停提示和复制按钮上** ——
        36 位全量摊在标题下面，等于把后面三段信息挤出视线，而真正要复制编号时
        反而要小心框选。
        """
        clear_layout(self._meta_lay)
        full_id = str(task["id"])
        self._meta_lay.addWidget(_meta_pair("编号", full_id[:8], mono=True))
        self._meta_lay.addWidget(_meta_pair("类型", str(task["type"])))
        self._meta_lay.addWidget(_meta_pair("项目", str(task["project"])))
        self._meta_lay.addWidget(_meta_pair("来源", str(task["source"])))

        copy_btn = GhostButton("复制编号", icon="copy")
        copy_btn.setProperty("size", "sm")
        copy_btn.setToolTip(full_id)
        copy_btn.clicked.connect(lambda _=False, tid=full_id: self._copy_task_id(tid))
        self._meta_lay.addWidget(copy_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self._meta_lay.addWidget(stretch_spacer())

    def _copy_task_id(self, task_id: str) -> None:
        from PyQt6.QtWidgets import QApplication

        QApplication.clipboard().setText(task_id)
        self._notify("已复制任务编号")

    # -----------------------------------------------------------------
    def load(self, task_id: str, *, tab: str | None = None) -> None:
        """装载一条任务。

        `tab` 给**页签名**（见 `TAB_TITLES`，如「执行日志」）：跨页跳转时
        指定落到哪个页签。用名字而不是下标 —— 写死的数字会在页签增删时
        静默失效（`Tabs.set_current` 越界只 return，不报错）。
        不给（None）则沿用上次停留的页签（刷新场景用，别把人的位置挪走）。
        """
        detail = services.task.detail(task_id)
        if detail is None:
            self._notify(f"未找到任务 {task_id}")
            return
        self._detail = detail
        task = detail["task"]

        # 日志跟随的起点（★ 2026-10-26）：以**已经取到的**最大 seq 为分界，
        # 之后只取比它新的行。状态按任务状态定：跑着才跟随。
        loaded_logs = detail.get("logs") or []
        self._last_seq = int(loaded_logs[-1]["seq"]) if loaded_logs else 0
        self._follow_state = "following" if task["status"] == "运行中" else "done"
        self._omitted_rows = 0
        self._follow_label = None
        self._log_summary = None

        self._title.setText(task["name"])
        self._rebuild_meta(task)
        while self._badges_lay.count():
            item = self._badges_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._badges_lay.addWidget(StatusBadge(
            task["status"], tone_name=STATUS_TONE.get(task["status"], "neutral")
        ))
        self._rebuild_actions(task)

        if tab in TAB_TITLES:
            self._tab_index = TAB_TITLES.index(tab)
        self.tabs.set_current(self._tab_index)
        self._render_tab(self._tab_index)
        self.scroll_to_top()

    def _render_tab(self, index: int) -> None:
        self._tab_index = index
        clear_layout(self._body_lay)
        if self._detail is None:
            return
        for widget in self._builders[index]():
            self._body_lay.addWidget(widget)
        # **四个 Tab 都要补底部弹簧。** 漏掉哪个，那个 Tab 的卡片就会吃掉
        # 整页剩余高度 —— 卡片白底被拉成一整屏，而里面只有几行内容，
        # 看起来像"内容丢了"。日志 Tab 此前就漏了（`in (0, 2, 3)`）。
        self._body_lay.addStretch(1)

    def current_task_id(self) -> str:
        """详情当前显示的任务 id（页面层用它判断要不要重载）。"""
        if self._detail is None:
            return ""
        return (self._detail.get("task") or {}).get("id", "")

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)

    # -----------------------------------------------------------------
    # 各 Tab
    # -----------------------------------------------------------------
    def _tab_overview(self) -> list[QWidget]:
        detail = self._detail or {}
        task = detail["task"]

        progress = Card(title="执行进度", icon="activity",
                        icon_color=tokens.PALETTE["primary"], spacing=12)
        row = QWidget()
        row_lay = QHBoxLayout(row)
        row_lay.setContentsMargins(0, 0, 0, 0)
        row_lay.setSpacing(12)
        row_lay.addWidget(
            IconBox(TYPE_ICON.get(task["type"], "tasks"), tokens.PALETTE["primary"],
                    tokens.PALETTE["primary_soft"], size=32, icon_size=16,
                    radius=tokens.RADIUS["lg"]),
            0, Qt.AlignmentFlag.AlignVCenter,
        )
        info = QVBoxLayout()
        info.setContentsMargins(0, 0, 0, 0)
        info.setSpacing(3)
        value = QLabel(f"{task['progress']}%")
        value.setObjectName("TaskProgressValue")
        info.addWidget(value)
        meta = QLabel(f"{task['status']}   ·   耗时 {task['cost']}")
        meta.setObjectName("DetailMeta")
        info.addWidget(meta)
        row_lay.addLayout(info, 1)
        row_lay.addWidget(StatusBadge(
            task["status"], tone_name=STATUS_TONE.get(task["status"], "neutral")
        ), 0, Qt.AlignmentFlag.AlignVCenter)
        progress.add(row)

        params = Card(title="任务参数", icon="list",
                      icon_color=tokens.PALETTE["primary"], spacing=14)
        params.add(Descriptions(
            [(item["label"], item["value"]) for item in detail["params"]],
            columns=3,
        ))
        return [progress, params]

    def _tab_logs(self) -> list[QWidget]:
        detail = self._detail or {}
        task = detail["task"]
        running = task["status"] == "运行中"
        card = Card(
            title="执行日志", icon="terminal",
            icon_color=tokens.PALETTE["primary"],
            subtitle=("执行中 · 新日志会自动追加，不用手动刷新" if running
                      else "日志由核心在执行过程中写入，界面只做展示"),
            spacing=12,
        )
        logs = detail["logs"]

        # ★ 2026-10-26「实时输出」批：运行中**不再**显示"日志将在执行完成后显示"。
        # 那句话在改造前是实话（整段日志确实要等收尾才落库），现在是假话 ——
        # 核心边跑边落库，界面跟着事件增量取。所以：运行中就摆一个（可能是空的）
        # 日志框 + 状态条，让人看着它一行行长出来。
        if logs or running:
            summary = QLabel(f"共 {len(logs)} 行")
            summary.setObjectName("CardAction")
            card.header.add_extra(summary)
            self._log_summary = summary

            self._log_view = None
            if running:
                card.add(self._build_follow_bar())
            view = LogView(logs, tone_of=log_line_tone,
                           max_height=380, keep_rows=_KEEP_LOG_ROWS)
            card.add(view)
            self._log_view = view
            if running:
                view.scroll_to_bottom()
            return [card]

        self._log_view = None
        if task["status"] == "等待中":
            # 这里曾经写的是「后端尚未接入；当前任务也不会真的执行」——
            # 执行器七批早已全部落地，那是**假话**：使用者会被吓住，
            # 以为点了没用。空的真实原因只有一个 —— 还没点「开始执行」。
            card.add(EmptyState(
                icon="terminal",
                title="任务还没开始执行",
                description="点「开始执行」后，执行过程会一行行记在这里。",
            ))
        else:
            # 跑过了但没有日志行：如实说，不编原因
            card.add(EmptyState(
                icon="terminal",
                title="本次执行没有日志",
                description="这次执行没有产生日志内容。",
            ))
        return [card]

    # -----------------------------------------------------------------
    # 日志跟随（★ 2026-10-26「实时输出」批）
    # -----------------------------------------------------------------
    def _build_follow_bar(self) -> QWidget:
        """日志卡顶部那条「跟随状态」：跟随中 / 已断开 / 已结束。

        为什么要摆一条显式的状态，而不是安静地追：
        **核心断开**时会取不到新日志，如果什么都不说，界面就停在一段半截日志上，
        看起来像"任务卡住了"——那正是本项目最忌的"看起来正常"。
        """
        bar = QWidget()
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self._follow_label = QLabel()
        self._follow_label.setObjectName("DetailMeta")
        lay.addWidget(self._follow_label, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(stretch_spacer())
        self._paint_follow_state()
        return bar

    def _paint_follow_state(self) -> None:
        label = getattr(self, "_follow_label", None)
        if label is None:
            return
        # 这条状态条**只在运行中渲染**（任务结束后整页重载，显示的是完整日志，
        # 不需要"是否还在跟随"这句话）。所以这里只有两种文案。
        if self._follow_state == "disconnected":
            label.setText("已断开 · 停止跟随（核心连不上，下面的日志可能不是最新的）")
            return
        text = "跟随中 · 有新日志会自动追加"
        if self._omitted_rows > 0:
            text += f"（已在界面上省略最早的 {self._omitted_rows} 行）"
        label.setText(text)

    def _set_follow_state(self, state: str) -> None:
        if state == self._follow_state:
            return
        self._follow_state = state
        self._paint_follow_state()

    def is_running(self) -> bool:
        """详情当前这条任务是不是还在跑（页面层据此决定"跟随"还是"整页重载"）。"""
        return self._follow_state == "following"

    def on_logs_tab(self) -> bool:
        """当前停的是不是「执行日志」页签。

        ⚠️ 跟随只在这个页签上生效（★ 2026-10-26）：停在「概览」时人要的是
        进度与状态，那两样只在**整页重载**里更新；为了追日志而跳过重载，
        会让概览的进度条冻在打开那一刻 —— 又是"看起来正常"的坑。
        """
        return self._tab_index == 1

    def follow_logs(self) -> bool:
        """取一段新日志并追加。返回 True = 真的追加了行。

        三态（与 `ApiProvider.task_logs` 一一对应）：
        · 有新行 → 追加并把断开状态复位；
        · 空列表 → 没有新行，**什么都不做**（不是故障）；
        · `None` → 连不上，状态翻成"已断开 · 停止跟随"并停止。
        """
        task_id = self.current_task_id()
        if not task_id or self._follow_state != "following":
            return False
        rows = services.task.logs(task_id, after_seq=self._last_seq)
        if rows is None:
            self._set_follow_state("disconnected")
            return False
        if not rows:
            return False

        self._detail.setdefault("logs", []).extend(rows)
        self._last_seq = int(rows[-1]["seq"])
        if self._log_view is not None:
            self._log_view.append_rows(rows)
            self._log_view.scroll_to_bottom()
            self._omitted_rows = self._log_view.omitted_rows()
        if isinstance(getattr(self, "_log_summary", None), QLabel):
            self._log_summary.setText(f"共 {len(self._detail.get('logs') or [])} 行")
        self._paint_follow_state()
        return True


    def _tab_output(self) -> list[QWidget]:
        detail = self._detail or {}
        card = Card(title="输出结果", icon="layers",
                    icon_color=tokens.PALETTE["primary"],
                    subtitle="结构化输出，已按类型解析后写入资产 / 漏洞 / 任务记录",
                    spacing=12)
        if not detail["output"]:
            status = detail["task"]["status"]
            if status == "运行中":
                card.add(EmptyState(
                    icon="layers",
                    title="执行中",
                    description="任务正在执行，结果将在执行完成后显示。",
                ))
            elif status == "等待中":
                # 「原始输出 → 解析 → 标准化」这条管道**已经落地**：
                # 取数走 GetTaskOutput 的 output（api_provider），任务跑完就有内容。
                # 曾经这里说"后台还没有这条管道" —— 过期话，已改。
                card.add(EmptyState(
                    icon="layers",
                    title="任务还没开始执行",
                    description="点「开始执行」后，扫到的结果会记在这里。",
                ))
            else:
                card.add(EmptyState(
                    icon="layers",
                    title="本次执行没有产出",
                    description="这次执行没有产生可展示的结果。",
                ))
            return [card]
        body = QLabel("\n".join(f"·  {line}" for line in detail["output"]))
        body.setObjectName("DescValue")
        body.setWordWrap(True)
        card.add(body)

        note = QLabel(
            "原始输出 → Parser → 标准化数据 → 资产 / 漏洞 / 证据，GUI 不参与解析。"
        )
        note.setObjectName("SettingDesc")
        note.setWordWrap(True)
        card.add(note)
        return [card]

    def _tab_error(self) -> list[QWidget]:
        detail = self._detail or {}
        error = detail["error"]

        if error is None:
            card = Card(title="错误信息", icon="check-circle",
                        icon_color=tokens.PALETTE["success"], spacing=12)
            ok = QLabel("该任务没有错误信息。")
            ok.setObjectName("DescValue")
            card.add(ok)
            return [card]

        card = Card(title="错误信息", icon="alert-triangle",
                    icon_color=tokens.PALETTE["danger"], spacing=14)
        card.add(Descriptions([
            ("错误码", error["code"]),
            ("错误信息", error["message"]),
            ("处理策略", "fail-closed：检查失败一律按拒绝处理"),
        ], columns=2))
        card.add(CodeBlock(error["detail"], title="详细说明", height=90, wrap=True))
        return [card]

    # -----------------------------------------------------------------
    def on_enter(self) -> None:
        self.scroll_to_top()
