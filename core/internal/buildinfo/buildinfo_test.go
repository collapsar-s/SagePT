package buildinfo

import (
	"crypto/sha256"
	"encoding/hex"
	"io"
	"os"
	"testing"
)

// 指纹必须等于"手工算一遍自身文件"的结果 —— 换句话说，报的就是这个进程
// 真正跑着的那个文件，不是别的什么。测试二进制也是真文件，直接当被测对象。
func TestFingerprintMatchesExecutableFile(t *testing.T) {
	exe, err := os.Executable()
	if err != nil {
		t.Fatalf("拿不到测试进程自身路径: %v", err)
	}
	f, err := os.Open(exe)
	if err != nil {
		t.Fatalf("打不开自身文件: %v", err)
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		t.Fatalf("读自身文件失败: %v", err)
	}
	want := hex.EncodeToString(h.Sum(nil))

	got := Fingerprint()
	if got == "" {
		t.Fatal("指纹为空 —— 读不到自身就该报错，不该静默给空")
	}
	if got != want {
		t.Fatalf("指纹与自身文件哈希不一致：got=%s want=%s", got, want)
	}
}

// 两次调用必须同值（once 缓存）—— 界面比对依赖它稳定。
func TestFingerprintStableAcrossCalls(t *testing.T) {
	a := Fingerprint()
	b := Fingerprint()
	if a == "" || a != b {
		t.Fatalf("指纹不稳定：第一次=%s 第二次=%s", a, b)
	}
}
