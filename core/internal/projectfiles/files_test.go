package projectfiles

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestCleanRelativeRejectsEscapes(t *testing.T) {
	bad := []string{
		"", "/tmp/report.md", `..\report.md`, "../report.md",
		"reports/../../secret.md", "reports//report.md", "reports/./report.md",
		"report\x00.md",
	}
	for _, value := range bad {
		if _, err := CleanRelative(value); err == nil {
			t.Errorf("路径 %q 应被拒绝", value)
		}
	}
	got, err := CleanRelative("reports/2026/report.md")
	if err != nil || got != "reports/2026/report.md" {
		t.Fatalf("合法相对路径解析错误: %q %v", got, err)
	}
}

func TestResolveRejectsSymlinkBelowProjectRoot(t *testing.T) {
	root := t.TempDir()
	if err := os.Mkdir(filepath.Join(root, "reports"), 0o750); err != nil {
		t.Fatal(err)
	}
	outside := t.TempDir()
	if err := os.WriteFile(filepath.Join(outside, "secret.md"), []byte("secret"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(outside, filepath.Join(root, "reports", "escape")); err != nil {
		t.Skipf("当前平台不支持符号链接: %v", err)
	}
	if _, _, err := ResolveForWrite(root, "reports/escape/new.md"); err == nil {
		t.Fatal("写入路径不得经过指向项目外的符号链接")
	}
	if _, err := ResolveExisting(root, "reports/escape/secret.md"); err == nil {
		t.Fatal("读取路径不得经过指向项目外的符号链接")
	}
}

func TestProjectRootKeepsIDAsOpaqueComponent(t *testing.T) {
	dataRoot := t.TempDir()
	for _, id := range []string{"../escape", "a/b", `a\b`, ".", ".."} {
		if _, err := ProjectRoot(dataRoot, id); err == nil {
			t.Errorf("项目编号 %q 不得被当成路径", id)
		}
	}
	root, err := ProjectRoot(dataRoot, "project-a")
	if err != nil {
		t.Fatal(err)
	}
	if !strings.HasSuffix(filepath.ToSlash(root), "/projects/project-a") {
		t.Fatalf("项目根目录位置错误: %s", root)
	}
}

func TestCleanArchiveEntryRejectsUnsafeEntries(t *testing.T) {
	for _, value := range []string{
		"../escape.md", "/etc/passwd", `reports\escape.md`, "reports/../../escape.md", "",
	} {
		if _, err := CleanArchiveEntry(value); err == nil {
			t.Errorf("危险压缩包条目 %q 必须被拒绝", value)
		}
	}
	got, err := CleanArchiveEntry("reports/final/report.md")
	if err != nil || got != "reports/final/report.md" {
		t.Fatalf("合法压缩包条目解析错误: %q %v", got, err)
	}
}
