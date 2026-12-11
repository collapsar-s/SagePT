"""技能中心页面 —— 技能列表 / 技能管理。

对应设计方案 §6.3.3（子模块二：技能中心）：技能 = "工具 + 一套参数约定"的打包，
回答"系统具备什么标准化能力"，让同一能力被 AI 助手 / 智能体 / 工作流 / 人工任务共用。

## 这一页的能力边界（2026-09-28 接真，如实写明）

- ✅ **看 · 新建 · 编辑 · 删除 · 启用停用 · 导出 · 导入预置技能**，全部是真数据真写入
  （核心 `SkillService`，写路径走审计三段式）。
  ⚠️ **「导入预置技能」是 AI 开箱可用的入口**：AI 的能力清单按**已启用技能**派生，
  技能表空着 = AI 一个工具都拿不到。核心首次启动会自动装一次，这个按钮是
  "我又想要那批预置了"的补装口（幂等，同名跳过）。
- ⚠️ **不能"测试运行"**：那要真建任务真执行，核心契约里刻意没有声明
  （声明了就是一个"调了必然失败"的假入口）→ 界面上**没有**这个按钮。

## 写路径为什么都在页面层编排

视图只**发信号**（"我要保存 / 我要删它"），真正调服务、弹确认、报结果都在本页 ——
与漏洞中心、AI 助手同一做法：视图不自己弹窗、不自己调命令。
⚠️ 核心没连上时一律**不写**（`backend_state.BACKEND_READY` 守卫）——
那时写下去只会拿到空形状，界面会把"没保存"显示成"保存成功"。
"""

from __future__ import annotations

from PyQt6.QtWidgets import QStackedWidget, QWidget

from ...widgets.button import PrimaryButton, SecondaryButton
from ...components.page import PageHeader
from ...widgets.tabs import Tabs
from ....services import services
from ....infrastructure.providers import backend as backend_state
from ....infrastructure.rpc.client import CoreUnavailable
from ..base import BasePage
from . import dialogs
from .list_view import SkillListView
from .manage_view import SkillManageView

TAB_TITLES = ["技能列表", "技能管理"]


class SkillsPage(BasePage):
    """技能中心。"""

    page_key = "skills"

    def __init__(self, window: QWidget | None = None):
        super().__init__(window, scroll=False)

        create_btn = PrimaryButton("新建技能", icon="plus")
        create_btn.clicked.connect(self._on_create)
        # 导出走**通用导出件**（`TablePage.EXPORT_COLUMNS`）—— 新加导出只声明列定义，
        # 口径（范围跟当前筛选、列表为空不写文件）由共用件统一。
        self._export_btn = SecondaryButton("导出技能定义", icon="download")
        self._export_btn.clicked.connect(self._on_export)
        self.header = PageHeader(
            "技能中心",
            description="技能是对安全工具能力的封装：工具是 Nmap / Nuclei，"
                        "技能是「端口探测 / 漏洞检测」。它规定「用哪个工具、传什么参数」，"
                        "本身不执行任何东西。",
            actions=[create_btn, self._export_btn],
        )
        self.add(self.header)

        self.tabs = Tabs(TAB_TITLES, current=0)
        self.tabs.changed.connect(self._on_tab_changed)
        self.add(self.tabs)

        self.stack = QStackedWidget()
        self.stack.setObjectName("TabStack")
        self.add(self.stack, 1)

        self.list_view = SkillListView(window)
        self.list_view.editRequested.connect(self._on_edit_requested)
        self.list_view.importPresetsRequested.connect(self._on_import_presets)
        self.list_view.table_page.deleteRequested.connect(self._on_delete)
        self.list_view.table_page.toggleRequested.connect(self._on_toggle)
        self.list_view.detail_view.toggleRequested.connect(self._on_toggle)

        self.manage_view = SkillManageView(window)
        self.manage_view.saveRequested.connect(self._on_save)
        self.manage_view.deleteRequested.connect(self._on_delete)
        self.manage_view.toggleRequested.connect(self._on_toggle)

        self.stack.addWidget(self.list_view)
        self.stack.addWidget(self.manage_view)

    # -----------------------------------------------------------------
    # 页签与跳转
    # -----------------------------------------------------------------
    def _on_tab_changed(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        view = self.stack.currentWidget()
        enter = getattr(view, "on_enter", None)
        if callable(enter):
            enter()

    def _on_edit_requested(self, skill_id: str) -> None:
        """技能列表行内「编辑」/ 技能详情「编辑技能」→ 切到「技能管理」并载入该技能。

        ⚠️ **两个入口共用这一个出口**（2026-09-28 修：原先表格那一头没接上，
        表现是行内点「编辑」**没反应**）。谁再接入第三个入口，接这个信号即可。
        """
        self.set_tab(TAB_TITLES.index("技能管理"))
        self.manage_view.load(skill_id)
        # 文案里**不带编号**：id 是 uuid，念给使用者听没有意义；
        # 载入的是哪条，技能管理页的表单里看得见。
        self.toast("已载入该技能的信息，改完点「保存技能」才生效")

    def _on_create(self) -> None:
        """页头「新建技能」：切到管理页并清空成新建状态（**不写任何东西**）。"""
        self.set_tab(TAB_TITLES.index("技能管理"))
        self.manage_view.reload()
        self.manage_view._apply_new()
        self.toast("已切到技能管理：填好信息后点「保存技能」才会创建")

    def set_tab(self, index: int) -> None:
        if 0 <= index < self.tabs.count():
            self.tabs.set_current(index)
            self.stack.setCurrentIndex(index)

    # -----------------------------------------------------------------
    # 写路径（视图只发信号，编排都在这里）
    # -----------------------------------------------------------------
    def _on_export(self) -> None:
        """导出**当前筛选出的**技能清单（格式在「另存为」里选）。"""
        self.list_view.table_page.export_filtered(self.toast)

    def _on_import_presets(self) -> None:
        """导入预置技能（空态主按钮与页头次按钮共用这一个出口）。

        **纯增量，不弹确认** —— 判据不是"操作重不重要"，而是"**能不能撤销**"：
        这个不会让东西消失，与删除正好相反（照 POC「导入预置规则库」的先例）。

        ⚠️ 失败条目**逐条点名**（不合并成一句"有 K 条失败"）——
        一条坏预置要能被指名道姓地找出来。
        """
        if not self._require_backend("导入预置技能"):
            return
        try:
            result = services.skill.import_presets()
        except CoreUnavailable as exc:
            self.toast(f"导入预置技能失败：{exc}")
            return
        parts = [f"成功 {result['installed']} 条", f"跳过（已存在）{result['skipped']} 条"]
        failed = result["failed"]
        if failed:
            parts.append(f"失败 {len(failed)} 条")
        text = f"预置技能导入完成：{' · '.join(parts)}（共 {result['total']} 条）"
        if failed:
            text += "。失败明细：" + "；".join(
                f"「{f['name']}」{f['reason']}" for f in failed)
        self.toast(text)
        self._refresh_all()

    def _on_save(self, fields: dict) -> None:
        if not self._require_backend("保存技能"):
            return
        try:
            result = services.skill.upsert(**fields)
        except CoreUnavailable as exc:
            self.toast(f"保存技能失败：{exc}")
            return
        name = result["skill"]["name"]
        self.toast(f"技能「{name}」已{'创建' if result['created'] else '保存'}")
        self._refresh_all()
        # 保存完停在刚保存的那条上（不要跳回列表，使用者多半还要接着改）。
        self.manage_view.load(result["skill"]["id"])

    def _on_delete(self, skill_id: str, name: str) -> None:
        if not self._require_backend("删除技能"):
            return
        # ⚠️ 经**模块属性**调（不是 from ... import）：验收要能把它换掉。
        if not dialogs.confirm_delete_skill(self.window_ref, name=name):
            return
        try:
            result = services.skill.delete(skill_id)
        except CoreUnavailable as exc:
            self.toast(f"删除技能失败：{exc}")
            return
        self.toast(f"技能「{result['name']}」已删除")
        self._refresh_all()
        self.manage_view._apply_new()

    def _on_toggle(self, skill_id: str, name: str, enabled: bool) -> None:
        if not self._require_backend("启用 / 停用技能"):
            return
        try:
            skill = services.skill.set_enabled(skill_id, enabled)
        except CoreUnavailable as exc:
            self.toast(f"启用 / 停用技能失败：{exc}")
            return
        self.toast(f"技能「{name}」已{'启用' if enabled else '停用'}"
                   f"（AI 的能力清单已随之{'加入' if enabled else '移除'}）")
        self._refresh_all()
        # 让管理页的开关与徽标跟着回到真实状态（写失败时它会是反的）。
        self.manage_view.reload()
        _ = skill

    def _require_backend(self, what: str) -> bool:
        """写操作前的守卫：核心没连上就别写（写了只会拿到空形状）。"""
        if backend_state.BACKEND_READY:
            return True
        self.toast(f"{what}：未连接核心，本次操作没有写入任何数据")
        return False

    def _refresh_all(self) -> None:
        """列表与管理页都刷一遍 —— 一处改了，另一处看到的必须跟着变。"""
        self.list_view.refresh()
        self.manage_view.reload()

    # -----------------------------------------------------------------
    def on_enter(self) -> None:
        self._export_btn.setVisible(backend_state.BACKEND_READY)
        view = self.stack.currentWidget()
        enter = getattr(view, "on_enter", None)
        if callable(enter):
            enter()
