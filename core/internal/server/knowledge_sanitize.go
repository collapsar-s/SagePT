package server

import (
	"encoding/json"
	"regexp"
	"strings"
)

var (
	absPathPattern = regexp.MustCompile(`(?:[A-Za-z]:\\[^\s"']+|/(?:Users|home|tmp|var|private|opt|etc)/[^\s"']+)`)
	sensitiveLine  = regexp.MustCompile(`(?i)\b(project_id|session_id|agent_id|task_id|workflow_id|run_id|parent_task_id|file_path|template_path|content_ref|evidence|credential|credentials|password|passwd|api[_-]?key|secret|access[_-]?token|auth[_-]?token|private[_-]?key)\b\s*[:=]`)
	inlineSecret   = regexp.MustCompile(`(?i)(bearer\s+[A-Za-z0-9._~+/=-]{8,}|\b(?:sk|ghp|gho|xox[baprs])[-_][A-Za-z0-9_-]{8,}|\bAKIA[0-9A-Z]{12,})`)
)

var safeMetaKeys = map[string]bool{
	"format": true, "tags": true, "license": true, "category": true,
	"difficulty": true, "platform": true, "kind": true,
}

// sanitizePlatformMeta keeps only public descriptive metadata. Project ids,
// paths, session/agent/task references, credentials and evidence are removed.
func sanitizePlatformMeta(raw, forbiddenProjectID string) (string, []string) {
	out := map[string]any{}
	var redacted []string
	if strings.TrimSpace(raw) != "" {
		var parsed map[string]any
		if json.Unmarshal([]byte(raw), &parsed) == nil {
			for k, v := range parsed {
				lk := strings.ToLower(strings.TrimSpace(k))
				if !safeMetaKeys[lk] {
					redacted = append(redacted, k)
					continue
				}
				s := strings.TrimSpace(toStringValue(v))
				if forbiddenProjectID != "" && strings.Contains(s, forbiddenProjectID) {
					redacted = append(redacted, k)
					continue
				}
				if absPathPattern.MatchString(s) || strings.Contains(s, "..") {
					redacted = append(redacted, k)
					continue
				}
				if sensitiveLine.MatchString(s) {
					redacted = append(redacted, k)
					continue
				}
				out[k] = v
			}
		}
	}
	if _, ok := out["format"]; !ok {
		out["format"] = "md"
	}
	out["sanitized"] = true
	encoded, _ := json.Marshal(out)
	return string(encoded), redacted
}

func toStringValue(v any) string {
	switch t := v.(type) {
	case string:
		return t
	default:
		b, _ := json.Marshal(v)
		return string(b)
	}
}

// sanitizePublishContent strips project identifiers, internal absolute paths
// and lines carrying sensitive references. It never summarizes with a model
// and never auto-selects "extra" content: only the chosen document content is
// copied.
func sanitizePublishContent(content, forbiddenProjectID string) (string, []string) {
	var redacted []string
	if strings.TrimSpace(forbiddenProjectID) != "" && strings.Contains(content, forbiddenProjectID) {
		content = strings.ReplaceAll(content, forbiddenProjectID, "[已移除项目标识]")
		redacted = append(redacted, "project_id_references")
	}
	lines := strings.Split(content, "\n")
	kept := make([]string, 0, len(lines))
	removedSensitive := false
	removedPath := false
	for _, line := range lines {
		if sensitiveLine.MatchString(line) {
			kept = append(kept, "[已移除敏感/内部引用行]")
			removedSensitive = true
			continue
		}
		if absPathPattern.MatchString(line) {
			line = absPathPattern.ReplaceAllString(line, "[已移除内部路径]")
			removedPath = true
		}
		if inlineSecret.MatchString(line) {
			line = inlineSecret.ReplaceAllString(line, "[已脱敏凭据]")
			redacted = append(redacted, "inline_credentials")
		}
		kept = append(kept, line)
	}
	if removedSensitive {
		redacted = append(redacted, "sensitive_or_internal_lines")
	}
	if removedPath {
		redacted = append(redacted, "absolute_paths")
	}
	return strings.TrimSpace(strings.Join(kept, "\n")), redacted
}

func sanitizePublishTitle(title, forbiddenProjectID string) (string, []string) {
	var redacted []string
	if strings.TrimSpace(forbiddenProjectID) != "" && strings.Contains(title, forbiddenProjectID) {
		title = strings.ReplaceAll(title, forbiddenProjectID, "[已移除项目标识]")
		redacted = append(redacted, "title_project_reference")
	}
	if absPathPattern.MatchString(title) {
		title = absPathPattern.ReplaceAllString(title, "[已移除内部路径]")
		redacted = append(redacted, "title_absolute_path")
	}
	return strings.TrimSpace(title), redacted
}
