package workflow

import (
	"context"
	"fmt"
	"strconv"
	"strings"
	"time"

	"github.com/sagept/sagept/core/internal/tools"
)

// ============================================================================
// 节点执行（6 类：开始 / 结束 / 工具 / 条件判断 / 数据转换 / 技能）
//
// ## 为什么工具节点是"注入一个通道"而不是在这里直连
//
// 本包是**纯逻辑包**（见包注释的三条边界）：不碰 DB、不碰 gRPC、不碰审计、
// 不发事件。而工具节点要"建任务 → 交给执行器 → 等终态 → 读回产出"，
// 这四步全都属于服务层。所以这里只定义 `ToolRunner` 这个函数型依赖，
// 由 `internal/server` 注入实现。
//
// 这样安排的好处不是"解耦好看"，而是**一条红线变得可检查**：
// 工具节点**只能**走这个通道，而通道的实现只有一个（server 里那份），
// 它内部用的是全平台唯一的建任务公共段。工作流**不可能**自己拨号、
// 自己写业务表、自己审计 —— 因为本包连 DB 的类型都不认识。
//
// 技能节点（skill.go）与此同构：解析出绑定工具后走**同一个**通道 ——
// 建任务 / 审计 / 出站授权 / Schema 校验全部自动继承。
//
// ## 本批做到的与没做到的
//
//	✅ 开始 / 结束 / 工具 / 条件判断（门 / 岔路）/ 数据转换（取值·单值映射）/
//	   技能（解析绑定工具 → 复用工具通道）/ HTTP（编译成内置 httpreq 工具调用）/
//	   循环（A 形遍历：对列表逐项跑循环体工具，见 loop.go）
//	❌ 通知 / 智能体 —— 保存时就被校验拒绝（见 ImplementedNodeTypes）
//	❌ 数据转换的"过滤 / 聚合"两种形态（本批只有取值与重组一个值）
//	⚠️ 条件节点**既是门也是岔路**（P0-③ 批①，2026-10-08）：一条无标注出边 =
//	   旧"门"语义（成立才继续，界面画的就是这种）；带「是 / 否」标注的出边 =
//	   真分支（成立走「是」，不成立走「否」，选边见 scheduler.go）。
//	   **画布连线编辑还没上线**：界面只能画门，岔路图暂从定义 JSON / 导入进 ——
//	   且画布对岔路图是只读的（保存会被拦，防拍平，见 canvas.py）。
// ============================================================================

// ToolRequest 是"跑一个工具节点"的请求。
//
// ⚠️ 字段刻意都是**朴素类型**（字符串 / 数字），没有一个来自 storage 或 pb ——
// 本包不明白"任务"是怎么存的，也不需要明白。
type ToolRequest struct {
	RunID   string
	NodeID  string
	Tool    string
	Target  string
	Ports   []int
	ToolArg map[string]any // 渲染后的其余参数（目前执行器只认 target/ports，先如实带着）
	// SkillID 技能节点才带（技能批）：这条任务由哪个技能发起 —— 服务层把它
	// 记进任务的 config（"这条任务是工作流哪个技能节点产生的"可回溯）。
	// 普通工具节点为空。
	SkillID string
	// IterationIndex 属于循环节点时为从 0 起的项序号；普通节点为 -1。
	IterationIndex int
}

// ToolOutcome 是工具节点跑完的结果。
type ToolOutcome struct {
	// TaskID 是这次在"任务中心"留下的那条任务（工作流产生的任务**必须可回溯**）。
	TaskID string
	// Status 任务的终态（succeeded / failed / cancelled）—— 用 task 包的取值。
	Status string
	// Summary 任务的收尾摘要（**上游原话**，不在这里另编一句）。
	Summary string
	// Output 读回的产出信封，供下游 `{{节点id.output.字段}}` 引用。
	Output map[string]any
	// Error 失败时的人话原因（空 = 没失败）。
	Error string
}

// ToolRunner 是工具节点的执行通道，由服务层注入。
type ToolRunner interface {
	RunTool(ctx context.Context, req ToolRequest) (ToolOutcome, error)
}

// nodeOutcome 是一个节点的执行结论。
type nodeOutcome struct {
	output  map[string]any
	proceed bool
	status  string // NodeSucceeded / NodeFailed / NodeSkipped
	errCode string // 失败时的错误码（界面按码分类、验收按码断言）
	errText string
	// simulated 试运行占位标记：true = 这个节点没有真跑（只有试运行的
	// 工具节点会带）。调度器把它抄进 NodeState.Simulated 供界面区分。
	simulated bool
}

// execNode 执行单个节点。
//
// ⚠️ **它会被调度器并发调用**，所以它只读 `st`（RunState）、绝不写 ——
// 写入统一由协调协程在收下结果时做（见 state.go 的并发说明）。
// prev 是汇聚策略为这一个节点覆写的 `previous` 取值（P1-⑤）；
// nil = 按共享 RunState 的"最近落定节点"解析（普通单链节点）。
// ⚠️ 它只进**求值视图**，绝不写回 st —— 并发下共享状态只能协调协程写。
func execNode(
	ctx context.Context, e *Engine, g *Graph, st *RunState, n Node, vars map[string]any,
	prev map[string]any,
) nodeOutcome {
	switch n.Type {
	case NodeStart:
		return okNode(map[string]any{"started": true})

	case NodeEnd:
		// 结束节点只是"出口"：留下一个明确的收尾标记。
		return okNode(map[string]any{"finished": true})

	case NodeCondition:
		expr := n.Expression()
		if expr == "" {
			return failedNode(CodeMissingParam, "条件节点「"+n.ID+"」没有填判断表达式")
		}
		matched, err := EvalCondition(expr, g, st, vars, prev)
		if err != nil {
			return failedNode(err.Code, "条件节点「"+n.ID+"」判断失败："+err.Message)
		}
		// ⚠️ 条件不成立**不是失败**：它是"这条分支这次不走"的正常结论。
		// 所以节点状态是 succeeded（跑完了、判出来了），但 proceed=false，
		// 下游整支由调度器置 skipped。
		return nodeOutcome{
			output:  map[string]any{"matched": matched},
			proceed: matched,
			status:  NodeSucceeded,
		}

	case NodeTransform:
		expr := n.Expression()
		if expr == "" {
			return failedNode(CodeMissingParam, "数据转换节点「"+n.ID+"」没有填要取的值")
		}
		val, err := RenderTemplate(expr, g, st, vars, prev)
		if err != nil {
			return failedNode(err.Code, "数据转换节点「"+n.ID+"」取值失败："+err.Message)
		}
		key := strings.TrimSpace(n.ConfigString("key"))
		if key == "" {
			key = "value"
		}
		return okNode(map[string]any{key: val})

	case NodeTool:
		return execToolNode(ctx, e, g, st, n, vars, prev)

	case NodeSkill:
		return execSkillNode(ctx, e, g, st, n, vars, prev)

	case NodeHTTP:
		return execHTTPNode(ctx, e, g, st, n, vars, prev)

	case NodeLoop:
		return execLoopNode(ctx, e, g, st, n, vars, prev)

	default:
		// 走到这里说明校验没拦住（保存时该拒的都拒了）。**不许静默跳过** ——
		// 静默跳过会让"图里有 5 个节点、跑了 3 个"变成没人知道的事。
		return failedNode(CodeNotImplemented,
			"节点「"+n.ID+"」的类型「"+n.Type+"」尚未实现，不能执行")
	}
}

// execToolNode 执行工具节点：取工具名 → 走共享执行通道。
func execToolNode(
	ctx context.Context, e *Engine, g *Graph, st *RunState, n Node, vars map[string]any,
	prev map[string]any,
) nodeOutcome {
	tool := strings.TrimSpace(n.ConfigString("tool"))
	if tool == "" {
		return failedNode(CodeMissingParam, "工具节点「"+n.ID+"」没有选工具")
	}
	return execToolChannel(ctx, e, g, st, n, vars, prev, compiledToolCall{tool: tool})
}

// HTTP 允许的方法白名单（保存校验与执行用同一份，HTTP 方法按规范大写）。
var httpMethods = map[string]bool{
	"GET": true, "POST": true, "PUT": true, "DELETE": true, "PATCH": true, "HEAD": true,
}

// execHTTPNode 执行 HTTP 节点：把节点配置**编译**成一次内置 httpreq 工具调用。
//
// ## 为什么它是"编译"而不是"自己发请求"
//
// 「所有对外请求走统一出口」是平台红线：出站授权集按**任务声明的目标与端口**
// 发。所以 HTTP 节点不走任何旁路 —— 它把 URL/方法/请求头/请求体编译成
// `内置 httpreq` 的参数，走**与工具节点同一条**执行通道（建任务 → 授权 →
// 执行 → 审计，全部继承）。本函数自己一个包都不发。
//
// config：`url`（必填，可写模板）、`method`（缺省 GET，白名单外保存时就拒）、
// `headers`（JSON 文本，可选）、`body`（文本，可选）。
func execHTTPNode(
	ctx context.Context, e *Engine, g *Graph, st *RunState, n Node, vars map[string]any,
	prev map[string]any,
) nodeOutcome {
	rawURL := strings.TrimSpace(n.ConfigString("url"))
	if rawURL == "" {
		return failedNode(CodeMissingParam, "HTTP 节点「"+n.ID+"」没有填请求地址（url）")
	}
	u, err := RenderTemplate(rawURL, g, st, vars, prev)
	if err != nil {
		return failedNode(err.Code, "HTTP 节点「"+n.ID+"」的请求地址渲染失败："+err.Message)
	}
	target := strings.TrimSpace(stringify(u))
	method := strings.ToUpper(strings.TrimSpace(n.ConfigString("method")))
	if method == "" {
		method = "GET"
	}
	if !httpMethods[method] {
		// 保存校验已拦一次；这里再拦是防"手工改库 / 旧数据"绕过 —— 不猜。
		return failedNode(CodeInvalid, "HTTP 节点「"+n.ID+"」的请求方法「"+method+
			"」不在允许清单里（GET / POST / PUT / DELETE / PATCH / HEAD）")
	}
	toolArgs := map[string]any{"method": method}
	if rawHeaders := strings.TrimSpace(n.ConfigString("headers")); rawHeaders != "" {
		h, herr := RenderTemplate(rawHeaders, g, st, vars, prev)
		if herr != nil {
			return failedNode(herr.Code, "HTTP 节点「"+n.ID+"」的请求头渲染失败："+herr.Message)
		}
		toolArgs["headers"] = strings.TrimSpace(stringify(h))
	}
	if rawBody := n.ConfigString("body"); strings.TrimSpace(rawBody) != "" {
		b, berr := RenderTemplate(rawBody, g, st, vars, prev)
		if berr != nil {
			return failedNode(berr.Code, "HTTP 节点「"+n.ID+"」的请求体渲染失败："+berr.Message)
		}
		toolArgs["body"] = stringify(b)
	}
	// 目标就是渲染后的 URL（不走 toolTarget 的"目标/主机/域"回退链 ——
	// HTTP 调用的目标必须是完整地址，缺省回退反而会把别的东西当目标）。
	return execToolChannel(ctx, e, g, st, n, vars, prev, compiledToolCall{
		tool: tools.BuiltinHTTPRequest, target: target, args: toolArgs,
	})
}

// compiledToolCall 是"一次编译好的工具调用"（共享通道的入参）：
// tool 必填；skillID 只在技能节点非空（任务侧记来源）；target 空 = 按节点
// config 的目标回退链取（工具/技能节点），非空 = 直接用（HTTP 节点的 URL）；
// args 是渲染后的其余参数（HTTP 的 method/headers/body），原样交给服务层记进任务 config。
type compiledToolCall struct {
	tool    string
	skillID string
	target  string
	args    map[string]any
}

// execToolChannel 是工具节点与技能节点**共用**的执行通道（技能批拆出）：
// 渲染目标与端口 → 试运行占位 / 走注入的通道 → 折信封 → Schema 对照。
//
// call 是**已编译好**的调用（见 compiledToolCall）：技能节点由 execSkillNode
// 先解析技能；HTTP 节点由 execHTTPNode 先渲染 URL 与参数。
// label 是人话报错里的节点自称（"工具节点" / "技能节点"）—— 共用通道里
// 报错不能把技能节点叫成工具节点。
//
// 试运行（e.opts.DryRun）时走到占位分支为止：目标 / 端口照常渲染
// （数据流错误在这里暴露），但**不建任务、不碰执行通道** ——
// 占位信封按登记字段表生成，下游引用照常能解析。
func execToolChannel(
	ctx context.Context, e *Engine, g *Graph, st *RunState, n Node, vars map[string]any,
	prev map[string]any, call compiledToolCall,
) nodeOutcome {
	label := nodeLabel(n)
	tool := call.tool
	target := call.target
	if target == "" {
		t, terr := toolTarget(g, st, n, vars, prev, label)
		if terr != nil {
			return failedNode(terr.Code, terr.Message)
		}
		target = t
	}
	ports, perr := toolPorts(g, st, n, vars, prev)
	if perr != nil {
		return failedNode(perr.Code, perr.Message)
	}
	// ⚠️ 试运行分支必须在"通道未接入"检查**之前**：服务层给试运行的引擎
	// **刻意不接 Runner**（不接通道 = 结构上建不了任务，比"接了但答应不调"硬）。
	// 这两行的先后顺序就是"试运行零副作用"的落实处，别调换。
	if e != nil && e.opts.DryRun {
		return dryRunToolNode(g, n, tool, target)
	}
	if e == nil || e.runner == nil {
		// 只有一种情况会到这儿：本包被单独使用而没接执行通道
		// （例如有人写了第二个调用方）。**如实报错**，不去猜"直接拨号"。
		return failedNode(CodeRuntime,
			label+"「"+n.ID+"」无法执行：工作流的工具执行通道没有接入")
	}

	out, err := e.runner.RunTool(ctx, ToolRequest{
		RunID:          st.RunID,
		NodeID:         n.ID,
		Tool:           tool,
		Target:         target,
		Ports:          ports,
		SkillID:        call.skillID,
		ToolArg:        call.args,
		IterationIndex: -1,
	})
	if err != nil {
		werr := AsError(err)
		return failedNode(werr.Code, werr.Message)
	}
	envelope := map[string]any{
		"tool":   tool,
		"target": target,
		"status": out.Status,
	}
	for k, v := range out.Output {
		envelope[k] = v
	}
	if out.TaskID != "" {
		envelope["task_id"] = out.TaskID
	}
	if out.Summary != "" {
		envelope["summary"] = out.Summary
	}
	switch out.Status {
	case "succeeded":
		// ── 运行期 Schema 校验（设计 §5.6.4 ①的"实际对照"那半）──────────
		// 只在成功时跑：失败 / 被取消的信封只有 error 一个字段（见下），
		// 拿它对照工具字段表只会制造噪音。
		// ⚠️ 工具没登记字段表 → 跳过（裁定 ③A：登记是约定，不是追溯性门槛）。
		if fields, ok := NodeOutputFields(g, n.ID); ok {
			if problems := checkOutputAgainstSchema(envelope, fields); len(problems) > 0 {
				return nodeOutcome{output: envelope, proceed: false, status: NodeFailed,
					errCode: CodeSchemaMismatch,
					errText: label + "「" + n.ID + "」的实际产出与登记的字段表不符：" +
						strings.Join(problems, "；")}
			}
		}
		return okNode(envelope)
	case "cancelled":
		// 任务被取消 → 这个节点不能让下游继续（下游拿不到数据），
		// 但**不记失败**：如实标 skipped，让"为什么后面没跑"一眼可读。
		return nodeOutcome{output: envelope, proceed: false, status: NodeSkipped,
			errText: "任务被取消"}
	default:
		reason := out.Error
		if reason == "" {
			reason = "工具执行失败"
		}
		return nodeOutcome{output: envelope, proceed: false, status: NodeFailed,
			errCode: CodeRuntime, errText: reason}
	}
}

// nodeLabel 人话报错里这个节点的自称：技能节点叫"技能节点"，
// 其余（共用通道的只有这两类）叫"工具节点"。
func nodeLabel(n Node) string {
	if n.Type == NodeSkill {
		return skillNodeLabel
	}
	return "工具节点"
}

// toolTarget 取工具/技能节点的目标。**唯一实现**（只有运行期用它；
// 校验侧不重复判"有没有目标"，因为目标可以来自运行入参 —— 保存时还不知道）。
//
// 取值顺序（先具体、后笼统）：
//
//	① 节点上的 `target`（可写模板，如 `{{input.target}}`）
//	② 设计 §5.6.3 示例的写法 `input.target` / `input.host` / `input.domain`
//	③ 本次运行的入参 `target`
func toolTarget(g *Graph, st *RunState, n Node, vars map[string]any, prev map[string]any, label string) (string, *Error) {
	if raw := n.ConfigString("target"); strings.TrimSpace(raw) != "" {
		v, err := RenderTemplate(raw, g, st, vars, prev)
		if err != nil {
			return "", err
		}
		if s := strings.TrimSpace(stringify(v)); s != "" {
			return s, nil
		}
	}
	if in, ok := n.Config["input"].(map[string]any); ok {
		for _, key := range []string{"target", "host", "domain"} {
			raw, _ := in[key].(string)
			if strings.TrimSpace(raw) == "" {
				continue
			}
			v, err := RenderTemplate(raw, g, st, vars, prev)
			if err != nil {
				return "", err
			}
			if s := strings.TrimSpace(stringify(v)); s != "" {
				return s, nil
			}
		}
	}
	if raw, ok := st.InputsCopy()["target"].(string); ok && strings.TrimSpace(raw) != "" {
		return strings.TrimSpace(raw), nil
	}
	return "", &Error{Code: CodeNodeMissingParam, Message: label + "「" + n.ID +
		"」没有目标：请在节点配置里填目标，或在「运行」的时候填一个目标"}
}

// toolPorts 取工具节点的端口集（缺 = 空，交给执行器的默认端口策略）。
func toolPorts(g *Graph, st *RunState, n Node, vars map[string]any, prev map[string]any) ([]int, *Error) {
	raw, ok := n.Config["ports"]
	if !ok {
		return nil, nil
	}
	rendered, err := RenderValue(raw, g, st, vars, prev)
	if err != nil {
		return nil, err
	}
	return toIntList(rendered, n.ID)
}

// toIntList 把渲染后的端口配置折成 []int（认不得的值**报错而不是丢掉** ——
// 丢掉会让"扫了 3 个端口"变成"扫了 1 个"，而且没人知道）。
func toIntList(v any, nodeID string) ([]int, *Error) {
	switch t := v.(type) {
	case nil:
		return nil, nil
	case []int:
		return t, nil
	case []any:
		out := make([]int, 0, len(t))
		for _, item := range t {
			n, ok := toFloat(item)
			if !ok {
				return nil, &Error{Code: CodeNodeMissingParam, Message: "工具节点「" + nodeID +
					"」的端口里有不是数字的值：" + stringify(item)}
			}
			out = append(out, int(n))
		}
		return out, nil
	case string:
		// 允许写成 "80,443"（与界面上的端口输入框同款）
		parts := strings.FieldsFunc(t, func(r rune) bool { return r == ',' || r == ' ' })
		out := make([]int, 0, len(parts))
		for _, p := range parts {
			num, err := strconv.Atoi(strings.TrimSpace(p))
			if err != nil {
				return nil, &Error{Code: CodeNodeMissingParam, Message: "工具节点「" + nodeID +
					"」的端口「" + p + "」不是数字"}
			}
			out = append(out, num)
		}
		return out, nil
	case float64:
		return []int{int(t)}, nil
	case int:
		return []int{t}, nil
	case int64:
		return []int{int(t)}, nil
	default:
		return nil, &Error{Code: CodeNodeMissingParam, Message: "工具节点「" + nodeID +
			"」的端口配置读不出来（应当是数字列表，实际是 " + fmt.Sprintf("%T", v) + "）"}
	}
}

// nodeTimeout 取节点级超时（config 的 `timeout_seconds`；0 = 用全局默认）。
//
// ⚠️ 参考实现的 `timeout_seconds` **只校验格式、执行期不落地** ——
// 这里真的用上（施工图把它列为"最容易踩的坑"之一）。
func nodeTimeout(n Node) time.Duration {
	v, ok := n.Config["timeout_seconds"]
	if !ok {
		return 0
	}
	num, ok := toFloat(v)
	if !ok || num <= 0 {
		return 0
	}
	return time.Duration(num) * time.Second
}

func okNode(out map[string]any) nodeOutcome {
	return nodeOutcome{output: out, proceed: true, status: NodeSucceeded}
}

// dryRunToolNode 构造工具节点的**占位结论**（试运行专用）。
//
// ## 占位信封里有什么
//
//   - tool / target：渲染后的真值（数据流到此为止都对，才走得到这里）；
//   - 登记字段表里的**每个字段**都给上**按类型的零值**（数字 0 / 布尔 false /
//     字符串 "" / 列表空）—— 下游的 `{{n2.output.count}} > 0` 这类引用与
//     条件判断照常能算，试运行验的就是这条链路通不通；
//   - `_dry_run: true` 与 summary：**信封自带"我是占位"的声明**。
//
// ## 为什么零值不算"假数据"
//
// 纪律是"产出不许冒充真实"：零值**配合 Simulated 标记与界面的「占位」徽标**，
// 没有任何一处会把它当成真扫描结果展示。条件节点基于占位值算出的走向，
// 界面必须注明"基于占位产出"——诚实边界由展示层补完，引擎只负责如实带标记。
func dryRunToolNode(g *Graph, n Node, tool, target string) nodeOutcome {
	envelope := map[string]any{
		"tool":     tool,
		"target":   target,
		"status":   "simulated",
		"_dry_run": true,
		"summary":  "试运行占位：工具没有真跑，产出是按登记字段表生成的占位值",
	}
	if fields, ok := NodeOutputFields(g, n.ID); ok {
		for _, f := range fields {
			if _, taken := envelope[f.Name]; taken {
				continue // 信封公共字段优先（工具字段表不该与它们重名，但也不赌）
			}
			envelope[f.Name] = zeroValueFor(f.Type)
		}
	}
	out := okNode(envelope)
	out.simulated = true
	return out
}

// zeroValueFor 按登记类型给占位零值（tools.OutString / OutNumber / OutBool / OutList）。
// 类型未登记（""）给空字符串：与"静态检查放过未知类型"同一口径，运行期才知道的
// 不在这里编。
func zeroValueFor(schemaType string) any {
	switch schemaType {
	case tools.OutNumber:
		return float64(0)
	case tools.OutBool:
		return false
	case tools.OutList:
		return []any{}
	default:
		return ""
	}
}

func failedNode(code, msg string) nodeOutcome {
	return nodeOutcome{output: map[string]any{"error": msg}, proceed: false,
		status: NodeFailed, errCode: code, errText: msg}
}
