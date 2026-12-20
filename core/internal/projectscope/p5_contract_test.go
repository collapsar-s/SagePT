package projectscope_test

import (
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"testing"

	_ "github.com/sagept/sagept/core/gen/proto/core/v1"
	"google.golang.org/protobuf/reflect/protoreflect"
	"google.golang.org/protobuf/reflect/protoregistry"
)

func p5Message(t *testing.T, name string) protoreflect.MessageDescriptor {
	t.Helper()
	desc, err := protoregistry.GlobalFiles.FindDescriptorByName(protoreflect.FullName(name))
	if err != nil {
		t.Fatalf("消息描述符不存在: %s (%v)", name, err)
	}
	msg, ok := desc.(protoreflect.MessageDescriptor)
	if !ok {
		t.Fatalf("%s 不是消息描述符", name)
	}
	return msg
}

// TestP5RemovedGlobalBusinessContractIsGoneFromGoDescriptors 验证 P5 删除的
// 全局业务聚合 RPC/消息已经从 Go 生成物（公开契约）中整体退出，而不是只留下
// 返回"未实现"的壳。
func TestP5RemovedGlobalBusinessContractIsGoneFromGoDescriptors(t *testing.T) {
	svc, err := protoregistry.GlobalFiles.FindDescriptorByName("core.v1.DashboardService")
	if err != nil {
		t.Fatalf("DashboardService 描述符缺失: %v", err)
	}
	service, ok := svc.(protoreflect.ServiceDescriptor)
	if !ok {
		t.Fatal("DashboardService 不是服务描述符")
	}
	for _, removed := range []string{"GetGlobalStats", "GetDashboardTrend"} {
		if service.Methods().ByName(protoreflect.Name(removed)) != nil {
			t.Errorf("全局业务聚合 RPC 必须从公开契约移除: %s", removed)
		}
	}
	if service.Methods().ByName("GetProjectStats") == nil {
		t.Fatal("项目作用域统计 GetProjectStats 必须保留")
	}
	for _, removed := range []string{
		"core.v1.GetGlobalStatsRequest",
		"core.v1.GetGlobalStatsResponse",
		"core.v1.GetDashboardTrendRequest",
		"core.v1.GetDashboardTrendResponse",
		"core.v1.TrendDay",
		"core.v1.ProjectStats",
	} {
		if _, err := protoregistry.GlobalFiles.FindDescriptorByName(protoreflect.FullName(removed)); err == nil {
			t.Errorf("全局业务统计/趋势消息必须从公开契约移除: %s", removed)
		}
	}
}

// TestP5BusinessRequestProjectSelectorsAreGone 验证项目业务请求里不再有
// "所属项目选择器"（project_id 空 = 全部项目）。
func TestP5BusinessRequestProjectSelectorsAreGone(t *testing.T) {
	requests := []string{
		"core.v1.CreateTaskRequest",
		"core.v1.ListTasksRequest",
		"core.v1.WatchTasksRequest",
		"core.v1.ListScanResultsRequest",
		"core.v1.ListFindingsRequest",
		"core.v1.CreateAuthorizationBaselineRequest",
		"core.v1.GetAuthorizationBaselineRequest",
		"core.v1.ListApprovalRequestsRequest",
		"core.v1.ListAssetsRequest",
		"core.v1.ListAssetChangesRequest",
		"core.v1.ListAssetRelationsRequest",
		"core.v1.ListVulnsRequest",
		"core.v1.CreateVulnRequest",
		"core.v1.GenerateReportRequest",
		"core.v1.ListReportsRequest",
		"core.v1.CreateExecutionPlanRequest",
		"core.v1.ListExecutionPlansRequest",
		"core.v1.CreateWorkflowRequest",
		"core.v1.RunWorkflowRequest",
		"core.v1.RunAgentRequest",
		"core.v1.CreateAISessionRequest",
		"core.v1.ListAISessionsRequest",
		"core.v1.UpsertKnowledgeDocRequest",
		"core.v1.UpsertPlanRequest",
		"core.v1.SubscribeEventsRequest",
		"core.v1.QueryAuditLogRequest",
		"core.v1.GetProjectStatsRequest",
	}
	for _, name := range requests {
		msg := p5Message(t, name)
		if field := msg.Fields().ByName("project_id"); field != nil {
			t.Errorf("项目业务请求不得再提供 project_id 选择器: %s.project_id", name)
		}
	}
	project := p5Message(t, "core.v1.Project")
	for _, removed := range []string{"asset_count", "vuln_count", "high_risk_vuln_count"} {
		if project.Fields().ByName(protoreflect.Name(removed)) != nil {
			t.Errorf("平台项目目录不得再返回业务数量字段: Project.%s", removed)
		}
	}
}

// TestP5LegitimateProjectIDFieldsAreKept 验证合法例外仍在：作用域签发/续租、
// 平台待归类处置选目标项目、响应归属与 MCP 绑定。
func TestP5LegitimateProjectIDFieldsAreKept(t *testing.T) {
	for _, name := range []string{
		"core.v1.OpenProjectScopeRequest",
		"core.v1.ProjectScope",
		"core.v1.DisposeQuarantineItemRequest",
		"core.v1.Task",
		"core.v1.Vuln",
		"core.v1.Asset",
		"core.v1.AISession",
		"core.v1.AuditRecord",
		"core.v1.Event",
		"core.v1.McpProjectBinding",
		"core.v1.ReportRecord",
		"core.v1.WorkflowRun",
		"core.v1.ScheduledPlan",
		"core.v1.ExecutionPlan",
	} {
		msg := p5Message(t, name)
		if msg.Fields().ByName("project_id") == nil {
			t.Errorf("合法 project_id 字段不得被清理误删: %s.project_id", name)
		}
	}
}

type p5ScanRule struct {
	name string
	// literal 子串匹配；当 notFollowedBy 非空时要求其后不是该后缀。
	literal      string
	notFollowedBy string
	// appliesTo: "go"（含 proto 与 Go 生成物）或 "py"（含 Python 生成物）
	appliesTo string
}

// TestP5StaticScanHasNoLegacyBypassInProductionCode 只扫描正式生产代码、
// proto 与生成物（不扫测试、迁移、archive 文档与测试夹具）。规则显式列出，
// 防止旧旁路被再次接线。
func TestP5StaticScanHasNoLegacyBypassInProductionCode(t *testing.T) {
	rules := []p5ScanRule{
		{name: "旧全局项目哨兵", literal: "ALL_PROJECTS", appliesTo: "both"},
		{name: "旧全局业务统计", literal: "GetGlobalStats", appliesTo: "both"},
		{name: "旧全局业务趋势", literal: "GetDashboardTrend", appliesTo: "both"},
		{name: "旧单一全局向量集合", literal: "kb_chunks", appliesTo: "both"},
		{name: "旧无作用域切片入口", literal: "knowledge.chunks", appliesTo: "both"},
		{name: "旧无作用域向量上报", literal: "knowledge.vector_report", appliesTo: "both"},
		{name: "旧无作用域混合检索入口", literal: "\"rag.search\"", appliesTo: "both"},
		{name: "旧全局向量重建入口", literal: "\"vector.rebuild\"", appliesTo: "both"},
		{name: "旧全局向量对账入口", literal: "\"vector.reconcile\"", appliesTo: "both"},
		{name: "MCP 按名称解析项目", literal: "resolveProjectArg", appliesTo: "go"},
		{name: "旧跨项目业务统计", literal: "ProjectDataCounts", appliesTo: "go"},
		{name: "旧项目目录业务计数", literal: "CountProjectsByStatus", appliesTo: "go"},
		{name: "旧请求 project_id 兼容校验", literal: "enforceRequestProject", appliesTo: "go"},
		{name: "旧请求 project_id 取值", literal: "requestProjectID", appliesTo: "go"},
		{name: "旧无作用域知识检索", literal: "aiKnowledgeSearch", appliesTo: "go"},
		{name: "旧全局向量状态重置", literal: "ResetVectorStates(", appliesTo: "go"},
		{name: "旧全局向量集合登记删除", literal: "DeleteVectorCollectionInfo(", appliesTo: "go"},
		{name: "旧全局向量集合登记", literal: "UpsertVectorCollectionInfo(", appliesTo: "go"},
		{name: "旧全局待向量文档查询", literal: "ListKnowledgeDocsPendingVector(", appliesTo: "go"},
		{name: "旧全局知识文档 id 查询", literal: "ListKnowledgeDocIDs(", appliesTo: "go"},
		{name: "旧全局向量集合常量", literal: "KnowledgeVectorCollection", notFollowedBy: "For", appliesTo: "go"},
		{name: "MCP project 参数兼容分支", literal: "case \"project\":", appliesTo: "mcp"},
		{name: "Python 项目名反查", literal: "_resolve_project_id", appliesTo: "py"},
		{name: "Python 请求项目选择器", literal: "_scope_project_id", appliesTo: "py"},
		{name: "旧全库向量索引器", literal: "VectorIndexer", appliesTo: "py"},
		{name: "旧无作用域知识检索函数", literal: "search_knowledge", appliesTo: "py"},
	}

	root := filepath.Join("..", "..", "..")
	scanned := 0
	var violations []string
	add := func(path, rule, line string) {
		violations = append(violations, path+": ["+rule+"] "+strings.TrimSpace(line))
	}

	scanFile := func(path string) {
		raw, err := os.ReadFile(path)
		if err != nil {
			t.Fatalf("读取扫描文件失败 %s: %v", path, err)
		}
		scanned++
		content := string(raw)
		lines := strings.Split(content, "\n")
		for _, rule := range rules {
			switch rule.appliesTo {
			case "both":
			case "go":
				if !(strings.HasSuffix(path, ".go") || strings.HasSuffix(path, ".proto")) {
					continue
				}
			case "py":
				if !strings.HasSuffix(path, ".py") {
					continue
				}
			case "mcp":
				if !strings.HasSuffix(path, filepath.Join("internal", "mcp", "args.go")) {
					continue
				}
			}
			for i, line := range lines {
				idx := strings.Index(line, rule.literal)
				if idx < 0 {
					continue
				}
				if rule.notFollowedBy != "" {
					rest := line[idx+len(rule.literal):]
					if strings.HasPrefix(rest, rule.notFollowedBy) {
						continue
					}
				}
				add(path, rule.name, line)
				_ = i
			}
		}
	}

	walk := func(base string, include func(path string, d fs.DirEntry) bool) {
		basePath := filepath.Join(root, base)
		if _, err := os.Stat(basePath); err != nil {
			return
		}
		_ = filepath.WalkDir(basePath, func(path string, d fs.DirEntry, err error) error {
			if err != nil {
				return nil
			}
			name := d.Name()
			if d.IsDir() {
				switch name {
				case "__pycache__", "testdata", "node_modules", ".git", "tests":
					return filepath.SkipDir
				}
				return nil
			}
			if strings.HasSuffix(name, "_test.go") || strings.HasSuffix(name, "_test.py") ||
				strings.HasSuffix(name, ".pyc") || strings.HasSuffix(name, ".md") {
				return nil
			}
			if include(path, d) {
				scanFile(path)
			}
			return nil
		})
	}

	// 正式 Go 生产代码 + Go 生成物
	walk("core", func(path string, _ fs.DirEntry) bool { return strings.HasSuffix(path, ".go") })
	// proto 契约
	walk("proto", func(path string, _ fs.DirEntry) bool { return strings.HasSuffix(path, ".proto") })
	// Python AI 层 + 桌面端（含 Python 生成物）
	walk("ai", func(path string, _ fs.DirEntry) bool { return strings.HasSuffix(path, ".py") })
	walk("app", func(path string, _ fs.DirEntry) bool { return strings.HasSuffix(path, ".py") })

	if scanned < 200 {
		t.Fatalf("静态扫描覆盖文件过少（%d），路径可能不对", scanned)
	}
	if len(violations) > 0 {
		t.Fatalf("正式生产代码/proto/生成物仍存在旧旁路引用（%d 处）:\n%s",
			len(violations), strings.Join(violations, "\n"))
	}
}

// TestP5CLIHasNoProjectFlag 验证 sageptctl 不再定义 --project 一类的持久/选择
// 型项目参数，只保留 -open-project 短生命周期作用域。
func TestP5CLIHasNoProjectFlag(t *testing.T) {
	path := filepath.Join("..", "..", "cmd", "sageptctl", "main.go")
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("读取 sageptctl 失败: %v", err)
	}
	content := string(raw)
	for _, banned := range []string{
		`flag.String("project"`,
		`flag.String("project-id"`,
		`flag.String("project_id"`,
		`flag.String("project-name"`,
	} {
		if strings.Contains(content, banned) {
			t.Errorf("sageptctl 不得再定义项目选择参数: %s", banned)
		}
	}
	if !strings.Contains(content, `"open-project"`) {
		t.Error("sageptctl 业务命令必须保留 -open-project 显式短生命周期作用域")
	}
}
