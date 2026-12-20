package server

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"net"
	"strings"
	"testing"
	"time"

	"google.golang.org/grpc"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	appstatus "github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

// ============================================================================
// 工作流运行的服务层测试（第二批）
//
// 这一层要验的**不是引擎会不会算**（那是 `internal/workflow` 的包内单测），
// 而是**接线**：
//
//	· 运行真的落到库里（状态、进度、逐节点痕迹）
//	· 工具节点真的走"建任务 → 执行器"这条路（任务中心能看到它，产出从库里读回）
//	· 坏图**不建运行记录**（不许在库里留一条注定跑不动的记录）
//	· 取消不能假装成功（已经跑完的、不在本进程里的，都要如实说）
//
// ⚠️ 这里用**真执行器 + 真回环端口**：打桩只能证明"我们想接的那根线没接错"，
// 证明不了"这条路真的通"。这也与端到端脚本的口径一致。
// ============================================================================

// waitRun 轮询等一次运行到终态（**判据在行为上**：不是"函数返回了"）。
func waitRun(t *testing.T, conn *grpc.ClientConn, runID string, timeout time.Duration) *pb.WorkflowRun {
	t.Helper()
	cli := pb.NewWorkflowServiceClient(conn)
	deadline := time.Now().Add(timeout)
	var last *pb.WorkflowRun
	for time.Now().Before(deadline) {
		resp, err := cli.GetWorkflowRun(context.Background(), &pb.GetWorkflowRunRequest{Id: runID})
		if err != nil {
			t.Fatalf("读运行记录的 RPC 本身失败: %v", err)
		}
		if code := resp.GetStatus().GetCode(); code != "" {
			t.Fatalf("读运行记录返回错误 [%s] %s", code, resp.GetStatus().GetMessage())
		}
		last = resp.GetRun()
		switch last.GetStatus() {
		case "succeeded", "failed", "cancelled", "stopped":
			return last
		}
		time.Sleep(80 * time.Millisecond)
	}
	t.Fatalf("运行 %s 在 %s 内没有到终态（最后状态 %q）—— "+
		"不许把运行永远留在「运行中」", runID, timeout, last.GetStatus())
	return nil
}

func runWorkflow(t *testing.T, conn *grpc.ClientConn, req *pb.RunWorkflowRequest) *pb.RunWorkflowResponse {
	t.Helper()
	resp, err := pb.NewWorkflowServiceClient(conn).RunWorkflow(context.Background(), req)
	if err != nil {
		t.Fatalf("运行工作流的 RPC 本身失败: %v", err)
	}
	return resp
}

func enableWorkflowForRun(t *testing.T, conn *grpc.ClientConn, id string) {
	t.Helper()
	resp, err := pb.NewWorkflowServiceClient(conn).UpdateWorkflow(context.Background(),
		&pb.UpdateWorkflowRequest{Id: id, Status: storage.WorkflowStatusEnabled})
	if err != nil || resp.GetStatus().GetCode() != "" {
		t.Fatalf("启用工作流失败: %v / %v", err, resp.GetStatus())
	}
}

// 一条真的会跑出结果的链路：开始 → 端口扫描（节点写了目标）→ 结束。
func toolWorkflowDef(target string, ports []int) string {
	return fmt.Sprintf(`{"nodes":[
	  {"id":"n1","type":"start","title":"开始"},
	  {"id":"n2","type":"tool","title":"端口扫描",
	   "config":{"tool":"内置 portscan","target":%q,"ports":%v}},
	  {"id":"n3","type":"end","title":"结束"}],
	 "edges":[["n1","n2"],["n2","n3"]]}`,
		target, jsonInts(ports))
}

func jsonInts(ports []int) string {
	b, _ := json.Marshal(ports)
	return string(b)
}

// ★ 主用例：一条工作流**真的跑起来**，并且工具节点真的在任务中心留下一条任务。
func TestWorkflowRunExecutesToolNodeForReal(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewWorkflowServiceClient(conn)
	ctx := context.Background()

	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("起回环监听失败: %v", err)
	}
	defer func() { _ = listener.Close() }()
	openPort := listener.Addr().(*net.TCPAddr).Port

	newProject(t, conn, "工作流运行验收项目")
	w := newWorkflow(t, conn, "真跑一条")
	def := toolWorkflowDef("127.0.0.1", []int{openPort})
	saved := saveWorkflow(t, conn, w.GetId(), def, w.GetVersion())
	if code := saved.GetStatus().GetCode(); code != "" {
		t.Fatalf("保存应当通过：%s", saved.GetStatus().GetMessage())
	}
	enableWorkflowForRun(t, conn, w.GetId())

	// ① 运行前**再校验一次**（工具可用性可能变了）——这里顺带钉住"运行入口自己会校验"
	started := runWorkflow(t, conn, &pb.RunWorkflowRequest{
		WorkflowId: w.GetId(),
	})
	if code := started.GetStatus().GetCode(); code != "" {
		t.Fatalf("运行应当被接受，实际 [%s] %s", code, started.GetStatus().GetMessage())
	}
	runID := started.GetRun().GetId()
	if runID == "" {
		t.Fatal("运行必须返回执行编号")
	}
	if started.GetRun().GetTriggerType() != "manual" {
		t.Fatalf("界面点出来的运行应记 manual，实际 %q", started.GetRun().GetTriggerType())
	}

	// ② 等到终态
	final := waitRun(t, conn, runID, 20*time.Second)
	if final.GetStatus() != "succeeded" {
		detail, _ := cli.GetWorkflowRun(ctx, &pb.GetWorkflowRunRequest{Id: runID})
		t.Fatalf("这次运行应当成功，实际 %q（错误=%s）节点=%v",
			final.GetStatus(), detail.GetDetail().GetError(), detail.GetDetail().GetNodes())
	}
	if final.GetSettledNodes() != 3 || final.GetTotalNodes() != 3 {
		t.Fatalf("进度应当是 3/3，实际 %d/%d",
			final.GetSettledNodes(), final.GetTotalNodes())
	}

	// ③ 逐节点痕迹：工具节点要带上它在任务中心留下的那条任务
	detail, err := cli.GetWorkflowRun(ctx, &pb.GetWorkflowRunRequest{Id: runID})
	if err != nil {
		t.Fatalf("读运行明细的 RPC 本身失败: %v", err)
	}
	if code := detail.GetStatus().GetCode(); code != "" {
		t.Fatalf("读运行明细返回错误 [%s] %s", code, detail.GetStatus().GetMessage())
	}
	if len(detail.GetDetail().GetNodes()) != 3 {
		t.Fatalf("应有 3 条节点痕迹，实际 %d", len(detail.GetDetail().GetNodes()))
	}
	if len(detail.GetDetail().GetSteps()) != 3 {
		t.Fatalf("应有 3 条持久步骤，实际 %d", len(detail.GetDetail().GetSteps()))
	}
	var toolNode *pb.WorkflowNodeState
	for _, n := range detail.GetDetail().GetNodes() {
		if n.GetNodeId() == "n2" {
			toolNode = n
		}
	}
	if toolNode == nil || toolNode.GetStatus() != "succeeded" {
		t.Fatalf("工具节点应当成功：%v", toolNode)
	}
	if toolNode.GetTaskId() == "" {
		t.Fatal("工具节点必须留下任务编号（否则「这次运行产生了哪些任务」答不出来）")
	}
	linked := false
	toolStepID := ""
	for _, step := range detail.GetDetail().GetSteps() {
		if step.GetNodeId() == "n2" && step.GetIterationIndex() < 0 {
			toolStepID = step.GetId()
		}
		for _, link := range step.GetTasks() {
			if step.GetNodeId() == "n2" && link.GetTaskId() == toolNode.GetTaskId() &&
				link.GetRelation() == "executed" {
				linked = true
			}
		}
	}
	if !linked {
		t.Fatal("工具步骤必须持久关联本轮实际执行的任务")
	}
	if toolNode.GetDurationMs() < 0 {
		t.Fatalf("耗时不该是负数：%d", toolNode.GetDurationMs())
	}

	// ④ 那条任务真的在任务中心里，且来源是 workflow、目标端口真的扫过
	tasks, err := pb.NewTaskServiceClient(conn).ListTasks(ctx, &pb.ListTasksRequest{
	})
	if err != nil {
		t.Fatalf("列任务的 RPC 本身失败: %v", err)
	}
	found := false
	for _, tk := range tasks.GetTasks() {
		if tk.GetId() != toolNode.GetTaskId() {
			continue
		}
		found = true
		if tk.GetSource() != "workflow" {
			t.Fatalf("工作流产生的任务来源应记 workflow，实际 %q", tk.GetSource())
		}
		if tk.GetTarget() != "127.0.0.1" {
			t.Fatalf("任务目标应当是节点里写的那个，实际 %q", tk.GetTarget())
		}
		origin := tk.GetOrigin()
		if origin == nil || origin.GetChannel() != "workflow" ||
			origin.GetRootRef() != runID || origin.GetParentRef() != "n2" ||
			origin.GetItemRef() == "" || origin.GetItemRef() != toolStepID {
			t.Fatalf("工作流任务来源应精确指向运行/节点/步骤: %+v step=%q",
				origin, toolStepID)
		}
	}
	if !found {
		t.Fatalf("任务中心里找不到工作流产生的那条任务 %s", toolNode.GetTaskId())
	}

	// ⑤ 产出**从库里读回**（不是"截流进程输出"）：开放端口应出现在运行输出里
	if out := detail.GetDetail().GetOutput(); !containsAll(out, "ports", fmt.Sprint(openPort)) {
		t.Fatalf("运行输出里应当有扫到的开放端口 %d：%s", openPort, out)
	}

	// ⑥ 工作流的「执行次数 / 最近执行」现在是真的了（此前恒为 0 / 空）
	after, err := cli.GetWorkflow(ctx, &pb.GetWorkflowRequest{Id: w.GetId()})
	if err != nil {
		t.Fatalf("读工作流的 RPC 本身失败: %v", err)
	}
	if after.GetWorkflow().GetRunCount() != 1 || after.GetWorkflow().GetLastRunAt() == "" {
		t.Fatalf("跑过一次后：次数应为 1、最近执行应非空，实际 %d / %q",
			after.GetWorkflow().GetRunCount(), after.GetWorkflow().GetLastRunAt())
	}
}

// 条件不成立 → 下游整支 skipped，而**运行本身是成功的**。
func TestWorkflowRunConditionFalseSkipsDownstream(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewWorkflowServiceClient(conn)
	ctx := context.Background()
	newProject(t, conn, "条件用例项目")

	// 一个刻意扫不到东西的目标端口（回环上没人监听的那个端口）
	deadPort := 1
	def := fmt.Sprintf(`{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"内置 portscan","target":"127.0.0.1","ports":[%d]}},
	  {"id":"n3","type":"condition","config":{"expression":"{{n2.output.count}} > 0"}},
	  {"id":"n4","type":"tool","config":{"tool":"内置 portscan","target":"127.0.0.1","ports":[%d]}},
	  {"id":"n5","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"],["n3","n4"],["n4","n5"]]}`, deadPort, deadPort)

	w := newWorkflow(t, conn, "条件不成立")
	saved := saveWorkflow(t, conn, w.GetId(), def, w.GetVersion())
	if code := saved.GetStatus().GetCode(); code != "" {
		t.Fatalf("保存应当通过：%s", saved.GetStatus().GetMessage())
	}
	enableWorkflowForRun(t, conn, w.GetId())
	started := runWorkflow(t, conn, &pb.RunWorkflowRequest{WorkflowId: w.GetId()})
	if code := started.GetStatus().GetCode(); code != "" {
		t.Fatalf("运行应当被接受，实际 %s", started.GetStatus().GetMessage())
	}

	final := waitRun(t, conn, started.GetRun().GetId(), 20*time.Second)
	if final.GetStatus() != "succeeded" {
		t.Fatalf("条件不成立**不是失败**，运行应成功，实际 %q", final.GetStatus())
	}
	detail, _ := cli.GetWorkflowRun(ctx, &pb.GetWorkflowRunRequest{Id: started.GetRun().GetId()})
	got := map[string]string{}
	for _, n := range detail.GetDetail().GetNodes() {
		got[n.GetNodeId()] = n.GetStatus()
	}
	if got["n3"] != "succeeded" {
		t.Fatalf("条件节点应 succeeded（跑完了、判出来了），实际 %q", got["n3"])
	}
	if got["n4"] != "skipped" || got["n5"] != "skipped" {
		t.Fatalf("条件不成立时下游整支应 skipped，实际 n4=%q n5=%q", got["n4"], got["n5"])
	}
	// 跳过的原因要能读懂（界面直接显示它）
	for _, n := range detail.GetDetail().GetNodes() {
		if n.GetNodeId() == "n4" && n.GetReason() == "" {
			t.Fatal("跳过要给原因（否则界面上只看到「已跳过」，不知道为什么）")
		}
	}
}

// 坏图**不建运行记录**：库里不该出现一条注定跑不动的记录。
func TestWorkflowRunRejectsBadGraphWithoutCreatingRun(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewWorkflowServiceClient(conn)
	ctx := context.Background()
	newProject(t, conn, "坏图运行项目")
	w := newWorkflow(t, conn, "没画完的图")

	// 保存一张"工具没登记"的图是存不进去的（保存会校验）——所以这里直接改库里的定义，
	// 模拟"存的时候工具还在、跑的时候工具被移除了"这件事（这正是运行前必须再校验一次的理由）。
	raw := `{"nodes":[{"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"早就没了的工具"}}],
	 "edges":[["n1","n2"]]}`
	saveDirect(t, h, w.GetId(), raw)

	resp := runWorkflow(t, conn, &pb.RunWorkflowRequest{WorkflowId: w.GetId()})
	if code := resp.GetStatus().GetCode(); code == "" {
		t.Fatal("工具已不可用的图不该跑起来")
	}
	if resp.GetRun() != nil && resp.GetRun().GetId() != "" {
		t.Fatal("被拒的运行不该返回执行编号（那就成了「建了记录再报错」）")
	}
	runs, err := cli.ListWorkflowRuns(ctx, &pb.ListWorkflowRunsRequest{})
	if err != nil {
		t.Fatalf("列执行记录的 RPC 本身失败: %v", err)
	}
	if len(runs.GetRuns()) != 0 {
		t.Fatalf("被拒的运行不该在库里留下记录，实际 %d 条", len(runs.GetRuns()))
	}
}

// 归档项目不能跑（归档是只读留档）——且拒绝的理由要说"运行工作流"这个动作。
func TestWorkflowRunRejectsArchivedProject(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	projectID := newProject(t, conn, "待归档项目")
	w := newWorkflow(t, conn, "归档项目上跑")
	saveWorkflow(t, conn, w.GetId(), testWorkflowDef, w.GetVersion())
	enableWorkflowForRun(t, conn, w.GetId())

	if _, err := pb.NewProjectServiceClient(conn).ArchiveProject(ctx,
		&pb.ArchiveProjectRequest{Id: projectID}); err != nil {
		t.Fatalf("归档项目的 RPC 本身失败: %v", err)
	}
	// 归档使该项目全部作用域失效（P1）：运行工作流随旧作用域一起被拒。
	if _, err := pb.NewWorkflowServiceClient(conn).RunWorkflow(context.Background(),
		&pb.RunWorkflowRequest{WorkflowId: w.GetId()}); err == nil {
		t.Fatal("归档项目不得再运行工作流")
	} else {
		requireGRPCReason(t, err, appstatus.CodeProjectScopeClosed)
	}
}

// 取消**不许假装成功**：已经跑完的运行、不在本进程里的运行，都要如实说。
func TestWorkflowCancelDoesNotPretendSuccess(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewWorkflowServiceClient(conn)
	ctx := context.Background()

	if _, err := cli.CancelWorkflowRun(ctx, &pb.CancelWorkflowRunRequest{Id: "不存在"}); err != nil {
		t.Fatalf("取消不存在的运行的 RPC 本身失败: %v", err)
	}
	resp, err := cli.CancelWorkflowRun(ctx, &pb.CancelWorkflowRunRequest{Id: "不存在"})
	if err != nil {
		t.Fatalf("RPC 本身失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "PROJECT_OBJECT_NOT_FOUND" {
		t.Fatalf("取消不存在的运行应 PROJECT_OBJECT_NOT_FOUND（当前项目内不存在），实际 %q", code)
	}

	// 造一条"上一次进程留下的"运行记录（状态 running，但本进程没有它的句柄）
	projectID := newProject(t, conn, "取消用例项目")
	w := newWorkflow(t, conn, "取消用例")
	saveWorkflow(t, conn, w.GetId(), testWorkflowDef, w.GetVersion())
	run, serr := storage.NewWorkflowRun(w.GetId(), testWorkflowDef, projectID,
		storage.WorkflowTriggerManual, "{}")
	if serr != nil {
		t.Fatalf("造运行记录失败: %s", serr.Message)
	}
	if err := h.store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return h.store.CreateWorkflowRunTx(ctx, tx, run)
	}); err != nil {
		t.Fatalf("写入运行记录失败: %v", err)
	}
	orphan, err := cli.CancelWorkflowRun(ctx, &pb.CancelWorkflowRunRequest{Id: run.ID})
	if err != nil {
		t.Fatalf("RPC 本身失败: %v", err)
	}
	if code := orphan.GetStatus().GetCode(); code != "INVALID_ARGUMENT" {
		t.Fatalf("不在本进程里的运行应如实说取消不了，实际 code=%q msg=%s",
			code, orphan.GetStatus().GetMessage())
	}
	if !containsText(orphan.GetStatus().GetMessage(), "本进程") {
		t.Fatalf("那句话要说清原因，实际 %q", orphan.GetStatus().GetMessage())
	}

	// 启动收尾：把这条遗留的 running 收成 failed（否则它会永远显示"运行中"）
	n, ferr := h.store.FailStaleRuns(ctx)
	if ferr != nil {
		t.Fatalf("收尾遗留运行失败: %s", ferr.Message)
	}
	if n != 1 {
		t.Fatalf("应当收掉 1 条遗留运行，实际 %d", n)
	}
	after, err := cli.GetWorkflowRun(ctx, &pb.GetWorkflowRunRequest{Id: run.ID})
	if err != nil {
		t.Fatalf("RPC 本身失败: %v", err)
	}
	if after.GetRun().GetStatus() != "failed" {
		t.Fatalf("遗留运行应收成 failed，实际 %q", after.GetRun().GetStatus())
	}
	if !containsText(after.GetRun().GetError(), "重启") {
		t.Fatalf("失败原因要说清是核心重启过，实际 %q", after.GetRun().GetError())
	}
}

// 小工具：直接改库里的定义（模拟"保存时工具还在、跑之前被移除"）。
func saveDirect(t *testing.T, h *harness, workflowID, def string) {
	t.Helper()
	ctx := context.Background()
	// 版本号从库里读，不猜（猜错会静默不生效 —— 那就成了"用例自己骗自己"）。
	cur, gerr := h.store.GetWorkflow(ctx, workflowID)
	if gerr != nil {
		t.Fatalf("读工作流失败: %s", gerr.Message)
	}
	var affected bool
	if err := h.store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		ok, err := h.store.SaveWorkflowDefinitionTx(ctx, tx, workflowID, def, cur.Version)
		affected = ok
		return err
	}); err != nil {
		t.Fatalf("直接写库失败: %v", err)
	}
	if !affected {
		t.Fatal("直接写库没有生效（版本号没对上）")
	}
}

func containsAll(haystack string, needles ...string) bool {
	for _, n := range needles {
		if !strings.Contains(haystack, n) {
			return false
		}
	}
	return true
}

func containsText(haystack, needle string) bool { return strings.Contains(haystack, needle) }

// ★ 试运行主用例：**零副作用**的三层证明（判据全在库里，不看返回值自己说啥）：
//  1. 任务中心一条不多（工具节点没有真的跑）；
//  2. 执行记录一条不多（试运行不是一次运行）;
//  3. 工作流本身的「执行次数」不动（GetWorkflow.run_count 不会被试运行污染）。
func TestWorkflowDryRunCreatesNothing(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewWorkflowServiceClient(conn)
	ctx := context.Background()

	newProject(t, conn, "试运行零副作用项目")
	w := newWorkflow(t, conn, "试运行一条")
	def := toolWorkflowDef("127.0.0.1", []int{80})
	saved := saveWorkflow(t, conn, w.GetId(), def, w.GetVersion())
	if code := saved.GetStatus().GetCode(); code != "" {
		t.Fatalf("保存应当通过：%s", saved.GetStatus().GetMessage())
	}

	countTasks := func() int {
		tasks, err := pb.NewTaskServiceClient(conn).ListTasks(ctx, &pb.ListTasksRequest{
		})
		if err != nil {
			t.Fatalf("列任务的 RPC 本身失败: %v", err)
		}
		return len(tasks.GetTasks())
	}
	before := countTasks()

	// 目标走**请求入参**（节点定义里也写了，两条路径都通）；不传 project_id ——
	// 试运行不建任务，就不需要"挂在哪个项目下"。
	resp, err := cli.DryRunWorkflow(ctx, &pb.DryRunWorkflowRequest{
		WorkflowId: w.GetId(), Target: "127.0.0.1",
	})
	if err != nil {
		t.Fatalf("试运行的 RPC 本身失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("试运行应当被接受，实际 [%s] %s", code, resp.GetStatus().GetMessage())
	}
	if resp.GetRunStatus() != "succeeded" {
		t.Fatalf("试运行应当成功，实际 %q（%s）", resp.GetRunStatus(), resp.GetError())
	}

	// ① 任务一条不多
	if after := countTasks(); after != before {
		t.Fatalf("试运行不许建任务：之前 %d 条、之后 %d 条", before, after)
	}

	// ② 执行记录一条不多
	runs, err := cli.ListWorkflowRuns(ctx, &pb.ListWorkflowRunsRequest{
		WorkflowId: w.GetId(),
	})
	if err != nil {
		t.Fatalf("列执行记录的 RPC 本身失败: %v", err)
	}
	if n := len(runs.GetRuns()); n != 0 {
		t.Fatalf("试运行不许产生运行记录：实际 %d 条", n)
	}

	// ③ 工作流的执行计数不动
	after, err := cli.GetWorkflow(ctx, &pb.GetWorkflowRequest{Id: w.GetId()})
	if err != nil {
		t.Fatalf("读工作流的 RPC 本身失败: %v", err)
	}
	if after.GetWorkflow().GetRunCount() != 0 {
		t.Fatalf("试运行不该推进「累计执行」，实际 %d", after.GetWorkflow().GetRunCount())
	}

	// ④ 逐节点痕迹：工具节点带占位标记与 _dry_run 声明，无任务编号
	var toolNode *pb.WorkflowNodeState
	for _, n := range resp.GetNodes() {
		if n.GetNodeId() == "n2" {
			toolNode = n
		}
	}
	if toolNode == nil {
		t.Fatal("试运行响应里没有工具节点的痕迹")
	}
	if toolNode.GetStatus() != "succeeded" || !toolNode.GetSimulated() {
		t.Fatalf("工具节点应 succeeded + 占位标记，实际 %q / %v",
			toolNode.GetStatus(), toolNode.GetSimulated())
	}
	if toolNode.GetTaskId() != "" {
		t.Fatalf("占位节点不该有任务编号：%q", toolNode.GetTaskId())
	}
	if !containsAll(toolNode.GetOutput(), "_dry_run", "count") {
		t.Fatalf("占位信封应自带 _dry_run 声明并含登记字段：%s", toolNode.GetOutput())
	}
	// 非工具节点不带占位标记
	for _, n := range resp.GetNodes() {
		if n.GetType() != "tool" && n.GetSimulated() {
			t.Fatalf("节点 %s（%s）不该带占位标记", n.GetNodeId(), n.GetType())
		}
	}
}

// 试运行的负路径：编号为空 / 工作流不存在，都要如实拒（不返回占位结果冒充成功）。
func TestWorkflowDryRunRejectsBadInput(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewWorkflowServiceClient(conn)
	ctx := context.Background()

	empty, err := cli.DryRunWorkflow(ctx, &pb.DryRunWorkflowRequest{})
	if err != nil {
		t.Fatalf("空编号的 RPC 本身失败: %v", err)
	}
	if empty.GetStatus().GetCode() == "" {
		t.Fatal("空编号应当被拒")
	}

	missing, err := cli.DryRunWorkflow(ctx, &pb.DryRunWorkflowRequest{WorkflowId: "wf-not-exist"})
	if err != nil {
		t.Fatalf("不存在编号的 RPC 本身失败: %v", err)
	}
	if missing.GetStatus().GetCode() == "" {
		t.Fatal("不存在的工作流应当被拒")
	}
}
