package server

import (
	"context"

	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	appstatus "github.com/sagept/sagept/core/internal/status"
)

// OK 是成功状态。所有响应的 Status 字段都填它，客户端只需判 code==""。
func OK() *pb.Status { return &pb.Status{} }

// ToPB 把内部错误翻译成协议上的 Status。
//
// 两层并存是刻意的：
//   - **业务错误**（范围越界、需要审批…）走 Status，gRPC 层返回 codes.OK。
//     理由：这些是"正常的业务结论"，不是通信故障。若用 gRPC error 表达，
//     客户端要把每个错误码映射一遍，且流式接口的 status 会中断流。
//   - **协议错误**（令牌不对、参数无法解析…）走 gRPC error，那是真的"这次调用没成立"。
func ToPB(e *appstatus.Error) *pb.Status {
	if e == nil {
		return OK()
	}
	return &pb.Status{
		Code:      e.Code,
		Message:   e.Message,
		Category:  e.Category,
		Retryable: e.Retryable,
		Details:   e.Details,
	}
}

// Err returns a gRPC error for protocol-level failures.
func Err(c codes.Code, format string, args ...any) error {
	return status.Errorf(c, format, args...)
}

// As 把任意 error 归一化为 *appstatus.Error。
func As(err error) *appstatus.Error { return appstatus.As(err) }

// contextWithoutCancel 保护后台写审计时不因客户端断开而中断。
//
// 为什么需要：gRPC 请求的 ctx 在客户端断开时会被取消。审计写入一旦
// 因为这个取消而回滚，就会出现"业务已提交、审计没记上"——
// 那是本项目最想避免的情形（§5.4.4）。
func contextWithoutCancel(ctx context.Context) context.Context {
	return context.WithoutCancel(ctx)
}
