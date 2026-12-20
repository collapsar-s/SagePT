"""AI 进程入口：`python -m ai --data-root <目录>`。

被 Go 核心拉起（`core/internal/aibridge/supervisor.go`），在 stdin/stdout 上跑
stdio JSON-RPC 2.0 —— **stdout 是专线独占的**，任何 print 都不许碰它；
日志一律走 stderr（由核心搬到自己的日志里，带 [ai] 前缀）。

本进程登记的专线方法（**没实现的不登记** —— serve 的 handlers 注册表本身
就挡住了"声明了但没实现"）：

    health.ping  —— 探活 + 配置体检。进程活着（ok）与配置能用（config_ok）
    是两件事，分开报："AI 进程在跑但配置写坏了"和"AI 进程没起来"
    混在一起是排障灾难。
    llm.chat     —— 流式对话主循环（第六批起）。**本轮可用的工具清单由核心
    随请求下发**（`tools` 字段，2026-09-28）—— 本层只翻译、不判断给哪些。
    agent.run    —— 智能体运行主循环（2026-09-28 智能体批）。**复用 llm.chat
    同一条循环链**（Assistant.run），差异只有 system prompt / 目标驱动 / 可中止；
    能力清单同样由核心随载荷下发（agent_skills 绑定的技能里当前启用的那部分）。
    agent.cancel —— 停下一次智能体运行（跨线程经取消登记表通知 agent.run）。
    workflow.draft —— 一句话生成流程草稿（P2-⑥，2026-10-11）：核心传描述与
      登记工具清单，AI 产一版定义 JSON 信封；校验与回喂重试在核心侧。
    vector.rebuild —— 手动触发一轮向量建索引（2026-10-03 向量批批次③）。
    **异步**：立即回执，索引在后台线程跑，进度经 knowledge.vector_report
    如实报给核心落库；已在跑时回 started=false，绝不并发跑两轮。
    `fresh=true`（批次⑤）= 换模型后的强制全量重建：先清空向量库再重跑
    （核心侧已先把状态表打回 pending 并撤销模型指纹登记）。
    vector.reconcile —— 手动对账（批次⑤）：清向量库里"核心已无此文档"的孤儿向量，
    **同步**返回清了几条；未完成项受保护，不需要模型。
    vector.status —— 本机模型状态（批次⑤，设置页常驻面板）：ready / missing / invalid，
    只读零出网；deep=true 时做完整 sha256（手动放置后的即时体检）。
    vector.place_model —— 离线手动放置模型（批次⑤）：把源目录的模型文件拷进本机
    模型目录并过同一套 sha256 安检（模型目录由本进程独占，界面只递源目录）。
    vector.download_model —— 手动下载语义模型（2026-10-04 所有者裁定「改自动为
    手动」：启动绝不自动出网，弹窗告知 + 人点了才开始）。**异步**：立即回执，
    下载在后台线程跑；结论（成功 / 失败+原因）写出网台账，成功后自动开始建索引。
    vector.delete_model —— 删除本机语义模型（2026-10-04，破坏性）：模型文件 +
    向量库一并删，正在下载 / 建索引时拒绝；核心收到 ok 才收尾状态。

启动路径上另有两件后台事（2026-10-03 向量批；下载件 2026-10-04 改手动）：
- 启动只做**零出网**的模型快检：模型已在位 → 放行建索引 watch；不在位 →
  watch 挂起，等「手动下载 / 手动放置」的结论（绝不自动下载）。
- 向量建索引 watch（`ai/embedding/indexer.py`）：定时（10 分钟）问核心有没有
  待向量化文档，有且模型可用才真干活；幂等可重跑，崩溃遗留的 in_progress
  下轮自动接手。开发/验收用 `SAGEPT_VECTOR_PIPELINE=0` 整体关闭。
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
from pathlib import Path

from ai.core.config import load_channels, repo_root
from ai.core.credentials import load_channel_key
from ai.llm.types import Message, ToolSpec
from ai.core.errors import AIError
from ai.protocols import serve

logger = logging.getLogger("ai")

#: 向量建索引 watch 的巡检间隔。巡检本身是一次极轻的专线往返；
#: 有活才真跑（单飞锁保证与 vector.rebuild 不并发）。
_VECTOR_WATCH_INTERVAL_SECONDS = 600

#: 向量管线的进程级共享状态：data_root 与 watch 线程持有的 indexer 实例。
#: vector.rebuild handler 复用同一实例 —— 单飞锁在类上，跨实例也安全。
_VECTOR_STATE: dict = {"data_root": None, "indexer": None}

#: 模型获取**有结论**（下载成功 / 下载失败 / 手动放置成功 / 启动快检就在位）
#: 后置位。建索引 watch 挂起等它 —— 别在"模型还没有 / 正在下"的时候白跑一轮
#: 然后睡 600s（2026-10-03 批次⑥ 真机验收发现：那样下载完最多还要等 10 分钟）。
#: ⚠️ 2026-10-04 改自动为手动后，启动不再有下载线程 —— 这个事件只由
#: 「启动快检就在位 / vector.download_model 结论 / vector.place_model 成功」置位；
#: 没模型且用户不下载时它一直不置位，watch 挂着即可（没有模型就没有活可干）。
_MODEL_DOWNLOAD_CONCLUDED = threading.Event()


def _tool_description(item: dict) -> str:
    """把清单项拼成**给模型看的**一句话说明。

    核心下发的是事实（显示名 / 说明 / 风险级别），怎么措辞是这一层的事
    （与"错误措辞留在调用方"同一条分工）。风险级别原样带上、不翻中文 ——
    模型判断"要不要先问使用者一句"用的就是它。
    """
    name = str(item.get("display_name") or item.get("alias") or "").strip()
    desc = str(item.get("description") or "").strip()
    risk = str(item.get("risk_level") or "").strip()
    text = f"{name}：{desc}" if name and desc else (name or desc)
    if risk:
        text = f"{text}（风险级别 {risk}）"
    return text


def _tool_specs(raw: object) -> tuple[ToolSpec, ...]:
    """把核心下发的能力清单翻成模型侧的工具规格。

    ⚠️ **只翻译，不判断** —— 给不给、给哪些由核心决定（唯一出处
    `core/internal/tools.AITools`）。这里既不过滤风险级别、也不补默认工具：
    在这一层再补一份判据，就是第二个真相源（本项目同类缺陷已出过两次）。

    形状不对的项**跳过**而不是抛错：核心是清单的唯一出处，它给了形状不对的东西
    属于核心侧缺陷；这里把它变成"少一个工具"，比让整轮对话起不来好。
    """
    if not isinstance(raw, list):
        return ()
    out: list[ToolSpec] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        alias = str(item.get("alias") or "").strip()
        if not alias:
            continue
        params = item.get("parameters")
        out.append(ToolSpec(
            name=alias,
            description=_tool_description(item),
            parameters=params if isinstance(params, dict) else {},
        ))
    return tuple(out)

#: Python 侧允许调用核心的方法白名单（fail-closed，§8.2 铁律 3）。
#: - `tool.invoke`：AI 调工具 / 调数据的**唯一入口** —— 核心侧把它翻译成
#:   一次建任务（工具登记校验、幂等、限速、审计三段式全在里面）。
#: - `knowledge.search`（2026-10-02，知识库二批前置）：查本机知识库的**只读**
#:   入口 —— 让回答带得出处（见 `ai/retrieval/`）。只读、不建任务、不写库。
#: - `knowledge.chunks` / `knowledge.vector_report`（2026-10-03，向量批批次③）：
#:   建索引的取数（只读）与**向量状态上报**。后者写的是状态表
#:   （vector_status / vector_collections），不是知识库内容 —— 设计既定降级
#:   「状态表 + 对账」的核心侧通道；知识库**内容**的写入口永远不进这里。
#: 两侧白名单必须同源（`core/internal/aibridge/whitelist.go`），由
#: tests/unit/test_ai_protocols.py 的用例钉住；少一条真机就 fail-closed 被拒。
OUTBOUND_ALLOWED = frozenset({
    "tool.invoke", "knowledge.search", "knowledge.chunks", "knowledge.vector_report",
})


def _build_chat_assistant(
    data_root: Path, channel_id: str = "", tools: tuple = (),
    system_prompt: str | None = None,
) -> tuple:
    """按指定通道构造会话服务的执行件（provider + model 名 + 本轮工具清单）。

    `channel_id` 空 = 默认通道（核心不指定时的兼容口径，sageptctl 等照旧）；
    指定了不存在的通道 → ConfigError 带着现有通道清单原样抛回 ——
    排障的人要知道"现在有哪些可用的"。

    `tools` 由核心随本轮请求下发（`_tool_specs` 翻好）——
    ⚠️ 它决定"模型这一轮能看见哪些能力"。空元组意味着模型只能回答、不能动手，
    这是**合法状态**（比如核心没登记任何工具），不是错误。

    `system_prompt` 覆盖默认的助手提示词（智能体用：基座纪律 + 使用者写的目标
    与约束，见 ai/agents/prompt.py）；None = 助手原样。

    拆成独立函数只为测试可注入（monkeypatch 本函数即可用假 provider 跑全链）。
    """
    from ai.assistant.prompt import SYSTEM_PROMPT
    from ai.assistant.service import Assistant
    from ai.llm import build_provider

    channels = load_channels(repo_root())
    channel = channels.default() if not channel_id else channels.get(channel_id)
    api_key = load_channel_key(
        data_root, channel.channel_id, is_default=channel.channel_id == channels.default_id
    )
    provider = build_provider(channel, api_key)
    return Assistant(
        provider, model=channel.model, tools=tuple(tools),
        system_prompt=system_prompt if system_prompt is not None else SYSTEM_PROMPT,
    ), channel


def _llm_chat(params: dict, peer) -> dict:
    """流式对话主入口（llm.chat）：核心已做完准备与刹车配置，这里跑循环。

    - 流式增量经 `peer.notify("llm.chunk"/"tool.call"/"tool.result", …)` 推回
      （req_id 由门面自动带上，与请求严格配对）；
    - 错误**必须带"想做什么"**（项目硬约定）：AIError 的 str() 天然带
      "（想…）"，转 RPCError 时原样保留。
    """
    from ai.assistant.service import Assistant, ChatLimits
    from ai.core.errors import AIError
    from ai.protocols.messages import RPCError, CODE_INTERNAL_ERROR

    content = str(params.get("content", "")).strip()
    session_id = str(params.get("session_id", ""))
    if not content:
        raise RPCError(CODE_INTERNAL_ERROR, "llm.chat 缺 content —— 没有要回答的问题")
    history = tuple(
        Message(role=str(h.get("role", "user")), content=str(h.get("content", "")))
        for h in (params.get("history") or [])
    )
    raw_limits = params.get("limits") or {}
    limits = ChatLimits(
        max_iterations=int(raw_limits.get("max_iterations") or 10),
        max_retries=int(raw_limits.get("max_retries") or 3),
    )

    data_root = _data_root(None)
    try:
        # channel_id 由界面随本轮请求带来（对话内换模型，第九批）；
        # 空 = 默认通道 —— 契约口径见 ai.proto ChatRequest.channel_id。
        # tools 由核心随本轮请求下发（2026-09-28）：在此之前载荷里没有这一项，
        # 于是模型拿不到任何工具、只会用嘴回答 —— 见 _tool_specs 的注释。
        assistant, _channel = _build_chat_assistant(
            data_root,
            str(params.get("channel_id") or "").strip(),
            _tool_specs(params.get("tools")),
        )
    except AIError as exc:
        # 通道 / 密钥问题也是"想做什么"的一部分 —— 排障的人要知道查哪里
        raise RPCError(CODE_INTERNAL_ERROR,
                       f"想调用模型服务回答你的问题时：{exc}") from exc

    def on_event(kind: str, payload: dict) -> None:
        method = {"delta": "llm.chunk", "thinking": "llm.thinking",
                  "tool_call": "tool.call", "tool_result": "tool.result",
                  "iteration": "iteration",
                  # 重试心跳（二批）：核心对话侧对认不得的通知原样忽略
                  # （ai_chat.go 担保），转发安全；对话界面暂不展示，留痕在审计。
                  "retry": "llm.retry"}[kind]
        peer.notify(method, payload)

    # 取消源：真门面（serve 构造）恒有 cancelled；单测桩没有 = 没有取消源。
    stop_check = getattr(peer, "cancelled", None)
    try:
        outcome = assistant.run(
            content=content,
            session_id=session_id,
            history=history,
            peer=peer,
            project_id=str(params.get("project_id") or ""),
            limits=limits,
            on_event=on_event,
            # 中止（10-27 bug 审查 #7）：对端放弃等待（桥接层取消帧）→
            # 迭代开头与工具边界如实收尾 —— 取消的对话不再继续真建任务。
            should_stop=stop_check,
            # 知识库二批前置（2026-10-02）：对话开跑前查一次本机知识库，
            # 命中就把资料连同出处挂在问题前面。智能体路径**不开**
            # （目标去查知识库多半是噪声；"给智能体绑知识库"已裁定延后）。
            use_knowledge=True,
        )
    except AIError as exc:
        raise RPCError(CODE_INTERNAL_ERROR, str(exc)) from exc
    return outcome.to_dict()


def _agent_run(params: dict, peer) -> dict:
    """智能体运行主入口（agent.run，2026-09-28 智能体批）。

    与 llm.chat 共用**同一条循环链**（Assistant.run）：能力清单翻译、tool.invoke
    唯一路径、三级刹车、注入防护 L1/L2 全在里面 —— 智能体不另写一份。
    智能体与对话的差异只有三件：

    - system prompt：`AGENT_SYSTEM_PROMPT` 基座（纪律）+ 使用者写的目标与约束；
    - 用户消息 = goal（目标），没有问答式的历史窗口（续跑时 history 是
      核心拼好的**轨迹回放**，见 server.agentResumeHistory）；
    - 可中止：`should_stop` 每轮迭代开头查一次取消登记表（ai/agents/loop.py），
      外加对端放弃等待的取消帧（RequestPeer.cancelled）。
    """
    from ai.agents import loop as agent_loop
    from ai.agents.prompt import AGENT_SYSTEM_PROMPT
    from ai.assistant.service import ChatLimits
    from ai.core.errors import AIError
    from ai.protocols.messages import RPCError, CODE_INTERNAL_ERROR

    run_id = str(params.get("run_id", "")).strip()
    goal = str(params.get("goal", "")).strip()
    if not run_id or not goal:
        raise RPCError(CODE_INTERNAL_ERROR, "agent.run 缺 run_id 或 goal —— 没法跑")

    # 刹车随载荷下发（二批）：七项全部从核心配置解析后的具体值读取 ——
    # T1 批只读了前两项且核心恒发全局默认，智能体自己配的迭代上限与续跑
    # 抬升从未真正到达循环（只改了台账展示）。缺项回默认与核心装填口径一致；
    # finish_on_step_failure 恒 True —— 智能体有「等待确认」态，单步重试耗尽
    # 如实停下等发落，不静默失败（对话路径没有这个态，保持抛错原行为）。
    raw_limits = params.get("limits") or {}
    limits = ChatLimits(
        max_iterations=int(raw_limits.get("max_iterations") or 10),
        max_retries=int(raw_limits.get("max_retries") or 3),
        max_tool_calls=int(raw_limits.get("max_tool_calls") or 0),
        tool_calls_used=int(raw_limits.get("tool_calls_used") or 0),
        iterations_used=int(raw_limits.get("iterations_used") or 0),
        step_timeout_seconds=int(raw_limits.get("step_timeout_seconds") or 0),
        finish_on_step_failure=True,
    )
    # ⚠️ tool.invoke 的 session_id 传 run_id：会话工具调用刹车按它计数、
    # L3 跨轮判据按它查 agent_runs.untrusted（核心侧两条链共用一个入口）。
    session_id = run_id

    # 绑定知识库（★ 0032）：开跑前把知识库相关资料挂在 goal 前面 —— 与对话
    # 路径（llm.chat 的 _with_references）同一条注入路、同一对函数，不另写一份。
    # 检索失败 / 命中 0 条 = 原样照跑（"没查到资料"不该拦住智能体干活）。
    if params.get("use_knowledge"):
        from ai.retrieval import build_reference_block, search_knowledge
        try:
            block = build_reference_block(search_knowledge(peer, goal))
        except Exception:  # noqa: BLE001 - 注入是尽力而为，检索坏了不拦运行
            block = ""
        if block:
            goal = f"{block}\n\n{goal}"

    stop_event = agent_loop.register(run_id)
    try:
        data_root = _data_root(None)
        try:
            # 使用者写的是"目标与硬约束"；纪律基座永远在前（见 prompt.py 的分工）
            custom = str(params.get("system_prompt", "")).strip()
            assistant, _channel = _build_chat_assistant(
                data_root,
                str(params.get("channel_id") or "").strip(),
                _tool_specs(params.get("tools")),
                system_prompt=(AGENT_SYSTEM_PROMPT + "\n\n" + custom) if custom
                else AGENT_SYSTEM_PROMPT,
            )
        except AIError as exc:
            raise RPCError(CODE_INTERNAL_ERROR,
                           f"想调用模型服务跑这次任务时：{exc}") from exc

        history = tuple(
            Message(role=str(h.get("role", "user")), content=str(h.get("content", "")))
            for h in (params.get("history") or [])
        )

        def on_event(kind: str, payload: dict) -> None:
            method = {"delta": "agent.chunk", "thinking": "agent.thinking",
                      "tool_call": "tool.call", "tool_result": "tool.result",
                      "iteration": "iteration",
                      # 重试心跳（二批 P0-1）：核心转界面事件 + 落审计
                      # agent_step_retried —— 重试必须可溯，不许静默。
                      "retry": "agent.retry"}[kind]
            peer.notify(method, payload)

        peer_stop = getattr(peer, "cancelled", None)  # 单测桩可能没有
        try:
            outcome = assistant.run(
                content=goal,
                session_id=session_id,
                history=history,
                peer=peer,
                project_id=str(params.get("project_id") or ""),
                limits=limits,
                on_event=on_event,
                # 两条中止路（10-27 bug 审查 #7）：agent.cancel 的登记表
                # （原有）+ 对端放弃等待的取消帧（GUI 断开/核心放弃 = 没人
                # 在看，继续跑只会继续经 tool.invoke 真建任务）。
                should_stop=lambda: stop_event.is_set()
                or bool(peer_stop and peer_stop()),
            )
        except AIError as exc:
            raise RPCError(CODE_INTERNAL_ERROR, str(exc)) from exc
        return outcome.to_dict()
    finally:
        agent_loop.unregister(run_id)


def _agent_cancel(params: dict, _peer) -> dict:
    """停下一次智能体运行（agent.cancel）。

    **永远返回 result、不抛错** —— "停"这个请求本身没有失败可言：
    cancelled=false 如实说"没有登记的运行在跑"（已收尾 / 进程刚重启过）。
    """
    from ai.agents import loop as agent_loop

    run_id = str(params.get("run_id", "")).strip()
    if not run_id:
        return {"ok": True, "cancelled": False}
    return {"ok": True, "cancelled": agent_loop.cancel(run_id)}


def _data_root(explicit: str | None) -> Path:
    """解析数据根目录：命令行 > 环境变量 > 仓库 data/。

    与界面侧（app.core.config）同一个口径 —— SAGEPT_DATA_ROOT 覆盖是
    开发/验收隔离数据目录的唯一开关，两边不一致就会各看各的库。
    """
    if explicit:
        return Path(explicit).resolve()
    env = os.environ.get("SAGEPT_DATA_ROOT", "").strip()
    if env:
        return Path(env).resolve()
    return repo_root() / "data"


def _health_ping(_params: dict, _peer) -> dict:
    """探活 + 配置体检。**永远返回 result、不抛错** —— 探活问的是"你在吗"，
    "我在，但配置坏了"本身就是有效的回答（带着诚实的 reason）。"""
    root = _resolve_repo_root()
    try:
        channels = load_channels(root)
    except AIError as exc:
        return {"ok": True, "config_ok": False, "reason": str(exc),
                "channels": 0, "default_channel": "", "model": "", "thinking": False}
    # default() 在"配置里没有默认通道"时抛 ConfigError —— 上面的 except 没盖到
    # load 成功之后的取用，所以单独包一次，理由同上：体检要完整，不许半途炸
    try:
        default = channels.default()
    except AIError as exc:
        return {"ok": True, "config_ok": False, "reason": str(exc),
                "channels": len(channels), "default_channel": "", "model": "", "thinking": False}
    return {
        "ok": True,
        "config_ok": True,
        "channels": len(channels),
        "default_channel": default.channel_id,
        "model": default.model,
        "thinking": default.thinking,
    }


def _resolve_repo_root() -> Path:
    """load_channels 的根（configs/ 与 .config/ 相对它）。

    进程由核心拉起，工作目录可能不是仓库根 —— 这里不依赖 CWD，
    用 ai 包自身的位置推（ai/core/config.py 在 <root>/ai/core/ 下）。
    """
    return repo_root()


def _model_readiness_probe(data_root: Path) -> None:
    """启动时的模型快检（2026-10-04 改自动为手动）：**零出网**，只决定 watch 何时放行。

    模型已在位 → 置位结论事件，watch 立刻可以开跑第一轮（批次⑦ 机制：
    "已在位"这条路的建索引不需要等任何下载）；不在位 → **不置位、绝不下载**，
    watch 挂起等「手动下载 / 手动放置」的结论。懒加载 download 模块 ——
    它的 import 必须保持零副作用（不出网、不读模型）。
    """
    from ai.embedding import download as model_download

    if model_download.model_looks_ready(data_root):
        logger.info("模型快检：已在位（零出网）——建索引 watch 放行")
        _MODEL_DOWNLOAD_CONCLUDED.set()
    else:
        logger.info("模型快检：本机没有可用模型 —— 不自动下载（改手动后口径），"
                    "watch 挂起等「下载模型 / 手动放置」的结论")


def _vector_watch(peer) -> None:
    """向量批批次③：建索引 watch。定时问核心有没有活，有且模型可用才跑。

    run_cycle 自带单飞（与 vector.rebuild handler 共享类级锁）与幂等；
    模型不可用返回 model_unavailable —— 如实空转，语义检索未启用是合法状态。

    ⚠️ 第一轮**挂起等模型获取有结论**（`_MODEL_DOWNLOAD_CONCLUDED`）再开跑：
    首启要真下 570MB（实测 173.9s），固定 `sleep(3)` 就开跑必然
    model_unavailable，然后就睡到下一轮巡检 —— 那就是"下载完最多再等 10 分钟"
    的根因（批次⑥ 发现，所有者拍板修）。改手动后（2026-10-04）这个事件由
    「启动快检就在位 / 手动下载结论 / 手动放置成功」置位；用户始终不下载时
    事件一直不置位 —— watch 挂着即可，没有模型就没有活可干。
    """
    from ai.embedding.indexer import VectorIndexer

    indexer = VectorIndexer(_VECTOR_STATE["data_root"], peer)
    _VECTOR_STATE["indexer"] = indexer
    _MODEL_DOWNLOAD_CONCLUDED.wait()
    while True:
        try:
            result = indexer.run_cycle()
            logger.info("向量建索引 watch：%s", result)
        except Exception as exc:  # noqa: BLE001 —— watch 是后台巡检，死了只记不倒
            logger.error("向量建索引 watch 异常（下一轮继续）：%s", exc)
        time.sleep(_VECTOR_WATCH_INTERVAL_SECONDS)


def _vector_rebuild(params: dict, peer) -> dict:
    """vector.rebuild：手动触发一轮建索引（设置页的按钮经核心调到这里）。

    `fresh=true` = 换模型后的强制全量重建：先清空向量库（store.reset_collection）
    再重跑 —— 核心侧已先把状态表打回 pending 并撤销了模型指纹登记，三边合起来
    才是 D-17「换模型强制重建」。

    **异步**：立即回执，不吊着对端等 17 分钟（Payloader 全量的实测量级）。
    """
    from ai.embedding.indexer import VectorIndexer

    indexer = _VECTOR_STATE.get("indexer")
    if indexer is None:
        indexer = VectorIndexer(_VECTOR_STATE["data_root"], peer)
        _VECTOR_STATE["indexer"] = indexer
    if indexer.is_running:
        return {"started": False, "detail": "建索引已在运行中，不重复触发"}
    if bool((params or {}).get("fresh")):
        from ai.embedding.store import VectorStore

        VectorStore(_VECTOR_STATE["data_root"]).reset_collection()
        logger.info("vector.rebuild(fresh)：向量库已清空，开始强制全量重建")
    threading.Thread(target=indexer.run_cycle, daemon=True,
                     name="vector-rebuild").start()
    logger.info("vector.rebuild：后台建索引已触发")
    return {"started": True, "detail": "后台建索引已启动，进度见设置页的索引健康度"}


def _vector_download_model(params: dict, peer) -> dict:
    """vector.download_model：手动下载语义模型（2026-10-04 改自动为手动）。

    **异步**：立即回执，下载在后台线程跑（幂等：已在下载中不再起第二个）；
    结论（成功或失败）置位 `_MODEL_DOWNLOAD_CONCLUDED` —— 成功后建索引
    watch 无需任何手动触发即开跑（批次⑦ 机制的手动版）。已就绪时如实回
    "无需下载"，绝不出网。
    """
    from ai.embedding import download as model_download

    data_root = _VECTOR_STATE["data_root"]
    if model_download.model_looks_ready(data_root):
        return {"started": False,
                "detail": "模型已就绪，无需下载（如刚手动放置，点「重建索引」即可）"}
    result = model_download.start_background_download(
        data_root, logger, done_event=_MODEL_DOWNLOAD_CONCLUDED)
    if result.get("started"):
        logger.info("vector.download_model：后台下载已启动（人工确认后的唯一出网下载）")
    return result


def _vector_reconcile(params: dict, peer) -> dict:
    """vector.reconcile：手动对账（清孤儿向量）。**同步**返回清了几条。"""
    from ai.embedding.indexer import VectorIndexer

    indexer = _VECTOR_STATE.get("indexer")
    if indexer is None:
        indexer = VectorIndexer(_VECTOR_STATE["data_root"], peer)
        _VECTOR_STATE["indexer"] = indexer
    try:
        return indexer.reconcile()
    except Exception as exc:  # noqa: BLE001 —— 对账失败如实回报，不静默
        logger.error("向量对账失败：%s", exc)
        return {"removed": 0, "detail": f"对账失败：{exc}"}


def _vector_status(params: dict, peer) -> dict:
    """vector.status：本机向量子系统状态（设置页常驻面板）。只读、零出网。

    两块事实走同一条回执：
      - 模型能不能用（`download.local_status`）；
      - 建索引这一轮跑到哪了（`indexer.current_run`，2026-10-05「重建索引也要
        进度条」）。
    它们都是"只有 AI 进程知道"的东西（模型文件与向量库都由 AI 独占），分两条
    RPC 只是多一次往返，不会多出任何真相源。
    """
    from ai.embedding import download as model_download
    from ai.embedding import indexer as vector_indexer

    deep = bool((params or {}).get("deep"))
    st = model_download.local_status(_VECTOR_STATE["data_root"], deep=deep)
    st.update(vector_indexer.current_run())
    return st


def _vector_place_model(params: dict, peer) -> dict:
    """vector.place_model：离线手动放置模型（拷贝 + 同一套 sha256 安检）。"""
    from ai.embedding import download as model_download

    source = str((params or {}).get("source_dir") or "").strip()
    if not source:
        return {"ok": False, "problems": ["没有指定模型文件目录"],
                "detail": "请选择模型文件所在目录"}
    data_root = _VECTOR_STATE["data_root"]
    presence = model_download.place_local(data_root, source)
    if presence.ok:
        # 手动放置成功 = 模型获取有了结论 —— 放行建索引 watch（否则 watch 还挂在
        # "等结论"上，放置好的模型要白等一轮巡检）。
        _MODEL_DOWNLOAD_CONCLUDED.set()
        return {"ok": True, "problems": [],
                "detail": f"模型已就位并通过 sha256 校验：{model_download.model_dir(data_root)}"}
    return {"ok": False, "problems": list(presence.problems),
            "detail": "模型校验未通过，未启用（原因见弹窗）"}


def _vector_delete_model(params: dict, peer) -> dict:
    """vector.delete_model：删除本机语义模型（2026-10-04 所有者拍板「能进也能出」）。

    **破坏性**：模型文件 + 向量库内容一并删。两种情况拒绝（原话透传给核心）：
    正在下载 / 正在建索引（单飞与幂等闸都在飞）—— 删了会让在飞动作半途而废。
    顺序 = 先删文件、再清向量库，**都成功才回 ok**；核心收到 ok 才重置状态表
    与撤销登记（fail-closed 顺序，见 knowledge_vector_admin.go 同名注释）。
    """
    from ai.embedding import download as model_download
    from ai.embedding.store import VectorStore, store_exists

    data_root = _VECTOR_STATE["data_root"]
    if model_download.download_in_progress():
        return {"ok": False, "detail": "模型正在后台下载中，等这轮跑完再删"}
    indexer = _VECTOR_STATE.get("indexer")
    if indexer is not None and indexer.is_running:
        return {"ok": False, "detail": "建索引正在进行中，等这轮跑完再删"}

    try:
        presence = model_download.delete_local_model(data_root)
        if not presence.ok:
            return {"ok": False, "detail": "；".join(presence.problems) or "删除失败"}
        # 只在向量库目录已存在时才清 —— 不存在就别凭空建一套空库（副作用纪律）。
        if store_exists(data_root):
            VectorStore(data_root).reset_collection()
    except Exception as exc:  # noqa: BLE001 —— 删除失败如实回报，核心不会动状态
        logger.error("删除模型失败：%s", exc)
        return {"ok": False, "detail": f"删除失败：{exc}"}

    # 内存里缓存着的编码器/向量库一并作废 —— 否则模型文件没了、检索却"还在工作"。
    try:
        from ai.rag.search import invalidate_cache

        invalidate_cache(data_root)
    except Exception as exc:  # noqa: BLE001 —— 缓存失效失败不影响删除结论
        logger.warning("删除后清理检索缓存失败（进程重启前语义路可能仍可用）：%s", exc)

    logger.info("vector.delete_model：模型与向量已删除，语义检索退回未启用")
    return {"ok": True,
            "detail": "模型已删除，语义检索退回未启用（关键词检索与 AI 引用出处照常）；"
                      "需要时点「下载模型」即可重新开始"}


def _start_vector_watch_if_enabled(peer) -> None:
    """on_ready：开发/验收开关关闭时不启动 watch（e2e 不能碰向量管线）。

    ⚠️ 2026-10-04 改自动为手动后，这个开关管的不再是"自动下载"（已拆除），
    而是**整条向量建索引 watch** —— 语义不变：验收环境零向量动作。
    """
    import os

    if os.environ.get("SAGEPT_VECTOR_PIPELINE", "").strip() == "0":
        logger.info("向量建索引 watch 未启动（SAGEPT_VECTOR_PIPELINE=0）")
        return
    threading.Thread(target=_vector_watch, args=(peer,),
                     name="vector-watch", daemon=True).start()


def _rag_search(params: dict, peer) -> dict:
    """rag.search（2026-10-03 向量批批次④）：混合检索的 AI 侧入口。

    界面的混合检索经核心转发到这里（核心不碰向量库 —— Python 独占）：
    语义路在本进程跑（编码 + ChromaDB 查询），关键词路回头调核心，
    RRF 融合在 `ai/rag/`。任何失败都降级纯关键词并**带原因**（D-27 第②道）。
    2026-10-04 分页批：top_k=每页条数，offset=页偏移，响应带 total_hits。
    """
    from ai.rag.search import hybrid_search

    query = str((params or {}).get("query") or "")
    top_k = int((params or {}).get("top_k") or 5)
    offset = int((params or {}).get("offset") or 0)
    return hybrid_search(peer, _VECTOR_STATE.get("data_root"), query,
                         top_k=top_k, offset=offset)


def _workflow_draft(params: dict, peer) -> dict:
    """workflow.draft：一句话生成流程草稿（P2-⑥，核心经 AIBridge 调到这里）。

    薄壳：提示词 / 解析 / 模型调用都在 `ai/workflow_draft.py`（可注入可测）。
    校验与回喂重试循环在**核心侧**（与保存同一份校验本体 —— 图合不合法
    只有一份判据），本 handler 只按描述 + 工具清单（+ 上轮问题）产一版。
    """
    from ai.workflow_draft import generate_draft
    from ai.protocols.messages import RPCError, CODE_INTERNAL_ERROR

    description = str(params.get("description", "")).strip()
    if not description:
        raise RPCError(CODE_INTERNAL_ERROR,
                       "workflow.draft 缺 description —— 没有要生成的描述")
    tools = [{"code": str(t.get("code", "")), "name": str(t.get("name", ""))}
             for t in (params.get("tools") or []) if isinstance(t, dict)]
    skills = [{"id": str(k.get("id", "")), "name": str(k.get("name", ""))}
              for k in (params.get("skills") or []) if isinstance(k, dict)]
    issues = [str(i) for i in (params.get("issues") or [])]
    try:
        envelope = generate_draft(_data_root(None), description, tools, issues, skills)
    except AIError as exc:
        raise RPCError(CODE_INTERNAL_ERROR, str(exc)) from exc
    return envelope


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ai", description="SagePT AI 进程（stdio JSON-RPC）")
    parser.add_argument("--data-root", default=None, help="数据根目录（默认 SAGEPT_DATA_ROOT 或仓库 data/）")
    parser.add_argument("--log-level", default="INFO", help="stderr 日志级别")
    args = parser.parse_args(argv)

    logging.basicConfig(
        stream=sys.stderr,
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        # ⚠️ 不要自己加 [ai] 前缀 —— 核心搬运 stderr 时统一加（前缀两遍没法看）
        format="%(levelname)s %(name)s: %(message)s",
    )

    data_root = _data_root(args.data_root)
    logger.info("AI 进程已启动（stdio JSON-RPC · 数据目录 %s）", data_root)
    # 2026-10-04 改自动为手动：启动**绝不下载**，只做零出网快检（决定 watch 放行）。
    _model_readiness_probe(data_root)

    handlers = {
        "health.ping": _health_ping,
        "llm.chat": _llm_chat,
        "agent.run": _agent_run,
        "agent.cancel": _agent_cancel,
        "vector.rebuild": _vector_rebuild,
        "vector.reconcile": _vector_reconcile,
        "vector.status": _vector_status,
        "vector.place_model": _vector_place_model,
        "vector.download_model": _vector_download_model,
        "vector.delete_model": _vector_delete_model,
        "rag.search": _rag_search,
        "workflow.draft": _workflow_draft,
    }
    _VECTOR_STATE["data_root"] = data_root
    try:
        serve(sys.stdin.buffer, sys.stdout.buffer, handlers,
              outbound_allowed=OUTBOUND_ALLOWED, on_ready=_start_vector_watch_if_enabled)
    except Exception as exc:  # noqa: BLE001 —— 主循环崩溃要把原因送到 stderr（核心会搬）
        logger.error("专线主循环异常退出：%s", exc)
        return 1
    logger.info("专线已关闭（对端断开），AI 进程退出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
