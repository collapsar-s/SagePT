"""界面偏好读写（.config/preferences.json）。

与主题偏好同一份文件：数据管理页的"清空业务库"不应把界面偏好一起清掉，
所以这里只碰 `CONFIG_DIR`，不碰 `data/`。

边界：这里只放**界面侧**的偏好。探测能力开关控制的是"新建任务表单提供
哪些选项"，真正的执行校验在 Go Core（未登记的工具照样进不去）——
关掉开关不是安全边界，只是少给一个入口。
"""

from __future__ import annotations

import json
import typing

from . import config
# 日志级别可选值**只有一份定义**（在 `core_settings`，因为核心那边的键也在那）。
# 这里只引用、不重写：标签两处各写一遍，改一处漏一处 —— 本项目出过两次事故的那一族。
# `core_settings` 是纯常量模块（零 import），所以这个依赖不会成环。
from .core_settings import LOG_LEVEL_CHOICES

#: 探测能力开关：值是**被用户停用**的能力名清单（不在清单里 = 跟随规格）。
RECON_DISABLED_CAPABILITIES = "recon_disabled_capabilities"


def load() -> dict[str, typing.Any]:
    """读全部偏好；文件不存在或损坏时返回空（回落默认值，与主题同一纪律）。"""
    try:
        raw = json.loads(config.PREFS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def save(key: str, value: typing.Any) -> bool:
    """写入一个偏好键。失败不抛异常 —— 存不下偏好不该让界面崩。"""
    try:
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        data = load()
        data[key] = value
        config.PREFS_FILE.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        refresh()  # 写了一定要让热路径缓存失效，否则"改了不生效"
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# 渲染热路径的取值缓存
#
# ⚠️ 为什么需要：`density_factor()`（每个卡片 / 每个表格构造时调）与
#    `time_display_is_local()`（每一行时间格式化时调）都在**热路径**上，
#    每次都读一遍 JSON 不合适。这里只缓存"本模块自己写的键"的**来源快照**，
#    且 `save()` 一律让它失效 —— 所以不会出现"改了不生效"。
# ⚠️ `load()` 的对外语义**一个字没动**（仍然每次读文件、返回解析结果），
#    因为已有调用方（信息探测的能力开关）依赖它拿到的是最新内容。
# ---------------------------------------------------------------------------
_hot: dict[str, typing.Any] | None = None


def refresh() -> None:
    """丢弃热路径缓存，下次取值重读文件。

    `save()` 会自动调它。**外部直接改偏好文件**（不经 `save()`）时才需要手动调 ——
    验收脚本里备份 / 还原 `preferences.json` 就属于这种。
    """
    global _hot
    _hot = None


def _hot_value(key: str, default: typing.Any) -> typing.Any:
    global _hot
    if _hot is None:
        _hot = load()
    return _hot.get(key, default)


# ---------------------------------------------------------------------------
# 系统设置 → 基础设置里的四项「界面偏好」（2026-10-13 接真）
#
# ⚠️ **这四项是"客户端偏好"，不是后端数据** —— 与主题同一类：
#    改了立刻生效、存在 `.config/preferences.json`，**不经过 DataProvider**，
#    也不该说「后端未接入」。所以它们能脱离核心独立落地，是这一页里
#    唯一能"自己闭环"的部分（其余约 40 项都要后台配合）。
#
# ⚠️ **代号 ↔ 显示名的唯一出处就是本模块** —— 界面控件（`settings/common.py`）
#    与生效逻辑（`card.py` / `table.py` / `mapping.py` / `structure.py`）都读这里。
#    另写一份就是"同一件事两个入口"（本项目出过两次事故的那一族）。
# ---------------------------------------------------------------------------
#: 界面密度：影响表格行高与卡片内边距。
UI_DENSITY = "ui_density"
#: 启动时打开：应用启动后落到哪一页。
STARTUP_PAGE = "startup_page"
#: 时间显示：本地时区 / UTC（只影响显示，落库始终是 UTC）。
TIME_DISPLAY = "time_display"
#: 列表每页条数：各列表页的默认分页大小。
LIST_PAGE_SIZE = "list_page_size"
#: 上次停留的页面 —— 供「启动时打开 = 上次停留的页面」用。
LAST_PAGE = "last_page"
#: 界面进程的日志级别（★ 2026-10-23 T3）。
#:
#: ⚠️ 它**故意存在客户端偏好里，而不是核心 `settings` 表** ——
#:    `main.py` 在 `connect_backend()` **之前**就要开日志（最早的几行恰恰最值钱：
#:    启动失败、核心拉不起来都发生在连上之前），那时读不到核心的设置表。
#:    核心与 AI 的级别存核心（`core_settings.KEY_LOG_*`），两者是**两类存放位置**，
#:    不是"漏接了一条"。这一点必须让使用者看得出来（页面上分别写清生效时机）。
LOG_LEVEL = "log_level"

DENSITY_CHOICES: tuple[tuple[str, str], ...] = (
    ("compact", "紧凑"),
    ("standard", "标准"),
    ("comfortable", "宽松"),
)
STARTUP_CHOICES: tuple[tuple[str, str], ...] = (
    ("dashboard", "仪表盘"),
    ("ai_assistant", "AI 助手"),
    ("task_center", "任务中心"),
    ("last", "上次停留的页面"),
)
TIME_DISPLAY_CHOICES: tuple[tuple[str, str], ...] = (
    ("local", "本地时区（仅显示层换算）"),
    ("utc", "UTC（原始）"),
)
PAGE_SIZE_CHOICES: tuple[int, ...] = (10, 20, 50)

#: 各档默认值。⚠️ **必须与"改版前"的行为逐项一致** —— 否则「界面零变化」基线
#: 会无端漂移，那是**假信号**（本项目把基线漂移当缺陷处理）。
DEFAULT_DENSITY = "standard"
DEFAULT_STARTUP_PAGE = "dashboard"
DEFAULT_PAGE_SIZE = 10
#: ⚠️ 时间显示默认是**本地时区**，不是 UTC ——
#:    `mapping.format_time` 一直是 `astimezone()` 显示本地时间，而设置项原先写的
#:    默认值却是「UTC（原始）」→ **说的和做的不一样**（2026-10-13 一并改准：
#:    默认值改成与代码一致，"UTC（原始）"成为一个真的能选、真的会生效的选项）。
DEFAULT_TIME_DISPLAY = "local"

#: 密度 → 尺寸缩放系数。⚠️ **标准档必须严格 1.0** —— 见上面的默认值说明。
DENSITY_FACTORS: dict[str, float] = {
    "compact": 0.88,
    "standard": 1.0,
    "comfortable": 1.12,
}


# ---------------------------------------------------------------------------
# 通知开关（★ 2026-10-21 接真：四个开关真的管事）
#
# ⚠️ 这四个也是**客户端偏好**，不是后台配置 —— 顶栏铃铛是**客户端自己的运行时
#    通知**（见 `app/ui/notifications.py`），后台只负责推事件、不判断"这个人要不要
#    看这类提醒"。所以开关存本机、改完立刻生效，**不经过核心**，也不该说
#    「后端未接入」。
#
# ⚠️ **默认全开**：与设置页原来的默认值一致（改版前界面上这四项都显示开着），
#    这样"接真"不会让任何人突然少收提醒。
#
# ⚠️ **不是安全边界**：关掉「出站被拒绝」只是本地不看提醒，被拒的调用照样被拒、
#    照样一条不少地推事件。与探测能力开关同一条口径（那条也只是少给一个入口）。
# ---------------------------------------------------------------------------
#: 任务完成通知
NOTIFY_TASK_DONE = "notify_task_done"
#: 任务失败通知
NOTIFY_TASK_FAILED = "notify_task_failed"
#: 出站被拒绝时通知（对外 MCP 调用被拒）
NOTIFY_DENIED = "notify_denied"
#: 系统状态异常通知（审计链降级 + 核心断开 / 恢复 ★ 2026-10-26；
#: AI / RAG / MCP / 数据库可用性尚未接入）
NOTIFY_SYSTEM = "notify_system"

NOTIFY_KEYS: tuple[str, ...] = (
    NOTIFY_TASK_DONE, NOTIFY_TASK_FAILED, NOTIFY_DENIED, NOTIFY_SYSTEM,
)

def notify_enabled(key: str) -> bool:
    """某个通知开关是否开启。

    ⚠️ 认不出的键 / 文件里存了坏值 → **按开启处理**：宁可多提示一次，
       也不要因为一个坏配置把提醒**静默**关掉（静默失效是这类开关最坏的失败方式）。
    """
    if key not in NOTIFY_KEYS:
        return True
    return _hot_value(key, True) is not False


def set_notify(key: str, enabled: bool) -> bool:
    """写一个通知开关；**不认识的键直接拒绝**（不往偏好文件里塞野键）。"""
    if key not in NOTIFY_KEYS:
        return False
    return save(key, bool(enabled))


def _choice(key: str, choices: tuple[tuple[str, str], ...], default: str) -> str:
    """取一个"代号型"偏好；文件里是别的值（手改坏了 / 旧版本残留）→ 回默认。"""
    raw = _hot_value(key, None)
    codes = [code for code, _label in choices]
    return raw if raw in codes else default


def ui_density() -> str:
    """当前界面密度代号（compact / standard / comfortable）。"""
    return _choice(UI_DENSITY, DENSITY_CHOICES, DEFAULT_DENSITY)


def log_level() -> str:
    """界面进程的日志级别代号（DEBUG / INFO / WARN / ERROR）。

    ⚠️ 返回的是**界面自己要用的**级别，与核心 / AI 的级别互不影响
    （三个组件各记各的文件，各管各的详细程度）。
    """
    # 出厂默认与核心侧一致（`core_settings.LOG_LEVEL_DEFAULT`），不在这里另写 "INFO"。
    from .core_settings import LOG_LEVEL_DEFAULT

    return _choice(LOG_LEVEL, LOG_LEVEL_CHOICES, LOG_LEVEL_DEFAULT)


def density_factor() -> float:
    """当前密度对应的缩放系数（标准 = 1.0）。"""
    return DENSITY_FACTORS[ui_density()]


def scale(value: int) -> int:
    """按当前密度缩放一个尺寸（点）。**标准档原值返回**。

    显式短路 1.0：浮点乘 1.0 再 round 对整数本来就是恒等的，但短路一次能保证
    将来有人把标准档系数改成 1.0001 时，是**基线当场漂**而不是悄悄漂。
    下限 1 —— 0（如 `Card(padding=0)`）必须原样保留。
    """
    if not value:
        return int(value)
    factor = density_factor()
    if factor == 1.0:
        return int(value)
    return max(1, int(round(value * factor)))


def startup_choice() -> str:
    """「启动时打开」的**原始代号**（可能是 `last`）—— 界面控件回显用。"""
    return _choice(STARTUP_PAGE, STARTUP_CHOICES, DEFAULT_STARTUP_PAGE)


def startup_page() -> str:
    """启动该落到哪一页（已把「上次停留的页面」解析成具体 page_key）。"""
    code = startup_choice()
    if code == "last":
        code = str(_hot_value(LAST_PAGE, "") or "") or DEFAULT_STARTUP_PAGE
    return code


def remember_page(page_key: str) -> None:
    """记下"上次停留的页面"（供 `startup_page()` 的 last 档用）。"""
    if page_key:
        save(LAST_PAGE, page_key)


def time_display_choice() -> str:
    """「时间显示」的**原始代号**（`local` / `utc`）—— 界面控件回显用。"""
    return _choice(TIME_DISPLAY, TIME_DISPLAY_CHOICES, DEFAULT_TIME_DISPLAY)


def time_display_is_local() -> bool:
    """时间是否按本地时区显示（False = 原样显示 UTC）。"""
    return time_display_choice() != "utc"


def list_page_size() -> int:
    """列表默认每页条数。"""
    raw = _hot_value(LIST_PAGE_SIZE, None)
    return raw if raw in PAGE_SIZE_CHOICES else DEFAULT_PAGE_SIZE


# ---------------------------------------------------------------------------
# 系统设置 → 基础设置「平台名称」（★ 2026-10-13 接真）
#
# ⚠️ 为什么平台名称算**客户端偏好**而不是后端配置：
#    它只决定**本机界面上"这个产品叫什么"** —— 窗口标题栏与侧边栏顶部。
#    不参与任何业务判断、不进报告、不进审计链，所以放 `.config/preferences.json`
#    与主题同一套，**不需要核心配合**（SystemService 那 4 个 RPC 一个都不用动）。
#
# ⚠️ **出厂名 `config.APP_NAME` 一个字不动**，它现在有两个身份：
#     ① 没改过 / 存坏了时的**兜底名**；
#     ② `main.py::setApplicationName` 的 **Qt 配置命名空间**（与 `config.ORG_NAME`
#        配对，决定 QSettings 把偏好写到哪个位置）。
#    → 所以 `APP_NAME` / `ORG_NAME` / `setApplicationName` **绝不能跟着偏好变**：
#      改了会让 QSettings 换一个存储位置，使用者**已有的偏好会当场"消失"**。
#      要变的只是"显示出来的字"，不是"存在的命名空间"。
# ---------------------------------------------------------------------------
#: 平台名称：显示在窗口标题与侧边栏顶部。
PLATFORM_NAME = "platform_name"

#: 平台名称长度上限（字符）。侧边栏标题与窗口标题都放不下长名字，
#: 写进去只会被截断成"看不全" → 在**入口处**就拦住（见 `set_platform_name`）。
PLATFORM_NAME_MAX = 24


def platform_name() -> str:
    """当前平台名称。**唯一取值入口** —— 窗口标题与侧边栏都读它。

    没设置过 / 存坏了 / 是空白 → 回落出厂名 `config.APP_NAME`
    （这条兜底是「界面零变化」基线不漂的保证：默认值与改版前逐字相同）。
    超长则按上限截断 —— 防手改坏了偏好文件时把标题栏撑爆。
    """
    raw = _hot_value(PLATFORM_NAME, None)
    if not isinstance(raw, str):
        return config.APP_NAME
    name = raw.strip()
    if not name:
        return config.APP_NAME
    return name[:PLATFORM_NAME_MAX]


def set_platform_name(name: str) -> bool:
    """写入平台名称。空白 / 超长一律**拒绝**并返回 False（绝不写坏值）。

    ⚠️ 空名要**拒**而不是"存空串再回落"：存了空串的话，使用者改完看到名字
    自己变回出厂名，像"改了没用 / 坏了" —— 不如当场拒绝并说明"名称不能为空"。
    长度同理：截断显示会让人以为"我打的字丢了"。
    """
    name = (name or "").strip()
    if not name or len(name) > PLATFORM_NAME_MAX:
        return False
    if name == platform_name():
        return True  # 值没变，不白写一次文件、也不白重建一次界面
    return save(PLATFORM_NAME, name)


# ---------------------------------------------------------------------------
# 「恢复默认」（★ 2026-10-26 接真：系统设置页头那颗按钮的客户端侧半边）
#
# 覆盖范围 = **系统设置五个页签里由客户端偏好承载的全部键**：
# 基础设置（名称 / 密度 / 启动页 / 时间显示 / 每页条数 / 四个通知开关）、
# 日志页的界面日志级别。恢复方式是**把键从偏好文件里删掉**，而不是"写回
# 默认值" —— 删掉后所有读取方自然回落出厂默认（与 *_CHOICES / DEFAULT_* 的
# 唯一出处纪律同向），将来改默认值也不会被写死的旧值钉住。
#
# ⚠️ **刻意不碰的键**：
#   · `LAST_PAGE` —— 「启动时打开 = 上次停留的页面」的运行痕迹，不是设置项，
#     清了它反而让"上次停留"档失忆；
#   · `RECON_DISABLED_CAPABILITIES` —— 信息探测页的能力开关，不归系统设置管，
#     从这里静默清掉会让那页的配置凭空丢（设置页管不到别页的账）；
#   · `"theme"` —— 存在**同一份**偏好文件里，但由 ThemeManager 独占读写
#     （`prefs` 刻意不认它），恢复默认时由设置页调 `theme().set_mode(默认)` 走它自己的路。
#     主题的默认值取 `config.DEFAULT_THEME_MODE`（唯一出处），这里不抄一份。
# ---------------------------------------------------------------------------
#: 「恢复默认」覆盖的偏好键（上面那条边界就是按它划的）。
SETTING_KEYS: tuple[str, ...] = (
    PLATFORM_NAME, UI_DENSITY, STARTUP_PAGE, TIME_DISPLAY, LIST_PAGE_SIZE,
    LOG_LEVEL, *NOTIFY_KEYS,
)


# ---------------------------------------------------------------------------
# 表格列宽（★ 2026-10-27「列宽可拖」批）
#
# ⚠️ 与 LAST_PAGE 同族：这是**使用痕迹**，不是设置项 ——
#    「恢复默认」刻意不清它（清了等于"我拖好的宽度凭空丢了"），
#    也不在系统设置页摆开关（没人需要"关掉列宽记忆"这个设置）。
# 结构：{表格标识: {列 key: 宽度}} —— 列 key 对不上（列结构变了）由读取方丢弃，
# 写入方只合并自己看到的列，不整表覆盖（两个表格的记录互不干扰）。
# ---------------------------------------------------------------------------
TABLE_COLUMN_WIDTHS = "table_column_widths"


def table_column_widths(table_id: str | None) -> dict[str, int]:
    """读某个表格的记忆列宽（key → 宽度）。没报上名字 / 没存过 = 空。"""
    if not table_id:
        return {}
    raw = _hot_value(TABLE_COLUMN_WIDTHS, {})
    table_map = raw.get(table_id) if isinstance(raw, dict) else None
    if not isinstance(table_map, dict):
        return {}
    return {str(k): int(v) for k, v in table_map.items()
            if isinstance(k, str) and isinstance(v, int) and v > 0}


def set_table_column_widths(table_id: str | None, widths: dict[str, int]) -> bool:
    """合并写入某个表格的列宽（只碰这一个表格的记录，别的表格不动）。"""
    if not table_id or not widths:
        return False
    data = _hot_value(TABLE_COLUMN_WIDTHS, {})
    table_map = dict(data.get(table_id) or {}) if isinstance(data, dict) else {}
    table_map.update({k: int(v) for k, v in widths.items()})
    return save(TABLE_COLUMN_WIDTHS, {**(data if isinstance(data, dict) else {}),
                                      table_id: table_map})


def clear_table_column_widths(table_id: str | None) -> bool:
    """清掉某个表格已记住的列宽（「恢复默认列宽」用）。"""
    if not table_id:
        return False
    data = _hot_value(TABLE_COLUMN_WIDTHS, {})
    if not isinstance(data, dict) or table_id not in data:
        return True
    next_data = dict(data)
    next_data.pop(table_id, None)
    return save(TABLE_COLUMN_WIDTHS, next_data)


def reset_settings() -> bool:
    """把「恢复默认」覆盖的那组偏好键**从偏好文件里删掉**（= 回出厂默认）。

    返回是否**真的写成功** —— 失败时偏好保持原样，调用方如实提示，
    绝不出现"提示已恢复、文件里还是旧值"（说的和做的不一样）。
    删不存在的键不算错（幂等）。
    """
    try:
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        data = load()
        for key in SETTING_KEYS:
            data.pop(key, None)
        config.PREFS_FILE.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        refresh()  # 与 save() 同一条纪律：写了一定让热路径缓存失效
        return True
    except OSError:
        return False
