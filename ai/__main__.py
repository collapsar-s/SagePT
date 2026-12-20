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
    vector.scope_search —— 核心按当前项目允许集合调用，只返回候选
    chunk_id/doc_id/distance；正文由核心回查 SQLite。
    vector.scope_index —— 核心推送已解析作用域的待索引文档，按作用域集合写入。
    vector.scope_reconcile —— 只在显式作用域集合内清理孤儿向量。
    vector.status —— 本机模型状态（批次⑤，设置页常驻面板）：ready / missing / invalid，
    只读零出网；deep=true 时做完整 sha256（手动放置后的即时体检）。
    vector.place_model —— 离线手动放置模型（批次⑤）：把源目录的模型文件拷进本机
    模型目录并过同一套 sha256 安检（模型目录由本进程独占，界面只递源目录）。
    vector.download_model —— 手动下载语义模型（2026-10-04 所有者裁定「改自动为
    手动」：启动绝不自动出网，弹窗告知 + 人点了才开始）。**异步**：立即回执，
    下载在后台线程跑；结论（成功 / 失败+原因）写出网台账，成功后自动开始建索引。
    vector.delete_model —— 删除本机语义模型（2026-10-04，破坏性）：模型文件 +
    向量库一并删，正在下载 / 建索引时拒绝；核心收到 ok 才收尾状态。

启动路径上的模型快检（2026-10-03 向量批；下载件 2026-10-04 改手动）：
- 启动只做**零出网**的模型快检；不在位时不自动下载，等使用者手动下载/放置。
- 旧全局向量集合与无作用域 watch 已删除；向量索引只由核心按作用域推送
  （`vector.scope_index`）并同步完成。
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from ai.core.config import load_channels, repo_root
from ai.core.credentials import load_channel_key
from ai.llm.types import Message, ToolSpec
from ai.core.errors import AIError
from ai.protocols import serve

logger = logging.getLogger("ai")

#: 向量作用域请求只读该数据根。
_VECTOR_STATE: dict = {"data_root": None}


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
            capability_id=str(item.get("capability_id") or "").strip(),
        ))
    return tuple(out)

#: P3 只放行携带核心执行授权的显式回调；旧的无作用域知识/向量方法继续
#: 禁止进入白名单。两侧白名单同源由单元测试共同钉住。
OUTBOUND_ALLOWED = frozenset({
    "execution.check",
    "capability.invoke",
    "tool.invoke",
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
    execution_auth = str(
        params.get("execution_auth") or params.get("run_id") or ""
    ).strip()
    if not execution_auth:
        raise RPCError(CODE_INTERNAL_ERROR, "llm.chat 缺 execution_auth —— 核心未签发执行授权")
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
            history=history,
            peer=peer,
            execution_auth=execution_auth,
            limits=limits,
            on_event=on_event,
            # 中止（10-27 bug 审查 #7）：对端放弃等待（桥接层取消帧）→
            # 迭代开头与工具边界如实收尾 —— 取消的对话不再继续真建任务。
            should_stop=stop_check,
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

    execution_auth = str(
        params.get("execution_auth") or params.get("run_id") or ""
    ).strip()
    goal = str(params.get("goal", "")).strip()
    if not execution_auth or not goal:
        raise RPCError(CODE_INTERNAL_ERROR, "agent.run 缺 execution_auth 或 goal —— 没法跑")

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
    # 知识检索由模型按需调用受项目作用域约束的 knowledge.* 能力
    # （capability.invoke）；旧无作用域预检索与兼容开关已整体删除（P5）。

    stop_event = agent_loop.register(execution_auth)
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
                history=history,
                peer=peer,
                execution_auth=execution_auth,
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
        agent_loop.unregister(execution_auth)


def _agent_cancel(params: dict, _peer) -> dict:
    """停下一次智能体运行（agent.cancel）。

    **永远返回 result、不抛错** —— "停"这个请求本身没有失败可言：
    cancelled=false 如实说"没有登记的运行在跑"（已收尾 / 进程刚重启过）。
    """
    from ai.agents import loop as agent_loop

    execution_auth = str(
        params.get("execution_auth") or params.get("run_id") or ""
    ).strip()
    if not execution_auth:
        return {"ok": True, "cancelled": False}
    return {"ok": True, "cancelled": agent_loop.cancel(execution_auth)}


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
    """启动时的模型快检（**零出网**）：只记录本机模型是否就位，不改状态。"""
    from ai.embedding import download as model_download

    if model_download.model_looks_ready(data_root):
        logger.info("模型快检：已在位（零出网）")
    else:
        logger.info("模型快检：本机没有可用模型 —— 不自动下载（改手动后口径）")


def _vector_download_model(params: dict, peer) -> dict:
    """vector.download_model：手动下载语义模型（异步回执；已就绪时绝不出网）。"""
    from ai.embedding import download as model_download

    data_root = _VECTOR_STATE["data_root"]
    if model_download.model_looks_ready(data_root):
        return {"started": False,
                "detail": "模型已就绪，无需下载（如刚手动放置，点「重建索引」即可）"}
    result = model_download.start_background_download(data_root, logger)
    if result.get("started"):
        logger.info("vector.download_model：后台下载已启动（人工确认后的唯一出网下载）")
    return result


def _vector_status(params: dict, peer) -> dict:
    """vector.status：本机向量子系统状态（设置页常驻面板）。只读、零出网。

    两块事实走同一条回执：
      - 模型能不能用（`download.local_status`）；
      - 建索引这一轮跑到哪了（`indexer.current_run`）。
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
    from ai.embedding import indexer as vector_indexer
    from ai.embedding.store import VectorStore, store_exists

    data_root = _VECTOR_STATE["data_root"]
    if model_download.download_in_progress():
        return {"ok": False, "detail": "模型正在后台下载中，等这轮跑完再删"}
    if vector_indexer.is_running():
        return {"ok": False, "detail": "建索引正在进行中，等这轮跑完再删"}

    try:
        presence = model_download.delete_local_model(data_root)
        if not presence.ok:
            return {"ok": False, "detail": "；".join(presence.problems) or "删除失败"}
        # 只在向量库目录已存在时才清 —— 不存在就别凭空建一套空库（副作用纪律）。
        if store_exists(data_root):
            VectorStore(data_root).clear_all_collections()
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


def _vector_scope_search(params: dict, _peer) -> dict:
    """vector.scope_search：核心按当前项目允许集合查询语义候选。

    只接受明确的 collections 与 allowed_doc_ids（二者缺一 fail-closed），
    绝不回退到旧的无作用域集合。返回仅有 chunk_id/doc_id/distance。
    """
    from ai.rag.search import scoped_semantic_candidates

    raw_collections = (params or {}).get("collections")
    raw_allowed = (params or {}).get("allowed_doc_ids")
    if not isinstance(raw_collections, list) or not isinstance(raw_allowed, list):
        return {"semantic_used": False,
                "semantic_note": "缺少作用域允许集合，已拒绝无作用域向量检索",
                "candidates": []}
    query = str((params or {}).get("query") or "")
    top_k = int((params or {}).get("top_k") or 60)
    return scoped_semantic_candidates(
        _VECTOR_STATE.get("data_root"), query,
        collections=[str(c) for c in raw_collections if str(c).strip()],
        allowed_doc_ids=[str(d) for d in raw_allowed if str(d).strip()],
        top_k=top_k,
    )


def _vector_scope_index(params: dict, peer) -> dict:
    """vector.scope_index：核心推送已解析作用域的文档，按作用域集合建索引。"""
    from ai.rag.search import index_scoped_documents

    docs = (params or {}).get("docs")
    if not isinstance(docs, list):
        return {"ok": False, "reason": "docs 参数不是列表", "results": [], "failed": []}
    return index_scoped_documents(_VECTOR_STATE.get("data_root"), docs)


def _vector_scope_reconcile(params: dict, _peer) -> dict:
    """vector.scope_reconcile：只在给定作用域集合内清理孤儿向量。"""
    from ai.embedding.store import VectorStore

    scopes = (params or {}).get("collections")
    if not isinstance(scopes, list) or not scopes:
        return {"removed": 0, "detail": "缺少作用域集合清单，拒绝无作用域向量对账"}
    try:
        store = VectorStore(_VECTOR_STATE.get("data_root"))
        removed = 0
        for item in scopes:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            raw_live = item["live_doc_ids"] if "live_doc_ids" in item else []
            live = {str(d) for d in (raw_live or []) if str(d)}
            removed += store.delete_orphan_vectors_in(name, live)
        return {"removed": removed, "detail": f"作用域向量对账完成，清理孤儿向量 {removed} 条"}
    except Exception as exc:  # noqa: BLE001
        logger.error("作用域向量对账失败：%s", exc)
        return {"removed": 0, "detail": f"对账失败：{exc}"}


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
        envelope = generate_draft(
            _data_root(None), description, tools, issues, skills,
            should_stop=getattr(peer, "cancelled", None),
        )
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
    # 2026-10-04 改自动为手动：启动**绝不下载**，只做零出网快检。
    _model_readiness_probe(data_root)

    handlers = {
        "health.ping": _health_ping,
        "llm.chat": _llm_chat,
        "agent.run": _agent_run,
        "agent.cancel": _agent_cancel,
        "vector.status": _vector_status,
        "vector.place_model": _vector_place_model,
        "vector.download_model": _vector_download_model,
        "vector.delete_model": _vector_delete_model,
        "vector.scope_search": _vector_scope_search,
        "vector.scope_index": _vector_scope_index,
        "vector.scope_reconcile": _vector_scope_reconcile,
        "workflow.draft": _workflow_draft,
    }
    _VECTOR_STATE["data_root"] = data_root
    try:
        serve(sys.stdin.buffer, sys.stdout.buffer, handlers,
              outbound_allowed=OUTBOUND_ALLOWED)
    except Exception as exc:  # noqa: BLE001 —— 主循环崩溃要把原因送到 stderr（核心会搬）
        logger.error("专线主循环异常退出：%s", exc)
        return 1
    logger.info("专线已关闭（对端断开），AI 进程退出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
