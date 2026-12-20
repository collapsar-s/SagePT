"""资产中心 · 关系「看一圈」弹窗（2026-10-26 所有者拍板 A 方案）。

以一条资产为中心画**一圈**（与它直接相连的邻居，节点通常 < 30）；
全局力导向图归设计 Phase 7，这里刻意不做 —— 登记簿 §102② 的口径。

边上的线型是**确认新旧**：实线 = 最近 7 天内确认过，虚线 = 超过 7 天
没确认（含从未记到时间）。关系没有"消失"语义，图上不画"断了"的边 ——
库里有什么画什么，新旧用线型说。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from PyQt6.QtWidgets import QLabel, QVBoxLayout, QWidget

from ...components.charts import RelationGraph
from ...components.dialog import ModalDialog
from ...theme import tokens
from ....infrastructure.rpc import mapping

#: 实线 / 虚线的分界（最近确认多久内算"新"）。拍板口径只说"用线型区分"，
#: 具体天数这里是唯一出处 —— 改这里，图例跟着同一句文案变。
RECENT_WINDOW = timedelta(days=7)

_LEGEND_TEXT = "实线 = 最近 7 天内确认过；虚线 = 超过 7 天没确认（含从未记到时间）"


def _is_recent(raw_last_seen: str, now: datetime | None = None) -> bool:
    """原始 RFC 3339 → 最近确认过吗（超过窗口 / 解析不了 = 不算新）。"""
    parsed = mapping.parse_time(raw_last_seen)
    if parsed is None:
        return False
    moment = now or datetime.now(timezone.utc)
    return abs(moment - parsed) <= RECENT_WINDOW


def one_hop_edges(center_id: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """从关系行里挑出与中心资产直接相连的边（两个方向都要）。

    中心自己不画自环；同一条边不会出现两次（列表本身就是去重的）。
    """
    edges: list[dict[str, Any]] = []
    for row in rows:
        if row.get("from_id") == center_id and row.get("to_id") != center_id:
            edges.append({
                "neighbor": {"name": row["to"], "type": row["to_type"]},
                "relation": row["relation"],
                "recent": _is_recent(row.get("last_seen_at", "")),
            })
        elif row.get("to_id") == center_id and row.get("from_id") != center_id:
            edges.append({
                "neighbor": {"name": row["from"], "type": row["from_type"]},
                "relation": row["relation"],
                "recent": _is_recent(row.get("last_seen_at", "")),
            })
    return edges


class RelationGraphDialog(ModalDialog):
    """「看一圈」：以一条资产为中心的径向关系图。"""

    def __init__(self, parent: QWidget | None = None,
                 center: dict[str, Any] | None = None,
                 rows: list[dict[str, Any]] | None = None):
        center = center or {}
        self._center_id = str(center.get("from_id", ""))
        edges = one_hop_edges(self._center_id, rows or [])
        # 关系名做中心节点上方的标识；没有 id（理论不会）就按名字兜。
        self._center_name = str(center.get("from", "")) or "（未知资产）"
        super().__init__(
            f"资产关系 · {self._center_name} 的一圈",
            subtitle="只画与它直接相连的一圈（设计 §6.2.4「V1 列表 + 按需出图」；"
                     "全局力导向图归 Phase 7）",
            width=780,
            max_height=640,
            parent=parent,
            submit_text="关闭",
            show_footer=False,
        )
        graph = RelationGraph()
        graph.set_data(
            {"name": self._center_name, "type": str(center.get("from_type", ""))},
            edges,
        )
        self.add(graph, 1)

        legend = QLabel(_LEGEND_TEXT)
        legend.setObjectName("TableNotice")
        legend.setWordWrap(True)
        legend.setStyleSheet(
            f"color: {tokens.PALETTE['text_secondary']};")
        self.add(legend)

        if graph.truncated:
            note = QLabel(
                f"与它相连的邻居超过 {RelationGraph.MAX_NEIGHBORS} 个，"
                f"图里只画了前 {graph.neighbor_count} 个 —— 全量在下面的关系列表里。")
            note.setObjectName("TableNotice")
            note.setWordWrap(True)
            self.add(note)
        elif not edges:
            note = QLabel("还没有与它直接相连的关系 —— "
                          "关系在资产沉淀那一刻连上，扫一次就会有。")
            note.setObjectName("TableNotice")
            note.setWordWrap(True)
            self.add(note)
