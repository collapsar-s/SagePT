package server

import (
	"crypto/rand"
	"crypto/subtle"
	"encoding/hex"
	"fmt"
	"os"
	"path/filepath"
)

// TokenHeader 是握手令牌所在的自定义头。
//
// 为什么不用标准 Authorization：这是本机内部通道，不经过任何标准代理/网关，
// 用自定义头能避免"被某个中间件顺手改写/剥离"。
const TokenHeader = "x-sagept-token"

// tokenBytes 是令牌长度（32 字节 → 64 位十六进制）。
const tokenBytes = 32

// LoadOrCreateToken 读取或首次生成 IPC 令牌。
//
// 设计依据（§8.1 补充要求）：gRPC **握手令牌校验**。
// 令牌落在 data/runtime/（§7.1 规定 runtime/ 放"IPC / MCP 令牌、endpoint.json"），
// 权限 0600，只有本机当前用户可读。
func LoadOrCreateToken(path string) (string, error) {
	if b, err := os.ReadFile(path); err == nil {
		if len(b) < 32 {
			return "", fmt.Errorf("IPC 令牌文件内容异常（长度 %d）", len(b))
		}
		return string(b), nil
	} else if !os.IsNotExist(err) {
		return "", fmt.Errorf("读取 IPC 令牌失败: %w", err)
	}

	raw := make([]byte, tokenBytes)
	if _, err := rand.Read(raw); err != nil {
		return "", fmt.Errorf("生成 IPC 令牌失败: %w", err)
	}
	token := hex.EncodeToString(raw)

	if dir := filepath.Dir(path); dir != "" && dir != "." {
		if err := os.MkdirAll(dir, 0o750); err != nil {
			return "", fmt.Errorf("创建 runtime 目录失败: %w", err)
		}
	}
	// O_EXCL 语义同审计密钥：并发首启只有一个能创建成功，另一个直接读现成的。
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if err != nil {
		if os.IsExist(err) {
			b, rerr := os.ReadFile(path)
			if rerr != nil {
				return "", fmt.Errorf("并发创建令牌后读取失败: %w", rerr)
			}
			return string(b), nil
		}
		return "", fmt.Errorf("创建 IPC 令牌失败: %w", err)
	}
	defer f.Close()
	if _, err := f.WriteString(token); err != nil {
		return "", fmt.Errorf("写入 IPC 令牌失败: %w", err)
	}
	return token, nil
}

// TokenEqual 用常量时间比较做令牌校验。
//
// 为什么不能用 == ：字符串比较是逐字节短路返回的，比较耗时与"前多少位相同"相关。
// 攻击者虽然在本机上很难利用这一点，但常量时间比较的成本是零，没有理由不做。
func TokenEqual(a, b string) bool {
	return subtle.ConstantTimeCompare([]byte(a), []byte(b)) == 1
}
