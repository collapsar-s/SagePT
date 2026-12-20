// tools_integrations.go —— 工具与集成 · API Key 台账 + 第三方数据源台账
// （2026-10-12）。
//
// 为什么单独一个文件：`tools.go` 里是"内置工具只读表 + 外部工具登记"，
// 与本文件的**两类凭据与数据**是两回事（前者是"平台能调什么"，后者是
// "调的时候拿什么去调、从哪拿数据"）。同域多文件在本包有先例
// （`knowledge.go` / `knowledge_hybrid.go` / `knowledge_vector_admin.go`）。
//
// 本批口径（所有者 2026-10-12 裁定，详见 proto/core/v1/tools.proto 文件头）：
//   - 只做**台账**：登记 / 编辑 / 停用 / 删除 / 总开关；
//   - **不做真连网动作**（测试连接 / 立即同步）—— 没有真实外部服务密钥可验，
//     做了只能靠"故意填错看报错"，等于没验；
//   - 密钥本体落 `data/runtime/api.keys.json`（0600），台账里只存脱敏值。
package server

import (
	"context"
	"database/sql"
	"encoding/json"
	"strings"
	"time"

	"github.com/google/uuid"
	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/tools"
)

// ============================================================
// API Key 台账
// ============================================================

func (s *toolServer) ListApiKeys(ctx context.Context, _ *pb.ListApiKeysRequest) (*pb.ListApiKeysResponse, error) {
	entries, lerr := loadAPIKeys(ctx, s)
	if lerr != nil {
		return &pb.ListApiKeysResponse{Status: ToPB(lerr)}, nil
	}
	now := time.Now().UTC()
	out := make([]*pb.ApiKey, 0, len(entries))
	for _, e := range entries {
		out = append(out, toAPIKeyPB(e, now))
	}
	return &pb.ListApiKeysResponse{Keys: out, Status: OK()}, nil
}

// UpsertApiKey 新增或整体替换编辑（id 空 = 新增）。
//
// 两条与外部工具登记**不同**的规矩：
//   - `secret` 只在新增时必填；编辑时留空 = "密钥值不动"（界面读不到完整密钥，
//     所以它也不可能把旧值传回来）；
//   - 密钥本体先落盘、台账后落库。反过来的话，一旦落库成功而落盘失败，
//     台账里会出现一条"看得见、但取不出密钥"的记录 —— 界面无从分辨。
func (s *toolServer) UpsertApiKey(ctx context.Context, req *pb.UpsertApiKeyRequest) (*pb.UpsertApiKeyResponse, error) {
	name := trimEmpty(req.GetName())
	purpose := trimEmpty(req.GetPurpose())
	if name == "" {
		return &pb.UpsertApiKeyResponse{Status: ToPB(status.InvalidArgument("密钥名称不能为空"))}, nil
	}
	if !tools.ValidAPIKeyPurpose(purpose) {
		// 提示里的清单**从白名单本身取**，不写死 —— 写死过一次，加新用途时
		// 那句话就成了假话（外部工具那边踩过同一个坑）。
		return &pb.UpsertApiKeyResponse{Status: ToPB(status.InvalidArgument(
			"未知用途：%s（支持 %s）", purpose, strings.Join(tools.APIKeyPurposes, " / ")))}, nil
	}
	expires := trimEmpty(req.GetExpiresAt())
	if expires != "" {
		if _, perr := time.Parse(time.RFC3339, expires); perr != nil {
			return &pb.UpsertApiKeyResponse{Status: ToPB(status.InvalidArgument(
				"过期时间格式不合法（应为 RFC 3339，如 2027-01-01T00:00:00Z）"))}, nil
		}
	}

	secret := ""
	if strings.TrimSpace(req.GetSecret()) != "" {
		var cleanMsg string
		secret, cleanMsg = tools.CleanSecret(req.GetSecret())
		if cleanMsg != "" {
			return &pb.UpsertApiKeyResponse{Status: ToPB(status.InvalidArgument("%s", cleanMsg))}, nil
		}
	}
	if req.GetId() == "" && secret == "" {
		return &pb.UpsertApiKeyResponse{Status: ToPB(status.InvalidArgument("新建密钥时必须填写密钥值"))}, nil
	}

	entries, lerr := loadAPIKeys(ctx, s)
	if lerr != nil {
		return &pb.UpsertApiKeyResponse{Status: ToPB(lerr)}, nil
	}
	editIdx := -1
	for i, e := range entries {
		if req.GetId() != "" && e.ID == req.GetId() {
			editIdx = i
			continue
		}
		if e.Name == name {
			return &pb.UpsertApiKeyResponse{Status: ToPB(status.InvalidArgument("已存在同名密钥：%s", name))}, nil
		}
	}
	if req.GetId() != "" && editIdx < 0 {
		return &pb.UpsertApiKeyResponse{Status: ToPB(status.NotFound("要编辑的密钥不存在：%s", req.GetId()))}, nil
	}

	now := time.Now().UTC().Format(time.RFC3339)
	var entry tools.APIKeyEntry
	if editIdx >= 0 {
		entry = entries[editIdx]
		entry.Name, entry.Purpose, entry.ExpiresAt = name, purpose, expires
		if secret != "" {
			entry.Masked = tools.MaskSecret(secret)
		}
		entry.UpdatedAt = now
	} else {
		entry = tools.APIKeyEntry{
			ID: "k-" + uuid.NewString()[:8], Name: name, Purpose: purpose,
			Masked: tools.MaskSecret(secret), Enabled: true,
			ExpiresAt: expires, CreatedAt: now, UpdatedAt: now,
		}
	}

	// ---- 先写密钥本体（记下旧值，台账写失败时原样退回去）----
	dataRoot := s.deps.Cfg.DataRoot
	prevSecret, hadPrev := tools.ReadAPIKeySecret(dataRoot, entry.ID)
	if secret != "" {
		if werr := tools.SetAPIKeySecret(dataRoot, entry.ID, secret); werr != nil {
			return &pb.UpsertApiKeyResponse{Status: ToPB(status.Internal("写入密钥文件失败：%v", werr))}, nil
		}
	}
	rollbackSecret := func() {
		if secret == "" {
			return
		}
		if hadPrev {
			_ = tools.SetAPIKeySecret(dataRoot, entry.ID, prevSecret)
			return
		}
		_ = tools.DeleteAPIKeySecret(dataRoot, entry.ID)
	}

	action := "created"
	if editIdx >= 0 {
		action = "updated"
	}
	// ⚠️ 事件类型写成**两条完整字面量**，不许拼接（`"api_key_" + action + "_intent"`）——
	// `check_backend_ui.py` 的「审计事件类型全部有人话翻译」抓的是以 _intent 结尾的
	// 字符串字面量，拼接出来的名字它**扫不到**，新事件于是静默地没有中文翻译，
	// 日志页上显示英文代号。同类盲区在本项目已记过一次。
	// （也别在注释里写一个带引号的示例事件名 —— 那条断言扫的是**文件原文**，
	//  注释里的假名字同样会被当成"核心有这个事件"。）
	eventType := "api_key_created_intent"
	if editIdx >= 0 {
		eventType = "api_key_updated_intent"
	}
	detail, _ := json.Marshal(map[string]any{
		"id": entry.ID, "name": name, "purpose": purpose,
		// ⚠️ 审计里**只记脱敏值**（设计 §6.4.2「日志脱敏」）。
		"masked": entry.Masked, "secret_changed": secret != "",
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: eventType,
		Actor:     audit.ActorUser,
		Source:    "ui",
		// 密钥不属于任何项目（ProjectID 为空），"对象"是它唯一的人话标识。
		Target: entry.Name,
		Detail: string(detail),
	})
	if aerr != nil {
		rollbackSecret()
		return &pb.UpsertApiKeyResponse{Status: ToPB(aerr)}, nil
	}

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if editIdx >= 0 {
			entries[editIdx] = entry
		} else {
			entries = append(entries, entry)
		}
		return saveAPIKeysTx(ctx, s, tx, entries)
	})
	if werr != nil {
		rollbackSecret()
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.UpsertApiKeyResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, entry.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"api_key_` + action + ` 的 committed 标记失败"}`,
		})
	}

	// 落库后回读一次：返回给界面的必须是「真的存下去的那条」。
	saved, rerr := loadAPIKeys(ctx, s)
	if rerr != nil {
		return &pb.UpsertApiKeyResponse{Status: ToPB(rerr)}, nil
	}
	if idx := indexOfAPIKey(saved, entry.ID); idx >= 0 {
		entry = saved[idx]
	}
	return &pb.UpsertApiKeyResponse{Key: toAPIKeyPB(entry, time.Now().UTC()), Status: OK()}, nil
}

// DeleteApiKey 删除台账记录，并同步清掉密钥本体。
//
// ⚠️ **被数据源引用的密钥不许删**：删了会留下一条指向不存在密钥的数据源，
// 而界面上那一栏只会显示一个查不到名字的 id —— 使用者无从分辨"没关联"
// 与"关联的东西没了"。所以这里 fail-closed：先说清是哪个数据源在用。
func (s *toolServer) DeleteApiKey(ctx context.Context, req *pb.DeleteApiKeyRequest) (*pb.DeleteApiKeyResponse, error) {
	if trimEmpty(req.GetId()) == "" {
		return &pb.DeleteApiKeyResponse{Status: ToPB(status.InvalidArgument("密钥 id 不能为空"))}, nil
	}
	entries, lerr := loadAPIKeys(ctx, s)
	if lerr != nil {
		return &pb.DeleteApiKeyResponse{Status: ToPB(lerr)}, nil
	}
	idx := indexOfAPIKey(entries, req.GetId())
	if idx < 0 {
		return &pb.DeleteApiKeyResponse{Status: ToPB(status.NotFound("密钥不存在：%s", req.GetId()))}, nil
	}
	removed := entries[idx]

	sources, serr := loadDataSources(ctx, s)
	if serr != nil {
		return &pb.DeleteApiKeyResponse{Status: ToPB(serr)}, nil
	}
	var usedBy []string
	for _, src := range sources {
		if src.KeyID == removed.ID {
			usedBy = append(usedBy, src.Name)
		}
	}
	if len(usedBy) > 0 {
		return &pb.DeleteApiKeyResponse{Status: ToPB(status.InvalidArgument(
			"该密钥正被数据源「%s」引用，请先解除关联或删掉该数据源",
			strings.Join(usedBy, "」「")))}, nil
	}

	detail, _ := json.Marshal(map[string]any{"id": removed.ID, "name": removed.Name, "masked": removed.Masked})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "api_key_deleted_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		Target:    removed.Name,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.DeleteApiKeyResponse{Status: ToPB(aerr)}, nil
	}

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return saveAPIKeysTx(ctx, s, tx, append(entries[:idx], entries[idx+1:]...))
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.DeleteApiKeyResponse{Status: ToPB(status.As(werr))}, nil
	}
	// 台账已删，密钥本体是**事后清理**：清不掉也不能把删除判成失败
	// （台账里已经没有这条记录了，留着的是取不到的孤儿）。
	_ = tools.DeleteAPIKeySecret(s.deps.Cfg.DataRoot, removed.ID)
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, removed.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"api_key_deleted 的 committed 标记失败"}`,
		})
	}
	return &pb.DeleteApiKeyResponse{Status: OK()}, nil
}

// SetApiKeyState 启用 / 停用。**停用不删密钥本体**（停用是可逆的，
// 删了就得让使用者重新填一遍密钥）。
func (s *toolServer) SetApiKeyState(ctx context.Context, req *pb.SetApiKeyStateRequest) (*pb.SetApiKeyStateResponse, error) {
	if trimEmpty(req.GetId()) == "" {
		return &pb.SetApiKeyStateResponse{Status: ToPB(status.InvalidArgument("密钥 id 不能为空"))}, nil
	}
	entries, lerr := loadAPIKeys(ctx, s)
	if lerr != nil {
		return &pb.SetApiKeyStateResponse{Status: ToPB(lerr)}, nil
	}
	idx := indexOfAPIKey(entries, req.GetId())
	if idx < 0 {
		return &pb.SetApiKeyStateResponse{Status: ToPB(status.NotFound("密钥不存在：%s", req.GetId()))}, nil
	}

	detail, _ := json.Marshal(map[string]any{"id": req.GetId(), "name": entries[idx].Name, "enabled": req.GetEnabled()})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "api_key_state_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		Target:    entries[idx].Name,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.SetApiKeyStateResponse{Status: ToPB(aerr)}, nil
	}

	entries[idx].Enabled = req.GetEnabled()
	entries[idx].UpdatedAt = time.Now().UTC().Format(time.RFC3339)
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return saveAPIKeysTx(ctx, s, tx, entries)
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.SetApiKeyStateResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, entries[idx].ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"api_key_state 的 committed 标记失败"}`,
		})
	}
	return &pb.SetApiKeyStateResponse{
		Key: toAPIKeyPB(entries[idx], time.Now().UTC()), Status: OK(),
	}, nil
}

// ============================================================
// 第三方数据源台账
// ============================================================

func (s *toolServer) ListDataSources(ctx context.Context, _ *pb.ListDataSourcesRequest) (*pb.ListDataSourcesResponse, error) {
	entries, lerr := loadDataSources(ctx, s)
	if lerr != nil {
		return &pb.ListDataSourcesResponse{Status: ToPB(lerr)}, nil
	}
	out := make([]*pb.DataSource, 0, len(entries))
	for _, e := range entries {
		out = append(out, toDataSourcePB(e))
	}
	return &pb.ListDataSourcesResponse{Sources: out, Status: OK()}, nil
}

func (s *toolServer) UpsertDataSource(ctx context.Context, req *pb.UpsertDataSourceRequest) (*pb.UpsertDataSourceResponse, error) {
	name := trimEmpty(req.GetName())
	kind := trimEmpty(req.GetType())
	if name == "" {
		return &pb.UpsertDataSourceResponse{Status: ToPB(status.InvalidArgument("数据源名称不能为空"))}, nil
	}
	if !tools.ValidDataSourceType(kind) {
		return &pb.UpsertDataSourceResponse{Status: ToPB(status.InvalidArgument(
			"未知数据源类型：%s（支持 %s）", kind, strings.Join(tools.DataSourceTypes, " / ")))}, nil
	}

	keyID := trimEmpty(req.GetKeyId())
	if keyID != "" {
		keys, kerr := loadAPIKeys(ctx, s)
		if kerr != nil {
			return &pb.UpsertDataSourceResponse{Status: ToPB(kerr)}, nil
		}
		if indexOfAPIKey(keys, keyID) < 0 {
			return &pb.UpsertDataSourceResponse{Status: ToPB(status.InvalidArgument(
				"要关联的密钥不存在：%s", keyID))}, nil
		}
	}

	entries, lerr := loadDataSources(ctx, s)
	if lerr != nil {
		return &pb.UpsertDataSourceResponse{Status: ToPB(lerr)}, nil
	}
	editIdx := -1
	for i, e := range entries {
		if req.GetId() != "" && e.ID == req.GetId() {
			editIdx = i
			continue
		}
		if e.Name == name {
			return &pb.UpsertDataSourceResponse{Status: ToPB(status.InvalidArgument("已存在同名数据源：%s", name))}, nil
		}
	}
	if req.GetId() != "" && editIdx < 0 {
		return &pb.UpsertDataSourceResponse{Status: ToPB(status.NotFound("要编辑的数据源不存在：%s", req.GetId()))}, nil
	}

	now := time.Now().UTC().Format(time.RFC3339)
	var entry tools.DataSourceEntry
	if editIdx >= 0 {
		entry = entries[editIdx]
		entry.Name, entry.Type = name, kind
		entry.Vendor = trimEmpty(req.GetVendor())
		entry.Frequency = trimEmpty(req.GetFrequency())
		entry.Coverage = trimEmpty(req.GetCoverage())
		entry.KeyID = keyID
		entry.UpdatedAt = now
	} else {
		entry = tools.DataSourceEntry{
			ID: "s-" + uuid.NewString()[:8], Name: name, Type: kind,
			Vendor: trimEmpty(req.GetVendor()), Enabled: true,
			Frequency: trimEmpty(req.GetFrequency()), Coverage: trimEmpty(req.GetCoverage()),
			KeyID: keyID, UpdatedAt: now,
		}
	}

	action := "created"
	if editIdx >= 0 {
		action = "updated"
	}
	// ⚠️ 同 UpsertApiKey：事件类型写成两条完整字面量，不许拼接
	// （拼接出来的名字，静态交叉断言扫不到）。
	eventType := "data_source_created_intent"
	if editIdx >= 0 {
		eventType = "data_source_updated_intent"
	}
	detail, _ := json.Marshal(map[string]any{
		"id": entry.ID, "name": name, "type": kind, "key_id": keyID,
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: eventType,
		Actor:     audit.ActorUser,
		Source:    "ui",
		Target:    entry.Name,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.UpsertDataSourceResponse{Status: ToPB(aerr)}, nil
	}

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if editIdx >= 0 {
			entries[editIdx] = entry
		} else {
			entries = append(entries, entry)
		}
		return saveDataSourcesTx(ctx, s, tx, entries)
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.UpsertDataSourceResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, entry.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"data_source_` + action + ` 的 committed 标记失败"}`,
		})
	}

	saved, rerr := loadDataSources(ctx, s)
	if rerr != nil {
		return &pb.UpsertDataSourceResponse{Status: ToPB(rerr)}, nil
	}
	if idx := indexOfDataSource(saved, entry.ID); idx >= 0 {
		entry = saved[idx]
	}
	return &pb.UpsertDataSourceResponse{Source: toDataSourcePB(entry), Status: OK()}, nil
}

func (s *toolServer) DeleteDataSource(ctx context.Context, req *pb.DeleteDataSourceRequest) (*pb.DeleteDataSourceResponse, error) {
	if trimEmpty(req.GetId()) == "" {
		return &pb.DeleteDataSourceResponse{Status: ToPB(status.InvalidArgument("数据源 id 不能为空"))}, nil
	}
	entries, lerr := loadDataSources(ctx, s)
	if lerr != nil {
		return &pb.DeleteDataSourceResponse{Status: ToPB(lerr)}, nil
	}
	idx := indexOfDataSource(entries, req.GetId())
	if idx < 0 {
		return &pb.DeleteDataSourceResponse{Status: ToPB(status.NotFound("数据源不存在：%s", req.GetId()))}, nil
	}
	removed := entries[idx]

	detail, _ := json.Marshal(map[string]any{"id": removed.ID, "name": removed.Name, "type": removed.Type})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "data_source_deleted_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		Target:    removed.Name,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.DeleteDataSourceResponse{Status: ToPB(aerr)}, nil
	}

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return saveDataSourcesTx(ctx, s, tx, append(entries[:idx], entries[idx+1:]...))
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.DeleteDataSourceResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, removed.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"data_source_deleted 的 committed 标记失败"}`,
		})
	}
	return &pb.DeleteDataSourceResponse{Status: OK()}, nil
}

func (s *toolServer) SetDataSourceState(ctx context.Context, req *pb.SetDataSourceStateRequest) (*pb.SetDataSourceStateResponse, error) {
	if trimEmpty(req.GetId()) == "" {
		return &pb.SetDataSourceStateResponse{Status: ToPB(status.InvalidArgument("数据源 id 不能为空"))}, nil
	}
	entries, lerr := loadDataSources(ctx, s)
	if lerr != nil {
		return &pb.SetDataSourceStateResponse{Status: ToPB(lerr)}, nil
	}
	idx := indexOfDataSource(entries, req.GetId())
	if idx < 0 {
		return &pb.SetDataSourceStateResponse{Status: ToPB(status.NotFound("数据源不存在：%s", req.GetId()))}, nil
	}

	detail, _ := json.Marshal(map[string]any{"id": req.GetId(), "name": entries[idx].Name, "enabled": req.GetEnabled()})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "data_source_state_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		Target:    entries[idx].Name,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.SetDataSourceStateResponse{Status: ToPB(aerr)}, nil
	}

	entries[idx].Enabled = req.GetEnabled()
	entries[idx].UpdatedAt = time.Now().UTC().Format(time.RFC3339)
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return saveDataSourcesTx(ctx, s, tx, entries)
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.SetDataSourceStateResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, entries[idx].ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"data_source_state 的 committed 标记失败"}`,
		})
	}
	return &pb.SetDataSourceStateResponse{Source: toDataSourcePB(entries[idx]), Status: OK()}, nil
}

// ============================================================
// 第三方数据源总开关（设计 §6.4.2 硬约束 2）
// ============================================================

func (s *toolServer) GetThirdPartySwitch(ctx context.Context, _ *pb.GetThirdPartySwitchRequest) (*pb.GetThirdPartySwitchResponse, error) {
	return &pb.GetThirdPartySwitchResponse{
		Enabled: tools.ThirdPartyEnabled(s.deps.Store.GetSettingWithDefault(ctx, tools.ThirdPartySettingKey, "")),
		Status:  OK(),
	}, nil
}

// SetThirdPartySwitch 记下总开关。
//
// ⚠️ **本批只落地开关本身**：平台还没有任何"调用第三方数据源"的代码路径，
// 所以"拒绝调用"这一半要等后续批次有调用方时才真正生效 —— 届时的唯一判据
// 入口是 `tools.ThirdPartyEnabled`（别在调用点自己读 settings 键）。
func (s *toolServer) SetThirdPartySwitch(ctx context.Context, req *pb.SetThirdPartySwitchRequest) (*pb.SetThirdPartySwitchResponse, error) {
	value := "false"
	if req.GetEnabled() {
		value = "true"
	}
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "third_party_switch_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		Target:    "第三方数据源总开关",
		Detail:    `{"enabled":` + value + `}`,
	})
	if aerr != nil {
		return &pb.SetThirdPartySwitchResponse{Status: ToPB(aerr)}, nil
	}

	cur, verErr := s.deps.Store.SettingVersion(ctx, tools.ThirdPartySettingKey)
	if verErr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "读取配置版本失败")
		return &pb.SetThirdPartySwitchResponse{Status: ToPB(verErr)}, nil
	}
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.deps.Store.SetSettingTx(ctx, tx, tools.ThirdPartySettingKey, value, cur)
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.SetThirdPartySwitchResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, tools.ThirdPartySettingKey); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"third_party_switch 的 committed 标记失败"}`,
		})
	}
	return &pb.SetThirdPartySwitchResponse{Enabled: req.GetEnabled(), Status: OK()}, nil
}

// ============================================================
// 存取小工具
// ============================================================

func loadAPIKeys(ctx context.Context, s *toolServer) ([]tools.APIKeyEntry, *status.Error) {
	raw := s.deps.Store.GetSettingWithDefault(ctx, tools.ApiKeysSettingKey, "")
	if raw != "" && tools.ParseAPIKeys(raw) == nil {
		// raw 非空但解析不出 = 数据损坏：不能当"还没登记过"糊弄过去。
		return nil, status.Internal("密钥台账数据损坏，无法解析")
	}
	return tools.ParseAPIKeys(raw), nil
}

func saveAPIKeysTx(ctx context.Context, s *toolServer, tx *sql.Tx, entries []tools.APIKeyEntry) error {
	b, merr := json.Marshal(entries)
	if merr != nil {
		return status.Internal("序列化密钥台账失败: %v", merr)
	}
	// ⚠️ 独立的 verErr：把 `*status.Error` 装进 `error` 接口会变成
	// "非 nil 接口包着 nil 值"，写入会被误判失败而回滚（tools.go 里记过同一个坑）。
	cur, verErr := s.deps.Store.SettingVersion(ctx, tools.ApiKeysSettingKey)
	if verErr != nil {
		return verErr
	}
	return s.deps.Store.SetSettingTx(ctx, tx, tools.ApiKeysSettingKey, string(b), cur)
}

func loadDataSources(ctx context.Context, s *toolServer) ([]tools.DataSourceEntry, *status.Error) {
	raw := s.deps.Store.GetSettingWithDefault(ctx, tools.DataSourcesSettingKey, "")
	if raw != "" && tools.ParseDataSources(raw) == nil {
		return nil, status.Internal("第三方数据源台账数据损坏，无法解析")
	}
	return tools.ParseDataSources(raw), nil
}

func saveDataSourcesTx(ctx context.Context, s *toolServer, tx *sql.Tx, entries []tools.DataSourceEntry) error {
	b, merr := json.Marshal(entries)
	if merr != nil {
		return status.Internal("序列化数据源台账失败: %v", merr)
	}
	cur, verErr := s.deps.Store.SettingVersion(ctx, tools.DataSourcesSettingKey)
	if verErr != nil {
		return verErr
	}
	return s.deps.Store.SetSettingTx(ctx, tx, tools.DataSourcesSettingKey, string(b), cur)
}

func indexOfAPIKey(entries []tools.APIKeyEntry, id string) int {
	for i, e := range entries {
		if e.ID == id {
			return i
		}
	}
	return -1
}

func indexOfDataSource(entries []tools.DataSourceEntry, id string) int {
	for i, e := range entries {
		if e.ID == id {
			return i
		}
	}
	return -1
}

func toAPIKeyPB(e tools.APIKeyEntry, now time.Time) *pb.ApiKey {
	return &pb.ApiKey{
		Id: e.ID, Name: e.Name, Purpose: e.Purpose, Masked: e.Masked,
		StatusCode: tools.APIKeyStatus(e, now), ExpiresAt: e.ExpiresAt,
		CreatedAt: e.CreatedAt, UpdatedAt: e.UpdatedAt,
		Enabled: e.Enabled,
	}
}

func toDataSourcePB(e tools.DataSourceEntry) *pb.DataSource {
	return &pb.DataSource{
		Id: e.ID, Name: e.Name, Type: e.Type, Vendor: e.Vendor,
		Enabled: e.Enabled, StatusCode: tools.DataSourceStatus(e),
		Frequency: e.Frequency, LastSync: e.LastSync,
		Coverage: e.Coverage, KeyId: e.KeyID, UpdatedAt: e.UpdatedAt,
	}
}
