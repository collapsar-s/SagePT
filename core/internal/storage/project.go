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

// Project 对应 projects 表（设计方案 §7.3.1，逐字段对应）。
type Project struct {
	ID          string
	Name        string
	Description string
	Status      string // preparing/active/paused/completed/archived
	RoELevel    string // lenient/standard/strict
	OwnerID     string
	CreatedAt   string // RFC 3339 UTC
	UpdatedAt   string
}

// 项目状态与 RoE 档位的合法取值（与设计方案 §7.3.1 注释一致）
var (
	ValidProjectStatus = []string{"preparing", "active", "paused", "completed", "archived"}
	ValidRoELevels     = []string{"lenient", "standard", "strict"}
)

func contains(list []string, v string) bool {
	for _, s := range list {
		if s == v {
			return true
		}
	}
	return false
}

// NewProject 构造一个待写入的项目，并做取值校验。
func NewProject(name, description, roeLevel string) (Project, *status.Error) {
	name = strings.TrimSpace(name)
	if name == "" {
		return Project{}, status.InvalidArgument("项目名称不能为空")
	}
	if roeLevel == "" {
		roeLevel = "standard" // 设计方案 §7.3.1 的默认值
	}
	if !contains(ValidRoELevels, roeLevel) {
		return Project{}, status.InvalidArgument("RoE 档位不合法：%s（可选 %s）",
			roeLevel, strings.Join(ValidRoELevels, " / "))
	}
	now := time.Now().UTC().Format(time.RFC3339)
	return Project{
		ID:          uuid.NewString(),
		Name:        name,
		Description: description,
		Status:      "active",
		RoELevel:    roeLevel,
		CreatedAt:   now,
		UpdatedAt:   now,
	}, nil
}

// CreateProjectTx 在调用方给定的事务里写入项目。
//
// 为什么要求调用方给事务：项目创建必须走审计三段式
// （预写 intent → 业务写入 → 更新 committed，§5.4.4）。
// 业务写入和 intent 是跨库的，不可能共用一个事务，但**业务写入自己必须是一个事务**，
// 否则「预写成功、写了一半」会让自愈逻辑无法判断到底成没成。
func (s *Store) CreateProjectTx(ctx context.Context, tx *sql.Tx, p Project) error {
	_, err := tx.ExecContext(ctx, `
		INSERT INTO projects (id, name, description, status, roe_level, owner_id, created_at, updated_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
		p.ID, p.Name, p.Description, p.Status, p.RoELevel,
		nullable(p.OwnerID), p.CreatedAt, p.UpdatedAt)
	if err != nil {
		if isUniqueViolation(err) {
			return status.AlreadyExists("项目已存在：%s", p.Name)
		}
		return fmt.Errorf("写入项目失败: %w", err)
	}
	return nil
}

// CreateProject 自己开事务写入（不在审计保护下，仅供内部/测试使用）。
// 对外接口一律走 CreateProjectTx + 三段式。
func (s *Store) CreateProject(ctx context.Context, p Project) error {
	return s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.CreateProjectTx(ctx, tx, p)
	})
}

// GetProject 按 id 读取项目。
func (s *Store) GetProject(ctx context.Context, id string) (Project, *status.Error) {
	row := s.reader.QueryRowContext(ctx, `
		SELECT id, name, COALESCE(description,''), status, roe_level,
		       COALESCE(owner_id,''), created_at, updated_at
		FROM projects WHERE id = ?`, id)
	p, err := scanProject(row)
	if errors.Is(err, sql.ErrNoRows) {
		return Project{}, status.NotFound("项目不存在：%s", id)
	}
	if err != nil {
		return Project{}, status.Internal("读取项目失败: %v", err)
	}
	return p, nil
}

// ProjectFilter 是 ListProjects 的查询条件。
//
// 界面上的搜索与筛选是"真过滤"，不是装饰 —— `DataProvider.projects(keyword, status, risk, sort)`
// 那组参数接入后就是这里的条件，签名不变（见根 README §七）。
type ProjectFilter struct {
	Keyword string
	Status  string
	Sort    string // 空 = updated_at desc
	Limit   int
	Offset  int
}

// ListProjects 返回符合条件的项目与总数。
func (s *Store) ListProjects(ctx context.Context, f ProjectFilter) ([]Project, int64, *status.Error) {
	where := []string{"1=1"}
	args := []any{}

	if kw := strings.TrimSpace(f.Keyword); kw != "" {
		where = append(where, "(name LIKE ? OR COALESCE(description,'') LIKE ?)")
		like := "%" + kw + "%"
		args = append(args, like, like)
	}
	if f.Status != "" {
		if !contains(ValidProjectStatus, f.Status) {
			return nil, 0, status.InvalidArgument("项目状态不合法：%s", f.Status)
		}
		where = append(where, "status = ?")
		args = append(args, f.Status)
	}
	cond := strings.Join(where, " AND ")

	order := "updated_at DESC"
	switch f.Sort {
	case "", "updated_at_desc":
	case "updated_at_asc":
		order = "updated_at ASC"
	case "created_at_desc":
		order = "created_at DESC"
	case "created_at_asc":
		order = "created_at ASC"
	case "name_asc":
		order = "name ASC"
	default:
		return nil, 0, status.InvalidArgument("排序方式不支持：%s", f.Sort)
	}

	var total int64
	if err := s.reader.QueryRowContext(ctx,
		"SELECT COUNT(*) FROM projects WHERE "+cond, args...).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计项目数失败: %v", err)
	}

	limit := f.Limit
	if limit <= 0 || limit > 200 {
		limit = 50
	}
	q := "SELECT id, name, COALESCE(description,''), status, roe_level, " +
		"COALESCE(owner_id,''), created_at, updated_at FROM projects WHERE " + cond +
		" ORDER BY " + order + " LIMIT ? OFFSET ?"
	rows, err := s.reader.QueryContext(ctx, q, append(args, limit, f.Offset)...)
	if err != nil {
		return nil, 0, status.Internal("查询项目列表失败: %v", err)
	}
	defer rows.Close()

	var out []Project
	for rows.Next() {
		p, err := scanProject(rows)
		if err != nil {
			return nil, 0, status.Internal("解析项目行失败: %v", err)
		}
		out = append(out, p)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, status.Internal("遍历项目列表失败: %v", err)
	}
	return out, total, nil
}

// UpdateProjectTx 在事务里更新项目。只更新非空字段。
func (s *Store) UpdateProjectTx(ctx context.Context, tx *sql.Tx, id string, patch Project) error {
	sets := []string{}
	args := []any{}
	if patch.Name != "" {
		sets = append(sets, "name = ?")
		args = append(args, patch.Name)
	}
	if patch.Description != "" {
		sets = append(sets, "description = ?")
		args = append(args, patch.Description)
	}
	if patch.Status != "" {
		if !contains(ValidProjectStatus, patch.Status) {
			return status.InvalidArgument("项目状态不合法：%s", patch.Status)
		}
		sets = append(sets, "status = ?")
		args = append(args, patch.Status)
	}
	if patch.RoELevel != "" {
		if !contains(ValidRoELevels, patch.RoELevel) {
			return status.InvalidArgument("RoE 档位不合法：%s", patch.RoELevel)
		}
		sets = append(sets, "roe_level = ?")
		args = append(args, patch.RoELevel)
	}
	if len(sets) == 0 {
		return status.InvalidArgument("没有任何要更新的字段")
	}
	sets = append(sets, "updated_at = ?")
	args = append(args, time.Now().UTC().Format(time.RFC3339))
	args = append(args, id)

	res, err := tx.ExecContext(ctx,
		"UPDATE projects SET "+strings.Join(sets, ", ")+" WHERE id = ?", args...)
	if err != nil {
		return fmt.Errorf("更新项目失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("确认更新结果失败: %w", err)
	}
	if n == 0 {
		return status.NotFound("项目不存在：%s", id)
	}
	return nil
}

// ------------------------------------------------------------------ 内部

type rowScanner interface {
	Scan(dest ...any) error
}

func scanProject(r rowScanner) (Project, error) {
	var p Project
	err := r.Scan(&p.ID, &p.Name, &p.Description, &p.Status, &p.RoELevel,
		&p.OwnerID, &p.CreatedAt, &p.UpdatedAt)
	return p, err
}

func nullable(s string) any {
	if s == "" {
		return nil
	}
	return s
}

func isUniqueViolation(err error) bool {
	// 不依赖驱动的具体错误类型，按消息判断 —— 换驱动时不用改这里。
	return err != nil && strings.Contains(strings.ToUpper(err.Error()), "UNIQUE")
}
