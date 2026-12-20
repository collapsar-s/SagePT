"""空态与加载态。"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QLabel, QVBoxLayout, QWidget

from ..theme import tokens
from .base import IconLabel, IconBox
from .button import PrimaryButton


class EmptyState(QWidget):
    """统一空态：图标 + 标题 + 说明 + 可选操作按钮。"""

    def __init__(
        self,
        *,
        icon: str = "inbox",
        title: str = "暂无数据",
        description: str | None = None,
        action_text: str | None = None,
        on_action=None,
        compact: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("EmptyState")
        #: 紧凑档 —— 说明标签**补建**时要用同一个宽度（见 `_ensure_desc_label`）。
        self._compact = compact

        lay = QVBoxLayout(self)
        self._lay = lay
        lay.setContentsMargins(0, 12 if compact else 40, 0, 12 if compact else 40)
        lay.setSpacing(0)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        box = IconBox(
            icon,
            tokens.PALETTE["text_tertiary"],
            tokens.PALETTE["bg_muted"],
            size=44 if not compact else 36,
            icon_size=20 if not compact else 17,
            radius=tokens.RADIUS["xl"],
        )
        lay.addWidget(box, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addSpacing(14)

        self._title_label = QLabel(title)
        self._title_label.setObjectName("EmptyTitle")
        lay.addWidget(self._title_label, 0, Qt.AlignmentFlag.AlignHCenter)

        self._desc_label: QLabel | None = None
        if description:
            lay.addSpacing(6)
            self._desc_label = QLabel(description)
            self._desc_label.setObjectName("EmptyDesc")
            self._desc_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._desc_label.setWordWrap(True)
            self._desc_label.setFixedWidth(300 if compact else 400)
            # ★ 2026-10-24：与 `_ensure_desc_label` 同一条修复 —— 见那里的长注释。
            # 构造函数这条路径**也要**设，否则"构造时就有说明"的空态照样被裁。
            _policy0 = self._desc_label.sizePolicy()
            _policy0.setHeightForWidth(True)
            self._desc_label.setSizePolicy(_policy0)
            lay.addWidget(self._desc_label, 0, Qt.AlignmentFlag.AlignHCenter)

        # 操作按钮**按需建**（见 set_action）：这里只准备两个槽位。
        # 先建槽位再调 set_action —— 反过来的话 set_action 会读不到属性。
        self._action_btn: PrimaryButton | None = None
        self._on_action = on_action
        if action_text:
            self.set_action(action_text, on_action)

    def set_action(self, text: str | None, on_action=None) -> None:
        """（可选）给空态一个操作按钮 —— **构造之后也能补/能收**。

        ⚠️ 为什么需要"运行期补"：空态往往**正好是最该给入口的时候** ——
        「POC 库里一条规则都没有」对新使用者不是"没有数据"，而是"我现在该做什么"。
        而"该不该给这个入口"**只有运行时才知道**（取决于核心连没连、列表空不空）。

        `text` 传空 = **收起按钮**（而不是留一个看不见的空按钮）：
        核心没连上时不能给一个点了必然失败的入口 —— 那是假入口。
        """
        if not text:
            if self._action_btn is not None:
                self._action_btn.setVisible(False)
            return
        if self._action_btn is None:
            btn = PrimaryButton(text)
            btn.clicked.connect(self._emit_action)
            self.layout().addSpacing(16)
            self.layout().addWidget(btn, 0, Qt.AlignmentFlag.AlignHCenter)
            self._action_btn = btn
        else:
            self._action_btn.setText(text)
            self._action_btn.setVisible(True)
        self._on_action = on_action

    def _emit_action(self) -> None:
        """按钮的统一出口。

        ⚠️ 不把 `on_action` **直接**连到 `clicked`：那样每次换回调都要重连，
        而重复连会累积 —— 一个点击触发好几次。这里只连一次，回调存成属性。
        """
        if self._on_action is not None:
            self._on_action()

    def _ensure_desc_label(self) -> QLabel:
        """取说明标签；**没有就当场补建一个**（★ 2026-10-15 修的真实缺陷）。

        ⚠️ 为什么必须补建：构造时**没传** `description` 的实例，`_desc_label` 是
        `None`，而 `set_text(title, description)` 原先只在"标签已存在"时才写说明
        → **说明被静默丢掉**，屏幕上只剩一个标题。

        症状极隐蔽：**不报错、标题也对**，只是"为什么"那一句永远不出现 ——
        而空态存在的意义恰恰就是那句"为什么"。实测三处（都是先建壳、后 `set_text`）：
        「日志 → 日志文件表」·「数据管理 → 三库一目录」（核心未连接时）·
        「知识库 → 设置」（核心未连接时）。

        插入位置固定在标题**之后**（`insertWidget`），所以补建出来的排布与
        构造时就传 `description` 的实例逐点一致。
        """
        if self._desc_label is not None:
            return self._desc_label
        label = QLabel("")
        label.setObjectName("EmptyDesc")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setWordWrap(True)
        label.setFixedWidth(300 if self._compact else 400)
        # ★ 2026-10-24：**必须声明 heightForWidth**，否则说明会被裁掉。
        #
        # `setWordWrap(True)` + `setFixedWidth(...)` 的组合下，QLabel 的
        # `sizeHint()` **不按实际宽度算高度**（它按一行算）。于是布局只给一行的高度，
        # 换行后的第二、三行被直接切掉 —— 实测「日志 → 日志文件」空态里，
        # 最后半句"跑起来一会儿就会出现"整段看不见，而标题是对的，
        # 所以光看标题会以为没问题。
        #
        # 这是所有空态共用的缺陷（说明短的地方没暴露出来），修在这里一次到位。
        _policy = label.sizePolicy()
        _policy.setHeightForWidth(True)
        label.setSizePolicy(_policy)
        _idx = self._lay.indexOf(self._title_label)
        self._lay.insertSpacing(_idx + 1, 6)
        self._lay.insertWidget(_idx + 2, label, 0, Qt.AlignmentFlag.AlignHCenter)
        self._desc_label = label
        return label

    def set_text(self, title: str, description: str | None = None) -> None:
        """改空态文案。

        用于"接了真数据的页面"区分两种空：后端没接（功能未完成开发）与
        接了但当前就是没有记录（暂无数据）—— 两者的标题不同、说明不同，
        但控件是同一个，因此支持运行时改文案而不重建。

        ⚠️ `description` 非空而标签不存在时**当场补建**（★ 2026-10-15）——
        见 `_ensure_desc_label`：不补的话说明会被**静默丢掉**。
        `description=None` = 不动现有说明（与原先一致）；`""` = 清空。
        """
        self._title_label.setText(title)
        if description is None:
            return
        if description:
            label = self._ensure_desc_label()
            label.setText(description)
            # ★ 2026-10-24：**设完文本必须按实际宽度重算一次最小高度**。
            #
            # 只把 QLabel 的 sizePolicy 标成 heightForWidth 还不够 ——
            # `heightForWidth` 不会穿过 `EmptyState` 这个 QWidget 传到外层布局
            # （QWidget 默认 heightForWidth 返回 -1）。实测：只标 policy 时截图
            # **一点没变**，说明布局仍然只给了一行高度。
            #
            # 所以在这里把算好的高度直接钉成最小高度：换行几行就留几行。
            # 症状（修之前）：空态说明只显示第一行，后半句被裁掉，
            # 而标题是对的 —— 光看标题会以为没问题。
            if label.width() > 0:
                label.setMinimumHeight(label.heightForWidth(label.width()))
        elif self._desc_label is not None:
            self._desc_label.setText("")


class LoadingState(QWidget):
    """加载态占位（无后端时用于示意）。"""

    def __init__(self, text: str = "加载中...", parent: QWidget | None = None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 32, 0, 32)
        lay.setSpacing(8)
        lay.addWidget(
            IconLabel("refresh", tokens.PALETTE["text_tertiary"], 20),
            0,
            Qt.AlignmentFlag.AlignHCenter,
        )
        label = QLabel(text)
        label.setObjectName("LoadingText")
        lay.addWidget(label, 0, Qt.AlignmentFlag.AlignHCenter)


def not_implemented_panel(*, compact: bool = False) -> EmptyState:
    """统一的「功能未完成开发」占位。

    用在**整个视图都依赖后端数据**的地方：后端未接入时用它替换视图的内容区。

    注意与"暂无数据"的区别：
        - "暂无数据" = 功能已做好，只是当前没有记录（例如筛选后为空）
        - "功能未完成开发" = 这个功能根本还没做，后端不存在

    两者不能混用，否则使用者分不清"是不是我用错了筛选条件"。

    页面骨架（页头、页签、筛选栏）在各自的页面里，不受本函数影响。
    """
    from ...infrastructure.providers.backend import (
        NOT_IMPLEMENTED_DESC,
        NOT_IMPLEMENTED_TITLE,
    )

    return EmptyState(
        icon="inbox",
        title=NOT_IMPLEMENTED_TITLE,
        description=NOT_IMPLEMENTED_DESC,
        compact=compact,
    )
