package mcp

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	sdkmcp "github.com/modelcontextprotocol/go-sdk/mcp"
)

// State 是服务状态机的取值（方案 §6）。**界面只认这五个词**，
// 不许在别处另造"运行中 / 已开启"之类的同义词 —— 两份词表必然漂移。
type State string

const (
	StateStopped  State = "stopped"
	StateStarting State = "starting"
	StateRunning  State = "running"
	StateStopping State = "stopping"
	StateFailed   State = "failed"
)

// Rejection 描述一次**被拒的调用**。
//
// 它不是错误对象：错误已经原话回给外部 AI 了，这里带的是"要通知平台"的最小事实
// （哪个工具、为什么）。**不含项目名 / 目标原文**之外的使用者输入 —— 事件是给
// 界面看的「最近活动」与告警，不是审计（方案 §18：被拒的调用不写审计）。
type Rejection struct {
	Tool   string // MCP 工具名（AIAlias）；参数还没解析到工具名时为空
	Reason string // 人话原因（与回给外部 AI 的正文同源，不另写一份）
}

// Config 是构造参数。**只有五个字段**：能给的越少，"顺手查一下库"的诱惑越小。
type Config struct {
	// DataRoot 是数据根目录（令牌落在 `<DataRoot>/runtime/.mcp_token`）。
	DataRoot string
	// Port 是初始端口。非法值（越界 / 0）由 New 归一到出厂默认并在 Status 里如实说明。
	Port int
	// Version 是核心版本号，写进 MCP `initialize` 的 serverInfo。
	Version string
	// Invoker 是业务出口（建任务 + 等终态 + 取明细）。**可空**：
	// 空时服务照样能起（`tools/list` 正常），但每次 `tools/call` 都会如实说
	// "尚未接上执行通道"—— 这比"能列工具、一调就崩"好。
	Invoker Invoker
	// OnRejected 可选：**参数层**拒绝时回调一次（nil = 不通知）。
	// 用途是发 `mcp_call_rejected` 事件（方案 §18）—— 本包不认识事件总线，
	// 只把事实递出去，发不发、怎么发由装配方决定。
	// ⚠️ 业务层（项目不存在 / 工具未登记）的拒绝**不走这里**：那在 server 包
	// 发生，那边自己有 Bus，就近发事件 —— 同一件事两个通知点必然漂移。
	OnRejected func(Rejection)
}

// Status 是**给界面看的全部事实**。界面不自己推导任何一项（尤其端点）。
type Status struct {
	State     State
	Port      int
	Endpoint  string
	Listening bool
	// Token 只在运行中给明文（供"复制令牌 / 复制配置"）；未运行给空串 ——
	// 给一把"文件里躺着、但服务没开"的令牌，会让人以为现在就能用。
	Token string
	// TokenMasked 是掩码形式（首 6 位 + 点 + 尾 4 位），列表 / 详情展示用 —— 与 Token 同口径，
	// 运行中才有（下一次启动可能轮换，展示"旧令牌的掩码"会误导）。
	TokenMasked string
	// Error 是**致命**原因（状态为 failed 时才有）：端口被占用、令牌写不进去。
	Error string
	// Notice 是**非致命**提示：改端口失败已退回旧端口时，状态仍是 running。
	// 与 Error 分开是刻意的 —— 混在一起会让界面把"退回旧端口"画成"启动失败"。
	Notice string
	// HighRiskAllowed 是"允许高危工具"开关的当前值（方案 §17 的 B 档）。
	HighRiskAllowed bool
	// Tools 是当前档位下对外可见的工具（名字 + 风险级别 + 档位）。
	// 界面按档位分组展示它，不自己推导（推导必然与注册表分叉）。
	Tools []ToolInfo

	// ── 外部接入的痕迹（2026-10-20）────────────────────────────────────
	//
	// 为什么要有这组：只记"成功建了任务"的话，「令牌填错」与「服务没人连」
	// 在界面上长得一模一样 —— 使用者会为了一个填错的令牌去反复重启服务。
	// 这组字段把"有人来过、但被挡在门外"与"根本没人来"分开。
	//
	// ⚠️ 都是**本次启动以来**的事实（Start 时清零）：跨重启保留会让一条
	// 上周的拒绝永远挂在界面上，看起来像现在还在被人试。
	LastSeen         time.Time // 最近一次**通过门卫**的请求（零值 = 从未有过）
	LastSeenClient   string    // 对方在 initialize 里自报的名字（可能为空）
	LastReject       time.Time // 最近一次被门卫拒绝（零值 = 没被拒过）
	LastRejectReason string    // Guard 的 RejectReason* 代号，界面负责翻译
	RejectCount      int64     // 本次启动以来的拒答次数

	// ── 业务层拒绝（2026-10-20 补）──────────────────────────────────────
	//
	// 与上面那组**分开**是刻意的：两者要做的动作完全不同 ——
	//  · LastReject：请求**没进来**（令牌错 / 地址错 / 跨站），要查客户端配置；
	//  · LastDenied：请求**进来了但没干成**（项目已归档、项目名对不上、缺目标、
	//    高危没开、工具刚被关掉），要查业务侧的状态。
	// 合成一个字段，界面就只能说一句含糊的"有请求被拒"，使用者仍要自己猜。
	//
	// 为什么以前没有：这些拒绝当时只发了 `mcp_call_rejected` 事件（进"最近活动"），
	// 而事件是**推送**的 —— 页面打开时看不到过去发生过的事。于是外部 AI 调一次
	// 归档项目被拒，MCP 页上显示的还是"还没有调用过工具"，与"没人来过"同形。
	LastDenied       time.Time // 最近一次业务层拒绝（零值 = 没被拒过）
	LastDeniedTool   string    // 被拒的工具（模型侧的调用名；解析不出时为空）
	LastDeniedReason string    // 核心给的原因原话（已是中文；界面不另造一套）
}

// ToolInfo 是给界面用的工具摘要（**不是工具定义**，定义在 core/internal/tools）。
// 导出文档也从这里取 —— 同一份清单，不许第二处再查注册表。
type ToolInfo struct {
	Name        string
	AIAlias     string
	DisplayName string
	RiskLevel   string
	Tier        string
	Description string
}

// Service 是对外 MCP 服务的句柄。零值不可用，必须经 New。
type Service struct {
	cfg Config

	mu     sync.RWMutex
	state  State
	port   int
	errMsg string
	notice string
	srv    *http.Server
	lis    net.Listener

	// token 用 atomic.Value 而不是加锁字段：门卫每个请求都要读它，
	// 而轮换是低频写 —— 读多写少，没必要让所有请求排在同一把锁上。
	token atomic.Value // string

	// rotated 记录"本进程是否已经生成过令牌"。
	//
	// ⚠️ 口径（方案 §19「每次核心启动重新生成」的落地方式）：**本进程首次成功
	// 启动时轮换一次**，之后关闭再开沿用同一把。理由有两条：
	//  ① 默认关闭 —— 核心启动时服务根本没跑，"启动时生成"会为一个未启用的功能
	//     在磁盘上留一份密钥，违反"最小暴露面"；
	//  ② 改端口会走"停 → 起"，若每次都轮换，用户改个端口就要重新配一遍客户端。
	rotated bool

	// invoker 是业务出口（可空，见 Config.Invoker）。
	invoker Invoker
	// onRejected 是参数层拒绝的回调（可空，见 Config.OnRejected）。
	onRejected func(Rejection)
	// highRisk 是"允许高危工具"开关。改变它会**重建** SDK server ——
	// 见 SetHighRiskAllowed 里的取舍说明。
	highRisk bool

	// sdk 是 SDK 的 Server 实例，工具在 rebuild 里按档位注册。
	// ⚠️ 换实例（而不是改实例里的工具表）：SDK 的 AddTool 只增不删，
	// "关掉高危"没法把工具摘下来 —— 而"看不见"最可靠的做法就是**真的没有**。
	sdk *sdkmcp.Server

	// bind 是监听函数的**测试接缝**（生产恒为 net.Listen）。
	//
	// 存在的唯一理由：验证"新端口起不来、旧端口也起不来"这条回滚失败分支
	// （方案 §8.1 第三种情形）。真实环境里那个窗口 —— 我们刚放开旧端口、
	// 别人恰好抢走的瞬间 —— 无法确定性复现，而这条分支恰恰是"绝不假装在跑"的落点。
	bind func(addr string) (net.Listener, error)

	// ── 外部接入痕迹（见 Status 里同名组的说明）────────────────────────
	// 只在本进程内累计，不落盘：重启清零是刻意的（上周的拒答不该挂在今天的界面上）。
	lastSeen         time.Time
	lastSeenClient   string
	lastReject       time.Time
	lastRejectReason string
	// lastDenied 是"进来了但被业务层拒"的最近一条（见 Status.LastDenied）。
	lastDenied       time.Time
	lastDeniedTool   string
	lastDeniedReason string
	rejectCount      int64
}

// New 构造服务，**不监听任何端口**（核心启动一律 stopped，方案 §6）。
func New(cfg Config) *Service {
	port, notice := normalizePort(cfg.Port)
	s := &Service{
		cfg:        cfg,
		state:      StateStopped,
		port:       port,
		notice:     notice,
		invoker:    cfg.Invoker,
		onRejected: cfg.OnRejected,
		bind: func(addr string) (net.Listener, error) {
			return net.Listen("tcp", addr)
		},
	}
	s.token.Store("")
	s.rebuild()
	return s
}

// rebuild 按当前档位重建 SDK server。
//
// 为什么重建而不是"注册全部、列表时过滤"：SDK 的 `AddTool` 只增不删，
// 而"高危未开启时这个工具不该存在"最可靠的表达就是**真的不注册**——
// 一个不存在的工具，既不会出现在 `tools/list`，也不可能有"绕过列表直接调"的路径。
func (s *Service) rebuild() {
	s.mu.RLock()
	highRisk := s.highRisk
	s.mu.RUnlock()

	srv := sdkmcp.NewServer(&sdkmcp.Implementation{
		Name:    "sagept",
		Title:   "SagePT",
		Version: s.cfg.Version,
	}, nil)
	// 授权层拒绝的**形状**（§14）：高危未开启时工具确实不注册，但外部模型
	// 该收到"属高危、去界面开"而不是 `unknown tool`。见 unauthorized.go。
	srv.AddReceivingMiddleware(s.toolRejectionMiddleware)
	// 握手时顺手记下"对方是谁"（自报的名字，只作展示，不作任何判定）。
	srv.AddReceivingMiddleware(s.initializeMiddleware)
	for _, spec := range ExposedTools(highRisk) {
		srv.AddTool(toolDef(spec), s.callHandler(spec))
	}

	s.mu.Lock()
	s.sdk = srv
	s.mu.Unlock()
}

// SetHighRiskAllowed 打开 / 关闭高危档（方案 §17）。默认关。
//
// 运行中切换**不需要重启服务**：`getServer` 是每请求回调，新请求自然拿到新实例。
func (s *Service) SetHighRiskAllowed(allowed bool) {
	s.mu.Lock()
	if s.highRisk == allowed {
		s.mu.Unlock()
		return
	}
	s.highRisk = allowed
	s.mu.Unlock()
	s.rebuild()
}

func (s *Service) sdkServer() *sdkmcp.Server {
	s.mu.RLock()
	defer s.mu.RUnlock()
	return s.sdk
}

// HighRiskAllowed 返回当前高危档开关（中间件判"为什么调不动"时要用）。
func (s *Service) HighRiskAllowed() bool {
	s.mu.RLock()
	defer s.mu.RUnlock()
	return s.highRisk
}

// normalizePort 把越界 / 未配置的端口归一到出厂默认，并给出**如实**说明。
//
// 静默归一是不行的：使用者改了配置却没生效，会以为是"改了没保存"。
func normalizePort(port int) (int, string) {
	if port == 0 {
		// 0 = 没配过（`settings` 里没有这个键）—— 正常情况，不提示。
		return DefaultPort, ""
	}
	if port < MinPort || port > MaxPort {
		return DefaultPort, fmt.Sprintf("配置的端口 %d 不合法（允许 %d–%d），已按出厂默认 %d 处理",
			port, MinPort, MaxPort, DefaultPort)
	}
	return port, ""
}

// Start 启动服务：starting → running。
//
// 失败**只降级不阻断**：调用方（main.go）不许因为 MCP 起不来就退出核心 ——
// 对外 MCP 是增强件，不是核心的前置条件（与 AI 子进程同一取舍）。
func (s *Service) Start(ctx context.Context) error {
	s.mu.Lock()
	if s.state == StateRunning || s.state == StateStarting {
		s.mu.Unlock()
		return nil
	}
	port := s.port
	s.state = StateStarting
	s.errMsg = ""
	s.notice = ""
	s.mu.Unlock()

	if err := s.listen(port); err != nil {
		s.setFailed(err.Error())
		return err
	}
	return nil
}

// listen 是"真正开始监听"的那一步。顺序刻意是 **先监听、后写令牌**：
//
//	端口被占用时，用户的客户端配置不该被无谓地作废（令牌一换，就得重新复制）。
//	反过来（先写令牌后监听）在端口冲突时会把令牌换掉，是纯粹的多余副作用。
func (s *Service) listen(port int) error {
	lis, err := s.bind(net.JoinHostPort(ListenHost, strconv.Itoa(port)))
	if err != nil {
		// 只说事实，不猜原因：可能是被占用，也可能是权限/防火墙。
		return fmt.Errorf("端口 %d 不可用（可能已被占用）", port)
	}

	tok, err := s.ensureToken()
	if err != nil {
		_ = lis.Close()
		return fmt.Errorf("令牌不可用：%w", err)
	}

	srv := &http.Server{
		Handler: NewGuard(s.currentToken, s.currentPort, s.noteReject).Wrap(s.routes()),
		// ⚠️ 只设"读头超时"：一次 `tools/call` 可能要等 30 分钟（方案 §25），
		// 设 WriteTimeout / ReadTimeout 会把正常的长调用当成超时掐断。
		ReadHeaderTimeout: 10 * time.Second,
		IdleTimeout:       120 * time.Second,
	}

	s.mu.Lock()
	s.srv = srv
	s.lis = lis
	s.token.Store(tok)
	s.state = StateRunning
	// 每次启动重新计数：跨重启保留会让上周的一条拒答永远挂在界面上，
	// 看起来像"现在还有人在试"，那是假警报。
	s.lastSeen = time.Time{}
	s.lastSeenClient = ""
	s.lastReject = time.Time{}
	s.lastRejectReason = ""
	s.rejectCount = 0
	s.lastDenied = time.Time{}
	s.lastDeniedTool = ""
	s.lastDeniedReason = ""
	s.mu.Unlock()

	go func() {
		// Serve 在正常 Stop 时返回 ErrServerClosed，那是预期路径，不当故障。
		if serr := srv.Serve(lis); serr != nil && !errors.Is(serr, http.ErrServerClosed) {
			s.failIfCurrent(srv, "服务异常退出："+serr.Error())
		}
	}()
	return nil
}

// ensureToken 取令牌：本进程第一次启动时生成新的，之后沿用文件里那把。
func (s *Service) ensureToken() (string, error) {
	s.mu.Lock()
	needRotate := !s.rotated
	s.rotated = true
	s.mu.Unlock()

	if needRotate {
		return RegenerateToken(TokenPath(s.cfg.DataRoot))
	}
	return LoadOrCreateToken(TokenPath(s.cfg.DataRoot))
}

// methodInitialize 是握手方法名（SDK 未导出的常量，这里只用一个字面量）。
const methodInitialize = "initialize"

// initializeMiddleware 记下对方自报的客户端名。
//
// ⚠️ 只作**展示**：不参与任何判定 —— 这个名字客户端可以随便填，
// 拿它做授权等于自欺。握手成功才记（`next` 报错说明这次握手没成，名字没有意义）。
func (s *Service) initializeMiddleware(next sdkmcp.MethodHandler) sdkmcp.MethodHandler {
	return func(ctx context.Context, method string, req sdkmcp.Request) (sdkmcp.Result, error) {
		res, err := next(ctx, method, req)
		if err != nil || method != methodInitialize {
			return res, err
		}
		if params, ok := req.GetParams().(*sdkmcp.InitializeParams); ok &&
			params != nil && params.ClientInfo != nil {
			s.setSeenClient(params.ClientInfo.Name)
		}
		return res, err
	}
}

// noteSeen 记"最近一次有请求通过门卫"。调用点在 Guard **之后**，
// 所以记下的一定是认证通过的请求。
func (s *Service) noteSeen() {
	s.mu.Lock()
	s.lastSeen = time.Now().UTC()
	s.mu.Unlock()
}

func (s *Service) setSeenClient(name string) {
	name = strings.TrimSpace(name)
	if name == "" {
		return
	}
	s.mu.Lock()
	s.lastSeenClient = name
	s.mu.Unlock()
}

// noteReject 记一次"被挡在门外"。**不写审计链**：没通过认证的请求没有身份，
// 写进去只会给审计掺进一个查不清的来源；状态里留最近一条足够排查。
func (s *Service) noteReject(reason string) {
	s.mu.Lock()
	s.lastReject = time.Now().UTC()
	s.lastRejectReason = reason
	s.rejectCount++
	s.mu.Unlock()
}

// NoteDenied 记一次"通过了门卫、但业务层没干成"（项目已归档 / 名字对不上 /
// 缺参数 / 高危没开 / 工具刚被关掉）。
//
// 由两处调用，**互不重叠**：
//   - 本包内：参数层与中间件拒绝走 `notifyRejected`，那里转调本方法；
//   - server 包：`publishRejection`（业务层五处出口）直接调本方法。
//
// ⚠️ 与 noteReject 同口径：**不写审计链**（方案 §18）。拒绝没有产生业务动作，
// 写进审计会让"审计条数"与"任务数"对不上；要查历史，事件流里有每一条
// `mcp_call_rejected`，只是页面打开时看不到过去 —— 所以状态里额外留最近一条。
func (s *Service) NoteDenied(tool, reason string) {
	reason = strings.TrimSpace(reason)
	if reason == "" {
		return // 没原因就不记：一条"不知道为什么被拒"的记录，比没有更容易误导
	}
	s.mu.Lock()
	s.lastDenied = time.Now().UTC()
	s.lastDeniedTool = strings.TrimSpace(tool)
	s.lastDeniedReason = reason
	s.mu.Unlock()
}

// routes 是 MCP 的 HTTP 路由。只有 `/mcp` 一条，其余一律 404。
func (s *Service) routes() http.Handler {
	h := sdkmcp.NewStreamableHTTPHandler(func(*http.Request) *sdkmcp.Server { return s.sdkServer() },
		&sdkmcp.StreamableHTTPOptions{
			// Stateless：不校验 `Mcp-Session-Id`，每个请求独立。
			// 方案 §11 定的是"普通 POST、一问一答"；省掉会话状态，也就没有
			// "会话表无限增长 / 重启后会话失效"这一族问题。
			Stateless: true,
			// JSONResponse：回 `application/json` 而不是 SSE 流。
			// 我们不做进度推送（方案明确不做），一问一答用 JSON 更直观，
			// 也让 `curl` 能直接验证（B5 端到端要用）。
			JSONResponse: true,
		})

	mux := http.NewServeMux()
	mux.Handle("/mcp", h)
	// 记"有人来过"：这一层在 Guard **里面**，走到这里就是认证通过的请求。
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		s.noteSeen()
		mux.ServeHTTP(w, r)
	})
}

// Stop 停止服务：stopping → stopped。**幂等**（未运行直接返回）。
func (s *Service) Stop(ctx context.Context) error {
	s.mu.Lock()
	srv, lis := s.srv, s.lis
	if srv == nil && lis == nil {
		s.state = StateStopped
		s.errMsg = ""
		s.mu.Unlock()
		return nil
	}
	s.state = StateStopping
	s.mu.Unlock()

	// 没有 deadline 的 ctx 会让 Shutdown 永远等下去（在途长调用最多 30 分钟）。
	if _, ok := ctx.Deadline(); !ok {
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, 5*time.Second)
		defer cancel()
	}
	// Shutdown 失败不算"停不下来"：下面 close(lis) 是硬保险。
	_ = srv.Shutdown(ctx)
	if lis != nil {
		_ = lis.Close()
	}

	s.mu.Lock()
	s.srv = nil
	s.lis = nil
	s.token.Store("")
	s.state = StateStopped
	s.errMsg = ""
	s.notice = ""
	s.mu.Unlock()
	return nil
}

// SetPort 改端口。三种情形（方案 §8.1）必须分开处理，不能一律报"失败"：
//
//	① 服务没在跑 → 只记下来，下次开启生效；
//	② 在跑、新端口能起 → 换过去，旧端口关闭；
//	③ 在跑、新端口起不来 → **回滚到旧端口**；旧端口也起不来 → failed 并说清
//	   "两个端口都不可用，请手动选一个"（绝不假装在跑）。
func (s *Service) SetPort(ctx context.Context, port int) error {
	if port < MinPort || port > MaxPort {
		return fmt.Errorf("端口 %d 不合法（允许 %d–%d）", port, MinPort, MaxPort)
	}

	s.mu.Lock()
	old := s.port
	running := s.state == StateRunning
	if !running {
		s.port = port
		s.errMsg = ""
		s.notice = ""
		if s.state == StateFailed {
			// 改端口本身就是一次重试：failed 回到 stopped，别让旧错误一直挂着。
			s.state = StateStopped
		}
		s.mu.Unlock()
		return nil
	}
	s.mu.Unlock()

	if old == port {
		return nil
	}

	// ②/③：先停，再按新端口起。
	if err := s.Stop(ctx); err != nil {
		return err
	}
	s.mu.Lock()
	s.port = port
	s.mu.Unlock()

	if err := s.Start(ctx); err != nil {
		// 回滚。注意这里**不返回原错误**：使用者要看到的是"结果如何"，
		// 而不是"新端口为什么不行"的细节（细节在 notice 里）。
		s.mu.Lock()
		s.port = old
		s.mu.Unlock()
		if rerr := s.Start(ctx); rerr != nil {
			msg := fmt.Sprintf("新端口 %d 起不来，旧端口 %d 也不可用，请手动选一个端口", port, old)
			s.setFailed(msg)
			return errors.New(msg)
		}
		msg := fmt.Sprintf("新端口 %d 不可用，已退回 %d", port, old)
		s.mu.Lock()
		s.notice = msg
		s.mu.Unlock()
		return errors.New(msg)
	}
	return nil
}

// RegenerateToken 换一把新令牌并立即生效（旧令牌马上作废）。
//
// 给"怀疑泄露"用：换完之后所有已配置的客户端都要重新复制令牌 ——
// 这是刻意的，"怀疑泄露"时方便就是敌人。
func (s *Service) RegenerateToken() (string, error) {
	tok, err := RegenerateToken(TokenPath(s.cfg.DataRoot))
	if err != nil {
		return "", err
	}
	s.token.Store(tok)
	return tok, nil
}

// Status 返回当前事实快照。**端点从端口派生**（唯一出处）。
func (s *Service) Status() Status {
	s.mu.RLock()
	defer s.mu.RUnlock()
	st := Status{
		State:            s.state,
		Port:             s.port,
		Endpoint:         Endpoint(s.port),
		Listening:        s.state == StateRunning,
		Error:            s.errMsg,
		Notice:           s.notice,
		HighRiskAllowed:  s.highRisk,
		LastSeen:         s.lastSeen,
		LastSeenClient:   s.lastSeenClient,
		LastReject:       s.lastReject,
		LastRejectReason: s.lastRejectReason,
		RejectCount:      s.rejectCount,
		LastDenied:       s.lastDenied,
		LastDeniedTool:   s.lastDeniedTool,
		LastDeniedReason: s.lastDeniedReason,
	}
	// Tools 是**对外清单里的全部工具**（A/B 两档都在），不按当前档位过滤。
	//
	// ⚠️ 2026-10-18 改（所有者截图反馈）：界面要把 B 档画成"灰色、未开启"，
	//    让使用者看见"勾上之后能得到什么"。只发当前档位时，那一组会凭空消失 ——
	//    看不到就不会去开（原先 A-13 的"看不见"在**端点**上是必须的，在**界面**
	//    上反而挡住了发现）。
	// ⚠️ 这不等于对外可用：`HighRiskAllowed=false` 时 B 档**根本没注册**到 MCP
	//    端点（`tools/list` 看不到、也调不动）。本字段只服务界面与说明书过滤。
	for _, spec := range ExposedTools(true) {
		st.Tools = append(st.Tools, ToolInfo{
			Name:        spec.Name,
			AIAlias:     spec.AIAlias,
			DisplayName: spec.DisplayName,
			RiskLevel:   spec.RiskLevel,
			Tier:        TierOf(spec),
			Description: describeTool(spec),
		})
	}
	if s.state == StateRunning {
		if tok, _ := s.token.Load().(string); tok != "" {
			st.Token = tok
			st.TokenMasked = MaskToken(tok)
		}
	}
	return st
}

// Endpoint 返回当前端点（界面展示 / 复制配置 / 导出文档都调它）。
func (s *Service) Endpoint() string { return Endpoint(s.currentPort()) }

func (s *Service) currentPort() int {
	s.mu.RLock()
	defer s.mu.RUnlock()
	return s.port
}

func (s *Service) currentToken() string {
	tok, _ := s.token.Load().(string)
	return tok
}

// setFailed 落到 failed 并记住原因（清掉监听句柄）。
func (s *Service) setFailed(msg string) {
	s.mu.Lock()
	s.srv = nil
	s.lis = nil
	s.token.Store("")
	s.state = StateFailed
	s.errMsg = msg
	s.mu.Unlock()
}

// failIfCurrent 只把**当前这一台** server 的异常记成 failed。
//
// 为什么要比对指针：Stop 之后 Serve 会返回 ErrServerClosed（已过滤），
// 但"上一台 server 的 goroutine 迟到一步报错"仍可能落在新状态上 ——
// 不比对就会出现"刚改好端口、状态却被旧实例写成 failed"。
func (s *Service) failIfCurrent(srv *http.Server, msg string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.srv != srv || s.state != StateRunning {
		return
	}
	s.srv = nil
	s.lis = nil
	s.token.Store("")
	s.state = StateFailed
	s.errMsg = msg
}
