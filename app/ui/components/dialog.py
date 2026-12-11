"""无边框卡片式模态弹窗。

统一结构：DialogRoot（圆角 + 白底 + 阴影）
    ├── DialogHeader  标题 / 副标题 / 关闭
    ├── DialogBody    业务内容（滚动）
    └── DialogFooter  取消 / 确认
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QPoint, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..theme import effects, tokens
from ..widgets.base import stretch_spacer
from ..widgets.button import IconButton, PrimaryButton, SecondaryButton


class ModalDialog(QDialog):
    """无边框 + 半透明遮罩的模态对话框。"""

    #: 主按钮被点击（子类可覆写 on_submit 或监听此信号）
    submitted = pyqtSignal()

    def __init__(
        self,
        title: str,
        *,
        subtitle: str | None = None,
        width: int = 560,
        max_height: int = 640,
        parent: QWidget | None = None,
        submit_text: str = "确定",
        cancel_text: str = "取消",
        show_footer: bool = True,
    ):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setModal(True)
        self._drag_offset: QPoint | None = None
        self._max_body_height = max_height

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 18, 18, 18)
        outer.setSpacing(0)

        self.root = QFrame()
        self.root.setObjectName("DialogRoot")
        self.root.setFixedWidth(width)
        effects.apply_shadow(self.root, "popup")
        outer.addWidget(self.root)

        root_lay = QVBoxLayout(self.root)
        root_lay.setContentsMargins(0, 0, 0, 0)
        root_lay.setSpacing(0)
        self._root_lay = root_lay

        #: 行内错误提示（见 show_error）。挂在底部按钮条**上方**，随弹窗一起显示。
        self._error_holder: QWidget | None = None
        self._error_banner = None
        #: 被标红的那一个输入控件，重新提交时要把边框还原
        self._error_widget: QWidget | None = None

        # ---------------- 头部 ----------------
        header = QWidget()
        header.setObjectName("DialogHeader")
        #: 56 = 标题行（约 22）+ 上下各 10 内边距。比原先的 62 紧：
        #: 头部现在有下边框（QSS `#DialogHeader`），不再靠空白把标题与正文分开。
        #: 用**最小**高度不用固定：副标题开换行后要按实际行数撑高
        #: （两行长副标题需要约 74）；单行弹窗落回自然高度 57，与旧定高差 1px。
        header.setMinimumHeight(56)
        header_lay = QHBoxLayout(header)
        #: ⚠️ 右边距必须与正文一致（20）。写成 14 会让右上角关闭叉的右边缘
        #: 比正文/卡片的右边缘多凸出 6 点，右对齐看着是歪的（2026-10-04 实测）。
        header_lay.setContentsMargins(20, 10, 20, 10)
        header_lay.setSpacing(10)

        title_box = QVBoxLayout()
        title_box.setContentsMargins(0, 0, 0, 0)
        title_box.setSpacing(3)
        title_label = QLabel(title)
        title_label.setObjectName("DialogTitle")
        title_box.addWidget(title_label)
        if subtitle:
            sub = QLabel(subtitle)
            sub.setObjectName("DialogSubtitle")
            # 长副标题不换行会在右缘被裁（试运行弹窗实测「不建任务…」只剩半截，
            # 2026-10-07 真机验收抓到）—— 开换行，头部跟着内容撑高。
            sub.setWordWrap(True)
            title_box.addWidget(sub)
        header_lay.addLayout(title_box, 1)

        close_btn = IconButton("close", size=28, icon_size=15, tooltip="关闭")
        close_btn.clicked.connect(self.reject)
        header_lay.addWidget(close_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        root_lay.addWidget(header)

        # ---------------- 内容 ----------------
        self._scroll = QScrollArea()
        self._scroll.setObjectName("PageScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setMaximumHeight(max_height)

        body = QWidget()
        self._body = QVBoxLayout(body)
        #: 上边距 16（原为 6）：头部下边框之下留一口气，正文不再贴着分隔线。
        self._body.setContentsMargins(20, 16, 20, 20)
        self._body.setSpacing(16)
        self._scroll.setWidget(body)
        root_lay.addWidget(self._scroll, 1)

        # ---------------- 底部 ----------------
        self._footer: QWidget | None = None
        if show_footer:
            self._footer = QWidget()
            self._footer.setObjectName("DialogFooterBar")
            self._footer.setFixedHeight(60)
            footer_lay = QHBoxLayout(self._footer)
            footer_lay.setContentsMargins(20, 12, 20, 12)
            footer_lay.setSpacing(10)
            footer_lay.addWidget(stretch_spacer())

            self._cancel_btn = SecondaryButton(cancel_text)
            self._cancel_btn.clicked.connect(self.reject)
            footer_lay.addWidget(self._cancel_btn)

            self._submit_btn = PrimaryButton(submit_text)
            self._submit_btn.clicked.connect(self._on_submit)
            footer_lay.addWidget(self._submit_btn)
            root_lay.addWidget(self._footer)

        header.mousePressEvent = self._header_press  # type: ignore[method-assign]
        header.mouseMoveEvent = self._header_move  # type: ignore[method-assign]
        header.mouseReleaseEvent = self._header_release  # type: ignore[method-assign]

    # -----------------------------------------------------------------
    def body(self) -> QVBoxLayout:
        return self._body

    def add(self, widget: QWidget, stretch: int = 0) -> QWidget:
        self._body.addWidget(widget, stretch)
        return widget

    def add_row(self, widgets: list[QWidget], stretches: list[int] | None = None) -> QWidget:
        holder = QWidget()
        lay = QHBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        for index, widget in enumerate(widgets):
            stretch = stretches[index] if stretches else 1
            lay.addWidget(widget, stretch)
        self._body.addWidget(holder)
        return holder

    def submit_button(self):
        return getattr(self, "_submit_btn", None)

    # -----------------------------------------------------------------
    # 行内错误提示
    #
    # ⚠️ 校验失败的提示**必须**画在弹窗自己身上。
    # 不要再退回去借主窗口的提示条（`MainWindow.show_toast()`）——
    # 模态弹窗 + ModalOverlay 正好盖住它的位置，实测
    # 「弹窗矩形.contains(提示条矩形) == True」，提示条虽然 isVisible，
    # 使用者却完全看不到，表现成"点了没反应"（2026-09-20 实测）。
    # -----------------------------------------------------------------
    def show_error(self, text: str, widget: QWidget | None = None) -> None:
        """在弹窗内部显示一条错误提示，可选把某个输入控件标红。

        `widget` 传了就把它的边框标红并聚焦；不传则只显示文字
        （例如"一项都没勾"这类没有对应输入框的错误）。
        """
        from ..widgets.banner import Banner

        self._reset_error_widget()
        if self._error_banner is None:
            banner = Banner(text, tone_name="danger")
            holder = QWidget()
            holder_lay = QVBoxLayout(holder)
            holder_lay.setContentsMargins(20, 0, 20, 16)
            holder_lay.setSpacing(0)
            holder_lay.addWidget(banner)
            self._error_banner = banner
            self._error_holder = holder
            self._root_lay.insertWidget(self._error_insert_index(), holder)
        else:
            self._error_banner.set_tone("danger", text)

        if widget is not None:
            widget.setStyleSheet(f"border: 1px solid {tokens.PALETTE['danger']};")
            self._error_widget = widget
            widget.setFocus()

        if self.isVisible():
            self.adjustSize()
            self._keep_inside_parent()

    def clear_error(self) -> None:
        """收起错误提示（重新提交时先清，避免旧提示留在上面）。"""
        self._reset_error_widget()
        if self._error_holder is None:
            return
        holder, self._error_holder = self._error_holder, None
        self._error_banner = None
        self._root_lay.removeWidget(holder)
        holder.hide()
        holder.deleteLater()
        if self.isVisible():
            self.adjustSize()

    def error_banner(self):
        """当前弹窗内部的错误提示块；没有就返回 None（供验收脚本断言）。"""
        return self._error_banner

    def _error_insert_index(self) -> int:
        """错误提示插在底部按钮条**上方**；没有按钮条就放在最后。"""
        if self._footer is not None:
            return self._root_lay.indexOf(self._footer)
        return self._root_lay.count()

    def _reset_error_widget(self) -> None:
        if self._error_widget is not None:
            self._error_widget.setStyleSheet("")
            self._error_widget = None

    def _keep_inside_parent(self) -> None:
        """提示加上去之后弹窗变高，别让它跑出父窗口底部。"""
        parent = self.parentWidget()
        if parent is None:
            return
        top_left = parent.mapToGlobal(QPoint(0, 0))
        overflow = (self.y() + self.height()) - (top_left.y() + parent.height())
        if overflow > 0:
            self.move(self.x(), max(top_left.y(), self.y() - overflow))

    # -----------------------------------------------------------------
    def _on_submit(self) -> None:
        self.submitted.emit()
        self.accept()

    # -----------------------------------------------------------------
    def exec(self) -> int:  # noqa: A003
        parent = self.parentWidget()
        overlay = None
        if parent is not None:
            # 内容过高时按父窗口高度收敛，避免弹窗超出屏幕
            cap = max(240, min(self._max_body_height, parent.height() - 180))
            content = self._scroll.widget()
            if content is not None:
                # QScrollArea 的 sizeHint 不传递内容高度，这里显式撑开到内容所需高度。
                # ⚠️ 必须走 `_content_height()`（= 布局的 heightForWidth），**不能**
                #    直接拿 `content.sizeHint().height()`：自动换行的 QLabel，其
                #    sizeHint 是按一个更窄的宽度算出来的，会偏高（实测「下载语义模型」
                #    这个弹窗：sizeHint 483 / 真实 371）。拿它当最小高，多出来的高度
                #    会被段里的 QLabel 平分吸收 —— 表现为"文字悬在空框中间"。
                # ⚠️ 而且要**钉死高度**（setFixedHeight），只设 minimum 不够：
                #    `adjustSize()` 仍会按 QScrollArea 的 sizeHint 多给，实测审计
                #    环境里 minimum=371 而实际给到 434，文字块照样被撑开。
                self._scroll.setFixedHeight(min(self._content_height(content), cap))
            else:
                self._scroll.setMaximumHeight(cap)
            overlay = QWidget(parent)
            overlay.setObjectName("ModalOverlay")
            overlay.setGeometry(parent.rect())
            overlay.show()
            overlay.raise_()
        try:
            self.adjustSize()
            self._center_on_parent()
            return super().exec()
        finally:
            if overlay is not None:
                overlay.hide()
                overlay.deleteLater()

    def _content_height(self, content: QWidget) -> int:
        """内容控件在**当前内宽**下真正需要的高度（撑开弹窗用）。

        优先问布局的 `heightForWidth` —— 只有它算得准自动换行的 QLabel；
        布局不支持时退回 `sizeHint()`（老行为的兜底，宁可能高不能截断）。
        """
        layout = content.layout()
        if layout is not None and layout.hasHeightForWidth():
            #: 减 2 = DialogRoot 左右各 1px 边框，量的是真正的可用内宽。
            height = layout.heightForWidth(max(1, self.root.width() - 2))
            if height > 0:
                return height
        return content.sizeHint().height()

    def refit(self) -> None:
        """内容**显示之后**才长出来时，按 exec() 的同一套判据重算弹窗高度。

        exec() 只在显示前按当时的内容定一次高 —— 之后异步结果才回来
        （AI 生成草稿的结果区：先出"正在生成…"，几十秒后结果才到），
        弹窗不会自己长高，内容就被裁住、只能滚轮。这里把 exec 的
        「撑到内容所需高、不超过上限」重做一遍；**变矮也走这里**
        （失败后收起结果区，弹窗要缩回去，不留一大块空白）。
        """
        parent = self.parentWidget()
        cap = self._max_body_height
        if parent is not None:
            cap = max(240, min(self._max_body_height, parent.height() - 180))
        content = self._scroll.widget()
        if content is not None:
            self._scroll.setFixedHeight(min(self._content_height(content), cap))
        else:
            self._scroll.setMaximumHeight(cap)
        # ⚠️ 子块显示/隐藏后的布局重算是**懒**结算的（等下一轮事件循环），
        # 而过期缓存的 minimumSizeHint 会把 resize/adjustSize **钳住**：
        # 实测三连 —— ①结果区收起后弹窗卡在 339 不缩回；②强推
        # invalidate/activate 同轮也无效；③用下 stale 下限做 floor 反而被
        # 托底变高。这里把"只处理布局请求"的已投递事件**当场结清**
        # （不含输入/定时器事件，无重入风险），布局新鲜了 adjustSize
        # 两个方向都准（实测 219 → 339 → 219 精确往返）。
        QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        self.adjustSize()
        if self.isVisible():
            self._keep_inside_parent()

    def _center_on_parent(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        top_left = parent.mapToGlobal(QPoint(0, 0))
        x = top_left.x() + (parent.width() - self.width()) // 2
        y = top_left.y() + (parent.height() - self.height()) // 3
        self.move(max(top_left.x(), x), max(top_left.y(), y))

    # ---------------- 拖动 ----------------
    def _header_press(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def _header_move(self, event) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)

    def _header_release(self, _event) -> None:
        self._drag_offset = None


class InfoDialog(ModalDialog):
    """只读信息弹窗：标题 + 一组键值对 + 可选说明。

    用于「详情查看」类交互 —— 列表行内点「详情」时不必再跳一个整页子视图，
    尤其是配置类实体（工具 / 模型 / API Key / 数据源）字段不多、看完即走。

    `close_text` 让**汇报类**场景换个动词（例：「知道了」）—— 默认仍是「关闭」，
    不动任何既有调用方的观感。
    """

    def __init__(
        self,
        title: str,
        items: list[tuple[str, object]],
        *,
        subtitle: str | None = None,
        description: str | None = None,
        description_tone: str = "info",
        width: int = 600,
        columns: int = 2,
        close_text: str = "关闭",
        parent: QWidget | None = None,
    ):
        from ..widgets.banner import Banner
        from ..widgets.button import SecondaryButton
        from .descriptions import Descriptions

        super().__init__(
            title, subtitle=subtitle, width=width, parent=parent, show_footer=False
        )
        if items:
            self.add(Descriptions(items, columns=columns))
        if description:
            self.add(Banner(description, tone_name=description_tone))

        footer = QWidget()
        footer_lay = QHBoxLayout(footer)
        footer_lay.setContentsMargins(0, 4, 0, 0)
        footer_lay.setSpacing(8)
        footer_lay.addWidget(stretch_spacer())
        close_btn = SecondaryButton(close_text)
        close_btn.clicked.connect(self.accept)
        footer_lay.addWidget(close_btn)
        self.add(footer)


class ConfirmDialog(ModalDialog):
    """轻量确认框。"""

    def __init__(
        self,
        title: str,
        message: str,
        *,
        confirm_text: str = "确定",
        cancel_text: str = "取消",
        danger: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(
            title,
            width=400,
            parent=parent,
            submit_text=confirm_text,
            cancel_text=cancel_text,
        )
        label = QLabel(message)
        label.setWordWrap(True)
        label.setStyleSheet(
            f"color: {tokens.PALETTE['text_secondary']};"
            f" font-size: {tokens.FONT_SIZE['body']}px;"
        )
        self.add(label)
        if danger:
            button = self.submit_button()
            if button is not None:
                button.setProperty("role", "danger")
                button.style().unpolish(button)
                button.style().polish(button)
