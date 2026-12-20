package server

import (
	"context"
	"strings"
	"testing"

	"google.golang.org/grpc"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/vulnerability"
)

func createVulnOverRPC(t *testing.T, conn *grpc.ClientConn, projectID, title string) string {
	t.Helper()
	// 严重程度固定 high（绝大多数用例只关心"有一条漏洞"）；
	// 要指定严重程度用 `createVulnOverRPCWithSeverity`（定义在 project_counts_test.go）。
	return createVulnOverRPCWithSeverity(t, conn, projectID, title, "high")
}

func transition(t *testing.T, conn *grpc.ClientConn, id, to string, ev *pb.VulnEvidence) *pb.UpdateVulnStatusResponse {
	t.Helper()
	resp, err := pb.NewVulnServiceClient(conn).UpdateVulnStatus(context.Background(),
		&pb.UpdateVulnStatusRequest{Id: id, ToStatus: to, Evidence: ev})
	if err != nil {
		t.Fatalf("状态流转 RPC 本身失败: %v", err)
	}
	return resp
}

// 状态流转的完整竖切：走一遍真实生命周期，把该拦的都拦一遍。
//
// 这个用例的价值在于**它验的是接线**（服务注册没注册、Status 填没填、证据存没存下来）——
// 包内单测抓不到这三件事，它们出错的表现都是"界面上一片空白"。
func TestVulnStatusLifecycleOverRPC(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	projectID := newProject(t, conn, "漏洞生命周期项目")
	id := createVulnOverRPC(t, conn, projectID, "登录接口布尔盲注")

	// 1. 刚登记：新发现，允许的下一步是「待确认」与「误报」
	got, err := pb.NewVulnServiceClient(conn).GetVuln(context.Background(), &pb.GetVulnRequest{Id: id})
	if err != nil {
		t.Fatalf("GetVuln 失败: %v", err)
	}
	if code := got.GetStatus().GetCode(); code != "" {
		t.Fatalf("GetVuln 返回错误 [%s] %s", code, got.GetStatus().GetMessage())
	}
	if got.GetVuln().GetStatus() != vulnerability.StatusDiscovered {
		t.Fatalf("新建应为新发现，实际 %q", got.GetVuln().GetStatus())
	}
	if want := []string{vulnerability.StatusEvidenceOK, vulnerability.StatusFalsePos}; !equalStrings(got.GetAllowedNext(), want) {
		t.Fatalf("允许的下一步应为 %v，实际 %v", want, got.GetAllowedNext())
	}
	// 新登记的漏洞不该带证据（proto 的默认值是空消息，不是 nil）
	if got.GetEvidence().GetRawRequest() != "" || got.GetEvidence().GetRawResponse() != "" {
		t.Fatalf("新登记的漏洞不该有证据，实际 %+v", got.GetEvidence())
	}

	// 2. 无证据转「待确认」→ 必须被证据门槛拦下
	resp := transition(t, conn, id, vulnerability.StatusEvidenceOK, nil)
	if code := resp.GetStatus().GetCode(); code != status.CodeEvidenceRequired {
		t.Fatalf("无证据转待确认应回 %s，实际 [%s] %s",
			status.CodeEvidenceRequired, code, resp.GetStatus().GetMessage())
	}
	// 只给一半也不行 —— 门槛要的是"原始请求 + 响应"两样
	resp = transition(t, conn, id, vulnerability.StatusEvidenceOK,
		&pb.VulnEvidence{RawRequest: "POST /api/v1/user/query HTTP/1.1"})
	if code := resp.GetStatus().GetCode(); code != status.CodeEvidenceRequired {
		t.Fatalf("只给请求应仍被拦，实际 [%s] %s", code, resp.GetStatus().GetMessage())
	}

	// 3. 带齐证据 → 放行，且证据真的存下来了
	ev := &pb.VulnEvidence{
		RawRequest:  "POST /api/v1/user/query HTTP/1.1\nHost: 10.10.10.5",
		RawResponse: "HTTP/1.1 200 OK\nX-Response-Time: 3.021s",
		Notes:       "响应耗时与 SLEEP(3) 一致，判定布尔盲注",
	}
	resp = transition(t, conn, id, vulnerability.StatusEvidenceOK, ev)
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("带证据转待确认应成功，实际 [%s] %s", code, resp.GetStatus().GetMessage())
	}
	if resp.GetVuln().GetStatus() != vulnerability.StatusEvidenceOK {
		t.Fatalf("状态应为待确认，实际 %q", resp.GetVuln().GetStatus())
	}
	got, err = pb.NewVulnServiceClient(conn).GetVuln(context.Background(), &pb.GetVulnRequest{Id: id})
	if err != nil {
		t.Fatalf("GetVuln 失败: %v", err)
	}
	if got.GetEvidence().GetRawRequest() != ev.RawRequest ||
		got.GetEvidence().GetRawResponse() != ev.RawResponse {
		t.Fatalf("证据没存下来，回读为 %+v", got.GetEvidence())
	}
	// 待确认的下一步是「已确认」与「误报」
	if want := []string{vulnerability.StatusConfirmed, vulnerability.StatusFalsePos}; !equalStrings(got.GetAllowedNext(), want) {
		t.Fatalf("待确认的下一步应为 %v，实际 %v", want, got.GetAllowedNext())
	}

	// 4. 顺序门槛：待确认 → 已确认 → 已关闭（去掉修复 / 复测后只剩这三步，C-35）
	for _, to := range []string{
		vulnerability.StatusConfirmed,
		vulnerability.StatusClosed,
	} {
		r := transition(t, conn, id, to, nil)
		if code := r.GetStatus().GetCode(); code != "" {
			t.Fatalf("转 %s 应成功，实际 [%s] %s", to, code, r.GetStatus().GetMessage())
		}
		if r.GetVuln().GetStatus() != to {
			t.Fatalf("转 %s 后状态应为 %s，实际 %q", to, to, r.GetVuln().GetStatus())
		}
	}

	// 5. 跳步与终态改判都要被拒（错误码必须是 INVALID_TRANSITION）
	rejected := []struct{ from, to string }{
		{vulnerability.StatusClosed, vulnerability.StatusConfirmed}, // 终态不能改
		{vulnerability.StatusClosed, vulnerability.StatusDiscovered},
	}
	for _, c := range rejected {
		r := transition(t, conn, id, c.to, nil)
		if code := r.GetStatus().GetCode(); code != status.CodeInvalidTransition {
			t.Fatalf("%s → %s 应回 %s，实际 [%s] %s",
				c.from, c.to, status.CodeInvalidTransition, code, r.GetStatus().GetMessage())
		}
		// 消息要说人话（带中文状态名），不能只漏英文代号
		if !strings.Contains(r.GetStatus().GetMessage(), "已关闭") {
			t.Fatalf("拒绝消息应说清当前状态，实际 %q", r.GetStatus().GetMessage())
		}
	}

	// 6. 同状态、未知状态、**已作废的代号**都回 INVALID_ARGUMENT
	if code := transition(t, conn, id, vulnerability.StatusClosed, nil).GetStatus().GetCode(); code != status.CodeInvalidArgument {
		t.Fatalf("同状态应回 %s，实际 %s", status.CodeInvalidArgument, code)
	}
	// 两批已作废的代号都要被拒：V6.0 派生物（C-34）+ 修复 / 复测四个（C-35）。
	// 这一条是 C-35 的接口级守卫 —— 界面拿不到这些选项，但 RPC 是公开的。
	for _, dead := range []string{
		"pending_confirmation", "retested", "false_positive",
		"remediating", "remediated", "retest_pending", "reopened",
	} {
		if code := transition(t, conn, id, dead, nil).GetStatus().GetCode(); code != status.CodeInvalidArgument {
			t.Fatalf("已作废的 %s 应回 %s，实际 %s", dead, status.CodeInvalidArgument, code)
		}
	}
}

// 「误报」能改回「待确认」—— 误报是人的判断，判断会错，不给回退口等于把误判锁死。
func TestVulnFalsePositiveCanBeReverted(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	projectID := newProject(t, conn, "误报改判项目")
	id := createVulnOverRPC(t, conn, projectID, "任意漏洞")

	// 新发现 → 误报 → 改回待确认（要带证据）
	if code := transition(t, conn, id, vulnerability.StatusFalsePos, nil).GetStatus().GetCode(); code != "" {
		t.Fatalf("转误报应成功，实际 %s", code)
	}
	r := transition(t, conn, id, vulnerability.StatusEvidenceOK, nil)
	if code := r.GetStatus().GetCode(); code != status.CodeEvidenceRequired {
		t.Fatalf("改回待确认仍需证据，应回 %s，实际 %s", status.CodeEvidenceRequired, code)
	}
	r = transition(t, conn, id, vulnerability.StatusEvidenceOK,
		&pb.VulnEvidence{RawRequest: "GET /", RawResponse: "200"})
	if code := r.GetStatus().GetCode(); code != "" {
		t.Fatalf("带证据应能改回待确认，实际 [%s] %s", code, r.GetStatus().GetMessage())
	}
}

// 每次状态变更都要在审计链留痕（§6.2.5 的硬规定）。
func TestVulnStatusChangeWritesAudit(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	projectID := newProject(t, conn, "漏洞审计项目")
	id := createVulnOverRPC(t, conn, projectID, "审计留痕用漏洞")

	if code := transition(t, conn, id, vulnerability.StatusFalsePos, nil).GetStatus().GetCode(); code != "" {
		t.Fatalf("转误报应成功，实际 %s", code)
	}

	rows, err := h.auditLg.DB().QueryContext(context.Background(),
		`SELECT event_type, status, project_id, COALESCE(target,'') FROM audit_log
		 WHERE event_type = 'vuln_status_changed_intent' ORDER BY seq`)
	if err != nil {
		t.Fatal(err)
	}
	defer rows.Close()

	found := false
	for rows.Next() {
		var et, st, pid, target string
		if err := rows.Scan(&et, &st, &pid, &target); err != nil {
			t.Fatal(err)
		}
		found = true
		// 三段式走完就该是 committed（intent 是还没落库的半成品状态）
		if st != "committed" {
			t.Fatalf("状态变更的审计记录应为 committed，实际 %q", st)
		}
		if pid != projectID {
			t.Fatalf("审计记录应挂在项目上，实际 %q", pid)
		}
	}
	if !found {
		t.Fatal("审计链里没有 vuln_status_changed_intent 记录")
	}
}

func equalStrings(got, want []string) bool {
	if len(got) != len(want) {
		return false
	}
	for i := range got {
		if got[i] != want[i] {
			return false
		}
	}
	return true
}
