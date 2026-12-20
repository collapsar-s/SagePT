"""漏洞中心页面 —— 漏洞列表 / POC 库 + 漏洞详情。"""

from __future__ import annotations

from PyQt6.QtWidgets import QStackedWidget, QVBoxLayout, QWidget

from ...widgets.button import PrimaryButton, SecondaryButton
from ...components import exporter
from ...components.dialog import ConfirmDialog
from ...components.page import PageHeader
from ...widgets.tabs import Tabs
from ..base import BasePage
from . import export as vuln_export
from .dialogs import PocFormDialog, VulnFormDialog, VulnScanDialog
from .detail_view import VulnDetailView
from .list_view import VulnListView
from .poc_view import PocListView
from ....services import services

#: 页面级页签。原为三个（含「复测管理」）—— 2026-09-20 随「修复 / 复测」环节
#: 一并去掉（裁定 C-35）；「漏洞验证」同日一并撤掉（它的取数 `vuln_verify_rows`
#: 在 `ApiProvider` 里**从来没实现过**，整页靠兜底返回空，还带一个假的
#: 「批量验证」按钮）。
#: 2026-09-20 T-07-A 加回**「POC 库」** —— 设计 §6.2.5 明确它**在漏洞中心内、
#: 不独立成导航**（它是漏洞的"自动发现"素材，与漏洞列表是同一件事的两面）。
#: **跳转一律用 `TAB_TITLES.index("页签名")`，别写数字**：
#: `Tabs.set_current` 对越界索引是静默 return，写死的索引在页签增删后会悄悄失效。
TAB_TITLES = ["漏洞列表", "POC 库"]


class VulnCenterPage(BasePage):
    """漏洞中心。

    页头 + 页面级 Tab（现只剩「漏洞列表」）。漏洞详情通过子视图切换承载，
    内部 3 个 Tab（基本信息 / 影响资产 / 检测证据）。
    """

    page_key = "vuln_center"

    def __init__(self, window: QWidget | None = None):
        super().__init__(window, scroll=False)

        self.stack = QStackedWidget()
        self.add(self.stack, 1)

        # ---------------- 列表视图 ----------------
        self.tabs_view = QWidget()
        tabs_lay = QVBoxLayout(self.tabs_view)
        tabs_lay.setContentsMargins(0, 0, 0, 0)
        tabs_lay.setSpacing(16)

        export_btn = SecondaryButton("导出漏洞报告", icon="download")
        export_btn.clicked.connect(self.export_report)
        report_btn = SecondaryButton("报告漏洞", icon="bug")
        report_btn.clicked.connect(self.create_vuln)
        # 发起扫描（T-07-B，2026-09-20）：入口放在**结果页**（扫出来的东西就落在这里），
        # 而不是「信息探测」—— 那页的定位是资产发现，设计的能力表里也没有"漏洞扫描"。
        scan_btn = PrimaryButton("发起扫描", icon="target")
        scan_btn.clicked.connect(self.scan_vulns)
        self.header = PageHeader(
            "漏洞中心",
            description="管理漏洞从发现到确认的完整生命周期：证据留存与状态流转。",
            actions=[scan_btn, report_btn, export_btn],
        )
        tabs_lay.addWidget(self.header)

        self.tabs = Tabs(TAB_TITLES, current=0)
        self.tabs.changed.connect(self._on_tab_changed)
        tabs_lay.addWidget(self.tabs)

        self.tab_stack = QStackedWidget()
        self.tab_stack.setObjectName("TabStack")
        tabs_lay.addWidget(self.tab_stack, 1)

        self.list_view = VulnListView(window)
        self.list_view.openRequested.connect(self.open_vuln)
        # ⚠️ `self.verify_view`（「漏洞验证」页签的视图）已撤（2026-09-20 所有者
        # 裁定）：它的取数 `vuln_verify_rows` 在 ApiProvider 里从来没实现过，
        # 整页靠兜底返回空。视图文件 `verify_view.py` 一并删除。
        self.tab_stack.addWidget(self.list_view)

        # POC 库（设计 §6.2.5：在漏洞中心内，不独立成导航）。
        # ⚠️ 取数走 `on_enter()` 懒加载（`_on_tab_changed` 会调 `refresh`）——
        #    构造期不取数，否则「界面零变化」基线会报轨迹不一致。
        self.poc_view = PocListView(window)
        self.poc_view.addRequested.connect(self.create_poc)
        self.poc_view.importPresetsRequested.connect(self.import_preset_pocs)
        self.poc_view.deleteRequested.connect(self.delete_poc)
        self.tab_stack.addWidget(self.poc_view)

        # ---------------- 详情视图 ----------------
        self.detail_view = VulnDetailView(window)
        self.detail_view.backRequested.connect(self.show_list)

        self.stack.addWidget(self.tabs_view)
        self.stack.addWidget(self.detail_view)

    # -----------------------------------------------------------------
    def create_vuln(self) -> None:
        """人工登记漏洞 —— 真的建，不是提示"未接入"。

        与新建项目同一流程：弹窗收值 → 服务层 → 命令层 → 核心。
        两种结果都如实反馈：成功则刷新列表（新漏洞立刻可见）；
        失败则原样显示后台给的原因（项目归档、不存在…），不吞成"操作失败"。
        """
        dialog = VulnFormDialog(self.window_ref)
        if not dialog.exec():
            return

        values = dialog.values()
        result = services.vuln.create(
            project_name=values["project_name"],
            title=values["title"],
            severity=values["severity"],
            vuln_type=values["vuln_type"],
            cve_id=values["cve_id"],
            affected_asset=values["affected_asset"],
            description=values["description"],
        )

        if result.ok:
            self.toast(result.message, icon="check-circle")
            # ⚠️ 用 `TAB_TITLES.index(...)` 而不是写死 0 —— 本页页签刚加过
            # （「POC 库」），写死的索引正是这条规矩要防的事。
            self.set_tab(TAB_TITLES.index("漏洞列表"))
            return

        self.toast(result.message, icon="alert-triangle")

    def scan_vulns(self) -> None:
        """发起一次漏洞扫描 —— 建一条 `vuln_scan` 任务。

        ⚠️ **弹窗里不跑**：建出来的任务是「等待中」，到任务中心点「开始执行」才真跑
        （"所有异步执行统一进入 Task"是设计红线）。这一点在弹窗里也写明了。

        ⚠️ 走的是 `services.recon.create_task` —— 那是**目前唯一的建任务入口**。
        抽屉名字叫 recon 有点窄，但建任务这件事只有这一处实现；
        在这里另写一份就会有两套建任务路径（本项目最忌讳的那种）。
        """
        dialog = VulnScanDialog(self.window_ref)
        if not dialog.exec():
            return

        values = dialog.values()
        result = services.recon.create_task(
            project_name=values["project_name"],
            type_code="vuln_scan",
            tool="内置 vulnscan",
            target=values["target"],
            ports_text=values["ports_text"],
        )
        if result.ok:
            self.toast(
                f"{result.message} —— 到任务中心点「开始执行」才会真跑",
                icon="check-circle",
            )
            return
        self.toast(result.message, icon="alert-triangle")

    def create_poc(self) -> None:
        """登记一条 POC —— 真的建，不是提示"未接入"。

        与报告漏洞同一流程：弹窗收值 → 服务层 → 命令层 → 核心。
        ⚠️ **同一份内容登记第二次会被拒**（核心按内容哈希判重，2026-09-21 起）——
        报错会**点名是哪一条**，不静默多出一条同名不同 id 的规则。
        """
        dialog = PocFormDialog(self.window_ref)
        if not dialog.exec():
            return

        values = dialog.values()
        result = services.poc.install(
            name=values["name"],
            poc_type=values["poc_type"],
            definition=values["definition"],
            template_path=values["template_path"],
            cve_id=values["cve_id"],
            severity=values["severity"],
            scope_ports=values["scope_ports"],
            tags=values["tags"],
        )

        if result.ok:
            self.toast(result.message, icon="check-circle")
            # 留在 POC 库页签并刷新 —— 新登记的那条立刻可见。
            self.poc_view.refresh()
            return

        # 失败原样显示后台给的原因（类型不合法 / 没有内容 / 模板读不到…），
        # 不吞成"操作失败"。
        self.toast(result.message, icon="alert-triangle")

    def delete_poc(self, poc_id: str, name: str, is_preset: bool) -> None:
        """删除一条 POC —— **必须先问一句**（不可逆）。

        ⚠️ 与「导入预置规则库」正好相反：那个是**纯增量**、不弹确认；
        这个**会让东西消失**。判据不是"操作重不重要"，而是"**能不能撤销**"。

        确认文案里写清三件使用者会关心、但光看按钮猜不到的事：
        ① 删了不能撤销；② **预置规则也能删**（删了下次点导入会被补回来，
        自建删了就没了）；③ **此前用它扫出的漏洞不受影响** ——
        漏洞标题里本来就写着规则名（`vuln_scan` 把规则名当标题），
        只有漏洞详情里的「检测规则」编号会查不到规则了。
        **不把这些写清楚，就等于让使用者猜后果**。
        """
        if is_preset:
            extra = ("· 它是**预置**规则：下次点「导入预置规则库」会把它补回来"
                     "（想彻底不用它，就别再导入）。")
        else:
            extra = "· 它是**自建**规则：删了就没了，库里不会再出现。"
        confirmed = ConfirmDialog(
            "删除 POC 规则",
            f"确定删除规则「{name}」吗？\n\n"
            "· 删掉之后这条规则就不在库里了，**不能撤销**。\n"
            f"{extra}\n"
            "· 此前用这条规则扫出的**漏洞不受影响**（漏洞标题里写着规则名），\n"
            "  只有漏洞详情里的「检测规则」编号会查不到对应规则。",
            confirm_text="删除",
            danger=True,
            parent=self.window_ref,
        ).exec()
        if not confirmed:
            return

        result = services.poc.delete_poc(poc_id=poc_id)
        if result.ok:
            self.toast(f"已删除规则「{name}」", icon="check-circle")
            self.poc_view.refresh()
            return
        self.toast(result.message, icon="alert-triangle")

    def import_preset_pocs(self) -> None:
        """导入**随程序发布**的预置规则（POC 库空态主按钮 / 页头次按钮的落点）。

        ⚠️ **不弹二次确认**：这个动作是**纯增量**的 —— 已存在的一条都不会被改，
        重复点也只是"跳过 N 条"。给一次可逆、无破坏的操作加确认弹窗，
        只会让人养成"闭着眼点确定"的习惯（真正会让东西消失的操作才需要确认）。

        ⚠️ 结果**逐条如实**：成功几条 / 跳过几条 / 失败哪几条，原样显示 ——
        不合并成一句"导入完成"。失败明细由核心给（只有它知道哪条坏、为什么），
        合并掉的话，一条坏规则就永远没人发现（它是随程序发出去的，不是使用者写的）。
        """
        result = services.poc.import_presets()
        if result.ok:
            self.toast(result.message, icon="check-circle")
            # 留在 POC 库页签并刷新 —— 新导入的那批立刻可见。
            self.poc_view.refresh()
            return
        self.toast(result.message, icon="alert-triangle")

    # -----------------------------------------------------------------
    def export_report(self) -> None:
        """导出漏洞报告 —— 范围**跟着当前列表筛选走**（所有者 2026-09-20 裁定）。

        格式由「另存为」对话框里的过滤器选：Markdown（给人看的报告）或
        CSV（给 Excel 看的表格）。**不带**检测证据的原始请求 / 响应 ——
        那里面往往有真实攻击 payload 与内网地址（同一次裁定）。

        三种结果如实分开：**取消**（不提示，不是失败）、**写不进去**（报原因）、
        **成功**（报条数与路径）。

        ⚠️ **列表为空不写文件**（2026-09-21 补）：这条与 `export_rows` 是同一条口径
        ——"导出空文件"是假装有功能。原先这里漏了守卫，空列表会写出一份只有表头、
        正文一句"（当前筛选条件下没有漏洞）"的文件。提示语取自 `exporter`，
        **不要在本页另写一句**。
        """
        rows = self.list_view.rows()
        if not rows:
            self.toast(exporter.EMPTY_ROWS_TEXT)
            return
        chosen = exporter.ask_save_path(
            self.window_ref, vuln_export.default_base_name(len(rows))
        )
        if chosen is None:
            return  # 使用者取消 —— 不是失败，不打扰
        path, fmt = chosen

        content = vuln_export.build(
            rows,
            fmt,
            scope_desc="当前列表的筛选结果",
            filters_desc=self.list_view.filters_description(),
            evidence_of=self.list_view.evidence_note,
        )
        try:
            exporter.write_text(path, content)
        except OSError as exc:
            self.toast(f"导出失败：{exc}", icon="alert-triangle")
            return
        self.toast(f"已导出 {len(rows)} 条漏洞到 {path}", icon="check-circle")

    def _on_tab_changed(self, index: int) -> None:
        self.tab_stack.setCurrentIndex(index)
        view = self.tab_stack.currentWidget()
        refresh = getattr(view, "refresh", None)
        if callable(refresh):
            refresh()

    def open_vuln(self, vuln_id: str) -> None:
        self.detail_view.load(vuln_id)
        self.stack.setCurrentWidget(self.detail_view)

    def show_list(self) -> None:
        self.stack.setCurrentWidget(self.tabs_view)
        self.list_view.refresh()

    # -----------------------------------------------------------------
    def set_tab(self, index: int) -> None:
        self.show_list()
        if 0 <= index < self.tabs.count():
            self.tabs.set_current(index)
            self.tab_stack.setCurrentIndex(index)

    def on_enter(self) -> None:
        if self.stack.currentWidget() is self.tabs_view:
            view = self.tab_stack.currentWidget()
            refresh = getattr(view, "refresh", None)
            if callable(refresh):
                refresh()
