package storage

import (
	"context"
	"database/sql"
	"fmt"
	"path/filepath"
	"sync"
	"testing"
	"time"
)

// testMigrationsDir 指向仓库里唯一的迁移源（core/internal/storage → 仓库根）。
const testMigrationsDir = "../../../migrations/sqlite"

func openTestStore(t *testing.T) *Store {
	t.Helper()
	s, err := Open(filepath.Join(t.TempDir(), "sagept.db"), Options{})
	if err != nil {
		t.Fatalf("打开业务库失败: %v", err)
	}
	t.Cleanup(func() { _ = s.Close() })
	if _, err := Migrate(context.Background(), s, testMigrationsDir); err != nil {
		t.Fatalf("迁移失败: %v", err)
	}
	return s
}

func mustProject(t *testing.T, s *Store, name string) Project {
	t.Helper()
	p, err := NewProject(name, "说明", "standard")
	if err != nil {
		t.Fatalf("构造项目失败: %v", err)
	}
	if err := s.CreateProject(context.Background(), p); err != nil {
		t.Fatalf("写入项目失败: %v", err)
	}
	return p
}

func TestMigrateIsIdempotent(t *testing.T) {
	s := openTestStore(t)
	// 再跑一次不应报错，也不应有新执行的文件
	done, err := Migrate(context.Background(), s, testMigrationsDir)
	if err != nil {
		t.Fatalf("重复迁移失败: %v", err)
	}
	if len(done) != 0 {
		t.Fatalf("重复迁移应无新执行文件，实际 %v", done)
	}
}

// 竖切最短路：建项目 → 落库 → 读回来一致。
func TestCreateThenGetRoundTrip(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	created := mustProject(t, s, "示例项目")
	got, err := s.GetProject(ctx, created.ID)
	if err != nil {
		t.Fatalf("回读失败: %v", err)
	}
	if got.Name != created.Name || got.RoELevel != created.RoELevel || got.Status != "active" {
		t.Fatalf("回读内容与写入不一致：写入 %+v，读回 %+v", created, got)
	}
	if got.CreatedAt != created.CreatedAt {
		t.Fatalf("创建时间应原样保留：写入 %s，读回 %s", created.CreatedAt, got.CreatedAt)
	}
	if _, err := time.Parse(time.RFC3339, got.CreatedAt); err != nil {
		t.Fatalf("时间必须是 RFC 3339 UTC，实际 %q：%v", got.CreatedAt, err)
	}
}

func TestGetMissingProjectReturnsNotFound(t *testing.T) {
	s := openTestStore(t)
	_, err := s.GetProject(context.Background(), "不存在")
	if err == nil {
		t.Fatal("读取不存在的项目应返回错误")
	}
	if err.Code != "NOT_FOUND" {
		t.Fatalf("错误码应为 NOT_FOUND，实际 %s", err.Code)
	}
}

func TestNewProjectValidatesInput(t *testing.T) {
	if _, err := NewProject("   ", "", "standard"); err == nil {
		t.Fatal("空名称应被拒绝")
	}
	if _, err := NewProject("ok", "", "chaos"); err == nil {
		t.Fatal("非法 RoE 档位应被拒绝")
	}
	p, err := NewProject("ok", "", "")
	if err != nil {
		t.Fatal(err)
	}
	if p.RoELevel != "standard" {
		t.Fatalf("未指定 RoE 时应取默认 standard，实际 %s", p.RoELevel)
	}
}

func TestListProjectsFilterAndSort(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	mustProject(t, s, "Alpha 项目")
	mustProject(t, s, "Beta 项目")
	gamma := mustProject(t, s, "Gamma")
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.UpdateProjectTx(ctx, tx, gamma.ID, Project{Status: "archived"})
	}); err != nil {
		t.Fatal(err)
	}

	all, total, err := s.ListProjects(ctx, ProjectFilter{})
	if err != nil {
		t.Fatal(err)
	}
	if total != 3 || len(all) != 3 {
		t.Fatalf("应返回 3 个项目，实际 total=%d len=%d", total, len(all))
	}

	archived, total, err := s.ListProjects(ctx, ProjectFilter{Status: "archived"})
	if err != nil {
		t.Fatal(err)
	}
	if total != 1 || archived[0].Name != "Gamma" {
		t.Fatalf("状态筛选应只返回 Gamma，实际 total=%d %+v", total, archived)
	}

	hit, total, err := s.ListProjects(ctx, ProjectFilter{Keyword: "Beta"})
	if err != nil {
		t.Fatal(err)
	}
	if total != 1 || hit[0].Name != "Beta 项目" {
		t.Fatalf("关键字筛选应命中 Beta 项目，实际 %+v", hit)
	}

	if _, _, err := s.ListProjects(ctx, ProjectFilter{Sort: "随便写的"}); err == nil {
		t.Fatal("不支持的排序方式应被拒绝，而不是静默忽略")
	}
}

// 单写者：并发建项目不能丢、不能撞主键。
func TestConcurrentCreateNoLoss(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	const n = 30
	var wg sync.WaitGroup
	errCh := make(chan error, n)
	for i := 0; i < n; i++ {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			p, err := NewProject(fmt.Sprintf("项目-%02d", i), "", "standard")
			if err != nil {
				errCh <- err
				return
			}
			if err := s.CreateProject(ctx, p); err != nil {
				errCh <- fmt.Errorf("第 %d 个写入失败: %w", i, err)
			}
		}(i)
	}
	wg.Wait()
	close(errCh)
	for err := range errCh {
		t.Fatalf("并发写入出错: %v", err)
	}

	_, total, lerr := s.ListProjects(ctx, ProjectFilter{Limit: 100})
	if lerr != nil {
		t.Fatal(lerr)
	}
	if total != n {
		t.Fatalf("应写入 %d 个项目，实际 %d", n, total)
	}
}

// 配置乐观锁：两个入口并发改同一项，后者必须报冲突而不是静默覆盖。
func TestSettingOptimisticLock(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.SetSettingTx(ctx, tx, "ui.theme", "light", 0)
	}); err != nil {
		t.Fatalf("首次写入失败: %v", err)
	}
	ver, err := s.SettingVersion(ctx, "ui.theme")
	if err != nil {
		t.Fatal(err)
	}
	if ver != 1 {
		t.Fatalf("首次写入后版本应为 1，实际 %d", ver)
	}

	// 按正确版本更新 → 成功，版本自增
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.SetSettingTx(ctx, tx, "ui.theme", "dark", ver)
	}); err != nil {
		t.Fatalf("按正确版本更新失败: %v", err)
	}
	ver2, _ := s.SettingVersion(ctx, "ui.theme")
	if ver2 != 2 {
		t.Fatalf("更新后版本应为 2，实际 %d", ver2)
	}

	// 拿旧版本再改 → 必须冲突
	errWrite := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.SetSettingTx(ctx, tx, "ui.theme", "blue", 1)
	})
	if errWrite == nil {
		t.Fatal("用过期版本更新必须报冲突，不能静默覆盖别人的修改")
	}

	got := s.GetSettingWithDefault(ctx, "ui.theme", "light")
	if got != "dark" {
		t.Fatalf("冲突后值不应被改写，实际 %s", got)
	}
}

func TestGetSettingWithDefault(t *testing.T) {
	s := openTestStore(t)
	if v := s.GetSettingWithDefault(context.Background(), "不存在", "兜底"); v != "兜底" {
		t.Fatalf("缺省应返回兜底值，实际 %s", v)
	}
}

// 分批提交：1000 行/事务的分片必须真的分批，且返回已提交批数。
func TestWriteBatchInChunks(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	const total = BatchSize + 5 // 跨过一片，确保确实分成两批
	var seen []int
	committed, err := s.WriteBatchInChunks(ctx, total, func(tx *sql.Tx, offset, count int) error {
		seen = append(seen, count)
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	if committed != 2 {
		t.Fatalf("应提交 2 批，实际 %d", committed)
	}
	if len(seen) != 2 || seen[0] != BatchSize || seen[1] != 5 {
		t.Fatalf("分片大小应为 [%d 5]，实际 %v", BatchSize, seen)
	}
}
