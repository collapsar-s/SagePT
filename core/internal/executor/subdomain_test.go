package executor

import (
	"context"
	"errors"
	"net"
	"strings"
	"testing"

	"github.com/sagept/sagept/core/internal/storage"
)

// fakeResolver 按表解析：表里有 → 成功；标了 err 的 → 报错；其余 → NXDOMAIN。
// 只覆盖子域名收集用到的 LookupHost；其余方法满足加宽后的 resolver 接口。
type fakeResolver struct {
	hosts map[string][]string
	errs  map[string]error
}

func (f fakeResolver) LookupHost(_ context.Context, host string) ([]string, error) {
	if err, ok := f.errs[host]; ok {
		return nil, err
	}
	if ips, ok := f.hosts[host]; ok {
		return ips, nil
	}
	// 与真解析器同构：not found 用 *net.DNSError（IsNotFound=true）表达
	return nil, &net.DNSError{Err: "no such host", Name: host, IsNotFound: true}
}

func (f fakeResolver) LookupCNAME(_ context.Context, _ string) (string, error) {
	return "", &net.DNSError{Err: "no such host", IsNotFound: true}
}

func (f fakeResolver) LookupMX(_ context.Context, _ string) ([]*net.MX, error) {
	return nil, &net.DNSError{Err: "no such host", IsNotFound: true}
}

func (f fakeResolver) LookupTXT(_ context.Context, _ string) ([]string, error) {
	return nil, &net.DNSError{Err: "no such host", IsNotFound: true}
}

func (f fakeResolver) LookupNS(_ context.Context, _ string) ([]*net.NS, error) {
	return nil, &net.DNSError{Err: "no such host", IsNotFound: true}
}

// 收集逻辑：解析成功记发现（pending）、不存在跳过、查询失败计数。
func TestCollectSubdomains(t *testing.T) {
	res := fakeResolver{
		hosts: map[string][]string{"www.example.com": {"93.184.216.34"}},
		errs:  map[string]error{"broken.example.com": errors.New("connection refused")},
	}

	findings, lines, found, failed := collectSubdomains(
		context.Background(), res, "t1", "p1", "example.com",
		[]string{"www", "mail", "broken"}, nil, 8)
	if found != 1 || failed != 1 {
		t.Fatalf("计数不符: found=%d failed=%d", found, failed)
	}
	if len(findings) != 1 {
		t.Fatalf("应有 1 条发现: %d", len(findings))
	}
	f := findings[0]
	if f.Value != "www.example.com" || f.FindingType != storage.FindingTypeSubdomain {
		t.Fatalf("发现内容不符: %+v", f)
	}
	if f.IngestState != storage.FindingPending {
		t.Fatalf("发现应停在 pending（人工写入口属后续批次）: %q", f.IngestState)
	}
	if f.TaskID != "t1" || f.ProjectID != "p1" || f.SourceTarget != "example.com" {
		t.Fatalf("归属信息不符: %+v", f)
	}
	if len(lines) != 3 {
		t.Fatalf("逐候选明细应 3 行: %v", lines)
	}
	// 并发收集，明细行顺序不定 —— 按内容断言，不按下标
	joined := strings.Join(lines, "\n")
	for _, want := range []string{
		"www.example.com：解析成功", "mail.example.com：不存在", "broken.example.com：查询失败",
	} {
		if !strings.Contains(joined, want) {
			t.Fatalf("明细缺行 %q: %v", want, lines)
		}
	}
}

// 全部查询失败 = 解析器不可用，任务按失败收尾；全部"不存在"是真结果。
func TestSubdomainAllQueriesFailed(t *testing.T) {
	res := fakeResolver{
		errs: map[string]error{
			"a.example.com": errors.New("connection refused"),
			"b.example.com": errors.New("connection refused"),
		},
	}
	findings, _, found, failed := collectSubdomains(
		context.Background(), res, "t1", "p1", "example.com",
		[]string{"a", "b"}, nil, 8)
	if found != 0 || failed != 2 || len(findings) != 0 {
		t.Fatalf("全失败应为 0 发现 2 失败: found=%d failed=%d", found, failed)
	}
}

// 全部"不存在"是真结果：0 失败、0 发现，任务应判成功。
func TestSubdomainAllMissingIsRealResult(t *testing.T) {
	res := fakeResolver{hosts: map[string][]string{}, errs: map[string]error{}}
	_, _, found, failed := collectSubdomains(
		context.Background(), res, "t1", "p1", "example.com",
		[]string{"a", "b"}, nil, 8)
	if found != 0 || failed != 0 {
		t.Fatalf("全部不存在应为 0 发现 0 失败: found=%d failed=%d", found, failed)
	}
}

// 内置字典要有基本规模与去重，且都是小写单段前缀（拼进域名不会造出非法值）。
func TestSubdomainCandidatesSanity(t *testing.T) {
	if len(subdomainCandidates) < 20 {
		t.Fatalf("内置字典过小: %d", len(subdomainCandidates))
	}
	seen := map[string]bool{}
	for _, c := range subdomainCandidates {
		if c == "" || strings.ContainsAny(c, ". ") || strings.ToLower(c) != c {
			t.Fatalf("候选前缀不合法: %q", c)
		}
		if seen[c] {
			t.Fatalf("候选前缀重复: %q", c)
		}
		seen[c] = true
	}
}
