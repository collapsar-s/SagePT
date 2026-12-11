package storage

import (
	"context"
	"database/sql"
	"fmt"
	"testing"
	"time"
)

// insertResults 在事务里写入一批扫描结果（不走执行器，聚焦查询行为）。
func insertResults(t *testing.T, s *Store, taskID, projectID, host string, ports map[int]string) {
	t.Helper()
	results := make([]ScanResultRow, 0, len(ports))
	now := time.Now().UTC().Format(time.RFC3339)
	for port, state := range ports {
		results = append(results, ScanResultRow{
			ID: uuidForTest(), TaskID: taskID, ProjectID: projectID,
			Host: host, Port: port, State: state, ScannedAt: now,
		})
	}
	err := s.WithWriteTx(context.Background(), func(tx *sql.Tx) error {
		return s.InsertScanResultsTx(context.Background(), tx, results)
	})
	if err != nil {
		t.Fatalf("写入扫描结果失败: %v", err)
	}
}

// uuidForTest 只是给结果行一个不重复的编号（行本身不参与后续查询定位）。
var testSeq int

func uuidForTest() string {
	testSeq++
	return fmt.Sprintf("result-%d", testSeq)
}

// 发现结果只列 open；closed / filtered 是证据不进列表；
// 入库状态由 LEFT JOIN assets 推导，而不是硬造。
func TestListScanFindings(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "发现结果项目")
	tk := mustTask(t, s, p.ID, "10.0.0.1")

	insertResults(t, s, tk.ID, p.ID, "10.0.0.1", map[int]string{
		80: "open", 81: "closed", 82: "filtered",
	})
	// 沉淀资产（80 开 → 入账），走执行器同一入口
	upsertAssets(t, s, tk.ID, []ScanResultRow{
		{ProjectID: p.ID, Host: "10.0.0.1", Port: 80, State: "open"},
	})

	rows, total, serr := s.ListScanFindings(ctx, p.ID, tk.ID, 50, 0)
	if serr != nil {
		t.Fatalf("查询发现结果失败: %v", serr)
	}
	if total != 1 || len(rows) != 1 {
		t.Fatalf("只有 open 进发现结果: total=%d", total)
	}
	f := rows[0]
	if f.Host != "10.0.0.1" || f.Port != 80 || f.State != "open" {
		t.Fatalf("发现内容不符: %+v", f.ScanResultRow)
	}
	if f.Target != "10.0.0.1" {
		t.Fatalf("来源目标应 JOIN 任务带出: %q", f.Target)
	}
	if f.AssetID == "" {
		t.Fatal("已沉淀的发现应带资产编号（已入库）")
	}

	// 未沉淀的 open 结果：AssetID 为空（界面如实显示，不硬造状态）
	insertResults(t, s, tk.ID, p.ID, "10.0.0.1", map[int]string{443: "open"})
	rows, total, _ = s.ListScanFindings(ctx, p.ID, "", 50, 0)
	if total != 2 {
		t.Fatalf("应 2 条发现: total=%d", total)
	}
	for _, r := range rows {
		if r.Port == 443 && r.AssetID != "" {
			t.Fatal("未沉淀的发现不应带资产编号")
		}
	}

	// 任务 / 项目过滤
	if _, n, _ := s.ListScanFindings(ctx, p.ID, "不存在的任务", 50, 0); n != 0 {
		t.Fatalf("按任务过滤失效: n=%d", n)
	}
	other := mustProject(t, s, "别的项目")
	if _, n, _ := s.ListScanFindings(ctx, other.ID, "", 50, 0); n != 0 {
		t.Fatalf("按项目过滤失效: n=%d", n)
	}
}

// 人工复核：pending → ingested / ignored 单向改判；确认子域名在同一事务里
// 沉淀「子域名」资产并留「首次发现」流水；重复确认被拒。
func TestReviewFinding(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "复核项目")
	tk := mustTask(t, s, p.ID, "example.com")

	f := NewFinding(tk.ID, p.ID, FindingTypeSubdomain, "www.example.com", "example.com",
		time.Now().UTC().Format(time.RFC3339))
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.InsertFindingsTx(ctx, tx, []FindingRow{f})
	}); err != nil {
		t.Fatalf("写入发现失败: %v", err)
	}

	got, serr := s.GetFinding(ctx, f.ID)
	if serr != nil || got.IngestState != FindingPending {
		t.Fatalf("新发现应为 pending: %+v err=%v", got, serr)
	}

	// 确认：改状态 + 子域名入资产，同一事务
	err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if _, _, err := s.IngestSubdomainAssetTx(ctx, tx, tk.ID, p.ID, f.Value); err != nil {
			return err
		}
		_, err := s.SetFindingStateTx(ctx, tx, f.ID, FindingIngested)
		return err
	})
	if err != nil {
		t.Fatalf("确认失败: %v", err)
	}

	got, _ = s.GetFinding(ctx, f.ID)
	if got.IngestState != FindingIngested {
		t.Fatalf("确认后应为 ingested: %s", got.IngestState)
	}
	assets, total, serr := s.ListAssets(ctx, AssetFilter{ProjectID: p.ID})
	if serr != nil || total != 1 {
		t.Fatalf("确认后台账应有 1 条资产: total=%d err=%v", total, serr)
	}
	a := assets[0]
	if a.Type != AssetTypeSubdomain || a.Host != "www.example.com" || a.Port != 0 ||
		a.Name != "www.example.com" || a.State != "open" {
		t.Fatalf("子域名资产不符: %+v", a)
	}
	changes, _, serr := s.ListAssetChanges(ctx, AssetChangeFilter{ProjectID: p.ID})
	if serr != nil || len(changes) != 1 || changes[0].ChangeType != AssetChangeAdded {
		t.Fatalf("首次发现应留 1 条流水: %+v err=%v", changes, serr)
	}

	// 已复核的发现不能在本入口改判（改状态命中 0 行）
	var n int64
	err = s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var err error
		n, err = s.SetFindingStateTx(ctx, tx, f.ID, FindingIgnored)
		return err
	})
	if err != nil || n != 0 {
		t.Fatalf("已复核的发现应改不动: n=%d err=%v", n, err)
	}

	// 忽略：状态改 ignored，不进资产
	f2 := NewFinding(tk.ID, p.ID, FindingTypeSubdomain, "mail.example.com", "example.com",
		time.Now().UTC().Format(time.RFC3339))
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.InsertFindingsTx(ctx, tx, []FindingRow{f2})
	}); err != nil {
		t.Fatalf("写入第二条发现失败: %v", err)
	}
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, err := s.SetFindingStateTx(ctx, tx, f2.ID, FindingIgnored)
		return err
	}); err != nil {
		t.Fatalf("忽略失败: %v", err)
	}
	got, _ = s.GetFinding(ctx, f2.ID)
	if got.IngestState != FindingIgnored {
		t.Fatalf("忽略后应为 ignored: %s", got.IngestState)
	}
	if _, total, _ := s.ListAssets(ctx, AssetFilter{ProjectID: p.ID}); total != 1 {
		t.Fatalf("忽略不应进资产: total=%d", total)
	}

	// 重复确认同一子域名：不堆重复资产，也不堆流水
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, _, err := s.IngestSubdomainAssetTx(ctx, tx, tk.ID, p.ID, f.Value)
		return err
	}); err != nil {
		t.Fatalf("重复确认失败: %v", err)
	}
	if _, total, _ := s.ListAssets(ctx, AssetFilter{ProjectID: p.ID}); total != 1 {
		t.Fatalf("重复确认不应堆重复资产: total=%d", total)
	}
	if _, n, _ := s.ListAssetChanges(ctx, AssetChangeFilter{ProjectID: p.ID}); n != 1 {
		t.Fatalf("重复确认不应堆流水: n=%d", n)
	}

	if !ValidFindingTargetState(FindingIngested) || !ValidFindingTargetState(FindingIgnored) ||
		ValidFindingTargetState(FindingPending) || ValidFindingTargetState("别的") {
		t.Fatal("复核目标状态校验不符")
	}
}
