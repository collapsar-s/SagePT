package server

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"strings"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/projectscope"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

func requirePlatformContext(ctx context.Context) *status.Error {
	resolved, ok := projectscope.FromContext(ctx)
	if !ok || resolved.Class != projectscope.ClassPlatform {
		return status.PlatformScopeRejected("平台知识管理必须在项目之外的平台上下文调用")
	}
	return nil
}

func toPBPlatformVersion(v storage.PlatformKnowledgeVersionRow) *pb.PlatformKnowledgeVersion {
	return &pb.PlatformKnowledgeVersion{
		LogicalId: v.LogicalID, VersionNo: v.VersionNo, DocId: v.DocID,
		Title: v.Title, Collection: v.Collection, ContentHash: v.ContentHash,
		Meta: v.Meta, SourceKind: v.SourceKind, SourceRef: v.SourceRef,
		CreatedAt: v.CreatedAt, WithdrawnAt: v.WithdrawnAt,
		WithdrawnReason: v.WithdrawnReason, InUse: v.InUse, Selectable: v.Selectable,
	}
}

func (s *knowledgeServer) ListPlatformKnowledge(ctx context.Context,
	req *pb.ListPlatformKnowledgeRequest,
) (*pb.ListPlatformKnowledgeResponse, error) {
	if serr := requirePlatformContext(ctx); serr != nil {
		return &pb.ListPlatformKnowledgeResponse{Status: ToPB(serr)}, nil
	}
	limit := int(req.GetLimit())
	if limit <= 0 {
		limit = 100
	}
	if limit > 200 {
		limit = 200
	}
	entries, total, err := s.deps.Store.ListPlatformKnowledgeEntries(ctx, req.GetKeyword(), limit, int(req.GetOffset()))
	if err != nil {
		return &pb.ListPlatformKnowledgeResponse{Status: ToPB(status.As(err))}, nil
	}
	out := &pb.ListPlatformKnowledgeResponse{Status: OK(), Total: total}
	catalog, _ := s.deps.Store.CountPlatformCatalogProjectionDocs(ctx)
	out.CatalogProjectionDocs = catalog
	for _, e := range entries {
		item := &pb.PlatformKnowledgeEntry{
			LogicalId: e.LogicalID, Collection: e.Collection, Title: e.Title,
			CreatedAt: e.CreatedAt, UpdatedAt: e.UpdatedAt,
		}
		if e.Draft != nil {
			item.Draft = &pb.PlatformKnowledgeDraft{
				LogicalId: e.Draft.LogicalID, Collection: e.Draft.Collection,
				Title: e.Draft.Title, Content: e.Draft.Content, Meta: e.Draft.Meta,
				UpdatedAt: e.Draft.UpdatedAt,
			}
		}
		for _, v := range e.Versions {
			item.Versions = append(item.Versions, toPBPlatformVersion(v))
		}
		out.Entries = append(out.Entries, item)
	}
	return out, nil
}

func (s *knowledgeServer) SavePlatformKnowledgeDraft(ctx context.Context,
	req *pb.SavePlatformKnowledgeDraftRequest,
) (*pb.SavePlatformKnowledgeDraftResponse, error) {
	if serr := requirePlatformContext(ctx); serr != nil {
		return &pb.SavePlatformKnowledgeDraftResponse{Status: ToPB(serr)}, nil
	}
	var draft storage.PlatformKnowledgeDraftRow
	detail, _ := json.Marshal(map[string]any{
		"logical_id": req.GetLogicalId(), "title": strings.TrimSpace(req.GetTitle()),
		"collection": req.GetCollection(),
	})
	seq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "knowledge_platform_draft_saved_intent", Actor: audit.ActorUser, Source: "ui",
		Target: strings.TrimSpace(req.GetTitle()), Detail: string(detail),
	})
	if aerr != nil {
		return &pb.SavePlatformKnowledgeDraftResponse{Status: ToPB(aerr)}, nil
	}
	err := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var serr error
		draft, serr = s.deps.Store.SavePlatformKnowledgeDraftTx(ctx, tx,
			req.GetLogicalId(), req.GetCollection(), req.GetTitle(), req.GetContent(), req.GetMeta())
		return serr
	})
	if err != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), seq, "草稿保存失败")
		return &pb.SavePlatformKnowledgeDraftResponse{Status: ToPB(status.As(err))}, nil
	}
	_ = s.deps.Audit.Commit(contextWithoutCancel(ctx), seq, draft.LogicalID)
	return &pb.SavePlatformKnowledgeDraftResponse{
		Status: OK(),
		Draft: &pb.PlatformKnowledgeDraft{
			LogicalId: draft.LogicalID, Collection: draft.Collection, Title: draft.Title,
			Content: draft.Content, Meta: draft.Meta, UpdatedAt: draft.UpdatedAt,
		},
	}, nil
}

func (s *knowledgeServer) PublishPlatformKnowledge(ctx context.Context,
	req *pb.PublishPlatformKnowledgeRequest,
) (*pb.PublishPlatformKnowledgeResponse, error) {
	if serr := requirePlatformContext(ctx); serr != nil {
		return &pb.PublishPlatformKnowledgeResponse{Status: ToPB(serr)}, nil
	}
	logicalID := strings.TrimSpace(req.GetLogicalId())
	var version storage.PlatformKnowledgeVersionRow
	detail, _ := json.Marshal(map[string]any{"logical_id": logicalID, "idem_key": req.GetIdemKey()})
	seq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "knowledge_platform_published_intent", Actor: audit.ActorUser, Source: "ui",
		Target: logicalID, Detail: string(detail),
	})
	if aerr != nil {
		return &pb.PublishPlatformKnowledgeResponse{Status: ToPB(aerr)}, nil
	}
	err := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var e error
		version, _, e = s.deps.Store.PublishPlatformKnowledgeTx(ctx, tx, logicalID, req.GetIdemKey())
		return e
	})
	if err != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), seq, "平台发布失败")
		return &pb.PublishPlatformKnowledgeResponse{Status: ToPB(status.As(err))}, nil
	}
	_ = s.deps.Audit.Commit(contextWithoutCancel(ctx), seq,
		fmt.Sprintf("%s:v%d", version.LogicalID, version.VersionNo))
	return &pb.PublishPlatformKnowledgeResponse{Status: OK(), Version: toPBPlatformVersion(version)}, nil
}

func (s *knowledgeServer) WithdrawPlatformKnowledgeVersion(ctx context.Context,
	req *pb.WithdrawPlatformKnowledgeVersionRequest,
) (*pb.WithdrawPlatformKnowledgeVersionResponse, error) {
	if serr := requirePlatformContext(ctx); serr != nil {
		return &pb.WithdrawPlatformKnowledgeVersionResponse{Status: ToPB(serr)}, nil
	}
	logicalID := strings.TrimSpace(req.GetLogicalId())
	var version storage.PlatformKnowledgeVersionRow
	detail, _ := json.Marshal(map[string]any{"logical_id": logicalID, "version_no": req.GetVersionNo(), "reason": req.GetReason()})
	seq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "knowledge_platform_withdrawn_intent", Actor: audit.ActorUser, Source: "ui",
		Target: fmt.Sprintf("%s:v%d", logicalID, req.GetVersionNo()), Detail: string(detail),
	})
	if aerr != nil {
		return &pb.WithdrawPlatformKnowledgeVersionResponse{Status: ToPB(aerr)}, nil
	}
	err := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var e error
		version, e = s.deps.Store.WithdrawPlatformKnowledgeVersionTx(ctx, tx, logicalID, req.GetVersionNo(), req.GetReason())
		return e
	})
	if err != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), seq, "平台下架失败")
		return &pb.WithdrawPlatformKnowledgeVersionResponse{Status: ToPB(status.As(err))}, nil
	}
	_ = s.deps.Audit.Commit(contextWithoutCancel(ctx), seq, fmt.Sprintf("%s:v%d", logicalID, version.VersionNo))
	return &pb.WithdrawPlatformKnowledgeVersionResponse{Status: OK(), Version: toPBPlatformVersion(version)}, nil
}

func (s *knowledgeServer) DeletePlatformKnowledgeVersion(ctx context.Context,
	req *pb.DeletePlatformKnowledgeVersionRequest,
) (*pb.DeletePlatformKnowledgeVersionResponse, error) {
	if serr := requirePlatformContext(ctx); serr != nil {
		return &pb.DeletePlatformKnowledgeVersionResponse{Status: ToPB(serr)}, nil
	}
	logicalID := strings.TrimSpace(req.GetLogicalId())
	seq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "knowledge_platform_version_deleted_intent", Actor: audit.ActorUser, Source: "ui",
		Target: fmt.Sprintf("%s:v%d", logicalID, req.GetVersionNo()),
		Detail: fmt.Sprintf(`{"logical_id":%q,"version_no":%d}`, logicalID, req.GetVersionNo()),
	})
	if aerr != nil {
		return &pb.DeletePlatformKnowledgeVersionResponse{Status: ToPB(aerr)}, nil
	}
	err := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.deps.Store.DeletePlatformKnowledgeVersionTx(ctx, tx, logicalID, req.GetVersionNo())
	})
	if err != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), seq, "平台版本删除失败")
		return &pb.DeletePlatformKnowledgeVersionResponse{Status: ToPB(status.As(err))}, nil
	}
	_ = s.deps.Audit.Commit(contextWithoutCancel(ctx), seq, fmt.Sprintf("%s:v%d", logicalID, req.GetVersionNo()))
	return &pb.DeletePlatformKnowledgeVersionResponse{Status: OK(), Deleted: true}, nil
}

func (s *knowledgeServer) GetPlatformKnowledgeVersion(ctx context.Context,
	req *pb.GetPlatformKnowledgeVersionRequest,
) (*pb.GetPlatformKnowledgeVersionResponse, error) {
	if serr := requirePlatformContext(ctx); serr != nil {
		return &pb.GetPlatformKnowledgeVersionResponse{Status: ToPB(serr)}, nil
	}
	v, err := s.deps.Store.GetPlatformKnowledgeVersion(ctx, req.GetLogicalId(), req.GetVersionNo())
	if err != nil {
		return &pb.GetPlatformKnowledgeVersionResponse{Status: ToPB(status.As(err))}, nil
	}
	chunks, cerr := s.deps.Store.GetKnowledgeChunksRaw(ctx, v.DocID)
	if cerr != nil {
		return &pb.GetPlatformKnowledgeVersionResponse{Status: ToPB(status.As(cerr))}, nil
	}
	out := &pb.GetPlatformKnowledgeVersionResponse{Status: OK(), Version: toPBPlatformVersion(v)}
	for _, c := range chunks {
		out.Content += c.Text
		out.Chunks = append(out.Chunks, &pb.KnowledgeChunk{
			Id: c.ID, ChunkIndex: c.ChunkIndex, Text: c.Text, TokenCount: c.TokenCount,
		})
	}
	return out, nil
}

func (s *knowledgeServer) RebuildPlatformKnowledgeIndex(ctx context.Context,
	req *pb.RebuildPlatformKnowledgeIndexRequest,
) (*pb.RebuildPlatformKnowledgeIndexResponse, error) {
	if serr := requirePlatformContext(ctx); serr != nil {
		return &pb.RebuildPlatformKnowledgeIndexResponse{Status: ToPB(serr)}, nil
	}
	started, detail := s.rebuildPlatformVectors(ctx, req.GetFresh())
	if started {
		s.auditVectorAdmin(ctx, "knowledge_platform_vector_rebuild_intent",
			"platform_knowledge", fmt.Sprintf(`{"fresh":%t}`, req.GetFresh()))
	}
	return &pb.RebuildPlatformKnowledgeIndexResponse{Status: OK(), Started: started, Detail: detail}, nil
}
