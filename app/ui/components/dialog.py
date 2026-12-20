"""无边框卡片式模态弹窗。

统一结构：DialogRoot（圆角 + 白底 + 阴影）
    ├── DialogHeader  标题 / 副标题 / 关闭
    ├── DialogBody    业务内容（滚动）
    └── DialogFooter  取消 / 确认
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QPoint, QRect, Qt, pyqtSignal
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
    #: 弹窗（含阴影外沿）与屏幕/顶层窗口边缘之间保留的安全边距
    _EDGE_MARGIN = 16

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
        self._requested_width = max(1, int(width))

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
        self._header = header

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
            self._apply_modal_geometry(center=False)
            if widget is not None and self._scroll.isAncestorOf(widget):
                self._scroll.ensureWidgetVisible(widget, 20, 24)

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
            self._apply_modal_geometry(center=False)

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

    def _host_widget(self) -> QWidget | None:
        """弹窗所属的顶层窗口（而不是窄小的右栏面板）。"""
        parent = self.parentWidget()
        if parent is None:
            return None
        host = parent.window()
        return host if host is not None else parent

    def _screen_available_rect(self) -> QRect:
        host = self._host_widget()
        screen = host.screen() if host is not None else self.screen()
        if screen is None and QApplication.instance() is not None:
            screen = QApplication.primaryScreen()
        if screen is None:
            return QRect()
        return QRect(screen.availableGeometry())

    def _available_bounds(self) -> QRect:
        """弹窗（含阴影外沿）允许出现的区域。

        以顶层窗口和屏幕可用区域的交集为准，并留出统一安全边距；窗口
        特别小时退回屏幕范围，保证不会因为窄父控件把弹窗顶出屏幕。
        """
        screen_rect = self._screen_available_rect()
        screen_safe = (
            screen_rect.adjusted(
                self._EDGE_MARGIN, self._EDGE_MARGIN,
                -self._EDGE_MARGIN, -self._EDGE_MARGIN,
            )
            if screen_rect.isValid() else QRect()
        )
        host = self._host_widget()
        if host is not None and host.width() > 0 and host.height() > 0:
            host_rect = QRect(host.mapToGlobal(QPoint(0, 0)), host.size())
            host_safe = host_rect.adjusted(
                self._EDGE_MARGIN, self._EDGE_MARGIN,
                -self._EDGE_MARGIN, -self._EDGE_MARGIN,
            )
            if screen_safe.isValid():
                bounds = host_safe.intersected(screen_safe)
                if bounds.width() >= 240 and bounds.height() >= 180:
                    return bounds
                bounds = host_rect.intersected(screen_safe)
                if bounds.width() >= 200 and bounds.height() >= 120:
                    return bounds
            elif host_safe.width() >= 200 and host_safe.height() >= 120:
                return host_safe
            elif host_rect.width() > 0 and host_rect.height() > 0:
                return host_rect
        if screen_safe.isValid() and screen_safe.width() > 0 and screen_safe.height() > 0:
            return screen_safe
        return screen_rect

    def _fit_width_to_bounds(self, bounds: QRect) -> None:
        if not bounds.isValid():
            return
        outer = self.layout().contentsMargins()
        max_root_width = max(1, bounds.width() - outer.left() - outer.right())
        target_width = min(self._requested_width, max_root_width)
        if self.root.width() != target_width:
            self.root.setFixedWidth(target_width)

    def _fixed_dialog_height(self) -> int:
        outer = self.layout().contentsMargins()
        # DialogRoot 上下各有 1px 边框（QSS），布局可用高比外框少 2px。
        height = outer.top() + outer.bottom() + 2
        header_width = max(1, self.root.width() - 2)
        header_need = self._header.heightForWidth(header_width)
        if header_need <= 0:
            header_need = self._header.sizeHint().height()
        height += max(self._header.minimumHeight(), header_need)
        if self._footer is not None:
            height += max(self._footer.height(), self._footer.sizeHint().height())
        if self._error_holder is not None:
            height += self._error_holder.sizeHint().height()
        return height

    def _content_height_cap(self, bounds: QRect) -> int:
        return max(80, bounds.height() - self._fixed_dialog_height())

    def _prepare_body_height(self, cap: int) -> None:
        content = self._scroll.widget()
        if content is not None:
            self._scroll.setFixedHeight(
                min(self._content_height(content), max(1, cap)))
        else:
            self._scroll.setMaximumHeight(max(1, cap))

    def _clamp_position(self, bounds: QRect, x: int | None = None,
                        y: int | None = None) -> None:
        if not bounds.isValid():
            return
        x = self.x() if x is None else x
        y = self.y() if y is None else y
        max_x = bounds.x() + max(0, bounds.width() - self.width())
        max_y = bounds.y() + max(0, bounds.height() - self.height())
        self.move(
            max(bounds.x(), min(x, max_x)),
            max(bounds.y(), min(y, max_y)),
        )

    def _apply_modal_geometry(self, *, center: bool) -> None:
        bounds = self._available_bounds()
        if bounds.isValid():
            self._fit_width_to_bounds(bounds)
        if self.root.layout() is not None:
            self.root.layout().activate()

        cap = max(1, self._max_body_height)
        for _ in range(3):
            if bounds.isValid():
                cap = min(cap, self._content_height_cap(bounds))
            self._prepare_body_height(cap)
            QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.adjustSize()
            # adjustSize() 读的是可能滞后的 sizeHint；副标题按宽度换行后，
            # 弹窗高度若小于实际需求，footer 会压到滚动区最后一行上。
            if self.height() != self._fixed_dialog_height() + self._scroll.height():
                self.resize(
                    self.width(),
                    self._fixed_dialog_height() + self._scroll.height(),
                )
            if not bounds.isValid() or self.height() <= bounds.height():
                break
            overflow = self.height() - bounds.height()
            cap = max(40, self._scroll.height() - overflow)

        if not bounds.isValid():
            return
        if center:
            self._center_on_bounds(bounds)
        else:
            self._clamp_position(bounds)

    def _center_on_bounds(self, bounds: QRect) -> None:
        host = self._host_widget()
        if host is not None and host.width() > 0 and host.height() > 0:
            host_rect = QRect(host.mapToGlobal(QPoint(0, 0)), host.size())
            center = host_rect.center()
        else:
            center = bounds.center()
        self._clamp_position(
            bounds,
            center.x() - self.width() // 2,
            center.y() - self.height() // 2,
        )

    def _keep_inside_parent(self) -> None:
        """内容变高或窗口变窄时，重新收紧尺寸并保持在安全边界内。"""
        self._apply_modal_geometry(center=False)

    # -----------------------------------------------------------------
    def _on_submit(self) -> None:
        self.submitted.emit()
        self.accept()

    # -----------------------------------------------------------------
    def exec(self) -> int:  # noqa: A003
        host = self._host_widget()
        overlay = None
        if host is not None:
            overlay = QWidget(host)
            overlay.setObjectName("ModalOverlay")
            overlay.setGeometry(host.rect())
            overlay.show()
            overlay.raise_()
        try:
            self._apply_modal_geometry(center=True)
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
        # ⚠️ 子块显示/隐藏后的布局重算是**懒**结算的（等下一轮事件循环），
        # 而过期缓存的 minimumSizeHint 会把 resize/adjustSize **钳住**：
        # 实测三连 —— ①结果区收起后弹窗卡在 339 不缩回；②强推
        # invalidate/activate 同轮也无效；③用下 stale 下限做 floor 反而被
        # 托底变高。这里把"只处理布局请求"的已投递事件**当场结清**
        # （不含输入/定时器事件，无重入风险），布局新鲜了 adjustSize
        # 两个方向都准（实测 219 → 339 → 219 精确往返）。
        QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        self._apply_modal_geometry(center=False)

    def _center_on_parent(self) -> None:
        bounds = self._available_bounds()
        if bounds.isValid():
            self._center_on_bounds(bounds)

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
