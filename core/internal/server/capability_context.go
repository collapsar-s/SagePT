package server

// capability_context.go —— AI 助手右栏的只读能力上下文。
//
// 这里不重新实现权限判断：项目、AI 就绪、归档项目只读等规则继续由
// capabilityToolCatalog 的同一套判据产出。界面拿到的是“这一刻实际能给
// 模型看的清单”，不再根据自己的旧状态复制一份判断。

import (
	"context"
	"strings"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/capability"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

func (s *aiServer) GetAICapabilityContext(
	ctx context.Context, req *pb.GetAICapabilityContextRequest,
) (*pb.GetAICapabilityContextResponse, error) {
	sessionID := trimEmpty(req.GetSessionId())
	if sessionID == "" {
		return &pb.GetAICapabilityContextResponse{
			Status: ToPB(status.InvalidArgument("会话编号不能为空")),
		}, nil
	}
	sess, err := s.deps.Store.GetSession(ctx, sessionID)
	if err != nil {
		return &pb.GetAICapabilityContextResponse{Status: ToPB(err)}, nil
	}
	out, buildErr := buildAICapabilityContext(ctx, s.deps, sess)
	if buildErr != nil {
		return &pb.GetAICapabilityContextResponse{Status: ToPB(buildErr)}, nil
	}
	return &pb.GetAICapabilityContextResponse{Context: out, Status: OK()}, nil
}

func buildAICapabilityContext(
	ctx context.Context, deps Deps, sess storage.AISessionRow,
) (*pb.AICapabilityContext, *status.Error) {
	out := &pb.AICapabilityContext{
		SessionId:   sess.ID,
		ProjectId:   sess.ProjectID,
		AiAvailable: aiBridgeReady(deps),
	}
	out.Notes = append(out.Notes,
		"知识检索仅限当前项目允许集合（当前系统版本、项目明确选择的平台发布版本与本项目知识）；跨项目资料不可见。")
	if deps.AIBridge == nil {
		out.AiState = "unavailable"
	} else {
		out.AiState = string(deps.AIBridge.Status().State)
	}

	switch {
	case strings.TrimSpace(sess.ProjectID) == "":
		out.Notes = append(out.Notes,
			"本会话未绑定项目：只开放知识库检索，项目数据与项目内操作不可用")
	default:
		project, err := deps.Store.GetProject(ctx, sess.ProjectID)
		switch {
		case err == nil:
			out.ProjectFound = true
			out.ProjectName = project.Name
			out.ProjectStatus = project.Status
			out.ProjectArchived = project.Status == "archived"
			if out.ProjectArchived {
				out.Notes = append(out.Notes, "项目已归档：只开放只读能力")
			}
		case err.Code == status.CodeNotFound:
			out.Notes = append(out.Notes,
				"会话绑定的项目已不存在：项目数据与项目内操作均不可用")
		default:
			return nil, err
		}
	}
	if !out.AiAvailable {
		out.Notes = append(out.Notes,
			"AI 进程未就绪：依赖模型的能力（工作流草稿、智能体启动与续跑）不可用")
	}

	for _, item := range capabilityToolCatalog(ctx, deps, sess, capability.CallerAIChat) {
		out.Capabilities = append(out.Capabilities, &pb.AICapability{
			CapabilityId:    stringValue(item["capability_id"]),
			ToolName:        stringValue(item["alias"]),
			DisplayName:     stringValue(item["display_name"]),
			Description:     stringValue(item["description"]),
			Kind:            stringValue(item["kind"]),
			RequiresProject: boolValue(item["requires_project"]),
			RequiresAi:      boolValue(item["requires_ai"]),
		})
	}

	agents, _, err := deps.Store.ListAgents(ctx, "", 500, 0)
	if err != nil {
		return nil, err
	}
	out.AgentTotal = int32(len(agents))
	for _, agent := range agents {
		profile := capabilityAgentInspect(ctx, deps, agent)
		switch {
		case !profile.Runnable:
			out.AgentUnavailable++
		case profile.RequiresConfirmation:
			out.AgentRequiresConfirmation++
		default:
			out.AgentDirectRunnable++
		}
	}
	if out.ProjectFound && !out.ProjectArchived && out.AgentTotal == 0 {
		out.Notes = append(out.Notes, "还没有配置智能体：当前没有可启动的智能体")
	}
	return out, nil
}

func stringValue(v any) string {
	s, _ := v.(string)
	return s
}

func boolValue(v any) bool {
	b, _ := v.(bool)
	return b
}
