package server

// capability_report.go —— AI 生成报告能力。
//
// 文件落点由核心控制：`<data-root>/exports/<项目名>/`（与界面默认导出目录
// 同一口径）。模型只能给标题、格式、正文与使用者明确提供的授权依据，不能
// 指定任意路径，也不接触 HMAC 密钥。校验、写文件、台账与界面报告入口共用
// report.go 的同一套实现。

import (
	"context"
	"encoding/json"
	"fmt"
	"html"
	"path/filepath"
	"strings"
	"time"
	"unicode"

	"github.com/google/uuid"
	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

type capabilityReportArgs struct {
	Title      string `json:"title"`
	Format     string `json:"format"`
	Content    string `json:"content"`
	FileName   string `json:"file_name"`
	ScopeNo    string `json:"scope_no"`
	TestWindow string `json:"test_window"`
}

func capabilityReportGenerate(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityReportArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"report.generate 的参数不是约定形状: %v", err)
	}
	title := strings.TrimSpace(args.Title)
	content := args.Content
	format := strings.ToLower(strings.TrimSpace(args.Format))
	if format == "" {
		format = storage.ReportFormatMD
	}
	if title == "" {
		return capabilityResult{}, status.InvalidArgument("report.generate 缺 title —— 报告必须有标题")
	}
	if strings.TrimSpace(content) == "" {
		return capabilityResult{}, status.InvalidArgument("report.generate 缺 content —— 报告正文不能为空")
	}
	if format != storage.ReportFormatMD && format != storage.ReportFormatHTML {
		return capabilityResult{}, status.InvalidArgument(
			"AI 生成报告暂支持 md / html，收到「%s」", format)
	}
	fileName := reportCapabilityFileName(args.FileName, title, format)

	content = markAIGeneratedReport(content, format, args.ScopeNo, args.TestWindow)
	req := newCapabilityReportRequest(title, format, fileName, content)
	rs := &reportServer{deps: deps}
	rendered, verr := rs.validateAndRenderReport(ctx, req)
	if verr != nil {
		return capabilityResult{}, verr
	}
	// chain_seq 用 capability.invoke 审计开始**之前**的链头 —— 与界面报告
	// 入口同一口径，不能把本次能力审计的两条记录算进“生成前链头”。
	row, werr := rs.writeReportArtifact(
		ctx, req, rendered, inv.AuditHeadSeq, storage.ReportOriginAI)
	if werr != nil {
		return capabilityResult{}, werr
	}
	stored, gerr := deps.Store.GetReport(ctx, row.ID)
	if gerr != nil {
		return capabilityResult{}, status.As(gerr)
	}
	return capabilityResult{
		Status:      "succeeded",
		Summary:     fmt.Sprintf("AI 报告「%s」已生成并写入台账（%s）", stored.Title, stored.FilePath),
		BusinessRef: stored.ID,
		Data: map[string]any{
			"report_id":    stored.ID,
			"project_id":   stored.ProjectID,
			"title":        stored.Title,
			"format":       stored.Format,
			"origin":       stored.Origin,
			"ai_generated": stored.Origin == storage.ReportOriginAI,
			"file_path":    stored.FilePath,
			"file_sha256":  stored.FileSHA256,
			"chain_seq":    stored.ChainSeq,
			"created_at":   stored.CreatedAt,
			"content_size": len(rendered.data),
		},
	}, nil
}

// capabilityReportProjectDir 对齐界面默认导出目录 `<数据根>/exports/<项目名>/`。
// 同名项目按界面同一规则追加短 id，避免两个项目把报告混进同一目录。
func capabilityReportProjectDir(
	ctx context.Context, deps Deps, project storage.Project,
) string {
	safe := safeFilenamePart(project.Name)
	if safe == "" {
		safe = shortProjectID(project.ID)
	}
	offset := 0
	for {
		rows, total, err := deps.Store.ListProjects(ctx, storage.ProjectFilter{
			Limit: 200, Offset: offset,
		})
		if err != nil {
			// 名单查不到只影响重名消歧；追加短 id 保证不会串到别的项目目录。
			return safe + "-" + shortProjectID(project.ID)
		}
		for _, other := range rows {
			if other.ID == project.ID {
				continue
			}
			otherSafe := safeFilenamePart(other.Name)
			if otherSafe == "" {
				otherSafe = shortProjectID(other.ID)
			}
			if otherSafe == safe {
				return safe + "-" + shortProjectID(project.ID)
			}
		}
		offset += len(rows)
		if len(rows) == 0 || int64(offset) >= total {
			return safe
		}
	}
}

func shortProjectID(projectID string) string {
	id := strings.TrimSpace(projectID)
	if len(id) > 8 {
		return id[:8]
	}
	if id == "" {
		return "export"
	}
	return id
}

// markAIGeneratedReport 给报告正文加不可省略的来源与授权依据抬头。
// 授权值只接受模型转述的使用者原始输入；缺省一律如实写「未填写」。
func markAIGeneratedReport(content, format, scopeNo, testWindow string) string {
	scope := singleLineReportValue(scopeNo)
	window := singleLineReportValue(testWindow)
	if format == storage.ReportFormatHTML {
		meta := fmt.Sprintf(
			`<div class="sagept-ai-generated" data-origin="ai">`+
				`<strong>AI 生成</strong><br>授权依据 · 编号：%s<br>`+
				`授权依据 · 测试时间窗：%s</div>`,
			html.EscapeString(scope), html.EscapeString(window))
		return injectAIReportHTMLMeta(content, meta)
	}
	return fmt.Sprintf(
		"> **AI 生成**\n> 授权依据 · 编号：%s\n> 授权依据 · 测试时间窗：%s\n\n%s",
		scope, window, content)
}

func singleLineReportValue(value string) string {
	value = clipText(strings.Join(strings.Fields(value), " "), 200)
	if value == "" {
		return "未填写"
	}
	return value
}

func injectAIReportHTMLMeta(content, meta string) string {
	lower := strings.ToLower(content)
	if body := strings.Index(lower, "<body"); body >= 0 {
		if end := strings.IndexByte(content[body:], '>'); end >= 0 {
			pos := body + end + 1
			return content[:pos] + "\n" + meta + content[pos:]
		}
	}
	if strings.HasPrefix(strings.TrimSpace(lower), "<!doctype") {
		if end := strings.IndexByte(content, '>'); end >= 0 {
			return content[:end+1] + "\n" + meta + content[end+1:]
		}
	}
	return meta + "\n" + content
}

func newCapabilityReportRequest(
	title, format, path, content string,
) *pb.GenerateReportRequest {
	return &pb.GenerateReportRequest{
		Title: title, Format: format,
		FilePath: path, TextPayload: content,
	}
}

func reportCapabilityFileName(requested, title, format string) string {
	base := strings.TrimSpace(requested)
	if base == "" {
		base = title
	}
	base = strings.TrimSuffix(filepath.Base(base), filepath.Ext(base))
	slug := safeFilenamePart(base)
	if slug == "" {
		slug = "report"
	}
	stamp := time.Now().UTC().Format("20060102-150405")
	return fmt.Sprintf("%s-%s-%s.%s", slug, stamp, uuid.NewString()[:8], format)
}

func safeFilenamePart(s string) string {
	var b strings.Builder
	lastDash := false
	for _, r := range s {
		switch {
		case unicode.IsLetter(r) || unicode.IsDigit(r):
			b.WriteRune(r)
			lastDash = false
		case r == '-' || r == '_' || unicode.IsSpace(r):
			if !lastDash && b.Len() > 0 {
				b.WriteByte('-')
				lastDash = true
			}
		}
		if b.Len() >= 80 {
			break
		}
	}
	return strings.Trim(b.String(), "-")
}
