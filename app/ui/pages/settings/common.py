"""系统设置 · 配置页通用骨架。

基础设置 / 扫描默认参数 / 日志 三个页面都是「若干分组，每组若干设置项」，
结构完全一致，因此收敛到这里的 SettingGroupsView，
各页面只需提供分组数据与额外卡片。
"""

from __future__ import annotations

from typing import Any

from PyQt6.QtWidgets import QLabel, QWidget

from ....core import config
from ....core import core_settings
from ....core import prefs
from ....infrastructure import logging as app_logging
from ....infrastructure.providers import backend as backend_state
from ....services import services
from ...widgets.banner import Banner
from ...components.card import Card
from ...components.forms import SettingRow
from ...widgets.inputs import Select, TextInput
from ...components.page import ScrollPane
from ...widgets.segmented import SegmentedControl
from ...widgets.switch import Switch
from ...theme import theme, tokens


# ---------------------------------------------------------------------------
# 客户端偏好项（★ 2026-10-13 接真）
#
# ⚠️ **唯一出处**：选项清单与读写都指向 `app/core/prefs.py`。
#    `specs/settings.py` 里这几项只声明一个 `pref` 键，**不再写 options / value**
#    （写了就是第二份定义 —— 改一处漏一处，本项目出过两次事故的那一族）。
#
# `rebuild` = 改完是否需要**重建整棵界面**才看得到效果：
#   · 界面密度 / 每页条数 / 时间显示 → 需要（页面实例是缓存的一次性构造，
#     尺寸与分页大小在构造时就定死了）；
#   · 启动时打开 → 不需要（下次启动才用得上）；
#   · 平台名称 → 需要（侧边栏标题与窗口标题都是**构造时**建的）。
#
# `kind` = 控件形态："select"（默认，选代号）| "text"（文本框，平台名称用）。
# ⚠️ `text` 型的写入时机是**编辑完成**（回车 / 失焦），不是 `textChanged` ——
#    见 `_on_text_committed` 的说明。
# ---------------------------------------------------------------------------
def _set_app_log_level(code: str) -> bool:
    """界面日志级别：存偏好 + **立刻**改当前进程的级别（★ 2026-10-23 T3）。

    返回 `prefs.save` 的结果 —— 与其它偏好项同一个契约（存不进去就别假装存进去了）。
    ⚠️ 只有真的存成功才改内存里的级别：否则表现为"这次生效了、下次启动又变回去"，
       而使用者会以为设置坏了。
    """
    saved = prefs.save(prefs.LOG_LEVEL, code)
    if saved:
        app_logging.set_level(code)
    return saved


_PREF_SPECS: dict[str, dict[str, Any]] = {
    "platform_name": {
        "title": "平台名称",
        "kind": "text",
        "max_len": prefs.PLATFORM_NAME_MAX,
        "read": prefs.platform_name,
        "write": prefs.set_platform_name,
        "rebuild": True,
    },
    "ui_density": {
        "title": "界面密度",
        "choices": prefs.DENSITY_CHOICES,
        "read": prefs.ui_density,
        "write": lambda code: prefs.save(prefs.UI_DENSITY, code),
        "rebuild": True,
    },
    "startup_page": {
        "title": "启动时打开",
        "choices": prefs.STARTUP_CHOICES,
        "read": prefs.startup_choice,
        "write": lambda code: prefs.save(prefs.STARTUP_PAGE, code),
        "rebuild": False,
    },
    "time_display": {
        "title": "时间显示",
        "choices": prefs.TIME_DISPLAY_CHOICES,
        "read": prefs.time_display_choice,
        "write": lambda code: prefs.save(prefs.TIME_DISPLAY, code),
        "rebuild": True,
    },
    "list_page_size": {
        "title": "列表每页条数",
        "choices": tuple((n, str(n)) for n in prefs.PAGE_SIZE_CHOICES),
        "read": prefs.list_page_size,
        "write": lambda code: prefs.save(prefs.LIST_PAGE_SIZE, code),
        "rebuild": True,
    },
    # ---------------- 通知开关（★ 2026-10-21 接真）----------------
    #
    # 与上面几项同一套机制（客户端偏好、立刻生效、不经过后端），
    # 但形态是**开关**、并且**不需要重建界面**：
    #   · 重建会把正在拨的开关销毁 → 看起来像"拨了又弹回去"；
    #   · 也不需要 —— 通知中心在**生成通知时**才读开关（`ui/notifications.py`），
    #     所以下一条通知就会按新值判断。
    "notify_task_done": {
        "title": "任务完成通知",
        "kind": "switch",
        "read": lambda: prefs.notify_enabled(prefs.NOTIFY_TASK_DONE),
        "write": lambda on: prefs.set_notify(prefs.NOTIFY_TASK_DONE, on),
        "rebuild": False,
    },
    "notify_task_failed": {
        "title": "任务失败通知",
        "kind": "switch",
        "read": lambda: prefs.notify_enabled(prefs.NOTIFY_TASK_FAILED),
        "write": lambda on: prefs.set_notify(prefs.NOTIFY_TASK_FAILED, on),
        "rebuild": False,
    },
    "notify_denied": {
        "title": "出站被拒绝时通知",
        "kind": "switch",
        "read": lambda: prefs.notify_enabled(prefs.NOTIFY_DENIED),
        "write": lambda on: prefs.set_notify(prefs.NOTIFY_DENIED, on),
        "rebuild": False,
    },
    "notify_system": {
        "title": "系统状态异常通知",
        "kind": "switch",
        "read": lambda: prefs.notify_enabled(prefs.NOTIFY_SYSTEM),
        "write": lambda on: prefs.set_notify(prefs.NOTIFY_SYSTEM, on),
        "rebuild": False,
    },
    # ---------------- 日志级别（★ 2026-10-23 T3）----------------
    #
    # 界面这条**不重建界面、立刻生效**：
    #   · 重建会把正在拨的下拉销毁 → 看起来像"选了又弹回去"；
    #   · 也不需要 —— 过滤发生在每次写日志时，改完下一条就按新级别走。
    # ⚠️ 与核心 / AI 那两条（存核心 `settings`、改完重启核心才生效）**时机不同**，
    #    这是结构决定的（界面进程自己读自己），界面上两处分别写清了。
    "log_app_level": {
        "title": "界面日志级别",
        "choices": prefs.LOG_LEVEL_CHOICES,
        "read": prefs.log_level,
        "write": _set_app_log_level,
        "rebuild": False,
    },
}

class SettingGroupsView(ScrollPane):
    """由「分组 + 设置项」数据驱动的配置页骨架。"""

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(margins=(0, 0, 0, 0), parent=parent)
        self.window_ref = window
        # ⚠️ **必须在 `_build()` 之前就位** —— 构造期 `_control()` 就会往里填。
        # 键 = 核心配置项的键（`core_settings.KEY_*`），
        # 值 = 那个控件（**文本型是 TextInput、选择型是 Select**）。
        self._core_controls: dict[str, QWidget] = {}
        self._build()

    # -----------------------------------------------------------------
    # 子类覆写
    # -----------------------------------------------------------------
    def groups(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def header_widgets(self) -> list[QWidget]:
        return []

    def footer_widgets(self) -> list[QWidget]:
        return []

    # -----------------------------------------------------------------
    def _build(self) -> None:
        for widget in self.header_widgets():
            self.add(widget)
        for group in self.groups():
            self.add(self._group_card(group))
        for widget in self.footer_widgets():
            self.add(widget)

    def _group_card(self, group: dict[str, Any]) -> Card:
        card = Card(
            title=group["title"],
            icon=group["icon"],
            icon_color=tokens.PALETTE["primary"],
            subtitle=group.get("subtitle"),
            spacing=18,
        )
        # ⚠️ **说明型分组**（★ 2026-10-13）：功能尚未建设 → 只摆一句如实说明，
        #    **不摆任何可点控件**（摆出来就是"这里能配"的假入口）。
        #    这类分组只有 `notice`、没有 `items`（见 `specs/settings.py::LOG_GROUPS`）。
        notice = group.get("notice")
        if notice:
            card.add(Banner(str(notice), tone_name="neutral", icon="info"))
            return card
        for item in group["items"]:
            # ⚠️ **组内说明行**（★ 2026-10-13）：同一张卡里"有的项能配、有的项没机制"，
            #    没机制的用一条如实说明占位，**不摆成可点控件**（摆出来就是假入口）。
            #    与整组说明（上面的 `notice`）是两件事：那条是"整组都没有"。
            if item.get("kind") == "notice":
                card.add(Banner(str(item.get("description", "")),
                                tone_name="neutral", icon="info"))
                continue
            card.add(SettingRow(
                item["label"],
                self._control(item),
                description=item.get("description"),
            ))
        return card

    def _control(self, item: dict[str, Any]) -> QWidget:
        # ⚠️ `pref` 项 = **客户端偏好**（真的会生效）—— 排在 kind 分派**之前**：
        #    它不靠 `options` / `value`（那两项在 specs 里刻意没写，见其注释），
        #    靠的是 `app/core/prefs.py`。
        if item.get("pref"):
            return self._pref_control(item)
        # ⚠️ `core_key` 项 = **核心配置项**（值存核心 `settings` 表，**重启核心才生效**）——
        #    与上面的客户端偏好是两条**不同的路**（那条走本地文件、立刻生效）。
        #    排在 kind 分派之前，否则会被当成普通 `text` 死占位。
        if item.get("core_key"):
            return self._core_control(item)
        kind = item.get("kind", "select")
        if kind == "switch":
            control = Switch(bool(item.get("value")))
            control.toggled.connect(
                lambda checked, label=item["label"]: self._notify(
                    f"「{label}」已{'开启' if checked else '关闭'}"
                    "（该功能尚未实现，未真正生效）"
                )
            )
            return control
        if kind == "theme":
            return self._theme_control(item)
        if kind == "readonly":
            label = QLabel(str(item.get("value", "")))
            label.setObjectName("DescValue")
            label.setMinimumWidth(220)
            return label
        if kind == "text":
            control = TextInput(str(item.get("value", "")), width=300)
            control.textChanged.connect(
                lambda text, label=item["label"]: self._notify(
                    f"「{label}」已修改（该功能尚未实现，未真正生效）"
                )
            )
            return control

        control = Select(item.get("options", []), width=220, variant="filled")
        control.setCurrentText(str(item.get("value", "")))
        control.currentTextChanged.connect(
            lambda text, label=item["label"]: self._notify(
                f"「{label}」已调整为「{text}」（该功能尚未实现，未真正生效）"
            )
        )
        return control

    # -----------------------------------------------------------------
    def _theme_control(self, item: dict[str, Any]) -> QWidget:
        """主题切换。

        与其它设置项的关键区别：**主题不是后端数据，而是客户端偏好**。
        真值在 ThemeManager 里，因此这里读实时值、直接改实时值，
        不经过 DataProvider，也不提示"后端未接入" —— 它确实立即生效。
        """
        control = SegmentedControl(
            [
                {"value": "light", "label": config.THEME_LABELS["light"], "icon": "sun"},
                {"value": "dark", "label": config.THEME_LABELS["dark"], "icon": "moon"},
            ],
            current=theme().mode,
        )
        control.changed.connect(self._on_theme_picked)
        return control

    def _on_theme_picked(self, mode: str) -> None:
        # 切换会重建整棵界面（含本页），所以这里不需要再手动同步控件状态
        theme().set_mode(mode)
        self._notify(f"已切换到{config.THEME_LABELS.get(mode, mode)}主题")

    # -----------------------------------------------------------------
    def _pref_control(self, item: dict[str, Any]) -> QWidget:
        """渲染一个**真的会生效**的客户端偏好项（★ 2026-10-13 接真）。

        与其它设置项的关键区别：这些是**客户端偏好**（与主题同一类），
        真值在 `.config/preferences.json` 里，**不经过 DataProvider**，
        所以也不说"后端未接入" —— 它们确实立即生效。

        三种形态：`select`（下拉选代号，改完立刻落盘）/
        `text`（文本框，**编辑完成才落盘** —— 见 `_on_text_committed`）/
        `switch`（开关，拨完立刻落盘 —— 见 `_on_pref_switch`）。

        选项清单与当前值都取自 `app/core/prefs.py`（**唯一出处**）。
        """
        spec = _PREF_SPECS[item["pref"]]
        # 开关型（★ 2026-10-21：四个通知开关）—— 拨完立刻落盘。
        if spec.get("kind") == "switch":
            control = Switch(bool(spec["read"]()))
            control.toggled.connect(
                lambda checked, key=item["pref"], box=control: self._on_pref_switch(
                    key, box, checked
                )
            )
            return control
        if spec.get("kind") == "text":
            control = TextInput(width=300)
            value = str(spec["read"]())
            control.setText(value)
            control.setMaxLength(int(spec["max_len"]))
            # 「编辑前已落盘的值」——判"到底改没改"用，也用于被拒时回显。
            control.setProperty("_committed", value)
            control.editingFinished.connect(
                lambda key=item["pref"], box=control: self._on_text_committed(key, box)
            )
            return control
        labels = [label for _code, label in spec["choices"]]
        control = Select(labels, width=220, variant="filled")
        control.setCurrentText(
            dict(spec["choices"]).get(spec["read"](), labels[0])
        )
        control.currentTextChanged.connect(
            lambda text, key=item["pref"]: self._on_pref_changed(key, text)
        )
        return control

    def _on_text_committed(self, key: str, box: QWidget) -> None:
        """文本型偏好在**编辑完成**（回车 / 失焦）时才写入。

        ⚠️ **不能挂在 `textChanged` 上**：那样每敲一个字就写一次文件、重建一次界面
        （平台名称打 10 个字 = 10 次落盘 + 10 次重建，界面会闪）。

        ⚠️ 被拒绝（空名 / 超长）时**不重建界面**，只把框刷回当前有效值 ——
        重建会把使用者正在编辑的控件销毁掉，看起来像"我打的字被吞了"。
        """
        spec = _PREF_SPECS[key]
        before = str(box.property("_committed") or "")
        text = box.text().strip()
        show = getattr(self.window_ref, "show_toast", None)
        if text == before:
            return  # 没动过（或改回了原样）—— 不白写文件、不白重建
        if not spec["write"](text):
            box.setText(before)
            if callable(show):
                show(f"「{spec['title']}」没有改动：不能为空，且不超过 {spec['max_len']} 个字")
            return
        box.setProperty("_committed", text)
        rebuild = getattr(self.window_ref, "rebuild_ui", None)
        tail = ""
        if spec.get("rebuild") and callable(rebuild):
            # ⚠️ 重建会销毁本控件 → 先把这个信号摘掉：销毁过程中的失焦
            #    可能再触发一次 `editingFinished`，那时控件已经被销毁了。
            try:
                box.editingFinished.disconnect()
            except TypeError:
                pass
            rebuild()
            tail = "，界面已刷新"
        if callable(show):
            show(f"「{spec['title']}」已改为「{text}」{tail}")

    def _on_pref_changed(self, key: str, text: str) -> None:
        """写入偏好；需要重建界面的（尺寸 / 分页大小）当场重建。

        ⚠️ `show_toast` 要在重建**之前**取到手 —— 重建会连本页一起销毁，
        重建后再取 `self.window_ref` 虽然还能用，但把"要调用的东西"先固定下来
        更不容易出意外（本项目对"重建期间的引用"踩过坑）。
        """
        spec = _PREF_SPECS[key]
        code = {label: c for c, label in spec["choices"]}.get(text)
        if code is None:
            return
        spec["write"](code)
        show = getattr(self.window_ref, "show_toast", None)
        if spec["rebuild"]:
            rebuild = getattr(self.window_ref, "rebuild_ui", None)
            if callable(rebuild):
                rebuild()
            tail = "，界面已刷新"
        else:
            tail = "，下次启动生效"
        if callable(show):
            show(f"「{spec['title']}」已改为「{text}」{tail}")

    def _on_pref_switch(self, key: str, box: QWidget, checked: bool) -> None:
        """开关型偏好（★ 2026-10-21）：拨完立刻写入，**不重建界面**。

        ⚠️ 失败时**把开关拨回去**并如实说失败 —— 不许出现"开关显示开着、
           实际没存上"这种状态（那是本项目最忌讳的"说的和做的不一样"）。
           拨回时 `blockSignals`：`setChecked` 会再发一次 `toggled`，
           不挡就变成"拨回 → 又当成用户拨了一次 → 再写一遍"。
        """
        spec = _PREF_SPECS[key]
        show = getattr(self.window_ref, "show_toast", None)
        if not spec["write"](checked):
            blocked = box.blockSignals(True)
            try:
                box.setChecked(not checked)
            finally:
                box.blockSignals(blocked)
            if callable(show):
                show(f"「{spec['title']}」没有改动：偏好文件写不进去")
            return
        if callable(show):
            show(f"「{spec['title']}」已{'开启' if checked else '关闭'}")

    # -----------------------------------------------------------------
    # 核心配置项（★ 2026-10-13「默认 User-Agent」第一批；第二批加下拉形态）
    #
    # 与上面两类都不同：
    #   · **不是客户端偏好** —— 值存**核心 `settings` 表**，读写都走 RPC；
    #   · **写进去 ≠ 生效** —— 扫描参数是「**重启核心**才生效」
    #     （读方只在核心启动装配时读一次，见 `executor.Deps`）。
    #
    # 两种形态，由 `core_settings.choices_of(key)` 决定（**唯一出处**）：
    #   · 有可选值 → 下拉（存的是**代号**，显示的是标签），选完就写；
    #   · 没有     → 文本框，**编辑完成**（回车 / 失焦）才写。
    #
    # 三态（进入页面时刷新，见 `_refresh_core_controls`）：
    #   ① 核心没连     → 控件**禁用** + "读不到当前值"（**不许**拿出厂默认冒充当前值）
    #   ② 连上但没设过 → 显示出厂默认，说明"当前跟随出厂默认"
    #   ③ 连上且设过   → 显示设置值
    # -----------------------------------------------------------------
    def _core_control(self, item: dict[str, Any]) -> QWidget:
        key = str(item["core_key"])
        label = str(item["label"])
        choices = core_settings.choices_of(key)
        if choices:
            control: QWidget = Select(
                [text for _code, text in choices], width=220, variant="filled"
            )
            control.currentTextChanged.connect(
                lambda text, k=key, box=control, lb=label: self._on_core_select_changed(
                    k, box, lb, text
                )
            )
        else:
            control = TextInput(width=300)
            control.setText(core_settings.default_of(key))
            control.editingFinished.connect(
                lambda k=key, box=control, lb=label: self._on_core_text_committed(
                    k, box, lb
                )
            )
        self._core_controls[key] = control
        self._apply_core_state(key, control)
        return control

    def _apply_core_state(self, key: str, control: QWidget) -> None:
        """按核心的连接状态把这一格摆对（三态，见上面的说明）。

        ⚠️ 全程 `blockSignals`：程序化改值（下拉的 `setCurrentText`）会发
        `currentTextChanged` —— 不挡的话，"把读回来的值摆上去"这一步会被当成
        "使用者改了一次"，**当场再写一次核心**。
        """
        blocked = control.blockSignals(True)
        try:
            if not backend_state.BACKEND_READY:
                control.setEnabled(False)
                control.setToolTip("核心未连接 —— 读不到当前值，也不能保存")
                return
            control.setEnabled(True)
            value = services.setting.core_setting(key)
            if value is None:
                # 连上了但**没设过** → 摆出厂默认，并让使用者知道这只是个默认
                shown = core_settings.default_of(key)
                control.setToolTip("当前跟随出厂默认（尚未自定义）")
            else:
                shown = value
                control.setToolTip("当前：已自定义")
            if core_settings.choices_of(key):
                control.setCurrentText(core_settings.label_of(key, shown))
            else:
                control.setText(shown)
            control.setProperty("_committed", shown)
        finally:
            control.blockSignals(blocked)

    def _on_core_text_committed(self, key: str, box: QWidget, label: str) -> None:
        """文本框型核心配置项：**编辑完成**（回车 / 失焦）时才写入。

        ⚠️ **写进去 ≠ 生效** —— 提示必须带上"重启核心生效"，不许含糊成"改完生效"。
        ⚠️ 核心没连 / 被拒时**把值刷回去并如实说失败**，绝不假装存上了。
        """
        before = str(box.property("_committed") or "")
        text = box.text().strip()
        show = getattr(self.window_ref, "show_toast", None)
        if text == before:
            return  # 没动过（或改回原样）—— 不白写一次核心
        if not text:
            box.setText(before)
            if callable(show):
                show(f"「{label}」没有改动：这一项不能为空")
            return
        # ⚠️ **写之前先校验**（★ 2026-10-13 第四批）：核心对认不出的值一律回落到
        #    出厂默认（"缺省不等于错误"），所以一个"界面收下了、核心不认"的值会
        #    **静默地**变成另一个数（界面显示 300、实际跑 500）。
        #    这层校验是**唯一的一道门**，由 `core_settings.validate` 按 key 分派。
        reason = core_settings.validate(key, text)
        if reason:
            box.setText(before)
            if callable(show):
                show(f"「{label}」没有改动：{reason}")
            return
        if not services.setting.save_core_setting(key, text):
            box.setText(before)
            if callable(show):
                show(f"「{label}」保存失败：核心未连接，或核心拒绝了这次写入")
            return
        box.setProperty("_committed", text)
        if callable(show):
            show(f"「{label}」已保存；{core_settings.RESTART_NOTICE}")

    def _on_core_select_changed(
        self, key: str, box: QWidget, label: str, text: str
    ) -> None:
        """下拉型核心配置项：选完就写。

        下拉没有"编辑中"这个中间态（不像文本框要等回车），所以时机就是
        `currentTextChanged`。**存进核心的是代号，不是界面上那个标签**。
        """
        code = {lb: c for c, lb in core_settings.choices_of(key)}.get(text)
        show = getattr(self.window_ref, "show_toast", None)
        if code is None:
            return  # 认不出的标签：不动它（宁可什么都不发生，也不写一个瞎猜的值）
        before = str(box.property("_committed") or "") or core_settings.default_of(key)
        if code == before:
            return  # 没动过（或改回原样）—— 不白写一次核心
        if not services.setting.save_core_setting(key, code):
            # ⚠️ 刷回时也要 blockSignals —— 否则这次刷回又被当成"使用者改了一次"，
            #    在核心没连的情况下会无限来回。
            blocked = box.blockSignals(True)
            try:
                box.setCurrentText(core_settings.label_of(key, before))
            finally:
                box.blockSignals(blocked)
            if callable(show):
                show(f"「{label}」保存失败：核心未连接，或核心拒绝了这次写入")
            return
        box.setProperty("_committed", code)
        if callable(show):
            show(f"「{label}」已保存；{core_settings.RESTART_NOTICE}")

    def _refresh_core_controls(self) -> None:
        """进入页面时把核心配置项的当前值取回来（★ 2026-10-13）。

        ⚠️ 只在 `on_enter` 取、不在构造期取：页面实例是**缓存的一次性构造**，
        构造时核心可能还没连上 —— 那时摆的是出厂默认，核心连上后不刷新就一直是错的。
        """
        for key, control in self._core_controls.items():
            self._apply_core_state(key, control)

    # -----------------------------------------------------------------
    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)

    def on_enter(self) -> None:
        self.scroll_to_top()
        # 核心配置项的当前值要**每次进来重取**（核心可能刚连上、别处也可能改过）。
        self._refresh_core_controls()
