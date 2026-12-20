"""工作流 · 设计视图（节点库 / 画布 / 节点配置 三栏）。"""

from __future__ import annotations

from PyQt6.QtWidgets import QVBoxLayout, QWidget

from ...components.three_column import ThreeColumn
from ....services import services
from .canvas import WorkflowCanvas
from .inspector import NodeInspector
from .node_library import NodeLibrary

_SPLIT_SIZES = (216, 760, 320)
_MIN_WIDTHS = (180, 420, 260)


class WorkflowDesignView(QWidget):
    """工作流设计器。

    对应参考设计图 A-06：左节点库 / 中画布 / 右节点配置，左右两栏可收起。
    """

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.window_ref = window

        self.node_library = NodeLibrary(window)
        self.canvas = WorkflowCanvas(window, floating=True)
        self.inspector = NodeInspector(window)

        # 2026-10-11（UI 同步批，所有者拍板）：设计页三栏与 AI 助手页同款"浮起"
        # —— 三块分开的圆角卡片，缝里透出页面底色。
        # `outer_margin=0`：本页自带页边距（页头 / 页签文字在 20px 处），
        # 卡片左缘要和它们对齐 —— 缝交给页边距，不再另留 10px。
        self.columns = ThreeColumn(
            self.node_library,
            self.canvas,
            self.inspector,
            left_title="节点库",
            right_title="节点配置",
            sizes=_SPLIT_SIZES,
            min_widths=_MIN_WIDTHS,
            floating=True,
            # 「节点配置」固定宽（2026-10-11 所有者："不要做移动的，正常固定"）——
            # 分割线拖不动；收起/展开照常（收起走的是尺寸归 0，不经拖动）。
            right_fixed=True,
            outer_margin=0,
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.columns, 1)

        # ---------------- 信号 ----------------
        self.node_library.nodePicked.connect(self.canvas.add_node)
        self.canvas.nodeSelected.connect(self._on_node_selected)
        self.inspector.changed.connect(self._on_prop_changed)
        # 右栏的「删除节点」按键 → 画布的删除编排 —— 与画布右键菜单同一条路
        # （提示、选中清理、重渲染都在 delete_node 一处，这里只接信号）。
        self.inspector.deleteRequested.connect(self.canvas.delete_node)

        self.load_first()

    # -----------------------------------------------------------------
    def load_first(self) -> None:
        workflows = services.workflow.list()
        if workflows:
            self.load(workflows[0]["id"])

    def load(self, workflow_id: str) -> None:
        self.canvas.load(workflow_id)
        self.inspector.show_node(None)

    # -----------------------------------------------------------------
    def _on_node_selected(self, node_id: str) -> None:
        node = self.canvas.selected_node()
        if node is not None:
            # 汇聚策略（P1-⑤）按"现在的图"补进/摘出表单 —— 连线数变了，
            # 谁是汇聚点就变了；选中是表单重建的时机，在这里算不重不漏。
            self.canvas.ensure_join_strategy_prop(node)
        self.inspector.show_node(node)

    def _on_prop_changed(self, node_id: str, label: str, value: object) -> None:
        # 改动先落在这份内存图上；点「保存」时才拼成定义写进核心
        # （保存会先校验，不通过就不落库 —— 见 canvas._on_save）。
        for node in self.canvas._nodes:  # noqa: SLF001
            if node["id"] != node_id:
                continue
            for prop in node.get("props", []):
                if prop["label"] == label:
                    prop["value"] = value
                    return
