package server

// 重置业务库 / 恢复出厂（★ 2026-10-25「危险操作」卡接真；同日二批加出厂档）。
//
// 两种档的**机器可查边界**（界面承诺什么、这里就清什么，不多不少）：
//   - 普通档（Factory=false）：只清项目 / 资产 / 漏洞 / 任务及其派生数据
//     —— 白名单 = resetBusinessTables，加表必须同改界面文案与范围测试；
//   - 出厂档（Factory=true）：业务库**全部用户表**清空（工作流 / 技能 / POC /
//     智能体 / AI 会话 / 知识库 / 配置与密钥都在业务库里，一张不留），
//     再尽力清一遍向量库孤儿 —— 重启后即是全新工具。
//
// 两种档的公共边界：审计链（独立库）与磁盘文件目录（报告 / 证据 / 上传文档）
// **都不碰** —— 前者是合规留痕硬要求；后者不在备份包里，删了就真的回不来，
// 「恢复出厂 → 从备份恢复 → 数据完整回来」这条保真承诺靠它们留在原位。

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"strings"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/migrate"
	"github.com/sagept/sagept/core/internal/status"
)

// resetBusinessTables 是普通档清空的表（子表在前，projects 最后）。
//
// ⚠️ 业务库开了 `foreign_keys=1`（storage/db.go），顺序错会当场撞外键；
//
//	全部被清的表互为父子，先删子表即可。全部在同一个写事务里：
//	要么全清干净、要么原样保留，**不存在清一半**。
var resetBusinessTables = []string{
	// 任务域子表（→ tasks）
	"task_logs", "scan_results", "findings",
	// 资产域子表（→ assets）
	"asset_changes", "asset_relations",
	// 任务（tasks 自引用外键同表删除无碍；审批表已被 0011 迁移整体删除，不在名单）
	"tasks",
	// 运行记录（→ workflows / agents 保留，删行不违约）
	"workflow_runs", "agent_runs",
	// 项目域（reports → projects 级联；vulns/assets → projects）
	"reports", "vulns", "assets",
	"projects",
	// ★ 2026-10-26（趋势批收口）：首页「安全态势趋势」的每日快照**跟着一起清**。
	//   口径：它是**业务数据的派生视图**（每行就是那天的资产 / 漏洞 / 任务计数），
	//   不是审计流水 —— 清完业务数据后首页还挂着"清空前有 128 个资产"的旧曲线，
	//   只会被读成"没清干净"。真留痕在审计链里（两种档都不碰），所以清掉不损失合规信息。
	//   ⚠️ 出厂档不依赖这一行（它按 schema 现查全清）；但普通档漏了它，
	//   两条档位就会出现"出厂清得干净、普通档清不干净"的不一致。
	//   ⚠️ 现状：界面「恢复出厂」走的是 Factory=true，**普通档目前没有独立按钮**
	//   （只有服务层 API）—— 这里补上是为了两条档位口径一致，不是为了某个入口。
	"dashboard_trend",
}

// 项目隔离后，AI 会话和项目工作流不能再通过“把 project_id 置空”保留成
// 跨项目对象。普通档删除项目时由外键级联删除项目内会话/运行/项目工作流；
// 显式归属平台的目录对象不受影响。这里不保留任何“解除项目绑定”的例外。
var resetNullProjectRefs = []string{}

// ResetBusinessData 清空业务数据，逐表行数如实回报 + 审计链记一笔。
func (s *systemServer) ResetBusinessData(ctx context.Context, req *pb.ResetBusinessDataRequest) (*pb.ResetBusinessDataResponse, error) {
	counts := map[string]int64{}
	unbound := map[string]int64{}
	var total int64

	if req.GetFactory() {
		return s.resetFactory(ctx)
	}

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		// ① 保留表的项目外键置空（必须在删 projects 之前，否则 CASCADE 连坐）。
		//    ⚠️ 置空的行数**不算删除** —— 那些行活下来了，只进审计明细，
		//    不进响应的 deleted（那个 map 的契约是"删了几行"）。
		for _, table := range resetNullProjectRefs {
			res, err := tx.ExecContext(ctx, fmt.Sprintf(
				`UPDATE %s SET project_id = NULL WHERE project_id IS NOT NULL`, table))
			if err != nil {
				return fmt.Errorf("解除 %s 的项目绑定失败: %w", table, err)
			}
			if n, _ := res.RowsAffected(); n > 0 {
				unbound[table] = n
			}
		}
		// ② 按白名单清表（子表在前）
		for _, table := range resetBusinessTables {
			if table == "projects" {
				// 项目知识正文表没有数据库外键；在删除项目前显式删项目切片
				// 与文档，保留显式归属平台/系统的知识目录。
				if _, err := tx.ExecContext(ctx, `
					DELETE FROM knowledge_chunks
					 WHERE doc_id IN (
					   SELECT id FROM knowledge_docs WHERE owner_kind = 'project'
					 )`); err != nil {
					return fmt.Errorf("清空项目知识切片失败: %w", err)
				}
				res, err := tx.ExecContext(ctx,
					`DELETE FROM knowledge_docs WHERE owner_kind = 'project'`)
				if err != nil {
					return fmt.Errorf("清空项目知识文档失败: %w", err)
				}
				if n, _ := res.RowsAffected(); n > 0 {
					counts["knowledge_docs"] = n
					total += n
				}
				// agent_skills 是历史无外键连接表，项目智能体/技能随项目级联删除
				// 前必须清掉其绑定，不能留下指向已删对象的孤儿行。
				if res, err := tx.ExecContext(ctx, `
					DELETE FROM agent_skills
					 WHERE agent_id IN (
					   SELECT id FROM agents WHERE owner_kind = 'project'
					 )
					    OR skill_id IN (
					   SELECT id FROM skills WHERE owner_kind = 'project'
					 )`); err != nil {
					return fmt.Errorf("清空项目智能体技能绑定失败: %w", err)
				} else if n, _ := res.RowsAffected(); n > 0 {
					counts["agent_skills"] = n
					total += n
				}
			}
			res, err := tx.ExecContext(ctx, fmt.Sprintf(`DELETE FROM %s`, table))
			if err != nil {
				return fmt.Errorf("清空 %s 失败: %w", table, err)
			}
			n, _ := res.RowsAffected()
			counts[table] = n
			total += n
		}
		return nil
	})
	if werr != nil {
		return &pb.ResetBusinessDataResponse{Status: ToPB(status.As(werr))}, nil
	}
	if s.deps.Scopes != nil {
		// 所有项目都已删除：旧窗口的作用域必须立即失效，不能等到下一次请求
		// 或租约到期才失效。
		s.deps.Scopes.InvalidateAll()
	}
	s.auditReset(ctx, "business_data_reset", counts, unbound, total)
	return &pb.ResetBusinessDataResponse{Deleted: counts, Total: total, Status: OK()}, nil
}

// resetFactory 恢复出厂：业务库全部用户表清空 + 尽力清向量库。
//
// 表 / 触发器 / 虚拟表清单全部**现查 schema**（sqlite_master），不在代码里抄
// 第二份名字 —— 将来迁移加表这里自动跟上，不会"清了一半留一张"。
//
// 唯一豁免 = 迁移台账 schema_migrations：它不是业务数据，**清掉它重启就是
// 灾难** —— 出厂只 DELETE 不 DROP、表全都在，台账一空 migrate 就从 0001
// 重放，CREATE TABLE 当场撞 "already exists"，核心再也起不来（10-27 bug
// 审查 #1，用真实迁移目录实验复现过）。台账留在原地，重启读到的还是
// "全部已执行"，迁移零重放。
//
// ⚠️ 触发器必须**先摘后装**（同一事务内，原子）：知识库的删除触发器会向
// FTS 索引写删除指令，而索引一旦处于坏格式（真库可能遇到 —— 本恢复工具
// 恰恰要在那种状态下能用），触发器一响就 "database disk image is malformed"。
// 摘掉触发器走纯 DELETE，再把 FTS 虚拟表整只**重建**（DDL 从 schema 现抄，
// 不硬编码第二份），最后把触发器原文装回 —— 对健康库与坏库都是同一套路。
func (s *systemServer) resetFactory(ctx context.Context) (*pb.ResetBusinessDataResponse, error) {
	counts := map[string]int64{}
	var total int64

	var tables, triggerDDLs, virtualDDLs []string
	rows, err := s.deps.Store.Reader().QueryContext(ctx, `
		SELECT type, name, COALESCE(sql, '') FROM sqlite_master
		WHERE name NOT LIKE 'sqlite_%' ORDER BY name`)
	if err != nil {
		return &pb.ResetBusinessDataResponse{Status: ToPB(status.Internal("读取表清单失败: %v", err))}, nil
	}
	for rows.Next() {
		var kind, name, sqlText string
		if err := rows.Scan(&kind, &name, &sqlText); err != nil {
			rows.Close()
			return &pb.ResetBusinessDataResponse{Status: ToPB(status.Internal("读取表清单失败: %v", err))}, nil
		}
		switch kind {
		case "trigger":
			triggerDDLs = append(triggerDDLs, sqlText)
		case "table":
			tables = append(tables, name)
		default:
			// view / index 等无数据或非独立对象，不在清理之列
		}
	}
	rows.Close()

	// FTS5 全文索引（知识库检索）有两类特殊表：虚拟表本体（rootpage=0，如
	// kb_fts）与其影子表（kb_fts_data / kb_fts_content …）。影子表由 FTS5
	// **自管**，既不直接 DELETE 也不清点；虚拟表本体走「整只 DROP + 按
	// schema 原文重建」—— 对格式损坏的索引同样成立。
	virtual := map[string]bool{}
	var rootpage int64
	for _, t := range tables {
		_ = s.deps.Store.Reader().QueryRowContext(ctx,
			`SELECT rootpage FROM sqlite_master WHERE type='table' AND name=?`, t).Scan(&rootpage)
		if rootpage == 0 {
			virtual[t] = true
			var ddl string
			_ = s.deps.Store.Reader().QueryRowContext(ctx,
				`SELECT COALESCE(sql, '') FROM sqlite_master WHERE type='table' AND name=?`, t).Scan(&ddl)
			virtualDDLs = append(virtualDDLs, ddl)
		}
	}
	wipe := tables[:0]
	for _, t := range tables {
		if virtual[t] {
			continue // 虚拟表走重建，不走 DELETE
		}
		if t == migrate.SchemaTableName {
			continue // 迁移台账豁免（见函数头注释：清了 = 重启重放撞表起不来）
		}
		shadow := false
		for v := range virtual {
			if strings.HasPrefix(t, v+"_") {
				shadow = true
				break
			}
		}
		if !shadow {
			wipe = append(wipe, t)
		}
	}
	tables = wipe

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		// ① 摘触发器（原文已抄录，结尾原样装回）
		for _, name := range triggerNameList(ctx, tx) {
			if _, err := tx.ExecContext(ctx, fmt.Sprintf(`DROP TRIGGER IF EXISTS %s`, name)); err != nil {
				return fmt.Errorf("摘除触发器 %s 失败: %w", name, err)
			}
		}
		// ② 外键推迟到提交时校验：alphabetical 顺序删除必然先删被引用表
		//    （如 projects 先于引用它的 workflows），中途任何一刻都过不了 FK；
		//    defer 到提交那一刻全表已空，校验自然通过 —— 免维护一份拓扑序。
		//    （该 PRAGMA 每个事务开始时自动复位，只影响本事务。）
		if _, err := tx.ExecContext(ctx, `PRAGMA defer_foreign_keys = ON`); err != nil {
			return fmt.Errorf("设置外键延迟失败: %w", err)
		}
		// ③ 清空全部普通表
		for _, table := range tables {
			res, err := tx.ExecContext(ctx, fmt.Sprintf(`DELETE FROM %s`, table))
			if err != nil {
				return fmt.Errorf("清空 %s 失败: %w", table, err)
			}
			n, _ := res.RowsAffected()
			counts[table] = n
			total += n
		}
		// ④ 重建 FTS 虚拟表（DROP 掉旧的连影子表一起没，重建即空且格式健康）
		for name := range virtual {
			if _, err := tx.ExecContext(ctx, fmt.Sprintf(`DROP TABLE IF EXISTS %s`, name)); err != nil {
				return fmt.Errorf("移除全文索引 %s 失败: %w", name, err)
			}
		}
		for _, ddl := range virtualDDLs {
			if ddl == "" {
				continue
			}
			if _, err := tx.ExecContext(ctx, ddl); err != nil {
				return fmt.Errorf("重建全文索引失败: %w", err)
			}
		}
		// ⑤ 触发器原文装回
		for _, ddl := range triggerDDLs {
			if ddl == "" {
				continue
			}
			if _, err := tx.ExecContext(ctx, ddl); err != nil {
				return fmt.Errorf("恢复触发器失败: %w", err)
			}
		}
		// 恢复出厂后是干净数据库，不能因为隔离状态行被清空而永远停在
		// ISOLATION_MIGRATION_REQUIRED。迁移台账仍保留，因此这里直接登记
		// “无待归类项”的完成态。
		if _, err := tx.ExecContext(ctx, `
			INSERT OR REPLACE INTO isolation_migration
			  (id, state, legacy_items, updated_at)
			VALUES (1, 'complete', 0, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))`); err != nil {
			return fmt.Errorf("重置隔离状态失败: %w", err)
		}
		return nil
	})
	if werr != nil {
		return &pb.ResetBusinessDataResponse{Status: ToPB(status.As(werr))}, nil
	}
	if s.deps.Scopes != nil {
		s.deps.Scopes.InvalidateAll()
	}
	s.auditReset(ctx, "factory_reset", counts, nil, total)
	// P1 已关闭旧全局向量集合的查询与维护入口；恢复出厂不再向 AI 请求对账
	// 全局向量库。残留向量在 P4 按作用域重建前不可查询，状态如实回报 false。
	return &pb.ResetBusinessDataResponse{
		Deleted: counts, Total: total, VectorSwept: s.sweepVectors(ctx), Status: OK(),
	}, nil
}

// triggerNameList 现查当前事务里的触发器名（摘除用；DDL 原文在外层已抄录）。
func triggerNameList(ctx context.Context, tx *sql.Tx) []string {
	rows, err := tx.QueryContext(ctx, `SELECT name FROM sqlite_master WHERE type='trigger'`)
	if err != nil {
		return nil
	}
	defer rows.Close()
	var names []string
	for rows.Next() {
		var name string
		if rows.Scan(&name) == nil {
			names = append(names, name)
		}
	}
	return names
}

// auditReset 往审计链记一笔：重置是使用者数据生命周期里最大的动作之一，
// 动了哪些表、各几行、解绑了几行，必须留在只追加的链上
// （business 库清空后，这条记录是"发生过什么"的唯一凭据）。
func (s *systemServer) auditReset(ctx context.Context, event string,
	counts map[string]int64, unbound map[string]int64, total int64) {
	detail, _ := json.Marshal(map[string]any{
		"deleted": counts, "unbound": unbound, "total": total})
	_, _ = s.deps.Audit.Append(ctx, audit.Record{
		EventType: event, Actor: "user", Source: "ui", Detail: string(detail),
	})
}

// sweepVectors 在 P1 固定返回 false：旧全局向量集合已故障关闭，不再向 AI
// 查询“全部文档 id”做全局对账；P4 会按作用域重建索引后再恢复清理能力。
func (s *systemServer) sweepVectors(context.Context) bool {
	return false
}
