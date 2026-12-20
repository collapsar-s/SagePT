# proto · 三端通信契约

> 依据：设计方案 V6.2 §3.7.2（顶层目录基线）、§8.1（GUI ↔ Go Core）、§8.2（Go Core ↔ Python AI）。

**这里是"暗号表"的唯一出处。** `app/`（界面）、`core/`（Go 执行层）、`ai/`（Python 智能层）
三方之间的所有通信形状都在这里定义；任一方要改通信方式，**先改这里，再改代码**。

## 目录

```
proto/core/v1/          **19 个契约文件 / 18 类服务**（P0-2 定案：先定 7 类，不一次定完 21 类；
                       后追加 AssetService、AuditService、PocService、WorkflowService、AIService、
                       SkillService、AgentService、KnowledgeService、ReportService、McpService、
                       PlanService）
├── common.proto        Status（统一错误模型 §5.12.1）/ 分页
├── system.proto        SystemService        系统总开关、健康检查、配置
├── project.proto       ProjectService       项目
├── task.proto          TaskService          任务
├── event.proto         EventService         事件通知（全局订阅）
├── dashboard.proto     DashboardService     首页汇总
├── asset.proto         AssetService         资产
├── vuln.proto          VulnService          漏洞
├── poc.proto           PocService           POC 库（登记 / 查看 / **预置规则导入** / **删除**）
├── tools.proto         ToolService          工具与集成
├── audit.proto         AuditService         审计（只声明 QueryAuditLog）
├── workflow.proto      WorkflowService      工作流（定义 / 运行 / 监督）
├── ai.proto            AIService            AI 对话账本 + 流式 Chat（最小 AI 循环；
│                       ⚠️ CancelChat / GetAIConfig 刻意未声明，随对应批次再加）
├── skill.proto         SkillService         技能中心（C-39/C-40；⚠️ TestSkill 刻意未声明）
├── agent.proto         AgentService         智能体（定义 / 绑定 / 运行（流式）/ 续跑 / 中止 /
│                       执行轨迹 / **删除**，C-41；2026-10-26 追加 DeleteAgent）
├── knowledge.proto     KnowledgeService     知识库（上传 / 检索 / 溯源 / 台账）
├── report.proto        ReportService        项目报告（台账 / 生成 / 校验 / PDF）
├── mcp.proto           McpService           对外 MCP 控制面（B1–B5，2026-10-17）
└── plan.proto          PlanService          计划任务（定时扫描；2026-10-26 计划任务批，
                        登记簿 §102①；每分钟一轮的调度循环在核心 `server/scheduler.go`）
```

> ⚠️ **本清单是"现在有什么"**，改 proto 时**同一批就改这里** ——
> 它在 2026-09-20 加 `poc.proto` 时漏更新过一次（写成 9 个服务、还列着已删的 approval / scope）。

## 生成 Go 代码

```bash
cd SagePT
protoc -I proto \
  --go_out=core/gen/proto        --go_opt=paths=source_relative \
  --go-grpc_out=core/gen/proto   --go-grpc_opt=paths=source_relative \
  proto/core/v1/*.proto
```

前置：`protoc`（`brew install protobuf`）+ `protoc-gen-go` + `protoc-gen-go-grpc`
（后两个用 `go install` 装，落在 `$GOPATH/bin`，需要该目录在 `PATH` 里）。

生成的代码在 `core/gen/`，**随仓库一起入库** —— 这样没有 protoc 的机器也能直接编译核心。

## 尚未定义的部分

§8.1 现存 18 个服务，本仓库**已定义 17 个**（System / Project / Task / Asset / Vuln /
Poc / Tool / Event / Dashboard / Audit / Workflow / AI / Skill / Agent /
Knowledge / **MCP** / Report）。
**未定义的 1 个不等于不需要**（Recon）——
它随对应能力上线时按同样的方式追加，追加时**不动已定服务的形状**（那会破坏兼容）；
给已有服务加方法是非破坏性变更，可以随时加。

> `AIService`（2026-09-26，AI 对话账本 + 最小 AI 循环）声明了**已实现的** 6 个方法：
> 会话建 / 列 / 改名 / 删、按会话读消息、流式 `Chat`（问一句真回一句，事件走
> `ChatEvent` 的 oneof）。`CancelChat`（显式取消入口，当前客户端断开即取消）与
> `GetAIConfig` / `TestAIConnection`（模型配置还是界面侧客户端数据，核心没有东西
> 可返回）**刻意未声明** —— 声明了 protoc 就会生成"调了必然失败"的桩，等于给
> 调用方一个假入口（与 `PocService` 不声明 `VerifyBatch` 同一条纪律）。
> `PocService` 声明了 `ListPocs` / `InstallPoc`，2026-09-21 追加 `ImportPresetPocs`
> （预置规则库，需求 REQ-VULN-01）与 `DeletePoc`（删除一条规则，所有者同日裁定）。
> `AuditService` 只声明了 `QueryAuditLog`（2026-09-20 审计查询批次落地）。
> 设计方案 §8.1 另列了 `VerifyChain` / `ExportChain`，**尚未实现且刻意不声明** ——
> 声明了 protoc 就会生成"调了必然失败"的桩，等于给界面一个假入口。
>
> **事件流：界面统一订 `EventService.SubscribeEvents`（全量）**（2026-09-21）。
> `TaskService.WatchTasks` / `WorkflowService.WatchWorkflowRun` **保留不动**
> （删协议方法是破坏性变更；它们仍是各自的专用流入口），只是界面侧的自动刷新
> 现在走**一条**全量通道 —— 首页数字与任务 / 漏洞 / 项目 / 规则库都相关，
> 专用流看不到任务之外的变化。**"声明了"不等于"被用着"**，这类实况记在这里，
> 免得下次有人看到 `WatchTasks` 就以为界面在用它。
