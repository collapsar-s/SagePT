// Package migrate 是唯一的迁移执行器。
//
// 为什么不放在 storage 里：本项目有**两个库**（业务库 sagept.db 与审计库 audit.db），
// 它们各有各的迁移文件。迁移逻辑放哪一边都会让另一边反向依赖它 ——
// 所以单独成包，两边都用。
//
// 铁律（设计方案 §7.1）：
//   - `migrations/` 是唯一迁移源，任何地方不得另写一份建表语句
//   - **迁移只允许 Go Core 执行**；界面层与智能层不得执行迁移、不得直连数据库
package migrate

import (
	"context"
	"database/sql"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

// SchemaTableName 是迁移台账表名（由下方 schemaTable 建立、Run 读写）。
// 导出给"按表名清理整库"的调用方点名豁免用：台账一旦被清，重启即从
// 0001 重放，而表都还在，CREATE TABLE 当场撞 "already exists"，核心起不来。
const SchemaTableName = "schema_migrations"

var schemaTable = `CREATE TABLE IF NOT EXISTS ` + SchemaTableName + ` (
  version    TEXT PRIMARY KEY,
  applied_at TEXT NOT NULL
);`

// Filter 决定某个迁移文件属于哪个库。nil = 全部文件。
//
// 为什么需要按库过滤：`migrations/sqlite/` 下同时放着业务库与审计库的建表语句
// （见该目录 README 的对照表）。如果不区分，业务库会被建上 audit_log、
// 审计库会被建上 projects —— 两边的表清单都对不上设计，且很难被发现
// （库能打开、程序能跑，只是多了一堆没人用的表）。
type Filter func(name string) bool

// ForSuffix 生成一个"只接受某个后缀"的过滤器。
// 约定：`*_business.sql` 属业务库，`*_audit.sql` 属审计库。
func ForSuffix(suffix string) Filter {
	return func(name string) bool { return strings.HasSuffix(name, suffix) }
}

// Run 按文件名升序执行 dir 下所有通过 filter 的 *.sql，跳过已执行过的，
// 返回本次新执行的文件名。
//
// 幂等：已执行的记在 schema_migrations 里，重启不会重复建表。
// **已执行的文件不允许再改内容**（要改就新增一个文件）——
// 本函数刻意不做内容指纹校验：那是"改历史"，按约定禁止，而不是靠工具兜底。
func Run(ctx context.Context, db *sql.DB, dir string, filter Filter) ([]string, error) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil, fmt.Errorf("读取迁移目录 %s 失败: %w", dir, err)
	}

	names := make([]string, 0, len(entries))
	for _, e := range entries {
		if e.IsDir() || !strings.HasSuffix(e.Name(), ".sql") {
			continue
		}
		if filter != nil && !filter(e.Name()) {
			continue
		}
		names = append(names, e.Name())
	}
	if len(names) == 0 {
		return nil, fmt.Errorf("迁移目录 %s 里没有匹配的迁移文件（过滤器是否写错？）", dir)
	}
	sort.Strings(names)

	if _, err := db.ExecContext(ctx, schemaTable); err != nil {
		return nil, fmt.Errorf("建 schema_migrations 失败: %w", err)
	}

	applied := map[string]bool{}
	rows, err := db.QueryContext(ctx, `SELECT version FROM `+SchemaTableName)
	if err != nil {
		return nil, fmt.Errorf("读取已执行迁移失败: %w", err)
	}
	for rows.Next() {
		var v string
		if err := rows.Scan(&v); err != nil {
			rows.Close()
			return nil, err
		}
		applied[v] = true
	}
	rows.Close()
	if err := rows.Err(); err != nil {
		return nil, err
	}

	var done []string
	for _, name := range names {
		if applied[name] {
			continue
		}
		raw, err := os.ReadFile(filepath.Join(dir, name))
		if err != nil {
			return done, fmt.Errorf("读取 %s 失败: %w", name, err)
		}
		stmts, err := SplitStatements(string(raw))
		if err != nil {
			return done, fmt.Errorf("解析 %s 失败: %w", name, err)
		}
		if strings.Contains(string(raw), "-- sagept:foreign_keys_off") {
			if err := applyRebuildMigration(ctx, db, name, stmts); err != nil {
				return done, err
			}
			done = append(done, name)
			continue
		}

		// SQLite 的 DDL 支持事务，所以"整份文件 + 登记"放在一个事务里 ——
		// 中途失败不会留下"建了一半又没有登记"的状态。
		tx, err := db.BeginTx(ctx, nil)
		if err != nil {
			return done, fmt.Errorf("开启迁移事务失败: %w", err)
		}
		if err := applyAll(ctx, tx, stmts, name); err != nil {
			_ = tx.Rollback()
			return done, err
		}
		if _, err := tx.ExecContext(ctx,
			`INSERT INTO `+SchemaTableName+`(version, applied_at) VALUES(?, ?)`,
			name, time.Now().UTC().Format(time.RFC3339)); err != nil {
			_ = tx.Rollback()
			return done, fmt.Errorf("登记迁移 %s 失败: %w", name, err)
		}
		if err := tx.Commit(); err != nil {
			return done, fmt.Errorf("提交迁移 %s 失败: %w", name, err)
		}
		done = append(done, name)
	}
	return done, nil
}

// applyRebuildMigration runs a table-rebuild migration on one dedicated
// connection. SQLite requires foreign_keys to be changed outside a transaction;
// the rebuild and schema_migrations record still commit atomically, and
// foreign_key_check must pass before commit.
func applyRebuildMigration(
	ctx context.Context, db *sql.DB, name string, stmts []string,
) error {
	conn, err := db.Conn(ctx)
	if err != nil {
		return fmt.Errorf("获取重建迁移连接失败: %w", err)
	}
	defer conn.Close()
	if _, err := conn.ExecContext(ctx, `PRAGMA foreign_keys = OFF`); err != nil {
		return fmt.Errorf("关闭外键检查失败: %w", err)
	}
	defer func() {
		_, _ = conn.ExecContext(context.Background(), `PRAGMA foreign_keys = ON`)
	}()

	tx, err := conn.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("开启重建迁移事务失败: %w", err)
	}
	if err := applyAll(ctx, tx, stmts, name); err != nil {
		_ = tx.Rollback()
		return err
	}
	if err := verifyForeignKeys(ctx, tx); err != nil {
		_ = tx.Rollback()
		return fmt.Errorf("重建迁移 %s 外键校验失败: %w", name, err)
	}
	if _, err := tx.ExecContext(ctx,
		`INSERT INTO `+SchemaTableName+`(version, applied_at) VALUES(?, ?)`,
		name, time.Now().UTC().Format(time.RFC3339)); err != nil {
		_ = tx.Rollback()
		return fmt.Errorf("登记迁移 %s 失败: %w", name, err)
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("提交重建迁移 %s 失败: %w", name, err)
	}
	return nil
}

func verifyForeignKeys(ctx context.Context, tx *sql.Tx) error {
	rows, err := tx.QueryContext(ctx, `PRAGMA foreign_key_check`)
	if err != nil {
		return err
	}
	defer rows.Close()
	for rows.Next() {
		var table string
		var rowID sql.NullInt64
		var parent string
		var fkID int64
		if err := rows.Scan(&table, &rowID, &parent, &fkID); err != nil {
			return err
		}
		return fmt.Errorf("%s 行 %v 引用 %s 的外键 %d 无效", table, rowID, parent, fkID)
	}
	return rows.Err()
}

func applyAll(ctx context.Context, tx *sql.Tx, stmts []string, name string) error {
	for i, stmt := range stmts {
		if _, err := tx.ExecContext(ctx, stmt); err != nil {
			return fmt.Errorf("%s 第 %d 条语句失败: %w", name, i+1, err)
		}
	}
	return nil
}

// SplitStatements 把一份 SQL 文件切成可逐条执行的语句。
//
// 为什么不用 strings.Split(";")：§12.6 的 G9 要求补 FTS5 触发器，
// 而触发器体里含 `BEGIN ... END;`，天真的按分号切会把触发器切碎。
// 所以这里显式照顾 BEGIN...END 块 —— 现在用不上，但不预埋这个坑。
func SplitStatements(src string) ([]string, error) {
	var (
		out     []string
		cur     strings.Builder
		depth   int
		inStr   bool
		inIdent bool
	)
	runes := []rune(src)
	for i := 0; i < len(runes); i++ {
		c := runes[i]

		// -- 行注释：丢弃到行尾（保留换行，方便定位）
		if !inStr && !inIdent && c == '-' && i+1 < len(runes) && runes[i+1] == '-' {
			for i < len(runes) && runes[i] != '\n' {
				i++
			}
			cur.WriteRune('\n')
			continue
		}

		switch {
		case c == '\'' && !inIdent:
			if inStr && i+1 < len(runes) && runes[i+1] == '\'' {
				cur.WriteString("''")
				i++
				continue
			}
			inStr = !inStr
		case c == '"' && !inStr:
			inIdent = !inIdent
		case !inStr && !inIdent:
			if isKeywordAt(runes, i, "BEGIN") {
				depth++
			} else if isKeywordAt(runes, i, "END") {
				if depth > 0 {
					depth--
				}
			}
			if c == ';' && depth == 0 {
				if s := strings.TrimSpace(cur.String()); s != "" {
					out = append(out, s)
				}
				cur.Reset()
				continue
			}
		}
		cur.WriteRune(c)
	}
	if s := strings.TrimSpace(cur.String()); s != "" {
		out = append(out, s)
	}
	return out, nil
}

func isKeywordAt(runes []rune, i int, word string) bool {
	w := []rune(word)
	if i+len(w) > len(runes) {
		return false
	}
	for k, r := range w {
		if r != runes[i+k] {
			return false
		}
	}
	prevBoundary := i == 0 || !isIdentChar(runes[i-1])
	next := i + len(w)
	nextBoundary := next >= len(runes) || !isIdentChar(runes[next])
	return prevBoundary && nextBoundary
}

func isIdentChar(r rune) bool {
	return r == '_' || (r >= '0' && r <= '9') || (r >= 'a' && r <= 'z') || (r >= 'A' && r <= 'Z')
}
