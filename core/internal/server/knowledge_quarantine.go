package server

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/projectfiles"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

func toPBQuarantineItem(q storage.QuarantineItemRow, title, summary string) *pb.QuarantineItem {
	return &pb.QuarantineItem{
		Id: q.ID, Kind: q.Kind, LegacyId: q.LegacyID, Reason: q.Reason,
		Status: q.Status, Title: title, Summary: summary,
		CreatedAt: q.CreatedAt, UpdatedAt: q.UpdatedAt,
		Disposition: q.Disposition, DispositionRef: q.DispositionRef,
	}
}

func (s *knowledgeServer) ListQuarantineItems(ctx context.Context,
	req *pb.ListQuarantineItemsRequest,
) (*pb.ListQuarantineItemsResponse, error) {
	if serr := requirePlatformContext(ctx); serr != nil {
		return &pb.ListQuarantineItemsResponse{Status: ToPB(serr)}, nil
	}
	page := req.GetPage()
	limit := int(page.GetPageSize())
	if limit <= 0 {
		limit = 50
	}
	off := cursorOffset(page.GetCursor())
	statusFilter := strings.TrimSpace(req.GetStatus())
	if statusFilter == "" {
		statusFilter = "quarantined"
	}
	rows, total, err := s.deps.Store.ListQuarantineItems(ctx, req.GetKind(), statusFilter, limit, off)
	if err != nil {
		return &pb.ListQuarantineItemsResponse{Status: ToPB(status.As(err))}, nil
	}
	out := &pb.ListQuarantineItemsResponse{Status: OK(), Page: &pb.PageResponse{Total: total}}
	for _, q := range rows {
		title, summary, _, _, _, derr := s.deps.Store.DescribeQuarantineItem(ctx, q)
		if derr != nil {
			title, summary = q.LegacyID, q.Kind
		}
		out.Items = append(out.Items, toPBQuarantineItem(q, title, summary))
	}
	if off+len(rows) < int(total) {
		out.Page.NextCursor = itoa(off + len(rows))
	}
	return out, nil
}

func (s *knowledgeServer) GetQuarantineItem(ctx context.Context,
	req *pb.GetQuarantineItemRequest,
) (*pb.GetQuarantineItemResponse, error) {
	if serr := requirePlatformContext(ctx); serr != nil {
		return &pb.GetQuarantineItemResponse{Status: ToPB(serr)}, nil
	}
	q, err := s.deps.Store.GetQuarantineItem(ctx, req.GetId())
	if err != nil {
		return &pb.GetQuarantineItemResponse{Status: ToPB(status.As(err))}, nil
	}
	title, summary, preview, format, meta, derr := s.deps.Store.DescribeQuarantineItem(ctx, q)
	if derr != nil {
		return &pb.GetQuarantineItemResponse{Status: ToPB(status.As(derr))}, nil
	}
	return &pb.GetQuarantineItemResponse{
		Status: OK(), Item: toPBQuarantineItem(q, title, summary),
		Preview: preview, PreviewFormat: format, PreviewMeta: meta,
		AvailableActions: storage.QuarantineAvailableActions(q.Kind),
	}, nil
}

func (s *knowledgeServer) GetIsolationStatus(ctx context.Context,
	_ *pb.GetIsolationStatusRequest,
) (*pb.GetIsolationStatusResponse, error) {
	if serr := requirePlatformContext(ctx); serr != nil {
		return &pb.GetIsolationStatusResponse{Status: ToPB(serr)}, nil
	}
	state, serr := s.deps.Store.ReconcileIsolationState(ctx)
	if serr != nil {
		return &pb.GetIsolationStatusResponse{Status: ToPB(serr)}, nil
	}
	counts, total, err := s.deps.Store.ListQuarantineCounts(ctx)
	if err != nil {
		return &pb.GetIsolationStatusResponse{Status: ToPB(status.As(err))}, nil
	}
	out := &pb.GetIsolationStatusResponse{
		Status: OK(), State: state.State, QuarantinedItems: total, UpdatedAt: state.UpdatedAt,
	}
	for _, c := range counts {
		out.ByKind = append(out.ByKind, &pb.QuarantineKindCount{Kind: c.Kind, Count: c.Count})
	}
	return out, nil
}

func (s *knowledgeServer) DisposeQuarantineItem(ctx context.Context,
	req *pb.DisposeQuarantineItemRequest,
) (*pb.DisposeQuarantineItemResponse, error) {
	if serr := requirePlatformContext(ctx); serr != nil {
		return &pb.DisposeQuarantineItemResponse{Status: ToPB(serr)}, nil
	}
	action := strings.ToLower(strings.TrimSpace(req.GetAction()))
	item, err := s.deps.Store.GetQuarantineItem(ctx, req.GetId())
	if err != nil {
		return &pb.DisposeQuarantineItemResponse{Status: ToPB(status.As(err))}, nil
	}
	if !storage.QuarantineKindSupports(action, item.Kind) {
		return &pb.DisposeQuarantineItemResponse{Status: ToPB(status.InvalidArgument(
			"待归类项 %s 不支持处置动作 %s", item.Kind, action))}, nil
	}
	// Idempotent replay: an already-disposed item returns its recorded result
	// only for the same action; other actions are rejected.
	if item.Status != "quarantined" {
		if item.Disposition == action {
			return &pb.DisposeQuarantineItemResponse{
				Status: OK(), Action: action, ResultRef: item.DispositionRef,
				Message: fmt.Sprintf("该待归类项已处置（%s），返回既有结果", action),
			}, nil
		}
		return &pb.DisposeQuarantineItemResponse{Status: ToPB(status.Conflict(
			"该待归类项已处置为 %s，不能再次执行 %s", item.Disposition, action))}, nil
	}

	// Preview for publish: show the sanitized copy without writing anything.
	if action == "publish_platform" && req.GetPreview() {
		title, content, meta, serr := s.previewPublishFromQuarantine(ctx, item, req.GetTitle())
		if serr != nil {
			return &pb.DisposeQuarantineItemResponse{Status: ToPB(serr)}, nil
		}
		sanitizedTitle, r1 := sanitizePublishTitle(title, "")
		sanitizedContent, r2 := sanitizePublishContent(content, "")
		sanitizedMeta, r3 := sanitizePlatformMeta(meta, "")
		if sanitizedTitle == "" {
			sanitizedTitle = title
		}
		return &pb.DisposeQuarantineItemResponse{
			Status: OK(), Preview: true, Action: action,
			PreviewTitle: sanitizedTitle, PreviewContent: sanitizedContent,
			PreviewMeta: sanitizedMeta, RedactedFields: append(append(r1, r2...), r3...),
			Message: "预览为脱敏后的独立平台副本；确认后才会写入平台目录",
		}, nil
	}
	if !req.GetConfirm() {
		return &pb.DisposeQuarantineItemResponse{Status: ToPB(status.InvalidArgument(
			"处置待归类数据必须显式确认（confirm=true）；预览请传 preview=true"))}, nil
	}

	idemKey := strings.TrimSpace(req.GetIdemKey())
	if idemKey == "" {
		idemKey = fmt.Sprintf("quarantine:%d:%s", item.ID, action)
	}
	detail, _ := json.Marshal(map[string]any{
		"item_id": item.ID, "kind": item.Kind, "legacy_id": item.LegacyID,
		"action": action, "project_id": req.GetProjectId(),
		"dest_dir": req.GetDestDir(), "idem_key": idemKey,
	})
	auditProject := ""
	if action == "assign_project" {
		auditProject = strings.TrimSpace(req.GetProjectId())
	}
	seq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "quarantine_dispose_intent", Actor: audit.ActorUser, Source: "ui",
		ProjectID: auditProject, Target: item.Kind + ":" + item.LegacyID, Detail: string(detail),
	})
	if aerr != nil {
		return &pb.DisposeQuarantineItemResponse{Status: ToPB(aerr)}, nil
	}
	abort := func(e error) (*pb.DisposeQuarantineItemResponse, error) {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), seq, "待归类处置失败")
		return &pb.DisposeQuarantineItemResponse{Status: ToPB(status.As(e))}, nil
	}
	replay := func(ref, detailText string, statusValue string) (*pb.DisposeQuarantineItemResponse, error) {
		_ = s.deps.Audit.Commit(contextWithoutCancel(ctx), seq, ref)
		if st, serr := s.deps.Store.ReconcileIsolationState(ctx); serr == nil {
			if detailText != "" {
				detailText += "；"
			}
			detailText += "隔离闸门状态：" + st.State
		}
		return &pb.DisposeQuarantineItemResponse{Status: OK(), Action: action,
			ResultRef: ref, Message: detailText}, nil
	}

	switch action {
	case "assign_project":
		projectID := strings.TrimSpace(req.GetProjectId())
		if projectID == "" {
			return abort(status.InvalidArgument("归入项目必须指定 project_id"))
		}
		var resultRef, legacyFile, note string
		err := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
			if ref, det, found, e := s.deps.Store.LookupIdempotencyTx(ctx, tx, "platform", "quarantine", "dispose", idemKey); e != nil {
				return e
			} else if found && det != fmt.Sprintf("%d:%s", item.ID, action) {
				return status.Conflict("同一幂等键已用于其他待归类项或动作")
			} else if found {
				resultRef = ref
				return nil
			}
			var ref, file, noteLocal string
			ref, file, noteLocal, e := s.deps.Store.AssignQuarantineItemTx(ctx, tx, item, projectID)
			if e != nil {
				return e
			}
			resultRef, legacyFile, note = ref, file, noteLocal
			if e := s.deps.Store.SetQuarantineDispositionTx(ctx, tx, item.ID, "assigned", "assign_project", ref); e != nil {
				return e
			}
			return s.deps.Store.RecordIdempotencyTx(ctx, tx, "platform", "quarantine", "dispose", idemKey,
				ref, fmt.Sprintf("%d:%s", item.ID, action))
		})
		if err != nil {
			return abort(err)
		}
		if legacyFile != "" {
			destRel, copied, copyNote := s.copyLegacyFileIntoProject(projectID, legacyFile, item.LegacyID)
			if copied {
				if uerr := s.deps.Store.UpdateProjectKnowledgeFilePath(ctx, resultRef, projectID, destRel); uerr != nil {
					note = strings.TrimSpace(note + "；外置文件已复制到项目目录 " + destRel + "，但回写文档路径失败：" + uerr.Error())
				} else {
					note = strings.TrimSpace(note + "；外置文件已复制到项目目录 " + destRel)
				}
			} else if copyNote != "" {
				note = strings.TrimSpace(note + "；" + copyNote)
			}
		}
		if note == "" {
			note = "已归入目标项目"
		}
		return replay(resultRef, note, "assigned")

	case "publish_platform":
		var title, content, meta string
		if item.Kind == "knowledge_doc" {
			var serr *status.Error
			title, content, meta, serr = s.previewPublishFromQuarantine(ctx, item, req.GetTitle())
			if serr != nil {
				return abort(serr)
			}
		} else {
			title, content, meta, err = s.deps.Store.QuarantinePublishSource(ctx, item)
			if err != nil {
				return abort(err)
			}
			if strings.TrimSpace(req.GetTitle()) != "" {
				title = strings.TrimSpace(req.GetTitle())
			}
		}
		sanitizedTitle, _ := sanitizePublishTitle(title, "")
		sanitizedContent, _ := sanitizePublishContent(content, "")
		sanitizedMeta, _ := sanitizePlatformMeta(meta, "")
		if sanitizedTitle == "" {
			sanitizedTitle = title
		}
		if strings.TrimSpace(sanitizedContent) == "" {
			return abort(status.InvalidArgument("脱敏后正文为空，不能发布；请先导出检查原内容"))
		}
		collection := strings.TrimSpace(req.GetCollection())
		if collection == "" {
			collection = storage.KnowledgeCollectionUserNotes
		}
		var resultRef string
		err := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
			if ref, det, found, e := s.deps.Store.LookupIdempotencyTx(ctx, tx, "platform", "quarantine", "dispose", idemKey); e != nil {
				return e
			} else if found && det != fmt.Sprintf("%d:%s", item.ID, action) {
				return status.Conflict("同一幂等键已用于其他待归类项或动作")
			} else if found {
				resultRef = ref
				return nil
			}
			if item.Kind == "knowledge_doc" {
				v, _, e := s.deps.Store.CreatePlatformVersionFromContentTx(ctx, tx,
					sanitizedTitle, collection, sanitizedContent, sanitizedMeta,
					"quarantine_publish", fmt.Sprintf("quarantine:%d", item.ID),
					"quarantine", fmt.Sprintf("item:%d:%s", item.ID, idemKey))
				if e != nil {
					return e
				}
				resultRef = fmt.Sprintf("%s:v%d", v.LogicalID, v.VersionNo)
			} else {
				newID, _, e := s.deps.Store.PublishQuarantineCopyTx(ctx, tx, item,
					sanitizedTitle, sanitizedContent, fmt.Sprintf("item:%d:%s", item.ID, idemKey))
				if e != nil {
					return e
				}
				resultRef = newID
			}
			if e := s.deps.Store.SetQuarantineDispositionTx(ctx, tx, item.ID, "published", "publish_platform", resultRef); e != nil {
				return e
			}
			return s.deps.Store.RecordIdempotencyTx(ctx, tx, "platform", "quarantine", "dispose", idemKey,
				resultRef, fmt.Sprintf("%d:%s", item.ID, action))
		})
		if err != nil {
			return abort(err)
		}
		return replay(resultRef, "已发布为独立平台副本（来源对象仍保持隔离，不自动变成公共对象）", "published")

	case "export":
		destDir := strings.TrimSpace(req.GetDestDir())
		if destDir == "" || !filepath.IsAbs(destDir) {
			return abort(status.InvalidArgument("导出必须指定明确的绝对目录 dest_dir"))
		}
		info, statErr := os.Stat(destDir)
		if statErr != nil || !info.IsDir() {
			return abort(status.InvalidArgument("导出目录不存在或不是目录：%s", destDir))
		}
		fileName, content, expErr := s.deps.Store.ExportQuarantineItem(ctx, item)
		if expErr != nil {
			return abort(expErr)
		}
		finalName := fileName
		for i := 1; i < 1000; i++ {
			if _, e := os.Stat(filepath.Join(destDir, finalName)); os.IsNotExist(e) {
				break
			}
			ext := filepath.Ext(fileName)
			base := strings.TrimSuffix(fileName, ext)
			finalName = fmt.Sprintf("%s-%d%s", base, i, ext)
		}
		destPath := filepath.Join(destDir, finalName)
		if err := os.WriteFile(destPath, []byte(content), 0o600); err != nil {
			return abort(status.Internal("写导出文件失败: %v", err))
		}
		var resultRef string
		err := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
			if ref, det, found, e := s.deps.Store.LookupIdempotencyTx(ctx, tx, "platform", "quarantine", "dispose", idemKey); e != nil {
				return e
			} else if found && det != fmt.Sprintf("%d:%s", item.ID, action) {
				return status.Conflict("同一幂等键已用于其他待归类项或动作")
			} else if found {
				resultRef = ref
				return nil
			}
			resultRef = destPath
			if e := s.deps.Store.SetQuarantineDispositionTx(ctx, tx, item.ID, "exported", "export", destPath); e != nil {
				return e
			}
			return s.deps.Store.RecordIdempotencyTx(ctx, tx, "platform", "quarantine", "dispose", idemKey,
				destPath, fmt.Sprintf("%d:%s", item.ID, action))
		})
		if err != nil {
			_ = os.Remove(destPath)
			return abort(err)
		}
		return replay(resultRef, "已导出到用户目录；外部副本不再由项目接口读写", "exported")

	case "delete":
		var files []string
		var resultRef string
		err := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
			if ref, det, found, e := s.deps.Store.LookupIdempotencyTx(ctx, tx, "platform", "quarantine", "dispose", idemKey); e != nil {
				return e
			} else if found && det != fmt.Sprintf("%d:%s", item.ID, action) {
				return status.Conflict("同一幂等键已用于其他待归类项或动作")
			} else if found {
				resultRef = ref
				return nil
			}
			var e error
			files, e = s.deps.Store.DeleteQuarantineLegacyTx(ctx, tx, item)
			if e != nil {
				return e
			}
			resultRef = item.Kind + ":" + item.LegacyID
			if e := s.deps.Store.SetQuarantineDispositionTx(ctx, tx, item.ID, "deleted", "delete", resultRef); e != nil {
				return e
			}
			return s.deps.Store.RecordIdempotencyTx(ctx, tx, "platform", "quarantine", "dispose", idemKey,
				resultRef, fmt.Sprintf("%d:%s", item.ID, action))
		})
		if err != nil {
			return abort(err)
		}
		removed := 0
		for _, f := range files {
			if s.removeLegacyFileUnderDataRoot(f) {
				removed++
			}
		}
		msg := fmt.Sprintf("隔离对象已删除；移除隔离文件 %d 个，删除事实保留在审计链", removed)
		return replay(resultRef, msg, "deleted")
	}
	return abort(status.InvalidArgument("未知的处置动作：%s", action))
}

func (s *knowledgeServer) previewPublishFromQuarantine(ctx context.Context,
	item storage.QuarantineItemRow, titleOverride string,
) (title, content, meta string, serr *status.Error) {
	title, content, meta, err := s.deps.Store.QuarantinePublishSource(ctx, item)
	if err != nil {
		return "", "", "", status.As(err)
	}
	if strings.TrimSpace(titleOverride) != "" {
		title = strings.TrimSpace(titleOverride)
	}
	return title, content, meta, nil
}

// resolveLegacyFileUnderDataRoot only accepts regular files whose real path is
// inside the configured data root. Absolute paths elsewhere, traversal and
// symlink escapes are never read or deleted.
func (s *knowledgeServer) resolveLegacyFileUnderDataRoot(raw string) (string, bool) {
	raw = strings.TrimSpace(raw)
	dataRoot := strings.TrimSpace(s.deps.Cfg.DataRoot)
	if raw == "" || dataRoot == "" {
		return "", false
	}
	root, err := filepath.Abs(dataRoot)
	if err != nil {
		return "", false
	}
	realRoot, err := filepath.EvalSymlinks(root)
	if err != nil {
		return "", false
	}
	candidate := raw
	if !filepath.IsAbs(candidate) {
		candidate = filepath.Join(realRoot, filepath.FromSlash(candidate))
	}
	real, err := filepath.EvalSymlinks(candidate)
	if err != nil {
		return "", false
	}
	rel, err := filepath.Rel(realRoot, real)
	if err != nil || rel == ".." || strings.HasPrefix(rel, ".."+string(filepath.Separator)) || filepath.IsAbs(rel) {
		return "", false
	}
	info, err := os.Stat(real)
	if err != nil || !info.Mode().IsRegular() {
		return "", false
	}
	return real, true
}

func (s *knowledgeServer) copyLegacyFileIntoProject(projectID, legacyPath, legacyID string) (destRel string, copied bool, note string) {
	src, ok := s.resolveLegacyFileUnderDataRoot(legacyPath)
	if !ok {
		return "", false, "外置文件不在数据根内或不可读，未复制（仅迁移正文）"
	}
	data, err := os.ReadFile(src)
	if err != nil {
		return "", false, "外置文件读取失败，未复制：" + err.Error()
	}
	root, err := projectfiles.ProjectRoot(s.deps.Cfg.DataRoot, projectID)
	if err != nil {
		return "", false, "项目目录不可用，未复制外置文件：" + err.Error()
	}
	base := filepath.Base(src)
	name := fmt.Sprintf("legacy-%s-%s", shortID(legacyID), sanitizeFileComponent(base))
	target, cleanLoc, err := projectfiles.ResolveForWrite(root, "knowledge/"+name)
	if err != nil {
		return "", false, "项目目录拒绝写入外置文件：" + err.Error()
	}
	if err := os.WriteFile(target, data, 0o600); err != nil {
		return "", false, "复制外置文件失败：" + err.Error()
	}
	return "projects/" + projectID + "/knowledge/" + cleanLoc, true, ""
}

func (s *knowledgeServer) removeLegacyFileUnderDataRoot(raw string) bool {
	target, ok := s.resolveLegacyFileUnderDataRoot(raw)
	if !ok {
		return false
	}
	if err := os.Remove(target); err == nil {
		return true
	}
	return false
}

func shortID(v string) string {
	sum := sha256.Sum256([]byte(v))
	return hex.EncodeToString(sum[:])[:8]
}

func sanitizeFileComponent(s string) string {
	s = strings.TrimSpace(s)
	if s == "" {
		return "file"
	}
	var b strings.Builder
	for _, r := range s {
		if r == '/' || r == '\\' || r == ':' || r < 0x20 {
			b.WriteRune('_')
		} else {
			b.WriteRune(r)
		}
	}
	out := strings.Trim(b.String(), ". ")
	if len([]rune(out)) > 60 {
		out = string([]rune(out)[:60])
	}
	if out == "" {
		return "file"
	}
	return out
}
