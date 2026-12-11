package server

// payload.go —— 「Payload 速查」域（B2，设计方案 V6.2 §7.3.6.2）。
//
// 只读三读一写：分类树 / 列表 / 详情 + 导入。速查台是**只读**的（I-12）——
// 内容的增删改只在导入侧完成，界面上没有任何编辑入口。
//
// ⚠️ 三条红线（与 knowledge.proto 文件头一致）：
//
//  1. **L-1 只复制不执行**：本契约没有"执行"语义。命令文本里的 {{目标}} 占位符
//     由界面在内存里替换展示，核心永远收不到、也不需要收到变量值。
//  2. **L-2 同名不同物**：tool_commands 是"用法说明书"，与「工具与集成」的
//     已登记工具互不写入。
//  3. **L-3 变量值不落库**：导入数据里只有占位符与样例值（default_target 是
//     数据集自带的示例值，不是用户输入）；用户填写的目标值没有任何到达核心的路径。
//
// 导入格式 = 转换器输出（scripts/dev/convert_payloader.py）：
//
//	{"meta": {source, license, ...}, "payloads": [...], "tools": [...]}
//
// R-3：meta.source / meta.license 必填——许可与出处随数据入库，条目 extra 里
// 缺失时由核心从 meta 补齐（每条投影都自带出处，B3 引用时能答"这知识哪来的"）。

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"strings"

	_ "embed"

	"github.com/google/uuid"
	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/logging"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

// 预置样例：随二进制发布（go:embed，POC 预置先例——内容重，不适合写成 Go 字面量）。
// 由 scripts/dev/convert_payloader.py 生成；改了转换器要同步重新生成。
//
//go:embed payload_samples.json
var payloadSamplesJSON []byte

const payloadSeedKey = "payload_presets_seeded"

// payloadSeedDone 是"已经装过一次"的标记值（与 presetSeedDone 同一约定）。
const payloadSeedDone = "1"

// 导入单消息上限 14MB：16MB 通道留 2MB 余量（全量 JSON 实测约 6MB）。
const maxPayloadImportBytes = 14 << 20

type payloadImportMeta struct {
	Source        string `json:"source"`
	SourceVersion string `json:"source_version"`
	License       string `json:"license"`
	UpstreamURL   string `json:"upstream_url"`
}

// payloadImportItem / toolImportItem 是导入 JSON 的条目形状（与转换器一一对应）。
type payloadImportItem struct {
	ExternalID  string   `json:"external_id"`
	Title       string   `json:"title"`
	Category    string   `json:"category"`
	SubCategory string   `json:"subcategory"`
	Tags        []string `json:"tags"`
	Platform    string   `json:"platform"`
	Difficulty  string   `json:"difficulty"`
	Content     string   `json:"content"`
	WafVariants []struct {
		Title       string `json:"title"`
		Command     string `json:"command"`
		Description string `json:"description"`
		Platform    string `json:"platform"`
	} `json:"waf_variants"`
	Extra map[string]any `json:"extra"`
}

type toolImportItem struct {
	ExternalID string `json:"external_id"`
	ToolName   string `json:"tool_name"`
	Category   string `json:"category"`
	Platform   string `json:"platform"`
	Install    string `json:"install"`
	Commands   []struct {
		Title       string          `json:"title"`
		Command     string          `json:"command"`
		Description string          `json:"description"`
		Platform    string          `json:"platform"`
		Breakdown   json.RawMessage `json:"breakdown"`
	} `json:"commands"`
	Refs  json.RawMessage `json:"refs"`
	Extra map[string]any  `json:"extra"`
}

type payloadImportFile struct {
	Meta     payloadImportMeta   `json:"meta"`
	Payloads []payloadImportItem `json:"payloads"`
	Tools    []toolImportItem    `json:"tools"`
}

// parsePayloadImport 解析并校验导入 JSON（全量校验，任何一条坏数据都不写）。
// 条目 extra 缺出处字段时从 meta 补齐（R-3：库里的每条数据都自带出处）。
func parsePayloadImport(data []byte) (*payloadImportFile, error) {
	if len(data) == 0 {
		return nil, fmt.Errorf("导入数据为空")
	}
	if len(data) > maxPayloadImportBytes {
		return nil, fmt.Errorf("导入数据超过上限（%d MB）", maxPayloadImportBytes>>20)
	}
	var file payloadImportFile
	if err := json.Unmarshal(data, &file); err != nil {
		return nil, fmt.Errorf("导入 JSON 解析失败：%v", err)
	}
	if strings.TrimSpace(file.Meta.Source) == "" || strings.TrimSpace(file.Meta.License) == "" {
		return nil, fmt.Errorf("导入数据缺少来源声明（meta.source / meta.license 必填）——" +
			"许可与出处要随每条数据入库（R-3）")
	}
	seen := map[string]bool{}
	// ⑧ 起条目内容校验（标题/分类/命令正文/工具名）**不在解析期整批拒**——
	// 解析期只管文件级矛盾（缺出处 / external_id 重复 / JSON 坏）；
	// 条目级坏数据由 ImportPayloadData 的预检挑出点名，好条目照常进。
	for i := range file.Payloads {
		p := &file.Payloads[i]
		if p.ExternalID != "" {
			if seen["p:"+p.ExternalID] {
				return nil, fmt.Errorf("载荷 external_id 重复：%s", p.ExternalID)
			}
			seen["p:"+p.ExternalID] = true
		}
		p.Extra = ensureAttribution(p.Extra, file.Meta)
	}
	for i := range file.Tools {
		t := &file.Tools[i]
		if t.ExternalID != "" {
			if seen["t:"+t.ExternalID] {
				return nil, fmt.Errorf("工具 external_id 重复：%s", t.ExternalID)
			}
			seen["t:"+t.ExternalID] = true
		}
		t.Extra = ensureAttribution(t.Extra, file.Meta)
	}
	return &file, nil
}

// ensureAttribution 把 meta 的 source / license / upstream_url 补进条目 extra
// （条目自带的可交给转换器写好；手写 JSON 的导入从这里兜底）。
func ensureAttribution(extra map[string]any, meta payloadImportMeta) map[string]any {
	if extra == nil {
		extra = map[string]any{}
	}
	for k, v := range map[string]string{
		"source":       meta.Source,
		"license":      meta.License,
		"upstream_url": meta.UpstreamURL,
	} {
		if v == "" {
			continue
		}
		if cur, _ := extra[k].(string); strings.TrimSpace(cur) == "" {
			extra[k] = v
		}
	}
	return extra
}

// buildPayloadRow 导入条目 → 存储行。
//
// ⚠️ 子分类没有自己的列（0025 口径：分类树从 extra JSON 读 $.subcategory）——
// 导入条目顶层的 subcategory 在这里归位进 extra，读写两边口径对齐。
func buildPayloadItemRow(p payloadImportItem, origin string) storage.PayloadItemRow {
	row := storage.NewPayloadItem(p.ExternalID, p.Title, p.Category)
	row.Platform = p.Platform
	row.Difficulty = p.Difficulty
	row.Content = p.Content
	row.Origin = origin
	if p.SubCategory != "" {
		if cur, _ := p.Extra["subcategory"].(string); strings.TrimSpace(cur) == "" {
			p.Extra["subcategory"] = strings.TrimSpace(p.SubCategory)
		}
	}
	if b, err := json.Marshal(p.Tags); err == nil && len(p.Tags) > 0 {
		row.Tags = string(b)
	}
	if len(p.WafVariants) > 0 {
		if b, err := json.Marshal(p.WafVariants); err == nil {
			row.WAFVariants = string(b)
		}
	}
	if b, err := json.Marshal(p.Extra); err == nil {
		row.Extra = string(b)
	}
	return row
}

func buildToolCommandRow(t toolImportItem, origin string) storage.ToolCommandRow {
	row := storage.NewToolCommand(t.ExternalID, t.ToolName, t.Category)
	row.Platform = t.Platform
	row.Install = t.Install
	row.Origin = origin
	if cmds := t.Commands; len(cmds) > 0 {
		type cmdView struct {
			Title       string          `json:"title"`
			Command     string          `json:"command"`
			Description string          `json:"description"`
			Platform    string          `json:"platform"`
			Breakdown   json.RawMessage `json:"breakdown,omitempty"`
		}
		views := make([]cmdView, 0, len(cmds))
		for _, c := range cmds {
			views = append(views, cmdView{
				Title: c.Title, Command: c.Command,
				Description: c.Description, Platform: c.Platform,
				Breakdown: c.Breakdown,
			})
		}
		if b, err := json.Marshal(views); err == nil {
			row.Commands = string(b)
		}
	}
	if len(t.Refs) > 0 {
		row.Refs = string(t.Refs)
	}
	if b, err := json.Marshal(t.Extra); err == nil {
		row.Extra = string(b)
	}
	return row
}

// ---------------------------------------------------------------------------
// RPC 实现
// ---------------------------------------------------------------------------

// ListPayloadCategories 分类树带条数（I-3）。
func (s *knowledgeServer) ListPayloadCategories(ctx context.Context, req *pb.ListPayloadCategoriesRequest) (*pb.ListPayloadCategoriesResponse, error) {
	cats, err := s.deps.Store.CountPayloadCategories(ctx, req.GetKind())
	if err != nil {
		return &pb.ListPayloadCategoriesResponse{Status: ToPB(status.As(err))}, nil
	}
	out := &pb.ListPayloadCategoriesResponse{Status: OK()}
	for _, c := range cats {
		out.Categories = append(out.Categories, &pb.PayloadCategoryCount{
			Category:    c.Category,
			Subcategory: c.SubCategory,
			Count:       c.Count,
		})
	}
	return out, nil
}

// ListPayloadItems 列表 + 关键字过滤（I-2 / I-3 同一条取数路径）。
func (s *knowledgeServer) ListPayloadItems(ctx context.Context, req *pb.ListPayloadItemsRequest) (*pb.ListPayloadItemsResponse, error) {
	items, err := s.deps.Store.ListPayloadItems(ctx, req.GetKind(), req.GetCategory(),
		req.GetSubcategory(), req.GetKeyword(), int64(req.GetLimit()))
	if err != nil {
		return &pb.ListPayloadItemsResponse{Status: ToPB(status.As(err))}, nil
	}
	out := &pb.ListPayloadItemsResponse{Status: OK()}
	for _, it := range items {
		out.Items = append(out.Items, &pb.PayloadItem{
			Id:          it.ID,
			ExternalId:  it.ExternalID,
			Title:       it.Title,
			Category:    it.Category,
			Subcategory: it.SubCategory,
			Tags:        it.Tags,
			Platform:    it.Platform,
			Difficulty:  it.Difficulty,
			WafCount:    it.WafCount,
			CmdCount:    it.CmdCount,
			SyncStatus:  it.SyncStatus,
			UpdatedAt:   it.UpdatedAt,
		})
	}
	return out, nil
}

// GetPayloadDetail 详情（按 kind 二选一；不存在报 NOT_FOUND，不返回空壳）。
func (s *knowledgeServer) GetPayloadDetail(ctx context.Context, req *pb.GetPayloadDetailRequest) (*pb.GetPayloadDetailResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.GetPayloadDetailResponse{Status: ToPB(status.InvalidArgument("条目编号不能为空"))}, nil
	}
	out := &pb.GetPayloadDetailResponse{}
	switch req.GetKind() {
	case storage.PayloadKindPayload:
		row, err := s.deps.Store.GetPayloadItem(ctx, id)
		if err != nil {
			return &pb.GetPayloadDetailResponse{Status: ToPB(status.As(err))}, nil
		}
		detail := &pb.PayloadDetail{
			Id:          row.ID,
			ExternalId:  row.ExternalID,
			Title:       row.Title,
			Category:    row.Category,
			Subcategory: row.SubCategory,
			Tags:        row.Tags,
			Platform:    row.Platform,
			Difficulty:  row.Difficulty,
			Content:     row.Content,
			Extra:       row.Extra,
			Origin:      row.Origin,
			SyncStatus:  row.SyncStatus,
			KbDocId:     row.KBDocID,
			UpdatedAt:   row.UpdatedAt,
		}
		if row.WAFVariants != "" {
			var variants []struct {
				Title       string `json:"title"`
				Command     string `json:"command"`
				Description string `json:"description"`
				Platform    string `json:"platform"`
			}
			if err := json.Unmarshal([]byte(row.WAFVariants), &variants); err == nil {
				for _, v := range variants {
					detail.WafVariants = append(detail.WafVariants, &pb.PayloadWafVariant{
						Title: v.Title, Command: v.Command,
						Description: v.Description, Platform: v.Platform,
					})
				}
			}
		}
		out.Payload = detail
	case storage.PayloadKindTool:
		row, err := s.deps.Store.GetToolCommand(ctx, id)
		if err != nil {
			return &pb.GetPayloadDetailResponse{Status: ToPB(status.As(err))}, nil
		}
		out.Tool = &pb.ToolCommandDetail{
			Id:         row.ID,
			ExternalId: row.ExternalID,
			ToolName:   row.ToolName,
			Category:   row.Category,
			Platform:   row.Platform,
			Install:    row.Install,
			Commands:   row.Commands,
			Refs:       row.Refs,
			Extra:      row.Extra,
			Origin:     row.Origin,
			SyncStatus: row.SyncStatus,
			KbDocId:    row.KBDocID,
			UpdatedAt:  row.UpdatedAt,
		}
	default:
		return &pb.GetPayloadDetailResponse{Status: ToPB(status.InvalidArgument(
			"速查台类别不认识：%s（payload / tool）", req.GetKind()))}, nil
	}
	out.Status = OK()
	return out, nil
}

// ImportPayloadData 导入速查台数据（写路径：审计三段式；dry_run 只数不写）。
//
// merge = 按 external_id 幂等，已存在跳过（重复导入不产生重复条目）；
// overwrite = 已存在整条替换内容字段（保留 id 与 created_at）。
// ⑧ 导入预检：坏条目（内容不合格）在写库前即挑出、点名上报、不进库，
// 不再"一条坏、整批拒"；好条目仍在单事务里提交——一条失败整体回滚，不留半截（G-3）。
func (s *knowledgeServer) ImportPayloadData(ctx context.Context, req *pb.ImportPayloadDataRequest) (*pb.ImportPayloadDataResponse, error) {
	mode := trimEmpty(req.GetMode())
	if mode != "merge" && mode != "overwrite" {
		return &pb.ImportPayloadDataResponse{Status: ToPB(status.InvalidArgument(
			"导入方式只认 merge / overwrite，收到：%q", mode))}, nil
	}
	overwrite := mode == "overwrite"
	file, perr := parsePayloadImport(req.GetData())
	if perr != nil {
		return &pb.ImportPayloadDataResponse{Status: ToPB(status.InvalidArgument("%s", perr.Error()))}, nil
	}

	// ⑧ 预检：与落库**同一个**校验函数（storage.Validate*Row）逐条体检，
	// 规则永不漂移。坏条目只从本次导入里剔除，文件整体照常处理。
	ps, ts := payloadImportRows(file, storage.PayloadOriginImport)
	resp := &pb.ImportPayloadDataResponse{
		Status: OK(), DryRun: req.GetDryRun(),
		PayloadsTotal: int64(len(file.Payloads)),
		ToolsTotal:    int64(len(file.Tools)),
	}
	goodP := make([]storage.PayloadItemRow, 0, len(ps))
	goodT := make([]storage.ToolCommandRow, 0, len(ts))
	for i, row := range ps {
		if verr := storage.ValidatePayloadRow(row); verr != nil {
			resp.BadPayloads++
			resp.BadItems = append(resp.BadItems, &pb.ImportBadItem{
				Kind: "payload", Name: row.Title,
				Reason: fmt.Sprintf("第 %d 条载荷：%s", i+1, status.HumanMessage(verr))})
			continue
		}
		goodP = append(goodP, row)
	}
	for i, row := range ts {
		if verr := storage.ValidateToolRow(row); verr != nil {
			resp.BadTools++
			resp.BadItems = append(resp.BadItems, &pb.ImportBadItem{
				Kind: "tool", Name: row.ToolName,
				Reason: fmt.Sprintf("第 %d 个工具：%s", i+1, status.HumanMessage(verr))})
			continue
		}
		goodT = append(goodT, row)
	}

	if req.GetDryRun() {
		// 预览：数一遍"有多少会撞上已存在"，让导入前知道会发生什么。
		// 只数体检合格的条目——坏条目本来就不进库，不占 written 名额。
		for _, row := range goodP {
			exists, err := s.deps.Store.PayloadExternalExists(ctx, row.ExternalID, true)
			if err != nil {
				return &pb.ImportPayloadDataResponse{Status: ToPB(status.As(err))}, nil
			}
			if exists {
				resp.PayloadsSkipped++
			}
		}
		for _, row := range goodT {
			exists, err := s.deps.Store.PayloadExternalExists(ctx, row.ExternalID, false)
			if err != nil {
				return &pb.ImportPayloadDataResponse{Status: ToPB(status.As(err))}, nil
			}
			if exists {
				resp.ToolsSkipped++
			}
		}
		resp.PayloadsWritten = int64(len(goodP)) - resp.PayloadsSkipped
		resp.ToolsWritten = int64(len(goodT)) - resp.ToolsSkipped
		return resp, nil
	}

	sessionID := uuid.NewString()
	detail, _ := json.Marshal(map[string]any{
		"session":  sessionID,
		"mode":     mode,
		"source":   file.Meta.Source,
		"license":  file.Meta.License,
		"payloads": len(file.Payloads),
		"tools":    len(file.Tools),
		"bad":      resp.BadPayloads + resp.BadTools,
		"via":      "ui-import",
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "payload_data_imported_intent",
		Actor:     audit.ActorUser, Source: "ui",
		Target: file.Meta.Source, Detail: string(detail),
	})
	if aerr != nil {
		return &pb.ImportPayloadDataResponse{Status: ToPB(aerr)}, nil
	}

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		// 只写体检合格的条目（⑧）：坏条目已在上面剔除并点名。
		for _, row := range goodP {
			written, id, err := s.deps.Store.UpsertPayloadItemTx(ctx, tx, row, overwrite)
			if err != nil {
				return err
			}
			if written {
				resp.PayloadsWritten++
				// B3 单一入口（G-2）：主表落库的同一事务里投影进知识库。
				row.ID = id
				if err := s.deps.Store.SyncPayloadItemToKnowledgeTx(ctx, tx, row); err != nil {
					return err
				}
			} else {
				resp.PayloadsSkipped++
			}
		}
		for _, row := range goodT {
			written, id, err := s.deps.Store.UpsertToolCommandTx(ctx, tx, row, overwrite)
			if err != nil {
				return err
			}
			if written {
				resp.ToolsWritten++
				row.ID = id
				if err := s.deps.Store.SyncToolCommandToKnowledgeTx(ctx, tx, row); err != nil {
					return err
				}
			} else {
				resp.ToolsSkipped++
			}
		}
		return nil
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.ImportPayloadDataResponse{Status: ToPB(status.As(werr))}, nil
	}

	// 导入成功 → 立刻叫 AI 建索引（2026-10-05 所有者裁定：导入后不再干等巡检）。
	// 只在**真的写入了新条目**时触发 —— 写入 0（全是已存在 / 坏条目）没有新数据
	// 要建，触发也是空转。⚠️ 落点取"写入成功（werr==nil）"而不是"审计 Commit
	// 成功"：Commit 失败仍算导入成功（数据已落库），等它会让新数据不触发。
	if resp.PayloadsWritten+resp.ToolsWritten > 0 {
		s.triggerIndexAfterImport(ctx)
	}

	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, sessionID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"Payload 导入的 committed 标记失败，将由启动自愈补记"}`,
		})
	}
	return resp, nil
}

// triggerIndexAfterImport 导入成功后的自动建索引触发（**异步、不阻塞导入返回**）。
//
// 与设置页「重建索引」共用唯一出口 `vectorRebuildRequest` —— 本仓库红线：
// 同一件事只留一个入口。此处**不重置状态、不记审计**：它不是"人在界面上要求
// 重算"，只是把刚落库的新数据交给 AI 补算（fresh=false，只补没算完的）。
//
// 失败**不影响导入结果**（导入本身已经成功）：只记一行日志；AI 不在时由每
// 600 秒的巡检兜底，界面文案如实说明（"若 AI 未连接，等它就绪后自动补跑"）。
func (s *knowledgeServer) triggerIndexAfterImport(ctx context.Context) {
	go func() {
		// 脱离请求生命周期：导入 RPC 马上返回，不能让它把触发掐掉。
		started, detail, err := vectorRebuildRequest(
			contextWithoutCancel(ctx), s.deps.AIBridge, false)
		if err != nil {
			// 「没接线」是预期状态（AI 没起），不打日志；真·失败才留痕。
			if !errors.Is(err, errVectorAIBridgeAbsent) {
				logging.Warn("[core] ⚠️ 导入后自动建索引未触发：%v\n", err)
			}
			return
		}
		logging.Info("[core] 导入后自动建索引：started=%t %s\n", started, detail)
	}()
}

// ---------------------------------------------------------------------------
// 预置样例（照 SeedPresetSkills 先例：启动时装一次、失败不拦启动）
// ---------------------------------------------------------------------------

// payloadImportRows 把解析好的文件展开成待写行（种子与导入共用同一条校验路）。
func payloadImportRows(file *payloadImportFile, origin string) ([]storage.PayloadItemRow, []storage.ToolCommandRow) {
	var ps []storage.PayloadItemRow
	var ts []storage.ToolCommandRow
	for _, p := range file.Payloads {
		ps = append(ps, buildPayloadItemRow(p, origin))
	}
	for _, t := range file.Tools {
		ts = append(ts, buildToolCommandRow(t, origin))
	}
	return ps, ts
}

// SeedPayloadSamples 首次启动装一份预置样例（payload_presets_seeded 标记）。
//
// ⚠️ **只装一次**：标记落 settings。之后使用者就算删光样例也不会被塞回来
// ——删掉是使用者的决定。⚠️ **失败不拦启动**（调用方如实打日志）。
// 幂等：merge 语义，已存在的 external_id 跳过。
func SeedPayloadSamples(ctx context.Context, deps Deps) (int, *status.Error) {
	if strings.TrimSpace(deps.Store.GetSettingWithDefault(ctx, payloadSeedKey, "")) == payloadSeedDone {
		return 0, nil
	}
	file, err := parsePayloadImport(payloadSamplesJSON)
	if err != nil {
		return 0, status.Internal("预置载荷样例读不出来（这是程序自带数据的问题，不是你的操作）：%v", err)
	}
	ps, ts := payloadImportRows(file, storage.PayloadOriginPreset)

	sessionID := uuid.NewString()
	detail, _ := json.Marshal(map[string]any{
		"session":  sessionID,
		"mode":     "merge",
		"source":   file.Meta.Source,
		"license":  file.Meta.License,
		"payloads": len(ps),
		"tools":    len(ts),
		"via":      "preset-seed",
	})
	intentSeq, aerr := deps.Audit.Begin(ctx, audit.Record{
		EventType: "payload_data_imported_intent",
		Actor:     audit.ActorUser, Source: "ui",
		Target: file.Meta.Source, Detail: string(detail),
	})
	if aerr != nil {
		return 0, aerr
	}

	installed := 0
	werr := deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		for _, row := range ps {
			written, id, err := deps.Store.UpsertPayloadItemTx(ctx, tx, row, false)
			if err != nil {
				return err
			}
			if written {
				installed++
				// B3 单一入口（G-2）：种子落库即投影（同一事务，G-3）。
				row.ID = id
				if err := deps.Store.SyncPayloadItemToKnowledgeTx(ctx, tx, row); err != nil {
					return err
				}
			}
		}
		for _, row := range ts {
			written, id, err := deps.Store.UpsertToolCommandTx(ctx, tx, row, false)
			if err != nil {
				return err
			}
			if written {
				installed++
				row.ID = id
				if err := deps.Store.SyncToolCommandToKnowledgeTx(ctx, tx, row); err != nil {
					return err
				}
			}
		}
		// 标记与数据同一事务：要么"装好 + 已标记"，要么全没有。
		// expectedVersion=0 = 新增场景不校验版本（settings.go 的约定）。
		return deps.Store.SetSettingTx(ctx, tx, payloadSeedKey, payloadSeedDone, 0)
	})
	if werr != nil {
		_ = deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return 0, status.As(werr)
	}
	if err := deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, sessionID); err != nil {
		deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"预置载荷样例装入的 committed 标记失败，将由启动自愈补记"}`,
		})
	}
	return installed, nil
}
