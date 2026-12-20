"""模型适配层的统一数据结构。

## 为什么自己定义一套，而不是直接用各家 SDK 的对象

`ai/llm/` 的职责是**把 N 家模型的差异挡在下面**。
如果上层拿到的是 `openai.types.chat.ChatCompletionChunk`，
那换一家就得改上层 —— 适配层等于白做，只是多了一层转发。

所以这里定义的是本项目自己的最小词汇表，各家 provider 负责在
自己的实现里做双向翻译。上层的代码永远只认这几个类型。

## 为什么全部 frozen（不可变）

一次对话里，"发给模型的消息"和"模型回来的增量"都是**证据**：
它们要进会话记录、要进审计、要在三个月后解释"当时为什么允许它调这个工具"。
可变对象在这里只会制造一类难查的 bug：某处顺手改了它，另一处读到的就不是原样了。

## `ToolCall.arguments` 为什么是字符串而不是 dict

模型返回的参数**不保证是合法 JSON**（尤其是流式下，分片拼到一半时）。
把它在适配层就 `json.loads()` 会让"拼到一半"的中间态直接抛异常。
保持字符串原样透出，由上层决定"什么时候解析、解析失败怎么让模型自纠" ——
参考实现也是这么做的（参数解析失败回喂模型，不让整个对话崩掉）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

#: 四类角色。`tool` 是"工具执行结果回填给模型"的那条消息。
Role = Literal["system", "user", "assistant", "tool"]


@dataclass(frozen=True)
class ToolCall:
    """模型决定要调用的一个工具。"""

    id: str
    name: str
    arguments: str = ""


@dataclass(frozen=True)
class Message:
    """一条消息。

    同一个类型同时承担四种角色，靠字段组合区分：
    - `system` / `user`：只用 `content`
    - `assistant`：`content`（可能为空）+ `tool_calls`（可能为空）
    - `tool`：`content`（工具结果）+ `tool_call_id`（回填给哪一次调用）

    `thinking_blocks` 是**要原样回传给同一服务商的思考块证据**（第十一批）。
    目前只有 Anthropic 需要它：思考模式下"带着 tool_use 的最后一条 assistant
    消息必须以思考块开头"，丢了就 400。OpenAI 兼容端恰恰相反 ——
    reasoning_content 明确**不许**回传（各家文档口径），所以这里恒为空。
    字段里放的是服务商的原始块（含签名），由 Anthropic 适配层原样消费。
    """

    role: Role
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str = ""
    thinking_blocks: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class ToolSpec:
    """暴露给模型的一个工具。

    `parameters` 是 JSON Schema（`{"type":"object","properties":{...}}`）。
    ⚠️ 本层不校验它合不合法 —— 工具规格的唯一出处是核心的登记表，
    这里只是把它翻译成各家协议要的形状。
    """

    name: str
    description: str
    parameters: dict[str, Any] = field(default_factory=dict)
    # 核心能力注册表的稳定标识（如 knowledge.search）。非空表示这个工具
    # 走 capability.invoke；空表示它仍是智能体运行的技能工具（tool.invoke）。
    # ⚠️ 只做协议搬运，是否允许调用由核心统一入口判定。
    capability_id: str = ""


@dataclass(frozen=True)
class ChatRequest:
    """一次模型调用的全部输入。

    注意这里**没有** `model` 之外的路由信息：用哪家服务、连哪个地址，
    在 `ChatProvider` 构造时就定好了。一次请求中途换服务商是不允许的 ——
    那样"这轮对话用的什么模型"会变成一笔糊涂账。
    """

    messages: tuple[Message, ...]
    model: str
    tools: tuple[ToolSpec, ...] = ()
    temperature: float = 0.3
    max_tokens: int = 4096
    # 通道的「思考」开关（第十一批）：true = 请求层面尽量让模型输出思考过程。
    # Anthropic：带 thinking 参数（预算与温度约束见适配层）；OpenAI 兼容：
    # **不发私有参数**（未知字段在严格的实现上直接 400），思考是否出现取决于
    # 模型本身（DeepSeek-R1 等天然吐 reasoning_content）—— 开关只保证"吐了就解析"。
    thinking: bool = False


@dataclass(frozen=True)
class Usage:
    """token 用量。

    ⚠️ 流式下**多数服务商不返回真实用量**（要额外开一个开关，而那个开关
    不是所有兼容实现都支持）。所以拿到 `None` 是常态，上层要按"估算"处理，
    不能当成 0 记进账。
    """

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


@dataclass(frozen=True)
class ToolCallDelta:
    """工具调用在流式下是**分片**到达的。

    一次工具调用会被拆成好几帧：先给 `id` 和 `name`，再一段段给
    `arguments` 的 JSON 片段。`index` 用来把同一通调用的分片归到一起
    （一次回复可能同时决定调多个工具）。
    """

    index: int
    id: str = ""
    name: str = ""
    arguments_delta: str = ""


@dataclass(frozen=True)
class ChatChunk:
    """流式增量的一帧。

    字段都可能是空的 —— 一帧里可能只有文本、只有思考、只有工具分片、
    或者只有一个 `finish_reason`。上层要按"有就处理"的写法消费。
    """

    delta: str = ""
    # 思考增量（第十一批）：模型答前先想的那段话，同样分帧到达
    thinking_delta: str = ""
    # 一块**完整**的思考块证据（Anthropic 在 content_block_stop 时才凑齐
    # 签名）。要原样回传给服务商，见 `Message.thinking_blocks` 的说明。
    thinking_block: dict[str, Any] | None = None
    tool_call_delta: ToolCallDelta | None = None
    finish_reason: str | None = None
    usage: Usage | None = None


@dataclass(frozen=True)
class ChatReply:
    """把流折叠起来之后的完整回复（非流式场景用）。"""

    text: str = ""
    thinking: str = ""
    thinking_blocks: tuple[dict[str, Any], ...] = ()
    tool_calls: tuple[ToolCall, ...] = ()
    finish_reason: str = ""
    usage: Usage | None = None
