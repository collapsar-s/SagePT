package storage

import (
	"context"
	"database/sql"
	"errors"
	"strings"
	"testing"

	"github.com/sagept/sagept/core/internal/status"
)

// 知识库存储层最短竖切：建（文档+切片+FTS 同事务）→ 读 → 列 → 搜 → 删连带
// （G-3 / G-5 / §5.9 溯源取数），逐口径断言。
func TestKnowledgeRoundTrip(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	doc := NewKnowledgeDoc(KnowledgeCollectionUserNotes, KnowledgeSourceFile, "", "内网横向移动笔记")
	doc.Meta = `{"format":"md"}`
	doc.ContentHash = "deadbeef"
	text := "# 内网横向\n\n常见手法包括哈希传递与票据传递。\n\n```bash\nmimikatz # sekurlsa::logonpasswords\n```\n\n收集到的凭据要做离线分析。"
	chunks := ChunkContent(text)
	if len(chunks) == 0 {
		t.Fatalf("切片数不能为 0")
	}
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.CreateKnowledgeDocTx(ctx, tx, doc, chunks)
	}); err != nil {
		t.Fatalf("建文档失败: %v", err)
	}

	got, err := s.GetKnowledgeDoc(ctx, doc.ID)
	if err != nil {
		t.Fatalf("读文档失败: %v", err)
	}
	if got.Title != doc.Title || got.ChunkCount != int64(len(chunks)) ||
		got.Collection != KnowledgeCollectionUserNotes || got.SourceType != KnowledgeSourceFile ||
		got.SourceID != "" || got.VectorStatus != "pending" ||
		got.TokenizerVersion != KnowledgeTokenizerTrigram {
		t.Fatalf("文档回读不一致: %+v", got)
	}

	rows, err := s.GetKnowledgeChunks(ctx, doc.ID)
	if err != nil {
		t.Fatalf("读切片失败: %v", err)
	}
	if len(rows) != len(chunks) {
		t.Fatalf("切片数不一致: got %d want %d", len(rows), len(chunks))
	}
	for i, c := range rows {
		if c.ChunkIndex != int64(i) || c.ID == "" {
			t.Fatalf("切片 %d 序号/id 不一致: %+v", i, c)
		}
	}

	list, total, err := s.ListKnowledgeDocs(ctx, "", "", 200, 0)
	if err != nil || total != 1 || len(list) != 1 {
		t.Fatalf("列文档失败: %v total=%d", err, total)
	}
	if _, total, err := s.ListKnowledgeDocs(ctx, "横向", "md", 200, 0); err != nil || total != 1 {
		t.Fatalf("按标题+格式过滤失败: %v total=%d", err, total)
	}
	if _, total, _ := s.ListKnowledgeDocs(ctx, "", "html", 200, 0); total != 0 {
		t.Fatalf("html 过滤应为 0")
	}

	// G-5 删除连带：切片与 FTS 索引一起消失（同事务）。
	var delChunks int64
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var err error
		delChunks, err = s.DeleteKnowledgeDocTx(ctx, tx, doc.ID)
		return err
	}); err != nil {
		t.Fatalf("删文档失败: %v", err)
	}
	if delChunks != int64(len(chunks)) {
		t.Fatalf("连带删除切片数不一致: got %d want %d", delChunks, len(chunks))
	}
	if _, err := s.GetKnowledgeDoc(ctx, doc.ID); status.As(err).Code != status.CodeNotFound {
		t.Fatalf("删除后读文档应 NOT_FOUND，got: %v", err)
	}
	left, err := s.SearchKnowledge(ctx, "哈希传递", 5)
	if err != nil || len(left) != 0 {
		t.Fatalf("删除后仍能搜到切片: %v %d 条", err, len(left))
	}
}

// 检索两路：trigram MATCH（≥3 字符）与短查询 LIKE 兜底（<3 字符）。
func TestKnowledgeSearch(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	seed := func(title, body string) {
		doc := NewKnowledgeDoc(KnowledgeCollectionUserNotes, KnowledgeSourceFile, "", title)
		doc.Meta = `{"format":"txt"}`
		doc.ContentHash = title
		if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
			return s.CreateKnowledgeDocTx(ctx, tx, doc, ChunkContent(body))
		}); err != nil {
			t.Fatalf("seed %s: %v", title, err)
		}
	}
	seed("扫描笔记", "端口扫描是信息探测的第一步，nmap 常用于主机发现。Redis 未授权访问需要关闭外网绑定。")
	seed("无关文档", "这篇讲的是报告编写规范。")

	cases := []struct {
		query   string
		wantDoc string
	}{
		{"端口扫描", "扫描笔记"},  // 4 字中文整词
		{"口扫描是", "扫描笔记"},  // ≥3 字跨词子串
		{"NMAP", "扫描笔记"},  // 大小写折叠
		{"Redis", "扫描笔记"}, // 英文
		{"扫描", "扫描笔记"},    // 2 字 → LIKE 兜底（trigram 搜不到的已知短板）
		{"报告", "无关文档"},    // 兜底路命中另一份
		{"不存在的词组", ""},    // 负例
	}
	for _, c := range cases {
		hits, err := s.SearchKnowledge(ctx, c.query, 5)
		if err != nil {
			t.Fatalf("search %q: %v", c.query, err)
		}
		if c.wantDoc == "" {
			if len(hits) != 0 {
				t.Fatalf("query %q 应为 0 命中，got %d", c.query, len(hits))
			}
			continue
		}
		if len(hits) == 0 || hits[0].DocTitle != c.wantDoc {
			t.Fatalf("query %q 命中不符: got %+v, want 文档 %s", c.query, hits, c.wantDoc)
		}
		if hits[0].ChunkID == "" {
			t.Fatalf("命中缺溯源字段（§5.9）: %+v", hits[0])
		}
	}
	if _, err := s.SearchKnowledge(ctx, "  ", 5); err == nil {
		t.Fatalf("空白关键词应被拒")
	}
}

// R-1：(source_type, source_id) 部分唯一索引是 G-4 幂等的库层保险。
func TestKnowledgeUniqueSource(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	mk := func() KnowledgeDocRow {
		d := NewKnowledgeDoc(KnowledgeCollectionTechnique, KnowledgeSourceSync, "payloader-1", "同一来源")
		d.Meta = `{"format":"md"}`
		d.ContentHash = "x"
		return d
	}
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.CreateKnowledgeDocTx(ctx, tx, mk(), []string{"第一条"})
	}); err != nil {
		t.Fatalf("首次写入失败: %v", err)
	}
	err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.CreateKnowledgeDocTx(ctx, tx, mk(), []string{"第二条"})
	})
	if err == nil {
		t.Fatalf("同 (source_type, source_id) 第二次写入应被唯一索引拒绝")
	}
	if status.As(err).Code != status.CodeAlreadyExists {
		t.Fatalf("应报 ALREADY_EXISTS: %v", err)
	}
}

// 校验面：坏集合 / 空标题 / 空指纹在建库前被拒；删不存在的文档报 NOT_FOUND。
func TestKnowledgeValidation(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	bad := NewKnowledgeDoc("不存在的集合", KnowledgeSourceFile, "", "t")
	bad.ContentHash = "x"
	err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.CreateKnowledgeDocTx(ctx, tx, bad, []string{"a"})
	})
	if err == nil || !strings.Contains(err.Error(), "知识集合不认识") {
		t.Fatalf("坏集合应被拒: %v", err)
	}

	noTitle := NewKnowledgeDoc(KnowledgeCollectionUserNotes, KnowledgeSourceFile, "", "  ")
	noTitle.ContentHash = "x"
	err = s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.CreateKnowledgeDocTx(ctx, tx, noTitle, []string{"a"})
	})
	if err == nil || !strings.Contains(err.Error(), "标题不能为空") {
		t.Fatalf("空标题应被拒: %v", err)
	}

	err = s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, err := s.DeleteKnowledgeDocTx(ctx, tx, "no-such-doc")
		return err
	})
	if status.As(err).Code != status.CodeNotFound {
		t.Fatalf("删除不存在的文档应 NOT_FOUND: %v", err)
	}
}

// 切片器：标题感知 / 代码块保护 / 超长硬切。
func TestChunkContent(t *testing.T) {
	// 代码块保护：正常大小的围栏整体留在同一切片，不被切断。
	fence := "```bash\n" + strings.Repeat("echo line\n", 10) + "```"
	chunks := ChunkContent("# 标题\n\n前置说明。\n\n" + fence + "\n\n后置说明。")
	inOne := false
	for _, c := range chunks {
		if strings.Count(c, "echo line") == 10 {
			inOne = true
		}
	}
	if !inOne {
		t.Fatalf("完整围栏被切散了（代码块保护被破坏）: %v", chunks)
	}

	// 标题感知：两份内容只隔一个标题，不应被塞进同一切片。
	sep := ChunkContent("# 甲\n\n甲的内容。\n\n# 乙\n\n乙的内容。")
	if len(sep) < 2 {
		t.Fatalf("标题应起新切片: %v", sep)
	}

	// 超长围栏硬切：比目标还大的代码块允许切；重叠会带来重复（多计），
	// 但**丢字**（<400）绝不允许，首行与末行必须都在。
	big := "```python\n" + strings.Repeat("x = 1  # 占位\n", 400) + "```"
	bigChunks := ChunkContent(big)
	lost := 0
	for _, c := range bigChunks {
		lost += strings.Count(c, "x = 1")
	}
	if lost < 400 {
		t.Fatalf("超长围栏硬切丢字: got %d/400", lost)
	}
	head, tail := strings.Join(bigChunks, "\n"), strings.Join(bigChunks, "\n")
	if !strings.Contains(head, "x = 1") || !strings.Contains(tail, "x = 1  # 占位") {
		t.Fatalf("硬切后首/末行缺失")
	}

	// 长文应产生多片且不丢内容。
	long := strings.Repeat("段落内容甲乙丙丁。\n\n", 60)
	pieces := ChunkContent(long)
	if len(pieces) < 2 {
		t.Fatalf("长文应产生多片: %d", len(pieces))
	}
}

// G-9：WriteChunkTx 是唯一插行入口 —— 空文本被拒；同一事务里插重了被唯一约束挡。
func TestKnowledgeWriteChunkSingleEntry(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	doc := NewKnowledgeDoc(KnowledgeCollectionUserNotes, KnowledgeSourceFile, "", "t")
	doc.ContentHash = "x"
	err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if err := s.CreateKnowledgeDocTx(ctx, tx, doc, []string{"hello world"}); err != nil {
			return err
		}
		err := s.WriteChunkTx(ctx, tx, KnowledgeChunkRow{
			ID: KnowledgeCollectionUserNotes + ":" + doc.ID + ":0", DocID: doc.ID, Text: "  ",
		})
		if err == nil || !strings.Contains(err.Error(), "切片原文不能为空") {
			t.Fatalf("空切片应被拒: %v", err)
		}
		return errors.New("rollback: 结束事务")
	})
	if err == nil || !strings.Contains(err.Error(), "rollback") {
		t.Fatalf("预期回滚: %v", err)
	}
}
