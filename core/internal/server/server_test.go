package server

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"os"
	osexec "os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/metadata"
	grpcstatus "google.golang.org/grpc/status"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/aibridge"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/executionauth"
	"github.com/sagept/sagept/core/internal/executor"
	"github.com/sagept/sagept/core/internal/outbound"
	"github.com/sagept/sagept/core/internal/projectscope"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

const (
	testMigrationsDir = "../../../migrations/sqlite"
	testToken         = "0123456789abcdef0123456789abcdef"
)

// TestMain 拦截"假 AI 子进程"模式：server 的对话链路验收需要一个会说
// aibridge 帧协议的子进程 —— 用测试二进制重执行自身（与 aibridge 包同款手法），
// 模式集只放对话链路需要的那几个。
func TestMain(m *testing.M) {
	if mode := os.Getenv("SAGEPT_SERVER_FAKE_PEER"); mode != "" {
		os.Exit(runFakePeer(mode))
	}
	os.Exit(m.Run())
}

// runFakePeer 扮演 Python 进程的 llm.chat 侧行为（帧协议复用 aibridge 包）。
func runFakePeer(mode string) int {
	if strings.HasPrefix(mode, "p4-vector:") {
		return runFakeP4Vector(strings.TrimPrefix(mode, "p4-vector:"))
	}
	if mode == "p4-knowledge-chat" {
		return runFakeKnowledgeChat()
	}
	switch mode {
	case "draft-ok", "draft-feedback", "draft-bad", "draft-hang":
		return runFakeDraftPeer(mode)
	case "chat-simple":
		// 先答握手（health.ping），再按请求处理对话
		for {
			payload, err := aibridge.ReadFrame(os.Stdin)
			if err != nil {
				return 0
			}
			var probe aibridge.Message
			if json.Unmarshal(payload, &probe) != nil || probe.ID == nil || probe.Method == "" {
				continue
			}
			if probe.Method == "health.ping" {
				ping, _ := json.Marshal(aibridge.PingResult{OK: true, ConfigOK: true,
					DefaultChannel: "fake", Model: "fake-model"})
				out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: ping})
				if aibridge.WriteFrame(os.Stdout, out) != nil {
					return 1
				}
				continue
			}
			if probe.Method != "llm.chat" {
				continue
			}
			msg := probe
			var chatParams struct {
				ExecutionAuth string `json:"execution_auth"`
				ProjectID     string `json:"project_id"`
				SessionID     string `json:"session_id"`
				UserMessageID string `json:"user_message_id"`
			}
			_ = json.Unmarshal(probe.Params, &chatParams)
			if strings.TrimSpace(chatParams.ExecutionAuth) == "" ||
				chatParams.ProjectID != "" || chatParams.SessionID != "" ||
				chatParams.UserMessageID != "" {
				rerr, _ := json.Marshal(aibridge.Message{
					JSONRPC: "2.0", ID: msg.ID,
					Error: &aibridge.RPCError{
						Code:    aibridge.CodeInvalidParams,
						Message: "llm.chat 必须只携带不透明 execution_auth",
					},
				})
				if aibridge.WriteFrame(os.Stdout, rerr) != nil {
					return 1
				}
				return 0
			}
			for _, delta := range []string{"当前项目", "共有 3 个资产。"} {
				params, _ := json.Marshal(map[string]any{"req_id": *msg.ID, "delta": delta})
				notice, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", Method: "llm.chunk", Params: params})
				if aibridge.WriteFrame(os.Stdout, notice) != nil {
					return 1
				}
			}
			result, _ := json.Marshal(map[string]any{
				"text": "当前项目共有 3 个资产。", "finish_reason": "stop", "iterations": 1,
				"untrusted": false, "tool_calls": []any{}, "model": "fake-model",
				"usage": map[string]any{"prompt_tokens": 100, "completion_tokens": 20, "estimated": false},
			})
			out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: msg.ID, Result: result})
			if aibridge.WriteFrame(os.Stdout, out) != nil {
				return 1
			}
			return 0
		}
	case "p3-chat-slow":
		for {
			payload, err := aibridge.ReadFrame(os.Stdin)
			if err != nil {
				return 0
			}
			var probe aibridge.Message
			if json.Unmarshal(payload, &probe) != nil ||
				probe.ID == nil || probe.Method == "" {
				continue
			}
			if probe.Method == "health.ping" {
				ping, _ := json.Marshal(aibridge.PingResult{
					OK: true, ConfigOK: true, DefaultChannel: "fake", Model: "fake-model",
				})
				out, _ := json.Marshal(aibridge.Message{
					JSONRPC: "2.0", ID: probe.ID, Result: ping,
				})
				if aibridge.WriteFrame(os.Stdout, out) != nil {
					return 1
				}
				continue
			}
			if probe.Method != "llm.chat" {
				continue
			}
			var params struct {
				ExecutionAuth string `json:"execution_auth"`
				ProjectID     string `json:"project_id"`
				SessionID     string `json:"session_id"`
				UserMessageID string `json:"user_message_id"`
			}
			_ = json.Unmarshal(probe.Params, &params)
			if strings.TrimSpace(params.ExecutionAuth) == "" ||
				params.ProjectID != "" || params.SessionID != "" ||
				params.UserMessageID != "" {
				rerr, _ := json.Marshal(aibridge.Message{
					JSONRPC: "2.0", ID: probe.ID,
					Error: &aibridge.RPCError{
						Code:    aibridge.CodeInvalidParams,
						Message: "llm.chat 的授权载荷不合法",
					},
				})
				_ = aibridge.WriteFrame(os.Stdout, rerr)
				continue
			}
			notice, _ := json.Marshal(map[string]any{
				"req_id": *probe.ID, "delta": "开始",
			})
			frame, _ := json.Marshal(aibridge.Message{
				JSONRPC: "2.0", Method: "llm.chunk", Params: notice,
			})
			if aibridge.WriteFrame(os.Stdout, frame) != nil {
				return 1
			}
			time.Sleep(250 * time.Millisecond)
			late, _ := json.Marshal(map[string]any{
				"req_id": *probe.ID, "delta": "迟到答案-A",
			})
			frame, _ = json.Marshal(aibridge.Message{
				JSONRPC: "2.0", Method: "llm.chunk", Params: late,
			})
			_ = aibridge.WriteFrame(os.Stdout, frame)
			result, _ := json.Marshal(map[string]any{
				"text": "迟到答案-A", "finish_reason": "stop", "iterations": 1,
				"untrusted": false, "tool_calls": []any{}, "model": "fake-model",
				"usage": map[string]any{
					"prompt_tokens": 1, "completion_tokens": 1, "estimated": false,
				},
			})
			out, _ := json.Marshal(aibridge.Message{
				JSONRPC: "2.0", ID: probe.ID, Result: result,
			})
			_ = aibridge.WriteFrame(os.Stdout, out)
		}
	case "p3-agent-ok", "p3-agent-tool", "p3-agent-slow":
		for {
			payload, err := aibridge.ReadFrame(os.Stdin)
			if err != nil {
				return 0
			}
			var probe aibridge.Message
			if json.Unmarshal(payload, &probe) != nil ||
				probe.ID == nil || probe.Method == "" {
				continue
			}
			if probe.Method == "health.ping" {
				ping, _ := json.Marshal(aibridge.PingResult{
					OK: true, ConfigOK: true, DefaultChannel: "fake", Model: "fake-model",
				})
				out, _ := json.Marshal(aibridge.Message{
					JSONRPC: "2.0", ID: probe.ID, Result: ping,
				})
				if aibridge.WriteFrame(os.Stdout, out) != nil {
					return 1
				}
				continue
			}
			if probe.Method == "agent.cancel" {
				result, _ := json.Marshal(map[string]any{"ok": true, "cancelled": true})
				out, _ := json.Marshal(aibridge.Message{
					JSONRPC: "2.0", ID: probe.ID, Result: result,
				})
				_ = aibridge.WriteFrame(os.Stdout, out)
				continue
			}
			if probe.Method != "agent.run" {
				continue
			}
			var params struct {
				ExecutionAuth string `json:"execution_auth"`
				ProjectID     string `json:"project_id"`
				SessionID     string `json:"session_id"`
				RunID         string `json:"run_id"`
				AgentID       string `json:"agent_id"`
			}
			_ = json.Unmarshal(probe.Params, &params)
			if strings.TrimSpace(params.ExecutionAuth) == "" ||
				params.ProjectID != "" || params.SessionID != "" ||
				params.RunID != "" || params.AgentID != "" {
				rerr, _ := json.Marshal(aibridge.Message{
					JSONRPC: "2.0", ID: probe.ID,
					Error: &aibridge.RPCError{
						Code:    aibridge.CodeInvalidParams,
						Message: "agent.run 必须只携带不透明 execution_auth",
					},
				})
				_ = aibridge.WriteFrame(os.Stdout, rerr)
				continue
			}
			if _, rerr := fakePeerCall(910001, "execution.check",
				map[string]any{"execution_auth": params.ExecutionAuth, "stage": "test"}); rerr != nil {
				rerrJSON, _ := json.Marshal(aibridge.Message{
					JSONRPC: "2.0", ID: probe.ID, Error: rerr,
				})
				_ = aibridge.WriteFrame(os.Stdout, rerrJSON)
				continue
			}
			notify := func(method string, value map[string]any) {
				value["req_id"] = *probe.ID
				raw, _ := json.Marshal(value)
				frame, _ := json.Marshal(aibridge.Message{
					JSONRPC: "2.0", Method: method, Params: raw,
				})
				_ = aibridge.WriteFrame(os.Stdout, frame)
			}
			notify("agent.chunk", map[string]any{"delta": "开始"})
			finalText := "agent-A-ok"
			if mode == "p3-agent-tool" {
				toolResult, rerr := fakePeerCall(910002, "tool.invoke", map[string]any{
					"execution_auth":    params.ExecutionAuth,
					"tool":              "内置 portscan",
					"target":            "127.0.0.1",
					"ports":             []int{1},
					"args":              map[string]any{},
					"tool_call_id":      "tc-p3-1",
					"untrusted_context": false,
				})
				if rerr != nil {
					errJSON, _ := json.Marshal(aibridge.Message{
						JSONRPC: "2.0", ID: probe.ID, Error: rerr,
					})
					_ = aibridge.WriteFrame(os.Stdout, errJSON)
					continue
				}
				var out struct {
					TaskID string `json:"task_id"`
					Status string `json:"status"`
				}
				_ = json.Unmarshal(toolResult, &out)
				notify("tool.call", map[string]any{
					"id": "tc-p3-1", "name": "内置 portscan", "arguments": "{}",
				})
				notify("tool.result", map[string]any{
					"id": "tc-p3-1", "name": "内置 portscan",
					"task_id": out.TaskID, "status": out.Status,
					"summary": "任务完成", "error": "",
				})
				finalText = "agent tool done"
			}
			if mode == "p3-agent-slow" {
				time.Sleep(300 * time.Millisecond)
				notify("agent.chunk", map[string]any{"delta": "迟到-A"})
				finalText = "迟到-A"
			}
			result, _ := json.Marshal(map[string]any{
				"text": finalText, "finish_reason": "stop", "iterations": 1,
				"untrusted": false, "model": "fake-model",
				"usage": map[string]any{
					"prompt_tokens": 1, "completion_tokens": 1, "estimated": false,
				},
			})
			out, _ := json.Marshal(aibridge.Message{
				JSONRPC: "2.0", ID: probe.ID, Result: result,
			})
			_ = aibridge.WriteFrame(os.Stdout, out)
		}
	case "chat-channel":
		// 第九批（对话内换模型）：把请求里的 channel_id **回显成模型名**
		// （echo-<id>，空 = echo-default）—— 核心若没把它带到 Python，
		// 账本与 done 事件里就验不出这个模型名。
		for {
			payload, err := aibridge.ReadFrame(os.Stdin)
			if err != nil {
				return 0
			}
			var probe aibridge.Message
			if json.Unmarshal(payload, &probe) != nil || probe.ID == nil || probe.Method == "" {
				continue
			}
			if probe.Method == "health.ping" {
				ping, _ := json.Marshal(aibridge.PingResult{OK: true, ConfigOK: true,
					DefaultChannel: "fake", Model: "fake-model"})
				out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: ping})
				if aibridge.WriteFrame(os.Stdout, out) != nil {
					return 1
				}
				continue
			}
			if probe.Method != "llm.chat" {
				continue
			}
			var params struct {
				ChannelID string `json:"channel_id"`
			}
			_ = json.Unmarshal(probe.Params, &params)
			model := "echo-default"
			if params.ChannelID != "" {
				model = "echo-" + params.ChannelID
			}
			result, _ := json.Marshal(map[string]any{
				"text": "好的。", "finish_reason": "stop", "iterations": 1,
				"untrusted": false, "tool_calls": []any{}, "model": model,
				"usage": map[string]any{"prompt_tokens": 10, "completion_tokens": 2, "estimated": false},
			})
			out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: result})
			if aibridge.WriteFrame(os.Stdout, out) != nil {
				return 1
			}
			return 0
		}
	case "chat-thinking":
		// 第十一批（思考折叠）：先吐两段思考增量，再吐正文增量；
		// 结果里带 thinking —— 核心若没把 thinking 增量转发成
		// thinking_delta 事件、或没把 thinking 落进账本，这里验得出。
		for {
			payload, err := aibridge.ReadFrame(os.Stdin)
			if err != nil {
				return 0
			}
			var probe aibridge.Message
			if json.Unmarshal(payload, &probe) != nil || probe.ID == nil || probe.Method == "" {
				continue
			}
			if probe.Method == "health.ping" {
				ping, _ := json.Marshal(aibridge.PingResult{OK: true, ConfigOK: true,
					DefaultChannel: "fake", Model: "fake-model"})
				out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: ping})
				if aibridge.WriteFrame(os.Stdout, out) != nil {
					return 1
				}
				continue
			}
			if probe.Method != "llm.chat" {
				continue
			}
			msg := probe
			for _, delta := range []string{"先查资产清单……", "再数一遍……"} {
				params, _ := json.Marshal(map[string]any{"req_id": *msg.ID, "delta": delta})
				notice, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", Method: "llm.thinking", Params: params})
				if aibridge.WriteFrame(os.Stdout, notice) != nil {
					return 1
				}
			}
			params, _ := json.Marshal(map[string]any{"req_id": *msg.ID, "delta": "当前项目共有 3 个资产。"})
			notice, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", Method: "llm.chunk", Params: params})
			if aibridge.WriteFrame(os.Stdout, notice) != nil {
				return 1
			}
			result, _ := json.Marshal(map[string]any{
				"text": "当前项目共有 3 个资产。", "finish_reason": "stop", "iterations": 1,
				"untrusted": false, "tool_calls": []any{}, "model": "fake-model",
				"thinking": "先查资产清单……再数一遍……",
				"usage": map[string]any{"prompt_tokens": 100, "completion_tokens": 20,
					"estimated": false},
			})
			out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: msg.ID, Result: result})
			if aibridge.WriteFrame(os.Stdout, out) != nil {
				return 1
			}
			return 0
		}
	case "chat-tools":
		// 2026-09-28（AI 动手链路）：把请求里的 tools **回显成回复正文**
		// （`tools=<别名列表>`）—— 核心若没把能力清单带上桥，
		// 账本与流里就验不出任何工具；清单里混进 destructive 也验得出。
		for {
			payload, err := aibridge.ReadFrame(os.Stdin)
			if err != nil {
				return 0
			}
			var probe aibridge.Message
			if json.Unmarshal(payload, &probe) != nil || probe.ID == nil || probe.Method == "" {
				continue
			}
			if probe.Method == "health.ping" {
				ping, _ := json.Marshal(aibridge.PingResult{OK: true, ConfigOK: true,
					DefaultChannel: "fake", Model: "fake-model"})
				out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: ping})
				if aibridge.WriteFrame(os.Stdout, out) != nil {
					return 1
				}
				continue
			}
			if probe.Method != "llm.chat" {
				continue
			}
			msg := probe
			var params struct {
				Tools []struct {
					Alias     string `json:"alias"`
					RiskLevel string `json:"risk_level"`
				} `json:"tools"`
			}
			_ = json.Unmarshal(probe.Params, &params)
			aliases := make([]string, 0, len(params.Tools))
			for _, tl := range params.Tools {
				aliases = append(aliases, tl.Alias+":"+tl.RiskLevel)
			}
			text := "tools=" + strings.Join(aliases, ",")
			chunk, _ := json.Marshal(map[string]any{"req_id": *msg.ID, "delta": text})
			notice, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", Method: "llm.chunk", Params: chunk})
			if aibridge.WriteFrame(os.Stdout, notice) != nil {
				return 1
			}
			result, _ := json.Marshal(map[string]any{
				"text": text, "finish_reason": "stop", "iterations": 1,
				"untrusted": false, "tool_calls": []any{}, "model": "fake-model",
				"usage": map[string]any{"prompt_tokens": 10, "completion_tokens": 2, "estimated": false},
			})
			out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: msg.ID, Result: result})
			if aibridge.WriteFrame(os.Stdout, out) != nil {
				return 1
			}
			return 0
		}
	case "agent-done":
		// 智能体批（2026-09-28）：扮演一次"跑完"的 agent.run ——
		// 把请求里的 goal / tools **回显进正文**（核心没把目标或能力清单带上桥就验不出）；
		// 途中发一对 tool.call / tool.result 通知（轨迹增量落库与事件转发的判据），
		// 结果 finish_reason=stop → 运行应落「已完成」。
		for {
			payload, err := aibridge.ReadFrame(os.Stdin)
			if err != nil {
				return 0
			}
			var probe aibridge.Message
			if json.Unmarshal(payload, &probe) != nil || probe.ID == nil || probe.Method == "" {
				continue
			}
			if probe.Method == "health.ping" {
				ping, _ := json.Marshal(aibridge.PingResult{OK: true, ConfigOK: true,
					DefaultChannel: "fake", Model: "fake-model"})
				out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: ping})
				if aibridge.WriteFrame(os.Stdout, out) != nil {
					return 1
				}
				continue
			}
			if probe.Method != "agent.run" {
				continue
			}
			msg := probe
			var params struct {
				Goal  string `json:"goal"`
				Tools []struct {
					Alias string `json:"alias"`
				} `json:"tools"`
			}
			_ = json.Unmarshal(probe.Params, &params)
			aliases := make([]string, 0, len(params.Tools))
			for _, tl := range params.Tools {
				aliases = append(aliases, tl.Alias)
			}
			text := "goal=" + params.Goal + "|tools=" + strings.Join(aliases, ",")
			for _, delta := range []string{"先看清单……", text} {
				p, _ := json.Marshal(map[string]any{"req_id": *msg.ID, "delta": delta})
				notice, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", Method: "agent.chunk", Params: p})
				if aibridge.WriteFrame(os.Stdout, notice) != nil {
					return 1
				}
			}
			call, _ := json.Marshal(map[string]any{"req_id": *msg.ID, "id": "call-1",
				"name": "port_scan", "arguments": `{"target":"example.com"}`})
			notice, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", Method: "tool.call", Params: call})
			if aibridge.WriteFrame(os.Stdout, notice) != nil {
				return 1
			}
			res, _ := json.Marshal(map[string]any{"req_id": *msg.ID, "id": "call-1",
				"name": "port_scan", "task_id": "task-fake-1", "status": "succeeded",
				"summary": "发现 2 个开放端口"})
			notice, _ = json.Marshal(aibridge.Message{JSONRPC: "2.0", Method: "tool.result", Params: res})
			if aibridge.WriteFrame(os.Stdout, notice) != nil {
				return 1
			}
			result, _ := json.Marshal(map[string]any{
				"text": text, "finish_reason": "stop", "iterations": 2,
				"untrusted": true, "tool_calls": []any{}, "model": "fake-model",
				"usage": map[string]any{"prompt_tokens": 40, "completion_tokens": 12,
					"estimated": false},
			})
			out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: msg.ID, Result: result})
			if aibridge.WriteFrame(os.Stdout, out) != nil {
				return 1
			}
			return 0
		}
	case "agent-limit":
		// 智能体批（P0-2 触顶确认 + 续跑）：第一次 agent.run 迭代触顶
		// （finish_reason=iteration_limit）；第二次（续跑）把收到的 history
		// **回显进正文** —— 核心若没把"已发生的轨迹"回放给模型，这里验不出。
		handled := 0
		for {
			payload, err := aibridge.ReadFrame(os.Stdin)
			if err != nil {
				return 0
			}
			var probe aibridge.Message
			if json.Unmarshal(payload, &probe) != nil || probe.ID == nil || probe.Method == "" {
				continue
			}
			if probe.Method == "health.ping" {
				ping, _ := json.Marshal(aibridge.PingResult{OK: true, ConfigOK: true,
					DefaultChannel: "fake", Model: "fake-model"})
				out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: ping})
				if aibridge.WriteFrame(os.Stdout, out) != nil {
					return 1
				}
				continue
			}
			if probe.Method != "agent.run" {
				continue
			}
			handled++
			if handled == 1 {
				result, _ := json.Marshal(map[string]any{
					"text": "还没动手就到了上限。", "finish_reason": "iteration_limit",
					"iterations": 1, "untrusted": false, "tool_calls": []any{},
					"model": "fake-model",
					"usage": map[string]any{"prompt_tokens": 5, "completion_tokens": 1,
						"estimated": false},
				})
				out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: result})
				if aibridge.WriteFrame(os.Stdout, out) != nil {
					return 1
				}
				continue // 不退出：等续跑的第二次 agent.run
			}
			var params struct {
				History []struct {
					Role    string `json:"role"`
					Content string `json:"content"`
				} `json:"history"`
			}
			_ = json.Unmarshal(probe.Params, &params)
			replay := ""
			for _, h := range params.History {
				if strings.Contains(h.Content, "已发生的步骤") {
					replay = "replay=ok"
				}
			}
			if replay == "" {
				replay = "replay=MISSING"
			}
			result, _ := json.Marshal(map[string]any{
				"text": replay, "finish_reason": "stop", "iterations": 2,
				"untrusted": false, "tool_calls": []any{}, "model": "fake-model",
				"usage": map[string]any{"prompt_tokens": 8, "completion_tokens": 2,
					"estimated": false},
			})
			out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: result})
			if aibridge.WriteFrame(os.Stdout, out) != nil {
				return 1
			}
			return 0
		}
	case "agent-slow":
		// 智能体批（中止）：agent.run 收到后**先不收尾**，等 agent.cancel 到达
		// 才回两笔（cancel 的响应 + run 的 aborted 结果）——
		// 中止链路（AbortAgent 落结论 → 通知 Python 停）整条都被走到。
		for {
			payload, err := aibridge.ReadFrame(os.Stdin)
			if err != nil {
				return 0
			}
			var probe aibridge.Message
			if json.Unmarshal(payload, &probe) != nil || probe.ID == nil || probe.Method == "" {
				continue
			}
			if probe.Method == "health.ping" {
				ping, _ := json.Marshal(aibridge.PingResult{OK: true, ConfigOK: true,
					DefaultChannel: "fake", Model: "fake-model"})
				out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: ping})
				if aibridge.WriteFrame(os.Stdout, out) != nil {
					return 1
				}
				continue
			}
			if probe.Method != "agent.run" {
				continue
			}
			runMsg := probe
			for {
				next, err := aibridge.ReadFrame(os.Stdin)
				if err != nil {
					return 0
				}
				var cancelMsg aibridge.Message
				if json.Unmarshal(next, &cancelMsg) != nil || cancelMsg.Method != "agent.cancel" {
					continue
				}
				cancelRes, _ := json.Marshal(map[string]any{"ok": true, "cancelled": true})
				out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: cancelMsg.ID, Result: cancelRes})
				if aibridge.WriteFrame(os.Stdout, out) != nil {
					return 1
				}
				break
			}
			result, _ := json.Marshal(map[string]any{
				"text": "", "finish_reason": "aborted", "iterations": 1,
				"untrusted": false, "tool_calls": []any{}, "model": "fake-model",
				"usage": map[string]any{"prompt_tokens": 3, "completion_tokens": 0,
					"estimated": false},
			})
			out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: runMsg.ID, Result: result})
			if aibridge.WriteFrame(os.Stdout, out) != nil {
				return 1
			}
			return 0
		}
	case "agent-tool-limit":
		// 二批 P0-2：第一次 agent.run 以 tool_call_limit 收尾（工具触顶 →
		// 核心应落 waiting_confirmation）；两次都把收到的 limits **回显进正文**
		// —— max_tool_calls / tool_calls_used / 抬升后的值必须真的到达循环
		// （T1 的"配置不生效"暗病就是这张回显表验出来的）。
		handled := 0
		for {
			payload, err := aibridge.ReadFrame(os.Stdin)
			if err != nil {
				return 0
			}
			var probe aibridge.Message
			if json.Unmarshal(payload, &probe) != nil || probe.ID == nil || probe.Method == "" {
				continue
			}
			if probe.Method == "health.ping" {
				ping, _ := json.Marshal(aibridge.PingResult{OK: true, ConfigOK: true,
					DefaultChannel: "fake", Model: "fake-model"})
				out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: ping})
				if aibridge.WriteFrame(os.Stdout, out) != nil {
					return 1
				}
				continue
			}
			if probe.Method != "agent.run" {
				continue
			}
			handled++
			var params struct {
				Limits struct {
					MaxIterations  int `json:"max_iterations"`
					MaxToolCalls   int `json:"max_tool_calls"`
					ToolCallsUsed  int `json:"tool_calls_used"`
					IterationsUsed int `json:"iterations_used"`
				} `json:"limits"`
				History []struct {
					Content string `json:"content"`
				} `json:"history"`
			}
			_ = json.Unmarshal(probe.Params, &params)
			replay := "replay=MISSING"
			for _, h := range params.History {
				if strings.Contains(h.Content, "已发生的步骤") {
					replay = "replay=ok"
				}
			}
			text := fmt.Sprintf("tools=%d used=%d iter=%d iterused=%d %s",
				params.Limits.MaxToolCalls, params.Limits.ToolCallsUsed,
				params.Limits.MaxIterations, params.Limits.IterationsUsed, replay)
			finish := "tool_call_limit"
			if handled > 1 {
				finish = "stop"
			}
			result, _ := json.Marshal(map[string]any{
				"text": text, "finish_reason": finish,
				"iterations": params.Limits.IterationsUsed + 1, "untrusted": false,
				"tool_calls": []any{}, "model": "fake-model",
				"usage": map[string]any{"prompt_tokens": 5, "completion_tokens": 1,
					"estimated": false},
			})
			out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: result})
			if aibridge.WriteFrame(os.Stdout, out) != nil {
				return 1
			}
			continue // 不退出：等续跑的第二次 agent.run
		}
	case "agent-step-failed":
		// 二批 P0-1：先发两条 agent.retry 心跳（重试留痕的判据：核心要转界面
		// 事件 + 落审计 agent_step_retried），再以 step_failed 收尾并带 error
		// —— 核心应落 waiting_confirmation（不许静默 failed，红线①），
		// run.Error 带原因（轨迹页可见）。
		for {
			payload, err := aibridge.ReadFrame(os.Stdin)
			if err != nil {
				return 0
			}
			var probe aibridge.Message
			if json.Unmarshal(payload, &probe) != nil || probe.ID == nil || probe.Method == "" {
				continue
			}
			if probe.Method == "health.ping" {
				ping, _ := json.Marshal(aibridge.PingResult{OK: true, ConfigOK: true,
					DefaultChannel: "fake", Model: "fake-model"})
				out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: ping})
				if aibridge.WriteFrame(os.Stdout, out) != nil {
					return 1
				}
				continue
			}
			if probe.Method != "agent.run" {
				continue
			}
			for attempt := 1; attempt <= 2; attempt++ {
				p, _ := json.Marshal(map[string]any{"req_id": *probe.ID, "step": 1,
					"attempt": attempt, "max": 3,
					"error": fmt.Sprintf("第 %d 次尝试失败：假对端注入的瞬时失败", attempt)})
				notice, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0",
					Method: "agent.retry", Params: p})
				if aibridge.WriteFrame(os.Stdout, notice) != nil {
					return 1
				}
			}
			result, _ := json.Marshal(map[string]any{
				"text": "", "finish_reason": "step_failed", "iterations": 0,
				"untrusted": false, "tool_calls": []any{}, "model": "fake-model",
				"error": "第 1 步模型调用连续 4 次失败：假对端注入的瞬时失败",
				"usage": map[string]any{"prompt_tokens": 4, "completion_tokens": 0,
					"estimated": false},
			})
			out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: result})
			if aibridge.WriteFrame(os.Stdout, out) != nil {
				return 1
			}
			return 0
		}
	case "agent-hang":
		// 二批 P0-3 整跑超时：agent.run 收到后**长睡不回** —— 核心的 runCtx
		// deadline 到点必须把这次运行收成 failed/timeout（"运行不会永远挂在
		// 运行中"的运行时兜底；启动时的 FailStaleAgentRuns 管不了本进程
		// 还活着的挂死）。
		for {
			payload, err := aibridge.ReadFrame(os.Stdin)
			if err != nil {
				return 0
			}
			var probe aibridge.Message
			if json.Unmarshal(payload, &probe) != nil || probe.ID == nil || probe.Method == "" {
				continue
			}
			if probe.Method == "health.ping" {
				ping, _ := json.Marshal(aibridge.PingResult{OK: true, ConfigOK: true,
					DefaultChannel: "fake", Model: "fake-model"})
				out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: ping})
				if aibridge.WriteFrame(os.Stdout, out) != nil {
					return 1
				}
				continue
			}
			if probe.Method != "agent.run" {
				continue
			}
			time.Sleep(60 * time.Second)
			return 0
		}
	case "rag-scoped":
		// 混合检索项目隔离：Core 应把 allowed_doc_ids 传来；假 AI 故意多返回
		// 一条 forbidden 文档，Core 必须在能力结果中再次过滤掉。
		for {
			payload, err := aibridge.ReadFrame(os.Stdin)
			if err != nil {
				return 0
			}
			var probe aibridge.Message
			if json.Unmarshal(payload, &probe) != nil || probe.ID == nil || probe.Method == "" {
				continue
			}
			if probe.Method == "health.ping" {
				ping, _ := json.Marshal(aibridge.PingResult{OK: true, ConfigOK: true,
					DefaultChannel: "fake", Model: "fake-model"})
				out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: ping})
				if aibridge.WriteFrame(os.Stdout, out) != nil {
					return 1
				}
				continue
			}
			if probe.Method != "rag.search" {
				continue
			}
			var p struct {
				AllowedDocIDs []string `json:"allowed_doc_ids"`
			}
			_ = json.Unmarshal(probe.Params, &p)
			allowedID := "allowed-doc"
			if len(p.AllowedDocIDs) > 0 {
				allowedID = p.AllowedDocIDs[0]
			}
			result, _ := json.Marshal(map[string]any{
				"semantic_used": true,
				"semantic_note": "",
				"total_hits":    1,
				"hits": []any{
					map[string]any{
						"chunk_id": "allowed:0", "doc_id": allowedID,
						"doc_title": "允许文档", "collection": "user_notes",
						"chunk_index": 0, "text": "允许范围内的本机资料",
						"source_type": "file", "source_id": "", "meta": "{}",
					},
					map[string]any{
						"chunk_id": "forbidden:0", "doc_id": "forbidden-doc",
						"doc_title": "不应泄露的文档", "collection": "user_notes",
						"chunk_index": 0, "text": "其他项目私有资料",
						"source_type": "file", "source_id": "", "meta": "{}",
					},
				},
			})
			out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: result})
			if aibridge.WriteFrame(os.Stdout, out) != nil {
				return 1
			}
			return 0
		}
	case "die-immediately":
		return 3
	}
	return 2
}

// runFakeP4Vector serves the P4 core→AI vector protocol for tests. The mode
// suffix is a JSON file path the test writes with the real/forged chunk IDs.
func runFakeP4Vector(configPath string) int {
	for {
		payload, err := aibridge.ReadFrame(os.Stdin)
		if err != nil {
			return 0
		}
		var probe aibridge.Message
		if json.Unmarshal(payload, &probe) != nil || probe.ID == nil || probe.Method == "" {
			continue
		}
		write := func(result any) bool {
			raw, _ := json.Marshal(result)
			out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: raw})
			return aibridge.WriteFrame(os.Stdout, out) == nil
		}
		switch probe.Method {
		case "health.ping":
			if !write(map[string]any{"ok": true, "config_ok": true, "default_channel": "fake", "model": "fake-model"}) {
				return 1
			}
		case "vector.scope_search":
			var cfg struct {
				RealChunk   string `json:"real_chunk"`
				RealDoc     string `json:"real_doc"`
				ForgedChunk string `json:"forged_chunk"`
				ForgedDoc   string `json:"forged_doc"`
			}
			rawCfg, _ := os.ReadFile(configPath)
			_ = json.Unmarshal(rawCfg, &cfg)
			candidates := []map[string]any{}
			if cfg.RealChunk != "" {
				candidates = append(candidates, map[string]any{
					"chunk_id": cfg.RealChunk, "doc_id": cfg.RealDoc, "distance": 0.05})
			}
			if cfg.ForgedChunk != "" {
				candidates = append(candidates, map[string]any{
					"chunk_id": cfg.ForgedChunk, "doc_id": cfg.ForgedDoc, "distance": 0.01})
			}
			if !write(map[string]any{"semantic_used": true, "semantic_note": "", "candidates": candidates}) {
				return 1
			}
		case "vector.scope_index":
			var params struct {
				Docs []struct {
					DocID  string `json:"doc_id"`
					Chunks []any  `json:"chunks"`
				} `json:"docs"`
			}
			_ = json.Unmarshal(probe.Params, &params)
			results := []map[string]any{}
			for _, d := range params.Docs {
				results = append(results, map[string]any{"doc_id": d.DocID, "chunk_count": len(d.Chunks)})
			}
			if !write(map[string]any{"ok": true, "model_id": "fake-p4-model", "dim": 8,
				"results": results, "failed": []any{}}) {
				return 1
			}
		case "vector.scope_reconcile":
			if !write(map[string]any{"removed": 1, "detail": "已清理 1 条孤儿向量"}) {
				return 1
			}
		case "vector.status":
			if !write(map[string]any{"available": false, "state": "missing",
				"dim": 0, "model_id": "", "note": "测试替身无本地模型"}) {
				return 1
			}
		default:
			// ignore other calls
		}
	}
}

func runFakeKnowledgeChat() int {
	for {
		payload, err := aibridge.ReadFrame(os.Stdin)
		if err != nil {
			return 0
		}
		var probe aibridge.Message
		if json.Unmarshal(payload, &probe) != nil || probe.ID == nil || probe.Method == "" {
			continue
		}
		write := func(result any) bool {
			raw, _ := json.Marshal(result)
			out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: raw})
			return aibridge.WriteFrame(os.Stdout, out) == nil
		}
		switch probe.Method {
		case "health.ping":
			if !write(map[string]any{"ok": true, "config_ok": true, "default_channel": "fake", "model": "fake-model"}) {
				return 1
			}
		case "llm.chat":
			var params struct {
				ExecutionAuth string `json:"execution_auth"`
			}
			_ = json.Unmarshal(probe.Params, &params)
			result, rerr := fakePeerCall(920001, "capability.invoke", map[string]any{
				"execution_auth": params.ExecutionAuth,
				"capability_id": "knowledge.search",
				"arguments": map[string]any{"query": "ALPHA_SENTINEL", "top_k": 5},
			})
			if rerr != nil {
				errJSON, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Error: rerr})
				_ = aibridge.WriteFrame(os.Stdout, errJSON)
				continue
			}
			var inv map[string]any
			_ = json.Unmarshal(result, &inv)
			data, _ := inv["data"].(map[string]any)
			toolCalls := []map[string]any{{
				"id": "tc-k1", "name": "knowledge_search", "arguments": "{}",
				"status": "succeeded", "capability_id": "knowledge.search", "data": data,
			}}
			if !write(map[string]any{
				"text": "基于允许知识回答", "finish_reason": "stop", "iterations": 1,
				"untrusted": false, "tool_calls": toolCalls, "model": "fake-model",
				"usage": map[string]any{"prompt_tokens": 1, "completion_tokens": 1, "estimated": false},
			}) {
				return 1
			}
		default:
			// ignore
		}
	}
}

func fakePeerCall(
	id int64, method string, params any,
) (json.RawMessage, *aibridge.RPCError) {
	raw, _ := json.Marshal(params)
	frame, _ := json.Marshal(aibridge.Message{
		JSONRPC: "2.0", ID: &id, Method: method, Params: raw,
	})
	if err := aibridge.WriteFrame(os.Stdout, frame); err != nil {
		return nil, &aibridge.RPCError{Code: aibridge.CodeInternalError, Message: err.Error()}
	}
	for {
		payload, err := aibridge.ReadFrame(os.Stdin)
		if err != nil {
			return nil, &aibridge.RPCError{Code: aibridge.CodeInternalError, Message: err.Error()}
		}
		var msg aibridge.Message
		if json.Unmarshal(payload, &msg) != nil {
			continue
		}
		if msg.Method == "" && msg.ID != nil && *msg.ID == id {
			return msg.Result, msg.Error
		}
	}
}

type harness struct {
	srv     *Server
	deps    Deps
	store   *storage.Store
	auditLg *audit.Log
	bus     *event.Bus
	addr    string
}

func newHarness(t *testing.T) *harness {
	return newHarnessOpt(t, "")
}

// newHarnessOpt 的 fakePeerMode 非空时：给核心接上一个**假 AI 子进程**
// （重执行测试二进制自身）。对话链路的编排 / 账本 / 审计照全是真的。
func newHarnessOpt(t *testing.T, fakePeerMode string) *harness {
	return newHarnessOptions(t, fakePeerMode, 0)
}

func newHarnessAutoRetry(t *testing.T, limit int) *harness {
	return newHarnessOptions(t, "", limit)
}

func newHarnessOptions(t *testing.T, fakePeerMode string, autoRetryLimit int) *harness {
	return newHarnessWithLease(t, fakePeerMode, autoRetryLimit, 0)
}

func newHarnessWithLease(
	t *testing.T, fakePeerMode string, autoRetryLimit int, scopeLease time.Duration,
) *harness {
	t.Helper()
	root := t.TempDir()
	ctx := context.Background()

	store, err := storage.Open(filepath.Join(root, "database", "sagept.db"), storage.Options{})
	if err != nil {
		t.Fatalf("打开业务库失败: %v", err)
	}
	t.Cleanup(func() { _ = store.Close() })
	if _, err := storage.Migrate(ctx, store, testMigrationsDir); err != nil {
		t.Fatalf("业务库迁移失败: %v", err)
	}

	key := make([]byte, 32)
	for i := range key {
		key[i] = 0x2a
	}
	// 密钥照生产形态落到 runtime/audit.key（main.go 用 LoadOrCreateKey 从这
	// 里拿；备份包也要带它 —— 2026-10-25 起 server 层的备份/恢复测试依赖
	// 这个文件真实存在）。
	if err := os.MkdirAll(filepath.Join(root, "runtime"), 0o700); err != nil {
		t.Fatalf("建 runtime 目录失败: %v", err)
	}
	if err := os.WriteFile(filepath.Join(root, "runtime", "audit.key"), key, 0o600); err != nil {
		t.Fatalf("落测试审计密钥失败: %v", err)
	}
	auditLg, err := audit.Open(ctx, audit.Options{
		Path:          filepath.Join(root, "audit", "audit.db"),
		Key:           key,
		MigrationsDir: testMigrationsDir,
	})
	if err != nil {
		t.Fatalf("打开审计链失败: %v", err)
	}
	t.Cleanup(func() { _ = auditLg.Close() })

	bus := event.NewBus()
	bus.Start()
	t.Cleanup(bus.Stop)

	// 执行器第一批（2026-09-19）：与 main.go 同样的接线 ——
	// 出站拨号经 Proxy 的任务授权集（DialChecked），评审搜 net.Dial 应只出现在 outbound 包。
	var aiSup *aibridge.Supervisor

	proxy := outbound.New()
	retryPlanner := NewTaskRetryPlanner(store, autoRetryLimit)
	authGuard := NewAuthorizationGuard(store, auditLg, bus)
	exec := executor.New(executor.Deps{
		Store:              store,
		Audit:              auditLg,
		Bus:                bus,
		Proxy:              proxy,
		RetryPlanner:       retryPlanner,
		AuthorizationGuard: authGuard,
	})

	deps := Deps{
		Cfg: Config{
			ListenAddr: "127.0.0.1:0",
			Token:      testToken,
			DataRoot:   root,
			Version:    "test",
			ScopeLease: scopeLease,
		},
		Store:          store,
		Audit:          auditLg,
		Bus:            bus,
		Executor:       exec,
		AutoRetryLimit: autoRetryLimit,
		AIBridge:       aiSup,
		StartedAt:      time.Now().UTC(),
		// 报告批次（2026-10-01）：与 main.go 同一条接线 —— 报告的 HMAC
		// 签名复用审计链密钥。**不传 = 用空密钥签名**（不崩，但签名没意义），
		// 所以这里必须与生产接线保持一致。
		AuditKey: key,
		Scopes:   projectscope.NewManager(scopeLease),
	}
	deps.ExecAuth = executionauth.NewManager(deps.Scopes, store, 0)
	deps.McpBindings = executionauth.NewMcpBindingManager(deps.Scopes, store)
	deps.AgentRuns = NewAgentRunRegistry()
	deps.WorkflowRuns = NewWorkflowRunRegistry()
	if fakePeerMode != "" {
		aiSup = aibridge.NewSupervisor(aibridge.Config{
			PythonBin:       "unused",
			Dispatch:        AIDispatcher(deps),
			DispatchContext: AIDispatcherContext(deps),
		})
		aiSup.SetCmdFactory(func() *osexec.Cmd {
			cmd := osexec.Command(os.Args[0])
			cmd.Env = append(os.Environ(), "SAGEPT_SERVER_FAKE_PEER="+fakePeerMode)
			return cmd
		})
		deps.AIBridge = aiSup
		aiSup.Start()
		t.Cleanup(aiSup.Stop)
	}
	srv, err := New(deps)
	if err != nil {
		t.Fatalf("构造服务端失败: %v", err)
	}
	if err := srv.Start(); err != nil {
		t.Fatalf("启动失败: %v", err)
	}
	t.Cleanup(srv.Stop)

	h := &harness{srv: srv, deps: deps, store: store, auditLg: auditLg, bus: bus, addr: srv.Addr()}
	registerTestHarness(h)
	t.Cleanup(func() { unregisterTestHarness(h) })
	return h
}

// newProject 建项目后为测试脚手架直接写入一条宽松授权基线；需要验证
// “无授权基线被拒绝”的测试请直接用 ProjectService.CreateProject 建项目。
func newProject(t *testing.T, conn *grpc.ClientConn, name string) string {
	t.Helper()
	ctx := context.Background()
	created, err := pb.NewProjectServiceClient(conn).CreateProject(ctx,
		&pb.CreateProjectRequest{Name: name})
	if err != nil {
		t.Fatalf("建项目失败: %v", err)
	}
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("建项目返回错误 [%s] %s", code, created.GetStatus().GetMessage())
	}
	projectID := created.GetProject().GetId()
	resetTestDialProject(conn, projectID)
	if raw, ok := testHarnesses.Load(conn.Target()); ok {
		seedTestAuthorizationBaseline(t, raw.(*harness), projectID, nil)
	}
	return projectID
}

type testScopeState struct {
	mu       sync.Mutex
	conn     *grpc.ClientConn
	windowID string
	scopeID  string
	project  string
	addr     string
}

var testDialStates sync.Map // *grpc.ClientConn -> *testScopeState

type testAutoScopeBypass struct{}

func resetTestDialProject(conn *grpc.ClientConn, projectID string) {
	if value, ok := testDialStates.Load(conn); ok {
		state := value.(*testScopeState)
		state.mu.Lock()
		state.project = projectID
		state.scopeID = ""
		state.mu.Unlock()
	}
}

func scopeTestConn(ctx context.Context, state *testScopeState, method string, req any) context.Context {
	class, ok := projectscope.ClassifyMethod(method)
	if !ok || class != projectscope.ClassProject {
		return ctx
	}
	target := ""
	if request, ok := req.(interface{ GetProjectId() string }); ok {
		target = strings.TrimSpace(request.GetProjectId())
	}
	state.mu.Lock()
	currentProject := state.project
	forgedMismatch := state.scopeID != "" && target != "" &&
		currentProject != "" && target != currentProject
	if target == "" {
		target = currentProject
	}
	state.mu.Unlock()
	if target == "" && !forgedMismatch {
		rawCtx := context.WithValue(ctx, testAutoScopeBypass{}, true)
		createReq := &pb.CreateProjectRequest{Name: "测试自动项目"}
		createResp := &pb.CreateProjectResponse{}
		if err := state.conn.Invoke(
			rawCtx, "/core.v1.ProjectService/CreateProject", createReq, createResp,
		); err == nil && createResp.GetStatus().GetCode() == "" {
			target = createResp.GetProject().GetId()
		}
	}
	state.mu.Lock()
	currentProject = state.project
	if target == "" {
		state.mu.Unlock()
		return ctx
	}
	scopeID := state.scopeID
	needOpen := !forgedMismatch && (scopeID == "" || currentProject != target)
	state.mu.Unlock()
	if needOpen {
		rawCtx := context.WithValue(ctx, testAutoScopeBypass{}, true)
		openReq := &pb.OpenProjectScopeRequest{ProjectId: target, WindowId: state.windowID}
		resp := &pb.OpenProjectScopeResponse{}
		if err := state.conn.Invoke(
			rawCtx, "/core.v1.ProjectService/OpenProjectScope", openReq, resp,
		); err != nil {
			return ctx
		}
		state.mu.Lock()
		state.project = target
		if resp.GetStatus().GetCode() == "" {
			state.scopeID = resp.GetScope().GetScopeId()
			scopeID = state.scopeID
		} else {
			state.scopeID = ""
			scopeID = ""
		}
		state.mu.Unlock()
	}
	if scopeID == "" {
		return ctx
	}
	return metadata.AppendToOutgoingContext(
		ctx,
		projectscope.ScopeHeader, scopeID,
		projectscope.WindowHeader, state.windowID,
	)
}

// dialWithTokenRaw creates a token-only client. Isolation tests use this helper
// so every scope must be opened, renewed and closed explicitly.
func dialWithTokenRaw(t *testing.T, addr string) *grpc.ClientConn {
	t.Helper()
	inject := func(ctx context.Context) context.Context {
		return metadata.AppendToOutgoingContext(ctx, TokenHeader, testToken)
	}
	conn, err := grpc.NewClient(addr,
		grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithChainUnaryInterceptor(func(ctx context.Context, method string, req, reply any,
			cc *grpc.ClientConn, invoker grpc.UnaryInvoker, opts ...grpc.CallOption) error {
			return invoker(inject(ctx), method, req, reply, cc, opts...)
		}),
		grpc.WithChainStreamInterceptor(func(ctx context.Context, desc *grpc.StreamDesc, cc *grpc.ClientConn,
			method string, streamer grpc.Streamer, opts ...grpc.CallOption) (grpc.ClientStream, error) {
			return streamer(inject(ctx), desc, cc, method, opts...)
		}),
	)
	if err != nil {
		t.Fatalf("建连接失败: %v", err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	return conn
}

// dialWithToken keeps legacy behavior tests focused while still running every
// project RPC through a real core-issued scope. New isolation tests must use
// dialWithTokenRaw and provide scope metadata explicitly.
func dialWithToken(t *testing.T, addr string) *grpc.ClientConn {
	t.Helper()
	state := &testScopeState{addr: addr}
	conn, err := grpc.NewClient(addr,
		grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithChainUnaryInterceptor(func(ctx context.Context, method string, req, reply any,
			cc *grpc.ClientConn, invoker grpc.UnaryInvoker, opts ...grpc.CallOption) error {
			ctx = metadata.AppendToOutgoingContext(ctx, TokenHeader, testToken)
			if ctx.Value(testAutoScopeBypass{}) == nil {
				ctx = scopeTestConn(ctx, state, method, req)
			}
			return invoker(ctx, method, req, reply, cc, opts...)
		}),
		grpc.WithChainStreamInterceptor(func(ctx context.Context, desc *grpc.StreamDesc, cc *grpc.ClientConn,
			method string, streamer grpc.Streamer, opts ...grpc.CallOption) (grpc.ClientStream, error) {
			ctx = metadata.AppendToOutgoingContext(ctx, TokenHeader, testToken)
			ctx = scopeTestConn(ctx, state, method, nil)
			return streamer(ctx, desc, cc, method, opts...)
		}),
	)
	if err != nil {
		t.Fatalf("建连接失败: %v", err)
	}
	state.conn = conn
	state.windowID = fmt.Sprintf("test-window-%p", conn)
	testDialStates.Store(conn, state)
	t.Cleanup(func() {
		testDialStates.Delete(conn)
		_ = conn.Close()
	})
	return conn
}

// ---------------------------------------------------------------- 竖切最短路

// 这是 P0-1 那条最窄完整路径的端到端验证：
// 界面发起 → 落库 → 回读 → 审计链留下可校验的记录。（授权范围模块已整体删除，
// 原「门禁放行 → 范围一并落库」一环随之移除，这里只验证建项目主链路。）
func TestVerticalSliceCreateProject(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	client := pb.NewProjectServiceClient(conn)

	created, err := client.CreateProject(ctx, &pb.CreateProjectRequest{
		Name:        "示例项目",
		Description: "端到端验证",
		RoeLevel:    "standard",
	})
	if err != nil {
		t.Fatalf("创建项目 RPC 失败: %v", err)
	}
	if created.GetStatus().GetCode() != "" {
		t.Fatalf("创建项目应成功，实际错误码 %s：%s", created.GetStatus().GetCode(), created.GetStatus().GetMessage())
	}
	if created.GetProject().GetId() == "" {
		t.Fatal("应返回项目 id")
	}

	// 回读：列表里必须能看到它（这一步才证明"真的落库了"）
	list, err := client.ListProjects(ctx, &pb.ListProjectsRequest{})
	if err != nil {
		t.Fatalf("列表 RPC 失败: %v", err)
	}
	if list.GetStatus().GetCode() != "" {
		t.Fatalf("列表应成功，实际 %s", list.GetStatus().GetCode())
	}
	if len(list.GetProjects()) != 1 || list.GetProjects()[0].GetId() != created.GetProject().GetId() {
		t.Fatalf("列表应含刚建的项目，实际 %+v", list.GetProjects())
	}
	if list.GetPage().GetTotal() != 1 {
		t.Fatalf("总数应为 1，实际 %d", list.GetPage().GetTotal())
	}

	// 审计链上必须留下可校验的记录：intent + committed（二级链）
	verify, verr := h.auditLg.VerifyChain(ctx, 1)
	if verr != nil {
		t.Fatalf("校验审计链失败: %v", verr)
	}
	if verify.State != audit.StateValid {
		t.Fatalf("审计链应完整，实际 %s（%s）", verify.State, verify.Detail)
	}
	if verify.Checked < 2 {
		t.Fatalf("建项目应至少留下 intent + audit_committed 两条审计记录，实际 %d 条", verify.Checked)
	}

	// 审计库里不得留下未收尾的 intent
	var pending int
	if err := h.auditLg.DB().QueryRowContext(ctx,
		`SELECT COUNT(*) FROM audit_log WHERE status = 'intent'`).Scan(&pending); err != nil {
		t.Fatalf("读审计库失败: %v", err)
	}
	if pending != 0 {
		t.Fatalf("创建完成后不应残留 intent，实际 %d 条", pending)
	}
}

func TestCreateProjectRejectsEmptyName(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	res, err := pb.NewProjectServiceClient(conn).CreateProject(context.Background(),
		&pb.CreateProjectRequest{Name: "  "})
	if err != nil {
		t.Fatalf("RPC 不应报协议错误: %v", err)
	}
	if res.GetStatus().GetCode() != "INVALID_ARGUMENT" {
		t.Fatalf("空名称应返回 INVALID_ARGUMENT，实际 %s", res.GetStatus().GetCode())
	}
}

// ---------------------------------------------------------------- 鉴权

func TestMissingTokenIsRejected(t *testing.T) {
	h := newHarness(t)
	conn, err := grpc.NewClient(h.addr, grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()

	_, err = pb.NewProjectServiceClient(conn).ListProjects(context.Background(), &pb.ListProjectsRequest{})
	if err == nil {
		t.Fatal("不带握手令牌的调用必须被拒绝")
	}
	if grpcstatus.Code(err) != codes.Unauthenticated {
		t.Fatalf("应返回 Unauthenticated，实际 %v", grpcstatus.Code(err))
	}
}

func TestWrongTokenIsRejected(t *testing.T) {
	h := newHarness(t)
	conn, err := grpc.NewClient(h.addr, grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithChainUnaryInterceptor(func(ctx context.Context, method string, req, reply any,
			cc *grpc.ClientConn, invoker grpc.UnaryInvoker, opts ...grpc.CallOption) error {
			return invoker(metadata.AppendToOutgoingContext(ctx, TokenHeader, "wrong"), method, req, reply, cc, opts...)
		}))
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()

	_, err = pb.NewProjectServiceClient(conn).ListProjects(context.Background(), &pb.ListProjectsRequest{})
	if grpcstatus.Code(err) != codes.Unauthenticated {
		t.Fatalf("错误令牌应返回 Unauthenticated，实际 %v", err)
	}
}

// ---------------------------------------------------------------- 健康检查与未落地能力

func TestHealthCheckReportsAuditState(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	res, err := pb.NewSystemServiceClient(conn).HealthCheck(context.Background(), &pb.HealthCheckRequest{})
	if err != nil {
		t.Fatal(err)
	}
	if res.GetAuditChainState() != string(audit.StateValid) {
		t.Fatalf("空库的审计链应判定为 VALID，实际 %s", res.GetAuditChainState())
	}
	if res.GetVersion() != "test" {
		t.Fatalf("版本应为 test，实际 %s", res.GetVersion())
	}

	// 构建指纹必须随健康检查上报且非空（GUI 拿它与磁盘二进制比对，
	// 分辨"跑着的进程"和"磁盘上的程序"—— 见 buildinfo 包注释）。
	if res.GetBuildFingerprint() == "" {
		t.Fatal("健康检查必须带上非空的 build_fingerprint —— 缺了 GUI 就会把新核心误判成旧编译")
	}
	if len(res.GetBuildFingerprint()) != 64 {
		t.Fatalf("构建指纹应为 64 位 SHA-256 十六进制，实际 %q", res.GetBuildFingerprint())
	}

	// 出站代理尚未接入 → 必须如实报"不健康/未接入"，不能报绿
	var sawOutboundNote bool
	for _, c := range res.GetComponents() {
		if c.GetName() == "outbound" && !c.GetHealthy() {
			sawOutboundNote = true
		}
	}
	if !sawOutboundNote {
		t.Fatal("出站代理未接入时必须如实上报为不健康 —— 不许假装功能可用")
	}
}

// 仍未落地的能力必须如实报"未实现"，不许假装成功。
func TestStillUnimplementedRPCsAreHonest(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	sys := pb.NewSystemServiceClient(conn)

	reload, err := sys.ReloadConfig(ctx, &pb.ReloadConfigRequest{})
	if err != nil {
		t.Fatal(err)
	}
	if reload.GetStatus().GetCode() != "NOT_IMPLEMENTED" {
		t.Fatalf("配置热加载未落地时应返回 NOT_IMPLEMENTED，实际 %s", reload.GetStatus().GetCode())
	}

	// ⚠️ BackupData / RestoreData 已于 2026-10-25 接真（backup_restore.go），
	//    它们的断言挪去了 backup_restore_test.go —— 这里只留仍未落地的。
}

// ---------------------------------------------------------------- 任务中心

// 归档的项目不能再挂任务 —— 检查在核心这一份实现里，不依赖界面藏不藏下拉项。
// （授权范围门禁已删除，这里不再验证"无范围/越界"拦截，只保留归档拦截语义。）
func TestCreateTaskRefusedForArchivedProject(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	pid := newProject(t, conn, "待归档项目")

	// 目标合法、范围齐备 —— 唯独项目已归档，也必须拒。
	if _, err := pb.NewProjectServiceClient(conn).ArchiveProject(ctx,
		&pb.ArchiveProjectRequest{Id: pid}); err != nil {
		t.Fatal(err)
	}
	res, err := pb.NewTaskServiceClient(conn).CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "port_scan", Tool: "内置 portscan",
		Target: "10.1.2.3", Ports: []int32{80}, Source: "ui",
	})
	if err == nil || res.GetTask() != nil {
		t.Fatalf("已归档项目不得创建任务，实际 %v %+v", err, res)
	}
	requireGRPCReason(t, err, status.CodeProjectScopeRequired)
}

// 竖切第二段：建任务 → 列表能看到 → 状态如实为"等待中" → 审计链留痕。
func TestTaskLifecycleEndToEnd(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	newProject(t, conn, "任务项目")
	tc := pb.NewTaskServiceClient(conn)

	created, err := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "port_scan", Tool: "内置 portscan",
		Target: "10.1.2.3", Ports: []int32{80, 443}, Source: "ui",
	})
	if err != nil {
		t.Fatal(err)
	}
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("建任务应成功，实际 [%s] %s", code, created.GetStatus().GetMessage())
	}
	// 执行器尚未落地 → 必须停在"等待中"，不能假装在跑
	if got := created.GetTask().GetStatus(); got != "pending" {
		t.Fatalf("没有执行器时任务应停在 pending，实际 %s", got)
	}

	list, err := tc.ListTasks(ctx, &pb.ListTasksRequest{})
	if err != nil {
		t.Fatal(err)
	}
	if list.GetPage().GetTotal() != 1 || len(list.GetTasks()) != 1 {
		t.Fatalf("列表应含 1 条任务，实际 total=%d len=%d",
			list.GetPage().GetTotal(), len(list.GetTasks()))
	}

	got, err := tc.GetTask(ctx, &pb.GetTaskRequest{Id: created.GetTask().GetId()})
	if err != nil {
		t.Fatal(err)
	}
	if got.GetTask().GetTool() != "内置 portscan" || got.GetTask().GetTarget() != "10.1.2.3" {
		t.Fatalf("回读内容不符：%+v", got.GetTask())
	}
	if len(got.GetTask().GetPorts()) != 2 {
		t.Fatalf("端口应一并落库，实际 %v", got.GetTask().GetPorts())
	}

	verify, _ := h.auditLg.VerifyChain(ctx, 1)
	if verify.State != audit.StateValid {
		t.Fatalf("审计链应完整，实际 %s（%s）", verify.State, verify.Detail)
	}
}

// 取消等待中的任务：唯一在没有执行器时也能真实生效的控制动作。
// 取消之后再次取消必须被状态机拒绝 —— 按钮亮灭是界面的事，
// 最终裁决只在核心这一份实现里。
func TestCancelPendingTaskThenRejectReCancel(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	newProject(t, conn, "取消项目")
	tc := pb.NewTaskServiceClient(conn)

	created, err := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "port_scan", Tool: "内置 portscan",
		Target: "10.1.2.3", Ports: []int32{80}, Source: "ui",
	})
	if err != nil {
		t.Fatal(err)
	}
	tid := created.GetTask().GetId()

	cancelled, err := tc.CancelTask(ctx, &pb.TaskControlRequest{Id: tid})
	if err != nil {
		t.Fatal(err)
	}
	if code := cancelled.GetStatus().GetCode(); code != "" {
		t.Fatalf("取消等待中的任务应成功，实际 [%s] %s",
			code, cancelled.GetStatus().GetMessage())
	}
	if got := cancelled.GetTask().GetStatus(); got != "cancelled" {
		t.Fatalf("取消后状态应为 cancelled，实际 %s", got)
	}

	again, err := tc.CancelTask(ctx, &pb.TaskControlRequest{Id: tid})
	if err != nil {
		t.Fatal(err)
	}
	if again.GetStatus().GetCode() != "INVALID_ARGUMENT" {
		t.Fatalf("重复取消应被状态机拒绝，实际 %s", again.GetStatus().GetCode())
	}
	if !strings.Contains(again.GetStatus().GetMessage(), "可用操作") {
		t.Fatalf("拒绝说明应列出可用操作，实际 %q", again.GetStatus().GetMessage())
	}

	// 取消也是业务写入：审计链必须仍然完整
	verify, _ := h.auditLg.VerifyChain(ctx, 1)
	if verify.State != audit.StateValid {
		t.Fatalf("审计链应完整，实际 %s（%s）", verify.State, verify.Detail)
	}
}

// 工具注册表（P0-1 定案）：未登记的工具在建任务时直接拒绝（fail-closed）。
// 登记一个连实现都没有的工具，等于在审批链上开一个空转的洞。
func TestUnknownToolIsRefused(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	newProject(t, conn, "未登记工具项目")

	res, err := pb.NewTaskServiceClient(conn).CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "port_scan",
		Tool:   "nmap", // 未登记的工具（故意不进注册表）
		Target: "127.0.0.1", Ports: []int32{80}, Source: "ui",
	})
	if err != nil {
		t.Fatal(err)
	}
	if res.GetStatus().GetCode() != "INVALID_ARGUMENT" {
		t.Fatalf("未登记工具应被拒绝，实际 [%s] %s",
			res.GetStatus().GetCode(), res.GetStatus().GetMessage())
	}
}

// waitTaskStatus 轮询等待任务进入期望状态（执行器是异步的，最多等 5 秒）。
func waitTaskStatus(t *testing.T, h *harness, id, want string) storage.TaskRow {
	t.Helper()
	return waitTaskStatusWithin(t, h, id, want, 5*time.Second)
}

// waitTaskStatusWithin 同上，时限可调 —— 全端口扫描 65535 个端口，5 秒可能不够。
func waitTaskStatusWithin(t *testing.T, h *harness, id, want string, within time.Duration) storage.TaskRow {
	t.Helper()
	deadline := time.Now().Add(within)
	for time.Now().Before(deadline) {
		row, err := h.store.GetTask(context.Background(), id)
		if err != nil {
			t.Fatal(err)
		}
		if row.Status == want {
			return row
		}
		time.Sleep(50 * time.Millisecond)
	}
	t.Fatalf("任务 %s 未在 %s 内进入 %s", id, within, want)
	return storage.TaskRow{}
}

// 执行器第一批端到端：手动开始 → 真扫回环端口 → 结果与日志落库 → 状态收尾。
// 只对 127.0.0.1 发包，且只拨任务授权的端口（出站授权集）。
func TestStartTaskExecutesPortScan(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	// 起两个本地端口：一个有人听（应判开放），一个没人听（应判关闭）
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	openPort := int(ln.Addr().(*net.TCPAddr).Port)
	closedPort := openPort + 1
	for closedPort == openPort || portInUse(closedPort) {
		closedPort++
	}

	pid := newProject(t, conn, "执行项目")
	created, err := pb.NewTaskServiceClient(conn).CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "port_scan", Tool: "内置 portscan",
		Target: "127.0.0.1", Ports: []int32{int32(openPort), int32(closedPort)},
		Source: "ui",
	})
	if err != nil {
		t.Fatal(err)
	}
	tid := created.GetTask().GetId()

	started, err := pb.NewTaskServiceClient(conn).StartTask(ctx, &pb.StartTaskRequest{Id: tid})
	if err != nil {
		t.Fatal(err)
	}
	if code := started.GetStatus().GetCode(); code != "" {
		t.Fatalf("开始执行应成功，实际 [%s] %s", code, started.GetStatus().GetMessage())
	}
	if got := started.GetTask().GetStatus(); got != "running" {
		t.Fatalf("开始后应立即是 running，实际 %s", got)
	}

	row := waitTaskStatus(t, h, tid, "succeeded")
	if row.Progress != 100 {
		t.Fatalf("完成后进度应为 100，实际 %d", row.Progress)
	}
	if !strings.Contains(row.ResultSummary, "开放 1") {
		t.Fatalf("结果摘要应含「开放 1」，实际 %q", row.ResultSummary)
	}

	results, rerr := h.store.ListScanResults(ctx, tid)
	if rerr != nil {
		t.Fatal(rerr)
	}
	if len(results) != 2 {
		t.Fatalf("应有 2 条探测记录，实际 %d", len(results))
	}
	states := map[int]string{}
	for _, r := range results {
		states[r.Port] = r.State
	}
	if states[openPort] != "open" {
		t.Fatalf("监听中的端口应判 open，实际 %q", states[openPort])
	}
	if states[closedPort] != "closed" {
		t.Fatalf("无人监听的端口应判 closed，实际 %q", states[closedPort])
	}

	logs, lerr := h.store.ListTaskLogs(ctx, tid)
	if lerr != nil {
		t.Fatal(lerr)
	}
	if len(logs) < 3 {
		t.Fatalf("执行日志应有开始/明细/收尾多行，实际 %d 行", len(logs))
	}

	// 资产入库第一批：扫描收尾自动沉淀资产（关闭的口不进资产）
	assets, _, aerr := h.store.ListAssets(ctx, storage.AssetFilter{ProjectID: pid})
	if aerr != nil {
		t.Fatal(aerr)
	}
	// ★ 2026-10-26「关系链补根」批：扫 IP 的端口会顺带把该 IP 建进台账
	// （否则「IP → 端口」这条边永远连不上）→ 1 条变 2 条：IP 根节点 + 端口。
	if len(assets) != 2 {
		t.Fatalf("应沉淀 2 条资产（IP 根节点 + 开放的口），实际 %d 条", len(assets))
	}
	// 取那条**端口**资产（顺序不保证，按类型找）
	var a storage.AssetRow
	for _, x := range assets {
		if x.Type == "端口" {
			a = x
		}
	}
	if a.Host != "127.0.0.1" || a.Port != openPort || a.State != "open" {
		t.Fatalf("资产应为 127.0.0.1:%d open，实际 %s:%d %s", openPort, a.Host, a.Port, a.State)
	}
	if a.Type != "端口" || a.Name != fmt.Sprintf("127.0.0.1:%d", openPort) {
		t.Fatalf("资产类型/名称不对：%q %q", a.Type, a.Name)
	}
	if a.SourceTaskID != tid || a.FirstSeenAt == "" || a.LastSeenAt == "" {
		t.Fatalf("来源任务/首次发现/最近确认缺失：%q %q %q", a.SourceTaskID, a.FirstSeenAt, a.LastSeenAt)
	}

	// 执行的全部业务写入都在审计链上
	verify, _ := h.auditLg.VerifyChain(ctx, 1)
	if verify.State != audit.StateValid {
		t.Fatalf("审计链应完整，实际 %s（%s）", verify.State, verify.Detail)
	}
}

// 重扫去重（P0-3 定案）：重新执行产生新任务，但同一「项目+IP+端口」仍是
// 一条资产；关门之后再扫，已有记录标「不活跃」，不删除也不新增。
func TestTaskRerunUpdatesAssetWithoutDuplicates(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	tc := pb.NewTaskServiceClient(conn)

	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	openPort := int(ln.Addr().(*net.TCPAddr).Port)
	pid := newProject(t, conn, "重扫去重项目")
	created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "port_scan", Tool: "内置 portscan",
		Target: "127.0.0.1", Ports: []int32{int32(openPort)}, Source: "ui",
	})
	tid := created.GetTask().GetId()

	runToDone := func(t *testing.T, id string) {
		t.Helper()
		if res, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: id}); err != nil ||
			res.GetStatus().GetCode() != "" {
			t.Fatalf("开始执行失败: %v %s", err, res.GetStatus().GetMessage())
		}
		waitTaskStatus(t, h, id, "succeeded")
	}
	runToDone(t, tid)

	// assetsOf 取**端口那条**资产。
	//
	// ★ 2026-10-26「关系链补根」批：扫 IP 的端口会顺带把该 IP 建进台账
	// （否则「IP → 端口」这条边永远连不上）→ 台账里是 2 条：IP 根节点 + 端口。
	// 这条用例证的是"重扫不让端口资产堆重复"，所以按类型取端口那条；
	// 顺带把"仍然是 2 条（没堆出第三个 IP）"一起钉住。
	assetsOf := func() storage.AssetRow {
		t.Helper()
		rows, _, aerr := h.store.ListAssets(ctx, storage.AssetFilter{ProjectID: pid})
		if aerr != nil {
			t.Fatal(aerr)
		}
		if len(rows) != 2 {
			t.Fatalf("重扫后应仍只有 2 条资产（IP 根节点 + 端口），实际 %d 条", len(rows))
		}
		for _, x := range rows {
			if x.Type == "端口" {
				return x
			}
		}
		t.Fatalf("台账里没有端口资产：%+v", rows)
		return storage.AssetRow{}
	}

	// 重新执行（派生新任务，走与新建相同的门禁路径）→ 资产去重、来源任务刷新
	retry, err := tc.RetryTask(ctx, &pb.RetryTaskRequest{Id: tid, ReExecute: true})
	if err != nil || retry.GetStatus().GetCode() != "" {
		t.Fatalf("重新执行失败: %v %s", err, retry.GetStatus().GetMessage())
	}
	derived := retry.GetTask().GetId()
	runToDone(t, derived)
	// ★ 2026-10-26「关系链补根」批：现在台账里有 IP 根节点 + 端口两条，
	// 这条用例证的是**端口那条**被刷新（重扫不该堆重复），所以按类型取。
	portAsset := assetsOf()
	if portAsset.State != "open" || portAsset.SourceTaskID != derived {
		t.Fatalf("重扫后资产应刷新来源任务且保持活跃，实际 %s / %q",
			portAsset.State, portAsset.SourceTaskID)
	}
	if portAsset.FirstSeenAt == "" {
		t.Fatal("first_seen 不应被重扫清空")
	}

	// 关门之后再扫：标「不活跃」，仍是同一条（不删除、不新增）
	ln.Close()
	retry2, err := tc.RetryTask(ctx, &pb.RetryTaskRequest{Id: derived, ReExecute: true})
	if err != nil || retry2.GetStatus().GetCode() != "" {
		t.Fatalf("关门后重新执行失败: %v %s", err, retry2.GetStatus().GetMessage())
	}
	runToDone(t, retry2.GetTask().GetId())
	if a := assetsOf(); a.State != "closed" {
		t.Fatalf("关门重扫后资产应标「不活跃」（closed），实际 %s", a.State)
	}

	verify, _ := h.auditLg.VerifyChain(ctx, 1)
	if verify.State != audit.StateValid {
		t.Fatalf("审计链应完整，实际 %s（%s）", verify.State, verify.Detail)
	}
}

// 已归档的项目不许再发起执行（与"归档后不能新建任务"同一条语义）。
func TestStartTaskRefusedForArchivedProject(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	pc := pb.NewProjectServiceClient(conn)
	pid := newProject(t, conn, "归档执行项目")

	created, _ := pb.NewTaskServiceClient(conn).CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "port_scan", Tool: "内置 portscan",
		Target: "127.0.0.1", Ports: []int32{80}, Source: "ui",
	})
	if _, err := pc.ArchiveProject(ctx, &pb.ArchiveProjectRequest{Id: pid}); err != nil {
		t.Fatal(err)
	}

	res, err := pb.NewTaskServiceClient(conn).StartTask(ctx, &pb.StartTaskRequest{
		Id: created.GetTask().GetId(),
	})
	if err == nil || res.GetTask() != nil {
		t.Fatalf("归档项目不得执行，实际 %v %+v", err, res)
	}
	requireGRPCReason(t, err, status.CodeProjectScopeClosed)
}

// 同一个任务不能开始两次（状态机单点裁决）。
func TestStartTaskTwiceIsRefused(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	newProject(t, conn, "重复执行项目")
	tc := pb.NewTaskServiceClient(conn)

	created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "port_scan", Tool: "内置 portscan",
		Target: "127.0.0.1", Ports: []int32{80}, Source: "ui",
	})
	tid := created.GetTask().GetId()

	if _, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: tid}); err != nil {
		t.Fatal(err)
	}
	waitTaskStatus(t, h, tid, "succeeded")

	res, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: tid})
	if err != nil {
		t.Fatal(err)
	}
	if res.GetStatus().GetCode() != "INVALID_ARGUMENT" {
		t.Fatalf("对已完成任务再次开始应被状态机拒绝，实际 %s", res.GetStatus().GetCode())
	}
}

// portInUse 探测本地端口是否已被占用（测试里挑"没人听"的端口用）。
func portInUse(port int) bool {
	ln, err := net.Listen("tcp", net.JoinHostPort("127.0.0.1", strconv.Itoa(port)))
	if err != nil {
		return true
	}
	_ = ln.Close()
	return false
}

// 幂等键：同一次提交重发，应拿回同一个任务，而不是多出一条。
func TestTaskIdempotencyByKey(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	newProject(t, conn, "幂等项目")
	tc := pb.NewTaskServiceClient(conn)

	req := &pb.CreateTaskRequest{
		Type: "port_scan", Tool: "内置 portscan",
		Target: "10.1.2.3", Source: "ui", IdemKey: "submit-once-001",
	}
	first, err := tc.CreateTask(ctx, req)
	if err != nil {
		t.Fatal(err)
	}
	second, err := tc.CreateTask(ctx, req)
	if err != nil {
		t.Fatal(err)
	}
	if first.GetTask().GetId() != second.GetTask().GetId() {
		t.Fatalf("同一幂等键应返回同一个任务：%s vs %s",
			first.GetTask().GetId(), second.GetTask().GetId())
	}

	list, _ := tc.ListTasks(ctx, &pb.ListTasksRequest{})
	if list.GetPage().GetTotal() != 1 {
		t.Fatalf("幂等提交不应产生第二条任务，实际 %d 条", list.GetPage().GetTotal())
	}
}

// 控制动作必须由真实状态决定（设计方案 §5.9）。
func TestTaskControlFollowsStateMachine(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	newProject(t, conn, "控制项目")
	tc := pb.NewTaskServiceClient(conn)

	created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "port_scan", Tool: "内置 portscan",
		Target: "10.1.2.3", Source: "ui",
	})
	id := created.GetTask().GetId()

	// 「暂停」已撤（★ 2026-10-25 任务调度与控制批）：proto rpc 不存在，
	// 状态机的运行中也只剩「取消」—— 这里钉住 rpc 真没了（防回流）。
	// （原有"等待中取消应告知可用操作"的断言保留在下方取消腿。）

	// 取消应当成功
	cancelled, err := tc.CancelTask(ctx, &pb.TaskControlRequest{Id: id})
	if err != nil {
		t.Fatal(err)
	}
	if code := cancelled.GetStatus().GetCode(); code != "" {
		t.Fatalf("取消应成功，实际 [%s] %s", code, cancelled.GetStatus().GetMessage())
	}
	if cancelled.GetTask().GetStatus() != "cancelled" {
		t.Fatalf("取消后状态应为 cancelled，实际 %s", cancelled.GetTask().GetStatus())
	}
	if cancelled.GetTask().GetFinishedAt() == "" {
		t.Fatal("终态任务应记录结束时间")
	}

	// 已取消的任务不能再取消
	again, err := tc.CancelTask(ctx, &pb.TaskControlRequest{Id: id})
	if err != nil {
		t.Fatal(err)
	}
	if again.GetStatus().GetCode() != "INVALID_ARGUMENT" {
		t.Fatalf("重复取消应被拒，实际 %s", again.GetStatus().GetCode())
	}
}

// 重试 = 派生新任务，且派生任务要重新过门禁。
func TestTaskRetryDerivesNewTask(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	newProject(t, conn, "重试项目")
	tc := pb.NewTaskServiceClient(conn)

	created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "port_scan", Tool: "内置 portscan", Target: "10.1.2.3", Source: "ui",
	})
	origin := created.GetTask().GetId()

	// 等待中的任务不支持重试（设计方案只给「取消」）
	tooEarly, _ := tc.RetryTask(ctx, &pb.RetryTaskRequest{Id: origin})
	if tooEarly.GetStatus().GetCode() != "INVALID_ARGUMENT" {
		t.Fatalf("等待中的任务不应允许重试，实际 %s", tooEarly.GetStatus().GetCode())
	}

	// 先取消，再重试
	_, _ = tc.CancelTask(ctx, &pb.TaskControlRequest{Id: origin})
	retried, err := tc.RetryTask(ctx, &pb.RetryTaskRequest{Id: origin})
	if err != nil {
		t.Fatal(err)
	}
	if code := retried.GetStatus().GetCode(); code != "" {
		t.Fatalf("取消后重试应成功，实际 [%s] %s", code, retried.GetStatus().GetMessage())
	}
	if retried.GetTask().GetRetryOf() != origin {
		t.Fatalf("派生任务应记录 retry_of = 原任务，实际 %q", retried.GetTask().GetRetryOf())
	}
	if retried.GetTask().GetId() == origin {
		t.Fatal("重试必须产生新任务，不能复用原任务")
	}

	// 原任务状态不变
	got, _ := tc.GetTask(ctx, &pb.GetTaskRequest{Id: origin})
	if got.GetTask().GetStatus() != "cancelled" {
		t.Fatalf("原任务状态不应被改动，实际 %s", got.GetTask().GetStatus())
	}
}

// ---------------------------------------------------------------- 仪表盘

// 补了 tasks 表之后，任务统计必须是**真查出来的数**。
func TestDashboardTaskStatsAreReal(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	newProject(t, conn, "统计项目")

	// P5：跨项目业务总览/趋势已从公开契约移除，直接调用不再存在处理函数。
	var removed pb.GetProjectStatsRequest
	if err := conn.Invoke(ctx, "/core.v1.DashboardService/GetGlobalStats",
		&pb.GetProjectStatsRequest{}, &removed); grpcstatus.Code(err) != codes.Unimplemented {
		t.Fatalf("GetGlobalStats 应已从公开契约移除，实际 %v", err)
	}
	if err := conn.Invoke(ctx, "/core.v1.DashboardService/GetDashboardTrend",
		&pb.GetProjectStatsRequest{}, &removed); grpcstatus.Code(err) != codes.Unimplemented {
		t.Fatalf("GetDashboardTrend 应已从公开契约移除，实际 %v", err)
	}

	tc := pb.NewTaskServiceClient(conn)
	for i := 0; i < 3; i++ {
		_, err := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: "port_scan", Tool: "内置 portscan", Target: "10.1.2.3", Source: "ui",
		})
		if err != nil {
			t.Fatal(err)
		}
	}

	ps, err := pb.NewDashboardServiceClient(conn).GetProjectStats(ctx, &pb.GetProjectStatsRequest{})
	if err != nil {
		t.Fatal(err)
	}
	if ps.GetTasks().GetTotal() != 3 {
		t.Fatalf("项目内任务数应为 3，实际 %d", ps.GetTasks().GetTotal())
	}
	if ps.GetTasks().GetPending() != 3 || ps.GetTasks().GetRunning() != 0 {
		t.Fatalf("项目任务状态统计应真实: %+v", ps.GetTasks())
	}
}

// ---------------------------------------------------------------- 事件推送

func TestSubscribeReceivesProjectCreated(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	projectID := newProject(t, conn, "事件订阅项目")

	stream, err := pb.NewEventServiceClient(conn).SubscribeEvents(ctx, &pb.SubscribeEventsRequest{})
	if err != nil {
		t.Fatal(err)
	}
	got := make(chan *pb.Event, 4)
	go func() {
		for {
			e, err := stream.Recv()
			if err != nil {
				return
			}
			got <- e
		}
	}()

	// 给订阅一点时间建立
	time.Sleep(200 * time.Millisecond)

	h.bus.Publish(event.Event{
		Type: "task_created", Source: "core", Actor: audit.ActorUser,
		ProjectID: projectID, Payload: `{}`,
	})

	deadline := time.After(3 * time.Second)
	for {
		select {
		case e := <-got:
			if e.GetType() == "task_created" && e.GetProjectId() == projectID {
				return // 通过
			}
		case <-deadline:
			t.Fatal("订阅者应收到当前项目的 task_created 事件")
		}
	}
}

// runFakeDraftPeer 扮演 AI 侧的 workflow.draft（P2-⑥ 单测用）。
//
// 三种行为：
//   - draft-ok：永远回一张合法最小图（开始 → 工具 → 结束）；
//   - draft-feedback：请求**没带 issues** 时回一张坏图（工具没登记），
//     带了 issues 就回好图 —— 核心若没把校验问题喂回来，第二次还是坏的；
//   - draft-bad：永远回坏图 —— 两轮后核心应当**如实**交最后一轮 + 报告。
func runFakeDraftPeer(behavior string) int {
	goodDef := map[string]any{"nodes": []any{
		map[string]any{"id": "n1", "type": "start", "title": "开始", "config": map[string]any{}},
		map[string]any{"id": "n2", "type": "tool", "title": "扫描",
			"config": map[string]any{"tool": "内置 portscan"}},
		map[string]any{"id": "n3", "type": "end", "title": "结束", "config": map[string]any{}},
	}, "edges": []any{[]any{"n1", "n2"}, []any{"n2", "n3"}}}
	badDef := map[string]any{"nodes": []any{
		map[string]any{"id": "n1", "type": "start", "title": "开始", "config": map[string]any{}},
		map[string]any{"id": "n2", "type": "tool", "title": "扫描",
			"config": map[string]any{"tool": "不存在的工具"}},
	}, "edges": []any{[]any{"n1", "n2"}}}
	for {
		payload, err := aibridge.ReadFrame(os.Stdin)
		if err != nil {
			return 0
		}
		var probe aibridge.Message
		if json.Unmarshal(payload, &probe) != nil || probe.ID == nil || probe.Method == "" {
			continue
		}
		if probe.Method == "health.ping" {
			ping, _ := json.Marshal(aibridge.PingResult{OK: true, ConfigOK: true,
				DefaultChannel: "fake", Model: "fake-model"})
			out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: ping})
			if aibridge.WriteFrame(os.Stdout, out) != nil {
				return 1
			}
			continue
		}
		if probe.Method != "workflow.draft" {
			continue
		}
		if behavior == "draft-hang" {
			// P3 取消/超时传播：请求方必须发 cancel 帧停手；这里故意不回结果，
			// 直到专线关闭或下一条请求到来。
			for {
				if _, err := aibridge.ReadFrame(os.Stdin); err != nil {
					return 0
				}
			}
		}
		var params struct {
			Issues []string `json:"issues"`
		}
		_ = json.Unmarshal(probe.Params, &params)
		useGood := behavior == "draft-ok" ||
			(behavior == "draft-feedback" && len(params.Issues) > 0)
		def := badDef
		name := "坏草稿"
		if useGood {
			def = goodDef
			name = "端口扫描流程"
		}
		result, _ := json.Marshal(map[string]any{
			"name": name, "notes": "假设目标来自运行入参", "definition": def,
		})
		out, _ := json.Marshal(aibridge.Message{JSONRPC: "2.0", ID: probe.ID, Result: result})
		if aibridge.WriteFrame(os.Stdout, out) != nil {
			return 1
		}
	}
}
