"""AI 助手 · 右栏当前上下文。

占位接真（2026-09-27）：原来的本地演示行已删 —— 假数据冒充真上下文是
本项目清"假入口"的头号目标。现在四节全是**真账**：

- 「本会话绑定项目」：会话账本里的 project_id（与 AI 提示词同一口径）；
- 「本会话 AI 权限」：核心按该会话返回的真实能力清单与限制原因；
- 「平台数据」：资产 / 漏洞 / 任务的真实计数（与各页统计卡同一出处），
  点击跳对应页面；
- 「本会话统计」：当前会话逐条累计的输入 / 输出 token 与总花费 ——
  花费只在**每条回复的模型都能对上通道且单价齐全**时折算，
  缺一个就只显 token（不猜账，与对话用量行同一口径）。

未接核心时如实标注"演示数据"，不冒充实时数字。
"""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QPoint, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...widgets.base import IconLabel, stretch_spacer
from ...widgets.button import IconButton, LinkButton
from ....infrastructure.providers.backend import backend_ready
from ....services import services
from ...project_context import active_project
from ...components.mention_menu import MentionMenu
from ...theme import tokens
from .capability_catalog import (
    capability_count,
    capability_groups,
    capability_icon,
    capability_mentions,
    capability_meta,
    capability_notes,
)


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


class _CapabilityGroupRow(QFrame):
    """AI 权限分类行：默认只给摘要，点整行展开该分类。"""

    clicked = pyqtSignal(str)

    def __init__(self, group: dict[str, Any], expanded: bool,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._key = str(group["key"])
        self.setObjectName("CapabilityGroupRow")
        self.setProperty("expanded", "true" if expanded else "false")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 7, 9, 7)
        lay.setSpacing(9)
        lay.addWidget(IconLabel(
            str(group.get("icon") or "sparkles"),
            tokens.PALETTE["primary"], 15,
        ), 0, Qt.AlignmentFlag.AlignTop)

        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(1)
        name = QLabel(str(group["label"]))
        name.setObjectName("ContextLabel")
        text.addWidget(name)
        if group.get("meta"):
            meta = QLabel(str(group["meta"]))
            meta.setObjectName("ContextMeta")
            meta.setWordWrap(True)
            text.addWidget(meta)
        lay.addLayout(text, 1)

        count = QLabel(f"{group['count']} 项")
        count.setObjectName("CapabilityGroupCount")
        lay.addWidget(count, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(IconLabel(
            "chevron-down" if expanded else "chevron-right",
            tokens.PALETTE["text_tertiary"], 14,
        ), 0, Qt.AlignmentFlag.AlignVCenter)
        self.setAccessibleName(
            f"{group['label']}，{group['count']} 项，"
            + ("已展开" if expanded else "已收起"))

    def mouseReleaseEvent(self, event):  # noqa: N802
        if (event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.clicked.emit(self._key)
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit(self._key)
            event.accept()
            return
        super().keyPressEvent(event)


class ContextPanel(QFrame):
    """当前上下文：绑定项目 / AI 权限 / 平台数据 / 本会话统计。"""

    #: 请求跳转到某个页面（page_key）。
    navigateRequested = pyqtSignal(str)
    collapseRequested = pyqtSignal()

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("ContextPanel")
        self.window_ref = window
        self._cap_ctx_session = ""
        self._cap_ctx: dict[str, Any] | None = None
        self._cap_ctx_error = ""
        self._expanded_cap_group = ""
        self._capability_catalog_popup: MentionMenu | None = None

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
        """重读全部四节（进页面 / 刷新按钮 / 一轮对话结束都会调）。"""
        old = self._capability_catalog_popup
        if old is not None:
            old.close()
            old.deleteLater()
            self._capability_catalog_popup = None
        self._cap_ctx_session = ""
        self._cap_ctx = None
        self._cap_ctx_error = ""
        self._rebuild()

    def _rebuild(self) -> None:
        """按当前缓存重画四节；仅展开/收起分类时不重复请求 Core。"""
        while self._body_lay.count():
            item = self._body_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

        self._section("本会话绑定项目", self._project_rows())
        self._capability_section()
        self._section("平台数据", self._platform_rows())
        self._section("本会话统计", self._session_rows())

        note = QLabel(
            "实时读账" if backend_ready() else
            "未接入核心 —— 绑定项目与 AI 权限读不到，平台统计为空。")
        note.setObjectName("ContextMeta")
        note.setWordWrap(True)
        self._body_lay.addSpacing(8)
        self._body_lay.addWidget(note)
        self._body_lay.addStretch(1)

    # -----------------------------------------------------------------
    def _section(self, title: str, rows: list[dict[str, Any]]) -> None:
        """一节 = 一张浅底分组卡片（2026-10-06 改版）。

        改前只是"一行小灰字标题 + 若干行"，各节之间没有边界 —— 右栏显得散、空。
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

    def _capability_section(self) -> None:
        """AI 权限默认只列分类；详细能力按需展开或从「查看全部」搜索。"""
        session_id = self._current_session_id()
        if not session_id:
            self._section("本会话 AI 权限", [{
                "label": "会话能力", "icon": "sparkles", "value": "未加载",
                "meta": "选择或新建会话后，这里显示 AI 实际可用的能力",
            }])
            return
        context, err = self._capability_context()
        if err or not context:
            self._section("本会话 AI 权限", [{
                "label": "AI 权限", "icon": "alert-triangle", "value": "读不到",
                "meta": err or "核心没有返回本会话能力上下文",
            }])
            return

        groups = capability_groups(context)
        if not groups:
            self._section("本会话 AI 权限", [{
                "label": "AI 能力", "icon": "alert-triangle", "value": "不可用",
                "meta": capability_notes(context) or "核心没有为这场会话开放任何能力",
            }])
            return

        card = QFrame()
        card.setObjectName("ContextCard")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(8, 10, 8, 10)
        card_lay.setSpacing(2)

        head = QHBoxLayout()
        head.setContentsMargins(10, 0, 2, 0)
        head.setSpacing(6)
        label = QLabel("本会话 AI 权限")
        label.setObjectName("ContextSectionTitle")
        head.addWidget(label)
        head.addWidget(stretch_spacer(), 1)
        all_btn = LinkButton(f"查看全部 {capability_count(context)} 项",
                             icon="chevron-right")
        all_btn.clicked.connect(
            lambda _=False, anchor=all_btn, ctx=context:
            self._show_capability_catalog(anchor, ctx))
        head.addWidget(all_btn)
        card_lay.addLayout(head)
        card_lay.addSpacing(2)

        for group in groups:
            expanded = self._expanded_cap_group == group["key"]
            row = _CapabilityGroupRow(group, expanded)
            row.clicked.connect(self._toggle_capability_group)
            card_lay.addWidget(row)
            if expanded:
                detail = QFrame()
                detail.setObjectName("CapabilityDetail")
                detail_lay = QVBoxLayout(detail)
                detail_lay.setContentsMargins(18, 1, 4, 5)
                detail_lay.setSpacing(0)
                for item in group["items"]:
                    detail_lay.addWidget(_ContextRow({
                        "label": item["label"],
                        "icon": item["icon"],
                        "meta": item["meta"],
                    }))
                card_lay.addWidget(detail)

        notes = capability_notes(context)
        if notes:
            note = QLabel(f"限制：{notes}")
            note.setObjectName("ContextMeta")
            note.setWordWrap(True)
            note.setContentsMargins(10, 6, 8, 0)
            card_lay.addWidget(note)

        self._body_lay.addWidget(card)
        self._body_lay.addSpacing(8)

    def _toggle_capability_group(self, key: str) -> None:
        """单开：点已展开项收起，点其他项替换当前展开项。"""
        self._expanded_cap_group = "" if self._expanded_cap_group == key else key
        self._rebuild()

    def _show_capability_catalog(
        self, anchor: QWidget, context: dict[str, Any],
    ) -> None:
        """打开完整能力目录；复用 `@` 菜单的组件与搜索样式。"""
        old = self._capability_catalog_popup
        if old is not None:
            old.close()
            old.deleteLater()
            self._capability_catalog_popup = None

        menu = MentionMenu(
            self.window(), searchable=True, title="全部可用能力")
        menu.set_items(
            capability_mentions(context), "",
            empty_text=capability_notes(context) or "当前会话没有可用能力",
        )
        parent = menu.parentWidget()
        if parent is not None:
            point = anchor.mapToGlobal(QPoint(0, anchor.height() + 6))
            local = parent.mapFromGlobal(point)
            x = max(0, min(local.x() + anchor.width() - menu.width(),
                           parent.width() - menu.width()))
            y = max(0, min(local.y(), parent.height() - menu.height()))
            menu.move(x, y)
        menu.show()
        menu.raise_()
        menu.focus_search()
        self._capability_catalog_popup = menu

    def _project_rows(self) -> list[dict[str, Any]]:
        """显示**本会话真正绑定的项目**，不是顶栏当前项目的复读。

        新建会话时会把当时的当前项目写入账本；之后顶栏切项目不会改变旧会话
        的权限边界。这里按会话读，避免“右栏显示 A、AI 实际在 B 里取数”。
        """
        session_id = self._current_session_id()
        if session_id:
            context, err = self._capability_context()
            if context and not err:
                project_id = str(context.get("project_id") or "")
                if not project_id:
                    return [{"label": "绑定项目", "icon": "folder",
                             "value": "未绑定",
                             "meta": "本会话只开放知识库检索；需要项目数据时请新建会话"}]
                if not context.get("project_found"):
                    return [{"label": "绑定项目", "icon": "alert-triangle",
                             "value": "项目已不存在",
                             "meta": f"会话仍记录项目 {project_id}，项目内能力均不可用"}]
                status = str(context.get("project_status") or "未知状态")
                meta = f"本会话已绑定 · {status}；切换顶栏项目不会改变它"
                if context.get("project_archived"):
                    meta = "本会话已绑定 · 项目已归档，只开放只读能力"
                return [{"label": "绑定项目", "icon": "folder",
                         "value": str(context.get("project_name") or project_id),
                         "page_key": "project_management", "meta": meta}]

            session = services.chat.session(session_id) or {}
            project_id = str(session.get("project_id") or "")
            if not project_id:
                return [{"label": "对话项目", "icon": "folder",
                         "value": "未绑定",
                         "meta": "这场会话只做知识库问答；需要项目数据时请新建会话"}]
            project = services.project.get(project_id) or {}
            name = str(project.get("name") or project_id)
            return [{"label": "对话项目", "icon": "folder", "value": name,
                     "page_key": "project_management",
                     "meta": "已绑定本场会话；切换顶栏项目不会改变它"}]

        snapshot = active_project(self)
        if snapshot is None:
            return [{"label": "对话项目", "icon": "folder",
                     "value": "未选择",
                     "meta": "请先从项目入口打开项目"}]
        project = snapshot.project_name or snapshot.project_id
        return [{"label": "对话项目", "icon": "folder", "value": project,
                 "page_key": "project_management",
                 "meta": "新建会话绑定当前窗口的项目作用域"}]

    def _capability_rows(self) -> list[dict[str, Any]]:
        """分类摘要行（测试与兼容入口）；实际卡片由 `_capability_section` 渲染。"""
        session_id = self._current_session_id()
        if not session_id:
            return [{"label": "会话能力", "icon": "sparkles", "value": "未加载",
                     "meta": "选择或新建会话后，这里显示 AI 实际可用的能力"}]

        context, err = self._capability_context()
        if err or not context:
            return [{"label": "AI 权限", "icon": "alert-triangle", "value": "读不到",
                     "meta": err or "核心没有返回本会话能力上下文"}]
        rows = [{
            "label": str(group["label"]),
            "icon": str(group["icon"]),
            "value": f"{group['count']} 项",
            "meta": str(group["meta"]),
        } for group in capability_groups(context)]
        notes = capability_notes(context)
        if notes:
            rows.append({
                "label": "权限边界",
                "icon": "shield",
                "value": "受限",
                "meta": notes,
            })
        if not rows:
            rows.append({
                "label": "AI 能力",
                "icon": "alert-triangle",
                "value": "不可用",
                "meta": "核心没有为这场会话开放任何能力",
            })
        return rows

    @staticmethod
    def _capability_meta(capability_id: str, cap: dict[str, Any]) -> str:
        return capability_meta(capability_id, cap)

    @staticmethod
    def _capability_icon(capability_id: str) -> str:
        return capability_icon(capability_id)

    def _capability_context(self) -> tuple[dict[str, Any] | None, str]:
        """一场会话只取一次；`refresh()` 会清缓存后重读。"""
        session_id = self._current_session_id()
        if not session_id:
            return None, ""
        if self._cap_ctx_session == session_id:
            return self._cap_ctx, self._cap_ctx_error
        self._cap_ctx_session = session_id
        try:
            self._cap_ctx = services.chat.capability_context(session_id)
        except Exception as exc:  # noqa: BLE001 —— 右栏显示件不掀翻页面
            self._cap_ctx = None
            self._cap_ctx_error = f"读取会话能力上下文失败：{exc}"
        return self._cap_ctx, self._cap_ctx_error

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
        if getattr(self, "_bound_session_id", "") != session_id:
            self._expanded_cap_group = ""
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
