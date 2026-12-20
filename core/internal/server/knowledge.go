package server

// knowledge.go —— 知识库服务（第 15 个 gRPC 服务）。
//
// 第一批口径（设计方案 V6.2 §6.3.2 + §7.3.6.1 补章；分批设计清单 V1.0 九条 P0）：
//
//   文档（MD/TXT/HTML）入库 → 核心切片（标题感知 + 代码块保护 + 512/64）
//   → trigram 索引 → 关键字搜得到 → 溯源看切片原文 → 删除连带切片（同事务）。
//
// ⚠️ 三条硬口径（与 knowledge.proto 文件头一致）：
//
//  1. 文档 + 切片 + FTS 索引在同一事务提交（G-3），删除同事务连带（G-5）；
//     切片写入全仓只走 storage.WriteChunkTx（G-9）。
//  2. 写路径只面对界面（审计三段式，Source: "ui"）—— AI 对知识库只有"查和引"，
//     本服务不向 AI 层暴露任何写方法（设计 §7）。
//  3. 第一批 collection 恒为 user_notes（人工上传）；technique_knowledge /
//     tool_manual 两个投影集合只由 Payloader 同步链路写入（R-2），本服务
//     不提供往里写的人工入口。

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"fmt"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

// knowledgeServer 实现知识库服务（第一批：关键字检索）。
type knowledgeServer struct {
	pb.UnimplementedKnowledgeServiceServer
	deps Deps
}

// knowledgeFileTypes 第一批收的格式（P0-2 裁定：MD/TXT/HTML；PDF/Word 第二批）。
// **落库代号唯一出处就是这里**（meta.format 同一代号）。
var knowledgeFileTypes = map[string]bool{
	"md":   true,
	"txt":  true,
	"html": true,
}

// maxKnowledgeDocBytes 单文档上限 8MB：gRPC 单消息 16MB 的一半留余量。
// 设计 §6.3.2 的 100MB 针对第二批的 PDF/Word 二进制（含受限子进程沙箱）。
const maxKnowledgeDocBytes = 8 << 20

// toPBKnowledgeDoc 存储行 → 契约消息。没有派生字段要算（本服务不解析工具），
// 字段一一对应。
func toPBKnowledgeDoc(d storage.KnowledgeDocRow) *pb.KnowledgeDoc {
	return &pb.KnowledgeDoc{
		Id:               d.ID,
		Collection:       d.Collection,
		SourceType:       d.SourceType,
		SourceId:         d.SourceID,
		Title:            d.Title,
		ContentHash:      d.ContentHash,
		ChunkCount:       d.ChunkCount,
		Meta:             d.Meta,
		VectorStatus:     d.VectorStatus,
		TokenizerVersion: d.TokenizerVersion,
		UpdatedAt:        d.UpdatedAt,
	}
}

// ListKnowledgeDocs 列文档（updated_at 倒序；keyword 匹配标题）。
func (s *knowledgeServer) ListKnowledgeDocs(ctx context.Context, req *pb.ListKnowledgeDocsRequest) (*pb.ListKnowledgeDocsResponse, error) {
	page := req.GetPage()
	limit := int(page.GetPageSize())
	if limit <= 0 {
		limit = 200
	}
	off := cursorOffset(page.GetCursor())
	rows, total, err := s.deps.Store.ListKnowledgeDocs(ctx, req.GetKeyword(), req.GetFileType(), int64(limit), int64(off))
	if err != nil {
		return &pb.ListKnowledgeDocsResponse{Status: ToPB(status.As(err))}, nil
	}
	out := &pb.ListKnowledgeDocsResponse{Page: &pb.PageResponse{Total: total}, Status: OK()}
	for _, r := range rows {
		out.Docs = append(out.Docs, toPBKnowledgeDoc(r))
	}
	if off+len(rows) < int(total) {
		out.Page.NextCursor = itoa(off + len(rows))
	}
	return out, nil
}

// GetKnowledgeDoc 读单份文档与全部切片（溯源详情页的取数）。
func (s *knowledgeServer) GetKnowledgeDoc(ctx context.Context, req *pb.GetKnowledgeDocRequest) (*pb.GetKnowledgeDocResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.GetKnowledgeDocResponse{Status: ToPB(status.InvalidArgument("文档编号不能为空"))}, nil
	}
	doc, err := s.deps.Store.GetKnowledgeDoc(ctx, id)
	if err != nil {
		return &pb.GetKnowledgeDocResponse{Status: ToPB(status.As(err))}, nil
	}
	chunks, err := s.deps.Store.GetKnowledgeChunks(ctx, id)
	if err != nil {
		return &pb.GetKnowledgeDocResponse{Status: ToPB(status.As(err))}, nil
	}
	out := &pb.GetKnowledgeDocResponse{Doc: toPBKnowledgeDoc(doc), Status: OK()}
	for _, c := range chunks {
		out.Chunks = append(out.Chunks, &pb.KnowledgeChunk{
			Id:         c.ID,
			ChunkIndex: c.ChunkIndex,
			Text:       c.Text,
			TokenCount: c.TokenCount,
		})
	}
	return out, nil
}

// UpsertKnowledgeDoc 人工上传入库（写路径：审计三段式）。
//
// 校验顺序：标题 → 格式 → 内容大小 → 归属项目（给了就必须存在）。
// 切片在核心做（调用方给不了切片，那是核心的职责）；meta.format 由核心写
// —— 调用方传不进元数据，格式造假就进不了库（照"能传不进去就别指望实现里
// 记得忽略"的先例）。
func (s *knowledgeServer) UpsertKnowledgeDoc(ctx context.Context, req *pb.UpsertKnowledgeDocRequest) (*pb.UpsertKnowledgeDocResponse, error) {
	title := trimEmpty(req.GetTitle())
	fileType := trimEmpty(req.GetFileType())
	if title == "" {
		return &pb.UpsertKnowledgeDocResponse{Status: ToPB(status.InvalidArgument(
			"文档标题不能为空 —— 标题是它在知识库列表里被认出来的那句话"))}, nil
	}
	if !knowledgeFileTypes[fileType] {
		return &pb.UpsertKnowledgeDocResponse{Status: ToPB(status.InvalidArgument(
			"格式暂不支持：%s（第一批只收 md / txt / html，PDF / Word 随第二批）", fileType))}, nil
	}
	content := req.GetContent()
	if len(content) == 0 {
		return &pb.UpsertKnowledgeDocResponse{Status: ToPB(status.InvalidArgument(
			"文档内容不能为空 —— 空文档切片后什么都不会剩下"))}, nil
	}
	if len(content) > maxKnowledgeDocBytes {
		return &pb.UpsertKnowledgeDocResponse{Status: ToPB(status.InvalidArgument(
			"文档超过单文件上限（%d MB）：第一批只收文本类文件", maxKnowledgeDocBytes>>20))}, nil
	}
	projectID := trimEmpty(req.GetProjectId())
	if projectID != "" {
		if _, perr := s.deps.Store.GetProject(ctx, projectID); perr != nil {
			return &pb.UpsertKnowledgeDocResponse{Status: ToPB(perr)}, nil
		}
	}

	sum := sha256.Sum256([]byte(content))
	doc := storage.NewKnowledgeDoc(storage.KnowledgeCollectionUserNotes, storage.KnowledgeSourceFile, "", title)
	doc.ProjectID = projectID
	doc.ContentHash = hex.EncodeToString(sum[:])
	meta, _ := json.Marshal(map[string]string{"format": fileType})
	doc.Meta = string(meta)
	chunks := storage.ChunkContent(content)

	detail, _ := json.Marshal(map[string]any{
		"doc_id": doc.ID,
		"title":  doc.Title,
		"format": fileType,
		"chunks": len(chunks),
		"bytes":  len(content),
		"via":    "manual",
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "knowledge_doc_created_intent",
		Actor:     audit.ActorUser, Source: "ui",
		Target: doc.Title, Detail: string(detail),
	})
	if aerr != nil {
		return &pb.UpsertKnowledgeDocResponse{Status: ToPB(aerr)}, nil
	}

	// G-3：文档 + 切片 + FTS 索引（触发器）同一事务；任一步失败整体回滚。
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.deps.Store.CreateKnowledgeDocTx(ctx, tx, doc, chunks)
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.UpsertKnowledgeDocResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, doc.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"知识文档入库的 committed 标记失败，将由启动自愈补记"}`,
		})
	}

	// 回读一次再返回：给调用方的是"真的存下去的那条"。
	stored, gerr := s.deps.Store.GetKnowledgeDoc(ctx, doc.ID)
	if gerr != nil {
		return &pb.UpsertKnowledgeDocResponse{Status: ToPB(status.As(gerr))}, nil
	}
	return &pb.UpsertKnowledgeDocResponse{Doc: toPBKnowledgeDoc(stored), Status: OK()}, nil
}

// DeleteKnowledgeDoc 删除文档（写路径：审计三段式）。
// G-5：同事务连带删切片；kb_fts 由触发器连带清。删除前快照进审计与响应。
func (s *knowledgeServer) DeleteKnowledgeDoc(ctx context.Context, req *pb.DeleteKnowledgeDocRequest) (*pb.DeleteKnowledgeDocResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.DeleteKnowledgeDocResponse{Status: ToPB(status.InvalidArgument("文档编号不能为空"))}, nil
	}
	before, gerr := s.deps.Store.GetKnowledgeDoc(ctx, id)
	if gerr != nil {
		return &pb.DeleteKnowledgeDocResponse{Status: ToPB(status.As(gerr))}, nil
	}
	// B3 来源守卫（§7.3.6.3 ⑥）：投影文档不随台账删 —— 主表行还在就拒绝
	//（不然"台账里删了、下次对账又长回来"是假删除）；主表行已不在（孤儿）
	// → 放行，与对账清孤儿同一个结果。
	if before.SourceType == storage.KnowledgeSourceSync {
		if serr := projectionMainRowMissing(ctx, s.deps.Store, before.SourceID); serr != nil {
			return &pb.DeleteKnowledgeDocResponse{Status: ToPB(serr)}, nil
		}
	}

	detail, _ := json.Marshal(map[string]any{
		"doc_id":      before.ID,
		"title":       before.Title,
		"collection":  before.Collection,
		"chunk_count": before.ChunkCount,
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "knowledge_doc_deleted_intent",
		Actor:     audit.ActorUser, Source: "ui",
		Target: before.Title, Detail: string(detail),
	})
	if aerr != nil {
		return &pb.DeleteKnowledgeDocResponse{Status: ToPB(aerr)}, nil
	}

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, err := s.deps.Store.DeleteKnowledgeDocTx(ctx, tx, id)
		return err
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.DeleteKnowledgeDocResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, id); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"知识文档删除的 committed 标记失败，将由启动自愈补记"}`,
		})
	}
	return &pb.DeleteKnowledgeDocResponse{
		Title: before.Title, ChunkCount: before.ChunkCount, Status: OK(),
	}, nil
}

// SearchKnowledge 关键字检索（第一批唯一检索路）。
// 每条命中都带出处（doc_title / collection / chunk_index）—— 溯源是必答项，
// 不是锦上添花。
func (s *knowledgeServer) SearchKnowledge(ctx context.Context, req *pb.SearchKnowledgeRequest) (*pb.SearchKnowledgeResponse, error) {
	kw := trimEmpty(req.GetKeyword())
	if kw == "" {
		return &pb.SearchKnowledgeResponse{Status: ToPB(status.InvalidArgument(
			"检索关键词不能为空"))}, nil
	}
	hits, err := s.deps.Store.SearchKnowledge(ctx, kw, int(req.GetTopK()))
	if err != nil {
		return &pb.SearchKnowledgeResponse{Status: ToPB(status.As(err))}, nil
	}
	out := &pb.SearchKnowledgeResponse{Status: OK()}
	for _, h := range hits {
		out.Hits = append(out.Hits, &pb.KnowledgeHit{
			ChunkId:    h.ChunkID,
			DocId:      h.DocID,
			DocTitle:   h.DocTitle,
			Collection: h.Collection,
			ChunkIndex: fmt.Sprint(h.ChunkIndex),
			Text:       h.Text,
			Rank:       h.Rank,
			// B3 投影溯源面：命中项跳回速查台原条目（I-9）+ 出处元数据上屏（R-3）。
			SourceType: h.SourceType,
			SourceId:   h.SourceID,
			Meta:       h.Meta,
		})
	}
	return out, nil
}
