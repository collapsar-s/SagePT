package audit

import (
	"context"
	"testing"
)

// seedProjectRecords 往两个项目里各写几条"普通追加"记录（无 intent 对）。
func seedProjectRecords(t *testing.T, l *Log) {
	t.Helper()
	ctx := context.Background()
	for i := 0; i < 3; i++ {
		if _, err := l.Append(ctx, Record{
			EventType: "task_status_changed",
			Actor:     "system",
			Source:    "core",
			ProjectID: "p-1",
			Target:    "example.com",
		}); err != nil {
			t.Fatalf("写 p-1 第 %d 条失败: %v", i, err)
		}
	}
	if _, err := l.Append(ctx, Record{
		EventType: "project_created",
		Actor:     "user",
		Source:    "ui",
		ProjectID: "p-2",
	}); err != nil {
		t.Fatalf("写 p-2 失败: %v", err)
	}
}

func TestQueryRecordsFiltersByProject(t *testing.T) {
	l := openTestLog(t, t.TempDir(), testKey(0x21))
	defer l.Close()
	seedProjectRecords(t, l)

	rows, total, qerr := l.QueryRecords(context.Background(), QueryFilter{ProjectID: "p-1"})
	if qerr != nil {
		t.Fatalf("查询失败: %v", qerr)
	}
	if total != 3 {
		t.Fatalf("p-1 应有 3 条，实际 %d", total)
	}
	if len(rows) != 3 {
		t.Fatalf("应返回 3 行，实际 %d", len(rows))
	}
	for _, r := range rows {
		if r.ProjectID != "p-1" {
			t.Fatalf("混进了别的项目的记录：%+v", r)
		}
	}
}

// 三段式的第二条记录（audit_committed）是链的内部结构，不该出现在"操作记录"里；
// 而 intent 那条**本身**要被返回，且状态已变成 committed。
func TestQueryRecordsHidesChainMachinery(t *testing.T) {
	l := openTestLog(t, t.TempDir(), testKey(0x22))
	defer l.Close()
	ctx := context.Background()

	intentSeq, berr := l.Begin(ctx, Record{
		EventType: "project_created_intent",
		Actor:     "user",
		Source:    "ui",
		ProjectID: "p-1",
		Detail:    `{"name":"示例"}`,
	})
	if berr != nil {
		t.Fatalf("预写 intent 失败: %v", berr)
	}
	if err := l.Commit(ctx, intentSeq, "p-1"); err != nil {
		t.Fatalf("提交失败: %v", err)
	}

	rows, total, qerr := l.QueryRecords(ctx, QueryFilter{ProjectID: "p-1"})
	if qerr != nil {
		t.Fatalf("查询失败: %v", qerr)
	}
	if total != 1 || len(rows) != 1 {
		t.Fatalf("一次操作应只占一行，实际 total=%d rows=%d", total, len(rows))
	}
	if rows[0].EventType != "project_created_intent" {
		t.Fatalf("返回的应是业务那行，实际 %q", rows[0].EventType)
	}
	if rows[0].Status != StatusCommitted {
		t.Fatalf("intent 行应已被原地更新为 committed，实际 %q", rows[0].Status)
	}
	if rows[0].BusinessRef != "p-1" {
		t.Fatalf("business_ref 应透出，实际 %q", rows[0].BusinessRef)
	}
}

// 中止的操作要留在记录里（那是"为什么没成"的答案），状态为 aborted。
func TestQueryRecordsKeepsAbortedOperation(t *testing.T) {
	l := openTestLog(t, t.TempDir(), testKey(0x23))
	defer l.Close()
	ctx := context.Background()

	intentSeq, berr := l.Begin(ctx, Record{
		EventType: "task_created_intent", Actor: "user", Source: "ui", ProjectID: "p-1",
	})
	if berr != nil {
		t.Fatalf("预写 intent 失败: %v", berr)
	}
	if err := l.Abort(ctx, intentSeq, "业务写入失败"); err != nil {
		t.Fatalf("中止失败: %v", err)
	}

	rows, total, qerr := l.QueryRecords(ctx, QueryFilter{ProjectID: "p-1"})
	if qerr != nil {
		t.Fatalf("查询失败: %v", qerr)
	}
	if total != 1 || len(rows) != 1 {
		t.Fatalf("中止的操作也应只占一行，实际 total=%d rows=%d", total, len(rows))
	}
	if rows[0].Status != StatusAborted {
		t.Fatalf("状态应为 aborted，实际 %q", rows[0].Status)
	}
}

// 界面按"越靠上越新"渲染，所以读取必须是 seq 倒序。
func TestQueryRecordsNewestFirst(t *testing.T) {
	l := openTestLog(t, t.TempDir(), testKey(0x24))
	defer l.Close()
	seedProjectRecords(t, l)

	rows, _, qerr := l.QueryRecords(context.Background(), QueryFilter{ProjectID: "p-1"})
	if qerr != nil {
		t.Fatalf("查询失败: %v", qerr)
	}
	for i := 1; i < len(rows); i++ {
		if rows[i-1].Seq <= rows[i].Seq {
			t.Fatalf("应为倒序：%d 应大于 %d", rows[i-1].Seq, rows[i].Seq)
		}
	}
}

func TestQueryRecordsLimitAndOffset(t *testing.T) {
	l := openTestLog(t, t.TempDir(), testKey(0x25))
	defer l.Close()
	seedProjectRecords(t, l)
	ctx := context.Background()

	rows, total, qerr := l.QueryRecords(ctx, QueryFilter{ProjectID: "p-1", Limit: 2})
	if qerr != nil {
		t.Fatalf("查询失败: %v", qerr)
	}
	if len(rows) != 2 {
		t.Fatalf("limit=2 应返回 2 行，实际 %d", len(rows))
	}
	// total 是"符合条件的总数"，不受 limit 影响 —— 界面靠它说"共 N 条"。
	if total != 3 {
		t.Fatalf("total 应为 3（不受 limit 影响），实际 %d", total)
	}

	second, _, qerr := l.QueryRecords(ctx, QueryFilter{ProjectID: "p-1", Limit: 2, Offset: 2})
	if qerr != nil {
		t.Fatalf("第二页查询失败: %v", qerr)
	}
	if len(second) != 1 {
		t.Fatalf("第二页应剩 1 行，实际 %d", len(second))
	}
	if second[0].Seq >= rows[len(rows)-1].Seq {
		t.Fatalf("第二页应从更早的记录继续：第二页 %d，第一页末 %d",
			second[0].Seq, rows[len(rows)-1].Seq)
	}
}

// 上限保护：审计记录只增不减，不设上限等于允许一次调用把整条链拉进内存。
func TestClampLimit(t *testing.T) {
	cases := []struct {
		in, want int
		why      string
	}{
		{0, defaultQueryLimit, "没给 page_size → 取默认"},
		{-5, defaultQueryLimit, "负数按没给处理"},
		{10, 10, "正常值原样"},
		{maxQueryLimit, maxQueryLimit, "正好等于上限 → 放行"},
		{maxQueryLimit + 1, maxQueryLimit, "超过上限 → 夹到上限"},
		{1 << 20, maxQueryLimit, "恶意超大值 → 夹到上限"},
	}
	for _, c := range cases {
		if got := clampLimit(c.in); got != c.want {
			t.Errorf("clampLimit(%d) = %d，应为 %d（%s）", c.in, got, c.want, c.why)
		}
	}
}

func TestQueryRecordsEmptyProject(t *testing.T) {
	l := openTestLog(t, t.TempDir(), testKey(0x27))
	defer l.Close()

	rows, total, qerr := l.QueryRecords(context.Background(), QueryFilter{ProjectID: "p-none"})
	if qerr != nil {
		t.Fatalf("查询失败: %v", qerr)
	}
	if total != 0 || len(rows) != 0 {
		t.Fatalf("空项目应返回空且 total=0，实际 total=%d rows=%d", total, len(rows))
	}
}

// 不带 project_id = 看全部项目的记录（供将来的全局检索用）。
func TestQueryRecordsWithoutProjectFilter(t *testing.T) {
	l := openTestLog(t, t.TempDir(), testKey(0x28))
	defer l.Close()
	seedProjectRecords(t, l)

	rows, total, qerr := l.QueryRecords(context.Background(), QueryFilter{})
	if qerr != nil {
		t.Fatalf("查询失败: %v", qerr)
	}
	if total != 4 || len(rows) != 4 {
		t.Fatalf("全部项目应有 4 条，实际 total=%d rows=%d", total, len(rows))
	}
}

// ---------------------------------------------------------------------------
// 全局检索的三个过滤条件（系统设置 → 日志，设计方案 D-23 / C-14）
// ---------------------------------------------------------------------------

// seedProjectRecords 的分布：p-1 三条（actor=system / task_status_changed），
// p-2 一条（actor=user / project_created）。
func TestQueryRecordsFiltersByActor(t *testing.T) {
	l := openTestLog(t, t.TempDir(), testKey(0x29))
	defer l.Close()
	seedProjectRecords(t, l)
	ctx := context.Background()

	byUser, total, qerr := l.QueryRecords(ctx, QueryFilter{Actor: "user"})
	if qerr != nil {
		t.Fatalf("按操作者查询失败: %v", qerr)
	}
	if total != 1 || len(byUser) != 1 {
		t.Fatalf("actor=user 应有 1 条，实际 total=%d rows=%d", total, len(byUser))
	}
	if byUser[0].Actor != "user" {
		t.Fatalf("返回了别的操作者的记录：%+v", byUser[0])
	}

	bySystem, total, qerr := l.QueryRecords(ctx, QueryFilter{Actor: "system"})
	if qerr != nil {
		t.Fatalf("按操作者查询失败: %v", qerr)
	}
	if total != 3 || len(bySystem) != 3 {
		t.Fatalf("actor=system 应有 3 条，实际 total=%d rows=%d", total, len(bySystem))
	}
}

func TestQueryRecordsFiltersByEventType(t *testing.T) {
	l := openTestLog(t, t.TempDir(), testKey(0x2a))
	defer l.Close()
	seedProjectRecords(t, l)

	rows, total, qerr := l.QueryRecords(context.Background(),
		QueryFilter{EventType: "task_status_changed"})
	if qerr != nil {
		t.Fatalf("按事件类型查询失败: %v", qerr)
	}
	if total != 3 || len(rows) != 3 {
		t.Fatalf("task_status_changed 应有 3 条，实际 total=%d rows=%d", total, len(rows))
	}
	for _, r := range rows {
		if r.EventType != "task_status_changed" {
			t.Fatalf("混进了别的事件类型：%+v", r)
		}
	}
}

// 三个条件可以任意组合：p-1 + system + task_status_changed 仍是 3 条；
// 换成 p-1 + user 就是 0 条（p-1 里没有 user 的记录）。
func TestQueryRecordsCombinesFilters(t *testing.T) {
	l := openTestLog(t, t.TempDir(), testKey(0x2b))
	defer l.Close()
	seedProjectRecords(t, l)
	ctx := context.Background()

	_, total, qerr := l.QueryRecords(ctx, QueryFilter{
		ProjectID: "p-1", Actor: "system", EventType: "task_status_changed",
	})
	if qerr != nil {
		t.Fatalf("组合查询失败: %v", qerr)
	}
	if total != 3 {
		t.Fatalf("三个条件全给时应有 3 条，实际 %d", total)
	}

	rows, total, qerr := l.QueryRecords(ctx, QueryFilter{ProjectID: "p-1", Actor: "user"})
	if qerr != nil {
		t.Fatalf("组合查询失败: %v", qerr)
	}
	if total != 0 || len(rows) != 0 {
		t.Fatalf("p-1 里没有 user 的记录，应为空，实际 total=%d rows=%d", total, len(rows))
	}
}

// 库里不存在的取值 → 返回空，**不是"忽略这个条件"**。
// 忽略会让界面上的筛选器看起来失效（筛了却全量返回），比空结果更难查。
func TestQueryRecordsUnknownFilterValueIsNotIgnored(t *testing.T) {
	l := openTestLog(t, t.TempDir(), testKey(0x2c))
	defer l.Close()
	seedProjectRecords(t, l)
	ctx := context.Background()

	// 表结构预留了 ai-agent / mcp-client，但当前没有写入方（见 0002_audit.sql）。
	rows, total, qerr := l.QueryRecords(ctx, QueryFilter{Actor: "mcp-client"})
	if qerr != nil {
		t.Fatalf("查询失败: %v", qerr)
	}
	if total != 0 || len(rows) != 0 {
		t.Fatalf("无写入方的操作者应返回空，实际 total=%d rows=%d", total, len(rows))
	}

	rows, total, qerr = l.QueryRecords(ctx, QueryFilter{EventType: "no_such_event"})
	if qerr != nil {
		t.Fatalf("查询失败: %v", qerr)
	}
	if total != 0 || len(rows) != 0 {
		t.Fatalf("不存在的事件类型应返回空，实际 total=%d rows=%d", total, len(rows))
	}
}
