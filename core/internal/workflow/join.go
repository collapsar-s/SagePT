package workflow

import (
	"fmt"
	"strings"
)

// ============================================================================
// 汇聚策略（P1-⑤，2026-10-11）
//
// ## 解决什么问题
//
// 两条岔路重新汇进同一个节点（多入边）时，`{{previous.*}}` 指的是"最近一个
// 跑完的节点" —— 并发跑（MaxParallel=4）下谁先落定说不准，同一张图两次运行
// 可能拿到不同的数据。汇聚策略把"汇到一起时拿什么"变成节点上的**显式配置**，
// 四种口径全部按**连线顺序**结算，同一张图两次运行结果一致。
//
// ## 四种口径
//
//	all_merge（默认，空配置也是它）：所有活路上游的产出合成一个信封 ——
//	  {kind, strategy, upstreams:[{node,title,output}…], output:[…]}，
//	  顶层键按连线顺序 first-wins（{{previous.count}} = 第一条活路的 count）；
//	last：取连线顺序**最后**一条活路上游的产出原样；
//	first_non_empty：取第一个产出**非空**的上游原样（都空 = 第一个）；
//	fail_fast：任一活路上游**失败** → 汇聚点自己判失败（人话点名哪个上游），
//	  不再默默跳过 —— "停"是显式的，看得见原因。
//
// ## 落库形状与生效范围
//
// 配置键 `join_strategy`，取值必须是四个代号之一（空 = all_merge）；未知代号
// 保存时被拒（validate.go）。只在**多入边**节点生效；单入边节点配了不报错也
// 不生效（先把策略写上、再把第二条线连上，是正常编辑顺序，不该被拦）。
//
// ## 与失败传播的关系
//
// 上游失败/被跳过时，普通下游整支跳过（scheduler.go 的 `!proceed` 路径）；
// 汇聚点**不在那条路上跳**——它等所有活路上游落定，在派发处按策略结算：
// 非 fail_fast 策略看到失败上游照样跳过（不带病合并），fail_fast 则把
// 汇聚点自己判失败。一条腿没走到（条件剪边）不算失败，汇聚点等剩下的活路。
// ============================================================================

const (
	JoinAllMerge      = "all_merge"
	JoinLast          = "last"
	JoinFirstNonEmpty = "first_non_empty"
	JoinFailFast      = "fail_fast"
)

// joinStrategies 是合法值表（校验与调度共用这一份 —— 各写一份就会漂移）。
var joinStrategies = map[string]bool{
	JoinAllMerge:      true,
	JoinLast:          true,
	JoinFirstNonEmpty: true,
	JoinFailFast:      true,
}

// JoinStrategy 读一个节点的汇聚策略（空 = 默认全合并）。
//
// 未知代号按 all_merge 兜底：校验会在保存时拦下未知值，运行期不该见到它；
// 真见到了（历史数据手工改库）按默认口径跑 —— "存进去的就是会执行的"，
// 不能因为读不出一个配置就挂在中途。
func JoinStrategy(n Node) string {
	s := strings.ToLower(strings.TrimSpace(n.ConfigString("join_strategy")))
	if s == "" || !joinStrategies[s] {
		return JoinAllMerge
	}
	return s
}

// ValidateJoinStrategy 校验一个节点的汇聚策略配置（保存时调）。
// 空 = 默认，合法；认不得的代号当场报错 —— 不认识还放进去，跑起来就是猜。
func ValidateJoinStrategy(n Node) *Error {
	raw := strings.TrimSpace(n.ConfigString("join_strategy"))
	if raw == "" {
		return nil
	}
	if !joinStrategies[strings.ToLower(raw)] {
		return &Error{Code: CodeMissingParam, Message: fmt.Sprintf(
			"节点「%s」的汇聚策略「%s」不认识（可选：%s / %s / %s / %s）",
			n.ID, raw, JoinAllMerge, JoinLast, JoinFirstNonEmpty, JoinFailFast)}
	}
	return nil
}

// JoinUpstream 是一条活路上游的产出（调度器按连线顺序排好）。
type JoinUpstream struct {
	NodeID string
	Title  string
	Output map[string]any
}

// MergeUpstreams 按策略把活路上游的产出合成汇聚点看到的 `previous`。
//
// 纯函数：同样的输入永远返回同样的结果 —— 汇聚的确定性由它保证。
// 返回 nil 表示没有可用的上游数据（调用方不该让节点带空数据跑）。
func MergeUpstreams(strategy string, ups []JoinUpstream) map[string]any {
	if len(ups) == 0 {
		return nil
	}
	switch strategy {
	case JoinLast:
		return cloneOutput(ups[len(ups)-1].Output)
	case JoinFirstNonEmpty:
		for _, u := range ups {
			if len(u.Output) > 0 {
				return cloneOutput(u.Output)
			}
		}
		return cloneOutput(ups[0].Output)
	default: // all_merge（未知代号兜底也是它，见 JoinStrategy）
		merged := map[string]any{
			"kind":      "join",
			"strategy":  JoinAllMerge,
			"upstreams": upstreamSummaries(ups),
			"output":    upstreamOutputList(ups),
		}
		// 顶层键 first-wins：{{previous.count}} 这类引用拿**第一条活路**的值。
		// 公共键（tool/target/status/…）从此确定 —— 不再是"谁最后跑完听谁的"。
		// kind/strategy/upstreams/output 四个保留键不参与覆盖（信封的"说明书"
		// 必须完整：上游合过什么、按什么策略合的，复盘时要从信封里读得出来）。
		for _, u := range ups {
			for k, v := range u.Output {
				if _, exists := merged[k]; !exists {
					merged[k] = v
				}
			}
		}
		return merged
	}
}

// cloneOutput 深拷贝一份上游产出（合并结果会被多个 {{引用}} 走 deep 路径，
// 上游信封本身还在被协调协程引用，不能递出去共享）。
func cloneOutput(m map[string]any) map[string]any {
	if m == nil {
		return map[string]any{}
	}
	cp, _ := cloneValue(m).(map[string]any)
	return cp
}

// upstreamSummaries / upstreamOutputList 是 all_merge 信封的两个明细块：
// 前者带"谁产的"（node id + 标题），后者只留产出本身（按连线顺序对齐）。
func upstreamSummaries(ups []JoinUpstream) []map[string]any {
	out := make([]map[string]any, 0, len(ups))
	for _, u := range ups {
		out = append(out, map[string]any{
			"node": u.NodeID, "title": u.Title, "output": cloneOutput(u.Output),
		})
	}
	return out
}

func upstreamOutputList(ups []JoinUpstream) []any {
	out := make([]any, 0, len(ups))
	for _, u := range ups {
		out = append(out, cloneOutput(u.Output))
	}
	return out
}
