package server

import (
	"context"
	"testing"
	"time"

	"github.com/sagept/sagept/core/internal/aibridge"
	"github.com/sagept/sagept/core/internal/storage"
)

// waitAIReady 等假 AI 子进程完成握手（监督者拉起子进程是异步的）。
func waitAIReady(t *testing.T, h *harness) {
	t.Helper()
	deadline := time.Now().Add(10 * time.Second)
	for time.Now().Before(deadline) {
		if st := h.deps.AIBridge.Status(); st.State == aibridge.StateReady {
			return
		}
		time.Sleep(20 * time.Millisecond)
	}
	t.Fatalf("假 AI 子进程 10 秒内没就绪: %+v", h.deps.AIBridge.Status())
}

// pidOf 按名字取项目编号（测试夹具辅助；生产路径不存在按名称解析项目）。
func pidOf(t *testing.T, h *harness, name string) string {
	t.Helper()
	rows, _, serr := h.store.ListProjects(context.Background(), storage.ProjectFilter{
		Keyword: name, Limit: 50,
	})
	if serr != nil {
		t.Fatalf("按名查项目 %q 失败: %s", name, serr.Message)
	}
	for _, row := range rows {
		if row.Name == name {
			return row.ID
		}
	}
	t.Fatalf("测试夹具未找到项目 %q", name)
	return ""
}
