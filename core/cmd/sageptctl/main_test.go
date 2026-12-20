package main

import (
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/metadata"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/projectscope"
)

func TestExtractOpenProjectFlagRejectsLegacyProjectFlag(t *testing.T) {
	for _, args := range [][]string{
		{"--project", "p1", "task", "list"},
		{"-project", "p1", "task", "list"},
		{"--project=p1", "task", "list"},
		{"-project=p1", "task", "list"},
	} {
		if _, _, err := extractOpenProjectFlag(args); err == nil {
			t.Errorf("旧 --project 参数必须被拒绝: %v", args)
		} else if !strings.Contains(err.Error(), "open-project") {
			t.Errorf("拒绝理由应指明 -open-project: %v", err)
		}
	}
}

func TestExtractOpenProjectFlagAcceptsShortLivedScope(t *testing.T) {
	for _, args := range [][]string{
		{"-open-project", "p1", "task", "list"},
		{"--open-project=p1", "task", "list"},
		{"-open-project=p1", "task", "list"},
	} {
		filtered, value, err := extractOpenProjectFlag(args)
		if err != nil || value != "p1" {
			t.Fatalf("应接受 -open-project: args=%v value=%q err=%v", args, value, err)
		}
		if len(filtered) != 2 || filtered[0] != "task" || filtered[1] != "list" {
			t.Fatalf("其余参数应原样保留: %v", filtered)
		}
	}
}

func TestCLIScopeRequiresExplicitOpenAndClosesOnExit(t *testing.T) {
	root := t.TempDir()
	buildDir := t.TempDir()
	coreBin := filepath.Join(buildDir, "sagept-core")
	ctlBin := filepath.Join(buildDir, "sageptctl")
	repoRoot, err := filepath.Abs(filepath.Join("..", "..", ".."))
	if err != nil {
		t.Fatal(err)
	}
	build := func(pkg, out string) {
		cmd := exec.Command("go", "build", "-o", out, pkg)
		cmd.Dir = filepath.Join(repoRoot, "core")
		if raw, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("构建 %s 失败: %v\n%s", pkg, err, raw)
		}
	}
	build("./cmd/sagept-core", coreBin)
	build("./cmd/sageptctl", ctlBin)

	core := exec.Command(coreBin,
		"-data-root", root,
		"-migrations", filepath.Join(repoRoot, "migrations", "sqlite"),
		"-listen", "127.0.0.1:0",
		"-ai-python", filepath.Join(root, "missing-python"),
	)
	core.Dir = repoRoot
	if err := core.Start(); err != nil {
		t.Fatalf("启动测试核心失败: %v", err)
	}
	t.Cleanup(func() {
		_ = core.Process.Kill()
		_, _ = core.Process.Wait()
	})
	endpointFile := filepath.Join(root, "runtime", "endpoint.json")
	deadline := time.Now().Add(10 * time.Second)
	for {
		if _, err := os.Stat(endpointFile); err == nil {
			if raw, rerr := os.ReadFile(endpointFile); rerr == nil {
				var probe map[string]any
				if json.Unmarshal(raw, &probe) == nil && probe["endpoint"] != "" {
					break
				}
			}
		}
		if time.Now().After(deadline) {
			t.Fatal("等待测试核心端点超时")
		}
		time.Sleep(50 * time.Millisecond)
	}

	run := func(args ...string) (string, error) {
		cmd := exec.Command(ctlBin, append([]string{"-data-root", root}, args...)...)
		cmd.Dir = repoRoot
		raw, err := cmd.CombinedOutput()
		return string(raw), err
	}

	// 业务命令未显式打开项目作用域 → 拒绝。
	if out, err := run("task", "list"); err == nil || !strings.Contains(out, "open-project") {
		t.Fatalf("无 -open-project 的业务命令必须被拒绝: err=%v out=%s", err, out)
	}
	// 旧 --project 参数 → 明确拒绝（不是被当成未知 flag 静默吞掉）。
	if out, err := run("--project", "p1", "task", "list"); err == nil ||
		!strings.Contains(out, "--project") {
		t.Fatalf("旧 --project 必须被明确拒绝: err=%v out=%s", err, out)
	}

	// 平台目录命令（项目创建）不需要项目作用域。
	created, err := run("project", "create", "-name", "CLI 隔离项目")
	if err != nil || !strings.Contains(created, "已创建") {
		t.Fatalf("平台项目创建应可用: err=%v out=%s", err, created)
	}
	var projectID string
	for _, line := range strings.Split(created, "\n") {
		if idx := strings.Index(line, "id"); idx >= 0 {
			fields := strings.Fields(line)
			if len(fields) >= 2 && fields[0] == "id" {
				projectID = fields[1]
			}
		}
	}
	if projectID == "" {
		t.Fatalf("未能从 CLI 输出解析项目 id: %s", created)
	}

	// 显式打开短生命周期作用域 → 业务命令成功。
	listed, err := run("-open-project", projectID, "task", "list")
	if err != nil || !strings.Contains(listed, "共 0 条任务") {
		t.Fatalf("显式打开作用域后任务列表应可用: err=%v out=%s", err, listed)
	}

	// 直接验证 CLI 的打开/关闭函数：关闭后旧 scope 立即失效。
	raw, err := os.ReadFile(endpointFile)
	if err != nil {
		t.Fatal(err)
	}
	var ep struct {
		Endpoint string `json:"endpoint"`
	}
	if err := json.Unmarshal(raw, &ep); err != nil {
		t.Fatal(err)
	}
	tokenRaw, err := os.ReadFile(filepath.Join(root, "runtime", "ipc_token"))
	if err != nil {
		t.Fatal(err)
	}
	token := strings.TrimSpace(string(tokenRaw))
	ctx := metadata.AppendToOutgoingContext(context.Background(), tokenHeader, token)
	conn, err := grpc.NewClient(ep.Endpoint, grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	scopeCtx, scopeID, windowID := openCLIProjectScope(ctx, conn, projectID)
	if _, err := pb.NewTaskServiceClient(conn).ListTasks(
		scopeCtx, &pb.ListTasksRequest{},
	); err != nil {
		t.Fatalf("打开的作用域应可用: %v", err)
	}
	closeCLIProjectScope(conn, token, scopeID, windowID)
	closedCtx := metadata.AppendToOutgoingContext(
		scopeCtx, projectscope.ScopeHeader, scopeID, projectscope.WindowHeader, windowID)
	if _, err := pb.NewTaskServiceClient(conn).ListTasks(
		closedCtx, &pb.ListTasksRequest{},
	); err == nil {
		t.Fatal("关闭后旧 CLI 作用域必须失效")
	}
}
