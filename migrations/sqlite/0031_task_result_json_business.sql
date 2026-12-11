-- 0031 · 工作流 HTTP/API 节点（批B，2026-10-11）：tasks 补 result_json 列
--
-- 为什么需要它：HTTP 请求的响应是**结构化产出**（状态码 / 响应体 / 耗时），
-- 工作流下游节点要能引用（`{{n.output.status_code}} == 200` 这种判断）。
-- 此前的任务产出各有各的落点（端口类 scan_results、探测类 findings、
-- 漏洞 vulns），没有"通用 JSON 产出"的列 —— HTTP 响应哪类都不该塞
-- （塞 findings 会把响应体冒充成"发现"，污染资产入库链路）。
--
-- 本列是**通用出口**，不 httpreq 一家独占：将来任何"产出没有专属表"
-- 的工具都走它；workflow 侧折产出时只认登记字段表（tools.Spec.Output），
-- 多余的键会被运行期 Schema 校验当场点名 —— 列通用，契约不通用。
--
-- 依赖：0004（tasks 建表）。

ALTER TABLE tasks ADD COLUMN result_json TEXT;
