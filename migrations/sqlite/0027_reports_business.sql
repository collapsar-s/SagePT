-- 0027 · 报告完整形态（reports 表，D-31）
--
-- 报告双栏清单 V1.0 P0-2（2026-10-01 已确认）：报告文件的防伪签名与生成留底。
-- 设计依据：设计方案 V6.2 §6.2.6（完整性保护 D-31：文件 + .sha256 + HMAC 签名，
-- reports 表记录 file_path / file_sha256 / file_hmac / 生成时的链头序号 chain_seq
-- —— 可证明"此时间点基于这些数据生成，事后无法抵赖"）。
--
-- 要点：
--   · 全库无外键口径（0024 先例）：项目删除时的连带由服务层显式处理（报告
--     文件在用户自选目录里，不随项目删除而删——台账行保留、校验状态如实报
--     "文件不存在"）。
--   · HMAC 复用审计链密钥（runtime/audit.key），计算与校验只在核心侧。
--   · chain_seq 是生成**前**那一刻审计链的链头序号（服务层先取 Head() 再写
--     本次生成的 intent/committed 两条）—— 于是它精确回答了"这份报告是基于
--     哪一段已落定的操作流水生成的"，且不包含它自己。
--   · 三种格式 md / html / pdf 都走同一条生成入口（G：报告台账唯一写者），
--     md / html 的正文由界面侧组装后随 RPC 传入（报告在界面侧生成的既有口径），
--     pdf 由核心侧渲染（core/internal/report）。

CREATE TABLE reports (
  id          TEXT PRIMARY KEY,              -- UUID
  project_id  TEXT NOT NULL,                 -- 逻辑关联 projects(id)
  title       TEXT NOT NULL,
  format      TEXT NOT NULL CHECK (format IN ('md', 'html', 'pdf')),
  file_path   TEXT NOT NULL,                 -- 绝对路径（使用者另存为所选）
  file_sha256 TEXT NOT NULL,                 -- 十六进制小写
  file_hmac   TEXT NOT NULL,                 -- HMAC-SHA256(审计密钥, 文件字节)
  chain_seq   INTEGER NOT NULL,              -- 生成时的审计链链头序号
  created_at  TEXT NOT NULL                  -- RFC 3339 UTC
);
CREATE INDEX idx_reports_project ON reports(project_id, created_at DESC);
