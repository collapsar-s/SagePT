"""知识库页面 —— 知识检索 / 知识管理 / 知识库设置。

对应《SagePT 最新版功能架构与模块职责说明》§16–19：
知识库 = AI 的知识。

第一批（2026-09-29）：「知识检索」「知识管理」两 Tab 接真
（文档上传 / 台账 / 详情 / 删除 / 关键字检索 / 溯源）；
「知识库设置」向量批批次⑤（2026-10-03）起接真（模型卡 / 健康度 /
重建 / 对账 / 手动放置 / 下载与删除模型）；
第 4 个页签「Payload 速查」随 B2 加入。
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtWidgets import QFileDialog, QStackedWidget, QWidget

from ...widgets.button import PrimaryButton, SecondaryButton
from ...components.page import PageHeader
from ...widgets.tabs import Tabs
from ....services import services
from ....infrastructure.providers import backend as backend_state
from ....infrastructure.rpc.client import CoreUnavailable
from ....infrastructure.rpc import mapping
from ..base import BasePage
from . import dialogs
from .domain_views import PlatformSelectionView
from .manage_view import KnowledgeManageView
from .quickref_view import QuickrefView
from .search_view import KnowledgeSearchView
from .settings_view import KnowledgeSettingsView

TAB_TITLES = ["知识检索", "知识管理", "平台共享选择", "Payload 速查", "知识库设置"]

#: 「Payload 速查」页签下标（I-9 深链与刷新判断共用，别散落数字）。
_TAB_QUICKREF = TAB_TITLES.index("Payload 速查")

#: 「知识管理」页签下标（AI 回答的引用点"人工上传的资料"落这里）。
_TAB_MANAGE = TAB_TITLES.index("知识管理")

#: 文件选择器的过滤器（显示名 → 扩展名与 `mapping.KNOWLEDGE_FORMAT_NAME` 同词表）。
_UPLOAD_FILTERS = {
    "Markdown": "*.md",
    "TXT": "*.txt",
    "HTML": "*.html",
}

#: 上传单文件上限（与核心一致：8MB；gRPC 单消息 16MB 的一半留余量）。
_MAX_UPLOAD_BYTES = 8 << 20


class KnowledgePage(BasePage):
    """知识库。"""

    page_key = "knowledge"

    def __init__(self, window: QWidget | None = None):
        super().__init__(window, scroll=False)

        upload_btn = PrimaryButton("上传文档", icon="upload")
        upload_btn.clicked.connect(self._on_upload)

        # 导出走**通用导出件**（`TablePage.EXPORT_COLUMNS`，技能中心同一条路）——
        # 新加导出只声明列定义，口径（范围跟当前筛选、列表为空不写文件）由共用件统一。
        self._export_btn = SecondaryButton("导出文档台账", icon="download")
        self._export_btn.clicked.connect(self._on_export_docs)

        self.header = PageHeader(
            "知识库",
            description="为 AI、Agent 与安全人员提供专业知识：安全知识、漏洞知识、"
                        "产品文档、项目资料与历史报告。",
            actions=[upload_btn, self._export_btn],
        )
        self.add(self.header)

        self.tabs = Tabs(TAB_TITLES, current=0)
        self.tabs.changed.connect(self._on_tab_changed)
        self.add(self.tabs)

        self.stack = QStackedWidget()
        self.stack.setObjectName("TabStack")
        self.add(self.stack, 1)

        self.search_view = KnowledgeSearchView(window)
        self.manage_view = KnowledgeManageView(window)
        self.selection_view = PlatformSelectionView(window)
        self.quickref_view = QuickrefView(window)
        self.settings_view = KnowledgeSettingsView(window)
        for view in (self.search_view, self.manage_view, self.selection_view,
                     self.quickref_view, self.settings_view):
            self.stack.addWidget(view)

        # 台账的删除 / 详情由**页面层**编排：确认弹窗、命令调用、刷新
        # 都在页面层收口（视图只发信号 —— 与技能中心同一套纪律）。
        self.manage_view.deleteRequested.connect(self._on_delete)
        self.manage_view.detailRequested.connect(self._on_detail)
        self.manage_view.copyPlatformRequested.connect(self._on_copy_platform)
        self.manage_view.publishProjectRequested.connect(self._on_publish_project)
        self.search_view.viewDocRequested.connect(self._on_detail)
        # I-9 深链：检索命中跳回速查台原条目（页内 set_tab + 定位，不新建机制）。
        self.search_view.quickrefRequested.connect(self._on_jump_quickref)
        # 速查台只读（I-12）：唯一的写入口是导入，同样在页面层收口。
        self.quickref_view.importRequested.connect(self._on_payload_import)

    # -----------------------------------------------------------------
    def _on_tab_changed(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        view = self.stack.currentWidget()
        enter = getattr(view, "on_enter", None)
        if callable(enter):
            enter()

    def set_tab(self, index: int) -> None:
        if 0 <= index < self.tabs.count():
            self.tabs.set_current(index)
            self.stack.setCurrentIndex(index)

    # -----------------------------------------------------------------
    # 跨页入口（AI 回答里「引用来源」点进来走这两条）。
    # ⚠️ 与页内 I-9 深链**同一个出口**（`_on_detail` / `_on_jump_quickref`）——
    # 别在别处再写一遍跳转逻辑，两处各写一份就会分叉。
    # -----------------------------------------------------------------
    def open_doc(self, doc_id: str) -> None:
        """打开某份文档的详情（切片原文）—— 落到「知识管理」页签。"""
        if not doc_id:
            return
        self.set_tab(_TAB_MANAGE)
        self._on_detail(doc_id)

    def open_quickref(self, kind: str, item_id: str) -> None:
        """跳到「Payload 速查」并定位原条目。"""
        self._on_jump_quickref(kind, item_id)

    def on_enter(self) -> None:
        # 导出按钮跟着连接态走（技能中心同款守卫）：离线时导出只会拿到空形状。
        self._export_btn.setVisible(backend_state.BACKEND_READY)
        view = self.stack.currentWidget()
        enter = getattr(view, "on_enter", None)
        if callable(enter):
            enter()

    def _on_export_docs(self) -> None:
        """页头「导出文档台账」：导**当前筛选出的**文档清单（格式在「另存为」里选）。

        不管眼前是哪个页签——按钮标题写明导的是什么，不跟着页签变（
        「页头按钮跟着当前页签走」是给多页签**都有列表**的页面用的）。
        """
        self.manage_view.doc_table.export_filtered(self.toast)

    # -----------------------------------------------------------------
    # 上传（页头「上传文档」是唯一入口 —— 空态与有数据共用它，不为同一件事
    # 留两个按钮）。
    # -----------------------------------------------------------------
    def _on_upload(self) -> None:
        if not self._require_backend("上传文档"):
            return
        patterns = " ".join(_UPLOAD_FILTERS.values())
        display = ";;".join(f"{name} ({pattern})" for name, pattern in _UPLOAD_FILTERS.items())
        path, _chosen = QFileDialog.getOpenFileName(
            self, "选择要入库的文档", "", f"支持的文档 ({patterns});;{display}",
        )
        if not path:
            return
        file = Path(path)
        suffix = file.suffix.lower().lstrip(".")
        # 扩展名 → 格式代号（唯一出处：mapping 词表）。认不得的当场说明，不发请求。
        file_type = next(
            (code for code, name in mapping.KNOWLEDGE_FORMAT_NAME.items()
             if code == suffix or name.lower() == suffix),
            "",
        )
        if not file_type:
            self.toast(f"暂不支持 .{suffix or '无扩展名'} 文件：第一批只收 Markdown / TXT / HTML，"
                       "PDF / Word 随后续批次开放")
            return
        try:
            content = file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            self.toast(f"读文件失败：{exc}")
            return
        if not content.strip():
            self.toast("文件是空的 —— 空文档切片后什么都不会剩下")
            return
        if len(content.encode("utf-8")) > _MAX_UPLOAD_BYTES:
            self.toast("文件超过单文档上限（8 MB）：第一批只收文本类文件")
            return
        try:
            result = services.knowledge.doc_upload(
                title=file.stem or file.name,
                file_type=file_type,
                content=content,
            )
        except CoreUnavailable as exc:
            self.toast(f"上传文档失败：{exc}")
            return
        doc = result.get("doc", {})
        self.toast(f"文档「{doc.get('title', '')}」已入库，切成 {doc.get('chunk_count', 0)} 片"
                   "并可被检索")
        self._refresh_all()

    # -----------------------------------------------------------------
    def _on_delete(self, doc_id: str, title: str) -> None:
        if not doc_id:
            return
        if not self._require_backend("删除文档"):
            return
        try:
            detail = services.knowledge.doc_detail(doc_id)
        except CoreUnavailable as exc:
            self.toast(f"读取文档详情失败：{exc}")
            return
        chunk_count = int(detail.get("chunk_count", 0)) if detail else 0
        # ⚠️ 经**模块属性**调（不是 from ... import）：验收要能把它换掉。
        if not dialogs.confirm_delete_doc(self.window_ref, name=title, chunk_count=chunk_count):
            return
        try:
            result = services.knowledge.doc_delete(doc_id)
        except CoreUnavailable as exc:
            self.toast(f"删除文档失败：{exc}")
            return
        self.toast(f"文档「{result.get('title', title)}」已删除"
                   f"（连带 {result.get('chunk_count', 0)} 个切片）")
        self._refresh_all()

    def _on_copy_platform(self, logical_id: str, version_no: int) -> None:
        if not logical_id or not version_no:
            return
        if not self._require_backend("复制平台知识"):
            return
        try:
            result = services.knowledge.copy_platform(logical_id, version_no)
        except CoreUnavailable as exc:
            self.toast(f"复制平台知识失败：{exc}")
            return
        doc = result.get("doc", {})
        self.toast(f"已复制为当前项目独立文档「{doc.get('title', '')}」；不影响平台或其他项目")
        self._refresh_all()

    def _on_publish_project(self, doc_id: str) -> None:
        if not doc_id:
            return
        if not self._require_backend("发布到平台"):
            return
        try:
            preview = services.knowledge.publish_project(doc_id, preview=True)
        except CoreUnavailable as exc:
            self.toast(f"生成脱敏预览失败：{exc}")
            return
        if not dialogs.confirm_publish_to_platform(self.window_ref, preview):
            return
        try:
            result = services.knowledge.publish_project(doc_id, preview=False)
        except CoreUnavailable as exc:
            self.toast(f"发布到平台失败：{exc}")
            return
        self.toast(f"已发布为独立平台版本 {result.get('logical_id', '')} v{result.get('version_no', 0)}")
        self._refresh_all()

    def _on_detail(self, doc_id: str) -> None:
        """检索结果「查看原文」/ 台账「详情」→ 溯源详情（两个入口一个出口）。"""
        if not doc_id:
            return
        try:
            detail = services.knowledge.doc_detail(doc_id)
        except CoreUnavailable as exc:
            self.toast(f"读取文档详情失败：{exc}")
            return
        if detail is None:
            self.toast("找不到这份文档 —— 它可能已被删除")
            return
        dialogs.show_doc_detail(self.window_ref, detail)

    def _on_jump_quickref(self, kind: str, item_id: str) -> None:
        """检索命中「跳到速查台」（I-9）：页内切页签 + 定位原条目。"""
        if not item_id:
            return
        self.set_tab(_TAB_QUICKREF)  # 「Payload 速查」
        self.quickref_view.focus_item(kind, item_id)

    # -----------------------------------------------------------------
    # Payload 导入（B2）：速查台唯一的内容入口（I-12 只读，导入侧供数）。
    # -----------------------------------------------------------------
    def _on_payload_import(self) -> None:
        if not self._require_backend("导入 JSON"):
            return
        # ⚠️ 经**模块属性**调（不是 from ... import）：验收要能把它换掉。
        picked = dialogs.import_payload_dialog(self.window_ref)
        if not picked:
            return
        try:
            summary = services.knowledge.payload_import(
                picked["data"], mode=picked["mode"])
        except CoreUnavailable as exc:
            self.toast(f"导入失败：{exc}")
            return
        written = summary["payloads_written"] + summary["tools_written"]
        skipped = summary["payloads_skipped"] + summary["tools_skipped"]
        bad = summary["bad_payloads"] + summary["bad_tools"]
        if bad:
            # ⑧ 有坏条目：完成汇报升级为弹窗点名（模块属性可替换），不用一闪而过的 toast。
            dialogs.show_import_report(self.window_ref, written, skipped,
                                       summary.get("bad_items") or [])
        elif written == 0 and skipped > 0:
            self.toast(f"没有导入新内容：{skipped} 条都已存在（合并模式跳过）")
        else:
            note = f"导入完成：新写入 {written} 条，跳过已存在 {skipped} 条"
            if written > 0:
                # 与汇报弹窗同一句（见 dialogs.IMPORT_INDEX_NOTE）—— 诚实边界不许美化。
                note += f"。{dialogs.IMPORT_INDEX_NOTE}"
            self.toast(note)
        self.quickref_view.refresh()

    # -----------------------------------------------------------------
    def _require_backend(self, what: str) -> bool:
        """写操作前的守卫：核心没连上就别写（写了只会拿到"连不上"）。"""
        if backend_state.BACKEND_READY:
            return True
        self.toast(f"{what}：未连接核心，本次操作没有写入任何数据")
        return False

    def _refresh_all(self) -> None:
        """三个视图都刷一遍 —— 上传/删除/导入之后，能看到的必须跟着变。"""
        self.manage_view.doc_table.refresh()
        self.selection_view.refresh()
        self.search_view._run_search()
        if self.tabs.current_index() == _TAB_QUICKREF:
            self.quickref_view.refresh()
