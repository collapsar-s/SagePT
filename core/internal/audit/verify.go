package audit

import (
	"context"
	"fmt"
)

// ChainState 是三态校验结果（§5.4.5）。
//
// 为什么必须分三态而不是"成功/失败"：处置方式完全不同 ——
// VALID 什么都不用做；KEY_MISMATCH 是运维动作（换了密钥，需要按新指纹重新锚定）；
// TAMPERED 是安全事故（要立即导出取证并停用该链）。混成一态就没法正确处置。
type ChainState string

const (
	StateValid       ChainState = "VALID"
	StateKeyMismatch ChainState = "KEY_MISMATCH"
	StateTampered    ChainState = "TAMPERED"
)

// VerifyResult 是一次链校验的结果。
type VerifyResult struct {
	State   ChainState
	FromSeq int64
	ToSeq   int64
	Checked int64
	BadSeq  int64 // 首个不一致的记录序号（0 = 无）
	Detail  string
}

// VerifyChain 从 fromSeq 起做增量校验（§5.4.5：免全表扫描）。
//
// 校验两件事，缺一不可：
//  1. 每条记录自身的 record_hash 能否用当前密钥重算出来 —— 防"改内容"
//  2. prev_hash 是否等于上一条的 record_hash —— 防"删一条 / 换顺序"
//
// 只做第 1 条的话，攻击者删掉中间一条记录链依然"每条都自洽"。
func (l *Log) VerifyChain(ctx context.Context, fromSeq int64) (VerifyResult, error) {
	res := VerifyResult{State: StateValid, FromSeq: fromSeq}

	// 先看检查点里的密钥指纹：密钥换了与数据被改了必须区分开。
	if head, ok, err := lastCheckpoint(l.opt.CheckpointPath); err != nil {
		return res, err
	} else if ok && head.KeyFingerprint != l.keyFP {
		res.State = StateKeyMismatch
		res.Detail = fmt.Sprintf("检查点记录的密钥指纹为 %s，当前密钥指纹为 %s —— 密钥已轮换，需按新指纹重新锚定",
			head.KeyFingerprint, l.keyFP)
		return res, nil
	}

	// 种子：从 fromSeq 起校验时，需要上一条的 record_hash 作为链的起点。
	expectedPrev := GenesisHash
	start := fromSeq
	if start <= 1 {
		start = 1
		expectedPrev = GenesisHash
	} else {
		var prev string
		err := l.db.QueryRowContext(ctx,
			`SELECT record_hash FROM audit_log WHERE seq = ?`, start-1).Scan(&prev)
		if err != nil {
			return res, fmt.Errorf("读取校验起点前一条失败: %w", err)
		}
		expectedPrev = prev
	}

	rows, err := l.db.QueryContext(ctx, `
		SELECT seq, prev_hash, event_type, actor, source,
		       COALESCE(project_id,''), COALESCE(target,''), COALESCE(detail,''),
		       ts_utc, record_hash
		FROM audit_log WHERE seq >= ? ORDER BY seq ASC`, start)
	if err != nil {
		return res, fmt.Errorf("读取审计链失败: %w", err)
	}
	defer rows.Close()

	lastSeq := int64(0)
	for rows.Next() {
		var r Record
		var storedHash string
		if err := rows.Scan(&r.Seq, &r.PrevHash, &r.EventType, &r.Actor, &r.Source,
			&r.ProjectID, &r.Target, &r.Detail, &r.TSUtc, &storedHash); err != nil {
			return res, fmt.Errorf("解析审计记录失败: %w", err)
		}
		res.ToSeq = r.Seq
		lastSeq = r.Seq

		if r.PrevHash != expectedPrev {
			res.State = StateTampered
			res.BadSeq = r.Seq
			res.Detail = fmt.Sprintf("第 %d 条记录的 prev_hash 与上一条的 record_hash 不连贯 —— 中间可能被删除或替换", r.Seq)
			return res, nil
		}
		if got := ComputeHash(l.opt.Key, r); got != storedHash {
			res.State = StateTampered
			res.BadSeq = r.Seq
			res.Detail = fmt.Sprintf("第 %d 条记录的 record_hash 重算不一致 —— 内容被改过", r.Seq)
			return res, nil
		}
		expectedPrev = storedHash
		res.Checked++
	}
	if err := rows.Err(); err != nil {
		return res, fmt.Errorf("遍历审计链失败: %w", err)
	}
	_ = lastSeq
	return res, nil
}

// VerifyResultLine 给出一行人类可读的结论，供启动日志与界面展示。
func (r VerifyResult) VerifyResultLine() string {
	switch r.State {
	case StateValid:
		return fmt.Sprintf("审计链完整：已校验 %d 条（seq %d 起），未发现篡改", r.Checked, r.FromSeq)
	case StateKeyMismatch:
		return "审计链校验中止（密钥已轮换）：" + r.Detail
	default:
		return "审计链校验失败（疑似篡改）：" + r.Detail
	}
}
