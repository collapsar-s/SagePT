"""AI 助手 · 中栏对话区。

界面接入批（2026-09-27）起接**真后端**：会话与消息读对话账本
（core/v1 AIService），发消息走流式 Chat RPC —— 增量在后台线程收，
经 Qt 信号回主线程逐段补进气泡。此前的 420ms 假打字动画与"本地模拟"
回复已删除（假入口不留着）。
"""

from __future__ import annotations

import threading
from typing import Any

from PyQt6.QtCore import QObject, QPoint, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...widgets.banner import Banner
from ...widgets.base import ElidedLabel, FlowLayout, IconLabel, stretch_spacer
from ...widgets.button import IconButton, SoftButton
from ...widgets.inputs import Select
from ...components.chat import (
    ChatInput,
    ChatMessage,
    ToolResultCard,
    TypingIndicator,
    tool_result_card,
)
from ...components.mention_menu import MentionItem
from ...widgets.empty_state import EmptyState
from ....services import services
from ....infrastructure.providers.backend import backend_ready
from ....infrastructure.rpc import mapping
from ....infrastructure.rpc.client import CoreUnavailable
from ....infrastructure.rpc.scope import current_scope
from ....infrastructure.runtime_context import (
    bind_runtime,
    current_runtime,
)
from ...theme import tokens
from .history_panel import HistoryPanel
from .capability_catalog import capability_category_mentions
from .search_bar import ChatSearchBar


#: 引用出处取几条。与 AI 侧 `ai/retrieval/knowledge.py::DEFAULT_TOP_K` **同口径** ——
#: 界面显示的出处要和模型看到的一致，条数不能两边各写各的（写了就是两个真相源）。
_CITATION_TOP_K = 5

#: 对话**内容列**的最大宽度（2026-10-06）。
#: 侧栏一收起，腾出来的空间要**归给对话内容**（所有者原话："中央对话内容区域应能自动
#: 向被收起的那一侧扩展，以充分利用释放出的空间"）—— 所以这个上限**放得很宽**，
#: 只在超宽屏上兜底：不限的话 1920 上一行能到 100+ 汉字，读起来反而更费劲。
#: ⚠️ 与 `components/chat.py::ChatMessage` 里气泡的宽度上限（1200）配套 ——
#: 内容列比气泡上限宽出约 80px（会话表面的左右内边距 + 头像 + 间距），气泡才不会
#: 在列内再被截一次、右侧也不会空出一条。
_CONTENT_MAX = 1280

def _centered(widget: QWidget, max_width: int = _CONTENT_MAX) -> QWidget:
    """把控件限制在最大宽度内并**居中**（外层更宽时左右各留白）。

    写法：`[弹性空][内容(限宽, stretch=1)][弹性空]` —— 富余空间先被内容吃掉
    直到触顶，剩下的由两侧弹性空**均分**，于是内容居中。
    """
    holder = QWidget()
    lay = QHBoxLayout(holder)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(0)
    lay.addWidget(stretch_spacer())
    widget.setMaximumWidth(max_width)
    lay.addWidget(widget, 1)
    lay.addWidget(stretch_spacer())
    return holder


class _ChatSignals(QObject):
    """一轮对话的信号集（活在主线程；后台线程只管 emit —— 跨线程自动排队）。"""

    chunk = pyqtSignal(str)
    thinking = pyqtSignal(str)
    note = pyqtSignal(dict)
    finished = pyqtSignal(dict)


class ChatView(QFrame):
    """对话区：会话头 + 消息流 + 输入框。"""

    actionTriggered = pyqtSignal(str)
    #: 会话账本变了（新建 / 改名 / 删除 / 一轮对话结束 token 更新），侧栏该刷新
    sessionMetaChanged = pyqtSignal()
    #: 点了标题右边的 ✏ —— 请求给**当前会话**改名（会话 id, 标题）。
    #: 与左侧会话行的「⋯」走**同一条**页面层编排（`page._on_session_action`）。
    renameRequested = pyqtSignal(str, str)
    #: 当前会话切换完成（含删除后回落到默认会话）—— 右栏统计跟这条走
    sessionLoaded = pyqtSignal(str)
    #: 点了回答下方「引用来源」里的一条（整条命中 dict）—— 跳转在页面层编排
    citationRequested = pyqtSignal(dict)

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("ChatPanel")
        self.window_ref = window
        self._pending: TypingIndicator | None = None
        self._session_id = ""
        self._stream_msg: ChatMessage | None = None
        self._busy = False
        # 模型服务通道（客户端配置，与「模型配置」页同一出处）；下拉框索引对齐
        self._channels: list[dict[str, Any]] = []
        #: 当前会话账本里记录的回答模型；刷新下拉框时用它恢复选中项
        self._session_model = ""
        #: 已渲染消息（与消息流同序）：role / 纯文本 / 控件 —— 搜索与历史提问的定位依据
        self._rendered: list[dict[str, Any]] = []
        #: 对话内搜索的命中（消息下标）与当前位次
        self._hits: list[int] = []
        self._hit_pos = -1
        #: 历史提问面板（持引用，免得弹出来就被回收）
        self._history_panel: HistoryPanel | None = None
        #: 空会话的欢迎块（空态 + 快捷提问）。**对话一开始就整块摘除** ——
        #: 见 `_dismiss_welcome()`（2026-10-09 真机：发了第一条消息后
        #: "开始一段新的对话"还挂在消息上方不走）。
        self._welcome: QWidget | None = None
        #: `@` 能力菜单的会话级缓存。打开菜单时按需从 Core 读取，
        #: 切会话 / 重进页面 / 新建会话时失效。
        self._mention_catalog_session = ""
        self._mention_catalog: tuple[list[MentionItem], str] | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        lay.addWidget(self._build_header())

        # 对话内搜索条（默认收起；点 🔍 或按 ⌘F / Ctrl+F 展开）
        self.search_bar = ChatSearchBar()
        self.search_bar.hide()
        self.search_bar.queryChanged.connect(self._on_search_query)
        self.search_bar.nextRequested.connect(lambda: self._goto_hit(1))
        self.search_bar.prevRequested.connect(lambda: self._goto_hit(-1))
        self.search_bar.closed.connect(self._close_search)
        lay.addWidget(_centered(self.search_bar))

        # ⌘F / Ctrl+F 只在**焦点落在对话区内**时生效（WidgetWithChildrenShortcut）——
        # 否则别的页面按 Ctrl+F 也会被这里截走
        self._find_shortcut = QShortcut(QKeySequence.StandardKey.Find, self)
        self._find_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._find_shortcut.activated.connect(self._open_search)

        # L3 降级提示条（设计 §5.10.2"必须的可见性"）：会话进过外部内容后常驻显示。
        # 用户必须知道能力被降级了 —— 静默降权等于骗人。
        self._untrusted_banner = Banner(
            "本对话包含外部内容，已限制危险工具：AI 现在只能使用只读探测类工具。"
            "新开会话可恢复完整能力。",
            tone_name="warning",
            icon="shield",
            # 2026-10-06（方案 A）：紧凑版 —— 这条提示会**长期挂在对话区顶部**，
            # 原来整条满色横幅一直抢注意力，把正文都压下去了。
            slim=True,
        )
        self._untrusted_banner.hide()
        lay.addWidget(_centered(self._untrusted_banner))

        # ---------------- 消息流 ----------------
        self._scroll = QScrollArea()
        self._scroll.setObjectName("ChatScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._body = QWidget()
        self._body.setObjectName("ChatEmpty")
        self._body_lay = QVBoxLayout(self._body)
        self._body_lay.setContentsMargins(20, 18, 20, 18)
        self._body_lay.setSpacing(16)
        self._scroll.setWidget(self._body)

        # 2026-10-06（方案 B）：会话表面内缩成一块圆角浅色面。
        # 圆角与底色都画在 `#ChatSurface` 上，滚动区与内容全透明 ——
        # 这样**不用**去给 QScrollArea 的 viewport 做圆角（Qt 里那件事很容易画歪）。
        surface = QFrame()
        surface.setObjectName("ChatSurface")
        surface_lay = QVBoxLayout(surface)
        surface_lay.setContentsMargins(0, 0, 0, 0)
        surface_lay.setSpacing(0)
        surface_lay.addWidget(self._scroll)

        surface_wrap = QWidget()
        wrap_lay = QVBoxLayout(surface_wrap)
        wrap_lay.setContentsMargins(10, 0, 10, 10)
        wrap_lay.setSpacing(0)
        wrap_lay.addWidget(surface)
        # 会话表面也走内容列：面板再宽，会话区也不会被拉成一大片空灰
        lay.addWidget(_centered(surface_wrap), 1)

        # 消息区自动贴底：内容高度变化时保持贴底；用户一旦手动滚动就取消贴底
        self._stick = True
        bar = self._scroll.verticalScrollBar()
        bar.rangeChanged.connect(self._on_range_changed)
        bar.actionTriggered.connect(lambda _action: setattr(self, "_stick", False))

        # ---------------- 输入区 ----------------
        input_wrap = QWidget()
        input_wrap.setObjectName("ChatPanelHeader")
        input_lay = QVBoxLayout(input_wrap)
        input_lay.setContentsMargins(20, 12, 20, 14)
        input_lay.setSpacing(8)
        # 2026-10-06（方案 A）：模型选择行 + 输入框收进**同一个**圆角容器。
        # 改前模型行是"浮"在输入框上方的一行裸控件，两件东西看着没关系。
        composer = QFrame()
        composer.setObjectName("ChatComposer")
        composer_lay = QVBoxLayout(composer)
        composer_lay.setContentsMargins(12, 9, 12, 9)
        composer_lay.setSpacing(6)
        # 输入框上方的模型选择行（第九批 P0-1）：换模型，下一轮回复生效
        composer_lay.addWidget(self._build_model_row())
        self.input = ChatInput(
            "询问当前项目的资产、漏洞、任务，或输入 @ 选择能力范围...",
            mention_provider=self._mention_items,
        )
        # 外层容器已经有一圈边框 —— 输入框自己那圈要去掉（否则双边框）
        self.input.setProperty("inComposer", "true")
        self.input.submitted.connect(self._on_submit)
        composer_lay.addWidget(self.input)
        # 输入区也走内容列：否则"发送"会被甩到面板最右，中间空一大片
        input_lay.addWidget(_centered(composer))
        lay.addWidget(input_wrap)

    def _build_model_row(self) -> QWidget:
        """输入框上方的模型选择行：点开列出全部模型服务通道，选哪个下一轮用哪个。"""
        row = QWidget()
        row_lay = QHBoxLayout(row)
        row_lay.setContentsMargins(0, 0, 0, 0)
        row_lay.setSpacing(8)
        # activated 只在用户手动选择时触发 —— 程序预选不弹提示
        # 2026-10-06（所有者："不要就是那么一小段"）：下拉框**跟着容器一起变宽** ——
        # 原来写死 `width=280`，面板越宽它越像"孤零零一小截"。现在撑满整行，
        # 提示小字跟在它右边（靠右）。⚠️ 只在**调用点**设 sizePolicy，
        # 不动全站共用的 `Select` 组件（改共用组件要"默认关 + 两条守卫"）。
        self._model_select = Select(variant="filled")
        self._model_select.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._model_select.activated.connect(self._on_model_activated)
        row_lay.addWidget(self._model_select, 1)
        hint = QLabel("下拉切换模型，对下一轮回复生效")
        hint.setObjectName("ChatTime")
        row_lay.addWidget(hint)
        return row

    # -----------------------------------------------------------------
    def _build_header(self) -> QWidget:
        head = QWidget()
        head.setObjectName("ChatPanelHeader")
        head.setFixedHeight(58)
        # 外层**铺满面板**（下边那条分隔线跟着铺满），内层内容限宽居中 ——
        # 这样标题与消息左缘对齐，而分隔线仍是完整一条（不会变成中间一截）。
        outer = QHBoxLayout(head)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(stretch_spacer())
        inner = QWidget()
        inner.setMaximumWidth(_CONTENT_MAX)
        head_lay = QHBoxLayout(inner)
        head_lay.setContentsMargins(20, 0, 14, 0)
        head_lay.setSpacing(8)

        # 标题用 `ElidedLabel`（放不下在结尾显示「…」，完整名字挂在悬停提示上）。
        # 2026-10-06 **二次改版**（所有者："红框里那一段要跟着面板一起变长"）：
        # 标题**重新吸走空白**（`stretch=1`）→ 铅笔与模型标签被推到右侧、紧邻三个图标，
        # 整条顶栏从左到右铺满，不再"左边一小段 + 中间一大片空"。
        # ⚠️ 与当天 10:4x 那版的差别**只在间距**：那版把标题改成不吸空白（标签留在左边），
        # 是为了治"标签与图标挤成 8px"；这版改成"标签靠右 + 与图标之间留 14px 固定间距"
        # —— 同样不挤，但顶栏不再空一大片。
        self._title = ElidedLabel("新对话")
        self._title.setObjectName("ChatPanelTitle")
        head_lay.addWidget(self._title, 1)

        # ✏ 直接改名（作用于**当前打开的会话**；与左侧行内「⋯」同一条页面层编排）
        rename_btn = IconButton("edit", size=26, icon_size=14, tooltip="重命名会话")
        rename_btn.clicked.connect(
            lambda: self.renameRequested.emit(self._session_id, self._title.text()))
        head_lay.addWidget(rename_btn)

        # 接入状态标签：连着核心 → 真实的"已接入"（模型名等首轮对话后由账本回填）；
        # 没连核心 → 如实说没接入，不假装。
        # ⚠️ 配色跟状态走（2026-10-06 修）：连上核心用**中性灰** `ChatModelTag`
        # （与回复气泡里的模型标签同一套），只有"没连核心"才用警示橙黄
        # `ChatSimulatedTag`。改前**无论连没连都顶着警示色** —— "一切正常"被画成
        # "像出问题"，且同一句话在回复气泡里是中性灰，里外两副面孔。
        self._model_tag = QLabel(
            "AI 已接入" if backend_ready() else "本地模式 · AI 后端未接入")
        self._model_tag.setObjectName(
            "ChatModelTag" if backend_ready() else "ChatSimulatedTag")
        head_lay.addWidget(self._model_tag)

        # 标签与右侧图标之间的**固定间距**（14px）—— 不让它们贴成一串
        head_lay.addSpacing(14)

        # 🔍 对话内搜索（本会话内找，不查后端）
        search_btn = IconButton("search", size=30, icon_size=15, tooltip="对话内搜索")
        search_btn.clicked.connect(self._toggle_search)
        head_lay.addWidget(search_btn)

        # 🕐 历史提问（本会话里"我"问过的每一句，点一条跳过去）
        hist_btn = IconButton("clock", size=30, icon_size=15, tooltip="历史提问")
        hist_btn.clicked.connect(lambda: self._show_history(hist_btn))
        head_lay.addWidget(hist_btn)

        clear_btn = IconButton("trash", size=30, icon_size=15, tooltip="清空当前会话")
        clear_btn.clicked.connect(self._on_clear)
        head_lay.addWidget(clear_btn)

        # 2026-10-05 改版：「更多」菜单**已移除** —— 会话操作（重命名 / 导出 / 删除）
        # 统一走左侧会话行的「⋯」与这里的铅笔，不再留第二组入口
        # （项目红线：同一件事两个入口就是事故）。
        outer.addWidget(inner, 1)
        outer.addWidget(stretch_spacer())
        return head

    def set_title(self, text: str) -> None:
        """外部同步会话头标题（页面层改名后调用，避免顶部与侧栏不一致）。"""
        self._title.setText(text or "新对话")

    # -----------------------------------------------------------------
    # 定位：搜索 / 历史提问共用（都是"把某条消息滚到眼前"）
    # -----------------------------------------------------------------
    def message_entries(self) -> list[dict[str, Any]]:
        """已渲染消息的快照（role / 纯文本 / 控件），供验收与外部取用。"""
        return list(self._rendered)

    def user_questions(self) -> list[dict]:
        """本会话里"我"问过的每一句 —— 历史提问面板的数据源（纯界面派生）。"""
        return [{"index": i, "text": str(e["text"])}
                for i, e in enumerate(self._rendered) if e["role"] == "user"]

    def jump_to_message(self, index: int) -> bool:
        """把某条消息滚到眼前。越界**如实返回 False**，不静默假装跳了。"""
        if not (0 <= index < len(self._rendered)):
            return False
        # 手动定位要取消"自动贴底"，否则下一次 rangeChanged 会把视图拽回底部
        self._stick = False
        self._scroll.ensureWidgetVisible(self._rendered[index]["widget"], 0, 16)
        return True

    # -----------------------------------------------------------------
    # 🕐 历史提问
    # -----------------------------------------------------------------
    def _show_history(self, anchor: QWidget) -> None:
        """弹「历史提问」面板。

        ⚠️ 用 `show()` **不用 `exec()`** —— 模态弹层在离屏环境里点不掉、
        定时器也叫不醒（本项目实测过）。
        """
        panel = HistoryPanel(self.user_questions(), self.window_ref or self)
        panel.questionSelected.connect(self.jump_to_message)
        panel.adjustSize()
        panel.move(anchor.mapToGlobal(QPoint(0, anchor.height() + 6)))
        panel.show()
        self._history_panel = panel  # 持引用，免得被回收

    # -----------------------------------------------------------------
    # 🔍 对话内搜索（本会话内找，不查后端）
    # -----------------------------------------------------------------
    def _toggle_search(self) -> None:
        if self.search_bar.isVisible():
            self._close_search()
        else:
            self._open_search()

    def _open_search(self) -> None:
        self.search_bar.show()
        self.search_bar.focus_input()
        self._on_search_query(self.search_bar.query())

    def _close_search(self) -> None:
        self.search_bar.hide()
        self._clear_hit_mark()
        self._hits = []
        self._hit_pos = -1

    def search_hits(self, keyword: str) -> list[int]:
        """在**已加载的消息**里找关键词，返回消息下标（大小写不敏感）。"""
        kw = (keyword or "").strip().lower()
        if not kw:
            return []
        return [i for i, e in enumerate(self._rendered)
                if kw in str(e["text"]).lower()]

    def _on_search_query(self, text: str) -> None:
        self._hits = self.search_hits(text)
        self._hit_pos = 0 if self._hits else -1
        self.search_bar.set_hits(len(self._hits), 1 if self._hits else 0)
        if self._hits:
            self._mark_hit(self._hits[0])
            self.jump_to_message(self._hits[0])
        else:
            self._clear_hit_mark()

    def _goto_hit(self, step: int) -> None:
        if not self._hits:
            return
        self._hit_pos = (self._hit_pos + step) % len(self._hits)
        self.search_bar.set_hits(len(self._hits), self._hit_pos + 1)
        self._mark_hit(self._hits[self._hit_pos])
        self.jump_to_message(self._hits[self._hit_pos])

    def _mark_hit(self, index: int) -> None:
        """给命中的那条消息的气泡加描边（**不改共用的 `ChatMessage` 组件**）。"""
        self._clear_hit_mark()
        if not (0 <= index < len(self._rendered)):
            return
        bubble = self._bubble_of(self._rendered[index]["widget"])
        if bubble is not None:
            bubble.setProperty("searchHit", "true")
            bubble.style().unpolish(bubble)
            bubble.style().polish(bubble)

    def _clear_hit_mark(self) -> None:
        for entry in self._rendered:
            bubble = self._bubble_of(entry["widget"])
            if bubble is not None and bubble.property("searchHit"):
                bubble.setProperty("searchHit", "false")
                bubble.style().unpolish(bubble)
                bubble.style().polish(bubble)

    @staticmethod
    def _bubble_of(message_widget: QWidget) -> QFrame | None:
        """取消息气泡本体（`ChatMessage` 自己没有 objectName，气泡有）。"""
        return (message_widget.findChild(QFrame, "ChatBubbleUser")
                or message_widget.findChild(QFrame, "ChatBubbleAssistant"))

    # -----------------------------------------------------------------
    def load(self, session_id: str) -> None:
        if self._busy:
            self._notify("上一轮回复还在生成，等它结束再切换会话")
            return
        self._session_id = session_id
        self.invalidate_mention_catalog()
        self.input.dismiss_mentions()
        session = services.chat.session(session_id)
        if session:
            self._title.setText(session.get("title") or "新对话")
            self._session_model = session.get("model", "")
            self._set_model_tag(self._session_model)
        else:
            self._title.setText("新对话")
            self._session_model = ""
            self._set_model_tag("")

        self._reload_model_options()
        self._sync_model_select(session.get("model", "") if session else "")

        self._clear_body()
        messages = services.chat.messages(session_id)
        # 降级提示随账本事实走：会话里出现过 untrusted 行就显示（跨轮持续，fail-closed）
        self._untrusted_banner.setVisible(any(m.get("untrusted") for m in messages))
        if not messages:
            self._show_quick_prompts()
        for message in messages:
            self._add_message(message)
        # 2026-10-09（气泡拉高缺陷）：消息不足以撑满对话区时，多余竖向空间会被
        # Qt 平分给各条消息 —— 气泡被强行拉高去填屏（真机复现：短会话整屏拉伸）。
        # 垫一条底部弹性空白，空白全归消息流底部，气泡保持自己真实的高度。
        # 空会话不需要：欢迎块自带 stretch=1，自己吃掉全部空白。
        if messages:
            self._body_lay.addStretch(1)
        # 右栏"本会话统计"跟随当前会话（页面转发给面板；空 id = 无会话，同样如实给）
        self.sessionLoaded.emit(session_id)

    def invalidate_mention_catalog(self) -> None:
        """权限或会话变化后重新读取 `@` 菜单数据。"""
        self._mention_catalog_session = ""
        self._mention_catalog = None

    def _mention_items(self) -> tuple[list[MentionItem], str]:
        """`@` 菜单数据源：Core 已按项目、归档、AI 可用性与调用方过滤。"""
        if not self._session_id:
            return [], "先新建或选择会话；之后这里会列出该会话实际可用的能力"
        if (self._mention_catalog is not None
                and self._mention_catalog_session == self._session_id):
            return self._mention_catalog
        try:
            context = services.chat.capability_context(self._session_id)
        except Exception as exc:  # noqa: BLE001 —— 输入框候选失败不掀翻页面
            result = ([], f"读取可用能力失败：{exc}")
        else:
            items = capability_category_mentions(context)
            notes = [str(n).strip() for n in (context.get("notes") or [])
                     if str(n).strip()]
            empty_text = ("；".join(notes) if notes
                          else "当前会话没有可用的能力")
            result = (items, empty_text)
        self._mention_catalog_session = self._session_id
        self._mention_catalog = result
        return result

    def _set_model_tag(self, model: str) -> None:
        """头部标签显示真实模型；没有就只说"已接入"，不编模型名。"""
        if not backend_ready():
            self._model_tag.setText("本地模式 · AI 后端未接入")
        elif model:
            self._model_tag.setText(f"模型 {model}")
        else:
            self._model_tag.setText("AI 已接入")
        self._apply_model_tag_style()

    def _apply_model_tag_style(self) -> None:
        """顶栏模型标签的配色跟"连没连核心"走（2026-10-06 改版）。

        · 连上核心 → `ChatModelTag`（中性灰）—— 与回复气泡里的模型标签**同一套**；
        · 没连核心 → `ChatSimulatedTag`（警示橙黄）—— 只有"能力降级"才配警示色。

        改前**写死 `ChatSimulatedTag`**：于是"已接入"也顶着橙黄警示底，看着像出错。
        """
        want = "ChatModelTag" if backend_ready() else "ChatSimulatedTag"
        if self._model_tag.objectName() == want:
            return
        self._model_tag.setObjectName(want)
        self._model_tag.style().unpolish(self._model_tag)
        self._model_tag.style().polish(self._model_tag)

    # -----------------------------------------------------------------
    # 模型选择（第九批 P0-1：对话内换模型）
    # -----------------------------------------------------------------
    def _reload_model_options(self) -> None:
        """把模型服务通道装进下拉框（走服务层收口，与「模型配置」页同一出处）。

        配置读不出来时如实降级：禁用下拉框 + 写明原因，不装一个假列表。
        """
        self._model_select.clear()
        try:
            self._channels = services.tool.ai_channels()
        except Exception as exc:  # noqa: BLE001 —— 配置坏了要说清，不静默
            self._channels = []
            self._model_select.addItem("无可用模型服务")
            self._model_select.setEnabled(False)
            self._model_select.setToolTip(f"模型服务配置读取失败：{exc}")
            return
        self._model_select.setEnabled(True)
        self._model_select.setToolTip("")
        for channel in self._channels:
            label = f"{channel['name']} · {channel['model']}"
            if channel["is_default"]:
                label += "（默认）"
            self._model_select.addItem(label)

    def refresh_model_options(self) -> None:
        """模型配置可能刚在别的页面改过，重新读取并跟上当前会话。

        对话页是路由缓存的实例，`load()` 只在切换会话时触发；如果只靠它，
        用户在「模型配置」页新增模型 / 改默认通道后返回对话页，下拉框仍是
        旧列表（新模型“添加了却不显示”）。进入页面时调用这里刷新。
        """
        self._reload_model_options()
        self._sync_model_select(self._session_model)

    def _sync_model_select(self, session_model: str) -> None:
        """下拉框选中项跟上会话：会话用过哪个模型就选对应通道；没用过选默认。

        用 setCurrentIndex（程序预选不触发 activated）—— 换会话不是用户在换模型。
        """
        if not self._channels:
            return
        index = next((i for i, ch in enumerate(self._channels)
                      if ch["model"] == session_model), None)
        if index is None:
            index = next((i for i, ch in enumerate(self._channels)
                          if ch["is_default"]), 0)
        self._model_select.setCurrentIndex(index)

    def _on_model_activated(self, index: int) -> None:
        """用户换了模型：如实说明生效时机（对下一轮回复生效，不追溯已发的话）。"""
        if 0 <= index < len(self._channels):
            channel = self._channels[index]
            self._notify(f"下一轮回复将由「{channel['name']} · {channel['model']}」回答")

    def _current_channel_id(self) -> str:
        """本轮要用的通道 id；下拉框不可用 / 没有通道时返回空（= 默认通道口径）。"""
        if not self._channels:
            return ""
        index = self._model_select.currentIndex()
        if 0 <= index < len(self._channels):
            return str(self._channels[index]["channel_id"])
        return ""

    def _channel_prices(self, channel_id: str) -> dict[str, float] | None:
        """通道的输入 / 输出单价（每百万 token）。

        任一没填返回 None —— 界面只显示 token 数，**不折算钱数**（不猜账，
        与模型配置页"单价留空 = 不折算"的口径一致）。
        """
        channel = next(
            (ch for ch in self._channels if ch["channel_id"] == channel_id), None)
        if channel is None:
            return None
        price_in = channel.get("price_input_per_mtok")
        price_out = channel.get("price_output_per_mtok")
        if price_in is None or price_out is None:
            return None
        return {"input": float(price_in), "output": float(price_out)}

    def _clear_body(self) -> None:
        self._pending = None
        self._stream_msg = None
        # 欢迎块是 `_body_lay` 里的控件，随下面的循环一并销毁；引用置空防悬挂
        self._welcome = None
        # 消息流清空 → 搜索/历史提问的定位依据一并清（不留上一场的残影）
        self._rendered.clear()
        self._hits = []
        self._hit_pos = -1
        # 换会话 / 清空 = 重新从底部看起。
        # ⚠️ 必须显式恢复：`jump_to_message()`（搜索跳转 / 历史提问）会把 `_stick`
        #    关掉，不恢复的话**下一条会话就不再自动贴底**了（2026-10-06 实测踩到）。
        self._stick = True
        while self._body_lay.count():
            item = self._body_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                # 必须先摘出控件树再 deleteLater()，否则旧消息会在
                # DeferredDelete 被处理前继续绘制，与空态叠在一起
                widget.setParent(None)
                widget.deleteLater()

    def _add_message(self, message: dict[str, Any]) -> ChatMessage:
        role = message.get("role", "user")
        text = message.get("text", "")
        streaming = bool(message.get("streaming"))
        # 工具调用时间线（账本 tool_calls 列）：如实追加在正文前后 ——
        # "AI 动了什么手"是使用者必须看得见的事实，不藏进小字
        lines: list[str] = []
        result_cards: list[dict[str, Any]] = []
        for call in message.get("tool_calls") or []:
            card = tool_result_card(call)
            if card is not None:
                result_cards.append(card)
                continue
            line = f"〔调用工具 {call.get('name', '?')}"
            if call.get("task_id"):
                line += f" → 任务 {call['task_id']}"
            if call.get("status"):
                # 任务状态经 mapping 翻中文 —— 裸代号上屏是复发型缺陷（待办 §二.57）
                line += f" · {mapping.task_status(call['status'])}"
            line += "〕"
            lines.append(line)
            if call.get("summary"):
                lines.append(f"　↳ {call['summary']}")
        full_text = "\n".join(lines + ([text] if text else []))

        # 能力结果卡先于回复正文：它是过程事实，不是 AI 的转述。
        for card in result_cards:
            self._body_lay.addWidget(ToolResultCard(card))

        if role == "system" and not streaming:
            widget = ChatMessage("system", text=full_text)
        else:
            widget = ChatMessage(
                role,
                text=full_text,
                simulated=message.get("simulated", False),
                time=message.get("time", ""),
                streaming=streaming,
                model=message.get("model", ""),
                thinking=message.get("thinking", ""),
            )
        widget.actionTriggered.connect(self.actionTriggered.emit)
        widget.citationTriggered.connect(self.citationRequested.emit)
        cites = message.get("citations") or []
        if cites and role != "system" and not streaming:
            widget.append_citations(cites)
        self._body_lay.addWidget(widget)
        # 记一笔定位依据（搜索 / 历史提问要用）—— 与消息流同序
        self._rendered.append({"role": role, "text": full_text, "widget": widget})
        return widget

    def _show_quick_prompts(self) -> None:
        # 空态 + 快捷提问**包进一个容器**再入消息流：对话一开始整块摘除
        #（`_dismiss_welcome()`），不像原先那样散在 `_body_lay` 里摘不干净 ——
        # 那正是"消息都出来了、'开始一段新的对话'还挂在上面"的根因。
        welcome = QWidget()
        welcome_lay = QVBoxLayout(welcome)
        welcome_lay.setContentsMargins(0, 0, 0, 0)
        welcome_lay.setSpacing(16)
        welcome_lay.addStretch(1)
        welcome_lay.addWidget(EmptyState(
            icon="sparkles",
            title="开始一段新的对话",
            description="AI 助手会带上当前项目上下文，可以直接询问安全数据或让它执行操作。",
            compact=True,
        ))
        # 用流式布局，窄栏时自动换行，不会把最后一个按钮挤出可视区
        row = QWidget()
        row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        row_lay = FlowLayout(row, h_spacing=8, v_spacing=8)
        for prompt in services.chat.quick_prompts():
            btn = SoftButton(prompt["text"], icon=prompt["icon"], size="sm")
            btn.clicked.connect(
                lambda _=False, text=prompt["text"]: self.input.set_text(text)
            )
            row_lay.addWidget(btn)
        welcome_lay.addWidget(row)
        welcome_lay.addStretch(2)

        self._body_lay.addWidget(welcome, 1)
        self._welcome = welcome

    def _dismiss_welcome(self) -> None:
        """把欢迎块从消息流里整块摘掉（发出第一条消息时调用一次）。

        ⚠️ 必须**先摘出控件树再 deleteLater()** —— 与 `_clear_body()` 同一纪律：
        不摘就删，旧控件会在 DeferredDelete 处理前继续画在消息上方。
        """
        welcome, self._welcome = self._welcome, None
        if welcome is not None:
            welcome.setParent(None)
            welcome.deleteLater()
            # 欢迎块摘掉后，消息流里必须补一条**底部弹性空白**（2026-10-09）：
            # 原先欢迎块自带 stretch=1 吃掉了全部多余竖向空间；它一走，空间就被
            # 平分给消息 —— 新会话第一条消息（"我"的气泡）被强行拉高占半屏，
            # 回答落地、内容撑过一屏后才恢复。垫底之后空白全留在消息流底部。
            self._body_lay.addStretch(1)

    # -----------------------------------------------------------------
    def _on_submit(self, text: str) -> None:
        text = (text or "").strip()
        if not text or self._busy:
            return

        # 没有会话就先建一场（空话不必问模型，同理"没会话不必发"）
        if not self._session_id:
            try:
                created = services.chat.create_session()
            except CoreUnavailable as exc:
                self._notify(f"新建会话失败：{exc}")
                return
            if not created or not created.get("id"):
                # 没接后端：如实说明，**输入不许静默消失**（空态诚实断言 ⓪ 的落点）
                self._add_message({"role": "user", "text": text})
                self._body_lay.addWidget(ChatMessage(
                    "system", text="这一轮没有送达：AI 后端未接入（连接核心后再试）。"))
                self._scroll_to_bottom()
                return
            self._session_id = created["id"]
            self.invalidate_mention_catalog()
            self._title.setText(created.get("title") or "新对话")
            self.sessionMetaChanged.emit()
            # 右栏"本会话统计"绑定这条新会话（不经 load，也要跟得上）
            self.sessionLoaded.emit(created["id"])

        self._busy = True
        # 空会话的第一条消息一发出，欢迎块就该让位（2026-10-09 真机缺陷：
        # 它原先一直挂在消息上方，直到切换 / 重进会话才被 load() 顺带清掉）
        self._dismiss_welcome()
        self._add_message({"role": "user", "text": text})
        self._scroll_to_bottom()

        self._pending = TypingIndicator("正在思考……")
        self._body_lay.addWidget(self._pending)
        self._scroll_to_bottom()

        signals = _ChatSignals(self)
        binding = current_runtime()
        scope = current_scope()
        if binding is None or scope is None:
            self._busy = False
            if self._pending is not None:
                self._body_lay.removeWidget(self._pending)
                self._pending.deleteLater()
                self._pending = None
            self._notify("当前窗口没有打开项目，无法发送对话")
            return
        is_current = binding.is_current

        def current_ui(callback):
            def apply(value=None):
                if not is_current():
                    return
                with bind_runtime(binding, scope):
                    if value is None:
                        callback()
                    else:
                        callback(value)
            return apply

        signals.chunk.connect(current_ui(self._on_chunk))
        signals.thinking.connect(current_ui(self._on_thinking))
        signals.note.connect(current_ui(self._on_note))
        signals.finished.connect(current_ui(self._on_finished))

        session_id = self._session_id
        # 本轮用哪个通道、按什么单价折算：在提交时定格 —— 对话进行中换下拉
        # 框只影响下一轮，不影响已在路上的这一轮
        channel_id = self._current_channel_id()
        prices = self._channel_prices(channel_id)

        def work() -> None:
            with bind_runtime(binding, scope):
                try:
                    outcome = services.chat.send(
                        session_id, text,
                        on_chunk=signals.chunk.emit, on_note=signals.note.emit,
                        on_thinking=signals.thinking.emit,
                        channel_id=channel_id)
                except CoreUnavailable as exc:
                    outcome = {"error": {"code": "CORE_UNAVAILABLE", "message": str(exc)}}
            if outcome:
                outcome["prices"] = prices
                if not outcome.get("error"):
                    # 引用出处只在**本轮真的调用了知识库能力**时取：
                    # 2026-12-11 起知识库不再每轮自动检索，由用户明确要求、
                    # 模型调用 knowledge.search 能力后才产生引用。
                    # P4：引用在生成时由核心记录（精确来源/版本/切片/哈希），
                    # 界面只渲染已记录引用；不再用问题重新检索冒充来源。
                    outcome["citations"] = list(outcome.get("citations") or [])
            signals.finished.emit(outcome)

        threading.Thread(target=work, daemon=True, name="ai-chat-send").start()

    def _materialize_stream_bubble(self) -> None:
        """把"正在思考"占位换成真气泡（首个思考/正文增量到达时调用一次）。"""
        if self._pending is None:
            return
        self._body_lay.removeWidget(self._pending)
        self._pending.deleteLater()
        self._pending = None
        self._stream_msg = self._add_message(
            {"role": "assistant", "text": "", "streaming": True})

    def _on_thinking(self, delta: str) -> None:
        """收到一段思考增量（第十一批）：先想后答，思考先于正文上屏。

        ⚠️ 只有真有思考增量时才有气泡 —— 不吐思考的模型保持"正在思考…"
        占位直到正文出现，绝不先造一块空的思考。
        """
        self._materialize_stream_bubble()
        if self._stream_msg is not None:
            self._stream_msg.append_thinking(delta)
        self._scroll_to_bottom()

    def _on_chunk(self, delta: str) -> None:
        """收到一段文本增量：首个增量把"正在思考"换成真气泡，之后逐段追加。"""
        self._materialize_stream_bubble()
        if self._stream_msg is not None:
            self._stream_msg.append_text(delta)
        self._scroll_to_bottom()

    def _on_note(self, note: dict[str, Any]) -> None:
        """工具调用过程：用系统提示行如实呈现（这是任务中心的事实，不是 AI 转述）。"""
        if note.get("kind") == "tool_call":
            text = f"AI 决定调用工具「{note.get('name', '?')}」……"
            self._body_lay.addWidget(ChatMessage("system", text=text))
        else:
            card = tool_result_card(note)
            if card is not None:
                self._body_lay.addWidget(ToolResultCard(card))
            else:
                text = (f"工具「{note.get('name', '?')}」→ 任务 {note.get('task_id', '?')}"
                        f"（{mapping.task_status(note.get('status', '?'))}）")
                if note.get("summary"):
                    text += f"：{note['summary']}"
                self._body_lay.addWidget(ChatMessage("system", text=text))
        if note.get("kind") == "tool_result":
            # 外部内容已进上下文：降级即刻生效，提示条不等下一轮 load
            self._untrusted_banner.show()
        self._scroll_to_bottom()

    def _on_finished(self, outcome: dict[str, Any]) -> None:
        self._busy = False
        if self._pending is not None:
            self._body_lay.removeWidget(self._pending)
            self._pending.deleteLater()
            self._pending = None

        error = outcome.get("error") if outcome else None
        if error:
            message = error.get("message", "原因未知")
            if self._stream_msg is None:
                self._body_lay.addWidget(
                    ChatMessage("system", text=f"这一轮没有生成回复：{message}"))
            else:
                self._body_lay.addWidget(
                    ChatMessage("system", text=f"〔这轮出了点问题〕{message}"))
        elif outcome:
            source = "本地估算" if outcome.get("estimated") else "服务端回传"
            parts = [
                f"输入 {outcome.get('prompt_tokens', 0)}",
                f"输出 {outcome.get('completion_tokens', 0)} tokens（{source}）",
            ]
            cost = self._cost_text(outcome)
            if cost:
                parts.append(f"花费 ≈{cost}")
            ms = int(outcome.get("elapsed_ms") or 0)
            if ms > 0:
                parts.append(f"用时 {ms / 1000:.1f} 秒")
            parts.append(f"工具调用 {len(outcome.get('tool_calls', []))} 次")
            self._body_lay.addWidget(
                ChatMessage("system", text=f"〔本轮用量 {' · '.join(parts)}〕"))
            # 流式气泡构造时模型未定，收尾时按账本事实补标"这条是谁答的"
            if self._stream_msg is not None and outcome.get("model"):
                self._stream_msg.set_model(outcome["model"])
            # 引用来源（2026-10-05 可点引用批）：本轮回答用到的知识库资料。
            # 真凭据、逐条可点；一条命中都没有就不加这一块（不造空卡片）。
            cites = outcome.get("citations") or []
            if cites and self._stream_msg is not None:
                self._stream_msg.append_citations(cites)
        elif not outcome:
            self._body_lay.addWidget(
                ChatMessage("system", text="AI 后端未接入，无法发送。连接核心后再试。"))

        if self._stream_msg is not None:
            # 思考默认收起（原话需求"结束后默认收缩、可展开"）—— 没思考就没块，
            # 这行是空操作；出错收尾时同样收起，已上屏的思考不该悬着
            self._stream_msg.finish_thinking()
            # 流式阶段是轻量文本；结束后一次性换成表格 / 代码块等最终版式
            self._stream_msg.finish_stream()
        self._stream_msg = None
        self._scroll_to_bottom()
        # 一轮对话结束：会话的 token 累计 / 最后活动时间变了，侧栏要刷新
        self.sessionMetaChanged.emit()
        # 头部标签回填真实模型名（首轮对话后账本里才有的字段，如实等它出现）
        session = services.chat.session(self._session_id) if self._session_id else None
        if session:
            self._session_model = session.get("model", "")
            self._set_model_tag(self._session_model)

    def _cost_text(self, outcome: dict[str, Any]) -> str:
        """本轮花费文本：单价齐了才折算（提交时定格的通道），缺一个就只显 token。

        口径与配置页一致：单价是"每百万 token 的价格"，币种随服务商，
        界面只给数字不加货币符号。
        """
        prices = outcome.get("prices") or {}
        price_in, price_out = prices.get("input"), prices.get("output")
        if price_in is None or price_out is None:
            return ""
        cost = (price_in * outcome.get("prompt_tokens", 0)
                + price_out * outcome.get("completion_tokens", 0)) / 1_000_000
        return f"{cost:.6g}"

    def _on_clear(self) -> None:
        if self._busy:
            self._notify("上一轮回复还在生成，先等它结束")
            return
        # 没有清空消息的后端入口（账本只增不删，删除以会话为单位）——
        # 这里只清当前视图，如实说明，不假装"清空了历史"
        self._clear_body()
        self._show_quick_prompts()
        self._notify("已清空当前会话视图（账本记录未动；要删历史请用「删除会话」）")

    @property
    def current_session_id(self) -> str:
        """当前打开的会话 id（页面层删除编排要判断"删的是不是正在看的这条"）。"""
        return self._session_id

    def _on_range_changed(self, _minimum: int, _maximum: int) -> None:
        if self._stick:
            self._apply_scroll()

    def _apply_scroll(self) -> None:
        bar = self._scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _scroll_to_bottom(self) -> None:
        self._stick = True
        QTimer.singleShot(0, self._apply_scroll)

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)
