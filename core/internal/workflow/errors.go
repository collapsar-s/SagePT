package workflow

import "fmt"

// 本包的错误码。**它们是契约的一部分**：界面按码分类提示，验收按码写断言，
// 所以改动要当成破坏性变更对待。
//
// ⚠️ 校验阶段的码（WORKFLOW_INVALID / CYCLE / UNKNOWN_TOOL / NOT_IMPLEMENTED /
// MISSING_PARAM）声明在 validate.go；这里放**表达式与运行期**的码。
const (
	// CodeExprInvalid 条件表达式语法不对（写错了、括号没闭合、用了不支持的语法）。
	CodeExprInvalid = "WORKFLOW_EXPR_INVALID"
	// CodeTypeMismatch 表达式里把两种类型放在一起比（典型：`"0" > 0`）。
	CodeTypeMismatch = "WORKFLOW_TYPE_MISMATCH"
	// CodeRefUnknown 引用了一个不存在的东西（`{{n9.output.x}}` 而图上没有 n9）。
	CodeRefUnknown = "WORKFLOW_REF_UNKNOWN"
	// CodeRefMissing 引用合法但取不到值（节点还没跑 / 字段不存在）。
	CodeRefMissing = "WORKFLOW_REF_MISSING"
	// CodeNodeMissingParam 运行期发现节点缺必填配置（保存时的校验拦过一次，
	// 但工具可用性等条件可能在保存之后变化，所以运行前会再校验一次）。
	CodeNodeMissingParam = "WORKFLOW_MISSING_PARAM"
)

// Error 是本包的运行期/表达式错误：**带码 + 人话**。
//
// 为什么不全用 `fmt.Errorf`：码要一路透到界面（界面按码分类提示）、
// 透到 `workflow_runs.error` 的 JSON 里（问题可回看），
// 还能被验收断言按码钉住（只断言"有错"是弱断言，改坏了也绿）。
type Error struct {
	Code    string
	Message string
}

func (e *Error) Error() string { return e.Message }

// Errorf 造一个带码的错误。
func Errorf(code, format string, args ...any) *Error {
	return &Error{Code: code, Message: fmt.Sprintf(format, args...)}
}

// AsError 把任意 error 折成本包的 Error（认不得的一律折成运行期错误）。
func AsError(err error) *Error {
	if err == nil {
		return nil
	}
	if e, ok := err.(*Error); ok {
		return e
	}
	return &Error{Code: CodeRuntime, Message: err.Error()}
}

// CodeRuntime 是"运行时才可能知道"的失败（建任务被拒、工具执行失败…）。
// 它的 Message 永远是**上游的原话**，不在这里另编一句。
const CodeRuntime = "WORKFLOW_RUNTIME"

// CodeSchemaMismatch 工具节点的实际产出与登记的字段表不符
// （多字段 / 缺必填字段 / 类型不对 —— 见 schema.go 的说明）。
const CodeSchemaMismatch = "WORKFLOW_SCHEMA_MISMATCH"
