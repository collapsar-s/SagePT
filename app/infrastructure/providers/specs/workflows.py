"""SagePT 规格常量 —— workflows

本文件是从原 fixtures 中**只保留产品定义**后的结果。
被删除的是"示例记录"（为了界面好看而编的假数据）；保留的是枚举 / 选项 /
色调 / 图标 / 流程示意 —— 这些是产品预先定好的结构，不随后端数据变化，
也是后续实现 Go 核心时的依据。
"""

from __future__ import annotations

from typing import Any


#: 节点库**列出来的**节点类型（8 类，2026-10-12 起）。
#:
#: ⚠️ **这里就是"节点库列什么"的唯一出处** —— `node_library.py` 按 `NODE_CATEGORIES`
#: 逐项渲染，所以**从这张表里拿掉一类，界面上就不再出现它**（不是灰显，是不列）。
#:
#: 沿革（改这张表前先读一遍，别把删掉的东西加回来）：
#:   · 2026-10-05 前 —— 设计里的 10 类**全列**，且点一下真进画布，直到点「保存」才被
#:     核心拒（"点得进、存不进去"的假入口，`待办与未接入.md` §二.70）；
#:   · 2026-10-05 —— 所有者三选一选「**灰显**」：未实现的仍列出、但灰掉点不动；
#:   · **2026-10-12 —— 所有者拍板 `agent` / `notify` 两个功能都不做，节点库不再列出
#:     这两类**（等于改选当时没选的「隐藏」那条）。裁定与理由见
#:     `docs/development/SagePT_后续任务安排_V1.2.md`。
#:     `agent` = 工作流保持确定性编排（A-1 维持，且 agent 产出是自然语言、无字段表，
#:     在工作流里天然是末端节点）；`notify` = 平台没有任何通知通道，且工作流只能手动
#:     触发（人一定在窗口前），先做"定时/自动触发"才谈得上通知。
#:
#: ⚠️ 设计 `V6.2` §5.6.2 那张"10 类节点"表**一个字不动**（刻意的历史快照，
#: §3.9.4 明文"不去改上面那几张表"）—— 本表只描述"界面现在列什么"。
NODE_TYPES: dict[str, dict[str, Any]] = {
    "start": {"name": "开始", "icon": "play-circle", "tone": "success",
              "desc": "流程入口，手动触发"},
    "end": {"name": "结束", "icon": "stop", "tone": "neutral",
            "desc": "当前执行分支在此结束"},
    "condition": {"name": "条件判断", "icon": "split", "tone": "warning",
                  "desc": "按条件选择不同后续步骤"},
    "loop": {"name": "循环", "icon": "refresh", "tone": "warning",
             "desc": "逐项执行一个工具"},
    "tool": {"name": "工具", "icon": "wrench", "tone": "primary",
             "desc": "执行内置或外部工具"},
    "skill": {"name": "技能", "icon": "zap", "tone": "purple",
              "desc": "执行已启用的技能"},
    "transform": {"name": "数据转换", "icon": "layers", "tone": "cyan",
                  "desc": "提取或拼接字段"},
    "http": {"name": "HTTP / API", "icon": "globe", "tone": "cyan",
             "desc": "调用外部接口"},
}


#: 节点库搜索的别名（名称、用途之外的常用说法；大小写不敏感）。
NODE_SEARCH_ALIASES: dict[str, list[str]] = {
    "start": ["开始", "入口", "start"],
    "end": ["结束", "出口", "end"],
    "condition": ["判断", "分支", "条件", "if", "condition"],
    "loop": ["循环", "遍历", "for", "loop"],
    "tool": ["工具", "扫描", "执行", "tool"],
    "skill": ["技能", "skill"],
    "http": ["HTTP", "API", "请求", "http", "api"],
    "transform": ["转换", "取值", "映射", "transform"],
}


#: HTTP 节点的方法下拉（与核心 `nodes.go` 的 httpMethods 白名单同源同一份口径）。
HTTP_METHODS: list[str] = ["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"]


# ============================================================================
# 循环节点（循环批，2026-10-11）—— §5.6.4②「必须显式，不能默默截断」：
# 最大次数与截断策略都**必填**（核心校验不给默认值），这里只是显示名翻译表。
# 唯一权威在 Go：`core/internal/workflow/loop.go` 的 LoopTruncateFirst/Sample。
# ============================================================================
LOOP_TRUNCATE_POLICIES: list[dict[str, str]] = [
    {"code": "first", "name": "只取前 N 项",
     "desc": "按清单原顺序只跑前 N 项（顺序敏感的清单用它）"},
    {"code": "sample", "name": "均匀抽样",
     "desc": "全清单等距抽 N 个（首尾必含、可复现 —— 覆盖说明要能写进报告）"},
]

_LOOP_POLICY_BY_NAME = {p["name"]: p["code"] for p in LOOP_TRUNCATE_POLICIES}
_LOOP_POLICY_BY_CODE = {p["code"]: p["name"] for p in LOOP_TRUNCATE_POLICIES}


def loop_policy_options() -> list[str]:
    """截断策略下拉的选项（显示名）。"""
    return [p["name"] for p in LOOP_TRUNCATE_POLICIES]


def loop_policy_name(code: str) -> str:
    """落库代号 → 显示名；认不得的原样返回。"""
    return _LOOP_POLICY_BY_CODE.get(code, code)


def loop_policy_code(name: str) -> str:
    """显示名 → 落库代号；认不得的返回空串（调用方保留原值）。"""
    return _LOOP_POLICY_BY_NAME.get(name, "")


# ============================================================================
# 节点用法提示（右栏配置卡片下方的只读块，2026-10-11 所有者要求"每个节点都给"）
#
# 数据形状：{节点类型: [小节]}，小节 = {"title"（粗体小标题）,
# "lines"（说明行，可换行）, "code"（示例行，等宽字体芯片，一行一条）}。
#
# ⚠️ 每一条都对着一个**引擎真会执行的规则**写；引擎改了这里必须跟。
# 渲染在 inspector._build_note_block（与 fields 块同款只读纪律 ——
# 不触发 changed 信号）。
# ============================================================================
NODE_USAGE_NOTES: dict[str, list[dict[str, Any]]] = {
    "start": [
        {"title": "唯一入口",
         "lines": ["每个图只能有一个开始节点，运行从它出发。"],
         "code": []},
        {"title": "目标从哪来",
         "lines": ["「运行」时填的项目与目标会变成运行入参——"
                   "节点上留空了目标/端口的工具类节点，用的就是它。"],
         "code": ["{{input.target}}   ← 下游这样引用运行时填的目标"]},
    ],
    "end": [
        {"title": "流程的出口",
         "lines": ["每个图只能有一个结束节点，跑到它 = 这次运行成功收尾。"],
         "code": []},
        {"title": "多条路汇进来",
         "lines": ["几条分支都指向它是正常画法；两条以上入边时，右栏会多一个"
                   "「汇聚策略」（多条路的结果怎么合，默认全合并）。"],
         "code": []},
    ],
    "tool": [
        {"title": "怎么配",
         "lines": ["点击「工具」打开可搜索选择器，选定后直接创建已配置节点；"
                   "目标与端口可留空"
                   "＝用「运行」时填的。",
                   "每次运行到这里，都会在任务中心产生一条真实任务（可回溯）。"],
         "code": []},
        {"title": "引用产出",
         "lines": ["下游用 {{节点id.output.字段}} 引用，字段名照下方"
                   "「可引用的产出字段」抄。"],
         "code": ["{{previous.output.count}} > 0   ← 条件判断里常用"]},
    ],
    "condition": [
        # 「怎么用」打头（2026-10-11 真机反馈："第一次看到完全不知道怎么用"）：
        # 先给三步操作路径，运算符/引用/类型这些参考手册内容放后面查。
        {"title": "怎么用",
         "lines": ["① 先把上游节点连进来 —— 条件判断的是上游的产出"
                   "（比如「扫描发现了几个端口」）。",
                   "② 默认直接选择字段和比较方式；句式条件无法表达时，再展开底部"
                   "「高级：直接写条件」。",
                   "③ 句式条件和手写条件都可以直接选择成立 / 不成立的目标节点；也可以从节点"
                   "右缘拖出连线并标「是」或「否」。"],
         "code": []},
        {"title": "例子",
         "lines": [],
         "code": ["{{previous.output.count}} > 0",
                  "{{n2.output.status_code}} == 200",
                  "{{n2.output.count}} > 0 && {{n2.output.open_count}} < 100"]},
        {"title": "运算符",
         "lines": ["==  !=  >  >=  <  <= ，组合用 &&（并且）、||（或者）。",
                   "不支持函数调用、字符串拼接、裸变量名。"],
         "code": []},
        {"title": "引用",
         "lines": ["{{previous.output.字段}}＝上一步产出 · {{节点id.output.字段}}＝"
                   "指定节点 · {{input.target}}＝运行入参。",
                   "节点 id 和字段名照下方「可引用的产出字段」抄。"],
         "code": []},
        {"title": "类型",
         "lines": ["数字比数字、字符串比字符串（带引号）；列表不能比大小；"
                   "\"0\" > 0 这种数字比字符串，保存时会被拒。"],
         "code": []},
        {"title": "连线",
         "lines": ["拖两条出线分别标「是」「否」＝岔路（成立走是、不成立走否）；"
                   "只连一条不标注＝成立才继续（不成立时下游跳过，不是失败）。"],
         "code": []},
    ],
    "transform": [
        {"title": "怎么用",
         "lines": ["① 可以直接「选择一个字段」，也可以切到「拼接文本」"
                   "插入变量并拼接普通文字（整串就是一个 {{…}} 时，值原样传下去）。",
                   "② 「保存为名称」给这个值起个名字（留空默认 value）。",
                   "③ 下游用 {{节点id.变量名}} 引用它。"],
         "code": []},
        {"title": "取值方式",
         "lines": ["是一个模板/引用：整串就是一个 {{…}} 时保持原类型"
                   "（数字、列表照原样传下去）；混了别的文字就拼成字符串。"],
         "code": []},
        {"title": "存成变量名",
         "lines": ["产出信封里这个值的字段名（留空默认 value）；"
                   "下游用 {{节点id.变量名}} 引用。"],
         "code": ["取值 {{previous.output.ports}} + 存成 ports",
                  "下游引用：{{n3.ports}}"]},
    ],
    "skill": [
        {"title": "怎么配",
         "lines": ["点击「技能」打开可搜索选择器，只列已启用且绑定工具可用的技能；"
                   "目标与端口可留空＝用「运行」时填的。"],
         "code": []},
        {"title": "执行与产出",
         "lines": ["执行＝技能绑定的工具真跑；产生的任务会记明来自哪个技能。",
                   "技能被停用后，这张图保存会被拒（提示里说清原因）；"
                   "产出字段表＝绑定工具的登记表。"],
         "code": []},
    ],
    "http": [
        {"title": "怎么配",
         "lines": ["「请求地址」必填（http/https 完整地址，可写模板）；"
                   "方法从 GET / POST / PUT / DELETE / PATCH / HEAD 选；"
                   "请求头默认用键值表编辑，复杂结构可切到高级 JSON；请求体可留空。"],
         "code": []},
        {"title": "成功与产出",
         "lines": ["拿到响应就算成功（404 / 500 也算——状态码是产出，交给下游判断）；"
                   "连不上 / 超时才是失败。",
                   "产出：status_code（数字）、body（字符串）、elapsed_ms（毫秒）、"
                   "content_type（可能缺席）。"],
         "code": ["{{n2.output.status_code}} == 200   ← 按状态码分岔"]},
    ],
    "loop": [
        {"title": "怎么配",
         "lines": ["「遍历清单」选择一个列表字段；「循环工具」是每项要跑的工具"
                   "（当前只能执行一个工具），每项一条真实任务。",
                   "最大次数与截断策略必须填：清单超过次数时按策略截断，"
                   "绝不默默少跑。"],
         "code": []},
        {"title": "循环变量",
         "lines": ["目标 / 端口里用 {{loop.item}} 拿当前项、"
                   "{{loop.index}} 拿序号（从 0 起）。"],
         "code": ["ports：{{loop.item}}   ← 逐项扫上游发现的端口"]},
        {"title": "覆盖与失败",
         "lines": ["截断了会如实记账：产出里 covered（跑了几项）/ "
                   "total（原本几项）/ truncated（有没有截）。",
                   "某一项失败整个循环就停（报错点名第几项）；"
                   "已跑完的项是真实任务。"],
         "code": []},
    ],
}


NODE_CATEGORIES: list[tuple[str, list[str]]] = [
    ("流程控制", ["start", "condition", "loop", "end"]),
    ("执行与集成", ["tool", "skill", "http"]),
    ("数据处理", ["transform"]),
]


#: 引擎**真的会跑**的节点类型（8 类，2026-10-11 技能批+HTTP 批+循环批起）。
#:
#: ⚠️ **唯一权威在 Go**：`core/internal/workflow/definition.go` 的 `ImplementedNodeTypes`
#: —— 保存时按它拒绝未实现的类型（`WORKFLOW_NOT_IMPLEMENTED`）。
#:
#: 这里为什么还要有一份：节点库**必须核心离线也能渲染**（`audit_ui` 的标准跑法不连核心），
#: 所以不能向核心问"哪些能跑"。这是**界面侧的镜像**，不是第二个真相源 ——
#: 两侧由 `scripts/dev/audit_ui.py` 的**跨语言守卫断言**逐项比对，漂移会当场判红。
#:
#: ⚠️ 加一类节点要**同改三处**：Go 的 `ImplementedNodeTypes` + 这里的清单 +
#: `node_props()`（给这类节点配配置字段）；漏了后两处会表现为"节点库上点不动 / 拖上去填不了配置"。
#:
#: ⚠️ **2026-10-12 起，本清单与 `NODE_TYPES` 恰好等长（8 = 8）** —— 节点库里不再有
#: "未实现的类"（`agent` / `notify` 已按裁定不列出）。但**这两张表仍然要分开**：
#: `NODE_TYPES` 管"列什么"，本表管"能不能跑"。`is_node_implemented()` 与 `node_library.py`
#: 的"未实现就不进画布"守卫**照旧保留** —— 删的是名单，不是防线（将来加新类型时自动生效，
#: `audit_ui` ⑬ 有一条直接喂代号的断言盯着它）。
IMPLEMENTED_NODE_TYPES: list[str] = ["start", "end", "tool", "condition", "transform", "skill", "http", "loop"]


# ============================================================================
# 汇聚策略（P1-⑤，2026-10-11）
#
# 多条路汇进同一个节点（≥2 条入边）时，`{{previous.*}}` 指向什么由节点配置
# `join_strategy` 决定。**唯一权威在 Go**：`core/internal/workflow/join.go`
# 的四个代号与 MergeUpstreams 的合并语义 —— 这里是界面侧的翻译表
# （下拉选项 / 显示名 ↔ 落库代号），代号不认识的值保存时会被核心拒。
# ============================================================================
JOIN_STRATEGIES: list[dict[str, str]] = [
    {"code": "all_merge", "name": "全合并",
     "desc": "把每条路的结果都合进一个信封，一个不丢"},
    {"code": "last", "name": "取最后",
     "desc": "只拿连线顺序最后那条路的结果"},
    {"code": "first_non_empty", "name": "取第一个非空",
     "desc": "拿第一条有内容的结果，空的路跳过"},
    {"code": "fail_fast", "name": "任一失败就停",
     "desc": "任何一条路失败，汇聚点就停在那里并写明是哪条"},
]

_JOIN_STRATEGY_BY_NAME = {s["name"]: s["code"] for s in JOIN_STRATEGIES}
_JOIN_STRATEGY_BY_CODE = {s["code"]: s["name"] for s in JOIN_STRATEGIES}


def join_strategy_options() -> list[str]:
    """汇聚策略下拉的选项（显示名，顺序 = 表顺序）。"""
    return [s["name"] for s in JOIN_STRATEGIES]


def join_strategy_name(code: str) -> str:
    """落库代号 → 显示名；认不得的原样返回（不编中文名）。"""
    return _JOIN_STRATEGY_BY_CODE.get(code, code)


def join_strategy_code(name: str) -> str:
    """显示名 → 落库代号；认不得的返回空串（调用方保留原值，不覆盖成空）。"""
    return _JOIN_STRATEGY_BY_NAME.get(name, "")


WORKFLOW_STATUS_TONE = {"已启用": "success", "已停用": "neutral", "草稿": "warning"}


#: 工作流状态的可选清单（列表页的状态筛选用它）。
#: ⚠️ 顺序与 `WORKFLOW_STATUS_TONE` 的键**同集合**，有断言盯着（第 ⑬ 节）。
#: 「草稿」必须在列：新建出来的工作流就是草稿态 —— 筛不到它的话，
#: 使用者刚建完一条、一筛「已启用」发现什么都没有，会以为保存失败了。
WORKFLOW_STATUSES: list[str] = ["草稿", "已启用", "已停用"]


#: 工作流被删掉之后，它的运行记录**仍然保留**（2026-09-22 裁定 ②B：
#: "删掉一把尺子，量过的结果不跟着消失"）。执行记录的「工作流」列
#: 读到空名时显示的就是这句 —— **不是「—」**：
#: 「—」的含义是"查不到"，而这里是"查到过、它的来源已经不在了"，两件事。
DELETED_WORKFLOW_NAME = "该工作流已删除"


RUN_STATUS_TONE = {
    "运行中": "primary", "已完成": "success", "失败": "danger",
    "已取消": "neutral", "等待中": "warning", "正在取消": "warning",
    "已停止": "neutral",
}


#: 节点执行状态的色调（执行记录「详情」里的逐节点明细用它）。
#: ⚠️ 键是**中文显示名**（`mapping.WORKFLOW_NODE_STATUS` 翻出来的），
#: 与 `RUN_STATUS_TONE` 是两套：节点多一个「已跳过」、少一个「已取消」。
#: 「已跳过」用中性色而**不是红色**：跳过不是失败（条件不成立、上游失败、
#: 运行被取消都会导致跳过），标成红的会让人以为出了一堆错。
NODE_STATUS_TONE = {
    "等待中": "warning", "运行中": "primary", "已完成": "success",
    "失败": "danger", "已跳过": "neutral",
}


#: 触发方式的界面清单。**取值以设计方案 §7.3.5 的 4 值为准**
#: （2026-09-22 所有者裁定 ⑥B）：库里落 manual / schedule / event / ai，
#: 界面把原来的「任务触发 / 项目触发」合并显示成「事件触发」——
#: 它们是同一条渠道（由别的事件引发）的两种细分，而库里只该有一个事实。
#:
#: ⚠️ **这里曾是 5 值**（手动执行 / AI 触发 / 定时执行 / 任务触发 / 项目触发），
#: 而 `run_view.py` 的筛选里又硬编码过**第三份 4 项** —— 三处不一致正是
#: B0.5 审计的 A-5。现在收成这一处，筛选项由它派生（不再各写一份）。
TRIGGERS: list[str] = ["手动执行", "AI 触发", "定时执行", "事件触发"]


def node_type_name(code: str) -> str:
    """节点类型代号 → 中文名（认不得的原样透出，不编名字）。"""
    meta = NODE_TYPES.get(code)
    return meta["name"] if meta else code


def is_node_implemented(code: str) -> bool:
    """这个节点类型引擎真的会跑吗（节点库据此决定能不能点）。

    ⚠️ 认不得的代号一律**按"没实现"处理** —— 不编能力。
    """
    return code in IMPLEMENTED_NODE_TYPES


def implemented_node_names() -> str:
    """已实现的节点中文名（斜杠分隔）。

    给"该节点尚未实现"的提示用 —— 让使用者知道**现在到底能用哪几个**，
    而不是只被告知"这个不行"。
    """
    return " / ".join(node_type_name(c) for c in IMPLEMENTED_NODE_TYPES)


def _choice(
    value: str,
    label: str,
    description: str = "",
    *,
    group: str = "",
    unavailable: bool = False,
    detail: str = "",
) -> dict[str, Any]:
    return {
        "value": str(value),
        "label": str(label),
        "description": str(description or ""),
        "detail": str(detail or ""),
        "group": str(group or ""),
        "unavailable": bool(unavailable),
        "available": not bool(unavailable),
    }


def _prop(
    key: str,
    label: str,
    kind: str,
    value: Any,
    *,
    section: str = "main",
    required: bool = False,
    placeholder: str = "",
    help: str = "",
    options: list[dict[str, Any]] | None = None,
    insert_refs: bool = False,
    visible_if: dict[str, Any] | None = None,
    sensitive: bool = False,
    **extra: Any,
) -> dict[str, Any]:
    """统一字段形状：稳定 key 是唯一写回依据，label 只负责显示。"""
    prop: dict[str, Any] = {
        "key": str(key),
        "label": str(label),
        "kind": str(kind),
        "value": value,
        "section": str(section),
        "required": bool(required),
        "placeholder": str(placeholder or ""),
        "help": str(help or ""),
        "options": list(options or []),
        "insert_refs": bool(insert_refs),
        "visible_if": dict(visible_if) if isinstance(visible_if, dict) else None,
        "sensitive": bool(sensitive),
    }
    prop.update(extra)
    return prop


def _ports_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return ",".join(str(item) for item in value)
    return str(value)


#: 工具选择器里的一句话说明；完整能力描述仍保存在 recon.CAPABILITIES，
#: 由 tool_choices() 放进 ``detail`` 供悬停提示和详情展示。
TOOL_SHORT_DESCRIPTIONS: dict[str, str] = {
    "内置 portscan": "TCP 端口扫描与服务版本识别",
    "port_scan_full": "1–65535 全端口 TCP 探测",
    "内置 subdomain": "DNS 字典枚举子域名",
    "内置 dnsx": "解析常见 DNS 记录",
    "内置 ipsweep": "ICMP 存活探测",
    "内置 httpx": "HTTP / HTTPS 状态码与标题探测",
    "内置 fingerprint": "Web 指纹与技术栈识别",
    "内置 dirscan": "目录、文件与 API 路径发现",
}


def tool_choices() -> list[dict[str, Any]]:
    """工作流工具选择器的选项：与现有探测能力同源，按核心能力类别分组。"""
    from ...rpc import mapping
    from . import recon as recon_spec

    choices: list[dict[str, Any]] = []
    for capability in recon_spec.CAPABILITIES:
        kind_code = str(capability.get("kind", "") or "")
        group = mapping.BUILTIN_KIND_NAME.get(kind_code, "其他工具")
        tool = str(capability.get("tool", "") or "")
        full_description = str(capability.get("description", "") or "")
        choices.append(_choice(
            tool,
            str(capability.get("name", "")),
            TOOL_SHORT_DESCRIPTIONS.get(tool, full_description),
            group=group,
            detail=full_description,
        ))
    return choices


def _normalize_choices(raw: list[Any] | tuple[Any, ...] | None) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in raw or []:
        if isinstance(item, str):
            normalized.append(_choice(item, item))
            continue
        if not isinstance(item, dict):
            continue
        value = str(item.get("value", "") or "")
        if not value:
            continue
        unavailable = bool(item.get("unavailable")) or item.get("available") is False
        normalized.append(_choice(
            value,
            str(item.get("label", "") or value),
            str(item.get("description", "") or ""),
            group=str(item.get("group", "") or ""),
            unavailable=unavailable,
            detail=str(item.get("detail", "") or ""),
        ))
    return normalized


def _with_current_choice(
    options: list[dict[str, Any]],
    value: str,
    *,
    fallback_label: str,
    unavailable_description: str,
) -> tuple[list[dict[str, Any]], bool]:
    """当前值不在可用选项里时**补一个不可用项**，绝不自动替换成第一项。"""
    if not value:
        return options, False
    for option in options:
        if option.get("value") == value:
            unavailable = bool(option.get("unavailable"))
            if unavailable:
                option["description"] = option.get("description") or unavailable_description
            return options, unavailable
    return [
        *options,
        _choice(value, fallback_label or value, unavailable_description,
                group="不可用", unavailable=True),
    ], True


def make_join_strategy_prop(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """汇聚点才显示的「汇聚策略」运行配置（高级设置）。"""
    cfg = dict(config or {})
    value = str(cfg.get("join_strategy", "") or "all_merge")
    options = [
        _choice(str(item["code"]), str(item["name"]), str(item.get("desc", "")))
        for item in JOIN_STRATEGIES
    ]
    options, unavailable = _with_current_choice(
        options, value,
        fallback_label=f"{value}（未知）",
        unavailable_description="当前汇聚策略不在允许清单里；保留原值，重新选择才会替换",
    )
    return _prop(
        "join_strategy", "汇聚策略", "select", value,
        section="advanced", options=options, unavailable=unavailable,
        help="多条上游路线的结果如何合并",
    )


def node_props(
    node_type: str,
    *,
    title: str,
    config: dict[str, Any] | None = None,
    available_tools: list[dict[str, Any]] | None = None,
    available_skills: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """一个节点的配置项（右栏表单渲染的就是它）。

    - ``key`` 是稳定内部键，也是 ``build_definition`` 回写 config 的依据；
    - ``value`` 对工具 / 技能 / 枚举项保存的是**落库代号**，不是中文显示名；
    - ``options`` 是 ``{value,label,description,group,unavailable}`` 结构；
    - 认不得的节点类型只给节点名称（不编能力）。
    """
    from . import recon as recon_spec

    cfg = dict(config or {})

    def text(key: str) -> str:
        return str(cfg.get(key, "") or "")

    props: list[dict[str, Any]] = [
        _prop("title", "节点名称", "text", title, section="header"),
    ]

    if node_type == "start":
        props.append(_prop(
            "info", "", "readonly", "", section="main",
            lines=["当前流程从开始节点进入", "当前只支持手动触发"],
        ))
    elif node_type == "end":
        props.append(_prop(
            "info", "", "readonly", "", section="main",
            lines=["当前执行分支在此结束"],
        ))
    elif node_type == "tool":
        tools = _normalize_choices(available_tools) if available_tools is not None else tool_choices()
        value = text("tool")
        options, unavailable = _with_current_choice(
            tools, value,
            fallback_label=recon_spec.tool_label(value),
            unavailable_description="当前引用的工具不可用（已停用或未登记）；保留原值，重新选择才会替换",
        )
        props.append(_prop(
            "tool", "工具", "resource", value, required=True, options=options,
            unavailable=unavailable, help="选择要执行的工具",
        ))
        props.append(_prop(
            "target", "目标", "text", text("target"), insert_refs=True,
            placeholder="留空＝使用运行时填写的目标",
            help="留空＝用「运行」时填的目标；也可以插入运行输入或上游字段",
        ))
        props.append(_prop(
            "ports", "端口", "text", _ports_text(cfg.get("ports")), insert_refs=True,
            placeholder="留空＝使用工具默认端口",
            help="多值用逗号分隔，例如 80,443",
        ))
    elif node_type == "skill":
        skills = _normalize_choices(available_skills)
        value = text("skill")
        options, unavailable = _with_current_choice(
            skills, value,
            fallback_label=value,
            unavailable_description="当前引用的技能不可用（已删除、停用或绑定工具不可用）；保留原值，重新选择才会替换",
        )
        props.append(_prop(
            "skill", "技能", "resource", value, required=True, options=options,
            unavailable=unavailable, help="选择已启用的技能",
        ))
        props.append(_prop(
            "target", "目标", "text", text("target"), insert_refs=True,
            placeholder="留空＝使用运行时填写的目标",
            help="留空＝用「运行」时填的目标；也可以插入运行输入或上游字段",
        ))
        props.append(_prop(
            "ports", "端口", "text", _ports_text(cfg.get("ports")), insert_refs=True,
            placeholder="留空＝使用工具默认端口",
            help="多值用逗号分隔，例如 80,443",
        ))
    elif node_type == "http":
        method_value = text("method") or "GET"
        method_options, method_unavailable = _with_current_choice(
            [_choice(item, item) for item in HTTP_METHODS],
            method_value,
            fallback_label=f"{method_value}（未知）",
            unavailable_description="当前方法不在允许清单里；保留原值，重新选择才会替换",
        )
        props.append(_prop(
            "url", "请求地址", "text", text("url"), required=True, insert_refs=True,
            placeholder="例：http://目标:端口/路径",
            help="可以插入运行输入或上游字段",
        ))
        props.append(_prop(
            "method", "请求方法", "select", method_value, options=method_options,
            unavailable=method_unavailable,
        ))
        props.append(_prop(
            "headers", "请求头", "kv_json", text("headers"),
            help="只有平坦的字符串键值对象可用键值表；嵌套结构会保留原始 JSON",
        ))
        props.append(_prop(
            "body", "请求体", "multiline", text("body"), insert_refs=True,
            placeholder="POST / PUT 等要带的内容，可留空",
            help="可插入运行输入或上游字段",
        ))
    elif node_type == "loop":
        tools = _normalize_choices(available_tools) if available_tools is not None else tool_choices()
        tool_value = text("tool")
        tool_opts, tool_unavailable = _with_current_choice(
            tools, tool_value,
            fallback_label=recon_spec.tool_label(tool_value),
            unavailable_description="当前循环体工具不可用（已停用或未登记）；保留原值，重新选择才会替换",
        )
        policy_value = text("truncate_policy") or "first"
        policy_opts, policy_unavailable = _with_current_choice(
            [_choice(str(item["code"]), str(item["name"]), str(item.get("desc", "")))
             for item in LOOP_TRUNCATE_POLICIES],
            policy_value,
            fallback_label=f"{policy_value}（未知）",
            unavailable_description="当前截断策略不在允许清单里；保留原值，重新选择才会替换",
        )
        max_iterations = cfg.get("max_iterations") if "max_iterations" in cfg else None
        props.append(_prop(
            "over", "遍历清单", "field_ref", text("over"), required=True,
            accept_types=["list"], help="选择一个列表类型字段",
        ))
        props.append(_prop(
            "tool", "循环工具", "resource", tool_value, required=True, options=tool_opts,
            unavailable=tool_unavailable,
            help="循环体当前只能执行一个工具",
        ))
        props.append(_prop(
            "target", "目标", "text", text("target"), insert_refs=True,
            placeholder="可插入当前项或序号；留空＝使用运行时目标",
            help="可插入 {{loop.item}} 当前项、{{loop.index}} 序号",
        ))
        props.append(_prop(
            "ports", "端口", "text", _ports_text(cfg.get("ports")), insert_refs=True,
            placeholder="可插入当前项或序号；留空＝使用默认端口",
            help="可插入 {{loop.item}} 当前项、{{loop.index}} 序号",
        ))
        props.append(_prop(
            "max_iterations", "最大次数", "number", max_iterations, required=True,
            help="超过时按截断策略处理",
        ))
        props.append(_prop(
            "truncate_policy", "截断策略", "select", policy_value,
            required=True, options=policy_opts, unavailable=policy_unavailable,
        ))
    elif node_type == "condition":
        props.append(_prop(
            "expression", "条件", "condition", text("expression"),
            required=True, insert_refs=True,
            help="直接选择字段和比较方式；需要手写时再展开「高级：直接写条件」",
        ))
    elif node_type == "transform":
        props.append(_prop(
            "expression", "取值或拼接", "transform", text("expression"),
            required=True, insert_refs=True,
            help="整串是单个引用时保留原类型；混入文字时拼接为文本",
        ))
        props.append(_prop(
            "key", "保存为名称", "text", text("key") or "value", placeholder="value",
            help="默认 value；结果会成为当前节点的可引用字段",
        ))

    if node_type in NODE_USAGE_NOTES:
        props.append(_prop(
            "usage", "使用说明", "note", "", section="notes",
            sections=NODE_USAGE_NOTES[node_type],
            brief=str(NODE_TYPES.get(node_type, {}).get("desc", "") or ""),
        ))
    return props


# ============================================================================
# 工作流定义导出 / 导入（P0-②）
#
# 文件格式是**契约**：导出的文件要能在别的机器、重装后的系统上导回来，
# 所以 kind / version 写死在这里（唯一出处），解析与生成**只认这份定义**。
# 刻意用**单 JSON 文件**而不是参考项目的 zip+manifest：单机桌面一次导一条
# 流程，JSON 人能打开看、坏一半也能看出坏在哪 —— zip 包是给"多文件 + 分发"
# 场景的，这里用不上（RBAC/多用户那层同样不要，单操作者模型）。
# ============================================================================

#: 导出文件的身份标记与格式版本。导入时**先认这两样**：kind 不对 = 不是
#: 本平台的流程文件；version 认不出 = 未来/损坏的格式，如实拒绝不猜。
EXPORT_KIND = "sagept_workflow"
EXPORT_VERSION = 1

#: 导出文件的对话框过滤器（exporter.ask_save_path 的 formats 形状）。
EXPORT_FORMATS: dict[str, tuple[str, str]] = {
    "json": ("json", "工作流定义 JSON (*.json)"),
}


def export_payload(name: str, description: str, definition: dict, exported_at: str) -> dict:
    """拼一个导出文件的 JSON 内容。

    `definition` 传**核心存的那份解析结果**（nodes + edges + variables）——
    导出的是"这张图"，不含运行记录 / 版本号 / 启停状态：那些是**这台机器上的
    历史与状态**，跟着文件走反而会在别的机器上变成假话。
    """
    return {
        "kind": EXPORT_KIND,
        "version": EXPORT_VERSION,
        "name": str(name or "").strip(),
        "description": str(description or ""),
        "definition": definition,
        "exported_at": exported_at,
    }


def parse_export_file(raw_text: str) -> tuple[dict | None, str]:
    """解析一个导出文件。返回 `(payload, "")` 或 `(None, 人话原因)`。

    判据按"坏在哪一层"分层说清（导入预检的第一段）：
    JSON 都不是 → 文件损坏；kind 不对 → 不是本平台的流程文件；
    version 认不出 → 未来或损坏的格式；缺 definition / 名字 → 文件不完整。
    **一个都不放行** —— 导进去一半的文件比导不进去更糟。
    """
    import json as _json

    try:
        data = _json.loads(raw_text)
    except ValueError:
        return None, "文件不是合法的 JSON —— 可能下载不完整或被改过"
    if not isinstance(data, dict):
        return None, "文件内容不是 JSON 对象 —— 不是本平台导出的流程文件"
    if data.get("kind") != EXPORT_KIND:
        return None, f"这不是本平台导出的流程文件（缺少 {EXPORT_KIND} 标记）"
    if data.get("version") != EXPORT_VERSION:
        return None, (f"文件格式版本（{data.get('version')!r}）本平台不认识 —— "
                      "可能来自更新或更旧的版本")
    definition = data.get("definition")
    if not isinstance(definition, dict) or not isinstance(definition.get("nodes"), list):
        return None, "文件里没有流程定义（definition.nodes）—— 文件不完整"
    if not str(data.get("name") or "").strip():
        return None, "文件里没有流程名字 —— 文件不完整"
    return data, ""


def import_avoidance_name(base: str, taken_names) -> str:
    """导入时重名避让：`X · 导入`，还在就 `X · 导入 2`、`X · 导入 3`…

    与复制工作流的「· 副本」同一条命名纪律：核心没有重名校验，
    靠**源头命名唯一** —— 列表里不能出现两条同名（否则筛选与引用都说不清）。
    """
    taken = {str(n) for n in (taken_names or ())}
    candidate = f"{base} · 导入"
    n = 2
    while candidate in taken:
        candidate = f"{base} · 导入 {n}"
        n += 1
    return candidate
