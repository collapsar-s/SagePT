package server

import (
	"context"
	"testing"

	"google.golang.org/grpc"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
)

func installPoc(t *testing.T, conn *grpc.ClientConn, req *pb.InstallPocRequest) *pb.InstallPocResponse {
	t.Helper()
	resp, err := pb.NewPocServiceClient(conn).InstallPoc(context.Background(), req)
	if err != nil {
		t.Fatalf("登记 POC 的 RPC 本身失败: %v", err)
	}
	return resp
}

// POC 库的竖切最短路（服务层）：登记 → 列表 → 逐字段一致。
//
// 这个用例验的是**接线**（服务注册没注册、Status 填没填、数组列过得来过不去）——
// 这三件事出错的表现都是"界面上一片空白"，包内单测抓不到。
func TestPocInstallAndListOverRPC(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	resp := installPoc(t, conn, &pb.InstallPocRequest{
		Name:       "登录接口布尔盲注",
		Type:       "declarative-http",
		Definition: "id: demo\nsteps: []\n",
		Cve:        "CVE-2026-1234",
		Severity:   "high",
		ScopePorts: []int32{80, 443},
		Tags:       []string{"注入"},
	})
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("登记 POC 返回错误 [%s] %s", code, resp.GetStatus().GetMessage())
	}
	if resp.GetPoc().GetSha256() == "" {
		t.Fatalf("登记的 POC 必须带模板哈希 —— 这是「模板哈希登记」那条护栏")
	}

	list, err := pb.NewPocServiceClient(conn).ListPocs(ctx, &pb.ListPocsRequest{})
	if err != nil {
		t.Fatalf("列 POC 的 RPC 本身失败: %v", err)
	}
	if code := list.GetStatus().GetCode(); code != "" {
		t.Fatalf("列 POC 返回错误 [%s] %s", code, list.GetStatus().GetMessage())
	}
	if len(list.GetPocs()) != 1 {
		t.Fatalf("应有 1 条 POC，实际 %d", len(list.GetPocs()))
	}
	got := list.GetPocs()[0]
	if got.GetName() != "登录接口布尔盲注" || got.GetType() != "declarative-http" {
		t.Fatalf("回读不一致: %+v", got)
	}
	if len(got.GetScopePorts()) != 2 || got.GetScopePorts()[0] != 80 {
		t.Fatalf("声明端口没过来: %v", got.GetScopePorts())
	}
	if list.GetPage().GetTotal() != 1 {
		t.Fatalf("总数应为 1，实际 %d", list.GetPage().GetTotal())
	}
}

// **结构性断言**：请求消息里**没有** `sha256` 字段。
//
// 这是本项目"结构上不可能优于实现里记得忽略"的用法（先例：编辑漏洞不许改状态）。
// 留一个字段再在实现里丢掉的话，下一个人很容易顺手接上 ——
// 一接上"模板哈希登记"这条护栏就废了（客户端自报哈希 = 没校验）。
func TestPocInstallRequestHasNoHashField(t *testing.T) {
	_fields := (&pb.InstallPocRequest{}).ProtoReflect().Descriptor().Fields()
	for i := 0; i < _fields.Len(); i++ {
		switch string(_fields.Get(i).Name()) {
		case "sha256", "hash", "template_hash":
			t.Fatalf("InstallPocRequest 里不该有 %q 字段：哈希必须由核心算", _fields.Get(i).Name())
		}
	}
}

// 类型白名单在**服务层**也拦：界面传什么不算数（单点强制在核心）。
//
// ⚠️ `script` 那一行是**红线断言**（裁定 D-10）：脚本型 POC 等于开一个任意代码执行入口，
// 将来有人想加它时，这条会先红。
func TestPocInstallRejectsUnknownType(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	for _, bad := range []string{"script", "python", "nuclei-v2", ""} {
		resp := installPoc(t, conn, &pb.InstallPocRequest{
			Name: "类型不对的 POC", Type: bad, Definition: "id: x",
		})
		if resp.GetStatus().GetCode() == "" {
			t.Fatalf("类型「%s」应当被拒绝，实际通过了", bad)
		}
	}
}

// 既没有定义、也没有模板路径 → 拒绝（没有内容就无从计算哈希）。
func TestPocInstallRequiresContent(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	resp := installPoc(t, conn, &pb.InstallPocRequest{
		Name: "空壳 POC", Type: "declarative-http",
	})
	if resp.GetStatus().GetCode() == "" {
		t.Fatalf("没有任何内容的 POC 应当被拒绝")
	}
}

// 名称为空 → 拒绝。
func TestPocInstallRequiresName(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	resp := installPoc(t, conn, &pb.InstallPocRequest{
		Name: "   ", Type: "declarative-http", Definition: "id: x",
	})
	if resp.GetStatus().GetCode() == "" {
		t.Fatalf("名称为空的 POC 应当被拒绝")
	}
}

// 声明端口必须是端口号 —— 0 与 65536 都是打错，早拦比执行时才炸好。
func TestPocInstallRejectsBadPort(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	for _, bad := range []int32{0, -1, 65536} {
		resp := installPoc(t, conn, &pb.InstallPocRequest{
			Name: "端口不对的 POC", Type: "declarative-tcp",
			Definition: "id: x", ScopePorts: []int32{bad},
		})
		if resp.GetStatus().GetCode() == "" {
			t.Fatalf("端口 %d 应当被拒绝", bad)
		}
	}
}

// 列表分页：游标是"已返回条数"的偏移量，翻到底不再给游标。
func TestPocListPaging(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	client := pb.NewPocServiceClient(conn)

	for _, name := range []string{"p1", "p2", "p3"} {
		resp := installPoc(t, conn, &pb.InstallPocRequest{
			Name: name, Type: "declarative-http", Definition: "id: " + name,
		})
		if code := resp.GetStatus().GetCode(); code != "" {
			t.Fatalf("登记 %s 失败 [%s] %s", name, code, resp.GetStatus().GetMessage())
		}
	}

	first, err := client.ListPocs(context.Background(), &pb.ListPocsRequest{
		Page: &pb.PageRequest{PageSize: 2},
	})
	if err != nil {
		t.Fatalf("第一页 RPC 失败: %v", err)
	}
	if len(first.GetPocs()) != 2 {
		t.Fatalf("第一页应有 2 条，实际 %d", len(first.GetPocs()))
	}
	if first.GetPage().GetNextCursor() == "" {
		t.Fatalf("还有下一页时应当给游标")
	}
	if first.GetPage().GetTotal() != 3 {
		t.Fatalf("总数应为 3，实际 %d", first.GetPage().GetTotal())
	}

	second, err := client.ListPocs(context.Background(), &pb.ListPocsRequest{
		Page: &pb.PageRequest{PageSize: 2, Cursor: first.GetPage().GetNextCursor()},
	})
	if err != nil {
		t.Fatalf("第二页 RPC 失败: %v", err)
	}
	if len(second.GetPocs()) != 1 {
		t.Fatalf("第二页应有 1 条，实际 %d", len(second.GetPocs()))
	}
	if second.GetPage().GetNextCursor() != "" {
		t.Fatalf("已经是最后一页，不该再给游标")
	}
}

// 列表的过滤条件在服务层也校验（传了非法类型不该静默返回全部）。
func TestPocListRejectsBadFilter(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	resp, err := pb.NewPocServiceClient(conn).ListPocs(context.Background(),
		&pb.ListPocsRequest{Type: "script"})
	if err != nil {
		t.Fatalf("RPC 本身失败: %v", err)
	}
	if resp.GetStatus().GetCode() == "" {
		t.Fatalf("用非法类型筛选应当报错，而不是当成「没有筛选」返回全部")
	}
}
