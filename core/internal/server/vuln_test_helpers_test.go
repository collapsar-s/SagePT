package server

import (
	"context"
	"testing"

	"google.golang.org/grpc"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
)

// createVulnOverRPCWithSeverity 登记一条指定严重程度的漏洞。
func createVulnOverRPCWithSeverity(
	t *testing.T, conn *grpc.ClientConn, projectID, title, severity string,
) string {
	t.Helper()
	resp, err := pb.NewVulnServiceClient(conn).CreateVuln(context.Background(),
		&pb.CreateVulnRequest{
			Title:     title,
			Severity:  severity,
		})
	if err != nil {
		t.Fatalf("登记漏洞失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("登记漏洞返回错误 [%s] %s", code, resp.GetStatus().GetMessage())
	}
	return resp.GetVuln().GetId()
}
