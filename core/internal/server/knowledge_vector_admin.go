package server

// knowledge_vector_admin.go —— 向量批批次⑤（2026-10-03）：设置页的索引管理四条方法。
//
//	- RebuildVectorIndex   触发一轮建索引（fresh=true 走 D-17 强制全量重建）
//	- ReconcileVectorIndex 手动对账（清孤儿向量；未完成项受保护）
//	- GetVectorIndexStatus 索引健康度（设置页常驻面板的数据源）
//	- PlaceVectorModel     离线手动放置模型（模型目录由 AI 独占，核心不碰文件）
//	- DownloadVectorModel  手动下载语义模型（2026-10-04 改自动为手动：启动绝不
//	  自动出网，弹窗告知 + 人点了才开始；本文件只转发，下载全在 AI 侧）
//	- DeleteVectorModel    删除本机语义模型（破坏性：AI 先删文件、核心后收尾状态；
//	  fail-closed —— AI 不在 / 在飞时拒绝，绝不留半截态）
//
// ⚠️ 三条红线在本文件里的落点：
//   - **GUI 不做执行 / 向量库由 Python 独占**：核心不碰 ChromaDB，全部经
//     `deps.AIBridge.Request` 转发专线（vector.scope_index / vector.scope_reconcile /
//     vector.status / vector.place_model）。核心自己只读写 **SQLite 的向量状态表**
//     （vector_status / vector_collections），那是它作为唯一写者的份内事。
//   - **AI 对知识库内容只读**：本文件没有任何写知识库**内容**的路径 ——
//     ResetVectorStates 动的是向量状态列，不是正文。
//   - **fail-closed**：AI 进程不在时**不重置状态**（重置了却没人重算 = 把库停在
//     "全是 pending"的半截态），如实回 started=false + 人话原因。
//
// 审计：三条"人在界面上动了索引"的动作各记一条三段式（ActorUser / Source "ui"）——
// 强制重建会整库作废，这种动作必须留底（谁在什么时候要求重算）。

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

// 专线预算。全是本地操作，给足余量只为防对端卡住。
const (
	aiVectorReconcileTimeout  = 60 * time.Second  // 对账要问核心要全量 id，稍宽
	aiVectorStatusTimeout     = 8 * time.Second   // 浅查：只做存在性 / 大小
	aiVectorStatusDeepTimeout = 60 * time.Second  // 深查：570MB 逐字节 sha256
	aiVectorPlaceTimeout      = 300 * time.Second // 拷 570MB + 逐文件校验
	aiVectorDownloadTimeout   = 15 * time.Second  // 异步回执，秒回（下载在 AI 后台跑）
	aiVectorDeleteTimeout     = 60 * time.Second  // 删 570MB + 清向量集合
)

// RebuildVectorIndex 触发一轮建索引。
//
// fresh=true 时先做当前项目作用域的强制重置（向量状态 + 本项目的集合登记），
// 再由 AI 清空对应集合重跑；不触碰其他项目或旧全局集合。
func (s *knowledgeServer) RebuildVectorIndex(ctx context.Context,
	req *pb.RebuildVectorIndexRequest) (*pb.RebuildVectorIndexResponse, error) {
	projectID, serr := projectIDFromContext(ctx)
	if serr != nil {
		return &pb.RebuildVectorIndexResponse{Status: ToPB(serr)}, nil
	}
	fresh := req.GetFresh()
	if s.deps.AIBridge == nil || !aiBridgeReady(s.deps) {
		return &pb.RebuildVectorIndexResponse{Status: OK(), Started: false,
			Detail: "AI 进程未接线，无法触发建索引（未重置任何状态）"}, nil
	}
	if fresh {
		if _, err := s.deps.Store.ResetProjectVectorStates(ctx, projectID); err != nil {
			return &pb.RebuildVectorIndexResponse{Status: ToPB(status.As(err))}, nil
		}
	}
	docs, derr := s.deps.Store.ListProjectDocsPendingVector(ctx, projectID)
	if derr != nil {
		return &pb.RebuildVectorIndexResponse{Status: ToPB(status.As(derr))}, nil
	}
	if len(docs) == 0 {
		detail := "当前项目没有待处理的文档，索引已是最新"
		if fresh {
			detail = "当前项目没有需要重建的项目自有文档（系统与平台共享版本由平台维护）"
		}
		return &pb.RebuildVectorIndexResponse{Status: OK(), Started: false, Detail: detail}, nil
	}
	started, detail := s.rebuildScopedDocs(ctx, docs)
	s.auditVectorAdmin(ctx, "knowledge_vector_rebuild_intent",
		storage.KnowledgeVectorCollectionForProject(projectID),
		fmt.Sprintf(`{"fresh":%t,"project_id":%q}`, fresh, projectID))
	return &pb.RebuildVectorIndexResponse{Status: OK(), Started: started, Detail: detail}, nil
}

func (s *knowledgeServer) ReconcileVectorIndex(ctx context.Context,
	_ *pb.ReconcileVectorIndexRequest) (*pb.ReconcileVectorIndexResponse, error) {
	projectID, serr := projectIDFromContext(ctx)
	if serr != nil {
		return &pb.ReconcileVectorIndexResponse{Status: ToPB(serr)}, nil
	}
	removed, detail := s.reconcileProjectVectors(ctx, projectID)
	if removed > 0 || !strings.Contains(detail, "不可用") {
		s.auditVectorAdmin(ctx, "knowledge_vector_reconcile_intent",
			storage.KnowledgeVectorCollectionForProject(projectID),
			fmt.Sprintf(`{"project_id":%q,"removed":%d}`, projectID, removed))
	}
	return &pb.ReconcileVectorIndexResponse{Status: OK(), Removed: removed, Detail: detail}, nil
}

// GetVectorIndexStatus returns strictly scoped index status: only the current
// project's allowed set (current system release + selected platform versions +
// project docs) is counted. Other projects, unselected platform versions and
// global registry totals are never exposed.
func (s *knowledgeServer) GetVectorIndexStatus(ctx context.Context,
	req *pb.GetVectorIndexStatusRequest) (*pb.GetVectorIndexStatusResponse, error) {
	projectID, serr := projectIDFromContext(ctx)
	if serr != nil {
		return &pb.GetVectorIndexStatusResponse{Status: ToPB(serr)}, nil
	}
	out := &pb.GetVectorIndexStatusResponse{Status: OK()}
	docs, derr := s.deps.Store.AllowedKnowledgeDocs(ctx, projectID)
	if derr != nil {
		return &pb.GetVectorIndexStatusResponse{Status: ToPB(status.As(derr))}, nil
	}
	dist := map[string]int64{}
	var chunksDone int64
	collectionSeen := map[string]bool{}
	var allowedCollections []string
	for _, d := range docs {
		dist[d.VectorStatus]++
		if d.VectorStatus == storage.VectorStatusDone {
			chunksDone += d.ChunkCount
		}
		name := storage.KnowledgeVectorCollectionForDoc(d)
		if name != "" && !collectionSeen[name] {
			collectionSeen[name] = true
			allowedCollections = append(allowedCollections, name)
		}
	}
	out.DocsPending = dist[storage.VectorStatusPending]
	out.DocsInProgress = dist[storage.VectorStatusInProgress]
	out.DocsDone = dist[storage.VectorStatusDone]
	out.DocsFailed = dist[storage.VectorStatusFailed]
	for _, n := range dist {
		out.DocsTotal += n
	}
	// Registration is derived ONLY from collections belonging to the allowed
	// set; global/legacy registry rows and other projects are never consulted.
	var regModel string
	var regDim int64
	var regAt string
	registeredCount := 0
	for _, name := range allowedCollections {
		info, ierr := s.deps.Store.GetVectorCollectionInfo(ctx, name)
		if ierr != nil {
			return &pb.GetVectorIndexStatusResponse{Status: ToPB(status.As(ierr))}, nil
		}
		if info == nil {
			continue
		}
		registeredCount++
		if regModel == "" {
			regModel, regDim, regAt = info.EmbedModel, info.EmbedDim, info.UpdatedAt
		}
		if info.UpdatedAt > regAt {
			regAt = info.UpdatedAt
		}
	}
	if registeredCount > 0 {
		out.Registered = true
		out.RegisteredModel = regModel
		out.RegisteredDim = regDim
		out.RegisteredDocs = out.DocsDone
		out.RegisteredChunks = chunksDone
		out.RegisteredAt = regAt
	}
	s.fillLocalVectorState(ctx, req.GetDeep(), out)
	out.Consistent = out.Registered && out.ModelAvailable &&
		out.RegisteredModel == out.LocalModel && out.RegisteredDim == out.LocalDim
	return out, nil
}

// fillLocalVectorState 问 AI 要本机向量子系统的状态（专线 vector.status）：
// 模型能不能用（8~12、19~25）**加上**建索引这一轮跑到哪了（26~30）。
//
// 两块走同一条专线是有意的：它们都是"只有 AI 进程知道"的事实（模型文件与向量库
// 都由 AI 独占），分两条 RPC 只是多一次往返，不会多出任何真相源。
//
// 任何失败都如实说，绝不默认"正常" —— "不知道"与"正常"是两种事实。
func (s *knowledgeServer) fillLocalVectorState(ctx context.Context, deep bool,
	out *pb.GetVectorIndexStatusResponse) {
	const noAI = "AI 进程当前不可用，语义检索未启用（关键词检索与 AI 引用出处照常）"
	if s.deps.AIBridge == nil {
		out.ModelState = "missing"
		out.ModelNote = "AI 进程未接线，语义检索未启用（关键词检索与 AI 引用出处照常）"
		return
	}
	budget := aiVectorStatusTimeout
	if deep {
		budget = aiVectorStatusDeepTimeout
	}
	reqCtx, cancel := context.WithTimeout(ctx, budget)
	defer cancel()
	raw, rerr := s.deps.AIBridge.Request(reqCtx, "vector.status", map[string]any{"deep": deep})
	if rerr != nil {
		out.ModelState = "missing"
		out.ModelNote = noAI
		return
	}
	var st struct {
		Available      bool   `json:"available"`
		State          string `json:"state"`
		ModelID        string `json:"model_id"`
		Dim            int64  `json:"dim"`
		Note           string `json:"note"`
		DownloadFailed bool   `json:"download_failed"`
		Downloading    bool   `json:"downloading"`
		// 下载进度（2026-10-04 所有者裁定「要进度条」）：AI 报的**字节事实**，
		// 核心只透传、不自己算比例（比例是显示层的事，两处各算一份就是两个真相源）。
		// 旧 AI 没这两键 → 保持零值 → 界面退回"只显示正在下载"，不编百分比。
		DownloadDoneBytes  int64 `json:"download_done_bytes"`
		DownloadTotalBytes int64 `json:"download_total_bytes"`
		// 已经多久没有新字节（秒）。界面据此在长时间没进展时直说"没有新进展" ——
		// 进度条停住时，人分不清是"网慢"还是"卡死了"。
		DownloadStalledSeconds int64 `json:"download_stalled_seconds"`
		// 模型的两个"客观事实"（下载告知窗展示"从哪下/装在哪"）。旧 AI 回执没有
		// 这两键时保持零值 —— 界面据此退回模糊说法，不显示空白。
		RepoURL  string `json:"repo_url"`
		ModelDir string `json:"model_dir"`
		// 建索引进度（2026-10-05 所有者裁定「重建索引也要进度条」）：AI 报的
		// **事实**，核心只透传、不自己算比例（比例是显示层的事，两处各算一份就是
		// 两个真相源）。⚠️ 「本轮」不是「全库」—— 增量重建用全库数字会一上来就
		// 快满（42 篇里 39 篇早就好了）。旧 AI 没这几键 → 保持零值 → running=false
		// → 界面整块不显示，**绝不编一个百分比**。
		IndexRunning        bool   `json:"index_running"`
		IndexRunTotal       int64  `json:"index_run_total"`
		IndexRunDone        int64  `json:"index_run_done"`
		IndexStalledSeconds int64  `json:"index_stalled_seconds"`
		IndexCurrentTitle   string `json:"index_current_title"`
	}
	if err := json.Unmarshal(raw, &st); err != nil {
		out.ModelState = "missing"
		out.ModelNote = "模型状态回执解析失败：" + err.Error()
		return
	}
	out.ModelAvailable = st.Available
	out.ModelState = st.State
	out.LocalModel = st.ModelID
	out.LocalDim = st.Dim
	out.ModelNote = st.Note
	out.DownloadFailed = st.DownloadFailed
	out.ModelDownloading = st.Downloading
	out.ModelDownloadDoneBytes = st.DownloadDoneBytes
	out.ModelDownloadTotalBytes = st.DownloadTotalBytes
	out.ModelDownloadStalledSeconds = st.DownloadStalledSeconds
	out.ModelRepoUrl = st.RepoURL
	out.ModelDir = st.ModelDir
	out.IndexRunning = st.IndexRunning
	out.IndexRunTotal = st.IndexRunTotal
	out.IndexRunDone = st.IndexRunDone
	out.IndexStalledSeconds = st.IndexStalledSeconds
	out.IndexCurrentTitle = st.IndexCurrentTitle
}

// PlaceVectorModel 离线手动放置模型：源目录交给 AI（模型目录的独占者）拷贝并
// 走同一套 sha256 安检。核心只转发，不碰文件、不碰校验逻辑。
func (s *knowledgeServer) PlaceVectorModel(ctx context.Context,
	req *pb.PlaceVectorModelRequest) (*pb.PlaceVectorModelResponse, error) {
	src := strings.TrimSpace(req.GetSourceDir())
	if src == "" {
		return &pb.PlaceVectorModelResponse{
			Status: ToPB(status.InvalidArgument("请选择模型文件所在目录"))}, nil
	}
	if s.deps.AIBridge == nil {
		return &pb.PlaceVectorModelResponse{Status: OK(), Ok: false,
			Detail: "AI 进程未接线，无法放置模型"}, nil
	}
	reqCtx, cancel := context.WithTimeout(ctx, aiVectorPlaceTimeout)
	defer cancel()
	raw, rerr := s.deps.AIBridge.Request(reqCtx, "vector.place_model",
		map[string]any{"source_dir": src})
	if rerr != nil {
		return &pb.PlaceVectorModelResponse{Status: OK(), Ok: false,
			Detail: "AI 进程当前不可用，未放置模型：" + rerr.Error()}, nil
	}
	var out struct {
		OK       bool     `json:"ok"`
		Problems []string `json:"problems"`
		Detail   string   `json:"detail"`
	}
	if err := json.Unmarshal(raw, &out); err != nil {
		return &pb.PlaceVectorModelResponse{Status: OK(), Ok: false,
			Detail: "放置回执解析失败：" + err.Error()}, nil
	}
	detail := out.Detail
	if detail == "" {
		if out.OK {
			detail = "模型已就位并通过校验"
		} else {
			detail = "模型校验未通过"
		}
	}
	if out.OK {
		s.auditVectorAdmin(ctx, "knowledge_vector_model_placed_intent",
			"vector_model", fmt.Sprintf(`{"source":%q}`, src))
	}
	return &pb.PlaceVectorModelResponse{Status: OK(), Ok: out.OK,
		Problems: out.Problems, Detail: detail}, nil
}

// DownloadVectorModel 手动下载语义模型（2026-10-04 所有者裁定「改自动为手动」）：
// 启动路径**绝不自动出网**，下载只从弹窗 / 设置页按钮发起。核心只转发
// （vector.download_model），下载线程、sha256 安检、出网台账全在 AI 侧。
// AI 不在时 fail-closed 如实说 —— 下载不是必须成功才算对，"没下载"本身就是
// 一个合法状态（关键词检索与 AI 引用照常，已定口径）。
func (s *knowledgeServer) DownloadVectorModel(ctx context.Context,
	_ *pb.DownloadVectorModelRequest) (*pb.DownloadVectorModelResponse, error) {
	if s.deps.AIBridge == nil {
		return &pb.DownloadVectorModelResponse{Status: OK(), Started: false,
			Detail: "AI 进程未接线，无法下载模型"}, nil
	}
	s.auditVectorAdmin(ctx, "knowledge_vector_download_intent",
		"vector_model", `{}`)

	reqCtx, cancel := context.WithTimeout(ctx, aiVectorDownloadTimeout)
	defer cancel()
	raw, rerr := s.deps.AIBridge.Request(reqCtx, "vector.download_model", map[string]any{})
	if rerr != nil {
		return &pb.DownloadVectorModelResponse{Status: OK(), Started: false,
			Detail: "AI 进程当前不可用，未开始下载：" + rerr.Error()}, nil
	}
	var out struct {
		Started bool   `json:"started"`
		Detail  string `json:"detail"`
	}
	if err := json.Unmarshal(raw, &out); err != nil {
		return &pb.DownloadVectorModelResponse{Status: OK(), Started: false,
			Detail: "下载回执解析失败：" + err.Error()}, nil
	}
	detail := out.Detail
	if detail == "" {
		if out.Started {
			detail = "后台下载已开始（约 570MB，仅此一次；完成后自动开始整理资料）"
		} else {
			detail = "下载未开始"
		}
	}
	return &pb.DownloadVectorModelResponse{Status: OK(), Started: out.Started,
		Detail: detail}, nil
}

// DeleteVectorModel 删除本机语义模型（2026-10-04 所有者拍板「能进也能出」）。
// **破坏性动作**：模型文件 + 向量库内容一并删（界面二次确认 + 审计留底）。
//
// 顺序是本条的关键：**AI 先删**（它拒绝 = 什么都没动），成功后**核心才收尾**
// （平台维护：全部作用域向量状态打回 pending + 清空按作用域登记的集合指纹）
// —— 反过来就是「重置了没人重算」的半截态（RebuildVectorIndex 同款教训）。
// AI 删完、核心收尾失败属可恢复的中间态（界面如实标"不一致"，重下载即闭环），
// 所以 deleted=false 但文件已删时 detail 里要说清"文件已删"这个事实。
//
// 审计在**成功之后**记（与 PlaceVectorModel 同口径）：这条账记的是"真的删了"，
// 不是"想删"。
func (s *knowledgeServer) DeleteVectorModel(ctx context.Context,
	_ *pb.DeleteVectorModelRequest) (*pb.DeleteVectorModelResponse, error) {
	if s.deps.AIBridge == nil {
		return &pb.DeleteVectorModelResponse{Status: OK(), Deleted: false,
			Detail: "AI 进程未接线，无法删除模型（状态未动，不是半截态）"}, nil
	}
	reqCtx, cancel := context.WithTimeout(ctx, aiVectorDeleteTimeout)
	defer cancel()
	raw, rerr := s.deps.AIBridge.Request(reqCtx, "vector.delete_model", map[string]any{})
	if rerr != nil {
		return &pb.DeleteVectorModelResponse{Status: OK(), Deleted: false,
			Detail: "AI 进程当前不可用，未删除：" + rerr.Error()}, nil
	}
	var out struct {
		OK     bool   `json:"ok"`
		Detail string `json:"detail"`
	}
	if err := json.Unmarshal(raw, &out); err != nil {
		return &pb.DeleteVectorModelResponse{Status: OK(), Deleted: false,
			Detail: "删除回执解析失败（什么都没删）：" + err.Error()}, nil
	}
	if !out.OK {
		// AI 侧拒绝（正在下载 / 正在建索引）—— 原话透传，核心什么都不动。
		detail := out.Detail
		if detail == "" {
			detail = "删除未执行"
		}
		return &pb.DeleteVectorModelResponse{Status: OK(), Deleted: false, Detail: detail}, nil
	}
	if _, err := s.deps.Store.ResetAllVectorStatesMaintenance(ctx); err != nil {
		return &pb.DeleteVectorModelResponse{Status: OK(), Deleted: false,
			Detail: "模型文件已删除，但重置文档状态失败：" + err.Error()}, nil
	}
	s.auditVectorAdmin(ctx, "knowledge_vector_delete_intent",
		"vector_model", `{}`)
	detail := out.Detail
	if detail == "" {
		detail = "模型已删除，语义检索退回未启用（关键词检索与 AI 引用出处照常）"
	}
	return &pb.DeleteVectorModelResponse{Status: OK(), Deleted: true, Detail: detail}, nil
}

// auditVectorAdmin 记一条"人在界面上动了索引"的三段式审计（intent → committed）。
// 审计不可用时不拦动作 —— 索引管理不是执行路径，审计降级不该阻断（与知识文档
// 写路径同口径：审计失败另有 audit_degraded 兜底）。
func (s *knowledgeServer) auditVectorAdmin(ctx context.Context, eventType, target, detail string) {
	if s.deps.Audit == nil {
		return
	}
	seq, err := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: eventType, Actor: audit.ActorUser, Source: "ui",
		Target: target, Detail: detail,
	})
	if err != nil {
		return
	}
	_ = s.deps.Audit.Commit(contextWithoutCancel(ctx), seq, target)
}
