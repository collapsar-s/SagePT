package server

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/sagept/sagept/core/internal/aibridge"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// AI 调工具的竖切最短路：tool.invoke → 走**与界面同一个**建任务公共段 →
// 真执行器跑完 → 等到终态 → 审计链上 actor=ai-agent。
//
// 这个用例是 P0-3 + P1-3 的合体验收：
//   - P0-3 要的是"AI 建的任务真的会跑"（不是只建不跑的空壳）；
//   - P1-3 要的是"AI 的动作在审计链上与人的动作分得出来"。
func TestAIToolInvokeRunsTaskAndAuditsAIAgent(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	fake := fakeTool(t, "fake-subfinder", "echo www.example.com\n")
	id := registerExternal(t, h, "subfinder", "subfinder", fake)
	pid := newProject(t, conn, "AI 工具调用项目")

	dispatch := AIDispatcher(h.deps)
	params, _ := json.Marshal(map[string]any{
		"project_id": pid,
		"tool":       id,
		"target":     "example.com",
		"session_id": "sess-demo-1",
	})
	raw, rerr := dispatch("tool.invoke", params)
	if rerr != nil {
		t.Fatalf("tool.invoke 被拒: %s", rerr.Message)
	}
	out, ok := raw.(map[string]any)
	if !ok {
		t.Fatalf("result 应为对象，实际 %T", raw)
	}
	taskID, _ := out["task_id"].(string)
	status, _ := out["status"].(string)
	summary, _ := out["summary"].(string)
	timedOut, _ := out["timeout"].(bool)
	if status != "succeeded" {
		t.Fatalf("任务应真跑到 succeeded，实际 %v", out)
	}
	if timedOut {
		t.Fatalf("测试环境不应超时")
	}
	if !strings.Contains(summary, "发现 1 个子域名") {
		t.Fatalf("摘要应来自真实执行: %q", summary)
	}

	// 任务行的来源与参数留痕：Source=ai、Config 带 session_id
	row, gerr := h.store.GetTask(ctx, taskID)
	if gerr != nil {
		t.Fatalf("读回任务失败: %v", gerr)
	}
	if row.Source != audit.SourceAI {
		t.Fatalf("任务来源应为 ai，实际 %q", row.Source)
	}
	if !strings.Contains(row.Config, "sess-demo-1") {
		t.Fatalf("任务 Config 应留对话编号（事后答得出是哪场对话让建的）: %q", row.Config)
	}

	// 审计链：actor=ai-agent / source=ai —— P1-3 的核心断言
	records, _, qerr := h.auditLg.QueryRecords(ctx, audit.QueryFilter{
		Actor:     audit.ActorAIAgent,
		EventType: "task_created_intent",
		Limit:     50,
	})
	if qerr != nil {
		t.Fatalf("查审计失败: %v", qerr)
	}
	if len(records) != 1 {
		t.Fatalf("审计链上应有 1 条 ai-agent 的任务登记记录，实际 %d", len(records))
	}
	if records[0].Source != audit.SourceAI || records[0].ProjectID != pid {
		t.Fatalf("审计记录的来源/项目不对: %+v", records[0])
	}

	// 人的操作与 AI 的操作分得出来：同一条链上按 actor 各查各的
	userRecords, total, qerr := h.auditLg.QueryRecords(ctx, audit.QueryFilter{
		Actor: audit.ActorUser, Limit: 50,
	})
	if qerr != nil {
		t.Fatalf("查 user 审计失败: %v", qerr)
	}
	for _, r := range userRecords {
		if r.Actor != audit.ActorUser {
			t.Fatalf("user 过滤里混进了别的 actor: %+v", r)
		}
	}
	_ = total // 登记外部工具 / 建项目这些人工操作已在链上，数量断言交给既有用例
}

// tool.invoke 的拒绝必须**原话**回去（AI 要把真实原因说给使用者听，不吞成"执行失败"）。
func TestAIToolInvokeSurfacesRejections(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	pid := newProject(t, conn, "拒绝路径项目")
	dispatch := AIDispatcher(h.deps)

	// 未登记的工具：工具登记校验（fail-closed）在公共段里拦下
	params, _ := json.Marshal(map[string]any{
		"project_id": pid, "tool": "根本没登记的工具", "target": "example.com",
	})
	if _, rerr := dispatch("tool.invoke", params); rerr == nil || rerr.Message == "" {
		t.Fatalf("未登记工具应被拒并给出原因")
	}

	// 缺 target：不知道对谁执行，参数层就拒
	params2, _ := json.Marshal(map[string]any{"project_id": pid, "tool": "port_scan"})
	if _, rerr := dispatch("tool.invoke", params2); rerr == nil ||
		!strings.Contains(rerr.Message, "target") {
		t.Fatalf("缺 target 应被点名拒绝，实际: %+v", rerr)
	}
}

// 闸门（P1-2）与分发（P0-3）的交界：白名单之外的方法在**路由之前**就被拒。
func TestAIDispatcherRejectsOutsideWhitelist(t *testing.T) {
	dispatch := AIDispatcher(Deps{})
	for _, method := range []string{"project.create", "session.delete", "audit.purge", ""} {
		_, rerr := dispatch(method, nil)
		if rerr == nil {
			t.Fatalf("方法「%s」不在白名单应被拒", method)
		}
		if !strings.Contains(rerr.Message, "白名单") {
			t.Fatalf("拒绝理由要说清是白名单规则，实际: %s", rerr.Message)
		}
	}
}

// **结构性断言**：白名单里只有 tool.invoke —— 将来有人想往里加写入类方法
// （直接改项目 / 删会话这类），这条会先红：加可以，但必须连着实现与论证一起过评审。
func TestPeerWhitelistIsExactlyToolInvoke(t *testing.T) {
	if !aibridge.PeerMethodAllowed("tool.invoke") {
		t.Fatalf("tool.invoke 必须在白名单里（AI 调工具的唯一入口）")
	}
	for _, forbidden := range []string{
		"project.create", "project.delete", "task.cancel", "session.delete",
		"vuln.delete", "llm.chat", "health.ping",
	} {
		if aibridge.PeerMethodAllowed(forbidden) {
			t.Fatalf("「%s」不该在 Python 出站白名单里", forbidden)
		}
	}
}

// ----------------------------------------------------------------------------
// L3 权限降级（设计 §5.10.2，2026-09-27 批）：会话含不可信内容 → 只允许只读工具
// ----------------------------------------------------------------------------

// seedUntrustedSession 建一场"已被外部内容污染"的会话（账本里有 untrusted 行）。
func seedUntrustedSession(t *testing.T, h *harness) string {
	t.Helper()
	ctx := context.Background()
	sess := storage.NewSession("被污染的会话", "")
	if err := h.store.CreateSession(ctx, sess); err != nil {
		t.Fatalf("建会话失败: %v", err)
	}
	ask := storage.NewMessage(sess.ID, storage.AIMessageRoleUser, "帮我看看结果")
	if err := h.store.AppendMessage(ctx, ask); err != nil {
		t.Fatalf("落消息失败: %v", err)
	}
	reply := storage.NewMessage(sess.ID, storage.AIMessageRoleAssistant, "扫描结果：……")
	reply.Untrusted = true // 工具结果回填过上下文 → 回复行带不可信标记（assistant 的既有口径）
	if err := h.store.AppendMessage(ctx, reply); err != nil {
		t.Fatalf("落消息失败: %v", err)
	}
	return sess.ID
}

func TestAIToolInvokeDegradedBlocksHighRisk(t *testing.T) {
	// 账本里有 untrusted 行 → 内置 vulnscan（high：对目标发攻击性探测包）必须被拒，
	// 且拒绝理由要点名降级与工具，原话能被 AI 转述给使用者。
	h := newHarness(t)
	sessID := seedUntrustedSession(t, h)

	dispatch := AIDispatcher(h.deps)
	params, _ := json.Marshal(map[string]any{
		"project_id": "p-无所谓（拦截在建任务之前）",
		"tool":       tools.BuiltinVulnScan,
		"target":     "example.com",
		"session_id": sessID,
	})
	_, rerr := dispatch("tool.invoke", params)
	if rerr == nil {
		t.Fatalf("降级会话调高危工具（vulnscan）必须被拒")
	}
	// 拒绝理由用的是**显示名**（"漏洞扫描（内置）"）—— 人话才能被 AI 原样转述
	if !strings.Contains(rerr.Message, "降级") || !strings.Contains(rerr.Message, "漏洞扫描") {
		t.Fatalf("拒绝理由应点名降级与工具，实际: %q", rerr.Message)
	}
}

func TestAIToolInvokeDegradedStillAllowsReadOnly(t *testing.T) {
	// 同一场被污染的会话：外部 recon 工具（subfinder，登记 kind 白名单内的只读探测）
	// 照常可用 —— L3 限制的是"动手更重"的工具，不是把 AI 的手全绑上。
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	sessID := seedUntrustedSession(t, h)
	pid := newProject(t, conn, "降级但可探测")

	fake := fakeTool(t, "fake-subfinder", "echo www.example.com\n")
	id := registerExternal(t, h, "subfinder", "subfinder", fake)

	dispatch := AIDispatcher(h.deps)
	params, _ := json.Marshal(map[string]any{
		"project_id": pid,
		"tool":       id,
		"target":     "example.com",
		"session_id": sessID,
	})
	raw, rerr := dispatch("tool.invoke", params)
	if rerr != nil {
		t.Fatalf("降级会话调只读外部工具不应被拒: %s", rerr.Message)
	}
	out := raw.(map[string]any)
	if status, _ := out["status"].(string); status != "succeeded" {
		t.Fatalf("只读工具应真跑到 succeeded: %v", out)
	}
}

func TestAIToolInvokeSelfReportedUntrustedBlocksMidRound(t *testing.T) {
	// 轮内空窗的收束：工具结果刚回填进上下文、回复还没落账 —— 库里查不到，
	// 全靠 Python 侧如实上报 untrusted_context。没有这个字段，"扫描结果里藏话
	// → 模型当轮再调危险工具"就是 L3 的漏网之窗。
	h := newHarness(t)
	dispatch := AIDispatcher(h.deps)
	params, _ := json.Marshal(map[string]any{
		"project_id":        "p-无所谓",
		"tool":              tools.BuiltinVulnScan,
		"target":            "example.com",
		"session_id":        "sess-哪怕没有落账行",
		"untrusted_context": true,
	})
	_, rerr := dispatch("tool.invoke", params)
	if rerr == nil || !strings.Contains(rerr.Message, "降级") {
		t.Fatalf("自报不可信上下文必须触发降级拦截，实际: %v", rerr)
	}
}

func TestAIToolInvokeCleanSessionKeepsFullTools(t *testing.T) {
	// 干净会话 + 无自报 → 高危工具**不被降级拦截**（放行到后续正常流程）。
	// 反向对照：证明跨轮判据没有"宁可错杀"到把干净会话也拦了。
	h := newHarness(t)
	ctx := context.Background()
	sess := storage.NewSession("干净会话", "")
	if err := h.store.CreateSession(ctx, sess); err != nil {
		t.Fatalf("建会话失败: %v", err)
	}

	dispatch := AIDispatcher(h.deps)
	params, _ := json.Marshal(map[string]any{
		"project_id": "p-无所谓",
		"tool":       tools.BuiltinVulnScan,
		"target":     "example.com",
		"session_id": sess.ID,
	})
	_, rerr := dispatch("tool.invoke", params)
	if rerr != nil && strings.Contains(rerr.Message, "降级") {
		t.Fatalf("干净会话不应触发降级拦截: %s", rerr.Message)
	}
	// vulnscan 在这里走到建任务之后的流程（库为空等业务结果），拦截判据只看降级
}

// tool.invoke 全参数化（★ 2026-10-26）端到端：AI 带 args 调「内置 httpreq」→
// 白名单核对 → 参数并进任务 config → 真执行器对 httptest 真发请求 →
// 产出带回状态码。反向两条：没登记参数键的工具带 args 拒、白名单外的键点名拒。
func TestAIToolInvokeHTTPArgsEndToEnd(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	pid := newProject(t, conn, "全参数化项目")

	var gotMethod, gotHeader, gotBody string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotMethod = r.Method
		gotHeader = r.Header.Get("X-Token")
		buf, _ := io.ReadAll(r.Body)
		gotBody = string(buf)
		_, _ = w.Write([]byte(`{"ok":true}`))
	}))
	defer srv.Close()

	dispatch := AIDispatcher(h.deps)
	params, _ := json.Marshal(map[string]any{
		"project_id": pid,
		"tool":       tools.BuiltinHTTPRequest,
		"target":     srv.URL + "/api",
		"args": map[string]any{
			"method":  "POST",
			"headers": map[string]any{"X-Token": "abc"},
			"body":    `{"a":1}`,
		},
		"session_id": "sess-http-args",
	})
	raw, rerr := dispatch("tool.invoke", params)
	if rerr != nil {
		t.Fatalf("带 args 的 httpreq 调用被拒: %s", rerr.Message)
	}
	out := raw.(map[string]any)
	if out["status"] != "succeeded" {
		t.Fatalf("任务应真跑到 succeeded，实际 %v", out)
	}
	if gotMethod != "POST" || gotHeader != "abc" || gotBody != `{"a":1}` {
		t.Fatalf("服务器应收到方法/头/体原样，实际 %s %q %q", gotMethod, gotHeader, gotBody)
	}
	// 产出（result_json）带状态码 —— 下游/模型要按它判断
	row, gerr := h.store.GetTask(context.Background(), out["task_id"].(string))
	if gerr != nil {
		t.Fatalf("读回任务失败: %v", gerr)
	}
	if !strings.Contains(row.ResultJSON, `"status_code":200`) {
		t.Fatalf("result_json 应带状态码: %q", row.ResultJSON)
	}
	if !strings.Contains(row.Config, "sess-http-args") {
		t.Fatalf("会话编号仍要留在 config（溯源线不许被参数挤掉）: %q", row.Config)
	}

	// 反向①：白名单为空的工具（端口扫描）带 args → 拒
	bad1, _ := json.Marshal(map[string]any{
		"project_id": pid, "tool": tools.BuiltinPortScan,
		"target": "127.0.0.1", "args": map[string]any{"method": "POST"},
	})
	_, rerr1 := dispatch("tool.invoke", bad1)
	if rerr1 == nil || !strings.Contains(rerr1.Message, "不接受附加参数") {
		t.Fatalf("白名单为空的工具带 args 应被拒，实际: %+v", rerr1)
	}
	// 反向②：白名单外的键点名拒（AI 伪造不了登记表没给的参数）
	bad2, _ := json.Marshal(map[string]any{
		"project_id": pid, "tool": tools.BuiltinHTTPRequest,
		"target": srv.URL, "args": map[string]any{"evil": "1"},
	})
	_, rerr2 := dispatch("tool.invoke", bad2)
	if rerr2 == nil || !strings.Contains(rerr2.Message, "evil") {
		t.Fatalf("白名单外的键应被点名拒绝，实际: %+v", rerr2)
	}
}
