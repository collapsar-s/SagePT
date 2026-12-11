package server

// payload_reconcile.go —— 速查台投影对账（B3，设计方案 V6.2 §7.3.6.3 ⑤；
// 《Payloader 方案设计》§4.4 + R-5 口径）。
//
// 一致性目标（§4.1）：**主表里有的，知识库里就有；主表里没有的，知识库里一定没有。**
//
//   - 时机：核心启动时 + 每日一次（ticker）。**只自动跑**（R-5）——
//     界面上没有也不放"立即对账"按钮。
//   - 双向往查：主有投影无（或投影指纹漂了）→ 重走单一入口补/重写；
//     投影有主无（孤儿）→ 删（连带切片）。
//   - 逐条小事务：一条失败只把它标 sync_status=failed（G-7 不静默、不阻塞
//     别的条目），其余照常；整体幂等可重跑。
//   - **首轮对账即 B2 数据补投影**：B2 落库的行 sync_status=pending、没有投影，
//     B3 开通后首次启动对账自动补齐 —— 不写任何额外的一次性补数脚本。
//   - 有变更落一条 ActorSystem 审计（payload_projection_reconciled，带计数），
//     无变更只打日志不留痕。

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"time"

	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/logging"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

// PayloadReconcileResult 是一轮对账的账目（审计详情与启动日志共用）。
type PayloadReconcileResult struct {
	Backfilled     int      // 主表有、投影无 → 补
	Rewritten      int      // 投影在但指纹漂了 / kb_doc_id 断链 → 重写
	OrphansDeleted int      // 投影有、主表无 → 删
	Failed         int      // 本轮同步失败、已标 sync_status=failed 的条数
	Samples        []string // 失败样本（最多几条，进审计详情）
}

// Changed 有没有任何实际变更（决定要不要留审计）。
func (r PayloadReconcileResult) Changed() bool {
	return r.Backfilled > 0 || r.Rewritten > 0 || r.OrphansDeleted > 0
}

// ReconcilePayloadProjections 跑一轮对账。幂等：重复跑没有变更就是零计数。
func ReconcilePayloadProjections(ctx context.Context, deps Deps) (PayloadReconcileResult, *status.Error) {
	res := PayloadReconcileResult{}
	fail := func(table, id, label string, cause error) {
		res.Failed++
		if len(res.Samples) < 5 {
			res.Samples = append(res.Samples, fmt.Sprintf("%s: %v", label, cause))
		}
		// 不静默：失败落在主表状态上（G-7），读路径照常、不阻塞别的条目。
		_ = deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
			return markQuickRefSyncFailedByIDTx(ctx, tx, table, id)
		})
	}
	// syncOne 重走单一入口补/重写一条；hadDoc 决定计数进"补"还是"重写"。
	syncOne := func(table, id, label string, hadDoc bool, syncFn func(tx *sql.Tx) error) {
		err := deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error { return syncFn(tx) })
		if err != nil {
			fail(table, id, label, err)
			return
		}
		if hadDoc {
			res.Rewritten++
		} else {
			res.Backfilled++
		}
	}

	ps, err := deps.Store.AllPayloadItemsForSync(ctx)
	if err != nil {
		return res, status.As(err)
	}
	for _, p := range ps {
		want, herr := storage.PayloadProjectionHash(p)
		if herr != nil {
			// 正文组不出来（空正文等）：记 failed，与同步失败同一处置。
			fail("payload_items", p.ID, "payload "+p.ExternalID, herr)
			continue
		}
		doc, found, derr := deps.Store.GetKnowledgeDocBySource(ctx, storage.KnowledgeSourceSync, p.ID)
		if derr != nil {
			return res, status.As(derr)
		}
		needs := !found || doc.ContentHash != want ||
			doc.Collection != storage.KnowledgeCollectionTechnique || p.KBDocID != doc.ID
		if !needs {
			continue
		}
		item := p
		syncOne("payload_items", p.ID, "payload "+p.ExternalID, found,
			func(tx *sql.Tx) error {
				return deps.Store.SyncPayloadItemToKnowledgeTx(ctx, tx, item)
			})
	}

	ts, err := deps.Store.AllToolCommandsForSync(ctx)
	if err != nil {
		return res, status.As(err)
	}
	for _, t := range ts {
		want, herr := storage.ToolProjectionHash(t)
		if herr != nil {
			fail("tool_commands", t.ID, "tool "+t.ExternalID, herr)
			continue
		}
		doc, found, derr := deps.Store.GetKnowledgeDocBySource(ctx, storage.KnowledgeSourceSync, t.ID)
		if derr != nil {
			return res, status.As(derr)
		}
		needs := !found || doc.ContentHash != want ||
			doc.Collection != storage.KnowledgeCollectionToolManual || t.KBDocID != doc.ID
		if !needs {
			continue
		}
		item := t
		syncOne("tool_commands", t.ID, "tool "+t.ExternalID, found,
			func(tx *sql.Tx) error {
				return deps.Store.SyncToolCommandToKnowledgeTx(ctx, tx, item)
			})
	}

	// ── 反向：投影有、主表无（孤儿）→ 删（连带切片）────────────────────
	orphans, err := deps.Store.ListOrphanProjectionDocs(ctx)
	if err != nil {
		return res, status.As(err)
	}
	for _, o := range orphans {
		err := deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
			_, err := deps.Store.DeleteKnowledgeDocTx(ctx, tx, o.ID)
			return err
		})
		if err != nil {
			return res, status.As(err)
		}
		res.OrphansDeleted++
	}
	return res, nil
}

// markQuickRefSyncFailedByIDTx 按主表名+行 id 把 sync_status 标成 failed。
func markQuickRefSyncFailedByIDTx(ctx context.Context, tx *sql.Tx, table, id string) error {
	_, err := tx.ExecContext(ctx,
		`UPDATE `+table+` SET sync_status = ? WHERE id = ?`,
		storage.SyncStatusFailed, id)
	if err != nil {
		return fmt.Errorf("标记同步失败状态时出错: %w", err)
	}
	return nil
}

// projectionMainRowMissing 删除投影文档前的来源守卫（§7.3.6.3 ⑥）：
// 主表行还在 → 返回拒绝错误；已不在 → nil（孤儿，放行删）。
func projectionMainRowMissing(ctx context.Context, store *storage.Store, sourceID string) *status.Error {
	const refuse = "这是速查台条目的投影文档：投影随「知识库 → Payload 速查」页签里的原条目管理，" +
		"在这里删了下次对账也会补回来"
	_, perr := store.GetPayloadItem(ctx, sourceID)
	if perr == nil {
		return status.InvalidArgument("%s", refuse)
	}
	if e := status.As(perr); e == nil || e.Code != status.CodeNotFound {
		return e
	}
	_, terr := store.GetToolCommand(ctx, sourceID)
	if terr == nil {
		return status.InvalidArgument("%s", refuse)
	}
	if e := status.As(terr); e == nil || e.Code != status.CodeNotFound {
		return e
	}
	return nil
}

// StartPayloadProjectionReconcile 启动即跑首轮 + 每日 ticker（§4.4 时机）。
// 返回停止函数（main 优雅退出时调）。首轮在 goroutine 里跑：B2 已导入的大库
// 首轮要补上千条投影，**不能拦着端口监听**。
func StartPayloadProjectionReconcile(ctx context.Context, deps Deps) func() {
	run := func(reason string) {
		res, rerr := ReconcilePayloadProjections(ctx, deps)
		if rerr != nil {
			logging.Warn("[core] ⚠️ 速查台投影对账（%s）失败：%s\n", reason, rerr.Message)
			return
		}
		if res.Changed() {
			logging.Info("[core] 速查台投影对账（%s）：补 %d、重写 %d、清孤儿 %d、失败 %d\n",
				reason, res.Backfilled, res.Rewritten, res.OrphansDeleted, res.Failed)
			recordReconcileAudit(ctx, deps, res)
		} else if res.Failed > 0 {
			logging.Warn("[core] ⚠️ 速查台投影对账（%s）：%d 条同步失败（已如实标记）\n",
				reason, res.Failed)
		}
	}
	go run("启动首轮")

	done := make(chan struct{})
	ticker := time.NewTicker(24 * time.Hour)
	go func() {
		defer ticker.Stop()
		for {
			select {
			case <-ticker.C:
				run("每日")
			case <-done:
				return
			}
		}
	}()
	return func() { close(done) }
}

// recordReconcileAudit 对账有变更时落一条系统审计（ActorSystem；对账本身就是
// 逐条小事务收口后的结果汇报，没有"待定"窗口，不走三段式）。
func recordReconcileAudit(ctx context.Context, deps Deps, res PayloadReconcileResult) {
	detail, _ := json.Marshal(map[string]any{
		"backfilled":      res.Backfilled,
		"rewritten":       res.Rewritten,
		"orphans_deleted": res.OrphansDeleted,
		"failed":          res.Failed,
		"samples":         res.Samples,
	})
	seq, err := deps.Audit.Begin(ctx, audit.Record{
		EventType: "payload_projection_reconciled",
		Actor:     audit.ActorSystem, Source: "core",
		Target: "payload_projections", Detail: string(detail),
	})
	if err != nil {
		deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"投影对账审计开不出（不拦对账本身）"}`,
		})
		return
	}
	if err := deps.Audit.Commit(contextWithoutCancel(ctx), seq, "payload_projections"); err != nil {
		deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"投影对账审计的 committed 标记失败"}`,
		})
	}
}
