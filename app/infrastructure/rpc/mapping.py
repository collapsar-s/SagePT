"""把后台的枚举值和时间翻译成界面能显示的样子。

## 为什么必须单独一层，而不是散在各页面里

同一个"进行中"，项目列表、首页统计、筛选下拉框都要用。散着写的结果是：
某天后台把 `active` 改名了，改了 3 个地方漏掉 1 个 —— 那 1 处就会显示英文 `active`，
而且**不报错**。集中一处，改一次全对。

## 翻译的两条原则

1. **只翻"已定稿"的取值。** 映射表里的每个来源都指向设计方案的某一节；
   没有定稿就没有这一行 —— 不确定的取值**原样透出**，不猜。
   猜错的代价比显示英文更大：显示 `interrupted` 至少能查出问题，
   显示成"已取消"就把"被中断"这条信息永久丢了。
2. **后台不认识的值不丢。** 未知值原样返回，界面照常显示。
"""

from __future__ import annotations

from datetime import datetime, timezone

from ...core import prefs

# ---------------------------------------------------------------------------
# 审计链状态
# ---------------------------------------------------------------------------
# 来源：`proto/core/v1/system.proto:28` 的 `audit_chain_state` 字段，取值**三态**：
#       VALID / KEY_MISMATCH / TAMPERED
#       （核心实现在 `core/internal/audit/verify.go` 的 `StateValid` / `StateKeyMismatch`
#       / `StateTampered` 三个常量）。
#
# ⚠️ **三态必须各给各的词，不许合并成一个"失败"** —— proto 注释与设计方案 §5.4.5
#    都写明了理由：三者该做的事完全不同，混成一态用户就无法正确处置。
#      VALID        什么都不用做；
#      KEY_MISMATCH 运维动作（密钥轮换了，要按新指纹重新锚定）；
#      TAMPERED     安全事故（立即导出取证并停用该链）。
#
# ⚠️ **2026-09-22 修准（E-4）**：这张表原先写的是 valid / degraded / broken ——
#    **两个死选项 + 两个没词**：`degraded` / `broken` 核心永远不发（没有任何地方
#    用得上），而 `key_mismatch` / `tampered` 查不到词 → **恰恰在审计链出事、
#    用户最需要看懂的时候，界面上显示的是英文原文**。
#    原先的测试只喂了 `valid`，异常态一条都没被守到，所以这个错一直没被抓住。
#
# 为什么单独收回这里：此前这张表**内联在 provider 里**，而且只认小写 ——
# 核心上报的是大写 `VALID`，于是界面上明晃晃写着「审计链VALID」，一直没人核对。
# 一处漏翻，用户看到的就是英文。
#
# **归一化大小写不算"猜未知值"**：这是同一枚举的书写差异，不是未定稿的取值。
# 归一小写后仍然查不到的值，照旧原样透出（与其它映射同一条原则）。
# ⚠️ 因此**表里的键必须全小写** —— `audit_chain_state()` 会先 `.lower()`，
#    写成 `KEY_MISMATCH` 这种大写键等于没写（查不到 → 原样透出英文）。
AUDIT_CHAIN_STATE: dict[str, str] = {
    "valid": "正常",
    "key_mismatch": "密钥不匹配",
    "tampered": "已遭篡改",
}


def audit_chain_state(value: str) -> str:
    """审计链状态：认得的翻中文，不认得的原样透出。"""
    return AUDIT_CHAIN_STATE.get((value or "").strip().lower(), value)


# ---------------------------------------------------------------------------
# 项目状态
# ---------------------------------------------------------------------------
# 来源：`proto/core/v1/project.proto` 的 `Project.status` 注释
#       preparing / active / paused / completed / archived
PROJECT_STATUS: dict[str, str] = {
    "preparing": "准备中",
    "active": "进行中",
    "paused": "暂停",
    "completed": "已完成",
    "archived": "已归档",
}

# ---------------------------------------------------------------------------
# 任务状态
# ---------------------------------------------------------------------------
# 来源：`migrations/sqlite/0004_tasks_business.sql` 的 status 注释 —— 后台有 9 态，
#       界面的状态枚举只有 6 个（`specs/tasks.py` 的 `TASK_STATUSES`），
#       因此必然有几态要合并。合并方式**必须与后台统计口径一致**，
#       否则会出现"列表里全是失败、统计数字却对不上"。
#
# 后台的合并口径见 `core/internal/server/dashboard.go` 的 `taskStatsFrom`：
#   pending + queued + paused → 等待中 / 已暂停
#   failed + interrupted → 失败
TASK_STATUS: dict[str, str] = {
    "pending": "等待中",
    "queued": "等待中",
    "running": "运行中",
    "finalizing": "结果待确认",
    "paused": "已暂停",
    "succeeded": "已完成",
    "failed": "失败",
    "cancelled": "已取消",
    # ★ 2026-10-25「任务调度与控制批」起 interrupted **真的可达**（启动清扫把
    # 上次没跑完的任务收成 interrupted），给它独立名字 —— 以前并入「失败」的
    # 理由是它不可达；可达了还合并，使用者就分不清"扫失败"与"核心重启打断过"。
    "interrupted": "已中断",
}

# ---------------------------------------------------------------------------
# 任务来源
# ---------------------------------------------------------------------------
# 来源：设计方案 §6.1.6「任务来源」，与
#       `app/infrastructure/providers/specs/tasks.py` 的 `SOURCE_ENUM` 同源。
#
# ⚠️ **本表必须覆盖核心 `ValidTaskSources` 的每一个值**（2026-10-17 起有守卫盯着：
#    `check_backend_ui.py` 的「跨语言契约」段会直读 Go 源码比对）。
#    漏一个的后果不是报错，而是界面把英文代号原样显示给使用者 ——
#    `mcp` 就这么漏了三批（B5 才发现，见下表这一行）。
TASK_SOURCE: dict[str, str] = {
    "ui": "人工",
    "ai": "AI 助手",
    "mcp": "MCP 客户端",
    "agent": "Agent",
    "workflow": "Workflow",
    "discovery": "信息探测",
    "vuln_verify": "漏洞验证",
    "scheduler": "定时任务",
}

#: 任务尝试的触发方式（tasks.trigger_kind）。
TASK_TRIGGER_KIND: dict[str, str] = {
    "initial": "首次提交",
    "manual_retry": "人工重试",
    "auto_retry": "自动重试",
    "re_execute": "重新执行",
}

#: 任务授权状态（与执行状态分开表达；tasks.authorization_state 的派生结果）。
TASK_AUTHORIZATION_STATE: dict[str, str] = {
    "unrecorded": "未记录授权依据",
    "allowed": "已授权",
    "approval_required": "待审批",
    "approved": "已批准待开始",
    "rejected": "审批已拒绝",
    "denied": "已阻断",
    "expired": "授权已过期",
    "revoked": "授权已撤销",
    "superseded": "授权已替代",
    "consumed": "已授权执行",
}

#: 列表徽标用的短标签；详情页继续使用 `TASK_AUTHORIZATION_STATE` 的完整文案。
TASK_AUTHORIZATION_SHORT: dict[str, str] = {
    "unrecorded": "未记录",
    "allowed": "已授权",
    "approval_required": "待审批",
    "approved": "已批准",
    "rejected": "已拒绝",
    "denied": "已阻断",
    "expired": "已过期",
    "revoked": "已撤销",
    "superseded": "已替代",
    "consumed": "已执行",
}

TASK_STOP_STATE: dict[str, str] = {
    "stop_requested": "已请求停止，待确认",
    "stop_confirmed": "已确认停止",
    "stop_unconfirmed": "无法确认停止",
}

APPROVAL_STATUS: dict[str, str] = {
    "pending": "待审批",
    "approved": "已批准",
    "rejected": "已拒绝",
    "expired": "已过期",
    "revoked": "已撤销",
    "consumed": "已使用",
}

BASELINE_STATUS: dict[str, str] = {
    "active": "生效中",
    "superseded": "已被替代",
    "revoked": "已撤销",
    "expired": "已过期",
}

AUTHORIZATION_DECISION: dict[str, str] = {
    "allowed": "允许",
    "denied": "拒绝",
    "approval_required": "需要审批",
}

AUTHORIZATION_ACTION: dict[str, str] = {
    "initial": "首次提交",
    "manual_retry": "人工重试",
    "auto_retry": "自动重试",
    "re_execute": "重新执行",
    "start": "开始执行",
}

PLAN_STATUS: dict[str, str] = {
    "draft": "草稿",
    "pending_approval": "待审批",
    "approved": "已批准",
    "rejected": "已拒绝",
    "superseded": "已被替代",
    "revoked": "已撤销",
    "expired": "已过期",
}

PLAN_REVIEW_ACTION: dict[str, str] = {
    "submitted": "提交审批",
    "approved": "批准",
    "rejected": "拒绝",
    "revoked": "撤销",
    "expired": "到期",
    "superseded": "被新版本替代",
}


def task_trigger_kind(value: str) -> str:
    """尝试触发方式：认得的翻中文，历史空值明确显示“历史尝试”。"""
    if not value:
        return "历史尝试"
    return TASK_TRIGGER_KIND.get(value, value)


def task_authorization_state(value: str) -> str:
    if not value:
        return "未记录授权依据"
    return TASK_AUTHORIZATION_STATE.get(value, value)


def task_authorization_short(value: str) -> str:
    """任务列表紧凑徽标文案；未知代号原样透出，不猜。"""
    if not value:
        return "未记录"
    return TASK_AUTHORIZATION_SHORT.get(
        value, TASK_AUTHORIZATION_STATE.get(value, value)
    )


def plan_status(value: str) -> str:
    return PLAN_STATUS.get(value, value)


def plan_review_action(value: str) -> str:
    return PLAN_REVIEW_ACTION.get(value, value)


def task_stop_state(value: str) -> str:
    return TASK_STOP_STATE.get(value, value)


def approval_status(value: str) -> str:
    return APPROVAL_STATUS.get(value, value)


def baseline_status(value: str) -> str:
    return BASELINE_STATUS.get(value, value)


def authorization_decision(value: str) -> str:
    return AUTHORIZATION_DECISION.get(value, value)


def authorization_action(value: str) -> str:
    return AUTHORIZATION_ACTION.get(value, value)

# ---------------------------------------------------------------------------
# 任务类型
# ---------------------------------------------------------------------------
# 来源：界面侧的中文类型名（`app/infrastructure/providers/specs/tasks.py` 的
#       `TASK_TYPES`）配一份落库代号。**中文名是早就定稿的清单，本表只是给它们配代号。**
#
# ⚠️ **本表是"读法表"，不是"可选清单"**（2026-09-21 裁定 C-36 起）：它比
#    `TASK_TYPES` **多一个 `retest`（复测）** —— 那个产品环节已按 C-35 撤销、
#    界面也不再提供，但**代号留着**：这是把库里数据显示成中文的唯一出路，
#    删掉会让万一存在的历史行显示成生代号 `retest`。
#    **界面能提供哪些**看下面的 `TASK_TYPE_NAMES`，两条别混。
#
# 约定与「任务来源」保持一致：小写英文 + 下划线，界面一律显示中文名。
#
# ⚠️ 两条别踩：
#   1. `port_scan` 是命令行的默认取值，**已经在用**，不能改名（否则已有数据对不上）；
#   2. 设计方案里还有一批英文码（`fingerprint` / `dir_scan` / `js_extract` …），
#      那些是**工具**不是任务类型，两套不要混用。
TASK_TYPE: dict[str, str] = {
    "recon": "信息探测",
    "port_scan": "端口扫描",
    "vuln_scan": "漏洞扫描",
    "poc_verify": "POC 验证",
    "retest": "复测",
    "report_gen": "报告生成",
    "config_audit": "配置审计",
    "weak_pass": "弱口令检测",
}
#: 产品环节已撤销、**界面不再提供**的任务类型代号（裁定 C-36）。
#: 见上面 `TASK_TYPE` 的说明：代号保留是为了读旧数据，不是为了让界面再提供一次。
_RETIRED_TASK_TYPE_CODES: frozenset[str] = frozenset({"retest"})

#: 界面新建成任务时，类型下拉里可选的显示名（顺序沿用 `TASK_TYPE` 的定义顺序）。
#: ⚠️ **不含「复测」** —— 见 `_RETIRED_TASK_TYPE_CODES`。
TASK_TYPE_NAMES: list[str] = [
    name for code, name in TASK_TYPE.items() if code not in _RETIRED_TASK_TYPE_CODES
]

# ---------------------------------------------------------------------------
# 漏洞严重程度
# ---------------------------------------------------------------------------
# 来源：`app/infrastructure/providers/specs/vulns.py` 的 `SEVERITY_KEY`（定稿）。
#       这里存反向对照（代号 → 显示名），与其它枚举同方向；反向表用于提交表单时换码。
VULN_SEVERITY: dict[str, str] = {
    "critical": "严重",
    "high": "高危",
    "medium": "中危",
    "low": "低危",
    "info": "信息",
}

# ---------------------------------------------------------------------------
# 漏洞状态
# ---------------------------------------------------------------------------
# 来源：唯一出处是 `proto/core/v1/vuln.proto` 的文件头（五态对照表）——
#       它就是裁定 **C-10** 要求的那张"映射表"，2026-09-20 由 **C-34** 补记落地。
#       ⚠️ `evidence_ok` 必须保留：它是"证据门槛"的载体（§6.2.5）。
# ⚠️ 2026-09-20 所有者裁定 **C-35**：去掉「修复」「复测」两个环节 → 九态减到五态。
#       已作废的代号**不许回流**（静态断言守着）：
#         · V6.0 派生物（C-34）：`pending_confirmation` / `pending_fix` / `fixed` /
#           `pending_retest` / `retested` / `false_positive`
#         · 随 C-35 删除：`remediating` / `remediated` / `retest_pending` / `reopened`
# 本表与 `core/internal/vulnerability/statemachine.go` 的状态常量、
# `specs/vulns.py` 的 `VULN_STATUSES` 三处必须逐字一致（有静态交叉断言）。
VULN_STATUS: dict[str, str] = {
    "discovered": "新发现",
    "evidence_ok": "待确认",
    "confirmed": "已确认",
    "false_pos": "误报",
    "closed": "已关闭",
}

# ---------------------------------------------------------------------------
# 时间
# ---------------------------------------------------------------------------
#: 列表里显示的日期时间格式。列宽 152px，容得下这个长度。
_TIME_FORMAT = "%Y-%m-%d %H:%M"


def parse_time(value: str) -> datetime | None:
    """解析后台给的 RFC 3339（UTC）时间；空值或解析失败返回 None。

    **解析失败不抛异常**：一条时间格式不对，不该让整页数据取不出来。
    返回 None 后界面显示空字符串（如实表现为"没有这个时间"）。
    """
    text = (value or "").strip()
    if not text:
        return None
    try:
        # Python 3.11+ 的 fromisoformat 能直接吃 "Z" 结尾的 UTC 时间
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _in_display_zone(parsed: datetime) -> datetime:
    """把解析好的时刻换算到**显示时区**（系统设置 → 基础设置 → 「时间显示」）。

    ⚠️ 默认是**本地时区**（`prefs.time_display_is_local()`），与改版前完全一致 ——
    界面一直显示本地时间，因为使用者看的是"我什么时候建的"，而不是
    "以协调世界时计是几点"。选「UTC（原始）」时才原样显示 UTC。

    ⚠️ 这一层**只影响显示**：落库与传输始终是 RFC 3339 / UTC（设计 §7.7）。
    """
    if prefs.time_display_is_local():
        return parsed.astimezone()
    return parsed.astimezone(timezone.utc)


def format_time(value: str) -> str:
    """RFC 3339（UTC）→ 按「时间显示」口径格式化 `YYYY-MM-DD HH:MM`。空值返回空串。

    界面默认显示**本地时间**而不是 UTC：使用者看的是"我什么时候建的"，
    而不是"以协调世界时计是几点"。
    """
    parsed = parse_time(value)
    if parsed is None:
        return ""
    return _in_display_zone(parsed).strftime(_TIME_FORMAT)


#: 执行日志每行前面显示的时刻。只到秒 —— 同一次执行的日志是同一批内按序发生的，
#: 再带上日期只会把每行撑长、把正文挤窄。
_CLOCK_FORMAT = "%H:%M:%S"


def format_clock(value: str) -> str:
    """RFC 3339（UTC）→ 按「时间显示」口径格式化 `HH:MM:SS`。空值或解析失败返回空串。

    与 `format_time` 同一原则（同一个显示时区、解析失败不抛异常），
    只是粒度到秒 —— 同一次执行的日志是同一批内按序发生的，再带日期会把正文挤窄。
    """
    parsed = parse_time(value)
    if parsed is None:
        return ""
    return _in_display_zone(parsed).strftime(_CLOCK_FORMAT)


def format_duration(started: str, finished: str) -> str:
    """起止时间 → 人话耗时。缺任一端时返回空串（**不返回 `0 秒`**）。

    为什么缺数据时不显示 `0 秒`：那看起来像"跑完了、几乎没花时间"，
    而实际是"还没开始 / 还没结束"。两者含义完全不同。
    """
    begin, end = parse_time(started), parse_time(finished)
    if begin is None or end is None:
        return ""
    seconds = int((end - begin).total_seconds())
    if seconds < 0:
        # 时间倒挂（时钟回拨 / 数据异常）：宁可不显示，也不显示一个负值
        return ""
    if seconds < 60:
        return f"{seconds} 秒"
    minutes, sec = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} 分 {sec} 秒" if sec else f"{minutes} 分"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时 {minutes} 分" if minutes else f"{hours} 小时"


def project_status(value: str) -> str:
    """项目状态：认得的翻中文，不认得的原样透出。"""
    return PROJECT_STATUS.get(value, value)


def task_status(value: str) -> str:
    """任务状态：认得的翻中文，不认得的原样透出。"""
    return TASK_STATUS.get(value, value)


def task_source(value: str) -> str:
    """任务来源：认得的翻中文，不认得的原样透出。"""
    return TASK_SOURCE.get(value, value)


def task_type(value: str) -> str:
    """任务类型：只翻已收录的代码，其余原样透出（见上方缺口说明）。"""
    return TASK_TYPE.get(value, value)


def vuln_severity(value: str) -> str:
    """漏洞严重程度：认得的翻中文，不认得的原样透出。"""
    return VULN_SEVERITY.get(value, value)


def vuln_status(value: str) -> str:
    """漏洞状态：认得的翻中文，不认得的原样透出。"""
    return VULN_STATUS.get(value, value)


# ---------------------------------------------------------------------------
# 资产状态
# ---------------------------------------------------------------------------
# 来源：资产入库第一批定案（2026-09-19）。台账的 state 只有 open / closed
#       两个落库值；界面显示名与 `specs/assets.py` 的 `ASSET_STATUS_TONE` 同源
#       （活跃=success / 不活跃=neutral）。「已下线 / 待确认」是手工操作语义，
#       第一批没有写入口，故不在此表 —— 出现时按"不认识的值原样透出"。
ASSET_STATE: dict[str, str] = {
    "open": "活跃",
    "closed": "不活跃",
}


def asset_state(value: str) -> str:
    """资产状态：认得的翻中文，不认得的原样透出。"""
    return ASSET_STATE.get(value, value)


# ---------------------------------------------------------------------------
# 资产变化类型
# ---------------------------------------------------------------------------
# 来源：资产变化批次定案（2026-09-19，migrations/sqlite/0009 注释）。
#       added / state_changed 是目前仅有的两个落库值；「属性变化 / 端口变化 /
#       已下线」是界面筛选里的产品预设，还没有产生来源（出现即原样透出）。
ASSET_CHANGE_TYPE: dict[str, str] = {
    "added": "首次发现",
    "state_changed": "状态变化",
}


def asset_change_type(value: str) -> str:
    """资产变化类型：认得的翻中文，不认得的原样透出。"""
    return ASSET_CHANGE_TYPE.get(value, value)


# ---------------------------------------------------------------------------
# 资产关系类型（落库代号 → 界面显示名）
# ---------------------------------------------------------------------------
# 来源：设计方案 V6.2 §6.2.4 的关系类型枚举 + 核心
#       `storage/asset_relations.go` 的 `Relation*` 常量（唯一出处）。
#
# ⚠️ **本批只落地其中 7 种** —— 设计枚举里的 `url_to_web` / `web_to_js` /
#    `js_to_api` 要「网站 / JS 文件 / API」节点，那些资产还没采集，**不是漏了**。
#    认不得的代号**原样透出**（与其它映射同一原则）：那样至少能看出
#    "后台有了新关系、界面还没跟上"。
ASSET_RELATION_TYPE: dict[str, str] = {
    "domain_to_ip": "域名 → IP",
    "ip_to_port": "IP → 端口",
    "port_to_service": "端口 → 服务",
    "domain_to_subdomain": "域名 → 子域名",
    "subdomain_to_technology": "子域名 → 技术指纹",
    "domain_to_cert": "域名 → 证书",
    "ip_to_cert": "IP → 证书",
}


def asset_relation_type(value: str) -> str:
    """资产关系类型：认得的翻中文，不认得的原样透出。"""
    return ASSET_RELATION_TYPE.get(value, value)


# ---------------------------------------------------------------------------
# 发现结果（端口产出走 scan_results，类型/入库状态见 api_provider 的合并逻辑）
# ---------------------------------------------------------------------------
# 来源：`migrations/sqlite/0010_findings_business.sql` 的注释定案 +
#       `specs/recon.py` 的 RESULT_TYPES / RESULT_STATE_TONE。
FINDING_TYPE: dict[str, str] = {
    "port": "端口",
    "subdomain": "子域名",
    "dns_record": "DNS 记录",
    "http_endpoint": "HTTP 端点",
    "host": "IP",
    "fingerprint": "指纹",
    "dir": "目录",
    # 证书（2026-10-08 证书批）：核心 `storage.FindingTypeCertificate`。
    # ⚠️ 与 `specs/recon.py` 的 RESULT_TYPES **必须成对**（那边有"证书"这一项，
    #    这边没有就会显示成英文代号 `certificate` —— 不报错，只是没人话）。
    "certificate": "证书",
    # 服务（2026-10-08 服务识别批）：核心 `storage.FindingTypeService`。
    # 同样与 RESULT_TYPES 成对（有单测钉住两边是同一套显示名）。
    "service": "服务",
}

FINDING_INGEST_STATE: dict[str, str] = {
    "pending": "待确认",
    "ingested": "已入库",
    "ignored": "已忽略",
}


def finding_type(value: str) -> str:
    """发现类型：认得的翻中文，不认得的原样透出。"""
    return FINDING_TYPE.get(value, value)


def finding_ingest_state(value: str) -> str:
    """发现入库状态：认得的翻中文，不认得的原样透出。"""
    return FINDING_INGEST_STATE.get(value, value)


# ---------------------------------------------------------------------------
# 工具（任务上落库的 tool 代号 → 显示名）
# ---------------------------------------------------------------------------
# 来源：`core/internal/tools`（工具注册表，唯一事实源）。这里是**镜像**：
#       登记新工具时两处要同步。未收录的值原样透出（与其它映射同一原则）。
# ⚠️ 2026-09-20 起核心多了 `ListBuiltinTools`（内置工具只读列表），
#    **内置工具那一页已经不需要这张镜像表了**（显示名由核心直接给）。
#    本表仍保留，是因为它还有另一个使用者：**任务列表** —— `tasks.tool` 只存
#    代号，而任务列表渲染时不该为每一行再打一次 RPC。
#    → 所以它现在服务的是"任务行"，不再是"工具页"。别把它当工具页的数据源。
TOOL_NAME: dict[str, str] = {
    "内置 httpreq": "HTTP / API 调用（内置）",
    "内置 portscan": "端口扫描（内置）",
    "port_scan_full": "全端口扫描",
    "内置 subdomain": "子域名收集（内置）",
    "内置 dnsx": "DNS 记录解析（内置）",
    "内置 httpx": "HTTP 探测（内置）",
    "内置 ipsweep": "IP 存活探测（内置）",
    "内置 fingerprint": "指纹识别（内置）",
    "内置 dirscan": "内容发现（内置）",
}

# ---------------------------------------------------------------------------
# 内置工具：核心的 kind 代号 → 界面「类别」列的中文名
# ---------------------------------------------------------------------------
# 来源：`core/internal/tools` 的 `Kind*` 常量（唯一事实源）。这里是**镜像**：
#       核心加新 kind 时两处要同步。未收录的值**原样透出**（与其它映射同一原则）
#       —— 不编一个中文名，也不留空白（留空白会被当成"没数据"）。
#
# ⚠️ 别与 `specs/tools.py` 的 `BUILTIN_TOOL_KINDS` 搞混，两者**故意不同**：
#   · 本表 = 核心**真的登记了**哪些 kind（7 个，每条都有真实工具）；
#   · `BUILTIN_TOOL_KINDS` = 筛选下拉的**产品预设选项**（12 个，含平台规划中、
#     但当前还没有实现的能力，如「漏洞检测」「弱口令检测」）。
#   → 选到那 5 个还没有实现的选项时，列表**如实返回空**（不猜、不兜底）。
#   中文名刻意与 `BUILTIN_TOOL_KINDS` 里的写法**逐字一致**，否则筛选会筛不出来。
BUILTIN_KIND_NAME: dict[str, str] = {
    "port_scan": "端口扫描",
    "subdomain": "子域名枚举",
    "dns_records": "DNS 解析",
    "http_probe": "HTTP 探测",
    "ip_sweep": "网段存活探测",
    "fingerprint": "指纹识别",
    "content_discovery": "目录发现",
}

# 核心的风险等级代号（设计方案 §6.4.2 的「风险级别」列）→ 界面词。
# 未收录的值原样透出，不猜。
BUILTIN_RISK_NAME: dict[str, str] = {
    "low": "低",
    "high": "高",
    "destructive": "破坏性",
}

# 技能分类（核心 `storage.SkillCategories()` 的代号）→ 界面词。
#
# ⚠️ 与 `providers/specs/skills.py` 的 `SKILL_CATEGORIES` 是**同一份清单的两侧**：
# 那边是给筛选下拉用的显示名列表，这里是代号 ↔ 显示名的翻译表。
# 两侧由静态断言钉住（`audit_ui.py`），漂移会当场变红 —— 不靠"记得同步"。
SKILL_CATEGORY_NAME: dict[str, str] = {
    "recon": "信息收集",
    "vuln": "漏洞检测",
    "query": "数据查询",
    "analysis": "AI 分析",
    "output": "结果输出",
}

#: 界面词 → 代号（筛选下推给服务端用）。认不得的显示名一律当"筛不到"，
#: **不当作"没有筛选"** —— 那会把"筛 X"静默变成"全部"。
BACKEND_SKILL_CATEGORY: dict[str, str] = {v: k for k, v in SKILL_CATEGORY_NAME.items()}

# 技能状态（核心 `storage.SkillStatuses()`）→ 界面词。
#
# ⚠️ **只有两态**：设计 §8.1 给 `SkillService` 的"启停"就是 `SetSkillEnabled`
# 一个开关，没有第三档。界面外壳曾经自造一个「草稿」并做成筛选项 ——
# 那会是一个**永远筛不出结果的选项**（本项目明令禁止的形态），2026-09-28 随
# 技能中心接真一起删掉。⚠️ **别再把它加回来**（加了就是给一个不存在的功能站岗）。
SKILL_STATUS_NAME: dict[str, str] = {
    "enabled": "已启用",
    "disabled": "已停用",
}

#: 界面词 → 代号（启停写路径用）。
BACKEND_SKILL_STATUS: dict[str, str] = {v: k for k, v in SKILL_STATUS_NAME.items()}


def skill_category(value: str) -> str:
    """技能分类代号 → 显示名。认不得的原样返回（不猜）。"""
    return SKILL_CATEGORY_NAME.get(value, value)


# 知识库（第一批）：集合与文档格式的代号 ↔ 显示名。
# 集合代号与核心 `storage.knowledgeCollections` 同一份口径（0025 迁移 + §7.3.6.1）。
KNOWLEDGE_COLLECTION_NAME: dict[str, str] = {
    "user_notes": "我的资料",
    "technique_knowledge": "攻击技法",
    "tool_manual": "工具手册",
    "poc_knowledge": "POC 知识",
    "fix_guide": "修复指南",
    "system_knowledge": "系统知识",
}

# 文档格式（第一批只收三种，P0-2 裁定；代号 = meta.format，与核心同词表）。
KNOWLEDGE_FORMAT_NAME: dict[str, str] = {
    "md": "Markdown",
    "txt": "TXT",
    "html": "HTML",
}


def knowledge_collection(value: str) -> str:
    """知识集合代号 → 显示名。认不得的原样返回（不猜）。"""
    return KNOWLEDGE_COLLECTION_NAME.get(value, value)


def knowledge_format(value: str) -> str:
    """文档格式代号 → 显示名。认不得的原样返回（不猜）。"""
    return KNOWLEDGE_FORMAT_NAME.get(value, value)


# Payload 速查台（B2，2026-09-29）。三类代号的词表，与核心 storage/payload.go 同词表。
# ⚠️ sync_status 的「未同步」是 B2 的如实状态（同步链路 B3 才开通），不是"没接上"。
QUICKREF_SYNC_STATUS: dict[str, str] = {
    "pending": "未同步",
    "synced": "已同步",
    "failed": "同步失败",
}

QUICKREF_PLATFORM_NAME: dict[str, str] = {
    "all": "全平台",
    "windows": "Windows",
    "linux": "Linux",
    "macos": "macOS",
}

QUICKREF_DIFFICULTY: dict[str, str] = {
    "beginner": "入门",
    "intermediate": "进阶",
    "advanced": "高级",
}


def quickref_sync_status(value: str) -> str:
    """速查台同步徽标代号 → 显示名。认不得的原样返回（不猜）。"""
    return QUICKREF_SYNC_STATUS.get(value, value)


def quickref_platform(value: str) -> str:
    """速查台平台代号 → 显示名（逗号组合逐个翻）。认不得的原样返回（不猜）。"""
    if not value:
        return ""
    parts = [QUICKREF_PLATFORM_NAME.get(p.strip(), p.strip())
             for p in value.split(",") if p.strip()]
    return " / ".join(parts)


def quickref_difficulty(value: str) -> str:
    """速查台难度代号 → 显示名。认不得的原样返回（不猜）。"""
    return QUICKREF_DIFFICULTY.get(value, value)


def skill_status(value: str) -> str:
    """技能状态代号 → 显示名。认不得的原样返回（不猜）。"""
    return SKILL_STATUS_NAME.get(value, value)


# 智能体「绑定的技能」状态 → 界面词（智能体详情那一行的徽标）。
#
# ⚠️ **不是 `SKILL_STATUS_NAME` 那一份，但也不另抄一遍**：绑定关系多一档
# `missing` —— 技能被删了、`agent_skills` 里的绑定残留，核心如实置此值
# （`core/internal/server/agent.go` 的 `toPBSkillBinding`，`exists=false` 分支）。
# 所以这里**派生**自 `SKILL_STATUS_NAME` 再加那一档 —— 已启用 / 已停用
# 仍然只有一处出处，改一处两边同改。
#
# ⚠️ 与「运行状态」(`AGENT_RUN_STATUS_NAME`) 是**两张不同的表**：那张的键是
# `agent.AllRunStatuses()` 的五个运行状态，`missing` **不在里面**。
AGENT_SKILL_BINDING_NAME: dict[str, str] = {
    **SKILL_STATUS_NAME,
    "missing": "技能已删除",
}


def agent_skill_binding_status(value: str) -> str:
    """智能体绑定的技能状态代号 → 显示名。认不得的原样返回（不猜）。"""
    return AGENT_SKILL_BINDING_NAME.get(value, value)


def skill_risk(value: str) -> str:
    """技能风险级别 → 显示名。

    ⚠️ **复用工具那一份**（`BUILTIN_RISK_NAME`）—— 技能的风险级别本来就是
    从绑定工具派生来的（设计 §7.3.8 派生表），再写一份词表就是两处表示。
    """
    return BUILTIN_RISK_NAME.get(value, value) if value else ""


# 智能体运行状态（核心 `internal/agent.AllRunStatuses()`，裁定 C-41）→ 界面词。
#
# ⚠️ `waiting_confirmation`（等待确认）**不是终态**：那是"迭代触顶、停下等
# 使用者确认"（P0-2）—— 界面对它要给「继续跑 / 就地结束」两个按钮，
# 别把它当失败渲染。
AGENT_RUN_STATUS_NAME: dict[str, str] = {
    "running": "运行中",
    "waiting_confirmation": "等待确认",
    "succeeded": "已完成",
    "failed": "已失败",
    "aborted": "已中止",
}


def agent_run_status(value: str) -> str:
    """智能体运行状态代号 → 显示名。认不得的原样返回（不猜）。"""
    return AGENT_RUN_STATUS_NAME.get(value, value)

# 信息探测页「探测类型」列的叫法：按**能力**叫，不按任务类型代号叫。
# 来源：specs/recon.py 的 RECON_TYPES（定稿的能力名清单）× 工具注册表。
#       工具登记表里注册了哪个内置工具，这里才配哪一行（不登记不出现）；
#       对不上的任务退回任务类型中文名（task_type）。
RECON_TYPE_BY_TOOL: dict[str, str] = {
    "内置 subdomain": "子域名枚举",
    "内置 dnsx": "DNS",
    "内置 httpx": "HTTP 探测",
    "内置 ipsweep": "IP",
    "内置 fingerprint": "指纹识别",
    "内置 dirscan": "内容发现",
}

# 发现结果复核：界面按钮名（定稿文案）→ 入库状态代号。
# 复核结论单向（只允许从「待确认」出发），改判/撤销属后续批次。
FINDING_REVIEW_STATE: dict[str, str] = {
    "确认入库": "ingested",
    "忽略": "ignored",
}

# ---------------------------------------------------------------------------
# 事件类型 → 首页「最近活动」的动词
# ---------------------------------------------------------------------------
# 来源：核心各发布处（project/task/vuln/finding/audit）。
#       核心新增事件类型时这里配一行中文；认不得的类型原样显示代号 ——
#       与其它映射同一原则：只翻已收录的，不猜。
EVENT_NAME: dict[str, str] = {
    "project_created": "新建项目",
    "project_updated": "更新项目",
    "project_archived": "归档项目",
    "task_status_changed": "任务状态变化",
    "task_failed": "任务失败",
    # ★ 2026-10-26「实时输出」批：执行日志增量落库。它会**很频繁**（每批日志一条），
    # 所以界面「最近活动」不该把它当成一条"事"来播 —— 词在这里是给
    # 事件列表兜底用的，通知那边不订阅它（见 ui/notifications.py 的终态过滤）。
    "task_log_appended": "执行日志追加",
    "vuln_created": "登记漏洞",
    "vuln_updated": "编辑漏洞",
    "vuln_status_changed": "变更漏洞状态",
    "poc_installed": "登记 POC",
    # ⚠️ 2026-09-22 补：删除 POC 的能力早就有了，但事件词一直没配 ——
    #    「最近活动」里因此一直显示英文代号 `poc_deleted`。
    #    这是第二批新加的**事件词表守卫**（扫 core 里所有 Bus.Publish 的类型）
    #    扫出来的既有漏洞，不是本批引入的。
    "poc_deleted": "删除 POC",
    "finding_reviewed": "复核发现结果",
    "audit_degraded": "审计降级（需关注）",
    # AI 子进程可用性（★ 2026-10-26 通知接真）：监督者状态沿 → 核心事件。
    # 「AI 进程退出」只报**运行中退出**（启动失败 / 降级不产生事件，铃铛不刷屏）。
    "ai_unavailable": "AI 进程不可用",
    "ai_restored": "AI 进程恢复",
    # 工作流运行（第二批）：四类。**每加一个事件类型都必须补这里**，
    # 漏了就会在「最近活动」里显示英文代号（"说过期话 / 显示代号"是本项目
    # 的复发型缺陷）—— 这条已由验收里的一条静态守卫盯着：
    # 它扫 `core/internal` 里所有 `Bus.Publish(event.Event{…Type: "…"})`，
    # 逐个要求能在本表里查到。
    "workflow_started": "开始运行工作流",
    "workflow_node_settled": "工作流节点完成",
    "workflow_finished": "工作流运行完成",
    "workflow_failed": "工作流运行失败",
    "workflow_changed": "工作流已保存",
    # 对外 MCP（2026-10-17 B3）：一次外部调用被拒（参数不合法 / 工具未授权 /
    # 项目不存在或归档 / 客户端已断开）。**只发事件、不写审计**（方案 §18）。
    "mcp_call_rejected": "MCP 调用被拒",
}


def event_name(value: str) -> str:
    """事件类型：认得的翻「最近活动」动词，不认得的原样透出。"""
    return EVENT_NAME.get(value, value)


# ---------------------------------------------------------------------------
# 审计链的 event_type → 项目详情「操作记录」的动词
# ---------------------------------------------------------------------------
# ⚠️ 与上面的 EVENT_NAME 是**两套词汇表**，刻意分开：
#   · EVENT_NAME 的键来自事件总线（`proto/core/v1/event.proto`），无后缀；
#   · 这里的键是**核心写进审计库的原样字符串**（`core/internal/**` 里的 EventType
#     字面量），带 `_intent` 后缀 —— 见设计方案 §5.4.4 三段式第 ① 步：
#     `INSERT ... event_type='task_created_intent', status='intent'`。
# 两者取值集合不同（审计有 `task_start_intent`，总线没有对应事件），
# 合成一份表会互相污染，也会让"某个来源新增了取值"变得看不出来。
#
# 认不得的**原样显示代号**，不猜（与其它映射同一条原则）。
# `check_backend_ui.py` 有一条静态断言交叉核对本表与核心的字面量 ——
# 核心新增事件类型而这里忘了配，验收会报出来。
AUDIT_EVENT_NAME: dict[str, str] = {
    # 项目
    "project_created_intent": "新建项目",
    "project_updated_intent": "更新项目",
    "project_archived_intent": "归档项目",
    # 任务
    "task_created_intent": "新建任务",
    "task_retry_intent": "重试任务",
    # ★ 2026-10-26「调度器批 · 第一件」：核心自动派生重试任务时写的审计。
    # 与手动「重试任务」分开命名 —— 审计页上要能一眼看出"这次不是我点的"。
    "task_auto_retry_intent": "自动重试任务",
    "task_start_intent": "开始执行",
    "task_cancel_intent": "取消任务",
    # 授权基线 / 审批绑定（0040）
    "authorization_baseline_created_intent": "配置项目授权基线",
    "authorization_baseline_revoked_intent": "撤销项目授权基线",
    "authorization_baseline_expired": "项目授权基线到期",
    "approval_approved_intent": "批准执行审批",
    "approval_rejected_intent": "拒绝执行审批",
    # 执行计划版本（0041）：高层版本审批，与执行审批分开留痕
    "execution_plan_created_intent": "创建执行计划草稿",
    "execution_plan_submitted_intent": "提交执行计划审批",
    "execution_plan_approved_intent": "批准执行计划版本",
    "execution_plan_rejected_intent": "拒绝执行计划版本",
    "execution_plan_revoked_intent": "撤销执行计划版本",
    "execution_plan_expired": "执行计划版本到期",
    # 启动清扫的中断收尾（★ 2026-10-25 任务调度与控制批）：核心重启时把
    # 上次没跑完的任务收成 interrupted，一笔事件带全部任务 id（裸事件名，
    # 不是 _intent 也不是总线事件 —— 放这张表，别放 EVENT_NAME）。
    "task_interrupted": "任务中断收尾（核心重启）",
    # 「暂停」「恢复」动作已撤（★ 2026-10-25 任务调度与控制批），不再有新事件；
    # 名字保留：历史审计链上的旧行还要翻译。
    "task_pause_intent": "暂停任务（已撤的历史动作）",
    "task_resume_intent": "恢复任务（已撤的历史动作）",
    "task_succeeded_intent": "任务完成",
    "task_failed_intent": "任务失败",
    # 结果与漏洞
    "finding_reviewed_intent": "复核发现结果",
    "vuln_created_intent": "登记漏洞",
    "vuln_updated_intent": "编辑漏洞",
    "vuln_status_changed_intent": "变更漏洞状态",
    # POC 库
    "poc_installed_intent": "登记 POC",
    # ⚠️ 删除也要有人话名（2026-09-21 加删除能力时**漏过一次**，
    #    被「审计事件类型全部有人话翻译」那条断言当场抓住）。
    "poc_deleted_intent": "删除 POC 规则",
    # 外部工具
    "external_tool_registered_intent": "登记外部工具",
    "external_tool_removed_intent": "移除外部工具",
    "external_tool_state_intent": "启用 / 禁用外部工具",
    # 工作流：新建 / 保存（第一批）+ 运行（第二批）
    # ⚠️ 删除（T-17 延后）**没有**配词：配了等于替不存在的功能站岗。
    #    它一落地就会配 —— 或者被「审计事件类型全部有人话翻译」那条断言当场抓住
    #    （下面 poc_deleted 就是这么补上的）。
    "workflow_created_intent": "新建工作流",
    "workflow_saved_intent": "保存工作流",
    "workflow_run_intent": "运行工作流",
    # 第三批（能管起来）：三个写入入口
    "workflow_updated_intent": "修改工作流信息",
    "workflow_deleted_intent": "删除工作流",
    "workflow_runs_purged_intent": "清理工作流执行记录",
    # AI 对话账本（P1-1 批）：会话建 / 改名 / 删。
    # ⚠️ 消息没有对应的写入事件类型 —— 消息的唯一写者是对话编排（后续批次），
    #    它落地时**必须**来这里配词（先例：poc_deleted 漏配被「全部有人话翻译」断言抓住）。
    "ai_session_created_intent": "新建 AI 会话",
    "ai_session_renamed_intent": "AI 会话改名",
    "ai_session_deleted_intent": "删除 AI 会话",
    # 对话编排（最小 AI 循环批）：每轮的提问与回复各留一条
    "ai_message_user_intent": "记录 AI 对话提问",
    "ai_message_assistant_intent": "记录 AI 对话回复",
    # AI 能力注册表（2026-12-11）：能力调用统一入口的两类只读能力与结果记录。
    "ai_capability_knowledge_search_intent": "AI 检索知识库",
    "ai_capability_project_data_read_intent": "AI 读取项目数据",
    "ai_capability_invoked_intent": "AI 调用平台能力",
    "ai_capability_rejected": "AI 能力调用被拒",
    "ai_capability_result": "AI 能力调用结果",
    # 技能中心（第一批）：建 / 改 / 启停 / 删。
    # ⚠️ 启停与编辑**是两个事件类型**，不是"改了一下" —— 审计链要答得出
    #    "这个能力是什么时候被关掉的"，那是安全回溯里的关键一问。
    "skill_created_intent": "新建技能",
    "skill_updated_intent": "修改技能",
    "skill_status_changed_intent": "启用/停用技能",
    "skill_deleted_intent": "删除技能",
    # 智能体（2026-09-28 智能体批，C-41）：建 / 改是人的动作；
    # 开始与续跑也是人的动作，收尾记 AI 名下（谁干的活谁名下）
    "agent_created_intent": "新建智能体",
    "agent_updated_intent": "修改智能体",
    # ★ 2026-10-26 计划任务批：计划 = "到点自动发一次扫描任务"的长期定义。
    "plan_created_intent": "新建计划任务",
    "plan_updated_intent": "修改计划任务",
    "plan_deleted_intent": "删除计划任务",
    # 删除（2026-10-26）：与"修改"分开记 —— 审计要答得出"这个智能体哪天被谁删了"。
    "agent_deleted_intent": "删除智能体",
    "agent_run_started_intent": "发起智能体运行",
    "agent_run_requested_intent": "AI 请求启动智能体",
    "agent_run_confirmed_intent": "确认启动智能体",
    "agent_run_resumed_intent": "继续跑智能体运行",
    "agent_run_finished_intent": "智能体运行收尾",
    "ai_capability_agent_list_intent": "AI 查看智能体列表",
    "ai_capability_agent_run_status_intent": "AI 查询智能体运行",
    "agent_run_aborted_intent": "中止智能体运行",
    # 知识库（第一批，2026-09-29）：入库与删除是仅有的两条写路径
    # （更新 = 删 + 建，各走各的审计）。
    "knowledge_doc_created_intent": "知识文档入库",
    "knowledge_doc_deleted_intent": "删除知识文档",
    # 知识库索引管理（向量批批次⑤，2026-10-03）：人在设置页上动的三个索引动作。
    "knowledge_vector_rebuild_intent": "重建知识库索引",
    "knowledge_vector_reconcile_intent": "对账知识库向量",
    "knowledge_vector_model_placed_intent": "放置知识库模型文件",
    # 手动下载模型（2026-10-04 改自动为手动）：人工确认后的唯一出网下载，必须留底。
    "knowledge_vector_download_intent": "下载知识库语义模型",
    # 删除模型（2026-10-04「能进也能出」）：破坏性动作，删了什么必须可溯。
    "knowledge_vector_delete_intent": "删除知识库语义模型",
    # ⚠️ 批次③ 的 `knowledge_vector_indexed`（actor=system，AI 侧上报建索引完成）
    #    不以 `_intent` 结尾，**静态扫描抓不到它** —— 2026-10-03 批次⑤ 顺手补齐
    #    （不补的话审计列表里这一条会显示英文代号）。
    "knowledge_vector_indexed": "知识库向量建索引完成",
    # Payload 速查台（B2）：导入是唯一的写路径（种子预置与界面导入共用同一条）。
    "payload_data_imported_intent": "导入 Payload 数据",
    # 报告（2026-10-01 报告批次）：生成是唯一的写路径 —— 台账**不可变**
    # （没有"删台账 / 改台账"的语义，留底的价值就在不可变），所以只有一个事件词。
    "report_generated_intent": "生成报告",
    # API Key 台账（2026-10-12）：建 / 改 / 启停 / 删。
    # ⚠️ 启停与编辑是**两个事件类型**（同技能那条理由）：审计链要答得出
    #    "这把钥匙是什么时候被停掉的" —— 那是安全回溯里的关键一问。
    # ⚠️ 核心那两条"新建 / 更新"的事件名**必须写成完整字面量**，不许拼接 ——
    #    「审计事件类型全部有人话翻译」那条断言抓的是 `"xxx_intent"` 字面量。
    "api_key_created_intent": "新建 API Key",
    "api_key_updated_intent": "修改 API Key",
    "api_key_state_intent": "启用 / 停用 API Key",
    "api_key_deleted_intent": "删除 API Key",
    # 第三方数据源台账（2026-10-12）：建 / 改 / 启停 / 删 + 总开关。
    "data_source_created_intent": "添加第三方数据源",
    "data_source_updated_intent": "修改第三方数据源",
    "data_source_state_intent": "启用 / 停用第三方数据源",
    "data_source_deleted_intent": "删除第三方数据源",
    "third_party_switch_intent": "切换第三方数据源总开关",
    # ⚠️ 以下几条**不带 `_intent` 后缀**（备份恢复批 2026-10-25 与「危险操作」批
    #    写的都是裸事件名）——「审计事件类型全部有人话翻译」那条断言只扫
    #    `_intent` 字面量，抓不到它们；漏配的后果是审计列表显示英文代号。
    #    按 poc_deleted 漏配被咬的同一先例，这里逐一配齐。
    "backup_created": "立即备份",
    "backup_auto": "自动定时备份",
    "backup_failed": "备份失败",
    "backup_deleted": "删除备份",
    "restore_staged": "暂存恢复（待重启生效）",
    "restore_applied": "恢复已生效",
    "business_data_reset": "重置业务库",
    "factory_reset": "恢复出厂",
}


def audit_event_name(value: str) -> str:
    """审计记录的事件类型：认得的翻动词，不认得的原样透出。"""
    return AUDIT_EVENT_NAME.get(value, value)


# ---------------------------------------------------------------------------
# 报告（2026-10-01 报告批次）：格式代号 + 校验结论
# ---------------------------------------------------------------------------
# 格式代号三处同源：迁移 0027 的 CHECK 约束 · 核心 `storage.ReportFormat*` ·
# 界面侧 `export.REPORT_FORMATS`。认不得的原样透出（与其它映射同一原则）。
REPORT_FORMAT_NAME: dict[str, str] = {
    "md": "Markdown",
    "html": "可打印 HTML",
    "pdf": "PDF",
}

#: 报告来源：界面导出 / AI 能力生成。历史台账迁移时归为 `ui`。
REPORT_ORIGIN_NAME: dict[str, str] = {
    "ui": "界面导出",
    "ai": "AI 生成",
}

#: 校验结论**四态**。四态都要有人话 —— 只写"成功 / 失败"两态会让
#: "文件被删了"和"文件被改过"看起来一样，而这两件事的处置完全不同。
REPORT_VERIFY_STATUS: dict[str, str] = {
    "ok": "完整（未被改动）",
    "file_missing": "文件不存在",
    "hash_mismatch": "内容已被改动",
    "hmac_mismatch": "签名不符（不是本平台签发的原版）",
}


def report_format(value: str) -> str:
    """报告格式：认得的翻显示名，不认得的原样透出。"""
    return REPORT_FORMAT_NAME.get(value, value)


def report_origin(value: str) -> str:
    """报告来源：空串（旧核心）不冒充 AI；认不得的原样透出。"""
    if not value:
        return "界面导出"
    return REPORT_ORIGIN_NAME.get(value, value)


def report_verify_status(value: str) -> str:
    """校验结论：**空串 = 还没校验过**（台账列表里恒为空，只有当场校验才有值）。"""
    if not value:
        return "尚未校验"
    return REPORT_VERIFY_STATUS.get(value, value)


#: 审计记录的 `actor` → 界面上的操作者名（系统设置 → 日志 的筛选下拉 + 表格列）。
#:
#: 取值来自 `migrations/sqlite/0002_audit.sql` 对 `actor` 列的注释
#: （`user / ai-agent / system / mcp-client`）。当前写入方：
#:   · `user`      —— 人在界面上做的操作（建项目 / 建任务 / 点开始执行…）；
#:   · `system`    —— 核心自己记的（如 `audit_degraded`）；
#:   · `ai-agent`  —— AI 进程发起的动作（2026-09-26 起：tool.invoke 建任务，
#:     `server/ai_dispatch.go`）。`mcp-client` 仍是表结构预留。
#: 保留翻译是为了将来接上时**不会显示成英文代号**。
#:
#: 认不得的原样透出（与其它映射同一条原则）。`check_backend_ui.py` 有静态断言
#: 交叉核对本表与核心的 `Actor:` 字面量。
AUDIT_ACTOR_NAME: dict[str, str] = {
    "user": "人工操作",
    "system": "系统自动",
    "ai-agent": "AI 智能体",
    "mcp-client": "MCP 客户端",
}


def audit_actor_name(value: str) -> str:
    """审计记录的操作者：认得的翻中文，不认得的原样透出。"""
    return AUDIT_ACTOR_NAME.get(value, value)


#: 审计记录的 `status` → 界面上的状态名（日志页「审计记录」的状态列）。
#:
#: 三态来自 §5.4.3 与 `core/internal/audit/log.go`：
#:   · `intent`    —— 预写了 intent、业务写入还没走完。**一直停在 intent 说明那次
#:                    操作没成**（进程被打断 / 崩溃），所以界面上说「未完成」；
#:   · `committed` —— 业务写入已完成，这次操作生效了；
#:   · `aborted`   —— 业务写入没有发生（Abort 的理由在 detail 里）。
#: 注：`audit_committed` / `audit_aborted` 那两条**链机制记录**不会走到这里 ——
#: 核心的 `audit.QueryRecords` 已把它们过滤掉（见 proto 注释）。
AUDIT_RECORD_STATUS: dict[str, str] = {
    "intent": "未完成",
    "committed": "已生效",
    "aborted": "已中止",
}


def audit_record_status(value: str) -> str:
    """审计记录的状态：认得的翻中文，不认得的原样透出。"""
    return AUDIT_RECORD_STATUS.get(value, value)


def tool_name(value: str) -> str:
    """工具代号：认得的翻显示名，不认得的原样透出。"""
    return TOOL_NAME.get(value, value)


# ---------------------------------------------------------------------------
# 工作流：状态 / 运行状态 / 触发方式（落库代号 → 界面显示名）
# ---------------------------------------------------------------------------
# 来源：`core/internal/storage/workflow.go` 的 `ValidWorkflowStatuses` /
#       `ValidWorkflowRunStatuses` / `ValidWorkflowTriggers`（**唯一事实源**）。
#       这里是**镜像**：核心加取值时两处要同步。
#
# ⚠️ **必须经这里翻一次再给界面**：`specs/workflows.py` 的 `WORKFLOW_STATUS_TONE`
#    与 `RUN_STATUS_TONE` 查表用的是**中文显示名**。把落库代号（小写英文）
#    直接透给界面，症状是状态徽标整列变灰底、且**不报错** —— 属静默失效。
#
# ⚠️ 触发方式的取值**以设计方案 §7.3.5 的 4 值为准**（2026-09-22 所有者裁定）：
#    界面把「任务触发 / 项目触发」合并显示成「事件触发」——
#    它们是同一条渠道（由别的事件引发）的两种细分，而库里只该有一个事实。
WORKFLOW_STATUS: dict[str, str] = {
    "draft": "草稿",
    "enabled": "已启用",
    "disabled": "已停用",
}

WORKFLOW_RUN_STATUS: dict[str, str] = {
    "pending": "等待中",
    "running": "运行中",
    "succeeded": "已完成",
    "failed": "失败",
    "cancelled": "已取消",
    "cancelling": "正在取消",
    "stopped": "已停止",
}

WORKFLOW_TRIGGER: dict[str, str] = {
    "manual": "手动执行",
    "schedule": "定时执行",
    "event": "事件触发",
    "ai": "AI 触发",
}

#: 节点执行状态（第二批：执行记录「详情」里的逐节点明细要用）。
#: 来源：`core/internal/workflow/statemachine.go` 的节点状态常量（唯一事实源）。
#: ⚠️ 与上面的运行状态是**两套**：运行有 pending/running/succeeded/failed/cancelled，
#:    节点多一个 skipped（被跳过）并少一个 cancelled（取消是运行级的事）。
WORKFLOW_NODE_STATUS: dict[str, str] = {
    "pending": "等待中",
    "running": "运行中",
    "succeeded": "已完成",
    "failed": "失败",
    "skipped": "已跳过",
}


def workflow_status(value: str) -> str:
    """工作流状态：落库代号 → 界面显示名。"""
    return WORKFLOW_STATUS.get(value, value)


def workflow_run_status(value: str) -> str:
    """运行状态：落库代号 → 界面显示名（不认识的原样透出）。"""
    return WORKFLOW_RUN_STATUS.get(value, value)


def workflow_node_status(value: str) -> str:
    """节点执行状态：落库代号 → 界面显示名。"""
    return WORKFLOW_NODE_STATUS.get(value, value)


def workflow_trigger(value: str) -> str:
    """触发方式：落库代号 → 界面显示名。"""
    return WORKFLOW_TRIGGER.get(value, value)


#: 显示名 → 落库代号。**筛选下推时用它**：界面传的是显示名，服务端 SQL 只认代号。
#: 反查不到时调用方要**如实返回空**，不能当成"没有筛选"
#: —— 那会把「筛 X」变成「全部」，是"静默多给结果"。
BACKEND_WORKFLOW_STATUS: dict[str, str] = {v: k for k, v in WORKFLOW_STATUS.items()}
BACKEND_WORKFLOW_RUN_STATUS: dict[str, str] = {v: k for k, v in WORKFLOW_RUN_STATUS.items()}
BACKEND_WORKFLOW_TRIGGER: dict[str, str] = {v: k for k, v in WORKFLOW_TRIGGER.items()}


# ---------------------------------------------------------------------------
# 系统组件（健康检查上报的 component 名）
# ---------------------------------------------------------------------------
#: 来源：`proto/core/v1/system.proto` 的 `ComponentHealth.name` 注释
#:       core / database / audit / ai / rag / outbound
COMPONENT_NAME: dict[str, str] = {
    "core": "核心程序",
    "database": "数据库",
    "audit": "审计链",
    "ai": "AI 服务",
    "rag": "RAG 检索",
    "outbound": "出站通道",
}


def component_name(value: str) -> str:
    """系统组件名：认得的翻中文，不认得的原样透出。"""
    return COMPONENT_NAME.get(value, value)


# ---------------------------------------------------------------------------
# 反向映射（界面 → 后台）
# ---------------------------------------------------------------------------
#: 界面显示名 → 后台枚举值。只有**一对一**的映射才反着用得上。
#:
#: 任务状态**故意不提供反向表**：界面上的「等待中」对应后台三个状态
#: （pending / queued）、「失败」对应三个（failed / interrupted / scope_revoked），
#: 反着查会随便挑一个，把"筛等待中"变成"筛 pending" —— 悄悄少给一半数据。
#: 所以任务筛选一律在界面侧按显示值做（见 `providers/api_provider.py` 的说明）。
BACKEND_PROJECT_STATUS: dict[str, str] = {v: k for k, v in PROJECT_STATUS.items()}

#: 类型是**一对一**的（8 个中文名 ↔ 8 个代号），所以可以安全地反查 ——
#: 新建任务时要把下拉里选中的中文名换回代号交给后台。
#: （对比：任务状态**没有**反向表，因为它是一对多，反查会悄悄少给数据。）
BACKEND_TASK_TYPE: dict[str, str] = {v: k for k, v in TASK_TYPE.items()}

#: 漏洞的严重程度与状态都是**一对一**（5 中文名 ↔ 5 代号、9 中文名 ↔ 9 代号），
#: 反查安全 —— 新建漏洞表单提交时把选中的中文名换回代号交给后台。
BACKEND_VULN_SEVERITY: dict[str, str] = {v: k for k, v in VULN_SEVERITY.items()}
BACKEND_VULN_STATUS: dict[str, str] = {v: k for k, v in VULN_STATUS.items()}

#: 任务状态「显示名 → 后台代号列表」。状态是一对多（「等待中」= pending + queued、
#: 「失败」= failed + interrupted + scope_revoked），反查不能只取一个代号 ——
#: 服务端筛选下推时按代号逐个请求再合并，一个都不能少（少了就是悄悄漏数据）。
TASK_STATUS_CODES: dict[str, list[str]] = {}
for _code, _display in TASK_STATUS.items():
    TASK_STATUS_CODES.setdefault(_display, []).append(_code)

#: 任务来源是**一对一**（7 显示名 ↔ 7 代号），可以安全反查 —— 服务端筛选下推用。
BACKEND_TASK_SOURCE: dict[str, str] = {v: k for k, v in TASK_SOURCE.items()}

#: 发现类型一对一（7 显示名 ↔ 7 代号），ListFindings 的 finding_type 下推用。
BACKEND_FINDING_TYPE: dict[str, str] = {v: k for k, v in FINDING_TYPE.items()}

#: 资产变化类型一对一，ListAssetChanges 的 change_type 下推用。
BACKEND_ASSET_CHANGE_TYPE: dict[str, str] = {
    v: k for k, v in ASSET_CHANGE_TYPE.items()
}

# ---------------------------------------------------------------------------
# POC 类型（落库代号 → 界面显示名）
# ---------------------------------------------------------------------------
# 来源：设计方案 V6.2 §6.2.5 的三种类型表。
#
# ⚠️ 与 `specs/pocs.py` 的 `POC_TYPES` **必须一致**（静态断言守着）：
#    那张表给**下拉**用（带说明），这张给**列表行**翻译用 —— 两处各写一份是本项目
#    复发过的缺陷（先例：漏洞状态枚举两套值，裁定 C-34），所以这里加断言兜着。
#
# ⚠️ **没有「脚本型」，将来也不加**（裁定 D-10）。认不得的值**原样透出**，不猜。
POC_TYPE: dict[str, str] = {
    "nuclei": "Nuclei 模板",
    "declarative-http": "声明式 HTTP",
    "declarative-tcp": "声明式 TCP",
}


def poc_type(value: str) -> str:
    """POC 类型代号 → 显示名。认不得的原样返回（不猜）。"""
    return POC_TYPE.get(value, value)


#: 类型是**一对一**（3 显示名 ↔ 3 代号），可以安全反查 —— 列表筛选下推用。
BACKEND_POC_TYPE: dict[str, str] = {v: k for k, v in POC_TYPE.items()}

#: 漏洞来源（落库代号 → 界面显示名）。
#:
#: `manual` = 人工登记的；`scan` = **扫描扫出来的**（T-07-B）。
#: 这个区别对使用者有意义：扫出来的漏洞**证据是机器留的**，
#: 人工登记的是人填的 —— 详情里要看得出来。
VULN_SOURCE: dict[str, str] = {
    "manual": "人工登记",
    "scan": "扫描发现",
}


def vuln_source(value: str) -> str:
    """漏洞来源代号 → 显示名。认不得的原样返回（不猜）。"""
    return VULN_SOURCE.get(value, value)


__all__ = [
    "ASSET_CHANGE_TYPE",
    "AUDIT_ACTOR_NAME",
    "AUDIT_CHAIN_STATE",
    "AUDIT_EVENT_NAME",
    "AUDIT_RECORD_STATUS",
    "BACKEND_ASSET_CHANGE_TYPE",
    "ASSET_STATE",
    "BACKEND_PROJECT_STATUS",
    "BACKEND_SKILL_CATEGORY",
    "BACKEND_SKILL_STATUS",
    "SKILL_CATEGORY_NAME",
    "SKILL_STATUS_NAME",
    "BACKEND_TASK_SOURCE",
    "BACKEND_TASK_TYPE",
    "BACKEND_VULN_SEVERITY",
    "BACKEND_VULN_STATUS",
    "BACKEND_WORKFLOW_STATUS",
    "BACKEND_WORKFLOW_RUN_STATUS",
    "BACKEND_WORKFLOW_TRIGGER",
    "COMPONENT_NAME",
    "EVENT_NAME",
    "FINDING_INGEST_STATE",
    "FINDING_REVIEW_STATE",
    "BACKEND_FINDING_TYPE",
    "FINDING_TYPE",
    "ASSET_RELATION_TYPE",
    "PROJECT_STATUS",
    "RECON_TYPE_BY_TOOL",
    "TASK_SOURCE",
    "TASK_AUTHORIZATION_STATE",
    "TASK_STOP_STATE",
    "APPROVAL_STATUS",
    "BASELINE_STATUS",
    "AUTHORIZATION_DECISION",
    "AUTHORIZATION_ACTION",
    "TASK_STATUS",
    "TASK_STATUS_CODES",
    "TASK_TYPE",
    "TASK_TYPE_NAMES",
    "TOOL_NAME",
    "VULN_SEVERITY",
    "VULN_STATUS",
    "WORKFLOW_NODE_STATUS",
    "WORKFLOW_RUN_STATUS",
    "WORKFLOW_STATUS",
    "WORKFLOW_TRIGGER",
    "asset_change_type",
    "asset_state",
    "audit_actor_name",
    "audit_chain_state",
    "audit_event_name",
    "audit_record_status",
    "component_name",
    "event_name",
    "finding_ingest_state",
    "finding_type",
    "format_clock",
    "format_duration",
    "format_time",
    "parse_time",
    "workflow_node_status",
    "workflow_run_status",
    "workflow_status",
    "workflow_trigger",
    "project_status",
    "report_format",
    "report_origin",
    "report_verify_status",
    "task_source",
    "task_status",
    "task_authorization_state",
    "task_stop_state",
    "approval_status",
    "baseline_status",
    "authorization_decision",
    "authorization_action",
    "plan_status",
    "plan_review_action",
    "task_type",
    "tool_name",
    "vuln_severity",
    "vuln_status",
]
