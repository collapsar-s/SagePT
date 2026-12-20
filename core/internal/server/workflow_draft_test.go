package server

import (
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"

	"google.golang.org/grpc"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
)

// ============================================================================
// 一句话生成草稿（P2-⑥）的服务端单测。
//
// 判据全部落在**行为**上（假 AI 子进程走真 AIBridge 帧协议）：
//
//	· 一次过：AI 的图过核心校验 → attempts=1、report.ok=true；
//	· 回喂重试：第一轮的图没过校验 → 核心把 error 级问题**喂回去**，
//	  第二轮过 → attempts=2（假 AI 只在收到 issues 时才给好图，喂没喂
//	  一测便知）；
//	· 两轮都坏：**如实**交最后一轮 + 完整报告 —— "图没过校验"是结果
//	  不是命令失败，status 仍 OK，让界面亮"没过校验"而不是报错弹窗；
//	· 空描述 / AI 进程不在：fail-closed 的人话。
// ============================================================================

func dialDraft(t *testing.T, h *harness) *grpc.ClientConn {
	t.Helper()
	return dialWithToken(t, h.addr)
}

func TestDraftWorkflowPassesValidationOnce(t *testing.T) {
	h := newHarnessOpt(t, "draft-ok")
	waitAIReady(t, h)
	conn := dialDraft(t, h)

	resp, err := pb.NewWorkflowServiceClient(conn).DraftWorkflow(context.Background(),
		&pb.DraftWorkflowRequest{Description: "对目标做端口扫描"})
	if err != nil {
		t.Fatalf("DraftWorkflow RPC 本身失败: %v", err)
	}
	if st := resp.GetStatus(); st.GetCode() != "" {
		t.Fatalf("应当成功，得到 %s（%s）", st.GetCode(), st.GetMessage())
	}
	if !resp.GetReport().GetOk() {
		t.Fatalf("合法图应当过校验：%v", resp.GetReport().GetIssues())
	}
	if resp.GetAttempts() != 1 {
		t.Fatalf("一次过应当 attempts=1，得到 %d", resp.GetAttempts())
	}
	if resp.GetName() != "端口扫描流程" || resp.GetNotes() == "" {
		t.Fatalf("AI 起的名与说明应当原样带回：%q / %q", resp.GetName(), resp.GetNotes())
	}
	var def struct {
		Nodes []struct {
			ID string `json:"id"`
		} `json:"nodes"`
	}
	if err := json.Unmarshal([]byte(resp.GetDefinition()), &def); err != nil || len(def.Nodes) != 3 {
		t.Fatalf("definition 应当是可解析的图（3 节点）：%v / %s", err, resp.GetDefinition())
	}
}

func TestDraftWorkflowFeedsIssuesBackOnce(t *testing.T) {
	h := newHarnessOpt(t, "draft-feedback")
	waitAIReady(t, h)
	conn := dialDraft(t, h)

	resp, err := pb.NewWorkflowServiceClient(conn).DraftWorkflow(context.Background(),
		&pb.DraftWorkflowRequest{Description: "对目标做端口扫描"})
	if err != nil {
		t.Fatalf("DraftWorkflow RPC 本身失败: %v", err)
	}
	if !resp.GetReport().GetOk() {
		t.Fatalf("回喂重试后应当过校验：%v", resp.GetReport().GetIssues())
	}
	if resp.GetAttempts() != 2 {
		t.Fatalf("回喂重试应当 attempts=2，得到 %d", resp.GetAttempts())
	}
}

func TestDraftWorkflowHonestAfterTwoBadRounds(t *testing.T) {
	h := newHarnessOpt(t, "draft-bad")
	waitAIReady(t, h)
	conn := dialDraft(t, h)

	resp, err := pb.NewWorkflowServiceClient(conn).DraftWorkflow(context.Background(),
		&pb.DraftWorkflowRequest{Description: "对目标做端口扫描"})
	if err != nil {
		t.Fatalf("DraftWorkflow RPC 本身失败: %v", err)
	}
	// "图没过校验"是**结果**不是命令失败：status 仍 OK，report 如实说。
	if st := resp.GetStatus(); st.GetCode() != "" {
		t.Fatalf("两轮都坏不该变成命令失败（那是结果）：%s / %s", st.GetCode(), st.GetMessage())
	}
	if resp.GetReport().GetOk() {
		t.Fatalf("坏图不该过校验")
	}
	if resp.GetAttempts() != 2 {
		t.Fatalf("应当试满两轮，得到 %d", resp.GetAttempts())
	}
	found := false
	for _, i := range resp.GetReport().GetIssues() {
		if strings.Contains(i.GetMessage(), "不存在的工具") {
			found = true
		}
	}
	if !found {
		t.Fatalf("问题清单应当点名没登记的工具：%v", resp.GetReport().GetIssues())
	}
}

func TestDraftWorkflowGuards(t *testing.T) {
	t.Run("空描述当场拒", func(t *testing.T) {
		h := newHarness(t)
		conn := dialDraft(t, h)
		resp, err := pb.NewWorkflowServiceClient(conn).DraftWorkflow(context.Background(),
			&pb.DraftWorkflowRequest{Description: "   "})
		if err != nil {
			t.Fatalf("RPC 本身失败: %v", err)
		}
		if st := resp.GetStatus(); st.GetCode() == "" || !strings.Contains(st.GetMessage(), "描述") {
			t.Fatalf("空描述应当被人话拒绝：%+v", st)
		}
	})
	t.Run("AI 进程不在 fail-closed", func(t *testing.T) {
		h := newHarness(t) // 不接 AI 子进程
		conn := dialDraft(t, h)
		resp, err := pb.NewWorkflowServiceClient(conn).DraftWorkflow(context.Background(),
			&pb.DraftWorkflowRequest{Description: "对目标做端口扫描"})
		if err != nil {
			t.Fatalf("RPC 本身失败: %v", err)
		}
		if st := resp.GetStatus(); st.GetCode() == "" || !strings.Contains(st.GetMessage(), "AI") {
			t.Fatalf("AI 不在应当人话说清：%+v", st)
		}
	})
	t.Run("生成不落库不建任务", func(t *testing.T) {
		h := newHarnessOpt(t, "draft-ok")
		waitAIReady(t, h)
		conn := dialDraft(t, h)
		before := time.Now()
		resp, err := pb.NewWorkflowServiceClient(conn).DraftWorkflow(context.Background(),
			&pb.DraftWorkflowRequest{Description: "对目标做端口扫描"})
		if err != nil {
			t.Fatalf("RPC 本身失败: %v", err)
		}
		_ = before
		if resp.GetStatus().GetCode() != "" {
			t.Fatalf("应当成功：%+v", resp.GetStatus())
		}
		list, _ := pb.NewWorkflowServiceClient(conn).ListWorkflows(context.Background(),
			&pb.ListWorkflowsRequest{})
		if len(list.GetWorkflows()) != 0 {
			t.Fatalf("生成不该落库：库里出现了 %d 条工作流", len(list.GetWorkflows()))
		}
	})
}
