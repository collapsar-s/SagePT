package server

import (
	"encoding/json"

	"google.golang.org/grpc/codes"
	grpcstatus "google.golang.org/grpc/status"
	"google.golang.org/protobuf/encoding/protojson"
	"google.golang.org/protobuf/proto"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/status"
)

// capabilityProtoMap 把既有 Service 的 proto 响应转成模型可读的结构化 JSON。
// 只做形状搬运；业务判断仍留在原 Service 内。
func capabilityProtoMap(msg proto.Message) map[string]any {
	if msg == nil {
		return map[string]any{}
	}
	raw, err := protojson.MarshalOptions{
		UseProtoNames:   true,
		EmitUnpopulated: false,
	}.Marshal(msg)
	if err != nil {
		return map[string]any{"serialization_error": err.Error()}
	}
	out := map[string]any{}
	if err := json.Unmarshal(raw, &out); err != nil {
		return map[string]any{"serialization_error": err.Error()}
	}
	return out
}

// capabilityPBStatusError 保留既有 Service 的错误码、分类与详情，
// 不在能力层重新分类成另一个错误。
func capabilityPBStatusError(st *pb.Status) *status.Error {
	if st == nil || st.GetCode() == "" {
		return nil
	}
	return &status.Error{
		Code:      st.GetCode(),
		Message:   st.GetMessage(),
		Category:  st.GetCategory(),
		Retryable: st.GetRetryable(),
		Details:   st.GetDetails(),
	}
}

func capabilityGRPCStatusError(err error) *status.Error {
	if err == nil {
		return nil
	}
	st, ok := grpcstatus.FromError(err)
	if !ok {
		return status.As(err)
	}
	switch st.Code() {
	case codes.InvalidArgument:
		return status.InvalidArgument("%s", st.Message())
	case codes.NotFound:
		return status.NotFound("%s", st.Message())
	case codes.FailedPrecondition, codes.Aborted, codes.AlreadyExists:
		return status.Conflict("%s", st.Message())
	case codes.PermissionDenied:
		return &status.Error{
			Code: status.CodePermissionDenied, Message: st.Message(),
			Category: status.CategoryPermission,
		}
	case codes.Unimplemented:
		return status.NotImplemented(st.Message())
	default:
		return status.Internal("%s", st.Message())
	}
}
