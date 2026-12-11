# core · Go 执行层（SagePT 的"做得对"）

> 依据：设计方案 V6.2 §3.7.3（内部分层）、§5.1（统一安全执行链）、§7.1（三库一目录）。
>
> **本层是唯一的执行者、唯一的写入者、唯一的执行校验点。** 界面层与智能层不得绕过它。

## 当前进度（Phase 0「地基」第一批 + 第二批）

| 交付物 | 状态 |
|---|---|
| `proto/` 契约 → `core/gen/` Go 代码 | ✅ 9 类服务已生成（2026-09-19 执行器批次追加 StartTask / GetTaskOutput；资产批次追加 AssetService；2026-09-20 审计查询批次追加 AuditService.QueryAuditLog；**漏洞生命周期批次追加 GetVuln / UpdateVulnStatus**；同日按 C-35 精简状态机，proto 未改结构） |
| 数据库迁移（业务库 8 表 + 审计库 2 表） | ✅ `migrations/sqlite/`（0005 追加 scan_results / task_logs；0006 追加 assets；**0011 移除安全策略库对象**；**0012 给 `vulns` 加 `evidence` 列**；**0013 把库里残留的修复 / 复测状态归一到 `confirmed`**） |
| ~~**门禁**（Scope 门禁四层 + fail-closed）~~ | ❌ 2026-09-20 随「安全策略」模块整体移除（原 `internal/policy/`） |
| **审计链**（HMAC 哈希链 + 三段式 + 三态校验） | ✅ `internal/audit/`；读取走 `AuditService.QueryAuditLog`（可按 **项目 / 操作者 / 事件类型** 任意组合过滤，空串 = 不过滤；最新在前；**过滤掉链机制记录** `audit_committed` / `audit_aborted` / `clock_skew_detected` —— 见 `audit.QueryRecords` 的注释）。同一方法同时服务项目详情「操作记录」与系统设置 → 日志的全局检索 |
| **单写者**（写连接池恒为 1 + 分批提交） | ✅ `internal/storage/` |
| 单实例锁（防审计链序号分叉） | ✅ `internal/process/` |
| 本机内部通道（gRPC + 令牌 + 仅回环） | ✅ `internal/server/` |
| 事件总线（关键事件不合并） | ✅ `internal/event/` |
| **任务中心**（建 / 查 / 控制 / 重试 + 状态机） | ✅ `internal/task/` + `internal/server/task.go` |
| ~~**审批**（列出 / 决定 / 延长时限）~~ | ❌ 2026-09-20 随「安全策略」模块整体移除（原 `internal/server/approval.go`） |
| 仪表盘聚合（项目 + 任务真计数） | ✅ 一次调用返回全部数字 |
| **任务执行器**（七批全落地） | ✅ 2026-09-19 收尾：`internal/executor/` 覆盖七种内置能力（端口扫描 / 全端口扫描 / 子域名 / DNS 记录 / HTTP 探测 / IP 存活 / 指纹识别 / 内容发现）+ 外部工具；开始执行 → 工具登记校验 → 真跑 → 结果与日志落库。**其余任务类型（漏洞扫描 / POC 验证等）仍停在「等待中」**，按类别逐个复制 |
| **资产入库**（第一批：扫描收尾自动沉淀） | ⚠️ 2026-09-19 落地：收尾同一事务写 `assets`（open 入库/刷新、closed 标不活跃、filtered 不动）；读取走 `AssetService.ListAssets`；**变化记录已接真数据**（0009，走 `ListAssetChanges`）；**风险 / 标签 / 手动操作 / 关系链未落地** |
| **工具注册表**（第一批竖切） | ⚠️ 2026-09-19 落地：`internal/tools`（内置 portscan / port_scan_full 等登记表，带 Kind / RiskLevel / FullPorts）；建任务与执行前都要求**工具已登记**（fail-closed）；外部工具登记进同一份口径；**插件动态加载未落地**。~~审批单与全端口授权标记~~ 已于 2026-09-20 随「安全策略」模块移除 |
| **漏洞生命周期**（**5 态**状态机 + 证据门槛） | ✅ 2026-09-20 落地：`internal/vulnerability/`（状态代号 + 中文名 + **流转表**，与 `task/statemachine.go` 同一先例）+ `server/vuln.go` 的 `GetVuln` / `UpdateVulnStatus`。**转「待确认」必须原始请求 + 响应两样都齐**（`EVIDENCE_REQUIRED`）；跳步 / 终态改判回 `INVALID_TRANSITION`（带 `from` / `to` detail）；每次变更走审计三段式。**同日按裁定 C-35 去掉「修复」「复测」两个环节**：9 态减到 5 态（删 `remediating` / `remediated` / `retest_pending` / `reopened`），生命周期缩成「发现 → 确认 → 验证 → 关闭」。**POC 库未落地**；~~验证记录~~ 于同日随界面的「漏洞验证」/「验证记录」两个空壳页签一并**撤掉** —— 后台从来没有这张表，**不是"欠着"**，是不做 |
| 出站通道（任务授权集 `DialChecked`） | ⚠️ 执行器所有对外拨号经 `internal/outbound`（单点强制）；可拨范围 = 本任务声明的目标与端口。原「出站治理」白名单门禁（`Policy.Whitelist` / `Check` / `DialContext` / 强制回环代理）已于 2026-09-20 按所有者裁定整体删除（无生产调用方 + 要求默认放行）。**代理转发未实现**（给外部工具子进程用，属后续批次） |
| 四层限速 | ✅ **已接入执行链**（2026-10-13 第四批）：L3 全平台桶由设置项 `scan.rate.global` 驱动（`0` = 关闭），经唯一等待入口 `limitWait` / 唯一请求入口 `doHTTP(With)` 覆盖全部**内置**扫描出站；L1/L2/L4 三层结构保留但**尚未接线路**；**外挂工具（nmap / nuclei 等）仍不受限**（子进程直发，参数写死不带宽速参数） |
| 备份 / 恢复 / 配置热加载 | ❌ 未落地（调用时明确报"未实现"） |

### ⚠️ 四条不能误解的"真实语义"

1. **建任务 ≠ 任务会跑。** 任务停在 `pending`（等待中），**点「开始执行」才真的跑**
   （P0-2 定案：手动触发，不会一建任务就对外发包）。**七种内置能力与外部工具类型的任务能真跑**
   （2026-09-19 执行器七批收尾）；其余类型（漏洞扫描 / POC 验证等）的「开始执行」点了会被
   状态机如实拒绝 —— 因为那些执行器还不存在。
2. **「恢复」只回到队列，不回到运行中。** 标成 `running` 就是伪造 ——
   没有任何东西会把它自动跑起来。
3. **平台没有任何审批环节**（2026-09-20 随「安全策略」模块整体移除）。
   原先"全端口扫描需审批"那条要求随之消失 —— 现在全端口扫描是独立工具 `port_scan_full`，
   只要**已在工具注册表登记**即可建任务与执行，不再产生审批单。
   取而代之的门是**工具登记校验**：未登记的工具一律拒绝（fail-closed）。
4. **资产只有「端口」一种，也没有风险与标签。** 资产入库第一批只沉淀端口扫描的
   产出（一条「项目+IP+端口」一行，P0-2 定案）；服务识别 / 指纹、风险评级、标签、
   手动增删改都还没有 —— 界面显示「—」与空标签是**如实**，不是漏了。

## 运行

```bash
cd SagePT
# 起核心（数据落在仓库根的 data/，该目录不入版本库）
go -C core run ./cmd/sagept-core -data-root data -migrations migrations/sqlite

# 另一个终端：用命令行客户端验证
go -C core run ./cmd/sageptctl -data-root data ping
go -C core run ./cmd/sageptctl -data-root data project create -name "示例" [-desc "说明"] [-roe <档位>]
go -C core run ./cmd/sageptctl -data-root data project list
go -C core run ./cmd/sageptctl -data-root data task create -project <id> -target 10.0.0.1 [-tool portscan] [-ports 80,443]
go -C core run ./cmd/sageptctl -data-root data task list [-project <id>] [-status <状态>]
go -C core run ./cmd/sageptctl -data-root data task cancel -id <任务 id>
go -C core run ./cmd/sageptctl -data-root data task retry -id <任务 id> [-re-execute]
go -C core run ./cmd/sageptctl -data-root data audit verify
```

> 建任务会**先过执行校验**：工具必须已在注册表登记，否则直接拒绝、任务不入库（设计方案 §5.1）。
> ⚠️ 2026-09-20 起**没有** `-scope` 参数与 `scope check` 子命令 —— 授权范围门禁随
> 「安全策略」模块整体移除。完整参数表以 `sageptctl` 的 `--help` 输出为准。

## 测试

```bash
cd SagePT/core
go build ./... && go vet ./... && go test ./... -count=1
```

单测**随包**（`xxx_test.go`）—— 依据设计方案 §3.7.3 的目录约定，
`tests/unit/` 只放 Python 层单测。

## 三条必须守住的实现纪律

1. **执行校验只有一份实现**（本层）。界面层与 Python 层不许自行实现校验 —— 否则改规则时漏改一处即成绕过。
2. **对外连接只能经 `internal/outbound`**。绕过它直接 `net.Dial` 即违反「单点强制」；代码评审搜 `net.Dial` 即可发现。
3. **写业务数据必须先预写审计 intent**（`audit.Begin` 失败即放弃业务写入）。这是唯一能跨库成立的承诺。
