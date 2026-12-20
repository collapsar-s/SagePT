package storage

import (
	"context"

	"github.com/sagept/sagept/core/internal/migrate"
)

// Migrate 对业务库执行迁移。真正的执行器在 internal/migrate ——
// 因为审计库也要迁移，逻辑放任何一边都会造成单向反向依赖。
//
// 只取 `*_business.sql`：业务库不该出现 audit_log 这张表（以及反过来）。
//
// 走**写连接**：迁移是写操作，且必须与其他写串行（单写者）。
func Migrate(ctx context.Context, store *Store, dir string) ([]string, error) {
	return migrate.Run(ctx, store.writer, dir, migrate.ForSuffix("_business.sql"))
}
