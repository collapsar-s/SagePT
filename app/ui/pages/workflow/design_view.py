"""工作流 · 设计视图（节点库 / 画布 / 节点配置 三栏）。"""

from __future__ import annotations

from PyQt6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from ...widgets.base import stretch_spacer
from ...widgets.button import SecondaryButton
from ...components.three_column import ThreeColumn
from ....services import services
from .canvas import WorkflowCanvas
from .inspector import NodeInspector
from .node_library import NodeLibrary
from . import dialogs as dialogs_module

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
        input_row = QWidget()
        input_lay = QHBoxLayout(input_row)
        input_lay.setContentsMargins(0, 0, 0, 6)
        input_lay.addWidget(stretch_spacer())
        inputs_btn = SecondaryButton("流程输入", icon="sliders", size="sm")
        inputs_btn.clicked.connect(self._edit_inputs)
        input_lay.addWidget(inputs_btn)
        lay.addWidget(input_row)
        lay.addWidget(self.columns, 1)

        # ---------------- 信号 ----------------
        self.node_library.nodePicked.connect(self._on_node_picked)
        self.canvas.nodeSelected.connect(self._on_node_selected)
        self.inspector.changed.connect(self._on_prop_changed)
        self.inspector.branchTargetRequested.connect(
            self._on_branch_target_requested)
        # 右栏的「删除节点」按键 → 画布的删除编排 —— 与画布右键菜单同一条路
        # （提示、选中清理、重渲染都在 delete_node 一处，这里只接信号）。
        self.inspector.deleteRequested.connect(self.canvas.delete_node)

        self.load_first()

    def _on_node_picked(self, node_type: str, initial_config: object) -> None:
        config = initial_config if isinstance(initial_config, dict) else {}
        self.canvas.add_node(node_type, initial_config=config)

    def _edit_inputs(self) -> None:
        declared, inputs = self.canvas.input_declarations()
        picked = dialogs_module.ask_input_declarations(
            self.window_ref, declared=declared, inputs=inputs)
        if picked is not None:
            self.canvas.set_input_declarations(picked["declared"], picked["inputs"])
            self._refresh_inspector()

    # -----------------------------------------------------------------
    def load_first(self) -> None:
        workflows = services.workflow.list()
        if workflows:
            self.load(workflows[0]["id"])

    def load(self, workflow_id: str) -> None:
        self.canvas.load(workflow_id)
        self._refresh_inspector()

    # -----------------------------------------------------------------
    def _on_node_selected(self, node_id: str) -> None:
        del node_id  # 选中态以画布为准，右栏只读 selected_node()
        node = self.canvas.selected_node()
        if node is not None:
            # 汇聚策略（P1-⑤）按"现在的图"补进/摘出表单 —— 连线数变了，
            # 谁是汇聚点就变了；选中是表单重建的时机，在这里算不重不漏。
            self.canvas.ensure_join_strategy_prop(node)
        self._show_inspector_for(node)

    def _refresh_inspector(self) -> None:
        node = self.canvas.selected_node()
        if node is not None:
            self.canvas.ensure_join_strategy_prop(node)
        self._show_inspector_for(node)

    def _show_inspector_for(self, node: dict | None) -> None:
        if node is None:
            self.inspector.show_node(None)
            return
        self.inspector.show_node(
            node,
            nodes=self.canvas.node_summaries(),
            edges=self.canvas.edges(),
            input_schema=self.canvas.input_schema(),
            inputs_declared=self.canvas.inputs_declared(),
        )

    def _on_prop_changed(self, node_id: str, key: str, value: object) -> None:
        # 改动先落在这份内存图上；点「保存」时才拼成定义写进核心
        # （保存会先校验，不通过就不落库 —— 见 canvas._on_save）。
        for node in self.canvas._nodes:  # noqa: SLF001
            if node["id"] != node_id:
                continue
            if key == "title":
                node["title"] = str(value or "")
                self.canvas.update_node_title(node_id, str(value or ""))
            for prop in node.get("props", []):
                if prop.get("key") != key:
                    continue
                prop["value"] = value
                if prop.get("kind") == "resource":
                    options = prop.get("options") or []
                    found = next(
                        (item for item in options if item.get("value") == value),
                        None,
                    )
                    prop["unavailable"] = not bool(
                        found
                        and not found.get("unavailable")
                        and found.get("available", True)
                    )
                break
            return

    def _on_branch_target_requested(
        self, node_id: str, label: str, target_id: str,
    ) -> None:
        self.canvas.set_condition_branch_target(node_id, label, target_id)
        if self.canvas._selected == node_id:  # noqa: SLF001
            self._refresh_inspector()
