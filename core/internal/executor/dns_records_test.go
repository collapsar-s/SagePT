// DNS 记录解析执行路径的用例（执行器第三批）。
//
// 全部用假解析器：不发真实查询；错误对象与真解析器同构
// （not found = *net.DNSError 且 IsNotFound=true）。
package executor

import (
	"context"
	"errors"
	"net"
	"strings"
	"testing"

	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// recordFake 按"域名 → 各类记录"表应答；表外一律 NXDOMAIN。
type recordFake struct {
	host  map[string][]string
	cname map[string]string
	mx    map[string][]*net.MX
	txt   map[string][]string
	ns    map[string][]*net.NS
	errs  map[string]error // 键 = 域名（全部方法报错）或 "方法名:域名"（单方法报错）
}

func (f recordFake) fail(method, host string) error {
	if err, ok := f.errs[method+":"+host]; ok {
		return err
	}
	if err, ok := f.errs[host]; ok {
		return err
	}
	return &net.DNSError{Err: "no such host", Name: host, IsNotFound: true}
}

func (f recordFake) LookupHost(_ context.Context, host string) ([]string, error) {
	if ips, ok := f.host[host]; ok {
		return ips, nil
	}
	return nil, f.fail("LookupHost", host)
}

func (f recordFake) LookupCNAME(_ context.Context, host string) (string, error) {
	if c, ok := f.cname[host]; ok {
		return c, nil
	}
	return "", f.fail("LookupCNAME", host)
}

func (f recordFake) LookupMX(_ context.Context, host string) ([]*net.MX, error) {
	if m, ok := f.mx[host]; ok {
		return m, nil
	}
	return nil, f.fail("LookupHost", host)
}

func (f recordFake) LookupTXT(_ context.Context, host string) ([]string, error) {
	if s, ok := f.txt[host]; ok {
		return s, nil
	}
	return nil, f.fail("LookupHost", host)
}

func (f recordFake) LookupNS(_ context.Context, host string) ([]*net.NS, error) {
	if n, ok := f.ns[host]; ok {
		return n, nil
	}
	return nil, f.fail("LookupNS", host)
}

func exampleRecords() recordFake {
	return recordFake{
		host:  map[string][]string{"example.com": {"93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"}},
		cname: map[string]string{"example.com": "example.com."}, // 指向自身 = 不是别名
		mx:    map[string][]*net.MX{"example.com": {{Host: "mail.example.com.", Pref: 0}}},
		txt:   map[string][]string{"example.com": {"v=spf1 -all"}},
		ns:    map[string][]*net.NS{"example.com": {{Host: "a.iana-servers.net."}}},
	}
}

func values(fs []storage.FindingRow) []string {
	out := make([]string, 0, len(fs))
	for _, f := range fs {
		out = append(out, f.Value)
	}
	return out
}

// 正常域名：六类查询都有答案，A/AAAA 拆开记，MX 带优先级，指向自身的 CNAME 不记。
func TestCollectDnsRecords(t *testing.T) {
	findings, lines, ok, summary := collectDnsRecords(
		context.Background(), exampleRecords(), "t1", "p1", "example.com")
	if !ok {
		t.Fatalf("正常解析应成功: %s", summary)
	}
	got := values(findings)
	want := []string{
		"A 93.184.216.34",
		"AAAA 2606:2800:220:1:248:1893:25c8:1946",
		"MX 0 mail.example.com",
		"TXT v=spf1 -all",
		"NS a.iana-servers.net",
	}
	if len(got) != len(want) {
		t.Fatalf("应 %d 条记录: %v", len(want), got)
	}
	seen := map[string]bool{}
	for _, v := range got {
		seen[v] = true
	}
	for _, w := range want {
		if !seen[w] {
			t.Fatalf("缺记录 %q: %v", w, got)
		}
	}
	for _, f := range findings {
		if f.FindingType != storage.FindingTypeDnsRecord || f.SourceTarget != "example.com" ||
			f.IngestState != storage.FindingPending {
			t.Fatalf("发现字段不符: %+v", f)
		}
	}
	joined := strings.Join(lines, "\n")
	if !strings.Contains(joined, "93.184.216.34") || !strings.Contains(joined, "a.iana-servers.net") {
		t.Fatalf("日志缺明细: %v", lines)
	}
	if !strings.Contains(summary, "5 条") {
		t.Fatalf("摘要应含记录数: %q", summary)
	}
}

// 指向别的域名的 CNAME 要记下来。
func TestDnsRecordsCnameAliasRecorded(t *testing.T) {
	fake := exampleRecords()
	fake.cname["example.com"] = "cdn.example.net."
	_, lines, ok, _ := collectDnsRecords(
		context.Background(), fake, "t1", "p1", "example.com")
	if !ok {
		t.Fatal("应成功")
	}
	if !strings.Contains(strings.Join(lines, "\n"), "CNAME cdn.example.net") {
		t.Fatalf("别名 CNAME 应被记录: %v", lines)
	}
}

// 域名不存在是真结果：成功、0 条，且不继续追问其余记录类型。
func TestDnsRecordsNxdomainIsRealResult(t *testing.T) {
	findings, lines, ok, summary := collectDnsRecords(
		context.Background(), recordFake{}, "t1", "p1", "gone.example.com")
	if !ok || len(findings) != 0 {
		t.Fatalf("NXDOMAIN 应成功 0 条: ok=%v n=%d", ok, len(findings))
	}
	if !strings.Contains(summary, "域名不存在") {
		t.Fatalf("摘要应写明域名不存在: %q", summary)
	}
	if !strings.Contains(strings.Join(lines, "\n"), "NXDOMAIN") {
		t.Fatalf("日志应写明 NXDOMAIN: %v", lines)
	}
}

// 全部查询失败 = 解析器不可用，任务按失败收尾。
func TestDnsRecordsAllQueriesFailed(t *testing.T) {
	fake := recordFake{errs: map[string]error{
		"example.com": errors.New("connection refused"),
	}}
	findings, _, ok, summary := collectDnsRecords(
		context.Background(), fake, "t1", "p1", "example.com")
	if ok || len(findings) != 0 {
		t.Fatalf("全失败应任务失败: ok=%v n=%d", ok, len(findings))
	}
	if !strings.Contains(summary, "不可用") {
		t.Fatalf("摘要应写明解析不可用: %q", summary)
	}
}

// 有部分答案也算成功：只有 MX 查得到时任务成功、只记 MX。
func TestDnsRecordsPartialAnswersSucceed(t *testing.T) {
	fake := recordFake{
		mx: map[string][]*net.MX{"example.com": {{Host: "mail.example.com.", Pref: 10}}},
		errs: map[string]error{
			// 地址解析与 TXT 故障，但 MX 有答案 —— 部分答案也算成功
			"LookupHost:example.com": errors.New("connection refused"),
			"LookupTXT:example.com":  errors.New("connection refused"),
		},
	}
	findings, _, ok, _ := collectDnsRecords(
		context.Background(), fake, "t1", "p1", "example.com")
	if !ok || len(findings) != 1 || findings[0].Value != "MX 10 mail.example.com" {
		t.Fatalf("部分答案应成功且只记 MX: ok=%v %v", ok, values(findings))
	}
}

// 工具登记与调度判据的自检：Kind 挂对、低危、免审批（与子域名同一档）。
func TestDnsRecordsToolRegistered(t *testing.T) {
	spec, ok := tools.Get("内置 dnsx")
	if !ok {
		t.Fatal("内置 dnsx 未登记")
	}
	if spec.Kind != tools.KindDnsRecords || spec.RiskLevel != tools.RiskLow {
		t.Fatalf("登记信息不符: %+v", spec)
	}
}
