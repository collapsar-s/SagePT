package server

import (
	"fmt"
	"strings"

	"github.com/sagept/sagept/core/internal/tools"
)

// toolUnusableReason 把"工具不可用"的两种**带知识含量**的结论翻成人话。
//
// ## 为什么单独成一个函数
//
// 建任务（`task.go`）与工作流的保存校验（`workflow.go`）都会碰到这两个结论，
// 而它们的人话里带着**知识**，不是随口一句：
//
//   - 「已禁用」要告诉使用者**去哪个页面**启用它（工具与集成 → 外部工具）——
//     只说"已禁用"，他要自己去猜在哪启用；
//   - 「类型不在支持清单」要列出**当前白名单**，而且必须从
//     `tools.ExternalKinds` 取、**不写死**（曾经写死成三项，加 `nuclei` 之后
//     那句话就成了假话：告诉使用者 nuclei 不在支持清单，而白名单里明明有它）。
//
// 各写一份的话，改一处忘一处的后果是"同一个工具在两个入口给出不同说法"，
// 而使用者会以为是两个不同的问题。
//
// ## 为什么 `VerdictUnknown` 不在统一之列
//
// "根本没登记"那句话要带**调用场景**（"才能创建任务" / "才能加进工作流"），
// 而措辞属于调用方 —— `tools/resolve.go` 明文写了这个分工：
// 判定本体在叶子包，**"怎么说"留在调用方**。所以本函数对 Unknown 只给一个
// 中性短语，需要带场景的入口自行拼。
func toolUnusableReason(name string, entry tools.ExternalEntry, verdict tools.Verdict) string {
	switch verdict {
	case tools.VerdictDisabled:
		return fmt.Sprintf("「%s」已禁用：先在「工具与集成 → 外部工具」里启用它", entry.Name)
	case tools.VerdictBadKind:
		return fmt.Sprintf("「%s」的类型「%s」不在支持清单（%s）",
			entry.Name, entry.Kind, strings.Join(tools.ExternalKinds, " / "))
	default:
		return fmt.Sprintf("「%s」没有登记", name)
	}
}
