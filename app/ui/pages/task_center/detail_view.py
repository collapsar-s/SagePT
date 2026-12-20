"""任务中心 · 任务详情视图。

内部 Tab：概览 / 执行日志 / 输出结果 / 错误信息。
任务控制（取消 / 重试等）按任务状态决定可用性——「暂停 / 恢复」已撤（★ 2026-10-25 任务调度与控制批：后台是幽灵动作，急停由取消承担）。
"""

from __future__ import annotations

import json
from typing import Any, Callable

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ...widgets.badge import StatusBadge
from ...widgets.base import IconBox, stretch_spacer
from ...widgets.button import GhostButton, SecondaryButton
from ...widgets.empty_state import EmptyState
from ...widgets.inputs import Select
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
    taskLinkRequested = pyqtSignal(str)  # task_id
    originLinkRequested = pyqtSignal(str, str)  # channel, root_ref
    approvalDecisionRequested = pyqtSignal(str, bool)  # approval_id, approve
    baselineRequested = pyqtSignal(str)  # project_id（空 = 由页面决定项目）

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
        # 输出按需分页读取：切换任务时清空，同一任务刷新时保留已加载页。
        self._output_task = ""
        self._output_status = ""
        self._output_loaded = False
        self._output_error = ""
        self._output_lines: list[str] = []
        self._output_page = 0
        self._output_shown = 0
        self._output_total = 0
        self._output_has_more = False
        self._attempts: list[dict[str, Any]] = []
        self._compare_left = ""
        self._compare_right = ""
        self._compare_lines: list[str] = []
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
        auth_state = str((task.get("authorization") or {}).get("state") or "")
        blocked_start = {
            "approval_required", "rejected", "revoked", "expired",
            "superseded", "denied",
        }
        if task["status"] == "等待中" and auth_state in blocked_start:
            actions = [a for a in actions if a != "开始执行"]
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
        elif task["status"] == "等待中" and auth_state in blocked_start:
            hint = QLabel("授权待处理：审批通过或更新授权后才能开始")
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
        self._meta_lay.addWidget(_meta_pair(
            "尝试", f"第 {int(task.get('attempt_no') or 1)} 次"))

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
        previous_task = self.current_task_id()
        detail = services.task.detail(task_id)
        if detail is None:
            self._notify(
                f"未能读取任务 {task_id}：任务可能不存在，或核心暂时不可用/仍在运行旧版本"
            )
            return
        new_status = detail["task"]["status"]
        if (
            previous_task != task_id
            or self._output_task != task_id
            or self._output_status != new_status
        ):
            self._output_task = task_id
            self._output_status = new_status
            self._output_loaded = False
            self._output_error = ""
            self._output_lines = []
            self._output_page = 0
            self._output_shown = 0
            self._output_total = 0
            self._output_has_more = False
        self._detail = detail
        task = detail["task"]
        self._attempts = list(detail.get("attempts") or [])
        if previous_task != task_id:
            self._compare_left = ""
            self._compare_right = ""
            self._compare_lines = []
        attempt_ids = [str(item.get("id") or "") for item in self._attempts]
        if len(attempt_ids) >= 2:
            if self._compare_right not in attempt_ids:
                self._compare_right = str(task.get("id") or "")
            current_idx = (
                attempt_ids.index(self._compare_right)
                if self._compare_right in attempt_ids else len(attempt_ids) - 1
            )
            default_left = attempt_ids[current_idx - 1] if current_idx > 0 else attempt_ids[0]
            if self._compare_left not in attempt_ids:
                self._compare_left = default_left
            if self._compare_left == self._compare_right:
                self._compare_left = next(
                    (tid for tid in attempt_ids if tid != self._compare_right),
                    default_left,
                )
        else:
            self._compare_left = ""
            self._compare_right = ""
            self._compare_lines = []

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

    @staticmethod
    def _clip_text(value: Any, limit: int = 180) -> str:
        text = str(value or "").strip()
        return text if len(text) <= limit else text[:limit - 1] + "…"

    @staticmethod
    def _attempt_label(item: dict[str, Any]) -> str:
        return (f"第 {int(item.get('attempt_no') or 1)} 次 · "
                f"{item.get('status') or '未知'} · {item.get('trigger_label') or ''}")

    def _run_compare(self) -> None:
        left_id = str(self._compare_left or "")
        right_id = str(self._compare_right or "")
        if not left_id or not right_id or left_id == right_id:
            self._notify("请选择两条不同的尝试再对比")
            return
        left = (self._detail if self.current_task_id() == left_id
                else services.task.detail(left_id))
        right = (self._detail if self.current_task_id() == right_id
                 else services.task.detail(right_id))
        if left is None or right is None:
            self._notify("读取待对比的尝试失败，可能核心暂时不可用")
            return
        self._compare_lines = self._compare_details(left, right)
        self._render_tab(self._tab_index)

    def _compare_details(
        self, left: dict[str, Any], right: dict[str, Any],
    ) -> list[str]:
        lt, rt = left["task"], right["task"]
        left_no = int(lt.get("attempt_no") or 1)
        right_no = int(rt.get("attempt_no") or 1)

        def pair(label: str, lv: Any, rv: Any) -> str:
            ltext = self._clip_text(lv if lv not in ("", None) else "—")
            rtext = self._clip_text(rv if rv not in ("", None) else "—")
            if ltext == rtext:
                return f"{label}：一致（{ltext}）"
            return (f"{label}：不同\n"
                    f"  第 {left_no} 次：{ltext}\n"
                    f"  第 {right_no} 次：{rtext}")

        left_ports = "、".join(str(p) for p in (lt.get("ports") or [])) or "默认常用端口"
        right_ports = "、".join(str(p) for p in (rt.get("ports") or [])) or "默认常用端口"
        lines = [
            pair("目标", lt.get("target"), rt.get("target")),
            pair("工具", lt.get("executor"), rt.get("executor")),
            pair("端口", left_ports, right_ports),
        ]

        left_hash = str(lt.get("spec_hash") or "")
        right_hash = str(rt.get("spec_hash") or "")
        left_items = {
            str(item.get("key")): str(item.get("value"))
            for item in (left.get("spec_summary") or [])
        }
        right_items = {
            str(item.get("key")): str(item.get("value"))
            for item in (right.get("spec_summary") or [])
        }
        if left_hash and right_hash and left_hash == right_hash:
            lines.append(f"参数摘要：执行语义一致（指纹 {left_hash[:16]}）")
        elif not left_hash or not right_hash:
            lines.append("参数摘要：至少一侧是历史任务，升级前未记录参数指纹")
        else:
            keys = sorted(set(left_items) | set(right_items))
            diffs = []
            for key in keys:
                lv = self._clip_text(left_items.get(key, "未设置"), 100)
                rv = self._clip_text(right_items.get(key, "未设置"), 100)
                if lv != rv:
                    diffs.append(
                        f"  {key}：第 {left_no} 次 {lv}；第 {right_no} 次 {rv}")
            if diffs:
                lines.append("参数摘要：不同\n" + "\n".join(diffs[:8]))
            else:
                lines.append("参数摘要：指纹不同（可见配置摘要一致）")

        left_error = (left.get("error") or {}).get("message") or "无"
        right_error = (right.get("error") or {}).get("message") or "无"
        lines.append(pair("错误", left_error, right_error))
        lines.append(pair(
            "结果摘要",
            left.get("result_summary") or "无",
            right.get("result_summary") or "无",
        ))
        left_auth = (left.get("authorization") or {})
        right_auth = (right.get("authorization") or {})
        lines.append(pair(
            "授权状态",
            left_auth.get("state_label") or "未记录授权依据",
            right_auth.get("state_label") or "未记录授权依据",
        ))
        left_base = (left_auth.get("baseline") or {}).get("version") or "—"
        right_base = (right_auth.get("baseline") or {}).get("version") or "—"
        lines.append(pair("授权基线版本", f"v{left_base}" if left_base != "—" else "—",
                          f"v{right_base}" if right_base != "—" else "—"))
        return lines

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

        origin = detail.get("origin")
        attempt_card = Card(
            title="执行尝试与来源", icon="git-branch",
            icon_color=tokens.PALETTE["primary"], spacing=12,
        )
        attempt_pairs = [
            ("尝试序号", f"第 {int(task.get('attempt_no') or 1)} 次"),
            ("触发方式", str(task.get("trigger_label") or "历史尝试")),
            ("参数指纹", (str(task.get("spec_hash") or "")[:16]
                       if task.get("spec_hash") else "历史任务未记录")),
            ("直接前驱", (str(task.get("previous_task_id") or "")[:8]
                       if task.get("previous_task_id") else "—")),
        ]
        if origin:
            attempt_pairs.extend([
                ("来源通道", str(origin.get("channel_label") or "—")),
                ("来源标签", str(origin.get("label") or "—")),
                ("根对象编号", str(origin.get("root_ref") or "—")),
                ("中间对象编号", str(origin.get("parent_ref") or "—")),
                ("具体条目编号", str(origin.get("item_ref") or "—")),
            ])
        attempt_card.add(Descriptions(attempt_pairs, columns=2))
        if origin:
            channel = str(origin.get("channel") or "")
            root_ref = str(origin.get("root_ref") or "")
            if channel in {"workflow", "ai"} and root_ref:
                open_origin = SecondaryButton("打开来源", icon="chevron-right")
                open_origin.clicked.connect(
                    lambda _=False, ch=channel, ref=root_ref:
                    self.originLinkRequested.emit(ch, ref))
                attempt_card.add(open_origin)
        else:
            unknown = QLabel(
                "历史单次执行：升级前未记录结构化来源，界面不会按目标或时间猜测来源。"
            )
            unknown.setObjectName("SettingDesc")
            unknown.setWordWrap(True)
            attempt_card.add(unknown)

        params = Card(title="任务参数", icon="list",
                      icon_color=tokens.PALETTE["primary"], spacing=14)
        params.add(Descriptions(
            [(item["label"], item["value"]) for item in detail["params"]],
            columns=3,
        ))
        auth_card = self._authorization_card(detail)
        cards = [progress, attempt_card, auth_card, params]

        attempts = detail.get("attempts") or []
        if attempts:
            group_card = Card(
                title="同组尝试", icon="layers",
                icon_color=tokens.PALETTE["primary"], spacing=10,
            )
            for item in attempts:
                row_box = QWidget()
                row_lay = QHBoxLayout(row_box)
                row_lay.setContentsMargins(0, 0, 0, 0)
                row_lay.setSpacing(8)
                text_box = QVBoxLayout()
                text_box.setContentsMargins(0, 0, 0, 0)
                text_box.setSpacing(2)
                title = QLabel(
                    f"第 {int(item.get('attempt_no') or 1)} 次 · "
                    f"{item.get('trigger_label') or '历史尝试'} · "
                    f"{item.get('status') or '未知'} · {item.get('created_at') or '—'}"
                )
                title.setObjectName("DescValue")
                text_box.addWidget(title)
                detail_bits = []
                if item.get("spec_hash"):
                    detail_bits.append(f"参数指纹 {str(item['spec_hash'])[:12]}")
                detail_bits.append(
                    str(item.get("error_text") or item.get("result_summary") or "无结果摘要")
                )
                note = " · ".join(detail_bits)
                if note:
                    sub = QLabel(self._clip_text(note, 140))
                    sub.setObjectName("DetailMeta")
                    text_box.addWidget(sub)
                row_lay.addLayout(text_box, 1)
                if str(item.get("id") or "") == str(task.get("id") or ""):
                    current = QLabel("当前")
                    current.setObjectName("CardAction")
                    row_lay.addWidget(current, 0, Qt.AlignmentFlag.AlignVCenter)
                else:
                    view_btn = SecondaryButton("查看", icon="chevron-right")
                    view_btn.clicked.connect(
                        lambda _=False, tid=str(item.get("id") or ""):
                        self.taskLinkRequested.emit(tid))
                    row_lay.addWidget(view_btn, 0, Qt.AlignmentFlag.AlignVCenter)
                group_card.add(row_box)
            cards.append(group_card)

        if len(attempts) >= 2:
            compare_card = Card(
                title="尝试对比", icon="git-merge",
                icon_color=tokens.PALETTE["primary"], spacing=10,
            )
            controls = QWidget()
            control_lay = QHBoxLayout(controls)
            control_lay.setContentsMargins(0, 0, 0, 0)
            control_lay.setSpacing(8)
            left_select = Select(variant="filled", width=190)
            right_select = Select(variant="filled", width=190)
            for item in attempts:
                label = self._attempt_label(item)
                tid = str(item.get("id") or "")
                left_select.addItem(label, tid)
                right_select.addItem(label, tid)
            for select, wanted in (
                (left_select, self._compare_left),
                (right_select, self._compare_right),
            ):
                index = select.findData(wanted)
                if index >= 0:
                    select.setCurrentIndex(index)
            left_select.currentIndexChanged.connect(
                lambda idx, widget=left_select: setattr(
                    self, "_compare_left", str(widget.itemData(idx) or "")))
            right_select.currentIndexChanged.connect(
                lambda idx, widget=right_select: setattr(
                    self, "_compare_right", str(widget.itemData(idx) or "")))
            control_lay.addWidget(left_select)
            vs = QLabel("对比")
            vs.setObjectName("DetailMeta")
            control_lay.addWidget(vs)
            control_lay.addWidget(right_select)
            run_btn = SecondaryButton("开始对比")
            run_btn.clicked.connect(self._run_compare)
            control_lay.addWidget(run_btn)
            control_lay.addWidget(stretch_spacer())
            compare_card.add(controls)
            if self._compare_lines:
                result = QLabel("\n".join(self._compare_lines))
                result.setObjectName("DescValue")
                result.setWordWrap(True)
                compare_card.add(result)
            else:
                hint = QLabel("选择两次尝试后点「开始对比」，只显示脱敏后的参数摘要。")
                hint.setObjectName("SettingDesc")
                hint.setWordWrap(True)
                compare_card.add(hint)
            cards.append(compare_card)

        transitions = detail.get("transitions") or []
        if transitions:
            timeline = Card(
                title="状态时间线", icon="clock",
                icon_color=tokens.PALETTE["primary"], spacing=12,
            )
            labels = {
                "created": "创建",
                "status_changed": "状态变化",
                "finalized": "执行收尾",
                "startup_interrupted": "启动清理",
            }
            lines = []
            for item in transitions:
                if item["from"]:
                    change = f"{item['from']} → {item['to']}"
                else:
                    change = f"新建为「{item['to']}」"
                event = labels.get(item["event"], item["event"])
                when = item["time"] or "时间未知"
                lines.append(f"{when}   {event}：{change}")
            body = QLabel("\n".join(lines))
            body.setObjectName("DescValue")
            body.setWordWrap(True)
            timeline.add(body)
            cards.append(timeline)
        elif detail.get("timeline_unavailable"):
            timeline = Card(
                title="状态时间线", icon="clock",
                icon_color=tokens.PALETTE["warning"], spacing=10,
            )
            note = QLabel(
                "当前连接的核心版本暂不支持状态时间线；任务本体、日志和错误信息仍可查看。"
                "请更新并重启核心后再次打开。"
            )
            note.setObjectName("SettingDesc")
            note.setWordWrap(True)
            timeline.add(note)
            cards.append(timeline)
        return cards

    def _authorization_card(self, detail: dict[str, Any]) -> Card:
        """授权与审批卡：展示当前授权事实，待审批时可在这里通过 / 拒绝。"""
        task = detail["task"]
        auth = detail.get("authorization") or {}
        card = Card(
            title="授权与审批", icon="shield-check",
            icon_color=tokens.PALETTE["primary"], spacing=12,
        )
        if not auth.get("supported", True):
            head = QWidget()
            head_lay = QHBoxLayout(head)
            head_lay.setContentsMargins(0, 0, 0, 0)
            head_lay.addWidget(StatusBadge("未记录授权依据", tone_name="neutral"))
            head_lay.addWidget(stretch_spacer())
            card.add(head)
            note = QLabel(
                str(auth.get("reason")
                    or "当前核心版本不支持授权与审批能力，无法确认该任务是否已授权。")
            )
            note.setObjectName("SettingDesc")
            note.setWordWrap(True)
            card.add(note)
            return card

        state = str(auth.get("state") or "unrecorded")
        state_label = str(auth.get("state_label") or "未记录授权依据")
        tone_map = {
            "allowed": "success", "consumed": "success", "approved": "primary",
            "approval_required": "warning", "unrecorded": "neutral",
            "denied": "danger", "rejected": "danger", "expired": "danger",
            "revoked": "danger", "superseded": "danger",
        }
        head = QWidget()
        head_lay = QHBoxLayout(head)
        head_lay.setContentsMargins(0, 0, 0, 0)
        head_lay.setSpacing(8)
        head_lay.addWidget(StatusBadge(
            state_label, tone_name=tone_map.get(state, "neutral")))
        if auth.get("stop_state"):
            stop_tone = {
                "stop_requested": "warning", "stop_confirmed": "neutral",
                "stop_unconfirmed": "danger",
            }.get(str(auth.get("stop_state")), "neutral")
            head_lay.addWidget(StatusBadge(
                str(auth.get("stop_label") or auth.get("stop_state")),
                tone_name=stop_tone,
            ))
        head_lay.addWidget(stretch_spacer())
        card.add(head)

        decision = auth.get("decision") or {}
        approval = auth.get("approval") or {}
        baseline = auth.get("baseline") or {}
        current = auth.get("current_baseline") or {}
        plan = auth.get("plan") or {}
        plan_step = auth.get("plan_step") or {}
        task_plan = task.get("plan") or {}
        pairs: list[tuple[str, str]] = []
        if current:
            pairs.append((
                "当前有效基线",
                f"v{int(current.get('version') or 0)} · {current.get('status_label') or ''}",
            ))
        elif state != "unrecorded":
            pairs.append(("当前有效基线", "无（需要配置项目授权基线）"))
        if baseline:
            pairs.append((
                "决定依据基线",
                f"v{int(baseline.get('version') or 0)} · {baseline.get('status_label') or ''}",
            ))
        if plan:
            pairs.append((
                "执行计划",
                f"v{int(plan.get('version') or 0)} · "
                f"{plan.get('title') or plan.get('plan_key') or '—'} · "
                f"{plan.get('status_label') or plan.get('status') or '—'}",
            ))
            pairs.append((
                "计划标识与摘要",
                f"{plan.get('plan_key') or '—'} · "
                f"摘要 {plan.get('content_hash_short') or '—'}",
            ))
            pairs.append((
                "计划绑定基线",
                f"v{int(plan.get('baseline_version') or 0)} · "
                + ("当前有效基线一致" if plan.get("baseline_current")
                   else "已不是当前有效基线"),
            ))
            if plan.get("decided_by") or plan.get("decided_at"):
                pairs.append((
                    "计划审批",
                    f"{plan.get('decided_by') or '—'} · "
                    f"{plan.get('decided_at') or '—'}"
                    + (f" · {plan.get('decision_reason')}"
                       if plan.get("decision_reason") else ""),
                ))
            if plan.get("expires_at"):
                pairs.append(("计划有效期", str(plan.get("expires_at"))))
            if plan_step:
                pairs.extend([
                    (
                        "执行步骤",
                        f"第 {int(plan_step.get('step_no') or 0)} 步 · "
                        f"{plan_step.get('step_key') or '—'} · "
                        f"{plan_step.get('title') or '—'}",
                    ),
                    (
                        "步骤动作与工具",
                        f"{plan_step.get('action_label') or plan_step.get('action') or '—'}"
                        f" · {plan_step.get('tool_label') or plan_step.get('tool_id') or '—'}",
                    ),
                    (
                        "步骤目标与端口",
                        f"{plan_step.get('target') or '—'} · "
                        + ("、".join(str(p) for p in plan_step.get("ports") or [])
                           or "默认端口 / 不限"),
                    ),
                    (
                        "步骤参数摘要",
                        str(plan_step.get("spec_hash") or "—")[:16],
                    ),
                ])
                if plan_step.get("stop_condition"):
                    pairs.append(("步骤停止条件", str(plan_step.get("stop_condition"))))
            if plan.get("invalid_reason"):
                pairs.append(("计划失效原因", str(plan.get("invalid_reason"))))
        elif not auth.get("plan_supported", True):
            pairs.append(("执行计划", "当前核心不支持执行计划能力"))
        elif task_plan:
            pairs.append((
                "执行计划",
                f"v{int(task_plan.get('plan_version_no') or 0)} · "
                f"{task_plan.get('plan_title') or task_plan.get('plan_key') or '—'} · "
                f"{task_plan.get('plan_status_label') or task_plan.get('plan_status') or '—'}",
            ))
            pairs.append(("执行步骤", f"第 {int(task_plan.get('plan_step_no') or 0)} 步 · "
                                     f"{task_plan.get('plan_step_key') or '—'} · "
                                     f"{task_plan.get('plan_step_title') or '—'}"))
        elif state == "unrecorded":
            pairs.append(("执行计划", "未记录计划依据"))
        elif decision:
            pairs.append(("执行计划", "未绑定执行计划（独立任务）"))
        if decision:
            pairs.extend([
                (
                    "授权决定",
                    f"{decision.get('decision_label') or '—'} · "
                    f"{decision.get('action_label') or '—'}"
                    + (f"（{decision.get('reason_code')}）"
                       if decision.get("reason_code") else ""),
                ),
                ("决定原因", str(decision.get("reason_message") or "—")),
                (
                    "绑定尝试",
                    f"第 {int(decision.get('attempt_no') or 1)} 次 · 指纹 "
                    f"{str(decision.get('spec_hash') or '')[:16] or '—'}",
                ),
                (
                    "目标与端口",
                    f"{decision.get('target') or '—'} · "
                    + ("、".join(str(p) for p in decision.get("ports") or [])
                       or "默认端口 / 不限"),
                ),
                ("决定有效期", str(decision.get("expires_at") or "—")),
            ])
        if approval:
            approved_by = str(approval.get("decided_by") or "—")
            pairs.extend([
                (
                    "审批状态",
                    f"{approval.get('status_label') or approval.get('status') or '—'}"
                    + (f" · 审批人 {approved_by}"
                       if approval.get("decided_by") else ""),
                ),
                (
                    "申请与有效期",
                    f"{approval.get('requested_by') or '—'} · "
                    f"{approval.get('expires_at') or '—'} 到期",
                ),
            ])
            if approval.get("decision_reason"):
                pairs.append(("审批说明", str(approval.get("decision_reason"))))
        stop_state = str(auth.get("stop_state") or "")
        if stop_state:
            pairs.append(("停止确认", str(auth.get("stop_label") or stop_state)))
            if auth.get("stop_reason"):
                pairs.append(("停止说明", str(auth.get("stop_reason"))))
            stamps = [
                ("请求时间", auth.get("stop_requested_at")),
                ("确认时间", auth.get("stop_confirmed_at")),
                ("无法确认时间", auth.get("stop_unconfirmed_at")),
            ]
            for label, stamp in stamps:
                if stamp:
                    pairs.append((label, str(stamp)))
        if pairs:
            card.add(Descriptions(pairs, columns=2))

        if state == "unrecorded":
            note = QLabel(
                "未记录授权依据：这是升级前创建的历史任务，核心不会伪造授权或审批记录；"
                "重置授权后重新执行会产生新 Attempt 与新决定。"
            )
            note.setObjectName("SettingDesc")
            note.setWordWrap(True)
            card.add(note)
        if plan and not plan.get("effective_valid"):
            invalid_note = QLabel(
                "执行计划当前不可用于授权："
                + str(plan.get("invalid_reason") or "计划版本状态无效")
                + "。等待中的任务不能启动，运行中的任务只记录停止请求并等待执行器确认；"
                "恢复需要新建计划版本或派生新尝试并重新授权。"
            )
            invalid_note.setObjectName("SettingDesc")
            invalid_note.setWordWrap(True)
            card.add(invalid_note)

        actions = QWidget()
        actions_lay = QHBoxLayout(actions)
        actions_lay.setContentsMargins(0, 0, 0, 0)
        actions_lay.setSpacing(8)
        if (
            approval
            and approval.get("status") == "pending"
            and task.get("status") == "等待中"
        ):
            approve_btn = SecondaryButton("通过", icon="check-circle")
            approve_btn.clicked.connect(
                lambda _=False, aid=str(approval.get("id") or ""):
                self.approvalDecisionRequested.emit(aid, True))
            reject_btn = SecondaryButton("拒绝", icon="x-circle")
            reject_btn.clicked.connect(
                lambda _=False, aid=str(approval.get("id") or ""):
                self.approvalDecisionRequested.emit(aid, False))
            actions_lay.addWidget(approve_btn)
            actions_lay.addWidget(reject_btn)
        if not current:
            cfg_btn = SecondaryButton("配置项目授权基线", icon="shield-check")
            cfg_btn.clicked.connect(
                lambda _=False, pid=str(task.get("project_id") or ""):
                self.baselineRequested.emit(pid))
            actions_lay.addWidget(cfg_btn)
        if actions_lay.count():
            actions_lay.addWidget(stretch_spacer())
            card.add(actions)
            if approval and approval.get("status") == "pending":
                hint = QLabel(
                    "审批通过后任务仍保持等待中，需要再点「开始执行」；"
                    "重试/重新执行会生成新的 Attempt 与新的审批单，旧审批不可复用。"
                )
                hint.setObjectName("SettingDesc")
                hint.setWordWrap(True)
                card.add(hint)
        if plan:
            plan_hint = QLabel(
                "计划版本批准是高层版本审批，不等于本任务已获准执行；"
                "命中人工确认边界的步骤仍需独立审批，且审批绑定当前任务/Attempt。"
            )
            plan_hint.setObjectName("SettingDesc")
            plan_hint.setWordWrap(True)
            card.add(plan_hint)
        return card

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
            summary = QLabel(
                f"已载入 {len(logs)} 行" + ("（继续跟随）" if running else "")
            )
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
        cards = [card]
        if detail["task"]["status"] == "结果待确认":
            card.add(EmptyState(
                icon="clock",
                title="执行已结束，结果待确认",
                description="核心正在完成结果与终态的可靠提交；确认前不会把未持久化的内容显示成完成。",
            ))
            return [card]
        if (
            not self._output_loaded
            and not self._output_error
            and detail["task"]["status"] != "等待中"
        ):
            self._load_output_page(1)

        if self._output_error:
            error_state = EmptyState(
                icon="alert-triangle",
                title="读取输出失败",
                description=self._output_error,
            )
            card.add(error_state)
            retry = SecondaryButton("重试读取")
            retry.clicked.connect(self._retry_output)
            card.add(retry)
            return [card]

        if not self._output_loaded and detail["task"]["status"] == "等待中":
            card.add(EmptyState(
                icon="layers",
                title="任务还没开始执行",
                description="点「开始执行」后，执行结果会记在这里。",
            ))
            return [card]

        if (
            self._output_loaded
            and not self._output_lines
            and not detail.get("result_json")
            and not detail.get("result_summary")
        ):
            status = detail["task"]["status"]
            if status == "运行中":
                card.add(EmptyState(
                    icon="layers",
                    title="执行中",
                    description="任务正在执行，结果将在执行完成后显示。",
                ))
            else:
                card.add(EmptyState(
                    icon="layers",
                    title="本次执行没有产出",
                    description="这次执行没有产生可展示的结果。",
                ))
            return [card]

        lines = list(self._output_lines)
        summary = (detail.get("result_summary") or "").strip()
        if summary and summary not in lines:
            lines.insert(0, summary)
        if lines:
            body = QLabel("\n".join(f"·  {line}" for line in lines))
            body.setObjectName("DescValue")
            body.setWordWrap(True)
            card.add(body)

        structured = self._structured_result_lines(detail.get("result_json") or "")
        if structured:
            structured_card = Card(
                title="结构化结果", icon="file-text",
                icon_color=tokens.PALETTE["primary"], spacing=10,
            )
            result = QLabel("\n".join(structured))
            result.setObjectName("DescValue")
            result.setWordWrap(True)
            structured_card.add(result)
            cards.append(structured_card)

        if self._output_total:
            info = QLabel(
                f"探测结果共 {self._output_total} 条，当前显示 {self._output_shown} 条"
            )
            info.setObjectName("SettingDesc")
            card.add(info)
        if self._output_has_more:
            more = SecondaryButton("加载更多结果")
            more.clicked.connect(self._load_more_output)
            card.add(more)

        note = QLabel(
            "原始输出 → Parser → 标准化数据 → 资产 / 漏洞 / 证据，GUI 不参与解析。"
        )
        note.setObjectName("SettingDesc")
        note.setWordWrap(True)
        card.add(note)
        return cards

    @staticmethod
    def _structured_result_lines(raw: str) -> list[str]:
        if not raw.strip():
            return []
        try:
            value = json.loads(raw)
        except ValueError:
            return ["结果 JSON 无法解析（原始内容仍保存在核心）"]
        if not isinstance(value, dict):
            return [str(value)]
        lines: list[str] = []
        if "status_code" in value:
            lines.append(f"HTTP 状态码：{value['status_code']}")
        if "method" in value:
            lines.append(f"请求方法：{value['method']}")
        if "elapsed_ms" in value:
            lines.append(f"耗时：{value['elapsed_ms']} ms")
        if "content_type" in value:
            lines.append(f"内容类型：{value['content_type']}")
        body = value.get("body")
        if isinstance(body, str) and body:
            preview = body[:4096]
            suffix = "\n…（仅展示前 4096 字符，完整内容由核心保存）" if len(body) > 4096 else ""
            lines.append("响应正文：\n" + preview + suffix)
        if value.get("body_truncated"):
            lines.append("核心已截断超长响应正文")
        if not lines:
            lines.append(json.dumps(value, ensure_ascii=False, indent=2)[:4096])
        return lines

    def _load_output_page(self, page: int) -> bool:
        task_id = self.current_task_id()
        if not task_id:
            return False
        payload = services.task.results(task_id, page=page, page_size=200)
        if payload is None:
            self._output_error = "核心不可用，无法确认本次执行是否产生了结果。"
            return False
        if page == 1:
            self._output_lines = []
            self._output_shown = 0
        self._output_lines.extend(payload.get("lines") or [])
        self._output_page = page
        self._output_loaded = True
        self._output_error = ""
        self._output_shown += int(payload.get("shown") or 0)
        self._output_total = int(payload.get("total") or 0)
        self._output_has_more = bool(payload.get("has_more"))
        return True

    def _load_more_output(self) -> None:
        if not self._output_has_more:
            return
        self._load_output_page(self._output_page + 1)
        self._render_tab(self._tab_index)

    def _retry_output(self) -> None:
        self._output_error = ""
        self._load_output_page(1)
        self._render_tab(self._tab_index)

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
