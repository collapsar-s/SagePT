package server

// knowledge.go —— P4 知识域的项目作用域接口：只读写“当前项目允许集合”
// （当前系统版本 ∪ 项目明确选择的平台发布版本 ∪ 本项目知识）。

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"strings"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/projectscope"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

type knowledgeServer struct {
	pb.UnimplementedKnowledgeServiceServer
	deps Deps
}

var knowledgeFileTypes = map[string]bool{"md": true, "txt": true, "html": true}

const maxKnowledgeDocBytes = 8 << 20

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
		OwnerKind:        d.OwnerKind,
		LogicalId:        d.LogicalID,
		VersionNo:        d.VersionNo,
		SystemVersion:    d.SystemVersion,
		OriginKind:       d.OriginKind,
		OriginLogicalId:  d.OriginLogicalID,
		OriginVersionNo:  d.OriginVersionNo,
		OriginTitle:      d.OriginTitle,
		OriginDocId:      d.OriginDocID,
	}
}

func toPBKnowledgeHit(h storage.KnowledgeHit) *pb.KnowledgeHit {
	return &pb.KnowledgeHit{
		ChunkId:       h.ChunkID,
		DocId:         h.DocID,
		DocTitle:      h.DocTitle,
		Collection:    h.Collection,
		ChunkIndex:    itoa(int(h.ChunkIndex)),
		Text:          h.Text,
		Rank:          h.Rank,
		SourceType:    h.SourceType,
		SourceId:      h.SourceID,
		Meta:          h.Meta,
		OwnerKind:     h.OwnerKind,
		LogicalId:     h.LogicalID,
		VersionNo:     h.VersionNo,
		SystemVersion: h.SystemVersion,
		ContentHash:   h.ContentHash,
	}
}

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
			Id: c.ID, ChunkIndex: c.ChunkIndex, Text: c.Text, TokenCount: c.TokenCount,
		})
	}
	return out, nil
}

func (s *knowledgeServer) UpsertKnowledgeDoc(ctx context.Context, req *pb.UpsertKnowledgeDocRequest) (*pb.UpsertKnowledgeDocResponse, error) {
	title := trimEmpty(req.GetTitle())
	fileType := trimEmpty(req.GetFileType())
	if title == "" {
		return &pb.UpsertKnowledgeDocResponse{Status: ToPB(status.InvalidArgument("文档标题不能为空"))}, nil
	}
	if !knowledgeFileTypes[fileType] {
		return &pb.UpsertKnowledgeDocResponse{Status: ToPB(status.InvalidArgument(
			"格式暂不支持：%s（只收 md / txt / html）", fileType))}, nil
	}
	content := req.GetContent()
	if len(content) == 0 {
		return &pb.UpsertKnowledgeDocResponse{Status: ToPB(status.InvalidArgument("文档内容不能为空"))}, nil
	}
	if len(content) > maxKnowledgeDocBytes {
		return &pb.UpsertKnowledgeDocResponse{Status: ToPB(status.InvalidArgument(
			"文档超过单文件上限（%d MB）", maxKnowledgeDocBytes>>20))}, nil
	}
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.UpsertKnowledgeDocResponse{Status: ToPB(pserr)}, nil
	}
	project, perr := s.deps.Store.GetProject(ctx, projectID)
	if perr != nil {
		return &pb.UpsertKnowledgeDocResponse{Status: ToPB(perr)}, nil
	}
	if project.Status == "archived" {
		return &pb.UpsertKnowledgeDocResponse{Status: ToPB(status.Conflict("项目已归档，不能导入项目知识"))}, nil
	}

	sum := sha256.Sum256([]byte(content))
	doc := storage.NewProjectKnowledgeDoc(projectID, storage.KnowledgeCollectionUserNotes, storage.KnowledgeSourceFile, "", title)
	doc.ContentHash = hex.EncodeToString(sum[:])
	meta, _ := json.Marshal(map[string]string{"format": fileType})
	doc.Meta = string(meta)
	chunks := storage.ChunkContent(content)

	detail, _ := json.Marshal(map[string]any{
		"doc_id": doc.ID, "title": doc.Title, "format": fileType,
		"chunks": len(chunks), "bytes": len(content), "via": "manual",
		"owner_kind": "project", "project_id": projectID,
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "knowledge_doc_created_intent", Actor: audit.ActorUser, Source: "ui",
		ProjectID: projectID, Target: doc.Title, Detail: string(detail),
	})
	if aerr != nil {
		return &pb.UpsertKnowledgeDocResponse{Status: ToPB(aerr)}, nil
	}
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.deps.Store.CreateKnowledgeDocTx(ctx, tx, doc, chunks)
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.UpsertKnowledgeDocResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, doc.ID); err != nil {
		s.deps.Bus.Publish(event.Event{Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"知识文档入库的 committed 标记失败，将由启动自愈补记"}`})
	}
	stored, gerr := s.deps.Store.GetKnowledgeDoc(ctx, doc.ID)
	if gerr != nil {
		return &pb.UpsertKnowledgeDocResponse{Status: ToPB(status.As(gerr))}, nil
	}
	return &pb.UpsertKnowledgeDocResponse{Doc: toPBKnowledgeDoc(stored), Status: OK()}, nil
}

func (s *knowledgeServer) DeleteKnowledgeDoc(ctx context.Context, req *pb.DeleteKnowledgeDocRequest) (*pb.DeleteKnowledgeDocResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.DeleteKnowledgeDocResponse{Status: ToPB(status.InvalidArgument("文档编号不能为空"))}, nil
	}
	before, gerr := s.deps.Store.GetKnowledgeDoc(ctx, id)
	if gerr != nil {
		// Idempotent replay for the SAME project only: a tombstone is scoped by
		// project id, so another project deleting A's id still sees NOT_FOUND.
		if resolved, ok := projectscope.FromContext(ctx); ok &&
			resolved.Class == projectscope.ClassProject {
			if tomb, terr := s.deps.Store.GetKnowledgeDeleteTombstone(ctx,
				"project", resolved.ProjectID, id); terr == nil && tomb != nil {
				return &pb.DeleteKnowledgeDocResponse{
					Title: tomb.Title, ChunkCount: tomb.ChunkCount, Status: OK(),
				}, nil
			}
		}
		return &pb.DeleteKnowledgeDocResponse{Status: ToPB(status.As(gerr))}, nil
	}
	resolved, _ := projectscope.FromContext(ctx)
	if resolved.Class == projectscope.ClassProject && before.OwnerKind != "project" {
		return &pb.DeleteKnowledgeDocResponse{Status: ToPB(status.ProjectObjectNotFound("当前项目内不存在"))}, nil
	}
	if before.SourceType == storage.KnowledgeSourceSync && before.OwnerKind == "platform" {
		if serr := projectionMainRowMissing(ctx, s.deps.Store, before.SourceID); serr != nil {
			return &pb.DeleteKnowledgeDocResponse{Status: ToPB(serr)}, nil
		}
	}
	detail, _ := json.Marshal(map[string]any{
		"doc_id": before.ID, "title": before.Title, "collection": before.Collection,
		"chunk_count": before.ChunkCount, "owner_kind": before.OwnerKind,
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "knowledge_doc_deleted_intent", Actor: audit.ActorUser, Source: "ui",
		ProjectID: before.ProjectID, Target: before.Title, Detail: string(detail),
	})
	if aerr != nil {
		return &pb.DeleteKnowledgeDocResponse{Status: ToPB(aerr)}, nil
	}
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, err := s.deps.Store.DeleteKnowledgeDocTx(ctx, tx, id)
		if err != nil {
			return err
		}
		if resolved.Class == projectscope.ClassProject && before.OwnerKind == "project" {
			return s.deps.Store.RecordKnowledgeDeleteTombstoneTx(ctx, tx,
				"project", resolved.ProjectID, id, before.Title, before.ChunkCount)
		}
		return nil
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.DeleteKnowledgeDocResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, id); err != nil {
		s.deps.Bus.Publish(event.Event{Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"知识文档删除的 committed 标记失败，将由启动自愈补记"}`})
	}
	return &pb.DeleteKnowledgeDocResponse{Title: before.Title, ChunkCount: before.ChunkCount, Status: OK()}, nil
}

func (s *knowledgeServer) SearchKnowledge(ctx context.Context, req *pb.SearchKnowledgeRequest) (*pb.SearchKnowledgeResponse, error) {
	kw := trimEmpty(req.GetKeyword())
	if kw == "" {
		return &pb.SearchKnowledgeResponse{Status: ToPB(status.InvalidArgument("检索关键词不能为空"))}, nil
	}
	hits, err := s.deps.Store.SearchKnowledge(ctx, kw, int(req.GetTopK()))
	if err != nil {
		return &pb.SearchKnowledgeResponse{Status: ToPB(status.As(err))}, nil
	}
	out := &pb.SearchKnowledgeResponse{Status: OK()}
	for _, h := range hits {
		out.Hits = append(out.Hits, toPBKnowledgeHit(h))
	}
	return out, nil
}

// knowledgeProjectContext attaches the already-authorized session project to a
// core-internal context (AI capability callbacks have no gRPC scope headers).
func knowledgeProjectContext(ctx context.Context, projectID string) context.Context {
	projectID = strings.TrimSpace(projectID)
	if projectID == "" {
		return ctx
	}
	if existing, ok := projectscope.FromContext(ctx); ok {
		if existing.Class == projectscope.ClassProject && existing.ProjectID == projectID {
			return ctx
		}
	}
	return projectscope.WithContext(ctx, projectscope.Resolved{
		Class: projectscope.ClassProject, ProjectID: projectID,
	})
}
