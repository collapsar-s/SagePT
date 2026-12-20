"""SagePT 规格常量 —— settings

本文件是从原 fixtures 中**只保留产品定义**后的结果。
被删除的是"示例记录"（为了界面好看而编的假数据）；保留的是枚举 / 选项 /
色调 / 图标 / 流程示意 —— 这些是产品预先定好的结构，不随后端数据变化，
也是后续实现 Go 核心时的依据。
"""

from __future__ import annotations

from typing import Any

from ....core import core_settings
from ....core import versions


BASIC_GROUPS: list[dict[str, Any]] = [
    {
        "title": "平台信息",
        "icon": "info",
        "subtitle": "SagePT 自身的标识与部署方式",
        "items": [
            # ⚠️ `pref` 项（★ 2026-10-13 接真）：与「界面」组那四项**同一套机制** ——
            #    本表只声明键，当前值与读写都由 `app/core/prefs.py` 提供（**唯一出处**），
            #    所以这里**刻意不写 `value`**（写了就是第二份定义，改一处漏一处）。
            #
            #    范围**刻意收窄为两处硬标识**：窗口标题栏 + 侧边栏顶部。
            #    「关于」页里的 SagePT 属于**叙述性文案**（版本表里的组件名
            #    "SagePT 客户端"、正文介绍句），把变量塞进去会让整段文案随偏好变形
            #    （改名成"某单位安全平台"后，版本表会读成"某单位安全平台 客户端"），
            #    故**不跟随** —— 这里如实写明，免得被当成漏改。
            {"label": "平台名称", "kind": "text", "pref": "platform_name",
             "description": "显示在窗口标题与侧边栏顶部；留空或超过长度会被拒绝"},
            {"label": "部署模式", "kind": "readonly",
             "value": "单机 · 本地运行（单操作者，无账号体系）",
             "description": "全部服务强制绑定 127.0.0.1，不对局域网开放"},
        ],
    },
    {
        "title": "界面",
        "icon": "monitor",
        "subtitle": "主题、显示密度与启动页",
        "items": [
            # ⚠️ **「语言」已于 2026-10-21 整体删除**（所有者裁定：该项**不再开发**）。
            #    原先那是一条只有两个选项的假下拉 —— 选 English 只会弹
            #    「该功能尚未实现，未真正生效」，因为整套界面文案写在代码里，
            #    **全项目没有任何多语言机制**（没有翻译表、没有语言状态、没有切换逻辑）。
            #    决定不做 → 连入口一起撤掉，不在界面上留摆设。
            #    **不要再加回来**：真要加，先做翻译机制，否则又是一条假下拉。
            {"label": "主题", "kind": "theme", "value": "light",
             "description": "浅色（默认）/ 深色；也可用顶栏右侧的月亮 / 太阳按钮一键切换。"
                            "该偏好保存在客户端本地，不上报后端"},
            # ⚠️ `pref` 项 = **客户端偏好**（★ 2026-10-13 接真）：选项清单与当前值
            #    由 `app/core/prefs.py` 的 `*_CHOICES` 提供（**唯一出处**），
            #    所以这里**刻意不写 `options` / `value`** —— 写了就是第二份定义，
            #    改一处漏一处（本项目"同一件事两个入口"出过两次事故）。
            #    取值形状见 `app/ui/pages/settings/common.py::_pref_control`。
            {"label": "界面密度", "kind": "select", "pref": "ui_density",
             "description": "影响表格行高与卡片内边距；改完立刻生效"},
            {"label": "启动时打开", "kind": "select", "pref": "startup_page",
             "description": "打开项目后默认进入的工作空间页；应用启动始终先到项目入口"},
        ],
    },
    {
        "title": "通知",
        "icon": "bell",
        "subtitle": "哪些事件需要提醒（只影响顶栏铃铛）",
        "items": [
            # ★ 2026-10-21：这四项**接真了** —— 从"点了说未实现"变成
            #   真的客户端偏好（`app/core/prefs.py` 的 `NOTIFY_*`），
            #   由 `app/ui/notifications.py` 在**生成通知时**逐条判断。
            #
            # ⚠️ 所以这里**刻意不写 `value`**：当前值只有一个来源（偏好文件），
            #    写死就是第二份定义（与「界面」组那几项同一条纪律）。
            #
            # ⚠️ 开关**不是安全边界**：关掉只是本机不看提醒，被拒的调用照样被拒、
            #    事件照样推。与探测能力开关同一口径。
            {"label": "任务完成通知", "kind": "switch", "pref": "notify_task_done",
             "description": "任务跑完后在顶栏铃铛提示一次。"
                            "只报**终态**——运行中的进度变化不会刷屏"},
            {"label": "任务失败通知", "kind": "switch", "pref": "notify_task_failed",
             "description": "任务失败时立即提示（安全相关，建议保持开启）"},
            {"label": "出站被拒绝时通知", "kind": "switch", "pref": "notify_denied",
             # ⚠️ 原描述写「出站通道拒绝了某次请求」——「出站白名单」这个机制
             #    2026-09-20 已按所有者裁定**整体删除**，平台现在没有"白名单"可拒绝。
             #    实际能报的只有「对外 MCP 调用被拒」这一种（见 `mcp_invoke.go`）。
             "description": "对外 MCP 调用被拒时提示"
                            "（工具未授权 / 参数不合法 / 项目不存在或已归档）"},
            {"label": "系统状态异常通知", "kind": "switch", "pref": "notify_system",
             # ⚠️ 原描述写「Go Engine / AI 模型 / RAG / MCP / 数据库 不可用时提示」
             #    —— 那是**五件都提示**的承诺，而真正有事件可接的只有「审计链降级」。
             #    2026-10-21 改准：说清楚只覆盖哪一件，其余如实说"尚未接入"。
             #    ★ 2026-10-26 接真「核心断开 / 恢复」（客户端自产 —— 核心断了推不出
             #    事件，由事件桥观察流状态）与「AI 进程不可用 / 恢复」（核心监督者
             #    状态沿 → `ai_unavailable` / `ai_restored` 事件；只报**运行中退出**，
             #    启动失败 / 降级不产生事件 —— 那些在启动现场已如实可见）。
             #    ★ 同日把剩下三件**如实划界**（不是"还没做"，是"没有可接的状态源"）：
             #    · RAG —— 检索降级只发生在某一次查询里（语义路超时 / AI 不在），
             #      检索页就地显示降级原因，没有"状态变化"可言；
             #    · MCP —— 停用 / 启用是使用者自己的配置动作（自己做的操作不提醒
             #      自己），被拒调用已有专门通知；
             #    · 数据库 —— 业务库故障只会让**正在做的那个操作**当场报错，
             #      没有后台状态可订阅。
             "description": "覆盖「审计链降级」「核心断开 / 恢复」「AI 进程不可用 / 恢复」；"
                            "RAG / MCP / 数据库没有可接的状态源（检索降级在检索页就地显示、"
                            "MCP 停用是使用者自己的操作、数据库故障当场报错）"},
            # ⚠️ **「通知方式」已于 2026-10-21 整体删除**（所有者裁定：只做站内）。
            #    它原是个三选一下拉（站内 / 站内+邮件 / 站内+Webhook），
            #    而邮件与 Webhook **一条通道都没建** —— 选什么都没反应，
            #    与「语言」「更改目录」同一处置：决定不做的东西不留入口。
            #    **要加回来先做通道**，别只加一个下拉。
        ],
    },
    {
        "title": "自动维护",
        "icon": "clock",
        # ⚠️ 生效时机必须说准：这两个开关**每轮现读**，改完下一轮生效、
        #    不需要重启核心（与上面核心类设置的"重启核心才生效"是两种契约）。
        "subtitle": "核心定时任务：启动首轮 + 每 24 小时一轮，开关改完下一轮生效",
        "items": [
            # ⚠️ `core_key` 项：存核心 settings 表，选项与默认值唯一出处 =
            #    `core_settings.py`（这里刻意不写 options / value）。
            {"label": "自动定时备份", "kind": "select",
             "core_key": core_settings.KEY_BACKUP_AUTO_ENABLED,
             "description": "开启后核心每天自动备份一次 —— 与「立即备份」同产物"
                            "（数据管理 → 备份历史可见）、同保留策略（保留 10 份）；"
                            "24 小时内备过不重复，频繁重启不会连环备份。"},
            {"label": "临时产物自动清理", "kind": "select",
             "core_key": core_settings.KEY_CLEANUP_RUNTIME_ENABLED,
             "description": "清理运行时目录里备份与恢复校验的残留临时文件夹"
                            "（崩溃时来不及清的那批，超过 24 小时才清）。"},
            # ⚠️ 这一段是"剩下没做的"，必须留着 —— 少了它，使用者会以为
            #    任务历史 / 证据 / 报告也能自动清。
            {"kind": "notice",
             "description": "**任务历史 / 证据报文 / 报告文件的保留时长仍未提供** —— "
                            "清它们牵涉关联数据与合规边界，单独立项。"
                            "**审计链永远不在清理范围** —— 只追加、不修改、不删除，"
                            "这是合规留痕的硬要求。"},
        ],
    },
    {
        "title": "任务执行",
        "icon": "activity",
        # ⚠️ 生效时机：与扫描参数同一条路 —— 启动装配读一次，**改完重启核心才生效**。
        #    （「自动维护」那两个开关是每轮现读；这里是两种契约，别混。）
        "subtitle": "核心执行策略：改完重启核心生效",
        "items": [
            # ★ 2026-10-26「调度器批 · 第一件」：重试从"挂着"变成真控件。
            {"label": "失败自动重试", "kind": "select",
             "core_key": core_settings.KEY_TASK_RETRY_AUTO,
             "description": "任务**失败**后核心自动派生一条新任务再跑（原任务留档）；"
                            "间隔依次为 5 / 15 / 45 秒 —— 立刻重试碰上的还是同一次网络抖动，"
                            "等于白烧一次机会。目标与端口完全沿用原任务，不扩大授权面。"
                            f"{core_settings.RESTART_NOTICE}"},
            # ⚠️ 边界必须写明，否则使用者会以为"取消也会被自动重跑"
            #    （那是最吓人的一种误解：我点了取消，它自己又跑起来）。
            {"kind": "notice",
             "description": "**只重试「失败」，不碰「已取消」与「已中断」** —— "
                            "取消是你自己的意思，已中断是核心崩过，那两种重跑等于替你做主、"
                            "还会盖掉「这次没跑成」的真实原因。重试到次数上限后，"
                            "失败的那条任务日志里会写明「自动重试已用尽」，不再继续。"},
        ],
    },
    {
        "title": "时间与格式",
        "icon": "clock",
        "subtitle": "全平台统一的时间与列表口径",
        "items": [
            {"label": "时间标准", "kind": "readonly", "value": "RFC 3339 / UTC",
             "description": "全平台存储与传输统一使用 UTC，不提供本地时区改写"},
            # ⚠️ 默认值由 `prefs.DEFAULT_TIME_DISPLAY` 给，是**本地时区** ——
            #    与代码一直以来的行为一致（`mapping.format_time` 一直是
            #    `astimezone()`）。原先这里写死「UTC（原始）」是**说的和做的不一样**
            #    （2026-10-13 一并改准）。
            {"label": "时间显示", "kind": "select", "pref": "time_display",
             "description": "只影响显示；落库始终是 UTC"},
            {"label": "列表每页条数", "kind": "select", "pref": "list_page_size",
             "description": "各列表页的默认分页大小；改完立刻生效"},
        ],
    },
]


# ⚠️ **扫描参数：4 项撤成说明 + 2 项接真**（2026-10-13：第二/三批 + 第四批）
#
# 撤的是 **没有对应机制** 的 4 项（与 LOG_GROUPS 同一处置）：
#   · 「单任务超时」—— 核心没有"任务整体超时"这个概念，只有单次动作超时；
#   · 「单请求超时」—— 实际有 6 个各自独立的常量（2s/3s/5s/120s/600s…），
#     **一个下拉装不下**，且这些是各探测路径的内部细节、不是"一个全局限额"；
#   · 「重试次数」—— 扫描请求**根本不会重试**，没有读它的地方；
#   · 「请求间隔」—— 执行器里搜不到任何等待/间隔代码。
#   → 摆着它们等于告诉使用者"这里能配"，而背后没有东西去读。
#
# ★ **「默认速率上限」在第四批从"撤掉"变回"真控件"**（名字也改准成「全平台速率上限」）：
#   第三批撤它的依据是"核心启动时建的限速器建完就被丢弃（`_ = limiter`），
#   全项目没有任何速率控制"—— 那条**当时是实测事实**；第四批把限速**真的接上了**
#   （唯一等待入口 `limitWait` / 唯一请求入口 `doHTTP(With)`，覆盖全部内置扫描出站），
#   所以它不再是假入口，回到界面上。**这是"机制建成 → 开关加回来"的正常回流**，
#   不是把撤掉的东西偷偷摆回去。
#
# 另外 **撤掉了两个组的副标题**：原写「可被项目级配置覆盖」「速率最终受出站上限约束」——
#   实测核心与迁移里**没有"项目级参数"这个概念**，`outbound` 包**也不做任何限速**，
#   两句都是设计稿措辞、没有实现支撑（同一族的假承诺，见 `scan_view.py` 顶部提示条）。
#
# 接真过的两项：**「默认协议」**（第二/三批：机制**存在**，只是顺序写死在执行器里）、
#   **「全平台速率上限」**（第四批：机制**当时不存在**，本批把它建起来并接进执行链）。
SCAN_GROUPS: list[dict[str, Any]] = [
    {
        # ⚠️ 组名 2026-10-13 第三批改准：原先叫「并发」（更早叫「并发与超时」）——
        #    本批撤掉「默认并发数」后，本组只剩说明，所以改用组级说明
        #    （同 `LOG_GROUPS` 的形态），组名也扩成覆盖它实际讲的那几项。
        #
        # ★ 2026-10-13 **第四批：限速接真 —— 本组从"整组只有说明"变回"有真控件"**。
        #    「全平台速率上限」不再是假入口：核心侧已把限速接进全部内置扫描出站
        #    （唯一等待入口 `limitWait` / 唯一请求入口 `doHTTP(With)`），
        #    改完**真的会生效**（重启核心后）。所以本组去掉了组级 `notice`，
        #    改成"一个真控件 + 两条如实说明"—— 说明部分保留，是因为
        #    **其余几项仍然没有机制**，且限速**盖不到全部**（见下面第二条）。
        "title": "扫描行为",
        "icon": "activity",
        # ⚠️ 组名沿革：2026-10-13 第三批曾因「默认并发数」是假入口而撤掉它、
        #    组名也从「并发」改准；★ 2026-10-25（扫描参数批）并发档位与拨号超时
        #    **机制建成回流**成真控件（同「全平台速率上限」第四批的回流规矩），
        #    剩下没做的（间隔 / 重试 / 其余超时）在组尾 notice 里如实划界。
        "items": [
            {"label": "全平台速率上限", "kind": "text",
             "core_key": core_settings.KEY_RATE_GLOBAL,
             # ⚠️ read 值与 key 走 `core_settings`（**唯一出处**），这里**不写死 value**：
             #    写死就是第二份定义（核心换了默认值 / 使用者改过之后，界面还显示旧的那个）。
             "description": f"整机对外请求的速率上限（**每秒最多几次**）；"
                            f"填 **{core_settings.RATE_OFF}** = 关闭限速、完全不限制。"
                            f"实现口径：**超出即排队等待，不是丢弃**（不会因此扫不到东西）。"
                            f"{core_settings.RESTART_NOTICE}"},
            # ⚠️ 覆盖范围的如实说明 —— 缺了它，使用者会以为"平台全都被限住了"。
            #    实测口径见 `docs/development/系统设置_扫描限速接真_方案_V1.0.md` §一。
            {"kind": "notice",
             "description": "⚠️ 限速目前**只作用于内置扫描**（端口扫描 / HTTP 探测 / 指纹识别 / "
                            "目录发现 / 漏洞扫描 / HTTP 请求）。**限不到的两类**："
                            "①「子域名收集 / DNS 记录查询 / IP 存活探测」走域名解析与 ping，"
                            "本批**未纳入**；②**外挂工具**（nmap / nuclei / subfinder / httpx）"
                            "由它们自己拉起进程发包，平台**管不住**（给外挂工具限速属后续批次）。"},
            # ⚠️ 改造前"完全不限速"这件事必须说 —— 否则"接上限速后变慢"看起来像性能退化。
            {"kind": "notice",
             "description": "**改造前平台完全不限速**，所以接上这一项之后，"
                            "凡「目标响应极快」的场景（回环地址 / 本机服务 / 大批端口立刻拒连）"
                            "**扫描会比以前慢** —— 这是刻意的（保护被扫方）。要完全恢复原状，"
                            f"把它填 **{core_settings.RATE_OFF}**。"},
            # ★ 2026-10-25（扫描参数批）：并发档位接真 —— 机制本来就是"一个带缓冲
            #    channel 当额度"（端口 / IP 存活 / 子域名 / 目录发现四处共用），
            #    本批把它从写死常量变成出厂默认可配（档位白名单制，认不出回落默认）。
            {"label": "扫描并发档位", "kind": "select",
             "core_key": core_settings.KEY_CONCURRENCY,
             "description": "端口扫描 / IP 存活 / 子域名收集 / 目录发现四类扫描"
                            "**同时探测的数量**。它与「全平台速率上限」是**两道独立的闸**："
                            "这里管「同时几个」，限速管「每秒最多几次」—— "
                            "调大并发**不会**被限速自动压住，反之亦然。"
                            f"{core_settings.RESTART_NOTICE}"},
            # ★ 2026-10-25（扫描参数批）：只把端口扫描的拨号超时档位化 ——
            #    它直接决定"扫慢速内网设备会不会大面积误报成『过滤』"；
            #    其余超时（HTTP 探测 / DNS / 服务识别横幅等）各有专业理由，仍内置。
            {"label": "拨号超时", "kind": "select",
             "core_key": core_settings.KEY_DIAL_TIMEOUT,
             "description": "端口扫描对单个端口**建立 TCP 连接的等待上限**（只管端口扫描的拨号）。"
                            "超时按「无响应（过滤）」记录，**不算扫描失败**；扫慢速内网"
                            "大量误报「过滤」时选「慢速网络」。"
                            "其余超时（HTTP 探测 5 秒 / 域名解析 3 秒等）仍是内置固定值。"
                            f"{core_settings.RESTART_NOTICE}"},
            # ⚠️ 如实边界（2026-10-25 收口改写）：「请求间隔」与「重试」是**决定不做**，
            #    不是漏做 —— 间隔由速率上限承担（再摆一个就是同一件事两个入口）；
            #    重试属调度器批次挂账，且服务识别"每端口只读一次横幅"是写明的刻意边界。
            {"kind": "notice",
             "description": "如实边界：**请求间隔不另设**（「全平台速率上限」管的就是每秒几次）；"
                            "**任务失败后不会自动重试**（重试调度属后续的调度器批次；"
                            "服务识别对每个端口只读一次横幅，也是刻意的——重试会把"
                            "「这个端口话少」拖成「每个端口都要等满超时」）。"
                            "服务识别并发（32）与工作流节点并发（4）是各自的独立机制，"
                            "不跟着这里的档位走。"},
        ],
    },
    {
        "title": "扫描范围",
        "icon": "gauge",
        "items": [
            # ⚠️ 2026-10-15 改准：原值写的是**内部工具代号** `port_scan_full` ——
            #    那是落库/调度用的名字，不该出现在给人看的设置页上
            #    （本项目规矩：工具代号要翻人话，见 `mapping.TOOL_NAME`）。
            #    这一格的标签已经叫「全端口扫描」了，值再重复一遍没有意义，
            #    所以只留"它是个独立工具、默认禁用"这两件使用者要知道的事。
            {"label": "全端口扫描", "kind": "readonly",
             "value": "独立工具 · 默认禁用",
             "description": "全端口扫描拆为独立工具（不在本页配置），默认禁用；"
                            "用时与流量远高于常用端口扫描"},
            # ★ 2026-10-25（扫描参数批）：默认端口范围接真 —— 任务不填端口时的
            #    兜底端口集从写死五个变成可配（语法与任务创建框同一门，
            #    共享解析器见 `core_settings.parse_ports_spec`）。
            {"label": "默认端口范围", "kind": "text",
             "core_key": core_settings.KEY_PORTS_DEFAULT,
             "description": "任务**不填端口**时扫描的端口集；逗号分隔，支持 a-b 范围"
                            "（如 22,80,443,8000-8100）。任务里显式填了端口时**以任务为准**。"
                            f"{core_settings.RESTART_NOTICE}"},
            {"kind": "notice",
             "description": "「常用端口 Top 100 / Top 1000」这类**预设档位**没有实现"
                            "（默认值就是上面那一份自定义清单）。"
                            "HTTP 类工具（探测 / 指纹 / 目录发现）**不按这份清单**——"
                            "它们按协议用 443 或 80；全端口是旁边的独立工具（默认禁用）。"},
        ],
    },
    {
        "title": "请求特征",
        "icon": "globe",
        "subtitle": "让扫描流量在目标侧可识别、可回溯",
        "items": [
            # ⚠️ `core_key` 项（★ 2026-10-13「默认 User-Agent」第一批）：
            #    它存**核心 `settings` 表**（不是客户端偏好，别与上面 `pref` 项混），
            #    键名与出厂默认值的唯一出处 = `app/core/core_settings.py`
            #    → 所以这里**不写死 `value`**（写死就是第二份定义：
            #      核心换了默认值 / 使用者改过之后，界面还显示旧的那个）。
            #    出厂默认值由渲染层从 `core_settings.default_of(key)` 取。
            #    ⚠️ **改了要重启核心才生效** —— 读方只在核心启动装配处读一次
            #      （`cmd/sagept-core/main.go` → `executor.Deps.UserAgent`）。
            {"label": "默认 User-Agent", "kind": "text",
             "core_key": core_settings.KEY_USER_AGENT,
             "description": f"扫描请求使用的 User-Agent；{core_settings.RESTART_NOTICE}"},
            {"label": "HTTP 重定向", "kind": "readonly",
             "value": "不跟随跳转（停在第一跳）",
             # ⚠️ 2026-10-15 改准：原写「由平台逐跳校验」+「避免绕过出站白名单」，
             #    两句都**没有实现支撑**：
             #      · 核心不"逐跳校验" —— `CheckRedirect` 直接回 `ErrUseLastResponse`
             #        （`executor/webclient.go`），**停在第一跳**，3xx 本身就是
             #        探测要记录的结果；
             #      · 「出站白名单」已整体删除（见通知组那一段的说明）。
             #    真正兜住"发错地址"的是**任务授权集**（只许拨本任务声明的目标与端口）。
             "description": "所有工具禁止内部重定向；3xx 本身就是探测要记录的结果。"
                            "兜住「发错地址」的是任务授权集 —— "
                            "只允许拨本任务声明的目标与端口"},
            # ⚠️ 同为 `core_key` 项（★ 2026-10-13 第二批）—— 与上面那条同一条路，
            #    同样**不写死 options / value**：可选值与出厂默认的唯一出处都是
            #    `app/core/core_settings.py`（`PROTOCOL_CHOICES` / `DEFAULT_PROTOCOL`）。
            {"label": "默认协议", "kind": "select",
             "core_key": core_settings.KEY_PROTOCOL,
             "description": f"HTTP 类探测的协议尝试顺序；{core_settings.RESTART_NOTICE}"},
        ],
    },
]


# ⚠️ **日志两类设置整体撤下**（2026-10-13，所有者裁定「先撤下来，改成一段说明」）——
#
# 为什么撤：这两组**连读取方都不存在**，不是"设置没接上"，是"功能还没建"：
#   · 全项目**没有日志系统** —— `core/` 无日志库、`app/core/` 无日志模块、
#     `ai/` 无 `logging`；而且 **`logs/` 目录不存在、全仓没有一个应用日志文件**；
#   · 也就是说：**就算把值存进核心的 `settings` 表，也没有任何东西会去读它**。
#
# → 按本项目「没实现的东西不摆出来」「不做假入口」的规矩（先例：死掉的「重建向量索引」按钮），
#   这里**不再摆成能点的开关**（那会让人以为"这里能配"），改为**如实说明 + 保留规划可见性**。
#
# ⚠️ 将来日志系统落地时：把 `items` 加回来、去掉 `notice` 即可（结构就是为此留的，
#    渲染分支见 `app/ui/pages/settings/common.py::_group_card`）。
LOG_GROUPS: list[dict[str, Any]] = [
    {
        "title": "日志级别",
        "icon": "info",
        # ★ 2026-10-23（T3）：这一组从「说明型」**改回控件型** —— 机制建好了，
        #   开关就该回来（与「全平台速率上限」第四批的回流同一条规矩：
        #   机制建成 → 开关加回来，不是把撤掉的东西偷偷摆回去）。
        #
        # ⚠️ 三条的**生效时机不一样，而且是结构决定的**，不许含糊成一句"改完生效"：
        #   · 核心 / AI → 存核心 `settings`，改完**重启核心**；
        #   · 界面 → 存客户端偏好，改完**立刻**（它就自己写自己，没有另一侧要重启）。
        "subtitle": "核心与 AI：重启核心生效 · 界面：立刻生效",
        "items": [
            {"label": "核心", "kind": "select",
             "core_key": core_settings.KEY_LOG_CORE_LEVEL,
             "description": "记核心的启动过程、审计自愈、迁移、执行器与 AI 子进程的关键动作。"
                            f"选「警告及以上」后，启动过程不再逐条写。{core_settings.RESTART_NOTICE}"},
            {"label": "AI 层", "kind": "select",
             "core_key": core_settings.KEY_LOG_AI_LEVEL,
             # ⚠️ 这句必须说清"AI 不认识设置表"这件事：使用者改了之后如果
             #    只重启 AI（比如让它崩溃自愈），是**不会**换级别的。
             "description": "记 AI 进程的模型加载、检索与建索引。"
                            "级别由核心在**拉起 AI 时**传入，所以只重启 AI 不会换级别，"
                            f"要重启整个核心。{core_settings.RESTART_NOTICE}"},
            {"label": "界面", "kind": "select",
             "pref": "log_app_level",
             "description": "记界面启动、后端连接结果、未捕获异常的堆栈。"
                            "改完**立刻生效**，不用重启任何东西"},
            # ⚠️ 这一段是"剩下没做的"，必须留着 —— 少了它，使用者会以为
            #    轮转与保留也能在上面的下拉里调。
            {"kind": "notice",
             "description": "**轮转与保留仍是固定值**：按天切分、单文件超 **50 MB** 再切、"
                            "保留最近 **7 天**。这三项**暂不提供**设置 —— "
                            "要它们可配，得先把「谁读它」接上（当前是写死的默认值），"
                            "否则又是一个点了不生效的开关。"},
            # ⚠️ 为什么没有「调试」档 —— 不写清楚会被当成漏做。
            {"kind": "notice",
             "description": "⚠️ **没有「调试」档**：核心与 AI 目前**都没有调试级日志点**"
                            "（各 0 处），选了它日志不会多一个字 —— 那是个假开关。"
                            "要开调试档得先补两端的调试日志点（连带要定"
                            "「调试日志里能不能带目标地址 / 请求原文」），属单独立项。"},
        ],
    },
]


LOG_DIR = "logs/"


# 日志的「组件」**产品定义**（★ 2026-10-23）。
#
# ⚠️ `key` 与核心上报的 `LogFileInfo.component` **必须一一对应** ——
#    核心的代号就是 `logs/` 下的目录名（`core` / `ai` / `app`），
#    两边对不上时界面只能显示裸代号（与 `DATA_RESOURCES` 同一条处置，
#    那边有跨语言静态断言守着；本表先由 T2 的人工验收对照）。
#
# 为什么只有三类，不是设计稿原来写的五类：
#   物理上只有三个进程在写日志 —— 界面（PyQt）、核心（Go）、AI（Python）。
#   原方案的「RAG」「MCP」是**进程内的模块**，没有独立文件；
#   「Tool」「Workflow」是**任务维度**的日志，已经在 `task_logs` 表里、
#   入口在任务详情。给它们单列一个级别，等于让使用者以为能单独调，实际调不到。
LOG_COMPONENTS: list[dict[str, str]] = [
    {"key": "core", "name": "核心"},
    {"key": "ai", "name": "AI 层"},
    {"key": "app", "name": "界面"},
]


# 「三库一目录」的**产品定义**（★ C-45，2026-10-13 接真）。
#
# 分工 —— 照全平台"**核心给事实、界面做翻译**"的同一条边界：
#   · 本表提供 **代号 → 中文名 / 技术形态 / 图标 / 色调 / 职责说明 / 配额策略**；
#   · **占用字节数与自身可用性由核心实测**（`SystemService.GetStorageUsage`，
#     量的是 `data/` 下的真实目录），取数层按 `key` 合并进来；
#   · ⚠️ **本表不许写任何占用数字**（`size` / `usage` / `status`）——
#     那正是 2026-10-12 撤掉的那批写死的假数据（142 MB · 418 MB · 2.4 GB …）。
#     这里再加回去，就是让假数据回流。
#
# ⚠️ `quota_bytes` 是**产品定义的上限策略**，不是实测值。
#    设计 V6.2 §7.7.2「容量与归档」只写了「磁盘配额 | 监控 `data/` 目录大小，
#    超阈值告警」，**没定阈值** —— 所以这组数字由所有者拍板（★ C-45），
#    界面必须标明它是"上限策略"，不许让它看起来像量出来的。
#    现状**不做超限告警 / 阻断**（那要后台任务），这里只用来画占用比例条。
#
# 口径：十进制（1 GB = 1_000_000_000 字节），与界面显示口径一致 ——
# 不用 GiB（先例见 `app/ui/pages/knowledge/settings_view.py` 的注释）。
_GB: int = 1_000_000_000

DATA_RESOURCES: list[dict[str, Any]] = [
    {"key": "business", "name": "业务库", "tech": "SQLite（WAL）",
     "icon": "database", "tone": "primary", "quota_bytes": 2 * _GB,
     "note": "项目 / 资产 / 漏洞 / 任务 / 技能 / 配置。只经 Go Core 单写者写入，"
             "界面层与 Python 层都不直接访问。"},
    {"key": "audit", "name": "审计链", "tech": "SQLite（独立库）",
     "icon": "shield-check", "tone": "success", "quota_bytes": 1 * _GB,
     "note": "只追加、不修改、不删除。与业务库物理隔离，业务回滚不影响审计链。"},
    {"key": "vector", "name": "向量库", "tech": "ChromaDB",
     "icon": "layers", "tone": "cyan", "quota_bytes": 1 * _GB,
     "note": "由 Python 层独占访问；GUI 与 Go Core 均不直接读写。"},
    {"key": "files", "name": "文件目录", "tech": "文件系统",
     "icon": "folder", "tone": "info", "quota_bytes": 10 * _GB,
     "note": "报告 / 证据报文 / 上传文档 / 导出文件 / 模型缓存。证据按漏洞编号归档。"},
]


# 「备份与恢复」的产品口径（★ 2026-10-25 接真；同日二批改准覆盖面表述）。
# 含什么、不含什么**必须写明** —— 不让"备份"这个词看起来比实际覆盖面大；
# 这句是文案（产品定义），所以归 specs，不写在取数层或视图里。
# ⚠️ "业务库"是一整个 SQLite 文件（VACUUM INTO 快照），工作流 / 技能 / POC /
#    智能体 / AI 会话 / 知识库文档与切片 / 配置与密钥**全都在里面** ——
#    早先只写"含业务库+审计链"让人以为工作流不在包里（2026-10-25 二批改准）。
BACKUP_CONTENT_NOTE: str = (
    "含业务库全部内容（项目 / 资产 / 漏洞 / 任务 / 工作流 / 技能 / POC / "
    "智能体 / AI 会话 / 知识库文档与切片 / 配置与 API 密钥）+ 审计链 + "
    "审计密钥（恢复必需）；不含向量库（可由文档重建）与报告 / 证据等大文件。"
)


# ⚠️ **数据保留策略部分回流**（2026-10-25「定时维护」批）：
#
# 机制建成了一半 —— 核心有了定时维护任务（自动定时备份 / 运行时临时产物
# 清理，开关在「基础设置 → 自动维护」），所以那一半的设置**回流成真控件**；
# **任务历史 / 证据报文 / 报告文件的保留时长仍未建设**（删它们牵涉关联数据
# 与合规边界，单独立项）—— 这一组改成"指路 + 如实划界"，不再全量说
# "尚未开始建设"（那是过期话：自动备份与临时清理已经建成了）。
#
# ⚠️ 审计链永远不在任何清理范围内 —— 只追加、不修改、不删除，合规留痕硬要求。
RETENTION_GROUPS: list[dict[str, Any]] = [
    {
        "title": "数据保留策略",
        "icon": "info",
        "subtitle": "自动维护已建成一半，其余仍未开始建设",
        "notice": (
            "**已建成**：自动定时备份与临时产物清理 —— 开关在"
            "「基础设置 → 自动维护」（每 24 小时一轮，改完下一轮生效）。\n\n"
            "**仍未开始建设**：任务历史 / 证据报文 / 报告文件的保留时长与"
            "自动清理 —— 清它们牵涉关联数据与合规边界，单独立项。\n\n"
            "⚠️ **审计链永远不在清理范围内** —— 它只追加、不修改、不删除，"
            "这是合规留痕的硬要求（与「恢复出厂」不碰审计链是同一条规矩）。"
        ),
    },
]


# ⚠️ **版本号一律现读，绝不写死**（★ 2026-10-15「关于页版本表接真」批）。
#
# 来龙去脉（这一段是**已撤销**的旧口径，留着防复开）：
#   · 2026-09-20（T-01，诚实性裁定）：当时 `ai/` 目录**实际只有一份 README**，
#     而关于页的版本表在 Banner **上面**，扫一眼表格的人先看到 "v0.9.0" 会以为
#     AI 层已经有了 → 于是给「Python AI 层 / RAG 管线 / ChromaDB」三行各加
#     「（未接入）」，并配了一条**反向**断言（要求这三行**必须**带标记）。
#   · 2026-10-13：**前提已经不成立** —— AI 层于 2026-09-24~27 十一批 +
#     10-03 向量批落地。三行标记因此**全部撤掉**，那条反向断言同步反转。
#   · 2026-10-15（本批）：**发现整张表本身就是编的** —— 实测核心是
#     `0.1.0-phase0`（侧栏就写着它）而这里写 `v0.9.0`；ChromaDB 实际 1.5.9
#     而这里写 `0.5.5`；SQLite 实际 3.53.1 而写 `3.45.1`；Qt 实际 6.11 而写 6.8。
#     **同一屏两个版本号**，而这一页正是给交付 / 合规看的那一页。
#   · ⚠️ **教训**：上一批只把「（未接入）」这个**状态词**清掉了，却没人去核
#     **数字本身**对不对 —— 清掉"过期话"不等于"数字是真的"。
#     所以现在 `version_from` 只声明**来源**（`app/core/versions.py`），
#     由渲染层现读；**本文件里不许再出现任何版本号字面量**（有静态断言盯着）。
#
# `version_from` 的三种取值：
#   · `versions.SOURCE_*`   —— 现读本机（或核心）；
#   · `versions.FOLLOWS_CLIENT`  —— **本来就没有独立版本号**（与客户端同一仓库同一份发布）；
#   · `versions.INSTALLED_LOCALLY` —— 外挂工具，由使用者自己装，平台量不到。
# 后两者**不是**"读不到"，不许显示成 `—`（那会被读成"坏了 / 查不到"）。
ABOUT_VERSIONS: list[dict[str, str]] = [
    {"name": "SagePT 客户端", "version_from": versions.SOURCE_APP,
     "note": "PyQt6 桌面客户端（本仓库）"},
    {"name": "Go Engine", "version_from": versions.SOURCE_CORE,
     "note": "安全执行核心：任务调度 / 工具登记校验 / 扫描执行"},
    {"name": "Python AI 层", "version_from": versions.FOLLOWS_CLIENT,
     "note": "AI / RAG 智能层：模型调用、检索、Agent 编排"},
    {"name": "RAG 管线", "version_from": versions.FOLLOWS_CLIENT,
     "note": "Embedding + 向量检索 + BM25 + RRF 融合"},
    {"name": "ChromaDB", "version_from": versions.SOURCE_CHROMADB,
     "note": "向量库（Python 层独占访问）"},
    {"name": "SQLite", "version_from": versions.SOURCE_SQLITE,
     "note": "业务库 + 审计库（WAL 模式）"},
    {"name": "PyQt6 / Qt", "version_from": versions.SOURCE_PYQT_QT,
     "note": "界面框架"},
]


# ⚠️ **这张表也必须现读**（★ 2026-10-15 同批）。旧版写死的 11 行里有三类错：
#   · **版本全过期**：ChromaDB `0.5.5`（实际 1.5.9）· SQLite `3.45.1`（实际 3.53.1）
#     · Qt `6.8`（实际 6.11）；
#   · **列了根本不存在的依赖**：`sentence-transformers 3.0.1` —— 本机**没装**，
#     也不在 `requirements.txt` 里（向量批改用了 `onnxruntime`）；
#   · **列了平台不用的外部工具**：`ffuf`（目录发现是核心自实现的「内置 dirscan」）
#     与 `dnsx`（DNS 记录是「内置 dnsx」，Go 自己解析）—— 两者都**不在**核心的
#     外部工具白名单 `tools.ExternalKinds` 里（白名单只有 subfinder / httpx /
#     nmap / nuclei），平台**从不调用**这两个二进制。
#   · 反过来**漏了真依赖**：grpcio / onnxruntime / numpy / huggingface-hub
#     （四个都在 `requirements.txt` 里）。
#
# ⚠️ `version_from` 是**唯一出处**：本文件不许写版本号字面量。
#   外部安全工具用 `INSTALLED_LOCALLY` —— 它们由使用者自行安装，
#   平台量不到、也不该替它报一个版本（旧版那些 `v3.3.5` / `7.95` 都是编的）。
#
# ⚠️ **加一行之前先问**：它是本产品真的依赖，还是"顺手抄进来的"？
#    有静态断言盯着"每一条都必须落在 `requirements.txt` 或 `tools.ExternalKinds` 里"。
OPEN_SOURCE: list[dict[str, str]] = [
    {"name": "PyQt6", "version_from": versions.SOURCE_PYQT,
     "license": "GPL v3 / 商业双授权", "usage": "桌面界面框架"},
    {"name": "Qt", "version_from": versions.SOURCE_QT,
     "license": "LGPL v3 / 商业双授权", "usage": "底层图形与控件"},
    {"name": "SQLite", "version_from": versions.SOURCE_SQLITE,
     "license": "Public Domain", "usage": "业务库与审计库"},
    {"name": "grpcio", "version_from": versions.SOURCE_GRPCIO,
     "license": "Apache-2.0", "usage": "界面与核心之间的本机通信"},
    {"name": "httpx（Python 库）", "version_from": versions.SOURCE_HTTPX,
     "license": "BSD-3-Clause", "usage": "AI 层调用模型服务（出网唯一出口）"},
    {"name": "markdown-it-py", "version_from": versions.SOURCE_MARKDOWN_IT,
     "license": "MIT", "usage": "AI 回复的 Markdown 结构解析（表格 / 代码围栏 / 列表）"},
    {"name": "ChromaDB", "version_from": versions.SOURCE_CHROMADB,
     "license": "Apache-2.0", "usage": "向量存储与检索（Python 层独占）"},
    {"name": "ONNX Runtime", "version_from": versions.SOURCE_ONNXRUNTIME,
     "license": "MIT", "usage": "本地推理运行时（跑 BAAI/bge-m3 INT8）"},
    {"name": "NumPy", "version_from": versions.SOURCE_NUMPY,
     "license": "BSD-3-Clause", "usage": "数值计算（推理输入输出）"},
    {"name": "Hugging Face Hub", "version_from": versions.SOURCE_HF_HUB,
     "license": "Apache-2.0", "usage": "模型下载与逐文件校验"},
    {"name": "nmap", "version_from": versions.INSTALLED_LOCALLY,
     "license": "NPSL / GPLv2", "usage": "端口与服务识别（外挂工具，需自行安装）"},
    {"name": "nuclei", "version_from": versions.INSTALLED_LOCALLY,
     "license": "MIT", "usage": "声明式 POC 漏洞检测（外挂工具，需自行安装）"},
    {"name": "httpx（外挂工具）", "version_from": versions.INSTALLED_LOCALLY,
     "license": "MIT", "usage": "HTTP 探测（外挂工具，需自行安装）"},
    {"name": "subfinder", "version_from": versions.INSTALLED_LOCALLY,
     "license": "MIT", "usage": "子域名枚举（外挂工具，需自行安装）"},
]


# ⚠️ `target` 一律是**项目根目录下的相对路径**，点击时由 `about_view.py` 实时解析 ——
#    不写绝对路径（应用可能从任意位置启动；家目录也不许上界面，见 `exporter.display_path`）。
#    **加一条之前先确认文件真实存在**：关于页是"点了必须真有反应"的地方。
#
# 来龙去脉（2026-10-13 修，旧口径别复开）：
#   · 原四条链接的目标**实测全部不存在** —— `SagePT_系统设计方案_V3.1.md` /
#     `SagePT_最新版完整功能架构与模块职责说明.md` /
#     `SagePT_设计方案_深度技术评审报告_R2.md` 逐个 `test -e` 均不存在，
#     且标签还挂着**过期版本号 V3.1**（现行真相源 = `docs/SagePT_系统总体设计方案_V6.2.md`）。
#   · 第 5 条「问题反馈」target 写的是 "—"（占位、没有目标）—— 平台尚未发布，
#     没有任何反馈通道，留着就是**死链**，一并撤掉（「检查更新」按钮也已同理由撤除，★ 2026-10-25）。
#   · 现在四条**全部指向本机真实存在的文件**，且点击真的打开（不再是弹"尚未实现"）。
ABOUT_LINKS: list[dict[str, str]] = [
    {"label": "项目说明", "icon": "book-open", "target": "README.md"},
    {"label": "使用说明书", "icon": "book-open", "target": "docs/SagePT_使用说明书_V1.0.md"},
    {"label": "0.2.0 更新说明", "icon": "file-text", "target": "docs/update_note/v0.2.0.md"},
    {"label": "文档目录", "icon": "folder", "target": "docs/README.md"},
]
