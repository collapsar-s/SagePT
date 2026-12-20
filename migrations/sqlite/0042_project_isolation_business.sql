-- ============================================================================
-- 0042 · 项目隔离维护状态、待归类隔离区与混合目录归属
--
-- 本迁移不猜测旧数据的项目归属：
--   * 旧全局技能 / 智能体 / POC / 工作流 / 知识统一标为 unassigned；
--   * 无项目或指向不存在项目的 AI 会话、运行与能力执行记录只登记到待归类区，
--     原行保留，不做破坏性删除；
--   * 旧绝对路径报告只登记待查阅，项目文件读取入口会直接拒绝它们。
--
-- 安装后的新库没有任何待归类记录，状态直接是 complete。升级含旧全局数据时，
-- 状态为 pending，核心在项目业务入口返回 ISOLATION_MIGRATION_REQUIRED。
-- ============================================================================

CREATE TABLE isolation_migration (
  id            INTEGER PRIMARY KEY CHECK (id = 1),
  state         TEXT NOT NULL CHECK (state IN ('pending', 'complete')),
  legacy_items  INTEGER NOT NULL DEFAULT 0,
  updated_at    TEXT NOT NULL
);

CREATE TABLE quarantine_items (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  kind        TEXT NOT NULL,
  legacy_id   TEXT NOT NULL,
  reason      TEXT NOT NULL,
  payload     TEXT NOT NULL DEFAULT '{}',
  status      TEXT NOT NULL DEFAULT 'quarantined'
              CHECK (status IN (
                'quarantined', 'assigned', 'published', 'exported', 'deleted'
              )),
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL,
  UNIQUE(kind, legacy_id)
);

CREATE INDEX idx_quarantine_status ON quarantine_items(status, kind, legacy_id);

ALTER TABLE skills
  ADD COLUMN owner_kind TEXT NOT NULL DEFAULT 'unassigned';
ALTER TABLE skills
  ADD COLUMN project_id TEXT REFERENCES projects(id) ON DELETE CASCADE;

ALTER TABLE agents
  ADD COLUMN owner_kind TEXT NOT NULL DEFAULT 'unassigned';
ALTER TABLE agents
  ADD COLUMN project_id TEXT REFERENCES projects(id) ON DELETE CASCADE;

ALTER TABLE pocs
  ADD COLUMN owner_kind TEXT NOT NULL DEFAULT 'unassigned';
ALTER TABLE pocs
  ADD COLUMN project_id TEXT REFERENCES projects(id) ON DELETE CASCADE;

ALTER TABLE workflows
  ADD COLUMN owner_kind TEXT NOT NULL DEFAULT 'unassigned';

ALTER TABLE knowledge_docs
  ADD COLUMN owner_kind TEXT NOT NULL DEFAULT 'unassigned';

UPDATE workflows
   SET owner_kind = 'project'
 WHERE project_id IS NOT NULL AND TRIM(project_id) <> ''
   AND EXISTS (SELECT 1 FROM projects p WHERE p.id = workflows.project_id);

UPDATE knowledge_docs
   SET owner_kind = 'project'
 WHERE project_id IS NOT NULL AND TRIM(project_id) <> ''
   AND EXISTS (SELECT 1 FROM projects p WHERE p.id = knowledge_docs.project_id);

-- 旧时只有空 project_id 表示“全局”；能确认归属的只有已经填写且项目仍存在
-- 的项目数据，其余全部进入待归类。不得据旧界面“全局/公共”字样自动发布。
INSERT OR IGNORE INTO quarantine_items
  (kind, legacy_id, reason, created_at, updated_at)
SELECT 'skill', id, '旧技能没有显式平台或项目归属', created_at, updated_at
  FROM skills WHERE owner_kind = 'unassigned';

INSERT OR IGNORE INTO quarantine_items
  (kind, legacy_id, reason, created_at, updated_at)
SELECT 'agent', id, '旧智能体没有显式项目归属', created_at, updated_at
  FROM agents WHERE owner_kind = 'unassigned';

INSERT OR IGNORE INTO quarantine_items
  (kind, legacy_id, reason, created_at, updated_at)
SELECT 'poc', id, '旧 POC 未经内置清单/哈希证实为平台预置', created_at, updated_at
  FROM pocs WHERE owner_kind = 'unassigned';

INSERT OR IGNORE INTO quarantine_items
  (kind, legacy_id, reason, created_at, updated_at)
SELECT 'workflow', id, '旧全局工作流没有可证实的平台模板来源', created_at, updated_at
  FROM workflows WHERE owner_kind = 'unassigned';

INSERT OR IGNORE INTO quarantine_items
  (kind, legacy_id, reason, created_at, updated_at)
SELECT 'knowledge_doc', id, '旧无项目知识不能自动解释为公共知识', updated_at, updated_at
  FROM knowledge_docs WHERE owner_kind = 'unassigned';

INSERT OR IGNORE INTO quarantine_items
  (kind, legacy_id, reason, created_at, updated_at)
SELECT 'ai_session', id, '旧 AI 会话未绑定有效项目', created_at, updated_at
  FROM ai_sessions
 WHERE project_id IS NULL
    OR TRIM(project_id) = ''
    OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = ai_sessions.project_id);

INSERT OR IGNORE INTO quarantine_items
  (kind, legacy_id, reason, created_at, updated_at)
SELECT 'workflow_run', id, '旧工作流运行没有有效项目归属', created_at, COALESCE(finished_at, created_at)
  FROM workflow_runs
 WHERE project_id IS NULL
    OR TRIM(project_id) = ''
    OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = workflow_runs.project_id);

INSERT OR IGNORE INTO quarantine_items
  (kind, legacy_id, reason, created_at, updated_at)
SELECT 'ai_capability_execution', idempotency_key,
       '旧能力执行没有有效项目归属', started_at, started_at
  FROM ai_capability_executions
 WHERE project_id IS NULL
    OR TRIM(project_id) = ''
    OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = ai_capability_executions.project_id);

INSERT OR IGNORE INTO quarantine_items
  (kind, legacy_id, reason, created_at, updated_at)
SELECT 'ai_capability_execution', c.idempotency_key,
       '旧能力执行引用的会话不存在或不属于同一项目', c.started_at, c.started_at
  FROM ai_capability_executions c
 WHERE NOT EXISTS (
   SELECT 1 FROM ai_sessions s
    WHERE s.id = c.session_id AND s.project_id = c.project_id
 );

INSERT OR IGNORE INTO quarantine_items
  (kind, legacy_id, reason, payload, created_at, updated_at)
SELECT 'vector_collection', collection, '旧全局向量集合不再可查询',
       json_object('collection', collection), updated_at, updated_at
  FROM vector_collections;

INSERT OR IGNORE INTO quarantine_items
  (kind, legacy_id, reason, payload, created_at, updated_at)
SELECT 'report_external_path', id,
       '历史报告路径不在项目管理目录，不能直接作为项目文件读取',
       json_object('file_path', file_path), created_at, created_at
  FROM reports
 WHERE file_path LIKE '/%'
    OR file_path LIKE '\\%'
    OR file_path LIKE '%:%'
    OR file_path LIKE '%..%';

INSERT OR IGNORE INTO quarantine_items
  (kind, legacy_id, reason, created_at, updated_at)
SELECT 'report', id, '旧报告未关联存在的项目', created_at, created_at
  FROM reports
 WHERE NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = reports.project_id);

-- 旧库若已经装过一次预置技能，升级时旧预置会进入待归类。清除一次性种子标记，
-- 让核心启动时从内置清单重新装入平台只读预置（不认领、不覆盖旧待归类行）。
DELETE FROM settings
 WHERE key = 'skills_presets_seeded'
   AND EXISTS (SELECT 1 FROM quarantine_items WHERE kind = 'skill');

-- 混合目录的新写入必须明确写 owner_kind。unassigned 只供升级数据与显式待归类
-- 操作保留；正常项目写入由核心带 project + 非空 project_id。
CREATE TRIGGER trg_skills_ownership_insert
BEFORE INSERT ON skills
WHEN NEW.owner_kind NOT IN ('project', 'platform', 'unassigned')
  OR NEW.owner_kind = 'unassigned'
  OR (NEW.owner_kind = 'project'
      AND (NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
           OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)))
  OR (NEW.owner_kind <> 'project' AND NEW.project_id IS NOT NULL)
BEGIN
  SELECT RAISE(ABORT, 'skills 归属不合法：必须显式 project/platform 或待归类');
END;

CREATE TRIGGER trg_skills_ownership_update
BEFORE UPDATE OF owner_kind, project_id ON skills
WHEN NEW.owner_kind NOT IN ('project', 'platform', 'unassigned')
  OR (NEW.owner_kind = 'project'
      AND (NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
           OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)))
  OR (NEW.owner_kind <> 'project' AND NEW.project_id IS NOT NULL)
  OR (OLD.owner_kind <> 'unassigned'
      AND (NEW.owner_kind <> OLD.owner_kind
           OR COALESCE(NEW.project_id, '') <> COALESCE(OLD.project_id, '')))
BEGIN
  SELECT RAISE(ABORT, 'skills 归属不合法或创建后不可变更');
END;

CREATE TRIGGER trg_agents_ownership_insert
BEFORE INSERT ON agents
WHEN NEW.owner_kind NOT IN ('project', 'unassigned')
  OR NEW.owner_kind = 'unassigned'
  OR (NEW.owner_kind = 'project'
      AND (NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
           OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)))
  OR (NEW.owner_kind = 'unassigned' AND NEW.project_id IS NOT NULL)
BEGIN
  SELECT RAISE(ABORT, 'agents 只能绑定项目；旧全局智能体保持待归类');
END;

CREATE TRIGGER trg_agents_ownership_update
BEFORE UPDATE OF owner_kind, project_id ON agents
WHEN NEW.owner_kind NOT IN ('project', 'unassigned')
  OR (NEW.owner_kind = 'project'
      AND (NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
           OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)))
  OR (NEW.owner_kind = 'unassigned' AND NEW.project_id IS NOT NULL)
  OR (OLD.owner_kind = 'project'
      AND (NEW.owner_kind <> 'project' OR NEW.project_id <> OLD.project_id))
BEGIN
  SELECT RAISE(ABORT, 'agents 归属不合法或创建后不可变更');
END;

CREATE TRIGGER trg_pocs_ownership_insert
BEFORE INSERT ON pocs
WHEN NEW.owner_kind NOT IN ('project', 'platform', 'unassigned')
  OR NEW.owner_kind = 'unassigned'
  OR (NEW.owner_kind = 'project'
      AND (NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
           OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)))
  OR (NEW.owner_kind <> 'project' AND NEW.project_id IS NOT NULL)
BEGIN
  SELECT RAISE(ABORT, 'pocs 归属不合法：必须显式 project/platform 或待归类');
END;

CREATE TRIGGER trg_pocs_ownership_update
BEFORE UPDATE OF owner_kind, project_id ON pocs
WHEN NEW.owner_kind NOT IN ('project', 'platform', 'unassigned')
  OR (NEW.owner_kind = 'project'
      AND (NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
           OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)))
  OR (NEW.owner_kind <> 'project' AND NEW.project_id IS NOT NULL)
  OR (OLD.owner_kind <> 'unassigned'
      AND (NEW.owner_kind <> OLD.owner_kind
           OR COALESCE(NEW.project_id, '') <> COALESCE(OLD.project_id, '')))
BEGIN
  SELECT RAISE(ABORT, 'pocs 归属不合法或创建后不可变更');
END;

CREATE TRIGGER trg_workflows_ownership_insert
BEFORE INSERT ON workflows
WHEN NEW.owner_kind NOT IN ('project', 'platform', 'unassigned')
  OR NEW.owner_kind = 'unassigned'
  OR (NEW.owner_kind = 'project'
      AND (NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
           OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)))
  OR (NEW.owner_kind <> 'project' AND NEW.project_id IS NOT NULL)
BEGIN
  SELECT RAISE(ABORT, 'workflows 归属不合法：空 project_id 不再表示全局');
END;

CREATE TRIGGER trg_workflows_ownership_update
BEFORE UPDATE OF owner_kind, project_id ON workflows
WHEN NEW.owner_kind NOT IN ('project', 'platform', 'unassigned')
  OR (NEW.owner_kind = 'project'
      AND (NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
           OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)))
  OR (NEW.owner_kind <> 'project' AND NEW.project_id IS NOT NULL)
  OR (OLD.owner_kind <> 'unassigned'
      AND (NEW.owner_kind <> OLD.owner_kind
           OR COALESCE(NEW.project_id, '') <> COALESCE(OLD.project_id, '')))
BEGIN
  SELECT RAISE(ABORT, 'workflows 归属不合法或创建后不可变更');
END;

CREATE TRIGGER trg_knowledge_ownership_insert
BEFORE INSERT ON knowledge_docs
WHEN NEW.owner_kind NOT IN ('project', 'platform', 'system', 'unassigned')
  OR NEW.owner_kind = 'unassigned'
  OR (NEW.owner_kind = 'project'
      AND (NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
           OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)))
  OR (NEW.owner_kind <> 'project' AND NEW.project_id IS NOT NULL)
BEGIN
  SELECT RAISE(ABORT, 'knowledge_docs 归属不合法：空 project_id 不再表示全局知识');
END;

CREATE TRIGGER trg_knowledge_ownership_update
BEFORE UPDATE OF owner_kind, project_id ON knowledge_docs
WHEN NEW.owner_kind NOT IN ('project', 'platform', 'system', 'unassigned')
  OR (NEW.owner_kind = 'project'
      AND (NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
           OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)))
  OR (NEW.owner_kind <> 'project' AND NEW.project_id IS NOT NULL)
  OR (OLD.owner_kind <> 'unassigned'
      AND (NEW.owner_kind <> OLD.owner_kind
           OR COALESCE(NEW.project_id, '') <> COALESCE(OLD.project_id, '')))
BEGIN
  SELECT RAISE(ABORT, 'knowledge_docs 归属不合法或创建后不可变更');
END;

-- 运行类数据只允许绑定存在的项目。既有空值行保留在待归类区；新写入与任何
-- 归属变更由触发器拒绝，不允许再用“无项目运行”作为例外。
CREATE TRIGGER trg_ai_sessions_project_insert
BEFORE INSERT ON ai_sessions
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)
BEGIN
  SELECT RAISE(ABORT, 'AI 会话必须绑定有效项目');
END;

CREATE TRIGGER trg_ai_sessions_project_update
BEFORE UPDATE OF project_id ON ai_sessions
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)
  OR (OLD.project_id IS NOT NULL AND TRIM(OLD.project_id) <> ''
      AND NEW.project_id <> OLD.project_id)
BEGIN
  SELECT RAISE(ABORT, 'AI 会话的项目归属创建后不可变更');
END;

CREATE TRIGGER trg_workflow_runs_project_insert
BEFORE INSERT ON workflow_runs
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)
BEGIN
  SELECT RAISE(ABORT, '工作流运行必须绑定有效项目');
END;

CREATE TRIGGER trg_workflow_runs_project_update
BEFORE UPDATE OF project_id ON workflow_runs
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)
  OR (OLD.project_id IS NOT NULL AND TRIM(OLD.project_id) <> ''
      AND NEW.project_id <> OLD.project_id)
BEGIN
  SELECT RAISE(ABORT, '工作流运行的项目归属创建后不可变更');
END;

CREATE TRIGGER trg_ai_capability_project_insert
BEFORE INSERT ON ai_capability_executions
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)
BEGIN
  SELECT RAISE(ABORT, 'AI 能力执行必须绑定有效项目');
END;

CREATE TRIGGER trg_ai_capability_project_update
BEFORE UPDATE OF project_id ON ai_capability_executions
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)
  OR (OLD.project_id IS NOT NULL AND TRIM(OLD.project_id) <> ''
      AND NEW.project_id <> OLD.project_id)
BEGIN
  SELECT RAISE(ABORT, 'AI 能力执行的项目归属创建后不可变更');
END;

-- 知识来源幂等键按归属空间分开；旧全局唯一键不再阻止两个项目各自拥有
-- 相同来源键，但也不会把两个项目当成同一份文档。
DROP INDEX IF EXISTS idx_kdoc_source;
CREATE UNIQUE INDEX idx_kdoc_source_scoped
  ON knowledge_docs(
    owner_kind,
    COALESCE(project_id, ''),
    source_type,
    COALESCE(source_id, '')
  )
  WHERE source_id IS NOT NULL AND owner_kind <> 'unassigned';

INSERT INTO isolation_migration (id, state, legacy_items, updated_at)
SELECT 1,
       CASE WHEN EXISTS (
         SELECT 1 FROM quarantine_items WHERE status = 'quarantined'
       ) THEN 'pending' ELSE 'complete' END,
       (SELECT COUNT(*) FROM quarantine_items WHERE status = 'quarantined'),
       strftime('%Y-%m-%dT%H:%M:%SZ', 'now');
