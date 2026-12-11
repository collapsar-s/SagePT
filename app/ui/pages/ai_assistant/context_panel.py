"""AI 助手 · 右栏当前上下文。

占位接真（2026-09-27）：原来的本地演示行已删 —— 假数据冒充真上下文是
本项目清"假入口"的头号目标。现在三节全是**真账**：

- 「当前项目」：会话服务里选的项目（与 AI 提示词的项目上下文同一口径）；
- 「平台数据」：资产 / 漏洞 / 任务的真实计数（与各页统计卡同一出处），
  点击跳对应页面；
- 「本会话统计」：当前会话逐条累计的输入 / 输出 token 与总花费 ——
  花费只在**每条回复的模型都能对上通道且单价齐全**时折算，
  缺一个就只显 token（不猜账，与对话用量行同一口径）。

未接核心时如实标注"演示数据"，不冒充实时数字。
"""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...widgets.base import IconLabel, stretch_spacer
from ...widgets.button import IconButton
from ....infrastructure.providers.backend import backend_ready
from ....services import services
from ...theme import tokens


class _ContextRow(QFrame):
    """右栏的一行：图标 + 标签 + 值。可点（跳页）也可只读（统计行）。"""

    activated = pyqtSignal(str)

    def __init__(self, item: dict[str, Any], parent: QWidget | None = None):
        super().__init__(parent)
        self._label = item["label"]
        if item.get("page_key"):
            self.setObjectName("ContextRow")
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(10)

        lay.addWidget(IconLabel(item.get("icon", "info"),
                                tokens.PALETTE["primary"], 15), 0,
                      Qt.AlignmentFlag.AlignTop)

        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(2)
        name = QLabel(self._label)
        name.setObjectName("ContextLabel")
        text_box.addWidget(name)
        if item.get("meta"):
            meta = QLabel(item["meta"])
            meta.setObjectName("ContextMeta")
            meta.setWordWrap(True)
            text_box.addWidget(meta)
        lay.addLayout(text_box, 1)

        value = QLabel(str(item.get("value", "")))
        value.setObjectName("ContextValue")
        lay.addWidget(value, 0, Qt.AlignmentFlag.AlignTop)

    def mouseReleaseEvent(self, event):  # noqa: N802
        # 可点行在构建时才设 objectName="ContextRow"（统计行只读不吃点击）
        if (self.objectName() == "ContextRow"
                and event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.activated.emit(self._label)
        super().mouseReleaseEvent(event)


class ContextPanel(QFrame):
    """当前上下文：当前项目 / 平台数据 / 本会话统计（全部真账）。"""

    #: 请求跳转到某个页面（page_key）。
    navigateRequested = pyqtSignal(str)
    collapseRequested = pyqtSignal()

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("ContextPanel")
        self.window_ref = window

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        head = QWidget()
        head.setObjectName("ChatPanelHeader")
        head.setFixedHeight(58)
        head_lay = QHBoxLayout(head)
        head_lay.setContentsMargins(16, 0, 12, 0)
        head_lay.setSpacing(8)
        title = QLabel("当前上下文")
        title.setObjectName("ChatPanelTitle")
        head_lay.addWidget(title)
        head_lay.addWidget(stretch_spacer())
        refresh = IconButton("refresh", size=30, icon_size=15, tooltip="刷新上下文")
        refresh.clicked.connect(self.refresh)
        head_lay.addWidget(refresh)

        collapse_btn = IconButton("chevron-right", size=30, icon_size=15,
                                  tooltip="收起当前上下文")
        collapse_btn.clicked.connect(self.collapseRequested.emit)
        head_lay.addWidget(collapse_btn)
        lay.addWidget(head)

        scroll = QScrollArea()
        scroll.setObjectName("PageScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        body = QWidget()
        self._body_lay = QVBoxLayout(body)
        self._body_lay.setContentsMargins(10, 12, 10, 14)
        self._body_lay.setSpacing(4)
        scroll.setWidget(body)
        lay.addWidget(scroll, 1)

        self.refresh()

    # -----------------------------------------------------------------
    def refresh(self) -> None:
        """重读全部三节（进页面 / 刷新按钮 / 一轮对话结束都会调）。"""
        while self._body_lay.count():
            item = self._body_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

        self._section("当前项目", self._project_rows())
        self._section("平台数据", self._platform_rows())
        self._section("本会话统计", self._session_rows())

        note = QLabel(
            "实时读账" if backend_ready() else
            "未接入核心 —— 上面的数字来自本地演示数据，不代表真实台账。")
        note.setObjectName("ContextMeta")
        note.setWordWrap(True)
        self._body_lay.addSpacing(8)
        self._body_lay.addWidget(note)
        self._body_lay.addStretch(1)

    # -----------------------------------------------------------------
    def _section(self, title: str, rows: list[dict[str, Any]]) -> None:
        """一节 = 一张浅底分组卡片（2026-10-06 改版）。

        改前只是"一行小灰字标题 + 若干行"，三节之间没有边界 —— 右栏显得散、空。
        标题与行内文字**左缘对齐**：卡片留 8px、标题再补 10px 内边距，
        与 `_ContextRow` 自身的 10px 一致。
        """
        card = QFrame()
        card.setObjectName("ContextCard")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(8, 10, 8, 10)
        card_lay.setSpacing(2)

        label = QLabel(title)
        label.setObjectName("ContextSectionTitle")
        label.setContentsMargins(10, 0, 0, 0)
        card_lay.addWidget(label)
        card_lay.addSpacing(2)
        if not rows:
            empty = QLabel("（暂无数据）")
            empty.setObjectName("ContextMeta")
            empty.setContentsMargins(10, 0, 0, 0)
            card_lay.addWidget(empty)
        for item in rows:
            row = _ContextRow(item)
            if item.get("page_key"):
                # 信号接信号：行的 activated(标签) 直通面板的 navigateRequested(page_key)
                row.activated.connect(self.navigateRequested)
            card_lay.addWidget(row)
        self._body_lay.addWidget(card)
        self._body_lay.addSpacing(8)

    def _project_rows(self) -> list[dict[str, Any]]:
        project = services.session.current_project()
        if not project:
            return [{"label": "当前项目", "icon": "folder",
                     "value": "未选择", "meta": "在「项目管理」里选择后，AI 会带上它的上下文"}]
        return [{"label": "当前项目", "icon": "folder", "value": project,
                 "page_key": "project_management",
                 "meta": "点击查看项目；AI 回答会带上它的上下文"}]

    def _platform_rows(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        cards = {c.get("label"): c.get("value") for c in _safe(services.asset.stats)}
        vuln_cards = {c.get("label"): c.get("value") for c in _safe(services.vuln.stats)}
        task_cards = {c.get("label"): c.get("value") for c in _safe(services.task.stats)}
        rows.append({"label": "资产", "icon": "server", "page_key": "asset_center",
                     "value": cards.get("资产总数", "—"),
                     "meta": "活跃 " + str(cards.get("活跃资产", "—"))})
        rows.append({"label": "漏洞", "icon": "shield", "page_key": "vuln_center",
                     "value": vuln_cards.get("漏洞总数", "—"),
                     "meta": "严重 + 高危 "
                             + str(_sum(vuln_cards, "严重", "高危"))})
        rows.append({"label": "任务", "icon": "play-circle", "page_key": "task_center",
                     "value": task_cards.get("任务总数", "—")})
        return rows

    def _session_rows(self) -> list[dict[str, Any]]:
        stats = self._session_totals()
        if stats is None:
            return [{"label": "本会话", "icon": "activity",
                     "value": "—", "meta": "还没有会话或还没有回复"}]
        prompt_total, completion_total, cost = stats
        rows = [
            {"label": "输入 token 合计", "icon": "arrow-up-right",
             "value": f"{prompt_total:,}"},
            {"label": "输出 token 合计", "icon": "arrow-down-left",
             "value": f"{completion_total:,}"},
        ]
        if cost is None:
            rows.append({"label": "总花费", "icon": "coins", "value": "算不出",
                         "meta": "回复的模型没全对上通道单价 —— 不猜账，只记 token"})
        else:
            rows.append({"label": "总花费", "icon": "coins", "value": f"≈{cost}"})
        return rows

    # -----------------------------------------------------------------
    def _session_totals(self) -> tuple[int, int, str | None] | None:
        """当前会话的 token 总计与总花费。

        花费折算的诚实口径：每条**有用量**的回复都要能按模型名对上通道、
        且该通道输入输出单价齐全 —— 缺任何一块就返回 None（只显 token）。
        旧消息输入 token 为 0（迁移 0022 前没记）：0 不算账，但也不拦显示，
        总计如实偏小由"旧行没记"解释。
        """
        session_id = self._current_session_id()
        if not session_id:
            return None
        messages = services.chat.messages(session_id)
        if not any(m.get("role") == "assistant" for m in messages):
            return None
        try:
            channels = services.tool.ai_channels()
        except Exception:  # noqa: BLE001 —— 配置坏了按"没有单价"处理，不掀翻面板
            channels = []
        by_model: dict[str, dict[str, Any]] = {}
        for ch in channels:
            by_model.setdefault(str(ch.get("model", "")), ch)

        prompt_total = completion_total = 0
        cost_total = 0.0
        cost_ok = True
        for m in messages:
            if m.get("role") != "assistant":
                continue
            prompt = int(m.get("prompt_tokens") or 0)
            completion = int(m.get("completion_tokens") or 0)
            prompt_total += prompt
            completion_total += completion
            if prompt == 0 and completion == 0:
                continue
            channel = by_model.get(str(m.get("model", "")), None)
            price_in = channel.get("price_input_per_mtok") if channel else None
            price_out = channel.get("price_output_per_mtok") if channel else None
            if price_in is None or price_out is None:
                cost_ok = False
                continue
            cost_total += (float(price_in) * prompt
                           + float(price_out) * completion) / 1_000_000
        if not cost_ok:
            return prompt_total, completion_total, None
        return prompt_total, completion_total, f"{cost_total:.6g}"

    def _current_session_id(self) -> str:
        """右栏统计跟随对话区当前会话 —— 由页面注入，避免翻私有属性。"""
        return getattr(self, "_bound_session_id", "")

    def bind_session(self, session_id: str) -> None:
        """页面把对话区当前会话 id 告诉右栏（load / 删除后都会调）。"""
        self._bound_session_id = session_id
        self.refresh()


def _safe(call) -> list[dict[str, Any]]:
    """统计卡读数失败给空 —— 右栏是显示件，不该把异常抛给页面。"""
    try:
        return list(call() or [])
    except Exception:  # noqa: BLE001
        return []


def _sum(cards: dict[str, Any], *labels: str) -> int:
    total = 0
    for label in labels:
        value = cards.get(label)
        if isinstance(value, (int, float)):
            total += int(value)
    return total
