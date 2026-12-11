"""核心配置项的键名与出厂默认值（★ 2026-10-13「默认 User-Agent」第一批）。

## 这是什么

系统设置里有一类项**不是客户端偏好**（那些走 `.config/preferences.json`，见 `prefs.py`），
而是**存在核心 `settings` 表里**的配置 —— 典型是扫描默认参数（User-Agent、并发、超时…）。
本模块是它们的**唯一出处**。

## ⚠️ 为什么单独一个文件

1. **跨语言契约**：键名必须与核心侧**逐字一致** ——
   Go 侧是 `core/internal/executor/executor.go` 的 `SettingKeyUserAgent` / `HttpUserAgent`。
   两边写死同一个字面量，靠 `tests/unit/test_core_settings_contract.py` 扫 Go 源码比对。
   **改一处漏一处**的症状是"界面改了不生效"且**不报任何错**（存的键核心不认）。
2. **出厂默认值也只有一份**：界面控件在没有配置时要显示它 —— 若这里另抄一份，
   核心哪天改了默认值，界面就显示成旧值（本项目"同一件事两个入口"那一族）。

## ⚠️ 生效时机

**改了要重启核心才生效** —— 配置只在核心启动装配时读一次
（`cmd/sagept-core/main.go` → `executor.Deps.UserAgent`）。
这不是可以优化的偷懒：它是"一次任务从头到尾用同一套参数"的结构保证。
界面必须**如实这么写**，不许含糊成"改完生效"。
"""

from __future__ import annotations

#: 「默认 User-Agent」在核心 `settings` 表里的键。
#: ⚠️ 必须与 `core/internal/executor/executor.go::SettingKeyUserAgent` 逐字一致。
KEY_USER_AGENT = "scan.user_agent"

#: 「默认 User-Agent」的**出厂默认值**（没配置过时核心实际用的那个）。
#: ⚠️ 必须与 `core/internal/executor/executor.go::HttpUserAgent` 逐字一致。
DEFAULT_USER_AGENT = "SagePT-local/0.1 (本机安全评估平台)"

#: 「默认协议」在核心 `settings` 表里的键（★ 2026-10-13 第二批）。
#: ⚠️ 必须与 `core/internal/executor/executor.go::SettingKeyProtocol` 逐字一致。
KEY_PROTOCOL = "scan.protocol"

#: 「默认协议」的**出厂默认值** = **改造前写死在执行器里的那个顺序**（每端口先 HTTPS 后 HTTP）。
#: ⚠️ 必须与 `core/internal/executor/executor.go::ProtocolHttpsFirst` 逐字一致。
#:
#: ⚠️ 这条"默认值 = 改造前的行为"是**刻意的**：接了配置但**不改变任何已有部署的扫描行为**。
#:    它一旦被动过，等于悄悄改了所有人的扫描行为（本项目最忌讳的那种变更）。
DEFAULT_PROTOCOL = "https_first"

#: 「默认协议」的**可选值**：`(代号, 界面标签)` —— **唯一出处**。
#: ⚠️ 代号是跨语言契约，必须与 Go 侧的 `ProtocolHttpsFirst` / `ProtocolHttpFirst` /
#:    `ProtocolHttpsOnly` 逐个逐字一致（`test_core_settings_contract.py` 会扫 Go 源码比对）。
#: 界面上只显示标签，存的永远是代号。
PROTOCOL_CHOICES: tuple[tuple[str, str], ...] = (
    ("https_first", "HTTPS 优先"),
    ("http_first", "HTTP 优先"),
    ("https_only", "仅 HTTPS"),
)

#: 「全平台速率上限」在核心 `settings` 表里的键（★ 2026-10-13 第四批：限速接真）。
#: ⚠️ 必须与 `core/internal/executor/executor.go::SettingKeyRateGlobal` 逐字一致。
KEY_RATE_GLOBAL = "scan.rate.global"

#: 「全平台速率上限」的**出厂默认值**（每秒请求数）。
#: ⚠️ 必须与 `core/internal/executor/executor.go::RateGlobalDefault` 同值。
#:
#: ⚠️ **它不是"形同虚设"**：改造前平台**完全不限速**，所以接上它之后，
#:    凡"目标响应极快"的场景（回环地址 / 本机服务 / 大批端口立刻拒连）都可能真的变慢。
#:    这一点界面必须**如实说**，不许含糊成"只是加了个开关"。
DEFAULT_RATE_GLOBAL = "500"

#: 「关闭限速」用的那个值 —— **唯一出处**（界面文案与校验都取它）。
#:
#: ⚠️ 为什么不用"空"或"关"表达关闭：核心侧只认一个非负整数，
#:    而**空串的语义是"没设过 → 用出厂默认"**（与 User-Agent / 协议同款），不是"关闭"。
#:    这个值一旦漂了，症状是"使用者以为关掉了限速，实际还开着"——
#:    而它与"开着"在界面上长得一模一样，只有真机扫描的耗时能看出来。
RATE_OFF = "0"

#: 速率上限的**允许上限**（防打字打错）。
#:
#: ⚠️ 这条不是"产品上的限制"，是**跨语言安全线**：Go 侧用 `strconv.Atoi` 解析，
#:    超出 int64 的数字会解析失败 → 回落到出厂默认。若界面放着不管，
#:    就会存进去一个"界面显示 A、核心实际用 B"的值（静默漂移，本项目最忌讳的一族）。
RATE_MAX = 1_000_000

#: 界面上的说明文案 —— **唯一出处**（核心配置项的"重启才生效"必须说清楚）。
#:
#: ⚠️ **不许带 Markdown 星号**（★ 2026-10-24 实测踩到）：这句话会同时出现在
#:    ① 设置项的 `description`（普通 `QLabel`，**不渲染 Markdown**）
#:    ② 保存后的 toast（纯文本）
#:    两处都是纯文本，写 `**重启核心**` 就会原样显示成 `改完需**重启核心**才生效`
#:    —— 真机截图里能直接看到那对星号。强调改用「」，它在两种渲染下都正常。
RESTART_NOTICE = "改完需「重启核心」才生效"

# ---------------------------------------------------------------- 日志级别（★ 2026-10-23 T3）
#
# 三个组件各一个级别。**两类存放位置，不是疏忽**：
#   · 核心 / AI → 存核心 `settings` 表（下面两个键）：它们是核心读的，
#     而且 AI 的级别由核心拉起时**传参**决定 —— 所以"改完重启核心才生效"；
#   · 界面 → 存**客户端偏好**（`prefs.LOG_LEVEL`）：界面进程自己读自己，
#     而且 `main.py` 在**连后端之前**就要开日志（最早的几行恰恰最值钱），
#     那时读不到核心的设置表。这不是"少接了一条"，是结构上的必然。
#
# ⚠️ 键名必须与 Go 侧 `core/internal/logging/logging.go` 的
#    `SettingKeyLevel` / `SettingKeyAILevel` 逐字一致
#    （`tests/unit/test_core_settings_contract.py` 扫 Go 源码比对）。

#: 核心进程日志级别的键。
KEY_LOG_CORE_LEVEL = "log.core.level"
#: AI 进程日志级别的键（核心读出来、拉起 AI 时以 `--log-level` 传入）。
KEY_LOG_AI_LEVEL = "log.ai.level"

#: 日志级别的出厂默认值 —— 必须与 Go 侧 `logging.LevelDefaultName` 逐字一致。
#: 取 INFO 的理由：改造前 AI 层就是这个级别、核心则完全没有级别概念；
#: 默认调到 DEBUG 会让日志文件在几小时内涨到几十 MB（而轮转上限才 50 MB）。
LOG_LEVEL_DEFAULT = "INFO"

#: 日志级别可选值 `(代号, 界面标签)` —— **唯一出处**（界面与偏好多处共用）。
#: ⚠️ 代号是跨语言契约（Go 的 `logging.ParseLevel` 认这四个），标签只给人看。
#:
#: ⚠️ **为什么没有「调试（DEBUG）」这一档**（2026-10-23 实测）：
#:    核心与 AI 两个进程里 `Debug` 级日志点**各 0 处**（`logging.Debug` / `logger.debug`
#:    全仓 0 调用）。提供这一档的话，选了它日志**一个字都不会多** ——
#:    那就是"点了有反应、实际不生效"的假开关，正是本项目 2026-10-13 撤掉那 13 项的理由。
#:    Go 侧 `ParseLevel` 仍然认 `DEBUG`（将来补了日志点就能直接用），只是界面上不摆。
#:    要开「调试」档 = 先补两端的调试日志点，单独立项（还会牵涉"调试日志里能不能带
#:    目标地址 / 请求原文"这个脱敏问题）。
LOG_LEVEL_CHOICES: tuple[tuple[str, str], ...] = (
    ("INFO", "常规（默认）"),
    ("WARN", "警告及以上（安静）"),
    ("ERROR", "仅错误（最安静）"),
)

# ---------------------------------------------------------------- 扫描参数批（★ 2026-10-25）
#
# 三个扫描参数接进核心执行链（并发档位 / 拨号超时 / 默认端口范围），与 User-Agent、
# 协议、速率上限同一族：存核心 settings 表、启动装配读一次、**改完重启核心才生效**。
# ⚠️ Go 侧常量都在 `core/internal/executor/executor.go`（契约测试扫源码比对）。
# ⚠️ 「请求间隔」与「重试」**刻意没有键**：间隔由「全平台速率上限」承担（不另设入口），
#    重试属调度器批次挂账 —— 决定不做的不留入口。

#: 「扫描并发档位」的键。⚠️ 必须与 `executor.go::SettingKeyConcurrency` 逐字一致。
KEY_CONCURRENCY = "scan.concurrency"

#: 「扫描并发档位」的出厂默认 = 改造前写死的那个值（同时探测 8 个）。
#: ⚠️ 必须与 `executor.go::defaultWorkers` 同值 —— 接了配置但**不改变已有部署的扫描行为**。
DEFAULT_CONCURRENCY = "8"

#: 「扫描并发档位」的可选值。⚠️ **白名单制**：核心只认这四档（`concurrencyTiers`），
#: 档位外一律回落默认 —— 所以下拉里不能随便加档，加档必须两端同批。
#: 一个档位同时管四类扫描：端口扫描 / IP 存活 / 子域名收集 / 目录发现。
CONCURRENCY_CHOICES: tuple[tuple[str, str], ...] = (
    ("4", "保守（同时 4 个）"),
    ("8", "默认（同时 8 个）"),
    ("16", "加速（同时 16 个）"),
    ("32", "高速（同时 32 个）"),
)

#: 「拨号超时」（秒）的键。⚠️ 必须与 `executor.go::SettingKeyDialTimeout` 逐字一致。
#: 只管端口扫描的单端口 TCP 连接等待；其余超时（HTTP 探测 5 秒 / 域名解析 3 秒等）
#: 仍是内置固定值 —— 每处都有自己的专业理由，不跟着这个档位走。
KEY_DIAL_TIMEOUT = "scan.timeout.dial"

#: 「拨号超时」的出厂默认 = 改造前写死的 2 秒。⚠️ 与 `executor.go::defaultDialTimeout` 同值。
DEFAULT_DIAL_TIMEOUT = "2"

#: 「拨号超时」的可选值。⚠️ 与核心 `dialTimeoutTiers` 白名单同族，加档两端同批。
DIAL_TIMEOUT_CHOICES: tuple[tuple[str, str], ...] = (
    ("1", "本地快扫（1 秒）"),
    ("2", "默认（2 秒）"),
    ("5", "慢速网络（5 秒）"),
)

# ---------------------------------------------------------------- 调度器批 · 第一件（★ 2026-10-26）
#
# 「任务失败自动重试」接真。与扫描参数同一个契约：存核心 `settings` 表、
# 启动装配读一次、**改完重启核心才生效**。
# ⚠️ Go 侧常量 = `executor/retry.go::SettingKeyTaskRetryAuto`（契约测试扫源码比对）。
# ⚠️ 出厂默认 **0 = 关闭** —— 接了这个配置但**不改变任何已有部署的行为**
#    （与本项目所有"接参数"的批次同一条规矩：默认值 = 改造前的行为）。

#: 「任务失败自动重试」的键。
KEY_TASK_RETRY_AUTO = "task.retry.auto"

#: 「任务失败自动重试」的出厂默认 = 关闭（改造前：失败就是失败，得手动点重试）。
DEFAULT_TASK_RETRY_AUTO = "0"

#: 档位。⚠️ **白名单制**：核心只认 0~3（`executor.AutoRetryMax`），
#: 档外一律回落关闭 —— 加档要两端同批（与并发档位/拨号超时同一条纪律）。
TASK_RETRY_AUTO_CHOICES: tuple[tuple[str, str], ...] = (
    ("0", "关闭（默认）"),
    ("1", "重试 1 次"),
    ("2", "重试 2 次"),
    ("3", "重试 3 次"),
)

#: 「默认端口范围」的键（任务**不填端口**时扫描哪个端口集）。
#: ⚠️ 必须与 `executor.go::SettingKeyPortsDefault` 逐字一致。
KEY_PORTS_DEFAULT = "scan.ports.default"

#: 「默认端口范围」的出厂默认 = 改造前写死的常用五端口。
#: ⚠️ 必须与 `executor.go::DefaultPortsSpec` 逐字一致；核心侧有单测钉住
#: "这份规格展开后恰等于执行器里那份展开清单（defaultCommonPorts）"。
DEFAULT_PORTS_DEFAULT = "22,80,443,8080,8443"

#: 端口语法的边界（**唯一出处**，界面校验与提示都取它）。
PORT_MIN = 1
PORT_MAX = 65535


def parse_ports_spec(text: str) -> tuple[list[int], str]:
    """把端口清单文本折成**去重升序**的端口列表；返回 `(端口, 拒绝原因)`。

    ⚠️ **跨语言语法契约（一份语法、两个实现）**：与核心
    `executor.ParsePortSpec`（Go）是同一门语法 —— 逗号分隔的单个端口或
    a-b 闭区间，如 `22,80,443,8000-8100`。两个调用面：
    界面任务创建框（`infrastructure/commands.parse_ports` 委托到这里）、
    「默认端口范围」的保存校验（`validate`）；核心侧吃的是同一门语法的
    自己那份实现。语法漂了的症状是"同一个字符串界面认、核心不认"（或反过来），
    **改语法必须两端同批改**。

    空串 = "没设过"，返回 `([], "")` —— 语义是"跟随默认"，不是"0 个端口"。
    全角逗号容忍（界面手输常见）；全角数字**不认**（与 Go 的 strconv 同款语义，
    见 `validate` 里那条漂移说明）。
    """
    spec = (text or "").strip().replace("，", ",")
    if not spec:
        return [], ""
    ports: list[int] = []
    seen: set[int] = set()
    for part in spec.split(","):
        item = part.strip()
        if not item:
            return [], f"端口清单里有空段（「{spec}」）"
        lo_text, sep, hi_text = item.partition("-")
        if sep:
            lo = _port_number(lo_text)
            hi = _port_number(hi_text)
            if lo is None or hi is None:
                return [], (f"范围「{item}」两端都得是数字或超出范围"
                            f"（{PORT_MIN}–{PORT_MAX}；范围写 a-b，如 {DEFAULT_PORTS_DEFAULT}）")
            if lo > hi:
                return [], f"范围「{item}」起点大于终点（应写成 {hi}-{lo}）"
            candidates = range(lo, hi + 1)
        else:
            p = _port_number(item)
            if p is None:
                return [], (f"端口「{item}」不是数字或超出范围（{PORT_MIN}–{PORT_MAX}；"
                            f"多个端口用逗号分隔，范围写 a-b，如 {DEFAULT_PORTS_DEFAULT}）")
            candidates = (p,)
        for c in candidates:
            if c not in seen:
                seen.add(c)
                ports.append(c)
    ports.sort()
    return ports, ""


def _port_number(text: str) -> int | None:
    """端口数字的**唯一校验入口**：1–65535 的 ASCII 整数；不是就 None。"""
    stripped = text.strip()
    if not (stripped.isascii() and stripped.isdigit()):
        return None
    n = int(stripped)
    if not PORT_MIN <= n <= PORT_MAX:
        return None
    return n

# ---------------------------------------------------------------- 定时维护（★ 2026-10-25）
#
# 两个开关存核心 settings 表（与扫描参数同一类），读方是核心的**定时维护任务**
# （server/maintenance.go）：启动首轮 + 每 24 小时一轮，**每轮现读** ——
# 所以改完「下一轮生效」，**不需要重启核心**（与扫描参数"启动装配读一次、
# 重启才生效"是两种契约，界面文案分别写明，不许含糊）。
# ⚠️ `backup.auto.last_run` 是核心的运行账目，不是可配置项：
#    不在这里定义（也不进恢复默认的白名单 —— 账目不许被重置）。

#: 自动定时备份开关。开启后核心每天自动备份一次（与「立即备份」同产物同保留策略）。
KEY_BACKUP_AUTO_ENABLED = "backup.auto.enabled"
#: 出厂默认：开（本地单机工具，每天一份自动备份是安全的兜底）。
DEFAULT_BACKUP_AUTO_ENABLED = "1"
BACKUP_AUTO_CHOICES: tuple[tuple[str, str], ...] = (
    ("1", "开启（每天一次）"),
    ("0", "关闭"),
)

#: 上次自动备份时间 —— **运行账目**，核心自己读写。前缀用 RUN_ 而非 KEY_：
#: KEY_* 的仓内契约是「可配置项」（默认值表覆盖检查按它扫）
#: 交叉核对，**刻意不进 DEFAULTS**（不是可配置项，不进恢复默认白名单）。
RUN_KEY_BACKUP_AUTO_LAST_RUN = "backup.auto.last_run"

#: 运行时临时产物清理开关（runtime/ 下备份与恢复校验的残留临时目录）。
KEY_CLEANUP_RUNTIME_ENABLED = "cleanup.runtime.enabled"
#: 出厂默认：开。
DEFAULT_CLEANUP_RUNTIME_ENABLED = "1"
CLEANUP_RUNTIME_CHOICES: tuple[tuple[str, str], ...] = (
    ("1", "开启"),
    ("0", "关闭"),
)

#: 键 → 出厂默认值。界面在"**没设过**"时显示它（不是"读到什么显示什么"）。
DEFAULTS: dict[str, str] = {
    KEY_USER_AGENT: DEFAULT_USER_AGENT,
    KEY_PROTOCOL: DEFAULT_PROTOCOL,
    KEY_RATE_GLOBAL: DEFAULT_RATE_GLOBAL,
    # 扫描参数批（★ 2026-10-25）—— Go 侧常量在 executor/executor.go
    # （test_core_settings_contract.py 交叉核对）。
    KEY_CONCURRENCY: DEFAULT_CONCURRENCY,
    KEY_DIAL_TIMEOUT: DEFAULT_DIAL_TIMEOUT,
    KEY_PORTS_DEFAULT: DEFAULT_PORTS_DEFAULT,
    # 调度器批 · 第一件（★ 2026-10-26）—— Go 侧在 executor/retry.go
    KEY_TASK_RETRY_AUTO: DEFAULT_TASK_RETRY_AUTO,
    KEY_LOG_CORE_LEVEL: LOG_LEVEL_DEFAULT,
    KEY_LOG_AI_LEVEL: LOG_LEVEL_DEFAULT,
    # 定时维护开关（★ 2026-10-25「定时维护」批）—— Go 侧常量在
    # server/maintenance.go（test_core_settings_contract.py 交叉核对）。
    KEY_BACKUP_AUTO_ENABLED: DEFAULT_BACKUP_AUTO_ENABLED,
    KEY_CLEANUP_RUNTIME_ENABLED: DEFAULT_CLEANUP_RUNTIME_ENABLED,
}

#: 键 → 可选值。**有值的键在界面上渲染成下拉**（没有的渲染成文本框）。
#: 这样"哪个键是几选一"也只有一份定义，不用在渲染层再判断一次。
CHOICES: dict[str, tuple[tuple[str, str], ...]] = {
    KEY_PROTOCOL: PROTOCOL_CHOICES,
    KEY_CONCURRENCY: CONCURRENCY_CHOICES,
    KEY_DIAL_TIMEOUT: DIAL_TIMEOUT_CHOICES,
    KEY_TASK_RETRY_AUTO: TASK_RETRY_AUTO_CHOICES,
    KEY_LOG_CORE_LEVEL: LOG_LEVEL_CHOICES,
    KEY_LOG_AI_LEVEL: LOG_LEVEL_CHOICES,
    KEY_BACKUP_AUTO_ENABLED: BACKUP_AUTO_CHOICES,
    KEY_CLEANUP_RUNTIME_ENABLED: CLEANUP_RUNTIME_CHOICES,
}


def default_of(key: str) -> str:
    """该配置项的**出厂默认值**。未知键返回空串（界面不该遇到，遇到也别崩）。"""
    return DEFAULTS.get(key, "")


def choices_of(key: str) -> tuple[tuple[str, str], ...]:
    """该配置项的可选值 `(代号, 标签)`；**空元组 = 自由文本**（不是"没得选"）。"""
    return CHOICES.get(key, ())


def label_of(key: str, code: str) -> str:
    """代号 → 界面标签。认不出代号就原样回显（宁可显示得难看，也不吞掉值）。"""
    for c, label in choices_of(key):
        if c == code:
            return label
    return code


def validate(key: str, text: str) -> str | None:
    """写入**之前**的校验。返回 `None` = 通过；返回字符串 = 拒绝原因（给人看的人话）。

    ⚠️ **为什么必须在写之前挡**：核心对认不出的值一律回落到出厂默认
    （`RateLimitGate` 的"缺省不等于错误"）。所以一个"界面收下了、核心不认"的值
    会**静默地**变成另一个数 —— 界面显示 300，实际跑 500。
    这种漂移在两种语言里各写一遍校验都挡不住，必须在**唯一的写入入口**上挡。

    ⚠️ 只认 **ASCII 数字**：`"１２３".isdigit()` 在 Python 里是 True，
       而 Go 的 `strconv.Atoi("１２３")` 会失败 —— 全角数字正好落进上面那条漂移里。
    """
    if key == KEY_RATE_GLOBAL:
        stripped = text.strip()
        if not (stripped.isascii() and stripped.isdigit()):
            return f"请填一个非负整数（每秒请求数，如 {DEFAULT_RATE_GLOBAL}）；填 {RATE_OFF} = 关闭限速"
        if int(stripped) > RATE_MAX:
            return f"数值太大（上限 {RATE_MAX} 次/秒）—— 再大就等于没有限速了"
        return None
    if key == KEY_PORTS_DEFAULT:
        # 端口清单是自由文本、两端（界面任务框 / 核心兜底）同语法，所以
        # **校验直接复用共享解析器** —— 校验通过 = 核心解析器一定也认得，
        # 不存在"界面收下了、核心回落"的静默漂移。空串放行 = 跟随出厂默认。
        _, reason = parse_ports_spec(text)
        return reason or None
    return None
