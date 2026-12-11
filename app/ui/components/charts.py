"""图表 —— 基于 QPainter 自绘，零第三方依赖。

包含：
    LineChart    多序列平滑折线图（安全态势趋势）
    DonutChart   环形占比图（漏洞风险分布）
    LineLegend   折线图图例（放进卡片标题行）
    DonutLegend  环形图图例（值 + 百分比）
"""

from __future__ import annotations

import math
from typing import Any, Callable

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from ..theme import tokens

# ---------------------------------------------------------------------
# 通用
# ---------------------------------------------------------------------


def _font(size: int, weight: int = 400) -> QFont:
    f = QFont(tokens.font_family())
    f.setPixelSize(size)
    f.setWeight(QFont.Weight(weight))
    return f


def _smooth_path(points: list[QPointF], tension: float = 0.32) -> QPainterPath:
    """由折点生成平滑曲线（Cardinal spline → 三次贝塞尔）。"""
    path = QPainterPath()
    if not points:
        return path
    path.moveTo(points[0])
    if len(points) == 1:
        return path

    for i in range(len(points) - 1):
        p0 = points[i - 1] if i > 0 else points[i]
        p1 = points[i]
        p2 = points[i + 1]
        p3 = points[i + 2] if i + 2 < len(points) else p2

        c1 = QPointF(
            p1.x() + (p2.x() - p0.x()) * tension / 2,
            p1.y() + (p2.y() - p0.y()) * tension / 2,
        )
        c2 = QPointF(
            p2.x() - (p3.x() - p1.x()) * tension / 2,
            p2.y() - (p3.y() - p1.y()) * tension / 2,
        )
        path.cubicTo(c1, c2, p2)
    return path


# ---------------------------------------------------------------------
# 折线图
# ---------------------------------------------------------------------
class LineChart(QWidget):
    """多序列平滑折线图，支持 hover 十字线与数据提示。"""

    def __init__(
        self,
        labels: list[str],
        series: list[dict[str, Any]],
        *,
        y_ticks: int = 5,
        y_min: float | None = None,
        y_max: float | None = None,
        value_format: Callable[[float], str] | None = None,
        show_area: bool = True,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._labels = labels
        self._series = series
        self._y_ticks = y_ticks
        self._y_min = y_min
        self._y_max = y_max
        self._fmt = value_format or (lambda v: f"{int(v):,}")
        self._show_area = show_area
        self._hover_index: int | None = None

        self.setMinimumHeight(180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    # --- 几何 ---
    _PAD_LEFT = 50
    _PAD_RIGHT = 22
    _PAD_TOP = 14
    _PAD_BOTTOM = 26

    def _plot_rect(self) -> QRectF:
        return QRectF(
            self._PAD_LEFT,
            self._PAD_TOP,
            max(10.0, self.width() - self._PAD_LEFT - self._PAD_RIGHT),
            max(10.0, self.height() - self._PAD_TOP - self._PAD_BOTTOM),
        )

    def _bounds(self) -> tuple[float, float]:
        if self._y_min is not None and self._y_max is not None:
            return float(self._y_min), float(self._y_max)

        values = [v for s in self._series for v in s["data"]]
        if not values:
            return 0.0, 1.0
        lo = self._y_min if self._y_min is not None else min(values)
        hi = self._y_max if self._y_max is not None else max(values)
        span = hi - lo
        if span <= 0:
            span = max(abs(hi), 1.0)
        pad = span * 0.18
        bottom = lo if self._y_min is not None else max(0.0, lo - pad)
        top = hi if self._y_max is not None else hi + pad
        return float(bottom), float(top)

    def _points(self) -> list[list[QPointF]]:
        rect = self._plot_rect()
        lo, hi = self._bounds()
        span = hi - lo or 1.0
        count = max(1, len(self._labels) - 1)
        out: list[list[QPointF]] = []
        for s in self._series:
            pts = []
            for i, value in enumerate(s["data"]):
                x = rect.left() + rect.width() * (i / count)
                y = rect.bottom() - rect.height() * ((value - lo) / span)
                pts.append(QPointF(x, y))
            out.append(pts)
        return out

    # --- 绘制 ---
    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self._plot_rect()
        lo, hi = self._bounds()

        # 网格 + Y 轴刻度
        painter.setFont(_font(tokens.FONT_SIZE["tiny"]))
        for i in range(self._y_ticks + 1):
            ratio = i / self._y_ticks
            y = rect.bottom() - rect.height() * ratio
            painter.setPen(QPen(QColor(tokens.PALETTE["divider"]), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            painter.setPen(QColor(tokens.PALETTE["text_tertiary"]))
            painter.drawText(
                QRectF(0, y - 8, self._PAD_LEFT - 8, 16),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                self._fmt(lo + (hi - lo) * ratio),
            )

        # X 轴标签（首尾标签做边界收敛，避免被裁切）
        count = max(1, len(self._labels) - 1)
        painter.setPen(QColor(tokens.PALETTE["text_tertiary"]))
        for i, label in enumerate(self._labels):
            x = rect.left() + rect.width() * (i / count)
            left = min(max(0.0, x - 30.0), float(self.width()) - 60.0)
            painter.drawText(
                QRectF(left, rect.bottom() + 6, 60, 16),
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop),
                label,
            )

        series_points = self._points()

        # 面积填充（只对第一条序列）
        if self._show_area and series_points:
            first = series_points[0]
            area = QPainterPath(QPointF(first[0].x(), rect.bottom()))
            for pt in first:
                area.lineTo(pt)
            area.lineTo(QPointF(first[-1].x(), rect.bottom()))
            area.closeSubpath()
            gradient = QLinearGradient(0, rect.top(), 0, rect.bottom())
            base = QColor(self._series[0]["color"])
            base.setAlpha(46)
            gradient.setColorAt(0.0, base)
            transparent = QColor(self._series[0]["color"])
            transparent.setAlpha(0)
            gradient.setColorAt(1.0, transparent)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(gradient)
            painter.drawPath(area)

        # 折线
        for idx, pts in enumerate(series_points):
            color = QColor(self._series[idx]["color"])
            pen = QPen(color, 2.0)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(_smooth_path(pts))

        # hover 十字线与数据点
        if self._hover_index is not None and series_points:
            i = self._hover_index
            x = series_points[0][i].x()
            painter.setPen(QPen(QColor(tokens.PALETTE["border_strong"]), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            for idx, pts in enumerate(series_points):
                color = QColor(self._series[idx]["color"])
                painter.setPen(QPen(QColor(tokens.PALETTE["bg_surface"]), 2))
                painter.setBrush(color)
                painter.drawEllipse(pts[i], 4.0, 4.0)
            self._draw_tooltip(painter, i, x, series_points)

        painter.end()

    def _draw_tooltip(self, painter: QPainter, index: int, x: float, series_points) -> None:
        rows = [(s["name"], s["data"][index], s["color"]) for s in self._series]
        painter.setFont(_font(tokens.FONT_SIZE["tiny"], 500))
        metrics = painter.fontMetrics()
        title = self._labels[index]
        width = max(
            [metrics.horizontalAdvance(title)]
            + [metrics.horizontalAdvance(f"{n}  {self._fmt(v)}") for n, v, _ in rows]
        ) + 24
        height = 16 + len(rows) * 17 + 8

        rect = self._plot_rect()
        box_x = min(max(rect.left(), x + 12), rect.right() - width)
        box_y = rect.top() + 6
        box = QRectF(box_x, box_y, width, height)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(27, 36, 55, 235))
        painter.drawRoundedRect(box, 6, 6)

        painter.setPen(QColor(tokens.PALETTE["chart_marker"]))
        painter.drawText(
            QRectF(box.left() + 12, box.top() + 6, width - 24, 14),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            title,
        )
        y = box.top() + 24
        for name, value, color in rows:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(color))
            painter.drawEllipse(QPointF(box.left() + 15, y + 6), 3.0, 3.0)
            painter.setPen(QColor(tokens.PALETTE["chart_grid"]))
            painter.drawText(
                QRectF(box.left() + 24, y, width - 34, 14),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                f"{name}  {self._fmt(value)}",
            )
            y += 17

    # --- 交互 ---
    def mouseMoveEvent(self, event):  # noqa: N802
        rect = self._plot_rect()
        count = len(self._labels)
        if count <= 1 or rect.width() <= 0:
            return
        ratio = (event.position().x() - rect.left()) / rect.width()
        index = int(round(ratio * (count - 1)))
        index = max(0, min(count - 1, index))
        if index != self._hover_index:
            self._hover_index = index
            self.update()

    def leaveEvent(self, event):  # noqa: N802
        if self._hover_index is not None:
            self._hover_index = None
            self.update()
        super().leaveEvent(event)


# ---------------------------------------------------------------------
# 环形图
# ---------------------------------------------------------------------
class DonutChart(QWidget):
    """环形占比图，中心展示总量。"""

    def __init__(
        self,
        segments: list[dict[str, Any]],
        *,
        center_value: str = "",
        center_label: str = "",
        thickness: int = 26,
        size: int = 150,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._segments = segments
        self._center_value = center_value
        self._center_label = center_label
        self._thickness = thickness
        self.setFixedSize(size, size)
        self.setMouseTracking(True)
        self._hover = -1

    def _total(self) -> float:
        return float(sum(max(0, s["value"]) for s in self._segments)) or 1.0

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        margin = 6
        rect = QRectF(
            margin,
            margin,
            self.width() - margin * 2,
            self.height() - margin * 2,
        )
        total = self._total()
        start = 90.0  # 12 点钟方向开始
        gap = 1.6 if len(self._segments) > 1 else 0.0

        for index, seg in enumerate(self._segments):
            span = 360.0 * (max(0, seg["value"]) / total)
            if span <= 0:
                continue
            painter.setPen(Qt.PenStyle.NoPen)
            color = QColor(seg["color"])
            if self._hover != -1 and self._hover != index:
                color.setAlpha(110)
            painter.setBrush(color)
            painter.drawPie(rect, int((start - span) * 16), int((span - gap) * 16))
            start -= span

        # 挖空中心
        inner = rect.adjusted(self._thickness, self._thickness, -self._thickness, -self._thickness)
        painter.setBrush(QColor(tokens.PALETTE["bg_surface"]))
        painter.drawEllipse(inner)

        # 中心文本
        painter.setPen(QColor(tokens.PALETTE["text_primary"]))
        painter.setFont(_font(24, tokens.FONT_WEIGHT["semibold"]))
        painter.drawText(
            QRectF(inner.left(), inner.center().y() - 20, inner.width(), 26),
            int(Qt.AlignmentFlag.AlignCenter),
            self._center_value,
        )
        painter.setPen(QColor(tokens.PALETTE["text_tertiary"]))
        painter.setFont(_font(tokens.FONT_SIZE["caption"]))
        painter.drawText(
            QRectF(inner.left(), inner.center().y() + 5, inner.width(), 18),
            int(Qt.AlignmentFlag.AlignCenter),
            self._center_label,
        )
        painter.end()

    def _hit(self, pos) -> int:
        cx, cy = self.width() / 2, self.height() / 2
        dx, dy = pos.x() - cx, pos.y() - cy
        dist = math.hypot(dx, dy)
        outer = min(self.width(), self.height()) / 2 - 6
        inner = outer - self._thickness
        if not inner <= dist <= outer:
            return -1
        angle = (math.degrees(math.atan2(-dy, dx)) + 360) % 360
        # 起点为 90°，顺时针
        walked = (90 - angle) % 360
        total = self._total()
        acc = 0.0
        for index, seg in enumerate(self._segments):
            span = 360.0 * (max(0, seg["value"]) / total)
            if acc <= walked < acc + span:
                return index
            acc += span
        return -1

    def mouseMoveEvent(self, event):  # noqa: N802
        index = self._hit(event.position())
        if index != self._hover:
            self._hover = index
            self.setToolTip(
                "" if index < 0 else f"{self._segments[index]['name']}: {self._segments[index]['value']}"
            )
            self.update()

    def leaveEvent(self, event):  # noqa: N802
        if self._hover != -1:
            self._hover = -1
            self.update()
        super().leaveEvent(event)

    def set_segments(
        self,
        segments: list[dict[str, Any]],
        *,
        center_value: str | None = None,
    ) -> None:
        """就地换分段（可选换中心数字）—— **不重建控件**。

        ⚠️ 为什么需要它：首页这张卡上的数字与上方「安全数据概览」里的
        「漏洞总数」来自同一份数据，必须**一起**刷新 —— 否则会出现
        "上面总数涨了、下面的环形图不动"的自相矛盾。数字卡那边走
        `StatGrid.set_values()` 就地改标签，这里同理；5 秒心跳下重建控件会闪。
        """
        self._segments = segments
        if center_value is not None:
            self._center_value = center_value
        # 悬停态是按旧分段算出来的，换了分段就清掉 ——
        # 不清会高亮到"已经不是那一段"的位置上。
        self._hover = -1
        self.setToolTip("")
        self.update()


# ---------------------------------------------------------------------
# 图例
# ---------------------------------------------------------------------
class LineLegend(QWidget):
    """折线图图例：● 资产数  ● 漏洞数  ● 任务数"""

    def __init__(self, series: list[dict[str, Any]], parent: QWidget | None = None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        for s in series:
            item = QWidget()
            row = QHBoxLayout(item)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)
            dot = QLabel()
            dot.setFixedSize(8, 8)
            dot.setStyleSheet(f"background: {s['color']}; border-radius: 4px;")
            row.addWidget(dot)
            label = QLabel(s["name"])
            label.setObjectName("ChartLegendLabel")
            row.addWidget(label)
            lay.addWidget(item)


class DonutLegend(QWidget):
    """环形图图例：色点 + 名称 + 数量 + 百分比。"""

    def __init__(
        self,
        segments: list[dict[str, Any]],
        *,
        show_percent: bool = True,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._segments = segments
        self._show_percent = show_percent
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(10)
        self._grid.setVerticalSpacing(9)
        #: 行号 → 数量标签 / 百分比标签。`set_segments()` 就地改这两个文本，
        #: **不重建控件** —— 5 秒心跳下重建会让整块闪。
        self._value_labels: list[QLabel] = []
        self._percent_labels: list[QLabel] = []
        self._build()

    def _build(self) -> None:
        total = float(sum(max(0, s["value"]) for s in self._segments)) or 1.0

        for row, seg in enumerate(self._segments):
            dot = QLabel()
            dot.setFixedSize(8, 8)
            dot.setStyleSheet(f"background: {seg['color']}; border-radius: 4px;")
            self._grid.addWidget(dot, row, 0, Qt.AlignmentFlag.AlignVCenter)

            name = QLabel(seg["name"])
            name.setObjectName("ChartLegendLabel")
            self._grid.addWidget(name, row, 1, Qt.AlignmentFlag.AlignVCenter)

            value = QLabel(str(seg["value"]))
            value.setObjectName("ChartLegendValue")
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._grid.addWidget(value, row, 2, Qt.AlignmentFlag.AlignVCenter)
            self._value_labels.append(value)

            if self._show_percent:
                percent = QLabel(f"{seg['value'] / total * 100:.2f}%")
                percent.setObjectName("ChartLegendPercent")
                percent.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self._grid.addWidget(percent, row, 3, Qt.AlignmentFlag.AlignVCenter)
                self._percent_labels.append(percent)

        self._grid.setColumnStretch(1, 1)

    def set_segments(self, segments: list[dict[str, Any]]) -> None:
        """就地改数量与百分比（理由同 `DonutChart.set_segments`）。

        ⚠️ 颜色**不在这里改**：严重程度与颜色的对应是固定的
        （唯一出处 `tokens.SEVERITY`），随刷新变的只有数量。

        ⚠️ 档位数变了就重建 —— 行数与标签数对不上，就地改不了。本项目档位
        固定五档，正常走不到这一条；留着是因为档位真改的那天，静默少显示
        一行比闪一下糟得多。
        """
        if len(segments) != len(self._value_labels):
            while self._grid.count():
                item = self._grid.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()
            self._segments = segments
            self._value_labels = []
            self._percent_labels = []
            self._build()
            return

        self._segments = segments
        total = float(sum(max(0, s["value"]) for s in segments)) or 1.0
        for index, seg in enumerate(segments):
            self._value_labels[index].setText(str(seg["value"]))
            if self._percent_labels:
                self._percent_labels[index].setText(
                    f"{seg['value'] / total * 100:.2f}%")


# ---------------------------------------------------------------------
# 关系一圈图
# ---------------------------------------------------------------------
class RelationGraph(QWidget):
    """「以一条资产为中心的一圈」径向关系图（2026-10-26 所有者拍板 A 方案）。

    设计口径（登记簿 §102②）：V1 列表 + **按需出图**；全局力导向图归 Phase 7。
    本组件只画**一圈**：中心资产 + 与它直接相连的邻居（节点通常 < 30，
    不需要力导向，也不需要聚类）。

    ## 边的两层含义都要画对

    · **方向**：邻居在中心的哪一侧无所谓，方向由边上的关系名说
      （`mapping.ASSET_RELATION_TYPE` 的中文本来就带箭头，如「域名 → IP」）；
    · **确认新旧**：关系没有"消失"语义 —— 一条边画不画只取决于它在库里，
      "最近还确认过吗"用**线型**区分：实线 = 最近 7 天内确认过，
      虚线 = 超过 7 天没确认（含从未记到时间）。图例由调用方摆，
      措辞与这里保持同一口径。

    ## 颜色与字体全部来自 tokens

    邻居节点的描边色由调用方按关系色调传（与关系列表的徽标同一套 `_RELATION_TONE`），
    本组件不自造颜色 —— 硬编码色值是深色模式的头号漏点（README §9.0）。
    """

    #: 一圈最多画多少个邻居。超过就画前 24 个并如实说明（调用方读
    #: `truncated` 摆提示），不静默截断。
    MAX_NEIGHBORS = 24

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._center: dict[str, Any] = {"name": "", "type": ""}
        self._edges: list[dict[str, Any]] = []
        self._truncated = False
        self.setMinimumSize(560, 380)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    # -----------------------------------------------------------------
    def set_data(self, center: dict[str, Any], edges: list[dict[str, Any]]) -> None:
        """装入一圈数据。

        center: {"name", "type"}；edges: 每条 {"neighbor": {"name","type"},
        "relation": 中文关系名, "tone": 呈现色调名, "recent": bool}。
        """
        self._center = dict(center)
        self._edges = list(edges[: self.MAX_NEIGHBORS])
        self._truncated = len(edges) > self.MAX_NEIGHBORS
        self.update()

    @property
    def truncated(self) -> bool:
        return self._truncated

    @property
    def neighbor_count(self) -> int:
        return len(self._edges)

    # -----------------------------------------------------------------
    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        cx, cy = self.width() / 2, self.height() / 2
        palette = tokens.PALETTE

        if not self._center["name"]:
            painter.setPen(QColor(palette["text_secondary"]))
            painter.setFont(_font(13))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "（还没有可画的资产）")
            return

        # ---- 半径自适应：邻居多就往外扩，但不出画布 ----
        n = max(1, len(self._edges))
        radius = max(120.0, min(min(self.width(), self.height()) / 2 - 78, 80.0 + n * 14))

        # ---- 边（先画线，节点盖在上面）----
        for index, edge in enumerate(self._edges):
            angle = -math.pi / 2 + 2 * math.pi * index / n
            nx = cx + radius * math.cos(angle)
            ny = cy + radius * math.sin(angle)
            color = QColor(tokens.tone(edge.get("tone", "neutral"))[0])
            pen = QPen(color, 1.6)
            if not edge.get("recent", False):
                pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawLine(QPointF(cx, cy), QPointF(nx, ny))

            # 关系名画在边的中点（带底色的小字，避免压在线上）。
            label = str(edge.get("relation", ""))
            if label:
                mx, my = (cx + nx) / 2, (cy + ny) / 2
                painter.setFont(_font(11))
                text_width = painter.fontMetrics().horizontalAdvance(label)
                pad = 4
                bg = QRectF(mx - text_width / 2 - pad, my - 9, text_width + pad * 2, 18)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(palette["bg_surface"]))
                painter.drawRoundedRect(bg, 4, 4)
                painter.setPen(QColor(palette["text_secondary"]))
                painter.drawText(bg, Qt.AlignmentFlag.AlignCenter, label)

        # ---- 中心节点 ----
        self._draw_node(painter, cx, cy, self._center["name"],
                        self._center.get("type", ""), primary=True)

        # ---- 邻居节点 ----
        for index, edge in enumerate(self._edges):
            angle = -math.pi / 2 + 2 * math.pi * index / n
            nx = cx + radius * math.cos(angle)
            ny = cy + radius * math.sin(angle)
            self._draw_node(painter, nx, ny, edge["neighbor"]["name"],
                            edge["neighbor"].get("type", ""),
                            tone=edge.get("tone", "neutral"))

    def _draw_node(self, painter: QPainter, x: float, y: float,
                   name: str, type_name: str, *,
                   primary: bool = False, tone: str = "neutral") -> None:
        """画一个节点：圆角块 + 资产名（上行）与类型（下行小字）。"""
        palette = tokens.PALETTE
        painter.setFont(_font(13, 600 if primary else 400))
        name_width = painter.fontMetrics().horizontalAdvance(name)
        painter.setFont(_font(10))
        type_width = painter.fontMetrics().horizontalAdvance(type_name)
        box_w = max(88, min(name_width, type_width) + 34)
        box_h = 40
        rect = QRectF(x - box_w / 2, y - box_h / 2, box_w, box_h)

        if primary:
            painter.setPen(QPen(QColor(palette["primary"]), 1.6))
            painter.setBrush(QColor(palette["primary_soft"]))
        else:
            painter.setPen(QPen(QColor(tokens.tone(tone)[0]), 1.2))
            painter.setBrush(QColor(palette["bg_surface"]))
        painter.drawRoundedRect(rect, 8, 8)

        painter.setPen(QColor(palette["text_primary"]))
        painter.setFont(_font(13, 600 if primary else 400))
        name_rect = QRectF(rect.x(), rect.y() + 5, rect.width(), 16)
        painter.drawText(name_rect, Qt.AlignmentFlag.AlignCenter, name)
        if type_name:
            painter.setPen(QColor(palette["text_secondary"]))
            painter.setFont(_font(10))
            type_rect = QRectF(rect.x(), rect.y() + 21, rect.width(), 13)
            painter.drawText(type_rect, Qt.AlignmentFlag.AlignCenter, type_name)
