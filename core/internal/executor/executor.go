// Package executor 是任务执行器的落地。
//
// ## 它为什么存在
//
// 在此之前"建任务 ≠ 任务会跑"：执行器未落地，任务停在 pending 是如实反映。
// 本包让任务真的执行。
//
// ## 三条不能破的规矩
//
//  1. **所有对外拨号经 outbound**（红线：单点强制）—— 拨号只允许拨
//     "该任务声明的目标与端口"（DialChecked 的显式授权集），
//     越界目标在出站层再被拒一次。
//  2. **业务写入走审计三段式**：开始执行、收尾（结果 + 日志 + 资产 + 终态），
//     各自 intent → 写入 → commit；intent 失败就不许动业务。
//  3. **失败必须收尾**：任何失败路径都要把任务落到终态，不许永远停在 running。
//
// ## 已知边界（如实声明，不是遗漏）
//
//   - 执行进度（百分比）是运行中的**临时量**，不逐拍入审计链；
//     最终状态与结果才进审计。若要求逐拍审计，属后续批次。
//   - 资产入库（第一批 P0-1 定案）：收尾时把扫描结果沉淀进 assets 表
//     （同一事务、同一审计链节）。语义：open 入库/刷新、closed 标不活跃、
//     filtered 不动；详见 storage.UpsertAssetsTx。
//   - 执行器随进程存活：进程崩溃时运行中的任务会停在 running，
//     崩溃恢复 / 重试调度属调度器批次。
//   - 日志在执行期间缓存在内存、收尾时一次性落库（P0-4 定案：日志跑完再看）。
package executor

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/outbound"
	"github.com/sagept/sagept/core/internal/ratelimit"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/task"
	"github.com/sagept/sagept/core/internal/tools"
)

const (
	// defaultDialTimeout 是端口扫描单端口连接的**出厂默认**超时 —— 可配置
	//（`SettingKeyDialTimeout`，`DialTimeoutSetting` 折算），这是"没配过"时用的那个。
	// 超时按"无响应（过滤）"记录，不算扫描失败。
	defaultDialTimeout = 2 * time.Second
	// defaultWorkers 是扫描并发的**出厂默认档位**（可配置：`SettingKeyConcurrency`，
	// `ConcurrencyTier` 折算）—— 同时探测的端口数。
	//
	// ⚠️ 2026-10-13 第四批起，「全平台速率上限」**已经接进执行链**（见 `Deps.Gate`
	// 与 `limitWait`）—— 本档位管"同时几个 worker"，限速管"每秒最多几次出站"，
	// 两者是两个正交的闸：**加了限速不等于会自动调小并发**（无刹车不踩油门那条
	// 讲的是反过来：没刹车时别踩油门）。
	//
	// ⚠️ 2026-10-25 扫描参数批起它**从写死常量变成出厂默认**：真实值走
	// `Deps.Workers`（启动装配读一次），取值口径见 `ConcurrencyTier`。
	defaultWorkers = 8
)

// HttpUserAgent 是**出厂默认** User-Agent（没配置过时用它）。
//
// ⚠️ 原先这个常量散在 `http_probe.go` 里、且被 5 处直接引用 → 无法配置。
//
//	2026-10-13 收到这里成为**唯一出处**：调用点一律走 `e.ua()`。
//
// ⚠️ 值必须与界面侧的出厂默认一致（`app/infrastructure/providers/specs/settings.py`
//
//	的 `DEFAULT_USER_AGENT`），有跨语言断言钉住。
const HttpUserAgent = "SagePT-local/0.1 (本机安全评估平台)"

// SettingKeyUserAgent 是「默认 User-Agent」在核心 `settings` 表里的键。
//
// ⚠️ **跨语言**：Python 侧 `app/core/core_settings.py::KEY_USER_AGENT` 必须同值 ——
//
//	`tests/unit/test_core_settings_contract.py` 会扫本文件的字面量比对，
//	改一处漏一处会当场变红。
const SettingKeyUserAgent = "scan.user_agent"

// 「默认协议」的三个取值（★ 2026-10-13 核心配置通路第二批）。
//
// ⚠️ 这是**跨语言契约**：Python 侧 `app/core/core_settings.py::PROTOCOL_CHOICES`
//
//	必须同值，`tests/unit/test_core_settings_contract.py` 会扫本文件比对。
const (
	// ProtocolHttpsFirst 先试 HTTPS、失败再试 HTTP —— **出厂默认**，也是改造前
	// 写死在执行器里的那个顺序。
	ProtocolHttpsFirst = "https_first"
	// ProtocolHttpFirst 先试 HTTP、失败再试 HTTPS（老内网系统常见）。
	ProtocolHttpFirst = "http_first"
	// ProtocolHttpsOnly 只试 HTTPS，不回落 HTTP —— 请求数减半，但只跑 HTTP 的目标会探不到。
	ProtocolHttpsOnly = "https_only"
)

// SettingKeyProtocol 是「默认协议」在核心 `settings` 表里的键。
//
// ⚠️ **跨语言**：Python 侧 `app/core/core_settings.py::KEY_PROTOCOL` 必须同值。
const SettingKeyProtocol = "scan.protocol"

// SettingKeyRateGlobal 是「全平台速率上限」在核心 `settings` 表里的键
// （★ 2026-10-13 第四批：限速接真）。
//
// ⚠️ **跨语言**：Python 侧 `app/core/core_settings.py::KEY_RATE_GLOBAL` 必须同值。
const SettingKeyRateGlobal = "scan.rate.global"

// RateGlobalDefault 是「全平台速率上限」的**出厂默认值**（每秒请求数）。
//
// ⚠️ **跨语言**：Python 侧 `core_settings.DEFAULT_RATE_GLOBAL` 必须同值。
//
// ⚠️ **这个默认值刻意取在"改造前后的分界线上"**，如实说明：
//
//	改造前平台**完全不限速**。接上限速后，凡是"目标响应极快"的场景
//	（回环地址、本机服务、大批端口立刻回 RST）都可能真的比以前慢 ——
//	500/s 是**能感觉到**的上限，不是虚设的。要完全恢复改造前的行为，
//	把这一项填 **0**（= 关闭限速）。
//
//	取 500 而不是更小，是因为**同时要避免"悄悄把所有人的扫描拖慢一个数量级"**
//	（本项目最忌讳的变更类型）：500/s 在真实网络目标上基本不产生等待，
//	只有极快目标才会碰到它。更严的档位由使用者显式填小，不替他们决定。
const RateGlobalDefault = 500

// rateWaitBudget 是**单次出站请求等待限速放行**的时间上限。
//
// 为什么要一个上限：核心没有"任务级整体超时"，不设上限的话，一个
// "每秒 0.001 次"的荒谬配置会让任务永远跑不完（而非失败）。
//
// 取 60 秒 —— 远大于任何有意义档位下的等待（速率 1/s、8 个 worker 并发时，
// 最坏等待约 8 秒），又能在配置荒谬时收场。到顶即**任务失败**（不是放行）。
const rateWaitBudget = 60 * time.Second

// defaultCommonPorts 是「仅常用端口」的默认集合。
//
// ⚠️ 这组默认值是**本实现定的**，不是设计方案定的 —— 旧注释曾引用「设计方案 §5.2.2 的原文
// 是『80 / 443 / 22 / 8080 / 8443 等』」，那条依据在当前设计方案（V6.2）里**已不存在**
// （正文没有默认端口清单）。现行理由：按业界最常用的这 5 个取字面值，不自行加分 ——
// 多一个端口就是多一分流量，宁可少不可多；要放宽应由用户显式填写 ports。
var defaultCommonPorts = []int{22, 80, 443, 8080, 8443}

type Deps struct {
	Store *storage.Store
	Audit *audit.Log
	Bus   *event.Bus
	Proxy *outbound.Proxy
	// Resolver 是子域名收集用的域名解析器；nil = 系统默认。
	// 独立成注入点是为了测试替身，不为产品暴露配置面。
	Resolver resolver
	// UserAgent 是扫描请求要用的 User-Agent；**空串 = 用出厂默认 HttpUserAgent**。
	//
	// ⚠️ 由**启动侧**（`cmd/sagept-core`）从核心 `settings` 表读出后注入 ——
	//    执行器**自己不读配置**。这不是偷懒：这样"**改了要重启核心才生效**"
	//    是**结构上的事实**，而不是靠调用方自觉（本项目"同一件事两个入口就是事故"）。
	UserAgent string
	// Protocol 是 HTTP 类探测的协议尝试顺序；**空串 = 用出厂默认（https 优先）**。
	//
	// ⚠️ 与 UserAgent 同一条路：由**启动侧**从 `settings` 表读出后注入 ——
	//    执行器自己不读配置（理由同上：让"重启才生效"是结构事实）。
	Protocol string
	// Gate 是**出站限速闸门**（★ 2026-10-13 第四批）；**nil = 不限速**。
	//
	// ⚠️ 与前两项同一条路：启动侧从 `settings` 表读出后注入，执行器自己不读配置。
	//
	// ⚠️ **"关闭限速"用 nil 表达，不许用 rate=0** —— 限速器里 rate<=0 的语义是
	//    **全禁**（一张包都发不出去），与"关闭"正好相反。这一层转换由
	//    `RateLimitGate` 一处完成，调用点不许自己拼。
	Gate *ratelimit.Gate
	// Workers 是「扫描并发档位」折成的**同时探测数**；**0 = 用出厂默认 `defaultWorkers`**。
	//
	// ⚠️ 与 UserAgent 同一条路：由**启动侧**从 `settings` 表读出（`ConcurrencyTier`
	//    折算）后注入，执行器自己不读配置 —— 让"重启才生效"是结构事实。
	//    0 值语义同时保证"没注入这个字段的测试"保持改造前行为（★★ 2026-10-25）。
	Workers int
	// PortsDefault 是「默认端口范围」折成的端口清单（`ParsePortSpec` 的产物，
	// **已去重升序**）；**空 = 用出厂默认 `defaultCommonPorts`**。
	//
	// ⚠️ 只管"任务不填端口"的兜底：任务显式给了端口集、全端口独立工具
	//    （FullPorts）、外部 nmap 的"必须显式给端口"规则，都**不受它影响**
	//    —— 语义与改造前逐字一致（★★ 2026-10-25）。
	PortsDefault []int
	// DialTimeout 是端口扫描单端口连接等待；**0 = 用出厂默认 `defaultDialTimeout`**。
	//
	// ⚠️ 只管端口扫描的拨号；服务识别的 TLS 拨号 / HTTP 探测等有自己的内置超时，
	//    不吃这个值（★★ 2026-10-25）。
	DialTimeout time.Duration
	// RetryPlanner 在失败终态同一事务里决定是否写入持久化自动重试任务。
	// 计划逻辑属于任务生命周期，执行器只负责在可靠收尾时调用一次。
	RetryPlanner TerminalRetryPlanner
	// AuthorizationGuard 是 server 层唯一授权守卫注入的执行器接口。
	// nil 时 Start 一律 fail-closed 拒绝启动。
	AuthorizationGuard ExecutionAuthorizationGuard
}

// workers / portsDefault / dialTimeout 是三个可配置扫描参数的**取值入口**：
// Deps 零值 = 出厂默认。所有调用点一律走这里，不许直接摸 `deps.Workers` ——
// "0 = 出厂默认"这层语义只翻译一次。
func (e *Executor) workers() int {
	if e.deps.Workers > 0 {
		return e.deps.Workers
	}
	return defaultWorkers
}

func (e *Executor) portsDefault() []int {
	if len(e.deps.PortsDefault) > 0 {
		return e.deps.PortsDefault
	}
	return defaultCommonPorts
}

func (e *Executor) dialTimeout() time.Duration {
	if e.deps.DialTimeout > 0 {
		return e.deps.DialTimeout
	}
	return defaultDialTimeout
}

// RateLimitGate 把「全平台速率上限」的设置值折成限速闸门。
//
//	"0" / 只有空白   → **关闭限速**：返回 nil 闸门（nil = 不限速）
//	正整数 n        → 每秒最多 n 次出站请求
//	空串 / 认不出    → 用出厂默认 `RateGlobalDefault`
//	负数            → 同上（负的速率没有意义，不当成"关闭"）
//
// ⚠️ **唯一转换入口**："界面上的一个数字" ↔ "限速器的档位"这层对应关系只在这里，
// 调用点（`cmd/sagept-core`）不许自己 `ratelimit.New(...)` ——
// 那正是改造前 `_ = limiter` 的成因：装配处各自拼一套，拼完没人用也没人发现。
func RateLimitGate(value string) *ratelimit.Gate {
	n, err := strconv.Atoi(strings.TrimSpace(value))
	if err != nil || n < 0 {
		// 缺省 / 认不出 / 负数 → 出厂默认（`GetSettingWithDefault` 同款语义：缺省不等于错误）
		n = RateGlobalDefault
	}
	if n == 0 {
		return nil
	}
	// 突发额度 = 1 秒的速率额度：既允许"一秒内的正常起伏"，又不给无限突发
	// （burst 越大，"上限"越容易在短窗口内被绕过）。
	return ratelimit.NewGate(map[ratelimit.Level]ratelimit.Config{
		ratelimit.LevelGlobal: {Rate: float64(n), Burst: n},
	})
}

// SettingKeyConcurrency 是「扫描并发档位」在核心 `settings` 表里的键
// （★ 2026-10-25 扫描参数批）。
//
// ⚠️ **跨语言**：Python 侧 `app/core/core_settings.py::KEY_CONCURRENCY` 必须同值 ——
//
//	`tests/unit/test_core_settings_contract.py` 会扫本文件比对。
const SettingKeyConcurrency = "scan.concurrency"

// concurrencyTiers 是「扫描并发档位」**认得的档位值**（同时探测数）。
//
// ⚠️ **跨语言**：界面下拉的每一档（Python 侧 `CONCURRENCY_CHOICES`）都必须在这里有
// 对应值（契约测试钉住）；少一档，选了它就被当成"认不出"**静默回落出厂默认**。
//
// ⚠️ **白名单制，不是自由整数**：自由整数会让 "0"（一个都不探）或 "10000"
// （瞬间一万 goroutine + 一万倍授权面）这类值直达执行链。要更多档位 = 显式加。
var concurrencyTiers = map[int]bool{4: true, 8: true, 16: true, 32: true}

// ConcurrencyTier 把「扫描并发档位」的设置值折成同时探测数。
//
//	认得的档位（4 / 8 / 16 / 32）→ 原样
//	空串 / 认不出 / 负数       → 出厂默认 `defaultWorkers`
//
// ⚠️ **唯一转换入口**（与 `RateLimitGate` 同一条纪律）：调用点（`cmd/sagept-core`）
// 不许自己解释这个值 —— 装配处各拼一套、拼完没人对，正是"界面显示 A、核心用 B"
// 那一族静默漂移的成因。
func ConcurrencyTier(value string) int {
	n, err := strconv.Atoi(strings.TrimSpace(value))
	if err != nil || !concurrencyTiers[n] {
		return defaultWorkers
	}
	return n
}

// SettingKeyDialTimeout 是「拨号超时」（秒）在核心 `settings` 表里的键
// （★ 2026-10-25 扫描参数批）。它只管**端口扫描**的单端口 TCP 连接等待；
// 其余超时（HTTP 探测 / 域名解析 / 服务识别横幅读取等）各有专业理由，仍是内置值。
//
// ⚠️ **跨语言**：Python 侧 `core_settings.KEY_DIAL_TIMEOUT` 必须同值。
const SettingKeyDialTimeout = "scan.timeout.dial"

// dialTimeoutTiers 同 `concurrencyTiers`：白名单制（单位：秒）。
//
// 出厂默认 2s；1s = 本机回环这类"应答在微秒级"的场景；5s = 慢速内网
// （跨网段 / 老设备），否则大量真端口被误记成"无响应（过滤）"。
var dialTimeoutTiers = map[int]bool{1: true, 2: true, 5: true}

// DialTimeoutSetting 把「拨号超时」的设置值折成连接超时。
//
//	认得的档位（1 / 2 / 5 秒）→ 原样
//	空串 / 认不出 / 负数     → 出厂默认 `defaultDialTimeout`
//
// ⚠️ 唯一转换入口（理由同 `ConcurrencyTier`）。
func DialTimeoutSetting(value string) time.Duration {
	n, err := strconv.Atoi(strings.TrimSpace(value))
	if err != nil || !dialTimeoutTiers[n] {
		return defaultDialTimeout
	}
	return time.Duration(n) * time.Second
}

// SettingKeyPortsDefault 是「默认端口范围」在核心 `settings` 表里的键
// （★ 2026-10-25 扫描参数批）—— 任务**不填端口**时扫描哪个端口集。
//
// ⚠️ **跨语言**：Python 侧 `core_settings.KEY_PORTS_DEFAULT` 必须同值。
const SettingKeyPortsDefault = "scan.ports.default"

// DefaultPortsSpec 是「默认端口范围」的**出厂默认值**（没配置过时装配处传给
// 解析器的那个）。它解析出来必须恰等于 `defaultCommonPorts`（改造前写死的
// 五个端口）—— 同一份默认的**两种表示**（字符串规格 / 展开清单），有单测钉住
// 两边不漂。⚠️ **跨语言**：Python 侧 `core_settings.DEFAULT_PORTS_DEFAULT` 同值。
const DefaultPortsSpec = "22,80,443,8080,8443"

// ParsePortSpec 把「默认端口范围」的设置文本折成端口清单（**已去重、升序**）。
//
// 语法与界面任务创建框是**同一门**（Python 侧 `core_settings.parse_ports_spec`，
// 两个实现、一份语法）：逗号分隔的单个端口或 a-b 闭区间，如 `22,80,443,8000-8100`。
//
//	""            → (nil, nil)：语义是"没设过"，用哪个默认由装配处决定
//	认得出的清单  → (清单, nil)
//	写坏了        → (nil, err)：**本函数不回落** —— 回落到哪个值是装配处的决定
//	                 （记一条警告后回落出厂默认），这里只负责"认不出就说不认得出"，
//	                 否则"写坏静默当默认"与"写对生效"在结果上无法区分。
//
// 端口上界 65535 + 去重，天然保证清单最多 65535 个 —— 不需要额外的总量上限。
func ParsePortSpec(value string) ([]int, error) {
	spec := strings.ReplaceAll(strings.TrimSpace(value), "，", ",")
	if spec == "" {
		return nil, nil
	}
	seen := make(map[int]bool)
	var ports []int
	add := func(p int) {
		if !seen[p] {
			seen[p] = true
			ports = append(ports, p)
		}
	}
	for _, part := range strings.Split(spec, ",") {
		item := strings.TrimSpace(part)
		lo, hi, isRange := strings.Cut(item, "-")
		if !isRange {
			p, err := parsePortNumber(item)
			if err != nil {
				return nil, fmt.Errorf("「%s」: %w", item, err)
			}
			add(p)
			continue
		}
		// a-b 闭区间。Cut 不认"负数"："-80" 的前段是空串，80-" 的后段是空串，
		// 都会死在下面的数字解析里 —— 语义恰好正确（端口没有负数/开区间）。
		pLo, errLo := parsePortNumber(strings.TrimSpace(lo))
		pHi, errHi := parsePortNumber(strings.TrimSpace(hi))
		if errLo != nil || errHi != nil {
			return nil, fmt.Errorf("范围「%s」两端都得是 1-65535 的整数", item)
		}
		if pLo > pHi {
			return nil, fmt.Errorf("范围「%s」起点大于终点（应写成 %d-%d）", item, pHi, pLo)
		}
		for p := pLo; p <= pHi; p++ {
			add(p)
		}
	}
	sort.Ints(ports)
	return ports, nil
}

// parsePortNumber 是端口数字的**唯一校验入口**：必须是 1-65535 的 ASCII 整数。
//
// ⚠️ 只认 ASCII 数字：Go 的 strconv 对全角数字（"８０"）会失败 —— 返回的错误
// 让装配处能在日志里看见，而不是静默当默认。
func parsePortNumber(text string) (int, error) {
	p, err := strconv.Atoi(text)
	if err != nil {
		return 0, fmt.Errorf("不是数字")
	}
	if p < 1 || p > 65535 {
		return 0, fmt.Errorf("超出范围（1-65535）")
	}
	return p, nil
}

// limitWait 是**唯一的出站限速等待入口**。
//
// ⚠️ 扫描链上"被限速"只能表现为**等**，不能表现为"这次没探到" ——
// 后者会把"本机自己踩了刹车"伪造成"目标的状态"（端口关闭 / 路径不存在），
// 那是假数据。所以这里用阻塞等待，并给它一个预算（见 `rateWaitBudget`）。
//
// 返回 nil = 已放行（含"不限速"—— nil 闸门直接放行）。
func (e *Executor) limitWait() error {
	return e.deps.Gate.Wait(rateWaitBudget, ratelimit.Global())
}

// limitGate 是"等限速放行"的**函数形态**，供包级函数（几个 `collect*`
// 与 `performHTTPRequest`）使用 —— 它们拿不到执行器，只能拿到这个。
//
// **nil = 不限速**：未注入闸门（单测里直接调这些函数）时一次都不等。
type limitGate func() error

func (g limitGate) wait() error {
	if g == nil {
		return nil
	}
	return g()
}

// isLimitWaitFailure 判定一个错误是不是"限速等待没等出来"。
//
// ⚠️ 为什么要单独认这一类：它与"目标不应答"在**表面症状**上一样（都是没拿到响应），
// 但含义相反 —— 前者是**本机没发出去**，后者是**目标没答**。
// 混为一谈就会把"本机踩了刹车"记成"目标的状态"（报告里说"0 个端点"，
// 实际一个请求都没发）。这一族假数据是本项目最忌讳的东西。
func isLimitWaitFailure(err error) bool {
	return errors.Is(err, ratelimit.ErrWaitExhausted)
}

// doHTTP 是**唯一的 HTTP 请求入口**（方法形态，执行器路径用）。
//
// ⚠️ 为什么限速等待放在这里、而**不**放进客户端的 Transport / DialContext：
//
//	`http.Client.Timeout` 把**建连在内**的整次请求都罩住了。在 Transport 里等，
//	等于把限速的等待时间算进那 5 秒的探测超时 —— 速率一调低，HTTP 探测就会
//	因为"等待超时"被判成**目标不可达 / 路径不存在**，把本机的刹车
//	伪造成目标的状态。放在这里等，探测超时从**发包那一刻**起算。
//
// 所有发 HTTP 请求的调用点都必须走这里或 `doHTTPWith`
// （有一条扫源码的守门断言钉着：`client.Do(` 只许出现在本文件）。
func (e *Executor) doHTTP(client *http.Client, req *http.Request) (*http.Response, error) {
	return doHTTPWith(client, req, e.limitWait)
}

// doHTTPWith 是 `doHTTP` 的**包级本体** —— 包级函数（`collect*` /
// `performHTTPRequest`）走这一条；`limit` 为 nil = 不限速。
func doHTTPWith(client *http.Client, req *http.Request, limit limitGate) (*http.Response, error) {
	if err := limit.wait(); err != nil {
		return nil, err
	}
	return client.Do(req)
}

type Executor struct {
	deps Deps
	// runs 是**在跑任务**的取消注册表（★ 2026-10-25「任务调度与控制批」）：
	// taskID → 该任务执行 ctx 的取消函数。「取消」从"只翻状态"变成"真的能停"
	// 的唯一机制——此前取消只改库状态，扫描线程会继续把流量跑完。
	// 三处访问（Start 注册 / run 收尾注销 / Cancel 查表调用）都过 mu。
	mu   sync.Mutex
	runs map[string]*taskRunHandle
	// sinks 是**正在执行的任务**的日志缓冲（★ 2026-10-26「实时输出」批）：
	// taskID → *logSink。用 sync.Map 而不是挂在字段上——同一个 Executor 会
	// 并发跑多个任务，日志缓冲必须按任务隔离（否则 A 的进度会写进 B 的日志）。
	sinks sync.Map
}

// EnsureAuthorizationGuard 仅在尚未接入守卫时注入 server 层唯一实现。
// 生产装配在 main 中显式注入；这里兜底避免非生产装配静默缺门。
func (e *Executor) EnsureAuthorizationGuard(g ExecutionAuthorizationGuard) {
	if e == nil || g == nil {
		return
	}
	e.mu.Lock()
	defer e.mu.Unlock()
	if e.deps.AuthorizationGuard == nil {
		e.deps.AuthorizationGuard = g
	}
}

type taskRunHandle struct {
	cancel          context.CancelFunc
	done            chan struct{}
	cancelRequested atomic.Bool
	// cancelSealed 表示结果已经进入决定阶段，此后再来的取消不能假装改判结果。
	cancelSealed bool
}

func New(deps Deps) *Executor {
	return &Executor{deps: deps, runs: map[string]*taskRunHandle{}}
}

// openSink / closeSink / sinkOf / logLine 是日志缓冲的四个出入口。
//
// ⚠️ 收尾顺序：`closeSink` 必须在**收尾之后**跑（`run` 里先注册它、
// 再注册 panic 兜底，defer 是后进先出）。反过来会让 panic 路径的
// `finalize` 找不到缓冲，那一段日志就丢了。
func (e *Executor) openSink(t storage.TaskRow) *logSink {
	sink := newLogSink(e.deps.Store, e.deps.Bus, t.ID, t.ProjectID)
	e.sinks.Store(t.ID, sink)
	return sink
}

func (e *Executor) closeSink(taskID string) {
	if v, ok := e.sinks.LoadAndDelete(taskID); ok {
		if s, ok := v.(*logSink); ok {
			s.Close()
		}
	}
}

func (e *Executor) sinkOf(taskID string) *logSink {
	if v, ok := e.sinks.Load(taskID); ok {
		if s, ok := v.(*logSink); ok {
			return s
		}
	}
	return nil
}

// logLine 报一行"现在发生什么"（流式）。没有缓冲时是**空操作** ——
// 单测里直接调各执行器、或老路径没开缓冲时都不会炸。
func (e *Executor) logLine(t storage.TaskRow, line string) {
	if s := e.sinkOf(t.ID); s != nil {
		s.Add(line)
	}
}

// Cancel 取消一个在跑的任务（★ 2026-10-25「任务调度与控制批」）：让它
// **停止发起新的探测**，并尽力中断在飞的出站请求（单个在飞操作按各自的
// 超时在数秒内自然结束，不做半截写）。
//
// 返回 false = 该任务此刻不在这个执行器里跑（已自然结束 / 还没开始 /
// 属于别的进程）——对调用方这不是错误，"取消一个已经结束的任务"本来就该安静。
//
// ⚠️ **只负责"停"，不负责改状态**：状态由 server.control 的事务负责
// （先翻 cancelled 再调这里）；两步各自的失败互不掩盖。
func (e *Executor) Cancel(taskID string) bool {
	return e.RequestCancel(taskID)
}

// RequestCancel 只发取消信号，不修改任务状态；执行器退出收尾时才把任务
// 写成 cancelled。工作流据此确认任务真的停止，而不是凭请求就宣布已取消。
func (e *Executor) RequestCancel(taskID string) bool {
	e.mu.Lock()
	handle, ok := e.runs[taskID]
	if !ok {
		e.mu.Unlock()
		return false
	}
	if handle.cancelSealed {
		e.mu.Unlock()
		return false
	}
	callCancel := !handle.cancelRequested.Swap(true)
	e.mu.Unlock()
	if callCancel {
		handle.cancel()
	}
	return true
}

// sealCancelDecision 在终态决定点原子地封住取消入口：此前已请求取消返回 true；
// 此后 RequestCancel 返回 false，控制端就不会再把一次成功的任务宣称为已取消。
func (e *Executor) sealCancelDecision(taskID string) bool {
	e.mu.Lock()
	defer e.mu.Unlock()
	handle, ok := e.runs[taskID]
	if !ok {
		return false
	}
	handle.cancelSealed = true
	return handle.cancelRequested.Load()
}

// WaitStopped 等待执行器中的任务退出收尾；false 表示任务已不在本执行器
// 注册表里或等待超时，调用方需要结合任务表判断，不能猜成“取消成功”。
func (e *Executor) WaitStopped(ctx context.Context, taskID string) bool {
	e.mu.Lock()
	handle, ok := e.runs[taskID]
	e.mu.Unlock()
	if !ok {
		return false
	}
	select {
	case <-handle.done:
		return true
	case <-ctx.Done():
		return false
	}
}

// register / unregister 是取消注册表的进出场，Start 与 run 的收尾各调一次。
func (e *Executor) register(taskID string, cancel context.CancelFunc) {
	e.mu.Lock()
	e.runs[taskID] = &taskRunHandle{cancel: cancel, done: make(chan struct{})}
	e.mu.Unlock()
}

func (e *Executor) unregister(taskID string) {
	e.mu.Lock()
	if handle, ok := e.runs[taskID]; ok {
		select {
		case <-handle.done:
		default:
			close(handle.done)
		}
		delete(e.runs, taskID)
	}
	e.mu.Unlock()
}

// ua 返回本次扫描请求该用的 User-Agent。
//
// 规则：**配置过就用配置的，否则用出厂默认** —— 与 `GetSettingWithDefault`
// 的语义一致（缺省不等于错误）。
//
// ⚠️ **唯一取值入口**：5 个调用点全部走这里（`http_probe` / `fingerprint` /
//
//	`content_discovery` ×2 / `vuln_scan`）。哪一处绕开直连字段，那一处就改不动。
func (e *Executor) ua() string {
	if e.deps.UserAgent != "" {
		return e.deps.UserAgent
	}
	return HttpUserAgent
}

// schemes 返回 HTTP 类探测要尝试的协议与顺序。
//
// ⚠️ **唯一取值入口**：三处调用点全部走这里（`http_probe` / `fingerprint` /
//
//	`content_discovery`）—— 原先 `[]string{"https", "http"}` 这个字面量在这三处
//	各写了一遍，谁绕开直连字面量，那一处的顺序就改不动。
//
// ⚠️ 配了**不认识的值**时按出厂默认处理（`GetSettingWithDefault` 同款语义：
//
//	缺省不等于错误），**不猜**、也不报错 —— 与界面下拉的选项集靠跨语言断言钉住。
func (e *Executor) schemes() []string {
	return schemesFor(e.deps.Protocol)
}

// schemesFor 是 `schemes` 的无状态本体 —— 拆出来是为了测试与"守门"断言
// 能直接调它，不必造一个执行器。
func schemesFor(protocol string) []string {
	switch protocol {
	case ProtocolHttpFirst:
		return []string{"http", "https"}
	case ProtocolHttpsOnly:
		return []string{"https"}
	default:
		// 含"没配过"与"配了个不认识的值"：一律回出厂默认（https 优先）。
		return []string{"https", "http"}
	}
}

// auditActorOf 把"任务是谁创建的"翻译成审计里的「操作者 + 来源」。
//
// ⚠️ 原先这里写死 `ActorUser` / `"ui"`（2026-10-18 前）：后果是外部 MCP 客户端
// 建的任务，在「开始执行」那一步被记成「人工操作」—— 同一条任务的建任务记录是
// `mcp-client`，紧接着的执行记录却是 `user`，事后追"这活是谁触发的"就断在这一步。
// 审计的价值恰恰在"谁干的"，所以执行阶段必须跟着**任务自己的来源**走。
//
// 来源 → 操作者的口径（与建任务那条链的取值对齐）：
//
//	ui        → user / ui           人在界面上点「开始」
//	ai        → ai-agent / ai       AI 助手确认后自动开跑
//	mcp       → mcp-client / mcp    外部 MCP 客户端调工具
//	workflow  → user / workflow     工作流的运行是人点出来的（audit/hash.go 同款口径）
//	scheduler → system / scheduler  定时器触发，没有人参与
//
// 认不出的来源（老数据 / 未来新增）：按"人"记，但**来源照抄** —— 不替它编一个
// 身份，也不把来源改写成 "ui"（那会让审计说出与事实不符的话）。
func auditActorOf(source string) (actor, from string) {
	switch source {
	case audit.SourceMCP:
		return audit.ActorMCPClient, audit.SourceMCP
	case audit.SourceAI:
		return audit.ActorAIAgent, audit.SourceAI
	case audit.SourceWorkflow:
		return audit.ActorUser, audit.SourceWorkflow
	case audit.SourceScheduler:
		return audit.ActorSystem, audit.SourceScheduler
	case audit.SourceUI:
		return audit.ActorUser, audit.SourceUI
	}
	if source == "" {
		// 2026-10-17 之前建的任务行可能没有来源，按历史行为（人 / 界面）记。
		return audit.ActorUser, audit.SourceUI
	}
	return audit.ActorUser, source
}

// Start 审计预写 → 授权守卫在同一写事务内复核/消费审批/转 running → 异步执行。
// 所有来源都必须经 taskLifecycle 调到这里；任何一步不过，任务不会进入运行中。
func (e *Executor) Start(ctx context.Context, taskID string) (*storage.TaskRow, *status.Error) {
	cur, err := e.deps.Store.GetTask(ctx, taskID)
	if err != nil {
		return nil, err
	}

	detail, _ := json.Marshal(map[string]any{
		"task_id": cur.ID, "target": cur.Target, "ports": cur.Ports,
	})
	// 操作者跟着任务来源走（不再写死 user/ui）—— 见 auditActorOf 的说明。
	startActor, startSource := auditActorOf(cur.Source)
	intentSeq, aerr := e.deps.Audit.Begin(ctx, audit.Record{
		EventType: "task_start_intent",
		Actor:     startActor,
		Source:    startSource,
		ProjectID: cur.ProjectID,
		Target:    cur.Target,
		Detail:    string(detail),
	})
	if aerr != nil {
		return nil, aerr
	}

	var blocked *status.Error
	werr := e.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if e.deps.AuthorizationGuard == nil {
			blocked = status.Internal("授权守卫未接入，拒绝启动任务")
			return nil
		}
		persist, serr := e.deps.AuthorizationGuard.AuthorizeStartTx(ctx, tx, cur.ID)
		if serr != nil {
			blocked = serr
			if persist {
				return nil
			}
			return serr
		}
		return nil
	})
	if werr != nil {
		reason := "业务写入失败"
		if blocked != nil && blocked.Message != "" {
			reason = blocked.Message
		}
		_ = e.deps.Audit.Abort(context.Background(), intentSeq, reason)
		if blocked != nil {
			return nil, blocked
		}
		return nil, status.As(werr)
	}
	if blocked != nil {
		_ = e.deps.Audit.Abort(context.Background(), intentSeq, blocked.Message)
		return nil, blocked
	}
	if err := e.deps.Audit.Commit(context.Background(), intentSeq, cur.ID); err != nil {
		e.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem, ProjectID: cur.ProjectID,
			Payload: `{"reason":"task_start 的 committed 标记失败"}`,
		})
	}

	after, gerr2 := e.deps.Store.GetTask(ctx, cur.ID)
	if gerr2 != nil {
		return nil, gerr2
	}
	e.publish(after, after.Progress, "")

	// 异步执行：Start 立即返回"运行中"，扫描在后台推进。
	// 任务 ctx（★ 2026-10-25）：挂在**任务级**取消注册表上——「取消」经
	// `Cancel(taskID)` 触发它，扫描循环与出站请求吃这个 ctx。不用调用方
	// 的 RPC ctx：Start 一返回那个 ctx 就会死，而扫描必须活过整个执行期。
	taskCtx, cancel := context.WithCancel(context.Background())
	e.register(after.ID, cancel)
	afterCopy := after
	go func() {
		defer e.unregister(after.ID)
		e.run(taskCtx, afterCopy)
	}()

	return &after, nil
}

// resolveSpec 把任务里的工具名解析成注册表 Spec —— **本层对唯一入口的薄封装**。
//
// 判定本体在 `tools.Resolve`（内置注册表 + 外部登记 + 类型白名单，**全平台一份**，
// E-1 收口 2026-09-22）；这里只做两件本层该做的事：读登记原文（那需要数据库，
// tools 包不认识存储层）、把结论折成"能不能跑"的布尔。
//
// ⚠️ **不许在这里重写判定**：调度与端口集判据都来自 Spec，所以建任务入口与这里
// 必须同源。此前 Start 里只查内置注册表，外部工具任务因此解析不到、被判成未登记
// （测试抓出）；同类漏洞共出过两次（另一次是 server 的 RetryTask）。
func (e *Executor) resolveSpec(toolName string) (tools.Spec, tools.ExternalEntry, bool) {
	raw := e.deps.Store.GetSettingWithDefault(
		context.Background(), tools.ExternalSettingKey, "")
	spec, entry, verdict := tools.Resolve(raw, toolName)
	if verdict != tools.VerdictOK {
		// 未登记 / 已禁用 / 类型不在白名单 —— 对执行器都是同一件事：不能跑。
		return tools.Spec{}, tools.ExternalEntry{}, false
	}
	return spec, entry, true
}

// run 是一次完整的执行。所有失败路径都必须把任务收尾成终态，
// 不许永远停在 running（"看起来在跑"就是伪造）。
//
// ctx 是**任务级取消信号**（★ 2026-10-25「任务调度与控制批」）：取消动作经
// 注册表触发它后，各执行路径停止发起新探测、在飞请求按各自超时收场；
// 收尾照常进行（部分结果与日志留痕，状态由 control 侧已翻成的 cancelled 保持）。
func (e *Executor) run(ctx context.Context, t storage.TaskRow) {
	// 日志缓冲（★ 2026-10-26）：**先注册清理、再注册 panic 兜底** ——
	// defer 后进先出，这样 panic 路径的 finalize 仍然找得到缓冲（它要
	// 把最后几行并进收尾事务），清理放在收尾之后。
	e.openSink(t)
	defer e.closeSink(t.ID)

	defer func() {
		if r := recover(); r != nil {
			// 执行器自身崩了也要收尾：把任务标成失败，不许留下永远"运行中"的假象
			e.finalize(t, false, "执行器内部错误："+fmt.Sprint(r),
				nil, nil, []string{"执行器内部错误，任务按失败收尾"})
		}
	}()

	// 开始执行前先复核授权；长任务运行期间由 watcher 持续复核并在失效时取消。
	if !e.checkAuthorization(ctx, t) {
		e.finalize(t, true, "授权状态已失效，停止执行",
			nil, nil, []string{"授权状态已失效，已停止后续派发"})
		return
	}
	watchDone := make(chan struct{})
	defer close(watchDone)
	go e.watchAuthorization(ctx, t, watchDone)

	// 执行器只跑登记过的工具。建任务入口已挡住未登记工具，这里是纵深防御：
	// 万一历史数据带着未登记的工具进来，按失败收尾，而不是猜一个端口集乱扫。
	spec, extEntry, ok := e.resolveSpec(t.Tool)
	if !ok {
		e.finalize(t, false, "工具不可用（未登记 / 已禁用 / 类型不支持），任务按失败收尾",
			nil, nil, []string{"工具「" + t.Tool + "」没有可用的登记，任务按失败收尾"})
		return
	}

	// 调度判据在工具定义里（tools.Spec.Kind）：登记新类别工具时在
	// 这里补一个分支，而不是在 run 里按工具名猜。
	switch spec.Kind {
	case tools.KindPortScan:
		e.runPortScan(ctx, t, spec)
	case tools.KindSubdomain:
		e.runSubdomain(ctx, t, spec)
	case tools.KindDnsRecords:
		e.runDnsRecords(ctx, t, spec)
	case tools.KindHttpProbe:
		e.runHttpProbe(ctx, t, spec)
	case tools.KindIpSweep:
		e.runIpSweep(ctx, t, spec)
	case tools.KindFingerprint:
		e.runFingerprint(ctx, t, spec)
	case tools.KindContentDiscover:
		e.runContentDiscover(ctx, t, spec)
	case tools.KindVulnScan:
		e.runVulnScan(ctx, t, spec)
	case tools.KindHTTPRequest:
		e.runHTTPRequest(ctx, t, spec)
	case tools.KindExternal:
		e.runExternal(ctx, t, extEntry)
	default:
		e.finalize(t, false, "未知工具类别，任务按失败收尾",
			nil, nil, []string{fmt.Sprintf("工具「%s」的类别「%s」没有执行器，任务按失败收尾",
				t.Tool, spec.Kind)})
	}
}

// runPortScan 是端口扫描的执行路径（第一批落地，逻辑未动 —— 从 run 原样搬入）。
// serviceHit 一次成功的服务识别。
//
// 为什么要单独攒一份：识别是**并发**做的，完成顺序每次都不一样，
// 而日志行要**按端口有序**（同一批扫描的日志次序不该随机）。
type serviceHit struct {
	port    int
	name    string
	product string
}

func (e *Executor) runPortScan(ctx context.Context, t storage.TaskRow, spec tools.Spec) {
	ports := t.Ports
	switch {
	case spec.FullPorts:
		// 全端口扫描（D-15）：固定探测 1-65535。端口集不落库 ——
		// 65535 个整数存进 tasks.ports 没有查询价值，执行时展开即可。
		ports = make([]int, 0, 65535)
		for p := 1; p <= 65535; p++ {
			ports = append(ports, p)
		}
	case len(ports) == 0:
		// 不填端口 = 「默认端口范围」（★ 2026-10-25 扫描参数批起可配置；
		// 没配过 = 改造前写死的常用五端口，行为不变）
		ports = e.portsDefault()
	}

	// 出站授权集：只有本任务被授权的目标与端口能出去。
	// 用 map 而不是切片遍历：全端口是 65535 个端口，逐条比对是 O(n²)。
	allowedSet := make(map[int]bool, len(ports))
	for _, p := range ports {
		allowedSet[p] = true
	}
	allow := func(host, port string) bool {
		if !strings.EqualFold(host, t.Target) {
			return false
		}
		p, err := strconv.Atoi(port)
		if err != nil {
			return false
		}
		return allowedSet[p]
	}

	scope := "端口 " + joinPorts(ports)
	if spec.FullPorts {
		scope = "全端口 1-65535"
	}
	lines := []string{
		fmt.Sprintf("开始执行 · 类型 %s · 目标 %s · %s", t.Type, t.Target, scope),
	}

	var (
		mu          sync.Mutex
		results     []storage.ScanResultRow
		svcFindings []storage.FindingRow
		svcHits     []serviceHit
		done        int
		openCount   int
		dnsFail     bool
		// rateBlocked = 有端口**因为等不到限速额度而根本没被探测**。
		// 与 dnsFail 同一处置：任务按失败收尾，且**绝不**给这些端口编一个状态。
		rateBlocked bool
		wg          sync.WaitGroup
		// 并发档位（★ 2026-10-25 扫描参数批起可配置；没配过 = 改造前的 8）
		sem = make(chan struct{}, e.workers())
		// serviceSlots 服务识别的**并发额度**（= 一次扫描最多识别几个端口，
		// 见 `service_probe.go` 的 `maxServiceProbes`）。用带缓冲 channel 当额度，
		// 拿不到额度的端口**如实不识别**，不排队等 —— 排队会把全端口扫描拖长。
		serviceSlots = make(chan struct{}, maxServiceProbes)
		now          = time.Now().UTC().Format(time.RFC3339)
	)
	// 进度节流：常用端口一次几个、全端口一次几万个 —— 逐端口写进度/发事件
	// 会把写连接和事件总线打爆（全端口 = 65535 次事务）。界面轮询是 1.5 秒，
	// 按 1% 粒度推进在界面上毫无区别，写压力差三个数量级。
	progressStep := len(ports) / 100
	if progressStep < 1 {
		progressStep = 1
	}

	for idx, port := range ports {
		if idx%32 == 0 && !e.checkAuthorization(ctx, t) {
			break
		}
		// 取消检查（★ 2026-10-25）：不发起新探测。**已探测的端口照常出结果、
		// 没探测的端口一条记录都不留** —— 给没探过的端口编状态就是伪造。
		if ctx.Err() != nil {
			break
		}
		wg.Add(1)
		sem <- struct{}{}
		go func(port int) {
			defer wg.Done()
			defer func() { <-sem }()

			// 拿到并发额度后再查一次：排队期间可能已被取消（同上，不留编造状态）
			if ctx.Err() != nil {
				return
			}

			// 限速等待（★ 2026-10-13 第四批）：**在拨号之前、且不计入拨号超时** ——
			// 等的是"全平台速率上限"的额度，不是这个端口的响应。
			if werr := e.limitWait(); werr != nil {
				// 额度没等出来 = **这个端口根本没探过**。所以一条结果都不许记：
				// 记 filtered / closed 都是把"本机踩了刹车"伪造成"目标的状态"。
				mu.Lock()
				rateBlocked = true
				mu.Unlock()
				return
			}

			addr := net.JoinHostPort(t.Target, strconv.Itoa(port))
			// 拨号超时（★ 2026-10-25 扫描参数批起可配置；没配过 = 改造前的 2 秒）
			conn, err := e.deps.Proxy.DialChecked("tcp", addr, e.dialTimeout(), allow)
			state := "filtered"
			if err == nil {
				state = "open"
				// 服务识别（2026-10-08）：在**这条已经打开的连接**上多读一次 Banner ——
				// 不新建连接、不扩授权面。只做常见服务端口，且受并发额度限制；
				// 拿不到额度或不在表里的端口**如实不识别**（不假装扫过）。
				if servicePorts[port] {
					select {
					case serviceSlots <- struct{}{}:
						name, product := probeService(conn, t.Target)
						<-serviceSlots
						if name != "" {
							mu.Lock()
							svcHits = append(svcHits, serviceHit{port: port, name: name, product: product})
							svcFindings = append(svcFindings, storage.NewFinding(
								t.ID, t.ProjectID, storage.FindingTypeService,
								storage.NewServiceValue(port, name, product), t.Target, now))
							mu.Unlock()
						}
					default:
						// 额度用完 → 这个端口不做识别
					}
				}
				_ = conn.Close()
			} else if isDNSFailure(err) {
				state = "filtered"
				mu.Lock()
				dnsFail = true
				mu.Unlock()
			} else if !isTimeout(err) {
				// 连接被拒等 → 端口关着（这也是证据）
				state = "closed"
			}

			mu.Lock()
			done++
			if state == "open" {
				openCount++
			}
			results = append(results, storage.ScanResultRow{
				TaskID: t.ID, ProjectID: t.ProjectID,
				Host: t.Target, Port: port, State: state,
			})
			progress := done * 100 / len(ports)
			fire := done%progressStep == 0 || done == len(ports)
			// 在锁内取值：`done` / `openCount` 是并发累加的，锁外读是**数据竞争**
			// （其它 goroutine 正在改）。日志文案要用这两个数，所以先抄出来。
			doneNow, openNow := done, openCount
			mu.Unlock()

			if fire {
				e.updateProgress(t, progress)
				// 已取消就不再发"运行中"的进度事件（状态已翻，别再广播旧状态）
				if ctx.Err() == nil {
					e.publish(t, progress, "")
					// 流式日志（★ 2026-10-26「实时输出」批）：与进度事件同一个节流粒度
					// （一次全量扫描约 100 行），所以不会把日志表撑爆。
					e.logLine(t, fmt.Sprintf("已探测 %d / %d 个端口 · 开放 %d 个",
						doneNow, len(ports), openNow))
				}
			}
		}(port)
	}
	wg.Wait()

	// 日志明细：少量端口逐端口列；全端口（几万行）逐条列会把日志表撑爆 ——
	// 聚合成计数 + 开放端口清单，完整明细在输出结果里。
	if len(results) <= 64 {
		for _, r := range results {
			switch r.State {
			case "open":
				lines = append(lines, fmt.Sprintf("端口 %d：开放", r.Port))
			case "closed":
				lines = append(lines, fmt.Sprintf("端口 %d：已关闭", r.Port))
			default:
				lines = append(lines, fmt.Sprintf("端口 %d：无响应（过滤）", r.Port))
			}
		}
	} else {
		var (
			closed, filtered int
			openList         []string
		)
		for _, r := range results {
			switch r.State {
			case "open":
				openList = append(openList, strconv.Itoa(r.Port))
			case "closed":
				closed++
			default:
				filtered++
			}
		}
		if len(openList) > 100 {
			openList = append(openList[:100], "…（其余见输出结果）")
		}
		lines = append(lines,
			fmt.Sprintf("明细：开放 %d / 已关闭 %d / 无响应 %d（全量见输出结果）",
				openCount, closed, filtered))
		if len(openList) > 0 {
			lines = append(lines, "开放端口："+strings.Join(openList, "、"))
		}
	}

	// 服务识别结果按**端口有序**写日志（识别是并发做的，直接按完成顺序写会让
	// 同一批扫描的日志行次序每次都不一样）。
	if len(svcHits) > 0 {
		sort.Slice(svcHits, func(i, j int) bool { return svcHits[i].port < svcHits[j].port })
		for _, h := range svcHits {
			detail := h.name
			if h.product != "" {
				detail += "（" + h.product + "）"
			}
			lines = append(lines, fmt.Sprintf("端口 %d：服务 %s", h.port, detail))
		}
	}

	scanOK := !dnsFail && !rateBlocked
	summary := fmt.Sprintf("开放 %d / 共 %d 端口", openCount, len(ports))
	// 取消收场（★ 2026-10-25）：探测没跑完就停了，摘要把"探了几个"如实说 ——
	// "开放 3 / 共 65535"会让人误以为扫完了全部端口。（状态此刻已是 cancelled，
	// 这里的结果与日志作为痕迹保留，不给没探过的端口编状态。）
	if ctx.Err() != nil {
		summary = fmt.Sprintf("已取消：探测 %d / 共 %d 端口后停止", done, len(ports))
		lines = append(lines,
			fmt.Sprintf("任务已被取消：探测到 %d / 共 %d 个端口后停止（其余端口未探测，不留状态）",
				done, len(ports)))
	}
	if len(svcHits) > 0 {
		summary += fmt.Sprintf("、识别出 %d 个服务", len(svcHits))
	}
	lines = append(lines, "执行完成 · "+summary)
	if dnsFail {
		summary = "目标无法解析，任务按失败收尾"
		lines = append(lines, "目标域名解析失败，任务按失败收尾")
	} else if rateBlocked {
		// ⚠️ 宁可任务失败，也不给"没探过的端口"编一个状态 —— 那是伪造证据。
		summary = "限速等待超时，任务按失败收尾"
		lines = append(lines, fmt.Sprintf(
			"等待「全平台速率上限」放行超过 %s（部分端口因此**未被探测**，"+
				"上面没有它们的任何结果）；该上限的设置值过低，任务按失败收尾",
			rateWaitBudget))
	}
	// 服务发现与扫描结果**同一事务**落库（finalize 内部：结果 / 发现 / 资产 /
	// 日志 / 终态要么一起入账、要么一起不入账）。
	e.finalize(t, scanOK, summary, results, svcFindings, lines)
}

// finalize 收尾：把这一批产出与任务状态**放进同一个事务**写下去，并走审计三段式。
//
// results 是端口扫描的逐端口证据（子域名收集等传 nil）；
// findings 是非端口类发现（子域名 / DNS / 端点 / 指纹 / **证书** / **服务**）。
// ⚠️ **两路可以同时非空**：2026-10-08 服务识别批起，端口扫描**同时**传
// `results`（逐端口证据）与 `findings`（识别出的服务）—— 下面四步各写各的，
// 互不冲突，且都在**同一个事务**里。
//
// `vulns` 是**变参**（不是普通参数），只有漏洞扫描会传 —— 原因是：
// 给它加一个固定参数要改**约 20 个调用点**（七种执行器 + 各处失败早退），
// 而那些调用点全都只会传 nil。变参让它们**一行都不用动**，同时把
// "漏洞与这次扫描的其它产出落在同一个事务里"这件事保住
// （分开写的话，收尾失败会留下"任务失败但漏洞已入库"的不一致）。
func (e *Executor) finalize(t storage.TaskRow, ok bool, summary string,
	results []storage.ScanResultRow, findings []storage.FindingRow, lines []string,
	vulns ...storage.VulnRow,
) {
	e.finalizeWithResult(t, ok, summary, results, findings, lines, "", vulns...)
}

// finalizeWithResult 是 finalize 的全参形态（HTTP/API 节点批，2026-10-11）：
// resultJSON 非空时随**同一事务**写进 tasks.result_json（通用 JSON 产出列，
// 0031）。抽成两层是为了不惊动 30 个既有调用点（它们都走薄壳 finalize）；
// 只有"产出没有专属落点表"的工具（今天只有内置 httpreq）直接调这一层。
func (e *Executor) finalizeWithResult(t storage.TaskRow, ok bool, summary string,
	results []storage.ScanResultRow, findings []storage.FindingRow, lines []string,
	resultJSON string, vulns ...storage.VulnRow,
) {
	ctx := context.Background()
	to := "succeeded"
	if !ok {
		to = "failed"
	}

	// 日志（★ 2026-10-26「实时输出」批）：执行期间流式落库的那部分**已经写过了**，
	// 这里只把还没落库的行并进收尾事务，seq 从流式的下一号接着排 ——
	// 否则收尾这几行会从 1 重排，界面上出现两段 seq=1。
	seqStart := 1
	if sink := e.sinkOf(t.ID); sink != nil {
		var streamed []string
		seqStart, streamed = sink.Take()
		if len(streamed) > 0 {
			// 复制一份再拼：不能就地 append 覆盖调用方传进来的切片底层数组
			// （多个执行路径共用同一份 lines 变量）。
			merged := make([]string, 0, len(streamed)+len(lines))
			merged = append(merged, streamed...)
			merged = append(merged, lines...)
			lines = merged
		}
	}

	if !e.markFinalizing(ctx, t) {
		return
	}
	if e.sealCancelDecision(t.ID) {
		to = "cancelled"
		if summary == "" {
			summary = "任务已取消"
		}
	}

	errorJSON := ""
	if to != "succeeded" {
		payload, _ := json.Marshal(map[string]any{
			"code":    to,
			"message": summary,
			"details": "",
		})
		errorJSON = string(payload)
	}

	// 审计不可用时不放行收尾，但瞬时故障不能让已经结束的执行重新看起来像
	// 仍在扫描。持续重试预写；进程若退出，启动清扫会如实收成 interrupted。
	var intentSeq int64
	for {
		seq, aerr := e.deps.Audit.Begin(ctx, audit.Record{
			EventType: "task_" + to + "_intent",
			Actor:     "system",
			Source:    "core",
			ProjectID: t.ProjectID,
			Target:    t.Target,
			Detail:    fmt.Sprintf(`{"task_id":%q,"summary":%q}`, t.ID, summary),
		})
		if aerr == nil {
			intentSeq = seq
			break
		}
		e.publishEvent(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem, ProjectID: t.ProjectID,
			Payload: fmt.Sprintf(`{"reason":"task %s 收尾的 intent 预写失败，将等待审计恢复"}`, t.ID),
		})
		time.Sleep(time.Second)
	}

	var committed bool
	alreadyCommitted := false
	for {
		committed = false
		retryNote := ""
		werr := e.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
			if err := e.deps.Store.InsertScanResultsTx(ctx, tx, results); err != nil {
				return err
			}
			if err := e.deps.Store.InsertFindingsTx(ctx, tx, findings); err != nil {
				return err
			}
			if _, err := e.deps.Store.IngestFindingsTx(ctx, tx, t.ID, findings); err != nil {
				return err
			}
			if _, err := e.deps.Store.UpsertAssetsTx(ctx, tx, t.ID, results); err != nil {
				return err
			}
			for _, v := range vulns {
				if err := e.deps.Store.CreateVulnTx(ctx, tx, v); err != nil {
					return err
				}
			}
			ok2, err := e.deps.Store.FinalizeTaskTx(
				ctx, tx, t.ID, to, 100, summary, resultJSON, errorJSON,
			)
			if err != nil {
				return err
			}
			committed = ok2
			if ok2 {
				// 只在执行器真正完成终态提交时写 stop_confirmed；
				// 请求已发出但执行器尚未确认时，stop_requested 会一直保留。
				if err := e.deps.Store.MarkTaskStopConfirmedTx(
					ctx, tx, t.ID, time.Now().UTC(),
				); err != nil {
					return err
				}
			}
			if ok2 && e.deps.RetryPlanner != nil {
				plan, perr := e.deps.RetryPlanner.PlanTerminalTx(ctx, tx, t, to)
				if perr != nil {
					return perr
				}
				retryNote = plan.Note
			}
			logLines := lines
			if retryNote != "" {
				logLines = append(append([]string(nil), lines...), retryNote)
			}
			if err := e.deps.Store.AppendTaskLogsTx(ctx, tx, t.ID, seqStart, logLines); err != nil {
				return err
			}
			return nil
		})
		if werr == nil {
			break
		}
		// 如果提交响应丢失但事务其实已成功，先确认任务终态，不能重复插结果。
		if cur, gerr := e.deps.Store.GetTask(ctx, t.ID); gerr == nil && task.IsTerminal(cur.Status) {
			alreadyCommitted = cur.Status == to
			break
		}
		e.publishEvent(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem, ProjectID: t.ProjectID,
			Payload: fmt.Sprintf(`{"reason":"task %s 收尾写入失败，将重试"}`, t.ID),
		})
		time.Sleep(time.Second)
	}
	if !committed && !alreadyCommitted {
		// 已被取消等抢先改变状态：让位，不覆盖别人的结论
		_ = e.deps.Audit.Abort(ctx, intentSeq, "状态已被并发修改")
		return
	}
	if err := e.deps.Audit.Commit(ctx, intentSeq, t.ID); err != nil {
		e.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem, ProjectID: t.ProjectID,
			Payload: fmt.Sprintf(`{"reason":"task %s 收尾的 committed 标记失败"}`, t.ID),
		})
	}

	after, gerr := e.deps.Store.GetTask(ctx, t.ID)
	if gerr != nil {
		return
	}
	e.publish(after, after.Progress, "")

}

// markFinalizing 把“工具执行已结束、结果尚待可靠提交”变成可观察状态。
// 审计不可用时保持 running 并重试，不越过审计做人造终态；一旦审计和状态
// 写入成功，后续数据库/结果提交失败都会停在 finalizing，不会继续伪装运行。
func (e *Executor) markFinalizing(ctx context.Context, t storage.TaskRow) bool {
	var intentSeq int64
	for {
		seq, aerr := e.deps.Audit.Begin(ctx, audit.Record{
			EventType: "task_finalizing_intent",
			Actor:     "system",
			Source:    "core",
			ProjectID: t.ProjectID,
			Target:    t.Target,
			Detail:    fmt.Sprintf(`{"task_id":%q}`, t.ID),
		})
		if aerr == nil {
			intentSeq = seq
			break
		}
		e.publishEvent(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem, ProjectID: t.ProjectID,
			Payload: fmt.Sprintf(`{"reason":"task %s 收尾前审计不可用，等待恢复"}`, t.ID),
		})
		time.Sleep(time.Second)
	}

	for {
		var updated bool
		werr := e.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
			ok, err := e.deps.Store.UpdateTaskStatusTx(
				ctx, tx, t.ID, task.StatusRunning, task.StatusFinalizing,
			)
			if err != nil {
				return err
			}
			updated = ok
			return nil
		})
		if werr == nil && updated {
			break
		}
		if werr == nil && !updated {
			_ = e.deps.Audit.Abort(ctx, intentSeq, "任务已被并发收尾")
			return false
		}
		e.publishEvent(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem, ProjectID: t.ProjectID,
			Payload: fmt.Sprintf(`{"reason":"task %s 进入结果待确认状态失败，将重试"}`, t.ID),
		})
		time.Sleep(time.Second)
	}
	if err := e.deps.Audit.Commit(ctx, intentSeq, t.ID); err != nil {
		e.publishEvent(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem, ProjectID: t.ProjectID,
			Payload: fmt.Sprintf(`{"reason":"task %s 的 finalizing committed 标记失败"}`, t.ID),
		})
	}
	if cur, err := e.deps.Store.GetTask(ctx, t.ID); err == nil {
		e.publish(cur, cur.Progress, "")
	}
	return true
}

// updateProgress 更新运行进度。进度是运行中的临时量（见包注释的已知边界），
// 不逐拍入审计；写不进去（任务已被取消/暂停）就算了，不与状态机抢。
func (e *Executor) updateProgress(t storage.TaskRow, progress int) {
	_ = e.deps.Store.WithWriteTx(context.Background(), func(tx *sql.Tx) error {
		return e.deps.Store.UpdateTaskProgressTx(context.Background(), tx, t.ID, progress)
	})
}

func (e *Executor) publish(t storage.TaskRow, progress int, code string) {
	payload, _ := json.Marshal(map[string]any{
		"status": t.Status, "progress": progress, "code": code,
	})
	eventType := "task_status_changed"
	if t.Status == "failed" {
		eventType = "task_failed"
	}
	e.deps.Bus.Publish(event.Event{
		Type: eventType, Source: "core", Actor: audit.ActorSystem,
		ProjectID: t.ProjectID, TaskID: t.ID, Payload: string(payload),
	})
}

func isTimeout(err error) bool {
	var ne net.Error
	if errors.As(err, &ne) {
		return ne.Timeout()
	}
	return false
}

func isDNSFailure(err error) bool {
	return err != nil && strings.Contains(err.Error(), "lookup")
}

func joinPorts(ports []int) string {
	parts := make([]string, 0, len(ports))
	for _, p := range ports {
		parts = append(parts, strconv.Itoa(p))
	}
	return strings.Join(parts, ",")
}

// availableNames 与 server 包的同名逻辑一致：给用户列出"还能做什么"。
func availableNames(as []task.Action) string {
	if len(as) == 0 {
		return "（无）"
	}
	names := make([]string, 0, len(as))
	for _, a := range as {
		names = append(names, string(a))
	}
	return strings.Join(names, " / ")
}
