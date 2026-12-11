"""信息探测 · 新建探测任务对话框。

## 这个表单为什么被"收窄"了

原先它可以一次填**多个目标**、勾**多项探测能力**。但后台的任务模型是
**一条任务 = 一个目标**：一个表单该拆成几条、谁当父任务、失败一半怎么算，
设计方案里没有定。没有规则就只能猜，而**猜规则不是实现规则**。

因此按所有者 2026-09-18 的决定，当前版本收窄成 **一次建一条**：
一个目标 + 一项能力。等批量规则定了再放开。

## 哪些栏位能填

后台 `CreateTask` 只接受：所属项目 / 类型 / 工具 / 目标 / 端口。
表单上其余几样（任务名称、执行方式）后台**没有对应字段**，因此禁用并写明原因 ——
和"新建项目"表单同一个处理方式：不让你填一个最后被丢掉的值。
"""

from __future__ import annotations

from PyQt6.QtWidgets import QGridLayout, QWidget

from ...widgets.check_tile import CheckTile
from ...components.dialog import ModalDialog
from ...components.forms import FormField, FormRow, FormSection
from ...widgets.inputs import Select, TextInput
from ...components.page import v_divider
from ....services import services

#: 探测能力 → 后台任务类型（`tasks.type`）。
#:
#: 端口扫描与全端口扫描是**同一个类型、不同工具**（port_scan_full，
#: 决策 D-15）—— 类型区分"做什么"，工具区分"用什么做、危不危险"。
#: 类型代号取自「任务类型对照表」（`infrastructure/rpc/mapping.py`），**不另造一套**。
_CAPABILITY_TYPE: dict[str, str] = {
    "port": "port_scan",
    "port_full": "port_scan",
}
_DEFAULT_TYPE = "recon"

#: 「默认端口范围」的**出厂默认值**（★ 2026-10-25 扫描参数批起唯一出处是
#: `core_settings.DEFAULT_PORTS_DEFAULT`，Go 侧 `executor.DefaultPortsSpec` 有契约测试钉住；
#: ⚠️ 原先这条注释引用的 `core/internal/policy/scope.go` 已不存在 —— 顺手改准）。
#: ⚠️ 运行时的实际默认由「系统设置 → 扫描范围 → 默认端口范围」决定，
#: 界面提示只写出厂默认，**不现读设置**（读了就是第二份读取入口，且提示会随设置漂）。
_COMMON_PORTS = "22 / 80 / 443 / 8080 / 8443"


class ReconTaskDialog(ModalDialog):
    """新建探测任务（一次一条）。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(
            "新建探测任务",
            subtitle="选择目标与需要执行的能力，任务将进入任务中心统一调度",
            width=660,
            max_height=700,
            submit_text="创建任务",
            parent=parent,
        )
        # ---------------- 基本信息 ----------------
        self.name_input = TextInput("例如：外网资产发现")
        self.project_select = Select(self._project_options())
        self.run_select = Select(["立即执行", "加入任务队列"])

        # 后台没有这两个字段：禁用 + 说明
        self.name_input.setEnabled(False)
        self.run_select.setEnabled(False)

        basic = FormSection("基本信息")
        basic.add(FormRow([
            FormField(
                "任务名称", self.name_input,
                hint="还不能填：后台的任务没有「名称」字段，任务按「类型 · 目标」标识",
            ),
            FormField("所属项目", self.project_select, required=True),
        ]))
        basic.add(FormField(
            "执行方式", self.run_select,
            hint="还不能填：后台新建的任务一律是「等待中」，执行方式尚未接入",
        ))

        # ---------------- 探测目标（一个） ----------------
        self.target_input = TextInput("example.com / 10.0.0.0/24 / https://a.example.com")
        self.ports_input = TextInput("留空 = 常用端口")

        target = FormSection("探测目标")
        target.add(FormRow([
            FormField(
                "目标", self.target_input, required=True,
                hint="当前一次只能建一条任务（一个目标）；批量创建待规则确定后再放开",
            ),
            FormField(
                "端口", self.ports_input,
                # ⚠️ 2026-10-25 扫描参数批改准：留空的兜底**不再是写死的常用端口**，
                #    而是「默认端口范围」设置（出厂才是这五个）—— 提示必须指路，
                #    不能继续宣称"留空=常用端口"（说的和做的不一样）。
                hint=f"支持 a-b 范围（如 8000-8100）；留空 = 用「系统设置 → 扫描范围 → "
                     f"默认端口范围」（出厂 {_COMMON_PORTS}）",
            ),
        ]))

        # ---------------- 探测能力（单选） ----------------
        self.capability_tiles: list[CheckTile] = []
        self._capability_keys: list[str] = []
        self._capability_tools: list[str] = []
        #: 每个能力条目的后台类型代号（外部工具条目自带 type_code，内置的按 key 查表）
        self._capability_types: list[str] = []
        #: 端口框语义：""（内置，走下方特判）/ none / required / optional
        self._capability_ports: list[tuple[str, str]] = []
        grid_holder = QWidget()
        grid = QGridLayout(grid_holder)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)

        enabled = [c for c in services.recon.capabilities() if c["enabled"]]
        for index, capability in enumerate(enabled):
            tile = CheckTile(
                capability["name"],
                description=capability["description"],
                icon=capability["icon"],
                checked=(index == 0),
            )
            # 单选：勾一个就把别的取消掉。
            # 仍用 CheckTile 而不是下拉框，是为了保留能力说明与图标。
            tile.toggled.connect(
                lambda checked, self_tile=tile: self._on_tile_toggled(self_tile, checked)
            )
            grid.addWidget(tile, index // 2, index % 2)
            self.capability_tiles.append(tile)
            self._capability_keys.append(str(capability["key"]))
            self._capability_tools.append(str(capability.get("tool", "")))
            self._capability_types.append(
                str(capability.get("type_code") or _CAPABILITY_TYPE.get(
                    str(capability["key"]), _DEFAULT_TYPE)))
            self._capability_ports.append((
                str(capability.get("ports_mode", "")),
                str(capability.get("ports_hint", "")),
            ))
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        capabilities = FormSection("探测能力")
        capabilities.add(FormField(
            "探测能力", grid_holder,
            hint="一次只能选一项；可选能力由核心的工具注册表决定 —— 工具未登记的能力不能建任务",
        ))

        # ---------------- 组装 ----------------
        self.add(basic)
        self.add(v_divider())
        self.add(target)
        self.add(v_divider())
        self.add(capabilities)

    # -----------------------------------------------------------------
    # -----------------------------------------------------------------
    @staticmethod
    def _project_options() -> list[str]:
        """「所属项目」下拉的选项 = **未归档**的项目。

        不用 `recon_projects()`（那份名单还服务任务列表的筛选下拉，
        归档项目的旧任务仍要能被筛出来），而是从项目列表按状态过滤。
        这只是让"选不到已归档项目"发生在填表单的时候 —— 就算绕过界面，
        核心在建任务时也会拒绝（CONFLICT），单点强制在核心那份实现里。
        """
        rows = services.project.list()
        return [row["name"] for row in rows if row["status"] != "已归档"]

    def _on_tile_toggled(self, source: CheckTile, checked: bool) -> None:
        """互斥：勾上一个时把其它取消。允许全部取消（提交时会拦下来）。"""
        if not checked:
            return
        for tile in self.capability_tiles:
            if tile is not source and tile.isChecked():
                tile.setChecked(False)
        self._sync_ports_input()

    def _sync_ports_input(self) -> None:
        """端口框语义：按能力决定能不能填、要不要填。

        外部工具条目的语义由数据层给（ports_mode / ports_hint）—— 界面按它
        渲染，不在这里按工具名猜；内置能力沿用下面的逐条特判。

        none     不收端口 → 禁用并写明原因（子域名枚举不碰端口）
        required 必填     → 启用，提示必须填（外部 nmap：端口集必须显式给出）
        optional 可留空   → 启用，提示留空时的默认语义
        内置的（ports_mode 为空）走原特判。
        """
        index = self._selected_index()
        if index is not None:
            mode, hint = self._capability_ports[index]
            if mode == "none":
                self.ports_input.setText(hint)
                self.ports_input.setEnabled(False)
                return
            if mode == "required":
                self.ports_input.setEnabled(True)
                self.ports_input.setText("")
                self.ports_input.setPlaceholderText(hint)
                return
            if mode == "optional":
                self.ports_input.setEnabled(True)
                self.ports_input.setText("")
                self.ports_input.setPlaceholderText(hint)
                return

        _name, _type_code, tool = self.selected_capability()
        if tool == "port_scan_full":
            self.ports_input.setText("自动探测 1-65535（全端口）")
            self.ports_input.setEnabled(False)
        elif tool == "内置 subdomain":
            self.ports_input.setText("子域名收集不需要端口（DNS 字典枚举）")
            self.ports_input.setEnabled(False)
        elif tool == "内置 dnsx":
            self.ports_input.setText("DNS 记录解析不需要端口（域名记录查询）")
            self.ports_input.setEnabled(False)
        elif tool == "内置 ipsweep":
            self.ports_input.setText("存活探测不需要端口（ICMP ping）")
            self.ports_input.setEnabled(False)
        elif tool == "内置 dirscan":
            self.ports_input.setEnabled(True)
            self.ports_input.setText("")
            self.ports_input.setPlaceholderText("留空 = 探测 80 / 443（可填端口，多个用逗号分隔）")
        elif tool == "内置 fingerprint":
            self.ports_input.setEnabled(True)
            self.ports_input.setText("")
            self.ports_input.setPlaceholderText("留空 = 探测 80 / 443（可填端口，多个用逗号分隔）")
        elif tool == "内置 httpx":
            self.ports_input.setEnabled(True)
            self.ports_input.setText("")
            self.ports_input.setPlaceholderText("留空 = 探测 80 / 443（可填端口，多个用逗号分隔）")
        else:
            self.ports_input.setEnabled(True)
            self.ports_input.setText("")

    def selected_capability(self) -> tuple[str, str, str]:
        """返回 `(能力名, 后台类型代号, 工具)`；一项都没勾时是三个空串。

        类型代号来自数据层的 `type_code`（外部工具条目自带）；内置条目没有
        这个字段，按 key 查表兜底 —— 两处口径一致。
        """
        index = self._selected_index()
        if index is None:
            return "", "", ""
        tile = self.capability_tiles[index]
        return (
            tile._title.text(),  # noqa: SLF001
            self._capability_types[index],
            self._capability_tools[index],
        )

    def _selected_index(self) -> int | None:
        """当前勾选的能力下标；一项都没勾返回 None。"""
        for index, tile in enumerate(self.capability_tiles):
            if tile.isChecked():
                return index
        return None

    def values(self) -> dict[str, str]:
        """只返回**后台真能接受**的字段（禁用项不返回，免得调用方以为它们生效）。

        端口框在子域名 / 全端口能力下是禁用的，里面是给人看的说明文字，
        不是输入 —— 禁用时一律按"没填端口"提交。
        """
        name, type_code, tool = self.selected_capability()
        return {
            "project": self.project_select.currentText(),
            "target": self.target_input.text().strip(),
            "ports": self.ports_input.text().strip()
                     if self.ports_input.isEnabled() else "",
            "capability": name,
            "type_code": type_code,
            "tool": tool,
        }

    # -----------------------------------------------------------------
    def _on_submit(self) -> None:
        # 每次提交先清掉上一次的提示，免得旧原因留在上面误导人
        self.clear_error()
        if not self.project_select.currentText().strip():
            self.show_error("请选择所属项目（还没有项目？先去「项目管理」建一个）")
            return
        if not self.target_input.text().strip():
            self.show_error("请填写探测目标", self.target_input)
            return

        # 目标写法先本地过一遍：写错了当场提示，省得"点创建 → 后台拒绝 → 重填一遍"。
        # 注意这只是"提前少走一趟"，**不构成放行依据** —— 真正的校验只有 Go Core 一份。
        target_error = services.recon.validate_target(self.target_input.text())
        if target_error:
            self.show_error(target_error, self.target_input)
            return
        if not self.selected_capability()[0]:
            self.show_error("请选择一项探测能力")
            return

        # 端口必填的能力（外部 nmap）：当场提示。
        # 理由说的是"不填会被当成全端口扫描"—— 与授权范围无关
        # （授权范围那套已随「安全策略」模块整体移除）。
        index = self._selected_index()
        if index is not None and self._capability_ports[index][0] == "required" \
                and not self.ports_input.text().strip():
            self.show_error("该能力必须填写端口集（不填会被当成全端口扫描，范围不可控）",
                            self.ports_input)
            return

        self.submitted.emit()
        self.accept()
