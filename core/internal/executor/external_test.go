// external_test.go —— 外部工具输出解析器的用例（批次 C）。
//
// 解析口径必须与内置执行器一致，否则同一类发现会有两种记法。
package executor

import (
	"strings"
	"testing"

	"github.com/sagept/sagept/core/internal/storage"
)

// 三个解析器各按一种真实输出样式验一遍，并验"非产出行不记假发现"。
func TestParseExternalOutput(t *testing.T) {
	task := storage.TaskRow{ID: "t1", ProjectID: "p1", Target: "example.com"}

	t.Run("subfinder 每行一个子域名", func(t *testing.T) {
		out := "www.example.com\napi.example.com\n\n# 注释行\n没有点的串\n"
		results, findings, parsed, capped := parseExternalOutput("subfinder", task, out)
		if len(results) != 0 || parsed != 2 || len(findings) != 2 {
			t.Fatalf("应解析 2 条子域名：results=%d findings=%d parsed=%d",
				len(results), len(findings), parsed)
		}
		if capped {
			t.Fatal("没到上限不该报「被截断」")
		}
		if findings[0].FindingType != storage.FindingTypeSubdomain ||
			findings[0].IngestState != storage.FindingPending ||
			findings[0].SourceTarget != "example.com" {
			t.Fatalf("发现字段不符：%+v", findings[0])
		}
		if !strings.Contains(findings[0].Value, ".example.com") {
			t.Fatalf("发现值应是子域名：%q", findings[0].Value)
		}
	})

	t.Run("httpx 状态码 URL 行", func(t *testing.T) {
		out := "http://example.com [200]\nhttps://api.example.com [403]\n出错的一行\n"
		_, findings, _, _ := parseExternalOutput("httpx", task, out)
		if len(findings) != 2 {
			t.Fatalf("应解析 2 条 HTTP 端点，实际 %d", len(findings))
		}
		if findings[0].Value != "200 http://example.com" {
			t.Fatalf("值格式应为「状态码 URL」，实际 %q", findings[0].Value)
		}
		if findings[0].FindingType != storage.FindingTypeHttpEndpoint {
			t.Fatalf("类型应为 http_endpoint，实际 %q", findings[0].FindingType)
		}
	})

	t.Run("nmap 只记 open 的端口", func(t *testing.T) {
		out := "Starting Nmap 7.94\n80/tcp open  http\n22/tcp closed ssh\n" +
			"443/tcp open  https\nNmap done: 1 IP address scanned\n"
		results, findings, _, _ := parseExternalOutput("nmap", task, out)
		if len(findings) != 0 {
			t.Fatalf("nmap 不应产生 findings，实际 %d", len(findings))
		}
		if len(results) != 2 {
			t.Fatalf("应只记 2 个 open 端口，实际 %d", len(results))
		}
		if results[0].Port != 80 || results[0].State != "open" ||
			results[0].Host != "example.com" || results[0].TaskID != "t1" {
			t.Fatalf("扫描结果字段不符：%+v", results[0])
		}
	})

	t.Run("超过上限才置 capped（真的被截断）", func(t *testing.T) {
		var sb strings.Builder
		for i := 0; i < externalMaxFindings+50; i++ {
			sb.WriteString("h")
			sb.WriteString(strings.Repeat("0", 3))
			sb.WriteString(".example.com\n")
		}
		_, findings, _, capped := parseExternalOutput("subfinder", task, sb.String())
		if len(findings) > externalMaxFindings {
			t.Fatalf("发现条数不得超过上限 %d，实际 %d", externalMaxFindings, len(findings))
		}
		if !capped {
			t.Fatal("超出上限时应置 capped，否则日志会漏报「超限未入库」")
		}
	})

	// 恰好等于上限：条数没超，capped 必须是 false ——
	// 否则日志会对一份**完整**的输出说"超限输出未入库"，那是假话。
	t.Run("恰好等于上限不算被截断", func(t *testing.T) {
		var sb strings.Builder
		for i := 0; i < externalMaxFindings; i++ {
			sb.WriteString("h")
			sb.WriteString(strings.Repeat("0", 3))
			sb.WriteString(".example.com\n")
		}
		_, findings, _, capped := parseExternalOutput("subfinder", task, sb.String())
		if len(findings) != externalMaxFindings {
			t.Fatalf("应恰好解析 %d 条，实际 %d", externalMaxFindings, len(findings))
		}
		if capped {
			t.Fatal("恰好等于上限说明输出到此为止，不该报「被截断」")
		}
	})
}
