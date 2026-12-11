// Package audit 实现设计方案 V6.2 §5.4「审计与抗抵赖」。
//
// 本包是「操作流水账」的唯一写入者。四条不可让步的性质：
//
//	只追加      —— 已落库的记录不修改（status/business_ref 除外，且它们不参与哈希）
//	严格有序    —— seq 由单一协程分配，写入串行化（§5.4.6）
//	不可丢弃    —— 队列满时**阻塞业务**而非丢弃："宁可降速不可断链"
//	失败即拒绝  —— 预写 intent 失败，该业务操作直接失败（fail-closed）
//
// 关于第 4 条，可实现的承诺必须表述为「**预写 intent 失败即拒绝业务**」，
// 而不是「审计写入失败则业务失败」—— 后者在跨库场景下不可能成立（§5.4.4）。
package audit

import (
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"os"
	"path/filepath"
)

// keySize 是 HMAC 密钥长度（设计方案 §5.4.3：32 字节随机数）。
const keySize = 32

// LoadOrCreateKey 读取密钥；不存在则生成并落盘（0600 权限）。
//
// ⚠️ 与设计方案的偏差（必须报告，不得静默）：§5.4.3 要求密钥「存 OS 钥匙串」。
// 本期先落地为**权限 0600 的本地密钥文件**，钥匙串集成列为待办。
// 差别在于：钥匙串能借助系统登录凭据做访问控制，本地文件只能靠文件权限。
// 对单机单用户工具（本平台定位见设计方案 §1.5：V1 单机单用户）这个差别可接受，但不可长期不换。
func LoadOrCreateKey(path string) ([]byte, error) {
	if b, err := os.ReadFile(path); err == nil {
		if len(b) != keySize {
			return nil, fmt.Errorf("审计密钥长度不对：期望 %d 字节，实际 %d 字节", keySize, len(b))
		}
		return b, nil
	} else if !os.IsNotExist(err) {
		return nil, fmt.Errorf("读取审计密钥失败: %w", err)
	}

	key := make([]byte, keySize)
	if _, err := rand.Read(key); err != nil {
		return nil, fmt.Errorf("生成审计密钥失败: %w", err)
	}
	if dir := filepath.Dir(path); dir != "" && dir != "." {
		if err := os.MkdirAll(dir, 0o750); err != nil {
			return nil, fmt.Errorf("创建密钥目录失败: %w", err)
		}
	}
	// O_EXCL：两个进程同时首启时，只有一个能创建成功，另一个会拿到 ErrExist，
	// 从而避免"各自生成一把密钥、各写一半链"这种最坏情况。
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if err != nil {
		if os.IsExist(err) {
			b, rerr := os.ReadFile(path)
			if rerr != nil {
				return nil, fmt.Errorf("并发创建密钥后读取失败: %w", rerr)
			}
			return b, nil
		}
		return nil, fmt.Errorf("创建密钥文件失败: %w", err)
	}
	defer f.Close()
	if _, err := f.Write(key); err != nil {
		return nil, fmt.Errorf("写入密钥失败: %w", err)
	}
	return key, nil
}

// Fingerprint 返回密钥指纹，用于区分「密钥换了」与「数据被改了」（§5.4.5）。
// 只取前 16 个十六进制字符 —— 指纹要写进检查点文件，短一点便于肉眼比对，
// 且它本身不是密钥，泄露不构成风险。
func Fingerprint(key []byte) string {
	sum := sha256.Sum256(key)
	return hex.EncodeToString(sum[:])[:16]
}
