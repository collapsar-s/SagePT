package audit

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"strconv"
)

// GenesisHash 是首条记录的 prev_hash（设计方案 §5.4.3：「0」× 64）。
const GenesisHash = "0000000000000000000000000000000000000000000000000000000000000000"

// Actor 取值（设计方案 §8.2，与 migrations/sqlite/0002_audit.sql 的 actor 列注释一致）。
//
// ⚠️ 写入方必须从这些常量取值，不得再写裸字面量 —— 2026-09-26 之前代码里
// 只出现过 user / system 两个值（设计写了四种、实现只认两种，登记为缺陷 B-2）；
// ai-agent 随「AI 调工具」批次开始产生记录（`server/ai_dispatch.go`）。
const (
	ActorUser      = "user"       // 人在界面上的操作（工作流的运行也是人点出来的）
	ActorAIAgent   = "ai-agent"   // AI 进程发起的动作（经专线白名单闸门进来的）
	ActorSystem    = "system"     // 核心自己记的（如 audit_degraded / 审计自愈）
	ActorMCPClient = "mcp-client" // 外部 MCP 客户端调工具（2026-10-17 起真实产生：建任务与开始执行两条）
)

// Source 取值（与 storage.ValidTaskSources 同一张表：ui / ai / mcp / workflow / scheduler）。
const (
	SourceUI        = "ui"
	SourceAI        = "ai"
	SourceMCP       = "mcp"
	SourceWorkflow  = "workflow"
	SourceScheduler = "scheduler"
)

// Record 是一条审计记录的**参与哈希**的部分。
//
// 注意 status 与 business_ref **不在其中** —— 它们需要被后续更新（intent → committed），
// 参与哈希就会破坏「只追加不修改」的语义（§5.4.3）。
type Record struct {
	Seq       int64
	PrevHash  string
	EventType string
	Actor     string
	Source    string
	ProjectID string
	Target    string
	Detail    string
	TSUtc     string
}

// Canonical 把一条记录编码成参与哈希的字节串。
//
// 编码方式：每个字段写成 `十进制长度 + ":" + 原文`，依次拼接。
// 为什么不用简单的 `|` 分隔：字段里（尤其 detail 这个 JSON）完全可能出现分隔符，
// 那就存在"两条不同记录算出同一个哈希"的构造可能 —— 对哈希链来说这是致命的。
// 长度前缀让编码无歧义。
//
// 这个函数是**跨语言契约**：将来 Python 侧要独立校验审计链，必须用同一编码。
func Canonical(r Record) []byte {
	fields := []string{
		strconv.FormatInt(r.Seq, 10),
		r.PrevHash,
		r.EventType,
		r.Actor,
		r.Source,
		r.ProjectID,
		r.Target,
		r.Detail,
		r.TSUtc,
	}
	// 预分配：内容长度 + 每个字段的长度前缀（留 4 位足够，最大 9999 字节/字段）
	buf := make([]byte, 0, 128)
	for _, f := range fields {
		buf = append(buf, []byte(strconv.Itoa(len(f)))...)
		buf = append(buf, ':')
		buf = append(buf, []byte(f)...)
	}
	return buf
}

// ComputeHash 计算 record_hash = HMAC-SHA256(K, canonical)（十六进制小写）。
func ComputeHash(key []byte, r Record) string {
	mac := hmac.New(sha256.New, key)
	mac.Write(Canonical(r))
	return hex.EncodeToString(mac.Sum(nil))
}

// ChainHead 是链头检查点里记录的内容（§5.4.5）。
type ChainHead struct {
	Seq            int64  `json:"seq"`
	RecordHash     string `json:"record_hash"`
	KeyFingerprint string `json:"key_fingerprint"`
	TSUtc          string `json:"ts_utc"`
}
