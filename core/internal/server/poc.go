package server

import (
	"context"
	"database/sql"
	"encoding/json"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

// pocServer 实现 POC 库服务（设计方案 V6.2 §6.2.5 + §8.1）。
//
// 已落地：**登记（InstallPoc）** 与 **列表（ListPocs）**。
//
// 边界（如实写明，别让界面以为能跑）：**执行还没有** ——
// §8.1 的 `VerifyBatch（stream）` 与"漏洞扫描任务"属 T-07-B，本文件**不声明**
// 那两个方法（声明了会生成"调了必然失败"的桩，等于给界面一个假入口）。
//
// POC 是**全局**的（`pocs` 表没有 project_id）：一条检测规则不该绑定某个项目 ——
// 同一条 POC 在任何项目里都能用。
type pocServer struct {
	pb.UnimplementedPocServiceServer
	deps Deps
}

func toPBPoc(p storage.PocRow) *pb.Poc {
	return &pb.Poc{
		Id:           p.ID,
		Name:         p.Name,
		Cve:          p.Cve,
		Type:         p.Type,
		Definition:   p.Definition,
		TemplatePath: p.TemplatePath,
		// proto 的 repeated int32 与 Go 的 []int 是两个类型，没有隐式转换 ——
		// 用 `convert.go` 里**已有**的 `toInt32` / `toInts`（别在别处再写一份）。
		ScopePorts: toInt32(p.ScopePorts),
		Severity:   p.Severity,
		Tags:       p.Tags,
		Sha256:     p.Sha256,
		CreatedAt:  p.CreatedAt,
		UpdatedAt:  p.UpdatedAt,
	}
}

func (s *pocServer) ListPocs(ctx context.Context, req *pb.ListPocsRequest) (*pb.ListPocsResponse, error) {
	page := req.GetPage()
	limit := int(page.GetPageSize())
	if limit <= 0 {
		limit = 50
	}
	pocType := req.GetType()
	if pocType != "" && !storage.ValidPocType(pocType) {
		return &pb.ListPocsResponse{Status: ToPB(status.InvalidArgument(
			"POC 类型必须是 %v 之一，收到「%s」", storage.PocTypes(), pocType))}, nil
	}
	severity := req.GetSeverity()
	if severity != "" && !storage.ValidVulnSeverity(severity) {
		return &pb.ListPocsResponse{Status: ToPB(status.InvalidArgument(
			"严重程度必须是 critical / high / medium / low / info 之一，收到「%s」", severity))}, nil
	}

	rows, total, err := s.deps.Store.ListPocs(ctx, pocType, severity, req.GetKeyword(),
		limit, cursorOffset(page.GetCursor()))
	if err != nil {
		return &pb.ListPocsResponse{Status: ToPB(err)}, nil
	}

	out := &pb.ListPocsResponse{Page: &pb.PageResponse{Total: total}, Status: OK()}
	for _, p := range rows {
		out.Pocs = append(out.Pocs, toPBPoc(p))
	}
	if off := cursorOffset(page.GetCursor()); off+len(rows) < int(total) {
		out.Page.NextCursor = itoa(off + len(rows))
	}
	return out, nil
}

// pocInstallSpec 是"要登记什么"的一份参数 —— **手工登记与预置导入共用**。
type pocInstallSpec struct {
	Name         string
	Cve          string
	Type         string
	Definition   string
	TemplatePath string
	Severity     string
	ScopePorts   []int
	Tags         []string
	// Via 只进审计详情：这条规则从哪条路进来的（manual / preset）。
	// ⚠️ 不留这个字段的话，"这条规则是人手加的、还是导入预置库带进来的"
	//    在审计链上就分不出来 —— 而 POC 是会对真实目标发包的东西。
	Via string
}

// installPocOne 是**唯一的 POC 入库路径**。
//
// 为什么要把手工登记与预置导入收成一处：红线 **R-3** 要求"预置规则必须走既有
// 登记通道入库，不允许绕过校验与审计"。收成一处之后，"绕过"这件事
// **在结构上做不到** —— 不是"记得去调那个函数"，而是"没有第二条路可走"。
//
// 返回 `already=true` 表示**同哈希已存在**（幂等：不重复写库）。
// 这件事怎么表达由调用方决定：
//   - **手工登记**要**明确报错** —— 否则使用者以为又存了一条，实际库里只有一条；
//   - **预置导入**要**计为"跳过"** —— 重复点按钮不该报错。
func (s *pocServer) installPocOne(ctx context.Context, spec pocInstallSpec) (storage.PocRow, bool, *status.Error) {
	if trimEmpty(spec.Name) == "" {
		return storage.PocRow{}, false, status.InvalidArgument("POC 名称不能为空")
	}
	if !storage.ValidPocType(spec.Type) {
		return storage.PocRow{}, false, status.InvalidArgument(
			"POC 类型必须是 %v 之一，收到「%s」", storage.PocTypes(), spec.Type)
	}
	// 严重程度可空（有些 POC 不针对特定严重级）；给了就必须合法。
	if sev := spec.Severity; sev != "" && !storage.ValidVulnSeverity(sev) {
		return storage.PocRow{}, false, status.InvalidArgument(
			"严重程度必须是 critical / high / medium / low / info 之一，收到「%s」", sev)
	}
	// 声明端口必须是端口号（0 与 65536 都是打错，早拦比执行时才炸好）。
	for _, port := range spec.ScopePorts {
		if port <= 0 || port > 65535 {
			return storage.PocRow{}, false, status.InvalidArgument(
				"声明端口必须在 1-65535 之间，收到 %d", port)
		}
	}

	hash, herr := storage.PocHash(spec.Definition, spec.TemplatePath)
	if herr != nil {
		return storage.PocRow{}, false, herr
	}
	// 判重（幂等的落点，就在**唯一入口**里）：同一份内容已经有了 → 不重复入库。
	existing, found, ferr := s.deps.Store.FindPocBySha256(ctx, hash)
	if ferr != nil {
		return storage.PocRow{}, false, ferr
	}
	if found {
		return existing, true, nil
	}

	p := storage.NewPoc(spec.Name, spec.Cve, spec.Type,
		spec.Definition, spec.TemplatePath, spec.ScopePorts,
		spec.Severity, spec.Tags, hash)

	via := spec.Via
	if via == "" {
		via = "manual"
	}
	detail, _ := json.Marshal(map[string]any{
		"poc_id":      p.ID,
		"name":        p.Name,
		"type":        p.Type,
		"cve":         p.Cve,
		"severity":    p.Severity,
		"scope_ports": p.ScopePorts,
		"sha256":      p.Sha256,
		"via":         via,
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "poc_installed_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		Target:    p.Name,
		Detail:    string(detail),
	})
	if aerr != nil {
		return storage.PocRow{}, false, aerr
	}

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.deps.Store.CreatePocTx(ctx, tx, p)
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return storage.PocRow{}, false, status.As(werr)
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, p.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"POC 登记的 committed 标记失败，将由启动自愈补记"}`,
		})
	}

	// 回读一次再返回：给界面的是"真的存下去的那条"，不是内存里准备存的那份。
	stored, gerr := s.deps.Store.GetPoc(ctx, p.ID)
	if gerr != nil {
		return storage.PocRow{}, false, gerr
	}

	s.deps.Bus.Publish(event.Event{
		Type: "poc_installed", Source: "core", Actor: audit.ActorUser,
		Payload: string(detail),
	})
	return stored, false, nil
}

// InstallPoc 登记一条 POC，走审计三段式。
//
// 为什么登记要留痕：POC 是**会对真实目标发包的东西** —— "这条规则谁在什么时候加进来的"
// 只能从审计链回答。与漏洞登记同一纪律：写入与留痕同时成立。
//
// ⚠️ **哈希在这里算**（`storage.PocHash`），请求里没有这个字段 ——
// 客户端自报哈希等于没校验（见 `proto/core/v1/poc.proto` 的说明）。
//
// ⚠️ **同一份内容不重复入库**（2026-09-21 起）：命中已有哈希时**如实报错并点名是哪条**，
// 而不是静默多出一条。见 `installPocOne`。
func (s *pocServer) InstallPoc(ctx context.Context, req *pb.InstallPocRequest) (*pb.InstallPocResponse, error) {
	stored, already, err := s.installPocOne(ctx, pocInstallSpec{
		Name:         req.GetName(),
		Cve:          req.GetCve(),
		Type:         req.GetType(),
		Definition:   req.GetDefinition(),
		TemplatePath: req.GetTemplatePath(),
		Severity:     req.GetSeverity(),
		ScopePorts:   toInts(req.GetScopePorts()),
		Tags:         req.GetTags(),
		Via:          "manual",
	})
	if err != nil {
		return &pb.InstallPocResponse{Status: ToPB(err)}, nil
	}
	if already {
		return &pb.InstallPocResponse{Status: ToPB(status.AlreadyExists(
			"同一份内容已经登记过（规则「%s」）—— 改过内容的版本才会作为新规则入库",
			stored.Name))}, nil
	}
	return &pb.InstallPocResponse{Poc: toPBPoc(stored), Status: OK()}, nil
}

// DeletePoc 删除一条 POC（**硬删行**，不做任何保护性锁定 —— 预置与自建一视同仁）。
//
// 为什么删除也要留痕、而且要留**删除前的完整快照**：
// POC 是**会对真实目标发包的东西** —— "这条规则什么时候、被谁从库里拿掉的"
// 与"什么时候加进来的"同等重要：**拿掉一条规则会让后续扫描静默少查一类问题**。
// 行删掉之后，审计链是唯一的答案来源；而审计链在**独立库**里，删业务行不影响它
// （这也是"可以硬删、不必做成标记删除"的全部依据）。
//
// ⚠️ 快照必须**在删除前取**：删完再回读只能拿到空值，那样审计里只剩一个 id，
// 答不出"删的是哪条规则" —— 而那是这条记录存在的唯一意义。
func (s *pocServer) DeletePoc(ctx context.Context, req *pb.DeletePocRequest) (*pb.DeletePocResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.DeletePocResponse{Status: ToPB(status.InvalidArgument("POC 编号不能为空"))}, nil
	}
	// 先回读：① 不存在要如实报 NOT_FOUND（不能"删除成功"却什么都没删）；
	//          ② 拿到删除前的快照，供审计留痕。
	before, gerr := s.deps.Store.GetPoc(ctx, id)
	if gerr != nil {
		return &pb.DeletePocResponse{Status: ToPB(gerr)}, nil
	}

	detail, _ := json.Marshal(map[string]any{
		"poc_id":      before.ID,
		"name":        before.Name,
		"type":        before.Type,
		"cve":         before.Cve,
		"severity":    before.Severity,
		"scope_ports": before.ScopePorts,
		"sha256":      before.Sha256,
		// 是不是预置规则 —— 删预置与删自建在审计里要分得出来
		// （预览时"导入预置规则库"会把删掉的那条补回来，这一条能解释"为什么它又出现了"）。
		"preset": hasTag(before.Tags, presetTag),
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "poc_deleted_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		Target:    before.Name,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.DeletePocResponse{Status: ToPB(aerr)}, nil
	}

	var affected int64
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var derr error
		affected, derr = s.deps.Store.DeletePocTx(ctx, tx, id)
		return derr
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.DeletePocResponse{Status: ToPB(status.As(werr))}, nil
	}
	if affected == 0 {
		// 回读与删除之间它已经不在了（单操作者场景下极少见，但**绝不能报"删除成功"**）。
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "目标已不存在")
		return &pb.DeletePocResponse{Status: ToPB(status.NotFound(
			"这条 POC 已经不在了：%s", id))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, id); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"POC 删除的 committed 标记失败，将由启动自愈补记"}`,
		})
	}

	s.deps.Bus.Publish(event.Event{
		Type: "poc_deleted", Source: "core", Actor: audit.ActorUser,
		Payload: string(detail),
	})
	return &pb.DeletePocResponse{Status: OK()}, nil
}

// hasTag 判断标签里有没有某一个（删除审计里要区分"删的是不是预置规则"）。
func hasTag(tags []string, want string) bool {
	for _, t := range tags {
		if t == want {
			return true
		}
	}
	return false
}
