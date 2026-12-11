package process

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// 两个实例同时运行会让审计链的序号分叉，所以第二个必须被拒绝。
func TestSecondInstanceIsRejected(t *testing.T) {
	path := filepath.Join(t.TempDir(), "core.lock")

	first, err := Acquire(path, "v1")
	if err != nil {
		t.Fatalf("第一个实例应能取到锁: %v", err)
	}
	defer first.Release()

	_, err = Acquire(path, "v1")
	if err == nil {
		t.Fatal("第二个实例必须被拒绝，否则审计链会分叉")
	}
	if !strings.Contains(err.Error(), "已在运行") {
		t.Fatalf("错误信息应说清原因，实际：%v", err)
	}
}

func TestReleaseAllowsReacquire(t *testing.T) {
	path := filepath.Join(t.TempDir(), "core.lock")

	l, err := Acquire(path, "v1")
	if err != nil {
		t.Fatal(err)
	}
	if err := l.Release(); err != nil {
		t.Fatalf("释放失败: %v", err)
	}
	l2, err := Acquire(path, "v1")
	if err != nil {
		t.Fatalf("释放后应能重新取锁: %v", err)
	}
	defer l2.Release()
}

// 进程被 kill -9 后不会走清理逻辑，遗留的锁必须能被接管 ——
// 否则用户再也启动不起来了。
func TestStaleLockIsReclaimed(t *testing.T) {
	path := filepath.Join(t.TempDir(), "core.lock")

	// 找一个几乎不可能存在的 pid
	stale := []byte(`{"pid":999999,"started_at":"2020-01-01T00:00:00Z","version":"v0"}`)
	if err := os.WriteFile(path, stale, 0o600); err != nil {
		t.Fatal(err)
	}

	l, err := Acquire(path, "v1")
	if err != nil {
		t.Fatalf("遗留锁应能被接管，实际：%v", err)
	}
	defer l.Release()
}

func TestCorruptLockIsReclaimed(t *testing.T) {
	path := filepath.Join(t.TempDir(), "core.lock")
	if err := os.WriteFile(path, []byte("这不是 JSON"), 0o600); err != nil {
		t.Fatal(err)
	}
	l, err := Acquire(path, "v1")
	if err != nil {
		t.Fatalf("损坏的锁文件应被清掉重试，实际：%v", err)
	}
	defer l.Release()
}
