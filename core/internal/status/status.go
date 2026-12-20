// Package status 实现设计方案 V6.2 §5.12.1「统一错误模型」。
//
// 为什么单独成包：审计、限速各层都要报错，若各报各的格式，
// 界面就没法统一处置（比如「可重试」这个判断）。所以错误码只有一份定义。
//
// 约定：成功时 Error 为 nil；失败时 *Error 一定带 code 与 category。
package status

import (
	"fmt"
)

// 错误分类（设计方案 §5.12.1 的 category 取值，顺序不变）
const (
	CategoryValidation = "validation" // 参数不合法
	CategoryPermission = "permission" // 权限不足
	CategoryRate       = "rate"       // 限速
	CategoryResource   = "resource"   // 资源（队列满 / 工具不可用 / 插件哈希）
	CategoryExecution  = "execution"  // 执行
	CategoryInternal   = "internal"   // 内部错误
)

// 错误码（设计方案 §5.12.1 的核心错误码表）。
const (
	CodeInvalidArgument          = "INVALID_ARGUMENT"
	CodePermissionDenied         = "PERMISSION_DENIED"
	CodeRateLimitedTask          = "RATE_LIMITED_TASK"
	CodeRateLimitedTarget        = "RATE_LIMITED_TARGET"
	CodeRateLimitedLLM           = "RATE_LIMITED_LLM"
	CodeQueueFull                = "QUEUE_FULL"
	CodeToolUnavailable          = "TOOL_UNAVAILABLE"
	CodePluginHashMismatch       = "PLUGIN_HASH_MISMATCH"
	CodeOutboundProxyUnavailable = "OUTBOUND_PROXY_UNAVAILABLE"
	CodeAuditDegraded            = "AUDIT_DEGRADED"
	CodeVectorBackendUnavailable = "VECTOR_BACKEND_UNAVAILABLE"
	CodeExecutionFailed          = "EXECUTION_FAILED"
	CodeTaskCancelled            = "TASK_CANCELLED"
	CodeTaskTimeout              = "TASK_TIMEOUT"
	CodeInternalError            = "INTERNAL_ERROR"
	CodeNotFound                 = "NOT_FOUND"
	CodeAlreadyExists            = "ALREADY_EXISTS"
	CodeConflict                 = "CONFLICT"

	// CodeNotImplemented 是本仓库新增的码，不在 §5.12.1 原表内。
	// 用途：proto 契约已定、但对应能力还没落地时，**诚实地报告"还没做"** ——
	// 绝不能用空数据假装成功（本项目两条不可违反的原则之一）。
	CodeNotImplemented = "NOT_IMPLEMENTED"

	// CodeEvidenceRequired / CodeInvalidTransition 同样是本仓库新增的码。
	// 用途：漏洞生命周期（§6.2.5）的两条强制校验 ——
	// 「转待确认必须有可复现证据」与「非法状态跳转」。
	// §6.2.5 给了这两个错误的**名字**（ErrEvidenceRequired / ErrInvalidTransition）
	// 却没给错误码，这里按名字配码，并已回写进 §5.12.1 的码表（文档与代码一致）。
	CodeEvidenceRequired  = "EVIDENCE_REQUIRED"
	CodeInvalidTransition = "INVALID_TRANSITION"

	// 授权 / 审批相关错误码（0040 授权基线一期）。
	CodeAuthorizationDenied = "AUTHORIZATION_DENIED"
	CodeAuthorizationStale  = "AUTHORIZATION_STALE"
	CodeApprovalRequired    = "APPROVAL_REQUIRED"
	CodeApprovalInvalid     = "APPROVAL_INVALID"

	// 项目作用域相关错误码。
	CodeProjectScopeRequired         = "PROJECT_SCOPE_REQUIRED"
	CodeProjectScopeClosed           = "PROJECT_SCOPE_CLOSED"
	CodeProjectArchived              = "PROJECT_ARCHIVED"
	CodeProjectObjectNotFound        = "PROJECT_OBJECT_NOT_FOUND"
	CodePlatformScopeRejected        = "PLATFORM_SCOPE_REJECTED"
	CodeProjectScopeMismatch         = "PROJECT_SCOPE_MISMATCH"
	CodeProjectCapabilityUnavailable = "PROJECT_CAPABILITY_UNAVAILABLE"
	CodeIsolationMigrationRequired   = "ISOLATION_MIGRATION_REQUIRED"
	CodeGlobalBusinessScopeRemoved   = "GLOBAL_BUSINESS_SCOPE_REMOVED"
	CodeMethodAccessUnclassified     = "METHOD_ACCESS_UNCLASSIFIED"
)

// Error 是跨层统一的错误类型。上层（gRPC server / JSON-RPC）把它翻译成 Status。
type Error struct {
	Code      string
	Message   string
	Category  string
	Retryable bool
	Details   map[string]string
}

func (e *Error) Error() string {
	if len(e.Details) == 0 {
		return fmt.Sprintf("%s: %s", e.Code, e.Message)
	}
	return fmt.Sprintf("%s: %s %v", e.Code, e.Message, e.Details)
}

// HumanMessage 取错误的**人话部分**（不带 `错误码:` 前缀），给界面直接展示用。
//
// 场景：核心把校验失败逐条报给界面（例：导入预检的坏条目原因），
// 界面要的是「工具「XSS 平台」没有命令条目」这种人话，
// 而不是 `INVALID_ARGUMENT: 工具条目缺少工具名` 这种带机器码的串。
//
// 非 *Error 原样返回 err.Error()（**不吞信息**）；err 为 nil 返回空串。
// ⚠️ 仅用于展示：它会**丢弃 Details** —— 要靠 Details 做分支的调用方别用它。
func HumanMessage(err error) string {
	if err == nil {
		return ""
	}
	if e, ok := err.(*Error); ok {
		return e.Message
	}
	return err.Error()
}

// Is 让 errors.Is 能按错误码比较，便于上层分支处置。
func (e *Error) Is(target error) bool {
	other, ok := target.(*Error)
	return ok && other.Code == e.Code
}

// WithDetail 返回一个带附加上下文的副本。刻意返回副本而不是就地改 ——
// 预定义错误是包级变量，就地改会串味到别的调用方。
func (e *Error) WithDetail(key, value string) *Error {
	clone := *e
	clone.Details = make(map[string]string, len(e.Details)+1)
	for k, v := range e.Details {
		clone.Details[k] = v
	}
	clone.Details[key] = value
	return &clone
}

// WithMessage 替换说明文字（错误码与分类保持不变）。
func (e *Error) WithMessage(format string, args ...any) *Error {
	clone := *e
	clone.Message = fmt.Sprintf(format, args...)
	return &clone
}

// As 把任意 error 归一化成 *Error。非本包错误一律落到 INTERNAL_ERROR。
func As(err error) *Error {
	if err == nil {
		return nil
	}
	if e, ok := err.(*Error); ok {
		return e
	}
	return Internal("%s", err.Error())
}

func newError(code, message, category string, retryable bool) *Error {
	return &Error{Code: code, Message: message, Category: category, Retryable: retryable}
}

// ---------------------------------------------------------------- 预定义错误

func InvalidArgument(format string, args ...any) *Error {
	return newError(CodeInvalidArgument, fmt.Sprintf(format, args...), CategoryValidation, false)
}

func NotFound(format string, args ...any) *Error {
	return newError(CodeNotFound, fmt.Sprintf(format, args...), CategoryValidation, false)
}

func AlreadyExists(format string, args ...any) *Error {
	return newError(CodeAlreadyExists, fmt.Sprintf(format, args...), CategoryValidation, false)
}

func Conflict(format string, args ...any) *Error {
	return newError(CodeConflict, fmt.Sprintf(format, args...), CategoryValidation, false)
}

// ProjectArchived —— 归档后的项目对建任务一律拒绝（所有者 2026-09-18 定案）。
// 归档的语义是"只读留档"：绕过这道检查就能给死项目挂任务，
// 将来工作流 / AI 批量引用项目时就会把已归档项目当合法目标。
// ProjectArchived 归档项目上的写操作被拒。
//
// ⚠️ `what` 是"想做什么"的人话短语（"新建任务" / "登记漏洞" / "编辑漏洞"…），
// **必须传**。原因：这条错误被 5 个不同入口共用，早先写死成"不能新建任务"，
// 于是**编辑漏洞的人会看到"项目已归档，不能新建任务"** —— 他会以为点错了地方，
// 而不是明白"这个项目归档了、所以改不动"。
// 设成必填参数而不是带默认值：漏传会**编译不过**，逼调用点想清楚这句话该怎么说。
func ProjectArchived(projectID, what string) *Error {
	e := newError(CodeConflict, "项目已归档，不能"+what, CategoryValidation, false)
	return e.WithDetail("project_id", projectID)
}

func QueueFull() *Error {
	return newError(CodeQueueFull, "任务队列已满，请等当前任务完成", CategoryResource, true)
}

func AuditDegraded(reason string) *Error {
	e := newError(CodeAuditDegraded, "审计链异常降级", CategoryResource, false)
	return e.WithDetail("reason", reason)
}

func OutboundProxyUnavailable(reason string) *Error {
	e := newError(CodeOutboundProxyUnavailable, "出站代理不可用", CategoryResource, true)
	return e.WithDetail("reason", reason)
}

func Internal(format string, args ...any) *Error {
	return newError(CodeInternalError, fmt.Sprintf(format, args...), CategoryInternal, false)
}

// NotImplemented 用于「契约已定、能力未落地」，必须带清楚说明。
func NotImplemented(what string) *Error {
	return newError(CodeNotImplemented, fmt.Sprintf("%s 尚未落地（契约已定，能力待实现）", what), CategoryInternal, false)
}

// EvidenceRequired —— 转「待确认」时证据不齐备（§6.2.5 的核心原则：证据门槛）。
//
// 这不是"参数没填全"这类形式问题，而是设计里最看重的一条实质约束：
// 没有可复现证据的漏洞，报告经不起复现。所以单独一个码，界面能专门说清要补什么。
func EvidenceRequired(format string, args ...any) *Error {
	return newError(CodeEvidenceRequired, fmt.Sprintf(format, args...), CategoryValidation, false)
}

// InvalidTransition —— 非法状态跳转。
//
// 带上 from / to 两个 detail：界面据此能说清"从哪到哪不行"，
// 而不是只能回一句笼统的"操作失败"。
func InvalidTransition(from, to, format string, args ...any) *Error {
	e := newError(CodeInvalidTransition, fmt.Sprintf(format, args...), CategoryValidation, false)
	return e.WithDetail("from", from).WithDetail("to", to)
}

// AuthorizationDenied 表示授权守卫的裁决为拒绝（基线缺失、范围外、预算超限等）。
func AuthorizationDenied(reasonCode, format string, args ...any) *Error {
	e := newError(CodeAuthorizationDenied, fmt.Sprintf(format, args...), CategoryPermission, false)
	if reasonCode != "" {
		e = e.WithDetail("reason_code", reasonCode)
	}
	return e
}

// AuthorizationStale 表示原授权决定/基线已失效，必须派生新尝试重新授权。
func AuthorizationStale(reasonCode, format string, args ...any) *Error {
	e := newError(CodeAuthorizationStale, fmt.Sprintf(format, args...), CategoryPermission, false)
	if reasonCode != "" {
		e = e.WithDetail("reason_code", reasonCode)
	}
	return e
}

// ApprovalRequired 表示该尝试必须完成人工审批后才能开始执行。
func ApprovalRequired(format string, args ...any) *Error {
	return newError(CodeApprovalRequired, fmt.Sprintf(format, args...), CategoryPermission, false)
}

// ApprovalInvalid 表示审批单未通过、已过期、已撤销或已被消费。
func ApprovalInvalid(format string, args ...any) *Error {
	return newError(CodeApprovalInvalid, fmt.Sprintf(format, args...), CategoryPermission, false)
}

// ProjectScopeRequired 表示项目业务方法没有携带核心签发的活动作用域。
func ProjectScopeRequired(format string, args ...any) *Error {
	return newError(CodeProjectScopeRequired, fmt.Sprintf(format, args...), CategoryPermission, false)
}

// ProjectScopeClosed 表示作用域已关闭、过期、被撤销或窗口绑定不匹配。
func ProjectScopeClosed(format string, args ...any) *Error {
	return newError(CodeProjectScopeClosed, fmt.Sprintf(format, args...), CategoryPermission, false)
}

// ProjectArchivedError 表示归档项目不能签发新作用域或继续派发动作。
func ProjectArchivedError(format string, args ...any) *Error {
	return newError(CodeProjectArchived, fmt.Sprintf(format, args...), CategoryPermission, false)
}

// ProjectObjectNotFound 同时覆盖对象不存在和对象属于另一项目，不泄漏差异。
func ProjectObjectNotFound(format string, args ...any) *Error {
	return newError(CodeProjectObjectNotFound, fmt.Sprintf(format, args...), CategoryValidation, false)
}

// PlatformScopeRejected 表示平台方法携带项目作用域，或平台路径试图读取项目业务对象。
func PlatformScopeRejected(format string, args ...any) *Error {
	return newError(CodePlatformScopeRejected, fmt.Sprintf(format, args...), CategoryPermission, false)
}

// ProjectScopeMismatch 表示请求体或嵌套引用选择了当前项目以外的对象。
func ProjectScopeMismatch(format string, args ...any) *Error {
	return newError(CodeProjectScopeMismatch, fmt.Sprintf(format, args...), CategoryPermission, false)
}

// ProjectCapabilityUnavailable 表示 P1 已关闭尚未完成项目化改造的旧能力入口。
func ProjectCapabilityUnavailable(capability string) *Error {
	return newError(
		CodeProjectCapabilityUnavailable,
		fmt.Sprintf("%s 在项目作用域改造完成前不可用", capability),
		CategoryPermission,
		false,
	)
}

// IsolationMigrationRequired 表示旧数据隔离迁移尚未完成，不能回落到旧全局查询。
func IsolationMigrationRequired(format string, args ...any) *Error {
	return newError(CodeIsolationMigrationRequired, fmt.Sprintf(format, args...), CategoryPermission, false)
}

// GlobalBusinessScopeRemoved 表示原跨项目业务统计/趋势入口已被移除。
func GlobalBusinessScopeRemoved(feature string) *Error {
	return newError(
		CodeGlobalBusinessScopeRemoved,
		fmt.Sprintf("%s 已移除；查看业务数据必须先打开一个项目", feature),
		CategoryPermission,
		false,
	)
}

// MethodAccessUnclassified 表示公开 gRPC 方法没有在核心注册表中登记访问类别。
func MethodAccessUnclassified(method string) *Error {
	return newError(
		CodeMethodAccessUnclassified,
		fmt.Sprintf("gRPC 方法 %s 未登记项目访问类别", method),
		CategoryPermission,
		false,
	)
}
