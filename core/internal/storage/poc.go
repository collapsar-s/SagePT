package storage

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/projectscope"
	"github.com/sagept/sagept/core/internal/status"
)

// PocRow 对应 pocs 表（migrations/sqlite/0014，逐字段对应设计方案 V6.2 §11）。
//
// ⚠️ **本包不定义"POC 类型"的领域包**：设计 §3.7.3 的目标树里**没有**
// `core/internal/poc`（只有 project / discovery / asset / vulnerability / task / …）。
// 照着树走、**不自己起一个包** —— POC 的类型取值与校验就近放在这里，
// 与"漏洞严重程度"同一做法（`vuln.go` 的 `ValidVulnSeverity`）。
type PocRow struct {
	ID           string
	OwnerKind    string
	ProjectID    string
	Name         string
	Cve          string
	Type         string // nuclei / declarative-http / declarative-tcp
	Definition   string // 声明式定义（YAML）
	TemplatePath string // type=nuclei 时的模板路径（只登记路径，不抄内容）
	ScopePorts   []int  // 声明端口：这条 POC 只对哪些端口有意义
	Severity     string // critical / high / medium / low / info
	Tags         []string
	Sha256       string // 核心算的哈希，不接受客户端传
	CreatedAt    string
	UpdatedAt    string
}

// POC 类型代号。**唯一出处就是这里**（设计 §6.2.5 的三种类型表）。
//
// ⚠️ **没有 `script`（脚本型）**，而且将来也不加 —— 裁定 D-10：
// "允许任意脚本 = 开任意代码执行后门"。要加类型先改设计 §6.2.5 与本表两处。
const (
	PocTypeNuclei          = "nuclei"
	PocTypeDeclarativeHTTP = "declarative-http"
	PocTypeDeclarativeTCP  = "declarative-tcp"
)

var pocTypes = map[string]bool{
	PocTypeNuclei:          true,
	PocTypeDeclarativeHTTP: true,
	PocTypeDeclarativeTCP:  true,
}

// ValidPocType 供服务层在入口处校验（单点强制，界面传什么不算数）。
func ValidPocType(code string) bool { return pocTypes[code] }

// PocTypes 列出全部合法类型（供界面下拉与静态断言用，顺序固定）。
func PocTypes() []string {
	return []string{PocTypeNuclei, PocTypeDeclarativeHTTP, PocTypeDeclarativeTCP}
}

// PocHash 算一条 POC 的模板哈希（设计 §11「POC 库」风险表的护栏之一）。
//
// 规则：**声明式 POC 哈希它的 definition；nuclei 哈希它的模板文件内容**。
//
// ⚠️ **哈希由核心算，绝不接受客户端传** —— 客户端自报哈希等于没校验。
// 所以 `InstallPocRequest` 里**没有** `sha256` 字段（结构上不可能传进来）。
//
// 两者都空时返回错误：一条既没有定义、也没有模板的 POC 无从校验，不该进库。
func PocHash(definition, templatePath string) (string, *status.Error) {
	if def := strings.TrimSpace(definition); def != "" {
		sum := sha256.Sum256([]byte(def))
		return hex.EncodeToString(sum[:]), nil
	}
	path := strings.TrimSpace(templatePath)
	if path == "" {
		return "", status.InvalidArgument("必须给「声明式定义」或「模板路径」之一 —— 没有内容就无从计算模板哈希")
	}
	content, err := os.ReadFile(path) //nolint:gosec // 路径由使用者显式登记，且只读取算哈希
	if err != nil {
		return "", status.InvalidArgument("读不到模板文件「%s」：%v", path, err)
	}
	sum := sha256.Sum256(content)
	return hex.EncodeToString(sum[:]), nil
}

// NewPoc 构造一条待登记的 POC。id 与时间戳在这里生成，哈希由调用方算好传进来。
func NewPoc(name, cve, pocType, definition, templatePath string,
	scopePorts []int, severity string, tags []string, hash string) PocRow {
	now := time.Now().UTC().Format(time.RFC3339)
	return PocRow{
		ID:           uuid.NewString(),
		OwnerKind:    "platform",
		Name:         strings.TrimSpace(name),
		Cve:          strings.TrimSpace(cve),
		Type:         pocType,
		Definition:   definition,
		TemplatePath: strings.TrimSpace(templatePath),
		ScopePorts:   scopePorts,
		Severity:     severity,
		Tags:         tags,
		Sha256:       hash,
		CreatedAt:    now,
		UpdatedAt:    now,
	}
}

const pocSelect = `SELECT id, owner_kind, COALESCE(project_id,''),
	name, COALESCE(cve,''), type, COALESCE(definition,''),
	COALESCE(template_path,''), scope_ports, COALESCE(severity,''), tags, sha256,
	created_at, updated_at FROM pocs`

// pocReadScope restricts POC reads to the current project's allowed catalog:
// platform presets plus the same project's copies. Internal/background callers
// (for example the task executor) only see the platform catalog, never other
// projects' rows or quarantined unassigned rows.
func pocReadScope(ctx context.Context) (string, []any, *status.Error) {
	resolved, ok := projectscope.FromContext(ctx)
	if !ok {
		return " AND owner_kind = 'platform'", nil, nil
	}
	switch resolved.Class {
	case projectscope.ClassPlatform:
		return " AND owner_kind = 'platform'", nil, nil
	case projectscope.ClassProject:
		return ` AND (owner_kind = 'platform'
			OR (owner_kind = 'project' AND project_id = ?))`,
			[]any{resolved.ProjectID}, nil
	default:
		return "", nil, status.ProjectScopeRequired("缺少有效 POC 访问作用域")
	}
}

// FindPocBySha256 按模板哈希找一条已登记的 POC（找不到返回 found=false）。
//
// 用途是**判重**：同一份内容不重复入库。两条路都靠它：
//   - **预置规则导入**：重复点「导入预置规则库」要幂等（不产生重复记录）；
//   - **手工登记**：同一份定义登记第二次，要**如实告诉使用者**已经有一条了，
//     而不是静默多出一条 —— "库里两条一模一样、名字不同"是最难排查的一类脏数据。
//
// ⚠️ 哈希是内容哈希：改一个字节就是另一条规则。所以"改过的版本"能正常入库，
//
//	这是有意为之（模板被改过要看得见，见 §11「模板哈希登记」）。
func (s *Store) FindPocBySha256(ctx context.Context, hash string) (PocRow, bool, *status.Error) {
	if strings.TrimSpace(hash) == "" {
		return PocRow{}, false, nil
	}
	scopeCond, scopeArgs, serr := pocReadScope(ctx)
	if serr != nil {
		return PocRow{}, false, serr
	}
	row := s.reader.QueryRowContext(ctx,
		pocSelect+` WHERE sha256 = ?`+scopeCond+` ORDER BY created_at, id LIMIT 1`,
		append([]any{hash}, scopeArgs...)...)
	p, err := scanPoc(row)
	if errors.Is(err, sql.ErrNoRows) {
		return PocRow{}, false, nil
	}
	if err != nil {
		return PocRow{}, false, status.Internal("按模板哈希查 POC 失败: %v", err)
	}
	return p, true, nil
}

// CreatePocTx 在事务里写入 POC（供服务层把业务写入与审计三段式放进同一事务）。
func (s *Store) CreatePocTx(ctx context.Context, tx *sql.Tx, p PocRow) error {
	ownerKind, projectID, serr := catalogOwnership(ctx, p.OwnerKind, p.ProjectID)
	if serr != nil {
		return serr
	}
	p.OwnerKind = ownerKind
	p.ProjectID = projectID
	ports, err := marshalJSONArray(p.ScopePorts, "声明端口")
	if err != nil {
		return err
	}
	tags, err := marshalJSONArray(p.Tags, "标签")
	if err != nil {
		return err
	}
	_, err = tx.ExecContext(ctx, `
		INSERT INTO pocs
		  (id, owner_kind, project_id, name, cve, type, definition, template_path, scope_ports,
		   severity, tags, sha256, created_at, updated_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		p.ID, p.OwnerKind, nullable(p.ProjectID), p.Name, nullable(p.Cve), p.Type,
		nullable(p.Definition),
		nullable(p.TemplatePath), ports, nullable(p.Severity), tags,
		p.Sha256, p.CreatedAt, p.UpdatedAt)
	if err != nil {
		return fmt.Errorf("写入 POC 失败: %w", err)
	}
	return nil
}

// CreatePoc 自己开事务（仅供内部/测试使用）。
func (s *Store) CreatePoc(ctx context.Context, p PocRow) error {
	return s.WithWriteTx(ctx, func(tx *sql.Tx) error { return s.CreatePocTx(ctx, tx, p) })
}

// DeletePocTx 在事务里删掉一条 POC（供服务层把业务写入与审计三段式放进同一事务）。
//
// ⚠️ **是硬删行**，没有任何"保护性锁定" —— 预置规则与自建规则一视同仁
// （需求 REQ-VULN-01 的 F4）。理由与代价见 `proto/core/v1/poc.proto` 的 DeletePoc 段：
// 审计链在独立库里，且删除动作会留**删除前的快照**，所以可追溯性不受影响。
//
// 返回删掉的**行数**：0 表示这条不存在（调用方据此报 NOT_FOUND，而不是"删除成功"）。
func (s *Store) DeletePocTx(ctx context.Context, tx *sql.Tx, id string) (int64, error) {
	scopeCond, scopeArgs, serr := pocReadScope(ctx)
	if serr != nil {
		return 0, serr
	}
	res, err := tx.ExecContext(ctx, `DELETE FROM pocs WHERE id = ?`+scopeCond,
		append([]any{id}, scopeArgs...)...)
	if err != nil {
		return 0, fmt.Errorf("删除 POC 失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return 0, fmt.Errorf("读取删除影响行数失败: %w", err)
	}
	return n, nil
}

// GetPoc 按 id 读取。
func (s *Store) GetPoc(ctx context.Context, id string) (PocRow, *status.Error) {
	scopeCond, scopeArgs, serr := pocReadScope(ctx)
	if serr != nil {
		return PocRow{}, serr
	}
	row := s.reader.QueryRowContext(ctx, pocSelect+` WHERE id = ?`+scopeCond,
		append([]any{id}, scopeArgs...)...)
	p, err := scanPoc(row)
	if errors.Is(err, sql.ErrNoRows) {
		if _, ok := projectscope.FromContext(ctx); ok {
			return PocRow{}, status.ProjectObjectNotFound("当前项目内不存在")
		}
		return PocRow{}, status.NotFound("POC 不存在：%s", id)
	}
	if err != nil {
		return PocRow{}, status.Internal("读取 POC 失败: %v", err)
	}
	return p, nil
}

// ListPocs 列出 POC，可按类型 / 严重程度过滤，keyword 匹配名称 / CVE / 标签。
//
// 排序按创建时间倒序：最新登记的排最前（与漏洞列表同一口径）。
func (s *Store) ListPocs(ctx context.Context, pocType, severity, keyword string, limit, offset int) ([]PocRow, int64, *status.Error) {
	scopeCond, args, serr := pocReadScope(ctx)
	if serr != nil {
		return nil, 0, serr
	}
	cond := "1=1" + scopeCond
	if pocType != "" {
		cond += " AND type = ?"
		args = append(args, pocType)
	}
	if severity != "" {
		cond += " AND severity = ?"
		args = append(args, severity)
	}
	if kw := strings.TrimSpace(keyword); kw != "" {
		like := "%" + kw + "%"
		cond += " AND (name LIKE ? OR COALESCE(cve,'') LIKE ? OR tags LIKE ?)"
		args = append(args, like, like, like)
	}

	var total int64
	if err := s.reader.QueryRowContext(ctx,
		"SELECT COUNT(*) FROM pocs WHERE "+cond, args...).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计 POC 失败: %v", err)
	}

	if limit <= 0 || limit > 200 {
		limit = 50
	}
	rows, err := s.reader.QueryContext(ctx,
		pocSelect+" WHERE "+cond+" ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
		append(args, limit, offset)...)
	if err != nil {
		return nil, 0, status.Internal("查询 POC 失败: %v", err)
	}
	defer rows.Close()

	var out []PocRow
	for rows.Next() {
		p, err := scanPoc(rows)
		if err != nil {
			return nil, 0, status.Internal("解析 POC 行失败: %v", err)
		}
		out = append(out, p)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, status.Internal("遍历 POC 失败: %v", err)
	}
	return out, total, nil
}

// scanPoc 读一行。JSON 数组列（scope_ports / tags）在这里解回切片 ——
// 与 task.go 的端口列同一做法。
func scanPoc(r rowScanner) (PocRow, error) {
	var p PocRow
	var ports, tags string
	if err := r.Scan(&p.ID, &p.OwnerKind, &p.ProjectID, &p.Name, &p.Cve, &p.Type, &p.Definition,
		&p.TemplatePath, &ports, &p.Severity, &tags, &p.Sha256,
		&p.CreatedAt, &p.UpdatedAt); err != nil {
		return PocRow{}, err
	}
	var err error
	if p.ScopePorts, err = unmarshalJSONArray[int](ports, "声明端口"); err != nil {
		return PocRow{}, err
	}
	if p.Tags, err = unmarshalJSONArray[string](tags, "标签"); err != nil {
		return PocRow{}, err
	}
	return p, nil
}

// ---------------------------------------------------------------- 小工具

// marshalJSONArray 把切片序列化成列文本。
//
// ⚠️ 与 `marshalPorts` 的区别：那一个空切片给 NULL（"未指定"与"空"是两件事），
// 而 `pocs.scope_ports` / `tags` 在 DDL 里是 `NOT NULL DEFAULT '[]'` ——
// 所以这里**空切片给 `[]`**，不给 NULL（给了会撞 NOT NULL 约束）。
func marshalJSONArray[T any](items []T, what string) (string, error) {
	if items == nil {
		items = []T{}
	}
	b, err := json.Marshal(items)
	if err != nil {
		return "", status.Internal("%s序列化失败: %v", what, err)
	}
	return string(b), nil
}

func unmarshalJSONArray[T any](s, what string) ([]T, error) {
	if strings.TrimSpace(s) == "" {
		return nil, nil
	}
	var items []T
	if err := json.Unmarshal([]byte(s), &items); err != nil {
		return nil, fmt.Errorf("%s字段不是合法 JSON 数组: %w", what, err)
	}
	return items, nil
}
