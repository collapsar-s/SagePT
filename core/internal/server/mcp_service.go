// 对外 MCP 的**控制面** gRPC 服务（proto/core/v1/mcp.proto）。
//
// 它只管"那扇门"：看状态 / 开 / 关 / 改端口 / 换令牌 / 高危档 / 导出文档。
// ⚠️ 数据面（外部 AI 真正调工具）不经过这里 —— 那是 `core/internal/mcp` 的
// HTTP 端点，建任务仍只走 `createTaskCore`（mcp_invoke.go）。本文件里
// **没有任何**工具执行逻辑，一个都不会有。
package server

import (
	"context"
	"database/sql"
	"strconv"
	"time"

	"google.golang.org/grpc/codes"
	grpcstatus "google.golang.org/grpc/status"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/mcp"
	"github.com/sagept/sagept/core/internal/status"
)

type mcpServiceServer struct {
	pb.UnimplementedMcpServiceServer
	deps Deps
}

// mcpStatus 把服务快照翻成契约形状。所有 rpc 的返回都经过它 ——
// 界面拿到的永远是一致的形状，不会"这条 rpc 带工具、那条不带"。
func (s mcpServiceServer) mcpStatus() (*pb.McpStatus, *status.Error) {
	if s.deps.Mcp == nil {
		// 单测 / 未接线场景。**如实**说没装配，不返回一个"看起来正常"的零值。
		return nil, status.Internal("对外 MCP 服务未装配（核心内部接线缺失）")
	}
	st := s.deps.Mcp.Status()
	out := &pb.McpStatus{
		Enabled:         st.State == StateRunningAlias,
		Listening:       st.Listening,
		State:           string(st.State),
		Port:            int32(st.Port),
		Endpoint:        st.Endpoint,
		ProtocolVersion: mcp.ProtocolVersion,
		Token:           st.Token,
		TokenMasked:     st.TokenMasked,
		Error:           st.Error,
		Notice:          st.Notice,
		HighRiskAllowed: st.HighRiskAllowed,
		// 外部接入痕迹：零值一律给空串（界面据此区分"从没有过"与"刚发生过"）。
		LastSeenUtc:      utcOrEmpty(st.LastSeen),
		LastSeenClient:   st.LastSeenClient,
		LastRejectUtc:    utcOrEmpty(st.LastReject),
		LastRejectReason: st.LastRejectReason,
		RejectCount:      st.RejectCount,
		// 业务层拒绝：与上面那组分开（一个"没进来"，一个"进来了没干成"）。
		LastDeniedUtc:    utcOrEmpty(st.LastDenied),
		LastDeniedTool:   st.LastDeniedTool,
		LastDeniedReason: st.LastDeniedReason,
	}
	for _, t := range st.Tools {
		out.Tools = append(out.Tools, &pb.McpTool{
			Name:        t.Name,
			Alias:       t.AIAlias,
			DisplayName: t.DisplayName,
			RiskLevel:   t.RiskLevel,
			Tier:        t.Tier,
			Description: t.Description,
		})
	}
	if s.deps.McpBindings != nil {
		if binding, ok := s.deps.McpBindings.Current(context.Background()); ok {
			out.ProjectBound = true
			out.BoundProjectId = binding.ProjectID
		}
	}
	return out, nil
}

func (s mcpServiceServer) GetMcpStatus(
	context.Context, *pb.GetMcpStatusRequest,
) (*pb.GetMcpStatusResponse, error) {
	st, serr := s.mcpStatus()
	if serr != nil {
		return nil, grpcstatus.Error(codes.Internal, serr.Message)
	}
	return &pb.GetMcpStatusResponse{Status: statusOK(), Mcp: st}, nil
}

// SetMcpEnabled 开 / 关服务。**启用状态不落库**：核心启动一律 stopped（§6），
// 每次开启都是使用者当次的显式动作 —— 重启后外部入口一定是关闭态。
func (s mcpServiceServer) SetMcpEnabled(
	_ context.Context, req *pb.SetMcpEnabledRequest,
) (*pb.SetMcpEnabledResponse, error) {
	if s.deps.Mcp == nil {
		return nil, grpcstatus.Error(codes.Internal, "对外 MCP 服务未装配")
	}
	var serr *status.Error
	if req.GetEnabled() {
		serr = toStatus(s.deps.Mcp.Start(context.Background()))
	} else {
		serr = toStatus(s.deps.Mcp.Stop(context.Background()))
		s.deps.McpBindings.Clear()
	}
	st, merr := s.mcpStatus()
	if merr != nil {
		return nil, grpcstatus.Error(codes.Internal, merr.Message)
	}
	return &pb.SetMcpEnabledResponse{Status: statusFrom(serr), Mcp: st}, nil
}

func (s mcpServiceServer) BindMcpToCurrentProject(
	ctx context.Context, _ *pb.BindMcpToCurrentProjectRequest,
) (*pb.BindMcpToCurrentProjectResponse, error) {
	if s.deps.Mcp == nil {
		return nil, grpcstatus.Error(codes.Internal, "对外 MCP 服务未装配")
	}
	binding, serr := s.deps.McpBindings.Bind(ctx)
	if serr != nil {
		return &pb.BindMcpToCurrentProjectResponse{
			Status: statusFrom(serr),
		}, nil
	}
	st, merr := s.mcpStatus()
	if merr != nil {
		return nil, grpcstatus.Error(codes.Internal, merr.Message)
	}
	return &pb.BindMcpToCurrentProjectResponse{
		Status: statusOK(),
		Binding: &pb.McpProjectBinding{
			BindingId: binding.ID, ProjectId: binding.ProjectID,
			ScopeId: binding.ScopeID, WindowId: binding.WindowID,
			Service:   binding.Service,
			CreatedAt: binding.CreatedAt.UTC().Format(time.RFC3339),
		},
		Mcp: st,
	}, nil
}

func (s mcpServiceServer) UnbindMcpFromCurrentProject(
	ctx context.Context, _ *pb.UnbindMcpFromCurrentProjectRequest,
) (*pb.UnbindMcpFromCurrentProjectResponse, error) {
	if s.deps.Mcp == nil {
		return nil, grpcstatus.Error(codes.Internal, "对外 MCP 服务未装配")
	}
	serr := s.deps.McpBindings.Unbind(ctx)
	if serr != nil {
		return &pb.UnbindMcpFromCurrentProjectResponse{
			Status: statusFrom(serr),
		}, nil
	}
	st, merr := s.mcpStatus()
	if merr != nil {
		return nil, grpcstatus.Error(codes.Internal, merr.Message)
	}
	return &pb.UnbindMcpFromCurrentProjectResponse{Status: statusOK(), Mcp: st}, nil
}

// SetMcpPort 改端口：成功落 `settings`（唯一来源）；失败也把当前状态带回去 ——
// "已退回旧端口"这种情形，界面要同时看到提示和"仍在运行"的事实。
func (s mcpServiceServer) SetMcpPort(
	ctx context.Context, req *pb.SetMcpPortRequest,
) (*pb.SetMcpPortResponse, error) {
	if s.deps.Mcp == nil {
		return nil, grpcstatus.Error(codes.Internal, "对外 MCP 服务未装配")
	}
	serr := toStatus(s.deps.Mcp.SetPort(ctx, int(req.GetPort())))
	if serr == nil {
		// 只有真换成了才落库：失败的（含退回旧端口）保持库里旧值，
		// 否则"界面上写 9701、库里是 8080"这种分叉迟早出现。
		if werr := s.persistPort(ctx, int(req.GetPort())); werr != nil {
			return nil, grpcstatus.Error(codes.Internal, werr.Message)
		}
	}
	st, merr := s.mcpStatus()
	if merr != nil {
		return nil, grpcstatus.Error(codes.Internal, merr.Message)
	}
	return &pb.SetMcpPortResponse{Status: statusFrom(serr), Mcp: st}, nil
}

func (s mcpServiceServer) SetMcpHighRiskAllowed(
	_ context.Context, req *pb.SetMcpHighRiskAllowedRequest,
) (*pb.SetMcpHighRiskAllowedResponse, error) {
	if s.deps.Mcp == nil {
		return nil, grpcstatus.Error(codes.Internal, "对外 MCP 服务未装配")
	}
	s.deps.Mcp.SetHighRiskAllowed(req.GetAllowed())
	st, merr := s.mcpStatus()
	if merr != nil {
		return nil, grpcstatus.Error(codes.Internal, merr.Message)
	}
	return &pb.SetMcpHighRiskAllowedResponse{Status: statusOK(), Mcp: st}, nil
}

func (s mcpServiceServer) RegenerateMcpToken(
	context.Context, *pb.RegenerateMcpTokenRequest,
) (*pb.RegenerateMcpTokenResponse, error) {
	if s.deps.Mcp == nil {
		return nil, grpcstatus.Error(codes.Internal, "对外 MCP 服务未装配")
	}
	if _, err := s.deps.Mcp.RegenerateToken(); err != nil {
		return nil, grpcstatus.Error(codes.Internal, err.Error())
	}
	st, merr := s.mcpStatus()
	if merr != nil {
		return nil, grpcstatus.Error(codes.Internal, merr.Message)
	}
	return &pb.RegenerateMcpTokenResponse{Status: statusOK(), Mcp: st}, nil
}

func (s mcpServiceServer) GetMcpDoc(
	context.Context, *pb.GetMcpDocRequest,
) (*pb.GetMcpDocResponse, error) {
	if s.deps.Mcp == nil {
		return nil, grpcstatus.Error(codes.Internal, "对外 MCP 服务未装配")
	}
	st := s.deps.Mcp.Status()
	return &pb.GetMcpDocResponse{
		Status:        statusOK(),
		Doc:           mcp.Doc(st),
		SuggestedName: mcp.SuggestedDocName,
	}, nil
}

// persistPort 把端口写进 `settings`（乐观锁版本照 external_tools 的先例）。
func (s mcpServiceServer) persistPort(ctx context.Context, port int) *status.Error {
	ver, err := s.deps.Store.SettingVersion(ctx, mcp.SettingKeyPort)
	if err != nil {
		return err
	}
	return status.As(s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.deps.Store.SetSettingTx(ctx, tx, mcp.SettingKeyPort, strconv.Itoa(port), ver)
	}))
}

// StateRunningAlias 是 mcp.State 的运行中取值（本文件避免 import 面扩大的中转）。
const StateRunningAlias = mcp.StateRunning

// toStatus 把 mcp 层的普通 error 包成统一错误（ nil 原样透传）。
func toStatus(err error) *status.Error {
	if err == nil {
		return nil
	}
	if e := status.As(err); e != nil {
		return e
	}
	return status.InvalidArgument("%s", err.Error())
}

func statusOK() *pb.Status { return &pb.Status{} }

// statusFrom 把"可能为空的错误"翻成契约里的 Status（空 = 成功）。
func statusFrom(serr *status.Error) *pb.Status {
	if serr == nil {
		return statusOK()
	}
	return &pb.Status{Code: serr.Code, Message: serr.Message, Category: serr.Category}
}

// utcOrEmpty 把时间翻成 RFC3339 UTC；**零值给空串**。
//
// 为什么不能写成 1970：界面靠"空 / 非空"区分"从来没有过"与"刚发生过" ——
// 把零值格式化成一个真实时间点，会让"从没被拒过"看起来像"很久以前被拒过"。
func utcOrEmpty(t time.Time) string {
	if t.IsZero() {
		return ""
	}
	return t.UTC().Format(time.RFC3339)
}
