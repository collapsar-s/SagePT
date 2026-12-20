package server

// capability_invoke.go —— AI 能力的唯一解析 / 权限校验 / 审计入口。
//
// 架构约束（2026-12-11 能力注册表批）：
//
//  1. 稳定能力编号只在 `internal/capability` 定义一份；
//  2. 会话是否存在、项目从哪来、是否要求项目、是否执行型、是否依赖 AI，
//     全部在这里判定 —— 不依赖系统提示词，也不让模型自己报；
//  3. 知识库 / 项目数据 / 报告 / 工作流 / 智能体各处理器只做领域执行，
//     不再各自做路由和权限判断；
//  4. 每次能力调用都写审计（含 capability_id / 项目 / 智能体 / 结果引用），
//     后续 @ 路由与结构化 UI 调用复用同一条 `capability.invoke` 链。

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"sort"
	"strings"
	"time"

	"github.com/sagept/sagept/core/internal/aibridge"
	"github.com/sagept/sagept/core/internal/aichat"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/capability"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/executionauth"
	"github.com/sagept/sagept/core/internal/logging"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

// capabilityContextTimeout 是单个能力处理器的外层上限。具体等待（例如工作流草稿）
// 仍由处理器自己的子 context 控制；这里是防挂死的最后一道。
//
// 取 11 分钟主要是覆盖工作流草稿的两轮模型调用；智能体 run_start 现在只负责
// 建运行并拉起核心后台 goroutine，不再把整次运行挂在能力调用上。
const capabilityContextTimeout = 11 * time.Minute

// aiCapabilityInvokeParams 是 `capability.invoke` 的请求形状。
//
// ⚠️ 没有 `project_id`：项目只能来自会话。模型伪造该字段会被严格拒绝；
// 后续界面做结构化调用时同样只传 capability_id + 调用上下文。
type aiCapabilityInvokeParams struct {
	ExecutionAuth string          `json:"execution_auth"`
	CapabilityID  string          `json:"capability_id"`
	Arguments     json.RawMessage `json:"arguments"`
}

// capabilityInvocation 是解析完成后的调用上下文。
type capabilityInvocation struct {
	Spec    capability.Spec
	Session storage.AISessionRow
	Project storage.Project
	Caller  capability.Caller
	Args    json.RawMessage
	// Evaluation/UserMessageID 是统一入口在审计开始前定下的事实，
	// 后续处理器与结果审计不再各自重算。
	Evaluation    capability.Evaluation
	UserMessageID string
	StartedAt     time.Time
	// Agent 只在 agent.run_start 时填充：在审计开始前解析出稳定编号与名字，
	// 审计详情不依赖处理器执行过程中再查一次库。
	Agent storage.AgentRow
	// AuditHeadSeq 是 capability 审计开始**之前**的链头（报告台账的
	// chain_seq 与界面报告入口同一口径）。
	AuditHeadSeq int64
	// IdempotencyKey 只对写/执行能力且拿到 user_message_id 的调用非空。
	IdempotencyKey string
}

// capabilityResult 是处理器返回的统一结果。
type capabilityResult struct {
	Status      string
	Summary     string
	Data        any
	BusinessRef string
	AgentID     string
	// IdempotentReplay 表示本次没有执行业务，只重放了同一用户消息里
	// 同一能力、同一参数已经落定的结果。
	IdempotentReplay bool
}

// aiCapabilityInvoke 实现 `capability.invoke`。
func aiCapabilityInvoke(
	parent context.Context, deps Deps, budget *AIToolBudget, raw json.RawMessage,
) (any, *aibridge.RPCError) {
	started := time.Now().UTC()
	if parent == nil {
		parent = context.Background()
	}

	var p aiCapabilityInvokeParams
	if err := decodeCapabilityInvokeParams(raw, &p); err != nil {
		return nil, &aibridge.RPCError{Code: aibridge.CodeInvalidParams,
			Message: "capability.invoke 的参数不是约定形状（需要 execution_auth / capability_id / arguments）: " + err.Error()}
	}
	auth, authCtx, aerr := validateExecutionAuthorization(
		parent, deps, p.ExecutionAuth, executionauth.KindChat, "")
	if aerr != nil {
		return nil, executionAuthRPCError(aerr)
	}
	ctx, cancel := context.WithTimeout(authCtx, capabilityContextTimeout)
	defer cancel()

	var spec *capability.Spec
	var inv *capabilityInvocation
	reject := func(stage string, rerr *aibridge.RPCError) (any, *aibridge.RPCError) {
		auditCapabilityRejected(
			contextWithoutCancel(ctx), deps, p, auth, spec, inv, stage, rerr, started)
		return nil, rerr
	}

	id := strings.TrimSpace(p.CapabilityID)
	if id == "" {
		return reject("capability_id", &aibridge.RPCError{Code: aibridge.CodeInvalidParams,
			Message: "capability.invoke 缺 capability_id —— 不知道要调用哪项能力"})
	}
	if !auth.AllowsCapability(id) {
		return reject("permission", &aibridge.RPCError{Code: aibridge.CodeInvalidParams,
			Message: "能力「" + id + "」不在本轮执行授权允许的能力集合里"})
	}
	if !p3CapabilityAvailable(id) {
		return reject("permission", &aibridge.RPCError{Code: aibridge.CodeInvalidParams,
			Message: "该能力当前不可用"})
	}

	found, ok := capability.Get(id)
	if !ok {
		return reject("registry", &aibridge.RPCError{Code: aibridge.CodeInvalidParams,
			Message: "未知能力「" + id + "」—— 请只调用核心下发的能力清单里的编号"})
	}
	spec = &found
	caller := capability.CallerAIChat

	resolved, resolveStage, rerr := resolveCapabilityInvocation(
		ctx, deps, *spec, auth.SessionID, caller, p.Arguments, auth.UserMessageID)
	if resolved.Session.ID != "" {
		resolved.StartedAt = started
		inv = &resolved
	}
	if rerr != nil {
		return reject(resolveStage, rerr)
	}
	inv = &resolved

	if deps.Audit == nil {
		return reject("audit", &aibridge.RPCError{Code: aibridge.CodeInternalError,
			Message: "审计链未接线，能力调用已拒绝（fail-closed）"})
	}

	// 写/执行能力按“同一用户消息 + 同一能力 + 同一参数”做幂等占位。
	// 只读能力天然可重复，不进入这张账本。
	var idemReplay *storage.CapabilityExecutionRow
	idemClaimed := false
	if key, argsHash := capabilityIdempotencyKey(*inv); key != "" {
		inv.IdempotencyKey = key
		existing, claimed, cerr := deps.Store.ClaimCapabilityExecution(
			ctx, storage.CapabilityExecutionRow{
				IdempotencyKey: key,
				CapabilityID:   spec.ID,
				Operation:      string(spec.Operation),
				SessionID:      inv.Session.ID,
				ProjectID:      inv.Session.ProjectID,
				UserMessageID:  inv.UserMessageID,
				ArgsHash:       argsHash,
			},
			time.Now().Add(-(capabilityContextTimeout + 4*time.Minute)),
		)
		if cerr != nil {
			return reject("idempotency", &aibridge.RPCError{
				Code: aibridge.CodeInternalError, Message: cerr.Message})
		}
		if claimed {
			idemClaimed = true
		} else if existing.Status == storage.CapabilityExecutionRunning {
			return reject("idempotency", &aibridge.RPCError{
				Code: aibridge.CodeInvalidParams,
				Message: "同一用户消息里的这次能力请求仍在执行；为避免重复" +
					"创建报告、工作流或智能体运行，本次重复请求已拒绝",
			})
		} else {
			idemReplay = &existing
		}
	}

	// 能力调用也计入单会话硬刹车，但用独立命名空间，不与智能体运行的
	// tool.invoke 预算互相挤占。预算拒绝同样进入审计。
	if idemReplay == nil && budget != nil {
		limits := aichat.DefaultLimits().Sanitize()
		key := "capability:" + auth.SessionID
		if ok, used := budget.take(key, limits.MaxToolCallsSession); !ok {
			if idemClaimed {
				_ = deps.Store.ReleaseCapabilityExecution(contextWithoutCancel(ctx), inv.IdempotencyKey)
			}
			return reject("budget", &aibridge.RPCError{Code: aibridge.CodeToolBudget,
				Message: aibridge.ToolBudgetMessage(auth.SessionID, used, limits.MaxToolCallsSession)})
		}
	}

	// 报告台账的 chain_seq 口径：能力审计开始**之前**的链头（与界面报告入口
	// 完全一致）。这里先取，处理器不再自己去读链头。
	inv.AuditHeadSeq, _ = deps.Audit.Head()
	detail, _ := json.Marshal(capabilityAuditDetail(*inv))
	eventType := capabilityAuditEvent(spec.ID)
	if idemReplay != nil {
		// 重放不是又一次业务执行，使用独立事件，避免审计页把重放误读成
		// 第二份报告/工作流/运行。
		eventType = "ai_capability_replay_intent"
	}
	intentSeq, aerr := deps.Audit.Begin(ctx, audit.Record{
		EventType: eventType,
		Actor:     audit.ActorAIAgent,
		Source:    audit.SourceAI,
		ProjectID: inv.Session.ProjectID,
		Target:    spec.DisplayName,
		Detail:    string(detail),
	})
	if aerr != nil {
		if idemClaimed {
			_ = deps.Store.ReleaseCapabilityExecution(contextWithoutCancel(ctx), inv.IdempotencyKey)
		}
		return reject("audit_begin", &aibridge.RPCError{
			Code: aibridge.CodeInternalError, Message: aerr.Message})
	}

	if idemReplay != nil {
		return replayCapabilityExecution(ctx, deps, *inv, intentSeq, *idemReplay)
	}

	result, herr := executeCapability(ctx, deps, *inv)
	if herr == nil {
		if ctxErr := ctx.Err(); ctxErr != nil {
			herr = status.Internal("%s", capabilityContextFailureMessage(ctxErr))
		}
	}
	if herr != nil {
		resultStatus, resultMessage := capabilityFailureStatus(ctx, herr.Message)
		if inv.IdempotencyKey != "" {
			replayResult := capabilityResult{
				Status:  resultStatus,
				Summary: resultMessage,
			}
			encoded, _ := json.Marshal(replayResult)
			if ok, cerr := deps.Store.CompleteCapabilityExecution(
				contextWithoutCancel(ctx), inv.IdempotencyKey, resultStatus,
				string(encoded), "", resultMessage, capabilityRPCErrorCode(herr),
			); cerr != nil || !ok {
				publishCapabilityIdempotencyDegraded("失败结果未能收口")
			}
		}
		_ = deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq,
			"能力执行未成功："+resultMessage)
		appendCapabilityResultAudit(contextWithoutCancel(ctx), deps, *inv,
			capabilityResult{Status: resultStatus, Summary: resultMessage})
		return nil, &aibridge.RPCError{
			Code: capabilityRPCErrorCode(herr), Message: resultMessage}
	}
	if inv.IdempotencyKey != "" {
		encoded, _ := json.Marshal(result)
		ok, cerr := deps.Store.CompleteCapabilityExecution(
			contextWithoutCancel(ctx), inv.IdempotencyKey, storage.CapabilityExecutionSucceeded,
			string(encoded), result.BusinessRef, "", 0)
		if cerr != nil || !ok {
			// 业务已经真实完成，不能把成功改口成失败诱发重试；但要明确暴露
			// 幂等账本收口失败，便于排障与后续人工核查。
			publishCapabilityIdempotencyDegraded("成功结果未能收口")
		}
	}
	if err := deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, result.BusinessRef); err != nil {
		if deps.Bus != nil {
			deps.Bus.Publish(event.Event{
				Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
				Payload: `{"reason":"AI 能力调用的 committed 标记失败，将由启动自愈补记"}`,
			})
		}
	}
	appendCapabilityResultAudit(contextWithoutCancel(ctx), deps, *inv, result)

	return map[string]any{
		"capability_id":     spec.ID,
		"status":            result.Status,
		"summary":           result.Summary,
		"data":              result.Data,
		"business_ref":      result.BusinessRef,
		"project_id":        inv.Session.ProjectID,
		"agent_id":          result.AgentID,
		"idempotent_replay": result.IdempotentReplay,
	}, nil
}

// replayCapabilityExecution 重放同一用户消息内已经落定的能力结果。
// 这里绝不再次进入 executeCapability，避免报告/草稿/运行被重复创建。
func replayCapabilityExecution(
	ctx context.Context, deps Deps, inv capabilityInvocation,
	intentSeq int64, row storage.CapabilityExecutionRow,
) (any, *aibridge.RPCError) {
	result := capabilityResult{
		Status:      row.Status,
		Summary:     row.ErrorMessage,
		BusinessRef: row.BusinessRef,
	}
	if strings.TrimSpace(row.ResultJSON) != "" {
		var stored capabilityResult
		if err := json.Unmarshal([]byte(row.ResultJSON), &stored); err == nil {
			result = stored
		}
	}
	if result.Status == "" {
		result.Status = row.Status
	}
	if result.BusinessRef == "" {
		result.BusinessRef = row.BusinessRef
	}
	if result.Summary == "" && row.ErrorMessage != "" {
		result.Summary = row.ErrorMessage
	}
	result.IdempotentReplay = true

	if row.Status == storage.CapabilityExecutionSucceeded {
		if err := deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, result.BusinessRef); err != nil {
			if deps.Bus != nil {
				deps.Bus.Publish(event.Event{
					Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
					Payload: `{"reason":"AI 能力重放的 committed 标记失败"}`,
				})
			}
		}
		appendCapabilityResultAudit(contextWithoutCancel(ctx), deps, inv, result)
		return map[string]any{
			"capability_id":     inv.Spec.ID,
			"status":            result.Status,
			"summary":           result.Summary,
			"data":              result.Data,
			"business_ref":      result.BusinessRef,
			"project_id":        inv.Session.ProjectID,
			"agent_id":          result.AgentID,
			"idempotent_replay": true,
		}, nil
	}

	message := row.ErrorMessage
	if message == "" {
		message = "同一请求此前未成功完成，已返回原结果"
	}
	_ = deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "重放上次失败结果："+message)
	result.Summary = message
	appendCapabilityResultAudit(contextWithoutCancel(ctx), deps, inv, result)
	code := row.ErrorCode
	if code == 0 {
		code = aibridge.CodeInternalError
	}
	return nil, &aibridge.RPCError{Code: code, Message: message}
}

func capabilityIdempotencyKey(inv capabilityInvocation) (string, string) {
	if inv.Spec.Kind == capability.KindRead || inv.UserMessageID == "" {
		return "", ""
	}
	canonical := canonicalCapabilityArgs(inv.Args)
	argsSum := sha256.Sum256(canonical)
	argsHash := fmt.Sprintf("%x", argsSum[:])
	keySum := sha256.Sum256([]byte(strings.Join([]string{
		inv.Session.ID, inv.Session.ProjectID, inv.UserMessageID,
		inv.Spec.ID, string(inv.Spec.Operation), argsHash,
	}, "\x00")))
	return fmt.Sprintf("%x", keySum[:]), argsHash
}

func canonicalCapabilityArgs(raw json.RawMessage) []byte {
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	var value any
	if err := dec.Decode(&value); err != nil {
		return bytes.TrimSpace(raw)
	}
	encoded, err := json.Marshal(value)
	if err != nil {
		return bytes.TrimSpace(raw)
	}
	return encoded
}

func capabilityFailureStatus(ctx context.Context, message string) (string, string) {
	switch {
	case errors.Is(ctx.Err(), context.Canceled):
		return storage.CapabilityExecutionCancelled, "AI 能力调用已取消：" + message
	case errors.Is(ctx.Err(), context.DeadlineExceeded):
		return storage.CapabilityExecutionTimeout, "AI 能力调用超时：" + message
	default:
		return storage.CapabilityExecutionFailed, message
	}
}

func capabilityContextFailureMessage(err error) string {
	switch {
	case errors.Is(err, context.Canceled):
		return "父对话已取消，底层能力停止等待"
	case errors.Is(err, context.DeadlineExceeded):
		return "能力执行超过核心允许的最长时间"
	default:
		return err.Error()
	}
}

func capabilityRPCErrorCode(herr *status.Error) int {
	if herr != nil && (herr.Code == status.CodeInternalError ||
		herr.Code == status.CodeAuditDegraded) {
		return aibridge.CodeInternalError
	}
	return aibridge.CodeInvalidParams
}

func publishCapabilityIdempotencyDegraded(reason string) {
	// 幂等账本不是审计链；收口失败不应伪装成 audit_degraded 触发审计告警。
	// 业务已经真实完成时保留成功结果，但必须留下可排障的核心日志。
	logging.Warn("[core] ⚠️ AI 能力幂等账本降级：%s\n", reason)
}

// decodeCapabilityInvokeParams 严格解析外层信封。arguments 内部由对应能力的
// JSON Schema 校验；信封本身也只接受已定义的字段，避免未知 project_id/source/
// risk_level 被静默忽略后造成“看起来提交了、实际没生效”的权限错觉。
func decodeCapabilityInvokeParams(raw json.RawMessage, out *aiCapabilityInvokeParams) error {
	return decodeStrictJSON(raw, out)
}

// appendCapabilityResultAudit 把成功或失败结果留在审计链上。
// 结果审计失败不影响已经完成的业务，但必须发出审计降级事件。
func appendCapabilityResultAudit(
	ctx context.Context, deps Deps, inv capabilityInvocation, result capabilityResult,
) {
	if deps.Audit == nil {
		return
	}
	resultDetail, _ := json.Marshal(capabilityResultAuditDetail(inv, result))
	if _, rerr := deps.Audit.Append(ctx, audit.Record{
		EventType: "ai_capability_result",
		Actor:     audit.ActorAIAgent,
		Source:    audit.SourceAI,
		ProjectID: inv.Session.ProjectID,
		Target:    inv.Spec.DisplayName,
		Detail:    string(resultDetail),
	}); rerr != nil && deps.Bus != nil {
		deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"AI 能力调用的结果记录写入失败，业务结果已保留"}`,
		})
	}
}

// resolveCapabilityInvocation 完成所有能力共有的解析与权限判定。
func resolveCapabilityInvocation(
	ctx context.Context, deps Deps, spec capability.Spec, sessionID string,
	caller capability.Caller, rawArgs json.RawMessage, userMessageID string,
) (capabilityInvocation, string, *aibridge.RPCError) {
	sess, serr := deps.Store.GetSession(ctx, sessionID)
	if serr != nil {
		return capabilityInvocation{}, "session", &aibridge.RPCError{
			Code:    aibridge.CodeInvalidParams,
			Message: "AI 会话不存在或已删除，能力调用已拒绝：" + serr.Message,
		}
	}
	inv := capabilityInvocation{Spec: spec, Session: sess, Caller: caller}

	env := capability.Environment{
		ProjectBound: strings.TrimSpace(sess.ProjectID) != "",
		AIReady:      aiBridgeReady(deps),
	}
	if spec.RequiresProject {
		if env.ProjectBound {
			project, perr := deps.Store.GetProject(ctx, sess.ProjectID)
			switch {
			case perr == nil:
				env.ProjectFound = true
				env.ProjectArchived = project.Status == "archived"
				inv.Project = project
			case perr.Code == status.CodeNotFound:
				// availability 会给出统一的“会话绑定项目不存在”拒绝。
			default:
				return inv, "project", &aibridge.RPCError{
					Code:    aibridge.CodeInternalError,
					Message: "读取会话绑定项目失败：" + perr.Message,
				}
			}
		}
	}

	evaluation := spec.Evaluate(caller, env)
	inv.Evaluation = evaluation
	switch {
	case !evaluation.Enabled:
		return inv, "permission", &aibridge.RPCError{
			Code:    aibridge.CodeInvalidParams,
			Message: "能力「" + spec.DisplayName + "」已在 Registry 中停用",
		}
	case !evaluation.CallerAllowed:
		return inv, "permission", &aibridge.RPCError{
			Code: aibridge.CodeInvalidParams,
			Message: "能力「" + spec.DisplayName + "」不允许由 " +
				string(caller) + " 调用",
		}
	case evaluation.Availability != capability.AvailabilityReady:
		var message string
		switch evaluation.Reason {
		case capability.ReasonProjectRequired:
			message = "当前 AI 会话没有绑定项目，不能调用「" + spec.DisplayName +
				"」—— 请先在项目下新建或选择会话"
		case capability.ReasonProjectNotFound:
			message = "会话绑定的项目不存在，能力调用已拒绝"
		case capability.ReasonProjectArchived:
			message = "项目已归档，不能调用「" + spec.DisplayName + "」；归档项目只允许读取"
		case capability.ReasonAIUnavailable:
			message = "能力「" + spec.DisplayName + "」依赖 AI 进程，但 AI 当前不可用或尚未就绪"
		default:
			message = "能力「" + spec.DisplayName + "」当前不可用"
		}
		return inv, "availability", &aibridge.RPCError{
			Code: aibridge.CodeInvalidParams, Message: message,
		}
	}

	verifiedMessageID, merr := resolveCapabilityUserMessage(
		ctx, deps, sess, userMessageID)
	if merr != nil {
		return inv, "message_ref", merr
	}
	inv.UserMessageID = verifiedMessageID

	args := rawArgs
	if len(bytes.TrimSpace(args)) == 0 {
		args = json.RawMessage(`{}`)
	}
	if err := spec.ValidateArguments(args); err != nil {
		return inv, "arguments", &aibridge.RPCError{
			Code:    aibridge.CodeInvalidParams,
			Message: "能力「" + spec.DisplayName + "」参数未通过 Schema 校验：" + err.Error(),
		}
	}
	inv.Args = args

	var obj map[string]json.RawMessage
	if err := json.Unmarshal(args, &obj); err != nil {
		// Schema 已保证根是 object；这里失败属于内部接线错误，不退回业务处理。
		return inv, "arguments", &aibridge.RPCError{
			Code:    aibridge.CodeInternalError,
			Message: "能力参数已通过 Schema，但无法解释为对象（这不该发生）：" + err.Error(),
		}
	}
	if spec.ID == capability.AgentRunStart {
		ag, aerr := resolveCapabilityAgent(ctx, deps, rawArgumentString(obj, "agent"))
		if aerr != nil {
			return inv, "target", aerr
		}
		inv.Agent = ag
	}
	return inv, "", nil
}

// resolveCapabilityUserMessage 校验可选的原始用户消息关联。
// 空编号兼容不经过对话桥的直接调用；一旦提供，就必须命中本会话的 user 消息。
func resolveCapabilityUserMessage(
	ctx context.Context, deps Deps, sess storage.AISessionRow, reported string,
) (string, *aibridge.RPCError) {
	id := strings.TrimSpace(reported)
	if id == "" {
		return "", nil
	}
	msg, err := deps.Store.GetMessage(ctx, id)
	if err != nil {
		return "", &aibridge.RPCError{
			Code:    aibridge.CodeInvalidParams,
			Message: "user_message_id 不存在，能力调用已拒绝：" + err.Message,
		}
	}
	if msg.SessionID != sess.ID || msg.Role != storage.AIMessageRoleUser {
		return "", &aibridge.RPCError{
			Code:    aibridge.CodeInvalidParams,
			Message: "user_message_id 不属于当前会话的原始用户消息，能力调用已拒绝",
		}
	}
	return id, nil
}

func rawArgumentString(obj map[string]json.RawMessage, key string) string {
	raw, ok := obj[key]
	if !ok {
		return ""
	}
	var s string
	if json.Unmarshal(raw, &s) != nil {
		return ""
	}
	return strings.TrimSpace(s)
}

// executeCapability 是唯一的能力路由。新增能力必须在这里接入；
// 处理器内部不得再判"能不能调"。
func executeCapability(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	switch inv.Spec.ID {
	case capability.KnowledgeSearch:
		return capabilityKnowledgeSearch(ctx, deps, inv)
	case capability.ProjectDataRead:
		return capabilityProjectDataRead(ctx, deps, inv)
	case capability.ReportGenerate:
		return capabilityReportGenerate(ctx, deps, inv)
	case capability.WorkflowDraftCreate:
		return capabilityWorkflowDraftCreate(ctx, deps, inv)
	case capability.AgentList:
		return capabilityAgentList(ctx, deps, inv)
	case capability.AgentRunStart:
		return capabilityAgentRunStart(ctx, deps, inv)
	case capability.AgentRunStatus:
		return capabilityAgentRunStatus(ctx, deps, inv)
	case capability.WorkflowList:
		return capabilityWorkflowList(ctx, deps, inv)
	case capability.WorkflowGet:
		return capabilityWorkflowGet(ctx, deps, inv)
	case capability.WorkflowNodesList:
		return capabilityWorkflowNodes(ctx, deps, inv)
	case capability.WorkflowRun:
		return capabilityWorkflowRunStart(ctx, deps, inv)
	case capability.WorkflowRunStatus:
		return capabilityWorkflowRunStatus(ctx, deps, inv)
	case capability.WorkflowRunResult:
		return capabilityWorkflowRunResult(ctx, deps, inv)
	case capability.WorkflowRunCancel:
		return capabilityWorkflowRunCancel(ctx, deps, inv)
	case capability.KnowledgeList:
		return capabilityKnowledgeCollectionList(ctx, deps, inv)
	case capability.KnowledgeDocsList:
		return capabilityKnowledgeDocsList(ctx, deps, inv)
	case capability.KnowledgeDocGet:
		return capabilityKnowledgeDocGet(ctx, deps, inv)
	case capability.KnowledgeHybridSearch:
		return capabilityKnowledgeHybridSearch(ctx, deps, inv)
	case capability.KnowledgeIndexStatus:
		return capabilityKnowledgeIndexStatus(ctx, deps, inv)
	case capability.SkillList:
		return capabilitySkillList(ctx, deps, inv)
	case capability.SkillGet:
		return capabilitySkillDetail(ctx, deps, inv)
	case capability.SkillAnalyze:
		return capabilitySkillAnalyze(ctx, deps, inv)
	case capability.SkillBoundTools:
		return capabilitySkillBoundTools(ctx, deps, inv)
	case capability.SkillRiskInfo:
		return capabilitySkillRiskInfo(ctx, deps, inv)
	case capability.AgentGet:
		return capabilityAgentDetail(ctx, deps, inv)
	case capability.AgentConfig:
		return capabilityAgentConfig(ctx, deps, inv)
	case capability.AgentRunResult:
		return capabilityAgentRunResult(ctx, deps, inv)
	case capability.AgentRunResume:
		return capabilityAgentRunResume(ctx, deps, inv)
	case capability.AgentRunCancel:
		return capabilityAgentRunCancel(ctx, deps, inv)
	default:
		return capabilityResult{}, status.Internal(
			"能力「%s」已登记但没有接线处理器（这不该发生）", inv.Spec.ID)
	}
}

// capabilityAuditEvent 让报告/工作流/智能体继续使用既有人话事件类型；
// 两个新增只读能力使用独立事件，便于审计页直接区分。
func capabilityAuditEvent(id string) string {
	switch id {
	case capability.ReportGenerate:
		return "report_generated_intent"
	case capability.WorkflowDraftCreate:
		return "workflow_created_intent"
	case capability.AgentRunStart:
		return "agent_run_requested_intent"
	case capability.AgentRunStatus:
		return "ai_capability_agent_run_status_intent"
	case capability.AgentList:
		return "ai_capability_agent_list_intent"
	case capability.KnowledgeSearch:
		return "ai_capability_knowledge_search_intent"
	case capability.ProjectDataRead:
		return "ai_capability_project_data_read_intent"
	default:
		return "ai_capability_invoked_intent"
	}
}

// capabilityAuditDetail 只把必要上下文写进审计。报告正文等大文本只记长度，
// 不把整篇内容复制进审计链。
func capabilityAuditDetail(inv capabilityInvocation) map[string]any {
	detail := map[string]any{
		"capability_id":     inv.Spec.ID,
		"operation":         string(inv.Spec.Operation),
		"capability_kind":   string(inv.Spec.Kind),
		"caller":            string(inv.Caller),
		"source":            audit.SourceAI,
		"session_id":        inv.Session.ID,
		"project_id":        inv.Session.ProjectID,
		"user_message_id":   inv.UserMessageID,
		"arguments":         summarizeCapabilityArgs(inv.Spec.ID, inv.Args),
		"validation_result": "passed",
		"permission_result": "allowed",
		"enabled":           inv.Evaluation.Enabled,
		"availability":      string(inv.Evaluation.Availability),
		"caller_allowed":    inv.Evaluation.CallerAllowed,
		"risk_level":        string(inv.Evaluation.RiskLevel),
		"started_at":        inv.StartedAt.UTC().Format(time.RFC3339Nano),
	}
	if inv.IdempotencyKey != "" {
		detail["idempotency_key"] = inv.IdempotencyKey
	}
	if inv.Agent.ID != "" {
		detail["agent_id"] = inv.Agent.ID
		detail["agent_name"] = inv.Agent.Name
	}
	var args map[string]any
	if json.Unmarshal(inv.Args, &args) == nil {
		if agent, ok := args["agent"].(string); ok && strings.TrimSpace(agent) != "" {
			detail["agent"] = strings.TrimSpace(agent)
		}
		if agentID, ok := args["agent_id"].(string); ok && strings.TrimSpace(agentID) != "" {
			detail["agent_id"] = strings.TrimSpace(agentID)
		}
	}
	return detail
}

// capabilityResultAuditDetail 把执行结果留在审计链上。大文本只记长度/摘要，
// 不把报告正文或完整运行轨迹复制一遍。
func capabilityResultAuditDetail(
	inv capabilityInvocation, result capabilityResult,
) map[string]any {
	finished := time.Now().UTC()
	detail := map[string]any{
		"capability_id":     inv.Spec.ID,
		"operation":         string(inv.Spec.Operation),
		"caller":            string(inv.Caller),
		"source":            audit.SourceAI,
		"session_id":        inv.Session.ID,
		"project_id":        inv.Session.ProjectID,
		"user_message_id":   inv.UserMessageID,
		"status":            result.Status,
		"result":            result.Status,
		"summary":           clipText(result.Summary, 800),
		"business_ref":      result.BusinessRef,
		"agent_id":          result.AgentID,
		"validation_result": "passed",
		"permission_result": "allowed",
		"risk_level":        string(inv.Evaluation.RiskLevel),
		"finished_at":       finished.Format(time.RFC3339Nano),
	}
	if inv.IdempotencyKey != "" {
		detail["idempotency_key"] = inv.IdempotencyKey
	}
	if result.IdempotentReplay {
		detail["idempotent_replay"] = true
	}
	if !inv.StartedAt.IsZero() {
		detail["started_at"] = inv.StartedAt.UTC().Format(time.RFC3339Nano)
		detail["duration_ms"] = finished.Sub(inv.StartedAt).Milliseconds()
	}
	if result.AgentID == "" && inv.Agent.ID != "" {
		detail["agent_id"] = inv.Agent.ID
		detail["agent_name"] = inv.Agent.Name
	}
	return detail
}

// auditCapabilityRejected 为每一次在业务执行之前被拒的能力请求写一条独立
// 审计记录。它只使用会话中真实绑定的项目编号，不采用请求里自称的 project_id；
// Schema 拒绝不回写模型参数原文，避免把可能的密钥/口令复制进审计链。
func auditCapabilityRejected(
	ctx context.Context, deps Deps, p aiCapabilityInvokeParams,
	auth executionauth.Authorization,
	spec *capability.Spec, inv *capabilityInvocation,
	stage string, rerr *aibridge.RPCError, started time.Time,
) {
	if deps.Audit == nil {
		return
	}

	requestedID := strings.TrimSpace(p.CapabilityID)
	sessionID := auth.SessionID
	projectID := auth.ProjectID
	userMessageID := auth.UserMessageID
	args := p.Arguments
	var evaluation capability.Evaluation
	target := requestedID
	if spec != nil {
		target = spec.DisplayName
		evaluation.RiskLevel = spec.RiskLevel
	}
	if inv != nil {
		sessionID = inv.Session.ID
		projectID = inv.Session.ProjectID
		userMessageID = inv.UserMessageID
		evaluation = inv.Evaluation
		if len(bytes.TrimSpace(inv.Args)) > 0 {
			args = inv.Args
		}
	}

	validationResult := "not_run"
	permissionResult := "not_run"
	switch stage {
	case "arguments":
		validationResult = "failed"
		if inv != nil && inv.Evaluation.Enabled && inv.Evaluation.CallerAllowed &&
			inv.Evaluation.Availability == capability.AvailabilityReady {
			permissionResult = "allowed"
		}
	case "permission", "availability":
		permissionResult = "denied"
	case "target", "budget", "audit_begin", "idempotency", "execute":
		validationResult = "passed"
		permissionResult = "allowed"
	case "message_ref":
		permissionResult = "allowed"
	}

	reason := rerr.Message
	if stage == "decode" {
		reason = "请求不是合法的 capability.invoke JSON 信封"
	} else if stage == "arguments" {
		reason = "参数未通过能力 JSON Schema 校验"
	}
	finished := time.Now().UTC()
	detail := map[string]any{
		"capability_id":     requestedID,
		"operation":         "",
		"caller":            string(capability.CallerAIChat),
		"source":            audit.SourceAI,
		"session_id":        sessionID,
		"project_id":        projectID,
		"user_message_id":   userMessageID,
		"arguments":         summarizeCapabilityArgs(requestedID, args),
		"validation_result": validationResult,
		"permission_result": permissionResult,
		"enabled":           evaluation.Enabled,
		"availability":      string(evaluation.Availability),
		"caller_allowed":    evaluation.CallerAllowed,
		"risk_level":        string(evaluation.RiskLevel),
		"reason_code":       string(evaluation.Reason),
		"status":            "rejected",
		"result":            "rejected",
		"rejection_stage":   stage,
		"error_code":        rerr.Code,
		"reason":            clipText(reason, 1000),
		"started_at":        started.UTC().Format(time.RFC3339Nano),
		"finished_at":       finished.Format(time.RFC3339Nano),
		"duration_ms":       finished.Sub(started).Milliseconds(),
	}
	if spec != nil {
		detail["operation"] = string(spec.Operation)
	}
	encoded, _ := json.Marshal(detail)
	if _, err := deps.Audit.Append(ctx, audit.Record{
		EventType: "ai_capability_rejected",
		Actor:     audit.ActorAIAgent,
		Source:    audit.SourceAI,
		ProjectID: projectID,
		Target:    target,
		Detail:    string(encoded),
	}); err != nil && deps.Bus != nil {
		deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"AI 能力调用的拒绝记录写入失败"}`,
		})
	}
}

func summarizeCapabilityArgs(id string, raw json.RawMessage) map[string]any {
	var args map[string]any
	if json.Unmarshal(raw, &args) != nil {
		return map[string]any{"unparsed": true}
	}
	keys := make([]string, 0, len(args))
	for k := range args {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	out := map[string]any{"keys": keys}
	for _, key := range keys {
		if sensitiveAuditKey(key) {
			out[key] = "[REDACTED]"
		}
	}
	switch id {
	case capability.KnowledgeSearch:
		out["query"] = clipText(strValue(args["query"]), 300)
		out["top_k"] = args["top_k"]
	case capability.ProjectDataRead:
		out["sections"] = args["sections"]
		out["keyword"] = clipText(strValue(args["keyword"]), 200)
		out["limit"] = args["limit"]
	case capability.ReportGenerate:
		out["title"] = clipText(strValue(args["title"]), 200)
		out["format"] = strValue(args["format"])
		out["content_chars"] = len(strValue(args["content"]))
		out["file_name"] = clipText(strValue(args["file_name"]), 120)
		out["scope_no"] = clipText(strValue(args["scope_no"]), 200)
		out["test_window"] = clipText(strValue(args["test_window"]), 200)
	case capability.WorkflowDraftCreate:
		out["description"] = clipText(strValue(args["description"]), 500)
		out["name"] = clipText(strValue(args["name"]), 120)
	case capability.AgentList:
		out["keyword"] = clipText(strValue(args["keyword"]), 200)
		out["limit"] = args["limit"]
	case capability.AgentRunStart:
		out["agent"] = clipText(strValue(args["agent"]), 200)
		out["goal"] = clipText(strValue(args["goal"]), 500)
	case capability.AgentRunStatus:
		out["run_id"] = clipText(strValue(args["run_id"]), 120)
	}
	return out
}

func sensitiveAuditKey(key string) bool {
	k := strings.ToLower(strings.TrimSpace(key))
	for _, token := range []string{
		"password", "passwd", "secret", "token", "api_key", "apikey",
		"authorization", "credential", "private_key",
	} {
		if strings.Contains(k, token) {
			return true
		}
	}
	return false
}

// capabilityToolCatalog 从统一注册表派生模型可见清单。项目、AI 可用性、
// 智能体是否真实存在都在这里判定；Python 只翻译，不再过滤。
func capabilityToolCatalog(
	ctx context.Context, deps Deps, sess storage.AISessionRow, caller capability.Caller,
) []map[string]any {
	out := []map[string]any{}
	env := capability.Environment{
		ProjectBound: strings.TrimSpace(sess.ProjectID) != "",
		AIReady:      aiBridgeReady(deps),
	}
	if env.ProjectBound {
		if project, err := deps.Store.GetProject(ctx, sess.ProjectID); err == nil {
			env.ProjectFound = true
			env.ProjectArchived = project.Status == "archived"
		}
	}
	for _, spec := range capability.All() {
		if !p3CapabilityAvailable(spec.ID) {
			continue
		}
		evaluation := spec.Evaluate(caller, env)
		if !evaluation.Enabled ||
			evaluation.Availability != capability.AvailabilityReady ||
			!evaluation.CallerAllowed {
			continue
		}
		out = append(out, map[string]any{
			"alias":            spec.ToolName,
			"capability_id":    spec.ID,
			"category":         string(spec.Category),
			"operation":        string(spec.Operation),
			"display_name":     spec.DisplayName,
			"description":      spec.Description,
			"parameters":       spec.Parameters,
			"kind":             string(spec.Kind),
			"enabled":          evaluation.Enabled,
			"risk_level":       string(evaluation.RiskLevel),
			"availability":     string(evaluation.Availability),
			"caller_allowed":   evaluation.CallerAllowed,
			"requires_project": spec.RequiresProject,
			"requires_ai":      spec.RequiresAI,
		})
	}
	return out
}

// p3CapabilityAvailable is the P4 capability gate. Knowledge capabilities are
// restored only after the scoped allowed set, core-side candidate validation
// and citation recording are all wired; the registry/context/tool list use
// this same gate.
func p3CapabilityAvailable(id string) bool {
	_ = id
	return true
}

func aiBridgeReady(deps Deps) bool {
	return deps.AIBridge != nil && deps.AIBridge.Status().State == aibridge.StateReady
}

func strValue(v any) string {
	s, _ := v.(string)
	return strings.TrimSpace(s)
}

func clipText(s string, max int) string {
	if max <= 0 || len(s) <= max {
		return s
	}
	return s[:max] + "…"
}
