// tools_builtin_test.go —— 内置工具只读接口的服务端测试（2026-09-20）。
//
// 对应【通俗效果描述】：
//   - 「工具与集成 → 内置工具」这一页不再是空的，能看到平台真正自带的能力；
//   - 每条能力能看出**类别**与**风险级别**，高风险动作一眼可辨；
//   - 核心给不出的属性（版本 / 路径 / 调用次数…）**不会被编出来**。
package server

import (
	"context"
	"strings"
	"testing"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
)

func TestListBuiltinToolsReturnsRealRegistry(t *testing.T) {
	h := newHarness(t)
	tc := toolClient(t, h)

	resp, err := tc.ListBuiltinTools(context.Background(), &pb.ListBuiltinToolsRequest{})
	if err != nil {
		t.Fatal(err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("内置工具列表应正常返回，实际 [%s] %s", code, resp.GetStatus().GetMessage())
	}
	if len(resp.GetTools()) == 0 {
		t.Fatal("内置工具列表不该为空：核心注册表里登记着平台的探测能力")
	}
	for _, tl := range resp.GetTools() {
		switch {
		case tl.GetName() == "" || tl.GetDisplayName() == "":
			t.Errorf("有内置工具缺少代号或显示名：%+v", tl)
		case tl.GetKind() == "":
			t.Errorf("%s 缺少类别（执行器无法调度）", tl.GetName())
		case tl.GetRiskLevel() == "":
			t.Errorf("%s 缺少风险级别（界面无法提示风险）", tl.GetName())
		case tl.GetDescription() == "":
			t.Errorf("%s 缺少说明", tl.GetName())
		case tl.GetImpact() == "":
			t.Errorf("%s 缺少影响面描述（使用者看不到它对目标做什么）", tl.GetName())
		}
	}
}

// TestListBuiltinToolsReportsFullPortRisk 断言"全端口"这个高风险标记**真的传出来了**。
//
// 它是界面上唯一能让人看出"这个动作会很响"的字段。传丢了不会报错，
// 只会让使用者以为它和普通端口扫描一样轻 —— 这是安全语义上的静默降级。
func TestListBuiltinToolsReportsFullPortRisk(t *testing.T) {
	h := newHarness(t)
	tc := toolClient(t, h)

	resp, err := tc.ListBuiltinTools(context.Background(), &pb.ListBuiltinToolsRequest{})
	if err != nil {
		t.Fatal(err)
	}
	var full, destructive int
	for _, tl := range resp.GetTools() {
		if tl.GetFullPorts() {
			full++
			if tl.GetRiskLevel() != "destructive" {
				t.Errorf("%s 标了全端口，风险级别却是 %q（应为 destructive）",
					tl.GetName(), tl.GetRiskLevel())
			}
		}
		if tl.GetRiskLevel() == "destructive" {
			destructive++
		}
	}
	if full == 0 || destructive == 0 {
		t.Fatalf("登记表里应有全端口的高风险工具，实际 full_ports=%d destructive=%d",
			full, destructive)
	}
}

// TestBuiltinToolServiceHasNoWriteRPC 断言内置工具**没有**写接口可走。
//
// 这不是"暂时没做"，是有意为之：内置工具编译进核心，给"启用 / 禁用"开关会引出
// 一串"禁用了还跑不跑"的语义问题 —— 那是**未定的产品问题**。
// 所以本组只有一个读接口。这条盯的是"哪天有人顺手加了个写接口"：
// 加之前得先有产品裁定，不能靠代码悄悄把口子开了。
func TestBuiltinToolServiceHasNoWriteRPC(t *testing.T) {
	var builtinRpcs []string
	for _, m := range pb.ToolService_ServiceDesc.Methods {
		if strings.Contains(m.MethodName, "Builtin") {
			builtinRpcs = append(builtinRpcs, m.MethodName)
		}
	}
	if len(builtinRpcs) != 1 || builtinRpcs[0] != "ListBuiltinTools" {
		t.Fatalf("内置工具相关 rpc 应只有 ListBuiltinTools 一个（只读），实际 %v", builtinRpcs)
	}
}
