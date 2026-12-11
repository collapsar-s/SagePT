// apikeys_test.go —— 密钥台账的**包内**单测（存储 / 脱敏 / 状态派生）。
//
// 服务端接线（注册没注册、Status 填没填、审计写没写）在
// `server/tools_integrations_test.go` —— 那三件事出错的表现都是"界面一片空白"，
// 包内单测抓不到。
package tools

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestMaskSecret(t *testing.T) {
	cases := []struct {
		in   string
		want string
	}{
		{"", ""},
		{"   ", ""},
		{"short", "•••••"},       // 8 位及以下：整串打码（露 4+4 就等于全泄）
		{"12345678", "••••••••"}, // 恰好 8 位
		{"sk-abcdefghijklmnop", "sk-a…mnop"},
	}
	for _, c := range cases {
		if got := MaskSecret(c.in); got != c.want {
			t.Fatalf("MaskSecret(%q) = %q，期望 %q", c.in, got, c.want)
		}
	}
	// 脱敏值里**不许**出现密钥本身（哪怕一段）—— 这是这一页唯一的硬红线。
	long := "sk-supersecretvalue0123456789"
	masked := MaskSecret(long)
	if strings.Contains(long, masked) || masked == long {
		t.Fatalf("脱敏结果不能是原文：%q", masked)
	}
}

func TestCleanSecret(t *testing.T) {
	if _, msg := CleanSecret("  "); msg == "" {
		t.Fatal("空密钥应被拒")
	}
	if _, msg := CleanSecret("abc\ndef"); !strings.Contains(msg, "换行") {
		t.Fatalf("带换行的密钥应被拒并说清原因，实际：%s", msg)
	}
	got, msg := CleanSecret("  sk-abc  ")
	if msg != "" || got != "sk-abc" {
		t.Fatalf("正常密钥应被 trim 后放行，实际 (%q, %q)", got, msg)
	}
	// 错误说明里不许带密钥本身（它会被原样回给界面、可能进日志）。
	_, leakMsg := CleanSecret("topsecret\n")
	if strings.Contains(leakMsg, "topsecret") {
		t.Fatalf("错误说明里泄露了密钥：%s", leakMsg)
	}
}

func TestValidAPIKeyPurpose(t *testing.T) {
	for _, p := range APIKeyPurposes {
		if !ValidAPIKeyPurpose(p) {
			t.Fatalf("%s 应在白名单里", p)
		}
	}
	if ValidAPIKeyPurpose("model") {
		t.Fatal("「模型配置」不许出现在用途白名单里 —— 它的密钥由模型配置页单独维护，" +
			"留在这里就是给使用者一个登记了也不生效的假入口")
	}
	if ValidAPIKeyPurpose("whatever") {
		t.Fatal("未知用途应被拒")
	}
}

func TestAPIKeyStatus(t *testing.T) {
	now := time.Date(2026, 10, 12, 12, 0, 0, 0, time.UTC)
	at := func(d time.Duration) string { return now.Add(d).Format(time.RFC3339) }

	cases := []struct {
		name string
		e    APIKeyEntry
		want string
	}{
		{"停用盖过一切（即使已过期）",
			APIKeyEntry{Enabled: false, ExpiresAt: at(-48 * time.Hour)}, KeyStatusDisabled},
		{"没设过期时间",
			APIKeyEntry{Enabled: true}, KeyStatusActive},
		{"还早",
			APIKeyEntry{Enabled: true, ExpiresAt: at(60 * 24 * time.Hour)}, KeyStatusActive},
		{"正好在窗口边缘（14 天）算还早",
			APIKeyEntry{Enabled: true, ExpiresAt: at(keyExpiringWindow)}, KeyStatusActive},
		{"不足 14 天",
			APIKeyEntry{Enabled: true, ExpiresAt: at(3 * 24 * time.Hour)}, KeyStatusExpiring},
		{"刚过期",
			APIKeyEntry{Enabled: true, ExpiresAt: at(-time.Minute)}, KeyStatusExpired},
		{"过期时间解析不出来按不设过期处理（不因为一个坏日期把整条记录变成异常）",
			APIKeyEntry{Enabled: true, ExpiresAt: "not-a-time"}, KeyStatusActive},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			if got := APIKeyStatus(c.e, now); got != c.want {
				t.Fatalf("状态 = %s，期望 %s", got, c.want)
			}
		})
	}
}

func TestParseAPIKeys(t *testing.T) {
	if ParseAPIKeys("") != nil {
		t.Fatal("空串应返回 nil")
	}
	if ParseAPIKeys("{ 坏掉的 json") != nil {
		t.Fatal("损坏的 JSON 应返回 nil（由调用方判成数据损坏，不当成空）")
	}
	raw := `[{"id":"k-1","name":"FOFA","purpose":"datasource","masked":"sk-a…mnop",` +
		`"enabled":true,"created_at":"2026-10-12T00:00:00Z","updated_at":"2026-10-12T00:00:00Z"}]`
	got := ParseAPIKeys(raw)
	if len(got) != 1 || got[0].ID != "k-1" || got[0].Purpose != "datasource" {
		t.Fatalf("解析结果不对：%+v", got)
	}
}

func TestAPIKeyEntryHasNoSecretField(t *testing.T) {
	// 台账结构里**永远不许**出现承载完整密钥的字段 —— 这是这一页的立身之本。
	b, err := json.Marshal(APIKeyEntry{ID: "k-1", Name: "x", Masked: "sk-a…mnop"})
	if err != nil {
		t.Fatal(err)
	}
	var m map[string]any
	if err := json.Unmarshal(b, &m); err != nil {
		t.Fatal(err)
	}
	for _, forbidden := range []string{"secret", "key", "value", "plaintext", "token"} {
		if _, ok := m[forbidden]; ok {
			t.Fatalf("台账结构里出现了 %q 字段 —— 完整密钥只允许落 data/runtime/api.keys.json", forbidden)
		}
	}
}

func TestAPIKeySecretStore(t *testing.T) {
	root := t.TempDir()

	if _, ok := ReadAPIKeySecret(root, "k-1"); ok {
		t.Fatal("还没写过就读到了东西")
	}
	if err := SetAPIKeySecret(root, "k-1", "sk-first"); err != nil {
		t.Fatal(err)
	}
	if got, ok := ReadAPIKeySecret(root, "k-1"); !ok || got != "sk-first" {
		t.Fatalf("读回 (%q, %v)", got, ok)
	}

	// 覆盖写：换密钥时旧的必须被盖掉（不许出现"两把都还在"的糊涂账）。
	if err := SetAPIKeySecret(root, "k-1", "sk-second"); err != nil {
		t.Fatal(err)
	}
	if got, _ := ReadAPIKeySecret(root, "k-1"); got != "sk-second" {
		t.Fatalf("覆盖写没生效，读回 %q", got)
	}

	// 多把密钥共用一个文件（与 ai.keys.json 同形状）。
	if err := SetAPIKeySecret(root, "k-2", "sk-other"); err != nil {
		t.Fatal(err)
	}
	keys := loadSecrets(root)
	if len(keys) != 2 || keys["k-1"] != "sk-second" || keys["k-2"] != "sk-other" {
		t.Fatalf("两把密钥应共用一个文件，实际 %+v", keys)
	}

	// ⚠️ 文件权限必须是 0600 —— 这是"本机只有本人能读"这条承诺的唯一实现。
	info, err := os.Stat(APIKeysFilePath(root))
	if err != nil {
		t.Fatal(err)
	}
	if mode := info.Mode().Perm(); mode != 0o600 {
		t.Fatalf("密钥文件权限应为 0600，实际 %04o", mode)
	}

	if err := DeleteAPIKeySecret(root, "k-1"); err != nil {
		t.Fatal(err)
	}
	if _, ok := ReadAPIKeySecret(root, "k-1"); ok {
		t.Fatal("删掉后还能读到")
	}
	if _, ok := ReadAPIKeySecret(root, "k-2"); !ok {
		t.Fatal("删一把不该动到另一把")
	}
	// 删不存在的不是错误（幂等），删除台账记录时会顺手调它。
	if err := DeleteAPIKeySecret(root, "k-nope"); err != nil {
		t.Fatalf("删不存在的密钥不该报错：%v", err)
	}
}

func TestLoadSecretsToleratesBrokenFile(t *testing.T) {
	root := t.TempDir()
	path := APIKeysFilePath(root)
	if err := os.MkdirAll(filepath.Dir(path), 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte("{ 坏掉"), 0o600); err != nil {
		t.Fatal(err)
	}
	if got := loadSecrets(root); len(got) != 0 {
		t.Fatalf("损坏的文件应按「没有」处理，实际 %+v", got)
	}
	// 而且还能重新写回去（不是"坏了就永久坏"）。
	if err := SetAPIKeySecret(root, "k-1", "sk-x"); err != nil {
		t.Fatalf("损坏后应仍能写：%v", err)
	}
	if got, _ := ReadAPIKeySecret(root, "k-1"); got != "sk-x" {
		t.Fatalf("写回失败，读回 %q", got)
	}
}
