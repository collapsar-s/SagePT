package server

import (
	"context"
	"database/sql"
	"strings"
	"testing"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/storage"
)

// 预置样例数据本身必须自洽 —— 它随二进制发布（go:embed），坏一条的后果是
// "装上就该有的东西少了一条，而他不知道为什么"。
func TestPayloadSamplesAreSelfConsistent(t *testing.T) {
	if len(payloadSamplesJSON) == 0 {
		t.Fatal("payload_samples.json 没打进二进制")
	}
	file, err := parsePayloadImport(payloadSamplesJSON)
	if err != nil {
		t.Fatalf("预置样例解析失败: %v", err)
	}
	if len(file.Payloads) == 0 || len(file.Tools) == 0 {
		t.Fatalf("预置样例两类都要有: payloads=%d tools=%d", len(file.Payloads), len(file.Payloads))
	}
	if file.Meta.Source == "" || file.Meta.License == "" {
		t.Fatalf("预置样例必须自带出处声明（R-3）: %+v", file.Meta)
	}
	withPlaceholder := 0
	for _, p := range file.Payloads {
		if strings.Contains(p.Content, "{{目标}}") {
			withPlaceholder++
		}
		if p.Extra["source"] != file.Meta.Source || p.Extra["license"] != file.Meta.License {
			t.Errorf("样例「%s」的条目级出处缺失（R-3）", p.Title)
		}
		if p.SubCategory == "" {
			t.Errorf("样例「%s」缺子分类 —— 分类树第二级靠它", p.Title)
		}
	}
	// 归一化的产物：样例里应能看到 {{目标}} 占位符（全量 1052 处，样例必然覆盖）。
	if withPlaceholder == 0 {
		t.Fatal("样例里没有任何 {{目标}} 占位符 —— 归一化没生效")
	}
	for _, tl := range file.Tools {
		if len(tl.Commands) == 0 {
			t.Errorf("工具「%s」没有命令 —— 那它的条目只是个空壳", tl.ToolName)
		}
	}
}

// 速查台 B2 的竖切最短路（服务层）：种子装一次 → 分类树 → 列表/搜索 → 详情
// → 导入（预览/合并幂等/覆盖）→ 审计链。
func TestPayloadQuickRefLifecycleOverRPC(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	cli := pb.NewKnowledgeServiceClient(conn)

	// ① 种子：首次启动装一次；再跑一次 = 0（标记生效）。
	n, serr := SeedPayloadSamples(ctx, h.deps)
	if serr != nil {
		t.Fatalf("种子装入失败: %s", serr.Message)
	}
	if n == 0 {
		t.Fatal("种子装入条数不应为 0")
	}
	if n2, serr := SeedPayloadSamples(ctx, h.deps); serr != nil || n2 != 0 {
		t.Fatalf("种子应只装一次: n2=%d err=%v", n2, serr)
	}

	// ② 分类树：payload 有子分类、工具只有一级，计数 > 0。
	pc, err := cli.ListPayloadCategories(ctx, &pb.ListPayloadCategoriesRequest{Kind: "payload"})
	if err != nil || pc.GetStatus().GetCode() != "" {
		t.Fatalf("ListPayloadCategories(payload) 失败: %v %s", err, pc.GetStatus().GetMessage())
	}
	if len(pc.GetCategories()) == 0 {
		t.Fatal("payload 分类树不应为空（种子刚装进去）")
	}
	haveSub := false
	for _, c := range pc.GetCategories() {
		if c.GetCount() <= 0 {
			t.Fatalf("分类计数不能为 0: %+v", c)
		}
		if c.GetSubcategory() != "" {
			haveSub = true
		}
	}
	if !haveSub {
		t.Fatal("payload 分类树应有子分类")
	}
	tc, err := cli.ListPayloadCategories(ctx, &pb.ListPayloadCategoriesRequest{Kind: "tool"})
	if err != nil || tc.GetStatus().GetCode() != "" || len(tc.GetCategories()) == 0 {
		t.Fatalf("ListPayloadCategories(tool) 失败: %v", err)
	}
	for _, c := range tc.GetCategories() {
		if c.GetSubcategory() != "" {
			t.Fatalf("工具分类只有一级: %+v", c)
		}
	}
	if bad, err := cli.ListPayloadCategories(ctx, &pb.ListPayloadCategoriesRequest{Kind: "bogus"}); err != nil ||
		bad.GetStatus().GetCode() == "" {
		t.Fatalf("不认识的 kind 应报错: %v", err)
	}

	// ③ 列表 + 搜索：无过滤全量；关键字命中标题与命令正文。
	list, err := cli.ListPayloadItems(ctx, &pb.ListPayloadItemsRequest{Kind: "payload"})
	if err != nil || list.GetStatus().GetCode() != "" || len(list.GetItems()) == 0 {
		t.Fatalf("列载荷失败: %v", err)
	}
	for _, it := range list.GetItems() {
		if it.GetSyncStatus() != "synced" {
			t.Fatalf("B3 种子应同事务同步为 synced: %+v", it)
		}
	}
	// 投影落位（G-2/G-3）：主表 42 条，投影文档也 42 份（平台目录归属）。
	// P4/P5：这些投影是平台目录（owner_kind=platform、未发布为可选版本），
	// 不出现在项目允许知识集合里 —— 项目页只看到系统/已选平台版本/本项目知识。
	projectionCount := func() int64 {
		t.Helper()
		var count int64
		if err := h.store.Reader().QueryRowContext(ctx,
			`SELECT COUNT(*) FROM knowledge_docs WHERE owner_kind = 'platform' AND source_type = 'sync'`).
			Scan(&count); err != nil {
			t.Fatalf("读投影文档数失败: %v", err)
		}
		return count
	}
	docsAfterSeed := projectionCount()
	if docsAfterSeed != int64(n) {
		t.Fatalf("投影文档数应与种子条数一致: docs=%d seeded=%d", docsAfterSeed, n)
	}
	docList, err := cli.ListKnowledgeDocs(ctx, &pb.ListKnowledgeDocsRequest{})
	if err != nil || docList.GetStatus().GetCode() != "" {
		t.Fatalf("列知识文档失败: %v", err)
	}
	if got := docList.GetPage().GetTotal(); got != 0 {
		t.Fatalf("未选平台版本的当前项目不应看到平台目录投影文档: %d", got)
	}
	byKw, err := cli.ListPayloadItems(ctx, &pb.ListPayloadItemsRequest{Kind: "payload", Keyword: "MySQL"})
	if err != nil || len(byKw.GetItems()) == 0 {
		t.Fatalf("关键字搜索应命中: %v", err)
	}
	toolKw, err := cli.ListPayloadItems(ctx, &pb.ListPayloadItemsRequest{Kind: "tool", Keyword: "TCP"})
	if err != nil || len(toolKw.GetItems()) == 0 {
		t.Fatalf("工具命令正文搜索应命中: %v", err)
	}
	// 占位符要原样存在（归一化产物）—— 界面的变量替换靠它。
	toolList, err := cli.ListPayloadItems(ctx, &pb.ListPayloadItemsRequest{Kind: "tool", Keyword: "{{目标}}"})
	if err != nil || len(toolList.GetItems()) == 0 {
		t.Fatal("命令里应存在 {{目标}} 占位符（归一化口径）")
	}

	// ④ 详情：payload 与 tool 二选一，字段回得来。
	first := list.GetItems()[0]
	det, err := cli.GetPayloadDetail(ctx, &pb.GetPayloadDetailRequest{Kind: "payload", Id: first.GetId()})
	if err != nil || det.GetStatus().GetCode() != "" {
		t.Fatalf("载荷详情失败: %v", err)
	}
	if det.GetPayload().GetContent() == "" || det.GetPayload().GetExtra() == "" {
		t.Fatalf("载荷详情缺正文或 extra: %+v", det.GetPayload())
	}
	if det.GetTool() != nil {
		t.Fatal("payload 详情不应带回 tool 对象（不返回空壳冒充数据）")
	}
	if det.GetPayload().GetKbDocId() == "" {
		t.Fatal("种子条目的详情应带投影文档 id（G-7 双向可查）")
	}
	tl, err := cli.ListPayloadItems(ctx, &pb.ListPayloadItemsRequest{Kind: "tool"})
	if err != nil || len(tl.GetItems()) == 0 {
		t.Fatalf("列工具失败: %v", err)
	}
	tdet, err := cli.GetPayloadDetail(ctx, &pb.GetPayloadDetailRequest{Kind: "tool", Id: tl.GetItems()[0].GetId()})
	if err != nil || tdet.GetStatus().GetCode() != "" {
		t.Fatalf("工具详情失败: %v", err)
	}
	if tdet.GetTool().GetCommands() == "" {
		t.Fatal("工具详情缺命令 JSON")
	}
	if miss, err := cli.GetPayloadDetail(ctx, &pb.GetPayloadDetailRequest{Kind: "payload", Id: "nope"}); err != nil ||
		miss.GetStatus().GetCode() != "NOT_FOUND" {
		t.Fatalf("不存在的详情应 NOT_FOUND: %v %+v", err, miss.GetStatus())
	}

	// ⑤ 导入：预览 → 合并（幂等）→ 覆盖。
	importJSON := []byte(`{
	  "meta": {"source":"Payloader","source_version":"2.0.1","license":"AGPL-3.0",
	           "upstream_url":"https://github.com/3516634930/Payloader"},
	  "payloads": [{"external_id":"sqli-mysql-basic","title":"MySQL 联合查询验证",
	                "category":"SQL/NoSQL注入","subcategory":"MySQL UNION 与元数据",
	                "tags":["sqli"],"platform":"all","difficulty":"intermediate",
	                "content":"步骤\n' UNION SELECT NULL--",
	                "waf_variants":[{"title":"内联注释","command":"/*!UNION*/ SELECT 1--"}]}],
	  "tools": [{"external_id":"nmap","tool_name":"Nmap","category":"信息收集",
	             "commands":[{"title":"TCP扫描","command":"nmap -sT {{目标}}"}]}]
	}`)
	// 预览：样例里已有同 id → skipped 应为 1+1，且不写任何行。
	preview, err := cli.ImportPayloadData(ctx, &pb.ImportPayloadDataRequest{
		DryRun: true, Mode: "merge", Data: importJSON,
	})
	if err != nil || preview.GetStatus().GetCode() != "" {
		t.Fatalf("预览失败: %v %s", err, preview.GetStatus().GetMessage())
	}
	if preview.GetPayloadsSkipped() != 1 || preview.GetToolsSkipped() != 1 {
		t.Fatalf("预览的冲突计数不符: %+v", preview)
	}
	if preview.GetPayloadsWritten() != 0 || preview.GetToolsWritten() != 0 {
		t.Fatalf("预览不应计数为已写: %+v", preview)
	}
	// 合并：全部跳过（幂等，重复导入不翻倍）。
	merged, err := cli.ImportPayloadData(ctx, &pb.ImportPayloadDataRequest{
		Mode: "merge", Data: importJSON,
	})
	if err != nil || merged.GetStatus().GetCode() != "" {
		t.Fatalf("合并导入失败: %v", err)
	}
	if merged.GetPayloadsWritten() != 0 || merged.GetToolsWritten() != 0 ||
		merged.GetPayloadsSkipped() != 1 || merged.GetToolsSkipped() != 1 {
		t.Fatalf("合并导入应全跳过: %+v", merged)
	}
	// G-4 幂等（投影面）：全跳过的导入不许让投影文档翻倍。
	if got := projectionCount(); got != docsAfterSeed {
		t.Fatalf("重复导入不应产生重复投影: %d → %d", docsAfterSeed, got)
	}
	// 新条目 + 覆盖：新条目写入、旧条目（样例里的 sqli-mysql-basic）整条替换且 id 不变。
	var seededID string
	for _, it := range list.GetItems() {
		if it.GetExternalId() == "sqli-mysql-basic" {
			seededID = it.GetId()
		}
	}
	if seededID == "" {
		t.Fatal("样例里应有 external_id=sqli-mysql-basic 的条目")
	}
	importJSON2 := []byte(`{
	  "meta": {"source":"Payloader","license":"AGPL-3.0","upstream_url":"https://x"},
	  "payloads": [{"external_id":"sqli-mysql-basic","title":"覆盖后的标题",
	                "category":"SQL/NoSQL注入","content":"新正文 {{目标}}"},
	               {"external_id":"new-item","title":"新条目","category":"XSS跨站脚本","content":"<script>alert(1)</script>"}],
	  "tools": []
	}`)
	ow, err := cli.ImportPayloadData(ctx, &pb.ImportPayloadDataRequest{
		Mode: "overwrite", Data: importJSON2,
	})
	if err != nil || ow.GetStatus().GetCode() != "" {
		t.Fatalf("覆盖导入失败: %v", err)
	}
	if ow.GetPayloadsWritten() != 2 || ow.GetPayloadsTotal() != 2 {
		t.Fatalf("覆盖导入应写 2 条: %+v", ow)
	}
	after, err := cli.GetPayloadDetail(ctx, &pb.GetPayloadDetailRequest{
		Kind: "payload", Id: seededID})
	if err != nil || after.GetStatus().GetCode() != "" {
		t.Fatalf("覆盖后读详情失败: %v", err)
	}
	if after.GetPayload().GetTitle() != "覆盖后的标题" || after.GetPayload().GetId() != seededID {
		t.Fatalf("覆盖应替换内容且保留 id: title=%q", after.GetPayload().GetTitle())
	}
	if after.GetPayload().GetSyncStatus() != "synced" || after.GetPayload().GetKbDocId() == "" {
		t.Fatalf("覆盖后应重走同步入口: status=%s kb_doc_id=%q",
			after.GetPayload().GetSyncStatus(), after.GetPayload().GetKbDocId())
	}

	// G-6 修改即重写（投影面）：覆盖条目复用旧投影（不新增），只有新条目
	// new-item 多出一份。P4/P5：这些投影是平台目录（未发布为可选版本），
	// 不在项目允许知识集合里，因此用存储层核对投影文档本身。
	if got := projectionCount(); got != docsAfterSeed+1 {
		t.Fatalf("覆盖不应给旧条目新增投影: %d → %d", docsAfterSeed, got)
	}
	projected, found, perr := h.deps.Store.GetKnowledgeDocBySource(ctx,
		storage.KnowledgeSourceSync, seededID)
	if perr != nil || !found {
		t.Fatalf("覆盖后应能按来源查到投影文档: %v found=%v", perr, found)
	}
	if !strings.Contains(projected.Title, "覆盖后的标题") {
		t.Fatalf("投影文档应随覆盖重写标题: %q", projected.Title)
	}
	if !strings.Contains(projected.Meta, "AGPL-3.0") {
		t.Fatalf("投影 meta 应带出处（R-3）: %s", projected.Meta)
	}

	// 对账（§4.4）：无变更重跑 = 全零（幂等）；删光一份投影再跑 = 自动补回
	//（首轮对账补 B2 数据的同一机制）。
	if res, rerr := ReconcilePayloadProjections(ctx, h.deps); rerr != nil ||
		res.Changed() || res.Failed != 0 {
		t.Fatalf("无变更对账应全零: %+v err=%v", res, rerr)
	}
	docID := after.GetPayload().GetKbDocId()
	if gd, gerr := cli.DeleteKnowledgeDoc(ctx, &pb.DeleteKnowledgeDocRequest{Id: docID}); gerr != nil ||
		gd.GetStatus().GetCode() == "" {
		t.Fatal("投影文档不许从台账直接删（主表行还在，删除守卫应拒绝）")
	}
	// 绕过守卫的残局（模拟外部动库）：存储层直删投影 → 对账自动补回
	//（首轮对账补 B2 数据走的是同一机制）。
	if derr := h.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, err := h.deps.Store.DeleteKnowledgeDocTx(ctx, tx, docID)
		return err
	}); derr != nil {
		t.Fatalf("直删投影失败: %v", derr)
	}
	res, rerr := ReconcilePayloadProjections(ctx, h.deps)
	if rerr != nil || res.Backfilled != 1 || res.Failed != 0 {
		t.Fatalf("对账应补回被删的投影: %+v err=%v", res, rerr)
	}
	if _, found, _ := h.deps.Store.GetKnowledgeDocBySource(ctx,
		storage.KnowledgeSourceSync, seededID); !found {
		t.Fatal("对账后投影应已补回")
	}

	// ⑥ 文件级坏数据：缺出处声明 / 坏 mode / 坏 JSON → 一律 INVALID_ARGUMENT 且不写。
	// （⑧ 起"条目缺正文"不再整批拒——降级为坏条目点名跳过，见下面 ⑧。）
	for _, tc := range []struct {
		name string
		data string
		mode string
	}{
		{"缺出处", `{"payloads":[{"external_id":"a","title":"t","category":"c","content":"x"}]}`, "merge"},
		{"坏 mode", `{"meta":{"source":"s","license":"l"},"payloads":[],"tools":[]}`, "upsert"},
		{"坏 JSON", `{oops`, "merge"},
	} {
		bad, err := cli.ImportPayloadData(ctx, &pb.ImportPayloadDataRequest{
			Mode: tc.mode, Data: []byte(tc.data),
		})
		if err != nil || bad.GetStatus().GetCode() == "" {
			t.Fatalf("%s 的导入应被拒: %v %+v", tc.name, err, bad.GetStatus())
		}
	}

	// ⑧ 导入预检：坏条目不进库、不连累好条目；预检与落库是同一套校验
	//（storage.Validate*Row）。3 坏（载荷缺正文 / 工具缺名 / 工具无命令条目）
	// + 3 好 → 3 进 3 点名。
	preJSON := []byte(`{
	  "meta": {"source":"Payloader","license":"AGPL-3.0"},
	  "payloads": [{"external_id":"pre-ok-1","title":"预检好条目一","category":"XSS跨站脚本","content":"<img src=x onerror=alert(1)>"},
	               {"external_id":"pre-bad","title":"预检坏条目","category":"XSS跨站脚本"},
	               {"external_id":"pre-ok-2","title":"预检好条目二","category":"XSS跨站脚本","content":"alert(1)"}],
	  "tools": [{"external_id":"pre-tool-bad","tool_name":"","category":"信息收集"},
	            {"external_id":"pre-tool-nocmd","tool_name":"无命令工具","category":"信息收集"},
	            {"external_id":"pre-tool-ok","tool_name":"预检好工具","category":"信息收集",
	             "commands":[{"title":"TCP扫描","command":"nmap -sT {{目标}}"}]}]
	}`)
	preDry, err := cli.ImportPayloadData(ctx, &pb.ImportPayloadDataRequest{
		DryRun: true, Mode: "merge", Data: preJSON,
	})
	if err != nil || preDry.GetStatus().GetCode() != "" {
		t.Fatalf("预检预览失败: %v %s", err, preDry.GetStatus().GetMessage())
	}
	if preDry.GetBadPayloads() != 1 || preDry.GetBadTools() != 2 || len(preDry.GetBadItems()) != 3 {
		t.Fatalf("预检应点名 3 条坏数据: %+v", preDry)
	}
	if preDry.GetPayloadsWritten() != 2 || preDry.GetToolsWritten() != 1 {
		t.Fatalf("预检预览应只把好条目计入将写入: %+v", preDry)
	}
	pre, err := cli.ImportPayloadData(ctx, &pb.ImportPayloadDataRequest{
		Mode: "merge", Data: preJSON,
	})
	if err != nil || pre.GetStatus().GetCode() != "" {
		t.Fatalf("含坏条目的导入失败（坏条目不许连累好条目）: %v %s", err, pre.GetStatus().GetMessage())
	}
	if pre.GetBadPayloads() != 1 || pre.GetBadTools() != 2 ||
		pre.GetPayloadsWritten() != 2 || pre.GetToolsWritten() != 1 {
		t.Fatalf("导入应 3 进 3 跳: %+v", pre)
	}
	seenBad := map[string]bool{}
	for _, bi := range pre.GetBadItems() {
		seenBad[bi.GetKind()] = true
		if !strings.Contains(bi.GetReason(), "没有命令正文") &&
			!strings.Contains(bi.GetReason(), "缺少工具名") &&
			!strings.Contains(bi.GetReason(), "没有命令条目") {
			t.Fatalf("坏条目原因应是校验原话: %+v", bi)
		}
		// ⚠️ 界面**直接登**这段原因（导入预览 + 汇报弹窗）→ 不许带错误码前缀。
		// 取人话走 status.HumanMessage；退回 verr.Error() 会让界面出现
		// `INVALID_ARGUMENT: 工具条目缺少工具名`（所有者图1/图3 报的就是这个）。
		if strings.Contains(bi.GetReason(), "INVALID_ARGUMENT") {
			t.Fatalf("坏条目原因不许带机器码前缀: %q", bi.GetReason())
		}
	}
	if !seenBad["payload"] || !seenBad["tool"] {
		t.Fatalf("坏条目应点名 kind: %+v", pre.GetBadItems())
	}
	// 坏条目真的没进库：按 external_id 找不到（好条目都在）。
	listAll, err := cli.ListPayloadItems(ctx, &pb.ListPayloadItemsRequest{Kind: "payload", Limit: 500})
	if err != nil {
		t.Fatalf("列载荷失败: %v", err)
	}
	extIDs := map[string]bool{}
	for _, it := range listAll.GetItems() {
		extIDs[it.GetExternalId()] = true
	}
	if extIDs["pre-bad"] || !extIDs["pre-ok-1"] || !extIDs["pre-ok-2"] {
		t.Fatalf("坏条目不应进库、好条目应进库: %+v", extIDs)
	}

	// ⑦ 审计链：导入（种子 1 次 + 合并 1 次 + 覆盖 1 次）要有 intent 且已 committed，
	// 链校验通过（三段式没断）。
	recs, total, qerr := h.auditLg.QueryRecords(ctx, audit.QueryFilter{
		EventType: "payload_data_imported_intent", Limit: 10,
	})
	if qerr != nil {
		t.Fatalf("查审计记录失败: %v", qerr)
	}
	if total < 3 || len(recs) < 3 {
		t.Fatalf("payload 导入审计事件应 ≥3（种子+合并+覆盖），got %d", total)
	}
	for _, r := range recs {
		if r.Status != audit.StatusCommitted {
			t.Fatalf("导入事件应已 committed（不能停在 intent）: seq=%d status=%s", r.Seq, r.Status)
		}
	}
	verify, verr := h.auditLg.VerifyChain(ctx, 1)
	if verr != nil {
		t.Fatalf("校验审计链失败: %v", verr)
	}
	if verify.State != audit.StateValid {
		t.Fatalf("审计链应保持完整，实际 %s（%s）", verify.State, verify.Detail)
	}
}
