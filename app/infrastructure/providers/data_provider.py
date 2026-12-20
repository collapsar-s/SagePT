"""数据源接口定义（唯一契约）。

界面只通过本接口取数，不依赖任何具体实现。

**为什么要把接口单独放在这里**：
    原先它和"假数据实现"写在同一文件里，删掉假数据就会连带删掉接口。
    接口是长期存在的契约，实现是可替换的 —— 两者必须分开。
"""

from __future__ import annotations

from typing import Any, Protocol


class DataProvider(Protocol):
    """数据源协议。真实后端实现必须满足同一套签名。"""

    # 工作台只聚合当前窗口作用域内的项目数据；跨项目全局统计和趋势不再
    # 出现在普通工作空间路径。平台项目目录走 projects()/project_stats()。
    def dashboard(self) -> dict[str, Any]: ...

    # ⚠️ 界面**不用这个**取通知（★ 2026-10-21）：顶栏铃铛读的是客户端的
    #    `NotificationCenter`（`app/ui/notifications.py`）—— 通知是**本次运行的
    #    运行时状态**（所有者裁定不保留），不是核心里的业务记录，所以不经过取数层。
    #    这个方法留着是"若将来改成后端存通知"的接口位；真有那天，
    #    必须先删掉客户端那份，**不许两个来源并存**。
    def notifications(self) -> list[dict[str, Any]]: ...

    # 项目管理
    def project_stats(self) -> list[dict[str, Any]]: ...

    def projects(
        self,
        *,
        keyword: str = "",
        status: str = "",
        sort: str = "",
    ) -> list[dict[str, Any]]: ...

    def project(self, project_id: str) -> dict[str, Any] | None: ...

    def project_detail(self, project_id: str) -> dict[str, Any] | None: ...

    # ---------------- 报告（2026-10-01 报告批次） ----------------
    # 报告完整形态：生成 / 台账 / 校验三条路都在核心 `ReportService`。
    # ⚠️ 红线「报告在界面侧生成」的精确口径：**内容组装仍在界面侧**
    #    （md / html 传拼好的整段文本；pdf 传结构化块，核心只排版落盘）；
    #    核心侧新增的只有"渲染 PDF / 写文件 / 签名 / 记台账"这四件必须单点的事。
    # ⚠️ 写路径（report_generate）同一纪律：界面必须先用
    #    `backend_state.BACKEND_READY` 守卫 —— 空形状会把"没生成"显示成"生成完了"。
    def reports(self) -> list[dict[str, Any]]: ...

    def report_generate(
        self,
        *,
        title: str,
        fmt: str,
        file_path: str,
        text_payload: str = "",
        content: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...

    def report_verify(self, report_id: str) -> dict[str, Any]: ...

    # 审计（系统设置 → 日志 的全局检索，设计方案 D-23 / C-14）
    def audit_log(
        self,
        *,
        actor: str = "",
        event_type: str = "",
        page: int = 1,
        page_size: int = 20,
        cursor: str = "",
    ) -> dict[str, Any]: ...

    def audit_actor_options(self) -> list[dict[str, str]]: ...

    def audit_event_options(self) -> list[dict[str, str]]: ...

    # 信息探测
    def recon_stats(self) -> list[dict[str, Any]]: ...

    def recon_tasks(
        self,
        *,
        keyword: str = "",
        status: str = "",
        type: str = "",
    ) -> list[dict[str, Any]]: ...

    def recon_results(
        self,
        *,
        keyword: str = "",
        type: str = "",
        state: str = "",
    ) -> list[dict[str, Any]]: ...

    def recon_capabilities(self) -> list[dict[str, Any]]: ...

    def recon_default_params(self) -> list[dict[str, Any]]: ...

    def recon_result_rules(self) -> list[dict[str, Any]]: ...

    # 资产中心
    def asset_stats(self) -> list[dict[str, Any]]: ...

    def assets(
        self,
        *,
        keyword: str = "",
        type: str = "",
        status: str = "",
        risk: str = "",
    ) -> list[dict[str, Any]]: ...

    def asset(self, asset_id: str) -> dict[str, Any] | None: ...

    def asset_detail(self, asset_id: str) -> dict[str, Any] | None: ...

    def asset_relations(self) -> dict[str, Any]:
        """资产关系链（2026-10-08 关系链批起为真数据）。

        ⚠️ 这个声明**曾经被删掉过**（2026-09-21）：当时 `ApiProvider` 从没实现它，
        界面因此挂着一个永远空白的页签，按"**没实现的方法不声明**"连同声明一起删了
        （同 `VerifyBatch`）。本批是**连实现一起加回来**的 —— 别只加声明。

        ⚠️ 返回**字典**而不是列表（与 `assets()` / `asset_changes()` 不同）：
        服务端最多返回 500 条，而**总数必须如实透出**（界面据此写
        「共 N 条，本页显示 M 条」）。列表形状装不下这个数，所以这里换个形状，
        不是写错了。
        """

    def asset_changes(
        self,
        *,
        keyword: str = "",
        type: str = "",
    ) -> list[dict[str, Any]]: ...

    # 漏洞中心
    def vuln_stats(self) -> list[dict[str, Any]]: ...

    def vulns(
        self,
        *,
        keyword: str = "",
        severity: str = "",
        status: str = "",
        type: str = "",
    ) -> list[dict[str, Any]]: ...

    def vuln(self, vuln_id: str) -> dict[str, Any] | None: ...

    def vuln_detail(self, vuln_id: str) -> dict[str, Any] | None: ...

    # ⚠️ `vuln_retest_rows`（「复测管理」页签的行）已随「复测」环节删除（C-35）。
    # ⚠️ `vuln_verify_rows`（「漏洞验证」页签的行）已随该页签撤掉（2026-09-20
    #    所有者裁定）—— 它在 `ApiProvider` 里**从来没实现过**，不是"欠着"。

    # POC 库（漏洞中心内的一个页签，设计 §6.2.5）
    def poc_types(self) -> list[str]: ...

    def pocs(
        self,
        *,
        keyword: str = "",
        type: str = "",
        severity: str = "",
    ) -> list[dict[str, Any]]: ...

    # AI 助手
    def chat_session_groups(self) -> list[str]: ...

    def chat_sessions(self, group: str = "") -> list[dict[str, Any]]: ...

    def chat_session(self, session_id: str) -> dict[str, Any] | None: ...

    def chat_capability_context(self, session_id: str) -> dict[str, Any]: ...

    def chat_messages(self, session_id: str) -> list[dict[str, Any]]: ...

    def chat_context(self) -> list[dict[str, Any]]: ...

    def chat_quick_prompts(self) -> list[dict[str, Any]]: ...

    def chat_local_reply(self) -> list[dict[str, Any]]: ...

    # AI 助手 · 写路径（界面接入批，2026-09-27）：建 / 改名 / 删会话与流式对话。
    # 未接入核心时按返回形状返回空 —— 界面据此如实提示"未接入"。
    def chat_create_session(self, title: str = "") -> dict[str, Any]: ...

    def chat_rename_session(self, session_id: str, title: str) -> dict[str, Any]: ...

    def chat_delete_session(self, session_id: str) -> dict[str, Any]: ...

    def chat_send(
        self,
        session_id: str,
        content: str,
        *,
        on_chunk: Any,
        on_note: Any,
        channel_id: str = "",
    ) -> dict[str, Any]: ...

    # 工作流
    def node_types(self) -> dict[str, dict[str, Any]]: ...

    def node_categories(self) -> list[tuple[str, list[str]]]: ...

    def workflow_list(
        self, *, keyword: str = "", status: str = ""
    ) -> list[dict[str, Any]]: ...

    def workflow_stats(self) -> list[dict[str, Any]]: ...

    def workflow_run_stats(self) -> list[dict[str, Any]]: ...

    def workflow(self, workflow_id: str) -> dict[str, Any] | None: ...

    def workflow_nodes(self, workflow_id: str) -> list[dict[str, Any]]: ...

    def workflow_runs(
        self, *, keyword: str = "", status: str = "", trigger: str = "",
        workflow_id: str = "",
    ) -> list[dict[str, Any]]: ...

    def workflow_run_detail(self, run_id: str) -> dict[str, Any] | None: ...

    def workflow_draft(self, description: str) -> dict[str, Any]: ...

    # 任务中心
    def task_stats(self) -> list[dict[str, Any]]: ...

    def tasks(
        self,
        *,
        keyword: str = "",
        status: str = "",
        source: str = "",
        type: str = "",
    ) -> list[dict[str, Any]]: ...

    def tasks_page(
        self,
        *,
        keyword: str = "",
        status: str = "",
        source: str = "",
        type: str = "",
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]: ...

    def task(self, task_id: str) -> dict[str, Any] | None: ...

    def task_detail(self, task_id: str) -> dict[str, Any] | None: ...

    def task_attempts(self, task_id: str) -> list[dict[str, Any]] | None: ...

    def authorization_baseline(self) -> dict[str, Any] | None: ...

    def execution_plans(
        self,
        *,
        status: str = "",
        plan_key: str = "",
        keyword: str = "",
    ) -> dict[str, Any]: ...

    def execution_plan(self, plan_id: str) -> dict[str, Any]: ...

    def task_transitions(self, task_id: str) -> list[dict[str, Any]]: ...

    def task_results(
        self, task_id: str, *, page: int = 1, page_size: int = 200
    ) -> dict[str, Any] | None: ...

    def task_logs(
        self, task_id: str, *, after_seq: int = 0, limit: int = 0
    ) -> list[dict[str, Any]] | None: ...

    # ---------------- 知识库 ----------------
    def knowledge_stats(self) -> list[dict[str, Any]]: ...

    def knowledge_search_strategies(self) -> list[str]: ...

    def knowledge_top_k_options(self) -> list[str]: ...

    def knowledge_rag_pipeline(self) -> list[dict[str, Any]]: ...

    def knowledge_quick_queries(self) -> list[str]: ...

    def knowledge_search(
        self, *, keyword: str = "", top_k: int = 5
    ) -> list[dict[str, Any]]: ...

    def knowledge_hybrid_search(
        self, *, query: str = "", top_k: int = 5, offset: int = 0
    ) -> dict[str, Any]: ...

    def knowledge_docs(
        self, *, keyword: str = "", file_type: str = ""
    ) -> list[dict[str, Any]]: ...

    def knowledge_doc_detail(self, doc_id: str) -> dict[str, Any] | None: ...

    # 知识库写路径（第一批）。⚠️ 界面**必须**用 `backend_state.BACKEND_READY`
    # 守卫后再调 —— 核心没连上时这两个方法抛"连不上"，不冒充"上传/删除成功"。
    def knowledge_doc_upload(
        self, *, title: str, file_type: str, content: str
    ) -> dict[str, Any]: ...

    def knowledge_doc_delete(self, doc_id: str) -> dict[str, Any]: ...

    # ---------------- P4 知识域（项目选择/复制/发布/索引）----------------
    def knowledge_selectable_platform(self) -> list[dict[str, Any]]: ...

    def knowledge_selections(self) -> list[dict[str, Any]]: ...

    def knowledge_set_selection(
        self, logical_id: str, version_no: int, action: str
    ) -> dict[str, Any]: ...

    def knowledge_copy_platform(
        self, logical_id: str, version_no: int, *,
        title: str = "", idem_key: str = ""
    ) -> dict[str, Any]: ...

    def knowledge_publish_project(
        self, doc_id: str, *, preview: bool = True, title: str = "",
        collection: str = "", idem_key: str = ""
    ) -> dict[str, Any]: ...

    def knowledge_scope(self) -> dict[str, Any]: ...

    # 平台知识管理（平台上下文）
    def platform_knowledge_entries(self, *, keyword: str = "") -> dict[str, Any]: ...

    def save_platform_knowledge_draft(
        self, *, logical_id: str = "", collection: str = "", title: str = "",
        content: str = "", meta: str = ""
    ) -> dict[str, Any]: ...

    def publish_platform_knowledge(self, logical_id: str, *, idem_key: str = "") -> dict[str, Any]: ...

    def withdraw_platform_knowledge_version(
        self, logical_id: str, version_no: int, *, reason: str = ""
    ) -> dict[str, Any]: ...

    def delete_platform_knowledge_version(self, logical_id: str, version_no: int) -> dict[str, Any]: ...

    def get_platform_knowledge_version(
        self, logical_id: str, version_no: int
    ) -> dict[str, Any] | None: ...

    def rebuild_platform_knowledge_index(self, *, fresh: bool = False) -> dict[str, Any]: ...

    # ---------------- Payload 速查（B2）----------------
    # 速查台是"主"（payload_items / tool_commands），只读三读一写；
    # 命令文本里只有 {{目标}} 占位符与样例值 —— L-3：用户填的目标值不经过这里。
    def payload_categories(self, kind: str) -> list[dict[str, Any]]: ...

    def payload_items(
        self, *, kind: str, category: str = "", subcategory: str = "",
        keyword: str = "", limit: int = 0,
    ) -> list[dict[str, Any]]: ...

    def payload_detail(self, kind: str, item_id: str) -> dict[str, Any] | None: ...

    # 导入为写路径。⚠️ 界面**必须**用 `backend_state.BACKEND_READY` 守卫后再调
    # —— 核心没连上时这里抛"连不上"，不冒充"导入成功"。
    # 返回含 ⑧ 预检三键：bad_payloads / bad_tools / bad_items[{kind,name,reason}]
    # —— 坏条目跳过，与 written / skipped 三者互斥口径。
    def payload_import(
        self, data: bytes, *, mode: str = "merge", dry_run: bool = False
    ) -> dict[str, Any]: ...

    def knowledge_doc_types(self) -> list[str]: ...

    def knowledge_categories(self) -> list[str]: ...

    def knowledge_ingest_pipeline(self) -> list[dict[str, Any]]: ...

    # 索引管理（向量批批次⑤）：健康度查询 + 三个触发型动作。
    # ⚠️ 三个触发型动作是**写路径 / 长耗时动作**：界面必须用
    # `backend_state.BACKEND_READY` 守卫后再调 —— 核心没连上时它们返回的是
    # "没做成"，绝不冒充成功。
    def knowledge_index_status(self, *, deep: bool = False) -> dict[str, Any]: ...

    def knowledge_rebuild_index(self, *, fresh: bool = False) -> dict[str, Any]: ...

    def knowledge_reconcile_index(self) -> dict[str, Any]: ...

    def knowledge_place_model(self, source_dir: str) -> dict[str, Any]: ...

    # 手动下载语义模型（2026-10-04 改自动为手动：启动绝不自动出网，
    # 下载只从启动弹窗 / 设置页按钮发起，人工确认后才联网）。
    def knowledge_download_model(self) -> dict[str, Any]: ...

    # 删除本机语义模型（2026-10-04「能进也能出」，破坏性：模型+向量一并删，
    # 二次确认在界面层；核心 fail-closed，AI 不在 / 在飞时拒绝）。
    def knowledge_delete_model(self) -> dict[str, Any]: ...

    # ---------------- 技能中心 ----------------
    def skill_stats(self) -> list[dict[str, Any]]: ...

    def skills(
        self, *, keyword: str = "", category: str = "", status: str = ""
    ) -> list[dict[str, Any]]: ...

    def skill_categories(self) -> list[str]: ...

    def skill(self, skill_id: str) -> dict[str, Any] | None: ...

    def skill_detail(self, skill_id: str) -> dict[str, Any] | None: ...

    # 技能写路径（技能中心第一批）。⚠️ 界面**必须**用 `backend_state.BACKEND_READY`
    # 守卫后再调 —— 核心没连上时这三个方法返回空形状，不冒充"保存成功"。
    def skill_upsert(
        self,
        *,
        skill_id: str = "",
        name: str,
        category: str,
        description: str = "",
        tool: str,
        input_schema: str,
        timeout_seconds: int = 0,
        max_concurrency: int = 1,
    ) -> dict[str, Any]: ...

    def skill_set_enabled(self, skill_id: str, enabled: bool) -> dict[str, Any]: ...

    def skill_delete(self, skill_id: str) -> dict[str, Any]: ...

    # 导入随程序发布的预置技能（幂等）。与上面三个写方法同一纪律：
    # 界面必须先用 `backend_state.BACKEND_READY` 守卫，否则空形状会把
    # "没导入"显示成"导入成功 0 条"。
    def skill_import_presets(self) -> dict[str, Any]: ...

    # ---------------- 智能体 ----------------
    # ⚠️ 写方法（upsert / run / resume / abort）同一纪律：界面必须先用
    # `backend_state.BACKEND_READY` 守卫，否则空形状会把"没跑"显示成"跑完了"。
    def agents(self, keyword: str = "") -> list[dict[str, Any]]: ...

    def agent_detail(self, agent_id: str) -> dict[str, Any] | None: ...

    def agent_upsert(self, **fields: Any) -> dict[str, Any]: ...

    def agent_delete(self, agent_id: str) -> dict[str, Any]: ...

    # ---------------- 计划任务（定时扫描） ----------------
    # 写方法（plan_upsert / plan_delete）走 commands 层（CommandResult）——
    # 与任务控制同一分工：写操作要给人话结果，离线时如实失败。
    def plans(self, keyword: str = "") -> list[dict[str, Any]]: ...

    def agent_runs(self, agent_id: str = "") -> list[dict[str, Any]]: ...

    def agent_trace(self, run_id: str) -> dict[str, Any] | None: ...

    def agent_run(self, agent_id: str, goal: str, *, channel_id: str = "",
                  on_chunk: Any, on_note: Any,
                  on_thinking: Any = ...) -> dict[str, Any]: ...

    def agent_resume(self, run_id: str, *, on_chunk: Any, on_note: Any,
                     on_thinking: Any = ...) -> dict[str, Any]: ...

    def agent_abort(self, run_id: str) -> dict[str, Any]: ...

    # ---------------- 工具与集成 ----------------
    def builtin_tools(
        self, *, keyword: str = "", kind: str = "", status: str = ""
    ) -> list[dict[str, Any]]: ...

    def builtin_tool_kinds(self) -> list[str]: ...

    def external_tools(
        self, *, keyword: str = "", mode: str = "", status: str = ""
    ) -> list[dict[str, Any]]: ...

    def external_tool_modes(self) -> list[str]: ...

    # ⚠️ 旧的 `mcp_stats()` / `mcp_servers()`（双角色 Server 台账取数口）已随
    #    2026-10-17 B4 删除：本机只有一个对外服务，台账形态不成立，且这两个
    #    方法从未被任何实现类落地 —— 留着只会让界面调到不存在的路径。

    def mcp_status(self) -> dict[str, Any]: ...

    def mcp_set_enabled(self, enabled: bool) -> dict[str, Any]: ...

    def mcp_set_port(self, port: int) -> dict[str, Any]: ...

    def mcp_set_high_risk(self, allowed: bool) -> dict[str, Any]: ...

    def mcp_regenerate_token(self) -> dict[str, Any]: ...

    def mcp_doc(self) -> dict[str, Any]: ...

    def mcp_recent(self) -> dict[str, Any]: ...
    def mcp_bind_project(self) -> dict[str, Any]: ...
    def mcp_unbind_project(self) -> dict[str, Any]: ...

    def api_keys(
        self, *, keyword: str = "", scope: str = "", status: str = ""
    ) -> list[dict[str, Any]]: ...

    def key_scopes(self) -> list[str]: ...

    def data_sources(
        self, *, keyword: str = "", type: str = "", status: str = ""
    ) -> list[dict[str, Any]]: ...

    def third_party_enabled(self) -> bool: ...

    def source_types(self) -> list[str]: ...

    # ---------------- 系统设置 ----------------
    def basic_setting_groups(self) -> list[dict[str, Any]]: ...

    def scan_setting_groups(self) -> list[dict[str, Any]]: ...

    def log_setting_groups(self) -> list[dict[str, Any]]: ...

    def log_files(self) -> list[dict[str, Any]]: ...

    def log_lines(
        self, *, component: str = "", level: str = "", keyword: str = "",
        limit: int = 200, since: str = "",
    ) -> dict[str, Any]: ...

    def log_dir(self) -> str: ...

    def data_resources(self) -> list[dict[str, Any]]: ...

    def retention_groups(self) -> list[dict[str, Any]]: ...

    def backup_info(self) -> dict[str, Any]: ...

    # ---- 备份与恢复（★ 2026-10-25 接真）----
    def backup_now(self) -> dict[str, Any]: ...

    def restore_backup(self, name: str) -> dict[str, Any]: ...

    def delete_backup(self, name: str) -> bool: ...

    def about_versions(self) -> list[tuple[str, str, str]]: ...

    def open_source_components(self) -> list[dict[str, str]]: ...

    def about_links(self) -> list[dict[str, str]]: ...

    # ---- 核心配置项（★ 2026-10-13「默认 User-Agent」第一批）----
    # 这类设置存在核心 `settings` 表里；键名与出厂默认的出处 = `app/core/core_settings.py`。
    # ⚠️ `core_setting` 的 `None` = **没设过 或 读不到**（两种情形界面动作相同，
    #    且从返回里分不出来）；要区分得另看 `backend.BACKEND_READY`。
    def core_setting(self, key: str) -> str | None: ...

    def save_core_setting(self, key: str, value: str) -> bool: ...

    # ★ 2026-10-26「恢复默认」：删一组核心配置项 = 回出厂默认。
    # 返回 `(是否成功, 实际删掉的键)`；核心没连 / 被拒 → `(False, [])`。
    def reset_core_settings(self, keys: list[str]) -> tuple[bool, list[str]]: ...

    # ★ 2026-10-25「危险操作」卡：重置业务库 / 恢复出厂。
    # factory=False 清业务域四类；True 全表清空 + 尽力清向量。
    # 成功 → `{"deleted": {表: 行数}, "total": N, "vector_swept": bool}`；
    # 核心没连 / 被拒 → `{}`。
    def reset_business_data(self, *, factory: bool = False) -> dict[str, Any]: ...
