// 执行器第一批的存储：扫描结果（scan_results）与执行日志（task_logs）。
//
// 为什么单独一个文件：它们是任务"产出"的读写，与任务状态机（task.go）分工 ——
// 状态机管任务本身的流转，本文件管执行过程与结果留下的证据。
//
// 审计边界：本文件的写入方法都只做 **Tx 内的单步写入**，三段式审计的
// intent / commit 由调用方（executor）编排 —— 与 task.go 的既有分工一致。

package storage

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/status"
)

// ScanResultRow 对应 scan_results 表的一行。
type ScanResultRow struct {
	ID        string
	TaskID    string
	ProjectID string
	Host      string
	Port      int
	State     string // open / closed / filtered
	ScannedAt string // RFC 3339 UTC
}

// TaskLogRow 对应 task_logs 表的一行。
type TaskLogRow struct {
	ID       string
	TaskID   string
	Seq      int
	Line     string
	LoggedAt string // RFC 3339 UTC
}

// InsertScanResultsTx 在事务里写入一批扫描结果（结果按"每次探测尝试"一行，
// closed / filtered 也是证据，不聚合）。
func (s *Store) InsertScanResultsTx(ctx context.Context, tx *sql.Tx, results []ScanResultRow) error {
	if len(results) == 0 {
		return nil
	}
	now := time.Now().UTC().Format(time.RFC3339)
	taskProjects := map[string]string{}
	for _, r := range results {
		projectID, serr := scopeProjectID(ctx, r.ProjectID)
		if serr != nil {
			return serr
		}
		if projectID != "" {
			r.ProjectID = projectID
		}
		if strings.TrimSpace(r.ProjectID) == "" {
			return status.InvalidArgument("扫描结果缺少项目归属")
		}
		taskProject, known := taskProjects[r.TaskID]
		if !known {
			err := tx.QueryRowContext(ctx,
				`SELECT project_id FROM tasks WHERE id = ?`, r.TaskID).Scan(&taskProject)
			if errors.Is(err, sql.ErrNoRows) {
				return status.ProjectObjectNotFound("当前项目内不存在")
			}
			if err != nil {
				return fmt.Errorf("校验扫描结果来源任务失败: %w", err)
			}
			taskProjects[r.TaskID] = taskProject
		}
		if taskProject != r.ProjectID {
			return status.ProjectObjectNotFound("当前项目内不存在")
		}
		id := r.ID
		if id == "" {
			id = uuid.NewString()
		}
		scannedAt := r.ScannedAt
		if scannedAt == "" {
			scannedAt = now
		}
		if _, err := tx.ExecContext(ctx,
			`INSERT INTO scan_results (id, task_id, project_id, host, port, state, scanned_at)
			 VALUES (?, ?, ?, ?, ?, ?, ?)`,
			id, r.TaskID, r.ProjectID, r.Host, r.Port, r.State, scannedAt,
		); err != nil {
			return fmt.Errorf("写入扫描结果失败: %w", err)
		}
	}
	return nil
}

// ListScanResults 读一个任务的全部扫描结果（按端口排序，展示稳定）。
func (s *Store) ListScanResults(ctx context.Context, taskID string) ([]ScanResultRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return nil, serr
	}
	query := `SELECT r.id, r.task_id, r.project_id, r.host, r.port, r.state, r.scanned_at
		 FROM scan_results r
		 JOIN tasks t ON t.id = r.task_id AND t.project_id = r.project_id
		 WHERE r.task_id = ?`
	args := []any{taskID}
	if projectID != "" {
		query += ` AND r.project_id = ?`
		args = append(args, projectID)
	}
	query += ` ORDER BY r.port`
	rows, err := s.reader.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, status.As(fmt.Errorf("读取扫描结果失败: %w", err))
	}
	defer rows.Close()

	out := []ScanResultRow{}
	for rows.Next() {
		var r ScanResultRow
		if err := rows.Scan(&r.ID, &r.TaskID, &r.ProjectID, &r.Host, &r.Port,
			&r.State, &r.ScannedAt); err != nil {
			return nil, status.As(fmt.Errorf("读取扫描结果失败: %w", err))
		}
		out = append(out, r)
	}
	return out, nil
}

// ListTaskResults 返回单个任务的全部探测结果（包括 closed / filtered）。
// 任务详情按页读取它，避免一次展示把全端口扫描的几万行全部搬过 IPC。
func (s *Store) ListTaskResults(
	ctx context.Context, taskID string, limit, offset int,
) ([]ScanResultRow, int64, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return nil, 0, serr
	}
	scopeCond := ""
	scopeArgs := []any{}
	if projectID != "" {
		scopeCond = ` AND r.project_id = ?`
		scopeArgs = append(scopeArgs, projectID)
	}
	var total int64
	if err := s.reader.QueryRowContext(ctx,
		`SELECT COUNT(*) FROM scan_results r
		 JOIN tasks t ON t.id = r.task_id AND t.project_id = r.project_id
		 WHERE r.task_id = ?`+scopeCond,
		append([]any{taskID}, scopeArgs...)...,
	).Scan(&total); err != nil {
		return nil, 0, status.As(fmt.Errorf("统计任务结果失败: %w", err))
	}
	if limit <= 0 || limit > 500 {
		limit = 200
	}
	if offset < 0 {
		offset = 0
	}
	rows, err := s.reader.QueryContext(ctx, `
		SELECT r.id, r.task_id, r.project_id, r.host, r.port, r.state, r.scanned_at
		  FROM scan_results r
		  JOIN tasks t ON t.id = r.task_id AND t.project_id = r.project_id
		 WHERE r.task_id = ?`+scopeCond+`
		 ORDER BY r.port, r.id
		 LIMIT ? OFFSET ?`,
		append(append([]any{taskID}, scopeArgs...), limit, offset)...,
	)
	if err != nil {
		return nil, 0, status.As(fmt.Errorf("读取任务结果失败: %w", err))
	}
	defer rows.Close()

	var out []ScanResultRow
	for rows.Next() {
		var r ScanResultRow
		if err := rows.Scan(
			&r.ID, &r.TaskID, &r.ProjectID, &r.Host, &r.Port,
			&r.State, &r.ScannedAt,
		); err != nil {
			return nil, 0, status.As(fmt.Errorf("解析任务结果失败: %w", err))
		}
		out = append(out, r)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, status.As(fmt.Errorf("遍历任务结果失败: %w", err))
	}
	return out, total, nil
}

// ListOpenScanResults 读一个任务**开放端口**的结果（按端口排序），并返回开放端口总数。
//
// ## 为什么不能直接用 ListScanResults（对外 MCP 批次新增）
//
// 端口扫描把**每一次尝试**都写进 scan_results —— 全端口扫描就是 65535 行，
// 其中绝大多数是 closed / filtered。给外部 AI 返回明细时拉全量有两个问题：
// ① 内存与耗时不划算；② 必然触发 200 条截断，而截断后"还剩多少"要算的是
// **开放端口**还剩多少，不是"总尝试数"还剩多少。
//
// 所以这里只取 `state = 'open'`（= 发现），limit 由调用方定，另回一个总数
// 让上层能如实说"共 N 条，只给了前 M 条"。
func (s *Store) ListOpenScanResults(ctx context.Context, taskID string, limit int) ([]ScanResultRow, int64, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return nil, 0, serr
	}
	scopeCond := ""
	scopeArgs := []any{}
	if projectID != "" {
		scopeCond = ` AND r.project_id = ?`
		scopeArgs = append(scopeArgs, projectID)
	}
	var total int64
	if err := s.reader.QueryRowContext(ctx,
		`SELECT COUNT(*) FROM scan_results r
		 JOIN tasks t ON t.id = r.task_id AND t.project_id = r.project_id
		 WHERE r.task_id = ? AND r.state = 'open'`+scopeCond,
		append([]any{taskID}, scopeArgs...)...).Scan(&total); err != nil {
		return nil, 0, status.As(fmt.Errorf("统计开放端口失败: %w", err))
	}
	if limit <= 0 {
		limit = 200
	}
	rows, err := s.reader.QueryContext(ctx,
		`SELECT r.id, r.task_id, r.project_id, r.host, r.port, r.state, r.scanned_at
		 FROM scan_results r
		 JOIN tasks t ON t.id = r.task_id AND t.project_id = r.project_id
		 WHERE r.task_id = ? AND r.state = 'open'`+scopeCond+`
		 ORDER BY r.port LIMIT ?`,
		append(append([]any{taskID}, scopeArgs...), limit)...)
	if err != nil {
		return nil, 0, status.As(fmt.Errorf("读取开放端口失败: %w", err))
	}
	defer rows.Close()

	out := []ScanResultRow{}
	for rows.Next() {
		var r ScanResultRow
		if err := rows.Scan(&r.ID, &r.TaskID, &r.ProjectID, &r.Host, &r.Port,
			&r.State, &r.ScannedAt); err != nil {
			return nil, 0, status.As(fmt.Errorf("读取开放端口失败: %w", err))
		}
		out = append(out, r)
	}
	return out, total, nil
}

// ScanFindingRow 是发现结果页的一行：open 结果 + JOIN 带出的来源目标与入库资产。
type ScanFindingRow struct {
	ScanResultRow
	Target  string // 来源任务的目标
	AssetID string // 入库资产编号；空 = 未入库（LEFT JOIN 没对上）
}

// ListScanFindings 返回发现结果：state='open' 的探测产出，最新发现在前。
//
// 为什么只列 open：发现结果 = "扫到了东西"；closed / filtered 是
// "扫过但没发现"的证据，属任务详情页的输出（ListScanResults / GetTaskOutput）。
// 入库状态由 LEFT JOIN assets 推导 —— 自动入库（P0-1 定案）下 open 结果
// 必有资产；对不上时 AssetID 为空，由界面如实显示，不在这里硬造一个状态。
func (s *Store) ListScanFindings(ctx context.Context, projectID, taskID string, limit, offset int) ([]ScanFindingRow, int64, *status.Error) {
	projectID, serr := scopeProjectID(ctx, projectID)
	if serr != nil {
		return nil, 0, serr
	}
	if taskID != "" && projectID != "" {
		task, gerr := s.GetTask(ctx, taskID)
		if gerr != nil || task.ProjectID != projectID {
			return nil, 0, status.ProjectObjectNotFound("当前项目内不存在")
		}
	}
	where := []string{"r.state = 'open'"}
	args := []any{}
	if projectID != "" {
		where = append(where, "r.project_id = ?")
		args = append(args, projectID)
	}
	if taskID != "" {
		where = append(where, "r.task_id = ?")
		args = append(args, taskID)
	}
	cond := strings.Join(where, " AND ")

	var total int64
	if err := s.reader.QueryRowContext(ctx,
		"SELECT COUNT(*) FROM scan_results r WHERE "+cond, args...).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计发现结果失败: %v", err)
	}

	if limit <= 0 || limit > 200 {
		limit = 50
	}
	rows, err := s.reader.QueryContext(ctx,
		`SELECT r.id, r.task_id, r.project_id, r.host, r.port, r.state, r.scanned_at,
		        t.target, COALESCE(a.id, '')
		 FROM scan_results r
		 JOIN tasks t ON t.id = r.task_id AND t.project_id = r.project_id
		 LEFT JOIN assets a ON a.project_id = r.project_id AND a.host = r.host AND a.port = r.port
		 WHERE `+cond+` ORDER BY r.scanned_at DESC LIMIT ? OFFSET ?`,
		append(args, limit, offset)...)
	if err != nil {
		return nil, 0, status.Internal("查询发现结果失败: %v", err)
	}
	defer rows.Close()

	out := []ScanFindingRow{}
	for rows.Next() {
		var f ScanFindingRow
		if err := rows.Scan(&f.ID, &f.TaskID, &f.ProjectID, &f.Host, &f.Port,
			&f.State, &f.ScannedAt, &f.Target, &f.AssetID); err != nil {
			return nil, 0, status.Internal("解析发现结果行失败: %v", err)
		}
		out = append(out, f)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, status.Internal("遍历发现结果失败: %v", err)
	}
	return out, total, nil
}

// AppendTaskLogsTx 在事务里追加执行日志（seq 由调用方维护，从 1 递增）。
func (s *Store) AppendTaskLogsTx(ctx context.Context, tx *sql.Tx, taskID string, seqStart int, lines []string) error {
	if len(lines) == 0 {
		return nil
	}
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return serr
	}
	if projectID != "" {
		if _, serr := s.GetTaskTx(ctx, tx, taskID); serr != nil {
			return serr
		}
	}
	now := time.Now().UTC().Format(time.RFC3339)
	for i, line := range lines {
		if _, err := tx.ExecContext(ctx,
			`INSERT INTO task_logs (id, task_id, seq, line, logged_at)
			 VALUES (?, ?, ?, ?, ?)`,
			uuid.NewString(), taskID, seqStart+i, line, now,
		); err != nil {
			return fmt.Errorf("写入执行日志失败: %w", err)
		}
	}
	return nil
}

// ListTaskLogs 读一个任务的全部执行日志（按 seq 保序）。
func (s *Store) ListTaskLogs(ctx context.Context, taskID string) ([]TaskLogRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return nil, serr
	}
	query := `SELECT l.id, l.task_id, l.seq, l.line, l.logged_at
		FROM task_logs l JOIN tasks t ON t.id = l.task_id
		WHERE l.task_id = ?`
	args := []any{taskID}
	if projectID != "" {
		query += ` AND t.project_id = ?`
		args = append(args, projectID)
	}
	query += ` ORDER BY l.seq`
	rows, err := s.reader.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, status.As(fmt.Errorf("读取执行日志失败: %w", err))
	}
	defer rows.Close()

	out := []TaskLogRow{}
	for rows.Next() {
		var r TaskLogRow
		if err := rows.Scan(&r.ID, &r.TaskID, &r.Seq, &r.Line, &r.LoggedAt); err != nil {
			return nil, status.As(fmt.Errorf("读取执行日志失败: %w", err))
		}
		out = append(out, r)
	}
	return out, nil
}

// ListTaskLogsAfter 读**指定 seq 之后**的日志（★ 2026-10-26「实时输出」批）。
//
// 为什么需要增量读：任务在执行期间会持续落库（端口扫描一次全量约 100 行，
// 外挂工具可能几千行）。界面跟随如果每次都全量重取，跑全端口扫描时
// 每 1.5 秒都要搬几 MB —— 增量只搬新来的那几行。
//
// `limit <= 0` = 不限制（跟随时一次只会有几十行）；上层若要分页可给上限。
func (s *Store) ListTaskLogsAfter(ctx context.Context, taskID string, afterSeq, limit int) (
	[]TaskLogRow, *status.Error,
) {
	if limit <= 0 {
		limit = -1 // SQLite: 负数 = 不限制
	}
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return nil, serr
	}
	query := `SELECT l.id, l.task_id, l.seq, l.line, l.logged_at
		FROM task_logs l JOIN tasks t ON t.id = l.task_id
		WHERE l.task_id = ? AND l.seq > ?`
	args := []any{taskID, afterSeq}
	if projectID != "" {
		query += ` AND t.project_id = ?`
		args = append(args, projectID)
	}
	query += ` ORDER BY l.seq LIMIT ?`
	args = append(args, limit)
	rows, err := s.reader.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, status.As(fmt.Errorf("读取执行日志失败: %w", err))
	}
	defer rows.Close()

	out := []TaskLogRow{}
	for rows.Next() {
		var r TaskLogRow
		if err := rows.Scan(&r.ID, &r.TaskID, &r.Seq, &r.Line, &r.LoggedAt); err != nil {
			return nil, status.As(fmt.Errorf("读取执行日志失败: %w", err))
		}
		out = append(out, r)
	}
	return out, nil
}

// UpdateTaskProgressTx 在事务里更新任务进度（0-100，仅运行中的任务）。
// WHERE 带 status='running'：执行器若与取消/暂停竞争，写不进去就算了 ——
// 状态以状态机裁决为准，进度不抢。
func (s *Store) UpdateTaskProgressTx(ctx context.Context, tx *sql.Tx, id string, progress int) error {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return serr
	}
	if projectID != "" {
		if _, serr := s.GetTaskTx(ctx, tx, id); serr != nil {
			return serr
		}
	}
	query := `UPDATE tasks SET progress = ? WHERE id = ? AND status = 'running'`
	args := []any{progress, id}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	res, err := tx.ExecContext(ctx,
		query, args...)
	if err != nil {
		return fmt.Errorf("更新任务进度失败: %w", err)
	}
	if n, err := res.RowsAffected(); err == nil && n == 0 {
		return status.Conflict("任务 %s 已不在运行中，进度未更新", id)
	}
	return nil
}

// FinalizeTaskTx 运行收尾：状态 + 进度 + 结果摘要一次写成（原子）。
// 只有还在 running 的任务会被收尾（WHERE status='running'）——
// 若已被取消/暂停抢先改变状态，这里返回 false，执行器的收尾让位。
//
// payload 是兼容旧调用点的变参：第 1 项是通用 result_json，第 2 项是
// 结构化 error JSON。给出非空值才覆盖原列，空串表示本次不写。
func (s *Store) FinalizeTaskTx(ctx context.Context, tx *sql.Tx, id, to string,
	progress int, summary string, payload ...string) (bool, error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return false, serr
	}
	if projectID != "" {
		if _, serr := s.GetTaskTx(ctx, tx, id); serr != nil {
			return false, serr
		}
	}
	now := time.Now().UTC().Format(time.RFC3339)
	var resultAny, errorAny any
	if len(payload) > 0 && payload[0] != "" {
		resultAny = payload[0]
	}
	if len(payload) > 1 && payload[1] != "" {
		errorAny = payload[1]
	}
	var fromStatus string
	statusQuery := `SELECT status FROM tasks WHERE id = ?`
	statusArgs := []any{id}
	if projectID != "" {
		statusQuery += ` AND project_id = ?`
		statusArgs = append(statusArgs, projectID)
	}
	if err := tx.QueryRowContext(ctx, statusQuery, statusArgs...).Scan(&fromStatus); err != nil {
		if err == sql.ErrNoRows {
			return false, nil
		}
		return false, fmt.Errorf("确认任务收尾前状态失败: %w", err)
	}
	if fromStatus != "running" && fromStatus != "finalizing" {
		return false, nil
	}
	updateQuery := `UPDATE tasks SET status = ?, progress = ?, result_summary = ?,
		 result_json = COALESCE(?, result_json),
		 error = COALESCE(?, error),
		 finished_at = COALESCE(finished_at, ?)
		 WHERE id = ? AND status = ?`
	updateArgs := []any{to, progress, summary, resultAny, errorAny, now, id, fromStatus}
	if projectID != "" {
		updateQuery += ` AND project_id = ?`
		updateArgs = append(updateArgs, projectID)
	}
	res, err := tx.ExecContext(ctx, updateQuery, updateArgs...)
	if err != nil {
		return false, fmt.Errorf("收尾任务失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return false, fmt.Errorf("确认任务收尾失败: %w", err)
	}
	if n > 0 {
		if err := AppendTaskTransitionTx(ctx, tx, id, fromStatus, to, "finalized"); err != nil {
			return false, fmt.Errorf("记录任务收尾变化失败: %w", err)
		}
	}
	return n > 0, nil
}
