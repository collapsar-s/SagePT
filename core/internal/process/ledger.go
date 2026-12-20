// Package process 是设计方案 V6.2 §13.1 中「进程管理」的落地。
//
// 本期只落一件事：**单实例锁**。
//
// 为什么这件事必须最先做（而不是"以后再加"）：
// 审计链的 seq 由"唯一写入者"分配（§5.4.2）。如果同时起了两个 core 进程，
// 两个进程会各自认为自己是唯一写入者，各自从库里读出同一个链头，然后各自往后写 ——
// **同一条链上会出现两个 seq 相同或 prev_hash 指向不同分支的记录**。
// 那不是性能问题，是账本从那一刻起永久不可信。
package process

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"syscall"
	"time"
)

// LockInfo 是锁文件里记录的内容。
type LockInfo struct {
	PID       int    `json:"pid"`
	StartedAt string `json:"started_at"`
	Version   string `json:"version"`
}

// Ledger 持有单实例锁。
type Ledger struct {
	path string
	f    *os.File
}

// Acquire 取得单实例锁。
//
// 用 O_EXCL 创建锁文件：这是**原子**的，两个进程同时抢只有一个能成功。
// 发现锁文件已存在时，不直接失败，而是先判断持有者是否还活着 ——
// 否则进程被 kill -9 之后（不会走清理逻辑）用户就再也启动不起来了。
func Acquire(path, version string) (*Ledger, error) {
	if dir := filepath.Dir(path); dir != "" && dir != "." {
		if err := os.MkdirAll(dir, 0o750); err != nil {
			return nil, fmt.Errorf("创建锁目录失败: %w", err)
		}
	}

	for attempt := 0; attempt < 2; attempt++ {
		f, err := os.OpenFile(path, os.O_RDWR|os.O_CREATE|os.O_EXCL, 0o600)
		if err == nil {
			info := LockInfo{
				PID:       os.Getpid(),
				StartedAt: time.Now().UTC().Format(time.RFC3339),
				Version:   version,
			}
			b, _ := json.Marshal(info)
			if _, werr := f.Write(b); werr != nil {
				f.Close()
				_ = os.Remove(path)
				return nil, fmt.Errorf("写入锁文件失败: %w", werr)
			}
			return &Ledger{path: path, f: f}, nil
		}
		if !errors.Is(err, os.ErrExist) {
			return nil, fmt.Errorf("创建锁文件失败: %w", err)
		}

		// 锁文件已存在：判断持有者是否还活着
		holder, rerr := readLock(path)
		if rerr != nil || holder.PID <= 0 {
			// 锁文件损坏 → 当成遗留物清掉重试
			_ = os.Remove(path)
			continue
		}
		if processAlive(holder.PID) {
			return nil, fmt.Errorf(
				"SagePT 核心已在运行（pid=%d，启动于 %s）。同时运行两个实例会让审计链的序号分叉，故拒绝启动。",
				holder.PID, holder.StartedAt)
		}
		// 持有者已死（可能是被 kill -9），清掉遗留锁重试
		_ = os.Remove(path)
	}
	return nil, fmt.Errorf("获取单实例锁失败：锁文件被反复抢占（%s）", path)
}

// Release 释放锁并删除锁文件。
func (l *Ledger) Release() error {
	if l == nil {
		return nil
	}
	var firstErr error
	if l.f != nil {
		if err := l.f.Close(); err != nil {
			firstErr = err
		}
	}
	if err := os.Remove(l.path); err != nil && !errors.Is(err, os.ErrNotExist) && firstErr == nil {
		firstErr = err
	}
	return firstErr
}

func readLock(path string) (LockInfo, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return LockInfo{}, err
	}
	var info LockInfo
	if err := json.Unmarshal(b, &info); err != nil {
		return LockInfo{}, err
	}
	return info, nil
}

// processAlive 用信号 0 探测进程是否存在。
// 信号 0 不真的投递信号，只做权限与存在性检查 —— 是判断"进程还在不在"的标准手法。
func processAlive(pid int) bool {
	p, err := os.FindProcess(pid)
	if err != nil {
		return false
	}
	err = p.Signal(syscall.Signal(0))
	if err == nil {
		return true
	}
	return errors.Is(err, os.ErrPermission)
}
