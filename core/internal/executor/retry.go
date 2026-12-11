package executor

// 失败任务的**自动重试**（★ 2026-10-26「调度器批 · 第一件」）。
//
// ## 为什么做这一件
//
// "任务失败后自动重试"挂在账上很久了（README「尚未接入」表 + 扫描参数批的
// 如实边界都写着"重试属调度器批次"）。它要解决的场景很具体：**扫一个慢目标，
// 中途网络抖了一下，任务判失败 —— 人得自己点「重试」**。跑批的人（几十条任务）
// 就只能守着。
//
// ## 三条硬规则（都是产品口径，别随手改）
//
// 1. **只重试"失败"，不重试"取消 / 已中断"**。
//    取消是使用者自己的意思；已中断是核心崩过 —— 那两种重试等于替人做主，
//    还会把"这次没跑成"的真实原因盖掉。
// 2. **重试 = 派生一条新任务**（与手动「重试」同一条语义）：原任务留档，
//    新任务重走同一份工具校验。不原地重跑 —— 原地重跑会往同一个任务里
//    追加第二段日志与第二份结果，历史就说不清了。
// 3. **有次数上限，且到顶要说明**。上限来自「任务失败自动重试」设置
//    （0 = 关闭，出厂默认；1~3 档）。到顶那一轮会在日志里写"已用尽"，
//    不然人会以为还在重试。
//
// ## 时序
//
//   finalize 收尾前算好"要不要重试"，把那句说明**并进收尾那个事务**（与终态
//   同一笔，不会出现"任务已失败但日志还没说要不要重试"）；
//   提交成功（= 状态真的落到 failed）之后才起协程等延迟、再派生 + 自动开跑。
//
// ⚠️ 延迟期间核心若重启，这一次重试就**不会发生** —— 不补跑、不记账，
//    那句话已经在原任务日志里写明了（"将在 N 秒后自动重试"）。

import (
	"context"
	"encoding/json"
	"fmt"
	"strconv"
	"strings"
	"time"

	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/task"
)

// SettingKeyTaskRetryAuto 是「任务失败自动重试」在核心 `settings` 表里的键。
//
// ⚠️ **跨语言**：Python 侧 `app/core/core_settings.py::KEY_TASK_RETRY_AUTO` 必须同值
// （`test_core_settings_contract.py` 扫本文件比对）。
const SettingKeyTaskRetryAuto = "task.retry.auto"

// AutoRetryMax 是档位上限（下拉里有几档就认到几）。
//
// 取 3 而不是更大的理由：重试是**指数退避**（5 / 15 / 45 秒），三轮之后
// 累计已过去一分多钟 —— 再往后加档只会让"失败"这件事被发现得更晚。
const AutoRetryMax = 3

// autoRetryIndexKey 是"这条任务已经是第几次重试"在 tasks.config 里的键。
//
// 为什么放 config 而不加表列：它只服务重试链自身的计数，没有任何查询/统计
// 需要按它过滤 —— 为它加一列迁移（0034）不划算。config 本来就是"这一次执行的
// 附加参数"的家（手动重试也已经往里写 derived_from）。
const autoRetryIndexKey = "auto_retry_index"

// AutoRetryLimit 把设置值折成"最多重试几次"。
//
//	"0" / 空 / 认不出 → 0（**关闭** —— 出厂默认，改造前行为）
//	1..3            → 原值
//	负数 / 超上限    → 0 / 上限（档位制，不认自由整数：5 次重试会让失败被藏很久）
func AutoRetryLimit(value string) int {
	n, err := strconv.Atoi(strings.TrimSpace(value))
	if err != nil || n <= 0 {
		return 0
	}
	if n > AutoRetryMax {
		return AutoRetryMax
	}
	return n
}

// retryDelay 是第 n 次重试前的等待（5 / 15 / 45 秒）。
//
// 为什么退避：立刻重试碰上的是同一瞬间的网络状态（同一次抖动、同一个
// 上游 5xx），等于白跑一次还把重试次数烧掉。
func retryDelay(attempt int) time.Duration {
	switch attempt {
	case 1:
		return 5 * time.Second
	case 2:
		return 15 * time.Second
	default:
		return 45 * time.Second
	}
}

// autoRetry 是一次待发生的自动重试。
type autoRetry struct {
	origin  storage.TaskRow
	attempt int // 这是第几次（1 起）
	limit   int
	delay   time.Duration
}

// retryIndex 读"这条任务已经重试过几次"（原件 = 0）。
func retryIndex(config string) int {
	if strings.TrimSpace(config) == "" {
		return 0
	}
	var m map[string]any
	if err := json.Unmarshal([]byte(config), &m); err != nil {
		return 0
	}
	switch v := m[autoRetryIndexKey].(type) {
	case float64:
		return int(v)
	case string:
		n, err := strconv.Atoi(v)
		if err == nil {
			return n
		}
	}
	return 0
}

// autoRetryDecision 决定这次失败要不要重试，并给出写进日志的那句话。
//
// 返回 `(nil, "")` = 不重试也不说话（没开这个功能 / 这次不是失败）。
// 返回 `(nil, 话)` = 不重试，但要**说清楚为什么**（次数用尽）。
// 返回 `(plan, 话)` = 要重试，话里写明第几次、多久之后。
func (e *Executor) autoRetryDecision(t storage.TaskRow, ok bool) (*autoRetry, string) {
	if ok {
		return nil, ""
	}
	limit := e.deps.AutoRetryLimit
	if limit <= 0 {
		return nil, "" // 功能没开：一个字都不多说（与改造前逐字一致）
	}
	used := retryIndex(t.Config)
	if used >= limit {
		return nil, fmt.Sprintf("自动重试已用尽（共 %d 次均失败），不再重试", limit)
	}
	attempt := used + 1
	delay := retryDelay(attempt)
	return &autoRetry{origin: t, attempt: attempt, limit: limit, delay: delay},
		fmt.Sprintf("将在 %s后自动重试（第 %d / %d 次）—— 重试会派生一条新任务，本条留档",
			humanDelay(delay), attempt, limit)
}

func humanDelay(d time.Duration) string {
	if d%time.Second == 0 {
		return fmt.Sprintf("%d 秒", int(d/time.Second))
	}
	return d.String()
}

// fire 等延迟到了就派生新任务并**自动开跑**。
//
// 为什么要自动开跑：不自动跑的话，重试只是"悄悄多出一条等待中的任务"，
// 跑批的人还得回来点一次 —— 那这个功能等于没做。
// 安全性：目标与端口**完全沿用原任务**（不扩大授权面），而原任务是使用者
// 自己点过「开始执行」的（同一目标已经真实发过包）。
func (r *autoRetry) fire(e *Executor) {
	time.Sleep(r.delay)
	ctx := context.Background()

	// 复核：原任务此刻必须仍是"失败"，项目也还在。
	// 期间可能被手动重试 / 归档项目 / 恢复出厂清掉 —— 那就安静地不发生。
	origin, err := e.deps.Store.GetTask(ctx, r.origin.ID)
	if err != nil || origin.Status != task.StatusFailed {
		return
	}
	proj, perr := e.deps.Store.GetProject(ctx, origin.ProjectID)
	if perr != nil || proj.Status == "archived" {
		return
	}

	derived, terr := storage.NewTask(origin.ProjectID, origin.Type, origin.Tool,
		origin.Target, origin.Source, origin.Ports)
	if terr != nil {
		return
	}
	derived.ParentTaskID = origin.ParentTaskID
	derived.RetryOf = origin.ID
	derived.Config = storage.TaskConfigJSON(r.mergedConfig(origin))

	intentSeq, aerr := e.deps.Audit.Begin(ctx, audit.Record{
		EventType: "task_auto_retry_intent",
		Actor:     "system",
		Source:    "core",
		ProjectID: origin.ProjectID,
		Target:    origin.Target,
		Detail: fmt.Sprintf(`{"task_id":%q,"retry_of":%q,"attempt":%d,"limit":%d}`,
			derived.ID, origin.ID, r.attempt, r.limit),
	})
	if aerr != nil {
		// 审计预写失败就不许动业务（三段式红线）——放弃这次重试，
		// 原任务日志里已经写过"将在 N 秒后重试"，这里补一句如实说明。
		e.appendLateLog(origin, "自动重试未发生：审计预写失败（审计降级）")
		return
	}
	if err := e.deps.Store.CreateTask(ctx, derived); err != nil {
		_ = e.deps.Audit.Abort(ctx, intentSeq, "派生重试任务失败")
		e.appendLateLog(origin, "自动重试未发生：派生任务写入失败")
		return
	}
	if err := e.deps.Audit.Commit(ctx, intentSeq, derived.ID); err != nil {
		e.publishEvent(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem,
			ProjectID: origin.ProjectID,
			Payload:   fmt.Sprintf(`{"reason":"task_auto_retry 的 committed 标记失败（%s）"}`, derived.ID),
		})
	}
	// 让任务中心立刻看到这条新任务（与手动重试同一条事件）
	e.publishEvent(event.Event{
		Type: "task_status_changed", Source: "core", Actor: audit.ActorSystem,
		ProjectID: derived.ProjectID, TaskID: derived.ID,
		Payload: fmt.Sprintf(`{"status":%q,"progress":0,"auto_retry":%d}`, derived.Status, r.attempt),
	})

	if _, serr := e.Start(ctx, derived.ID); serr != nil {
		// 起不来（工具被禁用 / 项目刚归档等）：留一条如实说明，任务停在等待中
		e.appendLateLog(derived, "自动重试未能开始执行："+serr.Message)
	}
}

// mergedConfig 把原任务的执行参数带进新任务，再叠加重试标记。
//
// ⚠️ **与手动「重试」按钮的差异（已登记）**：手动那条路只把原 config 塞进
// `origin_config` 字段、**不展开**（历史遗留）。自动重试必须展开 ——
// 否则一个「HTTP / API 调用」任务重试时会退化成默认 GET，等于换了个请求重发。
// 两条路将来应统一到"展开"，属后续小批。
func (r *autoRetry) mergedConfig(origin storage.TaskRow) map[string]any {
	out := map[string]any{}
	if strings.TrimSpace(origin.Config) != "" {
		var m map[string]any
		if err := json.Unmarshal([]byte(origin.Config), &m); err == nil {
			for k, v := range m {
				out[k] = v
			}
		}
	}
	out["derived_from"] = origin.ID
	out[autoRetryIndexKey] = r.attempt
	out["auto"] = true
	return out
}

// publishEvent 发一条事件（总线可能为空：单测或早期装配形态）。
func (e *Executor) publishEvent(ev event.Event) {
	if e.deps.Bus == nil {
		return
	}
	e.deps.Bus.Publish(ev)
}

// appendLateLog 在收尾之后补一行日志（收尾那笔事务已经提交，只能另开一笔）。
//
// 它专门用于"收尾之后才发现的异常"（审计降级 / 派生失败 / 起不来）——
// 这些不能并进收尾事务（那时还不知道），又必须留下痕迹。
// ⚠️ 行序上是"终态行之后再补一句"，界面显示成最后一行，符合"事后说明"的语义。
func (e *Executor) appendLateLog(t storage.TaskRow, line string) {
	sink := newLogSink(e.deps.Store, e.deps.Bus, t.ID, t.ProjectID)
	sink.Add(line)
	sink.Close()
}
