// tools.go —— 工具与集成的**能力**侧：
// 内置工具只读列表（2026-09-20）+ 外部工具登记五个（外部工具批次 A，2026-09-19）。
//
// ⚠️ 同一服务的另外两类东西（**凭据与数据**：API Key 台账 + 第三方数据源台账，
// 2026-10-12）在 `tools_integrations.go` —— 那是"调的时候拿什么去调、从哪拿数据"，
// 与本文件的"平台能调什么"是两回事，别混。
//
// 外部工具的设计定案（所有者 P0 确认，详见 proto/core/v1/tools.proto 文件头）：
//   - 工具白名单（**唯一出处** = `tools.ExternalKinds`）：subfinder / httpx / nmap
//     / nuclei（nuclei 于 2026-09-20 T-07-C 加入，**只服务漏洞扫描**）；
//   - 平台不自动下载任何外部程序，只做「能否找到 + 读版本」的检测；
//   - 登记数据存 settings 表的 external_tools 键（JSON 数组，量级个位数）；
//   - 写路径（登记 / 移除 / 启停）一律走审计三段式 —— 登记的是可执行文件
//     路径，属于安全敏感配置，改了什么必须留痕。
//
// ⚠️ **内置工具与外部工具是两类东西，只有前者在本文件里是只读的**：
// 内置工具是 `tools` 包的静态表（编译进核心），不落库、不可增删、不可改路径，
// 所以它**只有一个读接口，没有写接口，也不走审计** —— 审计记的是"改了什么"，
// 而内置工具没有任何可改的东西。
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

// externalToolsSettingKey 是登记数据在 settings 表里的键（定义在 tools 包，
// 与执行器读取用同一个常量 —— 键名漂移会导致执行器找不到登记）。
var externalToolsSettingKey = tools.ExternalSettingKey

// externalToolEntry 直接复用 tools 包的登记结构（别名）：JSON 解析只在
// tools 包一份，写入（这里）与读取（执行器）永远同构。
type externalToolEntry = tools.ExternalEntry

type toolServer struct {
	pb.UnimplementedToolServiceServer
	deps Deps
}

// -------------------------------------------------- 内置工具（只读）

// ListBuiltinTools 列出**编译进核心**的内置工具登记。
//
// 纯只读：内置工具是 `tools` 包的静态表，不落库、不可增删、不可改路径 ——
// 因此没有写接口，也不走审计三段式（没有"改了什么"可留痕）。
//
// ⚠️ 这里**不返回**版本 / 安装路径 / 启用状态 / 调用次数 / 最近调用。
// 那些是"装在你机器上的东西"才有的属性；内置工具是编译进去的，**它根本没有这些**。
// 给不出来就不给（界面按约定显示「—」），**绝不用默认值凑一个看起来完整的行**
// —— 那正是本项目最忌的假数据：使用者会以为"调用次数 0"是真的统计结果。
func (s *toolServer) ListBuiltinTools(_ context.Context, _ *pb.ListBuiltinToolsRequest) (*pb.ListBuiltinToolsResponse, error) {
	specs := tools.List()
	out := make([]*pb.BuiltinTool, 0, len(specs))
	for _, spec := range specs {
		out = append(out, &pb.BuiltinTool{
			Name:        spec.Name,
			DisplayName: spec.DisplayName,
			Kind:        spec.Kind,
			RiskLevel:   spec.RiskLevel,
			FullPorts:   spec.FullPorts,
			Description: spec.Description,
			Impact:      spec.Impact,
		})
	}
	return &pb.ListBuiltinToolsResponse{Tools: out, Status: OK()}, nil
}

// -------------------------------------------------- 读取（外部工具）

func (s *toolServer) ListExternalTools(ctx context.Context, _ *pb.ListExternalToolsRequest) (*pb.ListExternalToolsResponse, error) {
	entries, err := loadExternalTools(ctx, s)
	if err != nil {
		return &pb.ListExternalToolsResponse{Status: ToPB(err)}, nil
	}
	return &pb.ListExternalToolsResponse{Tools: toExternalToolPBs(entries), Status: OK()}, nil
}

// -------------------------------------------------- 登记（新增 / 编辑）

// RegisterExternalTool 新增或整体替换编辑（id 空 = 新增）。
//
// 服务端自己把校验做满（白名单 / 非空 / 不重名）：界面的即时校验只是体验，
// 真正的防线在这里 —— 界面可以被绕过，核心这条绕不过。
func (s *toolServer) RegisterExternalTool(ctx context.Context, req *pb.RegisterExternalToolRequest) (*pb.RegisterExternalToolResponse, error) {
	name, kind, command, note := trimEmpty(req.GetName()), trimEmpty(req.GetKind()), trimEmpty(req.GetCommand()), trimEmpty(req.GetNote())
	if name == "" || command == "" {
		return &pb.RegisterExternalToolResponse{Status: ToPB(status.InvalidArgument("名称与命令路径不能为空"))}, nil
	}
	if !tools.ValidExternalKind(kind) {
		// ⚠️ 提示里的清单**从白名单本身取**，不写死 —— 写死过一次，
		//    加 nuclei 时那句"只支持 subfinder / httpx / nmap"就成了假话。
		return &pb.RegisterExternalToolResponse{Status: ToPB(status.InvalidArgument(
			"未知工具类型：%s（支持 %s）", kind, strings.Join(tools.ExternalKinds, " / ")))}, nil
	}

	entries, err := loadExternalTools(ctx, s)
	if err != nil {
		return &pb.RegisterExternalToolResponse{Status: ToPB(err)}, nil
	}

	// 重名拦截：编辑自己不算重名。
	editIdx := -1
	for i, e := range entries {
		if req.GetId() != "" && e.ID == req.GetId() {
			editIdx = i
			continue
		}
		if e.Name == name {
			return &pb.RegisterExternalToolResponse{Status: ToPB(status.InvalidArgument("已存在同名工具：%s", name))}, nil
		}
	}
	if req.GetId() != "" && editIdx < 0 {
		return &pb.RegisterExternalToolResponse{Status: ToPB(status.NotFound("要编辑的工具不存在：%s", req.GetId()))}, nil
	}
	// 同一路径已有登记同样拦截：两条登记指同一个可执行文件，必然是误操作。
	for _, e := range entries {
		if editIdx >= 0 && e.ID == req.GetId() {
			continue
		}
		if e.Command == command {
			return &pb.RegisterExternalToolResponse{Status: ToPB(status.InvalidArgument("该路径已登记过：%s（%s）", command, e.Name))}, nil
		}
	}

	now := time.Now().UTC().Format(time.RFC3339)
	var entry externalToolEntry
	if editIdx >= 0 {
		// 编辑：路径 / 类型可能变了，历史探测结论作废（保持「从未探测」，由使用者点「测试」复检）。
		entry = entries[editIdx]
		entry.Name, entry.Kind, entry.Command, entry.Note = name, kind, command, note
		entry.Version, entry.DetectState, entry.DetectDetail = "", "", ""
		entry.UpdatedAt = now
	} else {
		entry = externalToolEntry{
			ID: "t-" + uuid.NewString()[:8], Name: name, Kind: kind, Command: command,
			Enabled: true, Note: note, UpdatedAt: now,
		}
	}

	detail, _ := json.Marshal(map[string]any{"id": entry.ID, "name": name, "kind": kind, "command": command})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "external_tool_registered_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		// Target = 工具名。外部工具**不属于任何项目**（ProjectID 为空），
		// 所以审计记录里"对象"这一栏是它唯一的人话标识 ——
		// 不填的话，全局检索里那一行读起来就是「登记外部工具 | — | —」，
		// 看不出操作的是哪个工具（名字只躺在 detail JSON 里，界面按约定不解析它）。
		Target: entry.Name,
		Detail: string(detail),
	})
	if aerr != nil {
		return &pb.RegisterExternalToolResponse{Status: ToPB(aerr)}, nil
	}

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if editIdx >= 0 {
			entries[editIdx] = entry
		} else {
			entries = append(entries, entry)
		}
		return saveExternalToolsTx(ctx, s, tx, entries)
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.RegisterExternalToolResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, entry.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"external_tool_registered 的 committed 标记失败"}`,
		})
	}

	// 落库后回读一次：返回给界面的必须是「真的存下去的那条」，
	// 而不是内存里准备存的那份 —— 否则写坏了界面也显示成功（假成功）。
	saved, lerr := loadExternalTools(ctx, s)
	if lerr != nil {
		return &pb.RegisterExternalToolResponse{Status: ToPB(lerr)}, nil
	}
	if idx := indexOfTool(saved, entry.ID); idx >= 0 {
		entry = saved[idx]
	}
	return &pb.RegisterExternalToolResponse{Tool: toExternalToolPB(entry), Status: OK()}, nil
}

// -------------------------------------------------- 移除

func (s *toolServer) RemoveExternalTool(ctx context.Context, req *pb.RemoveExternalToolRequest) (*pb.RemoveExternalToolResponse, error) {
	if trimEmpty(req.GetId()) == "" {
		return &pb.RemoveExternalToolResponse{Status: ToPB(status.InvalidArgument("工具 id 不能为空"))}, nil
	}
	entries, err := loadExternalTools(ctx, s)
	if err != nil {
		return &pb.RemoveExternalToolResponse{Status: ToPB(err)}, nil
	}
	idx := indexOfTool(entries, req.GetId())
	if idx < 0 {
		return &pb.RemoveExternalToolResponse{Status: ToPB(status.NotFound("工具不存在：%s", req.GetId()))}, nil
	}
	removed := entries[idx]

	detail, _ := json.Marshal(map[string]any{"id": removed.ID, "name": removed.Name, "kind": removed.Kind})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "external_tool_removed_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		// 同注册：外部工具没有归属项目，"对象"是它唯一的人话标识。
		Target: removed.Name,
		Detail: string(detail),
	})
	if aerr != nil {
		return &pb.RemoveExternalToolResponse{Status: ToPB(aerr)}, nil
	}

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return saveExternalToolsTx(ctx, s, tx, append(entries[:idx], entries[idx+1:]...))
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.RemoveExternalToolResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, removed.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"external_tool_removed 的 committed 标记失败"}`,
		})
	}
	return &pb.RemoveExternalToolResponse{Status: OK()}, nil
}

// -------------------------------------------------- 启用 / 禁用

func (s *toolServer) SetExternalToolState(ctx context.Context, req *pb.SetExternalToolStateRequest) (*pb.SetExternalToolStateResponse, error) {
	if trimEmpty(req.GetId()) == "" {
		return &pb.SetExternalToolStateResponse{Status: ToPB(status.InvalidArgument("工具 id 不能为空"))}, nil
	}
	entries, err := loadExternalTools(ctx, s)
	if err != nil {
		return &pb.SetExternalToolStateResponse{Status: ToPB(err)}, nil
	}
	idx := indexOfTool(entries, req.GetId())
	if idx < 0 {
		return &pb.SetExternalToolStateResponse{Status: ToPB(status.NotFound("工具不存在：%s", req.GetId()))}, nil
	}

	detail, _ := json.Marshal(map[string]any{"id": req.GetId(), "name": entries[idx].Name, "enabled": req.GetEnabled()})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "external_tool_state_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		// 同注册：外部工具没有归属项目，"对象"是它唯一的人话标识。
		Target: entries[idx].Name,
		Detail: string(detail),
	})
	if aerr != nil {
		return &pb.SetExternalToolStateResponse{Status: ToPB(aerr)}, nil
	}

	entries[idx].Enabled = req.GetEnabled()
	entries[idx].UpdatedAt = time.Now().UTC().Format(time.RFC3339)
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return saveExternalToolsTx(ctx, s, tx, entries)
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.SetExternalToolStateResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, entries[idx].ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"external_tool_state 的 committed 标记失败"}`,
		})
	}
	return &pb.SetExternalToolStateResponse{Tool: toExternalToolPB(entries[idx]), Status: OK()}, nil
}

// -------------------------------------------------- 现场检测

// DetectExternalTool 现场跑一次版本探测，把结论写回登记。
//
// 探测是只读动作（跑一次「读版本」进程），不改配置，因此不走审计三段式；
// 但探测结论会落库（版本号与状态是列表页要显示的真数据），这一步是单纯写数。
func (s *toolServer) DetectExternalTool(ctx context.Context, req *pb.DetectExternalToolRequest) (*pb.DetectExternalToolResponse, error) {
	if trimEmpty(req.GetId()) == "" {
		return &pb.DetectExternalToolResponse{Status: ToPB(status.InvalidArgument("工具 id 不能为空"))}, nil
	}
	entries, err := loadExternalTools(ctx, s)
	if err != nil {
		return &pb.DetectExternalToolResponse{Status: ToPB(err)}, nil
	}
	idx := indexOfTool(entries, req.GetId())
	if idx < 0 {
		return &pb.DetectExternalToolResponse{Status: ToPB(status.NotFound("工具不存在：%s", req.GetId()))}, nil
	}

	res := tools.DetectVersion(entries[idx].Command, entries[idx].Kind)
	entries[idx].Version = res.Version
	entries[idx].DetectState = res.DetectState
	entries[idx].DetectDetail = res.DetectDetail
	entries[idx].UpdatedAt = time.Now().UTC().Format(time.RFC3339)

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return saveExternalToolsTx(ctx, s, tx, entries)
	})
	if werr != nil {
		return &pb.DetectExternalToolResponse{Status: ToPB(status.As(werr))}, nil
	}
	return &pb.DetectExternalToolResponse{Tool: toExternalToolPB(entries[idx]), Status: OK()}, nil
}

// -------------------------------------------------- 存取小工具

// loadExternalTools 读登记列表；键不存在 = 还没登记过任何工具，返回空列表（不报错）。
// JSON 解析复用 tools.ParseExternal（与执行器同一份实现）。
func loadExternalTools(ctx context.Context, s *toolServer) ([]externalToolEntry, *status.Error) {
	raw := s.deps.Store.GetSettingWithDefault(ctx, tools.ExternalSettingKey, "")
	if tools.ParseExternal(raw) == nil && raw != "" {
		// raw 非空但解析不出 = 数据损坏：不能当"没登记过"糊弄过去
		return nil, status.Internal("外部工具登记数据损坏，无法解析")
	}
	return tools.ParseExternal(raw), nil
}

// saveExternalToolsTx 在事务里整体写回登记列表（带乐观锁）。
func saveExternalToolsTx(ctx context.Context, s *toolServer, tx *sql.Tx, entries []externalToolEntry) error {
	b, err := json.Marshal(entries)
	if err != nil {
		return status.Internal("序列化外部工具登记失败: %v", err)
	}
	// 注意：这里必须用独立的 verErr，不能复用上面 json.Marshal 的 err ——
	// 那个 err 是 error 接口类型，把 SettingVersion 返回的 *status.Error 类型 nil
	// 装进去会变成「非 nil 接口包着 nil 值」，导致写入被误判失败而回滚。
	cur, verErr := s.deps.Store.SettingVersion(ctx, externalToolsSettingKey)
	if verErr != nil {
		return verErr
	}
	return s.deps.Store.SetSettingTx(ctx, tx, externalToolsSettingKey, string(b), cur)
}

func indexOfTool(entries []externalToolEntry, id string) int {
	for i, e := range entries {
		if e.ID == id {
			return i
		}
	}
	return -1
}

func toExternalToolPB(e externalToolEntry) *pb.ExternalTool {
	return &pb.ExternalTool{
		Id: e.ID, Name: e.Name, Kind: e.Kind, Command: e.Command,
		Enabled: e.Enabled, Version: e.Version, DetectState: e.DetectState,
		Note: e.Note, UpdatedAt: e.UpdatedAt,
	}
}

func toExternalToolPBs(entries []externalToolEntry) []*pb.ExternalTool {
	out := make([]*pb.ExternalTool, 0, len(entries))
	for _, e := range entries {
		out = append(out, toExternalToolPB(e))
	}
	return out
}
