package server

// capability_skill.go —— P2 技能中心只读能力。
//
// 技能执行仍只走 Agent / Workflow；这里不提供任何 tool.invoke 或 SkillExecutor
// 路径。“能力分析”只解释参数、产出与风险，不构成执行授权。

import (
	"context"
	"encoding/json"
	"fmt"
	"sort"
	"strings"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

type capabilitySkillListArgs struct {
	Keyword  string `json:"keyword"`
	Category string `json:"category"`
	Status   string `json:"status"`
	Limit    int    `json:"limit"`
}

type capabilitySkillLookupArgs struct {
	Skill string `json:"skill"`
}

type capabilitySkillBoundToolsArgs struct {
	Skill string `json:"skill"`
	Limit int    `json:"limit"`
}

func resolveCapabilitySkill(
	ctx context.Context, deps Deps, query string,
) (storage.SkillRow, *status.Error) {
	q := strings.TrimSpace(query)
	if q == "" {
		return storage.SkillRow{}, status.InvalidArgument("缺少 skill —— 请给出技能编号或精确名称")
	}
	sk, err := deps.Store.GetSkill(ctx, q)
	if err == nil {
		return sk, nil
	}
	if err.Code != status.CodeNotFound {
		return storage.SkillRow{}, err
	}
	rows, _, lerr := deps.Store.ListSkills(ctx, "", "", "", 500, 0)
	if lerr != nil {
		return storage.SkillRow{}, lerr
	}
	matches := []storage.SkillRow{}
	for _, row := range rows {
		if strings.EqualFold(strings.TrimSpace(row.Name), q) {
			matches = append(matches, row)
		}
	}
	switch len(matches) {
	case 0:
		return storage.SkillRow{}, status.NotFound("找不到技能「%s」—— 请先查询技能列表", q)
	case 1:
		return matches[0], nil
	default:
		ids := make([]string, 0, len(matches))
		for _, row := range matches {
			ids = append(ids, row.ID)
		}
		return storage.SkillRow{}, status.InvalidArgument(
			"有多个同名技能「%s」，请改用编号：%s", q, strings.Join(ids, "、"))
	}
}

func capabilitySkillList(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilitySkillListArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"skill.list 的参数不是约定形状: %v", err)
	}
	limit := args.Limit
	if limit <= 0 {
		limit = 20
	}
	srv := &skillServer{deps: deps}
	resp, err := srv.ListSkills(ctx, &pb.ListSkillsRequest{
		Keyword:  strings.TrimSpace(args.Keyword),
		Category: strings.TrimSpace(args.Category),
		Status:   strings.TrimSpace(args.Status),
		Page:     &pb.PageRequest{PageSize: int32(limit)},
	})
	if err != nil {
		return capabilityResult{}, status.As(err)
	}
	if serr := capabilityPBStatusError(resp.GetStatus()); serr != nil {
		return capabilityResult{}, serr
	}
	items := make([]map[string]any, 0, len(resp.GetSkills()))
	for _, sk := range resp.GetSkills() {
		items = append(items, capabilityProtoMap(sk))
	}
	return capabilityResult{
		Status:  "succeeded",
		Summary: fmt.Sprintf("找到技能 %d 个，本次返回 %d 个", resp.GetPage().GetTotal(), len(items)),
		Data: map[string]any{
			"items":    items,
			"total":    resp.GetPage().GetTotal(),
			"returned": len(items),
		},
	}, nil
}

func capabilitySkillDetail(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilitySkillLookupArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"skill.get 的参数不是约定形状: %v", err)
	}
	sk, err := resolveCapabilitySkill(ctx, deps, args.Skill)
	if err != nil {
		return capabilityResult{}, err
	}
	srv := &skillServer{deps: deps}
	item := srv.toPBSkill(ctx, sk)
	return capabilityResult{
		Status:      "succeeded",
		Summary:     fmt.Sprintf("已读取技能「%s」（风险 %s）", sk.Name, item.GetRiskLevel()),
		BusinessRef: sk.ID,
		Data:        capabilityProtoMap(item),
	}, nil
}

func capabilitySkillAnalyze(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilitySkillLookupArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"skill.analyze 的参数不是约定形状: %v", err)
	}
	sk, err := resolveCapabilitySkill(ctx, deps, args.Skill)
	if err != nil {
		return capabilityResult{}, err
	}
	srv := &skillServer{deps: deps}
	item := srv.toPBSkill(ctx, sk)
	var schema map[string]any
	if jerr := json.Unmarshal([]byte(sk.InputSchema), &schema); jerr != nil {
		return capabilityResult{}, status.Internal(
			"技能「%s」的参数约定无法解析: %v", sk.Name, jerr)
	}
	properties, _ := schema["properties"].(map[string]any)
	required := map[string]bool{}
	if values, ok := schema["required"].([]any); ok {
		for _, value := range values {
			required[fmt.Sprint(value)] = true
		}
	}
	paramNames := make([]string, 0, len(properties))
	for name := range properties {
		paramNames = append(paramNames, name)
	}
	sort.Strings(paramNames)
	params := make([]map[string]any, 0, len(paramNames))
	for _, name := range paramNames {
		params = append(params, map[string]any{
			"name":     name,
			"required": required[name],
			"schema":   properties[name],
		})
	}
	outputs := []map[string]any{}
	for _, field := range item.GetOutputSchema() {
		outputs = append(outputs, map[string]any{
			"field": field.GetField(), "type": field.GetType(),
			"desc": field.GetDesc(), "optional": field.GetOptional(),
		})
	}
	requiresConfirmation := item.GetRiskLevel() == tools.RiskHigh ||
		item.GetRiskLevel() == tools.RiskDestructive
	return capabilityResult{
		Status:      "succeeded",
		Summary:     fmt.Sprintf("技能「%s」可绑定工具 %s，风险 %s", sk.Name, item.GetToolDisplayName(), item.GetRiskLevel()),
		BusinessRef: sk.ID,
		Data: map[string]any{
			"skill_id":                        sk.ID,
			"name":                            sk.Name,
			"category":                        sk.Category,
			"status":                          sk.Status,
			"binding_tool":                    sk.Tool,
			"tool_display_name":               item.GetToolDisplayName(),
			"tool_resolved":                   item.GetToolResolved(),
			"risk_level":                      item.GetRiskLevel(),
			"requires_confirmation":           requiresConfirmation,
			"parameters":                      params,
			"additional_properties_allowed":   false,
			"outputs":                         outputs,
			"execution_via":                   "agent_or_workflow",
			"execution_allowed_by_capability": false,
		},
	}, nil
}

func capabilitySkillBoundTools(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilitySkillBoundToolsArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"skill.bound_tools 的参数不是约定形状: %v", err)
	}
	limit := args.Limit
	if limit <= 0 {
		limit = 100
	}
	rows := []storage.SkillRow{}
	if strings.TrimSpace(args.Skill) != "" {
		sk, err := resolveCapabilitySkill(ctx, deps, args.Skill)
		if err != nil {
			return capabilityResult{}, err
		}
		rows = append(rows, sk)
	} else {
		var total int64
		var err *status.Error
		rows, total, err = deps.Store.ListSkills(ctx, "", "", "", limit, 0)
		if err != nil {
			return capabilityResult{}, err
		}
		if total > int64(limit) {
			rows = rows[:limit]
		}
	}
	type binding struct {
		Tool         string   `json:"tool"`
		DisplayName  string   `json:"display_name"`
		RiskLevel    string   `json:"risk_level"`
		ToolResolved bool     `json:"tool_resolved"`
		Skills       []string `json:"skills"`
	}
	byTool := map[string]*binding{}
	srv := &skillServer{deps: deps}
	for _, sk := range rows {
		item := srv.toPBSkill(ctx, sk)
		b := byTool[sk.Tool]
		if b == nil {
			b = &binding{Tool: sk.Tool, DisplayName: item.GetToolDisplayName(),
				RiskLevel: item.GetRiskLevel(), ToolResolved: item.GetToolResolved(),
				Skills: []string{}}
			byTool[sk.Tool] = b
		}
		b.Skills = append(b.Skills, sk.Name)
	}
	toolsOut := make([]binding, 0, len(byTool))
	for _, b := range byTool {
		sort.Strings(b.Skills)
		toolsOut = append(toolsOut, *b)
	}
	sort.Slice(toolsOut, func(i, j int) bool { return toolsOut[i].Tool < toolsOut[j].Tool })
	items := make([]map[string]any, 0, len(toolsOut))
	for _, b := range toolsOut {
		items = append(items, map[string]any{
			"tool": b.Tool, "display_name": b.DisplayName,
			"risk_level": b.RiskLevel, "tool_resolved": b.ToolResolved,
			"skills": b.Skills,
		})
	}
	return capabilityResult{
		Status:  "succeeded",
		Summary: fmt.Sprintf("技能共绑定 %d 个工具", len(items)),
		Data:    map[string]any{"items": items, "total": len(items)},
	}, nil
}

func capabilitySkillRiskInfo(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilitySkillLookupArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"skill.risk_info 的参数不是约定形状: %v", err)
	}
	rows := []storage.SkillRow{}
	if strings.TrimSpace(args.Skill) != "" {
		sk, err := resolveCapabilitySkill(ctx, deps, args.Skill)
		if err != nil {
			return capabilityResult{}, err
		}
		rows = append(rows, sk)
	} else {
		var err *status.Error
		rows, _, err = deps.Store.ListSkills(ctx, "", "", "", 500, 0)
		if err != nil {
			return capabilityResult{}, err
		}
	}
	srv := &skillServer{deps: deps}
	items := make([]map[string]any, 0, len(rows))
	byRisk := map[string]int{}
	for _, sk := range rows {
		item := srv.toPBSkill(ctx, sk)
		risk := item.GetRiskLevel()
		if risk == "" {
			risk = "unknown"
		}
		byRisk[risk]++
		items = append(items, map[string]any{
			"skill_id":              sk.ID,
			"name":                  sk.Name,
			"status":                sk.Status,
			"tool":                  sk.Tool,
			"tool_display_name":     item.GetToolDisplayName(),
			"tool_resolved":         item.GetToolResolved(),
			"risk_level":            risk,
			"requires_confirmation": risk == tools.RiskHigh || risk == tools.RiskDestructive,
		})
	}
	return capabilityResult{
		Status:  "succeeded",
		Summary: fmt.Sprintf("已汇总 %d 个技能的风险信息", len(items)),
		Data: map[string]any{
			"items":             items,
			"total":             len(items),
			"risk_counts":       byRisk,
			"execution_allowed": false,
		},
	}, nil
}
