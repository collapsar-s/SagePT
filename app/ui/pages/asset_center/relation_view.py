"""资产中心 · 资产关系视图（2026-10-08 关系链批起为真数据）。

## 它现在是什么

**一张关系表**：一行一条边 —— `起点资产 → 终点资产`（如 `example.com → 93.184.216.34`）。
关系在**资产沉淀那一刻**连上（与资产同一事务），所以"扫一次端口 / 做一次 DNS 探测"
之后这里就有东西了。

## 它曾经是什么（这段历史值得留着）

这个页签**如实显示过「功能未完成开发」**：当时库里只有「端口」与「子域名」两种资产，
关系链要的域名 / IP / 服务 / Web 节点**一个都没有**；而 `services.asset.relations()`
在真实数据源里**从来没有实现过**（走兜底恒返回 `[]`），页面只剩一行图例 ——
正好踩中本项目最在意的那条：**不能让人分不清"真的没有"和"功能没做"**。
2026-09-21 所有者裁定保留页签、换成诚实占位；2026-10-08 节点补齐后**连实现一起**落地。

## 呈现口径（设计 §6.2.4 的 V1：列表 + **按需出图**）

设计写的是「关系图：**V1 为列表 + 按需出图**；力导向图见 §13 Phase 7」。
列表是本页签的常驻形态；**"看一圈"已于 2026-10-26 落地**（所有者拍板 A 方案，
登记簿 §102②）：每行「看一圈」→ 以起点资产为中心画一圈直接相连的邻居
（`graph_dialog.py` + `components/charts.RelationGraph`），**全局力导向图
仍在 Phase 7，刻意不做**。

## ⚠️ 取数在 `refresh()` 里，不在 `__init__`

这一页是资产中心页**构造时一次性建出来**的子页（三个页签都建）。在 `__init__` 里取数
会让「界面零变化」基线记到一条新轨迹（它记的正是**构造期的取数轨迹**），
于是基线报"轨迹不一致"、并丢掉"这次改动没影响别处"的证据。
→ 所以构造期**不取数**（统计卡也先不建），切到本页签时才 `refresh()`。
"""

from __future__ import annotations

from PyQt6.QtWidgets import QLabel, QVBoxLayout, QWidget

from ...widgets.badge import make_badge_spec
from ...widgets.button import SecondaryButton
from ...components.table import Column
from ...components.table_page import TablePage
from ....services import services
from .graph_dialog import RelationGraphDialog
from ....infrastructure.providers import backend as backend_state
from ....infrastructure.providers.specs.assets import TYPE_ICON
from ...theme import tokens

# ---------------------------------------------------------------------------
# 关系类型的**呈现**（色调）
# ---------------------------------------------------------------------------
# ⚠️ 关系类型的图标 / 色调 / 层级这三张表**曾经存在过又被删掉**：它们当时只被一个
#    渲染"恒为空"结果的视图使用，2026-09-21 随那次撤除一起删了，并在
#    `specs/assets.py` 留了话：「将来做的时候请**重新设计**（含节点的图标与配色），
#    而不是把这三张表捡回来」。
#    → 下面是**重新设计的**（口径：按关系在链上的位置给色调），不是把旧表抄回来。
#      语义翻译（落库代号 → 中文）在 `mapping.ASSET_RELATION_TYPE`，
#      呈现色留在视图层（与 `api_provider._EVENT_STYLE` 同一分工）。
_RELATION_TONE: dict[str, str] = {
    "域名 → IP": "primary",
    "IP → 端口": "info",
    "端口 → 服务": "success",
    "域名 → 子域名": "warning",
    "子域名 → 技术指纹": "neutral",
    "域名 → 证书": "primary",
    "IP → 证书": "info",
}

#: 服务端单次上限（与核心 `maxRelationsPerQuery` 同值）—— 只用来判断
#: "要不要如实说明被截断了"，**不用来限制请求**（限制在服务端）。
_SERVER_LIMIT = 500


def _notice(text: str) -> QWidget:
    """页面级提示条（`TablePage.set_notice` 要的是**控件**，不是字符串）。"""
    box = QWidget()
    lay = QVBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 4)
    label = QLabel(text)
    label.setObjectName("TableNotice")
    label.setWordWrap(True)
    lay.addWidget(label)
    return box


class AssetRelationView(TablePage):
    """资产关系链（列表形态）。"""

    #: 导出列（见 `TablePage.export_spec`），与表格列一一对应。
    EXPORT_COLUMNS = [
        ("relation", "关系"),
        ("from", "起点资产"),
        ("from_type", "起点类型"),
        ("to", "终点资产"),
        ("to_type", "终点类型"),
        ("source", "来源任务"),
        ("first_seen", "首次发现"),
    ]
    EXPORT_TITLE = "资产关系链"

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window
        export_btn = SecondaryButton("导出关系", icon="download")
        # ⚠️ 构造期**不取数、也不建统计卡**（见模块 docstring：那会污染快照基线）。
        super().__init__(
            self._columns(),
            placeholder="搜索资产名称、关系...",
            search_width=250,
            filters=[("relation", ["全部关系", *sorted(_RELATION_TONE)])],
            buttons=[export_btn],
            row_height=52,
            parent=parent,
        )
        self.filterChanged.connect(self.refresh)
        self.actionTriggered.connect(self._on_action)
        export_btn.clicked.connect(lambda: self.export_filtered(self._notify))
        # 空态文案在构造期就设好：万一这一页在取数之前被看到，也不能显示
        # 那句默认的「功能未完成开发」（核心连不上时 `_render` 会自己换成断连文案）。
        self._set_empty()

    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("relation", "关系", kind="badge", width=132),
            Column("from", "起点资产", kind="icon_text", stretch=True),
            Column("to", "终点资产", kind="icon_text", stretch=True),
            Column("source", "来源任务", kind="muted", width=150),
            Column("first_seen", "首次发现", kind="muted", width=152),
            Column("actions", "操作", kind="actions", width=96, actions=["看一圈"]),
        ]

    def _set_empty(self) -> None:
        if backend_state.BACKEND_READY:
            self.set_empty_text(
                "还没有资产关系",
                "关系在资产沉淀那一刻连上 —— 扫一次端口、做一次 DNS 探测就会有。",
            )

    # -----------------------------------------------------------------
    def refresh(self) -> None:
        self._set_empty()

        data = services.asset.relations() or {}
        rows = data.get("relations") or []
        total = int(data.get("total") or 0)

        # 统计卡跟着数据走（`set_stats` 是 TablePage 给这种页面的标准口子）。
        # 取数失败（核心没连）时传空 —— 撤掉卡片，**不显示一排 0**。
        self.set_stats(self._stat_specs(rows, total) if rows or total else [])

        keyword = self.search_text().strip().lower()
        wanted = self.filter_value("relation")
        shown = [
            r for r in rows
            if (not wanted or wanted.startswith("全部") or r["relation"] == wanted)
            and (not keyword
                 or keyword in r["from"].lower()
                 or keyword in r["to"].lower()
                 or keyword in r["relation"].lower())
        ]

        self.set_rows([{
            "relation": make_badge_spec(
                row["relation"], _RELATION_TONE.get(row["relation"], "neutral")),
            "from": {
                "text": row["from"],
                "icon": TYPE_ICON.get(row["from_type"], "layers"),
                "color": tokens.PALETTE["text_secondary"],
            },
            "to": {
                "text": row["to"],
                "icon": TYPE_ICON.get(row["to_type"], "layers"),
                "color": tokens.PALETTE["text_secondary"],
            },
            "source": row["source"],
            "first_seen": row["first_seen"],
            "actions": ["看一圈"],
            "_edge": row,
        } for row in shown])

        # ⚠️ 服务端最多给 500 条 —— 被截断时**如实说明**，不静默截断。
        if total > len(rows):
            self.set_notice(_notice(
                f"共 {total} 条关系，本页显示前 {len(rows)} 条"
                f"（服务端单次上限 {_SERVER_LIMIT} 条）。"))
        else:
            self.set_notice(_notice(
                "关系在资产沉淀那一刻连上（与资产同一事务）；"
                "同一对资产重扫不堆重复的边。"))

    def _on_action(self, index: int, action: str) -> None:
        """「看一圈」：以这条边的**起点资产**为中心画一圈（拍板 A 方案）。

        数据就用 `refresh()` 已经取回的这份关系行（≤ 500 条，见模块头），
        不为看一张图再发一次请求。
        """
        if action != "看一圈":
            self._notify(f"「{action}」：该功能尚未实现")
            return
        edge = self.row(index).get("_edge")
        if not edge or not edge.get("from_id"):
            self._notify("这一行没有可用的资产编号，画不了")
            return
        all_rows = (services.asset.relations() or {}).get("relations") or []
        dialog = RelationGraphDialog(self.window_ref, center=edge, rows=all_rows)
        dialog.exec()

    @staticmethod
    def _stat_specs(rows: list[dict], total: int) -> list[dict]:
        """统计卡规格。

        「关系总数」取**服务端真实总数**（列表可能被截断）；其余三张按
        **当前取回的这批**算，标签也照实写（不写成"全部"）。
        """
        return [
            {"label": "关系总数", "value": str(total), "icon": "network",
             "tone": "primary"},
            {"label": "起点资产", "value": str(len({r["from"] for r in rows})),
             "icon": "arrow-right", "tone": "info"},
            {"label": "终点资产", "value": str(len({r["to"] for r in rows})),
             "icon": "target", "tone": "success"},
            {"label": "关系种类", "value": str(len({r["relation"] for r in rows})),
             "icon": "layers", "tone": "warning"},
        ]

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)
