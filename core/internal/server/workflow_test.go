package server

import (
	"context"
	"testing"
	"time"

	"google.golang.org/grpc"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
)

// 工作流的竖切最短路（服务层）：新建 → 保存（含校验）→ 读回 → 列表。
//
// 这个用例验的是**接线**（服务注册没注册、Status 填没填、JSON 定义过得来过不去、
// 审计写没写）—— 这几件事出错的表现都是"界面上点保存没反应"，包内单测抓不到。

func newWorkflow(t *testing.T, conn *grpc.ClientConn, name string) *pb.Workflow {
	t.Helper()
	resp, err := pb.NewWorkflowServiceClient(conn).CreateWorkflow(context.Background(),
		&pb.CreateWorkflowRequest{Name: name})
	if err != nil {
		t.Fatalf("新建工作流的 RPC 本身失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("新建工作流返回错误 [%s] %s", code, resp.GetStatus().GetMessage())
	}
	return resp.GetWorkflow()
}

func saveWorkflow(t *testing.T, conn *grpc.ClientConn, id, def string, version int32) *pb.SaveWorkflowResponse {
	t.Helper()
	resp, err := pb.NewWorkflowServiceClient(conn).SaveWorkflow(context.Background(),
		&pb.SaveWorkflowRequest{Id: id, Definition: def, Version: version})
	if err != nil {
		t.Fatalf("保存工作流的 RPC 本身失败: %v", err)
	}
	return resp
}

// 一段合法定义：开始 → 工具（内置端口扫描）→ 结束。
const testWorkflowDef = `{"nodes":[
  {"id":"n1","type":"start","title":"开始"},
  {"id":"n2","type":"tool","title":"端口扫描","config":{"tool":"内置 portscan"}},
  {"id":"n3","type":"end","title":"结束"}],
 "edges":[["n1","n2"],["n2","n3"]]}`

func TestWorkflowCreateSaveAndReadBack(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	cli := pb.NewWorkflowServiceClient(conn)

	w := newWorkflow(t, conn, "综合探测")
	if w.GetId() == "" {
		t.Fatal("新建必须返回 id")
	}
	if w.GetStatus() != "draft" {
		t.Fatalf("新建的工作流应是草稿态，实际 %q", w.GetStatus())
	}
	if w.GetNodeCount() != 0 {
		t.Fatalf("新建的是空画布，节点数应为 0，实际 %d", w.GetNodeCount())
	}
	if w.GetRunCount() != 0 || w.GetLastRunAt() != "" {
		t.Fatalf("还没有运行记录，次数/最近执行应为 0 / 空：%d / %q",
			w.GetRunCount(), w.GetLastRunAt())
	}

	// 保存空图也要能过（刚建出来就是空的，保存前当然可以什么都没有）
	empty := saveWorkflow(t, conn, w.GetId(), "{}", w.GetVersion())
	if code := empty.GetStatus().GetCode(); code != "" {
		t.Fatalf("保存空画布应通过，却返回 [%s] %s", code, empty.GetStatus().GetMessage())
	}
	if !empty.GetReport().GetOk() {
		t.Fatalf("空画布的校验结论应 ok=true（只有 warning）: %v", empty.GetReport().GetIssues())
	}

	// 存一张真图
	saved := saveWorkflow(t, conn, w.GetId(), testWorkflowDef, empty.GetWorkflow().GetVersion())
	if code := saved.GetStatus().GetCode(); code != "" {
		t.Fatalf("保存合法定义应通过，却返回 [%s] %s", code, saved.GetStatus().GetMessage())
	}
	if saved.GetWorkflow().GetVersion() <= empty.GetWorkflow().GetVersion() {
		t.Fatalf("每次保存版本号应递增：%d → %d",
			empty.GetWorkflow().GetVersion(), saved.GetWorkflow().GetVersion())
	}
	if saved.GetWorkflow().GetNodeCount() != 3 {
		t.Fatalf("节点数应由核心算好（3），实际 %d", saved.GetWorkflow().GetNodeCount())
	}

	// 读回节点：顺序与定义一致（画布就是按顺序渲染的）
	nodes, err := cli.ListWorkflowNodes(ctx, &pb.ListWorkflowNodesRequest{WorkflowId: w.GetId()})
	if err != nil {
		t.Fatalf("读节点的 RPC 本身失败: %v", err)
	}
	if code := nodes.GetStatus().GetCode(); code != "" {
		t.Fatalf("读节点返回错误 [%s] %s", code, nodes.GetStatus().GetMessage())
	}
	if len(nodes.GetNodes()) != 3 {
		t.Fatalf("应有 3 个节点，实际 %d", len(nodes.GetNodes()))
	}
	for i, want := range []string{"n1", "n2", "n3"} {
		if nodes.GetNodes()[i].GetId() != want {
			t.Fatalf("第 %d 个节点应是 %s，实际 %s", i, want, nodes.GetNodes()[i].GetId())
		}
	}
	if got := nodes.GetNodes()[1].GetConfig(); got != `{"tool":"内置 portscan"}` {
		t.Fatalf("工具节点的 config 没原样带回来：%s", got)
	}
	// 边随节点一起回（真分支 P0-③ 批①）：链图的边无标注，数量与定义一致
	if len(nodes.GetEdges()) != 2 {
		t.Fatalf("链图应有 2 条边，实际 %d", len(nodes.GetEdges()))
	}
	for _, e := range nodes.GetEdges() {
		if e.GetLabel() != "" {
			t.Fatalf("链图的边不该带分支标注：%+v", e)
		}
	}

	// 列表：状态筛选走落库代号，非法代号要如实拒绝（不是静默返回空）
	list, err := cli.ListWorkflows(ctx, &pb.ListWorkflowsRequest{Status: "draft"})
	if err != nil {
		t.Fatalf("列工作流的 RPC 本身失败: %v", err)
	}
	if len(list.GetWorkflows()) != 1 {
		t.Fatalf("草稿态应有 1 条，实际 %d", len(list.GetWorkflows()))
	}
	if list.GetWorkflows()[0].GetNodeCount() != 3 {
		t.Fatalf("列表里的节点数应为 3，实际 %d", list.GetWorkflows()[0].GetNodeCount())
	}
	bad, err := cli.ListWorkflows(ctx, &pb.ListWorkflowsRequest{Status: "已启用"})
	if err != nil {
		t.Fatalf("列工作流的 RPC 本身失败: %v", err)
	}
	if code := bad.GetStatus().GetCode(); code != "INVALID_ARGUMENT" {
		// ⚠️ 界面必须先把「已启用」翻成 enabled 再下推；直接透传中文是个真会发生
		//    的错误（这正是 O-03 那次漏掉的形态），所以这里钉住它会被拒。
		t.Fatalf("状态筛选收的是落库代号，中文显示名应被拒，实际 code=%q", code)
	}

	// 执行记录：这个用例里一次都没跑过，所以**真的是空的**
	// （不是"调了报错"，也不是"接口没实现"——第二批起运行这条路是通的，
	//  见 workflow_run_test.go）
	runs, err := cli.ListWorkflowRuns(ctx, &pb.ListWorkflowRunsRequest{})
	if err != nil {
		t.Fatalf("列执行记录的 RPC 本身失败: %v", err)
	}
	if code := runs.GetStatus().GetCode(); code != "" {
		t.Fatalf("列执行记录返回错误 [%s] %s", code, runs.GetStatus().GetMessage())
	}
	if len(runs.GetRuns()) != 0 {
		t.Fatalf("没跑过就不该有运行记录，实际 %d 条", len(runs.GetRuns()))
	}
}

// 保存前校验必须**真的拦住**，而且**拦下时库里一个字节都不变**。
// 真分支：带「是 / 否」标注的定义存进去，边（含**规范化**的标注）要能读回 ——
// 画布靠它认出"带岔路的图"（这类图在画布上只读，保存会被拦，防拍平）。
// 库里存的标签变体（true/false）读回时折算成「是 / 否」：界面只该见到规范值。
func TestListWorkflowNodesReturnsBranchEdges(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	cli := pb.NewWorkflowServiceClient(conn)

	w := newWorkflow(t, conn, "带岔路的图")
	def := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"内置 portscan"}},
	  {"id":"n3","type":"condition","config":{"expression":"{{n2.output.count}} > 0"}},
	  {"id":"n4","type":"tool","config":{"tool":"内置 portscan"}},
	  {"id":"n5","type":"tool","config":{"tool":"内置 portscan"}},
	  {"id":"n6","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"],["n3","n4","true"],["n3","n5","否"],["n4","n6"],["n5","n6"]]}`
	saved := saveWorkflow(t, conn, w.GetId(), def, w.GetVersion())
	if code := saved.GetStatus().GetCode(); code != "" {
		t.Fatalf("带「是/否」标注的分支图应能保存，却返回 [%s] %s",
			code, saved.GetStatus().GetMessage())
	}

	nodes, err := cli.ListWorkflowNodes(ctx, &pb.ListWorkflowNodesRequest{WorkflowId: w.GetId()})
	if err != nil {
		t.Fatalf("读节点的 RPC 本身失败: %v", err)
	}
	if code := nodes.GetStatus().GetCode(); code != "" {
		t.Fatalf("读节点返回错误 [%s] %s", code, nodes.GetStatus().GetMessage())
	}
	type wantEdge struct{ from, to, label string }
	want := []wantEdge{
		{"n1", "n2", ""}, {"n2", "n3", ""},
		{"n3", "n4", "是"}, // 存的是 "true"，读回必须是规范值「是」
		{"n3", "n5", "否"}, {"n4", "n6", ""}, {"n5", "n6", ""},
	}
	if len(nodes.GetEdges()) != len(want) {
		t.Fatalf("应回 %d 条边，实际 %d", len(want), len(nodes.GetEdges()))
	}
	for i, e := range nodes.GetEdges() {
		if e.GetFrom() != want[i].from || e.GetTo() != want[i].to || e.GetLabel() != want[i].label {
			t.Fatalf("第 %d 条边应为 %+v，实际 %s → %s（label=%q）",
				i, want[i], e.GetFrom(), e.GetTo(), e.GetLabel())
		}
	}
}

func TestWorkflowSaveRejectsBadGraphAndKeepsStoredDefinition(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewWorkflowServiceClient(conn)
	ctx := context.Background()
	w := newWorkflow(t, conn, "坏图用例")

	good := saveWorkflow(t, conn, w.GetId(), testWorkflowDef, w.GetVersion())
	if code := good.GetStatus().GetCode(); code != "" {
		t.Fatalf("先存一张好图：%v", good.GetStatus().GetMessage())
	}
	storedBefore := good.GetWorkflow().GetDefinition()

	cases := []struct {
		name string
		def  string
		code string
	}{
		{"有环", `{"nodes":[{"id":"n1","type":"start"},{"id":"n2","type":"end"}],
		  "edges":[["n1","n2"],["n2","n1"]]}`, "WORKFLOW_CYCLE"},
		{"没登记的节点类型", `{"nodes":[{"id":"n1","type":"foobar"}]}`, "WORKFLOW_INVALID"},
		{"工具没登记", `{"nodes":[{"id":"n1","type":"start"},
		  {"id":"n2","type":"tool","config":{"tool":"没这个工具"}}],"edges":[["n1","n2"]]}`,
			"WORKFLOW_UNKNOWN_TOOL"},
		{"工具节点没选工具", `{"nodes":[{"id":"n1","type":"start"},{"id":"n2","type":"tool"}],
		  "edges":[["n1","n2"]]}`, "WORKFLOW_MISSING_PARAM"},
		{"条件节点没写表达式", `{"nodes":[{"id":"n1","type":"start"},{"id":"n2","type":"condition"}],
		  "edges":[["n1","n2"]]}`, "WORKFLOW_MISSING_PARAM"},
		{"坏 JSON", `{ 这不是 JSON`, "WORKFLOW_INVALID"},
	}
	for _, c := range cases {
		got := saveWorkflow(t, conn, w.GetId(), c.def, good.GetWorkflow().GetVersion())
		if code := got.GetStatus().GetCode(); code == "" {
			t.Fatalf("%s：应被拒绝，却保存成功了", c.name)
		}
		found := false
		for _, issue := range got.GetReport().GetIssues() {
			if issue.GetCode() == c.code && issue.GetLevel() == "error" {
				found = true
			}
		}
		if !found {
			t.Fatalf("%s：校验清单里应有 %s，实际 %v", c.name, c.code, got.GetReport().GetIssues())
		}
		if got.GetReport().GetOk() {
			t.Fatalf("%s：有 error 时 ok 必须是 false", c.name)
		}
	}

	// ★ 关键：被拦下的那几次**一次都没落库** —— 否则"拒绝"只是嘴上说说。
	after, err := cli.GetWorkflow(ctx, &pb.GetWorkflowRequest{Id: w.GetId()})
	if err != nil {
		t.Fatalf("读工作流的 RPC 本身失败: %v", err)
	}
	if after.GetWorkflow().GetDefinition() != storedBefore {
		t.Fatalf("校验没通过的保存不该动库里的定义\n前：%s\n后：%s",
			storedBefore, after.GetWorkflow().GetDefinition())
	}
	if after.GetWorkflow().GetVersion() != good.GetWorkflow().GetVersion() {
		t.Fatalf("校验没通过时版本号不该变：%d → %d",
			good.GetWorkflow().GetVersion(), after.GetWorkflow().GetVersion())
	}
}

// 两个窗口同时改同一张图：后到的必须**报冲突**，不许静默覆盖。
func TestWorkflowSaveDetectsVersionConflict(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	w := newWorkflow(t, conn, "并发用例")

	first := saveWorkflow(t, conn, w.GetId(), testWorkflowDef, w.GetVersion())
	if code := first.GetStatus().GetCode(); code != "" {
		t.Fatalf("第一次保存应成功：%v", first.GetStatus().GetMessage())
	}
	// 拿**过期的版本号**再存一次（模拟另一个窗口）
	second := saveWorkflow(t, conn, w.GetId(), testWorkflowDef, w.GetVersion())
	if code := second.GetStatus().GetCode(); code != "CONFLICT" {
		t.Fatalf("版本过期应报 CONFLICT，实际 code=%q msg=%s",
			code, second.GetStatus().GetMessage())
	}
}

// 本批不支持把工作流绑到项目上：**直接拒绝**，不"忽略"（忽略会让人以为绑成功了）。
func TestWorkflowCreateRejectsProjectBinding(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	resp, err := pb.NewWorkflowServiceClient(conn).CreateWorkflow(context.Background(),
		&pb.CreateWorkflowRequest{Name: "绑项目", ProjectId: "p-123"})
	if err != nil {
		t.Fatalf("RPC 本身失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "INVALID_ARGUMENT" {
		t.Fatalf("应拒绝绑项目，实际 code=%q", code)
	}
}

// 写入必须留痕：审计链上要能查到这次新建 / 保存。
func TestWorkflowWritesLeaveAuditTrail(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	before, err := h.auditLg.Count(context.Background())
	if err != nil {
		t.Fatalf("读审计条数失败: %v", err)
	}

	w := newWorkflow(t, conn, "留痕用例")
	saveWorkflow(t, conn, w.GetId(), testWorkflowDef, w.GetVersion())

	// 审计是排队异步写的，给它一点时间（不做无限等待：超时即判失败）。
	deadline := time.Now().Add(3 * time.Second)
	var after int64
	for time.Now().Before(deadline) {
		after, err = h.auditLg.Count(context.Background())
		if err == nil && after >= before+2 {
			return
		}
		time.Sleep(50 * time.Millisecond)
	}
	t.Fatalf("新建 + 保存应各写一条审计（至少 +2），实际 %d → %d", before, after)
}
