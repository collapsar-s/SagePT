package server

import (
	"context"
	"testing"

	"google.golang.org/grpc/codes"
	grpcstatus "google.golang.org/grpc/status"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
)

func TestPlanServiceIsNotRegisteredWhileModuleIsOffline(t *testing.T) {
	harness := newHarness(t)
	conn := dialWithToken(t, harness.addr)
	defer conn.Close()

	_, err := pb.NewPlanServiceClient(conn).ListPlans(
		context.Background(), &pb.ListPlansRequest{},
	)
	if status, ok := grpcstatus.FromError(err); !ok || status.Code() != codes.Unimplemented {
		t.Fatalf("下线期间 PlanService 不应可调用: err=%v", err)
	}
}
