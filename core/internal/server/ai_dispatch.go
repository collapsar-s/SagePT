package server

import (
	"context"
	"encoding/json"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/sagept/sagept/core/internal/aibridge"
	"github.com/sagept/sagept/core/internal/aichat"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/task"
	"github.com/sagept/sagept/core/internal/tools"
)

// AIDispatcher 是 Python → Go 方向请求的**唯一入口**。
//
// 接线关系（main.go）：监督者把对端请求交给这里，这里**先过白名单闸门**
// （`aibridge.PeerMethodAllowed` —— 白名单的唯一出处），再路由到实现。
// 两步缺一不可：
//
//   - 不过闸门直接路由 = 闸门形同虚设（§8.2 铁律 3 会静默失效）；
//   - 只过闸门不路由 = 白名单里的方法调不通。
//
// 返回的 *aibridge.RPCError 会原样跨线回到 Python 侧。
//
// 闭包里持有一个**会话工具调用计数器**（三级刹车的第三级，设计 §5.4：
// 单会话累计 20 次）：核心进程活着就管得住每一次 tool.invoke，超过即拒。
// 计数在内存里 —— 核心重启归零，这是如实的行为（重启后审计链还在，账不丢）。
func AIDispatcher(deps Deps) func(string, json.RawMessage) (any, *aibridge.RPCError) {
	// 预算表由 main.go 装填进 Deps（与智能体服务共享同一张 —— SetSessionLimit
	// 的登记才对分发器生效）；Deps 没带（部分单测直调）就自造一张，行为不变。
	budget := deps.ToolBudget
	if budget == nil {
		budget = NewAIToolBudget()
	}
	return func(method string, params json.RawMessage) (any, *aibridge.RPCError) {
		if !aibridge.PeerMethodAllowed(method) {
			return nil, aibridge.RejectPeerMethod(method)
		}
		switch method {
		case "tool.invoke":
			return aiToolInvoke(deps, budget, params)
		case "knowledge.search":
			return aiKnowledgeSearch(deps, params)
		case "knowledge.chunks":
			return aiKnowledgeChunks(deps, params)
		case "knowledge.vector_report":
			return aiKnowledgeVectorReport(deps, params)
		default:
			// 白名单说有、分发说没有 = 白名单与实现脱节，这不该发生（见白名单注释）
			return nil, &aibridge.RPCError{Code: aibridge.CodeMethodNotFound,
				Message: "「" + method + "」在白名单里但尚未接线（这不该发生，请报告）"}
		}
	}
}

// AIToolBudget 是单会话工具调用计数器（见 AIDispatcher）。
//
// 二批（2026-10-02）起支持**按会话覆盖上限**：智能体运行把 run_id 当 session_id
// 传给 tool.invoke，运行的生效上限来自智能体配置（1..100）而非全局默认 20 ——
// SetSessionLimit 由 RunAgent / ResumeAgentRun 在开跑/续跑时登记。没登记的
// 会话（对话路径）照旧用全局默认。软闸（Python 循环触顶即停）在前，这里是
// 硬闸兜底：正常流程到不了它，它只拦"循环失控多发的调用"。
type AIToolBudget struct {
	mu     sync.Mutex
	used   map[string]int
	limits map[string]int
}

// NewAIToolBudget 构造计数器（main.go 装填进 Deps.ToolBudget，让分发器与
// 智能体服务共享同一张表 —— 两处各造一张 = 智能体的上限登记形同虚设）。
func NewAIToolBudget() *AIToolBudget {
	return &AIToolBudget{used: map[string]int{}, limits: map[string]int{}}
}

// SetSessionLimit 登记一个会话的生效上限。重复登记覆盖（「继续跑」抬升后重登），
// 计数延续不清零 —— 抬升是"往后多给"，不是"重新计账"。
func (b *AIToolBudget) SetSessionLimit(sessionID string, max int) {
	if b == nil || sessionID == "" {
		return
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	b.limits[sessionID] = max
}

// take 记一次调用；返回 false 表示已达上限（不放行）。会话登记过覆盖上限
// 就用覆盖值，否则用调用方给的全局默认。
func (b *AIToolBudget) take(sessionID string, max int) (bool, int) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if v, ok := b.limits[sessionID]; ok {
		max = v
	}
	used := b.used[sessionID] + 1
	if used > max {
		return false, b.used[sessionID]
	}
	b.used[sessionID] = used
	return true, used
}

// aiToolWaitTimeout 是等一次工具执行终态的上限（merge 方案 §2.3：参考实现单工具
// 10 分钟；本仓沿用同一档）。超时**不是失败** —— 任务还在库里自己跑，
// 返回里如实带上当前状态与任务编号。
const aiToolWaitTimeout = 10 * time.Minute

// aiToolInvokeParams 是 tool.invoke 的请求参数（merge 方案 §3.5.1 + L3 批扩展）。
//
// ⚠️ 没有 `type` 字段：任务类型由核心从工具规格推导（`taskTypeForTool`），
// 不信 AI 自己说的 —— 与工作流工具节点同一口径。
type aiToolInvokeParams struct {
	ProjectID string `json:"project_id"`
	Tool      string `json:"tool"`
	Target    string `json:"target"`
	Ports     []int  `json:"ports"`
	// Args 是**工具声明的其余参数**（★ 2026-10-26 全参数化）：模型按工具参数表
	// 填的键值（如 httpreq 的 method/headers/body），逐键核对登记表的
	// `InvokeConfigKeys` 白名单后才合并进任务 config —— 白名单为空的工具
	// 一个额外参数都不收（此前所有工具的形态，行为不变）。
	// ⚠️ AI 层只做搬运（target/ports 走上面的专字段，其余原样递过来），
	// 不做工具特判 —— "httpreq 的 headers 要是 JSON 文本"这类形状知识
	// 归执行器，别在分发器里长出第二个真相源。
	Args map[string]any `json:"args"`
	// IdemKey 可选：AI 重试 / 一次推理里重复决定调同一工具时，不重复建任务。
	IdemKey string `json:"idem_key"`
	// SessionID 可选：这场对话的编号，落进任务 Config —— 事后能回答
	// "这条任务是哪场对话让建的"（对话账本 P1-1 的表就在同一张库里）。
	SessionID string `json:"session_id"`
	// UntrustedContext 是 Python 侧**如实上报**的"本轮上下文是否已含不可信内容"。
	//
	// 为什么需要自报（L3 权限降级，设计 §5.10.2）：账本里的 untrusted 列要等
	// AI 回复落账才可见 —— 而"工具结果已回填进上下文、回复还没落账"的**同一轮内**，
	// 核心查库查不到。这个空窗正是注入攻击的窗口（扫描结果里藏话 → 模型被牵着
	// 调危险工具）。两侧判据取并集、都 fail-closed；自报字段由我方 assistant 填，
	// 不经模型之手 —— 模型伪造不了它。
	UntrustedContext bool `json:"untrusted_context"`
}

// aiToolInvoke 实现.tool.invoke：**把请求翻译成一次建任务**，不执行任何工具。
//
// ## 为什么必须这样（这是全方案最容易写错的一处）
//
// 如果这里"顺手"调执行器之外的路径（或自己解析工具规格），就出现了**第二条
// 执行路径** —— 绕过工具登记校验、绕过幂等、绕过限速、审计链断裂。
// 本项目同类漏洞（工具解析入口被重复实现）**已经出过两次**。
// 所以建任务只走 `createTaskCore`（与界面、工作流同一个公共段），
// 起执行只走 `Executor.Start`（唯一执行者），等结果**轮询数据库**
// （成功事件恰是 200ms 合并窗口丢弃的那类，等事件会永远卡住）。
//
// 审计：建任务的三段式里 Actor=ai-agent / Source=ai（P1-3）——
// AI 建的任务在审计链上与人的动作**分得出来**，但同一件事不记两条。
func aiToolInvoke(deps Deps, budget *AIToolBudget, raw json.RawMessage) (any, *aibridge.RPCError) {
	var p aiToolInvokeParams
	if err := json.Unmarshal(raw, &p); err != nil {
		return nil, &aibridge.RPCError{Code: aibridge.CodeInvalidParams,
			Message: "tool.invoke 的参数不是约定形状（需要 project_id / tool / target，可选 ports / idem_key / session_id）: " + err.Error()}
	}
	if trimEmpty(p.Target) == "" {
		return nil, &aibridge.RPCError{Code: aibridge.CodeInvalidParams,
			Message: "tool.invoke 缺 target —— 不知道对谁执行"}
	}

	ctx, cancel := context.WithTimeout(context.Background(), aiToolWaitTimeout+30*time.Second)
	defer cancel()

	// 工具规格解析一次，三处共用（L3 判据 / 参数白名单 / 未登记拒绝原话）——
	// 此前只在降级分支里解析，全参数化后白名单校验也要它，就升到公共段。
	// "工具解析只有一个入口"红线不变：这里调的就是 resolveToolSpec。
	spec, _, specErr := resolveToolSpec(ctx, deps, p.Tool, "为 AI 创建任务")
	if specErr != nil {
		// 未登记 / 已禁用等拒绝原样放行 —— 与降级时同一句人话
		return nil, &aibridge.RPCError{Code: aibridge.CodeInvalidParams, Message: specErr.Message}
	}

	// ── L3 权限降级（设计 §5.10.2：含不可信内容 → 只允许白名单只读工具）──────
	//
	// 判据两路取并集，一路查不到就按"降级"处理（fail-closed）：
	//   ① Python 侧如实上报（覆盖同一轮内的空窗，见字段注释）；
	//   ② 账本跨轮判据：来源上下文出现过任何 untrusted 标记即成立 ——
	//     来源是**对话**查 ai_messages，是**智能体运行**查 agent_runs
	//     （tool.invoke 只可能来自这两条链；先查对话、查无再查运行）。
	//     且**一旦成立不自动解除**（查库失败同样按降级处理）。
	// 拦截必须在建任务之前：createTaskCore 一旦成功就是一条真任务（带审计），
	// "先建任务再拒绝"会留下一条永远不跑的死任务。
	degraded := p.UntrustedContext
	if !degraded && trimEmpty(p.SessionID) != "" {
		has, qerr := deps.Store.SessionHasUntrusted(ctx, p.SessionID)
		switch {
		case qerr != nil:
			degraded = true
		case has:
			degraded = true
		default:
			// 不是对话账本里的会话 → 是智能体运行（两条链共用 tool.invoke）；
			// 两边都查不到 = 全新上下文，才不降级。
			hasAgent, aerr := deps.Store.AgentRunHasUntrusted(ctx, p.SessionID)
			if aerr != nil || hasAgent {
				degraded = true
			}
		}
	}
	if degraded && !aiToolAllowedWhenUntrusted(spec) {
		return nil, &aibridge.RPCError{Code: aibridge.CodeInvalidParams,
			Message: aiUntrustedRejectMessage(spec)}
	}

	// ── 附加参数白名单（★ 2026-10-26 全参数化）───────────────────────────
	//
	// 登记表 `InvokeConfigKeys` 是"这个工具允许 AI 配什么"的唯一出处；
	// 白名单为空 = 不接受任何附加参数（此前的全部工具，行为逐字不变）。
	// 模型侧的参数表（技能 input_schema）约束的是**模型看得见什么**，
	// 这里约束的是**核心真放行什么** —— 两边都收口，单边声明就是假门。
	if len(p.Args) > 0 {
		if len(spec.InvokeConfigKeys) == 0 {
			return nil, &aibridge.RPCError{Code: aibridge.CodeInvalidParams,
				Message: "工具「" + spec.DisplayName + "」不接受附加参数（只收 target / ports），收到了 " +
					keysJoined(p.Args)}
		}
		allowed := make(map[string]bool, len(spec.InvokeConfigKeys))
		for _, k := range spec.InvokeConfigKeys {
			allowed[k] = true
		}
		for k := range p.Args {
			if !allowed[k] {
				return nil, &aibridge.RPCError{Code: aibridge.CodeInvalidParams,
					Message: "参数「" + k + "」不在工具「" + spec.DisplayName + "」接受的参数里（可传：" +
						strings.Join(spec.InvokeConfigKeys, " / ") + "）"}
			}
		}
	}

	// 三级刹车的第三级（设计 §5.4：单会话累计 20 次）：核心进程活着就管得住
	// 每一次调用，超限即拒（专用错误码 —— Python 侧把它当终态，不再重试）。
	// 会话编号为空（直接 API 调试）不计数。
	if p.SessionID != "" {
		limits := aichat.DefaultLimits().Sanitize()
		if ok, used := budget.take(p.SessionID, limits.MaxToolCallsSession); !ok {
			return nil, &aibridge.RPCError{Code: aibridge.CodeToolBudget,
				Message: aibridge.ToolBudgetMessage(p.SessionID, used, limits.MaxToolCallsSession)}
		}
	}

	// 任务 config：附加参数先放、会话编号**后放**（后者恒赢 —— AI 伪造不了它，
	// 这条溯源线不能被参数覆盖）；键已经白名单核过，这里只做合并。
	cfgMap := make(map[string]any, len(p.Args)+1)
	for k, v := range p.Args {
		cfgMap[k] = v
	}
	cfgMap["ai_session_id"] = trimEmpty(p.SessionID)
	cfg, _ := json.Marshal(cfgMap)
	t, serr := createTaskCore(ctx, deps, createTaskArgs{
		ProjectID:      p.ProjectID,
		Type:           taskTypeForTool(p.Tool),
		Tool:           p.Tool,
		Target:         p.Target,
		Source:         audit.SourceAI,
		Actor:          audit.ActorAIAgent,
		Ports:          p.Ports,
		IdemKey:        p.IdemKey,
		Config:         string(cfg),
		Purpose:        "为 AI 创建任务（对话或智能体）",
		ArchivePurpose: "通过 AI 创建任务",
	})
	if serr != nil {
		// 未登记 / 已归档 / 项目不存在 —— **原话带回去**，让 AI 能把真实原因
		// 说给使用者听，不吞成"执行失败"。
		return nil, &aibridge.RPCError{Code: aibridge.CodeInvalidParams, Message: serr.Message}
	}
	publishTaskEvent(deps, t.ProjectID, t.ID, t.Status, t.Progress, "")

	// 起任务。执行器内部会**再校验一次**工具（纵深防御），并做自己的审计三段式 ——
	// 这里不重复审计（同一件事不记两条）。与工作流工具节点同一手法。
	started, serr := deps.Executor.Start(ctx, t.ID)
	if serr != nil {
		return nil, &aibridge.RPCError{Code: aibridge.CodeInternalError, Message: serr.Message}
	}
	publishTaskEvent(deps, started.ProjectID, started.ID, started.Status, started.Progress, "")

	// 等终态：**轮询数据库，以库为唯一真值**（§3.5.1 避坑 4）。
	final, timeout := aiWaitTerminal(ctx, deps, t.ID)
	out := map[string]any{
		"task_id": final.ID,
		"status":  final.Status,
		"summary": final.ResultSummary,
		"error":   final.Error,
		"timeout": timeout,
	}
	return out, nil
}

// aiWaitTerminal 轮询任务终态（与工作流的 waitTask 同一手法、同一间隔）。
// 返回 timeout=true 表示到上限时任务还在跑（任务本身不受影响，继续自己执行）。
func aiWaitTerminal(ctx context.Context, deps Deps, id string) (storage.TaskRow, bool) {
	return waitTaskTerminal(ctx, deps, id, aiToolWaitTimeout)
}

// waitTaskTerminal 是上面那个的**带档位版本**（对外 MCP 批次抽出）。
//
// 为什么抽：MCP 有两档等待上限（查询 10 分钟 / 扫描 30 分钟，方案 §25），
// 而"怎么等"必须只有一份实现 —— 抄一份出来就会出现"一边改了轮询间隔、
// 另一边没改"的经典分叉（本项目把同一件事两份实现当事故处理）。
// AI 那条链保持 10 分钟不变（调用方传 `aiToolWaitTimeout`）。
func waitTaskTerminal(ctx context.Context, deps Deps, id string, limit time.Duration) (storage.TaskRow, bool) {
	ticker := time.NewTicker(toolPollInterval)
	defer ticker.Stop()
	deadline := time.NewTimer(limit)
	defer deadline.Stop()
	for {
		cur, err := deps.Store.GetTask(ctx, id)
		if err != nil {
			// 读库失败不直接判失败：任务可能还在正常跑，下一轮再看
			select {
			case <-ctx.Done():
				return cur, true
			case <-ticker.C:
				continue
			}
		}
		if task.IsTerminal(cur.Status) {
			return cur, false
		}
		select {
		case <-ctx.Done():
			return cur, true
		case <-deadline.C:
			return cur, true
		case <-ticker.C:
		}
	}
}

// aiToolAllowedWhenUntrusted 是 L3 降级模式的工具白名单判据（设计 §5.10.2）。
//
// 设计原文给的白名单是查询类占位工具名（kb_search / asset_query…，知识库未建）。
// 本产品现阶段的 AI 工具全是"建任务"型，白名单落成**风险级别 + 来源**两个判据：
//   - 内置 **low** 风险：只读探测类（端口 / 子域 / DNS / HTTP 探测 / 存活 / 指纹 / 目录）；
//   - 外部工具：登记 kind 白名单本就只放行 subfinder / httpx / nmap 这些 **recon 类**
//     （它们的 RiskHigh 标的是"网络行为不经平台出站约束"，不是"主动攻击"）。
//
// 其余**一律拒绝**（fail-closed）：内置 vulnscan（high —— 对目标发攻击性探测包）、
// 全端口扫描（destructive —— 可能触发目标告警），以及将来任何新登记的风险档。
// 提升白名单 = 改这个函数 + 过测试，别处没有开关。
func aiToolAllowedWhenUntrusted(spec tools.Spec) bool {
	return spec.RiskLevel == tools.RiskLow || spec.Kind == tools.KindExternal
}

// aiUntrustedRejectMessage 是降级拒绝的人话 —— 原话跨线传回，AI 要把真实原因
// 说给使用者听（说了"为什么没干成"，也说了"怎么恢复"）。
func aiUntrustedRejectMessage(spec tools.Spec) string {
	return "本对话包含外部内容，已启用防提示注入降级（L3）：只允许只读探测类工具，" +
		"拒绝了「" + spec.DisplayName + "」（风险级别 " + spec.RiskLevel + "）。" +
		"新开会话可恢复完整工具能力。"
}

// keysJoined 把参数键名拼成一行（拒绝话术用）。键序按名字排 ——
// map 遍历顺序随机，同一组参数每次被拒的说法不该变来变去。
func keysJoined(args map[string]any) string {
	ks := make([]string, 0, len(args))
	for k := range args {
		ks = append(ks, k)
	}
	sort.Strings(ks)
	return strings.Join(ks, " / ")
}

// aiKnowledgeSearchTimeout 是单次检索的上限。检索是本地 SQLite 读，
// 正常在毫秒级（千条内切片）；给足余量只为防"库被别处长时间占着"。
const aiKnowledgeSearchTimeout = 10 * time.Second

// aiKnowledgeSearchParams 是 knowledge.search 的请求参数。
//
// 形状照 `knowledge.proto` 的 `SearchKnowledgeRequest` 来（keyword + top_k，
// 2026-10-04 加 offset），**不另造一套** —— 界面「知识检索」页签走的就是那个契约。
// ⚠️ 上限口径与界面不同：AI 取的是**融合候选池**（RRF 要在两路全量上排序），
// 走 `storage.SearchKnowledgePaged` 的 500 上限；界面的 gRPC 检索仍是 50。
type aiKnowledgeSearchParams struct {
	Keyword string `json:"keyword"`
	TopK    int    `json:"top_k"`
	Offset  int    `json:"offset"`
}

// aiKnowledgeSearch 实现 knowledge.search：AI 查本机知识库（**只读**）。
//
// 为什么要有它：设计 §5.10.2 的 L3 工具白名单里本来就列着 `kb_search` 这个占位，
// 而报告里的「修复建议 / 漏洞原理 / 引用来源」三个章节也一直在等知识库 ——
// 「AI 的回答带得出处」是这条链的第一段，且它**不需要向量**（现有关键字检索就够）。
//
// 与 tool.invoke 的三条区别（都是刻意的）：
//   - **不建任务、不起执行**：检索是同步读，没有"任务"这个中间态；
//   - **不进审计三段式**：只读操作不记账（与界面检索同一口径）；
//   - **不占会话工具预算**：它不产生副作用、不落库，模型多查几次无害。
//
// topK/offset 的默认（0 → 5 / 第一页）与池上限（>500 → 500）由
// `storage.SearchKnowledgePaged` 统一管，这里**不再判一遍** —— 判两遍就是两个真相源。
func aiKnowledgeSearch(deps Deps, raw json.RawMessage) (any, *aibridge.RPCError) {
	var p aiKnowledgeSearchParams
	if err := json.Unmarshal(raw, &p); err != nil {
		return nil, &aibridge.RPCError{Code: aibridge.CodeInvalidParams,
			Message: "knowledge.search 的参数不是约定形状（需要 keyword，可选 top_k/offset）: " + err.Error()}
	}
	kw := trimEmpty(p.Keyword)
	if kw == "" {
		return nil, &aibridge.RPCError{Code: aibridge.CodeInvalidParams,
			Message: "knowledge.search 缺 keyword —— 不知道要查什么"}
	}

	ctx, cancel := context.WithTimeout(context.Background(), aiKnowledgeSearchTimeout)
	defer cancel()
	hits, _, err := deps.Store.SearchKnowledgePaged(ctx, kw, p.TopK, p.Offset)
	if err != nil {
		// 原文带回去：让 AI 能把真实原因说给使用者听（"没查到" ≠ "查不了"）
		return nil, &aibridge.RPCError{Code: aibridge.CodeInternalError,
			Message: "查知识库时出错：" + err.Error()}
	}

	out := make([]map[string]any, 0, len(hits))
	for _, h := range hits {
		out = append(out, map[string]any{
			// 出处三件套（模型要在回答里标注它们）：文档名 / 第几段 / 正文
			"doc_title":   h.DocTitle,
			"chunk_index": h.ChunkIndex,
			"text":        h.Text,
			// 溯源面（将来界面点回原文时用；模型看不看见都不影响它存在）
			"doc_id":      h.DocID,
			"collection":  h.Collection,
			"source_type": h.SourceType,
			// chunk_id 是 RRF 融合的同一性键（2026-10-03 向量批批次④）：
			// 语义路（ChromaDB）的向量 id 与它是同一个，融合按它去重对齐。
			// source_id / meta 补全溯源面（rag 融合结果经界面展示时要跳速查台）。
			"chunk_id":  h.ChunkID,
			"source_id": h.SourceID,
			"meta":      h.Meta,
		})
	}
	// count 一并给：**0 条是合法结果**（知识库里确实没有），模型要靠它区分
	// "没查到"与"查不了"（后者走错误码，不会走到这里）。
	return map[string]any{"hits": out, "count": len(out)}, nil
}
