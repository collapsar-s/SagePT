package storage

import (
	"context"
	"database/sql"
	"errors"
	"strings"
	"testing"

	"github.com/sagept/sagept/core/internal/status"
)

// asStatusErr 把包装过的错误还原成 *status.Error，便于按错误码断言。
func asStatusErr(err error) *status.Error {
	var e *status.Error
	if errors.As(err, &e) {
		return e
	}
	return nil
}

func mustTask(t *testing.T, s *Store, projectID, target string) TaskRow {
	t.Helper()
	tk, err := NewTask(projectID, "port_scan", "nmap", target, "ui", []int{80})
	if err != nil {
		t.Fatalf("构造任务失败: %v", err)
	}
	if err := s.CreateTask(context.Background(), tk); err != nil {
		t.Fatalf("写入任务失败: %v", err)
	}
	return tk
}

func TestNewTaskValidatesInput(t *testing.T) {
	if _, err := NewTask("", "t", "nmap", "x", "ui", nil); err == nil {
		t.Fatal("项目 id 为空应被拒")
	}
	if _, err := NewTask("p", "", "nmap", "x", "ui", nil); err == nil {
		t.Fatal("任务类型为空应被拒")
	}
	if _, err := NewTask("p", "t", "nmap", "x", "来自火星", nil); err == nil {
		t.Fatal("非法来源应被拒")
	}
	tk, err := NewTask("p", "t", "nmap", "x", "ui", nil)
	if err != nil {
		t.Fatal(err)
	}
	if tk.Status != "pending" {
		t.Fatalf("新建任务应为 pending（等待中），实际 %s", tk.Status)
	}
	if tk.TotalBatches != -1 {
		t.Fatalf("未确定的总批次数应为 -1，实际 %d", tk.TotalBatches)
	}
}

// 幂等必须由数据库约束兜底，不能只靠"提交前先查一次"：
// 两个并发请求会同时查到"不存在"，然后各插一条。
func TestTaskIdemKeyIsEnforcedByDatabase(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "幂等项目")

	first, _ := NewTask(p.ID, "port_scan", "nmap", "10.0.0.1", "ui", nil)
	first.IdemKey = "same-key"
	if err := s.CreateTask(ctx, first); err != nil {
		t.Fatalf("首次写入失败: %v", err)
	}

	dup, _ := NewTask(p.ID, "port_scan", "nmap", "10.0.0.1", "ui", nil)
	dup.IdemKey = "same-key"
	if err := s.CreateTask(ctx, dup); err == nil {
		t.Fatal("同一项目下重复的幂等键必须被数据库唯一索引拦住")
	}

	// 不同项目用同一个幂等键是允许的（幂等域是"项目内"）
	other := mustProject(t, s, "另一个项目")
	ok, _ := NewTask(other.ID, "port_scan", "nmap", "10.0.0.1", "ui", nil)
	ok.IdemKey = "same-key"
	if err := s.CreateTask(ctx, ok); err != nil {
		t.Fatalf("不同项目下同键应允许，实际失败: %v", err)
	}
}

// 状态更新用 CAS：拿过期状态去改，必须失败而不是覆盖。
func TestUpdateTaskStatusIsCompareAndSwap(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "CAS 项目")
	tk := mustTask(t, s, p.ID, "10.0.0.1")

	// 用正确的前置状态 → 成功
	var ok bool
	err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var e error
		ok, e = s.UpdateTaskStatusTx(ctx, tx, tk.ID, "pending", "cancelled")
		return e
	})
	if err != nil || !ok {
		t.Fatalf("正确前置状态应更新成功，ok=%v err=%v", ok, err)
	}

	// 再用已经过期的 "pending" 去改 → 必须失败
	err = s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var e error
		ok, e = s.UpdateTaskStatusTx(ctx, tx, tk.ID, "pending", "cancelled")
		return e
	})
	if err != nil {
		t.Fatal(err)
	}
	if ok {
		t.Fatal("用过期的前置状态更新必须失败，不能覆盖 —— 否则并发下任务会停在没人要求过的状态")
	}

	got, _ := s.GetTask(ctx, tk.ID)
	if got.Status != "cancelled" {
		t.Fatalf("状态应保持 cancelled，实际 %s", got.Status)
	}
	if got.FinishedAt == "" {
		t.Fatal("终态应记录结束时间")
	}
}

func TestListTasksFilters(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "筛选项目")
	mustTask(t, s, p.ID, "10.0.0.1")

	ai, _ := NewTask(p.ID, "vuln_verify", "nuclei", "10.0.0.2", "ai", nil)
	if err := s.CreateTask(ctx, ai); err != nil {
		t.Fatal(err)
	}

	all, total, err := s.ListTasks(ctx, TaskFilter{ProjectID: p.ID})
	if err != nil {
		t.Fatal(err)
	}
	if total != 2 || len(all) != 2 {
		t.Fatalf("应返回 2 条，实际 total=%d len=%d", total, len(all))
	}

	onlyAI, total, err := s.ListTasks(ctx, TaskFilter{ProjectID: p.ID, Source: "ai"})
	if err != nil {
		t.Fatal(err)
	}
	if total != 1 || onlyAI[0].Tool != "nuclei" {
		t.Fatalf("按来源筛选应只返回 1 条 nuclei，实际 %+v", onlyAI)
	}

	byKeyword, total, err := s.ListTasks(ctx, TaskFilter{Keyword: "10.0.0.1"})
	if err != nil {
		t.Fatal(err)
	}
	if total != 1 || byKeyword[0].Target != "10.0.0.1" {
		t.Fatalf("按关键字应命中 1 条，实际 total=%d", total)
	}
}

func TestCountTasksByStatus(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "统计项目")

	a := mustTask(t, s, p.ID, "10.0.0.1")
	mustTask(t, s, p.ID, "10.0.0.2")
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, e := s.UpdateTaskStatusTx(ctx, tx, a.ID, "pending", "cancelled")
		return e
	}); err != nil {
		t.Fatal(err)
	}

	all, err := s.CountTasksByStatus(ctx, "")
	if err != nil {
		t.Fatal(err)
	}
	if all["pending"] != 1 || all["cancelled"] != 1 {
		t.Fatalf("统计不符：%v", all)
	}

	byProject, err := s.CountTasksByStatus(ctx, p.ID)
	if err != nil {
		t.Fatal(err)
	}
	if byProject["pending"] != 1 || byProject["cancelled"] != 1 {
		t.Fatalf("项目内统计不符：%v", byProject)
	}

	empty, err := s.CountTasksByStatus(ctx, "不存在的项目")
	if err != nil {
		t.Fatal(err)
	}
	if len(empty) != 0 {
		t.Fatalf("不存在的项目应返回空统计，实际 %v", empty)
	}
}

// 启动清扫（★ 2026-10-25「任务调度与控制批」）：上次进程留下的 running /
// paused 一律收成 interrupted；pending 不动（它本来就等使用者手动开始）。
// 幂等：扫第二次必须是 0 条。
func TestInterruptStaleTasks(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "清扫项目")

	running := mustTask(t, s, p.ID, "10.0.0.1")
	paused := mustTask(t, s, p.ID, "10.0.0.2")
	pending := mustTask(t, s, p.ID, "10.0.0.3")
	cas := func(id, from, to string) {
		t.Helper()
		err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
			_, e := s.UpdateTaskStatusTx(ctx, tx, id, from, to)
			return e
		})
		if e, ok := err.(*status.Error); ok && e != nil && e.Code != "" {
			t.Fatalf("置状态 %s→%s 失败: %v", from, to, err)
		}
	}
	cas(running.ID, "pending", "running")
	cas(paused.ID, "pending", "running")
	cas(paused.ID, "running", "paused")

	n, ids, err := s.InterruptStaleTasks(ctx)
	if err != nil {
		t.Fatalf("清扫失败: %v", err)
	}
	if n != 2 || len(ids) != 2 {
		t.Fatalf("应收掉 2 条（running+paused），实际 n=%d ids=%v", n, ids)
	}
	got := map[string]bool{}
	for _, id := range ids {
		got[id] = true
	}
	if !got[running.ID] || !got[paused.ID] {
		t.Fatalf("id 清单应含两条被收的任务: %v", ids)
	}

	r1, _ := s.GetTask(ctx, running.ID)
	if r1.Status != "interrupted" {
		t.Fatalf("running 应收成 interrupted，实际 %s", r1.Status)
	}
	if r1.FinishedAt == "" {
		t.Fatal("中断收尾应记录结束时间")
	}
	if !strings.Contains(r1.ResultSummary, "中断") {
		t.Fatalf("摘要应如实说明中断: %q", r1.ResultSummary)
	}
	r2, _ := s.GetTask(ctx, paused.ID)
	if r2.Status != "interrupted" {
		t.Fatalf("历史 paused 也应收成 interrupted，实际 %s", r2.Status)
	}
	r3, _ := s.GetTask(ctx, pending.ID)
	if r3.Status != "pending" {
		t.Fatalf("pending 不许动（它本来就等手动开始），实际 %s", r3.Status)
	}

	// 幂等：再扫一遍必须是 0 条
	n2, _, err := s.InterruptStaleTasks(ctx)
	if err != nil || n2 != 0 {
		t.Fatalf("重复清扫应为 0 条: n=%d err=%v", n2, err)
	}
}
