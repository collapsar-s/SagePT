// Package logging 是核心进程的**应用日志**（系统日志）。
//
// ## 与审计链是两回事，绝不混
//
//	本包：回答「系统是怎么运行的」—— 可轮转、可清理、可以丢；
//	audit：回答「用户做了什么」—— 只追加、不轮转、不可清理（合规留痕）。
//
// 两者物理隔离：本包写 `data/logs/core/`，审计链在 `data/audit/`。
//
// ## 三条自我约束
//
//  1. **终端输出逐字不变**。本包内部就是 `fmt.Print*`，文件里多一份带时间戳的
//     副本 —— 不是"替换终端输出"。理由：那 800+ 条端到端断言跑的就是终端输出
//     （`main.go` 里几十行 `[core] …` 是排障与验收的唯一凭据），换个格式等于
//     把既有断言全推倒。所以这里刻意**不给终端加时间戳、不加级别前缀**。
//  2. **写文件失败不许影响主流程**。日志是增强件：磁盘满 / 无权限 / 目录建不出来
//     时降级为"只打终端"，返回的错误由调用方决定怎么提示，绝不 panic、绝不退出。
//  3. **只写自己这一个目录**。目录级隔离（设计方案 V6.2 §7.1 硬规则 2）：
//     核心不碰 `logs/ai/` 与 `logs/app/`，也不去清理它们 —— 各进程只管自己的。
package logging

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"
)

// Level 是日志级别。数值越大越严重，过滤时"低于当前级别的不写"。
type Level int

const (
	LevelDebug Level = iota
	LevelInfo
	LevelWarn
	LevelError
)

// String 返回级别的固定宽度名字（文件里对齐用）。
func (l Level) String() string {
	switch l {
	case LevelDebug:
		return "DEBUG"
	case LevelWarn:
		return "WARN "
	case LevelError:
		return "ERROR"
	default:
		return "INFO "
	}
}

// ParseLevel 把配置里的字符串解析成级别；认不出时按 INFO（**不报错** ——
// 一个拼错的级别名不该让核心起不来，与「扫描默认参数认不出就用出厂默认」同一条口径）。
func ParseLevel(s string) Level {
	switch strings.ToUpper(strings.TrimSpace(s)) {
	case "DEBUG":
		return LevelDebug
	case "INFO":
		return LevelInfo
	case "WARN", "WARNING":
		return LevelWarn
	case "ERROR":
		return LevelError
	default:
		return LevelInfo
	}
}

// 日志级别在核心 `settings` 表里的键（★ 2026-10-23 T3）。
//
// ⚠️ 必须与 `app/core/core_settings.py` 的 `KEY_LOG_CORE_LEVEL` /
//
//	`KEY_LOG_AI_LEVEL` **逐字一致** —— `tests/unit/test_core_settings_contract.py`
//	扫本文件比对。改一处漏一处的症状是"界面改了不生效"且**不报任何错**。
const (
	// SettingKeyLevel 是核心自身日志级别的键。
	SettingKeyLevel = "log.core.level"
	// SettingKeyAILevel 是 AI 子进程日志级别的键：核心读出来，拉起 AI 时
	// 以 `--log-level` 传过去（AI 侧 `ai/__main__.py` 本来就收这个参数）。
	// ⚠️ 它**不是** AI 自己读配置 —— AI 不认识 `settings` 表，只认命令行。
	SettingKeyAILevel = "log.ai.level"
	// LevelDefaultName 是出厂默认级别名，与界面侧 `LOG_LEVEL_DEFAULT` 同值。
	LevelDefaultName = "INFO"
)

const (
	// DefaultMaxBytes 是单个日志文件的上限（50 MB）。超过就切下一个序号文件。
	// P0 先写死 —— **有读取方才摆开关**（2026-10-13 撤掉那 13 项设置用的就是这条理由）。
	DefaultMaxBytes int64 = 50 << 20
	// DefaultKeepDays 是保留天数。更早的文件在切换/启动时删掉。
	DefaultKeepDays = 7
	// filePerm 与目录权限：日志是给人看的证据，不是秘密（密钥与令牌从不进这里）。
	filePerm = 0o644
	dirPerm  = 0o755
)

// Logger 是核心进程的唯一日志出口。零值可用（只打终端）。
type Logger struct {
	mu       sync.Mutex
	dir      string // data/logs/core
	prefix   string // core（取自目录名，文件名由此派生）
	file     *os.File
	day      string // 当前"日文件"的日期 YYYY-MM-DD
	seq      int    // 当天第几片，0 = 不带序号
	size     int64
	level    Level
	maxBytes int64
	keepDays int
	path     string // 当前文件完整路径（供上报给界面）
	// toStderr 把**所有**行的终端副本都送到 stderr（而不是按级别分 stdout/stderr）。
	// 用于"搬运别人的 stderr"的场景（见 aibridge.pumpStderr）：原来打在哪就还打在哪，
	// 终端行为不能因为接了日志而改变。
	toStderr bool
}

// std 是进程级单例。核心只有一个日志出口 —— 多处各开一份就会出现
// "两个写手写同一个文件"，正是设计 §7.1 明文禁止的形态。
var std = &Logger{level: LevelInfo, maxBytes: DefaultMaxBytes, keepDays: DefaultKeepDays}

// now 可在测试里替换，避免跨零点的不确定性。
var now = time.Now

// Init 打开（必要时创建）日志目录并切到今天的文件，同时把它设为**进程级默认出口**。
//
// 返回**当前正在写的文件路径**（界面要显示"写到哪"，核心不需要自己拼）。
// 任何一步失败都返回错误，且**把 logger 置为"只打终端"的降级态** —— 调用方
// 拿到 error 后照常继续跑，只需如实提示一句（见 main.go 的处理）。
//
// 目录为 `data/logs/<component>/`，component 取目录末段（core / ai / app），
// 文件名 `<component>-YYYY-MM-DD.log`，同一天超上限切 `<component>-YYYY-MM-DD.1.log`。
func Init(dir string) (string, error) {
	l, err := New(dir, false)
	if err != nil {
		return "", err
	}
	old := std
	std = l
	_ = old.close() // 极少发生（重复 Init）；关掉旧的免得两个句柄指着同一个文件
	return l.CurrentFile(), nil
}

// New 造一个**独立**的日志出口（不替换进程默认出口）。
//
// 用途只有一个：`aibridge` 把 AI 子进程的 stderr 搬进 `data/logs/ai/` ——
// 那是**另一个子目录、另一个写入者视角**（设计 §7.1 分端隔离），
// 不能写进核心自己的 `core/` 目录（那正是改造前的混写形态）。
//
// toStderr=true 时所有行的终端副本都走 stderr（搬运场景要保持原样）。
func New(dir string, toStderr bool) (*Logger, error) {
	l := &Logger{level: LevelInfo, maxBytes: DefaultMaxBytes, keepDays: DefaultKeepDays, toStderr: toStderr}
	if _, err := l.init(dir); err != nil {
		// 失败也把 l 交回去：它已是"只打终端"的可用降级态，
		// 调用方拿 error 去提示、拿 l 继续用，不必写两套分支。
		return l, err
	}
	return l, nil
}

func (l *Logger) init(dir string) (string, error) {
	l.mu.Lock()
	defer l.mu.Unlock()

	l.closeLocked()

	clean := filepath.Clean(dir)
	l.dir = clean
	l.prefix = filepath.Base(clean)
	l.day = ""
	l.seq = 0
	l.size = 0
	l.path = ""

	if err := os.MkdirAll(clean, dirPerm); err != nil {
		return "", fmt.Errorf("创建日志目录 %s 失败: %w", clean, err)
	}
	if err := l.rotateLocked(now()); err != nil {
		return "", err
	}
	l.purgeLocked()
	return l.path, nil
}

// SetLevel 调整级别（P1 从设置的 `log.core_level` 读；P0 固定 INFO）。
// 只影响之后写入的行，不改已经落盘的内容。
func SetLevel(lv Level) {
	std.mu.Lock()
	std.level = lv
	std.mu.Unlock()
}

// CurrentFile 返回当前正在写的文件路径；没启用文件时是空串。
func CurrentFile() string { return std.CurrentFile() }

// CurrentFile 是实例版本（`New` 造出来的独立出口用它）。
func (l *Logger) CurrentFile() string {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.path
}

// CurrentLevel 返回进程当前生效的级别（界面要显示"这个文件现在记到什么详细程度"）。
func CurrentLevel() Level {
	std.mu.Lock()
	defer std.mu.Unlock()
	return std.level
}

// Close 关闭文件句柄。进程退出前调用（defer）—— 不调用也只是最后几行
// 留在页缓存里，由操作系统落盘，不会丢内容。
func Close() error {
	return std.close()
}

func (l *Logger) close() error {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.closeLocked()
}

func (l *Logger) closeLocked() error {
	if l.file == nil {
		return nil
	}
	err := l.file.Close()
	l.file = nil
	return err
}

// Debug / Info / Warn / Error 写一行日志。
//
// 终端行为与调用前**逐字相同**：Info/Debug 走 stdout，Warn/Error 走 stderr
// （原来 `fmt.Fprintf(os.Stderr, ...)` 的那些点换成 Warn，错误就该留在 stderr）。
//
// ⚠️ 传进来的 format **带不带换行都行**：文件里按行写，尾部换行会被去掉；
// 终端照原样打（带不带换行与改动前一致）。
func Debug(format string, a ...any) { std.write(LevelDebug, format, a...) }
func Info(format string, a ...any)  { std.write(LevelInfo, format, a...) }
func Warn(format string, a ...any)  { std.write(LevelWarn, format, a...) }
func Error(format string, a ...any) { std.write(LevelError, format, a...) }

// 实例版本 —— 给 `New` 造出来的独立出口用（`aibridge` 的 AI 日志落点）。
// 与包级同名函数签名一致，读起来不分叉：`logging.Info(...)` 与 `lg.Info(...)` 同义。
func (l *Logger) Debug(format string, a ...any) { l.write(LevelDebug, format, a...) }
func (l *Logger) Info(format string, a ...any)  { l.write(LevelInfo, format, a...) }
func (l *Logger) Warn(format string, a ...any)  { l.write(LevelWarn, format, a...) }
func (l *Logger) Error(format string, a ...any) { l.write(LevelError, format, a...) }

func (l *Logger) write(lv Level, format string, a ...any) {
	msg := fmt.Sprintf(format, a...)

	// ① 终端：与改动前逐字一致（这一条是本批的硬约束，见包注释）
	if lv >= LevelWarn || l.toStderr {
		fmt.Fprint(os.Stderr, msg)
	} else {
		fmt.Print(msg)
	}

	// ② 文件：带时间 + 级别。低于当前级别的不落盘（终端照旧 —— 否则"改级别"
	//    看起来像"系统不干活了"）。
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.file == nil || lv < l.level {
		return
	}

	// 两端都去换行：调用方的 format 里可能**故意带前导 `\n`**（原来用
	// `fmt.Println("\n[core] …")` 的在结束时前面空一行，终端要靠它）。
	// 终端照原样打，但文件里那一行不能被劈成两行 —— 只 `TrimRight` 不够，
	// 前导换行会让文件名后面跟着一个空行再跟内容（2026-10-23 实测踩到）。
	line := strings.Trim(msg, "\r\n")
	entry := fmt.Sprintf("%s %s %s\n", now().Format(time.RFC3339), lv.String(), line)
	// 文件写失败**不重试、不报错**：磁盘满时重试只会拖慢主流程，而且
	// 这条日志本身也正是要说明"写不进去了"的那条 —— 递归报错没有意义。
	if err := l.rotateLocked(now()); err != nil {
		return
	}
	n, err := l.file.WriteString(entry)
	if err == nil {
		l.size += int64(n)
	}
}

// rotateLocked 保证 file 指向"当前该写的那个文件"。调用方必须已持锁
// （init 里是持锁调用，write 里也是）。
//
// 两种切换：跨天 → 换日期文件；当天超上限 → 序号 +1。
func (l *Logger) rotateLocked(t time.Time) error {
	if l.dir == "" {
		return nil
	}
	day := t.Format("2006-01-02")

	needNew := l.file == nil || day != l.day
	if !needNew && l.maxBytes > 0 && l.size >= l.maxBytes {
		needNew = true
		if day == l.day {
			l.seq++
		}
	}
	if !needNew {
		return nil
	}
	if l.file != nil {
		_ = l.file.Close()
		l.file = nil
	}
	if day != l.day {
		l.day = day
		l.seq = 0
	}

	name := fmt.Sprintf("%s-%s.log", l.prefix, l.day)
	if l.seq > 0 {
		name = fmt.Sprintf("%s-%s.%d.log", l.prefix, l.day, l.seq)
	}
	path := filepath.Join(l.dir, name)

	// 追加打开：核心重启不该把当天已经写的内容冲掉（同一天多次启动很常见）。
	f, err := os.OpenFile(path, os.O_CREATE|os.O_WRONLY|os.O_APPEND, filePerm)
	if err != nil {
		return fmt.Errorf("打开日志文件 %s 失败: %w", path, err)
	}
	info, serr := f.Stat()
	if serr != nil {
		_ = f.Close()
		return fmt.Errorf("读取日志文件信息 %s 失败: %w", path, serr)
	}
	l.file = f
	l.size = info.Size()
	l.path = path
	return nil
}

// purgeLocked 删掉超过保留天数的文件。**只认自己前缀的文件** ——
// 同目录里将来若出现别的东西（手工放的、其它工具写的），一律不动。
func (l *Logger) purgeLocked() {
	if l.keepDays <= 0 || l.dir == "" {
		return
	}
	entries, err := os.ReadDir(l.dir)
	if err != nil {
		return
	}
	cutoff := now().AddDate(0, 0, -l.keepDays)
	for _, e := range entries {
		if e.IsDir() {
			continue
		}
		name := e.Name()
		if !strings.HasPrefix(name, l.prefix+"-") || !strings.HasSuffix(name, ".log") {
			continue
		}
		rest := strings.TrimPrefix(name, l.prefix+"-")
		if len(rest) < len("2006-01-02") {
			continue
		}
		day, perr := time.ParseInLocation("2006-01-02", rest[:10], time.Local)
		if perr != nil {
			continue
		}
		if day.Before(cutoff) {
			_ = os.Remove(filepath.Join(l.dir, name))
		}
	}
}
