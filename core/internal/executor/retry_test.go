package executor

// 「任务失败自动重试」的纯逻辑钉子（★ 2026-10-26 调度器批 · 第一件）。
//
// 真正"派生新任务并自动开跑"那一段在端到端里验（要真核心 + 5 秒退避）；
// 这里钉住三件最容易改错、改错又不会报错的：
//
//	① 档位折算：认不出的值必须回落到**关闭**（不是回落到某个中间档）；
//	② 决策：关闭时一个字都不多说（与改造前逐字一致）；到上限必须说"已用尽"；
//	③ 参数继承：原任务的执行参数要**展开**带过去（否则 HTTP 任务重试会退化成默认 GET）。

import (
	"encoding/json"
	"strings"
	"testing"

	"github.com/sagept/sagept/core/internal/storage"
)

func TestAutoRetryLimitTiers(t *testing.T) {
	cases := []struct {
		in   string
		want int
	}{
		{"", 0},    // 没设过 = 关闭
		{"0", 0},   // 明确关闭
		{"1", 1},   // 一档
		{"3", 3},   // 满档
		{"4", 3},   // 超上限 → 夹到上限（不是关掉，也不是放行 4 次）
		{"-2", 0},  // 负数没有意义 → 关闭
		{"abc", 0}, // 认不出 → 关闭（fail-closed，不是猜一个中间值）
		{" 2 ", 2}, // 容忍空白
		{"２", 0},   // 全角数字：Go 的 Atoi 不认 → 关闭（与界面校验同口径）
	}
	for _, c := range cases {
		if got := AutoRetryLimit(c.in); got != c.want {
			t.Errorf("AutoRetryLimit(%q) = %d, want %d", c.in, got, c.want)
		}
	}
}

func TestRetryIndexFromConfig(t *testing.T) {
	cases := []struct {
		config string
		want   int
	}{
		{"", 0},
		{"{}", 0},
		{"not json", 0},                 // 坏配置不该让重试链乱掉
		{`{"auto_retry_index":1}`, 1},   // 数字形态（我们自己写的）
		{`{"auto_retry_index":"2"}`, 2}, // 字符串形态（外部工具/手工改过）
		{`{"derived_from":"x"}`, 0},     // 只有派生标记、没有重试计数 = 原件
	}
	for _, c := range cases {
		if got := retryIndex(c.config); got != c.want {
			t.Errorf("retryIndex(%q) = %d, want %d", c.config, got, c.want)
		}
	}
}

func TestAutoRetryDecision(t *testing.T) {
	task := storage.TaskRow{ID: "t1", ProjectID: "p1", Target: "127.0.0.1"}

	// ① 关闭（出厂默认）：一个 decision、一句话都不多说 ——
	//    「不重试也不解释」正是改造前的形状，多一句话就是行为变更。
	off := &Executor{deps: Deps{AutoRetryLimit: 0}}
	if plan, note := off.autoRetryDecision(task, false); plan != nil || note != "" {
		t.Fatalf("关闭时不该有任何动静，得到 plan=%v note=%q", plan, note)
	}

	// ② 成功不重试（哪怕开着）
	on := &Executor{deps: Deps{AutoRetryLimit: 2}}
	if plan, note := on.autoRetryDecision(task, true); plan != nil || note != "" {
		t.Fatalf("成功的任务不该重试，得到 plan=%v note=%q", plan, note)
	}

	// ③ 第一次失败 → 要重试，且话说清第几次、多久后
	plan, note := on.autoRetryDecision(task, false)
	if plan == nil {
		t.Fatalf("开着且第一次失败，应该有重试计划（note=%q）", note)
	}
	if plan.attempt != 1 || plan.limit != 2 {
		t.Fatalf("应是第 1/2 次，得到 %d/%d", plan.attempt, plan.limit)
	}
	if plan.delay.Seconds() != 5 {
		t.Fatalf("第一次退避应为 5 秒，得到 %v", plan.delay)
	}

	// ④ 已经用满两次 → 只说话，不再派生（"已用尽"必须写出来，否则人以为还在重试）
	used := storage.TaskRow{ID: "t1", ProjectID: "p1", Config: `{"auto_retry_index":2}`}
	plan2, note2 := on.autoRetryDecision(used, false)
	if plan2 != nil {
		t.Fatal("次数用尽后不该再派生新任务")
	}
	if !strings.Contains(note2, "已用尽") {
		t.Fatalf("用尽时必须写明「已用尽」，得到 %q", note2)
	}

	// ⑤ 退避递增：5 → 15 → 45 秒
	for attempt, want := range map[int]float64{1: 5, 2: 15, 3: 45} {
		if got := retryDelay(attempt).Seconds(); got != want {
			t.Errorf("第 %d 次退避应为 %v 秒，得到 %v", attempt, want, got)
		}
	}
}

func TestAutoRetryMergesOriginConfig(t *testing.T) {
	origin := storage.TaskRow{
		ID: "t9", ProjectID: "p1",
		// 一个「HTTP / API 调用」任务：method / headers / body 必须被带过去，
		// 否则重试会变成"默认 GET 根路径"，等于换了个请求重发。
		Config: `{"method":"POST","headers":{"X-Token":"abc"},"body":"{\"a\":1}"}`,
	}
	r := &autoRetry{origin: origin, attempt: 2, limit: 3}
	merged := r.mergedConfig(origin)

	raw, err := json.Marshal(merged)
	if err != nil {
		t.Fatalf("序列化失败: %v", err)
	}
	var back map[string]any
	if err := json.Unmarshal(raw, &back); err != nil {
		t.Fatalf("反序列化失败: %v", err)
	}
	if back["method"] != "POST" {
		t.Fatalf("原任务的请求方法应被继承，得到 %v", back["method"])
	}
	if back["body"] == nil {
		t.Fatal("原任务的请求体应被继承")
	}
	if back["derived_from"] != "t9" {
		t.Fatalf("应记下派生来源，得到 %v", back["derived_from"])
	}
	if int(back[autoRetryIndexKey].(float64)) != 2 {
		t.Fatalf("应记下这是第 2 次重试，得到 %v", back[autoRetryIndexKey])
	}
	// 计数必须能被读回来（闭环：写进去的键 = 判据读的键）
	if got := retryIndex(storage.TaskConfigJSON(merged)); got != 2 {
		t.Fatalf("写进去的重试计数应能读回 2，得到 %d", got)
	}
}
