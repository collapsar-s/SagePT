"""工作流 · 右栏节点配置。"""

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

from ...widgets.badge import Tag
from ...widgets.base import IconBox, stretch_spacer
from ...widgets.button import DangerButton, IconButton
from ...widgets.empty_state import EmptyState
from ...components.forms import FormField
from ...widgets.inputs import Select, TextInput
from ...widgets.switch import Switch
from ....infrastructure.providers.specs.workflows import NODE_TYPES
from ...theme import tokens


class NodeInspector(QFrame):
    """节点配置：展示当前选中节点的属性表单。"""

    collapseRequested = pyqtSignal()
    changed = pyqtSignal(str, str, object)  # node_id, label, value
    #: 请求删除当前正在配置的节点。**编排交给画布**（`canvas.delete_node`）——
    #: 右键菜单的「删除节点」与这个按键走**同一条路**，两处各写一份就会
    #: 慢慢分叉（一个有提示、一个没有）。
    deleteRequested = pyqtSignal(str)  # node_id

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("InspectorPanel")
        self.window_ref = window
        self._node: dict[str, Any] | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        head = QWidget()
        head.setObjectName("ChatPanelHeader")
        # 58 = 与 AI 助手三栏顶栏同高（2026-10-11 UI 同步批；此前 52）。
        head.setFixedHeight(58)
        head_lay = QHBoxLayout(head)
        head_lay.setContentsMargins(16, 0, 12, 0)
        head_lay.setSpacing(8)
        title = QLabel("节点配置")
        title.setObjectName("ChatPanelTitle")
        head_lay.addWidget(title)
        head_lay.addWidget(stretch_spacer())
        collapse_btn = IconButton("chevron-right", size=30, icon_size=15,
                                  tooltip="收起节点配置")
        collapse_btn.clicked.connect(self.collapseRequested.emit)
        head_lay.addWidget(collapse_btn)
        lay.addWidget(head)

        scroll = QScrollArea()
        scroll.setObjectName("PageScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._body = QWidget()
        self._body_lay = QVBoxLayout(self._body)
        self._body_lay.setContentsMargins(14, 14, 14, 16)
        self._body_lay.setSpacing(16)
        scroll.setWidget(self._body)
        self._scroll = scroll
        lay.addWidget(scroll, 1)

        self.show_node(None)

    # -----------------------------------------------------------------
    def show_node(self, node: dict[str, Any] | None) -> None:
        self._node = node
        while self._body_lay.count():
            item = self._body_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

        if node is None:
            self._body_lay.addStretch(1)
            self._body_lay.addWidget(EmptyState(
                icon="settings-2",
                title="未选中节点",
                description="在画布中点击任意节点，这里会显示它的配置项。",
                compact=True,
            ))
            self._body_lay.addStretch(2)
            return

        # 2026-10-11（UI 同步批，P0-②）：配置项装进一张浅底分组卡片 ——
        # 与 AI 助手右栏 `ContextCard` 同款观感（"文件盒"，纸还是那些纸）。
        # 「删除节点」**留在卡片外**：危险动作独立醒目，不跟配置项挤在一起。
        card = QFrame()
        card.setObjectName("InspectorCard")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(12, 12, 12, 12)
        card_lay.setSpacing(12)

        meta = NODE_TYPES.get(node["type"], NODE_TYPES["tool"])
        fg, bg = tokens.tone(meta["tone"])

        head = QWidget()
        head_lay = QHBoxLayout(head)
        head_lay.setContentsMargins(0, 0, 0, 0)
        head_lay.setSpacing(10)
        head_lay.addWidget(IconBox(meta["icon"], fg, bg, size=30, icon_size=16,
                                   radius=tokens.RADIUS["lg"]),
                            0, Qt.AlignmentFlag.AlignVCenter)
        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(3)
        name = QLabel(node["title"])
        name.setObjectName("InspectorNodeName")
        text_box.addWidget(name)
        desc = QLabel(meta["desc"])
        desc.setObjectName("NodeLibHint")
        desc.setWordWrap(True)
        text_box.addWidget(desc)
        head_lay.addLayout(text_box, 1)
        card_lay.addWidget(head)

        type_row = QWidget()
        type_lay = QHBoxLayout(type_row)
        type_lay.setContentsMargins(0, 0, 0, 0)
        type_lay.setSpacing(6)
        caption = QLabel("节点类型")
        caption.setObjectName("SettingDesc")
        type_lay.addWidget(caption)
        type_lay.addWidget(Tag(meta["name"], tone_name=meta["tone"]))
        type_lay.addWidget(stretch_spacer())
        card_lay.addWidget(type_row)

        for prop in node.get("props", []):
            card_lay.addWidget(self._build_field(node, prop))

        self._body_lay.addWidget(card)

        # 「删除节点」按键（2026-10-08 真机反馈：右键菜单太隐蔽，要个看得见的入口）。
        # 放在配置卡片**之后**（危险动作的惯常位置）；删除是**内存动作**，
        # 点「保存」才写进工作流 —— 这句与画布右键删除共用同一句提示。
        # 开始 / 结束节点不在这里拦：图合不合法由保存时的校验说（同 delete_node 口径）。
        delete_btn = DangerButton("删除节点", icon="trash", size="sm")
        delete_btn.clicked.connect(
            lambda _=False, nid=str(node["id"]): self.deleteRequested.emit(nid))
        self._body_lay.addWidget(delete_btn)

        self._body_lay.addStretch(1)

    def _build_field(self, node: dict[str, Any], prop: dict[str, Any]) -> QWidget:
        kind = prop.get("kind", "text")
        label = prop["label"]
        value = prop.get("value")

        if kind == "fields":
            return self._build_fields_block(prop)
        if kind == "note":
            return self._build_note_block(prop)
        if kind == "select":
            control = Select(prop.get("options", []), variant="filled")
            control.setCurrentText(str(value))
            control.currentTextChanged.connect(
                lambda text, n=node, l=label: self.changed.emit(n["id"], l, text)
            )
        elif kind == "switch":
            control = Switch(bool(value))
            control.toggled.connect(
                lambda checked, n=node, l=label: self.changed.emit(n["id"], l, checked)
            )
        else:
            control = TextInput()
            # ⚠️ TextInput 的首参是**占位提示**不是文本：把已有值传进首参，
            # 值会显示成灰色幽灵文字、字段实际是空的 —— 看着有值，一点进去
            # 改就从零开始打（2026-10-11 探针实证：TextInput('1') →
            # text='' placeholder='1'）。值必须走 setText；占位提示走
            # setPlaceholderText。setText 放在接信号**之前**：构造期不许
            # 误发 changed（会把没改过的值当"改过"记一笔）。
            control.setText(str(value) if value is not None else "")
            placeholder = str(prop.get("placeholder", ""))
            if placeholder:
                control.setPlaceholderText(placeholder)
            control.textChanged.connect(
                lambda text, n=node, l=label: self.changed.emit(n["id"], l, text)
            )
        return FormField(label, control)

    def _build_note_block(self, prop: dict[str, Any]) -> QWidget:
        """只读用法提示块（`kind="note"`）：配置项下方的分节卡片。

        数据形状（specs 的 NODE_USAGE_NOTES，唯一出处）：sections = [
          {"title": 小标题, "lines": [说明行…], "code": [示例行…]} ]。
        渲染：小标题半粗、说明行可换行、示例行**一行一条等宽芯片**
        （一行一条是 2026-10-11 真机反馈 —— 之前挤成一坨文字没法读）。

        与「可引用的产出字段」同一条纪律：**只读信息不是表单** —— 不触发
        changed 信号（改提示没有意义）。
        """
        fg, chip_bg = tokens.tone("neutral")
        card = QFrame()
        card.setObjectName("InspectorFieldsCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(7)

        for section in prop.get("sections", []):
            title = QLabel(str(section.get("title", "")))
            title.setFont(tokens.make_font("caption", "semibold"))
            title.setStyleSheet(f"color: {fg};")
            lay.addWidget(title)

            for line in section.get("lines", []):
                text = QLabel(str(line))
                text.setFont(tokens.make_font("small", "regular"))
                text.setWordWrap(True)
                lay.addWidget(text)

            for code in section.get("code", []):
                chip = QLabel(str(code))
                chip.setFont(tokens.make_mono_font("caption"))
                # ⚠️ 必须**可换行**：不换行的 QLabel 最小宽 = 整行文本宽，
                # 会把整个卡片的最小宽撑得比面板还宽 —— 内容被裁出面板外
                #（2026-10-11 真机实测：长示例把右栏顶出边界）。
                chip.setWordWrap(True)
                # 可选中复制（2026-10-11 真机反馈：示例就是要抄进表达式里的，
                # 让人一个字一个字手打没有道理）。与知识库弹窗的网址/路径、
                # 运行详情的产出值同一惯例：TextSelectableByMouse。
                chip.setTextInteractionFlags(
                    Qt.TextInteractionFlag.TextSelectableByMouse)
                chip.setStyleSheet(
                    f"background: {chip_bg}; color: {fg};"
                    f"border-radius: 4px; padding: 3px 7px;")
                lay.addWidget(chip)

        return card

    def _build_fields_block(self, prop: dict[str, Any]) -> QWidget:
        """「可引用的产出字段」—— Output Schema 的只读清单。

        作用：配置表达式时**照着填，不用猜**。每行是
        `节点.字段（类型）— 说明`；节点名就是引用写法里 `{{…}}` 的第一段。

        ⚠️ 这是**只读信息**不是表单：它不触发 changed 信号（改它没有意义 ——
        字段表登记在核心的工具注册表里，界面上改不了）。
        """
        box = QFrame()
        box.setObjectName("InspectorFieldsBlock")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        caption = QLabel(prop["label"])
        caption.setObjectName("SettingDesc")
        lay.addWidget(caption)

        type_names = {"string": "字符串", "number": "数字", "bool": "判断", "list": "列表"}
        card = QFrame()
        card.setObjectName("InspectorFieldsCard")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(10, 8, 10, 8)
        card_lay.setSpacing(3)

        fields = prop.get("fields", [])
        if not fields:
            empty = QLabel("（相关工具没有登记产出字段 —— 引用它的字段保存时不会做类型检查）")
            empty.setObjectName("NodeLibHint")
            empty.setWordWrap(True)
            card_lay.addWidget(empty)

        for f in fields:
            tname = type_names.get(str(f.get("type", "")), "类型未知")
            ref = f"{f['node_id']}.{f['name']}"
            line = QLabel(f"<b>{ref}</b>（{tname}）— {f.get('desc', '')}")
            line.setObjectName("NodeLibHint")
            line.setTextFormat(Qt.TextFormat.RichText)
            line.setWordWrap(True)
            card_lay.addWidget(line)

        lay.addWidget(card)
        return box
