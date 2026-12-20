// vuln_update_test.go —— 编辑漏洞基本信息的服务端测试（T-04，2026-09-20）。
//
// 对应【通俗效果描述】：漏洞登记后改得动了（名称 / 严重程度 / 类型 / CVE /
// 影响资产 / 描述），但**状态改不动** —— 那是「变更状态」的事（带证据门槛）。
package server

import (
	"context"
	"strings"
	"testing"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/vulnerability"
)

// TestUpdateVulnChangesBasicFields 走一遍真实编辑：改了要落库、回读要是新值。
func TestUpdateVulnChangesBasicFields(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	projectID := newProject(t, conn, "漏洞编辑项目")
	id := createVulnOverRPC(t, conn, projectID, "编辑前的名称")

	vc := pb.NewVulnServiceClient(conn)
	ctx := context.Background()
	resp, err := vc.UpdateVuln(ctx, &pb.UpdateVulnRequest{
		Id:            id,
		Title:         "编辑后的名称",
		Severity:      "critical",
		VulnType:      "越权",
		CveId:         "CVE-2026-0001",
		AffectedAsset: "10.0.0.10",
		Description:   "编辑后的描述",
	})
	if err != nil {
		t.Fatalf("UpdateVuln RPC 本身失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("编辑应成功，实际 [%s] %s", code, resp.GetStatus().GetMessage())
	}

	// 返回的必须是**真的存下去的那条**（实现里回读过），不是内存里准备存的那份。
	got, err := vc.GetVuln(ctx, &pb.GetVulnRequest{Id: id})
	if err != nil {
		t.Fatalf("GetVuln 失败: %v", err)
	}
	v := got.GetVuln()
	if v.GetTitle() != "编辑后的名称" || v.GetSeverity() != "critical" ||
		v.GetVulnType() != "越权" || v.GetCveId() != "CVE-2026-0001" ||
		v.GetAffectedAsset() != "10.0.0.10" || v.GetDescription() != "编辑后的描述" {
		t.Errorf("回读的基本信息不是新值：%+v", v)
	}
	// 登记时间不该被编辑改掉（它不是"基本信息"，是生命周期起点）
	if v.GetFoundAt() == "" {
		t.Error("编辑后发现时间不该为空")
	}
}

// TestUpdateVulnCannotChangeStatus 是本项**最要紧**的一条：编辑改不了状态。
//
// 两条腿都要验：
//  1. **结构性**：请求消息里根本没有 status 字段 —— 想传都传不进去；
//  2. **行为上**：编辑走完之后状态原封不动。
//
// 为什么这么在意：允许编辑改状态 = 先改成「已确认」再补证据，
// 那道"转待确认必须原始请求 + 响应两样都齐"的证据门槛就形同虚设。
// 用"结构上不可能"而不是"实现里忽略"，是因为后者很容易被下一个人顺手接上。
func TestUpdateVulnCannotChangeStatus(t *testing.T) {
	// 1. 结构性：字段不存在
	// （`Fields()` 是 `protoreflect.FieldDescriptors`，不能直接 range —— 按 Len/Get 遍历）
	_fields := (&pb.UpdateVulnRequest{}).ProtoReflect().Descriptor().Fields()
	for i := 0; i < _fields.Len(); i++ {
		switch string(_fields.Get(i).Name()) {
		case "status", "to_status", "evidence":
			t.Fatalf("UpdateVulnRequest 里不该有 %q 字段：状态只能走 UpdateVulnStatus",
				_fields.Get(i).Name())
		}
	}

	// 2. 行为上：编辑走完状态不变
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	projectID := newProject(t, conn, "漏洞编辑不改状态项目")
	id := createVulnOverRPC(t, conn, projectID, "不该被编辑改状态")

	vc := pb.NewVulnServiceClient(conn)
	resp, err := vc.UpdateVuln(context.Background(), &pb.UpdateVulnRequest{
		Id: id, Title: "改了名字", Severity: "low",
	})
	if err != nil {
		t.Fatal(err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("编辑应成功，实际 [%s] %s", code, resp.GetStatus().GetMessage())
	}
	if got := resp.GetVuln().GetStatus(); got != vulnerability.StatusDiscovered {
		t.Errorf("编辑后状态 = %q，期望仍是 %q（状态只能走流转）", got, vulnerability.StatusDiscovered)
	}
}

// TestUpdateVulnRejectsBadInput 入口三道校验 + 记录不存在。
func TestUpdateVulnRejectsBadInput(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	projectID := newProject(t, conn, "漏洞编辑校验项目")
	id := createVulnOverRPC(t, conn, projectID, "校验用例")

	vc := pb.NewVulnServiceClient(conn)
	ctx := context.Background()
	cases := []struct {
		name string
		req  *pb.UpdateVulnRequest
		want string // 期望出现在拒绝原因里的关键词（空 = 只要求被拒）
	}{
		{"缺 id", &pb.UpdateVulnRequest{Title: "x", Severity: "low"}, "id"},
		{"名称为空", &pb.UpdateVulnRequest{Id: id, Title: "   ", Severity: "low"}, "名称"},
		{"严重程度非法", &pb.UpdateVulnRequest{Id: id, Title: "x", Severity: "超级危"}, "严重程度"},
		{"漏洞不存在", &pb.UpdateVulnRequest{Id: "no-such-vuln", Title: "x", Severity: "low"}, ""},
	}
	for _, c := range cases {
		resp, err := vc.UpdateVuln(ctx, c.req)
		if err != nil {
			t.Fatalf("%s：RPC 本身失败: %v", c.name, err)
		}
		if code := resp.GetStatus().GetCode(); code == "" {
			t.Errorf("%s：应被拒绝，实际成功了", c.name)
			continue
		}
		if c.want != "" && !strings.Contains(resp.GetStatus().GetMessage(), c.want) {
			t.Errorf("%s：拒绝原因应含 %q，实际 %q", c.name, c.want, resp.GetStatus().GetMessage())
		}
	}
}

// TestUpdateVulnRejectsNoChange 一个字段都没变时如实拒绝。
//
// 不写一条"改了但什么都没改"的审计 —— 那种记录会让审计链上多出一堆
// 看不出意义的条目，反而把真的改动埋掉。
func TestUpdateVulnRejectsNoChange(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	projectID := newProject(t, conn, "漏洞编辑空改项目")
	id := createVulnOverRPC(t, conn, projectID, "原样名称")

	vc := pb.NewVulnServiceClient(conn)
	// createVulnOverRPC 用的是 high 严重程度、其余字段为空 —— 照原样再提交一次
	resp, err := vc.UpdateVuln(context.Background(), &pb.UpdateVulnRequest{
		Id: id, Title: "原样名称", Severity: "high",
	})
	if err != nil {
		t.Fatal(err)
	}
	if code := resp.GetStatus().GetCode(); code == "" {
		t.Fatal("一个字段都没变时应当被拒绝，实际成功了")
	}
}

// TestUpdateVulnRejectsArchivedProject 归档项目里的漏洞不许改 —— 与登记同一纪律。
//
// 单点强制在核心：界面藏不藏「编辑」按钮都不算数。
func TestUpdateVulnRejectsArchivedProject(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	projectID := newProject(t, conn, "漏洞编辑归档项目")
	id := createVulnOverRPC(t, conn, projectID, "归档后不该改得动")

	ctx := context.Background()
	if _, err := pb.NewProjectServiceClient(conn).ArchiveProject(ctx,
		&pb.ArchiveProjectRequest{Id: projectID}); err != nil {
		t.Fatalf("归档项目失败: %v", err)
	}

	vc := pb.NewVulnServiceClient(conn)
	resp, err := vc.UpdateVuln(ctx, &pb.UpdateVulnRequest{
		Id: id, Title: "归档后不该改得动", Severity: "low",
	})
	if err == nil || resp.GetVuln() != nil {
		t.Fatalf("归档项目里的漏洞不得编辑，实际 %v %+v", err, resp)
	}
	requireGRPCReason(t, err, status.CodeProjectScopeClosed)
}
