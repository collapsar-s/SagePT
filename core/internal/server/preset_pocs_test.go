package server

import (
	"context"
	"regexp"
	"strings"
	"testing"
	"time"

	"google.golang.org/grpc"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

// 预置规则本体：数量、字段合法性、以及两条**产品红线**。
//
// ⚠️ 这条测试的价值不在"能跑"，而在**它守着的东西**：
//
//	① 首批 15~20 条（需求 REQ-VULN-01 F1 的原文数量）；
//	② **只发查询、不提交数据** —— 预置规则是随程序发出去的，一旦有一条写了
//	   POST / body，任何使用者点一下「导入」就带上了一条会改目标数据的规则；
//	③ 本批**不预置 nuclei 型**（需求 Q1 的倾向）。
func TestPresetPocsAllValid(t *testing.T) {
	rules, err := LoadPresetPocs()
	if err != nil {
		t.Fatalf("预置规则读不出来（清单与文件对不上、或某条本体不合法）: %v", err)
	}
	if len(rules) < 15 || len(rules) > 20 {
		t.Fatalf("首批预置规则应为 15~20 条（REQ-VULN-01 F1），实际 %d 条", len(rules))
	}

	methodRe := regexp.MustCompile(`method:\s*(\w+)`)
	for _, r := range rules {
		if !storage.ValidPocType(r.Type) {
			t.Errorf("%s 的类型 %q 不在三种之内", r.File, r.Type)
		}
		if !storage.ValidVulnSeverity(r.Severity) {
			t.Errorf("%s 的严重程度 %q 不是五档之一", r.File, r.Severity)
		}
		if strings.TrimSpace(r.Name) == "" || strings.TrimSpace(r.Definition) == "" {
			t.Errorf("%s 缺名字或本体", r.File)
		}
		if r.Type == storage.PocTypeNuclei {
			t.Errorf("%s 是 nuclei 型 —— 本批明确不预置（Q1：模板在使用者磁盘上，平台不替他落地文件）", r.File)
		}
		// 「不提交数据」：本体的文本层面就不许出现 body，方法只许 GET / HEAD。
		// （预置规则是我们自己写的，所以查文本是站得住的；执行器的字段表另有一套严格校验。）
		if strings.Contains(r.Definition, "body:") {
			t.Errorf("%s 带了 body —— 预置规则只发查询、不提交数据", r.File)
		}
		for _, m := range methodRe.FindAllStringSubmatch(r.Definition, -1) {
			if m[1] != "GET" && m[1] != "HEAD" {
				t.Errorf("%s 用了 %s —— 预置规则只允许 GET / HEAD", r.File, m[1])
			}
		}
	}
}

// 预置规则文件都要有名字 —— 名字在**清单**里（规则本体按设计 §6.2.5 的字段表，
// 没有"显示名"这个字段），这里顺带确认清单确实被读进来了。
func TestPresetPocsHaveNames(t *testing.T) {
	rules, err := LoadPresetPocs()
	if err != nil {
		t.Fatalf("预置规则读不出来: %v", err)
	}
	seen := map[string]bool{}
	for _, r := range rules {
		if seen[r.Name] {
			t.Errorf("预置规则有重名：%q", r.Name)
		}
		seen[r.Name] = true
	}
}

func importPresets(t *testing.T, conn *grpc.ClientConn) *pb.ImportPresetPocsResponse {
	t.Helper()
	resp, err := pb.NewPocServiceClient(conn).ImportPresetPocs(
		context.Background(), &pb.ImportPresetPocsRequest{})
	if err != nil {
		t.Fatalf("导入预置规则的 RPC 本身失败: %v", err)
	}
	return resp
}

// 导入幂等：第一次装进去，第二次**全部跳过**，库里条数不翻倍。
//
// 这是需求 REQ-VULN-01 的验收项之一："再点一次导入：条数不增，提示已存在跳过"。
func TestImportPresetPocsIsIdempotent(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	client := pb.NewPocServiceClient(conn)

	first := importPresets(t, conn)
	if code := first.GetStatus().GetCode(); code != "" {
		t.Fatalf("首次导入报错 [%s] %s", code, first.GetStatus().GetMessage())
	}
	if int(first.GetInstalled()) != int(first.GetTotal()) {
		t.Fatalf("首次导入应把全部 %d 条都装进去，实际装了 %d 条（失败 %d 条）",
			first.GetTotal(), first.GetInstalled(), len(first.GetFailed()))
	}
	if first.GetSkipped() != 0 {
		t.Fatalf("首次导入不该有「跳过」，实际 %d 条", first.GetSkipped())
	}
	if len(first.GetFailed()) != 0 {
		t.Fatalf("预置规则不该有导入失败的：%v", first.GetFailed())
	}

	second := importPresets(t, conn)
	if code := second.GetStatus().GetCode(); code != "" {
		t.Fatalf("二次导入报错 [%s] %s", code, second.GetStatus().GetMessage())
	}
	if second.GetInstalled() != 0 {
		t.Fatalf("二次导入不该新增，实际新增 %d 条", second.GetInstalled())
	}
	if second.GetSkipped() != first.GetTotal() {
		t.Fatalf("二次导入应全部跳过（%d 条），实际跳过 %d 条",
			first.GetTotal(), second.GetSkipped())
	}

	// 库里真的只有 total 条 —— 不是"报了个数字，库却翻倍了"。
	list, err := client.ListPocs(ctx, &pb.ListPocsRequest{})
	if err != nil {
		t.Fatalf("列 POC 失败: %v", err)
	}
	if list.GetPage().GetTotal() != int64(first.GetTotal()) {
		t.Fatalf("库里应有 %d 条，实际 %d 条（幂等没兜住）",
			first.GetTotal(), list.GetPage().GetTotal())
	}
}

// 预置规则带着来源标记入库 —— 界面靠它区分「预置 / 自建」，使用者靠它"清理"。
//
// ⚠️ 标记用**标签**而不是名称前缀：名称会进漏洞记录（命中时 `vulns.title` 就是规则名），
// 加前缀等于让每条预置规则扫出来的漏洞标题都带噪声。见 `preset_pocs.go` 的 `presetTag`。
func TestImportPresetPocsTagsThemAsPreset(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	if resp := importPresets(t, conn); resp.GetStatus().GetCode() != "" {
		t.Fatalf("导入失败 [%s] %s", resp.GetStatus().GetCode(), resp.GetStatus().GetMessage())
	}
	list, err := pb.NewPocServiceClient(conn).ListPocs(context.Background(), &pb.ListPocsRequest{})
	if err != nil {
		t.Fatalf("列 POC 失败: %v", err)
	}
	for _, p := range list.GetPocs() {
		found := false
		for _, tag := range p.GetTags() {
			if tag == presetTag {
				found = true
			}
		}
		if !found {
			t.Fatalf("预置规则「%s」没有带来源标签 %q，界面就分不出预置与自建", p.GetName(), presetTag)
		}
		if p.GetSha256() == "" {
			t.Fatalf("预置规则「%s」没有模板哈希 —— 那条护栏对预置也要成立", p.GetName())
		}
	}
}

// 删除：真的从库里删掉；不存在要**如实报错**（不能报"删除成功"却什么都没删）。
func TestDeletePocRemovesRowAndRejectsMissing(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	client := pb.NewPocServiceClient(conn)
	ctx := context.Background()

	installed := installPoc(t, conn, &pb.InstallPocRequest{
		Name: "待删除的规则", Type: "declarative-http",
		Definition: "id: to-delete\nsteps: []\n", Severity: "low",
	})
	if code := installed.GetStatus().GetCode(); code != "" {
		t.Fatalf("登记失败 [%s] %s", code, installed.GetStatus().GetMessage())
	}
	pid := installed.GetPoc().GetId()

	if resp, err := client.DeletePoc(ctx, &pb.DeletePocRequest{Id: pid}); err != nil {
		t.Fatalf("删除的 RPC 本身失败: %v", err)
	} else if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("删除失败 [%s] %s", code, resp.GetStatus().GetMessage())
	}

	list, err := client.ListPocs(ctx, &pb.ListPocsRequest{})
	if err != nil {
		t.Fatalf("列 POC 失败: %v", err)
	}
	if list.GetPage().GetTotal() != 0 {
		t.Fatalf("删完之后库里应无规则，实际 %d 条", list.GetPage().GetTotal())
	}

	second, err := client.DeletePoc(ctx, &pb.DeletePocRequest{Id: pid})
	if err != nil {
		t.Fatalf("二次删除的 RPC 本身失败: %v", err)
	}
	if second.GetStatus().GetCode() != status.CodeNotFound {
		t.Fatalf("删一条不存在的应报 NOT_FOUND，实际 [%s] %s",
			second.GetStatus().GetCode(), second.GetStatus().GetMessage())
	}

	if resp, err := client.DeletePoc(ctx, &pb.DeletePocRequest{Id: "  "}); err != nil {
		t.Fatalf("空 id 的 RPC 本身失败: %v", err)
	} else if resp.GetStatus().GetCode() == "" {
		t.Fatalf("空 POC 编号应当被拒绝")
	}
}

// 删除要留痕，而且审计里要有**删除前的快照** —— 行删掉之后，那是唯一答得出
// "删的是哪条规则"的地方（这也是"可以硬删、不必做成标记删除"的全部依据）。
func TestDeletePocKeepsSnapshotInAuditChain(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	client := pb.NewPocServiceClient(conn)
	ctx := context.Background()

	installed := installPoc(t, conn, &pb.InstallPocRequest{
		Name: "留痕用的规则", Type: "declarative-http",
		Definition: "id: keep-audit\nsteps: []\n", Severity: "medium",
		ScopePorts: []int32{8080}, Tags: []string{"验收"},
	})
	pid, hash := installed.GetPoc().GetId(), installed.GetPoc().GetSha256()
	if _, err := client.DeletePoc(ctx, &pb.DeletePocRequest{Id: pid}); err != nil {
		t.Fatalf("删除的 RPC 本身失败: %v", err)
	}

	// 审计是**异步落账**的（提交进队列，链由后台循环写），所以这里等一会儿再查。
	var found bool
	var gotDetail string
	for i := 0; i < 40 && !found; i++ {
		time.Sleep(50 * time.Millisecond)
		recs, _, qerr := h.auditLg.QueryRecords(ctx, audit.QueryFilter{
			EventType: "poc_deleted_intent",
		})
		if qerr != nil {
			t.Fatalf("查审计失败: %v", qerr)
		}
		for _, r := range recs {
			if r.Target == "留痕用的规则" {
				found, gotDetail = true, r.Detail
			}
		}
	}
	if !found {
		t.Fatalf("审计链里查不到删除记录（删除必须留痕）")
	}
	for _, want := range []string{"留痕用的规则", "declarative-http", hash, "8080"} {
		if !strings.Contains(gotDetail, want) {
			t.Fatalf("删除记录里缺 %q —— 删完就只剩一个 id 的话，答不出删的是哪条。实际：%s",
				want, gotDetail)
		}
	}
	if !strings.Contains(gotDetail, `"preset":false`) {
		t.Fatalf("删除记录要能区分预置与自建（预置删了下次导入会被补回来）。实际：%s", gotDetail)
	}
}

// 需求 REQ-VULN-01 里那条**此前不适用**的验收：删掉一条预置规则、再导入**只补回那一条**。
//
// 为什么它以前执行不了：本仓当时**没有任何删除 POC 的能力**。现在有了。
func TestDeletePresetThenReimportRestoresOnlyThatOne(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	client := pb.NewPocServiceClient(conn)
	ctx := context.Background()

	first := importPresets(t, conn)
	if code := first.GetStatus().GetCode(); code != "" {
		t.Fatalf("首次导入失败 [%s] %s", code, first.GetStatus().GetMessage())
	}
	total := int(first.GetTotal())

	list, err := client.ListPocs(ctx, &pb.ListPocsRequest{})
	if err != nil {
		t.Fatalf("列 POC 失败: %v", err)
	}
	// 删一条**预置**规则（F4：预置与自建同等可删，不做保护性锁定）。
	var victimID, victimName string
	for _, p := range list.GetPocs() {
		for _, tag := range p.GetTags() {
			if tag == presetTag {
				victimID, victimName = p.GetId(), p.GetName()
			}
		}
		if victimID != "" {
			break
		}
	}
	if victimID == "" {
		t.Fatalf("库里找不到带预置标记的规则")
	}
	if resp, err := client.DeletePoc(ctx, &pb.DeletePocRequest{Id: victimID}); err != nil {
		t.Fatalf("删除预置规则的 RPC 本身失败: %v", err)
	} else if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("预置规则应当可以删（F4），实际被拒 [%s] %s",
			code, resp.GetStatus().GetMessage())
	}

	again := importPresets(t, conn)
	if again.GetInstalled() != 1 {
		t.Fatalf("再导入应当**只补回被删的那一条**，实际补了 %d 条", again.GetInstalled())
	}
	if int(again.GetSkipped()) != total-1 {
		t.Fatalf("其余 %d 条应当全部跳过，实际跳过 %d 条", total-1, again.GetSkipped())
	}
	after, err := client.ListPocs(ctx, &pb.ListPocsRequest{})
	if err != nil {
		t.Fatalf("列 POC 失败: %v", err)
	}
	if int(after.GetPage().GetTotal()) != total {
		t.Fatalf("补回之后库里应回到 %d 条，实际 %d 条", total, after.GetPage().GetTotal())
	}
	back := false
	for _, p := range after.GetPocs() {
		if p.GetName() == victimName {
			back = true
		}
	}
	if !back {
		t.Fatalf("被删的「%s」没有补回来", victimName)
	}
}

// 手工登记同一份内容第二次 → **明确报错并点名**，库里仍只有一条。
//
// 为什么不是"静默跳过"：手工登记是人在操作，静默跳过会让人以为"又存了一条"；
// 而"库里两条一模一样、名字不同"是最难排查的一类脏数据。
// （预置导入那条路相反：重复点按钮不该报错，计为"跳过"。）
func TestInstallPocRejectsDuplicateContent(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	req := &pb.InstallPocRequest{
		Name: "重复内容检测", Type: "declarative-http",
		Definition: "id: dup\nsteps: []\n", Severity: "low",
	}
	if resp := installPoc(t, conn, req); resp.GetStatus().GetCode() != "" {
		t.Fatalf("首次登记就失败 [%s] %s", resp.GetStatus().GetCode(), resp.GetStatus().GetMessage())
	}
	second := installPoc(t, conn, req)
	if second.GetStatus().GetCode() != status.CodeAlreadyExists {
		t.Fatalf("同一份内容再次登记应报「已存在」，实际 [%s] %s",
			second.GetStatus().GetCode(), second.GetStatus().GetMessage())
	}
	if !strings.Contains(second.GetStatus().GetMessage(), "重复内容检测") {
		t.Fatalf("报错要点名是哪一条，实际：%s", second.GetStatus().GetMessage())
	}

	// 换个名字、内容还是那份 → 仍然算重复（判的是内容，不是名字）。
	renamed := &pb.InstallPocRequest{
		Name: "换个名字的同一份内容", Type: "declarative-http",
		Definition: req.GetDefinition(), Severity: "low",
	}
	if resp := installPoc(t, conn, renamed); resp.GetStatus().GetCode() == "" {
		t.Fatalf("换名字不该绕过判重（判的是内容哈希）")
	}

	list, err := pb.NewPocServiceClient(conn).ListPocs(ctx, &pb.ListPocsRequest{})
	if err != nil {
		t.Fatalf("列 POC 失败: %v", err)
	}
	if list.GetPage().GetTotal() != 1 {
		t.Fatalf("库里应仍只有 1 条，实际 %d 条", list.GetPage().GetTotal())
	}
}
