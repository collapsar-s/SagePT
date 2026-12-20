// Package aibridge 是 Go Core ↔ Python AI 之间的**专线**（设计方案 §8.2）。
//
// 通道形态：Python 子进程的 stdin / stdout 上跑 **stdio JSON-RPC 2.0**，
// 每条消息前面加 **4 字节大端长度前缀**（粘包就靠它解决）。
//
// 为什么不用 gRPC / HTTP：这条线只在本机两个进程之间，stdio 管道没有端口暴露、
// 没有网络栈依赖，进程死了管道立刻断 —— "AI 挂了核心必须马上知道"是免费的。
//
// 方向（一条管道双向复用）：
//
//	Go → Python   请求：health.ping（现在）、llm.chat / llm.cancel（对话批次）
//	Python → Go   请求：tool.invoke（工具批次）；**白名单闸门在本包**（fail-closed）
//	双方          通知帧：流式增量（见 merge 方案 §3.2.3 的流式语义）
package aibridge

import (
	"encoding/binary"
	"fmt"
	"io"
)

// MaxFrameSize 单帧上限（4MB）。
//
// 为什么要有上限：帧长是**对端说的**，没有上限的话一个坏掉的（或被攻陷的）
// 对端报一个 2GB 的长度，ReadFrame 就会试图分配 2GB —— 专线是给"增量文本"
// 走的，4MB 已经是宽容值。超限一律按协议故障断线，而不是硬着头皮读。
const MaxFrameSize = 4 << 20

// WriteFrame 写一帧：4 字节大端长度前缀 + 载荷。
func WriteFrame(w io.Writer, payload []byte) error {
	if len(payload) > MaxFrameSize {
		return fmt.Errorf("帧长 %d 超过上限 %d（拒绝发送）", len(payload), MaxFrameSize)
	}
	var prefix [4]byte
	binary.BigEndian.PutUint32(prefix[:], uint32(len(payload)))
	if _, err := w.Write(prefix[:]); err != nil {
		return fmt.Errorf("写长度前缀失败: %w", err)
	}
	if _, err := w.Write(payload); err != nil {
		return fmt.Errorf("写帧载荷失败: %w", err)
	}
	return nil
}

// ReadFrame 读一帧。对端干净关闭（EOF）返回 io.EOF，半截帧/超限/坏前缀都返回错误。
func ReadFrame(r io.Reader) ([]byte, error) {
	var prefix [4]byte
	if _, err := io.ReadFull(r, prefix[:]); err != nil {
		if err == io.EOF || err == io.ErrUnexpectedEOF {
			return nil, io.EOF
		}
		return nil, fmt.Errorf("读长度前缀失败: %w", err)
	}
	size := binary.BigEndian.Uint32(prefix[:])
	if size > MaxFrameSize {
		return nil, fmt.Errorf("对端声明帧长 %d 超过上限 %d（协议故障，断线）", size, MaxFrameSize)
	}
	payload := make([]byte, size)
	if _, err := io.ReadFull(r, payload); err != nil {
		return nil, fmt.Errorf("读帧载荷失败: %w", err)
	}
	return payload, nil
}
