package storage

import (
	"context"
	"database/sql"
	"testing"
)

// result_json 的落库与读回（HTTP/API 节点批，2026-10-11）：
// 收尾时给了就随**同一事务**写进 tasks.result_json，GetTask 原样读回；
// 不给（空串 = "没有"）时不动已有值 —— 收尾是唯一写者，重复收尾不该冲掉产出。
func TestFinalizeTaskWritesResultJSON(t *testing.T) {
	ctx := context.Background()
	store := openTestStore(t)
	proj := mustProject(t, store, "result-json 用例项目")

	tk, nerr := NewTask(proj.ID, "recon", "内置 httpreq", "http://127.0.0.1/x", "workflow", nil)
	if nerr != nil {
		t.Fatalf("构造任务失败: %v", nerr)
	}
	// 直接以 running 建入（收尾只认 running）：本用例只关心收尾写入这一段。
	tk.Status = "running"
	if err := store.CreateTask(ctx, tk); err != nil {
		t.Fatalf("建任务失败: %v", err)
	}

	if err := store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, err := store.FinalizeTaskTx(ctx, tx, tk.ID, "succeeded", 100,
			"HTTP 404 · GET · 5ms · 2 字节", `{"status_code":404,"body":"no"}`)
		return err
	}); err != nil {
		t.Fatalf("收尾失败: %v", err)
	}
	got, gerr := store.GetTask(ctx, tk.ID)
	if gerr != nil {
		t.Fatalf("读回失败: %v", gerr)
	}
	if got.ResultJSON != `{"status_code":404,"body":"no"}` {
		t.Fatalf("result_json 应原样读回，实际 %q", got.ResultJSON)
	}
	if got.ResultSummary != "HTTP 404 · GET · 5ms · 2 字节" {
		t.Fatalf("摘要应照常写，实际 %q", got.ResultSummary)
	}
}
