package server

// capability_agent.go —— AI 的智能体列表、后台启动与状态查询能力。
//
// 权限边界只有一处：capability.invoke 的统一入口确认调用方是 AI 会话、
// 项目来自会话且未归档；这里再解析智能体、检查已启用技能与工具风险。
//
// 低风险智能体由核心后台启动，立即返回 run_id；含 high / destructive
// 技能的智能体只建立一条 waiting_confirmation 运行，必须由使用者点
// 「确认并启动」走 ResumeAgentRun 才真正执行。AI 无法自行越过这道门。

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/agent"
	"github.com/sagept/sagept/core/internal/aibridge"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/capability"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

const agentPreflightConfirmation = "preflight_confirmation"

type capabilityAgentResolveArgs struct {
	Goal string `json:"goal"`
}

type capabilityAgentListArgs struct {
	Keyword string `json:"keyword"`
	Limit   int    `json:"limit"`
}

type capabilityAgentStatusArgs struct {
	RunID string `json:"run_id"`
}

type capabilityAgentLookupArgs struct {
	Agent string `json:"agent"`
}

type capabilityAgentSkill struct {
	ID     string `json:"id"`
	Name   string `json:"name"`
	Tool   string `json:"tool"`
	Risk   string `json:"risk_level"`
	Status string `json:"status"`
}

type capabilityAgentProfile struct {
	Skills               []capabilityAgentSkill
	RiskLevel            string
	RequiresConfirmation bool
	Runnable             bool
	Reason               string
	Warnings             []string
}

// resolveCapabilityAgent 按稳定编号或名称解析智能体。名称必须精确匹配
// （忽略大小写），重名时拒绝并列出编号，不做模糊猜测。
func resolveCapabilityAgent(
	ctx context.Context, deps Deps, query string,
) (storage.AgentRow, *aibridge.RPCError) {
	q := strings.TrimSpace(query)
	if q == "" {
		return storage.AgentRow{}, &aibridge.RPCError{
			Code:    aibridge.CodeInvalidParams,
			Message: "agent.run_start 缺 agent —— 请给出要启动的智能体名称或编号",
		}
	}
	if deps.Store == nil {
		return storage.AgentRow{}, &aibridge.RPCError{
			Code:    aibridge.CodeInternalError,
			Message: "存储未接线，无法解析智能体",
		}
	}
	ag, aerr := deps.Store.GetAgent(ctx, q)
	if aerr == nil {
		return ag, nil
	}
	if aerr.Code != status.CodeNotFound {
		return storage.AgentRow{}, &aibridge.RPCError{
			Code:    aibridge.CodeInternalError,
			Message: "读取智能体失败：" + aerr.Message,
		}
	}

	rows, _, lerr := deps.Store.ListAgents(ctx, "", 500, 0)
	if lerr != nil {
		return storage.AgentRow{}, &aibridge.RPCError{
			Code:    aibridge.CodeInternalError,
			Message: "读取智能体清单失败：" + lerr.Message,
		}
	}
	matches := make([]storage.AgentRow, 0, 1)
	for _, ag := range rows {
		if strings.EqualFold(strings.TrimSpace(ag.Name), q) {
			matches = append(matches, ag)
		}
	}
	switch len(matches) {
	case 0:
		return storage.AgentRow{}, &aibridge.RPCError{
			Code:    aibridge.CodeInvalidParams,
			Message: "找不到智能体「" + q + "」—— 请先调用 agent.list 查看可用名称与编号",
		}
	case 1:
		return matches[0], nil
	default:
		ids := make([]string, 0, len(matches))
		for _, ag := range matches {
			ids = append(ids, ag.ID)
		}
		return storage.AgentRow{}, &aibridge.RPCError{
			Code: aibridge.CodeInvalidParams,
			Message: "有多个同名智能体「" + q + "」，无法确定启动哪一个；请改用编号：" +
				strings.Join(ids, "、"),
		}
	}
}

// capabilityAgentInspect 检查智能体当前可用的已启用技能与风险。
// 只有低风险不再需要人工确认；high / destructive 都必须先停住。
func capabilityAgentInspect(
	ctx context.Context, deps Deps, ag storage.AgentRow,
) capabilityAgentProfile {
	out := capabilityAgentProfile{
		RiskLevel: tools.RiskLow,
		Skills:    []capabilityAgentSkill{},
		Warnings:  []string{},
	}
	raw := deps.Store.GetSettingWithDefault(ctx, tools.ExternalSettingKey, "")
	invalid := []string{}
	for _, sid := range ag.SkillIDs {
		sk, err := deps.Store.GetSkill(ctx, sid)
		if err != nil {
			out.Warnings = append(out.Warnings, "绑定的技能已不存在："+sid)
			continue
		}
		if sk.Status != storage.SkillStatusEnabled {
			out.Warnings = append(out.Warnings, "技能「"+sk.Name+"」已停用，不会进入运行")
			continue
		}
		spec, _, verdict := tools.Resolve(raw, sk.Tool)
		if verdict != tools.VerdictOK {
			invalid = append(invalid, "技能「"+sk.Name+"」绑定的工具「"+sk.Tool+"」不可用")
			continue
		}
		risk := strings.TrimSpace(spec.RiskLevel)
		if risk != tools.RiskLow && risk != tools.RiskHigh &&
			risk != tools.RiskDestructive {
			invalid = append(invalid, "技能「"+sk.Name+"」的风险级别不合法："+risk)
			continue
		}
		out.Skills = append(out.Skills, capabilityAgentSkill{
			ID: sk.ID, Name: sk.Name, Tool: sk.Tool,
			Risk: risk, Status: sk.Status,
		})
		if capabilityAgentRiskRank(risk) > capabilityAgentRiskRank(out.RiskLevel) {
			out.RiskLevel = risk
		}
		if risk == tools.RiskHigh || risk == tools.RiskDestructive {
			out.RequiresConfirmation = true
		}
	}
	switch {
	case len(invalid) > 0:
		out.Reason = strings.Join(invalid, "；")
	case len(out.Skills) == 0:
		out.Reason = "没有已启用且可用的技能"
	default:
		out.Runnable = true
	}
	return out
}

func capabilityAgentRiskRank(risk string) int {
	switch risk {
	case tools.RiskDestructive:
		return 3
	case tools.RiskHigh:
		return 2
	default:
		return 1
	}
}

func capabilityAgentLookup(
	ctx context.Context, deps Deps, query string,
) (storage.AgentRow, *status.Error) {
	ag, rerr := resolveCapabilityAgent(ctx, deps, query)
	if rerr == nil {
		return ag, nil
	}
	if rerr.Code == aibridge.CodeInternalError {
		return storage.AgentRow{}, status.Internal("%s", rerr.Message)
	}
	return storage.AgentRow{}, status.InvalidArgument("%s", rerr.Message)
}

func capabilityAgentDetail(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityAgentLookupArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"agent.get 的参数不是约定形状: %v", err)
	}
	ag, err := capabilityAgentLookup(ctx, deps, args.Agent)
	if err != nil {
		return capabilityResult{}, err
	}
	profile := capabilityAgentInspect(ctx, deps, ag)
	srv := capabilityAgentServer(deps)
	data := capabilityProtoMap(srv.toPBAgent(ctx, ag))
	data["runnable"] = profile.Runnable
	data["risk_level"] = profile.RiskLevel
	data["requires_confirmation"] = profile.RequiresConfirmation
	data["reason"] = profile.Reason
	data["warnings"] = profile.Warnings
	return capabilityResult{
		Status:      "succeeded",
		Summary:     fmt.Sprintf("已读取智能体「%s」的详情（风险 %s）", ag.Name, profile.RiskLevel),
		BusinessRef: ag.ID,
		AgentID:     ag.ID,
		Data:        data,
	}, nil
}

func capabilityAgentConfig(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityAgentLookupArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"agent.config 的参数不是约定形状: %v", err)
	}
	ag, err := capabilityAgentLookup(ctx, deps, args.Agent)
	if err != nil {
		return capabilityResult{}, err
	}
	profile := capabilityAgentInspect(ctx, deps, ag)
	return capabilityResult{
		Status:      "succeeded",
		Summary:     fmt.Sprintf("已读取智能体「%s」的运行配置", ag.Name),
		BusinessRef: ag.ID,
		AgentID:     ag.ID,
		Data: map[string]any{
			"agent_id":              ag.ID,
			"name":                  ag.Name,
			"description":           clipText(ag.Description, 1000),
			"channel_id":            ag.ChannelID,
			"system_prompt":         clipText(ag.SystemPrompt, 8000),
			"max_iterations":        ag.MaxIterations,
			"max_retries":           ag.MaxRetries,
			"tool_call_limit":       ag.ToolCallLimit,
			"step_timeout_seconds":  ag.StepTimeoutSeconds,
			"run_timeout_seconds":   ag.RunTimeoutSeconds,
			"use_knowledge":         ag.UseKnowledge,
			"skill_ids":             ag.SkillIDs,
			"risk_level":            profile.RiskLevel,
			"requires_confirmation": profile.RequiresConfirmation,
			"runnable":              profile.Runnable,
			"reason":                profile.Reason,
		},
	}, nil
}

func capabilityAgentRunForProject(
	ctx context.Context, deps Deps, inv capabilityInvocation, runID string,
) (storage.AgentRunRow, *status.Error) {
	run, err := deps.Store.GetRun(ctx, strings.TrimSpace(runID))
	if err != nil {
		return storage.AgentRunRow{}, err
	}
	if run.ProjectID != inv.Session.ProjectID {
		return storage.AgentRunRow{}, status.InvalidArgument(
			"智能体运行 %s 不属于当前会话绑定的项目，不能操作", run.ID)
	}
	return run, nil
}

func capabilityAgentRunResult(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityAgentStatusArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"agent.run_result 的参数不是约定形状: %v", err)
	}
	run, err := capabilityAgentRunForProject(ctx, deps, inv, args.RunID)
	if err != nil {
		return capabilityResult{}, err
	}
	ag, _ := deps.Store.GetAgent(ctx, run.AgentID)
	data := capabilityAgentData(ag, run)
	data["requires_confirmation"] = run.Status == agent.RunWaitingConfirmation &&
		run.FinishReason == agentPreflightConfirmation
	return capabilityResult{
		Status:      run.Status,
		Summary:     capabilityAgentStatusSummary(ag.Name, run),
		BusinessRef: run.ID,
		AgentID:     run.AgentID,
		Data:        data,
	}, nil
}

func capabilityAgentRunCancel(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityAgentStatusArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"agent.run_cancel 的参数不是约定形状: %v", err)
	}
	if _, err := capabilityAgentRunForProject(ctx, deps, inv, args.RunID); err != nil {
		return capabilityResult{}, err
	}
	srv := capabilityAgentServer(deps)
	run, err := srv.abortAgent(
		ctx, strings.TrimSpace(args.RunID), audit.ActorAIAgent, audit.SourceAI)
	if err != nil {
		return capabilityResult{}, err
	}
	return capabilityResult{
		Status:      run.GetStatus(),
		Summary:     fmt.Sprintf("智能体运行 %s 已中止，当前状态：%s", run.GetId(), run.GetStatus()),
		BusinessRef: run.GetId(),
		AgentID:     run.GetAgentId(),
		Data:        capabilityProtoMap(run),
	}, nil
}

func capabilityAgentRunResume(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityAgentStatusArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"agent.run_resume 的参数不是约定形状: %v", err)
	}
	run, err := capabilityAgentRunForProject(ctx, deps, inv, args.RunID)
	if err != nil {
		return capabilityResult{}, err
	}
	if run.Status != agent.RunWaitingConfirmation {
		return capabilityResult{}, status.InvalidArgument(
			"运行 %s 当前状态是 %s，只有等待确认的运行才能续跑", run.ID, run.Status)
	}
	if run.FinishReason == agentPreflightConfirmation {
		return capabilityResult{}, status.InvalidArgument(
			"运行 %s 是高风险智能体预检确认，必须由使用者在界面点击确认，AI 不得代确认", run.ID)
	}

	srv := capabilityAgentServer(deps)
	ready := make(chan struct{}, 1)
	done := make(chan error, 1)
	go func() {
		done <- srv.resumeAgentRun(
			contextWithoutCancel(ctx), run.ID, audit.ActorAIAgent, audit.SourceAI,
			true,
			func() {
				select {
				case ready <- struct{}{}:
				default:
				}
			},
			func(*pb.AgentRunEvent) {},
		)
	}()
	select {
	case <-ready:
		current, gerr := deps.Store.GetRun(ctx, run.ID)
		if gerr != nil {
			return capabilityResult{}, gerr
		}
		ag, _ := deps.Store.GetAgent(ctx, current.AgentID)
		return capabilityResult{
			Status:      current.Status,
			Summary:     capabilityAgentStatusSummary(ag.Name, current) + "；已进入后台续跑",
			BusinessRef: current.ID,
			AgentID:     current.AgentID,
			Data:        capabilityAgentData(ag, current),
		}, nil
	case rerr := <-done:
		if rerr != nil {
			return capabilityResult{}, capabilityGRPCStatusError(rerr)
		}
		current, gerr := deps.Store.GetRun(ctx, run.ID)
		if gerr != nil {
			return capabilityResult{}, gerr
		}
		ag, _ := deps.Store.GetAgent(ctx, current.AgentID)
		return capabilityResult{
			Status:      current.Status,
			Summary:     capabilityAgentStatusSummary(ag.Name, current),
			BusinessRef: current.ID,
			AgentID:     current.AgentID,
			Data:        capabilityAgentData(ag, current),
		}, nil
	case <-time.After(5 * time.Second):
		current, gerr := deps.Store.GetRun(ctx, run.ID)
		if gerr != nil {
			return capabilityResult{}, gerr
		}
		ag, _ := deps.Store.GetAgent(ctx, current.AgentID)
		return capabilityResult{
			Status:      current.Status,
			Summary:     "续跑已提交到核心后台；请用 agent.run_status 查询后续状态",
			BusinessRef: current.ID,
			AgentID:     current.AgentID,
			Data:        capabilityAgentData(ag, current),
		}, nil
	}
}

func capabilityAgentList(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityAgentListArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"agent.list 的参数不是约定形状: %v", err)
	}
	limit := args.Limit
	if limit <= 0 {
		limit = 20
	}
	if limit > 100 {
		limit = 100
	}
	rows, total, err := deps.Store.ListAgents(ctx, strings.TrimSpace(args.Keyword), limit, 0)
	if err != nil {
		return capabilityResult{}, err
	}
	items := make([]map[string]any, 0, len(rows))
	needConfirm := 0
	for _, ag := range rows {
		profile := capabilityAgentInspect(ctx, deps, ag)
		if profile.RequiresConfirmation {
			needConfirm++
		}
		items = append(items, map[string]any{
			"id":                    ag.ID,
			"name":                  ag.Name,
			"description":           clipText(ag.Description, 500),
			"enabled_skills":        profile.Skills,
			"risk_level":            profile.RiskLevel,
			"requires_confirmation": profile.RequiresConfirmation,
			"runnable":              profile.Runnable,
			"reason":                profile.Reason,
			"warnings":              profile.Warnings,
		})
	}
	summary := fmt.Sprintf("找到智能体 %d 个（本次返回 %d 个，其中 %d 个启动前需要人工确认）",
		total, len(items), needConfirm)
	return capabilityResult{
		Status:  "succeeded",
		Summary: summary,
		Data: map[string]any{
			"items": items,
			"total": total,
		},
	}, nil
}

func capabilityAgentRunStart(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityAgentResolveArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"agent.run_start 的参数不是约定形状（需要 agent / goal）: %v", err)
	}
	goal := strings.TrimSpace(args.Goal)
	if goal == "" {
		return capabilityResult{}, status.InvalidArgument(
			"agent.run_start 缺 goal —— 请说明要交给这个智能体的明确目标")
	}
	ag := inv.Agent
	if ag.ID == "" {
		return capabilityResult{}, status.Internal(
			"agent.run_start 的智能体没有在统一入口解析出来（这不该发生）")
	}
	profile := capabilityAgentInspect(ctx, deps, ag)
	if !profile.Runnable {
		return capabilityResult{}, status.InvalidArgument(
			"智能体「%s」当前不可启动：%s", ag.Name, profile.Reason)
	}

	if profile.RequiresConfirmation {
		run := storage.NewAgentRun(
			ag.ID, goal, inv.Session.ProjectID, ag.MaxIterations, ag.ToolCallLimit)
		run.Status = agent.RunWaitingConfirmation
		run.FinishReason = agentPreflightConfirmation
		run.Error = "该智能体包含高危或破坏性技能，必须由使用者点击确认后才会启动"
		if err := deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
			return deps.Store.CreateRunTx(ctx, tx, run)
		}); err != nil {
			return capabilityResult{}, status.As(err)
		}
		return capabilityResult{
			Status:      "confirmation_required",
			Summary:     fmt.Sprintf("智能体「%s」包含高危或破坏性技能，已停下等待人工确认（运行 %s）；确认前不会执行", ag.Name, run.ID),
			BusinessRef: run.ID,
			AgentID:     ag.ID,
			Data: map[string]any{
				"run_id":                run.ID,
				"agent_id":              ag.ID,
				"agent_name":            ag.Name,
				"status":                run.Status,
				"finish_reason":         run.FinishReason,
				"requires_confirmation": true,
				"risk_level":            profile.RiskLevel,
				"confirmation_scope":    profile.Skills,
				"next_step":             "等待使用者在智能体页面点击「确认并启动」",
			},
		}, nil
	}

	srv := capabilityAgentServer(deps)
	started := time.Now()
	run, loop, serr := srv.prepareAgentRun(ctx, agentRunInit{
		AgentID:        ag.ID,
		Goal:           goal,
		ProjectID:      inv.Session.ProjectID,
		ChannelID:      ag.ChannelID,
		SkipStartAudit: true,
		CapabilityID:   capability.AgentRunStart,
		ParentSession:  inv.Session.ID,
	})
	if serr != nil {
		return capabilityResult{}, serr
	}
	go func() {
		_ = srv.streamRun(
			context.Background(), func(*pb.AgentRunEvent) {}, loop, started)
	}()
	return capabilityResult{
		Status:      "running",
		Summary:     fmt.Sprintf("智能体「%s」已在后台启动（运行 %s）；请用 agent.run_status 查询结果", ag.Name, run.ID),
		BusinessRef: run.ID,
		AgentID:     ag.ID,
		Data: map[string]any{
			"run_id":                run.ID,
			"agent_id":              ag.ID,
			"agent_name":            ag.Name,
			"status":                run.Status,
			"requires_confirmation": false,
			"risk_level":            profile.RiskLevel,
			"max_iterations":        run.MaxIterations,
			"max_tool_calls":        run.MaxToolCalls,
		},
	}, nil
}

func capabilityAgentRunStatus(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityAgentStatusArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"agent.run_status 的参数不是约定形状: %v", err)
	}
	runID := strings.TrimSpace(args.RunID)
	if runID == "" {
		return capabilityResult{}, status.InvalidArgument(
			"agent.run_status 缺 run_id")
	}
	run, err := deps.Store.GetRun(ctx, runID)
	if err != nil {
		return capabilityResult{}, err
	}
	if run.ProjectID != inv.Session.ProjectID {
		return capabilityResult{}, status.InvalidArgument(
			"运行 %s 不属于当前会话绑定的项目，不能查看", runID)
	}
	ag, _ := deps.Store.GetAgent(ctx, run.AgentID)
	summary := capabilityAgentStatusSummary(ag.Name, run)
	data := capabilityAgentData(ag, run)
	data["requires_confirmation"] = run.Status == agent.RunWaitingConfirmation &&
		run.FinishReason == agentPreflightConfirmation
	data["is_preflight_confirmation"] = run.FinishReason == agentPreflightConfirmation
	return capabilityResult{
		Status:      run.Status,
		Summary:     summary,
		Data:        data,
		BusinessRef: run.ID,
		AgentID:     run.AgentID,
	}, nil
}

func capabilityAgentServer(deps Deps) *agentServer {
	runs := deps.AgentRuns
	if runs == nil {
		runs = newRunRegistry()
	}
	return &agentServer{deps: deps, runs: runs}
}

func capabilityAgentStatusSummary(agentName string, run storage.AgentRunRow) string {
	if agentName == "" {
		agentName = run.AgentID
	}
	if run.FinishReason == agentPreflightConfirmation {
		return fmt.Sprintf("智能体「%s」等待人工确认（运行 %s）；确认前没有执行",
			agentName, run.ID)
	}
	switch run.Status {
	case agent.RunRunning:
		return fmt.Sprintf("智能体「%s」正在后台运行（运行 %s）", agentName, run.ID)
	case agent.RunSucceeded:
		text := clipText(strings.TrimSpace(run.Text), 300)
		if text == "" {
			return fmt.Sprintf("智能体「%s」已完成（运行 %s）", agentName, run.ID)
		}
		return fmt.Sprintf("智能体「%s」已完成（运行 %s）：%s", agentName, run.ID, text)
	case agent.RunWaitingConfirmation:
		return fmt.Sprintf("智能体「%s」停在等待确认（运行 %s）：%s",
			agentName, run.ID, clipText(run.Error, 300))
	case agent.RunAborted:
		return fmt.Sprintf("智能体「%s」本次运行已中止（运行 %s）", agentName, run.ID)
	default:
		reason := strings.TrimSpace(run.Error)
		if reason == "" {
			reason = run.FinishReason
		}
		return fmt.Sprintf("智能体「%s」本次运行失败（运行 %s）：%s",
			agentName, run.ID, clipText(reason, 300))
	}
}

func capabilityAgentData(ag storage.AgentRow, run storage.AgentRunRow) map[string]any {
	agentID := ag.ID
	if agentID == "" {
		agentID = run.AgentID
	}
	return map[string]any{
		"run_id":         run.ID,
		"agent_id":       agentID,
		"agent_name":     ag.Name,
		"status":         run.Status,
		"finish_reason":  run.FinishReason,
		"iterations":     run.Iterations,
		"max_iterations": run.MaxIterations,
		"text":           clipText(run.Text, 6000),
		"error":          clipText(run.Error, 1000),
		"tool_calls":     capabilityAgentToolTrace(run.ToolCalls),
		"untrusted":      run.Untrusted,
	}
}

func capabilityAgentToolTrace(raw string) []map[string]any {
	calls := parseToolCallTrace(raw)
	out := make([]map[string]any, 0, len(calls))
	for _, c := range calls {
		out = append(out, map[string]any{
			"name":      c.Name,
			"arguments": clipText(c.Arguments, 1000),
			"task_id":   c.TaskID,
			"status":    c.Status,
			"summary":   clipText(c.Summary, 1000),
			"error":     clipText(c.Error, 600),
		})
	}
	return out
}
