package mcp

import (
	"crypto/rand"
	"crypto/subtle"
	"encoding/hex"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

// TokenFileName 是对外 MCP 令牌的文件名，落在 `<data-root>/runtime/` 下。
//
// ⚠️ 与核心 IPC 令牌（`runtime/ipc_token`）**物理分离**：两者用途不同、暴露面不同。
// 共用一份的后果是"外部 AI 拿到的令牌顺带能开核心的 gRPC 门"，那是权限放大。
const TokenFileName = ".mcp_token"

// tokenBytes 是令牌长度（32 字节 → 64 位十六进制）。方案 §19 定稿值。
const tokenBytes = 32

// TokenPath 返回令牌文件路径（唯一拼法，别在别处再拼一遍）。
func TokenPath(dataRoot string) string {
	return filepath.Join(dataRoot, "runtime", TokenFileName)
}

// LoadOrCreateToken 读取或首次生成对外 MCP 令牌。
//
// 与 IPC 令牌（`server.LoadOrCreateToken`）**刻意不同的一点**：这里允许"轮换"，
// 见 RegenerateToken。原因是对外令牌会流到第三方客户端（用户复制粘贴到 Cursor /
// Claude Desktop），一旦怀疑泄露，唯一可靠的处理是换一把，而不是"劝用户小心"。
func LoadOrCreateToken(path string) (string, error) {
	if b, err := os.ReadFile(path); err == nil {
		tok := strings.TrimSpace(string(b))
		if len(tok) < 32 {
			return "", fmt.Errorf("对外 MCP 令牌文件内容异常（长度 %d）", len(tok))
		}
		return tok, nil
	} else if !os.IsNotExist(err) {
		return "", fmt.Errorf("读取对外 MCP 令牌失败: %w", err)
	}

	tok, err := newToken()
	if err != nil {
		return "", err
	}
	if err := writeTokenFile(path, tok); err != nil {
		return "", err
	}
	return tok, nil
}

// RegenerateToken 生成新令牌并**覆盖**旧文件，返回新令牌。
//
// 覆盖用"写临时文件 + rename"而不是直接截断写：直接写有两个坏窗口 ——
// ① 写到一半崩溃 → 文件里是半截令牌，下次启动读出来是个"看起来像令牌"的废串；
// ② 读者可能读到空文件。rename 在同一目录内是原子的，读者要么看到旧的、要么看到新的。
func RegenerateToken(path string) (string, error) {
	tok, err := newToken()
	if err != nil {
		return "", err
	}
	if err := writeTokenFile(path, tok); err != nil {
		return "", err
	}
	return tok, nil
}

func newToken() (string, error) {
	raw := make([]byte, tokenBytes)
	if _, err := rand.Read(raw); err != nil {
		return "", fmt.Errorf("生成对外 MCP 令牌失败: %w", err)
	}
	return hex.EncodeToString(raw), nil
}

func writeTokenFile(path, tok string) error {
	dir := filepath.Dir(path)
	if dir != "" && dir != "." {
		// 0700：令牌目录不给同机其他用户列目录（文件本身 0600 已经挡住了读）。
		if err := os.MkdirAll(dir, 0o700); err != nil {
			return fmt.Errorf("创建 runtime 目录失败: %w", err)
		}
	}
	tmp, err := os.CreateTemp(dir, ".mcp_token-*")
	if err != nil {
		return fmt.Errorf("创建令牌临时文件失败: %w", err)
	}
	tmpName := tmp.Name()
	// 无论成功失败都要清理：失败时留下的是"一个含明文令牌的临时文件"，比不写更糟。
	defer func() { _ = os.Remove(tmpName) }()

	if err := tmp.Chmod(0o600); err != nil {
		tmp.Close()
		return fmt.Errorf("设置令牌文件权限失败: %w", err)
	}
	if _, err := tmp.WriteString(tok); err != nil {
		tmp.Close()
		return fmt.Errorf("写入对外 MCP 令牌失败: %w", err)
	}
	// fsync：令牌是"重启后还能用同一把"的前提，掉电丢内容会表现为"客户端突然 401"。
	if err := tmp.Sync(); err != nil {
		tmp.Close()
		return fmt.Errorf("同步令牌文件失败: %w", err)
	}
	if err := tmp.Close(); err != nil {
		return fmt.Errorf("关闭令牌临时文件失败: %w", err)
	}
	if err := os.Rename(tmpName, path); err != nil {
		return fmt.Errorf("替换令牌文件失败: %w", err)
	}
	return nil
}

// TokenEqual 用常量时间比较校验令牌。
//
// 为什么不用 `==`：字符串比较逐字节短路，耗时与"前多少位相同"相关。
// 本机场景下很难利用，但常量时间比较的成本是零，没有理由不做（与 IPC 令牌同一理由）。
//
// ⚠️ **长度不等也必须走同一条路径**：`subtle.ConstantTimeCompare` 对不等长直接返回 0，
// 不 panic —— 这是我们要的行为（不要为了"更常量"去补齐长度，那会引入新的分支）。
//
// ⚠️⚠️ **两个空串必须先拦掉**：`subtle.ConstantTimeCompare([]byte(""), []byte(""))`
// 返回 **1**（相等）。而"空令牌"在我们的语义里是"还没生成令牌"，不是"令牌是空的"——
// 漏了这一条，"服务没起来 + 客户端也没带令牌"会被判成认证通过。这是本函数唯一的
// 非恒定时间分支，但它只泄露"令牌为空"这一公开事实。
func TokenEqual(a, b string) bool {
	if a == "" || b == "" {
		return false
	}
	return subtle.ConstantTimeCompare([]byte(a), []byte(b)) == 1
}

// MaskToken 返回可写进日志 / 界面的掩码形式：**保留首尾，中间打点**。
//
// 方案 §19：日志与导出文档都不许出现令牌全文。首尾各留几位有两个用处：
// ① 排障时能分辨"客户端配的是不是同一把令牌"（只留前 6 位时，同一批生成的
// 令牌很难看出差别）；② 界面上一眼能看出"这是一把被遮住的密钥"，而不是一段
// 被截断的乱码（2026-10-18 所有者截图反馈「太潦草」）。
//
// 点数按"省略了多少位"算但封顶 16：真按 64 位打 54 个点，字段里会溢出去。
func MaskToken(tok string) string {
	const (
		head    = 6
		tail    = 4
		maxDots = 16
	)
	if len(tok) <= head+tail {
		return strings.Repeat("•", maxDots)
	}
	dots := len(tok) - head - tail
	if dots > maxDots {
		dots = maxDots
	}
	return tok[:head] + strings.Repeat("•", dots) + tok[len(tok)-tail:]
}
