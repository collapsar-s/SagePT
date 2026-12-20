"""会话服务的循环实现。

## 三级刹车在本层的落点（设计 §5.4，另一级在核心）

| 级 | 谁执行 | 何时触发 |
|---|---|---|
| 迭代上限（默认 10） | **本层**：模型-工具往返次数 | 触顶 → 如实收尾（finish_reason=iteration_limit） |
| 重试上限（默认 3） | **本层**：单次模型调用的重试 | 只对"可重试"的错误（网络 / 限流 / 5xx）重试 |
| 会话工具调用上限（默认 20） | **核心**（ai_dispatch 计数器） | 触顶返回专用错误码 → 本层**停止循环**，不重试 |

## 不可信内容（§5.10.2 的 L1 + L2）

工具执行结果是**目标的外部数据** —— 回填给模型前必须过 `guard.mark_untrusted()`
（先剥高置信度注入模式，再包进结构标记）。本层同时把"本轮是否出现过不可信内容"
如实带在结果里（`untrusted`），供核心落账与将来的 L3 权限降级做判据。
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ai.assistant.prompt import SYSTEM_PROMPT
from ai.core.errors import AIError, TransportError
from ai.guard import mark_untrusted
from ai.llm.types import ChatReply, ChatRequest, Message, ToolCall
from ai.retrieval import build_reference_block, search_knowledge

#: 与核心侧 `aibridge.CodeToolBudget` 同值 —— 刹车是终态，不是重试的理由。
CODE_TOOL_BUDGET = -32000

#: tool.invoke 的等待上限：核心侧要**等任务终态**才回话（aiToolWaitTimeout
#: 10min + 30s ctx 余量，core/internal/server/ai_dispatch.go），这里必须等得
#: 比它久 —— 否则核心还在等任务、Python 先超时，模型看到假超时、任务成为
#: 没人收货的孤儿（2026-10-02 真机验收冒烟②实锤，守卫
#: tests.unit.test_ai_tool_invoke_timeout 钉住）。
TOOL_INVOKE_TIMEOUT_SECONDS = 660.0

#: tool.invoke 的参数不是合法 JSON 时，回喂给模型的软错误标记
#: （软错误自纠：参数解析失败回喂模型，不让整个对话崩掉 —— merge 方案 §3.4.1）。
_INVALID_ARGS = "参数不是合法 JSON，模型给出的 arguments 无法解析"

#: 可重试失败（429 / 限流类）的重试退避基数：0.5s 起、按尝试次数翻倍、封顶 4s。
#: 立刻重打只会再撞墙（10-27 bug 审查 #8·中）；模块级变量让单测可以把退避调成 0。
_RETRY_BACKOFF_BASE = 0.5


@dataclass(frozen=True)
class ChatLimits:
    """刹车配置（核心随载荷下发）。

    前两项是三级刹车里由本层执行的两级（会话累计那级在核心）。二批
    （2026-10-02，智能体运行健壮性）新增五项，**零值 = 不启用** —— 对话路径
    只填前两项，行为与二批前逐字节一致：

    - max_tool_calls：本次运行的工具调用上限（运行累计，成功+失败都算 ——
      防止用报错刷免费调用）；0 = 不限（对话的那级刹车在核心 aiToolInvoke）。
    - tool_calls_used / iterations_used：续跑段的已用量（新跑为 0）—— 循环拿
      "已用 + 本段"对总量上限判断，续跑段的触顶语义与首发段完全一致。
    - step_timeout_seconds：单步超时秒（一次模型往返或一次工具调用）；0 = 不限
      （对话不启用 —— 思考型模型的长思考不该被对话侧掐死）。
    - finish_on_step_failure：True = 单步重试耗尽后**如实收尾**（finish_reason
      =step_failed，核心落 waiting_confirmation，等使用者发落）；False =
      抛错（对话路径原行为：错误原样回到使用者面前，对话没有"等待确认"态）。
    """

    max_iterations: int = 10
    max_retries: int = 3
    max_tool_calls: int = 0
    tool_calls_used: int = 0
    iterations_used: int = 0
    step_timeout_seconds: int = 0
    finish_on_step_failure: bool = False


@dataclass(frozen=True)
class ToolCallRecord:
    """一次工具调用的全程记录（原样落账本，事后可解释）。"""

    id: str
    name: str
    arguments: str
    task_id: str = ""
    status: str = ""
    summary: str = ""
    error: str = ""


@dataclass(frozen=True)
class ChatOutcome:
    """一轮对话的最终产出。text / usage / model 落账本，tool_calls 进审计与执行轨迹。

    `model` 是**这一轮真答话的模型名**（界面头部标签、将来的按会话统计都以它为准）。
    `thinking` 是这一轮全部模型调用的思考累计（各次以空行相连；迁移 0021 随
    回复行落账）—— 模型没吐思考就是空，不造假思考。
    """

    text: str
    finish_reason: str
    iterations: int
    untrusted: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated: bool = False
    model: str = ""
    thinking: str = ""
    tool_calls: tuple[ToolCallRecord, ...] = field(default_factory=tuple)
    # 收尾原因（二批）：step_failed 时带"第几步、重试了几次、最后错在哪"——
    # 核心落进 agent_runs.error，轨迹页与「继续跑」确认都看得到。正常收尾为空。
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "finish_reason": self.finish_reason,
            "iterations": self.iterations,
            "error": self.error,
            "untrusted": self.untrusted,
            "usage": {
                "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens,
                "estimated": self.estimated,
            },
            "model": self.model,
            "thinking": self.thinking,
            "tool_calls": [tc.__dict__ | {} for tc in self.tool_calls],
        }


class Assistant:
    """一次会话服务的执行者（provider 在构造时定死 —— 换模型换的是构造参数）。"""

    def __init__(
        self,
        provider: ChatProvider,
        *,
        model: str = "",
        system_prompt: str = SYSTEM_PROMPT,
        tools: tuple = (),
        thinking: bool | None = None,
    ) -> None:
        self._provider = provider
        self._model = model
        self._system_prompt = system_prompt
        self._tools = tools
        # 通道的「思考」开关（第十一批）：显式参数优先，缺省读 provider 上的
        # 通道配置（endpoint.thinking）—— 两种构造路径都不用各传一遍
        self._thinking = (
            bool(thinking)
            if thinking is not None
            else bool(getattr(getattr(provider, "endpoint", None), "thinking", False))
        )

    # ------------------------------------------------------------------
    def _system_with_identity(self) -> str:
        """系统提示 + 模型身份说明（2026-10-09）。

        为什么要在 system 里告诉模型"你是谁"：模型经外部 API 被调用时
        **不知道部署侧给它配的通道与模型名** —— 问它"你是什么模型"，它只能
        如实答"没有可核实的信息"（2026-10-09 真机截图），而界面上明明标着
        「模型 deepseek-flash」。通道 / 模型名是部署侧的事实，由这里注入；
        并且只写事实、声明"其余没有可核实来源的不要编"—— 与系统提示的
        诚实纪律同一条（不代模型编造厂商版本号）。

        ⚠️ 每轮 `run()` 现算而不是构造期拼死：对话内换模型下一轮生效，
        身份要跟着换；provider 没有 endpoint（单测假桩）或没配模型名时
        **不加这一段**，系统提示回到原样 —— 不给模型一条假的"未知模型"。
        """
        endpoint = getattr(self._provider, "endpoint", None)
        model = self._model or getattr(endpoint, "model", "")
        if not model:
            return self._system_prompt
        facts = [f"模型标识 {model}"]
        provider_name = str(getattr(endpoint, "provider", "") or "").strip()
        if provider_name:
            facts.append(f"服务商接口 {provider_name}")
        display = str(getattr(endpoint, "display_name", "") or "").strip()
        if display:
            facts.append(f"通道 {display}")
        identity = (
            "身份说明：你运行在 SagePT 平台内，由平台经外部模型服务 API 调用 —— "
            + "，".join(facts)
            + "。使用者问你是哪个模型时，以上述事实如实回答；"
              "此外的厂商、版本信息没有可核实的来源，不做猜测。"
        )
        return f"{self._system_prompt}\n\n{identity}"

    def run(
        self,
        *,
        content: str,
        session_id: str,
        history: tuple[Message, ...] | list[Message],
        peer: Any,
        limits: ChatLimits | None = None,
        project_id: str = "",
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
        use_knowledge: bool = False,
    ) -> ChatOutcome:
        """跑一轮对话。

        `peer` 是专线门面：`peer.notify(method, params)` 推流式事件，
        `peer.call("tool.invoke", params)` 走建任务唯一路径。
        `on_event(kind, payload)` 与 notify 同步触发，供入口层做本地记账。

        `should_stop` 是**可选的**中止检查（智能体用，对话不用）：每轮迭代开头
        查一次，True 就以 finish_reason="aborted" 如实收尾 —— 已发生的工具调用
        与已生成的文字全部保留，绝不丢弃。传 None 时行为与原来完全一致。

        `use_knowledge`（2026-10-02，知识库二批前置）打开"回答带出处"：开跑前
        用问题查一次本机知识库，命中就把资料连同出处挂在问题前面。**默认 False**
        ——只有对话路径（`llm.chat`）打开它；智能体路径不查（目标去查知识库
        多半是噪声，且"给智能体绑知识库"已由所有者裁定延后）。
        """
        caps = limits or ChatLimits()
        emit = on_event or (lambda kind, payload: None)
        messages: list[Message] = [Message(role="system",
                                           content=self._system_with_identity())]
        messages.extend(history)
        messages.append(Message(
            role="user",
            content=self._with_references(content, peer, use_knowledge),
        ))

        records: list[ToolCallRecord] = []
        untrusted = False
        usage = {"prompt_tokens": 0, "completion_tokens": 0, "estimated": False}
        text = ""
        finish_reason = "stop"
        # 这一轮真答话的模型：上层显式指定优先，否则用通道配置里的（与 provider 解析口径一致）。
        # endpoint 缺失（不合契约的 provider）回落空串 —— 显示字段不该掀翻整轮对话
        model = self._model or getattr(getattr(self._provider, "endpoint", None), "model", "")
        # 思考累计（落账口径）：各次模型调用的思考以空行相连；没吐就是空
        thinking_parts: list[str] = []

        # 步数口径（二批）：iteration 是**绝对**步数（含续跑前已走的）——
        # 续跑段从 used+1 继续，触顶判断与落库的步数全程同一把尺子。
        # 对话路径 used=0，与原实现逐字节等价。
        iter_used = caps.iterations_used
        iter_cap = iter_used + caps.max_iterations
        # 工具调用计数（二批 P0-2）：运行累计（成功+失败都算 —— 防止用报错刷
        # 免费调用），续跑段从已用量接着数。
        tool_used = caps.tool_calls_used

        for iteration in range(iter_used + 1, iter_cap + 1):
            # 中止检查（每轮开头）：点了「中止」就停，不再发起新一轮模型调用
            if should_stop is not None and should_stop():
                return ChatOutcome(
                    text=text, finish_reason="aborted",
                    iterations=iteration - 1, untrusted=untrusted, model=model, **usage,
                    thinking="\n\n".join(thinking_parts),
                    tool_calls=tuple(records),
                )
            # 迭代心跳（核心侧拿它做轨迹的迭代数落库；对话侧的核心不认这个
            # 通知方法，会原样忽略 —— 不影响对话链路）
            emit("iteration", {"n": iteration, "max": iter_cap})
            try:
                reply = self._chat_with_retry(messages, caps, emit, step=iteration)
            except AIError as exc:
                if not caps.finish_on_step_failure:
                    raise  # 对话路径原行为：错误原样回到使用者面前
                # 单步重试耗尽（二批 P0-1）：如实收尾，**不静默 failed** ——
                # 核心把 step_failed 落成 waiting_confirmation，使用者可以
                # 「继续跑」（再给一轮重试机会）或「就地结束」。
                return ChatOutcome(
                    text=text, finish_reason="step_failed",
                    iterations=iteration - 1, untrusted=untrusted, model=model, **usage,
                    thinking="\n\n".join(thinking_parts),
                    tool_calls=tuple(records),
                    error=(f"第 {iteration} 步模型调用连续 "
                           f"{caps.max_retries + 1} 次失败：{exc}"),
                )
            # 用量的诚实口径：服务商回传了才叫真数；没回传（流式常态）按"估算"记，
            # 绝不把 0 当成真实消耗落账（Usage 的字段注释同一条纪律）
            # 用量的诚实口径：服务商回传了才叫真数；没回传（流式常态）按"估算"记，
            # 绝不把 0 当成真实消耗落账（Usage 的字段注释同一条纪律）。
            # ⚠️ 工具循环是多轮模型调用，总账必须**累加** —— 整体替换只留最后一轮
            # 的数，前面每轮的消耗都被抹掉（10-27 bug 审查 #8·中）。
            # 混有"没回传"的轮次 → 总账按"估算"记（不许把掺了猜的账冒充真数）。
            if reply.usage is not None:
                usage = {
                    "prompt_tokens": usage["prompt_tokens"] + reply.usage.prompt_tokens,
                    "completion_tokens": usage["completion_tokens"] + reply.usage.completion_tokens,
                    "estimated": usage["estimated"],
                }
            else:
                usage = {**usage, "estimated": True}
            text = reply.text
            if reply.thinking:
                thinking_parts.append(reply.thinking)
            if not reply.tool_calls:
                return ChatOutcome(
                    text=text, finish_reason=reply.finish_reason or "stop",
                    iterations=iteration, untrusted=untrusted, model=model, **usage,
                    thinking="\n\n".join(thinking_parts),
                    tool_calls=tuple(records),
                )
            if iteration == iter_cap:
                # 刹车：还想调工具但迭代已到顶 —— 如实收尾，不再调
                return ChatOutcome(
                    text=text, finish_reason="iteration_limit",
                    iterations=iteration, untrusted=untrusted, model=model, **usage,
                    thinking="\n\n".join(thinking_parts),
                    tool_calls=tuple(records),
                )
            # 中止检查（工具边界，10-27 bug 审查 #7）：模型想调工具，但对端
            # 已经放弃（取消帧 / 中止）—— 就地如实收尾，工具一次都不再发。
            # tool.invoke 走建任务唯一路径，取消后还发 = "取消的对话还在真建任务"。
            if should_stop is not None and should_stop():
                return ChatOutcome(
                    text=text, finish_reason="aborted",
                    iterations=iteration, untrusted=untrusted, model=model, **usage,
                    thinking="\n\n".join(thinking_parts),
                    tool_calls=tuple(records),
                )

            # 思考块随 assistant 回合折回（Anthropic 工具循环的硬要求）：
            # OpenAI 兼容路 blocks 恒空，历史里自然不带 —— 两边各守各的规矩
            messages.append(Message(role="assistant", content=reply.text,
                                    tool_calls=reply.tool_calls,
                                    thinking_blocks=reply.thinking_blocks))
            for tc in reply.tool_calls:
                # 工具软闸（二批 P0-2）：运行累计触顶 → 停下等确认（与迭代触顶
                # 同一形态，finish_reason=tool_call_limit）。闸在 dispatch **之前**
                # —— 触顶后一次都不再多发；核心硬闸（aiToolInvoke 预算表）在
                # 它之上，只兜"循环失控"的异常形态。
                if caps.max_tool_calls and tool_used >= caps.max_tool_calls:
                    return ChatOutcome(
                        text=text, finish_reason="tool_call_limit",
                        iterations=iteration, untrusted=untrusted, model=model, **usage,
                        thinking="\n\n".join(thinking_parts),
                        tool_calls=tuple(records),
                    )
                record = self._invoke_tool(tc, peer, project_id, session_id, untrusted,
                                           step_timeout=caps.step_timeout_seconds)
                tool_used += 1
                records.append(record)
                emit("tool_call", {"id": tc.id, "name": tc.name, "arguments": tc.arguments})
                emit("tool_result", {
                    "id": record.id, "name": record.name, "task_id": record.task_id,
                    "status": record.status, "summary": record.summary, "error": record.error,
                })
                if record.status == "tool_budget_exceeded":
                    # 核心的刹车（会话累计触顶）：终态，停止循环如实收尾
                    return ChatOutcome(
                        text=text, finish_reason="tool_budget_exceeded",
                        iterations=iteration, untrusted=untrusted, model=model, **usage,
                        thinking="\n\n".join(thinking_parts),
                        tool_calls=tuple(records),
                    )
                # 结果回填：外部数据 → 过 L1+L2（结果与错误都不可信地包装）
                payload = {k: v for k, v in record.__dict__.items() if v}
                messages.append(Message(
                    role="tool", content=mark_untrusted(json.dumps(payload, ensure_ascii=False)),
                    tool_call_id=tc.id,
                ))
                untrusted = True

        return ChatOutcome(
            text=text, finish_reason="iteration_limit", iterations=iter_cap,
            untrusted=untrusted, model=model, **usage,
            thinking="\n\n".join(thinking_parts), tool_calls=tuple(records),
        )

    # ------------------------------------------------------------------
    def _with_references(self, content: str, peer: Any, enabled: bool) -> str:
        """把本机知识库的相关资料挂在问题前面；**没命中就原样返回问题**。

        为什么挂在用户消息前面而不是塞进 system：system 是行为边界（相当于
        "法律"），每轮都变会让它失去"稳定边界"的意义；参考资料是**本轮的事实**，
        属于用户消息的一部分。

        检索失败与"命中 0 条"在这里走同一条路（都不注入）—— 对使用者来说
        "没查到资料"是同一个结果，如实照常回答即可，不必把内部原因摊在他面前
        （原因在 stderr 与核心日志里，排障的人找得到）。
        """
        if not enabled:
            return content
        block = build_reference_block(search_knowledge(peer, content))
        if not block:
            return content
        return f"{block}\n\n{content}"

    # ------------------------------------------------------------------
    def _chat_with_retry(self, messages: list[Message], caps: ChatLimits,
                         emit: Callable[[str, dict[str, Any]], None],
                         step: int = 0) -> ChatReply:
        """流式调模型：增量即推（打字机效果）；按上限重试"可重试"的错误。

        ⚠️ 已经吐过增量的尝试**不重试**：重试意味着从头再来，
        界面上已经出现的那段文字会重复 —— 宁可失败得诚实，不成功得错乱。
        思考增量同理（它同样已经上屏了），吐过思考也不重试。

        二批（P0-1/P0-3）新增两件事：
        - 重试**不再静默**：每次自动重试都 emit("retry", …) —— 核心转成界面
          事件并落审计（agent_step_retried）。"悄悄重试三次然后失败"是排障时
          最坑的假象来源。
        - 单步超时（step > 0 时启用）：一次尝试的总时长上限，按增量边界检查
          （块间卡死由 provider 的读超时兜底）。超时算 TransportError（可重试）
          —— 3 次重试可跨过瞬时抖动；耗尽走 run() 的 step_failed 收尾。
        """
        last: AIError | None = None
        for attempt in range(caps.max_retries + 1):
            deltas: list[str] = []
            thinking: list[str] = []
            blocks: list[dict[str, Any]] = []
            try:
                usage = None
                finish = ""
                slots: dict[int, dict[str, str]] = {}
                # 单步超时（二批 P0-3）：一次尝试的**总时长**上限，按增量边界
                # 检查。step_timeout_seconds=0（对话路径）= 不限，行为不变。
                deadline = (time.monotonic() + caps.step_timeout_seconds
                            ) if caps.step_timeout_seconds else None
                for chunk in self._provider.chat_stream(ChatRequest(
                    messages=tuple(messages), model=self._model, tools=self._tools,
                    thinking=self._thinking,
                )):
                    if deadline is not None and time.monotonic() > deadline:
                        raise TransportError(
                            f"单步超过 {caps.step_timeout_seconds} 秒没有完成",
                            what_i_was_doing="等模型回这一步")
                    if chunk.thinking_delta:
                        thinking.append(chunk.thinking_delta)
                        emit("thinking", {"delta": chunk.thinking_delta})
                    if chunk.thinking_block is not None:
                        blocks.append(chunk.thinking_block)
                    if chunk.delta:
                        deltas.append(chunk.delta)
                        emit("delta", {"delta": chunk.delta})
                    if chunk.usage is not None:
                        usage = chunk.usage
                    if chunk.finish_reason:
                        finish = chunk.finish_reason
                    tc_delta = chunk.tool_call_delta
                    if tc_delta is not None:
                        slot = slots.setdefault(tc_delta.index, {"id": "", "name": "", "arguments": ""})
                        if tc_delta.id:
                            slot["id"] = tc_delta.id
                        if tc_delta.name:
                            slot["name"] = tc_delta.name
                        if tc_delta.arguments_delta:
                            slot["arguments"] += tc_delta.arguments_delta
                tool_calls = tuple(
                    ToolCall(id=s["id"], name=s["name"], arguments=s["arguments"])
                    for _, s in sorted(slots.items())
                )
                return ChatReply(text="".join(deltas), thinking="".join(thinking),
                                 thinking_blocks=tuple(blocks), finish_reason=finish or "stop",
                                 tool_calls=tool_calls, usage=usage)
            except AIError as exc:
                last = exc
                if deltas or thinking or blocks or not exc.retryable or attempt == caps.max_retries:
                    raise
                # 重试心跳（二批 P0-1）：attempt 是 0 基循环下标，即将进行的是
                # 第 attempt+1 次重试（1 起）。
                emit("retry", {"step": step, "attempt": attempt + 1,
                               "max": caps.max_retries, "error": str(exc)})
                # 退避：限流类失败立刻重打只会再撞墙 —— 指数退避（封顶 4s）。
                time.sleep(min(_RETRY_BACKOFF_BASE * (2 ** attempt), 4.0))
                continue
        raise last  # pragma: no cover — 循环内要么 return 要么 raise

    def _invoke_tool(self, tc: ToolCall, peer: Any, project_id: str,
                     session_id: str, untrusted: bool,
                     step_timeout: int = 0) -> ToolCallRecord:
        """把模型的一次工具调用翻译成 tool.invoke。

        ⚠️ project_id 来自**会话**（核心传进来的），不来自模型 ——
        "在哪个项目里干活"不是模型能选的。模型只给 target / ports。

        ⚠️ `untrusted` 如实上报"本轮上下文是否已含外部内容"（L3 权限降级的
        轮内判据，设计 §5.10.2）：工具结果回填后、回复落账前，核心查库查不到
        这个状态 —— 这段空窗正是注入攻击的窗口。判据在核心，这里只报事实。
        """
        try:
            args = json.loads(tc.arguments) if tc.arguments.strip() else {}
        except json.JSONDecodeError:
            # 软错误自纠：不合法的参数原样回喂，模型下一轮自己修
            return ToolCallRecord(id=tc.id, name=tc.name, arguments=tc.arguments,
                                  error=_INVALID_ARGS)
        if not isinstance(args, dict):
            return ToolCallRecord(id=tc.id, name=tc.name, arguments=tc.arguments,
                                  error=_INVALID_ARGS)
        # 其余参数原样递给核心（★ 2026-10-26 tool.invoke 全参数化）：
        # target / ports 走下面的专字段，剩下的（如 httpreq 的 method/headers/body）
        # 打包进 `args`。**只搬运不判形状** —— 每个工具接受什么键由核心登记表的
        # InvokeConfigKeys 白名单管（fail-closed），这里再判一份就是第二个真相源。
        extra = {k: v for k, v in args.items() if k not in ("target", "ports")}
        # 等待上限（二批 P0-3）：配置了单步超时就用它（工具调用也算一步）；
        # 没配（对话路径）沿用对齐核心 10min+30s 的 660s —— 真机验收缺陷②的
        # 修法保持不变。⚠️ 两者语义不同：660s 必须**等得比核心久**（核心在等
        # 终态，Python 先挂 = 假超时）；步超时是**主动刹车** —— 到点如实告诉
        # 模型"任务仍在后台"，不谎报失败（任务的终态与审计照常落在核心）。
        wait = float(step_timeout) if step_timeout else TOOL_INVOKE_TIMEOUT_SECONDS
        try:
            result = peer.call("tool.invoke", {
                "project_id": project_id,
                "tool": tc.name,
                "target": args.get("target", ""),
                "ports": args.get("ports") or [],
                "args": extra,
                "session_id": session_id,
                "untrusted_context": untrusted,
            }, timeout=wait)
        except Exception as exc:  # noqa: BLE001 —— 核心的拒绝原样成为工具结果
            code = getattr(exc, "code", None)
            message = getattr(exc, "message", str(exc))
            if code == CODE_TOOL_BUDGET:
                return ToolCallRecord(id=tc.id, name=tc.name, arguments=tc.arguments,
                                      status="tool_budget_exceeded", error=message)
            if isinstance(exc, TimeoutError):
                # 步超时打在工具等待上（二批 P0-3）：话术必须诚实 —— 任务没死，
                # 只是没等到终态。不重试（重复发射有副作用的调用是 P0-1 红线）；
                # 模型可以换路径跟进，或等下一轮再看。
                message = (f"工具等待超过 {int(wait)} 秒未拿到终态，"
                           "任务可能仍在后台执行（结果稍后可在任务中心查看）——"
                           "不要重复提交同一目标，可换其他方式推进")
                return ToolCallRecord(id=tc.id, name=tc.name, arguments=tc.arguments,
                                      error=message)
            return ToolCallRecord(id=tc.id, name=tc.name, arguments=tc.arguments,
                                  error=message)
        if not isinstance(result, dict):
            return ToolCallRecord(id=tc.id, name=tc.name, arguments=tc.arguments,
                                  error="工具结果不是约定形状")
        return ToolCallRecord(
            id=tc.id, name=tc.name, arguments=tc.arguments,
            task_id=str(result.get("task_id", "")),
            status=str(result.get("status", "")),
            summary=str(result.get("summary", "")),
            error=str(result.get("error", "")) if result.get("error") else "",
        )
