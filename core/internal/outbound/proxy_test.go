package outbound

import (
	"net"
	"testing"
	"time"
)

// 说明：原「白名单门禁」的四个用例（fail-closed 未配置 / 白名单放行 /
// 未放行不许拨号 / 紧急直连仍受白名单约束）已随该功能于 2026-09-20 整体删除
// —— 被删的能力不该留测试。下面四条改为覆盖**现在唯一存在的入口**
// DialChecked，断言强度不降：该拒的必须拒，且**拒绝路径不许产生任何拨号**。

// 拨号范围就是本任务自己声明的目标与端口；别的地址一张包都不发。
// 用假拨号器，测试不真连接。
func TestDialCheckedOnlyAllowsTheTasksOwnTarget(t *testing.T) {
	var dialed []string
	p := New()
	p.dialer = func(_network, addr string, _timeout time.Duration) (net.Conn, error) {
		dialed = append(dialed, addr)
		return nil, nil
	}
	allow := func(host, port string) bool { return host == "10.0.0.1" && port == "80" }

	if _, err := p.DialChecked("tcp", "10.0.0.1:80", time.Second, allow); err != nil {
		t.Fatalf("授权集内的目标应放行，实际被拒：%v", err)
	}
	if len(dialed) != 1 || dialed[0] != "10.0.0.1:80" {
		t.Fatalf("应拨 10.0.0.1:80，实际 %v", dialed)
	}

	// 同一任务的其它端口 / 别的目标：不在授权集里 → 拒绝
	for _, addr := range []string{"10.0.0.1:81", "10.0.0.2:80"} {
		if _, err := p.DialChecked("tcp", addr, time.Second, allow); err == nil {
			t.Errorf("%s 不在本任务授权集内，必须拒绝", addr)
		}
	}
	if len(dialed) != 1 {
		t.Fatalf("被拒的目标不得产生任何拨号，实际拨了 %v", dialed)
	}
}

// 拿不到授权集 = fail-closed：不许发包，更不许"当成全放行"。
func TestDialCheckedFailClosedWithoutAllowSet(t *testing.T) {
	called := false
	p := New()
	p.dialer = func(_, _ string, _ time.Duration) (net.Conn, error) {
		called = true
		return nil, nil
	}
	if _, err := p.DialChecked("tcp", "10.0.0.1:80", time.Second, nil); err == nil {
		t.Fatal("allow 为 nil 时必须拒绝（未提供授权集不等于全放行）")
	}
	if called {
		t.Fatal("拒绝路径不得产生任何拨号")
	}
}

// 地址写坏（缺端口）也要拒绝 —— 不能靠字符串拼接兜住。
func TestDialCheckedRejectsMalformedAddr(t *testing.T) {
	p := New()
	p.dialer = func(_, _ string, _ time.Duration) (net.Conn, error) {
		t.Fatal("地址不合法时不得拨号")
		return nil, nil
	}
	if _, err := p.DialChecked("tcp", "10.0.0.1", time.Second,
		func(string, string) bool { return true }); err == nil {
		t.Fatal("缺端口的地址必须拒绝")
	}
}

// 超时原样传给拨号器（改造前后行为一致，回归保护）。
func TestDialCheckedPassesTimeoutThrough(t *testing.T) {
	var got time.Duration
	p := New()
	p.dialer = func(_, _ string, timeout time.Duration) (net.Conn, error) {
		got = timeout
		return nil, nil
	}
	if _, err := p.DialChecked("tcp", "10.0.0.1:80", 3*time.Second,
		func(string, string) bool { return true }); err != nil {
		t.Fatalf("授权集内目标应放行，实际被拒：%v", err)
	}
	if got != 3*time.Second {
		t.Fatalf("超时应原样传给拨号器，实际 %v", got)
	}
}
