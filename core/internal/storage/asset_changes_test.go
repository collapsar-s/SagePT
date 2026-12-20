package storage

import (
	"context"
	"database/sql"
	"testing"
)

// upsertAssets 在事务里跑一次沉淀（与执行器收尾同一入口），返回写入行数。
func upsertAssets(t *testing.T, s *Store, taskID string, results []ScanResultRow) int {
	t.Helper()
	if len(results) > 0 {
		projectID := results[0].ProjectID
		for _, result := range results {
			if result.ProjectID != projectID {
				t.Fatalf("单次 upsert 测试夹具不得混入多个项目")
			}
		}
		ensureTaskID(t, s, taskID, projectID)
	}
	touched := 0
	err := s.WithWriteTx(context.Background(), func(tx *sql.Tx) error {
		var err error
		touched, err = s.UpsertAssetsTx(context.Background(), tx, taskID, results)
		return err
	})
	if err != nil {
		t.Fatalf("沉淀资产失败: %v", err)
	}
	return touched
}

func ensureTaskID(t *testing.T, s *Store, taskID, projectID string) {
	t.Helper()
	var exists int
	if err := s.Reader().QueryRowContext(context.Background(),
		`SELECT COUNT(*) FROM tasks WHERE id = ? AND project_id = ?`,
		taskID, projectID).Scan(&exists); err != nil {
		t.Fatal(err)
	}
	if exists > 0 {
		return
	}
	tk, serr := NewTask(projectID, "port_scan", "内置 portscan", "127.0.0.1", "ui", []int{80})
	if serr != nil {
		t.Fatal(serr)
	}
	tk.ID = taskID
	tk.AttemptGroupID = taskID
	if err := s.CreateTask(context.Background(), tk); err != nil {
		t.Fatalf("准备来源任务 %s 失败: %v", taskID, err)
	}
}

func result(projectID, host string, port int, state string) ScanResultRow {
	return ScanResultRow{ProjectID: projectID, Host: host, Port: port, State: state}
}

// 变化只记**真实转换**：首扫记首次发现，重扫刷新不记，关门/重开记状态变化。
func TestAssetChangesRecordRealTransitionsOnly(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "变化测试项目")

	// 第一次扫描：80 开 → 首次发现 **两条**
	//
	// ★ 2026-10-26「关系链补根」批起：扫一个 IP 的端口会**顺带把该 IP 建进台账**
	// （否则「IP → 端口」这条边永远连不上、关系页整页空白）。所以首扫的
	// "首次发现"从 1 条变 2 条：IP 节点 + 端口。这不是记多了，是真多了资产。
	upsertAssets(t, s, "task-1", []ScanResultRow{result(p.ID, "10.0.0.1", 80, "open")})
	rows, total, serr := s.ListAssetChanges(ctx, AssetChangeFilter{ProjectID: p.ID})
	if serr != nil || total != 2 || len(rows) != 2 {
		t.Fatalf("首扫应记 2 条首次发现（IP 根节点 + 端口）: total=%d err=%v", total, serr)
	}
	byName := map[string]AssetChangeRow{}
	for _, r := range rows {
		if r.ChangeType != AssetChangeAdded || r.BeforeValue != "" || r.AfterValue != "open" {
			t.Fatalf("首次发现内容不符: %+v", r)
		}
		if r.SourceTaskID != "task-1" {
			t.Fatalf("来源任务不符: %+v", r)
		}
		byName[r.AssetName] = r
	}
	if _, ok := byName["10.0.0.1"]; !ok {
		t.Fatalf("应有一条 IP 根节点的首次发现，实际 %v", byName)
	}
	if _, ok := byName["10.0.0.1:80"]; !ok {
		t.Fatalf("应有一条端口资产的首次发现，实际 %v", byName)
	}

	// 重扫（同口仍开）：只刷新，不堆"没变化的变化"
	upsertAssets(t, s, "task-2", []ScanResultRow{result(p.ID, "10.0.0.1", 80, "open")})
	if _, total, _ := s.ListAssetChanges(ctx, AssetChangeFilter{ProjectID: p.ID}); total != 2 {
		t.Fatalf("重扫刷新不应记变化: total=%d", total)
	}

	// 关门：活跃 → 不活跃，记状态变化
	upsertAssets(t, s, "task-3", []ScanResultRow{result(p.ID, "10.0.0.1", 80, "closed")})
	rows, total, _ = s.ListAssetChanges(ctx, AssetChangeFilter{ProjectID: p.ID})
	if total != 3 {
		t.Fatalf("关门应记 1 条状态变化: total=%d", total)
	}
	latest := rows[0] // 最新的在前
	if latest.ChangeType != AssetChangeStateChanged ||
		latest.BeforeValue != "open" || latest.AfterValue != "closed" {
		t.Fatalf("关门变化内容不符: %+v", latest)
	}

	// 关门后反复扫：不记（否则每扫一次堆一条）
	upsertAssets(t, s, "task-4", []ScanResultRow{result(p.ID, "10.0.0.1", 80, "closed")})
	if _, total, _ = s.ListAssetChanges(ctx, AssetChangeFilter{ProjectID: p.ID}); total != 3 {
		t.Fatalf("关门后重扫不应记变化: total=%d", total)
	}

	// 重开：不活跃 → 活跃，记状态变化
	upsertAssets(t, s, "task-5", []ScanResultRow{result(p.ID, "10.0.0.1", 80, "open")})
	rows, total, _ = s.ListAssetChanges(ctx, AssetChangeFilter{ProjectID: p.ID})
	if total != 4 {
		t.Fatalf("重开应记 1 条状态变化: total=%d", total)
	}
	if rows[0].BeforeValue != "closed" || rows[0].AfterValue != "open" {
		t.Fatalf("重开变化内容不符: %+v", rows[0])
	}
}

// 没开过门的口不进资产，也就没有变化；变化流水与资产在沉淀里一起入账。
func TestAssetChangesSkipNeverOpenedPorts(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "未开口测试项目")

	upsertAssets(t, s, "task-1", []ScanResultRow{result(p.ID, "10.0.0.2", 9999, "closed")})

	if _, total, _ := s.ListAssetChanges(ctx, AssetChangeFilter{ProjectID: p.ID}); total != 0 {
		t.Fatalf("未开口不应产生任何变化: total=%d", total)
	}
	assets, _, _ := s.ListAssets(ctx, AssetFilter{ProjectID: p.ID})
	if len(assets) != 0 {
		t.Fatalf("未开口不应进资产台账: %d", len(assets))
	}
}

// 类型与项目过滤。
func TestAssetChangesFilters(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "过滤测试项目")
	other := mustProject(t, s, "另一个项目")

	upsertAssets(t, s, "task-p-1", []ScanResultRow{result(p.ID, "10.0.0.1", 80, "open")})
	upsertAssets(t, s, "task-other", []ScanResultRow{result(other.ID, "10.0.0.2", 80, "open")})
	upsertAssets(t, s, "task-p-2", []ScanResultRow{result(p.ID, "10.0.0.1", 80, "closed")})

	// ★ 首扫每个项目各得 2 条首次发现（IP 根节点 + 端口），见上一条用例的说明
	added, n, serr := s.ListAssetChanges(ctx, AssetChangeFilter{ProjectID: p.ID, ChangeType: AssetChangeAdded})
	if serr != nil || n != 2 || len(added) != 2 {
		t.Fatalf("按类型 + 项目过滤首次发现不符: n=%d err=%v", n, serr)
	}
	for _, a := range added {
		if a.ProjectID != p.ID {
			t.Fatalf("过滤串项目了: %+v", a)
		}
	}
	_, stateN, _ := s.ListAssetChanges(ctx, AssetChangeFilter{ProjectID: p.ID, ChangeType: AssetChangeStateChanged})
	if stateN != 1 {
		t.Fatalf("按类型过滤状态变化不符: n=%d", stateN)
	}
	_, allN, _ := s.ListAssetChanges(ctx, AssetChangeFilter{})
	if allN != 5 { // 两个项目各 2 条首次发现 + p 的 1 条状态变化
		t.Fatalf("全部项目应 5 条: n=%d", allN)
	}
}
