package report

// spike_dump_test.go —— 把样例 PDF 落盘给外部解析器（pymupdf）验收。
// 跑法：go test ./internal/report/ -run TestDumpSample -v；产物 /tmp/sagept_report_spike.pdf

import (
	"os"
	"testing"
)

func TestDumpSample(t *testing.T) {
	data, err := Render(testDoc())
	if err != nil {
		t.Fatalf("渲染失败: %v", err)
	}
	if werr := os.WriteFile("/tmp/sagept_report_spike.pdf", data, 0o600); werr != nil {
		t.Fatalf("写样例失败: %v", werr)
	}
}
