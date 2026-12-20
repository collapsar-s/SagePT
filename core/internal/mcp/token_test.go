package mcp

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// A-8：令牌文件 0600、64 位十六进制、日志里只留前 6 位。
func TestTokenFileIsPrivateAndWellFormed(t *testing.T) {
	path := TokenPath(t.TempDir())
	tok, err := RegenerateToken(path)
	if err != nil {
		t.Fatalf("生成令牌失败: %v", err)
	}
	if len(tok) != 64 {
		t.Fatalf("令牌应为 64 位十六进制，实际 %d 位", len(tok))
	}
	for _, r := range tok {
		if !strings.ContainsRune("0123456789abcdef", r) {
			t.Fatalf("令牌含非十六进制字符 %q", r)
		}
	}

	st, err := os.Stat(path)
	if err != nil {
		t.Fatalf("令牌文件不存在: %v", err)
	}
	if perm := st.Mode().Perm(); perm != 0o600 {
		t.Fatalf("令牌文件权限应为 0600，实际 %04o", perm)
	}

	// 落盘内容与返回值一致（否则界面复制的令牌和客户端实际要用的不是同一把）。
	onDisk, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("读令牌文件失败: %v", err)
	}
	if strings.TrimSpace(string(onDisk)) != tok {
		t.Fatal("文件内容与返回的令牌不一致")
	}
}

// 轮换后旧令牌立刻失效 —— 这是"怀疑泄露时唯一可靠的处理"。
func TestRegenerateRotatesToken(t *testing.T) {
	path := TokenPath(t.TempDir())
	first, err := RegenerateToken(path)
	if err != nil {
		t.Fatalf("首次生成失败: %v", err)
	}
	second, err := RegenerateToken(path)
	if err != nil {
		t.Fatalf("轮换失败: %v", err)
	}
	if first == second {
		t.Fatal("轮换后令牌不该相同")
	}
	if TokenEqual(first, second) {
		t.Fatal("旧令牌不该还能通过比较")
	}
	loaded, err := LoadOrCreateToken(path)
	if err != nil {
		t.Fatalf("读取失败: %v", err)
	}
	if loaded != second {
		t.Fatal("读取到的不是轮换后的新令牌")
	}
}

// 已有文件时 LoadOrCreate 不许覆盖 —— 否则每次读都换一把，客户端永远配不上。
func TestLoadOrCreateKeepsExistingToken(t *testing.T) {
	path := TokenPath(t.TempDir())
	first, err := LoadOrCreateToken(path)
	if err != nil {
		t.Fatalf("首次创建失败: %v", err)
	}
	second, err := LoadOrCreateToken(path)
	if err != nil {
		t.Fatalf("再次读取失败: %v", err)
	}
	if first != second {
		t.Fatal("已有令牌被覆盖了")
	}
}

// 文件内容过短 = 被截断 / 被别的程序写过 → 如实报错，不许当令牌用。
func TestLoadOrCreateRejectsTruncatedFile(t *testing.T) {
	dir := t.TempDir()
	path := TokenPath(dir)
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatalf("建目录失败: %v", err)
	}
	if err := os.WriteFile(path, []byte("short"), 0o600); err != nil {
		t.Fatalf("写文件失败: %v", err)
	}
	if _, err := LoadOrCreateToken(path); err == nil {
		t.Fatal("过短的令牌文件应报错")
	}
}

// 常量时间比较：长度不等返回 false 且不 panic（这是 subtle 的既有语义，
// 但"不 panic"是我们要保的契约 —— 曾经有过版本靠补长度实现，反而引入分支）。
func TestTokenEqualHandlesDifferentLengths(t *testing.T) {
	if TokenEqual("abc", "abcd") {
		t.Fatal("长度不同的串不该相等")
	}
	if TokenEqual("", "") {
		t.Fatal("两个空串也不该判等（空令牌 = 没令牌）")
	}
	if !TokenEqual("abc", "abc") {
		t.Fatal("相同串应判等")
	}
}

// 掩码保留首尾、中间打点：够分辨"是不是同一把"，不够被爆破。
func TestMaskTokenKeepsOnlyEnds(t *testing.T) {
	tok := "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789"
	got := MaskToken(tok)
	want := "abcdef" + strings.Repeat("•", 16) + "6789"
	if got != want {
		t.Fatalf("掩码应为「前 6 位 + 16 个点 + 后 4 位」，实际 %q", got)
	}
	if strings.Contains(got, "0123") {
		t.Fatal("掩码不该泄露中间内容")
	}
	if MaskToken("abc") != strings.Repeat("•", 16) {
		t.Fatal("过短的令牌应整体隐藏")
	}
	if len(got) >= len(tok) {
		t.Fatal("掩码必须比原文短（否则等于没遮）")
	}
}
