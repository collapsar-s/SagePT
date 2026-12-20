package projectscope

// Service classification is explicit. Unknown services and unknown methods are
// rejected by the interceptor; mixed services keep explicit method overrides.
var serviceClasses = map[string]MethodClass{
	"/core.v1.AIService":            ClassProject,
	"/core.v1.AgentService":         ClassProject,
	"/core.v1.AssetService":         ClassProject,
	"/core.v1.AuditService":         ClassProject,
	"/core.v1.DashboardService":     ClassProject,
	"/core.v1.EventService":         ClassProject,
	"/core.v1.ExecutionPlanService": ClassProject,
	"/core.v1.KnowledgeService":     ClassProject,
	"/core.v1.McpService":           ClassPlatform,
	"/core.v1.PlanService":          ClassProject,
	"/core.v1.PocService":           ClassPlatform,
	"/core.v1.ProjectService":       ClassPlatform,
	"/core.v1.ReportService":        ClassProject,
	"/core.v1.SkillService":         ClassProject,
	"/core.v1.SystemService":        ClassPlatform,
	"/core.v1.TaskService":          ClassProject,
	"/core.v1.ToolService":          ClassPlatform,
	"/core.v1.VulnService":          ClassProject,
	"/core.v1.WorkflowService":      ClassProject,
}

var methodOverrides = map[string]MethodClass{
	// Payload data is a platform catalog, not project business data.
	"/core.v1.KnowledgeService/ListPayloadCategories": ClassPlatform,
	"/core.v1.KnowledgeService/ListPayloadItems":      ClassPlatform,
	"/core.v1.KnowledgeService/GetPayloadDetail":      ClassPlatform,
	"/core.v1.KnowledgeService/ImportPayloadData":     ClassPlatform,

	// P4: platform knowledge management and the minimal quarantine disposal
	// entry are explicit platform methods (never require an opened project).
	"/core.v1.KnowledgeService/ListPlatformKnowledge": ClassPlatform,
	"/core.v1.KnowledgeService/SavePlatformKnowledgeDraft": ClassPlatform,
	"/core.v1.KnowledgeService/PublishPlatformKnowledge": ClassPlatform,
	"/core.v1.KnowledgeService/WithdrawPlatformKnowledgeVersion": ClassPlatform,
	"/core.v1.KnowledgeService/DeletePlatformKnowledgeVersion": ClassPlatform,
	"/core.v1.KnowledgeService/GetPlatformKnowledgeVersion": ClassPlatform,
	"/core.v1.KnowledgeService/RebuildPlatformKnowledgeIndex": ClassPlatform,
	"/core.v1.KnowledgeService/ListQuarantineItems": ClassPlatform,
	"/core.v1.KnowledgeService/GetQuarantineItem": ClassPlatform,
	"/core.v1.KnowledgeService/DisposeQuarantineItem": ClassPlatform,
	"/core.v1.KnowledgeService/GetIsolationStatus": ClassPlatform,

	// Semantic model files and the shared vector store are platform
	// infrastructure. These maintenance operations never select project data.
	"/core.v1.KnowledgeService/PlaceVectorModel":    ClassPlatform,
	"/core.v1.KnowledgeService/DownloadVectorModel": ClassPlatform,
	"/core.v1.KnowledgeService/DeleteVectorModel":   ClassPlatform,

	// Importing embedded preset skills populates the platform catalog. User
	// project skills still go through the project-classified SkillService methods.
	"/core.v1.SkillService/ImportPresetSkills": ClassPlatform,

	// Binding is an explicit project action; the rest of McpService remains
	// platform-only configuration.
	"/core.v1.McpService/BindMcpToCurrentProject":     ClassProject,
	"/core.v1.McpService/UnbindMcpFromCurrentProject": ClassProject,
}

// ClassifyMethod returns the fail-closed classification for a full gRPC method
// name, such as "/core.v1.TaskService/CreateTask".
func ClassifyMethod(fullMethod string) (MethodClass, bool) {
	if class, ok := methodOverrides[fullMethod]; ok {
		return class, true
	}
	service := fullMethod
	for index := len(fullMethod) - 1; index >= 0; index-- {
		if fullMethod[index] == '/' {
			service = fullMethod[:index]
			break
		}
	}
	class, ok := serviceClasses[service]
	return class, ok
}

// methodOverrides 是混合服务中明确划归平台的例外（Payload 目录、预置技能
// 导入、平台知识管理、向量模型维护）。它们不受服务级停用名单影响；否则
// 平台目录查询会被连同项目业务接口一起误封。
func isMethodOverride(fullMethod string) bool {
	_, ok := methodOverrides[fullMethod]
	return ok
}

var p1UnavailableServices = map[string]bool{
	// P4 restored KnowledgeService only after scoped domain model, scoped FTS,
	// core-validated vector candidates and AI citation recording were wired.
	"/core.v1.PlanService": true,
	"/core.v1.PocService":  true,
}

var p1UnavailableMethods = map[string]bool{
	// Operational logs may contain task targets/results copied from project
	// work. P1 closes content inspection until logs are provably scope-filtered.
	"/core.v1.SystemService/ListLogFiles": true,
	"/core.v1.SystemService/QueryLogs":    true,
}

// P1MethodAvailable reports whether a public method is available in the final
// P5 surface. Unadapted domains remain explicitly unavailable instead of
// falling back to legacy global queries. Names are kept for existing P1-P4
// callers/tests; the table is the single availability source for Go.
func P1MethodAvailable(fullMethod string) bool {
	if _, ok := ClassifyMethod(fullMethod); !ok {
		return false
	}
	if p1UnavailableMethods[fullMethod] {
		return false
	}
	if isMethodOverride(fullMethod) {
		return true
	}
	service := fullMethod
	for index := len(fullMethod) - 1; index >= 0; index-- {
		if fullMethod[index] == '/' {
			service = fullMethod[:index]
			break
		}
	}
	return !p1UnavailableServices[service]
}
