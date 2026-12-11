package server

import (
	"context"
	"database/sql"
	"testing"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
)

// GetConfig 按 `keys` 回填设置项（★ 2026-10-13「默认 User-Agent」第一批）。
//
// ⚠️ 这一条钉的是**「没设过」与「设成了空串」必须能分开**：界面靠"键在不在
//
//	返回的 map 里"来区分「跟随出厂默认」与「被设成了空」—— 这两件事含义相反，
//	合并成一个"读到空"就没法如实显示（本项目"两份含义相反的东西绝不合并"）。
func TestGetConfigReturnsOnlyExistingSettings(t *testing.T) {
	h := newHarness(t)
	s := &systemServer{deps: h.deps}
	ctx := context.Background()

	// 造两个键：一个设了值、一个设成空串；再请求一个**从来没设过**的键。
	werr := h.store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if err := h.store.SetSettingTx(ctx, tx, "scan.user_agent", "Mine/1.0 (test)", 0); err != nil {
			return err
		}
		return h.store.SetSettingTx(ctx, tx, "scan.blank", "", 0)
	})
	if werr != nil {
		t.Fatalf("写配置失败: %v", werr)
	}

	resp, err := s.GetConfig(ctx, &pb.GetConfigRequest{
		Keys: []string{"scan.user_agent", "scan.blank", "scan.never_set"},
	})
	if err != nil {
		t.Fatalf("GetConfig 失败: %v", err)
	}
	got := resp.GetSettings()

	if v, ok := got["scan.user_agent"]; !ok || v != "Mine/1.0 (test)" {
		t.Fatalf("设过的键应原样回：ok=%v v=%q", ok, v)
	}
	if v, ok := got["scan.blank"]; !ok || v != "" {
		t.Fatalf("设成空串的键应**在 map 里、值为空**：ok=%v v=%q", ok, v)
	}
	if _, ok := got["scan.never_set"]; ok {
		t.Fatal("从没设过的键**不许**出现在 map 里（否则界面分不出「没设过」与「设成空」）")
	}
}

// 不传 keys = **保持旧行为**（只回那四个运行期事实），既有调用方不受影响。
func TestGetConfigWithoutKeysKeepsLegacyShape(t *testing.T) {
	h := newHarness(t)
	s := &systemServer{deps: h.deps}

	resp, err := s.GetConfig(context.Background(), &pb.GetConfigRequest{})
	if err != nil {
		t.Fatalf("GetConfig 失败: %v", err)
	}
	if n := len(resp.GetSettings()); n != 0 {
		t.Fatalf("不传 keys 时不该回配置项，得到 %d 条", n)
	}
	if resp.GetEndpoint() == "" || resp.GetDataRoot() == "" {
		t.Fatal("那四个运行期事实应照旧回填")
	}
}

// DeleteConfig（★ 2026-10-26「恢复默认」批）：删掉的键回到「没设过」——
// GetConfig 的 map 里不再出现，而不是"留一行值等于默认值的记录"。
func TestDeleteConfigRemovesRowsAndReportsDeleted(t *testing.T) {
	h := newHarness(t)
	s := &systemServer{deps: h.deps}
	ctx := context.Background()

	werr := h.store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if err := h.store.SetSettingTx(ctx, tx, "scan.user_agent", "Mine/1.0 (test)", 0); err != nil {
			return err
		}
		return h.store.SetSettingTx(ctx, tx, "scan.rate.global", "123", 0)
	})
	if werr != nil {
		t.Fatalf("写配置失败: %v", werr)
	}

	resp, err := s.DeleteConfig(ctx, &pb.DeleteConfigRequest{
		Keys: []string{"scan.user_agent", "scan.rate.global", "log.core.level"},
	})
	if err != nil {
		t.Fatalf("DeleteConfig 失败: %v", err)
	}
	if s2 := resp.GetStatus(); s2.GetCode() != "" {
		t.Fatalf("应成功，得到 %v", s2)
	}
	// 删了两个、log.core.level 本来就没设过 → 不在 deleted 里（幂等，不是错误）
	deleted := map[string]bool{}
	for _, k := range resp.GetDeleted() {
		deleted[k] = true
	}
	if len(deleted) != 2 || !deleted["scan.user_agent"] || !deleted["scan.rate.global"] {
		t.Fatalf("deleted 应恰好是库里真有的那两个，得到 %v", resp.GetDeleted())
	}

	// 回读：两个键都应回到「没设过」（map 里不出现）
	got, err := s.GetConfig(ctx, &pb.GetConfigRequest{Keys: []string{"scan.user_agent", "scan.rate.global"}})
	if err != nil {
		t.Fatalf("GetConfig 失败: %v", err)
	}
	if n := len(got.GetSettings()); n != 0 {
		t.Fatalf("删除后不应再有已设行，得到 %v", got.GetSettings())
	}
}

// 白名单是这条 RPC 的安全线：settings 表里还住着 API 密钥 / 工具绑定 /
// 预置种子标记，白名单外的键必须**整单拒绝**，不许悄悄跳过。
func TestDeleteConfigRejectsNonUIKeys(t *testing.T) {
	h := newHarness(t)
	s := &systemServer{deps: h.deps}
	ctx := context.Background()

	// 造一个"不是界面配置"的键，值必须原样保住
	werr := h.store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return h.store.SetSettingTx(ctx, tx, "tools.api_keys", `{"k":"v"}`, 0)
	})
	if werr != nil {
		t.Fatalf("写配置失败: %v", werr)
	}

	resp, err := s.DeleteConfig(ctx, &pb.DeleteConfigRequest{
		Keys: []string{"scan.user_agent", "tools.api_keys"},
	})
	if err != nil {
		t.Fatalf("DeleteConfig 失败: %v", err)
	}
	if s2 := resp.GetStatus(); s2.GetCode() == "" {
		t.Fatal("混入白名单外的键应整单被拒")
	}
	// 连白名单内的键也不能动（整单拒绝，不是部分成功）
	left, err := s.GetConfig(ctx, &pb.GetConfigRequest{Keys: []string{"scan.user_agent", "tools.api_keys"}})
	if err != nil {
		t.Fatalf("GetConfig 失败: %v", err)
	}
	if v, ok := left.GetSettings()["tools.api_keys"]; !ok || v != `{"k":"v"}` {
		t.Fatalf("白名单外的键必须原样保留，得到 ok=%v v=%q", ok, v)
	}
	if _, ok := left.GetSettings()["scan.user_agent"]; ok {
		t.Fatal("整单被拒时白名单内的键也不该被动")
	}
}

// 空请求 = 没有要删的东西，如实拒绝（与 UpdateConfig 的空 entries 同一口径）。
func TestDeleteConfigRejectsEmptyRequest(t *testing.T) {
	h := newHarness(t)
	s := &systemServer{deps: h.deps}

	resp, err := s.DeleteConfig(context.Background(), &pb.DeleteConfigRequest{})
	if err != nil {
		t.Fatalf("DeleteConfig 失败: %v", err)
	}
	if s2 := resp.GetStatus(); s2.GetCode() == "" {
		t.Fatal("空 keys 应被拒绝")
	}
}
