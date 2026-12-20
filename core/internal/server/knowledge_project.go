package server

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"strings"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/projectscope"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

func toPBSelection(sel storage.KnowledgeSelectionRow) *pb.KnowledgeSelection {
	return &pb.KnowledgeSelection{
		LogicalId: sel.LogicalID, VersionNo: sel.VersionNo, Title: sel.Title,
		Collection: sel.Collection, ContentHash: sel.ContentHash,
		SelectedAt: sel.SelectedAt, Withdrawn: strings.TrimSpace(sel.WithdrawnAt) != "",
		UpgradeAvailable: sel.UpgradeAvailable, LatestVersionNo: sel.LatestVersionNo,
	}
}

func (s *knowledgeServer) ListSelectablePlatformKnowledge(ctx context.Context,
	req *pb.ListSelectablePlatformKnowledgeRequest,
) (*pb.ListSelectablePlatformKnowledgeResponse, error) {
	if _, serr := projectIDFromContext(ctx); serr != nil {
		return &pb.ListSelectablePlatformKnowledgeResponse{Status: ToPB(serr)}, nil
	}
	page := req.GetPage()
	limit := int(page.GetPageSize())
	if limit <= 0 {
		limit = 100
	}
	off := cursorOffset(page.GetCursor())
	rows, total, err := s.deps.Store.ListSelectablePlatformKnowledge(ctx, req.GetKeyword(), limit, off)
	if err != nil {
		return &pb.ListSelectablePlatformKnowledgeResponse{Status: ToPB(status.As(err))}, nil
	}
	out := &pb.ListSelectablePlatformKnowledgeResponse{Status: OK(),
		Page: &pb.PageResponse{Total: total}}
	for _, v := range rows {
		out.Versions = append(out.Versions, toPBPlatformVersion(v))
	}
	if off+len(rows) < int(total) {
		out.Page.NextCursor = itoa(off + len(rows))
	}
	return out, nil
}

func (s *knowledgeServer) ListKnowledgeSelections(ctx context.Context,
	_ *pb.ListKnowledgeSelectionsRequest,
) (*pb.ListKnowledgeSelectionsResponse, error) {
	projectID, serr := projectIDFromContext(ctx)
	if serr != nil {
		return &pb.ListKnowledgeSelectionsResponse{Status: ToPB(serr)}, nil
	}
	rows, err := s.deps.Store.ListKnowledgeSelections(ctx, projectID)
	if err != nil {
		return &pb.ListKnowledgeSelectionsResponse{Status: ToPB(status.As(err))}, nil
	}
	out := &pb.ListKnowledgeSelectionsResponse{Status: OK()}
	for _, row := range rows {
		out.Selections = append(out.Selections, toPBSelection(row))
	}
	return out, nil
}

func (s *knowledgeServer) SetKnowledgeSelection(ctx context.Context,
	req *pb.SetKnowledgeSelectionRequest,
) (*pb.SetKnowledgeSelectionResponse, error) {
	projectID, serr := projectIDFromContext(ctx)
	if serr != nil {
		return &pb.SetKnowledgeSelectionResponse{Status: ToPB(serr)}, nil
	}
	action := strings.ToLower(strings.TrimSpace(req.GetAction()))
	logicalID := strings.TrimSpace(req.GetLogicalId())
	if logicalID == "" {
		return &pb.SetKnowledgeSelectionResponse{Status: ToPB(status.InvalidArgument("logical_id 不能为空"))}, nil
	}
	detail, _ := json.Marshal(map[string]any{
		"project_id": projectID, "logical_id": logicalID,
		"version_no": req.GetVersionNo(), "action": action,
	})
	seq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "knowledge_selection_changed_intent", Actor: audit.ActorUser, Source: "ui",
		ProjectID: projectID, Target: logicalID, Detail: string(detail),
	})
	if aerr != nil {
		return &pb.SetKnowledgeSelectionResponse{Status: ToPB(aerr)}, nil
	}
	var sel *storage.KnowledgeSelectionRow
	err := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var e error
		sel, e = s.deps.Store.SetKnowledgeSelectionTx(ctx, tx, projectID, logicalID, req.GetVersionNo(), action)
		return e
	})
	if err != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), seq, "知识选择调整失败")
		return &pb.SetKnowledgeSelectionResponse{Status: ToPB(status.As(err))}, nil
	}
	_ = s.deps.Audit.Commit(contextWithoutCancel(ctx), seq, logicalID)
	out := &pb.SetKnowledgeSelectionResponse{Status: OK()}
	if sel != nil {
		out.Selection = toPBSelection(*sel)
	}
	return out, nil
}

func (s *knowledgeServer) CopyPlatformKnowledge(ctx context.Context,
	req *pb.CopyPlatformKnowledgeRequest,
) (*pb.CopyPlatformKnowledgeResponse, error) {
	projectID, serr := projectIDFromContext(ctx)
	if serr != nil {
		return &pb.CopyPlatformKnowledgeResponse{Status: ToPB(serr)}, nil
	}
	logicalID := strings.TrimSpace(req.GetLogicalId())
	if logicalID == "" || req.GetVersionNo() <= 0 {
		return &pb.CopyPlatformKnowledgeResponse{Status: ToPB(status.InvalidArgument(
			"复制平台知识必须指定 logical_id 与精确的 version_no"))}, nil
	}
	idemKey := strings.TrimSpace(req.GetIdemKey())
	if idemKey == "" {
		idemKey = fmt.Sprintf("copy:%s:%d:%s", logicalID, req.GetVersionNo(), strings.TrimSpace(req.GetTitle()))
	}
	detail, _ := json.Marshal(map[string]any{
		"logical_id": logicalID, "version_no": req.GetVersionNo(), "idem_key": idemKey,
	})
	seq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "knowledge_copied_from_platform_intent", Actor: audit.ActorUser, Source: "ui",
		ProjectID: projectID, Target: logicalID, Detail: string(detail),
	})
	if aerr != nil {
		return &pb.CopyPlatformKnowledgeResponse{Status: ToPB(aerr)}, nil
	}
	var doc storage.KnowledgeDocRow
	err := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var e error
		doc, _, e = s.deps.Store.CopyPlatformKnowledgeToProjectTx(ctx, tx,
			projectID, logicalID, req.GetVersionNo(), req.GetTitle(), idemKey)
		return e
	})
	if err != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), seq, "复制平台知识失败")
		return &pb.CopyPlatformKnowledgeResponse{Status: ToPB(status.As(err))}, nil
	}
	_ = s.deps.Audit.Commit(contextWithoutCancel(ctx), seq, doc.ID)
	return &pb.CopyPlatformKnowledgeResponse{Status: OK(), Doc: toPBKnowledgeDoc(doc)}, nil
}

func (s *knowledgeServer) PublishProjectKnowledge(ctx context.Context,
	req *pb.PublishProjectKnowledgeRequest,
) (*pb.PublishProjectKnowledgeResponse, error) {
	projectID, serr := projectIDFromContext(ctx)
	if serr != nil {
		return &pb.PublishProjectKnowledgeResponse{Status: ToPB(serr)}, nil
	}
	docID := strings.TrimSpace(req.GetDocId())
	if docID == "" {
		return &pb.PublishProjectKnowledgeResponse{Status: ToPB(status.InvalidArgument("doc_id 不能为空"))}, nil
	}
	doc, gerr := s.deps.Store.GetKnowledgeDoc(ctx, docID)
	if gerr != nil {
		return &pb.PublishProjectKnowledgeResponse{Status: ToPB(status.As(gerr))}, nil
	}
	if doc.OwnerKind != "project" || doc.ProjectID != projectID {
		return &pb.PublishProjectKnowledgeResponse{Status: ToPB(status.ProjectObjectNotFound("当前项目内不存在"))}, nil
	}
	chunks, cerr := s.deps.Store.GetKnowledgeChunks(ctx, docID)
	if cerr != nil {
		return &pb.PublishProjectKnowledgeResponse{Status: ToPB(status.As(cerr))}, nil
	}
	var texts []string
	for _, c := range chunks {
		texts = append(texts, c.Text)
	}
	rawContent := strings.Join(texts, "\n\n")

	title := strings.TrimSpace(req.GetTitle())
	if title == "" {
		title = doc.Title
	}
	title, redactedTitle := sanitizePublishTitle(title, projectID)
	content, redactedContent := sanitizePublishContent(rawContent, projectID)
	meta, redactedMeta := sanitizePlatformMeta(doc.Meta, projectID)
	redacted := append(append(redactedTitle, redactedContent...), redactedMeta...)
	if strings.TrimSpace(content) == "" {
		return &pb.PublishProjectKnowledgeResponse{Status: ToPB(status.InvalidArgument(
			"脱敏后正文为空，不能发布为平台共享知识"))}, nil
	}
	collection := strings.TrimSpace(req.GetCollection())
	if collection == "" {
		collection = doc.Collection
	}
	if !storage.ValidKnowledgeCollection(collection) {
		collection = storage.KnowledgeCollectionUserNotes
	}
	if req.GetPreview() {
		return &pb.PublishProjectKnowledgeResponse{
			Status: OK(), Preview: true, SanitizedTitle: title,
			SanitizedContent: content, SanitizedMeta: meta, RedactedFields: redacted,
		}, nil
	}
	idemKey := strings.TrimSpace(req.GetIdemKey())
	if idemKey == "" {
		sum := sha256.Sum256([]byte(projectID + "|" + doc.ID + "|" + title + "|" + doc.ContentHash))
		idemKey = "publish:" + hex.EncodeToString(sum[:12])
	}
	detail, _ := json.Marshal(map[string]any{
		"project_id": projectID, "doc_id": doc.ID, "title": title,
		"collection": collection, "redacted_fields": redacted, "idem_key": idemKey,
	})
	seq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "knowledge_published_to_platform_intent", Actor: audit.ActorUser, Source: "ui",
		ProjectID: projectID, Target: title, Detail: string(detail),
	})
	if aerr != nil {
		return &pb.PublishProjectKnowledgeResponse{Status: ToPB(aerr)}, nil
	}
	var version storage.PlatformKnowledgeVersionRow
	err := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var e error
		// The platform copy is an independent platform-owned object; run the
		// storage write under an explicit platform context (the RPC itself was
		// already authorized as a project action above).
		storageCtx := projectscope.WithContext(ctx, projectscope.Resolved{Class: projectscope.ClassPlatform})
		version, _, e = s.deps.Store.CreatePlatformVersionFromContentTx(storageCtx, tx,
			title, collection, content, meta, "project_copy", "", "project:"+projectID, idemKey)
		return e
	})
	if err != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), seq, "发布到平台失败")
		return &pb.PublishProjectKnowledgeResponse{Status: ToPB(status.As(err))}, nil
	}
	_ = s.deps.Audit.Commit(contextWithoutCancel(ctx), seq,
		fmt.Sprintf("%s:v%d", version.LogicalID, version.VersionNo))
	return &pb.PublishProjectKnowledgeResponse{
		Status: OK(), Preview: false, SanitizedTitle: version.Title,
		SanitizedContent: content, SanitizedMeta: version.Meta, RedactedFields: redacted,
		LogicalId: version.LogicalID, VersionNo: version.VersionNo,
		Version: toPBPlatformVersion(version),
	}, nil
}

func (s *knowledgeServer) GetKnowledgeScope(ctx context.Context,
	_ *pb.GetKnowledgeScopeRequest,
) (*pb.GetKnowledgeScopeResponse, error) {
	projectID, serr := projectIDFromContext(ctx)
	if serr != nil {
		return &pb.GetKnowledgeScopeResponse{Status: ToPB(serr)}, nil
	}
	summary, err := s.deps.Store.GetKnowledgeScopeSummary(ctx, projectID)
	if err != nil {
		return &pb.GetKnowledgeScopeResponse{Status: ToPB(status.As(err))}, nil
	}
	out := &pb.GetKnowledgeScopeResponse{
		Status: OK(),
		Scope: &pb.KnowledgeScope{
			SystemRelease: summary.SystemRelease, SystemManifestHash: summary.SystemManifestHash,
			SystemDocs: summary.SystemDocs, SelectedPlatformDocs: summary.SelectedPlatformDocs,
			ProjectDocs: summary.ProjectDocs,
		},
	}
	for _, v := range summary.SelectedVersions {
		out.Scope.SelectedVersions = append(out.Scope.SelectedVersions, toPBPlatformVersion(v))
	}
	return out, nil
}
