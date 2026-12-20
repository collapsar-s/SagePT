// Package projectfiles resolves project-managed file paths beneath a single
// project root. It rejects absolute paths, traversal, unsafe project
// components, and symlinks encountered below the data root.
package projectfiles

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

// ProjectRoot returns the canonical data/projects/<project_id> directory and
// creates it when needed. projectID is an opaque identifier, never a path.
func ProjectRoot(dataRoot, projectID string) (string, error) {
	if strings.TrimSpace(dataRoot) == "" {
		return "", fmt.Errorf("数据根目录不能为空")
	}
	projectID = strings.TrimSpace(projectID)
	if err := validateComponent(projectID); err != nil {
		return "", fmt.Errorf("项目编号不能作为目录名: %w", err)
	}
	base, err := filepath.Abs(dataRoot)
	if err != nil {
		return "", fmt.Errorf("解析数据根目录失败: %w", err)
	}
	if err := os.MkdirAll(base, 0o750); err != nil {
		return "", fmt.Errorf("创建数据根目录失败: %w", err)
	}
	canonicalBase, err := filepath.EvalSymlinks(base)
	if err != nil {
		return "", fmt.Errorf("解析数据根目录真实路径失败: %w", err)
	}
	projectsDir := filepath.Join(canonicalBase, "projects")
	if err := ensureDirectory(projectsDir); err != nil {
		return "", err
	}
	root := filepath.Join(projectsDir, projectID)
	if err := ensureDirectory(root); err != nil {
		return "", err
	}
	return root, nil
}

// ResolveForWrite validates a project-relative logical path and prepares its
// existing parent directories without following symlinks.
func ResolveForWrite(root, logical string) (absolute, relative string, err error) {
	clean, err := CleanRelative(logical)
	if err != nil {
		return "", "", err
	}
	root, err = canonicalRoot(root)
	if err != nil {
		return "", "", err
	}
	current := root
	parts := strings.Split(clean, "/")
	for _, part := range parts[:len(parts)-1] {
		current = filepath.Join(current, part)
		if err := ensureDirectory(current); err != nil {
			return "", "", err
		}
	}
	target := filepath.Join(root, filepath.FromSlash(clean))
	info, statErr := os.Lstat(target)
	switch {
	case statErr == nil && info.Mode()&os.ModeSymlink != 0:
		return "", "", fmt.Errorf("项目文件不得是符号链接")
	case statErr == nil && info.IsDir():
		return "", "", fmt.Errorf("项目文件目标不能是目录")
	case statErr != nil && !os.IsNotExist(statErr):
		return "", "", fmt.Errorf("检查项目文件目标失败: %w", statErr)
	}
	return target, clean, nil
}

// ResolveExisting resolves an existing regular project file, rejecting any
// symlink component below the project root.
func ResolveExisting(root, logical string) (string, error) {
	clean, err := CleanRelative(logical)
	if err != nil {
		return "", err
	}
	root, err = canonicalRoot(root)
	if err != nil {
		return "", err
	}
	current := root
	parts := strings.Split(clean, "/")
	for index, part := range parts {
		current = filepath.Join(current, part)
		info, err := os.Lstat(current)
		if err != nil {
			return "", fmt.Errorf("项目文件不可用: %w", err)
		}
		if info.Mode()&os.ModeSymlink != 0 {
			return "", fmt.Errorf("项目文件路径包含符号链接")
		}
		if index < len(parts)-1 && !info.IsDir() {
			return "", fmt.Errorf("项目文件父路径不是目录")
		}
		if index == len(parts)-1 && !info.Mode().IsRegular() {
			return "", fmt.Errorf("项目文件不是普通文件")
		}
	}
	return current, nil
}

// CleanRelative accepts only forward-slash relative logical names.
func CleanRelative(logical string) (string, error) {
	raw := strings.TrimSpace(logical)
	if raw == "" {
		return "", fmt.Errorf("文件相对路径不能为空")
	}
	if strings.ContainsRune(raw, 0) || strings.Contains(raw, "\\") ||
		filepath.IsAbs(raw) || filepath.VolumeName(raw) != "" ||
		strings.HasPrefix(raw, "/") {
		return "", fmt.Errorf("文件路径必须是项目内相对路径")
	}
	parts := strings.Split(raw, "/")
	for _, part := range parts {
		if part == "" || part == "." || part == ".." {
			return "", fmt.Errorf("文件路径不得包含空段、当前目录或上级目录")
		}
		if err := validateComponent(part); err != nil {
			return "", fmt.Errorf("文件路径段不合法: %w", err)
		}
	}
	return strings.Join(parts, "/"), nil
}

// CleanArchiveEntry applies the same relative path rules to archive entries.
// Callers must additionally reject entry modes that represent symlinks.
func CleanArchiveEntry(name string) (string, error) {
	return CleanRelative(name)
}

func canonicalRoot(root string) (string, error) {
	absolute, err := filepath.Abs(root)
	if err != nil {
		return "", fmt.Errorf("解析项目目录失败: %w", err)
	}
	info, err := os.Lstat(absolute)
	if err != nil {
		return "", fmt.Errorf("项目目录不可用: %w", err)
	}
	if info.Mode()&os.ModeSymlink != 0 || !info.IsDir() {
		return "", fmt.Errorf("项目目录不是安全的普通目录")
	}
	return absolute, nil
}

func ensureDirectory(path string) error {
	info, err := os.Lstat(path)
	switch {
	case os.IsNotExist(err):
		if err := os.Mkdir(path, 0o750); err != nil {
			return fmt.Errorf("创建项目目录失败: %w", err)
		}
		return nil
	case err != nil:
		return fmt.Errorf("检查项目目录失败: %w", err)
	case info.Mode()&os.ModeSymlink != 0:
		return fmt.Errorf("项目目录路径不得包含符号链接")
	case !info.IsDir():
		return fmt.Errorf("项目目录父路径不是目录")
	default:
		return nil
	}
}

func validateComponent(value string) error {
	if value == "" || value == "." || value == ".." ||
		strings.ContainsAny(value, "/\\\x00") || filepath.IsAbs(value) ||
		filepath.VolumeName(value) != "" {
		return fmt.Errorf("包含路径分隔符或保留目录名")
	}
	return nil
}
