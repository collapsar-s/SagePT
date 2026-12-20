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
	"github.com/sagept/sagept/core/internal/tools"
)

// skillServer 实现技能中心服务（设计方案 V6.2 §6.3.3 + §7.3.8 + §8.1）。
//
// 技能 = "工具 + 一套参数约定"的打包：
//
//	Tool：Nmap  →  Skill：端口探测  →  Agent / Workflow / AI 助手 / 手动 Task
//
// **它自己不执行任何东西** —— 执行只有一条路（建任务 → 执行器），
// 技能只回答"用哪个工具、传什么参数"。
//
// ⚠️ 三条结构性口径（改任一条都要先改设计）：
//
//  1. **风险级别 / 工具显示名 / 工具可用性都是派生字段** —— 每次读取时读工具注册表算
//     （走 `resolveToolSpec` 唯一入口），不落库、也不接受调用方传值。
//     只有一份真相，所以"改了工具的风险级别，技能这边立刻跟着变"。
//  2. **契约里没有任何"可执行文本"字段**（没有 command）—— 技能跑什么由绑定工具决定。
//     照 T-04 先例：能"传不进去"就别指望"实现里记得忽略"。
//  3. **启停是独立的一条路**（`SetSkillEnabled`），不并进 `UpsertSkill` ——
//     合并成一条会让"改个描述"顺带把开关也改了（漏洞「编辑」与「状态流转」
//     分成两条路是同一个先例）。
type skillServer struct {
	pb.UnimplementedSkillServiceServer
	deps Deps
}

// toPBSkill 把存储行转成契约消息，**并现算三个派生字段**。
//
// 解析不出工具时（未登记 / 外部工具被停用 / 类型不在白名单）：
//   - `tool_resolved = false`（界面据此如实提示"绑定的工具当前不可用"）；
//   - **风险级别留空，不猜** —— 猜一个出来会让界面显示一个假的"低风险"，
//     而那正好是使用者用来判断"这个技能危不危险"的那一格；
//   - 名字还答得出来就答（外部登记里存着它叫什么），答不出来才是空。
func (s *skillServer) toPBSkill(ctx context.Context, sk storage.SkillRow) *pb.Skill {
	out := &pb.Skill{
		Id:             sk.ID,
		Name:           sk.Name,
		Category:       sk.Category,
		Description:    sk.Description,
		Version:        sk.Version,
		Status:         sk.Status,
		Tool:           sk.Tool,
		InputSchema:    sk.InputSchema,
		TimeoutSeconds: sk.TimeoutSeconds,
		MaxConcurrency: sk.MaxConcurrency,
		CreatedAt:      sk.CreatedAt,
		UpdatedAt:      sk.UpdatedAt,
	}
	spec, entry, err := resolveToolSpec(ctx, s.deps, sk.Tool, "被技能绑定")
	if err == nil {
		out.RiskLevel = spec.RiskLevel
		out.ToolDisplayName = spec.DisplayName
		out.ToolResolved = true
		// 产出结构同样**派生**：直接复用工具的产出字段表，不另写一份。
		for _, f := range spec.Output {
			out.OutputSchema = append(out.OutputSchema, &pb.SkillOutputField{
				Field: f.Name, Type: f.Type, Desc: f.Desc, Optional: f.Optional,
			})
		}
		return out
	}
	if entry.Name != "" {
		// 登记了、但当前不可用：名字照答，风险级别不猜。
		// 显示名走 `ExternalSpecFor`（唯一出处），别在这里再拼一遍"外部 xxx"。
		out.ToolDisplayName = tools.ExternalSpecFor(entry).DisplayName
	}
	return out
}

// initialSkillStatus 是新建技能的初始状态：**按绑定工具的风险级别派生**（§7.3.8 派生表）。
//
// destructive → 默认停用（那是会惊动目标的档位，"全端口扫描"就是这一类），
// 其余 → 默认启用。这也是产品护栏：一键全勾的时候，危险的那些不在里面。
//
// ⚠️ **破坏性工具能进 AI 清单的唯一闸门就是这里**（`tools.AITools` 不再按风险级别
// 硬过滤，2026-09-28 裁定）—— 所以这一行是承重的：它一变，
// "全端口扫描"就会出现在 AI 手上。
func initialSkillStatus(spec tools.Spec) string {
	if spec.RiskLevel == tools.RiskDestructive {
		return storage.SkillStatusDisabled
	}
	return storage.SkillStatusEnabled
}

// createSkillWithAudit 走审计三段式新建一条技能 —— **新建路径的唯一入口**。
//
// 手工新建（`UpsertSkill`）与预置导入（`ImportPresetSkills`）都走这里：
// 两条路各写一遍三段式，迟早有一条忘了改（红线 R-3 要的是"只有一条入库路径"）。
//
// via 只进审计详情（`manual` / `preset`），**不动 `Source`** ——
// 与 POC 登记的 `installPocSpec.Via` 完全同一口径（那边也是 `Source: "ui"`
// + 详情里带 via）。
//
// ⚠️ **撞名报错、不静默跳过**：撞名由存储层的唯一约束报 ALREADY_EXISTS。
// 那是使用者要看到的错误（"技能名不能重名"），不能变成"悄悄没建"。
// 预置导入要的"同名就跳过"由调用方在**调用之前**判（`SkillNameExists`）。
func (s *skillServer) createSkillWithAudit(
	ctx context.Context, sk storage.SkillRow, via string,
) *status.Error {
	detail, _ := json.Marshal(map[string]any{
		"skill_id": sk.ID,
		"name":     sk.Name,
		"category": sk.Category,
		"tool":     sk.Tool,
		"status":   sk.Status,
		"via":      via,
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "skill_created_intent",
		Actor:     audit.ActorUser, Source: "ui",
		ProjectID: sk.ProjectID,
		Target:    sk.Name, Detail: string(detail),
	})
	if aerr != nil {
		return aerr
	}

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.deps.Store.CreateSkillTx(ctx, tx, sk)
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return status.As(werr)
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, sk.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"技能创建的 committed 标记失败，将由启动自愈补记"}`,
		})
	}
	return nil
}

// ListSkills 列技能。分类 / 状态填了不认识的值会被拒（不是静默返回空列表）。
func (s *skillServer) ListSkills(ctx context.Context, req *pb.ListSkillsRequest) (*pb.ListSkillsResponse, error) {
	page := req.GetPage()
	limit := int(page.GetPageSize())
	if limit <= 0 {
		limit = 200
	}
	off := cursorOffset(page.GetCursor())
	rows, total, err := s.deps.Store.ListSkills(ctx, req.GetKeyword(), req.GetCategory(), req.GetStatus(), limit, off)
	if err != nil {
		return &pb.ListSkillsResponse{Status: ToPB(err)}, nil
	}

	out := &pb.ListSkillsResponse{Page: &pb.PageResponse{Total: total}, Status: OK()}
	for _, r := range rows {
		out.Skills = append(out.Skills, s.toPBSkill(ctx, r))
	}
	if off+len(rows) < int(total) {
		out.Page.NextCursor = itoa(off + len(rows))
	}
	return out, nil
}

// UpsertSkill 新建或更新一个技能，走审计三段式。
//
// 新建时 id 由核心生成（请求里的 id 为空即新建）—— 让调用方给 id 就等于
// 允许它指定"这一条是谁"，而 id 的唯一来源只能是核心。
func (s *skillServer) UpsertSkill(ctx context.Context, req *pb.UpsertSkillRequest) (*pb.UpsertSkillResponse, error) {
	name := trimEmpty(req.GetName())
	id := trimEmpty(req.GetId())
	creating := id == ""

	if name == "" {
		return &pb.UpsertSkillResponse{Status: ToPB(status.InvalidArgument(
			"技能名不能为空 —— 技能名是它在 AI 助手 / 智能体 / 工作流里被选中时的那句话"))}, nil
	}
	// ① 绑定工具必须**当场能解析**：绑定一个不存在的工具，等于造一个跑不起来的技能。
	//    落库用解析出来的**规范代号**（调用方传别名也行，这里统一成落库代号）。
	spec, _, err := resolveToolSpec(ctx, s.deps, req.GetTool(), "被技能绑定")
	if err != nil {
		return &pb.UpsertSkillResponse{Status: ToPB(err)}, nil
	}

	projectID, serr := projectIDFromContext(ctx)
	if serr != nil {
		return &pb.UpsertSkillResponse{Status: ToPB(serr)}, nil
	}
	sk := storage.NewProjectSkill(
		projectID, name, req.GetCategory(), spec.Name, req.GetInputSchema(),
		initialSkillStatus(spec),
	)
	sk.Description = trimEmpty(req.GetDescription())
	if v := trimEmpty(req.GetVersion()); v != "" {
		sk.Version = v
	}
	sk.TimeoutSeconds = req.GetTimeoutSeconds()
	if n := req.GetMaxConcurrency(); n > 0 {
		sk.MaxConcurrency = n
	}

	if creating {
		// 新建走与**预置导入完全相同**的那条路径（`createSkillWithAudit`）——
		// 两条路各写一遍审计三段式，迟早分叉。红线 R-3 的另一面：
		// 不只是"都要审计"，而是"**只有一条入库路径**"。
		if cerr := s.createSkillWithAudit(ctx, sk, "manual"); cerr != nil {
			return &pb.UpsertSkillResponse{Status: ToPB(cerr)}, nil
		}
	} else {
		// 更新：先回读。① 改一个不存在的技能要报 NOT_FOUND，不能悄悄新建一条；
		// ② **状态沿用旧值** —— 启停是另一条路，编辑路径不许碰开关。
		old, gerr := s.deps.Store.GetSkill(ctx, id)
		if gerr != nil {
			return &pb.UpsertSkillResponse{Status: ToPB(gerr)}, nil
		}
		sk.ID = id
		sk.CreatedAt = old.CreatedAt
		sk.Status = old.Status

		detail, _ := json.Marshal(map[string]any{
			"skill_id": sk.ID,
			"name":     sk.Name,
			"category": sk.Category,
			"tool":     sk.Tool,
			"status":   sk.Status,
			"via":      "manual",
		})
		intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
			EventType: "skill_updated_intent",
			Actor:     audit.ActorUser, Source: "ui",
			ProjectID: sk.ProjectID,
			Target:    sk.Name, Detail: string(detail),
		})
		if aerr != nil {
			return &pb.UpsertSkillResponse{Status: ToPB(aerr)}, nil
		}

		werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
			n, e := s.deps.Store.UpdateSkillTx(ctx, tx, sk)
			if e != nil {
				return e
			}
			if n == 0 {
				return status.NotFound("技能不存在：%s", sk.ID)
			}
			return nil
		})
		if werr != nil {
			_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
			return &pb.UpsertSkillResponse{Status: ToPB(status.As(werr))}, nil
		}
		if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, sk.ID); err != nil {
			s.deps.Bus.Publish(event.Event{
				Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
				Payload: `{"reason":"技能写入的 committed 标记失败，将由启动自愈补记"}`,
			})
		}
	}

	// 回读一次再返回：给调用方的是"真的存下去的那条"，不是内存里准备存的那份。
	stored, gerr := s.deps.Store.GetSkill(ctx, sk.ID)
	if gerr != nil {
		return &pb.UpsertSkillResponse{Status: ToPB(gerr)}, nil
	}
	return &pb.UpsertSkillResponse{
		Skill: s.toPBSkill(ctx, stored), Created: creating, Status: OK(),
	}, nil
}

// SetSkillEnabled 启用 / 停用，走审计三段式。
//
// 这是"技能开关"的唯一写入口。⚠️ **它只决定"给不给 AI 看见"**，
// 不新增任何执行前判据 —— 真正拦得住的是工具登记校验与 L3 权限降级白名单。
func (s *skillServer) SetSkillEnabled(ctx context.Context, req *pb.SetSkillEnabledRequest) (*pb.SetSkillEnabledResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.SetSkillEnabledResponse{Status: ToPB(status.InvalidArgument("技能编号不能为空"))}, nil
	}
	target := storage.SkillStatusDisabled
	if req.GetEnabled() {
		target = storage.SkillStatusEnabled
	}

	before, gerr := s.deps.Store.GetSkill(ctx, id)
	if gerr != nil {
		return &pb.SetSkillEnabledResponse{Status: ToPB(gerr)}, nil
	}
	if before.Status == target {
		// 已经是这个状态：如实返回，**不写一条"改了但其实没变"的审计**。
		return &pb.SetSkillEnabledResponse{Skill: s.toPBSkill(ctx, before), Status: OK()}, nil
	}

	detail, _ := json.Marshal(map[string]any{
		"skill_id": id,
		"name":     before.Name,
		"from":     before.Status,
		"to":       target,
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "skill_status_changed_intent",
		Actor:     audit.ActorUser, Source: "ui",
		ProjectID: before.ProjectID,
		Target:    before.Name, Detail: string(detail),
	})
	if aerr != nil {
		return &pb.SetSkillEnabledResponse{Status: ToPB(aerr)}, nil
	}

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		n, e := s.deps.Store.SetSkillStatusTx(ctx, tx, id, target)
		if e != nil {
			return e
		}
		if n == 0 {
			return status.NotFound("技能不存在：%s", id)
		}
		return nil
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.SetSkillEnabledResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, id); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"技能启停的 committed 标记失败，将由启动自愈补记"}`,
		})
	}

	stored, gerr := s.deps.Store.GetSkill(ctx, id)
	if gerr != nil {
		return &pb.SetSkillEnabledResponse{Status: ToPB(gerr)}, nil
	}
	return &pb.SetSkillEnabledResponse{Skill: s.toPBSkill(ctx, stored), Status: OK()}, nil
}

// DeleteSkill 删除一个技能（**硬删行**，裁定 C-39），走审计三段式且留删除前快照。
//
// ⚠️ **本函数不做"有没有东西在引用它"的拦截**，这是**当前的口径**，不是"还没来得及做"：
// 智能体那一侧已经落地（`agent_skills` 绑定，0024 迁移），**引用是真实存在的** ——
// 处理方式是**不拦、但如实算出来**：绑定的技能被删掉后，`toPBSkillBinding`
// 把那条绑定置为 `missing`（`server/agent.go`），智能体详情里看得见
// 「技能已删除」，而不是悄悄少一格。
//
// ⚠️ 还有两条**未落地**的引用方：工作流的 `skill` 节点与 `agent` 节点
// （设计里的"删了才发现"坑就是这两处）。它们落地时**要么**在这里补引用检查、
// **要么**照智能体这条路线如实显示"引用的技能已不存在" —— **两条路是产品口径，
// 要所有者裁定**（登记在 `.workbuddy-ai/memory/待办与未接入.md` §二.42 与 §二.56），
// 别照本条注释的历史版本自行判断。
//
// 历史（防复开）：2026-09-28 写的版本说"工作流的技能节点与智能体都还没落地，
// 不存在引用" —— **智能体部分早已过期**（2026-10-02 改准）。
func (s *skillServer) DeleteSkill(ctx context.Context, req *pb.DeleteSkillRequest) (*pb.DeleteSkillResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.DeleteSkillResponse{Status: ToPB(status.InvalidArgument("技能编号不能为空"))}, nil
	}
	before, gerr := s.deps.Store.GetSkill(ctx, id)
	if gerr != nil {
		return &pb.DeleteSkillResponse{Status: ToPB(gerr)}, nil
	}

	// 删除前的完整快照：行删了，但"删的是哪一个"仍然答得出来。
	detail, _ := json.Marshal(map[string]any{
		"skill_id": before.ID,
		"name":     before.Name,
		"category": before.Category,
		"tool":     before.Tool,
		"status":   before.Status,
		"version":  before.Version,
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "skill_deleted_intent",
		Actor:     audit.ActorUser, Source: "ui",
		ProjectID: before.ProjectID,
		Target:    before.Name, Detail: string(detail),
	})
	if aerr != nil {
		return &pb.DeleteSkillResponse{Status: ToPB(aerr)}, nil
	}

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		n, e := s.deps.Store.DeleteSkillTx(ctx, tx, id)
		if e != nil {
			return e
		}
		if n == 0 {
			return status.NotFound("技能不存在：%s", id)
		}
		return nil
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.DeleteSkillResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, id); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"技能删除的 committed 标记失败，将由启动自愈补记"}`,
		})
	}
	return &pb.DeleteSkillResponse{Name: before.Name, Status: OK()}, nil
}
