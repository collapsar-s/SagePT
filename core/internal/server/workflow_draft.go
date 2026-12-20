package server

import (
	"context"
	"encoding/json"
	"fmt"
	"sort"
	"strings"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/tools"
	"github.com/sagept/sagept/core/internal/workflow"
)

// draftAskTimeout 是等 AI 生成一轮草稿的上限。
//
// LLM 通道的读超时是 60s（通道配置 read_timeout_seconds），这里放宽到 90s：
// 让"AI 慢"有话可说，而不是核心先掐线留一句对不上账的错。
const draftAskTimeout = 90 * time.Second

// draftToolEntry 是给 AI 的工具清单项（代号 + 显示名）。
type draftToolEntry struct {
	Code string `json:"code"`
	Name string `json:"name"`
}

// draftToolList 把登记的内置工具折成 AI 能读懂的清单。
//
// ⚠️ 只给**真正登记**的：AI 编造的工具代号核心校验会拒 —— 与其让模型猜，
// 不如把菜单递到它面前（这也是校验能兜住的第一道防线：清单外没得选）。
func draftToolList() []draftToolEntry {
	out := []draftToolEntry{}
	for _, spec := range tools.List() {
		name := spec.DisplayName
		if name == "" {
			name = spec.Name
		}
		out = append(out, draftToolEntry{Code: spec.Name, Name: name})
	}
	return out
}

// draftSkillEntry 是给 AI 的技能清单项（**编号** + 显示名）。
// AI 编造的技能编号核心校验会拒（WORKFLOW_UNKNOWN_SKILL）—— 同一条纪律：
// 菜单递到面前，清单外没得选。
type draftSkillEntry struct {
	ID   string `json:"id"`
	Name string `json:"name"`
}

// draftSkillList 把**已启用**的技能折成 AI 能读懂的清单（技能批接线）。
// 停用的不给 —— 给了模型就可能用，而校验按同一判据拒（"选得进、存不下"
// 是清单要防的第一种坏形状）。名字按字典序稳定排序（同一批技能同一份清单）。
func (s *workflowServer) draftSkillList(ctx context.Context) []draftSkillEntry {
	rows, err := s.deps.Store.ListEnabledSkills(ctx)
	if err != nil {
		return []draftSkillEntry{}
	}
	entries := make([]draftSkillEntry, 0, len(rows))
	for _, sk := range rows {
		entries = append(entries, draftSkillEntry{ID: sk.ID, Name: sk.Name})
	}
	sort.Slice(entries, func(i, j int) bool { return entries[i].Name < entries[j].Name })
	return entries
}

// workflowDraftResult 是一次 AI 草稿生成的完整结果。
//
// Definition / Report 在两次尝试都失败时也会如实返回最后一轮 ——
// 界面入口要把“没过校验”当结果展示，AI 能力入口则拒绝落库。
type workflowDraftResult struct {
	Name       string
	Notes      string
	Definition string
	Report     workflow.Report
	Attempts   int
}

// draftWorkflowDefinition 是界面草稿入口与 AI 能力入口共用的生成/校验链路。
//
// 分工不变：
//   - AI 层只管“描述 → 一版定义 JSON”；
//   - 核心用保存同一份 workflow.Validate 终检，并把 error 级问题回喂一次；
//   - 本函数**不落库**，落库由调用方按自己的审计与业务边界完成。
func (s *workflowServer) draftWorkflowDefinition(
	ctx context.Context, description string,
) (workflowDraftResult, *status.Error) {
	description = strings.TrimSpace(description)
	if description == "" {
		return workflowDraftResult{}, status.InvalidArgument(
			"先用一句话描述这个流程要做什么")
	}
	if s.deps.AIBridge == nil {
		return workflowDraftResult{}, status.As(fmt.Errorf(
			"AI 进程没连上，生成不了草稿 —— 请稍后重试"))
	}
	toolList := draftToolList()
	skillList := s.draftSkillList(ctx)
	var issues []string
	var last workflowDraftResult
	for attempt := 1; attempt <= 2; attempt++ {
		params := map[string]any{
			"description": description,
			"tools":       toolList,
			"skills":      skillList,
		}
		if len(issues) > 0 {
			params["issues"] = issues
		}
		askCtx, cancel := context.WithTimeout(ctx, draftAskTimeout)
		raw, rerr := s.deps.AIBridge.Request(askCtx, "workflow.draft", params)
		cancel()
		if rerr != nil {
			return workflowDraftResult{}, status.As(fmt.Errorf(
				"生成草稿失败：%s", rerr))
		}
		var envelope struct {
			Name       string          `json:"name"`
			Notes      string          `json:"notes"`
			Definition json.RawMessage `json:"definition"`
		}
		if err := json.Unmarshal(raw, &envelope); err != nil || len(envelope.Definition) == 0 {
			return workflowDraftResult{}, status.InvalidArgument(
				"AI 返回的草稿读不出来（缺 definition）—— 请重试一次")
		}
		defJSON := string(envelope.Definition)
		def, pissues := workflow.ParseDefinition(defJSON)
		rep := workflow.Report{Issues: pissues}
		if len(pissues) == 0 {
			rep = workflow.Validate(def, s.toolChecker(ctx), s.skillChecker(ctx))
		}
		last = workflowDraftResult{
			Name: envelope.Name, Notes: envelope.Notes,
			Definition: defJSON, Report: rep, Attempts: attempt,
		}
		if rep.OK() {
			return last, nil
		}
		issues = errorLevelMessages(rep)
	}
	return last, nil
}

// DraftWorkflow 一句话生成流程草稿（P2-⑥）。
//
// 分工（谁都不写第二份判据）：
//   - **AI 层**只管"描述 → 一版定义 JSON"（ai/workflow_draft.py）；
//   - **核心**用与保存**同一份校验本体**（workflow.Validate）终检；
//     没过就把 error 级问题清单喂回去**重试一次**；两轮后如实返回最后一轮。
//   - 本 RPC **只生成**：不落库、不建任务、不出站（出站只有 AI 通道那一条
//     既有链路）、不自动运行 —— "放进画布、点保存"都是人的动作。
//
// status 与 report 的口径（与试运行同款）：status 说链路通不通；
// report 说图过没过校验 —— "生成的图没过校验"是**结果**，不是命令失败。
func (s *workflowServer) DraftWorkflow(
	ctx context.Context, req *pb.DraftWorkflowRequest,
) (*pb.DraftWorkflowResponse, error) {
	res, serr := s.draftWorkflowDefinition(ctx, req.GetDescription())
	if serr != nil {
		return &pb.DraftWorkflowResponse{Status: ToPB(serr)}, nil
	}
	// "图没过校验"是结果不是命令失败：status 仍 OK，report 如实说。
	return &pb.DraftWorkflowResponse{
		Definition: res.Definition, Name: res.Name, Notes: res.Notes,
		Attempts: int32(res.Attempts), Report: toPBReport(res.Report), Status: OK(),
	}, nil
}

// errorLevelMessages 抽出 error 级问题的人话（回喂给 AI 的就是这些）。
// warning 不喂：提醒类问题（孤立节点等）不挡保存，喂回去反而让模型改掉
// 本来合法的图。
func errorLevelMessages(rep workflow.Report) []string {
	out := []string{}
	for _, it := range rep.Issues {
		if it.Level == workflow.LevelError {
			out = append(out, it.Message)
		}
	}
	return out
}
