package mcp

import (
	"context"
	"encoding/json"
	"strconv"
	"strings"
	"testing"

	sdkmcp "github.com/modelcontextprotocol/go-sdk/mcp"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/tools"
)

// 授权清单里**每一个别名都必须真的存在**。
//
// ⚠️ 这条是防"死别名"的：方案 V3.3 §20 原来把 `subdomain` / `dirscan` 当成别名，
// 而注册表里叫 `subdomain_enum` / `content_discovery` —— 照着写就是
// "工具看得见、一调就查不到"。这类错**不会报错**，只会静默失效。
func TestExposedAliasesAllExistInRegistry(t *testing.T) {
	for alias := range exposed {
		if _, ok := tools.GetByAIAlias(alias); !ok {
			t.Fatalf("对外清单里的别名 %q 在注册表里不存在（拼错或工具改名了）", alias)
		}
	}
}

// 反过来的守卫：注册表里每个内置工具都必须**被明确表态**（放或不放）。
// 新增工具时忘了进名单 → 它既不在对外清单、也不在任何地方被提及，
// 表现是"这个能力对 AI 永远不存在"，而且没人会发现。
func TestEveryRegistryToolIsAccountedFor(t *testing.T) {
	// 明确不对外、且有理由的工具（裁定见方案 §0.5 / 待办 §二.102）。
	deliberately := map[string]string{
		"http_request": "高危且参数结构不同，待所有者裁定（方案 §0.5 第 1 条）",
	}
	for _, spec := range tools.List() {
		_, isExposed := exposed[spec.AIAlias]
		reason, isDeliberate := deliberately[spec.AIAlias]
		if !isExposed && !isDeliberate {
			t.Fatalf("工具 %q（别名 %q）既不在对外清单、也没有登记不对外理由", spec.Name, spec.AIAlias)
		}
		if isExposed && isDeliberate {
			t.Fatalf("工具 %q 同时出现在对外清单与「不对外」登记里，口径矛盾", spec.AIAlias)
		}
		if isDeliberate && reason == "" {
			t.Fatalf("工具 %q 的不对外理由不能为空", spec.AIAlias)
		}
	}
}

// A-4 / A-13：档位过滤。低风险 7 个默认可见，高危 2 个要显式打开。
func TestExposedToolsRespectsTier(t *testing.T) {
	low := ExposedTools(false)
	if len(low) != 7 {
		t.Fatalf("低风险档应有 7 个工具，实际 %d：%v", len(low), aliasesOf(low))
	}
	for _, s := range low {
		if TierOf(s) != TierLow {
			t.Fatalf("%s 属高危档，不该在默认可见列表里", s.AIAlias)
		}
	}

	all := ExposedTools(true)
	if len(all) != 9 {
		t.Fatalf("打开高危后应有 9 个工具，实际 %d：%v", len(all), aliasesOf(all))
	}
	got := map[string]bool{}
	for _, s := range all {
		got[s.AIAlias] = true
	}
	for _, want := range []string{"port_scan_full", "vuln_scan"} {
		if !got[want] {
			t.Fatalf("打开高危后应包含 %s", want)
		}
	}
}

// 档位判据只认 `Spec.RiskLevel`（方案 §17 的红线）：不许按工具名硬编码。
// 这里用"注册表里所有非 low 的工具都必须落 B 档"来钉住它。
func TestTierDerivedFromRiskLevelOnly(t *testing.T) {
	for _, spec := range tools.List() {
		want := TierHigh
		if spec.RiskLevel == tools.RiskLow {
			want = TierLow
		}
		if got := TierOf(spec); got != want {
			t.Fatalf("%s（风险 %s）档位应为 %s，实际 %s", spec.AIAlias, spec.RiskLevel, want, got)
		}
	}
}

// 参数表：target 必填，project 不再由外部调用方提供；ports 只给真的收端口的工具。
func TestSchemaRequiresTargetAndRejectsProject(t *testing.T) {
	for _, spec := range ExposedTools(true) {
		var s struct {
			Type                 string                     `json:"type"`
			Properties           map[string]json.RawMessage `json:"properties"`
			Required             []string                   `json:"required"`
			AdditionalProperties bool                       `json:"additionalProperties"`
		}
		if err := json.Unmarshal(schemaFor(spec), &s); err != nil {
			t.Fatalf("%s 的 schema 不是合法 JSON: %v", spec.AIAlias, err)
		}
		if s.Type != "object" {
			t.Fatalf("%s 的 schema type 应为 object", spec.AIAlias)
		}
		req := map[string]bool{}
		for _, r := range s.Required {
			req[r] = true
		}
		if req["project"] || req["target"] != true {
			t.Fatalf("%s 的必填项应只有 target，实际 %v", spec.AIAlias, s.Required)
		}
		if _, exists := s.Properties["project"]; exists {
			t.Fatalf("%s 的 schema 不得再暴露 project 参数", spec.AIAlias)
		}
		if s.AdditionalProperties {
			t.Fatalf("%s 的 schema 必须拒绝未知参数", spec.AIAlias)
		}
		if req["ports"] {
			t.Fatalf("%s 的 ports 不该是必填（方案 D-13）", spec.AIAlias)
		}
		_, hasPorts := s.Properties["ports"]
		if hasPorts != portsAllowed(spec) {
			t.Fatalf("%s 的 ports 字段存在性不对：有=%v，应收=%v", spec.AIAlias, hasPorts, portsAllowed(spec))
		}
	}
}

// 全端口扫描固定 1–65535，**不该**收 ports（给了会让模型以为能收窄范围）。
func TestFullPortScanHasNoPortsField(t *testing.T) {
	spec, ok := tools.GetByAIAlias("port_scan_full")
	if !ok {
		t.Fatal("注册表里应有 port_scan_full")
	}
	if portsAllowed(spec) {
		t.Fatal("全端口扫描不该接受 ports 参数")
	}
}

// ------------------------------------------------------------------ 调用翻译

type fakeInvoker struct {
	got    InvokeRequest
	result InvokeResult
	err    *status.Error
	calls  int
}

func (f *fakeInvoker) Invoke(_ context.Context, req InvokeRequest) (InvokeResult, *status.Error) {
	f.calls++
	f.got = req
	return f.result, f.err
}

func callTool(t *testing.T, s *Service, alias, args string) *sdkmcp.CallToolResult {
	t.Helper()
	spec, ok := tools.GetByAIAlias(alias)
	if !ok {
		t.Fatalf("别名 %q 不存在", alias)
	}
	req := &sdkmcp.CallToolRequest{Params: &sdkmcp.CallToolParamsRaw{
		Name:      alias,
		Arguments: json.RawMessage(args),
	}}
	res, err := s.callHandler(spec)(context.Background(), req)
	if err != nil {
		t.Fatalf("handler 不该返回协议错误（那会被客户端当硬失败）：%v", err)
	}
	if res == nil || len(res.Content) == 0 {
		t.Fatal("结果不能为空")
	}
	return res
}

func textOf(t *testing.T, res *sdkmcp.CallToolResult) string {
	t.Helper()
	tc, ok := res.Content[0].(*sdkmcp.TextContent)
	if !ok {
		t.Fatalf("内容应为文本，实际 %T", res.Content[0])
	}
	return tc.Text
}

// A-18：缺参数 → isError=true，且**一次都没调到 Invoker**（= 没建任务）。
func TestCallMissingTargetNeverReachesInvoker(t *testing.T) {
	f := &fakeInvoker{}
	s := New(Config{DataRoot: t.TempDir(), Version: "test", Invoker: f})

	res := callTool(t, s, "port_scan", `{"ports":[80]}`)
	if !res.IsError {
		t.Fatal("缺 target 应 isError=true")
	}
	if f.calls != 0 {
		t.Fatalf("参数错误不该调到业务层（会留下死任务），实际调了 %d 次", f.calls)
	}
	if !strings.Contains(textOf(t, res), "target") {
		t.Fatalf("正文应点名缺的是 target，实际 %q", textOf(t, res))
	}
}

// 成功：isError=false，正文是 JSON，且带上明细与总数。
func TestCallSuccessRendersDetail(t *testing.T) {
	f := &fakeInvoker{result: InvokeResult{
		TaskID: "t-1", Status: "succeeded", Summary: "发现 2 个开放端口",
		Total: 2, Items: []string{"10.0.0.5:22 open", "10.0.0.5:80 open"},
	}}
	s := New(Config{DataRoot: t.TempDir(), Version: "test", Invoker: f})

	res := callTool(t, s, "port_scan", `{"target":"10.0.0.5","ports":[22,80]}`)
	if res.IsError {
		t.Fatalf("成功不该 isError：%s", textOf(t, res))
	}
	body := textOf(t, res)
	for _, want := range []string{`"task_id": "t-1"`, `"total": 2`, "10.0.0.5:22 open", `"truncated": false`} {
		if !strings.Contains(body, want) {
			t.Fatalf("正文应含 %q，实际 %s", want, body)
		}
	}
	if f.got.Tool != "port_scan" ||
		f.got.Target != "10.0.0.5" || len(f.got.Ports) != 2 {
		t.Fatalf("交给业务层的参数不对：%+v", f.got)
	}
}

// A-15：任务失败 / 取消 / 中断都是 isError=true，且必须带 task_id。
func TestCallTerminalFailureIsError(t *testing.T) {
	f := &fakeInvoker{result: InvokeResult{
		TaskID: "t-9", Status: "cancelled",
		Err: "任务已被取消（可能在 SagePT 界面上手动取消），任务编号 t-9",
	}}
	s := New(Config{DataRoot: t.TempDir(), Version: "test", Invoker: f})

	res := callTool(t, s, "port_scan", `{"target":"example.com"}`)
	if !res.IsError {
		t.Fatal("取消应 isError=true")
	}
	if !strings.Contains(textOf(t, res), "t-9") {
		t.Fatalf("正文应带任务编号，实际 %q", textOf(t, res))
	}
}

// A-7：超时**不是失败**。报失败会诱导外部模型重试，造出重复任务。
func TestCallTimeoutIsNotError(t *testing.T) {
	f := &fakeInvoker{result: InvokeResult{
		TaskID: "t-3", Status: "running", Timeout: true,
	}}
	s := New(Config{DataRoot: t.TempDir(), Version: "test", Invoker: f})

	res := callTool(t, s, "port_scan", `{"target":"example.com"}`)
	if res.IsError {
		t.Fatalf("超时不该 isError：%s", textOf(t, res))
	}
	body := textOf(t, res)
	if !strings.Contains(body, `"timeout": true`) || !strings.Contains(body, "仍在执行") {
		t.Fatalf("正文应说明「还在跑」，实际 %s", body)
	}
}

// A-16：空结果是**正常结果**（扫了，没发现），不是错误。
func TestCallEmptyResultIsNotError(t *testing.T) {
	f := &fakeInvoker{result: InvokeResult{TaskID: "t-4", Status: "succeeded", Summary: "开放 0"}}
	s := New(Config{DataRoot: t.TempDir(), Version: "test", Invoker: f})

	res := callTool(t, s, "port_scan", `{"target":"example.com"}`)
	if res.IsError {
		t.Fatalf("空结果不该 isError：%s", textOf(t, res))
	}
	if !strings.Contains(textOf(t, res), `"total": 0`) {
		t.Fatalf("正文应如实给 total=0，实际 %s", textOf(t, res))
	}
}

// A-10：超 200 条必须 truncated=true + 写明还剩多少，**绝不静默截断**。
func TestCallTruncatesLoudly(t *testing.T) {
	items := make([]string, 0, 250)
	for i := 0; i < 250; i++ {
		items = append(items, "10.0.0.5:"+strconv.Itoa(1000+i)+" open")
	}
	f := &fakeInvoker{result: InvokeResult{
		TaskID: "t-5", Status: "succeeded", Total: 250, Items: items,
	}}
	s := New(Config{DataRoot: t.TempDir(), Version: "test", Invoker: f})

	res := callTool(t, s, "port_scan", `{"target":"example.com"}`)
	body := textOf(t, res)
	if !strings.Contains(body, `"truncated": true`) {
		t.Fatalf("超限必须 truncated=true，实际 %s", body)
	}
	if !strings.Contains(body, `"remaining": 50`) {
		t.Fatalf("应写明还剩 50 条，实际 %s", body)
	}
	if !strings.Contains(body, "其余 50 条") {
		t.Fatalf("正文应说清「去哪看剩下的」，实际 %s", body)
	}
}

// 字符上限独立生效：条数没超、但一条超长也照样要截。
func TestCallTruncatesByChars(t *testing.T) {
	long := strings.Repeat("a", 9000)
	f := &fakeInvoker{result: InvokeResult{
		TaskID: "t-6", Status: "succeeded", Total: 3,
		Items: []string{long, long, long},
	}}
	s := New(Config{DataRoot: t.TempDir(), Version: "test", Invoker: f})

	res := callTool(t, s, "port_scan", `{"target":"example.com"}`)
	body := textOf(t, res)
	if !strings.Contains(body, `"truncated": true`) {
		t.Fatalf("超字符上限必须 truncated=true，实际长度 %d", len(body))
	}
	if !strings.Contains(body, `"remaining": 2`) {
		t.Fatalf("应写明还剩 2 条，实际 %s", body)
	}
}

// 没接执行通道时如实说"没执行任何操作"，不能让外部以为"扫了、没发现"。
func TestCallWithoutInvokerSaysSo(t *testing.T) {
	s := New(Config{DataRoot: t.TempDir(), Version: "test"})
	res := callTool(t, s, "port_scan", `{"target":"example.com"}`)
	if !res.IsError {
		t.Fatal("没接执行通道应 isError=true")
	}
	if !strings.Contains(textOf(t, res), "没有执行任何操作") {
		t.Fatalf("正文应如实说明没执行，实际 %q", textOf(t, res))
	}
}

// 不接端口的工具：误传的 ports 不许悄悄进任务参数。
func TestCallDropsPortsForNonPortTool(t *testing.T) {
	f := &fakeInvoker{result: InvokeResult{TaskID: "t-7", Status: "succeeded"}}
	s := New(Config{DataRoot: t.TempDir(), Version: "test", Invoker: f})

	callTool(t, s, "dns_records", `{"target":"example.com","ports":[80]}`)
	if len(f.got.Ports) != 0 {
		t.Fatalf("DNS 记录解析不该带端口，实际 %v", f.got.Ports)
	}
}

// 业务层拒绝（项目不存在 / 工具未登记）→ isError=true 且**原话**透出。
func TestCallBusinessRejectionKeepsOriginalWording(t *testing.T) {
	f := &fakeInvoker{err: status.NotFound("找不到项目「X」。现有项目：Y（名称须逐字一致）")}
	s := New(Config{DataRoot: t.TempDir(), Version: "test", Invoker: f})

	res := callTool(t, s, "port_scan", `{"target":"example.com"}`)
	if !res.IsError {
		t.Fatal("业务拒绝应 isError=true")
	}
	if !strings.Contains(textOf(t, res), "找不到项目「X」") {
		t.Fatalf("应原话透出业务层原因，实际 %q", textOf(t, res))
	}
}

// 高危档开关：**状态里的工具清单恒为 A+B 两档**（界面要用它画"灰色未开启"），
// 而**端点**上的可见/可调仍由档位决定（A-13，见 TestHTTPToolsListReflectsHighRiskToggle）。
//
// ⚠️ 2026-10-18 改了口径：原先 `Status().Tools` 在高危关时只有 7 个，界面于是
// 根本看不到那一组（"看不到就不会去开"）。现在恒为 9 个，是否可用由
// `HighRiskAllowed` + `tier` 共同表达。
func TestStatusAlwaysListsBothTiers(t *testing.T) {
	s := New(Config{DataRoot: t.TempDir(), Version: "test", Invoker: &fakeInvoker{}})
	if s.Status().HighRiskAllowed {
		t.Fatal("默认必须关闭高危档（D-7）")
	}
	st := s.Status()
	if len(st.Tools) != 9 {
		t.Fatalf("状态里应恒为 9 个（A 7 + B 2，供界面灰化展示），实际 %d", len(st.Tools))
	}
	high := 0
	for _, t := range st.Tools {
		if t.Tier == TierHigh {
			high++
		}
	}
	if high != 2 {
		t.Fatalf("其中应有 2 个 B 档，实际 %d", high)
	}

	s.SetHighRiskAllowed(true)
	if !s.Status().HighRiskAllowed || len(s.Status().Tools) != 9 {
		t.Fatalf("打开后应 9 个工具且标记为已允许，实际 %d", len(s.Status().Tools))
	}
	s.SetHighRiskAllowed(false)
	if s.Status().HighRiskAllowed || len(s.Status().Tools) != 9 {
		t.Fatalf("关回去仍是 9 个（只是标回未允许），实际 %d", len(s.Status().Tools))
	}
}

// B3：参数层拒绝要通知装配方（发 `mcp_call_rejected` 事件的落点）。
// 成功的调用**不许**触发 —— 事件是"有人想进来被挡了"，不是"有人正常用了一次"。
func TestOnRejectedFiresOnlyOnParamError(t *testing.T) {
	var got []Rejection
	s := New(Config{DataRoot: t.TempDir(), Version: "test",
		Invoker:    &fakeInvoker{},
		OnRejected: func(r Rejection) { got = append(got, r) },
	})

	res := callTool(t, s, "port_scan", `{"ports":[80]}`) // 缺 target
	if !res.IsError {
		t.Fatal("缺参数应 isError=true")
	}
	if len(got) != 1 {
		t.Fatalf("应通知恰好一次，实际 %d 次", len(got))
	}
	if got[0].Tool != "port_scan" {
		t.Fatalf("通知里应带工具名，实际 %q", got[0].Tool)
	}
	if !strings.Contains(got[0].Reason, "target") {
		t.Fatalf("通知里应带人话原因，实际 %q", got[0].Reason)
	}

	// 成功：不通知。
	before := len(got)
	callTool(t, s, "port_scan", `{"target":"example.com"}`)
	if len(got) != before {
		t.Fatalf("成功的调用不该触发拒绝通知，多出 %d 次", len(got)-before)
	}
}

// 没接回调（nil）时拒绝照常生效，不能崩 —— 单测与部分场景不接总线。
func TestOnRejectedNilIsSafe(t *testing.T) {
	s := New(Config{DataRoot: t.TempDir(), Version: "test", Invoker: &fakeInvoker{}})
	res := callTool(t, s, "port_scan", `{}`)
	if !res.IsError {
		t.Fatal("没接回调时拒绝逻辑应照常工作")
	}
}

func aliasesOf(specs []tools.Spec) []string {
	out := make([]string, 0, len(specs))
	for _, s := range specs {
		out = append(out, s.AIAlias)
	}
	return out
}
