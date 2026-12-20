package workflow

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"time"
)

// ============================================================================
// 调度器：就绪队列 + 入度计数 + 完成即唤醒
//
// ## 为什么不是"逐层拓扑排序"
//
// 分层会在每一层末尾设一道同步屏障，而 DAG 上不同分支的深度往往差很多 ——
// 屏障会让快的分支白等慢的。参考实现（CyberStrikeAI）不自己写调度：
// 它把整张图编译进 Eino 框架，由框架按"输入就绪即执行"推进（2026-09-27 逐句
// 核对过 reference/CyberStrikeAI-1.7.18/internal/workflow/：只有编译与分支
// 选择，没有分层屏障代码 —— 本文件早先"参考实现用屏障式"的说法是错的，已改）。
// 本实现自己写就绪队列，语义与之同向，但并发上限、超时、审计挂钩都收在自己手里。
//
// 本实现：
//
//	入度计数  —— 每个节点维护"还有几个上游没完成"
//	就绪队列  —— 入度归零的节点进队，可并发执行（并发上限 MaxParallel）
//	完成即唤醒 —— 任一节点结束 → 递减下游入度 → 归零的入队
//
// ## 并发模型（一句话：**所有状态只由协调协程写**）
//
// 只有一个协调协程（调 Run 的那个）改调度账本与 RunState：它派发节点、
// 收结果、记状态、调 hooks。节点协程只做一件事——执行、把结果发回来。
// 这样：
//
//	· 没有锁竞争，也没有"两个节点同时写同一份账本"的可能；
//	· hooks（服务层用来落库 + 发事件的）**只在协调协程里被调用**，
//	  服务层不必再自己加一层串行化。
//
// ## 超时与取消（三层）
//
//	全局超时   —— 整个运行有一个上限（定义里的 timeout_seconds，或平台默认）
//	节点超时   —— 节点 config 的 timeout_seconds（参考实现只校验它、不落地，
//	              这里真的用上）
//	外部取消   —— 人点「取消执行」：调用方 cancel 传进来的 ctx
//
// ⚠️ 参考实现在"全局超时"这一点上是**缺的**（施工图列为坑之一），这里补上。
// ============================================================================

// Options 是调度参数。
type Options struct {
	// MaxParallel 同时可跑的节点数上限。<=0 用默认值。
	MaxParallel int
	// Timeout 整个运行的耗时上限。<=0 用默认值。
	Timeout time.Duration
	// NodeTimeout 单个节点的耗时上限（定义里没写时用）。<=0 用默认值。
	NodeTimeout time.Duration
	// DryRun 试运行开关：**只验数据流，不动外部世界**。
	//
	// 开着的时候：开始 / 条件判断 / 数据转换照常真算（它们是纯计算，
	// 暴露的正是"表达式引用得到底对不对"）；**工具节点不执行** ——
	// 目标与端口照常渲染（数据流错误在这里暴露），但产出改由
	// 登记字段表生成的占位信封顶上（见 nodes.go 的 dry-run 分支），
	// 注入的 Runner **根本不会被调用**。
	//
	// 为什么做成调度器的一个开关而不是另写一套遍历：两套遍历迟早漂移，
	// 而"试运行看到的走向"必须与"真跑的走向"是同一条逻辑 —— 否则
	// 试运行就验不出真跑会怎么走。落库 / 审计 / 事件由**服务层**管：
	// 试运行不建运行记录、不发事件（它不是一次运行），引擎只多带一个标记位。
	DryRun bool
	// LoopOverrides 分批续跑的清单覆盖（§5.6.4②，2026-10-26）：
	// 节点编号 → 这次运行改用的清单（通常是上一轮被截断的剩余项）。
	// 提交侧（RunWorkflow）已校验过"节点存在且是循环节点、清单是合法数组"；
	// 引擎在渲染完 over 之后整体替换清单 —— 截断声明照常生效（剩余仍超限
	// 会再次截断、照记 skipped，可链式续跑）。nil/空 = 没有覆盖（普通运行）。
	LoopOverrides map[string][]any
	// Stop 关闭后只禁止继续派发；已经在跑的任务仍由各自协程等待结束。
	Stop <-chan struct{}
	// Resume 是续跑种子：只执行 Execute 内的节点，其余节点沿用历史步骤。
	Resume *ResumePlan
}

// ResumePlan 描述一次从失败步骤继续的最小调度范围。
type ResumePlan struct {
	Execute        map[string]bool
	Reused         []NodeState
	PreviousByNode map[string]string
}

// 默认值**是本实现定的**（不是设计方案定的），所以写在这里并说明理由：
//
//	MaxParallel 4    —— 再高会让同一批工具任务抢目标/抢出站额度；
//	Timeout 30min    —— 一次编排跑半小时还没完，多半是哪里卡死了；
//	NodeTimeout 15min —— 单个工具节点（含它创建的那条任务）的上限。
const (
	defaultMaxParallel = 4
	defaultTimeout     = 30 * time.Minute
	defaultNodeTimeout = 15 * time.Minute
)

func (o Options) withDefaults() Options {
	if o.MaxParallel <= 0 {
		o.MaxParallel = defaultMaxParallel
	}
	if o.Timeout <= 0 {
		o.Timeout = defaultTimeout
	}
	if o.NodeTimeout <= 0 {
		o.NodeTimeout = defaultNodeTimeout
	}
	return o
}

// Deps 是引擎依赖。
//
// ⚠️ 两个依赖都是**函数/接口**，没有一个来自 storage / pb —— 这就是"纯逻辑包"
// 在类型层面上的体现：本包想碰数据库都碰不到。
type Deps struct {
	// Tools 判"这个工具能不能用"（唯一入口 tools.Resolve 的注入适配器，校验用）
	Tools ToolChecker
	// Skills 判"这个技能能不能用、它绑的是哪个工具"（技能批，2026-10-11；
	// 判据在 server 层：查库 + 经唯一工具入口判绑定工具。nil = 图里没有
	// 技能节点也能跑，有的话技能节点如实报"解析通道没有接入"）。
	Skills SkillChecker
	// Runner 工具节点的执行通道（由服务层注入；不接就报"通道未接入"，不猜着直连）
	Runner ToolRunner
	// BeforeNode 在每个节点派发前校验项目执行授权；拒绝时不再派发后续节点。
	BeforeNode func(context.Context, Node) error
	// Options 调度参数
	Options Options
}

// Engine 是一次运行的调度器。**每个运行一个新实例**（它不含可变状态，
// 运行状态全在 RunState 与 Run 的局部变量里）。
type Engine struct {
	checker    ToolChecker
	skills     SkillChecker
	runner     ToolRunner
	beforeNode func(context.Context, Node) error
	opts       Options
}

// NewEngine 造一个引擎。
func NewEngine(deps Deps) *Engine {
	return &Engine{checker: deps.Tools, skills: deps.Skills, runner: deps.Runner,
		beforeNode: deps.BeforeNode, opts: deps.Options.withDefaults()}
}

// Hooks 是进度回调。
//
// ⚠️ 全部**只在协调协程里**被调用（见文件头），所以实现里可以直接写库、发事件。
type Hooks struct {
	// OnRunStarted 运行开始（总节点数已知）
	OnRunStarted func(total int)
	// OnNodeStarted 某节点开始跑（只要求发事件，不要求落库）
	OnNodeStarted func(NodeState)
	// OnNodeSettled 某节点落定；states 是**全量**节点痕迹（含还在跑的），
	// 供服务层整份落库 —— 这样"运行中"的节点在库里也是 running，进度才是真的。
	OnNodeSettled func(NodeState, []NodeState)
}

// RunResult 是一次运行的完整结论。
type RunResult struct {
	Status  string
	ErrCode string
	ErrText string
	Nodes   []NodeState
	Metrics RunMetrics
	// Output 运行输出的汇总（收尾时写进 workflow_runs.output）
	Output map[string]any
}

// Run 是工作流的唯一执行入口。
//
// 调用方（server/workflow.go）负责：校验 → 建 run 记录（含定义快照）→ 审计预写
// → 调本函数 → 收尾（状态/输出/痕迹同一事务）→ 审计 commit/abort → 发事件。
// 本函数**只管把图跑完**，不碰任何外部系统。
//
// ⚠️ 任何失败路径都必须返回一个**终态** —— 不许把运行永远留在"运行中"
// （与 executor 的收尾规矩同款）。
func (e *Engine) Run(
	ctx context.Context, def *Definition, st *RunState, hooks Hooks,
) RunResult {
	opts := e.opts.withDefaults()
	g := def.Index()
	// 技能节点的解析结果记在图上（技能批）：执行、产出字段表、试运行占位
	// 三处都从 g.SkillTools 读，解析只做这一次。
	g.AnnotateSkills(e.skills)
	vars := def.Variables
	startedAt := time.Now()

	// ── 账本（只有协调协程会碰）────────────────────────────────────────────
	states := map[string]*NodeState{}
	order := []string{}
	for _, id := range g.Order {
		states[id] = &NodeState{NodeID: id, Type: g.Nodes[id].Type, Title: nodeTitle(g.Nodes[id]), Status: NodePending}
		order = append(order, id)
	}
	settled := map[string]bool{}
	inDeg := map[string]int{}
	for id, d := range g.InDeg {
		inDeg[id] = d
	}
	ready := []string{}
	// 剪边与判死的账本（真分支 P0-③ 批① / 汇聚 P1-⑤），声明提到最前 ——
	// 走不到节点的预扫描与它们同一口径记账。
	cut := map[EdgeKey]bool{}
	// deadBranch 登记"这次没参与"的节点：markDead 判死的整支，与下面
	// 走不到的预扫描。汇聚点要把它们与"真跑过但失败/被跳过"的上游**分开**：
	// 没参与不是没数据，不该堵住汇聚（joinUpstreams 过滤），
	// 也不该被当成"上游节点失败/被跳过"的理由。入度销账照旧（不然汇聚点等死账）。
	deadBranch := map[string]bool{}
	// 从起点走不到的节点（画了一半的图）：直接置 skipped 并计入已落定，
	// 否则主循环会一直等它们 —— 而它们永远不会入队。
	// ⚠️ 它们同样永远不会"送货"：出边把下游收点的入度**当场销掉**
	// （与 markDead 同一口径，10-27 bug 审查 #5）—— 悬空节点连进主干时，
	// 主干收点等一个永远不会来的上游，卡死被兜底扫成"运行已停止"，
	// 而运行整体没有任何节点失败还报成功 = 主干没跑却"绿"了。
	// 同时登记 deadBranch：悬空邻居是"没参与"，主干收点不该把它当
	// "上游被跳过"而跟着跳（那是把画一半的连线当成了运行事实）。
	// （此刻还没有任何剪边，不必查 cut。）
	if opts.Resume == nil {
		for _, id := range g.StartNodes() {
			ready = append(ready, id)
		}
		for _, id := range g.Unreachable() {
			markSkipped(states[id], "没有任何连线，执行时不会跑到它")
			settled[id] = true
			deadBranch[id] = true
			for _, next := range g.Out[id] {
				if !g.nodesKnown(next) || settled[next] {
					continue
				}
				inDeg[next]--
				if inDeg[next] <= 0 {
					ready = append(ready, next)
				}
			}
		}
	} else {
		for _, old := range opts.Resume.Reused {
			if _, ok := states[old.NodeID]; !ok {
				continue
			}
			cp := old
			states[old.NodeID] = &cp
			settled[old.NodeID] = true
			if old.Status == NodeSkipped {
				deadBranch[old.NodeID] = true
			}
			if old.Status == NodeSucceeded && old.Output != nil {
				st.SetNodeResult(old.NodeID, old.Output, true, old.Title)
			}
			if old.Status != NodeSucceeded {
				for _, next := range g.Out[old.NodeID] {
					cut[EdgeKey{old.NodeID, next}] = true
				}
				continue
			}
			if g.Nodes[old.NodeID].Type == NodeCondition {
				matched, _ := old.Output["matched"].(bool)
				_, noTo := g.ConditionBranches(old.NodeID)
				if matched {
					for _, to := range noTo {
						cut[EdgeKey{old.NodeID, to}] = true
					}
				} else {
					for _, to := range g.Out[old.NodeID] {
						cut[EdgeKey{old.NodeID, to}] = true
					}
				}
			}
		}
		for _, id := range g.Order {
			if settled[id] || !opts.Resume.Execute[id] {
				continue
			}
			inDeg[id] = 0
			for _, from := range g.In[id] {
				if cut[EdgeKey{from, id}] || deadBranch[from] {
					continue
				}
				if settled[from] {
					continue
				}
				inDeg[id]++
			}
			if inDeg[id] == 0 {
				ready = append(ready, id)
			}
		}
	}

	if hooks.OnRunStarted != nil {
		hooks.OnRunStarted(len(order))
	}

	// ── 全局超时 ────────────────────────────────────────────────────────────
	runTimeout := opts.Timeout
	if v, ok := toFloat(vars["timeout_seconds"]); ok && v > 0 {
		runTimeout = time.Duration(v) * time.Second
	}
	runCtx, cancelRun := context.WithTimeout(ctx, runTimeout)
	defer cancelRun()

	type doneMsg struct {
		id       string
		out      nodeOutcome
		started  time.Time
		finished time.Time
		taskID   string
	}
	doneCh := make(chan doneMsg, len(order)+1)
	running := 0
	stopDispatch := false // 有节点以"阻塞停止"策略失败 → 不再派发新节点
	firstFailure := ""
	if opts.Resume != nil {
		for _, old := range opts.Resume.Reused {
			if old.Status == NodeFailed && firstFailure == "" {
				firstFailure = "沿用结果中仍有失败步骤「" + old.Title + "」：" + old.Error
			}
		}
	}

	// ── 真分支的"剪边"账本（P0-③ 批①）────────────────────────────────────
	// 条件落定时把**没走到**的出边剪掉，然后重算一次活路：从起点沿没剪的边
	// 还能走到的节点是活的；走不到的（且还没落定）整批置 skipped，理由写明
	// 是哪条分支没走到。被剪的边永远不会"送货"，还活着的收点要把这条边的
	// 入度当场销掉 —— 否则等一个永远不会来的上游，节点卡在"就绪不了"，
	// 最后被兜底扫成"运行已停止"，话就说错了。
	//
	// ⚠️ **多上游（汇聚）语义**（P1-⑤ 已落地，见 join.go 与 dispatch）：
	// 还活着的多上游节点，等**所有活路上游**落定后跑**一次**；`{{previous.*}}`
	// 在汇聚点指向什么由节点配置 `join_strategy` 决定（all_merge / last /
	// first_non_empty / fail_fast，按连线顺序结算，确定性由 MergeUpstreams
	// 这个纯函数保证）；没配 = all_merge（全合并信封）。显式引用
	// （{{n4.output.count}}）不受策略影响，谁喂的数据永远写得明明白白。
	addCut := func(from, to string) {
		key := EdgeKey{from, to}
		if cut[key] {
			return
		}
		cut[key] = true
		if g.nodesKnown(to) && !settled[to] {
			inDeg[to]--
			if inDeg[to] <= 0 {
				// 可能是被 markDead 随即判死的点 —— 派发处的 settled 检查兜着
				ready = append(ready, to)
			}
		}
	}
	markDead := func(reason string) {
		live := map[string]bool{}
		var walk func(string)
		walk = func(cur string) {
			if live[cur] {
				return
			}
			live[cur] = true
			for _, next := range g.Out[cur] {
				if !g.nodesKnown(next) || cut[EdgeKey{cur, next}] {
					continue
				}
				walk(next)
			}
		}
		for _, r := range g.StartNodes() {
			walk(r)
		}
		for _, id := range g.Order {
			// 在跑的节点不动（它的协程会自己回来交账）
			if !live[id] && !settled[id] && states[id].Status != NodeRunning {
				markSkipped(states[id], reason)
				settled[id] = true
				deadBranch[id] = true
				// 死点永远不会"送货"：它下游还活着的收点要把这条入度
				// 当场销掉 —— 否则汇聚点会等一个永远不会来的上游，
				// 卡到被兜底扫成"运行已停止"，话就说错了。
				for _, next := range g.Out[id] {
					if !g.nodesKnown(next) || settled[next] {
						continue
					}
					inDeg[next]--
					if inDeg[next] <= 0 {
						ready = append(ready, next)
					}
				}
			}
		}
	}

	// ── 汇聚策略（P1-⑤）────────────────────────────────────────────────
	// joinUpstreams 收一个汇聚点的**活路**上游（按连线顺序 —— 确定性靠它）。
	// 被剪的边不算活路（那条分支这次没走到）；入度归零才进 ready，
	// 所以到派发时活路上游都已交账。
	joinUpstreams := func(id string) []JoinUpstream {
		ups := []JoinUpstream{}
		for _, from := range g.In[id] {
			// 被剪的边不算活路；被整支判死的上游（它的边是 markDead 销账
			// "送到"的）也不算 —— 剪边是"没参与"，不是"没数据"。
			if !g.nodesKnown(from) || cut[EdgeKey{from, id}] || deadBranch[from] {
				continue
			}
			ups = append(ups, JoinUpstream{
				NodeID: from, Title: nodeTitle(g.Nodes[from]), Output: states[from].Output,
			})
		}
		return ups
	}
	// skipBranch 把 from 的下游整支置 skipped，**汇聚点除外**：多入边节点
	// 不在这里跳 —— 它们等所有活路上游落定，在派发处按汇聚策略结算
	// （一条腿失败就立刻跳过整个汇聚点，会把另一条腿还在好好跑的数据
	// 也丢掉，而且跳过原因说不出是按什么口径停的）。
	skipBranch := func(fromID, reason string) {
		var walk func(string)
		walk = func(cur string) {
			for _, next := range g.Out[cur] {
				if !g.nodesKnown(next) || settled[next] ||
					cut[EdgeKey{cur, next}] || states[next].Status == NodeRunning {
					continue
				}
				if len(g.In[next]) > 1 {
					continue // 汇聚点等账（P1-⑤）
				}
				markSkipped(states[next], reason)
				settled[next] = true
				// 被跳过的节点永远不会"送货"：它的出边要把下游收点的入度
				// 当场销掉（与 markDead 同一口径，10-27 bug 审查 #5）—— 否则
				// 下游汇聚点等一个永远不会来的上游，卡到被兜底扫成
				// "运行已停止"，跳过原因就说错。汇聚点不入这支跳过名单，
				// 入度销掉正是让它带着活路进派发、由汇聚策略结算
				// （活路里有被跳过的上游 → 汇聚点如实跳过，话由 dispatch 说）。
				for _, nn := range g.Out[next] {
					if !g.nodesKnown(nn) || settled[nn] || cut[EdgeKey{next, nn}] {
						continue
					}
					inDeg[nn]--
					if inDeg[nn] <= 0 {
						ready = append(ready, nn)
					}
				}
				walk(next)
			}
		}
		walk(fromID)
	}

	dispatch := func(id string) {
		n := g.Nodes[id]
		if e.beforeNode != nil {
			if err := e.beforeNode(runCtx, n); err != nil {
				now := time.Now()
				s := states[id]
				s.Status = NodeFailed
				s.ErrorCode = CodeRuntime
				s.Error = err.Error()
				s.StartedAt = now.UTC().Format(time.RFC3339)
				s.FinishedAt = now.UTC().Format(time.RFC3339)
				settled[id] = true
				st.SetNodeResult(id, map[string]any{"error": s.Error}, false, nodeTitle(n))
				if firstFailure == "" {
					firstFailure = "节点「" + nodeTitle(n) + "」失败：" + s.Error
				}
				stopDispatch = true
				if hooks.OnNodeSettled != nil {
					hooks.OnNodeSettled(snapshotState(s), allStates(order, states))
				}
				return
			}
		}
		// ── 汇聚点派发前结算（P1-⑤）────────────────────────────────────
		// 只有多入边节点走这段；单入边节点照旧直接派发。到这里时所有
		// 活路上游都已交账（入度归零才进 ready）。
		var joinPrev map[string]any
		if len(g.In[id]) > 1 {
			ups := joinUpstreams(id)
			if len(ups) == 0 {
				// 没有活路上游（岔路全被剪）—— markDead 本该已把它置 skipped；
				// 真走到这儿（竞态兜底）就如实跳过，不带空数据跑。
				markSkipped(states[id], "上游没有让它继续")
				settled[id] = true
				return
			}
			strategy := JoinStrategy(n)
			failedUp, skippedUp := "", ""
			for _, u := range ups {
				switch states[u.NodeID].Status {
				case NodeFailed:
					if failedUp == "" {
						failedUp = u.Title
					}
				case NodeSkipped:
					if skippedUp == "" {
						skippedUp = u.Title
					}
				}
			}
			switch {
			case failedUp != "" && strategy == JoinFailFast:
				// 显式的"停"：汇聚点自己判失败，人话点名哪个上游。
				// ⚠️ 不走协程：这是纯结论（没有要执行的动作），当场记账。
				now := time.Now()
				s := states[id]
				s.Status = NodeFailed
				s.ErrorCode = CodeRuntime
				s.Error = fmt.Sprintf(
					"汇聚策略 fail_fast：上游「%s」失败，汇聚点按策略停在这里", failedUp)
				s.StartedAt = now.UTC().Format(time.RFC3339)
				s.DurationMS = 0
				s.FinishedAt = now.UTC().Format(time.RFC3339)
				settled[id] = true
				st.SetNodeResult(id, map[string]any{"error": s.Error}, false, nodeTitle(n))
				if firstFailure == "" {
					firstFailure = "节点「" + nodeTitle(n) + "」失败：" + s.Error
				}
				if hooks.OnNodeSettled != nil {
					hooks.OnNodeSettled(snapshotState(s), allStates(order, states))
				}
				skipBranch(id, "上游节点失败")
				return
			case failedUp != "":
				// 非 fail_fast 策略：有上游失败 = 没有完整的汇合数据可合，
				// 照旧跳过（与"普通下游整支跳过"同一句人话）。
				markSkipped(states[id], "上游节点失败")
				settled[id] = true
				skipBranch(id, "上游节点失败")
				return
			case skippedUp != "":
				markSkipped(states[id], "上游节点被跳过")
				settled[id] = true
				skipBranch(id, "上游节点被跳过")
				return
			}
			// 活路齐全：按策略合成**这个节点**看到的 `previous`。
			// ⚠️ 只覆写这一个节点的求值视图（execNode 的 prev 参数），
			// 不碰共享的 LastOutput —— 别的并发节点还在读它。
			joinPrev = MergeUpstreams(strategy, ups)
		}
		now := time.Now()
		s := states[id]
		s.Status = NodeRunning
		s.StartedAt = now.UTC().Format(time.RFC3339)
		if hooks.OnNodeStarted != nil {
			hooks.OnNodeStarted(snapshotState(s))
		}
		running++
		go func() {
			nodeCtx := runCtx
			var cancel context.CancelFunc
			if d := nodeTimeout(n); d > 0 {
				nodeCtx, cancel = context.WithTimeout(runCtx, d)
			} else if opts.NodeTimeout > 0 {
				nodeCtx, cancel = context.WithTimeout(runCtx, opts.NodeTimeout)
			}
			if cancel != nil {
				defer cancel()
			}
			nodePrev := joinPrev
			if nodePrev == nil && e.opts.Resume != nil {
				if prevID := e.opts.Resume.PreviousByNode[id]; prevID != "" {
					if ps, ok := states[prevID]; ok && ps.Output != nil {
						nodePrev, _ = cloneValue(ps.Output).(map[string]any)
					}
				}
			}
			out := execNode(nodeCtx, e, g, st, n, vars, nodePrev)
			// 节点级超时的话说清楚（否则使用者只看到"条件判断失败"这种无关的话）。
			// ⚠️ 全局超时也会让节点 ctx 报 DeadlineExceeded，那种情况**不在这里改写**——
			// 它的话由运行级结论统一说（"工作流执行超时（上限 …）"）。
			if out.status == NodeFailed && nodeCtx.Err() == context.DeadlineExceeded &&
				runCtx.Err() == nil {
				out = failedNode(CodeRuntime,
					"节点「"+nodeTitle(n)+"」执行超时（超过 "+nodeTimeoutOf(n, opts).String()+"）")
			}
			doneCh <- doneMsg{id: id, out: out, started: now, finished: time.Now(),
				taskID: taskIDOf(out.output)}
		}()
	}

	// ── 主循环 ──────────────────────────────────────────────────────────────
	timedOut, cancelled, stopRequested := false, false, false
	for len(settled) < len(order) {
		for !stopDispatch && running < opts.MaxParallel && len(ready) > 0 {
			id := ready[0]
			ready = ready[1:]
			if settled[id] {
				continue
			}
			dispatch(id)
		}
		if running == 0 {
			if stopDispatch || len(ready) == 0 {
				break // 剩下的节点都已置 skipped（或在下面的收尾里统一置）
			}
			continue
		}

		select {
		case <-e.opts.Stop:
			stopRequested = true
			stopDispatch = true
			e.opts.Stop = nil
		case <-runCtx.Done():
			timedOut = runCtx.Err() == context.DeadlineExceeded
			cancelled = !timedOut
			stopCause := context.Cause(runCtx)
			if stopCause == ErrStopFlow || stopCause == ErrCancelTasks {
				stopRequested = true
				cancelled = false
			}
			reason := "运行被取消"
			if timedOut {
				reason = "运行超时（超过 " + runTimeout.String() + "）"
			} else if stopRequested {
				reason = "流程已停止，不再派发后续步骤"
			}
			for _, id := range order {
				if !settled[id] {
					if states[id].Status == NodeRunning {
						// 在跑的节点：它的协程会随 ctx 结束返回，这里如实标"被中断"
						states[id].Status = NodeSkipped
						states[id].Reason = reason
						states[id].FinishedAt = time.Now().UTC().Format(time.RFC3339)
					} else {
						markSkipped(states[id], reason)
					}
					settled[id] = true
				}
			}
		case msg := <-doneCh:
			running--
			s := states[msg.id]
			s.Status = msg.out.status
			s.ErrorCode = msg.out.errCode
			s.Error = msg.out.errText
			s.Output = msg.out.output
			s.TaskID = msg.taskID
			s.Simulated = msg.out.simulated
			s.DurationMS = msg.finished.Sub(msg.started).Milliseconds()
			s.FinishedAt = msg.finished.UTC().Format(time.RFC3339)
			settled[msg.id] = true
			st.SetNodeResult(msg.id, msg.out.output, msg.out.proceed, nodeTitle(g.Nodes[msg.id]))
			if hooks.OnNodeSettled != nil {
				hooks.OnNodeSettled(snapshotState(s), allStates(order, states))
			}

			if msg.out.status == NodeFailed {
				if firstFailure == "" {
					firstFailure = "节点「" + nodeTitle(g.Nodes[msg.id]) + "」失败：" + msg.out.errText
				}
				if g.Nodes[msg.id].OnFailure() == OnFailureStop {
					// 阻塞停止：不再派发新节点（在跑的等它跑完，别把它们丢在半路）
					stopDispatch = true
				}
			}
			// ── 落定后的下游处置 ───────────────────────────────────────────
			// 条件节点按分支选边（真分支，P0-③ 批①）；其余节点拿不出数据时
			// （失败 / 任务被取消）下游整支跳过。
			// wake 是"这次要往下送"的边：条件节点只送**走到的那条**，
			// 其他节点照旧送全部出边。
			wake := g.Out[msg.id]
			if g.Nodes[msg.id].Type == NodeCondition {
				yesTo, noTo := g.ConditionBranches(msg.id)
				switch {
				case msg.out.proceed:
					// 成立：走「是」（含无标签的旧门边）；「否」边剪掉。
					for _, to := range noTo {
						addCut(msg.id, to)
					}
					if len(noTo) > 0 {
						markDead("「否」分支未走到（条件成立）")
					}
					wake = yesTo
				case len(noTo) > 0:
					// 不成立但有「否」边：走「否」；其余边（「是」/无标注）剪掉。
					for _, to := range yesTo {
						addCut(msg.id, to)
					}
					markDead("「是」分支未走到（条件不成立）")
					wake = noTo
				default:
					// 旧"门"语义，原样保留：只有一条无标注出边、条件不成立
					// → 这条路到此为止（旧图行为一个字不变，跳过理由也原样）。
					for _, to := range g.Out[msg.id] {
						addCut(msg.id, to)
					}
					markDead("上游条件不成立")
					wake = nil
				}
			} else if !msg.out.proceed {
				// 下游整支跳过（失败 / 任务被取消，两种都让下游没数据可用）。
				// ⚠️ 汇聚点（多入边）不在这里跳：它们等所有活路上游落定，
				// 在派发处按汇聚策略结算（P1-⑤）—— skipBranch 只跳普通节点。
				reason := "上游没有让它继续"
				if msg.out.status == NodeFailed {
					reason = "上游节点失败"
				} else if msg.out.status == NodeSkipped {
					reason = "上游节点被跳过"
				}
				skipBranch(msg.id, reason)
			}
			for _, next := range wake {
				if !g.nodesKnown(next) || settled[next] {
					continue
				}
				inDeg[next]--
				if inDeg[next] == 0 {
					ready = append(ready, next)
				}
			}
		}
	}

	// ── 收尾 ────────────────────────────────────────────────────────────────
	// 兜底：还有没落定的（stopDispatch 之后没派发的那些）
	reason := "运行已停止（不再继续派发）"
	if timedOut {
		reason = "运行超时"
	}
	for _, id := range order {
		if !settled[id] {
			markSkipped(states[id], reason)
			settled[id] = true
		}
	}
	finishedAt := time.Now()
	nodes := allStates(order, states)
	metrics := buildMetrics(nodes, startedAt, finishedAt)

	res := RunResult{
		Nodes:   nodes,
		Metrics: metrics,
		Output:  buildRunOutput(nodes, metrics),
	}
	switch {
	case stopRequested:
		res.Status = RunStopped
		res.ErrCode = ""
		res.ErrText = ""
	case cancelled:
		res.Status = RunCancelled
		res.ErrCode = CodeRuntime
		res.ErrText = "这次运行被取消了（已交给执行器的任务仍会自己跑完，可在任务中心单独取消）"
	case timedOut:
		res.Status = RunFailed
		res.ErrCode = CodeRuntime
		res.ErrText = "工作流执行超时（上限 " + runTimeout.String() + "）"
	case firstFailure != "":
		res.Status = RunFailed
		res.ErrCode = CodeRuntime
		res.ErrText = firstFailure
	default:
		res.Status = RunSucceeded
	}
	return res
}

// allStates 按画布顺序导出全部节点痕迹（深拷贝，交给 hooks/落库都不怕被改）。
func allStates(order []string, states map[string]*NodeState) []NodeState {
	out := make([]NodeState, 0, len(order))
	for _, id := range order {
		out = append(out, snapshotState(states[id]))
	}
	return out
}

func snapshotState(s *NodeState) NodeState {
	cp := *s
	if s.Output != nil {
		cp.Output, _ = cloneValue(s.Output).(map[string]any)
	}
	return cp
}

func markSkipped(s *NodeState, reason string) {
	now := time.Now().UTC().Format(time.RFC3339)
	s.Status = NodeSkipped
	s.Reason = reason
	if s.StartedAt == "" {
		s.StartedAt = now
	}
	s.FinishedAt = now
}

// buildRunOutput 汇总运行输出（写进 workflow_runs.output，界面与导出都从它读）。
func buildRunOutput(nodes []NodeState, m RunMetrics) map[string]any {
	executed, skipped, failed := []string{}, []string{}, []string{}
	outputs := map[string]any{}
	for _, n := range nodes {
		switch n.Status {
		case NodeSucceeded:
			executed = append(executed, n.Title)
		case NodeSkipped:
			skipped = append(skipped, n.Title)
		case NodeFailed:
			failed = append(failed, n.Title)
		}
		if n.Output != nil {
			outputs[n.NodeID] = n.Output
		}
	}
	out := map[string]any{
		"executed": executed,
		"skipped":  skipped,
		"failed":   failed,
		"outputs":  outputs,
	}
	b, err := json.Marshal(m)
	if err == nil {
		var metrics map[string]any
		if json.Unmarshal(b, &metrics) == nil {
			out["metrics"] = metrics
		}
	}
	return out
}

func nodeTitle(n Node) string {
	if t := strings.TrimSpace(n.Title); t != "" {
		return t
	}
	return n.ID
}

func taskIDOf(out map[string]any) string {
	if out == nil {
		return ""
	}
	id, _ := out["task_id"].(string)
	return id
}

func nodeTimeoutOf(n Node, opts Options) time.Duration {
	if d := nodeTimeout(n); d > 0 {
		return d
	}
	return opts.NodeTimeout
}

// DecodeNodeStates 把落库的 node_states JSON 读回来。
//
// ⚠️ 读不出来时返回**空切片而不是报错**：历史记录可能来自旧版本，
// 界面据此显示「—」（"查不到显示—"），而不是整页报错。
func DecodeNodeStates(raw string) []NodeState {
	text := strings.TrimSpace(raw)
	if text == "" {
		return []NodeState{}
	}
	var out []NodeState
	if err := json.Unmarshal([]byte(text), &out); err != nil {
		return []NodeState{}
	}
	return out
}

// EncodeNodeStates 把节点痕迹序列化（落库用）。
func EncodeNodeStates(states []NodeState) string {
	if len(states) == 0 {
		return "[]"
	}
	b, err := json.Marshal(states)
	if err != nil {
		return "[]"
	}
	return string(b)
}
