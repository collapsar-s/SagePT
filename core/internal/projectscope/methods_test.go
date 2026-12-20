package projectscope_test

import (
	"testing"

	_ "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/projectscope"
	"google.golang.org/protobuf/reflect/protoreflect"
	"google.golang.org/protobuf/reflect/protoregistry"
)

func TestEveryGRPCMethodHasAnExplicitClass(t *testing.T) {
	checked := 0
	protoregistry.GlobalFiles.RangeFiles(func(file protoreflect.FileDescriptor) bool {
		if file.Package() != "core.v1" {
			return true
		}
		services := file.Services()
		for index := 0; index < services.Len(); index++ {
			service := services.Get(index)
			methods := service.Methods()
			for methodIndex := 0; methodIndex < methods.Len(); methodIndex++ {
				fullMethod := "/" + string(service.FullName()) + "/" +
					string(methods.Get(methodIndex).Name())
				if _, ok := projectscope.ClassifyMethod(fullMethod); !ok {
					t.Errorf("gRPC 方法未登记访问类别: %s", fullMethod)
				}
				checked++
			}
		}
		return true
	})
	if checked < 100 {
		t.Fatalf("只检查到 %d 个 gRPC 方法，proto 描述符可能未加载", checked)
	}
	if _, ok := projectscope.ClassifyMethod("/core.v1.UnknownService/Call"); ok {
		t.Fatal("未知服务必须 fail-closed")
	}
}

func TestP1ClosesLegacyBypassMethods(t *testing.T) {
	unavailable := []string{
		"/core.v1.PlanService/ListPlans",
		"/core.v1.PocService/ListPocs",
		"/core.v1.SystemService/QueryLogs",
		"/core.v1.SystemService/ListLogFiles",
	}
	for _, method := range unavailable {
		if projectscope.P1MethodAvailable(method) {
			t.Errorf("P1 尚未完成项目化授权的旧入口必须关闭: %s", method)
		}
	}
	// P4 在作用域模型、FTS、向量候选校验与引用记录全部接通后统一恢复了
	// 项目作用域知识能力；平台管理/待归类入口必须明确分类为平台方法。
	for _, method := range []string{
		"/core.v1.KnowledgeService/ListKnowledgeDocs",
		"/core.v1.KnowledgeService/SearchKnowledge",
		"/core.v1.KnowledgeService/HybridSearchKnowledge",
		"/core.v1.KnowledgeService/RebuildVectorIndex",
		"/core.v1.KnowledgeService/SetKnowledgeSelection",
		"/core.v1.KnowledgeService/PublishProjectKnowledge",
	} {
		if !projectscope.P1MethodAvailable(method) {
			t.Errorf("P4 已接线的项目知识入口必须恢复: %s", method)
		}
		class, ok := projectscope.ClassifyMethod(method)
		if !ok || class != projectscope.ClassProject {
			t.Errorf("项目知识方法必须按项目分类: %s => %s", method, class)
		}
	}
	for _, method := range []string{
		"/core.v1.AIService/Chat",
		"/core.v1.AIService/GetAICapabilityContext",
		"/core.v1.AgentService/RunAgent",
		"/core.v1.WorkflowService/RunWorkflow",
		"/core.v1.SkillService/ListSkills",
	} {
		if !projectscope.P1MethodAvailable(method) {
			t.Errorf("P3 已接线项目化授权的入口必须恢复: %s", method)
		}
	}
	for _, method := range []string{
		"/core.v1.McpService/BindMcpToCurrentProject",
		"/core.v1.McpService/UnbindMcpFromCurrentProject",
	} {
		class, ok := projectscope.ClassifyMethod(method)
		if !ok || class != projectscope.ClassProject {
			t.Errorf("MCP 项目绑定必须按项目方法分类: %s => %s", method, class)
		}
	}
}

func TestP1KeepsExplicitPlatformCatalogsAvailable(t *testing.T) {
	available := []string{
		"/core.v1.KnowledgeService/ListPayloadCategories",
		"/core.v1.KnowledgeService/ListPayloadItems",
		"/core.v1.KnowledgeService/GetPayloadDetail",
		"/core.v1.KnowledgeService/ImportPayloadData",
		"/core.v1.KnowledgeService/ListPlatformKnowledge",
		"/core.v1.KnowledgeService/SavePlatformKnowledgeDraft",
		"/core.v1.KnowledgeService/PublishPlatformKnowledge",
		"/core.v1.KnowledgeService/WithdrawPlatformKnowledgeVersion",
		"/core.v1.KnowledgeService/DeletePlatformKnowledgeVersion",
		"/core.v1.KnowledgeService/ListQuarantineItems",
		"/core.v1.KnowledgeService/GetQuarantineItem",
		"/core.v1.KnowledgeService/DisposeQuarantineItem",
		"/core.v1.KnowledgeService/GetIsolationStatus",
		"/core.v1.SkillService/ImportPresetSkills",
		"/core.v1.KnowledgeService/PlaceVectorModel",
		"/core.v1.KnowledgeService/DownloadVectorModel",
		"/core.v1.KnowledgeService/DeleteVectorModel",
	}
	for _, method := range available {
		if !projectscope.P1MethodAvailable(method) {
			t.Errorf("显式平台方法必须可用: %s", method)
		}
		class, ok := projectscope.ClassifyMethod(method)
		if !ok || class != projectscope.ClassPlatform {
			t.Errorf("显式平台方法分类错误: %s => %s (%t)", method, class, ok)
		}
	}
}
