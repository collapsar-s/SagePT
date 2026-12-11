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
              "desc": "工作流的入口，定义触发方式"},
    "end": {"name": "结束", "icon": "stop", "tone": "neutral",
            "desc": "工作流的出口，定义结果输出方式"},
    "condition": {"name": "条件判断", "icon": "split", "tone": "warning",
                  "desc": "按表达式分流到不同分支"},
    "loop": {"name": "循环", "icon": "refresh", "tone": "warning",
             "desc": "对集合逐项执行后续节点"},
    "tool": {"name": "工具", "icon": "wrench", "tone": "primary",
             "desc": "调用内置 / 外部工具执行"},
    "skill": {"name": "Skill", "icon": "zap", "tone": "purple",
              "desc": "调用标准化技能（Skill）"},
    "transform": {"name": "数据转换", "icon": "layers", "tone": "cyan",
                  "desc": "对上游输出做映射 / 过滤 / 聚合"},
    "http": {"name": "HTTP / API", "icon": "globe", "tone": "cyan",
             "desc": "调用外部 HTTP / API 接口"},
}


#: HTTP 节点的方法下拉（与核心 `nodes.go` 的 httpMethods 白名单同源同一份口径）。
HTTP_METHODS: list[str] = ["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"]


# ============================================================================
# 循环节点（循环批，2026-10-11）—— §5.6.4②「必须显式，不能默默截断」：
# 最大次数与截断策略都**必填**（核心校验不给默认值），这里只是显示名翻译表。
# 唯一权威在 Go：`core/internal/workflow/loop.go` 的 LoopTruncateFirst/Sample。
# ============================================================================
LOOP_TRUNCATE_POLICIES: list[dict[str, str]] = [
    {"code": "first", "name": "取前 N 个",
     "desc": "按清单原顺序只跑前 N 个（顺序敏感的清单用它）"},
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
         "lines": ["「工具」下拉选登记的能力（内置 / 外部）；目标与端口可留空"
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
                   "② 在「条件表达式」里写一个比较：字段照下方"
                   "「可引用的产出字段」抄。",
                   "③ 从节点右缘圆点拖两条出线，分别标「是」（成立走这条）和"
                   "「否」（不成立走这条）。"],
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
         "lines": ["① 取值表达式里引用上游的一个产出（整串就是一个 {{…}} 时，"
                   "值原样传下去，不转成文字）。",
                   "② 「存成变量名」给这个值起个名字（留空默认 value）。",
                   "③ 下游用 {{节点id.变量名}} 引用它。"],
         "code": []},
        {"title": "取值表达式",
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
         "lines": ["「技能」下拉只列技能中心里已启用的技能（停用的选不进）；"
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
                   "请求头是一段 JSON 文本（可留空）；请求体可留空。"],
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
         "lines": ["「遍历清单」必须引用一个列表字段（上游产出）；"
                   "每一项跑一次「工具（循环体）」——每项一条真实任务。",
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
    ("基础节点", ["start", "end", "condition", "loop"]),
    ("执行节点", ["tool", "skill"]),
    ("数据节点", ["transform", "http"]),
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
    "已取消": "neutral", "等待中": "warning",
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


def node_props(
    node_type: str,
    *,
    title: str,
    tool_label: str = "",
    expression: str = "",
    key: str = "",
    target: str = "",
    ports: str = "",
    url: str = "",
    method: str = "",
    headers: str = "",
    body: str = "",
    over: str = "",
    max_iterations: str = "",
    truncate_policy: str = "",
    skill_label: str = "",
    skill_options: list[str] | tuple[str, ...] = (),
    skill_codes: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """一个节点的配置项（右栏表单渲染的就是它）。

    ⚠️ **唯一出处**：数据层"从库里读回节点"与画布"刚拖上一个新节点"**都调它**。
    两边各写一份的话，会出现"从库里读回来的工具节点有「工具」下拉，而刚拖上画布的
    那个没有" —— 后者**永远填不了工具、也就永远存不进去**（本批实测踩到过：
    新建的条件节点没有「条件表达式」字段，点保存必然被拒，使用者无从下手）。

    ⚠️ **认不得的节点类型一律不给配置字段**（`agent` / `notify` 2026-10-12 起已从
    `NODE_TYPES` 拿掉，走的就是这条兜底分支）：它们本来就存不进来（保存时会被校验拒绝），
    给字段等于暗示能配。**这条兜底要一直留着** —— 它是"不编能力"的落点，
    不只是给那两类用的（`is_node_implemented()` 的同一条纪律）。

    ⚠️ **字段名就是契约的一部分**：`services/workflow.build_definition` 按这里的
    `label` 把界面值写回 `config`。加一个字段要同时改那一边（两处不一致的表现是
    "填了但不生效"，且不报错）。

    技能节点的三个 kwargs（技能批，2026-10-11）——技能是**动态数据**（库里那条
    启用的技能），选项没法像工具那样写死在规格里，由调用方取好传进来：
      · `skill_options`：**已启用**技能的显示名清单（下拉选项）；
      · `skill_label`：当前值的显示名（库里存的是技能 id，读回时翻回名字；
        翻不回（技能被删）就原样显示 id —— 不编名字）；
      · `skill_codes`：`{显示名: 技能id}` 的对照，随 prop 以 **`data`** 键带走 ——
        `build_definition` 按它把选中的显示名翻回 id 落库（id 才是稳定标识，
        技能改名不至于让图里的引用断掉）。
    """
    from . import recon as recon_spec

    props: list[dict[str, Any]] = [
        {"label": "节点名称", "kind": "text", "value": title},
    ]
    if node_type == "tool":
        options = recon_spec.tool_options()
        # 存的工具不在能力清单里（历史数据 / 清单收窄过）时补进选项 ——
        # 否则下拉选不中当前值，**下一次保存就会把这个节点的工具改掉**。
        if tool_label and tool_label not in options:
            options = [*options, tool_label]
        # 默认选中第一项：**显示的就是要存的那个**。留空的话下拉会显示一个
        # 用户没选过的值（选项列表的第一项），而保存时存的却是空 —— 显示与落库不一致。
        value = tool_label or (options[0] if options else "")
        props.append({"label": "工具", "kind": "select",
                      "value": value, "options": options})
        # 目标 / 端口是**可选的**：留空就用「运行」时填的目标与端口。
        # 为什么要留空这个选项：同一个流程经常要反复对**不同目标**跑，
        # 把目标写死在节点里，换目标就得改图（而"改图"会动版本号）。
        props.append({"label": "目标", "kind": "text", "value": target,
                      "placeholder": "留空＝用「运行」时填的目标"})
        props.append({"label": "端口", "kind": "text", "value": ports,
                      "placeholder": "留空＝用「运行」时填的端口"})
    elif node_type == "skill":
        options = list(skill_options)
        # 与「工具」同一条口径：存着的技能不在选项里（被删）时补进去，
        # 否则下拉选不中当前值，下一次保存就会把技能抹掉。
        if skill_label and skill_label not in options:
            options.append(skill_label)
        value = skill_label or (options[0] if options else "")
        props.append({"label": "技能", "kind": "select",
                      "value": value, "options": options,
                      "data": dict(skill_codes or {})})
        props.append({"label": "目标", "kind": "text", "value": target,
                      "placeholder": "留空＝用「运行」时填的目标"})
        props.append({"label": "端口", "kind": "text", "value": ports,
                      "placeholder": "留空＝用「运行」时填的端口"})
    elif node_type == "http":
        # HTTP / API 节点（2026-10-11 批B）：配置会被编译成内置 httpreq 的一次
        # 调用（方法 / 请求头 / 请求体可配；URL 可写模板）。方法下拉与核心的
        # 白名单（GET/POST/PUT/DELETE/PATCH/HEAD）同源 —— 下拉里选不出的值
        # 保存时核心也会拒。
        props.append({"label": "请求地址", "kind": "text", "value": url,
                      "placeholder": "例：http://目标:端口/路径（可写 {{…}} 模板）"})
        props.append({"label": "请求方法", "kind": "select",
                      "value": method or "GET", "options": HTTP_METHODS})
        props.append({"label": "请求头", "kind": "text", "value": headers,
                      "placeholder": '例：{"Token": "abc"}（JSON 文本，可留空）'})
        props.append({"label": "请求体", "kind": "text", "value": body,
                      "placeholder": "POST / PUT 等要带的内容，可留空"})
    elif node_type == "loop":
        # 循环节点（2026-10-11 批C，A 形遍历）：对列表逐项跑下面的工具。
        # 最大次数与截断策略**必填**（核心不给默认 —— §5.6.4②"不能默默截断"）；
        # 目标/端口可写 {{loop.item}}（当前项）与 {{loop.index}}（序号，从 0 起）。
        policy_options = loop_policy_options()
        if truncate_policy and truncate_policy not in policy_options:
            policy_options = [*policy_options, truncate_policy]
        props.append({"label": "遍历清单", "kind": "text", "value": over,
                      "placeholder": "例：{{n2.output.ports}}（引用一个列表字段）"})
        props.append({"label": "最大次数", "kind": "text", "value": max_iterations,
                      "placeholder": "例：50"})
        props.append({"label": "截断策略", "kind": "select",
                      "value": truncate_policy or (policy_options[0] if policy_options else ""),
                      "options": policy_options})
        tool_options = recon_spec.tool_options()
        if tool_label and tool_label not in tool_options:
            tool_options = [*tool_options, tool_label]
        props.append({"label": "工具（循环体）", "kind": "select",
                      "value": tool_label or (tool_options[0] if tool_options else ""),
                      "options": tool_options})
        props.append({"label": "目标", "kind": "text", "value": target,
                      "placeholder": "可写 {{loop.item}}＝当前项；留空＝用「运行」时填的"})
        props.append({"label": "端口", "kind": "text", "value": ports,
                      "placeholder": "可写 {{loop.item}}＝当前项；留空＝用「运行」时填的"})
    elif node_type == "condition":
        props.append({"label": "条件表达式", "kind": "text", "value": expression,
                      "placeholder": "例：{{previous.output.count}} > 0"})
    elif node_type == "transform":
        props.append({"label": "取值表达式", "kind": "text", "value": expression,
                      "placeholder": "例：{{previous.output.ports}}"})
        props.append({"label": "存成变量名", "kind": "text", "value": key,
                      "placeholder": "例：ports（留空默认 value）"})
    # 用法提示（只读，2026-10-11 所有者要求"每个节点都给"）：挂在各类型
    # 配置项之后、「可引用的产出字段」之前。内容 = NODE_USAGE_NOTES（唯一出处，
    # 与引擎真规则一一对着写）。
    if node_type in NODE_USAGE_NOTES:
        props.append({"label": "怎么用", "kind": "note",
                      "sections": NODE_USAGE_NOTES[node_type]})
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
