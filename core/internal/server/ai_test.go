package server

import (
	"context"
	"testing"

	"google.golang.org/grpc"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/storage"
)

func createAISession(t *testing.T, conn *grpc.ClientConn, req *pb.CreateAISessionRequest) *pb.CreateAISessionResponse {
	t.Helper()
	resp, err := pb.NewAIServiceClient(conn).CreateAISession(context.Background(), req)
	if err != nil {
		t.Fatalf("建会话的 RPC 本身失败: %v", err)
	}
	return resp
}

// AI 对话账本的竖切最短路（服务层）：建 → 列 → 改名 →（灌消息）读消息 → 删。
//
// 这个用例验的是**接线**（服务注册没注册、Status 填没填、审计三段式过不过得去）——
// 这三件事出错的表现都是"界面上一片空白"，存储层单测抓不到。
func TestAISessionLedgerOverRPC(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	created := createAISession(t, conn, &pb.CreateAISessionRequest{Title: "外网资产分析"})
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("建会话返回错误 [%s] %s", code, created.GetStatus().GetMessage())
	}
	if created.GetSession().GetId() == "" || created.GetSession().GetCreatedAt() == "" {
		t.Fatalf("建会话必须回读真的那条（id 与创建时间都要有）: %+v", created.GetSession())
	}
	sessID := created.GetSession().GetId()

	// 消息从存储层灌（对外没有写消息的 RPC —— 唯一写者是对话编排，见 server/ai.go）
	m := storage.NewMessage(sessID, storage.AIMessageRoleUser, "现在有多少高危漏洞？")
	if err := h.store.AppendMessage(ctx, m); err != nil {
		t.Fatalf("灌消息失败: %v", err)
	}

	list, err := pb.NewAIServiceClient(conn).ListAISessions(ctx, &pb.ListAISessionsRequest{})
	if err != nil {
		t.Fatalf("列会话的 RPC 本身失败: %v", err)
	}
	if code := list.GetStatus().GetCode(); code != "" {
		t.Fatalf("列会话返回错误 [%s] %s", code, list.GetStatus().GetMessage())
	}
	if len(list.GetSessions()) != 1 {
		t.Fatalf("应有 1 场会话，实际 total=%d", list.GetPage().GetTotal())
	}
	got := list.GetSessions()[0]
	if got.GetId() != sessID || got.GetTitle() != "外网资产分析" {
		t.Fatalf("会话回读不一致: %+v", got)
	}
	if got.GetTokenUsed() != 0 {
		t.Fatalf("没配模型前 token 消耗应为 0（NewMessage 不带用量），实际 %d", got.GetTokenUsed())
	}

	renamed, err := pb.NewAIServiceClient(conn).RenameAISession(ctx,
		&pb.RenameAISessionRequest{Id: sessID, Title: "内网资产分析"})
	if err != nil {
		t.Fatalf("改名的 RPC 本身失败: %v", err)
	}
	if code := renamed.GetStatus().GetCode(); code != "" {
		t.Fatalf("改名返回错误 [%s] %s", code, renamed.GetStatus().GetMessage())
	}
	if renamed.GetSession().GetTitle() != "内网资产分析" {
		t.Fatalf("改名后标题不对: %+v", renamed.GetSession())
	}

	msgs, err := pb.NewAIServiceClient(conn).ListAIMessages(ctx,
		&pb.ListAIMessagesRequest{SessionId: sessID})
	if err != nil {
		t.Fatalf("读消息的 RPC 本身失败: %v", err)
	}
	if code := msgs.GetStatus().GetCode(); code != "" {
		t.Fatalf("读消息返回错误 [%s] %s", code, msgs.GetStatus().GetMessage())
	}
	if msgs.GetPage().GetTotal() != 1 || len(msgs.GetMessages()) != 1 {
		t.Fatalf("应有 1 条消息，实际 total=%d", msgs.GetPage().GetTotal())
	}
	if got := msgs.GetMessages()[0]; got.GetRole() != "user" || got.GetContent() != m.Content {
		t.Fatalf("消息回读不一致: %+v", got)
	}

	deleted, err := pb.NewAIServiceClient(conn).DeleteAISession(ctx,
		&pb.DeleteAISessionRequest{Id: sessID})
	if err != nil {
		t.Fatalf("删除的 RPC 本身失败: %v", err)
	}
	if code := deleted.GetStatus().GetCode(); code != "" {
		t.Fatalf("删除返回错误 [%s] %s", code, deleted.GetStatus().GetMessage())
	}
	if deleted.GetDeletedMessages() != 1 {
		t.Fatalf("删除应如实报告连带删掉的消息数（1），实际 %d", deleted.GetDeletedMessages())
	}

	// 删完之后：列表空、再删报 NOT_FOUND（不能"删除成功"却什么都没删）
	after, err := pb.NewAIServiceClient(conn).ListAISessions(ctx, &pb.ListAISessionsRequest{})
	if err != nil || after.GetPage().GetTotal() != 0 {
		t.Fatalf("删除后列表应为空，实际 total=%d err=%v", after.GetPage().GetTotal(), err)
	}
	again, err := pb.NewAIServiceClient(conn).DeleteAISession(ctx,
		&pb.DeleteAISessionRequest{Id: sessID})
	if err != nil {
		t.Fatalf("重复删除的 RPC 本身失败: %v", err)
	}
	if again.GetStatus().GetCode() == "" {
		t.Fatalf("重复删除应报 NOT_FOUND，实际通过了")
	}

	// 删除**不进审计链**（所有者拍板按需求原话执行，2026-09-27）——
	// 这条钉住"刻意的偏离"：哪天有人好心把它接回审计链，测试会拦下来
	// 逼他改需求原文或改这里。
	delRecords, total, qerr := h.auditLg.QueryRecords(ctx,
		audit.QueryFilter{EventType: "ai_session_deleted_intent", Limit: 50})
	if qerr != nil || total != 0 || len(delRecords) != 0 {
		t.Fatalf("删除不该留审计记录，实际 total=%d err=%v", total, qerr)
	}
}

// project_id 给了就必须真实存在：这里先拦出中文人话（外键也会拦，但报错不是人话）。
func TestAISessionCreateRejectsUnknownProject(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	resp := createAISession(t, conn, &pb.CreateAISessionRequest{ProjectId: "不存在的项目"})
	if resp.GetStatus().GetCode() == "" {
		t.Fatalf("绑到不存在的项目应当被拒绝，实际通过了")
	}

	// 真项目必须放行（可空项目 = 跨项目分析，是设计 §7.3.6 的明确口径，另一条用例已覆盖）
	pid := newProject(t, conn, "有授权的项目")
	ok := createAISession(t, conn, &pb.CreateAISessionRequest{Title: "项目内", ProjectId: pid})
	if code := ok.GetStatus().GetCode(); code != "" {
		t.Fatalf("绑真实项目被误拒 [%s] %s", code, ok.GetStatus().GetMessage())
	}
}

// 读一场**不存在**的会话的消息：报 NOT_FOUND（code 非空），不是空的"共 0 条"。
func TestAIListMessagesOfMissingSessionIsNotFound(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	resp, err := pb.NewAIServiceClient(conn).ListAIMessages(context.Background(),
		&pb.ListAIMessagesRequest{SessionId: "不存在的会话"})
	if err != nil {
		t.Fatalf("读消息的 RPC 本身失败: %v", err)
	}
	if resp.GetStatus().GetCode() == "" {
		t.Fatalf("不存在的会话应报 NOT_FOUND，而不是空的「共 0 条」")
	}
}

// **结构性断言**：CreateAISessionRequest 里**没有** id 字段。
//
// 会话 id 由**核心生成**（照 POC 哈希由核心算的同一先例：留一个字段再"忽略"的话，
// 下一个人很容易顺手接上客户端自报 id —— 那会破坏"id 是核心的事实"这个口径）。
func TestAICreateRequestHasNoIDField(t *testing.T) {
	_fields := (&pb.CreateAISessionRequest{}).ProtoReflect().Descriptor().Fields()
	for i := 0; i < _fields.Len(); i++ {
		switch string(_fields.Get(i).Name()) {
		case "id", "session_id":
			t.Fatalf("CreateAISessionRequest 里不该有 %q 字段：会话 id 由核心生成", _fields.Get(i).Name())
		}
	}
}
