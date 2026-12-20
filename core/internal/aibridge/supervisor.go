package aibridge

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"strings"
	"sync"
	"time"

	"github.com/sagept/sagept/core/internal/logging"
)

// Supervisor 管一个 AI 子进程的**一生**：启动 → 握手确认 → 崩溃退避重启 →
// 连续失败封顶进"AI 降级"（设计 §5.11：AI 不可用绝不能影响核心本体）。
//
// 状态机：
//
//	starting ──握手成功──→ ready ──进程退出──→ restarting ──┐
//	   │  ↑                                               │（重试）
//	   │  └──────退避后重试←── 启动失败（连续 N 次封顶）←──┘
//	   └─→ degraded（停止重试；如实报错，等下次核心重启才复位）
//
// 退避为什么固定档而不是指数：连续失败封顶只有 5 次、每档只差几秒，
// 指数退避在这里是仪式感不是工程 —— 5 次之后反正会停在 degraded。
type Supervisor struct {
	cfg Config

	// cmdFactory 造子进程命令。生产路径造 `python -m ai`；测试注入假对端
	// （单测必须不依赖 .venv —— 真机握手另有验收）。**只在 Start 之前改**。
	cmdFactory func() *exec.Cmd

	mu     sync.Mutex
	bridge *Bridge
	status Status

	stopCh   chan struct{}
	stopOnce sync.Once
	dead     chan struct{} // monitor 退出（degraded 或主动停止）
	// stopped 在 mu 保护下置位：Stop 与 monitor"正在拉起新桥"的窗口竞态
	// 靠它收口 —— monitor 挂新桥前再看一眼，避免"没人管的新桥"让 Stop 永等。
	stopped bool

	// stderrLog 是 AI 子进程 stderr 的落点（`data/logs/ai/`，独立出口）。
	// nil = 没启用文件（降级：AI 输出只打核心 stderr）。
	// ⚠️ 只在 NewSupervisor 里赋值一次，之后只读 —— 不需要锁。
	stderrLog *logging.Logger
}

// Config 是监督者的运行参数。
type Config struct {
	// PythonBin Python 解释器路径。**空 = 不启动 AI 子进程**（StateNotConfigured，
	// 健康组件如实说"未配置"——不报健康，也不报错拦启动）。
	PythonBin string
	// Module 以 `python -m <Module>` 启动（默认 "ai"）。
	Module string
	// DataRoot 传给子进程的 SAGEPT_DATA_ROOT（AI 层据此找配置与密钥）。
	DataRoot string
	// PingTimeout 握手超时（默认 5s：Python 冷启动 + 读配置足够宽裕）。
	PingTimeout time.Duration
	// MaxConsecutiveFails 连续启动失败封顶次数（默认 5，design §5.11）。
	MaxConsecutiveFails int
	// Backoff 两次启动尝试之间的间隔（默认 2s）。
	Backoff time.Duration
	// Dispatch 处理 Python 发来的请求。生产路径由 main 注入 `server.AIDispatcher`
	// （必经白名单闸门再路由到实现）；为 nil 时退化为**纯闸门**
	// （`DispatchPeerRequest`：白名单里的方法也答"尚未接线"）。
	Dispatch func(method string, params json.RawMessage) (any, *RPCError)
	// DispatchContext 是带请求生命周期的新入口；非 nil 时优先于 Dispatch。
	// 生产路径用它把父对话取消传到 capability.invoke，旧调用方保持兼容。
	DispatchContext func(ctx context.Context, method string, params json.RawMessage) (any, *RPCError)
	// LogDir 是 AI 子进程日志的落点目录（`data/logs/ai`）。
	// 空 = 不落文件，AI 的输出只打核心的 stderr（改造前的行为）。
	LogDir string
	// LogLevel 是传给 AI 的 `--log-level`（DEBUG / INFO / WARN / ERROR）。
	//
	// ⚠️ **AI 不读 `settings` 表** —— 它只认命令行参数（`ai/__main__.py` 一直有这个
	//    参数，只是改造前核心没传，所以它永远停在 INFO）。所以级别必须由核心代传。
	// 空 = 不传该参数，由 AI 侧自己的默认（INFO）决定。
	LogLevel string
	// OnStateChange 是监督者状态机的**状态沿回调**（★ 2026-10-26 通知接真）：
	// 每次状态真变化（from ≠ to）时在锁外调一次，带变化前后的状态快照。
	// 生产路径由 main.go 接线：ready→restarting → `ai_unavailable` 事件、
	// restarting→ready → `ai_restored` 事件；其余沿（启动失败 / 降级）接线处
	// 自行取舍（**首次启动就成功不算恢复**，与 StreamEdge「首连不算恢复」同口径）。
	// nil = 不回调（既有测试与行为一字不变）。
	OnStateChange func(from, to State, status Status)
}

func (c Config) withDefaults() Config {
	if c.Module == "" {
		c.Module = "ai"
	}
	if c.PingTimeout <= 0 {
		c.PingTimeout = 5 * time.Second
	}
	if c.MaxConsecutiveFails <= 0 {
		c.MaxConsecutiveFails = 5
	}
	if c.Backoff <= 0 {
		c.Backoff = 2 * time.Second
	}
	return c
}

// State 是监督者状态机的取值（健康组件与日志直接消费）。
type State string

const (
	StateNotConfigured State = "not_configured" // 没配 Python 路径，AI 层未启用
	StateStarting      State = "starting"
	StateReady         State = "ready"
	StateRestarting    State = "restarting"
	StateDegraded      State = "degraded" // 连续失败封顶：AI 降级（核心不受影响）
	StateStopped       State = "stopped"  // 被主动停止（核心退出中）
)

// Status 是一份状态快照（健康检查与日志用）。
type Status struct {
	State          State
	PID            int
	LastError      string
	DefaultChannel string
	Model          string
}

// NewSupervisor 构造（尚未启动）。
func NewSupervisor(cfg Config) *Supervisor {
	s := &Supervisor{
		cfg:    cfg.withDefaults(),
		status: Status{State: StateStarting},
		stopCh: make(chan struct{}),
		dead:   make(chan struct{}),
	}
	s.cmdFactory = s.buildCmd
	// AI 的 stderr 落点：`data/logs/ai/`（与核心的 `logs/core/` 分端隔离）。
	// 建不出来就保持 nil —— 退回"原样打核心 stderr"，AI 照常能跑
	// （日志是增强件，不能因为日志目录不可写就把 AI 弄成不可用）。
	if s.cfg.LogDir != "" {
		if lg, err := logging.New(s.cfg.LogDir, true); err == nil {
			s.stderrLog = lg
		} else {
			logging.Warn("[core] ⚠️ AI 日志文件未能启用（%v）—— AI 的输出只走终端\n", err)
		}
	}
	return s
}

// Start 开始监督（幂等：只会跑一个 monitor）。
func (s *Supervisor) Start() {
	go s.monitor()
}

// Stop 停监督并收掉子进程（核心退出时调）。
func (s *Supervisor) Stop() {
	s.stopOnce.Do(func() { close(s.stopCh) })
	s.mu.Lock()
	br := s.bridge
	s.stopped = true
	s.status.State = StateStopped
	s.mu.Unlock()
	if br != nil {
		br.Stop()
	}
	// 正常路径 monitor 会立刻退出；这里设上限兜底 —— 核心退出不能被
	// 专线收尾卡住（极端时序下 monitor 还在等一个刚拉起的子进程握手超时）。
	select {
	case <-s.dead:
	case <-time.After(15 * time.Second):
	}
}

// Status 返回状态快照。
func (s *Supervisor) Status() Status {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.status
}

// Ping 供运行期探活：ready 时真打一发；不在 ready 就如实说当前状态。
// 无论哪种失败，都**不改变**"核心本体不受影响"这个大前提。
func (s *Supervisor) Ping(ctx context.Context) (PingResult, error) {
	s.mu.Lock()
	br, st := s.bridge, s.status.State
	s.mu.Unlock()
	if st != StateReady || br == nil {
		return PingResult{}, fmt.Errorf("AI 进程当前不可用（状态 %s）", st)
	}
	return br.Ping(ctx)
}

// ChatStreamParams 是发给 Python 的 llm.chat 载荷（会话服务消费）。
type ChatStreamParams struct {
	ExecutionAuth string `json:"execution_auth"`
	Content       string `json:"content"`
	// History 是账本里读出的历史（截断由核心做，Python 不再自己裁）。
	History []ChatHistoryMessage `json:"history"`
	// ChannelID 指定本轮用哪个模型服务通道；空 = 默认通道。
	// 核心只透传不校验 —— 配置的事实源在 AI 层，通道不认识由那边报错。
	ChannelID string     `json:"channel_id,omitempty"`
	Limits    ChatLimits `json:"limits"`
	// Tools 是**本轮提供给模型的能力清单**（2026-09-28），一段 JSON 数组。
	//
	// 为什么要核心下发、而不是 AI 层自己去问一遍：清单的唯一出处是核心的
	// 工具登记表（`internal/tools.AITools`）。AI 层不许自己拼一份 ——
	// 拼出来的第二份就是"闸门漂移"的来源（本项目同类缺陷已出过两次）。
	//
	// ⚠️ 用 `json.RawMessage` 而不是给本包定义结构：本包是**纯传输层**
	// （只依赖标准库，不认识 tools / storage / status 任何一个领域包）——
	// 给它加一个领域结构，等于把传输层与领域耦上。组装由调用方做。
	//
	// ⚠️ 它是**给模型看的**，不是执行前的门禁：真正的门禁在 `tool.invoke`
	// 那一侧（`tools.Resolve` 工具登记校验 + L3 权限降级白名单）。
	// 清单里没有 ≠ 调不动，所以两边必须是同一份判据。
	Tools json.RawMessage `json:"tools,omitempty"`
}

type ChatHistoryMessage struct {
	Role    string `json:"role"`
	Content string `json:"content"`
}

// ChatLimits 是发给 Python 循环的刹车配置（对话与智能体两条链共用形状，
// 各自装填：对话只填三级硬上限；智能体由 agent.go 按智能体配置装填全部七项）。
//
// ⚠️ 二批（2026-10-02）起不再是 aichat.Limits 的同形镜像 —— 对话路径在
// ai_chat.go 显式装填，智能体路径在 server/agent.go 显式装填。新增字段的
// 零值语义统一是"不启用"（0 = 不限），对话路径天然不受影响。
type ChatLimits struct {
	MaxIterations       int `json:"max_iterations"`
	MaxRetries          int `json:"max_retries"`
	MaxToolCallsSession int `json:"max_tool_calls_per_session"`
	// ── 二批新增（智能体运行健壮性）────────────────────────────────────────
	// MaxToolCalls 是本次运行的工具调用上限（运行累计，成功+失败都算）；
	// 0 = 不限（对话路径不启用 —— 对话的那级刹车在核心 aiToolInvoke）。
	MaxToolCalls int `json:"max_tool_calls"`
	// ToolCallsUsed / IterationsUsed 是**续跑段**的已用量（新跑为 0）：
	// 循环拿"已用 + 本段"对总量上限做判断，触顶语义与首发段完全一致。
	ToolCallsUsed  int `json:"tool_calls_used"`
	IterationsUsed int `json:"iterations_used"`
	// StepTimeoutSeconds 是单步超时（一次模型往返或一次工具调用，秒）；
	// 0 = 不限（对话路径不启用，思考型模型的长思考不该被对话侧掐死）。
	StepTimeoutSeconds int `json:"step_timeout_seconds"`
}

// Chat 转发一次流式对话（llm.chat）：增量经 onEvent 到达，
// 最终结果（用量 / 工具调用清单）作为返回值。不 ready 就如实报错。
func (s *Supervisor) Chat(
	ctx context.Context, params ChatStreamParams,
	onEvent func(method string, params json.RawMessage),
) (json.RawMessage, error) {
	s.mu.Lock()
	br, st := s.bridge, s.status.State
	s.mu.Unlock()
	if st != StateReady || br == nil {
		return nil, fmt.Errorf("AI 进程当前不可用（状态 %s）", st)
	}
	return br.CallStreaming(ctx, "llm.chat", params, onEvent)
}

// AgentRunParams 是发给 Python 的 agent.run 载荷（智能体循环消费）。
//
// 与 ChatStreamParams 的分工：能力清单与三级刹车的口径完全一致（Tools 的
// 注释在那边，这里不重复）；差异只在"目标驱动"——没有 user 提问与历史窗口，
// 有 goal 与（续跑时）轨迹回放。
type AgentRunParams struct {
	ExecutionAuth string `json:"execution_auth"`
	// SystemPrompt 是智能体的目标与硬约束（使用者写的）—— 安全纪律的基座
	// 由 Python 侧叠加，不经载荷（纪律是"法律"，不随请求变）。
	SystemPrompt string `json:"system_prompt"`
	Goal         string `json:"goal"`
	ChannelID    string `json:"channel_id,omitempty"`
	// History 是**续跑时**的轨迹回放（文本，见 server.RunAgentResume 的拼装）；
	// 新开跑为空。
	History []ChatHistoryMessage `json:"history,omitempty"`
	Limits  ChatLimits           `json:"limits"`
	// UseKnowledge（★ 0032）：智能体配置的「绑定知识库」开关 —— 开跑前把
	// 知识库相关资料挂在 goal 前面（注入在 Python 侧，与对话路径同一个函数）。
	UseKnowledge bool `json:"use_knowledge,omitempty"`
	// Tools 与 llm.chat 同一口径：核心下发的本轮能力清单（json.RawMessage，
	// 本包是纯传输层）。空 = 模型只能规划、不能动手。
	Tools json.RawMessage `json:"tools,omitempty"`
}

// Agent 转发一次智能体运行（agent.run）：增量经 onEvent 到达，
// 最终结果（收尾回答 / 用量 / 轨迹）作为返回值。不 ready 就如实报错。
func (s *Supervisor) Agent(
	ctx context.Context, params AgentRunParams,
	onEvent func(method string, params json.RawMessage),
) (json.RawMessage, error) {
	s.mu.Lock()
	br, st := s.bridge, s.status.State
	s.mu.Unlock()
	if st != StateReady || br == nil {
		return nil, fmt.Errorf("AI 进程当前不可用（状态 %s）", st)
	}
	return br.CallStreaming(ctx, "agent.run", params, onEvent)
}

// Request 转发一次**非流式**的专线请求（如按作用域集合的向量查询与索引
// 维护这类"问一句、答一份"的调用）。
// 不 ready 就如实报错 —— 调用方据此走降级路径（关键词检索照常）。
func (s *Supervisor) Request(ctx context.Context, method string, params any) (json.RawMessage, error) {
	s.mu.Lock()
	br, st := s.bridge, s.status.State
	s.mu.Unlock()
	if st != StateReady || br == nil {
		return nil, fmt.Errorf("AI 进程当前不可用（状态 %s）", st)
	}
	return br.Call(ctx, method, params)
}

// AgentCancel 请 Python 侧停下一次运行的循环（agent.cancel）。
//
// 它是**尽力而为**的礼貌性停机：返回 ok=false（AI 进程不在 / 编号对不上）
// 不算失败 —— 调用方那侧的取消语义由 ctx 打断与"先到的人赢"的落库守卫兜底。
func (s *Supervisor) AgentCancel(ctx context.Context, executionAuth string) (bool, error) {
	s.mu.Lock()
	br, st := s.bridge, s.status.State
	s.mu.Unlock()
	if st != StateReady || br == nil {
		return false, fmt.Errorf("AI 进程当前不可用（状态 %s）", st)
	}
	raw, err := br.Call(ctx, "agent.cancel", map[string]string{
		"execution_auth": executionAuth,
	})
	if err != nil {
		return false, err
	}
	var out struct {
		OK        bool `json:"ok"`
		Cancelled bool `json:"cancelled"`
	}
	if json.Unmarshal(raw, &out) != nil {
		return false, nil
	}
	return out.OK, nil
}

// ------------------------------------------------------------------ 内部

// monitor 是监督者的主循环：拉起 → 握手 → 等退出 → 再拉起。
func (s *Supervisor) monitor() {
	defer close(s.dead)

	if s.cfg.PythonBin == "" {
		s.setStatus(func(st *Status) { st.State = StateNotConfigured; st.LastError = "未配置 Python 解释器路径" })
		return
	}

	fails := 0
	for {
		select {
		case <-s.stopCh:
			return
		default:
		}

		s.transition(func(st *Status) {
			if st.State != StateRestarting {
				st.State = StateStarting
			}
		})

		bridge, ping, err := s.spawnAndVerify()
		if err != nil {
			fails++
			s.transition(func(st *Status) { st.State = StateRestarting; st.LastError = err.Error() })
			logging.Warn("[ai] ⚠️ 启动失败（第 %d 次）：%v\n", fails, err)
			if fails >= s.cfg.MaxConsecutiveFails {
				s.transition(func(st *Status) {
					st.State = StateDegraded
					st.LastError = fmt.Sprintf("连续 %d 次启动失败，AI 降级（核心扫描与资产管理不受影响）：%v",
						fails, err)
				})
				logging.Warn("[ai] ⚠️ 连续启动失败达到上限，AI 降级 —— 核心本体不受影响\n")
				return
			}
			if !s.sleep(s.cfg.Backoff) {
				return
			}
			continue
		}

		// 挂新桥前再看一眼停止标志（Stop 与拉起窗口的竞态收口）：
		// 已经叫停了就把刚拉起的桥立刻收掉并退出，不留"没人管的新桥"。
		s.mu.Lock()
		if s.stopped {
			s.mu.Unlock()
			bridge.Stop()
			return
		}
		s.bridge = bridge
		// ready 也是一条状态沿：从 restarting 回到 ready = **恢复**
		// （首次启动的 starting→ready 不算 —— 从没断过谈不上恢复，
		//  哪条沿算"恢复"由接线处按 from 判，监督者只如实报沿）。
		fromState := s.status.State
		s.status = Status{
			State:          StateReady,
			PID:            bridge.PID(),
			DefaultChannel: ping.DefaultChannel,
			Model:          ping.Model,
		}
		readySnap := s.status
		s.mu.Unlock()
		if fromState != StateReady && s.cfg.OnStateChange != nil {
			s.cfg.OnStateChange(fromState, StateReady, readySnap)
		}
		logging.Info("[ai] 握手成功（pid=%d）AI 通道：%s · 模型 %s\n",
			bridge.PID(), ping.DefaultChannel, ping.Model)

		<-bridge.Done()
		exitErr := bridge.ExitError()
		s.mu.Lock()
		if s.bridge == bridge {
			s.bridge = nil
		}
		s.mu.Unlock()

		select {
		case <-s.stopCh:
			return
		default:
		}
		logging.Warn("[ai] ⚠️ AI 进程退出：%v —— 将重启\n", exitErr)
		s.transition(func(st *Status) {
			st.State = StateRestarting
			st.LastError = fmt.Sprintf("进程退出：%v", exitErr)
		})
	}
}

// spawnAndVerify 拉起子进程并握手验证：Ping 都过了才算 ready ——
// "进程在跑但协议根本对不上"不能算健康。
func (s *Supervisor) spawnAndVerify() (*Bridge, PingResult, error) {
	cmd := s.cmdFactory()

	dispatch := s.cfg.Dispatch
	if dispatch == nil {
		// 纯闸门兜底：白名单之外照拒；白名单之内的方法答"尚未接线"。
		// （生产路径 main.go 一定注入 AIDispatcher，这条只是防呆。）
		dispatch = DispatchPeerRequest
	}
	bridge := New(cmd, Options{
		Dispatch:        dispatch,
		DispatchContext: s.cfg.DispatchContext,
		StderrLog:       s.stderrLog,
	})
	if err := bridge.Start(); err != nil {
		return nil, PingResult{}, err
	}

	ctx, cancel := context.WithTimeout(context.Background(), s.cfg.PingTimeout)
	defer cancel()
	ping, err := bridge.Ping(ctx)
	if err != nil {
		bridge.Stop()
		return nil, ping, fmt.Errorf("握手失败: %w", err)
	}
	if !ping.OK {
		bridge.Stop()
		return nil, ping, fmt.Errorf("health.ping 报告异常: %s", ping.Reason)
	}
	return bridge, ping, nil
}

// buildCmd 是生产路径的子进程命令：`python -m ai --data-root <root> [--log-level <lv>]`。
func (s *Supervisor) buildCmd() *exec.Cmd {
	args := []string{"-m", s.cfg.Module, "--data-root", s.cfg.DataRoot}
	// `--log-level` 只在真的配过时传：不传 = 用 AI 侧自己的默认（INFO），
	// 与改造前逐字一致（少一个参数就少一处"改造后行为变了"的可能）。
	if lv := strings.TrimSpace(s.cfg.LogLevel); lv != "" {
		args = append(args, "--log-level", lv)
	}
	cmd := exec.Command(s.cfg.PythonBin, args...) //nolint:gosec // PythonBin 来自启动参数/环境，不是不可信输入
	cmd.Env = append(os.Environ(), "SAGEPT_DATA_ROOT="+s.cfg.DataRoot)
	return cmd
}

// setStatus 在锁内改状态快照。
func (s *Supervisor) setStatus(fn func(st *Status)) {
	s.mu.Lock()
	defer s.mu.Unlock()
	fn(&s.status)
}

// transition 与 setStatus 同样在锁内改状态快照，但**状态真变化**（from ≠ to）时
// 在锁外把这条沿报给 OnStateChange —— 回调里再碰监督者也不会死锁。
// 监视循环的状态迁移一律走它；setStatus 留给不关心状态沿的场景。
func (s *Supervisor) transition(fn func(st *Status)) {
	s.mu.Lock()
	from := s.status.State
	fn(&s.status)
	to, snap := s.status.State, s.status
	s.mu.Unlock()
	if to != from && s.cfg.OnStateChange != nil {
		s.cfg.OnStateChange(from, to, snap)
	}
}

// sleep 可被 Stop 打断的睡眠。返回 false 表示该退出了。
func (s *Supervisor) sleep(d time.Duration) bool {
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-timer.C:
		return true
	case <-s.stopCh:
		return false
	}
}

// SetCmdFactory 注入子进程工厂（**仅供测试**：生产路径由 buildCmd 造
// `python -m ai`，单测注入假对端以免依赖 .venv）。必须在 Start 之前调。
func (s *Supervisor) SetCmdFactory(fn func() *exec.Cmd) { s.cmdFactory = fn }
