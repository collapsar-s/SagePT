package storage

import (
	"context"
	"database/sql"
	"testing"
)

// 速查台主表的存储层竖切：幂等 upsert（merge 跳过 / overwrite 替换）→ 分类计数
// → 列表过滤（分类/子分类/关键字）→ 详情回读 → 计数。
func TestPayloadUpsertAndQuery(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	p1 := NewPayloadItem("sqli-mysql-basic", "MySQL 联合查询验证", "SQL/NoSQL注入")
	p1.SubCategory = "MySQL UNION 与元数据"
	p1.Content = "步骤\n' UNION SELECT NULL--"
	p1.Tags = `["sqli","mysql"]`
	p1.Platform = "all"
	p1.Difficulty = "intermediate"
	p1.WAFVariants = `[{"title":"内联注释","command":"/*!UNION*/ SELECT 1--","description":"MySQL 特有","platform":"all"}]`
	p1.Extra = `{"subcategory":"MySQL UNION 与元数据","source":"Payloader","license":"AGPL-3.0","upstream_url":"https://github.com/3516634930/Payloader","default_target":"target.com"}`

	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, _, err := s.UpsertPayloadItemTx(ctx, tx, p1, false)
		return err
	}); err != nil {
		t.Fatalf("写入载荷失败: %v", err)
	}

	// merge：同 external_id 再来一次 → 跳过（幂等，不翻倍）。
	p1dup := p1
	p1dup.ID = NewPayloadItem("", "", "").ID // 换个新 id：跳过路径不该用到它
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		written, _, err := s.UpsertPayloadItemTx(ctx, tx, p1dup, false)
		if written {
			t.Error("merge 模式下已存在的条目应跳过")
		}
		return err
	}); err != nil {
		t.Fatalf("merge 二次写入失败: %v", err)
	}

	// overwrite：同 external_id 覆盖 → 内容替换、id 不变。
	p1new := p1
	p1new.ID = NewPayloadItem("", "", "").ID
	p1new.Content = "覆盖后的正文"
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		written, _, err := s.UpsertPayloadItemTx(ctx, tx, p1new, true)
		if !written {
			t.Error("overwrite 模式下应写入")
		}
		return err
	}); err != nil {
		t.Fatalf("overwrite 写入失败: %v", err)
	}
	got, err := s.GetPayloadItem(ctx, p1.ID)
	if err != nil {
		t.Fatalf("读载荷失败: %v", err)
	}
	if got.Content != "覆盖后的正文" || got.ID != p1.ID {
		t.Fatalf("overwrite 后内容应替换且 id 不变: %+v", got)
	}
	if got.SubCategory != "MySQL UNION 与元数据" {
		t.Fatalf("子分类应从 extra JSON 读出: %q", got.SubCategory)
	}
	if got.SyncStatus != SyncStatusPending {
		t.Fatalf("B2 同步状态应恒为 pending: %q", got.SyncStatus)
	}

	// 无 external_id 的条目：不参与幂等，两次写入是两条（子分类留空，方便过滤断言）。
	orphan := p1
	orphan.ExternalID = ""
	orphan.Title = "无来源键的条目"
	orphan.Tags = `[]`
	orphan.Extra = `{"source":"Payloader"}`
	for i := 0; i < 2; i++ {
		orphan.ID = NewPayloadItem("", "", "").ID
		if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
			_, _, err := s.UpsertPayloadItemTx(ctx, tx, orphan, false)
			return err
		}); err != nil {
			t.Fatalf("无 external_id 写入失败: %v", err)
		}
	}

	t2 := NewToolCommand("nmap", "Nmap", "信息收集")
	t2.Install = "apt install nmap"
	t2.Commands = `[{"title":"TCP连接扫描","command":"nmap -sT {{目标}}","description":"TCP 扫描","platform":"all"}]`
	t2.Extra = `{"source":"Payloader","license":"AGPL-3.0"}`
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, _, err := s.UpsertToolCommandTx(ctx, tx, t2, false)
		return err
	}); err != nil {
		t.Fatalf("写入工具失败: %v", err)
	}

	// 分类树计数：payload 按顶级+子分类；工具一级。
	pc, err := s.CountPayloadCategories(ctx, PayloadKindPayload)
	if err != nil {
		t.Fatalf("统计载荷分类失败: %v", err)
	}
	sum := int64(0)
	haveSub := false
	for _, c := range pc {
		if c.Category != "SQL/NoSQL注入" {
			t.Fatalf("载荷分类计数应聚合到顶级分类: %+v", c)
		}
		if c.SubCategory == "MySQL UNION 与元数据" && c.Count == 1 {
			haveSub = true
		}
		sum += c.Count
	}
	if !haveSub {
		t.Fatalf("应有「MySQL UNION 与元数据」×1 的子分组: %+v", pc)
	}
	if sum != 3 {
		t.Fatalf("载荷总数应 3（1 幂等 + 2 无来源键），got %d", sum)
	}
	tc, err := s.CountPayloadCategories(ctx, PayloadKindTool)
	if err != nil || len(tc) != 1 || tc[0].Category != "信息收集" || tc[0].Count != 1 {
		t.Fatalf("工具分类计数不符: %+v err=%v", tc, err)
	}

	// 列表过滤。
	all, err := s.ListPayloadItems(ctx, PayloadKindPayload, "", "", "", 0)
	if err != nil || len(all) != 3 {
		t.Fatalf("列载荷失败: %v n=%d", err, len(all))
	}
	bySub, err := s.ListPayloadItems(ctx, PayloadKindPayload, "SQL/NoSQL注入", "MySQL UNION 与元数据", "", 0)
	if err != nil || len(bySub) != 1 {
		t.Fatalf("按子分类过滤失败: %v n=%d", err, len(bySub))
	}
	byKw, err := s.ListPayloadItems(ctx, PayloadKindPayload, "", "", "覆盖后的正文", 0)
	if err != nil || len(byKw) != 1 || byKw[0].Title != "MySQL 联合查询验证" {
		t.Fatalf("关键字应命中命令正文: %v %+v", err, byKw)
	}
	byTag, err := s.ListPayloadItems(ctx, PayloadKindPayload, "", "", "sqli", 0)
	if err != nil || len(byTag) != 1 {
		t.Fatalf("关键字应命中标签: %v", err)
	}
	tools, err := s.ListPayloadItems(ctx, PayloadKindTool, "", "", "nmap", 0)
	if err != nil || len(tools) != 1 || tools[0].CmdCount != 1 {
		t.Fatalf("工具关键字过滤失败: %v %+v", err, tools)
	}
	if _, err := s.ListPayloadItems(ctx, "bogus", "", "", "", 0); err == nil {
		t.Fatal("不认识的 kind 应报错")
	}

	// 详情 + 计数。
	if _, err := s.GetToolCommand(ctx, t2.ID); err != nil {
		t.Fatalf("读工具失败: %v", err)
	}
	if _, err := s.GetToolCommand(ctx, "nope"); err == nil {
		t.Fatal("不存在的工具应 NOT_FOUND")
	}
	payloads, toolN, err := s.CountQuickRef(ctx)
	if err != nil || payloads != 3 || toolN != 1 {
		t.Fatalf("速查台计数失败: %v p=%d t=%d", err, payloads, toolN)
	}
	exists, err := s.PayloadExternalExists(ctx, "sqli-mysql-basic", true)
	if err != nil || !exists {
		t.Fatalf("external_id 应判存在: %v", err)
	}
	if exists, _ := s.PayloadExternalExists(ctx, "sqli-mysql-basic", false); exists {
		t.Fatal("工具表不应有载荷的 external_id")
	}
	if exists, _ := s.PayloadExternalExists(ctx, "", true); exists {
		t.Fatal("空 external_id 恒为不存在")
	}
}

// 写入校验：缺标题 / 缺分类 / 缺正文的载荷、缺名字 / 缺分类的工具都要被拒。
func TestPayloadRowValidation(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	cases := []struct {
		name string
		mut  func(*PayloadItemRow)
	}{
		{"缺标题", func(r *PayloadItemRow) { r.Title = " " }},
		{"缺分类", func(r *PayloadItemRow) { r.Category = "" }},
		{"缺正文", func(r *PayloadItemRow) { r.Content = "" }},
		{"缺 id", func(r *PayloadItemRow) { r.ID = "" }},
	}
	for _, tc := range cases {
		row := NewPayloadItem("x-1", "标题", "分类")
		row.Content = "nmap -sT {{目标}}"
		tc.mut(&row)
		err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
			_, _, err := s.UpsertPayloadItemTx(ctx, tx, row, false)
			return err
		})
		if err == nil {
			t.Fatalf("%s 的载荷应被拒", tc.name)
		}
	}

	tool := NewToolCommand("t-1", "", "")
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, _, err := s.UpsertToolCommandTx(ctx, tx, tool, false)
		return err
	}); err == nil {
		t.Fatal("缺工具名的条目应被拒")
	}
}
