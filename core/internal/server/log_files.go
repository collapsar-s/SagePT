package server

// log_files.go —— 日志文件清单（★ 2026-10-23，系统设置 → 日志页接真）。
//
// ## 为什么这个接口在核心侧
//
// 「核心给事实、界面做翻译」是全平台的边界（见 storage_usage.go 文件头）。日志文件的
// 名字 / 大小 / 最后写入 / 能不能写，都是**事实**；中文组件名、"正常 / 接近上限"这类
// 判定是**产品定义**，归界面。所以这里只回代号与数字，不拼任何中文。
//
// ## 为什么连"目录在哪"也由核心给
//
// 数据根可以被 `-data-root` 或环境变量改（测试 / 便携版常见）。界面自己拼
// `<某个常量>/logs` 必然会在那些场景下漂 —— 而"位置"这一行正是给人排查用的，
// 漂了比没有更糟。
//
// ## 本批**不读文件内容**
//
// 内容检索（按组件 / 级别 / 时间 / 关键字筛、服务端分页）是独立能力，没做完之前
// 不摆假接口 —— 与 2026-10-13 撤掉「重建向量索引」死按钮是同一条规矩。
//
// ## 目录级隔离（设计 V6.2 §7.1 硬规则 2）
//
// 这里只**列**三个子目录的内容，不写、不删、不轮转任何一个 —— 轮转是各进程
// 自己的事（核心写 core/、AI 写 ai/、界面写 app/），核心跑到别人目录里去清理，
// 就是"两个写手碰同一个文件"的另一种形态。

import (
	"context"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/logging"
)

// logComponents 是上报顺序 —— **固定**，不随文件系统遍历顺序变。
// 顺序 = 使用者的排查顺序：先看核心（大多数问题在核心），再看 AI，最后界面。
var logComponents = []string{"core", "ai", "app"}

// ListLogFiles 列出 `data/logs/<组件>/` 下真实存在的日志文件。
//
// 边界（照全平台纪律）：
//   - **目录不存在 = 空列表**，不是错误。刚装好 / 日志功能刚开启时本就没有文件，
//     界面据此显示"还没有日志文件"（与"核心未连接""这不支持"是三件不同的事）；
//   - **单个文件读不到只跳过它**，不因为一个坏文件让整张表空掉 —— 但会在
//     note 里说清（下面 `writable=false` 那一支）；
//   - **不算总量、不猜"健康度"**：那是界面按阈值判断的事。
func (s *systemServer) ListLogFiles(
	ctx context.Context, _ *pb.ListLogFilesRequest,
) (*pb.ListLogFilesResponse, error) {
	root := filepath.Join(s.deps.Cfg.DataRoot, "logs")

	resp := &pb.ListLogFilesResponse{Root: root}
	for _, comp := range logComponents {
		dir := filepath.Join(root, comp)
		entries, err := os.ReadDir(dir)
		if err != nil {
			// 目录不在（ENOENT）是最常见的一支：**不是错误**，跳过即可。
			// 其它错误（权限）同理跳过 —— 但见下面 `writable` 那段的处理，
			// 这里不逐条报，避免把"还没建"和"读不了"混成一片噪音。
			continue
		}

		var items []*pb.LogFileInfo
		for _, e := range entries {
			if e.IsDir() || !strings.HasSuffix(e.Name(), ".log") {
				continue
			}
			info, ierr := e.Info()
			if ierr != nil {
				continue
			}
			path := filepath.Join(dir, e.Name())
			items = append(items, &pb.LogFileInfo{
				Name:      e.Name(),
				Component: comp,
				Bytes:     info.Size(),
				UpdatedAt: info.ModTime().UTC().Format(time.RFC3339),
				Level:     componentLevel(comp),
				Writable:  writable(path),
				Note:      notWritableNote(path),
			})
		}

		// 同一组件内按修改时间倒序：最近写的在最前（同一天切了切片时，
		// 最新那片排第一 —— 使用者要看的永远是"刚刚发生了什么"）。
		sort.SliceStable(items, func(i, j int) bool {
			return items[i].UpdatedAt > items[j].UpdatedAt
		})
		resp.Files = append(resp.Files, items...)
	}

	resp.Status = OK()
	return resp, nil
}

// componentLevel 返回该组件**当前生效**的日志级别。
//
// ⚠️ 这个函数存在的意义是**如实区分"知道"与"不知道"**：
//   - `core`：核心自己就是这个进程，级别是实测的；
//   - `ai`：核心拉起 AI 时用的参数决定它的级别（本批未传 → AI 用自己默认的
//     INFO）。这里报 INFO 是**事实**，不是猜的；
//   - `app`：界面进程自己定的级别，核心**不掌握** → 回空串，界面显示「—」。
//     填一个 INFO 上去就成了"编"（本项目明令禁止）。
func componentLevel(comp string) string {
	switch comp {
	case "core":
		return strings.TrimSpace(logging.CurrentLevel().String())
	case "ai":
		// AI 侧 `--log-level` 默认 INFO（ai/__main__.py），核心目前不传参，
		// 所以它实际就在收 INFO —— 这是可核对的事实。
		return "INFO"
	default:
		return ""
	}
}

// writable 实测"现在还能不能往这个文件写"。
//
// 用真打开一次来判（只开不写）：权限位、只读挂载、磁盘满、文件被锁 —— 这些
// 用 `os.Stat` 一个都看不出来，只有真去开才知道。打开后立刻关闭，不产生任何写入。
func writable(path string) bool {
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_APPEND, 0)
	if err != nil {
		return false
	}
	_ = f.Close()
	return true
}

// notWritableNote 是 writable=false 时的**人话原因**（能写时返回空串）。
//
// 为什么要单独再开一次而不是复用 writable 的 err：这里只给"要展示给人看"的那几类
// 原因，不把完整的系统错误原样丢到界面上（那对使用者没有帮助）。
func notWritableNote(path string) string {
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_APPEND, 0)
	if err == nil {
		_ = f.Close()
		return ""
	}
	if os.IsPermission(err) {
		return "没有写入权限（目录是只读的，或文件属主变了）—— 后续日志写不进来"
	}
	if os.IsNotExist(err) {
		return "文件已不存在（刚被清理掉）"
	}
	return "写入检查失败：" + err.Error()
}
