package task

import (
	"encoding/json"
	"strings"
	"testing"
)

func TestSpecHashIgnoresKeyOrderMetadataAndEquivalentForms(t *testing.T) {
	a := SpecHash("p1", "recon", "内置 httpreq", "http://127.0.0.1/x",
		[]int{443, 80, 80}, `{"headers":{"B":"2","A":"1"},"method":"POST","n":1}`)
	b := SpecHash(" p1 ", " recon ", "内置 httpreq", " http://127.0.0.1/x ",
		[]int{80, 443},
		`{"method":"POST","n":1.0,"headers":{"A":"1","B":"2"},`+
			`"derived_from":"old","re_execute":true,"auto_retry_index":2,`+
			`"origin_config_snapshot":"x"}`)
	if a != b {
		t.Fatalf("等价执行参数应得到同一摘要：%s != %s", a, b)
	}
}

func TestSpecHashCoversExecutionSemantics(t *testing.T) {
	base := SpecHash("p1", "recon", "内置 httpreq", "http://127.0.0.1/x",
		[]int{80}, `{"method":"GET","headers":{"X-Token":"a"}}`)
	changedTarget := SpecHash("p1", "recon", "内置 httpreq", "http://127.0.0.1/y",
		[]int{80}, `{"method":"GET","headers":{"X-Token":"a"}}`)
	changedConfig := SpecHash("p1", "recon", "内置 httpreq", "http://127.0.0.1/x",
		[]int{80}, `{"method":"POST","headers":{"X-Token":"a"}}`)
	if base == changedTarget || base == changedConfig {
		t.Fatal("目标或执行配置变化必须改变 spec_hash")
	}
}

func TestSpecHashIgnoresProvenanceMirrors(t *testing.T) {
	base := SpecHash("p1", "recon", "内置 httpreq", "http://127.0.0.1/x",
		nil, `{"method":"POST","body":"x","plan_id":"plan-1","ai_session_id":"s1"}`)
	other := SpecHash("p1", "recon", "内置 httpreq", "http://127.0.0.1/x",
		nil, `{"method":"POST","body":"x","plan_id":"plan-2","workflow_run_id":"run-9"}`)
	if base != other {
		t.Fatal("来源镜像字段不应改变执行语义摘要")
	}
}

func TestCopyExecutionConfigStripsAccountingMetadata(t *testing.T) {
	raw := `{
		"method":"POST",
		"headers":{"X-Token":"abc"},
		"derived_from":"t-old",
		"re_execute":true,
		"auto_retry_index":2,
		"origin_config_snapshot":"{}",
		"plan_id":"plan-1"
	}`
	copied, err := CopyExecutionConfig(raw)
	if err != nil {
		t.Fatal(err)
	}
	var cfg map[string]any
	if err := json.Unmarshal([]byte(copied), &cfg); err != nil {
		t.Fatalf("复制配置应为合法 JSON：%v", err)
	}
	for _, key := range []string{
		"derived_from", "re_execute", "auto_retry_index", "origin_config_snapshot",
	} {
		if _, exists := cfg[key]; exists {
			t.Fatalf("派生尝试不应复制账务元数据 %q：%s", key, copied)
		}
	}
	if cfg["method"] != "POST" || cfg["headers"] == nil || cfg["plan_id"] != "plan-1" {
		t.Fatalf("语义参数与历史来源镜像应保留：%s", copied)
	}
	if !strings.Contains(copied, `"X-Token":"abc"`) {
		t.Fatalf("执行所需请求头不能被误删：%s", copied)
	}
}

func TestCopyExecutionConfigRejectsMalformedJSON(t *testing.T) {
	if _, err := CopyExecutionConfig("{not json"); err == nil {
		t.Fatal("非法 JSON 不应被静默重试")
	}
}
