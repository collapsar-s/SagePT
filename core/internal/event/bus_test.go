package event

import (
	"context"
	"testing"
	"time"
)

// 订阅断开与关键事件慢投递的竞态（10-27 bug 审查 #3）：旧实现 cancel 会
// close 订阅通道，而 fanout 在总线锁外发送 —— 关键事件撞上满缓冲走 2s
// 兜底协程期间订阅一断，就是 "send on closed channel" panic，全 core 无
// recover = 整进程崩溃。判据：灌满缓冲 + 打出一条溢出慢投递 + 立刻取消，
// 全程不许 panic；取消后订阅必须真的摘干净。
func TestCancelDuringSlowCriticalDeliveryDoesNotPanic(t *testing.T) {
	bus := NewBus()
	bus.Start()
	defer bus.Stop() // 让慢投递协程有个确定出口，不给后续测试留尾巴

	ch, cancel := bus.Subscribe(context.Background(), nil, "project-a")
	_ = ch // 消费方刻意不读 —— 缓冲才会满

	// 灌满 64 格缓冲（关键事件立即 fanout，逐条占位），再打一条溢出的
	// —— 第 65 条走"留一次阻塞式投递"的慢协程，正是撞关闭的那只。
	for i := 0; i < 64; i++ {
		bus.Publish(Event{Type: "task_failed", ProjectID: "project-a"})
	}
	bus.Publish(Event{Type: "task_failed", ProjectID: "project-a"})

	time.Sleep(50 * time.Millisecond) // 让慢投递协程真正阻塞进 select
	cancel()                          // 旧实现这里 close 通道 → 慢协程必咬 panic
	time.Sleep(100 * time.Millisecond)

	if n := bus.SubscriberCount(); n != 0 {
		t.Fatalf("取消后订阅者应摘干净，剩 %d", n)
	}
}
