package executor

import (
	"reflect"
	"testing"
	"time"
)

// 「扫描参数批」的解析器单测（★ 2026-10-25）。
//
// 三个可配置扫描参数（并发档位 / 拨号超时 / 默认端口范围）的折算口径各只有一个入口
// （ConcurrencyTier / DialTimeoutSetting / ParsePortSpec），这里的用例钉住三件事：
//
//  1. **认得出的值原样生效** —— 配置真的能改变行为；
//  2. **认不出的值回落出厂默认，且出厂默认 = 改造前写死的那个** ——
//     接了配置但不改变任何已有部署的扫描行为（本项目最忌讳的变更类型）；
//  3. **写坏的端口清单报错而不是静默当默认** —— 否则"写错生效成默认"
//     与"写对生效"无法区分（静默漂移族）。

func TestConcurrencyTier(t *testing.T) {
	cases := []struct {
		in   string
		want int
	}{
		{"4", 4}, {"8", 8}, {"16", 16}, {"32", 32},
		{" 8 ", 8}, // 前后空白容忍
		{"", defaultWorkers}, {"0", defaultWorkers}, {"-4", defaultWorkers},
		{"7", defaultWorkers}, {"64", defaultWorkers}, {"8.0", defaultWorkers},
		{"八", defaultWorkers}, {"１６", defaultWorkers}, // 全角：必须回落，不能 panic
	}
	for _, c := range cases {
		if got := ConcurrencyTier(c.in); got != c.want {
			t.Errorf("ConcurrencyTier(%q) = %d, want %d", c.in, got, c.want)
		}
	}
}

func TestDialTimeoutSetting(t *testing.T) {
	cases := []struct {
		in   string
		want time.Duration
	}{
		{"1", time.Second}, {"2", 2 * time.Second}, {"5", 5 * time.Second},
		{" 2 ", 2 * time.Second},
		{"", defaultDialTimeout}, {"0", defaultDialTimeout}, {"3", defaultDialTimeout},
		{"-1", defaultDialTimeout}, {"十", defaultDialTimeout},
	}
	for _, c := range cases {
		if got := DialTimeoutSetting(c.in); got != c.want {
			t.Errorf("DialTimeoutSetting(%q) = %v, want %v", c.in, got, c.want)
		}
	}
}

func TestParsePortSpec(t *testing.T) {
	t.Run("空串是没设过，不是 0 个端口", func(t *testing.T) {
		ports, err := ParsePortSpec("")
		if err != nil || ports != nil {
			t.Fatalf("空串应返回 (nil, nil): %v %v", ports, err)
		}
	})
	t.Run("出厂默认展开后恰等于改造前的常用五端口", func(t *testing.T) {
		// 同一份默认的两种表示（字符串规格 / 展开清单），这条用例钉住两边不漂。
		ports, err := ParsePortSpec(DefaultPortsSpec)
		if err != nil {
			t.Fatalf("出厂默认应可解析: %v", err)
		}
		if !reflect.DeepEqual(ports, defaultCommonPorts) {
			t.Fatalf("DefaultPortsSpec 展开应等于 defaultCommonPorts: %v vs %v",
				ports, defaultCommonPorts)
		}
	})
	t.Run("单个 / 逗号 / 范围 / 混合 / 去重 / 排序", func(t *testing.T) {
		cases := []struct {
			in   string
			want []int
		}{
			{"80", []int{80}},
			{"80,443", []int{80, 443}},
			{"443,80", []int{80, 443}}, // 乱序输入 → 升序输出
			{"8000-8100", func() []int {
				out := make([]int, 0, 101)
				for p := 8000; p <= 8100; p++ {
					out = append(out, p)
				}
				return out
			}()},
			{"443,80,443,8000-8002", []int{80, 443, 8000, 8001, 8002}},
			{" 80 , 443 ", []int{80, 443}}, // 段内空白容忍
			{"80，443", []int{80, 443}},     // 全角逗号容忍（界面手输常见）
			{"1-65535", func() []int { // 全范围 = 恰 65535 个（上界天然钳总量）
				out := make([]int, 0, 65535)
				for p := 1; p <= 65535; p++ {
					out = append(out, p)
				}
				return out
			}()},
		}
		for _, c := range cases {
			ports, err := ParsePortSpec(c.in)
			if err != nil {
				t.Fatalf("ParsePortSpec(%q) 不应报错: %v", c.in, err)
			}
			if !reflect.DeepEqual(ports, c.want) {
				if len(ports) != len(c.want) {
					t.Fatalf("ParsePortSpec(%q) = %d 个端口, want %d 个", c.in, len(ports), len(c.want))
				}
				t.Fatalf("ParsePortSpec(%q) 内容不符: 首=%d 末=%d", c.in, ports[0], ports[len(ports)-1])
			}
		}
	})
	t.Run("写坏必须报错（不静默回落）", func(t *testing.T) {
		for _, bad := range []string{
			"0", "65536", "abc", "８０", // 越界 / 非数字 / 全角
			"80-", "-80", "80,,443", "80-", "9000-8000", // 空端 / 空段 / 范围倒序
		} {
			if ports, err := ParsePortSpec(bad); err == nil {
				t.Errorf("ParsePortSpec(%q) 应报错，却得到 %v", bad, ports)
			}
		}
	})
}

// Deps 零值 = 出厂默认：没注入新字段的既有测试 / 调用方保持改造前行为。
func TestScanSettingsZeroDepsFallBackToDefaults(t *testing.T) {
	e := New(Deps{})
	if got := e.workers(); got != defaultWorkers {
		t.Fatalf("零 Deps 并发应回落 %d: %d", defaultWorkers, got)
	}
	if got := e.dialTimeout(); got != defaultDialTimeout {
		t.Fatalf("零 Deps 拨号超时应回落 %v: %v", defaultDialTimeout, got)
	}
	if got := e.portsDefault(); !reflect.DeepEqual(got, defaultCommonPorts) {
		t.Fatalf("零 Deps 端口应回落 defaultCommonPorts: %v", got)
	}
	// 注入后原样生效。
	e2 := New(Deps{Workers: 16, DialTimeout: 5 * time.Second, PortsDefault: []int{22, 80}})
	if e2.workers() != 16 || e2.dialTimeout() != 5*time.Second ||
		!reflect.DeepEqual(e2.portsDefault(), []int{22, 80}) {
		t.Fatal("注入的扫描参数应原样生效")
	}
}
