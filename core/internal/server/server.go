// Package server 是本机内部通道的服务端（设计方案 V6.2 §8.1）。
//
// 三条补充要求逐条落地：
//   - 启动时断言监听地址为 127.0.0.1（不靠"记得别改配置"，靠代码挡住）
//   - 显式配置 keepalive 与 max message size（不靠默认值）
//   - 握手令牌校验（常量时间比较）
package server

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strings"
	"time"

	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/keepalive"
	"google.golang.org/grpc/metadata"
	grpcstatus "google.golang.org/grpc/status"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/aibridge"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/executor"
	"github.com/sagept/sagept/core/internal/mcp"
	"github.com/sagept/sagept/core/internal/storage"
)

// Config 是服务端的运行参数。
type Config struct {
	ListenAddr string // 形如 127.0.0.1:0（0 = 由系统分配端口）
	Token      string
	DataRoot   string // data/ 根目录
	Version    string
	MaxMsgSize int // 单条消息上限（字节）
}

func (c Config) maxMsgSize() int {
	if c.MaxMsgSize <= 0 {
		return 16 << 20 // 16MB：够传一份中等规模的导出包，又不至于一条消息把内存打爆
	}
	return c.MaxMsgSize
}

// Deps 是服务端依赖。
type Deps struct {
	Cfg      Config
	Store    *storage.Store
	Audit    *audit.Log
	Bus      *event.Bus
	Executor *executor.Executor
	// AuditKey 是审计链密钥的字节（runtime/audit.key）。当前只用于报告的
	// HMAC 签名（D-31：复用审计链密钥）；不导出、不落日志、不进契约。
	AuditKey []byte
	// ToolBudget 是 Python→Go 方向的会话工具调用计数器（三级刹车的第三级）。
	// main.go 装填一次，AIDispatcher 与智能体服务共享同一张表 —— 智能体运行
	// 开跑时按配置登记 run 的生效上限（SetSessionLimit），硬闸按它放行。
	// **可空**：nil 时 AIDispatcher 自造一张（部分单测直调的兼容路径），
	// 那种情况下智能体的上限登记不生效 —— 生产接线必须装填。
	ToolBudget *AIToolBudget
	// AIBridge 是 AI 进程的监督者（P1-2 专线）。**可空**：测试与未接线的场景
	// 传 nil，健康组件就不出现 "ai" 一项 —— 组件缺位与"组件不健康"是两种事实，
	// 不能混着报。
	AIBridge *aibridge.Supervisor
	// Mcp 是对外 MCP 服务的句柄（方案 V3.3）。**可空**：单测与未接线场景传 nil。
	// ⚠️ 只用于 B4 的 McpService（状态/启停/端口/令牌），业务调用不走它 ——
	// 建任务仍然只经 createTaskCore，MCP 层不持有任何写入能力。
	Mcp       *mcp.Service
	StartedAt time.Time
}

// Server 是对外暴露的句柄。
type Server struct {
	deps Deps
	grpc *grpc.Server
	lis  net.Listener
	addr string
}

// New 构造 gRPC 服务端（尚未开始监听）。
func New(deps Deps) (*Server, error) {
	if deps.Cfg.Token == "" {
		return nil, fmt.Errorf("IPC 令牌不能为空")
	}
	if err := assertLoopback(deps.Cfg.ListenAddr); err != nil {
		return nil, err
	}

	s := &Server{deps: deps}
	s.grpc = grpc.NewServer(
		grpc.MaxRecvMsgSize(deps.Cfg.maxMsgSize()),
		grpc.MaxSendMsgSize(deps.Cfg.maxMsgSize()),
		grpc.KeepaliveParams(keepalive.ServerParameters{
			MaxConnectionIdle: 5 * time.Minute,
			MaxConnectionAge:  2 * time.Hour,
			Time:              2 * time.Hour,
			Timeout:           20 * time.Second,
		}),
		grpc.KeepaliveEnforcementPolicy(keepalive.EnforcementPolicy{
			MinTime:             10 * time.Second,
			PermitWithoutStream: true,
		}),
		grpc.ChainUnaryInterceptor(s.authUnary),
		grpc.ChainStreamInterceptor(s.authStream),
	)

	pb.RegisterProjectServiceServer(s.grpc, &projectServer{deps: deps})
	pb.RegisterSystemServiceServer(s.grpc, &systemServer{deps: deps})
	pb.RegisterDashboardServiceServer(s.grpc, &dashboardServer{deps: deps})
	pb.RegisterEventServiceServer(s.grpc, &eventServer{deps: deps})
	pb.RegisterTaskServiceServer(s.grpc, &taskServer{deps: deps})
	pb.RegisterAssetServiceServer(s.grpc, &assetServer{deps: deps})
	pb.RegisterVulnServiceServer(s.grpc, &vulnServer{deps: deps})
	pb.RegisterPocServiceServer(s.grpc, &pocServer{deps: deps})
	pb.RegisterToolServiceServer(s.grpc, &toolServer{deps: deps})
	pb.RegisterAuditServiceServer(s.grpc, &auditServer{deps: deps})
	pb.RegisterWorkflowServiceServer(s.grpc, &workflowServer{deps: deps, runs: newRunRegistry()})
	pb.RegisterAIServiceServer(s.grpc, &aiServer{deps: deps})
	pb.RegisterSkillServiceServer(s.grpc, &skillServer{deps: deps})
	pb.RegisterAgentServiceServer(s.grpc, &agentServer{deps: deps, runs: newRunRegistry()})
	pb.RegisterKnowledgeServiceServer(s.grpc, &knowledgeServer{deps: deps})
	pb.RegisterReportServiceServer(s.grpc, &reportServer{deps: deps})
	pb.RegisterMcpServiceServer(s.grpc, &mcpServiceServer{deps: deps})
	pb.RegisterPlanServiceServer(s.grpc, &planServer{deps: deps})

	return s, nil
}

// Start 开始监听并对外服务。返回后 Addr() 才有效。
func (s *Server) Start() error {
	lis, err := net.Listen("tcp", s.deps.Cfg.ListenAddr)
	if err != nil {
		return fmt.Errorf("监听 %s 失败: %w", s.deps.Cfg.ListenAddr, err)
	}
	// 再断言一次"实际绑定的地址"：配置写的是回环，不代表系统给的也是回环
	// （例如某些环境会把 0.0.0.0 归一化掉）。这里以真实 listener 为准。
	if err := assertLoopback(lis.Addr().String()); err != nil {
		lis.Close()
		return err
	}
	s.lis = lis
	s.addr = lis.Addr().String()

	if err := s.writeEndpoint(); err != nil {
		lis.Close()
		return err
	}

	go func() { _ = s.grpc.Serve(lis) }()
	return nil
}

// Addr 返回实际监听地址。
func (s *Server) Addr() string { return s.addr }

// Stop 优雅停止。
func (s *Server) Stop() {
	if s.grpc != nil {
		s.grpc.GracefulStop()
	}
	if s.lis != nil {
		_ = s.lis.Close()
	}
}

// writeEndpoint 把监听地址写到 data/runtime/endpoint.json，供界面层发现端口。
//
// 用 0 端口启动（由系统分配）时必须靠这个文件告知界面；否则界面无从知道连哪里。
func (s *Server) writeEndpoint() error {
	dir := filepath.Join(s.deps.Cfg.DataRoot, "runtime")
	if err := os.MkdirAll(dir, 0o750); err != nil {
		return fmt.Errorf("创建 runtime 目录失败: %w", err)
	}
	payload := map[string]string{
		"endpoint":   s.addr,
		"started_at": time.Now().UTC().Format(time.RFC3339),
		"pid":        fmt.Sprint(os.Getpid()),
	}
	b, err := json.MarshalIndent(payload, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(filepath.Join(dir, "endpoint.json"), b, 0o600)
}

// assertLoopback 挡住"监听在 0.0.0.0"这类要命的配置错误。
//
// 为什么用代码挡而不是写在文档里：SagePT 是能扫别人网络的工具，
// 一旦监听在非回环地址，同一网络下任何人都能连上来指挥它。
// 这种错误只允许它出现在代码评审里，不允许出现在运行中的机器上。
func assertLoopback(addr string) error {
	host, _, err := net.SplitHostPort(addr)
	if err != nil {
		return fmt.Errorf("监听地址格式不合法：%s（应为 127.0.0.1:端口）", addr)
	}
	ip := net.ParseIP(host)
	if ip == nil || !ip.IsLoopback() {
		return fmt.Errorf("拒绝启动：监听地址必须为本机回环（127.0.0.1），当前为 %s", addr)
	}
	return nil
}

// ------------------------------------------------------------------ 鉴权

func (s *Server) authUnary(ctx context.Context, req any, _ *grpc.UnaryServerInfo, handler grpc.UnaryHandler) (any, error) {
	if err := s.checkToken(ctx); err != nil {
		return nil, err
	}
	return handler(ctx, req)
}

func (s *Server) authStream(srv any, ss grpc.ServerStream, _ *grpc.StreamServerInfo, handler grpc.StreamHandler) error {
	if err := s.checkToken(ss.Context()); err != nil {
		return err
	}
	return handler(srv, ss)
}

func (s *Server) checkToken(ctx context.Context) error {
	md, ok := metadata.FromIncomingContext(ctx)
	if !ok {
		return grpcstatus.Error(codes.Unauthenticated, "缺少握手信息")
	}
	vals := md.Get(TokenHeader)
	if len(vals) == 0 {
		return grpcstatus.Error(codes.Unauthenticated, "缺少握手令牌")
	}
	if !TokenEqual(vals[0], s.deps.Cfg.Token) {
		return grpcstatus.Error(codes.Unauthenticated, "握手令牌不匹配")
	}
	return nil
}

// ------------------------------------------------------------------ 小工具

func trimEmpty(s string) string { return strings.TrimSpace(s) }

// firstNonEmpty 取第一个（去空白后）非空的串。报告 PDF 抬头用它：内容自带的
// 标题优先，没有才退回报告标题 —— `GenerateReport` 的 title 是**台账名**，
// 与文件里的抬头可以是两回事，不能拿台账名冒充抬头。
func firstNonEmpty(a, b string) string {
	if strings.TrimSpace(a) != "" {
		return a
	}
	return b
}
