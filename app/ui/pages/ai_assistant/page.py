"""AI 助手页面 —— 左：会话列表 / 中：AI 对话 / 右：当前上下文。

左右两栏都可独立收起 / 展开，默认展开：
    收起后该栏隐藏，但会留下一条常驻窄条（CollapsedRail），
    否则唯一的展开按钮会跟着面板一起消失。
"""

from __future__ import annotations

from PyQt6.QtCore import QPoint
from PyQt6.QtWidgets import QMenu, QWidget

from ....services import services
from ....infrastructure.providers.specs.knowledge import COLLECTION_KIND
from ....infrastructure.rpc.client import CoreUnavailable
from ...components import exporter
from ...components.three_column import ThreeColumn
from ..base import BasePage
from . import dialogs as dialogs_module
from . import export as ai_export
from .chat_view import ChatView
from .context_panel import ContextPanel
from .session_list import SessionList

#: 三栏初始宽度
_SPLIT_SIZES = [262, 660, 300]
#: 左右两栏的最小宽度（恢复时的下限保护）
_MIN_WIDTH = {"left": 200, "right": 220}
#: 中间栏最小宽度
_CHAT_MIN = 380

#: 会话「⋯」菜单的项（**唯一出处** —— 弹菜单与验收断言都读它）；`None` = 分隔线
SESSION_MENU_ACTIONS: tuple[str | None, ...] = (
    "重命名会话", "导出对话", None, "删除会话")


class AIAssistantPage(BasePage):
    """AI 助手。

    对应参考设计图 A-05：三栏布局，中间是主要工作区。
    本页为满幅布局，不加页面留白，三栏各自负责内边距与分隔线。
    """

    page_key = "ai_assistant"

    def __init__(self, window: QWidget | None = None):
        super().__init__(window, scroll=False, margins=(0, 0, 0, 0), spacing=0)

        self.session_list = SessionList(window)
        self.chat_view = ChatView(window)
        self.context_panel = ContextPanel(window)

        # 三栏布局（左右可折叠）统一由 ThreeColumn 负责。
        # 2026-10-06（方案 B）：本页启用**浮起模式** —— 三栏变成三块分开的圆角面板。
        # ⚠️ 只有本页开；工作流设计页共用同一组件，那里保持默认（紧贴 + 分隔线）。
        self.columns = ThreeColumn(
            self.session_list,
            self.chat_view,
            self.context_panel,
            left_title="AI 助手",
            right_title="当前上下文",
            sizes=tuple(_SPLIT_SIZES),
            min_widths=(_MIN_WIDTH["left"], _CHAT_MIN, _MIN_WIDTH["right"]),
            floating=True,
        )
        self.splitter = self.columns.splitter
        self.left_rail = self.columns.left_rail
        self.right_rail = self.columns.right_rail
        self.add(self.columns, 1)

        # ---------------- 信号 ----------------
        self.session_list.sessionSelected.connect(self._on_session_selected)
        self.session_list.createRequested.connect(self._on_create_session)
        # 会话行「⋯」→ 弹会话操作菜单（**唯一入口**）。
        # 2026-10-05 改版：顶部「更多」菜单已移除，右键不引入；
        # 重命名 / 导出 / 删除 三个触发点全汇到 `_on_session_action` 这一条编排。
        self.session_list.actionRequested.connect(self._show_session_menu)
        # 顶部标题的 ✏ 直接改名 —— 与行内「⋯」走**同一条**编排
        self.chat_view.renameRequested.connect(self._on_rename_requested)
        self.chat_view.actionTriggered.connect(self._on_ai_action)
        # 回答下方「引用来源」点一条 → 跳到那份资料（按来源分流）
        self.chat_view.citationRequested.connect(self._on_citation)
        # 一轮对话结束 / 会话增删改名 → 侧栏重读账本（token、时间、标题都会变）
        self.chat_view.sessionMetaChanged.connect(self.session_list.reload)
        # 右栏"本会话统计"跟当前会话走；点"平台数据"行跳对应页面
        self.chat_view.sessionLoaded.connect(self.context_panel.bind_session)
        self.chat_view.sessionMetaChanged.connect(self.context_panel.refresh)
        self.context_panel.navigateRequested.connect(self._on_context_navigate)

        # 首次进入加载默认会话（"选哪条会话"由服务层判断，页面只负责显示）
        self.chat_view.load(services.chat.default_session_id())

    # -----------------------------------------------------------------
    # 折叠 / 展开（委托给 ThreeColumn）
    # -----------------------------------------------------------------
    def set_collapsed(self, side: str, collapsed: bool) -> None:
        self.columns.set_collapsed(side, collapsed)

    def toggle_collapsed(self, side: str) -> None:
        self.columns.toggle_collapsed(side)

    def is_collapsed(self, side: str) -> bool:
        return self.columns.is_collapsed(side)

    # -----------------------------------------------------------------
    def _on_session_selected(self, session_id: str) -> None:
        self.chat_view.load(session_id)

    def open_session(self, session_id: str) -> None:
        """跨页跳转：选中并打开一条已存在的 AI 会话。"""
        if services.chat.session(session_id) is None:
            return
        self.session_list.reload()
        self.session_list.set_active(session_id)
        self.chat_view.load(session_id)

    def _on_create_session(self) -> None:
        try:
            created = services.chat.create_session()
        except CoreUnavailable as exc:
            self.toast(f"新建会话失败：{exc}")
            return
        if not created or not created.get("id"):
            self.toast("AI 后端未接入，无法新建会话")
            return
        self.session_list.reload()
        self.chat_view.load(created["id"])

    def _on_ai_action(self, label: str) -> None:
        self.toast(f"AI 建议操作「{label}」：该功能尚未实现，未真正执行")

    # -----------------------------------------------------------------
    # 会话操作：**唯一一条编排**
    # -----------------------------------------------------------------
    #
    # 「弹菜单」与「处理选择」**必须分成两个方法**：`QMenu.exec()` 是模态的 ——
    # 离屏 E2E 里既点不掉、定时器也叫不醒（本项目已实测过，见
    # `asset_center/ledger_view.py::_on_batch_action` 的同款注释）。拆开后验收
    # 脚本可以直接驱动 `_on_session_action` 这段**真编排**，而不是去点模态菜单。
    #
    # 每一项都带**目标会话 id** —— 绝不能默认作用于"当前打开的那条"，
    # 否则会出现"改的是 A、界面显示的是 B"（项目规矩：行内动作必须带行号）。

    def _show_session_menu(self, session_id: str, title: str, anchor: QWidget) -> None:
        """把会话操作菜单摆出来（只负责弹，不处理选择）。

        ⚠️ 形参顺序必须与 `SessionList.actionRequested(str, str, object)` **逐位一致**：
        `(会话 id, 标题, 锚点控件)`。2026-10-06 曾把 `anchor` 写在第一位 ——
        信号发的是"会话 id"落到 `anchor` 上，`anchor.mapToGlobal` 当场
        `AttributeError: 'str' object has no attribute 'mapToGlobal'`（真机报错）。
        """
        menu = QMenu(self)
        for item in SESSION_MENU_ACTIONS:
            if item is None:
                menu.addSeparator()
            else:
                menu.addAction(item)
        chosen = menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height() + 6)))
        if chosen is not None:
            self._on_session_action(chosen.text(), session_id, title)

    def _on_rename_requested(self, session_id: str, title: str) -> None:
        """顶部 ✏ 点一下 → 走同一条编排（与行内「⋯」的"重命名"是同一件事）。"""
        self._on_session_action("重命名会话", session_id, title)

    def _on_session_action(self, action: str, session_id: str, title: str) -> None:
        """会话操作的唯一编排：重命名 / 导出 / 删除都汇到这里。"""
        if action == "重命名会话":
            self._rename_session(session_id, title)
            return
        if action == "导出对话":
            self._export_session(session_id, title)
            return
        if action == "删除会话":
            self._delete_session(session_id, title)
            return
        self.toast(f"会话操作「{action}」：该功能尚未实现")

    def _rename_session(self, session_id: str, title: str) -> None:
        if not session_id:
            self.toast("还没有会话可改名")
            return
        name, ok = dialogs_module.ask_session_name(self.window_ref, current=title)
        if not ok or not name.strip():
            return
        try:
            services.chat.rename_session(session_id, name.strip())
        except CoreUnavailable as exc:
            self.toast(f"改名失败：{exc}")
            return
        self.session_list.reload()
        # 改的是正在看的这条 → 顶部标题同步（否则"侧栏变了、顶部还是旧名"）
        if session_id == self.chat_view.current_session_id:
            self.chat_view.set_title(name.strip())
        self.toast("会话已改名")

    def _export_session(self, session_id: str, title: str) -> None:
        """把一场会话导出成 Markdown 文件。

        ⚠️ `exporter.ask_save_path` 是**模块级函数**且是模态对话框 —— 离屏
        E2E 里点不掉，验收脚本会替换它（与 workflow 弹窗同一条纪律）。
        """
        if not session_id:
            self.toast("还没有会话可导出")
            return
        messages = services.chat.messages(session_id)
        if not messages:
            self.toast("这场会话还没有消息，没有可导出的内容")
            return
        chosen = exporter.ask_save_path(
            self.window_ref,
            ai_export.default_base_name(title, len(messages)),
            formats={"md": exporter.FORMATS["md"]},
        )
        if chosen is None:
            return  # 使用者取消，不是失败
        path, _fmt = chosen
        try:
            exporter.write_text(path, ai_export.build_md(title, messages))
        except OSError as exc:
            self.toast(f"导出失败：{exc}")
            return
        self.toast(f"已导出 {len(messages)} 条消息到 {path}")

    def _delete_session(self, session_id: str, title: str) -> None:
        """删除会话（会话行「⋯」菜单的唯一删除路径）。

        二次确认在 dialogs.py（可替换）；删除**不进审计链**是所有者拍板的
        需求原话（核心侧 DeleteAISession 的注释同一条口径），这里如实转述结果。
        """
        if not session_id:
            self.toast("还没有会话可删除")
            return
        if not dialogs_module.confirm_delete_session(self.window_ref, title=title):
            return
        try:
            result = services.chat.delete_session(session_id)
        except CoreUnavailable as exc:
            self.toast(f"删除失败：{exc}")
            return
        deleted = int(result.get("deleted_messages", 0)) if result else 0
        self.toast(f"已删除会话（连带 {deleted} 条消息）")
        self.session_list.reload()
        # 删的是正在看的这条：回到"还有的那条最近会话"；没有会话就是空态
        if session_id == self.chat_view.current_session_id:
            self.chat_view.load(services.chat.default_session_id())

    def _on_context_navigate(self, page_key: str) -> None:
        """右栏"平台数据"行点击 → 跳对应页面（真行为，不是提示一句话）。"""
        go = getattr(self.window_ref, "navigate", None)
        if callable(go):
            go(page_key)

    def _on_citation(self, hit: dict) -> None:
        """点回答的「引用来源」→ 跳到那份资料（**按来源分流**）。

        · 速查台投影（`source_type=sync`）→ 跳「Payload 速查」并定位**原条目**
          （复用检索页 I-9 那条深链，同一个出口）；
        · 人工上传的资料 → 打开**文档详情**（切片原文）—— 它没有速查台入口。

        跳不过去就如实说，不静默（本项目规矩）。
        """
        router = getattr(self.window_ref, "router", None)
        page = None
        if router is not None and router.navigate("knowledge"):
            page = router.page("knowledge")
        if page is None:
            self.toast("打不开知识库页，请从左侧导航进入")
            return
        source_id = str(hit.get("source_id") or "")
        if str(hit.get("source_type") or "") == "sync" and source_id:
            meta = hit.get("meta")
            kind = str(meta.get("kind") or "") if isinstance(meta, dict) else ""
            kind = kind or COLLECTION_KIND.get(str(hit.get("collection") or ""), "")
            if kind:
                page.open_quickref(kind, source_id)
                return
        doc_id = str(hit.get("doc_id") or "")
        if doc_id:
            page.open_doc(doc_id)
            return
        self.toast("这条出处没有可跳转的目标")

    # -----------------------------------------------------------------
    def set_tab(self, _index: int) -> None:
        """AI 助手没有页面级 Tab，忽略侧边栏三级导航的 Tab 参数。"""

    def on_enter(self) -> None:
        # 对话页实例会被路由缓存；模型配置可能刚在「工具与集成 → 模型配置」
        # 改过，进入本页时重读一次，新加的模型才会出现在下拉框里。
        self.chat_view.refresh_model_options()
        # 项目归档、AI 专线重启等都可能在别的页面发生；右栏权限必须回到
        # 核心重新读一次，不能沿用上次进入时的能力快照。
        self.context_panel.refresh()
        invalidate_mentions = getattr(
            self.chat_view, "invalidate_mention_catalog", None)
        if callable(invalidate_mentions):
            invalidate_mentions()
        dismiss_mentions = getattr(self.chat_view.input, "dismiss_mentions", None)
        if callable(dismiss_mentions):
            dismiss_mentions()
        self.chat_view.input.focus()
