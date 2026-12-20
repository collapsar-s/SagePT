package server

import (
	"context"
	"encoding/json"
	"strings"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/storage"
)

// storedCitation is the exact source identity recorded at answer-generation
// time. Availability is intentionally NOT stored: it is re-derived on read so
// deleted/withdrawn sources show unavailable without duplicating full text.
type storedCitation struct {
	Kind          string `json:"kind"`
	DocID         string `json:"doc_id"`
	ChunkID       string `json:"chunk_id"`
	ChunkIndex    string `json:"chunk_index,omitempty"`
	Title         string `json:"title"`
	LogicalID     string `json:"logical_id,omitempty"`
	VersionNo     int64  `json:"version_no,omitempty"`
	SystemVersion string `json:"system_version,omitempty"`
	ContentHash   string `json:"content_hash"`
	SourceNote    string `json:"source_note,omitempty"`
}

type resolvedCitation struct {
	storedCitation
	Availability string
}

func citationFromHit(h map[string]any) storedCitation {
	return storedCitation{
		Kind: stringFromMap(h, "owner_kind"), DocID: stringFromMap(h, "doc_id"),
		ChunkID: stringFromMap(h, "chunk_id"), ChunkIndex: stringFromMap(h, "chunk_index"),
		Title: stringFromMap(h, "doc_title"), LogicalID: stringFromMap(h, "logical_id"),
		VersionNo: int64FromMap(h, "version_no"), SystemVersion: stringFromMap(h, "system_version"),
		ContentHash: stringFromMap(h, "content_hash"),
	}
}

func stringFromMap(m map[string]any, key string) string {
	v, ok := m[key]
	if !ok || v == nil {
		return ""
	}
	if s, ok := v.(string); ok {
		return s
	}
	return strings.TrimSpace(toJSONScalarString(v))
}

func toJSONScalarString(v any) string {
	b, _ := json.Marshal(v)
	return strings.Trim(string(b), `"`)
}

func int64FromMap(m map[string]any, key string) int64 {
	v, ok := m[key]
	if !ok || v == nil {
		return 0
	}
	switch n := v.(type) {
	case float64:
		return int64(n)
	case int64:
		return n
	case int:
		return int64(n)
	case json.Number:
		i, _ := n.Int64()
		return i
	default:
		return 0
	}
}

// buildCitationsJSON validates every cited hit against the current project's
// allowed knowledge set and records canonical source identity. Model/Python
// supplied text is never trusted: only ids/hashes that re-resolve in SQLite
// are recorded.
func (s *aiServer) buildCitationsJSON(ctx context.Context, projectID string,
	toolCalls []storageToolCall,
) string {
	scoped := knowledgeProjectContext(ctx, projectID)
	out := make([]storedCitation, 0, 8)
	seen := map[string]bool{}
	addByChunk := func(chunkID, docID, chunkIndexHint string) {
		chunkID = strings.TrimSpace(chunkID)
		docID = strings.TrimSpace(docID)
		if chunkID == "" || seen[chunkID] {
			return
		}
		hit, ok, err := s.deps.Store.GetKnowledgeChunkCandidateForProject(scoped, chunkID, projectID)
		if err != nil || !ok {
			return
		}
		if docID != "" && hit.DocID != docID {
			return
		}
		seen[chunkID] = true
		idx := chunkIndexHint
		if idx == "" {
			idx = itoa(int(hit.ChunkIndex))
		}
		out = append(out, storedCitation{
			Kind: hit.OwnerKind, DocID: hit.DocID, ChunkID: hit.ChunkID,
			ChunkIndex: idx, Title: hit.DocTitle, LogicalID: hit.LogicalID,
			VersionNo: hit.VersionNo, SystemVersion: hit.SystemVersion,
			ContentHash: hit.ContentHash,
		})
	}
	for _, tc := range toolCalls {
		if !strings.HasPrefix(tc.CapabilityID, "knowledge.") {
			continue
		}
		data, ok := tc.Data.(map[string]any)
		if !ok {
			continue
		}
		if hits, ok := data["hits"].([]any); ok {
			for _, raw := range hits {
				h, ok := raw.(map[string]any)
				if !ok {
					continue
				}
				addByChunk(stringFromMap(h, "chunk_id"), stringFromMap(h, "doc_id"),
					stringFromMap(h, "chunk_index"))
			}
		}
		if chunks, ok := data["chunks"].([]any); ok {
			docID := stringFromMap(data, "doc_id")
			for _, raw := range chunks {
				c, ok := raw.(map[string]any)
				if !ok {
					continue
				}
				addByChunk(stringFromMap(c, "chunk_id"), docID,
					stringFromMap(c, "chunk_index"))
			}
		}
		if len(out) >= 50 {
			break
		}
	}
	if len(out) > 50 {
		out = out[:50]
	}
	encoded, _ := json.Marshal(out)
	return string(encoded)
}

// resolveStoredCitations re-checks each stored source against the CURRENT
// project's allowed set and withdrawn/system-release state. Unavailable
// sources keep their recorded identity and are never replaced with live text.
func isLegacyHistoryMessage(createdAt, cutoverAt string) bool {
	if strings.TrimSpace(cutoverAt) == "" {
		return false
	}
	if created, err := time.Parse(time.RFC3339Nano, createdAt); err == nil {
		if cut, cerr := time.Parse(time.RFC3339Nano, cutoverAt); cerr == nil {
			return !created.After(cut)
		}
	}
	return createdAt <= cutoverAt
}

func (s *aiServer) resolveStoredCitations(ctx context.Context, sess storage.AISessionRow,
	msg storage.AIMessageRow,
) []resolvedCitation {
	legacy := sess.LegacyHistory && isLegacyHistoryMessage(msg.CreatedAt, sess.LegacyCutoverAt)
	raw := strings.TrimSpace(msg.RagRefs)
	if raw == "" {
		return nil
	}
	var stored []storedCitation
	if json.Unmarshal([]byte(raw), &stored) != nil {
		return nil
	}
	if len(stored) > 100 {
		stored = stored[:100]
	}
	projectID := sess.ProjectID
	scoped := knowledgeProjectContext(ctx, projectID)
	release := ""
	if rel, err := s.deps.Store.GetSystemKnowledgeRelease(ctx); err == nil && rel != nil {
		release = rel.Release
	}
	out := make([]resolvedCitation, 0, len(stored))
	for _, c := range stored {
		rc := resolvedCitation{storedCitation: c, Availability: "unavailable"}
		if !legacy && c.ChunkID != "" && c.DocID != "" {
			hit, ok, err := s.deps.Store.GetKnowledgeChunkCandidateForProject(scoped, c.ChunkID, projectID)
			if err == nil && ok && hit.DocID == c.DocID && hit.ContentHash == c.ContentHash &&
				hit.OwnerKind == c.Kind {
				available := true
				switch c.Kind {
				case "platform":
					if withdrawn, werr := s.deps.Store.PlatformVersionWithdrawn(ctx, c.LogicalID, c.VersionNo); werr != nil || withdrawn {
						available = false
					}
				case "system":
					if release == "" || c.SystemVersion != release {
						available = false
					}
				}
				if available {
					rc.Availability = "available"
				}
			}
		}
		out = append(out, rc)
	}
	return out
}

func toPBCitations(cits []resolvedCitation) []*pb.KnowledgeCitation {
	out := make([]*pb.KnowledgeCitation, 0, len(cits))
	for _, c := range cits {
		out = append(out, &pb.KnowledgeCitation{
			Kind: c.Kind, DocId: c.DocID, ChunkId: c.ChunkID, ChunkIndex: c.ChunkIndex,
			Title: c.Title, LogicalId: c.LogicalID, VersionNo: c.VersionNo,
			SystemVersion: c.SystemVersion, ContentHash: c.ContentHash,
			Availability: c.Availability, SourceNote: c.SourceNote,
		})
	}
	return out
}
