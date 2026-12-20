"""技能中心 · 技能列表视图（列表 ↔ 详情）。

## 这一页现在能做什么、不能做什么（如实写明）

- ✅ **看**：技能名 / 分类 / 绑定工具 / **风险级别** / 输入参数个数 / 版本 / 状态。
- ✅ **新建 · 编辑**（由**页面层**编排表单）· **启用 / 停用**（行内）·
  **删除**（行内，二次确认后真删）。
- ✅ **导出**：当前筛选出的技能清单（通用导出件 `export_filtered`）。
- ⚠️ **不能"测试运行"**：那要真建任务真执行，核心契约里**刻意没有声明**
  （声明了就是一个"调了必然失败"的假入口）→ 所以这一页**没有**这个按钮。

## 列为什么是这几列

⚠️ 与内置工具页同一条纪律（先例 T-05）：**核心给得出什么就显示什么**。
`skills` 表只有设计 §7.3.8 定下的字段 —— 所以这里**没有**"调用次数 / 最近使用 /
平均耗时"这类核心根本没有的列（列出来只会永远是「—」）。

⚠️ **风险级别是从绑定工具派生**的（核心每次读取时现算，设计 §7.3.8 派生表）。
界面只做"代号 → 中文"的翻译（`mapping.skill_risk`），
**不自己按风险级别过滤** —— 那是同一条语义的第二份实现。

⚠️ 这一页**没有"命令"**：技能的执行只能是"用哪个已登记工具 + 传什么参数"
（红线：命令参数化、禁 shell 拼接）。界面里出现命令模板就是设计走样了。

## 取数时机

**构造期不取业务数据**，`on_enter()` 懒加载（理由见 `tools/builtin_view.py` 文件头：
设置类页面构造时把子页全建出来，在那里取数等于每次打开都白查一次库）。
筛选下拉的选项是**产品定义**（`specs/skills.py`），构造期给。
"""

from __future__ import annotations

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QStackedWidget, QVBoxLayout, QWidget

from ...widgets.badge import Tag, make_badge_spec
from ...widgets.button import SecondaryButton
from ...components.table import Column
from ...components.table_page import TablePage
from ....services import services
from ....infrastructure.providers import backend as backend_state
from ....infrastructure.providers.specs.skills import CATEGORY_TONE, SKILL_STATUS_TONE
from ....infrastructure.providers.specs.tools import RISK_TONE
from ...theme import tokens
from .detail_view import SkillDetailView


class SkillTable(TablePage):
    """技能台账。"""

    #: 打开详情（视图只发信号，切换由页面层编排 —— 与漏洞列表同一做法）。
    openRequested = pyqtSignal(str)

    #: 请求编辑一条技能（页面层切到「技能管理」并载入）。
    editRequested = pyqtSignal(str)

    #: 请求删除一条技能 —— 带**编号与名字**（确认弹窗的文案要用名字；
    #: 页面层不该为了这句话再去反查一遍）。
    deleteRequested = pyqtSignal(str, str)

    #: 请求启用 / 停用 —— 带**编号 / 名字 / 目标状态**。
    #: ⚠️ 目标状态由**视图这行数据**决定（它知道当前是启用还是停用），
    #: 页面层不该自己再判一次。
    toggleRequested = pyqtSignal(str, str, bool)

    #: 请求导入预置技能（页头次按钮与空态主按钮**共用这一个出口**）。
    importPresetsRequested = pyqtSignal()

    #: 导出列（见 `TablePage.export_spec`），与表格列一一对应。
    EXPORT_COLUMNS = [
        ("name", "技能名称"),
        ("category", "分类"),
        ("tool_display", "绑定工具"),
        ("risk_level", "风险级别"),
        ("params_text", "输入参数"),
        ("version", "版本"),
        ("status", "状态"),
        ("updated", "最后修改"),
    ]
    EXPORT_TITLE = "技能清单"

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window

        # 预置技能的导入入口。**只在库里有东西时才挂在页头** ——
        # 空的时候由**空态的主按钮**出面（与 POC 库同一做法：
        # 同一屏不为同一件事留两个入口）。
        self._import_btn = SecondaryButton("导入预置技能", icon="download")
        self._import_btn.clicked.connect(self._on_import_presets)

        super().__init__(
            self._columns(),
            # 统计卡构造期不给：数字要等 on_enter 取到真数据才填（传 None 而不是一排 0）。
            stat_specs=None,
            placeholder="搜索技能名称、绑定工具...",
            search_width=240,
            # 两个筛选都是**核心真支持**的下推条件（分类 / 状态）。
            # ⚠️ 状态只有两档 —— 设计 §8.1 的"启停"就是 `SetSkillEnabled` 一个开关，
            #    **没有第三档**。这里原先还有一档「草稿」，而没有任何东西能产生那个状态，
            #    于是那是一个**永远筛不出结果的选项**（2026-09-28 删）。
            filters=[
                ("category", ["全部分类", *services.skill.categories()]),
                ("status", ["全部状态", *SKILL_STATUS_TONE.keys()]),
            ],
            buttons=[self._import_btn],
            row_height=48,
            parent=parent,
        )
        self.filterChanged.connect(self.refresh)
        self.rowActivated.connect(self._on_row_activated)
        self.actionTriggered.connect(self._on_action)
        # ⚠️ 空态文案在**构造期也要设一次**：它只是本地字符串（不涉及取数），
        #    而 `refresh()` 要等 `on_enter()` 才跑 —— 不设的话，**没进过这个页签**
        #    时它的空态仍是默认的「功能未完成开发」，看起来像"这页没做"。
        self._apply_empty_text()

    def _apply_empty_text(self) -> None:
        """空态文案分两支：**后端已接**时空 = 真的还没有技能；
        **掉线时保持默认占位**「功能未完成开发」—— 那时后端确实没接上，那句是实话。
        ⚠️ 必须读 `backend_state.BACKEND_READY` 的**实时值**（不是导入时的副本）。
        """
        if backend_state.BACKEND_READY:
            self.set_empty_text(
                "还没有技能",
                "技能就是「AI 能用哪些能力」的那份清单 —— 点下面的「导入预置技能」"
                "先把一批常用能力装进来（装完 AI 就能动手），也可以自己新建一条"
                "（绑定一个已登记的工具 + 写明参数）。",
            )
        # 空态的主按钮。**后端掉线时不挂** —— 那时候给这个按钮就是个
        # "点了必然失败"的假入口。
        self.set_empty_action(
            "导入预置技能" if backend_state.BACKEND_READY else None,
            self._on_import_presets,
        )

    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("name", "技能名称", kind="icon_text", stretch=True),
            Column("category", "分类", kind="muted", width=104),
            Column("tool", "绑定工具", kind="muted", width=176),
            # 风险级别：**核心算好的派生值**（= 绑定工具的风险级别），界面只翻译。
            Column("risk", "风险级别", kind="badge", width=96),
            Column("params", "输入参数", kind="text", width=88, align="center"),
            Column("version", "版本", kind="muted", width=84),
            Column("status", "状态", kind="badge", width=92),
            # 行内动作。⚠️「删除」不可逆（页面层负责二次确认）；
            #    「启用 / 停用」的标签随当前状态变（让使用者一眼看出点下去会发生什么）。
            Column("actions", "操作", kind="actions", width=228,
                   actions=["详情", "编辑", "停用", "删除"]),
        ]

    # -----------------------------------------------------------------
    def on_enter(self) -> None:
        """进页面才取数（构造期一律不取，见文件头）。"""
        self.refresh()

    def refresh(self) -> None:
        self._apply_empty_text()

        rows = services.skill.list(
            keyword=self.search_text(),
            category=self.filter_value("category"),
            status=self.filter_value("status"),
        )
        self.set_stats(self._stat_specs(rows))
        # 页头的「导入预置技能」**只在库里有东西时露出来** ——
        # 空的时候由空态的主按钮出面（同一屏不为同一件事留两个入口）。
        # ⚠️ 掉线时一律不露：那时点它就是"点了必然失败"。
        self._import_btn.setVisible(bool(rows) and backend_state.BACKEND_READY)
        self.set_rows([{
            "name": {
                "text": row["name"],
                "icon": "zap",
                "color": tokens.tone(CATEGORY_TONE.get(row["category"], "primary"))[0],
            },
            "category": row["category"],
            # 绑定工具：显示名由核心算；工具不可用时**如实标出来** ——
            # 否则使用者会以为这条技能能跑（它其实一跑就被拒）。
            "tool": row["tool_display"] if row["tool_resolved"] else f"{row['tool_display']}（不可用）",
            "risk": make_badge_spec(
                row["risk_level"], RISK_TONE.get(row["risk_level_key"], "neutral")
            ),
            "params": str(len(row["input_schema"])),
            "version": row["version"],
            "status": make_badge_spec(
                row["status"], SKILL_STATUS_TONE.get(row["status"], "neutral")
            ),
            "actions": [
                "详情", "编辑",
                "停用" if row["status_key"] == "enabled" else "启用",
                "删除",
            ],
            "_row": row,
        } for row in rows])

    @staticmethod
    def _stat_specs(rows: list[dict]) -> list[dict]:
        """统计卡。取数失败或还没取到时返回空列表 → 卡片撤掉，**不显示一排 0**。

        ⚠️ 数字是**本地按当前筛选**数出来的，与列表一致（"看到什么就统计什么"）。
        """
        if not rows:
            return []
        enabled = sum(1 for row in rows if row["status_key"] == "enabled")
        risky = sum(1 for row in rows if row["risk_level_key"] in ("high", "destructive"))
        unresolved = sum(1 for row in rows if not row["tool_resolved"])
        return [
            {"label": "技能总数", "value": str(len(rows)), "icon": "zap", "tone": "primary"},
            {"label": "已启用", "value": str(enabled), "icon": "check", "tone": "success"},
            {"label": "高风险 / 破坏性", "value": str(risky),
             "icon": "alert-triangle", "tone": "warning"},
            {"label": "工具不可用", "value": str(unresolved), "icon": "ban",
             "tone": "danger" if unresolved else "neutral"},
        ]

    # -----------------------------------------------------------------
    def _on_import_presets(self) -> None:
        """导入预置技能：只发信号（空态主按钮与页头次按钮**共用这一个出口**）。"""
        self.importPresetsRequested.emit()

    def _on_row_activated(self, index: int) -> None:
        skill_id = self.row(index).get("_row", {}).get("id")
        if skill_id:
            self.openRequested.emit(skill_id)

    def _on_action(self, index: int, action: str) -> None:
        row = self.row(index).get("_row", {})
        if not row:
            return
        if action == "详情":
            self.openRequested.emit(row["id"])
            return
        if action == "编辑":
            self.editRequested.emit(row["id"])
            return
        if action == "删除":
            # 只发信号：确认弹窗与命令调用由**页面层**编排（视图不自己弹窗、不自己调命令）。
            self.deleteRequested.emit(row["id"], row["name"])
            return
        if action in ("启用", "停用"):
            self.toggleRequested.emit(row["id"], row["name"], action == "启用")


class SkillListView(QWidget):
    """技能列表：列表视图 ↔ 技能详情。"""

    editRequested = pyqtSignal(str)

    #: 请求导入预置技能（**透传**表格页的信号 —— 页面层只连这一个出口）。
    importPresetsRequested = pyqtSignal()

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.window_ref = window

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.stack = QStackedWidget()
        lay.addWidget(self.stack)

        self.table_page = SkillTable(window)
        self.table_page.openRequested.connect(self.open_skill)
        # ⚠️ 行内「编辑」也要接上（2026-09-28 修）：漏了这一句，表里点「编辑」
        #    信号发出去**没人听**，表现是"点了没反应" —— 而详情页里那个
        #    「编辑技能」按钮是另一条路（下面 detail_view 那行），所以只测详情页
        #    时看不出来。**两个入口都要接**，别只接一个。
        self.table_page.editRequested.connect(self.editRequested.emit)
        self.table_page.importPresetsRequested.connect(self.importPresetsRequested.emit)
        self.detail_view = SkillDetailView(window)
        self.detail_view.backRequested.connect(self.show_list)
        self.detail_view.editRequested.connect(self.editRequested.emit)

        self.stack.addWidget(self.table_page)
        self.stack.addWidget(self.detail_view)

    # -----------------------------------------------------------------
    def open_skill(self, skill_id: str) -> None:
        # 载入失败（没有这条技能）就**不切页** —— 切过去会是一张空白详情，
        # 看起来像"点了没反应"。
        if self.detail_view.load(skill_id):
            self.stack.setCurrentWidget(self.detail_view)

    def show_list(self) -> None:
        self.stack.setCurrentWidget(self.table_page)
        self.table_page.refresh()

    def refresh(self) -> None:
        if self.stack.currentWidget() is self.table_page:
            self.table_page.refresh()

    def on_enter(self) -> None:
        self.refresh()
