"""漏洞中心 · POC 库视图。

## 这一页是什么

平台里登记了哪些**检测规则**（POC）—— 回答"拿什么去扫、各查什么、风险多高"。
设计 §6.2.5 明确：POC 库**在漏洞中心内，不独立成导航**。

## 这一页现在能做什么、不能做什么（如实写明）

- ✅ **看**（本页）· **登记**（页头按钮）· **导入预置规则库**（空态主按钮 / 页头次按钮，
  2026-09-21 起）· **删**（行内「删除」，二次确认后真删；预置与自建**一视同仁**，
  需求 REQ-VULN-01 的 F4）· **拿去扫目标**（页头「发起扫描」→ `vuln_scan` 任务，T-07-B/C）。
- ⚠️ **还不能改已有规则**（核心侧没有"编辑 POC"的能力）——
  所以这一页**没有**「编辑」按钮：留一个点了没反应的入口，比没有更糟。
- ⚠️ 预置规则与自建规则**一视同仁**（不存在"预置的锁住不许动"这回事）——
  见需求 REQ-VULN-01 的 F4。

## 列为什么是这几列

⚠️ 与内置工具页同一条纪律（先例 T-05）：**核心给得出什么就显示什么**。
`pocs` 表只有设计 §11 定下的字段，界面**不按"想象中应该有"造列** ——
所以这里没有"命中次数 / 最近使用 / 启用状态"这类**核心根本没有**的字段
（那三样是执行落地之后才可能有的，现在列出来只会永远是「—」）。

## 取数时机

**构造期不取业务数据**，`on_enter()` 懒加载（理由见 `tools/builtin_view.py` 文件头）。
筛选下拉的选项是**产品定义**（`specs/pocs.py`），构造期给 —— 与内置工具页同一做法。
"""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QWidget

from ...widgets.badge import make_badge_spec
from ...widgets.button import PrimaryButton, SecondaryButton
from ...components.dialog import InfoDialog
from ...components.table import Column
from ...components.table_page import TablePage
from ....services import services
from ....infrastructure.providers import backend as backend_state
from ....infrastructure.providers.specs.pocs import POC_SOURCE_NAME, POC_TYPE_TONE
from ....infrastructure.providers.specs.vulns import SEVERITIES, SEVERITY_KEY
from ...theme import tokens

#: 严重程度 → 徽标色。**这是界面表现，不是数据** —— 与漏洞列表共用一套语义。
_SEVERITY_TONE = {
    "严重": "danger", "高危": "danger", "中危": "warning",
    "低危": "info", "信息": "neutral",
}


class PocListView(TablePage):
    """POC 库列表。"""

    #: 请求登记一条 POC —— 弹窗与命令调用由**页面层**编排（视图只发信号）。
    #: 与漏洞列表的 `openRequested` 同一做法：视图不自己弹窗、不自己调命令。
    addRequested = pyqtSignal()

    #: 请求导入**随程序发布**的预置规则（空态主按钮 / 页头次按钮共用）。
    #: 同样只发信号：调命令、弹提示、刷新列表都由页面层编排。
    importPresetsRequested = pyqtSignal()

    #: 请求删除一条 POC —— 带上**编号 / 名字 / 是不是预置**三项。
    #: ⚠️ 确认弹窗的文案需要"是不是预置"（预置删了下次导入会补回来、自建删了就没了），
    #: 那个判断只有视图这行数据知道；页面层不该再去反查一遍。
    deleteRequested = pyqtSignal(str, str, bool)

    #: 导出列（见 `TablePage.export_spec`），与表格列一一对应。
    EXPORT_COLUMNS = [
        ("name", "POC 名称"),
        ("cve", "CVE 编号"),
        ("type", "类型"),
        ("severity", "严重程度"),
        ("source", "来源"),
        ("scope_ports_text", "声明端口"),
        ("sha256_short", "模板哈希"),
        ("created", "登记时间"),
    ]
    EXPORT_TITLE = "POC 库"

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window

        add_btn = PrimaryButton("登记 POC", icon="plus")
        add_btn.clicked.connect(self._on_add)
        # 预置库的导入入口。**只在库里有东西时才挂在页头** ——
        # 空的时候由**空态的主按钮**出面（需求 REQ-VULN-01 F3 要的正是这个：
        # 空态给主按钮，非空态给页头次按钮）。同一屏不为同一件事留两个入口。
        self._import_btn = SecondaryButton("导入预置规则库", icon="download")
        self._import_btn.clicked.connect(self._on_import_presets)
        super().__init__(
            self._columns(),
            # 统计卡构造期不给：数字要等 on_enter 取到真数据才填（传 None 而不是一排 0）。
            stat_specs=None,
            placeholder="搜索 POC 名称、CVE、标签...",
            search_width=250,
            # 两个筛选都是**核心真支持**的下推条件（类型 / 严重程度）。
            # ⚠️ 没有「启用 / 禁用」这类筛选：POC 没有开关（核心没这个字段）。
            filters=[
                ("type", ["全部类型", *services.poc.types()]),
                ("severity", ["全部严重程度", *SEVERITIES]),
            ],
            buttons=[add_btn, self._import_btn],
            row_height=50,
            parent=parent,
        )
        self.filterChanged.connect(self.refresh)
        self.actionTriggered.connect(self._on_action)
        # ⚠️ 空态文案在**构造期也要设一次**：它只是本地字符串（不涉及取数），
        #    而 `refresh()` 要等 `on_enter()` 才跑 —— 不设的话，**没进过这个页签**
        #    时它的空态仍是默认的「功能未完成开发」，看起来像"这页没做"
        #    （验收里那条"已接真数据的列表空态不误报"就是这么抓到它的）。
        self._apply_empty_text()

    def _apply_empty_text(self) -> None:
        """空态文案分两支：**后端已接**时空 = 真的还没登记过规则；
        **掉线时保持默认占位**「功能未完成开发」—— 那时后端确实没接上，那句是实话。
        ⚠️ 必须读 `backend_state.BACKEND_READY` 的**实时值**（不是导入时的副本）——
        `audit_ui.py` 有一条断言盯着"未完成提示文案全仓统一"。
        """
        if backend_state.BACKEND_READY:
            self.set_empty_text(
                "还没有登记 POC",
                "库是空的 —— 点下面的「导入预置规则库」先把一批常用检测规则装进来"
                "（装完就能拿去扫目标），也可以自己写一条。",
            )
        # 空态的主按钮（需求 REQ-VULN-01 F3）。**后端掉线时不挂** ——
        # 那时候给这个按钮就是个"点了必然失败"的假入口。
        self.set_empty_action(
            "导入预置规则库" if backend_state.BACKEND_READY else None,
            self._on_import_presets,
        )

    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("name", "POC 名称", kind="icon_text", stretch=True),
            Column("cve", "CVE 编号", kind="muted", width=150),
            Column("type", "类型", kind="muted", width=132),
            Column("severity", "严重程度", kind="badge", width=104),
            # 来源：预置（随程序发布、由「导入预置规则库」带进来）还是自建。
            # ⚠️ 判据是核心给的 `preset` 标记（tags 里有 `preset`），
            #    界面不自己按名字猜（名字不带任何来源前缀，见 specs/pocs.py 的理由）。
            Column("source", "来源", kind="muted", width=68),
            Column("scope_ports_text", "声明端口", kind="muted", width=140),
            Column("sha256_short", "模板哈希", kind="muted", width=124),
            Column("created", "登记时间", kind="muted", width=152),
            # 行内动作。⚠️「删除」是**不可逆**的（页面层负责二次确认），
            # 预置与自建**同等可删**（需求 F4：不做保护性锁定）。
            Column("actions", "操作", kind="actions", width=124, actions=["详情", "删除"]),
        ]

    # -----------------------------------------------------------------
    def on_enter(self) -> None:
        """进页面才取数（构造期一律不取，见文件头）。"""
        self.refresh()

    def refresh(self) -> None:
        self._apply_empty_text()

        rows = services.poc.pocs(
            keyword=self.search_text(),
            type=self.filter_value("type"),
            severity=self.filter_value("severity"),
        )
        self.set_stats(self._stat_specs(rows))
        # 页头的「导入预置规则库」**只在库里有东西时露出来** ——
        # 空的时候由空态的主按钮出面（同一屏不为同一件事留两个入口）。
        # ⚠️ 掉线时一律不露：那时点它就是"点了必然失败"。
        self._import_btn.setVisible(bool(rows) and backend_state.BACKEND_READY)
        self.set_rows([{
            "name": {
                "text": row["name"],
                "icon": "file-code",
                "color": tokens.PALETTE["primary"],
            },
            "cve": row["cve"],
            "type": row["type"],
            "severity": make_badge_spec(
                row["severity"], _SEVERITY_TONE.get(row["severity"], "neutral")
            ),
            "source": POC_SOURCE_NAME["preset" if row["preset"] else "manual"],
            # 「声明端口」空 = **没写**，不是"不限端口" —— 照实说「未声明」。
            "scope_ports_text": (
                "、".join(str(p) for p in row["scope_ports"])
                if row["scope_ports"] else "未声明"
            ),
            "sha256_short": row["sha256_short"],
            "created": row["created"],
            "actions": ["详情", "删除"],
            "_row": row,
        } for row in rows])

    @staticmethod
    def _stat_specs(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """统计卡。取数失败或还没取到时返回空列表 → 卡片撤掉，**不显示一排 0**。"""
        if not rows:
            return []
        types = {row["type_key"] for row in rows}
        serious = sum(1 for row in rows
                      if row["severity_key"] in ("critical", "high"))
        with_ports = sum(1 for row in rows if row["scope_ports"])
        return [
            {"label": "规则总数", "value": str(len(rows)),
             "icon": "file-code", "tone": "primary"},
            {"label": "覆盖类型", "value": str(len(types)),
             "icon": "layers", "tone": "info"},
            {"label": "严重 / 高危", "value": str(serious),
             "icon": "alert-triangle", "tone": "warning"},
            {"label": "声明了端口", "value": str(with_ports),
             "icon": "target", "tone": "info"},
        ]

    # -----------------------------------------------------------------
    def _on_add(self) -> None:
        """登记 POC：只发信号，弹窗与命令调用由页面层编排。"""
        self.addRequested.emit()

    def _on_import_presets(self) -> None:
        """导入预置规则：只发信号（空态主按钮与页头次按钮共用这一个出口）。"""
        self.importPresetsRequested.emit()

    def _on_action(self, index: int, action: str) -> None:
        row = self.row(index).get("_row", {})
        if action == "详情":
            self._show_detail(row)
            return
        if action == "删除":
            # 只发信号：确认弹窗与命令调用由**页面层**编排（视图不自己弹窗、不自己调命令）。
            # ⚠️ 「是不是预置」一起送出去 —— 确认文案要用（见 `deleteRequested` 的说明）。
            self.deleteRequested.emit(row["id"], row["name"], bool(row["preset"]))

    def _show_detail(self, row: dict) -> None:
        ports = "、".join(str(p) for p in row["scope_ports"]) or "未声明"
        definition = (row.get("definition") or "").strip()
        fields: list[tuple[str, Any]] = [
            ("POC 编号", row["id"]),
            ("类型", row["type"]),
            ("CVE 编号", row["cve"]),
            ("严重程度", row["severity"]),
            ("声明端口", ports),
            ("标签", "、".join(row["tags"]) or "无"),
            ("模板哈希", row["sha256"]),
            ("模板路径", row["template_path"]),
            ("登记时间", row["created"]),
        ]
        if definition:
            # 定义（YAML）是这条 POC 的**本体** —— 详情里给全文，
            # 不截断（它是给人看"这条规则到底怎么写的"）。
            fields.append(("声明式定义", definition))
        dialog = InfoDialog(
            row["name"],
            fields,
            subtitle="POC 信息",
            # ⚠️ 如实写明这一页的能力边界：能看能登记，**还不能跑**。
            description="POC 库由 Go Core 统一存放与校验；"
                        "拿它去扫目标的能力（漏洞扫描任务）尚未落地。",
            parent=self.window_ref,
        )
        dialog.exec()
