// tools_integrations_test.go —— 密钥台账 + 数据源台账的**服务端接线**测试
// （2026-10-12）。
//
// 这里验的是"接线"：方法注册没有、Status 填没填、审计三段式走完没走完、
// 完整密钥有没有从任何一条响应里漏出去。数据访问与状态派生的细节在
// `tools` 包的 `apikeys_test.go` / `datasources_test.go`。
package server

import (
	"context"
	"os"
	"strings"
	"testing"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/tools"
)

const testSecret = "sk-this-is-the-full-secret-0123456789"

func TestApiKeysEmptyListIsNotAnError(t *testing.T) {
	h := newHarness(t)
	tc := toolClient(t, h)

	resp, err := tc.ListApiKeys(context.Background(), &pb.ListApiKeysRequest{})
	if err != nil {
		t.Fatal(err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("空台账应正常返回，实际 [%s] %s", code, resp.GetStatus().GetMessage())
	}
	if len(resp.GetKeys()) != 0 {
		t.Fatalf("还没登记时应返回 0 条，实际 %d 条", len(resp.GetKeys()))
	}
}

func TestUpsertApiKeyValidation(t *testing.T) {
	h := newHarness(t)
	tc := toolClient(t, h)
	ctx := context.Background()

	cases := []struct {
		name string
		req  *pb.UpsertApiKeyRequest
		want string
	}{
		{"名称为空", &pb.UpsertApiKeyRequest{Name: "  ", Purpose: "datasource", Secret: "sk-x"}, "名称不能为空"},
		{"用途为空", &pb.UpsertApiKeyRequest{Name: "a", Purpose: "", Secret: "sk-x"}, "未知用途"},
		{"用途不在白名单", &pb.UpsertApiKeyRequest{Name: "a", Purpose: "model", Secret: "sk-x"}, "未知用途"},
		{"新建时没填密钥值", &pb.UpsertApiKeyRequest{Name: "a", Purpose: "datasource"}, "必须填写密钥值"},
		{"密钥带换行", &pb.UpsertApiKeyRequest{Name: "a", Purpose: "datasource", Secret: "sk-a\nsk-b"}, "换行"},
		{"过期时间格式不合法",
			&pb.UpsertApiKeyRequest{Name: "a", Purpose: "datasource", Secret: "sk-x", ExpiresAt: "2027/01/01"}, "过期时间格式不合法"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			resp, err := tc.UpsertApiKey(ctx, c.req)
			if err != nil {
				t.Fatal(err)
			}
			if resp.GetStatus().GetCode() != "INVALID_ARGUMENT" {
				t.Fatalf("应返回 INVALID_ARGUMENT，实际 [%s] %s",
					resp.GetStatus().GetCode(), resp.GetStatus().GetMessage())
			}
			if !strings.Contains(resp.GetStatus().GetMessage(), c.want) {
				t.Fatalf("错误消息应包含 %q，实际：%s", c.want, resp.GetStatus().GetMessage())
			}
		})
	}
}

func TestApiKeyLifecycle(t *testing.T) {
	h := newHarness(t)
	tc := toolClient(t, h)
	ctx := context.Background()

	expiring := time.Now().UTC().Add(3 * 24 * time.Hour).Format(time.RFC3339)
	created, err := tc.UpsertApiKey(ctx, &pb.UpsertApiKeyRequest{
		Name: "FOFA 查询密钥", Purpose: "datasource", Secret: testSecret, ExpiresAt: expiring,
	})
	if err != nil {
		t.Fatal(err)
	}
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("新建失败 [%s] %s", code, created.GetStatus().GetMessage())
	}
	key := created.GetKey()
	if key.GetId() == "" || !strings.HasPrefix(key.GetId(), "k-") {
		t.Fatalf("应生成 k- 前缀的 id，实际 %q", key.GetId())
	}
	// 3 天后过期 → 核心应算出 expiring（界面只翻译，不自己算）。
	if key.GetStatusCode() != tools.KeyStatusExpiring {
		t.Fatalf("状态应为 %s，实际 %s", tools.KeyStatusExpiring, key.GetStatusCode())
	}
	if key.GetMasked() == "" || key.GetMasked() == testSecret {
		t.Fatalf("应返回脱敏值，实际 %q", key.GetMasked())
	}

	// 重名拦截（编辑自己不算重名）。
	dup, _ := tc.UpsertApiKey(ctx, &pb.UpsertApiKeyRequest{
		Name: "FOFA 查询密钥", Purpose: "datasource", Secret: "sk-other",
	})
	if dup.GetStatus().GetCode() != "INVALID_ARGUMENT" {
		t.Fatalf("重名应被拒，实际 [%s]", dup.GetStatus().GetCode())
	}

	// 编辑时**不传密钥** = 密钥值不动（界面读不到完整密钥，也不可能传回旧值）。
	edited, err := tc.UpsertApiKey(ctx, &pb.UpsertApiKeyRequest{
		Id: key.GetId(), Name: "FOFA 查询密钥（改）", Purpose: "external_tool",
	})
	if err != nil {
		t.Fatal(err)
	}
	if code := edited.GetStatus().GetCode(); code != "" {
		t.Fatalf("编辑失败 [%s] %s", code, edited.GetStatus().GetMessage())
	}
	if edited.GetKey().GetMasked() != key.GetMasked() {
		t.Fatalf("不传密钥时脱敏值不该变：%q → %q", key.GetMasked(), edited.GetKey().GetMasked())
	}
	if edited.GetKey().GetPurpose() != "external_tool" {
		t.Fatalf("用途应被改掉，实际 %s", edited.GetKey().GetPurpose())
	}
	if got, ok := tools.ReadAPIKeySecret(h.deps.Cfg.DataRoot, key.GetId()); !ok || got != testSecret {
		t.Fatalf("密钥本体应原样留着，实际 (%q, %v)", got, ok)
	}

	// 编辑时**传了新密钥** = 覆盖。
	newSecret := "sk-brand-new-secret-abcdefghij"
	rotated, _ := tc.UpsertApiKey(ctx, &pb.UpsertApiKeyRequest{
		Id: key.GetId(), Name: "FOFA 查询密钥（改）", Purpose: "external_tool", Secret: newSecret,
	})
	if rotated.GetKey().GetMasked() == key.GetMasked() {
		t.Fatalf("换了密钥脱敏值应随之变化，实际没变：%q", rotated.GetKey().GetMasked())
	}
	if got, _ := tools.ReadAPIKeySecret(h.deps.Cfg.DataRoot, key.GetId()); got != newSecret {
		t.Fatalf("密钥本体应被覆盖，实际 %q", got)
	}

	// 停用 → 状态变 disabled（且停用不删密钥本体，停用是可逆的）。
	off, _ := tc.SetApiKeyState(ctx, &pb.SetApiKeyStateRequest{Id: key.GetId(), Enabled: false})
	if off.GetKey().GetStatusCode() != tools.KeyStatusDisabled {
		t.Fatalf("停用后状态应为 disabled，实际 %s", off.GetKey().GetStatusCode())
	}
	if _, ok := tools.ReadAPIKeySecret(h.deps.Cfg.DataRoot, key.GetId()); !ok {
		t.Fatal("停用不该删掉密钥本体")
	}

	// 列表读回的就是刚存下去的那条（回读一次，不返回内存里那份）。
	list, _ := tc.ListApiKeys(ctx, &pb.ListApiKeysRequest{})
	if len(list.GetKeys()) != 1 || list.GetKeys()[0].GetName() != "FOFA 查询密钥（改）" {
		t.Fatalf("列表内容不对：%v", list.GetKeys())
	}

	// 删除 → 台账与密钥本体一起清掉。
	del, _ := tc.DeleteApiKey(ctx, &pb.DeleteApiKeyRequest{Id: key.GetId()})
	if code := del.GetStatus().GetCode(); code != "" {
		t.Fatalf("删除失败 [%s] %s", code, del.GetStatus().GetMessage())
	}
	if _, ok := tools.ReadAPIKeySecret(h.deps.Cfg.DataRoot, key.GetId()); ok {
		t.Fatal("删了台账记录，密钥本体也该清掉")
	}
	after, _ := tc.ListApiKeys(ctx, &pb.ListApiKeysRequest{})
	if len(after.GetKeys()) != 0 {
		t.Fatalf("删完应为空，实际 %d 条", len(after.GetKeys()))
	}
	// 再删一次 → NotFound（不是静默成功）。
	again, _ := tc.DeleteApiKey(ctx, &pb.DeleteApiKeyRequest{Id: key.GetId()})
	if again.GetStatus().GetCode() != "NOT_FOUND" {
		t.Fatalf("删不存在的应 NotFound，实际 [%s]", again.GetStatus().GetCode())
	}
}

// TestApiKeySecretNeverLeaksInResponses 是本批最要紧的一条：
// **完整密钥不许出现在任何一条响应的任何字段里。**
func TestApiKeySecretNeverLeaksInResponses(t *testing.T) {
	h := newHarness(t)
	tc := toolClient(t, h)
	ctx := context.Background()

	created, _ := tc.UpsertApiKey(ctx, &pb.UpsertApiKeyRequest{
		Name: "泄漏检查", Purpose: "datasource", Secret: testSecret,
	})
	if strings.Contains(created.String(), testSecret) {
		t.Fatalf("新建响应里出现了完整密钥：%s", created.String())
	}
	listed, _ := tc.ListApiKeys(ctx, &pb.ListApiKeysRequest{})
	if strings.Contains(listed.String(), testSecret) {
		t.Fatalf("列表响应里出现了完整密钥：%s", listed.String())
	}
	// 编辑（不带密钥）也不该把它带出来。
	edited, _ := tc.UpsertApiKey(ctx, &pb.UpsertApiKeyRequest{
		Id: created.GetKey().GetId(), Name: "泄漏检查2", Purpose: "datasource",
	})
	if strings.Contains(edited.String(), testSecret) {
		t.Fatalf("编辑响应里出现了完整密钥：%s", edited.String())
	}

	// 密钥本体确实落盘了，而且是 0600。
	path := tools.APIKeysFilePath(h.deps.Cfg.DataRoot)
	info, err := os.Stat(path)
	if err != nil {
		t.Fatalf("密钥本体应落盘：%v", err)
	}
	if mode := info.Mode().Perm(); mode != 0o600 {
		t.Fatalf("密钥本体权限应为 0600，实际 %04o", mode)
	}
	// 审计链里也只有脱敏值 —— 设计 §6.4.2「日志脱敏」。
	rows, err := h.auditLg.DB().QueryContext(ctx,
		`SELECT COALESCE(detail, '') FROM audit_log`)
	if err != nil {
		t.Fatal(err)
	}
	defer rows.Close()
	for rows.Next() {
		var detail string
		if err := rows.Scan(&detail); err != nil {
			t.Fatal(err)
		}
		if strings.Contains(detail, testSecret) {
			t.Fatalf("审计 detail 里出现了完整密钥：%s", detail)
		}
	}
}

func TestDeleteApiKeyBlockedWhenReferencedByDataSource(t *testing.T) {
	h := newHarness(t)
	tc := toolClient(t, h)
	ctx := context.Background()

	key, _ := tc.UpsertApiKey(ctx, &pb.UpsertApiKeyRequest{
		Name: "被引用的密钥", Purpose: "datasource", Secret: testSecret,
	})
	keyID := key.GetKey().GetId()
	_, _ = tc.UpsertDataSource(ctx, &pb.UpsertDataSourceRequest{
		Name: "FOFA", Type: "asset", Vendor: "白帽汇", KeyId: keyID,
	})

	del, _ := tc.DeleteApiKey(ctx, &pb.DeleteApiKeyRequest{Id: keyID})
	if del.GetStatus().GetCode() != "INVALID_ARGUMENT" {
		t.Fatalf("被引用的密钥不许删，实际 [%s] %s", del.GetStatus().GetCode(), del.GetStatus().GetMessage())
	}
	// 报错要说清是**哪个**数据源在用 —— 否则使用者无从下手。
	if !strings.Contains(del.GetStatus().GetMessage(), "FOFA") {
		t.Fatalf("错误消息应点名数据源，实际：%s", del.GetStatus().GetMessage())
	}
	// 解除关联后就能删了。
	src, _ := tc.ListDataSources(ctx, &pb.ListDataSourcesRequest{})
	srcID := src.GetSources()[0].GetId()
	_, _ = tc.UpsertDataSource(ctx, &pb.UpsertDataSourceRequest{
		Id: srcID, Name: "FOFA", Type: "asset", Vendor: "白帽汇", KeyId: "",
	})
	ok, _ := tc.DeleteApiKey(ctx, &pb.DeleteApiKeyRequest{Id: keyID})
	if code := ok.GetStatus().GetCode(); code != "" {
		t.Fatalf("解除关联后应能删，实际 [%s] %s", code, ok.GetStatus().GetMessage())
	}
}

func TestDataSourcesValidation(t *testing.T) {
	h := newHarness(t)
	tc := toolClient(t, h)
	ctx := context.Background()

	cases := []struct {
		name string
		req  *pb.UpsertDataSourceRequest
		want string
	}{
		{"名称为空", &pb.UpsertDataSourceRequest{Name: " ", Type: "asset"}, "名称不能为空"},
		{"类型不在白名单", &pb.UpsertDataSourceRequest{Name: "x", Type: "shodan"}, "未知数据源类型"},
		{"关联了不存在的密钥",
			&pb.UpsertDataSourceRequest{Name: "x", Type: "asset", KeyId: "k-nope"}, "密钥不存在"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			resp, err := tc.UpsertDataSource(ctx, c.req)
			if err != nil {
				t.Fatal(err)
			}
			if resp.GetStatus().GetCode() != "INVALID_ARGUMENT" {
				t.Fatalf("应返回 INVALID_ARGUMENT，实际 [%s] %s",
					resp.GetStatus().GetCode(), resp.GetStatus().GetMessage())
			}
			if !strings.Contains(resp.GetStatus().GetMessage(), c.want) {
				t.Fatalf("错误消息应包含 %q，实际：%s", c.want, resp.GetStatus().GetMessage())
			}
		})
	}
}

func TestDataSourceLifecycle(t *testing.T) {
	h := newHarness(t)
	tc := toolClient(t, h)
	ctx := context.Background()

	created, err := tc.UpsertDataSource(ctx, &pb.UpsertDataSourceRequest{
		Name: "FOFA", Type: "asset", Vendor: "白帽汇", Frequency: "每天", Coverage: "全量资产",
	})
	if err != nil {
		t.Fatal(err)
	}
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("新建失败 [%s] %s", code, created.GetStatus().GetMessage())
	}
	src := created.GetSource()
	if !strings.HasPrefix(src.GetId(), "s-") {
		t.Fatalf("应生成 s- 前缀的 id，实际 %q", src.GetId())
	}
	if src.GetStatusCode() != tools.SourceStatusEnabled {
		t.Fatalf("新建应启用，实际 %s", src.GetStatusCode())
	}
	// 本批没有同步 → last_sync 必须为空（界面据此显示「从未同步」，不显示 0 / —）。
	if src.GetLastSync() != "" {
		t.Fatalf("本批不该有同步时间，实际 %q", src.GetLastSync())
	}

	dup, _ := tc.UpsertDataSource(ctx, &pb.UpsertDataSourceRequest{Name: "FOFA", Type: "ip"})
	if dup.GetStatus().GetCode() != "INVALID_ARGUMENT" {
		t.Fatalf("重名应被拒，实际 [%s]", dup.GetStatus().GetCode())
	}

	off, _ := tc.SetDataSourceState(ctx, &pb.SetDataSourceStateRequest{Id: src.GetId(), Enabled: false})
	if off.GetSource().GetStatusCode() != tools.SourceStatusDisabled {
		t.Fatalf("停用后应为 disabled，实际 %s", off.GetSource().GetStatusCode())
	}

	del, _ := tc.DeleteDataSource(ctx, &pb.DeleteDataSourceRequest{Id: src.GetId()})
	if code := del.GetStatus().GetCode(); code != "" {
		t.Fatalf("删除失败 [%s] %s", code, del.GetStatus().GetMessage())
	}
	list, _ := tc.ListDataSources(ctx, &pb.ListDataSourcesRequest{})
	if len(list.GetSources()) != 0 {
		t.Fatalf("删完应为空，实际 %d 条", len(list.GetSources()))
	}
}

func TestThirdPartySwitch(t *testing.T) {
	h := newHarness(t)
	tc := toolClient(t, h)
	ctx := context.Background()

	// 默认放开（键不存在 = 启用）—— 登记数据源这个动作本身就是使用者的显式决定。
	got, _ := tc.GetThirdPartySwitch(ctx, &pb.GetThirdPartySwitchRequest{})
	if !got.GetEnabled() {
		t.Fatal("默认应为启用")
	}
	off, _ := tc.SetThirdPartySwitch(ctx, &pb.SetThirdPartySwitchRequest{Enabled: false})
	if off.GetEnabled() {
		t.Fatal("关闭后应返回 false")
	}
	// 关掉之后必须**读得回来**（不是只改了内存）。
	again, _ := tc.GetThirdPartySwitch(ctx, &pb.GetThirdPartySwitchRequest{})
	if again.GetEnabled() {
		t.Fatal("总开关应已落库")
	}
	// 而核心侧的判据入口读的是同一份数据。
	if tools.ThirdPartyEnabled(h.store.GetSettingWithDefault(ctx, tools.ThirdPartySettingKey, "")) {
		t.Fatal("核心判据入口应看到关闭状态")
	}
}

func TestIntegrationsAuditTrail(t *testing.T) {
	h := newHarness(t)
	tc := toolClient(t, h)
	ctx := context.Background()

	key, _ := tc.UpsertApiKey(ctx, &pb.UpsertApiKeyRequest{
		Name: "审计检查", Purpose: "datasource", Secret: testSecret,
	})
	keyID := key.GetKey().GetId()
	_, _ = tc.SetApiKeyState(ctx, &pb.SetApiKeyStateRequest{Id: keyID, Enabled: false})
	_, _ = tc.DeleteApiKey(ctx, &pb.DeleteApiKeyRequest{Id: keyID})

	src, _ := tc.UpsertDataSource(ctx, &pb.UpsertDataSourceRequest{Name: "审计检查源", Type: "threat"})
	srcID := src.GetSource().GetId()
	_, _ = tc.SetDataSourceState(ctx, &pb.SetDataSourceStateRequest{Id: srcID, Enabled: false})
	_, _ = tc.DeleteDataSource(ctx, &pb.DeleteDataSourceRequest{Id: srcID})
	_, _ = tc.SetThirdPartySwitch(ctx, &pb.SetThirdPartySwitchRequest{Enabled: false})

	rows, err := h.auditLg.DB().QueryContext(ctx,
		`SELECT event_type, status, COALESCE(target, '') FROM audit_log ORDER BY seq`)
	if err != nil {
		t.Fatal(err)
	}
	defer rows.Close()

	got := map[string]int{}
	targets := map[string]string{}
	for rows.Next() {
		var et, st, tg string
		if err := rows.Scan(&et, &st, &tg); err != nil {
			t.Fatal(err)
		}
		got[et+"/"+st]++
		if tg != "" {
			targets[et] = tg
		}
	}
	// intent 记录写完会被业务落库转成 committed —— 所以查库时断言的是
	// "九次写操作的 intent 都已转成 committed"，而不是找 intent 态。
	for _, want := range []string{
		"api_key_created_intent/committed",
		"api_key_state_intent/committed",
		"api_key_deleted_intent/committed",
		"data_source_created_intent/committed",
		"data_source_state_intent/committed",
		"data_source_deleted_intent/committed",
		"third_party_switch_intent/committed",
	} {
		if got[want] == 0 {
			t.Fatalf("审计链缺记录 %s，实际：%v", want, got)
		}
	}
	// 密钥与数据源都不属于任何项目，"对象"（target）是它们在审计记录里
	// 唯一的人话标识（名字只躺在 detail JSON 里，界面按约定不解析 detail）。
	if targets["api_key_created_intent"] != "审计检查" {
		t.Fatalf("密钥审计的 target 应为名称，实际 %q", targets["api_key_created_intent"])
	}
	if targets["data_source_created_intent"] != "审计检查源" {
		t.Fatalf("数据源审计的 target 应为名称，实际 %q", targets["data_source_created_intent"])
	}
}
