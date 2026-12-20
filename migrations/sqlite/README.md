# migrations/sqlite · 唯一迁移源

> **这里的 `.sql` 是全平台唯一的建表来源。** 依据设计方案 V6.2 §7.1 与 §3.7.2。
> 任何地方都不允许另写一份建表语句 —— 两处各写一份、内容不一致，是这类项目的经典事故。

## 文件命名

`NNNN_<主题>_<库名>.sql`，按数字升序执行，**已执行的不再改动**（要改就新增一个文件）。

**文件名后缀决定它属于哪个库**（代码里的 `migrate.ForSuffix`）：

| 后缀 | 目标库 |
|---|---|
| `*_business.sql` | `data/database/sagept.db`（业务总账） |
| `*_audit.sql` | `data/audit/audit.db`（操作流水账） |

> 为什么要按库过滤：一个目录下同时放着两个库的建表语句。
> 不过滤的话，业务库会长出 `audit_log`、审计库会长出 `projects` ——
> 而且**全程没有任何报错**，只能靠人去对表清单才发现。

## 现有迁移

| 文件 | 目标库 | 内容 |
|---|---|---|
| `0001_business.sql` | 业务总账 | `projects` / `settings` |
| `0002_audit.sql` | 操作流水账 | `audit_log` / `audit_segments` |
| `0003_approval_business.sql` | 业务总账 | `approval_requests`（**已被 0011 移除**；编号在 tasks 之前是因为 tasks 曾外键指向它） |
| `0004_tasks_business.sql` | 业务总账 | `tasks`（含幂等键唯一索引） |
| `0005_execution_business.sql` | 业务总账 | `scan_results` / `task_logs`（执行器第一批，2026-09-19） |
| `0006_assets_business.sql` | 业务总账 | `assets`（资产入库第一批，2026-09-19） |
| `0008_vulns_business.sql` | 业务总账 | `vulns`（漏洞手动录入第一批，2026-09-19） |
| `0009_asset_changes_business.sql` | 业务总账 | `asset_changes`（资产变化流水，真实转换才记，2026-09-19） |
| `0010_findings_business.sql` | 业务总账 | `findings`（子域名等非端口发现，初始 pending，2026-09-19） |
| `0011_drop_security_policy_business.sql` | 业务总账 | **移除「安全策略」模块的库内残留**（2026-09-20）：摘掉 `tasks.approval_id`，删 `approval_requests` / `target_scopes` |
| `0012_vuln_lifecycle_business.sql` | 业务总账 | `vulns` 加 `evidence` 列（漏洞状态流转 + 证据门槛，2026-09-20） |
| `0013_vuln_drop_fix_retest_business.sql` | 业务总账 | 去掉「修复 / 复测」后**归残留状态**：九态减五态，旧值归到 `confirmed`（2026-09-20，裁定 C-35） |
| `0014_pocs_business.sql` | 业务总账 | `pocs`（POC 库：检测规则；**只支持声明式，不做脚本型**，2026-09-20 T-07-A） |
| `0015_vuln_poc_link_business.sql` | 业务总账 | `vulns` 加 `poc_id` / `poc_result`（**这条漏洞是哪条规则打出来的**，2026-09-20 T-07-B） |
| `0016_workflows_business.sql` | 业务总账 | `workflows` / `workflow_runs`（工作流第一批，2026-09-22；两处增补列 `workflows.status` / `workflow_runs.trigger_type` 的裁定见文件头） |
| `0017_workflow_runs_kept_on_delete_business.sql` | 业务总账 | **重建 `workflow_runs`**：去掉 `workflow_id` 的 `ON DELETE CASCADE` —— 删工作流时**留下**它的运行记录（2026-09-22 裁定 ②B；为何必须重建、为何保留 id，见文件头） |
| `0018_vulns_task_link_business.sql` | 业务总账 | `vulns` 加 `task_id`（**这条漏洞是哪次任务打出来的**，2026-09-22 Output Schema 批 —— 工作流工具节点的 `count` 要回答"这次命中几条漏洞"；历史漏洞不回填，留空显示「—」） |
| `0019_ai_sessions_business.sql` | 业务总账 | `ai_sessions` / `ai_messages`（**AI 对话账本**，2026-09-26 P1-1：`project_id` 允许为空 = 跨项目分析；正文 >32KB 只存摘要、全文外置 `content_ref`；`untrusted` 列是提示注入防护的判据；消息随会话删除**级联消失**，删除动作走审计留快照；唯一写者是核心 `storage/ai.go`） |
| `0020_ai_message_model_business.sql` | 业务总账 | `ai_messages` 加 `model` 列（**这一条回复是哪个模型答的**，2026-09-27 第九批：会话中途可换模型，逐条各记各的） |
| `0021_ai_message_thinking_business.sql` | 业务总账 | `ai_messages` 加 `thinking` 列（**答前先想的那段话**，2026-09-27 第十一批：模型没吐思考就是空，不造假思考） |
| `0022_ai_message_prompt_tokens_business.sql` | 业务总账 | `ai_messages` 加 `prompt_tokens` 列（**输入 token**，2026-09-27 收尾批：会话级总花费按条折算的另一半账本依据；旧行 NULL → 读作 0，花费如实算不出，不猜） |
| `0023_skills_business.sql` | 业务总账 | `skills`（**技能中心**，2026-09-28：技能 = "工具 + 一套参数约定"的打包。**只指向工具、不抄工具属性** —— 风险级别与产出结构都是派生的，所以没有 `risk_level` / `output_schema` 列；**没有 `command` 列也不打算有**（执行只能是"绑定已登记工具 + 参数"）；`input_schema` 必须带 `additionalProperties: false`，由核心在写入时校验） |
| `0024_agents_business.sql` | 业务总账 | `agents` / `agent_skills` / `agent_runs`（**智能体**，2026-09-28 C-41：定义 / 技能多选绑定 / 执行轨迹。运行状态多一档 `waiting_confirmation`（迭代触顶停下等使用者）；轨迹随工具结果**增量落库**，终态"先到的人赢"） |
| `0025_knowledge_business.sql` | 业务总账 | `knowledge_docs` / `knowledge_chunks` / `kb_fts` / `vector_collections` / `payload_items` / `tool_commands`（**知识库第一批 + Payloader 并批**，2026-09-29：文档+切片+FTS 同事务；`vector_collections` **只建表不写行**（向量是二批）；`payload_items` / `tool_commands` 是 Payloader **主表**，知识库侧是投影） |
| `0026_tool_commands_extra_business.sql` | 业务总账 | `tool_commands` 加 `extra` 列（2026-09-30 B2：0025 漏了工具描述与 AGPL 出处的落点；`external_id` 供幂等导入） |
| `0027_reports_business.sql` | 业务总账 | `reports`（**报告台账**，2026-10-01 报告批次，D-31 完整形态：文件路径 / SHA-256 / HMAC 签名 / 生成时链头序号。**台账不可变**（无删改语义）；HMAC 复用审计链密钥、只在核心算；三种格式 md/html/pdf 走同一条生成入口） |
| `0028_agent_robustness_business.sql` | 业务总账 | `agents` 加三列（`tool_call_limit` / `step_timeout_seconds` / `run_timeout_seconds`，CHECK > 0 兜底）+ `agent_runs.max_tool_calls`（2026-10-02 智能体二批：运行健壮性三格，CHECK 在开发中咬出过真缺陷——库级闸实测生效） |
| `0029_asset_dedup_key_business.sql` | 业务总账 | **资产去重键按类型分派**（2026-10-02 资产类型扩采集第一批）：`assets` 加 `value` 列，唯一键从 `(project_id, host, port)` 改成 `(project_id, dedup_key)`，并回填端口 / 子域名两类存量。⚠️ **重建被外键引用的表只能「同名重建」**（`ALTER TABLE … RENAME` 必炸），详见文件头 |
| `0030_asset_relations_business.sql` | 业务总账 | `asset_relations`（**资产关系链**，2026-10-08 关系链批：`from_asset_id → to_asset_id` + 7 种关系代号；唯一键 `(project_id, from, to, relation_type)` —— **重扫不堆重复的边**；边与资产沉淀**同一事务**写入，**不做事后补账扫描**） |
| `0034_scheduled_plans_business.sql` | 业务总账 | `scheduled_plans`（**计划任务**，2026-10-26 计划任务批：简单档周期两式 / `next_run_at` 保存时算好 / `last_skip_reason` 记"到期没跑"的原因 / name UNIQUE / 项目外键照 tasks 同款 CASCADE；口径见 `docs/development/需求_计划任务_双栏清单_V1.0.md`） |
| `0036_ai_capability_execution_business.sql` | 业务总账 | `ai_capability_executions`（AI 写/执行能力幂等占位与结果重放；按会话 + 用户消息 + 能力 + 参数哈希唯一，P3 安全与可靠性） |

## 项目工作区隔离迁移（0042+）

`0042` 起，**空 `project_id` 不再表示“全部项目/全局知识”**。迁移只追加，不改历史文件：

- `0042_project_isolation_business.sql`：建立 `isolation_migration` 与 `quarantine_items`；为混合目录增加显式 `owner_kind`；把无项目旧知识、旧全局技能/智能体/POC/工作流、无项目会话/运行/能力执行登记为待归类。存在待归类项时，核心项目业务接口返回 `ISOLATION_MIGRATION_REQUIRED`。
- `0043_project_scoped_constraints_business.sql`：重建技能、智能体、定时计划和执行计划，移除全局名称/版本唯一约束，改为项目命名空间；AI 能力执行幂等改为 `(project_id, idempotency_key)`。旧无归属能力执行保留在隔离表。
- `0044_task_retry_scope_business.sql`：任务尝试序号与自动重试幂等键按项目隔离。
- `0045_project_association_guards_business.sql`：为任务、扫描结果、发现、资产变化/关系、漏洞、审批、工作流运行等增加数据库级同项目关联与归属不可变护栏。
- `0046_p3_execution_isolation_guards_business.sql`：为 AI 消息、能力执行会话、智能体运行和工作流步骤/续跑引用补项目归属与同项目关联护栏。
- `0047_p4_knowledge_domain_and_quarantine_business.sql`：P4 知识域与待归类处置。`knowledge_docs` 增加 `logical_id/version_no/system_version/origin_*`；新增 `knowledge_system_release`、`knowledge_platform_entries/drafts/versions`、`knowledge_project_selections`、`knowledge_idempotency`；`vector_collections` 增加作用域列并清空旧全局登记、所有非隔离文档向量状态打回 `pending`；`ai_sessions` 增加 `legacy_history/legacy_cutover_at`（归入后的旧会话历史只读、不进入新上下文）。触发器保护平台发布版本不可变、系统知识只读、被项目引用的平台版本不可硬删、项目选择不得跨项目/选已下架版本。可证实的平台同步投影（`payload_items`/`tool_commands` 仍有对应主表行）保留 `platform` 目录归属；不可证实的仍待归类；项目知识不合规外置路径清除 `file_path` 并登记 `knowledge_external_file` 待归类项。
- `0043` 使用 `-- sagept:foreign_keys_off` 受控重建标记；迁移执行器在单连接上短暂关闭外键，提交前执行 `PRAGMA foreign_key_check`，失败即整份回滚。

项目隔离相关代码与验收以 `docs/architecture/项目工作区隔离与知识域设计_V1.0.md` 为唯一目标口径；本文件上面各历史迁移条目中的“空 = 全局/全部”等描述只说明旧版本来历，不是现行行为。

> 编号 0007 已随「安全策略」模块移除而删除（它当时只做 `target_scopes` 加列）。
> 已执行过它的库不受影响 —— `migrate.Run` 按文件名匹配，文件不在就跳过。

## 「安全策略」模块的移除（2026-09-20）

该模块（授权范围 / 门禁、审批 / 人在环）整体移除，相关的库对象由 `0011` 清掉：

| 被移除的对象 | 说明 |
|---|---|
| 表 `target_scopes` | 授权范围（门禁的判据来源） |
| 表 `approval_requests` | 审批记录 |
| 列 `tasks.approval_id` | 指向审批单的外键 |

**`0011` 里的语句顺序不可调换**：必须先 `ALTER TABLE tasks DROP COLUMN approval_id`，
再 `DROP TABLE approval_requests`。原因是一个实测结论 —— SQLite 在 `foreign_keys=ON` 下，
**父表不存在时，连子键为 NULL 的 `INSERT` 都会报 `no such table`**。
也就是说，先删表会让**所有新建任务直接失败**。`DROP COLUMN` 会连带移除外键定义，
所以按「摘列 → 删表」的顺序执行后一切正常。

## 两条硬规则（设计方案 §7.1）

1. **单写者** —— 每个库只有一个进程写。跨端读数据一律走接口。
2. **迁移执行权只在 Go Core** —— 界面层（`app/`）与智能层（`ai/`）**不得执行迁移**，也不得直连数据库。

## 表清单（历史基线）

> 下表保留 0001–0036 批次的表来源说明；0042 起新增 `isolation_migration`、
> `quarantine_items`、`quarantined_ai_capability_executions` 并为混合目录补
> `owner_kind/project_id`，现行结构以迁移目录和运行库实际 schema 为准。

业务总账 `sagept.db`（26 张）：

| 表 | 用途 |
|---|---|
| `projects` | 项目根容器 |
| `settings` | 键值配置（含乐观锁 `version`） |
| `tasks` | 任务 |
| `scan_results` | 扫描结果（每次探测尝试一行，closed / filtered 也是证据） |
| `task_logs` | 执行日志（按任务追加，seq 保序） |
| `assets` | 资产（一条「项目+IP+端口」一行；重扫更新不新增，关门标「不活跃」不删除） |
| `vulns` | 漏洞（**来源两种**：`manual` 人工登记 / `scan` 扫描命中 —— 后者带 `poc_id` 指回规则、`poc_result` 记命中表现、`evidence` 存原始请求响应。创建一律落 `discovered`，状态流转走证据门槛） |
| `asset_changes` | 资产变化流水（与资产沉淀同一事务写入；只记真实转换：重扫刷新、关门后反复扫不记） |
| `findings` | 非端口类发现（第一批子域名；初始 pending，人工确认/忽略写入口属后续批次） |
| `pocs` | POC 库：检测规则（**只支持声明式**：nuclei / declarative-http / declarative-tcp；`sha256` 由核心算，2026-09-20 T-07-A。**执行**属 T-07-B） |
| `workflows` | 工作流定义（`definition` 存 JSON：nodes/edges/variables；`status` 是 2026-09-22 裁定增补的列） |
| `workflow_runs` | 工作流运行记录（`workflow_def` 是**定义快照** —— 历史运行不因定义变更而漂移；删工作流时**留下**运行记录，见 0017） |
| `workflow_run_steps` | 一次运行的持久步骤（节点/循环子步骤、来源、结果摘要与判断依据；0037） |
| `workflow_run_step_tasks` | 步骤与任务中心的关联，区分本轮执行与续跑沿用（0037） |
| `ai_sessions` | AI 对话会话（项目隔离后新会话必须绑定存在的项目；`token_used` 是各条消息之和，旧无归属行只保留在待归类区） |
| `ai_messages` | AI 对话消息（`untrusted` 是提示注入防护的判据；`model` / `thinking` / `prompt_tokens` 三列随 0020~0022 追加） |
| `skills` | 技能中心：能力单元（**指向工具、不抄工具属性**；无 `command` 列；2026-09-28 技能中心第一批） |
| `agents` | 智能体定义（2026-09-28 C-41；`tool_call_limit` / `step_timeout_seconds` / `run_timeout_seconds` 三列随 0028 追加） |
| `agent_skills` | 智能体 ↔ 技能的多选绑定（技能**停用**时如实不进能力清单） |
| `agent_runs` | 智能体执行轨迹（随工具结果**增量落库**；终态"先到的人赢"） |
| `knowledge_docs` | 知识库文档（含 `meta` JSON 列与 `(source_type, source_id)` 部分唯一索引） |
| `knowledge_chunks` | 知识库切片（写入唯一入口 `WriteChunkTx`；与文档 / FTS 同事务） |
| `kb_fts` | 知识库全文检索（FTS5 **external-content** 表，只留 `text` 一列；<3 字符走 LIKE 兜底） |
| `vector_collections` | 向量集合登记（**建表不写行** —— 向量未启用是如实状态） |
| `payload_items` | Payload 速查台**主表**（知识库侧是投影；`external_id` 供幂等导入） |
| `tool_commands` | Payloader 工具主表（`extra` 列随 0026 追加，放工具描述与 AGPL 出处） |
| `reports` | 报告台账（路径 / SHA-256 / HMAC 签名 / 生成时链头序号；**不可变**，无删改语义） |
| `asset_relations` | 资产关系链的有向边（2026-10-08 关系链批；唯一键含 `relation_type` —— 重扫不堆重复的边） |

> 计数不含 `schema_migrations`（迁移记账表）与 FTS5 的影子表（`kb_fts_config` / `kb_fts_data` /
> `kb_fts_docsize` / `kb_fts_idx`）—— 它们不是业务表。

操作流水账 `audit.db`（2 张）：

| 表 | 用途 |
|---|---|
| `audit_log` | HMAC 哈希链，只追加不修改 |
| `audit_segments` | 归档段索引 |

> 仍未建表的（`vuln_evidence` / `outbound_log` / …）随对应功能上线时以新的迁移文件追加，
> **不提前建空表**。
> ⚠️ **这句曾经列着 `agents` / `agent_runs` / `knowledge_docs` / `reports`** ——
> 它们**早已建表**（2026-09-28 ~ 10-01 各自批次），2026-10-08 关系链批顺手移进上面的表清单，
> 免得下一个人照这句话以为"还没建"。

## 关于 `idx_task_idem`

`tasks` 上的幂等唯一索引是本批**新增的判断**（设计方案只说 `idem_key` 是"幂等键"，
没说怎么保证）：
幂等必须由**数据库约束**兜底，不能只靠"提交前先查一次" ——
两个并发请求会同时查到"不存在"，然后各插一条。
用**部分唯一索引**（`WHERE idem_key IS NOT NULL`）：没传幂等键的任务不受约束。

