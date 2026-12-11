"""流程步骤条 —— 横向展示多阶段流程。

用于把"看不见的链路"画出来：
    RAG 检索   查询 → Embedding → 向量检索 → 关键词检索 → Rerank → 返回结果
    文档入库   文档解析 → 文本清洗 → Chunk → Embedding → 向量索引
    Agent 执行 读取漏洞 → 查询知识库 → 分析影响 → 生成修复建议

每一步可带一行 meta（该步实际使用的模型 / 参数），这样步骤条不只是装饰，
而是能把当前配置如实呈现出来。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..theme import tokens
from ..widgets.base import FlowLayout, IconLabel

#: 步骤状态 → 令牌名。
#: **不能在模块级求值成颜色** —— 那会把浅色值固化在模块对象里，
#: 主题切到深色后步骤条仍是浅色（不报错，只是颜色不对）。
_STATE_PALETTE_KEY = {
    "done": "primary",
    "active": "primary_fg",
    "todo": "text_disabled",
}


def state_color(state: str) -> str:
    """步骤状态的图标 / 文字色（运行时取当前主题令牌）。"""
    return tokens.PALETTE[_STATE_PALETTE_KEY.get(state, "text_disabled")]


class PipelineStep(QFrame):
    """单个流程步骤（含尾部箭头）。

    箭头**放在步骤内部**：否则用流式布局换行时，箭头会被甩到下一行行首。
    """

    def __init__(
        self,
        label: str,
        *,
        meta: str | None = None,
        icon: str | None = None,
        state: str = "todo",
        show_arrow: bool = True,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("PipelineStepWrap")

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        chip = QFrame()
        chip.setObjectName("PipelineStep")
        chip.setProperty("state", state)
        chip_lay = QHBoxLayout(chip)
        chip_lay.setContentsMargins(11, 7, 13, 7)
        chip_lay.setSpacing(8)

        if icon:
            chip_lay.addWidget(
                IconLabel(icon, state_color(state), 15),
                0,
                Qt.AlignmentFlag.AlignVCenter,
            )

        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(1)
        name = QLabel(label)
        name.setObjectName("PipelineStepLabel")
        text_box.addWidget(name)
        if meta:
            meta_label = QLabel(meta)
            meta_label.setObjectName("PipelineStepMeta")
            text_box.addWidget(meta_label)
        chip_lay.addLayout(text_box)

        lay.addWidget(chip, 0, Qt.AlignmentFlag.AlignVCenter)
        self.chip = chip

        if show_arrow:
            lay.addSpacing(4)
            lay.addWidget(
                IconLabel("chevron-right", tokens.PALETTE["text_disabled"], 14),
                0,
                Qt.AlignmentFlag.AlignVCenter,
            )
            lay.addSpacing(4)


class PipelineSteps(QWidget):
    """横向流程步骤条。

    steps 支持两种写法：
        ["查询", "Embedding", ...]
        [{"label": "查询", "meta": "用户输入", "icon": "search", "state": "done"}, ...]

    current 给定时，按位置自动推导每一步的状态（之前=done / 当前=active / 之后=todo）。
    """

    def __init__(
        self,
        steps: list[str | dict],
        *,
        current: int | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        flow = FlowLayout(self, h_spacing=2, v_spacing=8)
        total = len(steps)
        for index, spec in enumerate(steps):
            if isinstance(spec, str):
                spec = {"label": spec}
            state = spec.get("state")
            if state is None:
                if current is None:
                    state = "done"
                elif index < current:
                    state = "done"
                elif index == current:
                    state = "active"
                else:
                    state = "todo"
            flow.addWidget(PipelineStep(
                spec["label"],
                meta=spec.get("meta"),
                icon=spec.get("icon"),
                state=state,
                show_arrow=index < total - 1,
            ))
