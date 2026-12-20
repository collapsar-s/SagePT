"""知识库 · 知识检索视图。

直接查询知识库内容（《功能架构》§17）。
第一批（2026-09-29）：**关键字检索** —— FTS5 trigram（≥3 字符子串可搜，
更短的核心走 LIKE 兜底），每条命中带出处（文档 / 集合 / 切片序号）。
向量批批次④（2026-10-03）起默认**融合检索**：关键词+语义两路召回、RRF
融合排序；语义不可用时自动降级纯关键词并在页头如实注明原因 —— 界面上
不放假的选择器和假分数。
"""

from __future__ import annotations

import html
import math
from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...widgets.badge import Tag
from ...widgets.banner import Banner
from ...widgets.base import FlowLayout, IconLabel, stretch_spacer
from ...widgets.button import LinkButton, PrimaryButton, SoftButton
from ...components.card import Card
from ...widgets.empty_state import EmptyState
from ...widgets.inputs import SearchBox, Select
from ...components.page import ScrollPane
from ...components.pipeline import PipelineSteps
from ....services import services
from ....infrastructure.providers.specs.knowledge import COLLECTION_KIND
from ...theme import tokens


def highlight(text: str, keyword: str) -> str:
    """把命中的关键词包成高亮片段（先转义，避免注入富文本）。"""
    safe = html.escape(text)
    keyword = (keyword or "").strip()
    if not keyword:
        return safe
    for token in sorted({t for t in keyword.replace("，", " ").split() if t}, key=len,
                        reverse=True):
        escaped = html.escape(token)
        if not escaped:
            continue
        safe = safe.replace(
            escaped,
            f'<span style="background-color:{tokens.PALETTE["warning_soft"]};">'
            f'{escaped}</span>',
        )
    return safe


# 投影集合 → 速查台 kind 的兜底推断表**已收进 `specs/knowledge.py::COLLECTION_KIND`**
# （唯一出处）—— 检索页与 AI 引用卡片共用，别在这里再抄一份。


class _ResultRow(QFrame):
    """单条检索结果（真数据：切片原文 + 出处）。

    B3：命中若是速查台投影（source_type=sync），带「跳到速查台」——
    溯源闭环的一半在这里发出信号，跳转动作由页面层编排。
    """

    viewRequested = pyqtSignal(str)   # doc_id —— 溯源"查看原文"
    copied = pyqtSignal(str)          # 复制的切片原文（弹提示由页面层做）
    quickrefRequested = pyqtSignal(str, str)  # (kind, source_id) —— I-9 深链

    def __init__(self, item: dict[str, Any], keyword: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("KbResult")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._doc_id = item["doc_id"]
        self._text = item["text"]
        self._quickref = (item.get("source_type"), item.get("source_id"))

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        # ---------------- 标题行：出处（文档标题 · 集合 · 切片序号）----------------
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)
        top.addWidget(
            IconLabel("file-text", tokens.PALETTE["primary"], 15), 0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        title = QLabel(item["doc_title"])
        title.setObjectName("KbResultTitle")
        top.addWidget(title, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(stretch_spacer())
        owner = item.get("owner_kind") or ""
        owner_text = "系统只读" if owner == "system" else (
            f"平台共享 v{item.get('version_no', 0)}" if owner == "platform" else
            ("本项目（平台副本）" if item.get("origin_kind") == "platform" else "本项目"))
        top.addWidget(Tag(owner_text, tone_name="neutral"), 0, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(Tag(item.get("collection_display", ""), tone_name="neutral"),
                      0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(top)

        # ---------------- 片段 ----------------
        snippet = QLabel(highlight(item["text"], keyword))
        snippet.setObjectName("KbResultSnippet")
        snippet.setWordWrap(True)
        snippet.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(snippet)

        # ---------------- 元信息 + 动作 ----------------
        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(10)

        # R-3：投影条目的出处（source/license）随检索结果上屏。
        src = (item.get("meta") or {}).get("source")
        lic = (item.get("meta") or {}).get("license")
        if src or lic:
            meta = QLabel(f"出处：{src or '—'} · {lic or '—'} · 第 {item.get('chunk_index', 0)} 个切片")
        else:
            meta = QLabel(f"出处：第 {item.get('chunk_index', 0)} 个切片")
        meta.setObjectName("KbResultMeta")
        meta_row.addWidget(meta, 0, Qt.AlignmentFlag.AlignVCenter)
        meta_row.addWidget(stretch_spacer())

        # I-9：速查台投影可跳回原条目（页内深链，页面层编排）。
        if self._quickref[0] == "sync" and self._quickref[1]:
            kind = (item.get("meta") or {}).get("kind") \
                or COLLECTION_KIND.get(item.get("collection"), "")
            if kind:
                jump = LinkButton("跳到速查台", icon="zap")
                jump.clicked.connect(lambda _=False: self.quickrefRequested.emit(
                    kind, self._quickref[1]))
                meta_row.addWidget(jump, 0, Qt.AlignmentFlag.AlignVCenter)

        view = LinkButton("查看原文", icon="external-link")
        view.clicked.connect(lambda _=False: self.viewRequested.emit(self._doc_id))
        meta_row.addWidget(view, 0, Qt.AlignmentFlag.AlignVCenter)
        copy = LinkButton("复制原文", icon="copy")
        copy.clicked.connect(lambda _=False: self.copied.emit(self._text))
        meta_row.addWidget(copy, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(meta_row)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.viewRequested.emit(self._doc_id)
        super().mouseReleaseEvent(event)


class KnowledgeSearchView(ScrollPane):
    """知识检索（第一批：关键字检索）。B3：投影命中可跳回速查台（I-9）。"""

    viewDocRequested = pyqtSignal(str)
    quickrefRequested = pyqtSignal(str, str)  # (kind, source_id) —— I-9 深链

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(margins=(0, 0, 0, 0), parent=parent)
        self.window_ref = window
        self._keyword = ""
        # 分页状态（2026-10-04 检索分页批）：页码 1 起；每页条数跟下拉走
        self._page = 1
        self._page_size = 10
        self._build()

    # -----------------------------------------------------------------
    def _build(self) -> None:
        # 三张卡片各自经服务层取数，不把数据源对象传来传去 ——
        # 传对象会让"谁在什么时候取了什么"变得难查，也让卡片与数据源实现耦合。
        self.add(self._stats_row())
        self.add(self._search_card())
        self.add(self._pipeline_card())
        self._results_card = self._make_results_card()
        self.add(self._results_card)
        self._run_search()

    # -----------------------------------------------------------------
    def _stats_row(self) -> QWidget:
        holder = QWidget()
        lay = QHBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)
        for spec in services.knowledge.stats():
            fg, _bg = tokens.tone(spec.get("tone", "primary"))
            card = Card(padding=tokens.SPACE["lg"], spacing=0)
            card.setMinimumHeight(76)
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(10)
            row.addWidget(IconLabel(spec["icon"], fg, 16), 0, Qt.AlignmentFlag.AlignVCenter)
            box = QVBoxLayout()
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(2)
            value = QLabel(str(spec["value"]))
            value.setObjectName("KbStatValue")
            box.addWidget(value)
            label = QLabel(spec["label"])
            label.setObjectName("KbStatLabel")
            box.addWidget(label)
            row.addLayout(box, 1)
            card.add_layout(row)
            lay.addWidget(card, 1)
        return holder

    # -----------------------------------------------------------------
    def _search_card(self) -> Card:
        card = Card(
            title="关键词检索",
            icon="search",
            icon_color=tokens.PALETTE["primary"],
            subtitle="输入关键词在知识库中检索切片原文（≥3 字符可子串命中；更短也能搜，走兜底）",
            spacing=14,
        )

        row = QWidget()
        row_lay = QHBoxLayout(row)
        row_lay.setContentsMargins(0, 0, 0, 0)
        row_lay.setSpacing(8)

        self.search = SearchBox("例如：端口扫描", fill=True)
        self.search.line_edit().returnPressed.connect(self._run_search)
        row_lay.addWidget(self.search, 1)

        # 每页条数（2026-10-04 分页批，所有者拍板：选项 5/10/20/30/50、默认 10）
        self.top_k = Select(services.knowledge.top_k_options(), width=92, variant="filled")
        self.top_k.setCurrentText("10")
        self.top_k.currentTextChanged.connect(lambda _t: self._run_search())
        row_lay.addWidget(self.top_k)

        search_btn = PrimaryButton("检索", icon="search")
        search_btn.clicked.connect(lambda _checked=False: self._run_search())
        row_lay.addWidget(search_btn)
        card.add(row)

        # 快捷查询
        quick_row = QWidget()
        quick_row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        quick_lay = FlowLayout(quick_row, h_spacing=8, v_spacing=8)
        label = QLabel("快捷查询")
        label.setObjectName("KbStatLabel")
        quick_lay.addWidget(label)
        for query in services.knowledge.quick_queries():
            chip = SoftButton(query, size="sm")
            chip.clicked.connect(lambda _=False, q=query: self._use_query(q))
            quick_lay.addWidget(chip)
        card.add(quick_row)

        card.add(Banner(
            "检索走**关键词+语义融合**：大白话按语义路加权、命令与标识符按"
            "关键词路加权；语义不可用时自动降级纯关键词，并在页头注明原因。",
            tone_name="info",
        ))
        return card

    def _pipeline_card(self) -> Card:
        card = Card(
            title="检索流程",
            icon="git-branch",
            icon_color=tokens.PALETTE["primary"],
            subtitle="实际执行的检索链路：关键词与语义两路召回、RRF 融合排序"
                     "（语义不可用时自动降级并注明）",
            spacing=12,
        )
        card.add(PipelineSteps(services.knowledge.rag_pipeline()))
        return card

    def _make_results_card(self) -> Card:
        card = Card(
            title="检索结果",
            icon="layers",
            icon_color=tokens.PALETTE["primary"],
            spacing=12,
        )
        assert card.header is not None
        self._result_meta = QLabel("")
        self._result_meta.setObjectName("KbResultMeta")
        card.header.add_extra(self._result_meta)
        self._semantic_used = False
        self._semantic_note = ""
        self._results_box = QWidget()
        self._results_lay = QVBoxLayout(self._results_box)
        self._results_lay.setContentsMargins(0, 0, 0, 0)
        self._results_lay.setSpacing(10)
        card.add(self._results_box, 1)
        return card

    # -----------------------------------------------------------------
    def _use_query(self, query: str) -> None:
        self.search.set_text(query)
        self._run_search()

    def _run_search(self, *, reset_page: bool = True) -> None:
        keyword = self.search.text().strip()
        try:
            page_size = int(self.top_k.currentText())
        except ValueError:
            page_size = 10
        if reset_page:
            self._page = 1
        self._page_size = page_size

        # 默认融合（2026-10-03 所有者拍板）：一个搜索框，一句话/关键词都搜 ——
        # 语义路不可用时核心自动降级纯关键词并带原因，这里如实显示。
        # 分页（2026-10-04）：offset = (页码-1)×每页条数；total_hits 算页数。
        result = services.knowledge.search_hybrid(
            query=keyword, top_k=page_size, offset=(self._page - 1) * page_size)
        total = int(result.get("total_hits") or 0)
        hits = list(result.get("hits") or [])
        if total and not hits and (self._page - 1) * page_size >= total:
            # 总数缩水（文档被删/重切）把当前页甩到界外 → 静默退回最后一页
            self._page = max(1, math.ceil(total / page_size))
            result = services.knowledge.search_hybrid(
                query=keyword, top_k=page_size,
                offset=(self._page - 1) * page_size)
            total = int(result.get("total_hits") or 0)
            hits = list(result.get("hits") or [])
        self._keyword = keyword
        self._semantic_used = bool(result.get("semantic_used"))
        self._semantic_note = str(result.get("semantic_note") or "")
        self._render_results(hits, total=total)

    def _goto_page(self, page: int) -> None:
        if page == self._page:
            return
        self._page = page
        self._run_search(reset_page=False)
        self._scroll_results_into_view()

    def _scroll_results_into_view(self) -> None:
        """翻页后把结果卡片带回视野顶部（统计/搜索卡不跟着滚没）。"""
        scroll = getattr(self, "scroll", None)
        if scroll is None or not isinstance(scroll, QScrollArea):
            return
        scroll.ensureWidgetVisible(self._results_card, 0, 0)

    def _render_results(self, results: list[dict[str, Any]], *, total: int) -> None:
        while self._results_lay.count():
            item = self._results_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

        pages = max(1, math.ceil(total / self._page_size)) if total else 1
        self._page = min(self._page, pages)  # 总数缩水（文档被删）时收回页码
        page = self._page
        route = "关键词+语义融合" if self._semantic_used else "关键词检索（语义未启用）"
        if pages > 1:
            self._result_meta.setText(f"共 {total} 条 · 第 {page}/{pages} 页 · {route}")
        else:
            self._result_meta.setText(f"共 {total} 条 · {route}")
        self._result_meta.setToolTip(self._semantic_note)

        if not results:
            self._results_lay.addWidget(EmptyState(
                icon="search",
                title="没有检索到相关内容" if self._keyword else "输入关键词开始检索",
                description="换一个关键词，或到「知识管理」上传相关文档。"
                            if self._keyword else
                            "检索的是已入库文档里的原文；还没有文档就先去「知识管理」上传。",
                compact=True,
            ))
            return

        for item in results:
            row = _ResultRow(item, self._keyword)
            row.viewRequested.connect(self.viewDocRequested)
            row.quickrefRequested.connect(self.quickrefRequested)
            row.copied.connect(self._on_copy)
            self._results_lay.addWidget(row)

        # 页码条：结果超过一页才出现（所有者口径）
        if pages > 1:
            self._results_lay.addWidget(self._page_bar(page, pages))

    def _page_bar(self, page: int, pages: int) -> QWidget:
        """页码条：上一页 · 页码（当前项高亮）· 下一页。

        页多时窗口式收缩（1 … p-1 p p+1 … 末页）—— 一长排数字会把卡片撑爆。
        """
        bar = QWidget()
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(0, 2, 0, 0)
        lay.setSpacing(6)
        lay.addStretch(1)

        prev = SoftButton("上一页", size="sm")
        prev.setEnabled(page > 1)
        prev.clicked.connect(lambda _checked=False: self._goto_page(page - 1))
        lay.addWidget(prev)

        for item in self._page_items(page, pages):
            if item == "…":
                dots = QLabel("…")
                dots.setObjectName("KbResultMeta")
                lay.addWidget(dots)
                continue
            if item == page:
                num: QWidget = PrimaryButton(str(item), size="sm")
                num.setEnabled(False)  # 当前页：高亮即可，不该再点
            else:
                num = SoftButton(str(item), size="sm")
                num.clicked.connect(
                    lambda _checked=False, p=item: self._goto_page(p))
            lay.addWidget(num)

        nxt = SoftButton("下一页", size="sm")
        nxt.setEnabled(page < pages)
        nxt.clicked.connect(lambda _checked=False: self._goto_page(page + 1))
        lay.addWidget(nxt)
        lay.addStretch(1)
        return bar

    @staticmethod
    def _page_items(page: int, pages: int) -> list[int | str]:
        if pages <= 9:
            return list(range(1, pages + 1))
        shown = sorted({1, pages, page - 1, page, page + 1} & set(range(1, pages + 1)))
        items: list[int | str] = []
        prev = 0
        for p in shown:
            if p - prev > 1:
                items.append("…")
            items.append(p)
            prev = p
        return items

    # -----------------------------------------------------------------
    def _on_copy(self, text: str) -> None:
        from PyQt6.QtWidgets import QApplication

        QApplication.clipboard().setText(text)
        self._notify("切片原文已复制到剪贴板")

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)

    def on_enter(self) -> None:
        self.scroll_to_top()
