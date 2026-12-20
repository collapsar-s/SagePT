// apikeys.go —— API Key 台账（2026-10-12，本批只做**台账**）。
//
// 改这个文件之前先读这四条：
//
//  1. **完整密钥绝不进台账、绝不回传、绝不进日志与审计。**
//     台账（settings 表的 `api_keys` 键）里只有脱敏值；完整值落在
//     `data/runtime/api.keys.json`（0600）—— 与模型配置密钥**同一做法**
//     （先例：`ai/core/credentials.py`、`core/internal/audit/key.go`）。
//     ⚠️ 设计 §6.4.2 写的是"OS 钥匙串托管"，而本批所有者裁定（2026-10-12）
//     走"本机 0600 文件"这条路 —— 理由是不让同一个平台出现两套密钥存法。
//     要改成钥匙串，改这里一处 + `ai/core/credentials.py` 一处 + 页面横幅文案，
//     并登记裁定日志。
//  2. **状态由本包算好**（`APIKeyStatus`），界面只做"代号 → 中文"的翻译。
//     同一条规则两处实现是本项目复发过的缺陷。
//  3. **过期是日期事实，不是"检测结论"。** `expired` / `expiring` 完全由
//     `expires_at` 与当前时间派生，**不需要连网**。真正需要连网的"失效检测"
//     （密钥被服务商吊销）本批不做。
//  4. **本批不声明、也不实现**「测试连接」与「轮换」：前者要真出网、
//     后者要改所有引用方的配置，都没有可验证的前提。声明了未实现的方法
//     等于给界面一个假入口。
package tools

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// ApiKeysSettingKey 是密钥台账在 settings 表里的键。
const ApiKeysSettingKey = "api_keys"

// APIKeyPurposes 是密钥用途的**代号**清单（唯一出处）。
//
// ⚠️ 刻意**不含**「模型配置」（`model`）：模型配置的密钥由「模型配置」页
// 单独维护（存在 `data/runtime/ai.keys.json`）。在这里给它留一个选项，
// 就是给使用者一个"登记了也不生效"的假入口 —— 所有者 2026-10-12 裁定。
var APIKeyPurposes = []string{"mcp_outbound", "datasource", "external_tool"}

// ValidAPIKeyPurpose 报告 p 是否是已知用途代号。
func ValidAPIKeyPurpose(p string) bool {
	for _, v := range APIKeyPurposes {
		if v == p {
			return true
		}
	}
	return false
}

// 密钥状态代号。**这是"日期 + 启用位"的事实，不是检测结论**（见文件头第 3 条）。
const (
	KeyStatusActive   = "active"   // 启用中且未临近过期
	KeyStatusExpiring = "expiring" // 启用中，距过期不足 keyExpiringWindow
	KeyStatusExpired  = "expired"  // 启用中，但过期时间已过
	KeyStatusDisabled = "disabled" // 已停用（停用盖过一切日期状态）
)

// keyExpiringWindow 是"即将过期"的窗口：距过期不足这么多天即算。
// 14 天是产品口径（够使用者安排更换），不是安全阈值。
const keyExpiringWindow = 14 * 24 * time.Hour

// APIKeyEntry 是 settings 表 JSON 数组里的一条密钥台账记录。
//
// ⚠️ **它没有 secret 字段，也永远不许加** —— 完整密钥的落点只有
// `data/runtime/api.keys.json`（见文件头第 1 条）。
type APIKeyEntry struct {
	ID        string `json:"id"`
	Name      string `json:"name"`
	Purpose   string `json:"purpose"`
	Masked    string `json:"masked"`
	Enabled   bool   `json:"enabled"`
	ExpiresAt string `json:"expires_at,omitempty"`
	CreatedAt string `json:"created_at"`
	UpdatedAt string `json:"updated_at"`
}

// ParseAPIKeys 把 settings 里的 JSON 解析成台账列表；损坏或为空返回 nil。
func ParseAPIKeys(raw string) []APIKeyEntry {
	if raw == "" {
		return nil
	}
	var entries []APIKeyEntry
	if err := json.Unmarshal([]byte(raw), &entries); err != nil {
		return nil
	}
	return entries
}

// MaskSecret 把完整密钥压成可显示的脱敏值。
//
// 规则：短密钥整串打码（前 4 后 4 一露就等于把 8 位以下的密钥全泄了）；
// 长密钥保留前 4 与后 4，中间用 `…` 表示"这里还有东西"。
func MaskSecret(secret string) string {
	s := strings.TrimSpace(secret)
	if s == "" {
		return ""
	}
	r := []rune(s)
	if len(r) <= 8 {
		return strings.Repeat("•", len(r))
	}
	return string(r[:4]) + "…" + string(r[len(r)-4:])
}

// CleanSecret 是密钥的公共校验：非空、不带换行（服务商页面复制容易多带内容）。
// 返回清洗后的值与一个**人话**错误说明（空串表示通过）。
//
// ⚠️ 错误说明里**不许带密钥本身** —— 它会被原样回给界面、可能进日志。
func CleanSecret(secret string) (string, string) {
	cleaned := strings.TrimSpace(secret)
	if cleaned == "" {
		return "", "密钥不能为空"
	}
	if strings.ContainsAny(cleaned, "\r\n") {
		return "", "密钥里含有换行符，多半是复制时多带了内容。请只复制密钥本身"
	}
	return cleaned, ""
}

// APIKeyStatus 按"启用位 + 过期时间"派生状态代号。
//
// 顺序即优先级：**停用盖过日期**（一把停用的密钥谈"即将过期"没有意义）。
// `expires_at` 解析不出来时按"不设过期"处理 —— 写入口已经挡了非法值，
// 这里兜的是历史数据，不因为一个坏日期把整条记录变成异常。
func APIKeyStatus(e APIKeyEntry, now time.Time) string {
	if !e.Enabled {
		return KeyStatusDisabled
	}
	if strings.TrimSpace(e.ExpiresAt) == "" {
		return KeyStatusActive
	}
	exp, err := time.Parse(time.RFC3339, e.ExpiresAt)
	if err != nil {
		return KeyStatusActive
	}
	if !exp.After(now) {
		return KeyStatusExpired
	}
	if exp.Sub(now) < keyExpiringWindow {
		return KeyStatusExpiring
	}
	return KeyStatusActive
}

// ============================================================
// 密钥本体的存储（`data/runtime/api.keys.json`，0600）
//
// ⚠️ **这是密钥本体唯一的落点。** 台账（settings）里只有脱敏值；
// 读写密钥本体的入口只有本节的四个函数，别在别处再开一条路 ——
// "同一件事两个入口"在本项目已出过两次事故。
// ============================================================

// APIKeysFileRelative 是密钥本体文件相对 `data/` 的路径。
// 与模型配置密钥同一目录、同一权限（先例 `ai/core/credentials.py`）。
var APIKeysFileRelative = filepath.Join("runtime", "api.keys.json")

// 文件与目录权限，与 `audit.key` / `endpoint.json` / `ai.keys.json` 一致。
const (
	apiKeysFileMode = 0o600
	runtimeDirMode  = 0o750
)

// APIKeysFilePath 返回密钥本体文件在给定数据根下的绝对路径。
func APIKeysFilePath(dataRoot string) string {
	return filepath.Join(dataRoot, APIKeysFileRelative)
}

// secretsDoc 是密钥本体文件的形状：`{"keys": {"<台账 id>": "<完整密钥>"}}`。
type secretsDoc struct {
	Keys map[string]string `json:"keys"`
}

// loadSecrets 读密钥本体。文件不存在 / 形状不对 / 损坏一律按"没有"处理 ——
// 读取路径自己兜底，写入路径再严格校验（与 `credentials.py` 同一取舍）。
func loadSecrets(dataRoot string) map[string]string {
	b, err := os.ReadFile(APIKeysFilePath(dataRoot))
	if err != nil {
		return map[string]string{}
	}
	var doc secretsDoc
	if err := json.Unmarshal(b, &doc); err != nil || doc.Keys == nil {
		return map[string]string{}
	}
	out := make(map[string]string, len(doc.Keys))
	for k, v := range doc.Keys {
		out[k] = v
	}
	return out
}

// writeSecrets 整份写回密钥本体（0600，目录 0750）。
func writeSecrets(dataRoot string, keys map[string]string) error {
	path := APIKeysFilePath(dataRoot)
	if err := os.MkdirAll(filepath.Dir(path), runtimeDirMode); err != nil {
		return err
	}
	b, err := json.MarshalIndent(secretsDoc{Keys: keys}, "", "  ")
	if err != nil {
		return err
	}
	b = append(b, '\n')
	// 先建 0600 再写，避免"创建瞬间是默认权限"的窗口（与 endpoint.json 同做法）。
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_TRUNC, apiKeysFileMode)
	if err != nil {
		return err
	}
	defer func() { _ = f.Close() }()
	if _, err := f.Write(b); err != nil {
		return err
	}
	// 文件已存在时 OpenFile 不改权限，显式再设一次。
	return os.Chmod(path, apiKeysFileMode)
}

// ReadAPIKeySecret 读一把密钥的完整值。第二个返回值为 false 表示没有。
//
// ⚠️ **调用方不得把它回给界面**（界面只认脱敏值）。它的用途是将来
// "真去调用外部服务"时取凭据 —— 本批还没有调用方。
func ReadAPIKeySecret(dataRoot, id string) (string, bool) {
	v, ok := loadSecrets(dataRoot)[id]
	return v, ok
}

// SetAPIKeySecret 写入 / 覆盖一把密钥的完整值。
func SetAPIKeySecret(dataRoot, id, secret string) error {
	keys := loadSecrets(dataRoot)
	keys[id] = secret
	return writeSecrets(dataRoot, keys)
}

// DeleteAPIKeySecret 删掉一把密钥的完整值（删除台账记录时同步清）。
func DeleteAPIKeySecret(dataRoot, id string) error {
	keys := loadSecrets(dataRoot)
	if _, ok := keys[id]; !ok {
		return nil
	}
	delete(keys, id)
	return writeSecrets(dataRoot, keys)
}
