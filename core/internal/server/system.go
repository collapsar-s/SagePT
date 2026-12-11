package server

import (
	"context"
	"database/sql"
	"fmt"
	"runtime"
	"sync"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/aibridge"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/buildinfo"
	"github.com/sagept/sagept/core/internal/executor"
	"github.com/sagept/sagept/core/internal/logging"
	"github.com/sagept/sagept/core/internal/status"
)

type systemServer struct {
	pb.UnimplementedSystemServiceServer
	deps Deps

	// 审计链校验结论缓存与存储遍历缓存（2026-10-25，见 audit_verify_cache.go /
	// storage_usage.go 的设计说明）。**懒初始化**：本结构在 server.go 与各测试里
	// 都是字面量构造，不另设构造函数，懒初始化让构造点一个都不用改。
	verifyMu    sync.Mutex
	verifyCache *auditVerifyCache
	walkMu      sync.Mutex
	walkCache   *storageWalkResult
}

// auditChainHealth 校验审计链，给出「健康 + 人话原因 + 三态」。
//
// ⚠️ **唯一出处**：`HealthCheck` 与 `GetStorageUsage` 都用它。两处各写一遍校验
// 逻辑的话，判据迟早分叉（"同一件事两个入口就是事故"）。
//
// 校验结论走两级缓存（audit_verify_cache.go）：链头没动且未到全量期限时
// 沿用上次结论 —— 三态语义与"每次全表重算"完全一致，只是把全量重算的
// 频率钉死在 `auditFullReverifyEvery` 之内。
//
// 三态必须**原样带出**（VALID / KEY_MISMATCH / TAMPERED）：混成一个"不健康"
// 会让用户无从判断该走运维动作还是安全事故流程。
// 校验**报错**时按 TAMPERED 处置（读不出链头与链被篡改，在合规上同等对待）。
func (s *systemServer) auditChainHealth(ctx context.Context) (bool, string, audit.ChainState) {
	s.verifyMu.Lock()
	v := s.verifyCache
	if v == nil {
		v = &auditVerifyCache{log: s.deps.Audit}
		s.verifyCache = v
	}
	s.verifyMu.Unlock()
	return v.health(ctx)
}

// HealthCheck 汇总各组件健康度 + 审计链三态校验结果。
//
// 审计链的状态必须**原样上报三态**（VALID / KEY_MISMATCH / TAMPERED）：
// 混成一个"不健康"会让用户无从判断该走运维动作还是安全事故流程。
func (s *systemServer) HealthCheck(ctx context.Context, _ *pb.HealthCheckRequest) (*pb.HealthCheckResponse, error) {
	components := make([]*pb.ComponentHealth, 0, 4)

	// core 自身：能执行到这里就是活的
	components = append(components, &pb.ComponentHealth{
		Name: "core", Healthy: true,
		Note: fmt.Sprintf("go %s / %s/%s", runtime.Version(), runtime.GOOS, runtime.GOARCH),
	})

	// 业务库
	dbHealthy, dbNote := true, ""
	if _, err := s.deps.Store.Reader().QueryContext(ctx, `SELECT 1`); err != nil {
		dbHealthy, dbNote = false, err.Error()
	}
	components = append(components, &pb.ComponentHealth{
		Name: "database", Healthy: dbHealthy, Note: dbNote,
	})

	// 审计链（判据与 GetStorageUsage 共用同一份实现 —— 见 auditChainHealth）
	auditHealthy, auditNote, chainState := s.auditChainHealth(ctx)
	components = append(components, &pb.ComponentHealth{
		Name: "audit", Healthy: auditHealthy, Note: auditNote,
	})

	// 出站：**出口已接入、代理转发未实现**（★ 2026-10-15 措辞改准）。
	//
	// ⚠️ 原先写「出站代理骨架已就位，尚未接入实际执行链路」—— 这句**会被读反**：
	//    任务出站其实**早就在执行链上**了（执行器所有对外拨号经 `internal/outbound`
	//    的 `DialChecked`，见 `executor/executor.go` 与 `executor/vuln_scan.go`；
	//    HTTP 客户端那条在 `executor/webclient.go` 的 DialContext）。
	//    真正没做的是**给外挂工具子进程用的代理转发** —— `outbound` 包文件头写着
	//    "代理转发（给外部工具子进程用）从未实现，仍属后续批次"。
	//    原措辞会让读者把一个**已经在跑**的东西当成待建项。
	//
	// 仍报 `Healthy: false`：这一格的名字是「出站**代理**」，而代理**确实没就绪** ——
	// 它不是故障（界面按"有解释的不健康 = 未就绪"染警示橙，不是红色），
	// 所以说明里必须**同时**写清"哪半接了、哪半没接"，别只留一半。
	components = append(components, &pb.ComponentHealth{
		Name: "outbound", Healthy: false,
		Note: "任务出站出口（任务授权集）已接入执行链；" +
			"给外挂工具子进程用的代理转发尚未实现",
	})

	// AI 专线（P1-2）：监督者的真实状态透传，不粉饰。
	// ⚠️ AI 不计入整体 Healthy —— "AI 不可用 ≠ 核心不可用"（守门检查 6：
	//    模型挂了 / AI 进程崩了，扫描与资产管理必须照常）。
	if s.deps.AIBridge != nil {
		st := s.deps.AIBridge.Status()
		note := ""
		switch st.State {
		case aibridge.StateReady:
			note = fmt.Sprintf("AI 通道：%s · 模型 %s（pid=%d）", st.DefaultChannel, st.Model, st.PID)
		case aibridge.StateNotConfigured:
			note = "未启用（未配置 Python 解释器，用 -ai-python 或 SAGEPT_AI_PYTHON 指定）"
		case aibridge.StateDegraded:
			note = st.LastError // 已含"连续失败 / AI 降级 / 核心不受影响"的完整人话
		case aibridge.StateStarting, aibridge.StateRestarting:
			note = "AI 进程启动 / 重启中"
			if st.LastError != "" {
				note += "（上次原因：" + st.LastError + "）"
			}
		default: // stopped：核心正在退出，照实说即可
			note = "AI 专线已停止"
		}
		components = append(components, &pb.ComponentHealth{
			Name: "ai", Healthy: st.State == aibridge.StateReady, Note: note,
		})
	}

	return &pb.HealthCheckResponse{
		Healthy:          dbHealthy && auditHealthy,
		Version:          s.deps.Cfg.Version,
		StartedAt:        s.deps.StartedAt.UTC().Format(time.RFC3339),
		Components:       components,
		AuditChainState:  string(chainState),
		BuildFingerprint: buildinfo.Fingerprint(),
		Status:           OK(),
	}, nil
}

func (s *systemServer) GetConfig(ctx context.Context, req *pb.GetConfigRequest) (*pb.GetConfigResponse, error) {
	seq, hash := s.deps.Audit.Head()
	records, _ := s.deps.Audit.Count(ctx)
	resp := &pb.GetConfigResponse{
		Endpoint:       s.deps.Cfg.ListenAddr,
		DataRoot:       s.deps.Cfg.DataRoot,
		AuditChainHead: fmt.Sprintf("%d:%s", seq, hash),
		AuditRecords:   records,
		Status:         OK(),
	}

	// ★ 2026-10-13 新增：按请求的 `keys` 回填**库里真有**的配置项。
	//
	// ⚠️ **不存在的键一律跳过，不塞默认值** —— 界面靠"在不在 map 里"区分
	//   「没设过（跟随出厂默认）」与「设过、值是空串」；这两件事含义相反，
	//   合并成一个"读到空"就没法如实显示（本项目"两份含义相反的东西绝不合并"）。
	// ⚠️ 除了 NotFound（= 没设过，属正常）以外的读失败，**如实上报** ——
	//    把库读坏当成"没设过"会让人以为默认值就是当前值。
	if keys := req.GetKeys(); len(keys) > 0 {
		out := make(map[string]string, len(keys))
		for _, k := range keys {
			if k == "" {
				continue
			}
			v, serr := s.deps.Store.GetSetting(ctx, k)
			if serr != nil {
				if serr.Code == status.CodeNotFound {
					continue
				}
				return &pb.GetConfigResponse{Status: ToPB(serr)}, nil
			}
			out[k] = v.Value
		}
		resp.Settings = out
	}
	return resp, nil
}

// UpdateConfig 写配置项，带乐观锁（§12.6 Phase 1 前置门禁之一）。
func (s *systemServer) UpdateConfig(ctx context.Context, req *pb.UpdateConfigRequest) (*pb.UpdateConfigResponse, error) {
	if len(req.GetEntries()) == 0 {
		return &pb.UpdateConfigResponse{Status: ToPB(status.InvalidArgument("没有要更新的配置项"))}, nil
	}
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		for k, v := range req.GetEntries() {
			if err := s.deps.Store.SetSettingTx(ctx, tx, k, v, req.GetExpectedVersion()); err != nil {
				return err
			}
		}
		return nil
	})
	if werr != nil {
		return &pb.UpdateConfigResponse{Status: ToPB(status.As(werr))}, nil
	}

	// 回读版本号（取第一条，界面上一次只改一组的场景占绝大多数）
	var version int64
	for k := range req.GetEntries() {
		if v, err := s.deps.Store.SettingVersion(ctx, k); err == nil {
			version = v
		}
		break
	}
	return &pb.UpdateConfigResponse{Version: version, Status: OK()}, nil
}

// deletableConfigKeys 是 DeleteConfig 允许删除的键**白名单** = 界面配置项全集。
//
// ⚠️ settings 表里还住着 API 密钥（tools.ApiKeysSettingKey）、外挂工具绑定
// （tools.ExternalSettingKey）、第三方集成开关、预置种子标记等键 —— 它们
// **不是**"系统设置页上能配的项"，删掉任何一个都是静默的功能损失。
// 所以这里不做成"任意删"，白名单外的键整单拒绝（宁可调用方改对重来，
// 也不悄悄跳过 —— 悄悄跳过会掩盖客户端与核心的键名漂移）。
//
// 键名定义只在两处：executor.go（扫描参数）与 logging.go（日志级别）。
var deletableConfigKeys = map[string]struct{}{
	executor.SettingKeyUserAgent:  {},
	executor.SettingKeyProtocol:   {},
	executor.SettingKeyRateGlobal: {},
	// 扫描并发档位 / 拨号超时 / 默认端口范围（★ 2026-10-25 扫描参数批）：
	// 与上面三项同族的界面可配置项，删除 = 回到"没设过 → 出厂默认"。
	executor.SettingKeyConcurrency:  {},
	executor.SettingKeyDialTimeout:  {},
	executor.SettingKeyPortsDefault: {},
	logging.SettingKeyLevel:         {},
	logging.SettingKeyAILevel:       {},
	// 定时维护开关（2026-10-25）：界面「自动维护」组的两个可配置项。
	// ⚠️ backup.auto.last_run 是运行账目，**不在**白名单（不许被恢复默认删）。
	SettingKeyBackupAutoEnabled:     {},
	SettingKeyCleanupRuntimeEnabled: {},
}

// DeleteConfig 删除配置项（「恢复出厂默认」= 回到「没设过 → 跟随出厂默认」）。
//
// 响应里的 `deleted` 只列**库里真有而删掉**的键 —— 本来就没设过的键不动、
// 也不报错（删除幂等），界面据此如实说"动了哪几项"。
func (s *systemServer) DeleteConfig(ctx context.Context, req *pb.DeleteConfigRequest) (*pb.DeleteConfigResponse, error) {
	keys := req.GetKeys()
	if len(keys) == 0 {
		return &pb.DeleteConfigResponse{Status: ToPB(status.InvalidArgument("没有要删除的配置项"))}, nil
	}
	for _, k := range keys {
		if _, ok := deletableConfigKeys[k]; !ok {
			return &pb.DeleteConfigResponse{
				Status: ToPB(status.InvalidArgument("配置项 %s 不允许删除（不是界面可配置项）", k)),
			}, nil
		}
	}
	var deleted []string
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var err error
		deleted, err = s.deps.Store.DeleteSettingsTx(ctx, tx, keys)
		return err
	})
	if werr != nil {
		return &pb.DeleteConfigResponse{Status: ToPB(status.As(werr))}, nil
	}
	return &pb.DeleteConfigResponse{Deleted: deleted, Status: OK()}, nil
}

// ReloadConfig 尚未落地：配置热加载还没做，如实告知而不是假装成功。
func (s *systemServer) ReloadConfig(context.Context, *pb.ReloadConfigRequest) (*pb.ReloadConfigResponse, error) {
	return &pb.ReloadConfigResponse{
		Status: ToPB(status.NotImplemented("配置热加载")),
	}, nil
}

// BackupData / RestoreData 的实现见 backup_restore.go（★ 2026-10-25 接真，
// 替换掉此前"只回 NotImplemented"的诚实占位 —— 旧形态的测试在
// server_test.go 的 TestStillUnimplementedRPCsAreHonest 里已同步摘除）。
