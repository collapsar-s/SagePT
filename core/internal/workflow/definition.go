// Package workflow 是工作流引擎的**纯逻辑包**：图的解析、校验与（后续的）调度。
//
// ## 三条边界（违反即事故，不是风格问题）
//
//  1. **不碰数据库**：包里出现 `sql.Tx` / `storage.Store` 就是边界破了。
//     要读设置、要写运行记录，由 `internal/server` 那一层做，本包只收结果。
//  2. **不碰 gRPC**：包里出现 `pb.` 就是边界破了 —— 协议形状属于 server 层。
//  3. **不碰审计、不发事件**：审计三段式与事件总线都在 server / executor 那两处。
//
// 这条边界的收益是**这个包可以单独测**：喂一段 JSON、喂几个假判据，就能把
// 环检测、类型白名单、工具是否登记全部验完，不需要起库、不需要起服务。
//
// ## 工具判定为什么是"传进来"的，不是"自己查"
//
// 本包要判"节点引用的工具能不能用"，但**全平台只有唯一一个工具解析入口**
// （`internal/tools.Resolve`，E-1 收口）。所以本包定义 `ToolChecker` 这个函数型
// 依赖、由调用方注入 —— 包内**不写第二份**"先查内置、再查外部登记"的判定。
// ⚠️ 同类漏洞本项目已出过两次（`executor.Start` 一次、`server.RetryTask` 一次），
//
//	所以这条是代码评审的必看项。
//
// ## 本包现在做到哪、没做到哪（如实声明，改代码时同步改这里）
//
//	✅ 图解析 + 索引 · 环检测 · 节点类型白名单 · 工具登记校验 · 必填参数校验 ·
//	   风险等级汇总（validate.go）；条件表达式语法/引用/字面量类型校验
//	   （expression.go）；**调度与执行**（scheduler.go + nodes.go）：
//	   6 类节点（开始 / 结束 / 工具 / 条件判断 / 数据转换 / 技能）、并发调度、
//	   全局与节点级超时、取消、失败传播、逐节点痕迹、
//	   **条件节点的真分支**（出边标「是 / 否」，按落定结果选边，scheduler.go）。
//	❌ 未落地：通知 / 智能体两类节点 · **按 Output Schema 做表达式类型检查**
//	   （契约里没有 output_schema 字段，静态判不了"上游字段类型对不对"，
//	   只能运行到那一步按实际类型判）· **汇聚策略**（岔路合流时怎么合，
//	   P1-⑤；当前多上游语义见 scheduler.go 的"钉死"说明）·
//	   **画布连线编辑**（引擎已能跑岔路图，界面还只能画直线 —— 见 canvas.py
//	   的岔路防护：带岔路的图在画布上**只读**，保存会被拦）。
//
// ⚠️ 关于"保存通过了"：它现在**只代表这张图是合法的**（能跑），
// 不代表每个节点的参数一定齐 —— 目标与端口可以来自运行时输入，
// 那要跑起来才知道。这类"运行期才知道"的问题一律让节点**如实失败并说清**，
// 不静默跳过。
package workflow

import (
	"encoding/json"
	"fmt"
	"sort"
	"strings"
)

// 节点类型代号。**这是唯一出处**（设计 §5.6.2 的 10 类节点表）。
//
// ⚠️ 与界面上的中文名（`app/infrastructure/providers/specs/workflows.py` 的
// `NODE_TYPES`）是两份东西：这里是**落库代号**，那里是**显示名**。
// 本包不认识中文名，也不该认识（人话属于界面/服务层的措辞问题）。
const (
	NodeStart     = "start"
	NodeEnd       = "end"
	NodeTool      = "tool"
	NodeCondition = "condition"
	NodeTransform = "transform"
	NodeSkill     = "skill"
	NodeAgent     = "agent"
	NodeLoop      = "loop"
	NodeHTTP      = "http"
	NodeNotify    = "notify"
)

// KnownNodeTypes 是设计里**定义的**全部节点类型（10 类，顺序照 §5.6.2）。
var KnownNodeTypes = []string{
	NodeStart, NodeEnd, NodeTool, NodeCondition, NodeTransform,
	NodeSkill, NodeAgent, NodeLoop, NodeHTTP, NodeNotify,
}

// ImplementedNodeTypes 是**本批真的会执行**的节点类型（8 类）。
//
// 2026-09-22 所有者裁定（③）：第一版做 开始 / 结束 / 工具 / 条件判断 / 数据转换 ——
// 正好覆盖"工具 + 分支 + 报告导出"这条最有价值的流程。
// 2026-10-11 技能节点落地（所有者拍板"先做能开发的 3 个"批A）：技能中心已就绪，
// 技能节点 = 解析绑定工具后走与工具节点同一条执行通道（见 skill.go）。
// 2026-10-11 HTTP 节点落地（同日批B）：做成**内置工具**（`内置 httpreq`），
// 请求经任务声明的目标与端口走出站授权 —— "所有对外请求走统一出口"的红线
// 由任务通道继承（execHTTPNode 只编译参数，执行仍在唯一的工具通道）。
// 2026-10-11 循环节点落地（同日批C，A 形遍历）：`max_iterations` + 显式
// `truncate_policy`（first/sample）按 §5.6.4② 落进引擎，覆盖统计
// （truncated/covered/total）随产出信封走 —— 报告章节与「分批续跑」入口
// 属报告/运行模块，如实登记未做。
//
// 为什么剩下 2 类（`agent` / `notify`）**在保存时就拒绝**、而不是"存下来等以后支持"：
//
//	· `agent` —— **产品裁定不做**（2026-10-05 A-1，2026-10-12 复核维持）：工作流定位是
//	  **确定性编排**（每一步写死、可复现 —— 安全作业要能复盘）；要让 AI 自主跑目标走
//	  已有的**「智能体中心」**，两个模块职责分开更清楚。
//	  工程上另有一条同向的硬约束：agent 的产出是**自然语言**、没有"产出字段表"，而工作流的
//	  下游引用（`{{节点.output.字段}}`）靠字段表做**保存时**静态校验（见 schema.go）——
//	  它在这里**天然是末端节点**。
//	  ⚠️ 旧注释写的"`agent` 依赖智能体模块（**目前未开工**）"**已过期**：智能体中心
//	  2026-09-28 已交付（定义 + 运行 + 轨迹），10-02 补运行健壮性。别照旧话往下推。
//	· `notify` 平台还没有通知通道（站内/邮件/Webhook 一个都没有）；且工作流
//	  `trigger_type` 实测恒为 `manual`（只能手动点「运行」= 人一定在窗口前），
//	  所以顺序上要**先做"定时 / 自动触发"**，通知才谈得上。
//
// ⚠️ **2026-10-12 所有者裁定：这两类都不做，界面节点库也不再列出它们**
// （此前是"灰显、仍列出"，见 `app/infrastructure/providers/specs/workflows.py`）。
// 但本包的 `KnownNodeTypes` **保留 10 类不动** —— 老定义 / 导入文件里若含这两类，
// 核心要能说出"这个类型尚未实现"，而不是糊里糊涂报"这不是设计里定义的类型"。
var ImplementedNodeTypes = []string{
	NodeStart, NodeEnd, NodeTool, NodeCondition, NodeTransform,
	NodeSkill, NodeHTTP, NodeLoop,
}

var implementedSet = func() map[string]bool {
	m := make(map[string]bool, len(ImplementedNodeTypes))
	for _, t := range ImplementedNodeTypes {
		m[t] = true
	}
	return m
}()

var knownSet = func() map[string]bool {
	m := make(map[string]bool, len(KnownNodeTypes))
	for _, t := range KnownNodeTypes {
		m[t] = true
	}
	return m
}()

// IsKnownNodeType 判断代号是不是设计里定义过的（10 类之内）。
func IsKnownNodeType(t string) bool { return knownSet[t] }

// IsImplementedNodeType 判断代号是不是本批真的会跑的（5 类之内）。
func IsImplementedNodeType(t string) bool { return implementedSet[t] }

// Definition 是一张工作流的图（整图存一个 JSON，见 migrations/0016 的取舍说明）。
type Definition struct {
	// Inputs 是显式声明的运行输入。nil 表示旧定义没有声明输入，继续兼容
	// project_id/target/ports；非 nil（包括空数组）表示以声明为准。
	Inputs *[]InputDefinition `json:"inputs,omitempty"`
	// Nodes 节点。⚠️ 顺序**仍然有意义**：它是"按顺序连链"兼容路径的依据
	//（界面在没有显式 edges 时按顺序连链；自由画布批③起摆位由每个节点的
	//  Position 决定，顺序不再等于界面上的先后 —— 两者自此是两件事）。
	Nodes []Node `json:"nodes"`
	// Edges 有向边，每条是 [从, 到] 两个节点 id；条件节点的出边可以带第三个
	// 元素作为分支标注（`["c1","a","是"]` / `["c1","b","否"]`）—— 这就是
	// 真分支：条件成立走「是」那条，不成立走「否」那条。
	// ⚠️ 用 `[][]string` 而不是结构体：设计 §5.6.3 的定义示例就是
	// `"edges": [["n1","n2"], ...]`，契约形状以设计为准；标签是**追加的
	// 第三个元素**而不是改结构 —— 旧图（纯二元组）一个字节都不用动。
	Edges [][]string `json:"edges"`
	// Variables 图级变量（本批只存不用，表达式引擎属第二批）。
	Variables map[string]any `json:"variables,omitempty"`
}

// 条件节点出边的分支标注。**规范形式是中文**（「是」/「否」）—— 定义 JSON
// 会被导出成文件（P0-②），人要能手写；英文变体（true/false/yes/no）在
// NormalizeBranchLabel 一处收编，别处只认规范值。
const (
	BranchYes = "是"
	BranchNo  = "否"
)

// NormalizeBranchLabel 把边标签折算成规范形式。
//
//	""            → ("", true)   没有标签（普通顺序边，不是错）
//	是/true/yes/y → (BranchYes, true)
//	否/false/no/n → (BranchNo, true)
//	其他          → ("", false)  认不得 —— 由校验报错，调度器**不猜**
//
// 大小写不敏感、首尾空白忽略：定义是能被人手写的东西，别让人为大小写重存一遍。
func NormalizeBranchLabel(raw string) (string, bool) {
	switch strings.ToLower(strings.TrimSpace(raw)) {
	case "":
		return "", true
	case "是", "true", "yes", "y":
		return BranchYes, true
	case "否", "false", "no", "n":
		return BranchNo, true
	}
	return "", false
}

// EdgeKey 标出一条边（from → to）。Graph.Labels 用它查一条边的分支标注。
type EdgeKey struct{ From, To string }

// Node 是一个节点。
type Node struct {
	ID    string `json:"id"`
	Type  string `json:"type"`
	Title string `json:"title,omitempty"`
	// Config 各类型自定的配置：工具节点放 `tool`、条件节点放 `expression`。
	// 用 map 而不是为每类节点加字段 —— 加一类节点不必改结构（同 0016 的取舍）。
	Config map[string]any `json:"config,omitempty"`
	// Position 节点在画布上的摆放坐标（自由画布批③，2026-10-09）。
	// **界面元数据**：引擎一行都不读它 —— 它在这里是因为保存时核心会把定义
	// **重新序列化**（去掉客户端多传的字段），"没进结构的字段=会被丢掉"，
	// 而摆位必须随定义存下来（导出/导入/换机都要带得走）。
	// nil = 旧图（没有坐标）→ 界面首次打开时自动排布，一旦保存即带上。
	Position *NodePosition `json:"position,omitempty"`
	// Width 节点在画布上的宽度（像素，2026-10-12）。与 Position 同一条纪律：
	// **界面元数据**，引擎不读；进结构是因为重序列化会丢掉结构外的字段，
	// 而使用者手动拖宽的节点块必须随定义存下来。0 = 界面按内容自适应宽。
	Width int `json:"width,omitempty"`
}

// NodePosition 是节点在画布上的摆放坐标（像素；画布内容区左上为原点）。
type NodePosition struct {
	X int `json:"x"`
	Y int `json:"y"`
}

// ConfigString 取一个字符串配置项（缺 / 类型不对都算没有）。
func (n Node) ConfigString(key string) string {
	v, ok := n.Config[key]
	if !ok {
		return ""
	}
	s, _ := v.(string)
	return s
}

// Expression 取节点上的表达式。
//
// 两个键在这里**一处**兼容，别处不再各认一个：
//
//	`expression` —— 本项目契约与界面用的（proto 文件头的定义示例）
//	`expr`       —— 设计方案 §5.6.3 的定义示例用的（`{"type":"condition","expr":"…"}`）
//
// 只认一个的话，会出现"照设计文档写的图存得进去、跑起来说没填表达式"
// 或反过来"界面保存的图、照设计写的导入读不出来"。**兼容只在这一处**。
func (n Node) Expression() string {
	if v := strings.TrimSpace(n.ConfigString("expression")); v != "" {
		return v
	}
	return strings.TrimSpace(n.ConfigString("expr"))
}

// 失败传播策略（设计 §5.6.7"节点级可配"）。
const (
	// OnFailureSkip 跳过继续（默认）：失败节点的**下游整支**置 skipped，其余分支照跑。
	OnFailureSkip = "skip"
	// OnFailureStop 阻塞停止：整个运行判失败，不再往下跑。
	OnFailureStop = "stop"
)

// OnFailure 取失败传播策略（认不得的一律按默认 skip —— 与"存进去的就是会执行的"
// 相比，这里宁可宽容：这个字段是配置项，不是白名单）。
func (n Node) OnFailure() string {
	if n.ConfigString("on_failure") == OnFailureStop {
		return OnFailureStop
	}
	return OnFailureSkip
}

// ParseDefinition 解析一段定义 JSON。
//
// 解析失败**不 return error**：解析失败也是校验结论的一种，走同一份 Issue 清单，
// 界面就不必为"解析炸了"与"校验没过"分两条路处理。
func ParseDefinition(raw string) (*Definition, []Issue) {
	text := strings.TrimSpace(raw)
	if text == "" {
		// 空定义**合法**：新建出来的就是一张空画布（保存前当然可以什么都没有）。
		return &Definition{}, nil
	}
	var def Definition
	dec := json.NewDecoder(strings.NewReader(text))
	if err := dec.Decode(&def); err != nil {
		return nil, []Issue{{Code: CodeInvalid,
			Message: fmt.Sprintf("工作流定义不是合法 JSON：%v", err)}}
	}
	return &def, nil
}

// Graph 是索引过的一张图（邻接表 + 入度），调度与校验共用。
type Graph struct {
	Def     *Definition
	Nodes   map[string]Node
	Order   []string // 节点 id 的原始顺序（画布顺序）
	Out     map[string][]string
	In      map[string][]string
	InDeg   map[string]int
	Indexer map[string]int // id → 在 Order 里的下标
	// Labels 边的分支标注（只存非空的规范值「是」/「否」）。
	// 查不到 = 普通顺序边。**调度与校验都从这里读**，谁都不许自己再拆一遍
	// Edges 原始数组 —— 标签的折算规则只活在 NormalizeBranchLabel 一处。
	Labels map[EdgeKey]string
	// SkillTools 技能节点 id → 它绑定的工具标识（技能批，2026-10-11）。
	// **解析只发生一次**（Graph.annotateSkills，由校验 / 调度 / 服务层在拿到
	// SkillChecker 的地方调用），字段表、风险汇总、执行三处都从这里读 ——
	// 各自解析一遍就是三份会漂移的判据。解析失败的节点不在此表（字段表
	// 查不到 → 静态检查跳过；该拦的由校验错误清单拦）。
	SkillTools map[string]string
}

// Index 建索引。调用前应先跑过 ParseDefinition。
func (d *Definition) Index() *Graph {
	g := &Graph{
		Def:        d,
		Nodes:      make(map[string]Node, len(d.Nodes)),
		Order:      make([]string, 0, len(d.Nodes)),
		Out:        map[string][]string{},
		In:         map[string][]string{},
		InDeg:      map[string]int{},
		Indexer:    make(map[string]int, len(d.Nodes)),
		Labels:     map[EdgeKey]string{},
		SkillTools: map[string]string{},
	}
	for i, n := range d.Nodes {
		g.Order = append(g.Order, n.ID)
		g.Nodes[n.ID] = n
		g.Indexer[n.ID] = i
		g.InDeg[n.ID] = 0
	}
	for _, e := range d.Edges {
		// 长度不对的边由校验负责报出来，这里不猜；带标签的三元组照常入图，
		// 标签折算失败也照常入图（无标签边）—— 报错是校验的事，索引不拦执行。
		if len(e) < 2 {
			continue
		}
		from, to := e[0], e[1]
		g.Out[from] = append(g.Out[from], to)
		g.In[to] = append(g.In[to], from)
		g.InDeg[to]++
		if len(e) >= 3 {
			if label, ok := NormalizeBranchLabel(e[2]); ok && label != "" {
				g.Labels[EdgeKey{from, to}] = label
			}
		}
	}
	return g
}

// ConditionBranches 返回条件节点的出边按分支分桶后的去向：
// yesTo 是"条件成立才走"的边（含**无标签**的旧"门"边 —— 门就是只有一边的
// 成立路），noTo 是"条件不成立才走"的边。
//
// ⚠️ **校验与调度必须调这一个函数**来分岔：校验拿它查"两条出边必须一是一否"，
// 调度拿它决定"这次走哪条"。各写一份的话，迟早出现"校验说能存、跑起来
// 分岔分得不一样"。
func (g *Graph) ConditionBranches(id string) (yesTo, noTo []string) {
	for _, to := range g.Out[id] {
		if g.Labels[EdgeKey{id, to}] == BranchNo {
			noTo = append(noTo, to)
		} else {
			yesTo = append(yesTo, to)
		}
	}
	return yesTo, noTo
}

// Roots 返回入度为 0 的节点（画布的起点候选），按画布顺序。
func (g *Graph) Roots() []string {
	out := []string{}
	for _, id := range g.Order {
		if g.InDeg[id] == 0 {
			out = append(out, id)
		}
	}
	return out
}

// StartNodes 返回这次运行**从哪些节点开始**。
//
// 判据（设计 §5.6.3 的宽容设计）：
//
//	① 有**恰好一个**显式 start 节点 → 从它开始（这是正常情形）；
//	② 有多个 start 节点 → 全部作为起点（"多个起点"本身是校验错误，
//	   但调度不能因此空转；跑起来如实把每个都跑到，报错交给校验）；
//	③ 没有 start 节点 → 退回"入度为 0 的节点"（手画的图常见）。
//
// ⚠️ **校验与调度必须调这一个函数**（validate 的"孤立节点"判定也用它）。
// 如果校验按"入度为 0"、调度按"显式 start"，两边对"哪些节点会跑到"的判断
// 就会不一样 —— 使用者看到的是"校验说没问题、跑起来却少跑了几个节点"。
func (g *Graph) StartNodes() []string {
	starts := []string{}
	for _, id := range g.Order {
		if g.Nodes[id].Type == NodeStart {
			starts = append(starts, id)
		}
	}
	if len(starts) > 0 {
		return starts
	}
	return g.Roots()
}

// Unreachable 返回从起点出发走不到的节点（按画布顺序，稳定可复现）。
//
// ⚠️ 这是**提醒**不是错误：画布上先加节点、后连线是常态，
// 而"保存"必须允许中间状态存在（否则每加一个节点都要先连上线才能存）。
//
// 起点的取法**与调度同源**（见 StartNodes）。
func (g *Graph) Unreachable() []string {
	if len(g.Nodes) == 0 {
		return nil
	}
	roots := g.StartNodes()
	if len(roots) == 0 {
		return nil // 每个节点都有上游（多半是环），环检测会报，这里不重复说
	}
	vis := map[string]bool{}
	var walk func(id string)
	walk = func(id string) {
		if vis[id] {
			return
		}
		vis[id] = true
		for _, next := range g.Out[id] {
			if g.nodesKnown(next) {
				walk(next)
			}
		}
	}
	for _, r := range roots {
		walk(r)
	}
	out := []string{}
	for _, id := range g.SortedNodeIDs() {
		if !vis[id] {
			out = append(out, id)
		}
	}
	return out
}

// Downstream 返回从一个节点出发能走到（含间接）的全部下游节点，按画布顺序。
// 用于失败传播：一个节点失败/条件不成立时，它下游整支都要置 skipped。
func (g *Graph) Downstream(id string) []string {
	seen := map[string]bool{}
	var walk func(cur string)
	walk = func(cur string) {
		for _, next := range g.Out[cur] {
			if !g.nodesKnown(next) || seen[next] {
				continue
			}
			seen[next] = true
			walk(next)
		}
	}
	walk(id)
	out := []string{}
	for _, nid := range g.SortedNodeIDs() {
		if seen[nid] {
			out = append(out, nid)
		}
	}
	return out
}

// SortedNodeIDs 返回按画布顺序排好的 id（校验用的遍历顺序，稳定可复现 ——
// 不排序就会让同一张图在不同运行下报出不同的第一条错误）。
func (g *Graph) SortedNodeIDs() []string {
	out := append([]string(nil), g.Order...)
	sort.Strings(out)
	return out
}
