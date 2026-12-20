package server

// log_query.go —— 日志**内容**检索（★ 2026-10-24，T4 第一步）。
//
// ## 为什么不做分页 / 不做精确总数
//
// 日志是**文件**，不是数据库。要给出"共 N 条匹配"就得把三个目录的每个文件全扫一遍
// —— 单文件上限 50 MB、保留 7 天，最坏几十万行。为了一个数字让界面等十几秒，
// 不值当，而且那个数字对"我刚改了个配置想知道有没有生效"这个真实场景毫无帮助。
//
// 所以口径是：**从最新往回读，读满就停**，并如实告诉使用者读到了哪里
// （`scanned` / `truncated`）。要看更早的，打开目录或导出 —— 那两条路才是对的工具。
//
// ## 为什么不回原始行
//
// 原始行的时间与级别格式由**写日志的人**决定（核心是 `RFC3339 INFO  …`，
// AI 是 Python 的标准格式，界面又一套）。在这里解析一次、回三要素，
// 界面就不用再解析 —— 解析规则只有一份，也就不会出现"两边理解不一样"。
//
// ## 读别人目录算不算破单写者
//
// 不算。设计 §7.1 约束的是**写**（一个子目录一个写入者）。这里是**只读**，
// 不写、不删、不轮转任何一方的文件。

import (
	"context"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
)

const (
	// logReadTailBytes 是**单个文件**从尾部读多少字节。
	// 4 MB ≈ 三万行左右的核心日志 —— 覆盖"刚才发生了什么"绰绰有余。
	logReadTailBytes int64 = 4 << 20
	// logQueryDefaultLimit / logQueryMaxLimit 是回给界面的行数。
	logQueryDefaultLimit = 200
	logQueryMaxLimit     = 2000
	// logScanCap 是最多解析多少行（防 4 MB 全是短行时把内存撑爆）。
	logScanCap = 60000
)

// logLinePattern 认的是**本平台自己写的行**：`2026-10-23T13:04:34+08:00 INFO  [core] …`。
// 认不出的行按"续行的上一行内容"处理（见 parseBlock 的说明）。
var logLinePattern = regexp.MustCompile(`^(\d{4}-\d{2}-\d{2}T\S+)\s+(DEBUG|INFO|WARN|ERROR)\s+(.*)$`)

// QueryLogs 按 组件 / 最低级别 / 关键字 检索日志内容。
//
// 边界（照全平台纪律）：
//   - **目录不存在 = 空列表 + 一句人话**，不是错误（与 `ListLogFiles` 同口径）；
//   - **不做精确总数、不分页**：从最新往回读，读满 `limit` 就停，并如实回
//     `scanned` 与 `truncated`（界面必须显示"看的是什么范围"）；
//   - **解析不出级别的行不丢**：它是上一条消息的续行（多行消息在文件里就是
//     没有前缀的行），接回上一条 —— 否则日志会出现"后半截凭空消失"。
func (s *systemServer) QueryLogs(
	ctx context.Context, req *pb.QueryLogsRequest,
) (*pb.QueryLogsResponse, error) {
	root := filepath.Join(s.deps.Cfg.DataRoot, "logs")

	limit := int(req.GetLimit())
	if limit <= 0 {
		limit = logQueryDefaultLimit
	}
	if limit > logQueryMaxLimit {
		limit = logQueryMaxLimit
	}
	minLevel := strings.ToUpper(strings.TrimSpace(req.GetLevel()))
	keyword := strings.ToLower(strings.TrimSpace(req.GetKeyword()))
	wantComp := strings.TrimSpace(req.GetComponent())

	// `since`（★ 2026-10-24，实时跟随）：只回**严格晚于**它的行。
	// 解析不出来就当没给（退回全量）—— 一个坏时间戳不该让日志页空掉。
	var since time.Time
	sinceOK := false
	if raw := strings.TrimSpace(req.GetSince()); raw != "" {
		if t, err := time.Parse(time.RFC3339, raw); err == nil {
			since, sinceOK = t, true
		}
	}

	targets := logComponents
	if wantComp != "" {
		// 只认这三个代号：别的一律当"没有这个组件"，回空列表而不是去读任意目录
		// （`component` 是外部输入，拼进路径前必须收敛在白名单里）。
		if !slices.Contains(logComponents, wantComp) {
			return &pb.QueryLogsResponse{Note: "没有这个日志组件", Status: OK()}, nil
		}
		targets = []string{wantComp}
	}

	var collected []*pb.LogLine
	scanned := 0
	truncated := false
	foundAnyDir := false

	// ⚠️ **每个组件各取 limit 条，最后按时间合并**（2026-10-24 实测踩到）：
	//    如果共用同一个 limit 配额、又按"文件最新优先"逐组件读，那么
	//    "全部组件"会被**最近写过的那个组件占满** —— 实测筛"全部"拿到 200 条
	//    全是核心的，AI 与界面一条都轮不到，使用者会以为"AI 没在记日志"。
	//    按组件分额 + 时间归并，才是"最近发生了什么"该有的样子。
	for _, comp := range targets {
		dir := filepath.Join(root, comp)
		files := logFilesNewestFirst(dir)
		if len(files) > 0 {
			foundAnyDir = true
		}
		fromComp := 0 // 本组件已收多少条
		for _, f := range files {
			if fromComp >= limit || scanned >= logScanCap {
				break
			}
			lines, cut, err := readTailLines(f.path, logReadTailBytes)
			if err != nil {
				continue // 单个文件读不动只跳过它（不因一个坏文件让整页空掉）
			}
			truncated = truncated || cut

			parsed := parseLogBlock(lines, comp, f.name)
			// 文件内**从后往前**取：要的是"最近的"，不是"文件开头的"。
			for i := len(parsed) - 1; i >= 0; i-- {
				if fromComp >= limit || scanned >= logScanCap {
					break
				}
				scanned++
				item := parsed[i]
				// ★ 实时跟随：既然是从后往前读，一遇到"不晚于 since"的行，
				// 后面的只会更旧 —— **直接跳出**，不必再解析（省的是真金白银的磁盘读）。
				if sinceOK {
					if t, terr := time.Parse(time.RFC3339, item.Time); terr == nil && !t.After(since) {
						break
					}
				}
				if !levelAtLeast(item.Level, minLevel) {
					continue
				}
				if keyword != "" && !strings.Contains(strings.ToLower(item.Message), keyword) {
					continue
				}
				collected = append(collected, item)
				fromComp++
			}
		}
	}

	// ⚠️ 先**反转**再排序（2026-10-24 实测踩到）：每个文件是从后往前收的
	//    （要最近的），所以 collected 整体是"新→旧"。不反转就直接稳定排序的话，
	//    **同一秒内的几条会倒着显示**（实测"单实例锁"跑到了"构建指纹"前面，
	//    "模型快检"跑到了"AI 进程已启动"前面 —— 看着像日志坏了）。
	//    反转之后同秒内恢复文件原序，稳定排序不会再打乱它。
	slices.Reverse(collected)

	// 跨组件按**时间**归并（不是按"哪个组件先被读到"）。同一时刻保持原顺序。
	slices.SortStableFunc(collected, func(a, b *pb.LogLine) int {
		return compareLogTime(a.Time, b.Time)
	})
	// 归并后可能超过上限：留**最新的**那些（尾部）。
	if len(collected) > limit {
		collected = collected[len(collected)-limit:]
	}

	resp := &pb.QueryLogsResponse{
		Lines:     collected,
		Scanned:   int32(scanned),
		Truncated: truncated,
		Status:    OK(),
	}
	switch {
	case !foundAnyDir:
		resp.Note = "三个组件的日志目录都还没建 —— 还没有日志可看"
	case len(collected) == 0:
		resp.Note = "这段时间没有符合条件的记录"
	}
	return resp, nil
}

// ---------------------------------------------------------------- 文件与解析

type logFileRef struct {
	path    string
	name    string
	modTime int64
}

// logFilesNewestFirst 列出目录下的 `*.log`，**最新的在前**。
//
// 顺序很重要：从最新往回读，才能在"读满 limit 就停"的前提下拿到最近的日志。
func logFilesNewestFirst(dir string) []logFileRef {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil
	}
	var out []logFileRef
	for _, e := range entries {
		if e.IsDir() || !strings.HasSuffix(e.Name(), ".log") {
			continue
		}
		info, ierr := e.Info()
		if ierr != nil {
			continue
		}
		out = append(out, logFileRef{
			path:    filepath.Join(dir, e.Name()),
			name:    e.Name(),
			modTime: info.ModTime().UnixNano(),
		})
	}
	slices.SortFunc(out, func(a, b logFileRef) int {
		switch {
		case a.modTime > b.modTime:
			return -1
		case a.modTime < b.modTime:
			return 1
		default:
			// 同一时刻按文件名倒序（`core-2026-10-24.1.log` 比 `core-2026-10-24.log` 新）
			return strings.Compare(b.name, a.name)
		}
	})
	return out
}

// readTailLines 读文件**尾部**最多 maxBytes，切成行。
//
// 第二个返回值 = 是否因为上限而漏掉了更早的内容（**必须如实上报** ——
// 界面拿它说"只看了最近这一截"）。
//
// ⚠️ 从中间开始读一定会切到半行，**第一行必须丢掉**：留着会变成一条
//
//	时间/正文都残缺的假日志。
func readTailLines(path string, maxBytes int64) ([]string, bool, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, false, err
	}
	defer func() { _ = f.Close() }()

	st, err := f.Stat()
	if err != nil {
		return nil, false, err
	}
	size := st.Size()
	truncated := size > maxBytes
	start := int64(0)
	if truncated {
		start = size - maxBytes
	}
	if _, err := f.Seek(start, io.SeekStart); err != nil {
		return nil, false, err
	}
	data, err := io.ReadAll(f)
	if err != nil {
		return nil, false, err
	}
	lines := strings.Split(string(data), "\n")
	if truncated && len(lines) > 0 {
		lines = lines[1:]
	}
	return lines, truncated, nil
}

// parseLogBlock 把一段原始行解析成日志条目。
//
// **认不出的行不是垃圾**：多行消息在文件里就是"第一行带前缀、后面几行没有"，
// 所以把它接回上一条的正文。丢掉的话，一条含堆栈的异常会只剩第一行
// —— 而堆栈恰恰是那条日志唯一有用的部分。
func parseLogBlock(lines []string, component, fileName string) []*pb.LogLine {
	out := make([]*pb.LogLine, 0, len(lines))
	for _, raw := range lines {
		line := strings.TrimRight(raw, "\r")
		if line == "" {
			continue
		}
		if m := logLinePattern.FindStringSubmatch(line); m != nil {
			out = append(out, &pb.LogLine{
				Time:      m[1],
				Level:     m[2],
				Component: component,
				Message:   m[3],
				File:      fileName,
			})
			continue
		}
		if len(out) > 0 {
			out[len(out)-1].Message += "\n" + line
		}
		// 文件开头那一截残片（没有上一条可接）→ 丢弃，不编一条假日志出来。
	}
	return out
}

// compareLogTime 比较两行日志的时间（RFC3339）。
//
// 优先**解析后**比较：字符串比较只在同一时区偏移下才对，而这个偏移
// 由"当时那台机器的时区"决定 —— 使用者改过系统时区、或将来接了别的写手，
// 字符串比较就会把顺序搞乱（表现为"日志时间倒着跳"，很难查）。
// 解析不出来才退回字符串比较（至少顺序稳定，不随机）。
func compareLogTime(a, b string) int {
	ta, ea := time.Parse(time.RFC3339, a)
	tb, eb := time.Parse(time.RFC3339, b)
	if ea == nil && eb == nil {
		return ta.Compare(tb)
	}
	return strings.Compare(a, b)
}

// levelAtLeast 判断某级别是否**达到**门槛。
// ⚠️ 语义是"最低级别"而不是"等于"：筛「警告及以上」必须同时留下 ERROR，
//
//	否则使用者会以为"设了级别之后错误都不记了"。
//
// ⚠️ 解析不出级别（空串）的行**始终保留** —— 它多半是多行消息的一部分，
//
//	或者是别的工具按另一种格式写的；按级别把它滤掉等于悄悄丢内容。
func levelAtLeast(level, min string) bool {
	if min == "" || level == "" {
		return true
	}
	rank := func(l string) int {
		switch l {
		case "DEBUG":
			return 0
		case "INFO":
			return 1
		case "WARN":
			return 2
		case "ERROR":
			return 3
		default:
			return -1
		}
	}
	return rank(level) >= rank(min)
}
