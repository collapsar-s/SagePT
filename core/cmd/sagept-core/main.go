// Command sagept-core 是 SagePT 执行层的主干进程（设计方案 V6.2 §3.7.3 的 core/cmd/）。
//
// 启动顺序刻意固定为：单实例锁 → 业务库迁移 → 审计链自愈 + 校验 → 起服务。
// 每一步都必须在下一步之前完成，理由写在各自的位置上。
package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/sagept/sagept/core/internal/aibridge"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/buildinfo"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/executionauth"
	"github.com/sagept/sagept/core/internal/executor"
	"github.com/sagept/sagept/core/internal/logging"
	"github.com/sagept/sagept/core/internal/mcp"
	"github.com/sagept/sagept/core/internal/outbound"
	"github.com/sagept/sagept/core/internal/process"
	"github.com/sagept/sagept/core/internal/projectscope"
	"github.com/sagept/sagept/core/internal/server"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

// version 与设计方案 §3.9 的版本口径保持一致。
const version = "0.2.0"

func main() {
	if err := run(); err != nil {
		logging.Warn("sagept-core 启动失败: %v\n", err)
		os.Exit(1)
	}
}

func run() error {
	var (
		dataRoot   = flag.String("data-root", "data", "运行时数据根目录（data/ 不入版本库）")
		migrations = flag.String("migrations", "migrations/sqlite", "迁移目录（唯一迁移源）")
		listen     = flag.String("listen", "127.0.0.1:0", "监听地址；必须为本机回环")
		aiPython   = flag.String("ai-python", "", "AI 进程的 Python 解释器路径（默认 SAGEPT_AI_PYTHON 环境变量或 .venv/bin/python）")
		showVer    = flag.Bool("version", false, "打印版本号后退出")
	)
	flag.Parse()

	if *showVer {
		fmt.Println(version)
		return nil
	}

	root, err := filepath.Abs(*dataRoot)
	if err != nil {
		return err
	}

	// ★ 应用日志（2026-10-23）：root 一确定就开，后面每一步都要留证。
	//
	// 落点 `data/logs/core/`，与审计链（`data/audit/`）**物理分开**：
	//   这份是可轮转、可清理的系统运行日志；审计链是只追加、不可清理的操作留痕。
	// 目录级隔离（设计 §7.1 硬规则 2）：核心只写 core/，不碰 ai/ 与 app/。
	//
	// ⚠️ 开不起来**不拦启动**（日志是增强件，不是前置条件）：降级为"只打终端"，
	//    并如实说一句 —— 否则使用者会遇到"日志页空着，但没人知道为什么空"。
	// ⚠️ 必须在拿到 root 之后初始化：在那之前连"日志该写哪"都还不知道，
	//    硬编码一个相对路径会在不同工作目录下写丢。
	if _, lerr := logging.Init(filepath.Join(root, "logs", "core")); lerr != nil {
		logging.Warn("[core] ⚠️ 日志文件未能启用（%v）—— 本次运行只输出到终端\n", lerr)
	}
	defer func() { _ = logging.Close() }()

	// 构建指纹在起服务前算定（读一次自身，几十毫秒）。必须在这里算而不能拖到
	// 健康检查时：进程活着期间磁盘上的二进制可能被重编替换，拖后算到的是新
	// 文件的哈希 —— 旧进程会冒充新构建，恰恰放过要抓的形态（buildinfo 包注释）。
	// 顺手打进启动日志："连到的是哪次编译"从此有唯一凭据。
	//
	// ⚠️ 位置在日志初始化之后（2026-10-23 挪）：这一行是排障的**第一凭据**，
	//    必须也在文件里 —— 排在 Init 之前就只落在终端上，事后翻文件翻不到。
	logging.Info("[core] 构建指纹：%s\n", buildinfo.Fingerprint())

	// ① 单实例锁必须最先拿。两个 core 同时运行会让审计链的 seq 分叉（见 process 包注释）。
	ledger, err := process.Acquire(filepath.Join(root, "runtime", "core.lock"), version)
	if err != nil {
		return err
	}
	defer ledger.Release()
	logging.Info("[core] 单实例锁已取得（pid=%d）\n", os.Getpid())

	// ★ 待生效的恢复（★ 2026-10-25「备份与恢复」）：必须在**开任何库之前**应用 ——
	//    运行中热换库文件会撞上内存里的旧密钥与已打开的旧连接，所以恢复是
	//    两段式：RPC 只"验包 + 暂存"（RestoreData），这里换文件（清 WAL/SHM
	//    由 ApplyPendingRestore 负责，不清的话旧页会"复活"，恢复等于没发生）。
	//    起不来（元数据坏 / 缺文件）就如实失败退出：宁可让使用者来找，
	//    也不盲目跳过一次他们明确点过的恢复。
	restoredDetail := ""
	if restored, detail, rerr := server.ApplyPendingRestore(root); rerr != nil {
		return fmt.Errorf("应用待生效的数据恢复失败: %w", rerr)
	} else if restored {
		restoredDetail = detail
		logging.Info("[core] 数据恢复已生效：%s\n", detail)
	}

	// ② 业务库：先迁移再使用。迁移只允许在这里跑（§7.1 + §8.2 铁律 1）。
	ctx := context.Background()
	store, err := storage.Open(filepath.Join(root, "database", "sagept.db"), storage.Options{})
	if err != nil {
		return fmt.Errorf("打开业务库失败: %w", err)
	}
	defer store.Close()

	if backupPath, berr := backupBeforeProjectIsolation(ctx, store, root); berr != nil {
		return fmt.Errorf("项目隔离迁移前备份失败: %w", berr)
	} else if backupPath != "" {
		logging.Info("[core] 项目隔离迁移前业务库快照：%s\n", backupPath)
	}

	applied, err := storage.Migrate(ctx, store, *migrations)
	if err != nil {
		return fmt.Errorf("执行业务库迁移失败: %w", err)
	}
	if len(applied) > 0 {
		logging.Info("[core] 业务库迁移完成：%s\n", strings.Join(applied, ", "))
	} else {
		logging.Info("[core] 业务库已是最新（无待执行迁移）\n")
	}
	// 备份恢复后，迁移台账可能来自旧库；以待归类台账重新确认维护门禁，
	// 不能让“状态行写 complete”覆盖实际仍存在的待归类数据。
	isolationState, iserr := store.ReconcileIsolationState(ctx)
	if iserr != nil {
		return fmt.Errorf("确认项目隔离迁移状态失败: %w", iserr)
	}
	if isolationState.State != "complete" {
		logging.Warn("[core] ⚠️ 项目隔离迁移尚未完成（待归类 %d 项）——项目业务接口、AI、MCP 与后台派发保持关闭\n",
			isolationState.LegacyItems)
	}

	// ★ 日志级别（2026-10-23 T3）：**只在这里读一次**，与扫描默认参数同一条纪律。
	// 所以"改了要重启核心才生效"是**结构上的事实**，而不是靠调用方自觉
	// （本项目"同一件事两个入口就是事故"）。
	//
	// ⚠️ 必须在迁移之后读：`settings` 表是迁移建出来的，之前读到的永远是默认值。
	// ⚠️ 读不到 / 没配过 / 值认不出 → 出厂默认（`GetSettingWithDefault` + `ParseLevel`
	//    的"缺省不等于错误"），一个拼错的级别名不该让核心起不来。
	logging.SetLevel(logging.ParseLevel(
		store.GetSettingWithDefault(ctx, logging.SettingKeyLevel, logging.LevelDefaultName)))
	logging.Info("[core] 日志级别：%s（改了要重启核心才生效）\n",
		strings.TrimSpace(logging.CurrentLevel().String()))

	// AI 的级别：核心读出来，拉起子进程时以 `--log-level` 传过去 ——
	// **AI 不认识 `settings` 表**（它只认命令行），所以这条必须由核心代劳。
	aiLogLevel := store.GetSettingWithDefault(
		ctx, logging.SettingKeyAILevel, logging.LevelDefaultName)

	// ③ 审计链：密钥 → 打开 → 自愈 → 校验。
	key, err := audit.LoadOrCreateKey(filepath.Join(root, "runtime", "audit.key"))
	if err != nil {
		return err
	}
	auditLog, err := audit.Open(ctx, audit.Options{
		Path:           filepath.Join(root, "audit", "audit.db"),
		Key:            key,
		MigrationsDir:  *migrations, // 不传的话审计库会是空库：连 audit_log 表都不存在
		CheckpointPath: filepath.Join(root, "audit", audit.DefaultCheckpointName),
	})
	if err != nil {
		return fmt.Errorf("打开审计链失败: %w", err)
	}
	defer auditLog.Close()
	stopCP := auditLog.StartCheckpointTicker()
	defer stopCP()
	logging.Info("[core] 审计密钥指纹：%s\n", audit.Fingerprint(key))

	// 自愈：把上次崩溃遗留的 intent 收尾（§5.4.4 第 ④ 步）
	rec, err := auditLog.RecoverStale(ctx, 5*time.Minute, projectProbe(store))
	if err != nil {
		return fmt.Errorf("审计自愈失败: %w", err)
	}
	if rec.Scanned > 0 {
		logging.Info("[core] 审计自愈：扫描 %d 条滞留 intent，补记 %d，判中止 %d，失败 %d\n",
			rec.Scanned, rec.Committed, rec.Aborted, rec.Failed)
	}

	// 启动校验：链是完整的才敢继续对外服务
	verify, err := auditLog.VerifyChain(ctx, 1)
	if err != nil {
		return fmt.Errorf("审计链校验失败: %w", err)
	}
	logging.Info("[core] %s\n", verify.VerifyResultLine())
	if verify.State != audit.StateValid {
		logging.Warn("[core] ⚠️ 审计链异常：服务照常启动（只读与检索不受影响），但界面上的审计状态会明确显示异常。\n")
	}

	// 恢复已生效 → 第一件事就是把它记进**恢复后的**审计链（留痕的完整性
	// 从恢复那一刻重新开始计数，这条是"谁在什么时候恢复过"的起点）。
	if restoredDetail != "" {
		if _, aerr := auditLog.Append(ctx, audit.Record{
			EventType: "restore_applied", Actor: "system", Source: "core", Detail: restoredDetail,
		}); aerr != nil {
			logging.Warn("[core] ⚠️ 恢复生效事件未能写入审计链：%v\n", aerr)
		}
	}

	// ②·续 业务侧的"上次没跑完"收尾：工作流运行是在内存里跑的，
	// 进程一退出就没人接着跑了。不收尾的话那些记录会永远停在「运行中」，
	// 界面上看着像还在跑、点取消也没人应 —— 于是"终态必须真的到得了"这条规矩
	// 在启动侧也要落实一次。**只动状态，不删数据**：跑过的那段痕迹继续留着。
	if n, rerr := store.FailStaleRuns(ctx); rerr != nil {
		// 收尾失败不拦启动（它是清理，不是前置条件），但要如实报出来。
		logging.Warn("[core] ⚠️ 收尾中断的工作流运行失败：%s\n", rerr.Message)
	} else if n > 0 {
		logging.Info("[core] 收尾中断的工作流运行：%d 条（记为失败，痕迹保留）\n", n)
	}
	// 智能体运行同一道理：循环在 Python 侧、句柄表在内存里，进程一重启
	// 那些 running / waiting_confirmation 就没人能推进了（照 FailStaleRuns 先例）。
	if n, rerr := store.FailStaleAgentRuns(ctx); rerr != nil {
		logging.Warn("[core] ⚠️ 收尾中断的智能体运行失败：%s\n", rerr.Message)
	} else if n > 0 {
		logging.Info("[core] 收尾中断的智能体运行：%d 条（记为失败，痕迹保留）\n", n)
	}
	// 扫描任务是同一条规矩的第三份（★ 2026-10-25「任务调度与控制批」）：
	// 上一版只收了工作流与智能体运行，任务永远停在 running —— 现在补齐。
	// paused 一并收：旧版「暂停」是幽灵动作（撤入口后历史 paused 行同样到不了终态）。
	// 与前两份不同的一点：任务有**审计链**，收尾要记一笔（人可查"哪些任务被中断了"）。
	if n, ids, terr := store.InterruptStaleTasks(ctx); terr != nil {
		logging.Warn("[core] ⚠️ 收尾中断的任务失败：%v\n", terr)
	} else if n > 0 {
		logging.Info("[core] 收尾中断的任务：%d 条（记为 interrupted，痕迹保留）\n", n)
		detail, _ := json.Marshal(map[string]any{"interrupted": ids, "count": n})
		if _, aerr := auditLog.Append(ctx, audit.Record{
			EventType: "task_interrupted", Actor: "system", Source: "core", Detail: string(detail),
		}); aerr != nil {
			logging.Warn("[core] ⚠️ 任务中断收尾事件未能写入审计链：%v\n", aerr)
		}
	}

	// ④ IPC 令牌
	token, err := server.LoadOrCreateToken(filepath.Join(root, "runtime", "ipc_token"))
	if err != nil {
		return err
	}

	// ⑤ 组装依赖
	bus := event.NewBus()
	bus.Start()
	defer bus.Stop()

	// 出站出口（2026-09-20 起）：唯一的对外拨号点，只拨本任务声明的目标与端口。
	// 原「出站治理」的白名单门禁已按所有者裁定整体删除（无生产调用方 + 要求默认放行）。
	outboundProxy := outbound.New()

	// AI 进程（P1-2 专线）：监督者拉起 python -m ai，stdio JSON-RPC 双向通道。
	// ⚠️ 启动失败 / 进程崩溃 / 连续失败降级都**不拦核心启动** ——
	//    AI 不可用 ≠ 核心不可用（守门检查 6：fail-closed 的另一面是"AI 坏了，核心照常"）。
	// 对端请求的分发器由 server 包提供（AIDispatcher：白名单闸门 → tool.invoke 实现）；
	// 它依赖的只有 Store / Audit / Bus / Executor，不含监督者 —— 先组 deps 再注入，无环。
	// 扫描默认参数（★ 2026-10-13「默认 User-Agent」）：从 `settings` 表读出后**注入**执行器。
	//
	// ⚠️ **配置只在这里读一次** —— 执行器自己不读配置。这不是偷懒：
	//    这样"**改了要重启核心才生效**"是**结构上的事实**，而不是靠调用方自觉
	//    （本项目"同一件事两个入口就是事故"）。将来其余扫描参数走同一条路。
	// ⚠️ 读不到 / 没配过 → 用出厂默认（`GetSettingWithDefault` 语义：缺省不等于错误）。
	scanUserAgent := store.GetSettingWithDefault(
		ctx, executor.SettingKeyUserAgent, executor.HttpUserAgent)
	// 同一个口径也适用于「默认协议」（★ 2026-10-13 第二批）：出厂默认
	// 就是改造前**写死在执行器里的那个顺序**（每端口先 HTTPS 后 HTTP），
	// 所以"没配过 = 行为与改造前逐字一致"，不会因为接了配置而改变扫描行为。
	scanProtocol := store.GetSettingWithDefault(
		ctx, executor.SettingKeyProtocol, executor.ProtocolHttpsFirst)
	// 「全平台速率上限」（★ 2026-10-13 第四批：限速接真）：同一条路 ——
	// **只在这里读一次**，然后注入执行器。改了要重启核心才生效。
	//
	// ⚠️ 改造前这里是 `ratelimit.New(...)` + 一句 `_ = limiter` —— 限速器
	//    **建出来就被丢弃**，全平台实际上没有任何速率控制。这一批把它接上了：
	//    解析与"关闭限速"的语义都在 `executor.RateLimitGate` 一处
	//    （`"0"` = 关闭 → nil 闸门；缺省/认不出 → 出厂默认）。
	scanRateGlobal := store.GetSettingWithDefault(
		ctx, executor.SettingKeyRateGlobal, strconv.Itoa(executor.RateGlobalDefault))
	rateGate := executor.RateLimitGate(scanRateGlobal)
	// 「扫描并发档位」「拨号超时」（★ 2026-10-25 扫描参数批）：同一条路 ——
	// **只在这里读一次**，折算口径都在 executor 包的一处（`ConcurrencyTier` /
	// `DialTimeoutSetting`，白名单档位制：认不出 → 出厂默认 = 改造前的行为）。
	// 改了要重启核心才生效。
	scanWorkers := executor.ConcurrencyTier(
		store.GetSettingWithDefault(ctx, executor.SettingKeyConcurrency, ""))
	scanDialTimeout := executor.DialTimeoutSetting(
		store.GetSettingWithDefault(ctx, executor.SettingKeyDialTimeout, ""))
	// 「默认端口范围」是**自由文本**（语法同界面任务创建框），装配时解析一次：
	// 空串/没设过 → 出厂默认（DefaultPortsSpec 的那五个常用端口）；
	// 写坏了解析不出 → 记一条警告后**同样回落出厂默认** —— 不静默用别的端口集，
	// 但重启日志里必须能看见这件事。
	// 「任务失败自动重试」（★ 2026-10-26 调度器批 · 第一件）：同一条路 —— 只在这里读一次，
	// 折算成档位（0 = 关闭 = 改造前行为）。**改了要重启核心才生效**。
	taskAutoRetry := server.AutoRetryLimit(
		store.GetSettingWithDefault(ctx, server.SettingKeyTaskRetryAuto, ""))
	scanPortsDefault, portsDefaultErr := executor.ParsePortSpec(store.GetSettingWithDefault(
		ctx, executor.SettingKeyPortsDefault, executor.DefaultPortsSpec))
	if portsDefaultErr != nil {
		logging.Warn("[core] ⚠️ 默认端口范围配置无效：%s（按出厂默认 %s 处理）\n",
			portsDefaultErr, executor.DefaultPortsSpec)
		scanPortsDefault = nil
	}

	retryPlanner := server.NewTaskRetryPlanner(store, taskAutoRetry)
	authGuard := server.NewAuthorizationGuard(store, auditLog, bus)
	// 后台自动重试与 gRPC 入口必须共用同一个进程内作用域管理器；它不落库，
	// 所以核心重启后所有旧作用域自然失效。
	scopeManager := projectscope.NewManager(60 * time.Second)
	exec := executor.New(executor.Deps{
		Store: store,
		Audit: auditLog,
		Bus:   bus,
		Proxy: outboundProxy,
		// 默认 User-Agent：**改了要重启核心才生效**（理由见上面读取处）。
		UserAgent: scanUserAgent,
		// 默认协议：同一条路、同一个生效口径。
		Protocol: scanProtocol,
		// 全平台速率上限（★ 2026-10-13 第四批）：同一条路。
		// **nil = 关闭限速**（设置值填 0）—— 不是"速率 0"。
		Gate: rateGate,
		// 扫描并发档位 / 拨号超时 / 默认端口范围（★ 2026-10-25 扫描参数批）：
		// 同一条路、同一个生效口径（重启核心才生效）。
		Workers:      scanWorkers,
		DialTimeout:  scanDialTimeout,
		PortsDefault: scanPortsDefault,
		// 失败终态的事务内自动重试计划由任务生命周期决定。
		RetryPlanner: retryPlanner,
		// 授权守卫在 server 层唯一实现，执行器仅通过接口在启动事务与派发边界调用。
		AuthorizationGuard: authGuard,
	})
	deps := server.Deps{
		Cfg: server.Config{
			ListenAddr: *listen,
			Token:      token,
			DataRoot:   root,
			Version:    version,
		},
		Store: store,
		Audit: auditLog,
		Bus:   bus,
		// 执行器（2026-09-19）：所有对外拨号经 outboundProxy 单点强制。
		Executor:       exec,
		AutoRetryLimit: taskAutoRetry,
		StartedAt:      time.Now().UTC(),
		// 审计链密钥（2026-10-01 报告批次）：报告的 HMAC 防伪签名复用审计链
		// 密钥（设计 D-31）。**只经这里进服务**——不导出、不落日志、不进契约；
		// 界面侧永远见不到它，签名与校验只能在核心发生。
		AuditKey:    key,
		Scopes:      scopeManager,
		ExecAuth:    executionauth.NewManager(scopeManager, store, 0),
		McpBindings: executionauth.NewMcpBindingManager(scopeManager, store),
	}

	// 对外 MCP（方案 V3.3 · B1 骨架 + B2 工具与调用翻译）：**只构造、不启动**。
	//
	// 三条口径：
	//  ① **默认关闭**（D-7）：核心启动一律 stopped，不监听任何端口 ——
	//     不监听就是最硬的"不暴露"，比任何开关都可靠；
	//  ② 端口只有一个来源（`settings` 的 `mcp.port`，缺省 9701），
	//     监听地址写死 127.0.0.1（`mcp.ListenHost`），**不可配**；
	//  ③ 起不来 / 令牌写不进去**只降级不阻断**：对外 MCP 是增强件，
	//     不是核心的前置条件（与 AI 子进程同一取舍）。
	//
	// ⚠️ 这里**只读一次**端口：与扫描参数同一条纪律 —— "改了要重启核心才生效"
	//    是结构上的事实，而不是靠调用方自觉。
	//
	// ⚠️ 装配顺序：先有 deps，才有 Invoker（它要 Store / Executor / Audit / Bus）。
	//    MCP 层**不认识**这些依赖，只拿到一个回调 —— 这是"零执行代码"的结构保证。
	mcpPort, mcpPortErr := parseMCPPort(store.GetSettingWithDefault(ctx, mcp.SettingKeyPort, ""))
	if mcpPortErr != nil {
		logging.Warn("[core] ⚠️ 对外 MCP 端口配置无效：%s（按出厂默认处理）\n", mcpPortErr)
	}
	mcpSvc := mcp.New(mcp.Config{
		DataRoot: root,
		Port:     mcpPort,
		Version:  version,
		Invoker:  server.NewMCPInvoker(deps),
		// 参数层拒绝 → `mcp_call_rejected` 事件（方案 §14.1 / §18：不写审计）。
		// 业务层的拒绝在 server 包就地发（那边有 Bus），两层不重复发同一件事。
		OnRejected: func(r mcp.Rejection) {
			payload, _ := json.Marshal(map[string]string{"tool": r.Tool, "reason": r.Reason})
			bus.Publish(event.Event{
				Type:    event.MCPCallRejected,
				Source:  audit.SourceMCP,
				Actor:   audit.ActorMCPClient,
				Payload: string(payload),
			})
		},
	})
	defer func() { _ = mcpSvc.Stop(context.Background()) }()
	deps.Mcp = mcpSvc
	deps.McpBindings.SetServiceCheck(func() (bool, bool) {
		st := mcpSvc.Status()
		return st.State == mcp.StateRunning, st.HighRiskAllowed
	})

	// 预置技能与 Payload 投影属于显式平台目录（owner_kind=platform），不是
	// “空项目全局数据”。P1 的数据层已强制这一点，因此可继续使用同一幂等种子。
	if n, serr := server.SeedPresetSkills(ctx, deps); serr != nil {
		logging.Warn("[core] ⚠️ 预置技能未能全部装好：%s\n", serr.Message)
	} else if n > 0 {
		logging.Info("[core] 已装入平台预置技能 %d 条\n", n)
	}
	if n, serr := server.SeedPayloadSamples(ctx, deps); serr != nil {
		logging.Warn("[core] ⚠️ 平台 Payload 样例未能装好：%s\n", serr.Message)
	} else if n > 0 {
		logging.Info("[core] 已装入平台 Payload 样例 %d 条\n", n)
	}
	stopReconcile := server.StartPayloadProjectionReconcile(ctx, deps)
	defer stopReconcile()
	// P4: system knowledge is read-only and bound to this installation build.
	if n, serr := server.SeedSystemKnowledge(ctx, deps, version); serr != nil {
		logging.Warn("[core] ⚠️ 系统知识未能全部装好：%s\n", serr.Message)
	} else if n > 0 {
		logging.Info("[core] 已装入系统只读知识 %d 条（build=%s）\n", n, version)
	}

	// ②·续三·乙 定时维护（2026-10-25）：自动定时备份（P2-④ 落地）+ 运行时
	// 临时产物清理。启动首轮（延迟 30s 不拦监听）+ 每 24 小时一轮；开关每轮
	// 现读设置表 —— 改完下一轮生效，无需重启核心。stop 与对账同一条 defer 纪律。
	stopMaintenance := server.StartMaintenance(ctx, deps)
	defer stopMaintenance()

	// 持久化自动重试：到期任务从 SQLite 领取，核心重启后继续处理；
	// 人工重试已替代 / 项目归档 / 工具禁用等都会在领取时复核后跳过。
	stopTaskRetry := server.StartTaskRetryWorker(ctx, deps)
	defer stopTaskRetry()
	stopAuthExpiry := server.StartAuthorizationExpiryWorker(ctx, deps)
	defer stopAuthExpiry()

	// ②·续四 会话工具调用计数器（三级刹车的第三级）：一张表两处用 ——
	// AIDispatcher 的硬闸按它放行，智能体运行开跑时按配置登记 run 的生效上限
	// （SetSessionLimit）。必须在建分发器之前装填：晚一步 = 分发器自造一张，
	// 智能体的上限登记就形同虚设。
	deps.ToolBudget = server.NewAIToolBudget()
	// AI 能力启动的后台智能体运行与 AgentService 共用同一张取消表：
	// 没有它，智能体页点「中止」找不到对话发起的运行。
	deps.AgentRuns = server.NewAgentRunRegistry()
	// 工作流同理：AI 能力启动的运行必须能被同一 WorkflowService 取消入口找到。
	deps.WorkflowRuns = server.NewWorkflowRunRegistry()

	aiSup := aibridge.NewSupervisor(aibridge.Config{
		PythonBin:       findAIPython(*aiPython),
		DataRoot:        root,
		Dispatch:        server.AIDispatcher(deps),
		DispatchContext: server.AIDispatcherContext(deps),
		// AI 的日志落点（★ 2026-10-23）：`data/logs/ai/` —— 与核心的 `logs/core/` 分端隔离。
		// AI 侧不改代码（它的约定就是"日志走 stderr"），由核心把 stderr 搬进这个目录。
		// 改造前这些行全混进核心自己的日志文件里，正是设计 §7.1 明文禁止的形态。
		LogDir: filepath.Join(root, "logs", "ai"),
		// AI 的日志级别：核心从 `settings` 读出来、在这里传下去（★ 2026-10-23 T3）。
		// AI 不认识 `settings` 表，只认命令行 —— 这条必须由核心代劳。
		LogLevel: aiLogLevel,
		// 状态沿 → 事件（★ 2026-10-26 通知接真）：只挑两条对使用者有意义的沿 ——
		// 「曾 ready 的进程退出」（ai_unavailable）与「退出后握手成功」（ai_restored）。
		// 启动失败 / 降级**不发事件**：那是"从来没起来过"，启动现场（健康组件、
		// 日志、模型弹窗）已经如实可见，铃铛不该替启动失败刷屏；
		// 首次启动就握手成功也不算"恢复"（没断过谈不上恢复）。
		OnStateChange: func(from, to aibridge.State, st aibridge.Status) {
			var eventType string
			payload := map[string]string{}
			switch {
			case from == aibridge.StateReady && to == aibridge.StateRestarting:
				eventType = event.AIUnavailable
				payload["reason"] = st.LastError
			case from == aibridge.StateRestarting && to == aibridge.StateReady:
				eventType = event.AIRestored
				if st.Model != "" {
					payload["model"] = st.Model
				}
			default:
				return
			}
			raw, _ := json.Marshal(payload)
			bus.Publish(event.Event{
				Type:    eventType,
				Source:  "core",
				Actor:   audit.ActorSystem,
				Payload: string(raw),
			})
		},
	})
	deps.AIBridge = aiSup
	aiSup.Start()
	defer aiSup.Stop()

	srv, err := server.New(deps)
	if err != nil {
		return err
	}
	if err := srv.Start(); err != nil {
		return err
	}
	defer srv.Stop()

	logging.Info("[core] 已监听 %s（仅本机回环）\n", srv.Addr())
	logging.Info("[core] 版本 %s · 数据目录 %s\n", version, root)
	logging.Info("[core] 出站通道：任务出站只拨本任务声明的目标与端口（单点出口）\n")
	if rateGate == nil {
		logging.Info("[core] 全平台速率上限：已关闭（设置项填 0 = 不限速）\n")
	} else {
		logging.Info("[core] 全平台速率上限：%s 请求/秒（超出即排队等待，不是丢弃）\n", scanRateGlobal)
	}
	// 对外 MCP 如实报"没开"，并给出端点 —— 端点由端口派生（唯一出处），
	// 使用者照着它填客户端配置即可，不用自己拼。
	mcpStatus := mcpSvc.Status()
	logging.Info("[core] 对外 MCP：未启用（默认关闭，需在界面开启）· 端点 %s · 对外工具 %d 个（高危档关闭）\n",
		mcpStatus.Endpoint, len(mcpStatus.Tools))
	if mcpStatus.Notice != "" {
		logging.Info("[core] 对外 MCP：%s\n", mcpStatus.Notice)
	}

	// ⑥ 等待退出信号
	sig := make(chan os.Signal, 1)
	signal.Notify(sig, syscall.SIGINT, syscall.SIGTERM)
	<-sig
	logging.Info("\n[core] 收到退出信号，正在优雅停止…\n")
	return nil
}

// backupBeforeProjectIsolation 只在实际已有旧业务库、且 0042 尚未执行时
// 保存一份 SQLite 一致性快照。P1 的隔离迁移只改业务库；审计库、项目文件
// 和向量目录不在本次 DDL/数据变换范围内，因此不需要做整目录复制。
// 新装空库不生成无意义的备份。
func backupBeforeProjectIsolation(
	ctx context.Context, store *storage.Store, root string,
) (string, error) {
	var projectsTable int
	if err := store.Reader().QueryRowContext(ctx,
		`SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='projects'`).
		Scan(&projectsTable); err != nil {
		return "", err
	}
	if projectsTable == 0 {
		return "", nil
	}
	var migrationTable int
	if err := store.Reader().QueryRowContext(ctx,
		`SELECT COUNT(*) FROM sqlite_master
		  WHERE type='table' AND name='schema_migrations'`).Scan(&migrationTable); err != nil {
		return "", err
	}
	if migrationTable > 0 {
		var alreadyApplied int
		if err := store.Reader().QueryRowContext(ctx,
			`SELECT COUNT(*) FROM schema_migrations
			  WHERE version LIKE '0042_%'`).Scan(&alreadyApplied); err != nil {
			return "", err
		}
		if alreadyApplied > 0 {
			return "", nil
		}
	}
	dir := filepath.Join(root, "backups")
	if err := os.MkdirAll(dir, 0o750); err != nil {
		return "", err
	}
	destination := filepath.Join(dir, "pre-project-isolation-"+
		time.Now().UTC().Format("20060102T150405.000000000Z")+".db")
	if err := store.BackupInto(ctx, destination); err != nil {
		return "", err
	}
	return destination, nil
}

// projectProbe 实现审计自愈时"业务库到底有没有这条记录"的判定。
// 只认 project_created_intent：第一批落地了项目创建，
// 其余 intent 类型（任务创建等）的落库形状不同，等对应能力上线时在这里补分支 ——
// 现在统一返回"不存在"，即按 aborted 处置，这是安全的一侧（不会把没发生的事记成已发生）。
func projectProbe(store *storage.Store) audit.BusinessProbe {
	return func(ctx context.Context, r audit.IntentRow) (string, bool, error) {
		if r.EventType != "project_created_intent" {
			return "", false, nil
		}
		var payload struct {
			ProjectID string `json:"project_id"`
		}
		if err := json.Unmarshal([]byte(r.Detail), &payload); err != nil || payload.ProjectID == "" {
			return "", false, nil
		}
		if _, err := store.GetProject(ctx, payload.ProjectID); err != nil {
			if e := status.As(err); e != nil && e.Code == status.CodeNotFound {
				return "", false, nil
			}
			return "", false, err
		}
		return payload.ProjectID, true, nil
	}
}

// parseMCPPort 解析 `settings` 里的对外 MCP 端口。
//
// 空串 = **没配过**（`settings` 里没有这个键）→ 返回 0，由 `mcp.New` 归一到出厂默认，
// 这不算错误、不提示。非数字才是配置错误：如实报出来，但仍按默认处理
// （不因为一个端口拼错就拒绝启动核心）。
func parseMCPPort(raw string) (int, error) {
	raw = strings.TrimSpace(raw)
	if raw == "" {
		return 0, nil
	}
	port, err := strconv.Atoi(raw)
	if err != nil {
		return 0, fmt.Errorf("%q 不是数字", raw)
	}
	return port, nil
}

// findAIPython 解析 AI 进程的 Python 解释器路径：显式参数 > 环境变量 > 仓库 .venv。
//
// 找不到返回**空串**（不报错不拦启动）：监督者会进 not_configured 状态，
// 健康组件如实说"AI 层未启用" —— AI 是增强件，不是核心的前置条件。
func findAIPython(explicit string) string {
	if explicit != "" {
		return explicit
	}
	if env := strings.TrimSpace(os.Getenv("SAGEPT_AI_PYTHON")); env != "" {
		return env
	}
	for _, cand := range []string{".venv/bin/python", ".venv/bin/python3"} {
		if st, err := os.Stat(cand); err == nil && !st.IsDir() {
			return cand
		}
	}
	return ""
}
