// IP 存活探测执行路径（执行器第五批，2026-09-19）。
//
// ## 它做什么、不做什么
//
// 做的是 **ICMP 存活探测**：对授权的 IP / 网段逐个地址发一枚 Echo 请求
//（走系统 ping 命令，免特权；macOS / Linux 参数各配一份），有回应记为
// 一条存活发现（findings 表，类型 host，状态 pending）。支持网段扩展：
// 目标是 CIDR 时展开到每个地址（上限 1024 个，超过按失败收尾并写明原因）。
// 不做的是：不扫端口、不建连（RiskLow 的依据）；确认入库不产生资产
//（「确认后进资产」的语义只给了子域名）。
//
// ## 出站边界
//
// 目标清单由任务目标与门禁授权决定（建任务时已过范围校验），执行器
// 不展开授权之外的任何地址 —— 网段展开的结果就是授权范围本身。
//
// ## 判级
//
// 网段里没人回应是真结果（成功、0 条）；系统没有 ping 命令是环境故障
//（任务失败并写明）；单个地址 ping 失败（超时 / 不可达）= 不存活，正常。

package executor

import (
	"context"
	"fmt"
	"net"
	"os/exec"
	"runtime"
	"sync"
	"time"

	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// ipSweepMax 是一次任务展开的地址上限（/22 再往上就该用专门工具了）。
const ipSweepMax = 1024

// pingTimeout 单个地址的超时预算（命令侧同样带 2 秒上限，双保险）。
const pingTimeout = 3 * time.Second

// pinger 抽象"发一枚 ping"：系统 ping 命令天然满足，测试注入替身用。
type pinger interface {
	ping(ctx context.Context, ip string) bool
}

// systemPinger 走系统 ping 命令。退出码 0 = 至少收到一个回应 = 存活。
type systemPinger struct{}

func (systemPinger) ping(ctx context.Context, ip string) bool {
	var args []string
	switch runtime.GOOS {
	case "darwin":
		// macOS：-c 次数，-t 整体超时（秒）
		args = []string{"-c", "1", "-t", "2", ip}
	case "linux":
		// Linux：-c 次数，-W 单次回应超时（秒）
		args = []string{"-c", "1", "-W", "2", ip}
	default:
		// 其余平台不在支持范围（macOS 优先），按一次常规 ping 处理
		args = []string{"-c", "1", ip}
	}
	cmd, err := exec.LookPath("ping")
	if err != nil {
		return false
	}
	c, cancel := context.WithTimeout(ctx, pingTimeout)
	defer cancel()
	return exec.CommandContext(c, cmd, args...).Run() == nil
}

// runIpSweep 执行一次 IP 存活探测。
func (e *Executor) runIpSweep(ctx context.Context, t storage.TaskRow, spec tools.Spec) {
	defer func() {
		if r := recover(); r != nil {
			e.finalize(t, false, "执行器内部错误："+fmt.Sprint(r),
				nil, nil, []string{"执行器内部错误，任务按失败收尾"})
		}
	}()

	p := pinger(systemPinger{})
	if !e.checkAuthorization(ctx, t) {
		e.finalize(t, true, "授权状态已失效，停止执行", nil, nil,
			[]string{"授权状态已失效，存活探测未发起"})
		return
	}
	if _, err := exec.LookPath("ping"); err != nil {
		e.finalize(t, false, "系统没有 ping 命令",
			nil, nil, []string{"系统 PATH 里找不到 ping 命令，存活探测无法执行，任务按失败收尾"})
		return
	}

	findings, lines, ok, summary := collectIpSweep(
		ctx, p, t.ID, t.ProjectID, t.Target,
		func(done, total int) {
			progress := done * 100 / total
			e.updateProgress(t, progress)
			e.publish(t, progress, "")
		},
		e.workers())
	e.finalize(t, ok, summary, nil, findings, lines)
}

// expandIpTargets 把任务目标展开成要 ping 的地址清单：
// 单个 IP → 它自己；CIDR → 网段内每个地址（≤/30 时跳过网络地址与广播地址）；
// 域名 → 解析出的地址（至多取前 4 个）。展开数超过 ipSweepMax 返回错误。
func expandIpTargets(ctx context.Context, target string, res resolver) ([]string, error) {
	if ip := net.ParseIP(target); ip != nil {
		return []string{ip.String()}, nil
	}
	if _, ipNet, err := net.ParseCIDR(target); err == nil {
		ones, bits := ipNet.Mask.Size()
		_ = bits // bits 只在 IPv4/IPv6 区分时有用；展开逻辑对两者一致
		var out []string
		for cur := ipNet.IP; ipNet.Contains(cur); cur = nextIP(cur) {
			// 小网段跳过网络地址与广播地址（它们不属于任何主机）
			if ones <= 30 && (cur.Equal(ipNet.IP) || isBroadcast(cur, ipNet)) {
				continue
			}
			out = append(out, cur.String())
			if len(out) > ipSweepMax {
				return nil, fmt.Errorf("网段展开超过 %d 个地址，请缩小范围", ipSweepMax)
			}
		}
		return out, nil
	}
	// 域名：解析出地址再 ping（解析失败 → 报错，执行器按失败收尾）
	if res == nil {
		res = net.DefaultResolver
	}
	ips, err := lookupWithTimeout(ctx, res, target)
	if err != nil || len(ips) == 0 {
		return nil, fmt.Errorf("目标「%s」无法解析成地址", target)
	}
	if len(ips) > 4 {
		ips = ips[:4]
	}
	return ips, nil
}

func nextIP(ip net.IP) net.IP {
	next := make(net.IP, len(ip))
	copy(next, ip)
	for i := len(next) - 1; i >= 0; i-- {
		next[i]++
		if next[i] != 0 {
			break
		}
	}
	return next
}

func isBroadcast(cur net.IP, ipNet *net.IPNet) bool {
	last := make(net.IP, len(ipNet.IP))
	for i := range ipNet.IP {
		last[i] = ipNet.IP[i] | ^ipNet.Mask[i]
	}
	return cur.Equal(last)
}

// collectIpSweep 并发 ping 地址清单（并发度 = workers，★ 2026-10-25 扫描参数批起
// 由「扫描并发档位」配置，调用点传 `e.workers()`）。
// 返回：发现记录、日志行、任务是否成功、摘要。
func collectIpSweep(
	ctx context.Context,
	p pinger,
	taskID, projectID, target string,
	onProgress func(done, total int),
	workers int,
) ([]storage.FindingRow, []string, bool, string) {
	ips, err := expandIpTargets(ctx, target, net.DefaultResolver)
	if err != nil {
		return nil, []string{fmt.Sprintf("目标展开失败：%v", err),
			"任务按失败收尾"}, false, "目标无法展开成地址清单，任务按失败收尾"
	}

	var (
		mu       sync.Mutex
		findings []storage.FindingRow
		lines    []string
		done     int
		wg       sync.WaitGroup
		sem      = make(chan struct{}, workers)
		now      = time.Now().UTC().Format(time.RFC3339)
	)

	for _, ip := range ips {
		// 取消检查（★ 2026-10-25）：不再发起新探测，没探的地址不留编造状态。
		if ctx.Err() != nil {
			break
		}
		wg.Add(1)
		sem <- struct{}{}
		go func(ip string) {
			defer wg.Done()
			defer func() { <-sem }()

			alive := p.ping(ctx, ip)

			mu.Lock()
			done++
			var line string
			if alive {
				findings = append(findings, storage.NewFinding(
					taskID, projectID, storage.FindingTypeHost, ip, target, now))
				line = fmt.Sprintf("%s：存活", ip)
			} else {
				line = fmt.Sprintf("%s：无回应", ip)
			}
			lines = append(lines, line)
			fire := onProgress != nil && (done%10 == 0 || done == len(ips))
			mu.Unlock()

			if fire {
				onProgress(done, len(ips))
			}
		}(ip)
	}
	wg.Wait()

	summary := fmt.Sprintf("存活 %d / 探测 %d 个地址", len(findings), len(ips))
	return findings, append(lines, "执行完成 · "+summary), true, summary
}
