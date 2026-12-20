package audit

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"time"
)

// DefaultCheckpointName 是检查点文件的约定文件名（main.go 与备份/恢复共用，
// ★ 2026-10-25：备份包里带不带它、恢复时换不换它，两边必须指同一个名字）。
const DefaultCheckpointName = "audit_checkpoints.log"

// writeCheckpoint 把当前链头追加写入独立文件（§5.4.5）。
//
// 为什么必须落在库外：库被整体替换时，替换者不会同步替换这个文件 ——
// 于是"链头的旁证"和"链本身"就对不上了，抵赖成本被迫拉高。
// 触发时机：每 CheckpointEvery 条 或 每 CheckpointInterval（定时器见 StartCheckpointTicker）。
func (l *Log) writeCheckpoint() error {
	if l.opt.CheckpointPath == "" {
		return nil
	}
	seq, hash := l.Head()
	head := ChainHead{
		Seq:            seq,
		RecordHash:     hash,
		KeyFingerprint: l.keyFP,
		TSUtc:          time.Now().UTC().Format(time.RFC3339),
	}
	line, err := json.Marshal(head)
	if err != nil {
		return fmt.Errorf("序列化链头失败: %w", err)
	}
	if dir := filepath.Dir(l.opt.CheckpointPath); dir != "" && dir != "." {
		if err := os.MkdirAll(dir, 0o750); err != nil {
			return fmt.Errorf("创建检查点目录失败: %w", err)
		}
	}
	f, err := os.OpenFile(l.opt.CheckpointPath, os.O_WRONLY|os.O_CREATE|os.O_APPEND, 0o600)
	if err != nil {
		return fmt.Errorf("打开检查点文件失败: %w", err)
	}
	defer f.Close()
	if _, err := f.Write(append(line, '\n')); err != nil {
		return fmt.Errorf("写入检查点失败: %w", err)
	}
	return nil
}

// StartCheckpointTicker 起一个定时器，按 CheckpointInterval 落检查点。
// 返回停止函数。
func (l *Log) StartCheckpointTicker() func() {
	if l.opt.CheckpointPath == "" {
		return func() {}
	}
	stop := make(chan struct{})
	go func() {
		t := time.NewTicker(l.opt.CheckpointInterval)
		defer t.Stop()
		for {
			select {
			case <-t.C:
				if err := l.writeCheckpoint(); err != nil {
					l.markDegraded(err)
				}
			case <-stop:
				return
			}
		}
	}()
	return func() { close(stop) }
}

// lastCheckpoint 读取检查点文件的最后一行。第二个返回值为 false 表示文件不存在或为空。
func lastCheckpoint(path string) (ChainHead, bool, error) {
	if path == "" {
		return ChainHead{}, false, nil
	}
	f, err := os.Open(path)
	if err != nil {
		if os.IsNotExist(err) {
			return ChainHead{}, false, nil
		}
		return ChainHead{}, false, fmt.Errorf("打开检查点文件失败: %w", err)
	}
	defer f.Close()

	var last string
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 0, 64*1024), 1024*1024)
	for sc.Scan() {
		if line := sc.Text(); len(line) > 0 {
			last = line
		}
	}
	if err := sc.Err(); err != nil {
		return ChainHead{}, false, fmt.Errorf("读取检查点失败: %w", err)
	}
	if last == "" {
		return ChainHead{}, false, nil
	}
	var head ChainHead
	if err := json.Unmarshal([]byte(last), &head); err != nil {
		return ChainHead{}, false, fmt.Errorf("解析检查点失败: %w", err)
	}
	return head, true, nil
}
