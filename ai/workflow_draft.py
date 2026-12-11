"""一句话生成工作流草稿（P2-⑥，2026-10-11）。

链路：界面 → 核心 `DraftWorkflow` → AIBridge `workflow.draft` → **这里**。
AI 按人话描述生成一份**可编辑草稿**的定义 JSON；核心用与保存同一份校验本体
终检，没过会把问题清单**喂回来**再生成一次（`issues` 参数）。本模块只负责
"描述 + 工具清单（+ 上轮问题）→ 定义 JSON"，校验与重试循环都在核心侧 ——
"图合不合法"只有一份判据，AI 不自己另写一份。

## 为什么生成结果必须包在信封里

模型吐的是一整个 JSON 对象：`{name, description, definition, notes}`。
`definition` 才是图；`name`/`notes` 是给人看的（AI 起的名、它的假设与说明）。
解析时**只搬运、不修补**：读不出形状就如实报错，不猜"它大概想表达什么" ——
猜出来的图保存时反正会被核心校验拒掉，不如第一句话就说清。
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from typing import Any

from ai.core.errors import AIError

#: 生成请求的输出上限：定义 JSON 不大，但岔路 + 字段说明容易超 2k tokens。
_DRAFT_MAX_TOKENS = 4096

#: 单次草稿模型调用的硬预算（秒）：核心 draftAskTimeout=90s 减 5s 余量 ——
#: 超的是 AI 侧的人话错误而不是核心自己的超时；取消帧之外的第二道闸
#: （老核心不发取消帧时，没有它 Python 会一直烧 token，10-27 bug 审查 #7）。
_DRAFT_MODEL_BUDGET_SECONDS = 85.0

_FENCE_RE = re.compile(r"^```[a-zA-Z0-9_-]*\s*|\s*```$", re.MULTILINE)


def build_draft_prompt(description: str, tools: list[dict[str, str]],
                       issues: list[str],
                       skills: list[dict[str, str]] | None = None) -> tuple[str, str]:
    """构造生成草稿的（system, user）提示词。

    ⚠️ 提示词里写的每条规则都对应**核心校验真会拒的**一条 —— 规则与校验
    两处各写一份就会出现"提示词说能这么写、保存时被拒"的来回浪费。
    `skills` 是已启用技能的 {name, id} 清单（2026-10-11 技能批起核心传进来；
    空 = 图里不要放 skill 节点 —— 校验对认不得的技能一律拒）。
    """
    tool_lines = "\n".join(
        f"- {t.get('code', '')}（{t.get('name', '')}）" for t in tools
    ) or "（这台机器还没有登记任何工具 —— 图里不要放工具节点）"
    skill_lines = "\n".join(
        f"- {s.get('id', '')}（{s.get('name', '')}）" for s in (skills or [])
    ) or "（没有已启用的技能 —— 图里不要放 skill 节点）"
    system = (
        "你是 SagePT 的流程编排助手。SagePT 是一个本地安全工作台，工作流是一张"
        "有向无环图。请按使用者的描述生成一份工作流定义。\n"
        "只输出一个 JSON 对象，不要输出别的任何文字，形状：\n"
        '{"name": "流程名（简短中文）", "description": "一句话说明",'
        ' "definition": {"nodes": [...], "edges": [...]},'
        ' "notes": "你做的假设与提醒（中文，没有就给空串）"}\n'
        "节点类型只有 8 种：start（开始）、end（结束）、tool（工具）、"
        "condition（条件判断）、transform（数据转换）、skill（调用已启用的技能）、"
        "http（调一次 HTTP 接口）、loop（对列表逐项跑同一个工具）。\n"
        "硬性规则：\n"
        "1. start 恰好一个、end 恰好一个；图里不能有环。\n"
        "2. tool 节点的 config.tool 必须从下面清单里原样选代号，不得编造；"
        "config.target 可留空（运行时填），config.ports 可留空或写 \"80,443\" 这样的文本。\n"
        "3. skill 节点的 config.skill 必须从技能清单里**原样选编号**（不是名字），"
        "config.target / config.ports 同 tool（可留空）；技能清单为空就不要放 skill 节点。\n"
        "4. condition 的 config.expression 是判断式：{{引用}} 与比较/布尔运算（"
        "{{n2.output.count}} > 0 这类）。引用根名只有 input / vars / previous / 节点id"
        "（{{节点id.output.字段}}），引用的节点必须真的在图里；"
        "condition 最多两条出边，恰好两条时必须分别标注「是」「否」。\n"
        "5. http 节点的 config.url 必填（http/https 完整地址）；config.method 从 "
        "GET/POST/PUT/DELETE/PATCH/HEAD 里选（缺省 GET）；config.headers 是 "
        "JSON 文本（可留空）；config.body 可留空。\n"
        "6. transform 的 config.expression 是取值模板（{{previous.count}} 这类），"
        "config.key 是存成什么变量名（缺省 value）。\n"
        "7. edges 是 [[from, to]] 或 [[from, to, \"是\"]]；每个节点都要能从 start 走到。\n"
        "8. 数据流要通：下游引用的字段，上游真的会产出。\n"
        "9. http 节点产出的可引用字段：status_code（数字）/ body（字符串）/ "
        "elapsed_ms（数字）/ content_type（字符串，可能缺席）。\n"
        "10. loop 节点：只在描述里**明确要逐个处理列表**时才用；config.over 是产出"
        "列表的上游引用（如 \"{{n2.output.ports}}\"）；config.max_iterations 是正整数；"
        "config.truncate_policy 从 first/sample 里选；config.tool / config.target 同 tool，"
        "target 里可用 {{loop.item}}（当前项）与 {{loop.index}}（从 0 起的序号）。\n"
        "工具清单（config.tool 只能选这些代号）：\n" + tool_lines + "\n"
        "技能清单（config.skill 只能选这些编号）：\n" + skill_lines
    )
    user = f"流程描述：{description}"
    if issues:
        listed = "\n".join(f"- {i}" for i in issues)
        user += ("\n\n你上一次生成的定义没通过校验，问题如下。请修正后重新输出"
                 f"完整 JSON（还是只要一个 JSON 对象）：\n{listed}")
    return system, user


def parse_draft_reply(text: str) -> dict[str, Any]:
    """把模型的回复解析成草稿信封（只搬运不修补）。

    容错只有一条：剥掉 markdown 代码围栏（模型爱写 ```json）。再读不出
    就如实报错 —— "看起来像 JSON"的东西硬解析出来更危险。
    """
    cleaned = _FENCE_RE.sub("", (text or "").strip()).strip()
    if not cleaned:
        raise ValueError("模型没有返回任何内容")
    envelope = None
    try:
        envelope = json.loads(cleaned)
    except ValueError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start >= 0 and end > start:
            try:
                envelope = json.loads(cleaned[start:end + 1])
            except ValueError:
                pass
    if not isinstance(envelope, dict):
        raise ValueError("模型返回的不是 JSON 对象")
    definition = envelope.get("definition")
    if not isinstance(definition, dict) or not isinstance(definition.get("nodes"), list):
        raise ValueError("信封里没有 definition.nodes（模型少给了图）")
    return envelope


def generate_draft(data_root, description: str, tools: list[dict[str, str]],
                   issues: list[str],
                   skills: list[dict[str, str]] | None = None,
                   should_stop: Callable[[], bool] | None = None) -> dict[str, Any]:
    """调一次模型生成草稿信封（handler 的本体；provider 可注入因此可测）。

    `should_stop`：对端已放弃（桥接层取消帧）就提前收手 —— 传给 collect
    逐块检查，触发即关流断连（10-27 bug 审查 #7）。
    抛出的 AIError 天然带"想做什么"（项目硬约定），handler 原样转 RPCError。
    """
    from ai.core.config import load_channels, repo_root
    from ai.core.credentials import load_channel_key
    from ai.llm import build_provider
    from ai.llm.base import collect
    from ai.llm.types import ChatRequest, Message

    system, user = build_draft_prompt(description, tools, issues, skills)
    channels = load_channels(repo_root())
    channel = channels.default()
    api_key = load_channel_key(
        data_root, channel.channel_id,
        is_default=channel.channel_id == channels.default_id)
    provider = build_provider(channel, api_key)
    request = ChatRequest(
        messages=(Message(role="system", content=system),
                  Message(role="user", content=user)),
        model=channel.model,
        temperature=0.2,
        max_tokens=_DRAFT_MAX_TOKENS,
    )
    # 中止与硬期限（10-27 bug 审查 #7）：核心放弃等待会发取消帧（should_stop），
    # 老核心不发取消帧就靠硬期限兜底 —— 两道闸都在 collect 的逐块检查里收口，
    # 触发即关流断连，不再为一段没人等的草稿继续烧 token。
    reply = collect(
        provider.chat_stream(request),
        should_stop=should_stop,
        deadline=time.monotonic() + _DRAFT_MODEL_BUDGET_SECONDS,
    )
    try:
        return parse_draft_reply(reply.text)
    except ValueError as exc:
        raise AIError(
            str(exc), what_i_was_doing="生成工作流草稿（解析模型的回复）") from exc


def _workflow_draft(params: dict, peer) -> dict:
    """workflow.draft：按一句话描述生成流程草稿（核心转发过来）。

    params：description（人话描述）、tools（核心给的工具清单）、
    issues（上一轮校验问题 —— 回喂重试用，第一轮为空）。
    返回信封 {name, description, notes, definition(字符串化)} ——
    definition 字符串化是为了让核心不用再猜"这是对象还是字符串"。
    """
    from ai.core.config import ConfigError

    description = str(params.get("description", "")).strip()
    if not description:
        raise RPCError(CODE_INTERNAL_ERROR, "workflow.draft 缺 description —— 没有要生成的描述")
    tools = [{"code": str(t.get("code", "")), "name": str(t.get("name", ""))}
             for t in (params.get("tools") or []) if isinstance(t, dict)]
    issues = [str(i) for i in (params.get("issues") or [])]

    data_root = _data_root(None)
    try:
        # 对端放弃（核心 ctx 超时/取消 → 桥接层取消帧）→ should_stop 生效，
        # 模型调用当场收手（10-27 bug 审查 #7）。单测桩可能没有 cancelled。
        envelope = generate_draft(data_root, description, tools, issues,
                                  should_stop=getattr(peer, "cancelled", None))
    except AIError as exc:
        raise RPCError(CODE_INTERNAL_ERROR, str(exc)) from exc
    except ConfigError as exc:
        # 没配模型服务通道：人话说明"差什么"，别让它看起来像崩溃
        raise RPCError(CODE_INTERNAL_ERROR, str(exc)) from exc

    definition = envelope.get("definition")
    return {
        "name": str(envelope.get("name", "") or ""),
        "description": str(envelope.get("description", "") or ""),
        "notes": str(envelope.get("notes", "") or ""),
        "definition": json.dumps(definition, ensure_ascii=False),
    }
