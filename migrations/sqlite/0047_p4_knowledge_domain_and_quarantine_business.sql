-- ============================================================================
-- 0047 · P4 知识域（系统/平台共享/项目）与待归类处置支撑
--
-- 不改写 0042–0046：本迁移只追加显式归属列、平台逻辑条目/草稿/不可变发布
-- 版本、项目精确选择、知识幂等账本，以及数据库级不可变/引用保护触发器。
-- 旧全局向量索引登记被清空、文档向量状态打回 pending，新索引按作用域集合
-- 重建；旧集体不再被任何查询路径使用。
-- ============================================================================

ALTER TABLE knowledge_docs ADD COLUMN logical_id TEXT;
ALTER TABLE knowledge_docs ADD COLUMN version_no INTEGER;
ALTER TABLE knowledge_docs ADD COLUMN system_version TEXT;
ALTER TABLE knowledge_docs ADD COLUMN origin_kind TEXT NOT NULL DEFAULT '';
ALTER TABLE knowledge_docs ADD COLUMN origin_logical_id TEXT NOT NULL DEFAULT '';
ALTER TABLE knowledge_docs ADD COLUMN origin_version_no INTEGER NOT NULL DEFAULT 0;
ALTER TABLE knowledge_docs ADD COLUMN origin_title TEXT NOT NULL DEFAULT '';
ALTER TABLE knowledge_docs ADD COLUMN origin_doc_id TEXT NOT NULL DEFAULT '';

-- 迁移后才归入项目的旧会话：原消息只读展示，不自动进入新模型上下文。
ALTER TABLE ai_sessions ADD COLUMN legacy_history INTEGER NOT NULL DEFAULT 0;
ALTER TABLE ai_sessions ADD COLUMN legacy_cutover_at TEXT NOT NULL DEFAULT '';

ALTER TABLE vector_collections ADD COLUMN scope_kind TEXT NOT NULL DEFAULT 'legacy';
ALTER TABLE vector_collections ADD COLUMN scope_id TEXT NOT NULL DEFAULT '';
ALTER TABLE vector_collections ADD COLUMN logical_id TEXT;
ALTER TABLE vector_collections ADD COLUMN version_no INTEGER;

ALTER TABLE quarantine_items ADD COLUMN disposition TEXT NOT NULL DEFAULT '';
ALTER TABLE quarantine_items ADD COLUMN disposition_ref TEXT NOT NULL DEFAULT '';

CREATE TABLE knowledge_system_release (
  id            INTEGER PRIMARY KEY CHECK (id = 1),
  release       TEXT NOT NULL,
  manifest_hash TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);

CREATE TABLE knowledge_platform_entries (
  logical_id  TEXT PRIMARY KEY,
  collection  TEXT NOT NULL,
  title       TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);

CREATE TABLE knowledge_platform_drafts (
  logical_id  TEXT PRIMARY KEY REFERENCES knowledge_platform_entries(logical_id) ON DELETE CASCADE,
  title       TEXT NOT NULL,
  content     TEXT NOT NULL,
  meta        TEXT,
  updated_at  TEXT NOT NULL
);

CREATE TABLE knowledge_platform_versions (
  logical_id      TEXT NOT NULL REFERENCES knowledge_platform_entries(logical_id) ON DELETE CASCADE,
  version_no      INTEGER NOT NULL CHECK (version_no >= 1),
  doc_id          TEXT NOT NULL UNIQUE REFERENCES knowledge_docs(id),
  title           TEXT NOT NULL,
  collection      TEXT NOT NULL,
  content_hash    TEXT NOT NULL,
  meta            TEXT,
  source_kind     TEXT NOT NULL DEFAULT 'manual'
                  CHECK (source_kind IN ('manual', 'project_copy', 'quarantine_publish', 'legacy_projection')),
  source_ref      TEXT NOT NULL DEFAULT '',
  created_at      TEXT NOT NULL,
  withdrawn_at    TEXT,
  withdrawn_reason TEXT,
  PRIMARY KEY (logical_id, version_no)
);

CREATE INDEX idx_kpv_doc ON knowledge_platform_versions(doc_id);
CREATE INDEX idx_kpv_withdrawn ON knowledge_platform_versions(withdrawn_at);

CREATE TABLE knowledge_project_selections (
  project_id  TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  logical_id  TEXT NOT NULL,
  version_no  INTEGER NOT NULL,
  selected_at TEXT NOT NULL,
  updated_at  TEXT NOT NULL,
  PRIMARY KEY (project_id, logical_id),
  FOREIGN KEY (logical_id, version_no)
    REFERENCES knowledge_platform_versions(logical_id, version_no)
);

CREATE INDEX idx_kps_version ON knowledge_project_selections(logical_id, version_no);
CREATE INDEX idx_kps_project ON knowledge_project_selections(project_id);

CREATE TABLE knowledge_delete_tombstones (
  scope_kind  TEXT NOT NULL CHECK (scope_kind IN ('project', 'platform')),
  scope_id    TEXT NOT NULL,
  doc_id      TEXT NOT NULL,
  title       TEXT NOT NULL,
  chunk_count INTEGER NOT NULL DEFAULT 0,
  deleted_at  TEXT NOT NULL,
  PRIMARY KEY (scope_kind, scope_id, doc_id)
);

CREATE TABLE knowledge_idempotency (
  scope_kind  TEXT NOT NULL CHECK (scope_kind IN ('project', 'platform', 'system')),
  scope_id    TEXT NOT NULL DEFAULT '',
  operation   TEXT NOT NULL,
  idem_key    TEXT NOT NULL,
  result_ref  TEXT NOT NULL,
  detail      TEXT NOT NULL DEFAULT '',
  created_at  TEXT NOT NULL,
  PRIMARY KEY (scope_kind, scope_id, operation, idem_key)
);

-- 平台发布版本不可修改：只能下架一次并记录原因，不能改内容指纹/身份/归属。
CREATE TRIGGER trg_kpv_immutable_update
BEFORE UPDATE ON knowledge_platform_versions
WHEN NEW.logical_id <> OLD.logical_id
  OR NEW.version_no <> OLD.version_no
  OR NEW.doc_id <> OLD.doc_id
  OR NEW.title <> OLD.title
  OR NEW.collection <> OLD.collection
  OR NEW.content_hash <> OLD.content_hash
  OR COALESCE(NEW.meta, '') <> COALESCE(OLD.meta, '')
  OR NEW.source_kind <> OLD.source_kind
  OR NEW.source_ref <> OLD.source_ref
  OR NEW.created_at <> OLD.created_at
  OR (OLD.withdrawn_at IS NOT NULL AND (
        NEW.withdrawn_at IS NOT OLD.withdrawn_at
        OR NEW.withdrawn_reason IS NOT OLD.withdrawn_reason))
BEGIN
  SELECT RAISE(ABORT, '平台知识发布版本创建后不可修改');
END;

CREATE TRIGGER trg_kpv_delete_referenced
BEFORE DELETE ON knowledge_platform_versions
WHEN EXISTS (
  SELECT 1 FROM knowledge_project_selections s
   WHERE s.logical_id = OLD.logical_id AND s.version_no = OLD.version_no
)
BEGIN
  SELECT RAISE(ABORT, '仍被项目固定引用的平台版本不能硬删除，只能下架');
END;

-- 已发布版本对应的文档/切片是冻结载体：内容投影不能原地改写。
CREATE TRIGGER trg_knowledge_docs_version_immutable_update
BEFORE UPDATE ON knowledge_docs
WHEN EXISTS (SELECT 1 FROM knowledge_platform_versions v WHERE v.doc_id = OLD.id)
BEGIN
  SELECT RAISE(ABORT, '已发布平台版本的文档不可修改');
END;

CREATE TRIGGER trg_knowledge_docs_version_immutable_delete
BEFORE DELETE ON knowledge_docs
WHEN EXISTS (SELECT 1 FROM knowledge_platform_versions v WHERE v.doc_id = OLD.id)
BEGIN
  SELECT RAISE(ABORT, '已发布平台版本的文档不可直接删除');
END;

CREATE TRIGGER trg_knowledge_chunks_version_immutable_insert
BEFORE INSERT ON knowledge_chunks
WHEN EXISTS (SELECT 1 FROM knowledge_platform_versions v WHERE v.doc_id = NEW.doc_id)
BEGIN
  SELECT RAISE(ABORT, '已发布平台版本的切片不可追加');
END;

CREATE TRIGGER trg_knowledge_chunks_version_immutable_update
BEFORE UPDATE ON knowledge_chunks
WHEN EXISTS (SELECT 1 FROM knowledge_platform_versions v WHERE v.doc_id = OLD.doc_id)
BEGIN
  SELECT RAISE(ABORT, '已发布平台版本的切片不可修改');
END;

CREATE TRIGGER trg_knowledge_chunks_version_immutable_delete
BEFORE DELETE ON knowledge_chunks
WHEN EXISTS (SELECT 1 FROM knowledge_platform_versions v WHERE v.doc_id = OLD.doc_id)
BEGIN
  SELECT RAISE(ABORT, '已发布平台版本的切片不可修改');
END;

-- 系统知识随安装构建只读：当前发布版本不可改写/删除；旧版本可清理。
CREATE TRIGGER trg_knowledge_docs_system_immutable_update
BEFORE UPDATE ON knowledge_docs
WHEN OLD.owner_kind = 'system'
BEGIN
  SELECT RAISE(ABORT, '系统知识随安装版本只读，不可修改');
END;

CREATE TRIGGER trg_knowledge_docs_system_immutable_delete
BEFORE DELETE ON knowledge_docs
WHEN OLD.owner_kind = 'system'
 AND COALESCE(OLD.system_version, '') = COALESCE((SELECT release FROM knowledge_system_release WHERE id = 1), '')
BEGIN
  SELECT RAISE(ABORT, '当前安装版本的系统知识不可删除');
END;

CREATE TRIGGER trg_knowledge_chunks_system_immutable_update
BEFORE UPDATE ON knowledge_chunks
WHEN EXISTS (
  SELECT 1 FROM knowledge_docs d
   WHERE d.id = OLD.doc_id AND d.owner_kind = 'system'
     AND COALESCE(d.system_version, '') = COALESCE((SELECT release FROM knowledge_system_release WHERE id = 1), '')
)
BEGIN
  SELECT RAISE(ABORT, '当前安装版本的系统知识切片不可修改');
END;

CREATE TRIGGER trg_knowledge_chunks_system_immutable_delete
BEFORE DELETE ON knowledge_chunks
WHEN EXISTS (
  SELECT 1 FROM knowledge_docs d
   WHERE d.id = OLD.doc_id AND d.owner_kind = 'system'
     AND COALESCE(d.system_version, '') = COALESCE((SELECT release FROM knowledge_system_release WHERE id = 1), '')
)
BEGIN
  SELECT RAISE(ABORT, '当前安装版本的系统知识切片不可删除');
END;

-- 项目选择只能指向未下架的精确发布版本；已选项目在版本下架后保持原选择不变。
CREATE TRIGGER trg_knowledge_selection_insert_guard
BEFORE INSERT ON knowledge_project_selections
WHEN NOT EXISTS (
  SELECT 1
    FROM knowledge_platform_versions v
    JOIN projects p ON p.id = NEW.project_id
   WHERE v.logical_id = NEW.logical_id
     AND v.version_no = NEW.version_no
     AND v.withdrawn_at IS NULL
)
BEGIN
  SELECT RAISE(ABORT, '项目只能选择存在的未下架平台发布版本');
END;

CREATE TRIGGER trg_knowledge_selection_update_guard
BEFORE UPDATE ON knowledge_project_selections
WHEN NEW.project_id <> OLD.project_id
  OR NOT EXISTS (
    SELECT 1
      FROM knowledge_platform_versions v
      JOIN projects p ON p.id = NEW.project_id
     WHERE v.logical_id = NEW.logical_id
       AND v.version_no = NEW.version_no
       AND v.withdrawn_at IS NULL
  )
BEGIN
  SELECT RAISE(ABORT, '项目知识选择不得跨项目，且只能指向未下架的精确发布版本');
END;

-- 历史同步投影：仅当能追溯到现存平台主表条目（且无外置路径）时保留 platform。
-- 其余无归属知识继续留在待归类区，绝不自动开放给任何项目。
UPDATE knowledge_docs
   SET owner_kind = 'platform', project_id = NULL
 WHERE owner_kind = 'unassigned'
   AND source_type = 'sync'
   AND COALESCE(TRIM(file_path), '') = ''
   AND (
     (collection = 'technique_knowledge'
      AND EXISTS (SELECT 1 FROM payload_items p WHERE p.id = knowledge_docs.source_id))
     OR
     (collection = 'tool_manual'
      AND EXISTS (SELECT 1 FROM tool_commands t WHERE t.id = knowledge_docs.source_id))
   );

UPDATE quarantine_items
   SET status = 'published',
       disposition = 'migrated_platform_catalog',
       disposition_ref = legacy_id,
       updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
 WHERE kind = 'knowledge_doc'
   AND status = 'quarantined'
   AND legacy_id IN (
     SELECT id FROM knowledge_docs
      WHERE owner_kind = 'platform' AND source_type = 'sync'
        AND COALESCE(TRIM(file_path), '') = ''
   );

-- 项目知识的外置原文路径不在项目目录内：不直接读取，登记待归类外部文件项，
-- 文档数据库内正文仍在原项目可读，但 file_path 不再作为可信路径暴露。
INSERT OR IGNORE INTO quarantine_items
  (kind, legacy_id, reason, payload, created_at, updated_at)
SELECT 'knowledge_external_file', id,
       '项目知识的外置原文路径不在项目目录内，不能直接作为项目文件读取',
       json_object('file_path', file_path, 'project_id', project_id),
       updated_at, updated_at
  FROM knowledge_docs
 WHERE owner_kind = 'project'
   AND COALESCE(TRIM(file_path), '') <> ''
   AND (
     file_path LIKE '/%'
     OR file_path LIKE '\%'
     OR file_path LIKE '%..%'
     OR file_path NOT LIKE 'projects/' || project_id || '/%'
   );

UPDATE knowledge_docs
   SET file_path = NULL
 WHERE owner_kind = 'project'
   AND COALESCE(TRIM(file_path), '') <> ''
   AND (
     file_path LIKE '/%'
     OR file_path LIKE '\%'
     OR file_path LIKE '%..%'
     OR file_path NOT LIKE 'projects/' || project_id || '/%'
   );

-- 旧单一全局向量集合不再登记、不再查询；状态打回 pending，由按作用域重建接手。
DELETE FROM vector_collections;
UPDATE knowledge_docs
   SET vector_status = 'pending', retry_count = 0, error = NULL,
       embed_model = NULL, embed_dim = NULL
 WHERE owner_kind <> 'unassigned';

UPDATE isolation_migration
   SET legacy_items = (SELECT COUNT(*) FROM quarantine_items WHERE status = 'quarantined'),
       state = CASE
         WHEN (SELECT COUNT(*) FROM quarantine_items WHERE status = 'quarantined') > 0
           THEN 'pending'
         ELSE 'complete'
       END,
       updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
 WHERE id = 1;
