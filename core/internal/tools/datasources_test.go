// datasources_test.go —— 第三方数据源台账的**包内**单测。
package tools

import "testing"

func TestValidDataSourceType(t *testing.T) {
	for _, tp := range DataSourceTypes {
		if !ValidDataSourceType(tp) {
			t.Fatalf("%s 应在白名单里", tp)
		}
	}
	if ValidDataSourceType("unknown") {
		t.Fatal("未知类型应被拒")
	}
}

func TestParseDataSources(t *testing.T) {
	if ParseDataSources("") != nil {
		t.Fatal("空串应返回 nil")
	}
	if ParseDataSources("[ 坏掉") != nil {
		t.Fatal("损坏的 JSON 应返回 nil")
	}
	raw := `[{"id":"s-1","name":"FOFA","type":"asset","vendor":"白帽汇","enabled":true,` +
		`"frequency":"每天","coverage":"全量","updated_at":"2026-10-12T00:00:00Z"}]`
	got := ParseDataSources(raw)
	if len(got) != 1 || got[0].ID != "s-1" || got[0].Type != "asset" {
		t.Fatalf("解析结果不对：%+v", got)
	}
	// 本批没有同步 → last_sync 必须留空，界面据此显示「从未同步」。
	if got[0].LastSync != "" {
		t.Fatalf("本批不该有同步时间，实际 %q", got[0].LastSync)
	}
}

func TestDataSourceStatus(t *testing.T) {
	if got := DataSourceStatus(DataSourceEntry{Enabled: true}); got != SourceStatusEnabled {
		t.Fatalf("启用中应给 %s，实际 %s", SourceStatusEnabled, got)
	}
	if got := DataSourceStatus(DataSourceEntry{Enabled: false}); got != SourceStatusDisabled {
		t.Fatalf("已停用应给 %s，实际 %s", SourceStatusDisabled, got)
	}
}

func TestThirdPartyEnabled(t *testing.T) {
	cases := []struct {
		raw  string
		want bool
	}{
		{"", true}, // 键不存在 = 启用（默认放开）
		{"true", true},
		{"TRUE", true},
		{" false ", false},
		{"0", false},
	}
	for _, c := range cases {
		if got := ThirdPartyEnabled(c.raw); got != c.want {
			t.Fatalf("ThirdPartyEnabled(%q) = %v，期望 %v", c.raw, got, c.want)
		}
	}
}
