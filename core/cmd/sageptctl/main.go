// Command sageptctl 是 SagePT 核心的命令行客户端（设计方案 §3.7.3 的 core/cmd/ 规划了 daemon / cli / migrate）。
//
// 两个用途：
//   - 开发与验收：不用起界面就能验证核心是否正常（这也是"关掉重开还在"这类
//     跨进程结论唯一能被自动验证的入口）
//   - 排障：核心不响应时，先在这里确认是核心的问题还是界面层的问题
//
// 用法：
//
//	sageptctl -data-root data ping
//	sageptctl -data-root data project create -name "示例项目"
//	sageptctl -data-root data project list
//	sageptctl -data-root data audit verify
package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/metadata"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/projectscope"
)

const tokenHeader = "x-sagept-token"

type cliFatal struct{ err error }

func main() {
	if err := runCLI(); err != nil {
		fmt.Fprintln(os.Stderr, "失败："+err.Error())
		os.Exit(1)
	}
}

func runCLI() (retErr error) {
	defer func() {
		recovered := recover()
		if recovered == nil {
			return
		}
		if fatal, ok := recovered.(cliFatal); ok {
			retErr = fatal.err
			return
		}
		panic(recovered)
	}()
	var (
		dataRoot    = flag.String("data-root", "data", "运行时数据根目录")
		timeout     = flag.Duration("timeout", 10*time.Second, "单次调用超时")
		openProject = flag.String(
			"open-project", "",
			"显式打开短生命周期项目作用域（仅 task/ai 业务命令；进程退出即撤销）",
		)
	)
	originalArgs := os.Args
	filteredArgs, extractedOpenProject, err := extractOpenProjectFlag(originalArgs[1:])
	if err != nil {
		return err
	}
	os.Args = append([]string{originalArgs[0]}, filteredArgs...)
	defer func() { os.Args = originalArgs }()
	flag.Usage = usage
	flag.Parse()

	args := flag.Args()
	if len(args) == 0 {
		usage()
		return fmt.Errorf("缺少子命令")
	}

	root, err := filepath.Abs(*dataRoot)
	if err != nil {
		fail(err)
	}
	ep, err := readEndpoint(root)
	if err != nil {
		fail(err)
	}
	token, err := os.ReadFile(filepath.Join(root, "runtime", "ipc_token"))
	if err != nil {
		fail(fmt.Errorf("读取 IPC 令牌失败（核心可能还没启动过）: %w", err))
	}

	ctx, cancel := context.WithTimeout(context.Background(), *timeout)
	defer cancel()
	ctx = metadata.AppendToOutgoingContext(ctx, tokenHeader, strings.TrimSpace(string(token)))

	conn, err := grpc.NewClient(ep.Endpoint, grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		fail(err)
	}
	defer conn.Close()

	command := args[0]
	projectFlag := strings.TrimSpace(*openProject)
	if extractedOpenProject != "" {
		projectFlag = extractedOpenProject
	}
	if command == "task" || command == "ai" {
		projectID := projectFlag
		if projectID == "" {
			return fmt.Errorf(
				"业务命令必须用 -open-project 显式打开短生命周期项目作用域；不再接受 --project 或空项目",
			)
		}
		scopeCtx, scopeID, windowID := openCLIProjectScope(ctx, conn, projectID)
		defer closeCLIProjectScope(conn, strings.TrimSpace(string(token)), scopeID, windowID)
		ctx = scopeCtx
	} else if projectFlag != "" {
		return fmt.Errorf("平台维护命令不接受 -open-project")
	}

	switch command {
	case "ping":
		cmdPing(ctx, conn)
	case "project":
		cmdProject(ctx, conn, args[1:])
	case "task":
		cmdTask(ctx, conn, args[1:])
	case "audit":
		cmdAudit(ctx, conn, args[1:])
	case "ai":
		cmdAI(ctx, conn, args[1:])
	default:
		usage()
		return fmt.Errorf("未知命令：%s", command)
	}
	return nil
}

func openCLIProjectScope(
	ctx context.Context, conn *grpc.ClientConn, projectID string,
) (context.Context, string, string) {
	openCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	openCtx = copyAuthMetadata(ctx, openCtx)
	windowID := fmt.Sprintf("sageptctl-%d-%d", os.Getpid(), time.Now().UnixNano())
	resp, err := pb.NewProjectServiceClient(conn).OpenProjectScope(
		openCtx, &pb.OpenProjectScopeRequest{ProjectId: projectID, WindowId: windowID})
	if err != nil {
		fail(err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		fail(fmt.Errorf("打开项目作用域失败 [%s] %s", code, resp.GetStatus().GetMessage()))
	}
	scopeID := strings.TrimSpace(resp.GetScope().GetScopeId())
	if scopeID == "" {
		fail(fmt.Errorf("核心未返回有效项目作用域"))
	}
	scoped := metadata.AppendToOutgoingContext(
		ctx, projectscope.ScopeHeader, scopeID,
		projectscope.WindowHeader, windowID,
	)
	return scoped, scopeID, windowID
}

func closeCLIProjectScope(
	conn *grpc.ClientConn, token, scopeID, windowID string,
) {
	if scopeID == "" || windowID == "" {
		return
	}
	closeCtx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	closeCtx = metadata.AppendToOutgoingContext(closeCtx, tokenHeader, token)
	_, _ = pb.NewProjectServiceClient(conn).CloseProjectScope(
		closeCtx, &pb.CloseProjectScopeRequest{ScopeId: scopeID, WindowId: windowID})
}

func copyAuthMetadata(from, to context.Context) context.Context {
	md, ok := metadata.FromOutgoingContext(from)
	if !ok {
		return to
	}
	return metadata.NewOutgoingContext(to, md.Copy())
}

func extractOpenProjectFlag(args []string) ([]string, string, error) {
	filtered := make([]string, 0, len(args))
	value := ""
	for i := 0; i < len(args); i++ {
		arg := args[i]
		switch {
		case arg == "-open-project" || arg == "--open-project":
			if i+1 >= len(args) || strings.HasPrefix(args[i+1], "-") {
				return nil, "", fmt.Errorf("-open-project 需要一个项目 ID")
			}
			value = strings.TrimSpace(args[i+1])
			i++
		case strings.HasPrefix(arg, "-open-project="):
			value = strings.TrimSpace(strings.TrimPrefix(arg, "-open-project="))
		case strings.HasPrefix(arg, "--open-project="):
			value = strings.TrimSpace(strings.TrimPrefix(arg, "--open-project="))
		case arg == "-project" || arg == "--project" ||
			strings.HasPrefix(arg, "-project=") || strings.HasPrefix(arg, "--project="):
			return nil, "", fmt.Errorf(
				"不再接受 --project：项目业务命令必须用 -open-project 显式打开短生命周期项目作用域")
		default:
			filtered = append(filtered, arg)
		}
	}
	return filtered, value, nil
}

type endpointFile struct {
	Endpoint  string `json:"endpoint"`
	PID       string `json:"pid"`
	StartedAt string `json:"started_at"`
}

func readEndpoint(root string) (endpointFile, error) {
	b, err := os.ReadFile(filepath.Join(root, "runtime", "endpoint.json"))
	if err != nil {
		return endpointFile{}, fmt.Errorf("读取 endpoint.json 失败（核心未启动？）: %w", err)
	}
	var ep endpointFile
	if err := json.Unmarshal(b, &ep); err != nil {
		return endpointFile{}, fmt.Errorf("解析 endpoint.json 失败: %w", err)
	}
	return ep, nil
}

func cmdPing(ctx context.Context, conn *grpc.ClientConn) {
	res, err := pb.NewSystemServiceClient(conn).HealthCheck(ctx, &pb.HealthCheckRequest{})
	if err != nil {
		fail(err)
	}
	fmt.Printf("核心版本：%s\n", res.GetVersion())
	fmt.Printf("启动于　：%s\n", res.GetStartedAt())
	fmt.Printf("整体健康：%v\n", res.GetHealthy())
	fmt.Printf("审计链　：%s\n", res.GetAuditChainState())
	for _, c := range res.GetComponents() {
		mark := "OK  "
		if !c.GetHealthy() {
			mark = "注意"
		}
		note := c.GetNote()
		if note != "" {
			note = " —— " + note
		}
		fmt.Printf("  [%s] %s%s\n", mark, c.GetName(), note)
	}
}

func cmdProject(ctx context.Context, conn *grpc.ClientConn, args []string) {
	if len(args) == 0 {
		fail(fmt.Errorf("用法：project create|list"))
	}
	client := pb.NewProjectServiceClient(conn)
	switch args[0] {
	case "create":
		fs := flag.NewFlagSet("project create", flag.ContinueOnError)
		name := fs.String("name", "", "项目名称（必填）")
		desc := fs.String("desc", "", "项目描述")
		roe := fs.String("roe", "standard", "RoE 档位：lenient / standard / strict")
		mustParse(fs, args[1:])

		req := &pb.CreateProjectRequest{Name: *name, Description: *desc, RoeLevel: *roe}
		res, err := client.CreateProject(ctx, req)
		if err != nil {
			fail(err)
		}
		if code := res.GetStatus().GetCode(); code != "" {
			fail(fmt.Errorf("创建失败 [%s] %s", code, res.GetStatus().GetMessage()))
		}
		p := res.GetProject()
		fmt.Printf("已创建：%s\n  id        %s\n  状态      %s\n  RoE       %s\n  创建时间  %s\n",
			p.GetName(), p.GetId(), p.GetStatus(), p.GetRoeLevel(), p.GetCreatedAt())

	case "list":
		res, err := client.ListProjects(ctx, &pb.ListProjectsRequest{})
		if err != nil {
			fail(err)
		}
		if code := res.GetStatus().GetCode(); code != "" {
			fail(fmt.Errorf("查询失败 [%s] %s", code, res.GetStatus().GetMessage()))
		}
		fmt.Printf("共 %d 个项目\n", res.GetPage().GetTotal())
		for _, p := range res.GetProjects() {
			// 打印完整 id：短 id 看着舒服，但没法直接粘给下一条命令用，
			// 而"列出来就是为了粘下去"才是这个子命令的用处。
			fmt.Printf("  %s  %-24s  %-10s  %s\n", p.GetId(), p.GetName(), p.GetStatus(), p.GetUpdatedAt())
		}
	default:
		fail(fmt.Errorf("未知子命令：project %s", args[0]))
	}
}

func cmdAudit(ctx context.Context, conn *grpc.ClientConn, args []string) {
	if len(args) == 0 || args[0] != "verify" {
		fail(fmt.Errorf("用法：audit verify"))
	}
	res, err := pb.NewSystemServiceClient(conn).GetConfig(ctx, &pb.GetConfigRequest{})
	if err != nil {
		fail(err)
	}
	health, err := pb.NewSystemServiceClient(conn).HealthCheck(ctx, &pb.HealthCheckRequest{})
	if err != nil {
		fail(err)
	}
	fmt.Printf("审计链状态：%s\n", health.GetAuditChainState())
	fmt.Printf("链头　　　：%s\n", res.GetAuditChainHead())
	fmt.Printf("记录数　　：%d\n", res.GetAuditRecords())
	fmt.Printf("数据目录　：%s\n", res.GetDataRoot())
}

// ------------------------------------------------------------------ 任务

func cmdTask(ctx context.Context, conn *grpc.ClientConn, args []string) {
	if len(args) == 0 {
		fail(fmt.Errorf("用法：task create|list|cancel|pause|resume|retry"))
	}
	client := pb.NewTaskServiceClient(conn)

	switch args[0] {
	case "create":
		fs := flag.NewFlagSet("task create", flag.ContinueOnError)
		typ := fs.String("type", "port_scan", "任务类型")
		tool := fs.String("tool", "nmap", "工具")
		target := fs.String("target", "", "目标（必填）")
		ports := fs.String("ports", "", "端口，逗号分隔")
		source := fs.String("source", "ui", "来源：ui/ai/mcp/workflow/scheduler")
		idem := fs.String("idem", "", "幂等键（同键重复提交返回同一个任务）")
		mustParse(fs, args[1:])

		req := &pb.CreateTaskRequest{
			Type: *typ, Tool: *tool,
			Target: *target, Source: *source, IdemKey: *idem,
		}
		req.Ports = parseInts(*ports)

		res, err := client.CreateTask(ctx, req)
		if err != nil {
			fail(err)
		}
		if code := res.GetStatus().GetCode(); code != "" {
			fail(fmt.Errorf("创建失败 [%s] %s", code, res.GetStatus().GetMessage()))
		}
		printTask(res.GetTask())

	case "list":
		fs := flag.NewFlagSet("task list", flag.ContinueOnError)
		status := fs.String("status", "", "按状态过滤")
		mustParse(fs, args[1:])

		res, err := client.ListTasks(ctx, &pb.ListTasksRequest{Status: *status})
		if err != nil {
			fail(err)
		}
		if code := res.GetStatus().GetCode(); code != "" {
			fail(fmt.Errorf("查询失败 [%s] %s", code, res.GetStatus().GetMessage()))
		}
		fmt.Printf("共 %d 条任务\n", res.GetPage().GetTotal())
		for _, t := range res.GetTasks() {
			fmt.Printf("  %s  %-12s  %-8s  %-14s  %s\n",
				t.GetId(), t.GetType(), t.GetStatus(), t.GetTarget(), t.GetSource())
		}

	case "cancel":
		id := taskIDArg(args[1:])
		var res *pb.TaskControlResponse
		var err error
		// 「暂停」「恢复」已撤（★ 2026-10-25 任务调度与控制批）：幽灵动作不留入口。
		res, err = client.CancelTask(ctx, &pb.TaskControlRequest{Id: id})
		if err != nil {
			fail(err)
		}
		reportControl(res.GetStatus(), res.GetTask())

	case "retry":
		fs := flag.NewFlagSet("task retry", flag.ContinueOnError)
		id := fs.String("id", "", "原任务 id（必填）")
		reExec := fs.Bool("re-execute", false, "以「重新执行」而非「重试」处理")
		mustParse(fs, args[1:])

		res, err := client.RetryTask(ctx, &pb.RetryTaskRequest{Id: *id, ReExecute: *reExec})
		if err != nil {
			fail(err)
		}
		if code := res.GetStatus().GetCode(); code != "" {
			fail(fmt.Errorf("重试失败 [%s] %s", code, res.GetStatus().GetMessage()))
		}
		fmt.Println("已派生新任务：")
		printTask(res.GetTask())

	default:
		fail(fmt.Errorf("未知子命令：task %s", args[0]))
	}
}

func printTask(t *pb.Task) {
	batches := "未确定"
	if t.GetTotalBatches() > 0 {
		batches = fmt.Sprintf("%d/%d", t.GetCommittedBatches(), t.GetTotalBatches())
	}
	fmt.Printf("  id           %s\n  类型 / 工具  %s / %s\n  目标         %s\n  端口         %s\n"+
		"  来源         %s\n  状态         %s\n  进度         %d%%\n  批次         %s\n  创建时间     %s\n",
		t.GetId(), t.GetType(), t.GetTool(), t.GetTarget(), portsText(t.GetPorts()),
		t.GetSource(), t.GetStatus(), t.GetProgress(), batches, t.GetCreatedAt())
}

func portsText(ps []int32) string {
	if len(ps) == 0 {
		return "（仅常用端口）"
	}
	parts := make([]string, len(ps))
	for i, p := range ps {
		parts[i] = fmt.Sprint(p)
	}
	return strings.Join(parts, ",")
}

func taskIDArg(args []string) string {
	fs := flag.NewFlagSet("task control", flag.ContinueOnError)
	id := fs.String("id", "", "任务 id（必填）")
	mustParse(fs, args)
	return *id
}

func reportControl(st *pb.Status, t *pb.Task) {
	if code := st.GetCode(); code != "" {
		fail(fmt.Errorf("操作被拒 [%s] %s", code, st.GetMessage()))
	}
	printTask(t)
}

// parseInts 解析 "80,443" 形式的端口列表。
func parseInts(s string) []int32 {
	var out []int32
	for _, part := range strings.Split(s, ",") {
		part = strings.TrimSpace(part)
		if part == "" {
			continue
		}
		var n int
		if _, err := fmt.Sscanf(part, "%d", &n); err != nil {
			fail(fmt.Errorf("端口不是数字：%s", part))
		}
		out = append(out, int32(n))
	}
	return out
}

// ------------------------------------------------------------------ AI 对话账本

// cmdAI 验证 AI 对话账本（设计方案 §7.3.6）：建 / 列 / 改名 / 删会话 + 按会话读消息。
//
// 消息没有"写入"子命令 —— 消息的唯一写者是核心自己的对话编排（§8.2 铁律 1），
// 对外开一个写入口等于第二条绕过编排的路径。这里只读。
func cmdAI(ctx context.Context, conn *grpc.ClientConn, args []string) {
	if len(args) == 0 {
		fail(fmt.Errorf("用法：ai session create|list|rename|delete|messages"))
	}
	client := pb.NewAIServiceClient(conn)

	switch {
	case args[0] == "session" && len(args) > 1 && args[1] == "create":
		fs := flag.NewFlagSet("ai session create", flag.ContinueOnError)
		title := fs.String("title", "", "会话标题（可空）")
		mustParse(fs, args[2:])

		res, err := client.CreateAISession(ctx, &pb.CreateAISessionRequest{
			Title: *title,
		})
		if err != nil {
			fail(err)
		}
		if code := res.GetStatus().GetCode(); code != "" {
			fail(fmt.Errorf("创建失败 [%s] %s", code, res.GetStatus().GetMessage()))
		}
		printSession(res.GetSession())

	case args[0] == "session" && len(args) > 1 && args[1] == "list":
		fs := flag.NewFlagSet("ai session list", flag.ContinueOnError)
		keyword := fs.String("keyword", "", "按标题匹配")
		mustParse(fs, args[2:])

		res, err := client.ListAISessions(ctx, &pb.ListAISessionsRequest{
			Keyword: *keyword,
		})
		if err != nil {
			fail(err)
		}
		if code := res.GetStatus().GetCode(); code != "" {
			fail(fmt.Errorf("查询失败 [%s] %s", code, res.GetStatus().GetMessage()))
		}
		fmt.Printf("共 %d 场会话\n", res.GetPage().GetTotal())
		for _, s := range res.GetSessions() {
			fmt.Printf("  %s  %-24s  消息消耗 %d tok  最后活动 %s\n",
				s.GetId(), s.GetTitle(), s.GetTokenUsed(), s.GetUpdatedAt())
		}

	case args[0] == "session" && len(args) > 1 && args[1] == "rename":
		fs := flag.NewFlagSet("ai session rename", flag.ContinueOnError)
		id := fs.String("id", "", "会话 id（必填）")
		title := fs.String("title", "", "新标题（必填）")
		mustParse(fs, args[2:])

		res, err := client.RenameAISession(ctx, &pb.RenameAISessionRequest{Id: *id, Title: *title})
		if err != nil {
			fail(err)
		}
		if code := res.GetStatus().GetCode(); code != "" {
			fail(fmt.Errorf("改名失败 [%s] %s", code, res.GetStatus().GetMessage()))
		}
		printSession(res.GetSession())

	case args[0] == "session" && len(args) > 1 && args[1] == "delete":
		fs := flag.NewFlagSet("ai session delete", flag.ContinueOnError)
		id := fs.String("id", "", "会话 id（必填）")
		mustParse(fs, args[2:])

		res, err := client.DeleteAISession(ctx, &pb.DeleteAISessionRequest{Id: *id})
		if err != nil {
			fail(err)
		}
		if code := res.GetStatus().GetCode(); code != "" {
			fail(fmt.Errorf("删除失败 [%s] %s", code, res.GetStatus().GetMessage()))
		}
		fmt.Printf("已删除，连带删掉 %d 条消息\n", res.GetDeletedMessages())

	case args[0] == "chat":
		fs := flag.NewFlagSet("ai chat", flag.ContinueOnError)
		session := fs.String("session", "", "会话 id（必填）")
		content := fs.String("content", "", "本轮提问（必填）")
		channel := fs.String("channel", "", "模型服务通道 id（可选；空 = 默认通道）")
		mustParse(fs, args[1:])
		if *session == "" || *content == "" {
			fail(fmt.Errorf("用法：ai chat -session <会话 id> -content \"提问内容\" [-channel <通道 id>]"))
		}

		// 服务端流：增量逐段打印（打字机），done 打用量与工具调用清单，
		// error 原样打出（核心给的人话已含"想做什么"）。
		stream, err := client.Chat(ctx, &pb.ChatRequest{
			SessionId: *session, Content: *content, ChannelId: *channel})
		if err != nil {
			fail(err)
		}
		prompt, completion := int64(0), int64(0)
		// 思考增量（第十一批）：终端没有折叠交互，收进〔思考〕/〔回答〕
		// 两段括注里照实打印 —— 不吞事件（吞了就要靠账本才能对出全貌）
		sawThinking, sawAnswer := false, false
		for {
			ev, err := stream.Recv()
			if err != nil {
				fail(err)
			}
			switch p := ev.Payload.(type) {
			case *pb.ChatEvent_ThinkingDelta:
				if !sawThinking {
					fmt.Print("〔思考〕")
					sawThinking = true
				}
				fmt.Print(p.ThinkingDelta)
			case *pb.ChatEvent_Delta:
				if sawThinking && !sawAnswer {
					fmt.Print("\n〔回答〕")
					sawAnswer = true
				}
				fmt.Print(p.Delta)
			case *pb.ChatEvent_ToolCall:
				fmt.Printf("\n[AI 决定调工具] %s 参数 %s\n", p.ToolCall.GetName(), p.ToolCall.GetArguments())
			case *pb.ChatEvent_ToolResult:
				fmt.Printf("[任务 %s · %s] %s\n", p.ToolResult.GetTaskId(), p.ToolResult.GetStatus(), p.ToolResult.GetSummary())
			case *pb.ChatEvent_Error:
				fmt.Printf("\n失败：%s\n", p.Error.GetMessage())
				return
			case *pb.ChatEvent_Done:
				prompt, completion = p.Done.GetPromptTokens(), p.Done.GetCompletionTokens()
				fmt.Printf("\n\n[完成] %s · 输入 %d tok · 输出 %d tok（估算=%v）· 工具调用 %d 次",
					p.Done.GetFinishReason(), prompt, completion, p.Done.GetEstimated(), len(p.Done.GetToolCalls()))
				if ms := p.Done.GetElapsedMs(); ms > 0 {
					fmt.Printf(" · 用时 %.1f 秒", float64(ms)/1000)
				}
				if m := p.Done.GetModel(); m != "" {
					fmt.Printf(" · 模型 %s", m)
				}
				fmt.Println()
				return
			default:
				fail(fmt.Errorf("收到无法分类的对话事件"))
			}
		}

	case args[0] == "session" && len(args) > 1 && args[1] == "messages":
		fs := flag.NewFlagSet("ai session messages", flag.ContinueOnError)
		id := fs.String("session", "", "会话 id（必填）")
		mustParse(fs, args[2:])

		res, err := client.ListAIMessages(ctx, &pb.ListAIMessagesRequest{SessionId: *id})
		if err != nil {
			fail(err)
		}
		if code := res.GetStatus().GetCode(); code != "" {
			fail(fmt.Errorf("查询失败 [%s] %s", code, res.GetStatus().GetMessage()))
		}
		fmt.Printf("共 %d 条消息\n", res.GetPage().GetTotal())
		for _, m := range res.GetMessages() {
			content := m.GetContent()
			if m.GetContentRef() != "" {
				content += "（正文外置：" + m.GetContentRef() + "）"
			}
			fmt.Printf("  [%s] %s\n", m.GetRole(), content)
			// 思考过程随回复行落账（0021）—— 读账本时一并如实带出
			if t := m.GetThinking(); t != "" {
				fmt.Printf("      〔思考〕%s\n", t)
			}
		}

	default:
		fail(fmt.Errorf("未知子命令：ai %s", strings.Join(args, " ")))
	}
}

func printSession(s *pb.AISession) {
	title := s.GetTitle()
	if title == "" {
		title = "（未命名）"
	}
	fmt.Printf("已就绪：%s\n  id        %s\n  项目      %s\n  创建时间  %s\n",
		title, s.GetId(), s.GetProjectId(), s.GetCreatedAt())
}

func usage() {
	fmt.Fprint(os.Stderr, `sageptctl —— SagePT 核心命令行客户端

用法： sageptctl [-data-root data] <命令>

命令：
  ping                              健康检查（含审计链状态）
  project create -name <名称> [-desc <说明>] [-roe <档位>]
                                    新建项目（服务端走审计三段式）
  project list                      列出项目
  sageptctl -open-project <项目 id> task create -target <目标> [-type <类型>] [-tool <工具>]
              [-ports 80,443] [-source ui] [-idem <幂等键>]
                                    新建任务（任务创建后需手动「开始执行」）
  sageptctl -open-project <项目 id> task list [-status <状态>]
                                    列出任务
  task cancel|pause|resume -id <任务 id>
                                    任务控制（可用性由真实状态决定）
  task retry -id <任务 id> [-re-execute]
                                    重试 / 重新执行（派生新任务）
  audit verify                      查看审计链状态与链头
  sageptctl -open-project <项目 id> ai session create [-title <标题>]
                                    在当前打开项目内新建 AI 会话
  sageptctl -open-project <项目 id> ai session list [-keyword <词>]
                                    列出 AI 会话（按最后活动倒序）
  ai session rename -id <会话 id> -title <新标题>
                                    改会话标题
  ai session delete -id <会话 id>   删除会话（硬删，消息连带删除）
  ai session messages -session <会话 id>
                                    按会话读消息（只读；写入方是对话编排）
  ai chat -session <会话 id> -content "提问" [-channel <通道 id>]
                                    流式对话：真问一次、真收一次回答
                                    （-channel 选模型服务通道，空 = 默认通道）

示例：
  sageptctl project create -name "示例项目"
  sageptctl -open-project <id> task create -target 10.0.0.1 -ports 80,443
  sageptctl -open-project <id> task list
  sageptctl -open-project <id> ai chat -session <会话 id> -content "提问"
  sageptctl task cancel -id <任务 id>
`)
}

func fail(err error) {
	panic(cliFatal{err: err})
}

func mustParse(fs *flag.FlagSet, args []string) {
	fs.SetOutput(os.Stderr)
	if err := fs.Parse(args); err != nil {
		fail(err)
	}
}
