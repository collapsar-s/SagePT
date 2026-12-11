"""工具与集成 · API Key 视图（2026-10-12 接真）。

## 这一页管什么

"SagePT 调用外部服务时要用的钥匙"的**台账**：登记 / 编辑 / 停用 / 删除。

## 三条硬约定（改这一页之前先读）

1. **完整密钥永远拿不到。** 核心只回脱敏值（proto 里也没有承载完整值的字段）；
   编辑弹窗的密钥框留空 = 密钥值不动。别在这里加"读回完整密钥"的入口。
2. **本批没有「测试连接」与「轮换」**（它们要真出网 / 要改所有引用方的配置，
   没有可验证的前提）。所以行内动作里**没有**这两项 —— 留一个点了没反应的入口，
   比没有这个入口更糟。要加回来，先做核心那两个接口。
3. **状态是核心算好的**（有效 / 即将过期 / 已过期 / 已停用），界面只翻译 + 上色。
   界面上**不许**自己按过期时间算一遍 —— 同一条规则两处实现是本项目复发过的缺陷。

## 「最近使用」为什么没有这一列

上一版的列里有「最近使用」，而核心**没有**"这把密钥什么时候被用过"这个事实
（本批没有任何调用方，也就没有使用记录）。按"核心给得出什么就显示什么"，
这一列被删掉了 —— 编一个恒为「—」的列，只会让人以为"数据还没取到"。
"""

from __future__ import annotations

from typing import Any

from PyQt6.QtWidgets import QMenu, QVBoxLayout, QWidget

from ...widgets.badge import make_badge_spec
from ...widgets.banner import Banner
from ...widgets.button import PrimaryButton
from ...components.dialog import ConfirmDialog, InfoDialog
from ...components.table import Column
from ...components.table_page import TablePage
from ....services import services
from ....infrastructure.providers import backend as backend_state
from ....infrastructure.providers.specs.tools import KEY_STATUS_TONE
from ...theme import tokens
from .dialogs import ApiKeyDialog


class ApiKeyTable(TablePage):
    """API Key 台账。"""

    #: 导出列（见 `TablePage.export_spec`）。
    #: ⚠️ **刻意没有任何密钥字段** —— 导出文件会离开本机；这里给的 `masked`
    #: 是核心的脱敏值（与屏幕上看到的一致）。完整密钥连本页都拿不到。
    EXPORT_COLUMNS = [
        ("name", "名称"),
        ("purpose", "用途"),
        ("masked", "密钥（脱敏）"),
        ("status", "状态"),
        ("expires", "过期时间"),
    ]
    EXPORT_TITLE = "API Key 台账"

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window

        add_btn = PrimaryButton("新建 API Key", icon="plus")
        super().__init__(
            self._columns(),
            # 统计卡构造期不给：数字要等取到真数据才填。传 None 而不是一排 0 ——
            # 「0 把密钥」是个**结论**（"查过了，一把都没有"），而构造期还没查过。
            stat_specs=None,
            placeholder="搜索密钥名称、用途...",
            search_width=240,
            filters=[
                ("purpose", ["全部用途", *services.tool.key_scopes()]),
                ("status", ["全部状态", *KEY_STATUS_TONE]),
            ],
            buttons=[add_btn],
            row_height=50,
            parent=parent,
        )
        self.filterChanged.connect(self.refresh)
        self.actionTriggered.connect(self._on_action)
        add_btn.clicked.connect(self._create)
        self.refresh()

    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("name", "名称", kind="icon_text", stretch=True),
            Column("purpose", "用途", kind="muted", width=200),
            Column("masked", "密钥（脱敏）", kind="muted", width=150),
            Column("status", "状态", kind="badge", width=104),
            Column("expires", "过期时间", kind="muted", width=140),
            Column("actions", "操作", kind="actions", width=152,
                   actions=["详情", "编辑", "更多"]),
        ]

    # -----------------------------------------------------------------
    @staticmethod
    def _stat_specs(rows: list[dict]) -> list[dict]:
        counts: dict[str, int] = {}
        for row in rows:
            counts[row["status"]] = counts.get(row["status"], 0) + 1
        return [
            {"label": "密钥总数", "value": str(len(rows)), "icon": "key",
             "tone": "primary"},
            {"label": "有效", "value": str(counts.get("有效", 0)), "icon": "check-circle",
             "tone": "success"},
            {"label": "即将过期", "value": str(counts.get("即将过期", 0)), "icon": "clock",
             "tone": "warning"},
            {"label": "已过期 / 停用", "value": str(
                counts.get("已过期", 0) + counts.get("已停用", 0)), "icon": "x-circle",
             "tone": "danger"},
        ]

    def _fetch(self) -> list[dict]:
        """取全量（不过滤）—— 统计卡要基于全量算，不被筛选条件带偏。"""
        return services.tool.api_keys()

    # -----------------------------------------------------------------
    def refresh(self) -> None:
        # 空态语义：后端已接时，空列表是**真实状态**（还没登记过密钥），
        # 不再是「功能未完成开发」；掉线时保持默认占位（那时后端确实没接上）。
        if backend_state.BACKEND_READY:
            self.set_empty_text(
                "还没有登记密钥",
                "点右上角「新建 API Key」，把第三方服务给你的密钥填进来。"
                "密钥只写在本机数据目录里，界面与日志只显示脱敏值。",
            )

        # 一次取数供两处用（统计卡 / 列表）——多取一次会让"零变化"基线的
        # 调用轨迹对不上（本项目既有坑）。
        all_rows = self._fetch()
        self.set_stats(self._stat_specs(all_rows))

        rows = services.tool.api_keys(
            keyword=self.search_text(),
            scope=self.filter_value("purpose"),
            status=self.filter_value("status"),
        )
        self.set_rows([{
            "name": {
                "text": row["name"],
                "icon": "key",
                "color": tokens.PALETTE["primary"],
            },
            "purpose": row["purpose"],
            "masked": row["masked"],
            "status": make_badge_spec(
                row["status"], KEY_STATUS_TONE.get(row["status"], "neutral")
            ),
            "expires": row["expires"],
            "actions": ["详情", "编辑", "更多"],
            # 平铺键：验收脚本与后续逻辑直读用（与台账页同一惯例）
            "_id": row["id"],
            "_name": row["name"],
            "_status": row["status"],
            "_enabled": row["enabled"],
            "_purpose": row["purpose"],
            "_masked": row["masked"],
            "_row": row,
        } for row in rows])

    # -----------------------------------------------------------------
    def _on_action(self, index: int, action: str) -> None:
        row = self.row(index).get("_row", {})
        if not row:
            return
        if action == "详情":
            self._show_detail(row)
            return
        if action == "编辑":
            self._edit(row)
            return
        self._show_row_menu(row, index, action)

    def _create(self) -> None:
        dialog = ApiKeyDialog(self.window_ref)
        if not dialog.exec():
            return
        values = dialog.values()
        result = services.tool.save_api_key(
            name=values["name"], purpose=values["purpose"],
            secret=values["secret"], expires_at=values["expires_at"],
        )
        self._toast_result(result)
        if result.ok:
            self.refresh()

    def _edit(self, row: dict) -> None:
        dialog = ApiKeyDialog(self.window_ref, key=row)
        if not dialog.exec():
            return
        values = dialog.values()
        result = services.tool.save_api_key(
            key_id=values["key_id"], name=values["name"], purpose=values["purpose"],
            secret=values["secret"], expires_at=values["expires_at"],
        )
        self._toast_result(result)
        if result.ok:
            self.refresh()

    def _show_row_menu(self, row: dict, index: int, action: str) -> None:
        menu = QMenu(self)
        toggle_act = menu.addAction("停用" if row.get("enabled") else "启用")
        menu.addSeparator()
        remove_act = menu.addAction("删除")
        picked = menu.exec(self.table.action_menu_pos(index, action))
        if picked is toggle_act:
            result = services.tool.set_api_key_state(
                key_id=row["id"], enabled=not row.get("enabled"), name=row["name"])
            self._toast_result(result)
            if result.ok:
                self.refresh()
        elif picked is remove_act:
            self._remove(row)

    def _remove(self, row: dict) -> None:
        dialog = ConfirmDialog(
            f"删除密钥「{row['name']}」？",
            "删除后台账里不再有这条记录，本机保存的密钥本体也会一起清掉，"
            "引用它的数据源会失去关联。这次操作会记入审计链。",
            confirm_text="删除",
            danger=True,
            parent=self.window_ref,
        )
        if not dialog.exec():
            return
        result = services.tool.delete_api_key(key_id=row["id"], name=row["name"])
        self._toast_result(result)
        if result.ok:
            self.refresh()

    def _show_detail(self, row: dict) -> None:
        dialog = InfoDialog(
            row["name"],
            [
                ("密钥编号", row["id"]),
                ("用途", row["purpose"]),
                ("密钥（脱敏）", row["masked"]),
                ("状态", row["status"]),
                ("过期时间", row["expires"]),
                ("创建时间", row["created"]),
                ("最近更新", row["updated"]),
            ],
            subtitle="API Key 信息",
            description="完整密钥只在本机数据目录的密钥文件里（权限 0600），"
                        "界面永不回显。编辑时把密钥框留空即表示不修改。",
            parent=self.window_ref,
        )
        dialog.exec()

    # -----------------------------------------------------------------
    def _toast_result(self, result: Any, icon: str | None = None) -> None:
        if icon is None:
            icon = "check-circle" if result.ok else "alert-triangle"
        self._notify(result.message, icon=icon)

    def _notify(self, text: str, icon: str = "") -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            if icon:
                show(text, icon=icon)
            else:
                show(text)


class ApiKeysView(QWidget):
    """API Key：安全说明 + 密钥台账。"""

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)

        lay.addWidget(Banner(
            "所有密钥写在本机数据目录的密钥文件里（权限 0600，只有本人可读），"
            "**界面与日志只显示脱敏值**。"
            "「模型配置」的密钥由「模型配置」页单独维护，不在这里登记。",
            tone_name="info",
            icon="key",
        ))

        self.table_page = ApiKeyTable(window)
        lay.addWidget(self.table_page, 1)

    def refresh(self) -> None:
        self.table_page.refresh()

    def on_enter(self) -> None:
        self.refresh()
