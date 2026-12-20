package server

// capability_read.go —— 只读能力：知识库检索与项目数据读取。
//
// 两个处理器都只做领域取数；会话、项目、权限、审计在 capability_invoke.go
// 的统一入口完成，这里不再判“这个会话能不能读”。

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"

	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

type capabilityKnowledgeSearchArgs struct {
	Query string `json:"query"`
	TopK  int    `json:"top_k"`
}

func capabilityKnowledgeSearch(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityKnowledgeSearchArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"knowledge.search 的参数不是约定形状（需要 query，可选 top_k）: %v", err)
	}
	query := strings.TrimSpace(args.Query)
	if query == "" {
		return capabilityResult{}, status.InvalidArgument(
			"knowledge.search 缺 query —— 不知道要查什么")
	}
	projectID := strings.TrimSpace(inv.Session.ProjectID)
	if projectID == "" {
		return capabilityResult{}, status.ProjectScopeRequired("知识能力必须绑定项目")
	}
	scoped := knowledgeProjectContext(ctx, projectID)
	hits, total, err := deps.Store.SearchKnowledgePagedScoped(
		scoped, projectID, query, args.TopK, 0)
	if err != nil {
		return capabilityResult{}, status.As(err)
	}
	items := make([]map[string]any, 0, len(hits))
	for _, hit := range hits {
		items = append(items, capabilityKnowledgeHitMap(hit))
	}
	return capabilityResult{
		Status:  "succeeded",
		Summary: fmt.Sprintf("知识库检索完成：当前范围命中 %d 条资料", total),
		Data: map[string]any{
			"scope":         capabilityKnowledgeScope(projectID),
			"hits":          items,
			"count":         len(items),
			"total_hits":    total,
			"semantic_used": false,
			"semantic_note": "关键词检索",
		},
	}, nil
}

type capabilityProjectReadArgs struct {
	Sections []string `json:"sections"`
	Keyword  string   `json:"keyword"`
	Limit    int      `json:"limit"`
}

func capabilityProjectDataRead(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityProjectReadArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"project.data.read 的参数不是约定形状: %v", err)
	}
	limit := args.Limit
	if limit <= 0 {
		limit = 30
	}
	if limit > 100 {
		limit = 100
	}
	sections := normalizeProjectSections(args.Sections)
	keyword := strings.TrimSpace(args.Keyword)
	projectID := inv.Session.ProjectID

	data := map[string]any{
		"project_id": projectID,
		"project": map[string]any{
			"id": inv.Project.ID, "name": inv.Project.Name,
			"description": clipText(inv.Project.Description, 1000),
			"status":      inv.Project.Status, "roe_level": inv.Project.RoELevel,
			"created_at": inv.Project.CreatedAt, "updated_at": inv.Project.UpdatedAt,
		},
	}
	counts := map[string]int64{}

	if sections["assets"] {
		rows, total, err := deps.Store.ListAssets(ctx, storage.AssetFilter{
			ProjectID: projectID, Keyword: keyword, Limit: limit,
		})
		if err != nil {
			return capabilityResult{}, err
		}
		items := make([]map[string]any, 0, len(rows))
		for _, r := range rows {
			items = append(items, map[string]any{
				"id": r.ID, "host": r.Host, "port": r.Port, "type": r.Type,
				"name": r.Name, "value": r.Value, "state": r.State, "risk": r.Risk,
				"tags": r.Tags, "source_task_id": r.SourceTaskID,
				"first_seen_at": r.FirstSeenAt, "last_seen_at": r.LastSeenAt,
			})
		}
		data["assets"] = map[string]any{"items": items, "total": total, "returned": len(items)}
		counts["assets"] = total
	}

	if sections["tasks"] {
		rows, total, err := deps.Store.ListTasks(ctx, storage.TaskFilter{
			ProjectID: projectID, Keyword: keyword, Limit: limit,
		})
		if err != nil {
			return capabilityResult{}, err
		}
		items := make([]map[string]any, 0, len(rows))
		for _, r := range rows {
			items = append(items, map[string]any{
				"id": r.ID, "type": r.Type, "tool": r.Tool, "target": r.Target,
				"status": r.Status, "progress": r.Progress,
				"result_summary": clipText(r.ResultSummary, 800),
				"error":          clipText(r.Error, 800),
				"created_at":     r.CreatedAt, "finished_at": r.FinishedAt,
			})
		}
		data["tasks"] = map[string]any{"items": items, "total": total, "returned": len(items)}
		counts["tasks"] = total
	}

	if sections["findings"] {
		rows, total, err := deps.Store.ListFindings(ctx, projectID, "", "", limit, 0)
		if err != nil {
			return capabilityResult{}, err
		}
		items := make([]map[string]any, 0, len(rows))
		for _, r := range rows {
			items = append(items, map[string]any{
				"id": r.ID, "task_id": r.TaskID, "finding_type": r.FindingType,
				"value": clipText(r.Value, 500), "source_target": r.SourceTarget,
				"ingest_state": r.IngestState, "found_at": r.FoundAt,
			})
		}
		data["findings"] = map[string]any{"items": items, "total": total, "returned": len(items)}
		counts["findings"] = total
	}

	if sections["vulns"] {
		rows, total, err := deps.Store.ListVulns(ctx, projectID, "", "", keyword, limit, 0)
		if err != nil {
			return capabilityResult{}, err
		}
		items := make([]map[string]any, 0, len(rows))
		for _, r := range rows {
			items = append(items, map[string]any{
				"id": r.ID, "title": r.Title, "vuln_type": r.VulnType,
				"severity": r.Severity, "status": r.Status, "cve_id": r.CveID,
				"affected_asset": r.AffectedAsset,
				"description":    clipText(r.Description, 1200),
				"source":         r.Source, "task_id": r.TaskID, "poc_id": r.PocID,
				"found_at": r.FoundAt, "created_at": r.CreatedAt, "updated_at": r.UpdatedAt,
			})
		}
		data["vulns"] = map[string]any{"items": items, "total": total, "returned": len(items)}
		counts["vulns"] = total
	}

	if sections["reports"] {
		rows, total, err := deps.Store.ListReportsByProject(ctx, projectID, int64(limit), 0)
		if err != nil {
			return capabilityResult{}, status.Internal("读取报告台账失败: %v", err)
		}
		items := make([]map[string]any, 0, len(rows))
		for _, r := range rows {
			items = append(items, map[string]any{
				"id": r.ID, "title": r.Title, "format": r.Format,
				"created_at": r.CreatedAt, "chain_seq": r.ChainSeq,
			})
		}
		data["reports"] = map[string]any{"items": items, "total": total, "returned": len(items)}
		counts["reports"] = total
	}

	if security, err := deps.Store.SecurityCounts(ctx, projectID); err == nil {
		data["totals"] = map[string]any{
			"assets": security.Assets, "vulns": security.Vulns,
			"high_risk_vulns": security.Critics + security.High,
		}
	}

	summary := fmt.Sprintf("已读取项目「%s」：资产 %d 条、任务 %d 条、发现 %d 条、漏洞 %d 条、报告 %d 条",
		inv.Project.Name, counts["assets"], counts["tasks"], counts["findings"],
		counts["vulns"], counts["reports"])
	return capabilityResult{
		Status:  "succeeded",
		Summary: summary,
		Data:    data,
	}, nil
}

func normalizeProjectSections(in []string) map[string]bool {
	all := map[string]bool{
		"project": true, "assets": true, "tasks": true,
		"findings": true, "vulns": true, "reports": true,
	}
	if len(in) == 0 {
		return all
	}
	out := map[string]bool{}
	for _, s := range in {
		s = strings.ToLower(strings.TrimSpace(s))
		if all[s] {
			out[s] = true
		}
	}
	if len(out) == 0 {
		return all
	}
	return out
}
