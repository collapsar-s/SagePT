-- 0025 · 知识库第一批 + Payloader 并批（knowledge_docs / knowledge_chunks / kb_fts /
--        vector_collections / payload_items / tool_commands）
--
-- 定稿 DDL 与六条偏差登记见设计 §7.3.6.1（2026-09-29 补章，九条 P0 已确认）。
-- 要点速记：
--   · 分词 = trigram（P0-3）：≥3 字符中英文子串可搜；<3 字符查询由检索实现走 LIKE 兜底。
--   · R-1：knowledge_docs.meta（JSON）+ (source_type, source_id) 部分唯一索引（G-4 库层保险）。
--   · R-2：第一批写 user_notes；technique_knowledge / tool_manual 两个投影集合
--     只由 Payloader 同步链路写入（B3），不开放人工上传。
--   · P-1：payload_items / tool_commands 是速查台的"主"表 —— B1 只建表不落数；
--     WAF 变体只留主表（waf_variants），不进投影正文；变量值绝不落库（L-3）。
--   · 全库无外键口径（0024 先例）：删除连带（G-5）由同事务显式完成。

CREATE TABLE knowledge_docs (
  id              TEXT PRIMARY KEY,
  project_id      TEXT,                     -- NULL = 全局知识
  collection      TEXT NOT NULL,
  source_type     TEXT NOT NULL,            -- file / sync
  source_id       TEXT,
  title           TEXT NOT NULL,
  file_path       TEXT,                     -- 原文相对 APP_DATA_DIR（knowledge/ 目录）
  content_hash    TEXT NOT NULL,
  chunk_count     INTEGER NOT NULL DEFAULT 0,
  meta            TEXT,                     -- ★ R-1：JSON
  vector_status   TEXT NOT NULL DEFAULT 'pending',  -- 第一批恒为 pending（向量第二批）
  retry_count     INTEGER NOT NULL DEFAULT 0,
  error           TEXT,
  embed_model     TEXT,
  embed_dim       INTEGER,
  tokenizer_version TEXT NOT NULL DEFAULT 'trigram',
  updated_at      TEXT NOT NULL
);
CREATE INDEX idx_kdoc_collection ON knowledge_docs(collection, source_type);
CREATE INDEX idx_kdoc_hash       ON knowledge_docs(content_hash);
CREATE UNIQUE INDEX idx_kdoc_source ON knowledge_docs(source_type, source_id)
  WHERE source_id IS NOT NULL;              -- ★ R-1（G-4 幂等的库层保险）

CREATE TABLE knowledge_chunks (
  id          TEXT PRIMARY KEY,             -- {collection}:{doc_id}:{chunk_index}
  doc_id      TEXT NOT NULL,                -- 逻辑关联 knowledge_docs(id)
  chunk_index INTEGER NOT NULL,
  text        TEXT NOT NULL,
  token_count INTEGER,                      -- 估算：CJK 1 字 1 token，ASCII 约 4 字符 1 token
  UNIQUE(doc_id, chunk_index)
);
CREATE INDEX idx_kchunk_doc ON knowledge_chunks(doc_id);

-- 外部内容表：只存索引不存原文；仅 text 一列（偏差 4，见 §7.3.6.1）
CREATE VIRTUAL TABLE kb_fts USING fts5(
  text, content='knowledge_chunks', content_rowid='rowid', tokenize='trigram');

-- ★ R-4：trigram 口径下触发器只监听 text 一列
CREATE TRIGGER kb_fts_ai AFTER INSERT ON knowledge_chunks BEGIN
  INSERT INTO kb_fts(rowid, text) VALUES (new.rowid, new.text);
END;
CREATE TRIGGER kb_fts_ad AFTER DELETE ON knowledge_chunks BEGIN
  INSERT INTO kb_fts(kb_fts, rowid, text) VALUES ('delete', old.rowid, old.text);
END;
CREATE TRIGGER kb_fts_au AFTER UPDATE OF text ON knowledge_chunks BEGIN
  INSERT INTO kb_fts(kb_fts, rowid, text) VALUES ('delete', old.rowid, old.text);
  INSERT INTO kb_fts(rowid, text) VALUES (new.rowid, new.text);
END;

CREATE TABLE vector_collections (
  collection   TEXT PRIMARY KEY,
  embed_model  TEXT NOT NULL,
  embed_dim    INTEGER NOT NULL,
  doc_count    INTEGER NOT NULL DEFAULT 0,
  chunk_count  INTEGER NOT NULL DEFAULT 0,
  updated_at   TEXT NOT NULL
);
-- 第一批不写入任何行：向量未启用，"表存在但为空"是如实状态。

-- ★ Payloader 并批（P-1）。L-3：变量值不落任何库；L-2：与「工具与集成」的登记工具
--   是同名不同物，禁止互相写入。
CREATE TABLE payload_items (
  id           TEXT PRIMARY KEY,
  external_id  TEXT,                       -- 来源系统侧唯一键，重复导入按它合并
  title        TEXT NOT NULL,
  category     TEXT NOT NULL,
  tags         TEXT,                       -- JSON 数组
  platform     TEXT,
  difficulty   TEXT,
  content      TEXT NOT NULL,              -- 普通模式命令正文
  waf_variants TEXT,                       -- JSON 数组：仅速查台切换查看，不进投影
  extra        TEXT,                       -- JSON：语法解析/攻击链/教程/防御/参考资料/source/license
  origin       TEXT NOT NULL DEFAULT 'import',
  kb_doc_id    TEXT,                       -- 投影文档 id；空 = 未同步
  sync_status  TEXT NOT NULL DEFAULT 'pending',
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL
);
CREATE INDEX idx_payload_cat ON payload_items(category);
CREATE UNIQUE INDEX idx_payload_ext ON payload_items(external_id)
  WHERE external_id IS NOT NULL;

CREATE TABLE tool_commands (
  id           TEXT PRIMARY KEY,
  external_id  TEXT,
  tool_name    TEXT NOT NULL,
  category     TEXT NOT NULL,
  platform     TEXT,
  install      TEXT,
  syntax       TEXT,
  commands     TEXT,                       -- JSON 数组：[{title, command, description}]
  examples     TEXT,
  refs         TEXT,                       -- JSON：参考链接（含上游 URL 与 AGPL-3.0 出处，R-3）
  origin       TEXT NOT NULL DEFAULT 'import',
  kb_doc_id    TEXT,
  sync_status  TEXT NOT NULL DEFAULT 'pending',
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL
);
CREATE INDEX idx_tool_cmd_cat ON tool_commands(category);
CREATE UNIQUE INDEX idx_tool_cmd_ext ON tool_commands(external_id)
  WHERE external_id IS NOT NULL;
