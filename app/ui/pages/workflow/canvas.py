"""工作流 · 画布（自由拖拽画布：节点摆位 + 连线）。

两代的由来，写给下一个人：

· 批②（2026-10-09 早些时候）：连线编辑上线 —— 但那时画布还是"竖排列表"，
  只能"右键 → 选目标"，且跨节点连线画在节点**下层**、从节点背后穿过。
· 批③（2026-10-09，本批，所有者原话"能不能做那种画布，可以有自己随意拖拽、
  连线的那种"）：画布改成**二维自由画布** ——
    ① 节点**拖拽摆位**：坐标是定义 JSON 的正式字段（`Node.Position`，随保存 /
       导出 / 导入全程带走；旧图没有坐标 → 首次打开自动排布）；
    ② **从节点右缘圆点拖出连线**，松开在目标节点上即连上（条件节点弹
       「是 / 否」标注选择）；右键菜单的「连线到…」原样保留（两条入口、
       同一条 `connect_nodes` 编排）；
    ③ 连线画在**节点上层**的透明覆盖层里 —— 从根上解决"线被节点挡住"
       （覆盖层鼠标穿透，不抢任何交互）。
"""
from __future__ import annotations

import json
from typing import Any

from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt, QSizeF, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...widgets.badge import StatusBadge, Tag
from ...widgets.base import IconBox, stretch_spacer
from ...widgets.button import IconButton, PrimaryButton, SecondaryButton
from . import dialogs as dialogs_module
from ....services import services
from ....infrastructure.providers.specs import workflows as workflow_spec
from ....infrastructure.providers.specs.workflows import NODE_TYPES, WORKFLOW_STATUS_TONE
from ...theme import tokens

#: 分支标注的规范值（与核心 `NormalizeBranchLabel` 同口径 —— 界面只认这两个，
#: 其它变体（true/false/yes/no）由核心在**入库侧**折算，界面不认也不猜）。
BRANCH_LABELS = ("是", "否")

#: 输出口（拖连线起点）的命中半径 / 画出来的半径（像素），以及口中心离节点
#: 边缘的内缩量 —— 端口圆点**必须整个画在节点内**：贴在边缘上会被控件边界
#: 裁成半个圆（2026-10-09 批次③截图实测，左/右各一个"C"形）。
_PORT_HIT_R = 12
_PORT_DRAW_R = 4.5
_PORT_INSET = 8

#: 旧图自动排布的列参数（首次打开没有坐标的图：竖向一列摆开，与老观感一致）。
_AUTO_COL_X = 200
_AUTO_ROW_H = 118
_AUTO_TOP = 26

#: AI 草稿分层布局的**列间通道**（2026-10-12 起列距 = 每列最宽节点 + 它）：
#: 通道同时是跨列绕行边的走线空间（分岔图的"否"边要从两列之间绕过去）。
_AUTO_COL_GAP = 48

#: 节点宽度的可拖范围（内容自适应在 [下限, 上限] 内取值；拖宽同理夹取）。
_NODE_W_MIN = 120
_NODE_W_MAX = 420

#: 节点坐标的合法范围（像素）。上限是**硬保护**：画布底板跟着节点包围盒长，
#: 坐标失控 = 底板失控 = 重绘面积失控 = 整页卡顿（2026-10-09 真机实测：
#: 拖拽增量算错让节点一路飞出几千像素，滚动条巨大、全局卡顿）。
_POS_MIN = 8
_POS_MAX = 4000

#: 浮起模式下画布灰卡与面板边缘的内缩量（左 / 右 / 下贴边、顶上贴头部分隔线
#: 的下一格）—— 与 AI 助手对话区 `ChatSurface` 的 10px 内缩同口径。
#: 内缩是刻意的：滚动态下底板会超出视口，**贴边画**必然在某些滚动位置
#: 把浮起卡片的描边 / 圆角盖掉；留 10px 白边则任何滚动位置都盖不到。
_CANVAS_INSET = 10


def auto_layout_positions(nodes: list[dict[str, Any]],
                          edges: list[dict[str, Any]], *,
                          widths: dict[str, int] | None = None) -> None:
    """给「AI 草稿」的节点就地排一套**分层布局**（写进 position）。

    模型只给图、不给坐标。方向按图的**形状**定（2026-10-12 真机反馈
    "节点不多就别让幕布滚动"）：

    · **没有分岔**（每个节点进出线都 ≤ 1）→ **竖排一列**：链条纵向长，
      典型 5~7 个节点一屏放得下；横排的链条反而要左右滚（就是上一版
      被真机打回的形态）；
    · **有分岔**（有节点一线分两路或两路汇一头）→ **横排分层**：
      列 = 从起点算的最长路径深度，分岔往上下错行；跨列汇入（深度差 ≥ 2
      的"短路"边，典型 = 短分支直接接到汇聚点）的目标再往下错 2 行 ——
      "否"那种边从两列之间的通道绕行，不从中间节点身上碾过去。

    列距 / 车道距按**节点的真实宽度**收紧（`widths` = 渲染后量到的实际宽；
    内容自适应宽之后，短标题的节点不再拖着一大截空白占画布）。图很小，
    O(n²) 随便用。深度不收敛（环图；正常到不了这里，校验挡着）就什么都不动，
    交给 `_render` 的兜底排布。只动内存里的 position（保存时随定义落库），
    这是**呈现**不是数据变换。
    """
    ids = [str(n.get("id", "")) for n in nodes]
    if not ids or "" in ids:
        return
    succ: dict[str, list[str]] = {i: [] for i in ids}
    pred: dict[str, list[str]] = {i: [] for i in ids}
    for e in edges:
        a, b = str(e.get("from", "")), str(e.get("to", ""))
        if a in succ and b in succ and b not in succ[a]:
            succ[a].append(b)
            pred[b].append(a)

    depth = {i: 0 for i in ids}
    converged = False
    for _ in range(len(ids) + 1):
        changed = False
        for a, bs in succ.items():
            for b in bs:
                if depth[b] <= depth[a]:
                    depth[b] = depth[a] + 1
                    changed = True
        if not changed:
            converged = True
            break
    if not converged:
        return

    has_branch = (any(len(set(v)) >= 2 for v in succ.values())
                  or any(len(set(v)) >= 2 for v in pred.values()))

    order = {nid: k for k, nid in enumerate(ids)}
    cols: list[list[str]] = [[] for _ in range(max(depth.values()) + 1)]
    for nid in sorted(ids, key=lambda i: (depth[i], order[i])):
        cols[depth[nid]].append(nid)

    # 纵轴（cross）打包：同列自上而下不叠放；跨列汇入（深度差 ≥2）的目标
    # 再往下错 2 行，给绕行边让出通道。
    row: dict[str, int] = {}
    for col in cols:
        desired: dict[str, int] = {}
        for nid in col:
            d = 0
            placed = [(a, row[a]) for a in pred[nid] if a in row]
            if placed:
                d = round(sum(r for _, r in placed) / len(placed))
                for a, r in placed:
                    if depth[nid] - depth[a] >= 2:
                        d = max(d, r + 2)
            desired[nid] = max(0, d)
        prev = -1
        for nid in sorted(col, key=lambda i: (desired[i], order[i])):
            row[nid] = max(desired[nid], prev + 1)
            prev = row[nid]

    def _w(nid: str) -> int:
        return max(60, int((widths or {}).get(nid, 0)) or 268)

    pos_of = {str(n.get("id", "")): n for n in nodes}
    if not has_branch:
        # 竖排：深度 → 行（y）；cross 车道 → x（无分岔只有一条车道 = 老竖一列）
        lane_w: dict[int, int] = {}
        for nid, r in row.items():
            lane_w[r] = max(lane_w.get(r, 0), _w(nid))
        lane_x: dict[int, int] = {}
        x = _AUTO_COL_X
        for r in sorted(lane_w):
            lane_x[r] = x
            x += lane_w[r] + _AUTO_COL_GAP
        for nid in ids:
            pos_of[nid]["position"] = {
                "x": min(lane_x[row[nid]], _POS_MAX),
                "y": min(_AUTO_TOP + depth[nid] * _AUTO_ROW_H, _POS_MAX),
            }
        return
    # 横排：深度 → 列（x = 前面每列的宽度 + 通道），cross 行 → y
    col_x: list[int] = []
    x = _AUTO_COL_X
    for col in cols:
        col_x.append(x)
        x += max((_w(nid) for nid in col), default=200) + _AUTO_COL_GAP
    for nid in ids:
        pos_of[nid]["position"] = {
            "x": min(col_x[depth[nid]], _POS_MAX),
            "y": min(_AUTO_TOP + row[nid] * _AUTO_ROW_H, _POS_MAX),
        }


class FlowNode(QFrame):
    """画布上的一个节点（自由画布：可拖拽摆位；右缘圆点拖出连线）。"""

    activated = pyqtSignal(str)
    # ⚠️ 只能是 **QPoint**：PyQt6 里 contextMenuEvent.globalPos() 给的是
    # QPoint，消费端 QMenu.exec 收的也是 QPoint。曾写成 QPointF ——
    # emit 类型不符当场抛 TypeError，事件处理器里没人接，PyQt 直接
    # abort 整个进程（真机右键节点 → 闪退，2026-10-07，audit ⑬ 有回归）。
    menuRequested = pyqtSignal(str, QPoint)
    #: 拖拽摆位：发的是节点**目标左上角**（画布内容区坐标，父级 = 画布体）。
    moveRequested = pyqtSignal(str, QPoint)
    #: 从输出口拖连线：光标移动（画布内容区坐标）—— 画布据此画橡皮筋。
    connecting = pyqtSignal(str, QPoint)
    #: 从输出口拖连线：松开（画布内容区坐标）—— 画布据此找落点、走连线编排。
    connectDropped = pyqtSignal(str, QPoint)
    #: 右缘拖拽改宽（2026-10-12）：发 (node_id, 新宽度)。画布把它记进节点
    #: 字典（保存时随定义走，核心有正式字段）并同步连线与底板尺寸。
    resized = pyqtSignal(str, int)

    def __init__(self, node: dict[str, Any], index: int,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.node_id = node["id"]
        self.setObjectName("FlowNode")
        self.setProperty("selected", "false")
        self.setProperty("terminal", "true" if node["type"] in ("start", "end") else "false")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

        # 交互状态：None = 没在拖；"move" = 拖节点；"connect" = 拖连线。
        # 光标位置统一用 **globalPosition**：节点跟着鼠标移动时，控件局部坐标
        # 会"跟着控件走"（增量恒为 0，拖不动）—— 全局坐标没有这个陷阱。
        # ⚠️ 拖摆位用**增量制**（每步只加"这一步鼠标走了多少"，`_last_global`
        #    逐步推进）：用"按下起的累计位移 + 当前位置"会把上一步重复叠加 ——
        #    节点越拖越快、一路飞出画布，底板跟着无限长大（2026-10-09 真机
        #    报的"无限放大 + 全局卡顿"就是它，见 moveRequested 的注释）。
        self._mode: str | None = None
        self._press_global: QPoint | None = None
        self._last_global: QPoint | None = None
        self._dragging = False
        self._resize_start_width = 0

        meta = NODE_TYPES.get(node["type"], NODE_TYPES["tool"])
        fg, bg = tokens.tone(meta["tone"])
        terminal = node["type"] in ("start", "end")

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 10, 14, 10)
        lay.setSpacing(10)

        lay.addWidget(IconBox(meta["icon"], fg, bg, size=28, icon_size=15,
                              radius=tokens.RADIUS["lg"]), 0, Qt.AlignmentFlag.AlignVCenter)

        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(2)
        title = QLabel(node["title"])
        title.setObjectName("FlowNodeTitle")
        self._title = title
        text_box.addWidget(title)

        sub = QLabel(f"#{index + 1}")
        sub.setObjectName("FlowNodeMeta")
        text_box.addWidget(sub)
        lay.addLayout(text_box, 1)

        if not terminal:
            self._tag = Tag(meta["name"], tone_name=meta["tone"])
            lay.addWidget(self._tag, 0, Qt.AlignmentFlag.AlignVCenter)
        else:
            self._tag = None
        self._terminal = terminal

        # 宽度 = **内容自适应**（2026-10-12 真机反馈"节点中间空白太多"）：
        # 边距 + 图标 + 标题实宽 + 类型徽标，不再一律 268 —— 短标题的节点
        # 不用拖着一大截空白占画布。下限兜住极短标题的观感，上限给长标题。
        # 使用者拖右缘改宽后，画布把宽度记进节点字典，_render 会优先用它。
        self.ensurePolished()
        title_w = self._title.fontMetrics().horizontalAdvance(self._title.text())
        total = 12 + 28 + 10 + title_w + 14
        if self._tag is not None:
            total += 10 + self._tag.sizeHint().width()
        lo, hi = (120, 220) if terminal else (150, 320)
        self.setFixedWidth(max(lo, min(total, hi)))

    # -----------------------------------------------------------------
    def set_selected(self, selected: bool) -> None:
        value = "true" if selected else "false"
        if self.property("selected") == value:
            return
        self.setProperty("selected", value)
        self.style().unpolish(self)
        self.style().polish(self)

    def set_title(self, title: str) -> None:
        self._title.setText(str(title or ""))

    # -----------------------------------------------------------------
    # 输入 / 输出口（画在节点边缘上的小圆点）
    # -----------------------------------------------------------------
    def out_anchor(self) -> QPoint:
        """输出口中心（节点局部坐标）：右缘**往内缩 8px** —— 连线从这里出发。"""
        return QPoint(self.width() - _PORT_INSET, self.height() // 2)

    def in_anchor(self) -> QPoint:
        """输入口中心（节点局部坐标）：左缘**往内缩 8px** —— 连线落到这里。"""
        return QPoint(_PORT_INSET, self.height() // 2)

    def _on_out_port(self, local: QPoint) -> bool:
        anchor = self.out_anchor()
        return (abs(local.x() - anchor.x()) <= _PORT_HIT_R
                and abs(local.y() - anchor.y()) <= _PORT_HIT_R)

    def paintEvent(self, event):  # noqa: N802
        # 先让 QFrame/样式把卡片本体（底色 / 边框 / 选中态）画完，再在边缘
        # 补两个**口**的小圆点 —— 输出口（右，主色，拖连线的起点）、
        # 输入口（左，描边色，只是"线会落到这里"的指示）。
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(QColor(tokens.PALETTE["primary"]), 1.6))
        painter.setBrush(QColor(tokens.PALETTE["bg_app"]))
        out = self.out_anchor()
        painter.drawEllipse(QPointF(out), _PORT_DRAW_R, _PORT_DRAW_R)
        painter.setPen(QPen(QColor(tokens.PALETTE["border_strong"]), 1.4))
        inpt = self.in_anchor()
        painter.drawEllipse(QPointF(inpt), _PORT_DRAW_R - 1, _PORT_DRAW_R - 1)
        painter.end()

    # -----------------------------------------------------------------
    # 鼠标手势：拖摆位 / 拖连线 / 右缘拖宽 / 点选中（四者在按下时按位置分流）
    # -----------------------------------------------------------------
    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_global = event.globalPosition().toPoint()
            self._last_global = self._press_global
            self._dragging = False
            if self._on_out_port(event.position().toPoint()):
                self._mode = "connect"
                self.connecting.emit(self.node_id, self._to_body(event))
            elif self._on_resize_edge(event.position().toPoint()):
                # 右缘细条（避开输出口圆点）：按住左右拖 = 改宽（2026-10-12）。
                self._mode = "resize"
                self._resize_start_width = self.width()
            else:
                self._mode = "move"
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._mode == "connect":
            self.connecting.emit(self.node_id, self._to_body(event))
            return
        if self._mode == "resize" and self._press_global is not None:
            now = event.globalPosition().toPoint()
            self._apply_width(
                self._resize_start_width + (now.x() - self._press_global.x()))
            return
        if self._mode == "move" and self._last_global is not None:
            now = event.globalPosition().toPoint()
            if not self._dragging and (
                    now - self._press_global).manhattanLength() > 4:
                self._dragging = True  # 超过阈值才算拖 —— 否则"点选中"会误判成拖
            if self._dragging:
                # 增量制：只加"这一步走了多少"（见 __init__ 的 ⚠️ 注释）。
                delta = now - self._last_global
                self._last_global = now
                self.moveRequested.emit(self.node_id, self.pos() + delta)
            return
        if self._mode is None:
            # 没按键的移动 = 悬停：右缘给左右拉宽光标（避开输出口），其余照旧
            near_edge = self._on_resize_edge(event.position().toPoint())
            self.setCursor(Qt.CursorShape.SizeHorCursor if near_edge
                           else Qt.CursorShape.PointingHandCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._mode is not None:
            if self._mode == "connect":
                self.connectDropped.emit(self.node_id, self._to_body(event))
            elif self._mode == "resize":
                pass  # 宽度在 move 里已实时落账；点一下右缘不选中（无意义动作）
            elif not self._dragging:
                # 没拖动 = 点选中（老行为原样保留）
                self.activated.emit(self.node_id)
            self._mode = None
            self._dragging = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _apply_width(self, new_w: int) -> None:
        """把宽度落到控件上并广播（夹在可拖范围内）。验收走同一条通道：
        `_apply_width` → resized 信号 → 画布记账（audit ⑬-w）。"""
        new_w = max(_NODE_W_MIN, min(_NODE_W_MAX, int(new_w)))
        if new_w != self.width():
            self.setFixedWidth(new_w)
            self.resized.emit(self.node_id, new_w)

    def _on_resize_edge(self, pos: QPoint) -> bool:
        """右缘 9px 细条 = 拉宽手柄。输出口圆点也在右缘（垂直居中），它的
        命中判定**先于**这里 —— 圆点附近仍是"拖连线"，不抢。"""
        return (self.width() - pos.x() <= 9
                and not (abs(pos.y() - self.height() // 2) <= 16))

    def _to_body(self, event) -> QPoint:
        """事件位置 → **画布内容区坐标**（父级坐标系；橡皮筋与落点判定都用它）。"""
        parent = self.parentWidget()
        if parent is None:
            return event.globalPosition().toPoint()
        return parent.mapFromGlobal(event.globalPosition().toPoint())

    def contextMenuEvent(self, event):  # noqa: N802
        self.menuRequested.emit(self.node_id, event.globalPos())


class _CanvasBody(QWidget):
    """画布内容区（点阵背景）。

    自由画布批③起**不再有布局**：节点是绝对定位的子控件（画布算好几何、
    拖动直接改几何）—— 二维摆位就是"子控件各自的坐标"，不需要再维护
    任何"顺序"。
    """

    _STEP = 16

    def __init__(self, parent: QWidget | None = None, round_corners: bool = False):
        super().__init__(parent)
        #: 由 `WorkflowCanvas` 注入：体尺寸变化时通知它（把覆盖层跟着改大小）
        self.on_resized = None
        #: 由 `WorkflowCanvas` 注入：右键落在体上（空白 / 连线）时的处理 ——
        #: 命中连线返回 True（事件收下），没命中返回 False（照常忽略）。
        self.on_context_menu = None
        #: 浮起模式：底色画成**四角圆角**的卡片（工作流设计页三栏浮起后，
        #  中栏画布是一块内缩的圆角灰卡 —— 与 AI 助手对话区 `ChatSurface` 同款）。
        self.round_corners = round_corners

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        if callable(self.on_resized):
            self.on_resized()

    def contextMenuEvent(self, event):  # noqa: N802
        # 右键落在**画布体**上（节点是子控件，右键节点走节点自己的菜单）。
        # 覆盖层是鼠标穿透的，所以"右键线条"的事件最终落在这里 —— 由画布做
        # 点到曲线的命中判定（见 WorkflowCanvas._edge_at）。
        if callable(self.on_context_menu) and self.on_context_menu(
                event.globalPos(), event.pos()):
            event.accept()
            return
        event.ignore()

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        bg = QColor(tokens.PALETTE["bg_app"])
        if self.round_corners:
            # 圆角卡片形态：底色与点阵都收进圆角路径里，四角外露出面板的白底
            # 与描边（不裁的话，方角灰底会把浮起卡片的圆角和描边盖掉）。
            path = QPainterPath()
            radius = float(tokens.RADIUS["2xl"])
            path.addRoundedRect(
                QRectF(0, 0, self.width(), self.height()), radius, radius)
            # 大面积圆角**开**抗锯齿（边是斜线，不开=锯齿）；点阵依旧**不开**
            # ——单像素点开了会糊成一团、快照漂移（2026-10-09 批②实测）。
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.fillPath(path, bg)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            painter.setClipPath(path)
        else:
            painter.fillRect(self.rect(), bg)

        dot = QColor(tokens.PALETTE["canvas_dot"])
        points = [
            QPointF(x, y)
            for y in range(self._STEP, self.height(), self._STEP)
            for x in range(self._STEP, self.width(), self._STEP)
        ]
        # ⚠️ 点阵**不开抗锯齿**：开了单像素点被画成模糊的一团，快照对比
        # 立刻漂移（2026-10-09 批②实测 workflow 0.460% 就是这么来的）。
        painter.setPen(QPen(dot, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawPoints(points)
        painter.end()


class _EdgeLayer(QWidget):
    """连线的透明覆盖层 —— 画在**节点上层**（鼠标穿透，不抢任何交互）。

    为什么在节点上面：连线画在下层时，任何"从上方节点连到下方节点"的线都会被
    中间节点挡掉一段（所有者真机截图报过："连接的线条还会被节点给挡住"）。
    覆盖层方案让线**永远可见**；节点拖开也不会被任何东西挡。
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._specs: list[dict[str, Any]] = []

    def set_specs(self, specs: list[dict[str, Any]]) -> None:
        # 只重绘"新旧连线覆盖到的区域"：整层 update 的话，画布越大、拖动越卡
        #（覆盖层与底板同大，整层重画 = 每次鼠标移动都光栅化几百万像素）。
        old = self._specs_bbox()
        self._specs = specs
        new = self._specs_bbox()
        dirty = old.united(new) if not old.isNull() else new
        if dirty.isNull():
            self.update()
        else:
            self.update(dirty.toAlignedRect())

    def _specs_bbox(self) -> QRectF:
        box = QRectF()
        for spec in self._specs:
            for key in ("p0", "c1", "c2", "p1"):
                box = box.united(QRectF(spec[key], QSizeF(1, 1)))
            lp = spec.get("label_pos")
            if lp is not None:
                box = box.united(QRectF(lp, QSizeF(1, 1)))
        # 外扩：箭头 / 标注小签 / 线宽都会超出控制点包围盒一点
        return box.adjusted(-24, -24, 24, 24) if not box.isNull() else box

    def specs_count(self) -> int:
        """当前在画的连线条数（橡皮筋不计）—— 验收用。"""
        return len(self._specs)

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for spec in self._specs:
            self._draw_edge(painter, spec)
        painter.end()

    @staticmethod
    def _draw_edge(painter: QPainter, spec: dict) -> None:
        """画一条连线：贝塞尔主体 + 箭头 +（可选）分支标注小签。"""
        color = QColor(spec["color"])
        p0, c1, c2, p1 = spec["p0"], spec["c1"], spec["c2"], spec["p1"]

        path = QPainterPath(p0)
        path.cubicTo(c1, c2, p1)
        if spec.get("dashed"):
            pen = QPen(color, 1.6, Qt.PenStyle.DashLine)
        else:
            pen = QPen(color, 1.6)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        if spec.get("dashed"):
            return  # 橡皮筋不画箭头、不画标注

        # 箭头：方向取曲线末端（c2 → p1）的走向，尖头扎进目标节点
        line = p1 - c2
        length = (line.x() ** 2 + line.y() ** 2) ** 0.5 or 1.0
        ux, uy = line.x() / length, line.y() / length
        tip = p1
        base = QPointF(tip.x() - ux * 8, tip.y() - uy * 8)
        normal = QPointF(-uy, ux)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPolygon(
            QPointF(base.x() + normal.x() * 4, base.y() + normal.y() * 4),
            QPointF(base.x() - normal.x() * 4, base.y() - normal.y() * 4),
            tip,
        )

        label = spec.get("label", "")
        if label:
            fm = painter.fontMetrics()
            w = fm.horizontalAdvance(label) + 10
            pos = spec["label_pos"]
            painter.setPen(QPen(color, 1))
            painter.setBrush(QColor(tokens.PALETTE["bg_app"]))
            # ⚠️ 圆角矩形走**整数**重载：PyQt6 对 (float, float, float, float, …)
            # 没有对应签名，传浮点当场抛 TypeError（2026-10-09 自由画布批③实测）。
            painter.drawRoundedRect(
                int(pos.x() - w / 2), int(pos.y() - 8), int(w), 16, 4, 4)
            painter.setPen(QPen(color, 1))
            painter.drawText(
                int(pos.x() - w / 2), int(pos.y() - 8), int(w), 16,
                Qt.AlignmentFlag.AlignCenter, label)


def _normalize_loaded_edges(raw: Any) -> tuple[list[dict[str, str]], bool]:
    """把定义里的 edges 读成画布的边模型。

    返回（边列表, 是否有读不懂的边）。读不懂的边**不静默丢**：调用方拿着
    `corrupt=True` 要拦保存 —— 保存下去那条边就没了，那是静默丢数据。
    """
    edges: list[dict[str, str]] = []
    corrupt = False
    for edge in raw or []:
        if isinstance(edge, (list, tuple)) and len(edge) >= 2:
            label = str(edge[2]) if len(edge) >= 3 else ""
            edges.append({"from": str(edge[0]), "to": str(edge[1]),
                          "label": label})
        elif isinstance(edge, dict) and edge.get("from") and edge.get("to"):
            edges.append({"from": str(edge["from"]), "to": str(edge["to"]),
                          "label": str(edge.get("label", "") or "")})
        else:
            corrupt = True
    return edges, corrupt


class WorkflowCanvas(QFrame):
    """流程画布：节点库 → 画布 → 属性面板 的中间一栏（自由拖拽画布）。"""

    nodeSelected = pyqtSignal(str)
    # `addNodeRequested = pyqtSignal(str)` 于 2026-10-02 删除（清尾批 **T6-3**）：
    # 它声明了"外部请求加节点"，但**全仓没有任何 `.emit()` 与 `.connect()`**
    # （核实过 `app/` `tests/` `scripts/` 三处）—— 是个**永远不会响**的信号，
    # 留着只会让下一个人以为"这里有个加节点的入口"。
    # 加节点走的是 `add_node()` 的直接调用（节点库拖拽与"空库注入样例"共用同一条路）。
    # ⚠️ 别把它捡回来：真要加"外部请求加节点"的入口，先在调用方写出 `.emit()`，
    #    再接上处理函数，最后才补声明 —— 顺序反了就是又一个死信号。
    #: 请求"运行"。**编排交给页面层**（`page.py` 的 `_on_run`）——
    #: 画布上的「运行」与列表行的「运行」走**同一条路**，
    #: 两处各写一份就会慢慢分叉（一个能跑、一个不能跑）。
    runRequested = pyqtSignal()
    #: 请求"试运行"（只验数据流，不建任务、不碰目标）。
    #: 编排同样交给页面层（`page.py` 的 `_on_dry_run`）——与「运行」同款纪律。
    dryRunRequested = pyqtSignal()
    #: 请求"AI 生成草稿"（P2-⑥）。编排交给页面层（`page.py` 的 `_on_ai_draft`）
    #: —— 弹窗要能被验收替换，与「运行 / 试运行」同款纪律。
    draftRequested = pyqtSignal()
    #: 请求"去看这张图的执行记录"（带工作流名，用于预填执行记录页的搜索框）。
    viewRunsRequested = pyqtSignal(str)

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None,
                 floating: bool = False):
        super().__init__(parent)
        self.setObjectName("CanvasPanel")
        self.window_ref = window
        #: 浮起模式（2026-10-11 UI 同步批）：画布底板画成内缩圆角卡、
        #: 滚动区透明 —— 与 AI 助手中栏同款"白面板浮起"。
        self._floating = floating
        self._workflow_id = ""
        self._version = 0
        self._nodes: list[dict[str, Any]] = []
        self._inputs_declared = False
        self._inputs: list[dict[str, Any]] = []
        self._node_widgets: dict[str, FlowNode] = {}
        self._selected: str | None = None
        # 显式连线模型：{"from","to","label"}，label ∈ {"", "是", "否"}。
        self._edges: list[dict[str, str]] = []
        # 定义里有读不懂的边 → 拦保存（读不懂还硬存 = 丢边）
        self._edges_corrupt = False
        # 批量改边（条件分支替换）期间压住中间刷新，最后统一通知一次
        self._suspend_edge_refresh = False
        # 拖连线进行中：起点节点 id + 光标位置（画布内容区坐标）
        self._connecting_from: str | None = None
        self._rubber_pos: QPoint | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        lay.addWidget(self._build_header())

        scroll = QScrollArea()
        scroll.setObjectName("CanvasScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        if floating:
            # 浮起模式：滚动区自己**透明**（QSS 按 floating 属性收底色），
            # 白面板的描边与圆角从它身上透出来 —— 底色改由底板自绘圆角卡。
            scroll.setProperty("floating", "true")

        self._body = _CanvasBody(round_corners=floating)
        self._body.on_resized = self._on_body_resized
        self._body.on_context_menu = self._on_body_context_menu
        self._body.setMinimumSize(760, 480)
        if floating:
            # 底板内缩进一层透明衬套（四周 10px 白边）：滚动态下底板会超出
            # 视口，贴边画必然在部分滚动位置盖掉面板描边 / 圆角（见 _CANVAS_INSET）。
            wrap = QWidget()
            wrap_lay = QVBoxLayout(wrap)
            wrap_lay.setContentsMargins(
                _CANVAS_INSET, _CANVAS_INSET, _CANVAS_INSET, _CANVAS_INSET)
            wrap_lay.setSpacing(0)
            wrap_lay.addWidget(self._body)
            self._body_wrap = wrap
            scroll.setWidget(wrap)
        else:
            self._body_wrap = None
            scroll.setWidget(self._body)
        # 覆盖层（连线画在节点上层；鼠标穿透）—— 建在体上、随体重置大小
        self._edge_layer = _EdgeLayer(self._body)
        lay.addWidget(scroll, 1)
        self._scroll = scroll

    # -----------------------------------------------------------------
    def _build_header(self) -> QWidget:
        head = QWidget()
        head.setObjectName("CanvasHeader")
        # 58 = 与 AI 助手三栏顶栏同高（2026-10-11 UI 同步批；此前 52，并排差 6px）。
        head.setFixedHeight(58)
        head_lay = QHBoxLayout(head)
        head_lay.setContentsMargins(16, 0, 12, 0)
        head_lay.setSpacing(10)

        self._title = QLabel("—")
        self._title.setObjectName("ChatPanelTitle")
        head_lay.addWidget(self._title)

        # ⚠️ 这里**不能**预置成「已启用」：什么都没加载时显示"已启用"是假话
        # （此前是这么写的，登记为 B0.5 审计的 C-13）。用「—」+ 中性色调，
        # 与全站"查不到显示「—」"同一口径。
        self._status = StatusBadge("—", tone_name="neutral")
        head_lay.addWidget(self._status)

        # 「启用」的边界要说在**看得见的地方**，而不是只在启用那一下弹一次提示：
        # 平台还没有定时 / 事件触发，"已启用"的含义是"这条是可用的"，
        # **不是**"它会自己跑"。不说这句，使用者会等一条永远不会开始的流程。
        # （标签只在已启用时出现 —— 草稿 / 已停用不需要它。）
        self._enabled_hint = QLabel("启用不会自动执行（暂无定时 / 事件触发）")
        self._enabled_hint.setObjectName("FlowNodeMeta")
        self._enabled_hint.setVisible(False)
        head_lay.addWidget(self._enabled_hint)

        # 连线的两条用法写在看得见的地方（自由画布批③）：拖拽是新交互，
        # 不写一句，第一次用的人未必猜得到右缘那个圆点是干什么的。
        self._hint = QLabel("拖动节点摆位置 · 从节点右缘圆点拖出连线")
        self._hint.setObjectName("FlowNodeMeta")
        head_lay.addWidget(self._hint)

        head_lay.addWidget(stretch_spacer())

        self._node_count = QLabel("")
        self._node_count.setObjectName("FlowNodeMeta")
        head_lay.addWidget(self._node_count)

        # 「AI 生成」在「保存」**左边**：生成草稿是搭图的起点 ——
        # 生成 → 放进画布 → 人看过改过 → 保存 → 试运行 → 运行，顺序就是使用顺序。
        ai_btn = SecondaryButton("AI 生成", icon="sparkles", size="sm")
        ai_btn.clicked.connect(self.draftRequested.emit)
        head_lay.addWidget(ai_btn)

        save_btn = SecondaryButton("保存", icon="check", size="sm")
        save_btn.clicked.connect(self._on_save)
        head_lay.addWidget(save_btn)

        # 「试运行」在「运行」**左边**：先验后跑的顺序就是使用顺序。
        # 只验数据流（工具节点回占位、不建任务、不碰目标），与「运行」
        # 的差别写在弹窗里 —— 按钮上不说，这里也不多说一句。
        dry_btn = SecondaryButton("试运行", icon="eye", size="sm")
        dry_btn.clicked.connect(self.dryRunRequested.emit)
        head_lay.addWidget(dry_btn)

        run_btn = PrimaryButton("运行", icon="play", size="sm")
        # 运行**真的跑**（第二批引擎落地）：先问项目与目标，再由核心建运行记录
        # 并异步调度。前置没满足时如实说清（没工作流 / 没保存 / 没选项目）。
        run_btn.clicked.connect(self.runRequested.emit)
        head_lay.addWidget(run_btn)

        more_btn = IconButton("more", size=30, icon_size=15, tooltip="更多")
        more_btn.clicked.connect(lambda: self._show_more(more_btn))
        head_lay.addWidget(more_btn)
        return head

    # -----------------------------------------------------------------
    def load(self, workflow_id: str) -> None:
        workflow = services.workflow.get(workflow_id)
        if workflow is None:
            return
        self._workflow_id = workflow_id
        # 版本号留着保存时用：核心靠它发现"这张图在别处被改过"，
        # 不带版本号的保存会被拒（防静默覆盖）。
        self._version = int(workflow.get("version", 0) or 0)
        self._title.setText(workflow["name"])
        self._status.setText(workflow["status"])
        self._status.set_tone(
            WORKFLOW_STATUS_TONE.get(workflow["status"], "neutral"),
            text=workflow["status"],
        )
        self._nodes = [dict(n) for n in services.workflow.nodes(workflow_id)]
        self._inputs_declared = bool(workflow.get("inputs_declared"))
        self._inputs = list(workflow.get("input_schema") or [])
        self._selected = None
        # 连线模型的唯一真相 = **库里的 definition**（核心按它执行）。
        # 读不懂的边不拦打开、只拦保存 —— 能看能跑，硬存才危险。
        try:
            raw_edges = json.loads(
                workflow.get("definition", "") or "{}").get("edges") or []
        except (ValueError, AttributeError):
            raw_edges = []
        self._edges, self._edges_corrupt = _normalize_loaded_edges(raw_edges)
        self._enabled_hint.setVisible(workflow.get("status") == "已启用")
        self._ensure_positions()
        self._render()

    def _ensure_positions(self) -> None:
        """给**没有坐标**的节点（旧图）发一套首屏排布 + 把**越界坐标收回合法区**
        —— 只落在内存里，保存时随定义写下去（下一次打开就按真实坐标摆了）。

        自动排布刻意用"竖一列"（老画布的观感）：更新鲜的横向/自动布局都要
        引入布局算法与更多口径，第一版不猜 —— 拖一下就比任何自动布局准。
        越界收回是给"拖拽增量算错时代"存下的坏坐标一个自愈出口（2026-10-09
        真机：飞出去的节点重启后会被拉回 4000 以内，滚动条即可找到）。
        """
        for index, node in enumerate(self._nodes):
            pos = node.get("position")
            if isinstance(pos, dict) and pos.get("x") is not None:
                x = min(max(int(pos.get("x", 0) or 0), _POS_MIN), _POS_MAX)
                y = min(max(int(pos.get("y", 0) or 0), _POS_MIN), _POS_MAX)
                if (x, y) != (pos.get("x"), pos.get("y")):
                    node["position"] = {"x": x, "y": y}
                continue
            node["position"] = {"x": _AUTO_COL_X,
                                "y": _AUTO_TOP + index * _AUTO_ROW_H}

    def workflow_name(self) -> str:
        """当前打开的工作流名（「查看执行记录」预填搜索框用）。"""
        return self._title.text()

    def input_declarations(self) -> tuple[bool, list[dict[str, Any]]]:
        return self._inputs_declared, [dict(item) for item in self._inputs]

    def inputs_declared(self) -> bool:
        return bool(self._inputs_declared)

    def input_schema(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._inputs]

    def node_summaries(self) -> list[dict[str, Any]]:
        return [{
            "id": str(n.get("id", "")),
            "title": str(n.get("title", "") or ""),
            "type": str(n.get("type", "") or ""),
        } for n in self._nodes]

    def set_input_declarations(self, declared: bool, inputs: list[dict[str, Any]]) -> None:
        self._inputs_declared = bool(declared)
        self._inputs = [dict(item) for item in inputs]
        self._notify("流程输入已更新 —— 记得点「保存」写进工作流")

    def rename_display(self, name: str) -> None:
        """画布标题跟着改名走（**只改标题，不重载**）。

        为什么不重载：重载会把使用者手上没保存的改动抹掉 —— 改名只动了名字，
        图没变，没有理由让画布回到库里的样子。
        """
        self._title.setText(name)

    def refresh_status(self, status_display: str) -> None:
        """状态徽标与"启用不会自动执行"提示跟着启停走（同样只改显示，不重载）。"""
        self._status.set_tone(
            WORKFLOW_STATUS_TONE.get(status_display, "neutral"), text=status_display)
        self._enabled_hint.setVisible(status_display == "已启用")

    def reset(self) -> None:
        """回到"没有打开任何工作流"的样子（打开的那条被删掉时用）。

        ⚠️ 显示「—」而不是留着旧名字：留着旧名等于在编辑一条已经不存在的
        工作流 —— 下一次点保存会得到"工作流不存在"，话是诚实的，
        但界面先误导了人，那不行。
        """
        self._workflow_id = ""
        self._version = 0
        self._nodes = []
        self._inputs_declared = False
        self._inputs = []
        self._selected = None
        self._edges = []
        self._edges_corrupt = False
        self._connecting_from = None
        self._rubber_pos = None
        self._title.setText("—")
        self._status.set_tone("neutral", text="—")
        self._enabled_hint.setVisible(False)
        self._render()
        self.nodeSelected.emit("")

    def load_definition(self, definition_json: str, *, name: str = "") -> bool:
        """把一份定义装进画布（AI 生成草稿用，P2-⑥）。

        **内存动作**：装进来的是"屏幕上的图"，点「保存」才写进工作流 ——
        与删节点同一句口径。模型只给图不给坐标 → 装进来就排一套分层布局
        （`auto_layout_positions`：链条横排、分岔错行），分岔图的"否"边
        不再从中间节点身上碾过去（2026-10-11 真机反馈"自动排版好"）。
        返回 False = 定义读不出来（人话提示已给）。
        """
        try:
            defn = json.loads(definition_json or "{}")
        except ValueError:
            self._notify("生成的定义读不出来 —— 请再生成一次")
            return False
        nodes_def = defn.get("nodes") or []
        if not isinstance(nodes_def, list) or not nodes_def:
            self._notify("生成的定义里没有节点 —— 请再生成一次")
            return False
        tool_choices = workflow_spec.tool_choices()
        needs_skills = any(
            isinstance(n, dict) and n.get("type") == "skill"
            for n in nodes_def
        )
        skill_choices = self._skill_choices() if needs_skills else []
        built: list[dict[str, Any]] = []
        for n in nodes_def:
            if not isinstance(n, dict) or not n.get("id"):
                continue
            node_type = str(n.get("type", ""))
            meta = NODE_TYPES.get(node_type)
            if meta is None:
                continue  # 读不懂的类型不装（校验也过不了，装进来是噪音）
            cfg = n.get("config") if isinstance(n.get("config"), dict) else {}
            cfg = cfg or {}
            built.append({
                "id": str(n["id"]),
                "type": node_type,
                "title": str(n.get("title", "") or meta["name"]),
                "config": dict(cfg),
                "props": workflow_spec.node_props(
                    node_type,
                    title=str(n.get("title", "") or meta["name"]),
                    config=dict(cfg),
                    available_tools=tool_choices,
                    available_skills=skill_choices,
                ),
            })
        edges = [{"from": e[0], "to": e[1], "label": (e[2] if len(e) > 2 else "")}
                 for e in (defn.get("edges") or []) if isinstance(e, (list, tuple)) and len(e) >= 2]
        self._nodes = built
        self._inputs_declared = isinstance(defn.get("inputs"), list)
        self._inputs = list(defn.get("inputs") or []) if self._inputs_declared else []
        self._edges = edges
        self._edges_corrupt = False
        self._selected = None
        # 两阶段排版（2026-10-12）：先渲染一遍拿到**内容自适应宽**的真实值，
        # 再按真实宽度排分层布局、按新坐标重摆 —— 用猜的宽度会把通道又拉宽回去
        #（上一版按固定 268 估，5 节点的链条横着要滚动一屏，真机打回）。
        self._render()
        auto_layout_positions(
            self._nodes, self._edges,
            widths={nid: wd.width() for nid, wd in self._node_widgets.items()})
        self._render()
        suffix = f"（{name}）" if name else ""
        self._notify(f"AI 草稿已放进画布{suffix} —— 看过改过之后，记得点「保存」写进工作流")
        return True

    def _on_save(self) -> None:
        """把画布上的图存下去（核心会先校验，不通过就不落库）。

        保存**只动定义**（节点、连线与摆放坐标）—— 改名、启用停用是
        **改信息不是改图**，走列表的「更多」菜单（它们的保存**不 bump 版本号**，
        见 `UpdateWorkflowMetaTx`）。
        """
        if not self._workflow_id:
            self._notify("没有正在编辑的工作流 —— 请先在「我的工作流」里选一个，或点「新建工作流」")
            return
        if self._edges_corrupt:
            # 定义里有读不懂的连线：硬存下去那条边就静默消失 —— 与"拍平"是
            # 同一类事故。拦下来把话说清，修复定义前不许存。
            self._notify("这张图里有读不懂的连线 —— 保存会把它弄丢，请先在定义文件里修好再打开")
            return
        self._sync_positions_from_widgets()
        result = services.workflow.save(
            workflow_id=self._workflow_id, nodes=self._nodes,
            edges=self._edges, version=self._version,
            inputs=self._inputs if self._inputs_declared else None)
        self._notify(result.message)
        issues = result.data.get("issues") or []
        # 校验清单（清尾 P0-3）：完整问题清单不再丢在地上 ——
        # 被拒时逐条看全（此前只弹第一条，"另有 N 处"永远见不到）；
        # 带提醒保存成功时清单也真的存在，不再只说"见校验清单"。
        # ⚠️ **经模块属性**调（不直接 import 函数名）：端到端脚本要能按模块
        # 替换它 —— 模态框在离屏环境里点不掉，直接绑死会把整条验收卡住。
        if issues and (not result.ok or any(i.get("level") != "error" for i in issues)):
            dialogs_module.show_validation_report(
                self.window_ref,
                issues=issues,
                node_titles={n["id"]: n.get("title", "") for n in self._nodes},
                saved=result.ok,
            )
        if result.ok:
            # 保存成功后版本号要跟上下一次 —— 不更新的话第二次保存会被判成版本冲突。
            self._version = int(result.data.get("version", self._version) or self._version)

    def workflow_id(self) -> str:
        return self._workflow_id

    def target_defaults(self) -> dict[str, str]:
        """「运行 / 试运行」弹窗的初始目标 / 端口 —— 从画布节点配置里带，不让人重填。

        引擎的顺位本来就是 **节点自己的目标优先**，弹窗里填的只是"没写目标的
        节点"的兜底；页面先前没把节点值带进弹窗，人填了目标 IP、弹窗却空着，
        看起来像配置没被读到（真机验收反馈，2026-10-07，运行与试运行两个弹窗
        同一款问题、同一次修）。取法每一条都说得清来源，凑不出就空着，一个字
        不编：

        ① 选中的是工具节点且填了目标 → 用它的（人正看着这个节点的配置）；
        ② 否则全图工具节点填的目标去重后**恰好一个** → 用它（多个各不相同时
           替谁做主都不诚实，宁可空着让弹窗问）；
        ③ 都没有 → 空。
        """
        def prop_of(node: dict[str, Any], key: str) -> str:
            for prop in node.get("props", []):
                if prop.get("key") == key:
                    return str(prop.get("value", "") or "").strip()
            return ""

        selected = self.selected_node()
        if selected and selected.get("type") == "tool":
            target = prop_of(selected, "target")
            if target:
                return {"target": target, "ports": prop_of(selected, "ports")}
        tool_nodes = [n for n in self._nodes if n.get("type") == "tool"]
        pairs = {(prop_of(n, "target"), prop_of(n, "ports")) for n in tool_nodes}
        targets = {t for t, _ in pairs} - {""}
        if len(targets) == 1:
            target = targets.pop()
            ports = {p for t, p in pairs if t == target} - {""}
            return {"target": target,
                    "ports": ports.pop() if len(ports) == 1 else ""}
        return {"target": "", "ports": ""}

    def saved(self) -> bool:
        """当前画布是否有对应的已保存工作流（「运行」的前置）。"""
        return bool(self._workflow_id)

    def selected_node(self) -> dict[str, Any] | None:
        for node in self._nodes:
            if node["id"] == self._selected:
                return node
        return None

    # -----------------------------------------------------------------
    # 连线模型
    # -----------------------------------------------------------------
    def _chain_edges_of(self, nodes: list[dict[str, Any]]) -> list[dict[str, str]]:
        """把一组节点按顺序连成链（旧语义的等价形态）。"""
        return [{"from": str(nodes[i]["id"]), "to": str(nodes[i + 1]["id"]),
                 "label": ""} for i in range(len(nodes) - 1)]

    def _is_pure_chain(self) -> bool:
        """当前边模型是不是"一条按顺序的链"（无标注、无岔路、无缺边）。

        加节点时用它决定要不要自动接线：纯链图沿用旧便利（插进去自动接好）；
        岔路图自动接线会接出错误的路 —— 只加节点不连线，让人自己连。
        """
        if self._edges_corrupt:
            return False
        return self._edges == self._chain_edges_of(self._nodes)

    def connect_nodes(self, from_id: str, to_id: str, label: str = "") -> bool:
        """在两个节点之间连一条线（**编排本体**，拖拽 / 右键菜单 / 验收共用）。

        这里只做"画布上说得清"的前置判断（自环 / 重复 / 标注口径），让使用者
        **连线那一刻**就知道错，而不是攒到保存才被核心打回；图的合法性最终
        仍由核心校验把关 —— 这里不写第二份完整判据。

        返回 True = 已连上（记得保存）。
        """
        ids = {n["id"] for n in self._nodes}
        if from_id not in ids or to_id not in ids:
            self._notify("图上找不到要连的节点 —— 先把节点加回画布")
            return False
        if from_id == to_id:
            self._notify("不能把节点连到自己")
            return False
        if any(e["from"] == from_id and e["to"] == to_id for e in self._edges):
            self._notify("这两个节点之间已经有一条连线了 —— 要改就先删掉旧的")
            return False
        label = (label or "").strip()
        source = next((n for n in self._nodes if n["id"] == from_id), None)
        is_condition = bool(source) and source.get("type") == "condition"
        if label and not is_condition:
            self._notify("只有「条件判断」节点能带「是 / 否」标注 —— 普通连线不带标注")
            return False
        if label and label not in BRANCH_LABELS:
            self._notify("分支标注只认「是」/「否」")
            return False
        if is_condition:
            outs = [e for e in self._edges if e["from"] == from_id]
            if len(outs) >= 2:
                self._notify("条件节点最多两条出线（一「是」一「否」）—— 先删一条再连")
                return False
            if outs and not label:
                self._notify("条件节点分岔后每条路都要标注 —— 这条要标「是」或「否」")
                return False
            if label and any(e["label"] == label for e in outs):
                self._notify(f"已经有一条「{label}」路了 —— 两条路要一「是」一「否」")
                return False
        self._edges.append({"from": from_id, "to": to_id, "label": label})
        self._render()
        self._refresh_selected_props()
        suffix = f"，标注「{label}」" if label else ""
        self._notify(f"已连线{suffix} —— 记得点「保存」写进工作流")
        return True

    def remove_edge(self, from_id: str, to_id: str) -> bool:
        """删掉两个节点之间的连线（同一条边不管标注，一对节点只有一条）。

        返回 True = 真的删了（没这条线时如实返回 False，不假装删过）。
        """
        before = len(self._edges)
        self._edges = [e for e in self._edges
                       if not (e["from"] == from_id and e["to"] == to_id)]
        if len(self._edges) == before:
            return False
        self._render()
        self._refresh_selected_props()
        self._notify("已删除连线 —— 记得点「保存」写进工作流")
        return True

    def set_condition_branch_target(
        self, source_id: str, label: str, target_id: str,
    ) -> bool:
        """简单条件模式的「是 / 否」目标维护（复用现有连线编排改边）。"""
        source = next((n for n in self._nodes if n["id"] == source_id), None)
        if source is None or source.get("type") != "condition":
            self._notify("只有条件判断节点可以设置分支目标")
            return False
        if label not in BRANCH_LABELS:
            self._notify("分支标注只认「是」/「否」")
            return False
        target_id = str(target_id or "").strip()
        outs = [e for e in self._edges if e["from"] == source_id]
        if any(e.get("label") not in ("", *BRANCH_LABELS) for e in outs):
            self._notify("条件节点的连线状态异常，请先在画布上整理连线")
            return False
        labeled_yes = [e for e in outs if e.get("label") == "是"]
        labeled_no = [e for e in outs if e.get("label") == "否"]
        unlabeled = [e for e in outs if not e.get("label")]
        if (len(labeled_yes) > 1 or len(labeled_no) > 1 or len(unlabeled) > 1
                or (unlabeled and (labeled_yes or labeled_no))):
            self._notify("当前条件连线无法用简单分支表示，请先在画布上整理连线")
            return False
        legacy_edge = (
            unlabeled[0] if len(unlabeled) == 1 and not labeled_yes and not labeled_no
            else None
        )
        if label == "否" and legacy_edge is not None:
            self._notify("当前是旧式单出线，请先设置「成立时执行」分支")
            return False

        labeled = labeled_yes if label == "是" else labeled_no
        other_labeled = labeled_no if label == "是" else labeled_yes
        current_edge = labeled[0] if labeled else None
        ids = {str(n["id"]) for n in self._nodes}
        if target_id and (target_id not in ids or target_id == source_id):
            self._notify("目标节点不存在，不能连接")
            return False
        if target_id and any(e["to"] == target_id for e in other_labeled):
            self._notify("这个节点已经连接到另一条分支了")
            return False
        if target_id and current_edge is not None and current_edge["to"] == target_id:
            return True
        if not target_id and current_edge is None and not (
                legacy_edge is not None and label == "是"):
            return True

        self._suspend_edge_refresh = True
        ok = True
        try:
            if current_edge is not None:
                self.remove_edge(source_id, current_edge["to"])
            if legacy_edge is not None and label == "是":
                self.remove_edge(source_id, legacy_edge["to"])
            if target_id:
                ok = self.connect_nodes(source_id, target_id, label=label)
        finally:
            self._suspend_edge_refresh = False
        self._refresh_selected_props()
        return ok

    def edges(self) -> list[dict[str, str]]:
        """当前边模型的快照（验收与页面层取用；改动请走 connect/remove）。"""
        return [dict(e) for e in self._edges]

    # -----------------------------------------------------------------
    # 汇聚策略（P1-⑤）
    # -----------------------------------------------------------------
    def incoming_count(self, node_id: str) -> int:
        """一个节点的入边数（它是不是汇聚点的判据；验收也用）。"""
        return sum(1 for e in self._edges if e.get("to") == node_id)

    def ensure_join_strategy_prop(self, node: dict[str, Any]) -> None:
        """把「汇聚策略」配置项补进 / 摘出节点的属性表单（右栏按 props 渲染）。

        只有**汇聚点**（≥2 条入边的工具 / 技能 / 条件 / 转换节点）才需要这个配置：
        单入边节点上显示它，等于暗示"配了会生效"，而引擎对单入边节点不理会
        这个配置。连线 / 删线会改变谁是汇聚点，所以这个方法在**每次选中节点**
        时都要跑一遍（不是只在加载时算一次）—— 选中与连线后的刷新都落到这里。
        """
        if node.get("type") not in ("tool", "skill", "http", "loop", "condition", "transform"):
            return
        props = node.setdefault("props", [])
        existing = next((p for p in props if p.get("key") == "join_strategy"), None)
        if self.incoming_count(str(node["id"])) < 2:
            if existing is not None:
                props.remove(existing)
            return
        if existing is not None:
            return
        cfg = node.get("config") if isinstance(node.get("config"), dict) else {}
        props.append(workflow_spec.make_join_strategy_prop(cfg))

    def _refresh_selected_props(self) -> None:
        """连线变动后重发一次选中：右栏按"现在的图"重算配置项
        （汇聚点多了/少了第二条入边，「汇聚策略」字段要跟着出现/消失）。"""
        if self._selected and not self._suspend_edge_refresh:
            self.nodeSelected.emit(self._selected)

    # -----------------------------------------------------------------
    # 摆位（自由画布批③）
    # -----------------------------------------------------------------
    def move_node(self, node_id: str, x: int, y: int) -> bool:
        """把节点摆到 (x, y)（画布内容区坐标）—— 拖动与验收共用同一条编排。

        坐标夹到合法区（8 ~ 4000）：下限防"拖出可见区再也点不到"，
        上限防"坐标失控把底板撑到天文数字"（见 _POS_MAX 的注释）。
        """
        widget = self._node_widgets.get(node_id)
        node = next((n for n in self._nodes if n["id"] == node_id), None)
        if widget is None or node is None:
            return False
        x = min(max(int(x), _POS_MIN), _POS_MAX)
        y = min(max(int(y), _POS_MIN), _POS_MAX)
        widget.move(x, y)
        node["position"] = {"x": x, "y": y}
        self._update_body_size()
        self._sync_edges()
        return True

    def positions(self) -> dict[str, dict[str, int]]:
        """全部节点的坐标快照（验收用；改动请走 move_node）。"""
        out: dict[str, dict[str, int]] = {}
        for node in self._nodes:
            pos = node.get("position")
            if isinstance(pos, dict):
                out[node["id"]] = {"x": int(pos.get("x", 0)),
                                   "y": int(pos.get("y", 0))}
        return out

    def _sync_positions_from_widgets(self) -> None:
        """保存前把**控件此刻的真实几何**抄回节点字典 —— 拖到哪存到哪，
        中间态（比如拖动信号处理顺序）不会让存下去的和看到的不一样。"""
        for node in self._nodes:
            widget = self._node_widgets.get(node["id"])
            if widget is not None:
                node["position"] = {"x": widget.x(), "y": widget.y()}

    # -----------------------------------------------------------------
    # 渲染（自由画布：绝对定位，不再有布局）
    # -----------------------------------------------------------------
    def _render(self) -> None:
        for widget in list(self._node_widgets.values()):
            widget.setParent(None)
            widget.deleteLater()
        self._node_widgets.clear()

        self._node_count.setText(f"{len(self._nodes)} 个节点")

        for index, node in enumerate(self._nodes):
            pos = node.get("position")
            if not isinstance(pos, dict):
                pos = {"x": _AUTO_COL_X, "y": _AUTO_TOP + index * _AUTO_ROW_H}
                node["position"] = pos
            widget = FlowNode(node, index, parent=self._body)
            # 使用者拖宽过的节点（width 记在节点字典、随定义保存）优先；
            # 没设过的（0/缺席）保持构造时的内容自适应宽。
            stored_w = int(node.get("width") or 0)
            if stored_w:
                widget.setFixedWidth(max(_NODE_W_MIN, min(_NODE_W_MAX, stored_w)))
            widget.setGeometry(int(pos.get("x", _AUTO_COL_X)),
                               int(pos.get("y", _AUTO_TOP)),
                               widget.width(),
                               max(56, widget.sizeHint().height()))
            widget.activated.connect(self.select)
            widget.menuRequested.connect(self._show_node_menu)
            widget.moveRequested.connect(self._on_node_move_requested)
            widget.connecting.connect(self._on_connecting)
            widget.connectDropped.connect(self._on_connect_dropped)
            widget.resized.connect(self._on_node_resized)
            widget.show()
            self._node_widgets[node["id"]] = widget

        # 覆盖层永远在节点上层（连线不被节点挡的机制就是它）
        self._update_body_size()
        self._edge_layer.raise_()
        self._sync_edges()
        if self._selected:
            self.select(self._selected, emit=not self._suspend_edge_refresh)

    def _update_body_size(self) -> None:
        """画布内容区的大小 = 视口与"节点包围盒 + 边距"的较大者。"""
        right = 0
        bottom = 0
        for widget in self._node_widgets.values():
            right = max(right, widget.x() + widget.width())
            bottom = max(bottom, widget.y() + widget.height())
        self._body.setMinimumSize(max(760, right + 80), max(480, bottom + 80))

    def _on_body_resized(self) -> None:
        self._edge_layer.setGeometry(0, 0, self._body.width(), self._body.height())

    # -----------------------------------------------------------------
    # 边几何：连线的两个端点（口）怎么选、贝塞尔怎么弯
    # -----------------------------------------------------------------
    def _anchor_pair(self, src: FlowNode, dst: FlowNode) -> tuple[QPointF, QPointF, bool]:
        """按两节点的相对方位选一对"口"。

        返回（起点, 终点, 是否横向）。横向连：右缘 → 左缘；竖向连：下缘 → 上缘
        （相对在上就反过来）。**按方位选口**是自由画布的必要件 —— 竖排时代
        所有线都是"下 → 上"，现在节点在哪都有可能。
        """
        s_geo, d_geo = src.geometry(), dst.geometry()
        s_c, d_c = s_geo.center(), d_geo.center()
        dx = d_c.x() - s_c.x()
        dy = d_c.y() - s_c.y()
        # 横向连的端点 = 两侧的口（节点边缘内缩 8px，与画出来的圆点同一个锚）
        if abs(dx) >= abs(dy):
            if dx >= 0:
                p0 = QPointF(s_geo.x() + s_geo.width() - _PORT_INSET, s_c.y())
                p1 = QPointF(d_geo.x() + _PORT_INSET, d_c.y())
            else:
                p0 = QPointF(s_geo.x() + _PORT_INSET, s_c.y())
                p1 = QPointF(d_geo.x() + d_geo.width() - _PORT_INSET, d_c.y())
            return p0, p1, True
        if dy >= 0:
            p0 = QPointF(s_c.x(), s_geo.bottom())
            p1 = QPointF(d_c.x(), d_geo.top())
        else:
            p0 = QPointF(s_c.x(), s_geo.top())
            p1 = QPointF(d_c.x(), d_geo.bottom())
        return p0, p1, False

    @staticmethod
    def _bezier_spec(p0: QPointF, p1: QPointF, horizontal: bool,
                     label: str = "") -> dict[str, Any]:
        """两点 + 方位 → 一条贝塞尔（含控制点与标注位置）。"""
        if horizontal:
            k = max(46.0, abs(p1.x() - p0.x()) * 0.45)
            sign = 1.0 if p1.x() >= p0.x() else -1.0
            c1 = QPointF(p0.x() + sign * k, p0.y())
            c2 = QPointF(p1.x() - sign * k, p1.y())
        else:
            k = max(40.0, abs(p1.y() - p0.y()) * 0.45)
            sign = 1.0 if p1.y() >= p0.y() else -1.0
            c1 = QPointF(p0.x(), p0.y() + sign * k)
            c2 = QPointF(p1.x(), p1.y() - sign * k)
        t = 0.35
        mt = 1 - t
        label_pos = QPointF(
            mt**3 * p0.x() + 3 * mt**2 * t * c1.x() + 3 * mt * t**2 * c2.x() + t**3 * p1.x(),
            mt**3 * p0.y() + 3 * mt**2 * t * c1.y() + 3 * mt * t**2 * c2.y() + t**3 * p1.y(),
        )
        color_key = {"是": "success", "否": "danger"}.get(label, "border_strong")
        return {"p0": p0, "c1": c1, "c2": c2, "p1": p1, "label": label,
                "color": tokens.PALETTE[color_key], "label_pos": label_pos}

    def _edge_specs(self) -> list[dict[str, Any]]:
        """覆盖层此刻要画的全部连线（含拖连线进行中的橡皮筋）。"""
        specs: list[dict[str, Any]] = []
        for edge in self._edges:
            src = self._node_widgets.get(edge["from"])
            dst = self._node_widgets.get(edge["to"])
            if src is None or dst is None:
                continue
            p0, p1, horizontal = self._anchor_pair(src, dst)
            spec = self._bezier_spec(p0, p1, horizontal, edge["label"])
            # 边的身份随规格带走：右键线条的命中判定要能映射回边模型
            spec["edge"] = edge
            specs.append(spec)
        if self._connecting_from is not None and self._rubber_pos is not None:
            src = self._node_widgets.get(self._connecting_from)
            if src is not None:
                from_parent = QPointF(src.x() + src.width() - _PORT_INSET,
                                      src.y() + src.height() / 2)
                rubber = self._bezier_spec(
                    from_parent, QPointF(self._rubber_pos), True)
                rubber["dashed"] = True
                specs.append(rubber)
        return specs

    def _sync_edges(self) -> None:
        self._edge_layer.set_specs(self._edge_specs())

    # -----------------------------------------------------------------
    # 右键线条删线（2026-10-09 真机反馈："可以通过右键线条，进行删除吗"）
    # -----------------------------------------------------------------
    def _edge_at(self, pos: QPoint, tolerance: float = 8.0) -> dict[str, str] | None:
        """命中判定：点击点附近（默认 8px）有没有连线。

        覆盖层鼠标穿透、右键事件落在画布体上，所以"点到曲线"的距离判定在
        这里做：每条连线沿贝塞尔取 32 个采样点，取最近距离达标的那条。
        橡皮筋（拖连线进行中的虚线）不算真连线，跳过。
        多条线交叉时取最近的一条 —— 不猜更远的。
        """
        best: tuple[float, dict[str, str]] | None = None
        px, py = float(pos.x()), float(pos.y())
        for spec in self._edge_specs():
            edge = spec.get("edge")
            if edge is None:
                continue
            p0, c1, c2, p1 = spec["p0"], spec["c1"], spec["c2"], spec["p1"]
            steps = 32
            for i in range(steps + 1):
                t = i / steps
                mt = 1 - t
                x = (mt**3 * p0.x() + 3 * mt**2 * t * c1.x()
                     + 3 * mt * t**2 * c2.x() + t**3 * p1.x())
                y = (mt**3 * p0.y() + 3 * mt**2 * t * c1.y()
                     + 3 * mt * t**2 * c2.y() + t**3 * p1.y())
                d = (x - px) ** 2 + (y - py) ** 2
                if best is None or d < best[0]:
                    best = (d, edge)
        if best is not None and best[0] <= tolerance ** 2:
            return best[1]
        return None

    def _remove_edge_at(self, pos: QPoint) -> bool:
        """右键删线的编排本体：命中哪条删哪条；没命中如实返回 False。"""
        edge = self._edge_at(pos)
        if edge is None:
            return False
        return self.remove_edge(edge["from"], edge["to"])

    def _on_body_context_menu(self, global_pos: QPoint, body_pos: QPoint) -> bool:
        """右键落在画布体上（覆盖层穿透过来）：命中连线 → 弹"删除这条连线"。

        弹窗写明**从哪到哪**（带标注）—— 删错了线比删不掉更糟。
        返回 True = 事件被处理（含"命中但取消了删除"）。
        """
        edge = self._edge_at(body_pos)
        if edge is None:
            return False
        titles = {n["id"]: n.get("title", n["id"]) for n in self._nodes}
        suffix = f"（{edge['label']}）" if edge["label"] else ""
        menu = QMenu(self)
        menu.addAction(f"删除连线：{titles.get(edge['from'], edge['from'])} → "
                       f"{titles.get(edge['to'], edge['to'])}{suffix}")
        if menu.exec(global_pos) is not None:
            self.remove_edge(edge["from"], edge["to"])
        return True

    # -----------------------------------------------------------------
    # 拖拽的编排（手势在 FlowNode 里，落到模型上都在这里）
    # -----------------------------------------------------------------
    def _on_node_move_requested(self, node_id: str, target: QPoint) -> None:
        self.move_node(node_id, target.x(), target.y())

    def _on_node_resized(self, node_id: str, width: int) -> None:
        """右缘拖宽落账：宽度记进**节点字典**（保存时随定义走 —— 它是 proto
        `WorkflowNode.width` 正式字段，核心重序列化不丢），连线与底板尺寸
        跟着重算。节点坐标不动 —— 拉宽只改这一块的大小。"""
        node = self._node_map().get(node_id)
        if node is not None:
            node["width"] = int(width)
        self._sync_edges()
        self._update_body_size()

    def _node_map(self) -> dict[str, dict[str, Any]]:
        return {str(n.get("id", "")): n for n in self._nodes}

    def _on_connecting(self, node_id: str, pos: QPoint) -> None:
        self._connecting_from = node_id
        self._rubber_pos = pos
        self._sync_edges()

    def _on_connect_dropped(self, node_id: str, pos: QPoint) -> None:
        self._connecting_from = None
        self._rubber_pos = None
        target = self._node_at(pos)
        self._sync_edges()
        if target is not None and target != node_id:
            self._request_connect(node_id, target)

    def _node_at(self, pos: QPoint) -> str | None:
        """画布内容区坐标下**最上面**的那个节点（后画的在上；重叠时的口径）。"""
        for node_id in reversed(list(self._node_widgets)):
            widget = self._node_widgets[node_id]
            if widget.geometry().contains(pos):
                return node_id
        return None

    def _request_connect(self, from_id: str, to_id: str) -> None:
        """拖拽 / 菜单选完目标后的收尾：条件节点要问分支标注，其余直连。

        ⚠️ 弹窗**经模块属性**调（`dialogs_module.ask_branch_label`）：
        模态框在离屏环境里点不掉，验收要能按模块替换它 —— 与
        `ask_run_options` 同一条先例。取消（返回 None）就当没连。
        """
        source = next((n for n in self._nodes if n["id"] == from_id), None)
        label = ""
        if source is not None and source.get("type") == "condition":
            # 条件节点连线一律问标注 —— "顺着往下走"的那条也标成「是」，
            # 比让人猜"不标会怎样"诚实（旧的"门"形状照常能读、能存，不受影响）。
            titles = {n["id"]: n.get("title", n["id"]) for n in self._nodes}
            chosen = dialogs_module.ask_branch_label(
                self.window_ref, node_title=titles.get(from_id, from_id),
                target_title=titles.get(to_id, to_id))
            if chosen is None:
                return
            label = chosen
        self.connect_nodes(from_id, to_id, label=label)

    # -----------------------------------------------------------------
    def select(self, node_id: str, *, emit: bool = True) -> None:
        self._selected = node_id
        for key, widget in self._node_widgets.items():
            widget.set_selected(key == node_id)
        if emit:
            self.nodeSelected.emit(node_id)

    def update_node_title(self, node_id: str, title: str) -> None:
        """配置面板改标题后同步节点与画布卡片（不重建整张图）。"""
        for node in self._nodes:
            if node.get("id") == node_id:
                node["title"] = str(title or "")
                widget = self._node_widgets.get(node_id)
                if widget is not None:
                    widget.set_title(str(title or ""))
                return

    def _skill_choices(self) -> list[dict[str, Any]]:
        """已启用技能的选择器选项（核心没连上时如实给空）。

        ⚠️ 与数据层 `_enabled_skill_options` 同一判据（**已启用**）：
        停用的技能出现在可选清单里，就会"选得进、存不下"（保存时核心按
        同一判据拒绝）。核心没连上时如实给空 —— 节点照常加，下拉空着。
        """
        try:
            return list(services.skill.enabled_choices())
        except Exception:  # noqa: BLE001
            return []

    def add_node(
        self,
        node_type: str,
        initial_config: dict[str, Any] | None = None,
    ) -> None:
        meta = NODE_TYPES.get(node_type)
        if meta is None:
            return
        # 结束节点之前插入，保证「结束」始终在末尾
        index = len(self._nodes)
        if self._nodes and self._nodes[-1]["type"] == "end":
            index = len(self._nodes) - 1
        existing_ids = {str(n.get("id", "")) for n in self._nodes}
        serial = len(self._nodes) + 1
        node_id = f"n{serial}_{node_type}"
        while node_id in existing_ids:
            serial += 1
            node_id = f"n{serial}_{node_type}"
        cfg = dict(initial_config or {})
        node = {
            "id": node_id,
            "type": node_type,
            "title": meta["name"],
            "config": cfg,
            # 配置项**与"从库里读回节点"共用同一份构造**（`specs/workflows.node_props`）：
            # 各写一份的话，刚拖上画布的节点会缺「工具」「条件表达式」字段，
            # 于是它永远填不了、也永远存不进去。
            "props": workflow_spec.node_props(
                node_type,
                title=meta["name"],
                config=cfg,
                available_tools=workflow_spec.tool_choices(),
                available_skills=self._skill_choices() if node_type == "skill" else None,
            ),
            # 新节点摆在**全图最下方**（拖走再摆是使用者的事 —— 第一版不猜位置）
            "position": self._next_node_position(),
        }
        # 岔路图**不能自动接线**（会接出错误的路）：只有纯链图（或空图）
        # 才沿用旧便利 —— 新节点插进链里自动接好。
        was_chain = self._is_pure_chain()
        self._nodes.insert(index, node)
        if was_chain:
            self._edges = self._chain_edges_of(self._nodes)
        self._render()
        self.select(node["id"])
        if was_chain:
            # 节点现在**加得进内存也会被保存**（"保存"按钮走真核心），
            # 所以这句话不再说"本地演示"——改说"记得保存"，否则会被当成已经存好了。
            self._notify(f"已添加「{meta['name']}」节点（记得点「保存」写进工作流）")
        else:
            self._notify(f"已添加「{meta['name']}」节点 —— 它还没连线，右键它选「连线到…」"
                         "（记得点「保存」写进工作流）")

    def _next_node_position(self) -> dict[str, int]:
        """新节点的落点**跟图的形状走**（与 auto_layout_positions 同一套判据）：
        分岔图（横排）放最右再往右一格（顶行，链条往右长）；
        链条图（竖排）放最低点下面一行（链条往下长，老口径）。
        空图从首行首列开始。"""
        if not self._nodes:
            return {"x": _AUTO_COL_X, "y": _AUTO_TOP}
        idset = {str(n.get("id", "")) for n in self._nodes}
        succ: dict[str, set[str]] = {}
        indeg: dict[str, int] = {}
        for e in self._edges:
            a, b = str(e.get("from", "")), str(e.get("to", ""))
            if a in idset and b in idset:
                succ.setdefault(a, set()).add(b)
                indeg[b] = indeg.get(b, 0) + 1
        branch = (any(len(v) >= 2 for v in succ.values())
                  or any(v >= 2 for v in indeg.values()))
        if branch:
            # 最右节点的**右缘** + 一个通道（宽 = 节点实际宽，拖宽过用拖后的）
            right_edges = [
                int((n.get("position") or {}).get("x", _AUTO_COL_X))
                + max(120, int(n.get("width") or 0) or 268)
                for n in self._nodes]
            return {"x": min(max(right_edges, default=_AUTO_COL_X) + _AUTO_COL_GAP,
                             _POS_MAX),
                    "y": _AUTO_TOP}
        bottoms = [int((n.get("position") or {}).get("y", _AUTO_TOP))
                   + (_AUTO_ROW_H - 30) for n in self._nodes]
        return {"x": _AUTO_COL_X, "y": max(bottoms, default=_AUTO_TOP) + 26}

    def delete_node(self, node_id: str) -> None:
        """把一个节点从画布上拿掉。

        连线怎么处理分两种情况（连线是显式的，不再是"删节点自动重接"）：

        · **单一上下游的普通节点**（一进一出、都不带标注）：自动把上下游**接通**
          —— 这保持顺序流时代"删节点不用管线"的便利；
        · **岔路上的节点**（多进 / 多出 / 带标注）：只摘掉与它相连的线并**如实提醒
          重新连线** —— 替使用者决定"上游直接接下游"会把没走过的分支接成活路，
          那是语义事故。

        开始 / 结束节点也**允许删**：删掉后保存时校验会提醒"没有开始 / 结束节点"
        （是提醒、不是拒绝）。不在这里替使用者决定"这两个不许动" ——
        画布是画图的地方，图合不合法由校验说，且它说得很具体。
        """
        node = next((n for n in self._nodes if n["id"] == node_id), None)
        if node is None:
            return
        ins = [e for e in self._edges if e["to"] == node_id]
        outs = [e for e in self._edges if e["from"] == node_id]
        bridgeable = (len(ins) == 1 and len(outs) == 1
                      and not ins[0]["label"] and not outs[0]["label"]
                      and ins[0]["from"] != outs[0]["to"])
        self._nodes = [n for n in self._nodes if n["id"] != node_id]
        if bridgeable:
            self._edges = [e for e in self._edges
                           if e["to"] != node_id and e["from"] != node_id]
            # 桥接前先查重：上下游之间**本来就有一条线**时不再补（补了就是
            # 重复边，保存时核心会判它非法）—— 2026-10-09 自由画布批③冒烟抓到。
            if not any(e["from"] == ins[0]["from"] and e["to"] == outs[0]["to"]
                       for e in self._edges):
                self._edges.append({"from": ins[0]["from"],
                                    "to": outs[0]["to"], "label": ""})
        else:
            self._edges = [e for e in self._edges
                           if e["to"] != node_id and e["from"] != node_id]
        if self._selected == node_id:
            self._selected = None
        self._render()
        # 右栏可能还停在刚删掉的那个节点上 —— 发一次"现在选中的是谁"把它带回来
        # （没有选中时 `selected_node()` 返回 None，右栏自己会清空）。
        self.nodeSelected.emit(self._selected or "")
        if bridgeable:
            self._notify(f"已删除「{node['title']}」节点，上下游已接通（记得点「保存」写进工作流）")
        else:
            self._notify(f"已删除「{node['title']}」节点，与它相连的连线一并移除 —— "
                         "记得重新连线，再点「保存」写进工作流")

    def _show_node_menu(self, node_id: str, pos) -> None:
        """弹节点右键菜单。**编排都在 `connect_nodes` / `remove_edge` /
        `_on_node_action`** —— 菜单是模态的，离屏环境里点不掉，端到端要能
        直接调编排那一半（与「更多」菜单的 `_on_more_action` 是同一条先例）。"""
        menu = QMenu(self)
        titles = {n["id"]: n.get("title", n["id"]) for n in self._nodes}
        connect_menu = menu.addMenu("连线到…")
        for target in self._nodes:
            if target["id"] == node_id:
                continue
            act = connect_menu.addAction(f"→ {titles[target['id']]}")
            act.setData(target["id"])
        outs = [e for e in self._edges if e["from"] == node_id]
        if outs:
            remove_menu = menu.addMenu("删除连线…")
            for edge in outs:
                suffix = f"（{edge['label']}）" if edge["label"] else ""
                act = remove_menu.addAction(
                    f"→ {titles.get(edge['to'], edge['to'])}{suffix}")
                act.setData((edge["to"], edge["label"]))
        menu.addAction("删除节点")
        chosen = menu.exec(pos)
        if chosen is None:
            return
        if chosen.text() == "删除节点":
            self._on_node_action(node_id, chosen.text())
            return
        data = chosen.data()
        if isinstance(data, str):
            self._request_connect(node_id, data)
        elif isinstance(data, tuple):
            self.remove_edge(node_id, data[0])

    def _on_node_action(self, node_id: str, action: str) -> None:
        """节点右键菜单的编排（与"弹菜单"分开，见上）。"""
        if action == "删除节点":
            self.delete_node(node_id)
            return
        self._notify(f"「{action}」：这条操作还没有对应动作")

    def _show_more(self, anchor: QWidget) -> None:
        menu = QMenu(self)
        menu.addAction("查看执行记录")
        chosen = menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))
        if chosen is not None:
            self._on_more_action(chosen.text())

    def _on_more_action(self, action: str) -> None:
        """「更多」菜单的编排（与"弹菜单"分开 —— 菜单是模态的，离屏环境里点不掉）。"""
        if action == "查看执行记录":
            # 搜索框匹配的就是「执行编号 / 工作流名称」——预填工作流名，
            # 执行记录页里这张图跑过的运行就都被筛出来了。**不新开一个筛选器**：
            # 那会是"同一个页面两套筛选"。
            self.viewRunsRequested.emit(self._title.text())
            return
        self._notify(f"「{action}」：这条操作还没有对应动作")

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)


__all__ = ["BRANCH_LABELS", "FlowNode", "WorkflowCanvas"]
