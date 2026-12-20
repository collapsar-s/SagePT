package executor

import (
	"context"
	"testing"
	"time"
)

// 「取消要真停」的机制钉子（★ 2026-10-25「任务调度与控制批」）。
//
// 以前取消只翻库状态、扫描线程照跑不误（流量停不住）——本批接上任务级
// 取消注册表 + 各扫描循环的 ctx 检查。这里钉三件事：
//
//  1. **预先取消的 ctx 下，扫描循环一个探测都不发起**（循环顶的检查咬住；
//     用 CIDR 目标避开 DNS——DNS 路径的取消行为由 lookupWithTimeout 的父 ctx 承担）；
//  2. **注册表机制**：未注册的 Cancel 安静返回 false；注册后的 Cancel 触发信号；
//  3. **run 结束即注销**（Start 的 defer）——不许"取消一个已经结束的任务"还谎报成功。

func TestCollectIpSweepRespectsCancelledContext(t *testing.T) {
	cancelled, cancel := context.WithCancel(context.Background())
	cancel()

	done := make(chan struct{})
	var findings int
	go func() {
		defer close(done)
		f, _, _, _ := collectIpSweep(cancelled, fakePinger{
			alive: map[string]bool{"192.168.1.1": true},
		}, "t1", "p1", "192.168.1.0/28", nil, 8)
		findings = len(f)
	}()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("取消后的存活探测应立刻退出，而不是把 16 个地址 ping 完")
	}
	if findings != 0 {
		t.Fatalf("取消后不应有任何发现，实际 %d 条", findings)
	}
}

func TestCollectSubdomainsRespectsCancelledContext(t *testing.T) {
	cancelled, cancel := context.WithCancel(context.Background())
	cancel()

	done := make(chan struct{})
	go func() {
		defer close(done)
		_, _, _, _ = collectSubdomains(cancelled, fakeResolver{
			hosts: map[string][]string{"www.example.com": {"10.1.2.3"}},
		}, "t1", "p1", "example.com",
			[]string{"www", "mail", "news", "bbs", "ftp", "ns1", "ns2", "api"}, nil, 8)
	}()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("取消后的子域名枚举应立刻退出，而不是把候选查完")
	}
}

func TestCancelRegistryMechanics(t *testing.T) {
	e := New(Deps{})
	if e.Cancel("没有这个任务") {
		t.Fatal("未注册任务的取消应安静返回 false（对调用方这不是错误）")
	}

	taskCtx, cancel := context.WithCancel(context.Background())
	e.register("t1", cancel)
	if !e.Cancel("t1") {
		t.Fatal("已注册任务的取消应返回 true（真的停了）")
	}
	if taskCtx.Err() == nil {
		t.Fatal("Cancel 应真正触发任务的取消信号")
	}

	e.unregister("t1")
	if e.Cancel("t1") {
		t.Fatal("收尾注销后再取消应安静返回 false —— 不许谎报停了")
	}

	taskCtx2, cancel2 := context.WithCancel(context.Background())
	e.register("t2", cancel2)
	if !e.RequestCancel("t2") {
		t.Fatal("封口前应接受取消请求")
	}
	if !e.sealCancelDecision("t2") || taskCtx2.Err() == nil {
		t.Fatal("决定点必须保留此前已经提出的取消")
	}
	if e.RequestCancel("t2") {
		t.Fatal("终态决定封口后不能再假称收到取消")
	}
	e.unregister("t2")

	_, cancel3 := context.WithCancel(context.Background())
	e.register("t3", cancel3)
	if e.sealCancelDecision("t3") {
		t.Fatal("封口前没有取消请求，决定应为非取消")
	}
	if e.RequestCancel("t3") {
		t.Fatal("封口后的取消请求必须返回 false，由控制端如实报冲突")
	}
	cancel3()
	e.unregister("t3")
}
