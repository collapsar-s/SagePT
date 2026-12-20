// Package buildinfo · 本进程可执行文件的构建指纹。
//
// 为什么要有它：GUI 连接核心时需要分辨"跑着的进程"和"磁盘上的程序"是不是
// 同一次编译 —— 界面见到"已有核心在运行"会直接复用旧进程，此后核心新增的
// 方法在旧进程上全是 unknown method（2026-10-07 真机踩到：磁盘二进制已是
// 新编译，进程还是几天前启动的旧核心）。核心在健康检查里上报自身哈希，
// 界面与磁盘文件比对，不一致就给一句人话"请重启应用"。
//
// 为什么在**启动时**就算定：进程跑着的时候磁盘上的二进制可能被重新编译替换，
// 那时再算，算到的是新文件的哈希 —— 旧进程会冒充新构建，恰恰放过要抓的形态。
// 所以 main 在起服务前先调一次 Fingerprint 把值定死，此后只读缓存。
package buildinfo

import (
	"crypto/sha256"
	"encoding/hex"
	"io"
	"os"
	"sync"
)

var (
	once   sync.Once
	cached string
)

// Fingerprint 返回本进程可执行文件的 SHA-256（64 位小写十六进制）。
//
// 读不到自身（罕见：可执行文件被删 / 平台限制）返回空串 —— 界面侧把空当
// "旧编译"处理，宁可误报"请重启"也不假报"一致"。
func Fingerprint() string {
	once.Do(compute)
	return cached
}

func compute() {
	exe, err := os.Executable()
	if err != nil {
		return
	}
	f, err := os.Open(exe)
	if err != nil {
		return
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return
	}
	cached = hex.EncodeToString(h.Sum(nil))
}
