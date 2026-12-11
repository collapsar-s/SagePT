package workflow

import (
	"fmt"
	"sort"
	"strconv"
	"strings"
	"sync"
)

// RunState 是**变量上下文池**：一次运行里所有节点共享的唯一可变状态。
//
// ## 为什么不用 context.Value
//
// 每个节点都要自己取一遍、类型断言一遍，而且**无法序列化**进
// `workflow_runs.node_states`（设计 §5.6.6 要求运行痕迹可回看）。
// 这里是一个普通结构体，收尾时整体 marshal 落库。
//
// ## 并发（本包最容易写错的一处，所以写在类型上）
//
// 调度器**并发**跑节点：每个节点读上下文（解析自己配置里的 `{{...}}` 引用），
// 协调协程写上下文（收下一个节点的结果就写进去）。所以：
//
//   - 写入**只由协调协程**发起（节点协程不许调 Set*）；
//   - 读出的值一律**深拷贝**再交给调用方 —— 直接把内部 map 递出去，
//     调用方读的时候协调协程可能正在写，那就是数据竞争；
//   - 全部经 mu 保护，`go test -race` 下面板干净。
//
// ## 引用路径（设计 §5.6.4 ① 的"变量只能来自白名单"）
//
//	{{input.<字段>}}        运行入参（这次运行的目标、端口…）
//	{{vars.<字段>}}         工作流定义里的 variables（图级变量）
//	{{previous.<字段>}}     上一个跑完的节点的输出（简单链路最常用的写法）
//	{{<节点id>.output.<字段>}}  某节点的输出（**显式引用，最不容易错**）
//	{{<节点id>.<字段>}}         同上（`output` 可省；设计示例两种都出现过）
//
// ⚠️ 白名单是**结构上**的：只有上面这几类根名能出现，别的一律拒绝 ——
// 这条由 `ResolveRef` 一处实现，校验（静态）与运行（求值）调的是同一个函数。
type RunState struct {
	RunID     string `json:"run_id"`
	ProjectID string `json:"project_id"`
	// Inputs 运行入参（人点「运行」时填的目标等）。
	Inputs map[string]any `json:"inputs,omitempty"`
	// NodeOutputs 各节点的输出信封，按节点 id。
	NodeOutputs map[string]map[string]any `json:"node_outputs,omitempty"`
	// NodeProceed 各节点"是否让下游继续"（条件节点会判 false）。
	NodeProceed map[string]bool `json:"node_proceed,omitempty"`
	// LastOutput 最近一个跑完节点的输出（{{previous.*}} 的来源）。
	LastOutput map[string]any `json:"last_output,omitempty"`
	// Executed / Skipped 节点的**标题**（有序），供运行输出与界面阅读。
	Executed []string `json:"executed,omitempty"`
	Skipped  []string `json:"skipped,omitempty"`
	// Metrics 运行级指标（见 metrics.go，收尾时算）。
	Metrics map[string]any `json:"metrics,omitempty"`

	mu sync.RWMutex
}

// NewRunState 建一个空的运行上下文。
func NewRunState(runID, projectID string, inputs map[string]any) *RunState {
	if inputs == nil {
		inputs = map[string]any{}
	}
	return &RunState{
		RunID:       runID,
		ProjectID:   projectID,
		Inputs:      inputs,
		NodeOutputs: map[string]map[string]any{},
		NodeProceed: map[string]bool{},
		Executed:    []string{},
		Skipped:     []string{},
	}
}

// SetNodeResult 记下一个节点的结果（**协调协程专用**）。
//
// proceed=false 时**不动 LastOutput**：一个"不成立的条件"不是有效数据，
// 把它当前一个输出会让下游 `{{previous.x}}` 拿到莫名其妙的东西。
func (s *RunState) SetNodeResult(id string, out map[string]any, proceed bool, title string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if out == nil {
		out = map[string]any{}
	}
	s.NodeOutputs[id] = out
	s.NodeProceed[id] = proceed
	if proceed {
		s.LastOutput = out
	}
	if proceed {
		s.Executed = append(s.Executed, title)
	} else {
		s.Skipped = append(s.Skipped, title)
	}
}

// NodeOutput 取某节点的输出（副本）。第二个返回值为 false 表示还没跑过。
func (s *RunState) NodeOutput(id string) (map[string]any, bool) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	out, ok := s.NodeOutputs[id]
	if !ok {
		return nil, false
	}
	clone, _ := cloneValue(out).(map[string]any)
	return clone, true
}

// InputsCopy 取运行入参（副本）。
func (s *RunState) InputsCopy() map[string]any {
	s.mu.RLock()
	defer s.mu.RUnlock()
	clone, _ := cloneValue(s.Inputs).(map[string]any)
	return clone
}

// LastCopy 取"最近一个跑完节点的输出"（副本）。
func (s *RunState) LastCopy() map[string]any {
	s.mu.RLock()
	defer s.mu.RUnlock()
	clone, _ := cloneValue(s.LastOutput).(map[string]any)
	return clone
}

// NodeIDs 返回已有输出的节点 id（排序，稳定可复现 —— 给"引用校验"与报错文案用）。
func (s *RunState) NodeIDs() []string {
	s.mu.RLock()
	defer s.mu.RUnlock()
	out := make([]string, 0, len(s.NodeOutputs))
	for id := range s.NodeOutputs {
		out = append(out, id)
	}
	sort.Strings(out)
	return out
}

// ResolveRef 解析一条 `{{...}}` 里的引用路径，返回它指向的值。
//
// 这是引用解析的**唯一实现**：静态校验只问"根名合法吗"，运行期求值走完整路径。
// 两处各写一份的话，就会出现"校验说这条引用没问题、跑起来却取不到值"。
//
// 返回的错误：
//   - CodeRefUnknown：根名不合法（既不是 input/vars/previous，也不是图里的节点）
//     —— 静态就能判，保存时就该挡下；
//   - CodeRefMissing：路径合法但**取不到值**（节点还没跑 / 字段不存在）
//     —— 只可能发生在运行期，必须让节点如实失败，**不许静默当成 null**
//     （设计 §5.6.4 ①：宁可报错，不要静默误判）。
//
// prev：汇聚策略为**当前节点**覆写的 `previous` 取值（P1-⑤；nil = 共享
// LastOutput）。它是唯一实现的一部分 —— 静态校验传 nil，运行期由 execNode
// 从派发处带进来，两处永远走同一条求值路径。
func ResolveRef(path string, g *Graph, st *RunState, vars map[string]any,
	prev map[string]any) (any, *Error) {
	parts := strings.Split(strings.TrimSpace(path), ".")
	if len(parts) == 0 || strings.TrimSpace(parts[0]) == "" {
		return nil, &Error{Code: CodeRefUnknown, Message: "引用是空的（{{}} 里没写东西）"}
	}
	root := strings.TrimSpace(parts[0])
	rest := parts[1:]
	if len(rest) > 0 && rest[0] == "output" {
		rest = rest[1:] // `output` 段可省：设计示例里两种写法都有
	}

	switch root {
	case "input":
		return walkRef(st.InputsCopy(), rest, path, "运行入参")
	case "vars":
		return walkRef(cloneValue(vars), rest, path, "工作流变量")
	case "loop":
		// 循环变量（循环批，2026-10-11）：`{{loop.item}}` / `{{loop.index}}`。
		// 它是**引擎注入**的（execLoopNode 塞进每项自己的求值视图副本），
		// 不是用户可写的工作流变量 —— 只有循环节点渲染目标 / 端口的那段
		// 代码会带着它。没有就如实说"不在循环里"。
		loopRaw, ok := vars["loop"]
		if !ok {
			return nil, &Error{Code: CodeRefMissing,
				Message: fmt.Sprintf("引用 {{%s}} 取不到值：loop 只在循环节点渲染每一项时可用", path)}
		}
		return walkRef(cloneValue(loopRaw), rest, path, "循环变量")
	case "previous":
		last := st.LastCopy()
		if prev != nil {
			// 汇聚点：按策略合成的信封优先（确定性），覆盖共享的"最近落定"。
			last = prev
		}
		if last == nil {
			return nil, &Error{Code: CodeRefMissing,
				Message: fmt.Sprintf("引用 {{%s}} 取不到值：它前面还没有节点跑完", path)}
		}
		return walkRef(last, rest, path, "上一个节点的输出")
	}

	if g != nil {
		if _, ok := g.Nodes[root]; ok {
			out, ok := st.NodeOutput(root)
			if !ok {
				return nil, &Error{Code: CodeRefMissing,
					Message: fmt.Sprintf("引用 {{%s}} 取不到值：节点「%s」还没有跑完", path, root)}
			}
			return walkRef(out, rest, path, "节点「"+root+"」的输出")
		}
	}
	return nil, &Error{Code: CodeRefUnknown,
		Message: fmt.Sprintf("引用 {{%s}} 里的「%s」不是能引用的来源（只能用 input / vars / previous，或图里已有的节点 id）",
			path, root)}
}

// walkRef 沿路径往下取字段。
func walkRef(v any, rest []string, full, what string) (any, *Error) {
	cur := v
	for i, seg := range rest {
		switch node := cur.(type) {
		case map[string]any:
			next, ok := node[seg]
			if !ok {
				return nil, &Error{Code: CodeRefMissing,
					Message: fmt.Sprintf("引用 {{%s}} 取不到值：%s里没有「%s」", full, what, seg)}
			}
			cur = next
		case []any:
			idx, err := strconv.Atoi(seg)
			if err != nil || idx < 0 || idx >= len(node) {
				return nil, &Error{Code: CodeRefMissing,
					Message: fmt.Sprintf("引用 {{%s}} 取不到值：%s是列表，第 %s 项不存在",
						full, strings.Join(rest[:i], "."), seg)}
			}
			cur = node[idx]
		default:
			return nil, &Error{Code: CodeRefMissing,
				Message: fmt.Sprintf("引用 {{%s}} 取不到值：%s在「%s」之后已经没有更深的字段了",
					full, what, seg)}
		}
	}
	return cur, nil
}

// cloneValue 深拷贝一个来自 JSON 的值（map / slice 递归，标量原样）。
//
// 为什么必须拷：内部 map 会被协调协程接着写，读方拿引用就是数据竞争。
func cloneValue(v any) any {
	switch t := v.(type) {
	case map[string]any:
		out := make(map[string]any, len(t))
		for k, item := range t {
			out[k] = cloneValue(item)
		}
		return out
	case []any:
		out := make([]any, len(t))
		for i, item := range t {
			out[i] = cloneValue(item)
		}
		return out
	case []string:
		return append([]string(nil), t...)
	case []map[string]any:
		out := make([]map[string]any, len(t))
		for i, item := range t {
			clone, _ := cloneValue(item).(map[string]any)
			out[i] = clone
		}
		return out
	default:
		return v
	}
}
