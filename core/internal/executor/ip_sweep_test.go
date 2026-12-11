// IP 存活探测执行路径的用例（执行器第五批）。
//
// 全部用假 pinger：不发真实 ICMP；网段展开是纯函数，直接用例覆盖。
package executor

import (
	"context"
	"strings"
	"testing"

	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// fakePinger 按表应答：表里的地址存活，其余无回应。
type fakePinger struct {
	alive map[string]bool
}

func (f fakePinger) ping(_ context.Context, ip string) bool {
	return f.alive[ip]
}

// 存活的地址记为发现（类型 host、待确认），无回应的只留日志；
// 网段展开跳过网络地址与广播地址。
func TestCollectIpSweep(t *testing.T) {
	p := fakePinger{alive: map[string]bool{"192.168.1.1": true}}
	findings, lines, ok, summary := collectIpSweep(
		context.Background(), p, "t1", "p1", "192.168.1.0/30", nil, 8)
	if !ok {
		t.Fatalf("探测应成功: %s", summary)
	}
	if len(findings) != 1 || findings[0].Value != "192.168.1.1" {
		t.Fatalf("应只有 192.168.1.1 存活: %v", values(findings))
	}
	f := findings[0]
	if f.FindingType != storage.FindingTypeHost ||
		f.IngestState != storage.FindingPending ||
		f.TaskID != "t1" || f.ProjectID != "p1" || f.SourceTarget != "192.168.1.0/30" {
		t.Fatalf("发现字段不符: %+v", f)
	}
	joined := strings.Join(lines, "\n")
	if !strings.Contains(joined, "192.168.1.1：存活") ||
		!strings.Contains(joined, "192.168.1.2：无回应") {
		t.Fatalf("日志缺明细: %v", lines)
	}
	if summary != "存活 1 / 探测 2 个地址" {
		t.Fatalf("摘要不符: %q", summary)
	}
}

// 没人回应是真结果：成功、0 条。
func TestIpSweepAllSilentIsRealResult(t *testing.T) {
	findings, _, ok, summary := collectIpSweep(
		context.Background(), fakePinger{}, "t1", "p1", "10.9.9.0/30", nil, 8)
	if !ok || len(findings) != 0 {
		t.Fatalf("全部无回应应成功 0 条: ok=%v n=%d", ok, len(findings))
	}
	if !strings.Contains(summary, "存活 0") {
		t.Fatalf("摘要应写明存活 0: %q", summary)
	}
}

// 网段展开：单 IP / 小网段（跳网络与广播地址）/ 超上限报错 / 域名解析。
func TestExpandIpTargets(t *testing.T) {
	got, err := expandIpTargets(context.Background(), "10.0.0.7", nil)
	if err != nil || len(got) != 1 || got[0] != "10.0.0.7" {
		t.Fatalf("单 IP 展开不符: %v err=%v", got, err)
	}

	got, err = expandIpTargets(context.Background(), "192.168.1.0/30", nil)
	if err != nil || len(got) != 2 ||
		got[0] != "192.168.1.1" || got[1] != "192.168.1.2" {
		t.Fatalf("/30 应只展开 .1 与 .2: %v err=%v", got, err)
	}

	if _, err := expandIpTargets(context.Background(), "10.0.0.0/21", nil); err == nil {
		t.Fatal("超过上限的网段应报错")
	}

	// 域名：解析失败 → 报错（不发 ping）
	//
	// ⚠️ 这里**注入一个必然失败的假解析器**（`fakeResolver{}` 空表 → 任何域名都
	//    报 not found），**不用真 DNS**。理由：本机 / 沙箱可能开着"假 IP"式的
	//    DNS 劫持 —— 任何域名（含 `.invalid` 这种 RFC 保留域）都回一个 `198.18.x.x`，
	//    于是"解析不了的域名"会被**解析成功**，这条断言**假红**。
	//    2026-10-08 实测：`sagept-unresolvable.invalid` → `198.18.0.107`，
	//    连跑三次全红，而它半小时前还是绿的（环境变了，不是代码变了）。
	//    → 判据要落在"**解析失败时怎么办**"，与环境的 DNS 行为无关。
	if _, err := expandIpTargets(context.Background(), "sagept-unresolvable.invalid", fakeResolver{}); err == nil {
		t.Fatal("解析不了的域名应报错")
	}
	// 反向对照：解析得出来时**不该**报错（否则上面那条可能只是"恒报错"）
	if got, err := expandIpTargets(context.Background(), "ok.example.com",
		fakeResolver{hosts: map[string][]string{"ok.example.com": {"10.1.2.3"}}}); err != nil {
		t.Fatalf("能解析的域名不该报错: %v", err)
	} else if len(got) != 1 || got[0] != "10.1.2.3" {
		t.Fatalf("能解析时应返回解析出的地址: %v", got)
	}
}

// 工具登记自检：Kind 挂对、低危、免审批。
func TestIpSweepToolRegistered(t *testing.T) {
	spec, ok := tools.Get("内置 ipsweep")
	if !ok {
		t.Fatal("内置 ipsweep 未登记")
	}
	if spec.Kind != tools.KindIpSweep || spec.RiskLevel != tools.RiskLow {
		t.Fatalf("登记信息不符: %+v", spec)
	}
}
