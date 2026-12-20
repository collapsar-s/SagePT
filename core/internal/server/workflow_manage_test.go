package server

import (
	"context"
	"database/sql"
	"testing"

	"google.golang.org/grpc"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/workflow"
)

// ============================================================================
// 工作流「能管起来」的服务层测试（第三批：改名启停 / 删除 / 清理运行记录）
//
// 这一层验的是**口径**，不是 SQL 能不能跑：
//
//	· 删工作流 **不连坐**它的运行记录（裁定 ②B）—— 这条同时钉住 0017 迁移：
//	  迁移前 `workflow_runs.workflow_id` 挂着 ON DELETE CASCADE，
//	  记录会跟着消失，本用例当场红。
//	· 删除前有运行还在跑 → 拒绝（不是"顺手帮你取消"）。
//	· 清理运行记录 **只动已结束的**，并且如实报"跳过了几条"。
//	· 改名 / 启停 **不动 definition 的版本号**（version 是"这张图"的版本）。
//	· 空画布不许标成"已启用"。
//
// 运行记录用**直接写库**的方式造（不走真跑）：真跑那条链路由第二批的
// 用例（真执行器 + 真回环端口）负责，这里要的是**存量数据的管理行为**。
// ============================================================================

// insertRunRow 直接往库里塞一条运行记录（不走"真跑"），返回执行编号。
func insertRunRow(t *testing.T, h *harness, projectID, workflowID, status string) string {
	t.Helper()
	row, serr := storage.NewWorkflowRun(workflowID, `{"nodes":[],"edges":[]}`,
		projectID, "manual", "{}")
	if serr != nil {
		t.Fatalf("构造运行记录失败: %s", serr.Message)
	}
	row.Status = status
	if err := h.store.WithWriteTx(context.Background(), func(tx *sql.Tx) error {
		return h.store.CreateWorkflowRunTx(context.Background(), tx, row)
	}); err != nil {
		t.Fatalf("直接写运行记录失败: %v", err)
	}
	return row.ID
}

// validTwoNodeDef 是一张**最小合法图**（开始 → 结束）：保存能过、启用也该能过。
const validTwoNodeDef = `{"nodes":[{"id":"n1","type":"start","title":"开始","config":{}},
	{"id":"n2","type":"end","title":"结束","config":{}}],"edges":[["n1","n2"]]}`

func enableWorkflow(t *testing.T, conn *grpc.ClientConn, id, status string) *pb.UpdateWorkflowResponse {
	t.Helper()
	resp, err := pb.NewWorkflowServiceClient(conn).UpdateWorkflow(context.Background(),
		&pb.UpdateWorkflowRequest{Id: id, Status: status})
	if err != nil {
		t.Fatalf("更新工作流的 RPC 本身失败: %v", err)
	}
	return resp
}

func TestWorkflowRenameKeepsVersionAndDefinition(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewWorkflowServiceClient(conn)

	w := newWorkflow(t, conn, "原始名字")
	saved := saveWorkflow(t, conn, w.GetId(), validTwoNodeDef, w.GetVersion())
	if code := saved.GetStatus().GetCode(); code != "" {
		t.Fatalf("保存应当通过：%s", saved.GetStatus().GetMessage())
	}

	resp, err := cli.UpdateWorkflow(context.Background(),
		&pb.UpdateWorkflowRequest{Id: w.GetId(), Name: "改好的名字"})
	if err != nil {
		t.Fatalf("改名的 RPC 本身失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("改名返回错误 [%s] %s", code, resp.GetStatus().GetMessage())
	}
	after := resp.GetWorkflow()
	if after.GetName() != "改好的名字" {
		t.Fatalf("名字应当改掉，实际 %q", after.GetName())
	}
	if after.GetVersion() != saved.GetWorkflow().GetVersion() {
		t.Fatalf("改名**不许**动版本号：改前 %d，改后 %d —— 那会让别的窗口保存时报假冲突",
			saved.GetWorkflow().GetVersion(), after.GetVersion())
	}
	if after.GetDefinition() != saved.GetWorkflow().GetDefinition() {
		t.Fatal("改名不许动定义（改的是信息，不是图）")
	}
}

func TestWorkflowEnableRequiresNodes(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	// ① 空画布（刚建出来）→ 不许启用
	w := newWorkflow(t, conn, "空画布")
	resp := enableWorkflow(t, conn, w.GetId(), "enabled")
	if code := resp.GetStatus().GetCode(); code != "INVALID_ARGUMENT" {
		t.Fatalf("空画布应当被拒（INVALID_ARGUMENT），实际 [%s] %s",
			code, resp.GetStatus().GetMessage())
	}

	// ② 画出流程之后 → 可以启用
	saved := saveWorkflow(t, conn, w.GetId(), validTwoNodeDef, w.GetVersion())
	if code := saved.GetStatus().GetCode(); code != "" {
		t.Fatalf("保存应当通过：%s", saved.GetStatus().GetMessage())
	}
	resp = enableWorkflow(t, conn, w.GetId(), "enabled")
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("画了流程的工作流应当能启用，实际 [%s] %s",
			code, resp.GetStatus().GetMessage())
	}
	if resp.GetWorkflow().GetStatus() != "enabled" {
		t.Fatalf("状态应当是 enabled，实际 %q", resp.GetWorkflow().GetStatus())
	}

	// ③ 状态代号必须是落库代号：界面误传中文显示名要被拒 ——
	//    否则"存进去的"和"筛出来的"就不是一套（A-5 同类问题的服务端防线）。
	resp = enableWorkflow(t, conn, w.GetId(), "已停用")
	if code := resp.GetStatus().GetCode(); code != "INVALID_ARGUMENT" {
		t.Fatalf("中文显示名当代号传应当被拒，实际 [%s] %s",
			code, resp.GetStatus().GetMessage())
	}
}

func TestWorkflowDeleteKeepsRunRecords(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewWorkflowServiceClient(conn)

	projectID := newProject(t, conn, "删除保留记录-项目")
	w := newWorkflow(t, conn, "要被删掉的流程")
	saved := saveWorkflow(t, conn, w.GetId(), validTwoNodeDef, w.GetVersion())
	if code := saved.GetStatus().GetCode(); code != "" {
		t.Fatalf("保存应当通过：%s", saved.GetStatus().GetMessage())
	}

	finished := insertRunRow(t, h, projectID, w.GetId(), "succeeded")
	insertRunRow(t, h, projectID, w.GetId(), "failed")

	del, err := cli.DeleteWorkflow(context.Background(), &pb.DeleteWorkflowRequest{Id: w.GetId()})
	if err != nil {
		t.Fatalf("删除工作流的 RPC 本身失败: %v", err)
	}
	if code := del.GetStatus().GetCode(); code != "" {
		t.Fatalf("删除返回错误 [%s] %s", code, del.GetStatus().GetMessage())
	}
	if del.GetKeptRuns() != 2 {
		t.Fatalf("应当如实报「保留 2 条记录」，实际 %d —— 只说「已删除」会让人以为记录也清了",
			del.GetKeptRuns())
	}
	if del.GetWorkflow().GetName() != "要被删掉的流程" {
		t.Fatalf("响应里应带回删除前的样子，实际 %q", del.GetWorkflow().GetName())
	}

	// ① 工作流真的没了
	if _, gerr := h.store.GetWorkflow(context.Background(), w.GetId()); gerr == nil {
		t.Fatal("工作流应当已被删除")
	}

	// ② 运行记录**必须还在**（裁定 ②B）—— 这条在 0017 迁移之前会当场红：
	//    那时 workflow_id 挂着 ON DELETE CASCADE，删除会把两条记录一起带走。
	runs, total, lerr := h.store.ListWorkflowRuns(context.Background(), storage.WorkflowRunFilter{})
	if lerr != nil {
		t.Fatalf("列执行记录失败: %s", lerr.Message)
	}
	if total != 2 || len(runs) != 2 {
		t.Fatalf("删掉工作流后运行记录必须还在（裁定 ②B），实际 %d 条（总 %d）", len(runs), total)
	}
	statuses := map[string]bool{}
	for _, r := range runs {
		if r.WorkflowName != "" {
			t.Fatalf("工作流已删，来源名应为空串（由界面显示「该工作流已删除」），实际 %q", r.WorkflowName)
		}
		statuses[r.Status] = true
	}
	if !statuses["succeeded"] || !statuses["failed"] {
		t.Fatalf("两条记录应原样保留（succeeded / failed），实际 %v", statuses)
	}
	_ = finished

	// ③ 界面视角：执行记录列表接口也必须给得出这两条（LEFT JOIN 生效）
	list, err := cli.ListWorkflowRuns(context.Background(), &pb.ListWorkflowRunsRequest{})
	if err != nil {
		t.Fatalf("列执行记录的 RPC 本身失败: %v", err)
	}
	if len(list.GetRuns()) != 2 {
		t.Fatalf("RPC 列表应给出 2 条（界面要显示「该工作流已删除」），实际 %d", len(list.GetRuns()))
	}
}

func TestWorkflowDeleteRejectedWhileRunning(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	projectID := newProject(t, conn, "删除被拒-项目")
	w := newWorkflow(t, conn, "还有运行在跑的流程")
	insertRunRow(t, h, projectID, w.GetId(), "running")

	del, err := pb.NewWorkflowServiceClient(conn).DeleteWorkflow(context.Background(),
		&pb.DeleteWorkflowRequest{Id: w.GetId()})
	if err != nil {
		t.Fatalf("删除工作流的 RPC 本身失败: %v", err)
	}
	if code := del.GetStatus().GetCode(); code != "CONFLICT" {
		t.Fatalf("有运行在跑时应当拒绝（CONFLICT），实际 [%s] %s",
			code, del.GetStatus().GetMessage())
	}
	if _, gerr := h.store.GetWorkflow(context.Background(), w.GetId()); gerr != nil {
		t.Fatal("被拒的删除**不许**把工作流删掉")
	}
}

func TestWorkflowPurgeRunsSkipsRunning(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	projectID := newProject(t, conn, "清理记录-项目")
	w := newWorkflow(t, conn, "清理这条的记录")
	insertRunRow(t, h, projectID, w.GetId(), "succeeded")
	insertRunRow(t, h, projectID, w.GetId(), "cancelled")
	running := insertRunRow(t, h, projectID, w.GetId(), "running")

	resp, err := pb.NewWorkflowServiceClient(conn).PurgeWorkflowRuns(context.Background(),
		&pb.PurgeWorkflowRunsRequest{WorkflowId: w.GetId()})
	if err != nil {
		t.Fatalf("清理运行记录的 RPC 本身失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("清理返回错误 [%s] %s", code, resp.GetStatus().GetMessage())
	}
	if resp.GetDeleted() != 2 {
		t.Fatalf("应当清掉 2 条已结束的，实际 %d", resp.GetDeleted())
	}
	if resp.GetSkippedRunning() != 1 {
		t.Fatalf("必须如实报「跳过了 1 条还在跑的」，实际 %d —— 只报删除数会让人以为没清干净",
			resp.GetSkippedRunning())
	}
	// 在跑的那条**必须还在**
	if _, gerr := h.store.GetWorkflowRun(context.Background(), running); gerr != nil {
		t.Fatal("还在跑的运行记录不许被清掉")
	}

	// 按工作流清：别的记录不受影响
	other := newWorkflow(t, conn, "别家的流程")
	otherRuns := insertRunRow(t, h, projectID, other.GetId(), "succeeded")
	if _, gerr := h.store.GetWorkflowRun(context.Background(), otherRuns); gerr != nil {
		t.Fatal("按工作流清理不许动别家的记录")
	}
}

func TestWorkflowPurgeCleansDeletedWorkflowRecords(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	projectID := newProject(t, conn, "清理已删工作流-项目")
	w := newWorkflow(t, conn, "先删再清")
	insertRunRow(t, h, projectID, w.GetId(), "failed")

	del, err := pb.NewWorkflowServiceClient(conn).DeleteWorkflow(context.Background(),
		&pb.DeleteWorkflowRequest{Id: w.GetId()})
	if err != nil {
		t.Fatalf("删除工作流的 RPC 本身失败: %v", err)
	}
	if code := del.GetStatus().GetCode(); code != "" {
		t.Fatalf("删除返回错误 [%s] %s", code, del.GetStatus().GetMessage())
	}

	// ⚠️ 工作流已经不在了，清理**照样要能按它的 id 做**：
	//    那批记录在界面上已经没有任何入口能选中，这正是它们最该被清的场景。
	//    （这也是"保留 id 而不是置 NULL"这条取舍的直接后果 —— 见 0017 文件头。）
	resp, err := pb.NewWorkflowServiceClient(conn).PurgeWorkflowRuns(context.Background(),
		&pb.PurgeWorkflowRunsRequest{WorkflowId: w.GetId()})
	if err != nil {
		t.Fatalf("清理的 RPC 本身失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("清理已删工作流的记录应当被接受，实际 [%s] %s",
			code, resp.GetStatus().GetMessage())
	}
	if resp.GetDeleted() != 1 {
		t.Fatalf("应当清掉 1 条，实际 %d", resp.GetDeleted())
	}
	if _, total, lerr := h.store.ListWorkflowRuns(context.Background(),
		storage.WorkflowRunFilter{}); lerr != nil || total != 0 {
		t.Fatalf("清完应当一条不剩（total=%d, err=%v）", total, lerr)
	}
}

// 终态清单的守卫：清理只认 `workflow.TerminalRunStatuses()`（唯一出处）。
// 这里钉的是"它确实覆盖三个终态、且不含进行中的"——加新状态时这条会提醒人想清楚。
func TestWorkflowTerminalStatusesCoverKnownTerminals(t *testing.T) {
	got := workflow.TerminalRunStatuses()
	if len(got) != 4 {
		t.Fatalf("终态应当是 4 个（succeeded/failed/cancelled/stopped），实际 %v", got)
	}
	for _, s := range got {
		if !workflow.RunIsTerminal(s) {
			t.Fatalf("清单里的 %q 自相矛盾（RunIsTerminal 不认它）", s)
		}
	}
	for _, s := range []string{"pending", "running", "cancelling"} {
		for _, term := range got {
			if s == term {
				t.Fatalf("终态清单里混进了进行中的状态 %q", s)
			}
		}
	}
}
