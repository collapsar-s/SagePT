# tests · 测试体系

> 依据：设计方案 V6.2 §3.7.3 的目录约定 + §14 风险登记册的 R19。

## 测试放在哪（一条判据）

| 被测代码 | 放哪 | 为什么 |
|---|---|---|
| Go（`core/`） | **随包**：`core/internal/xxx/xxx_test.go` | Go 的测试工具链按包加载；放到 `tests/` 会导致内部包（`internal/`）**根本无法被导入测试**。§3.7.3 已明确：`tests/unit/` 只放 Python 层单测 |
| Python（`ai/`、`app/infrastructure/`） | `tests/unit/` | Python 的测试发现机制不要求测试与被测同目录 |
| 界面层端到端 | `scripts/dev/`（`audit_ui.py` / `check_backend_ui.py`） | 它验的是"界面在有 / 无后端时表现是否正确"，属于验收脚本而非单测 |

## `tests/unit/` 当前状态

已有 5 个文件、175 个用例（2026-09-19 发现↔资产关联批次时更新）：

| 文件 | 验什么 |
|---|---|
| `test_mapping.py` | 后台枚举 / UTC 时间 → 界面显示的翻译（含"认不得的取值原样透出"） |
| `test_api_provider.py` | 真实数据源：哪些给真数据、哪些仍然为空、连不上时**不许假装有数据**；筛选下推批次起还验"条件真的写进了请求"（截获请求核对字段），假客户端桩与真后端同语义按条件筛 |
| `test_bootstrap.py` | 接线顺序（连上之后数据源不能被包成空实现）——**真机验收抓到过这个 bug** |
| `test_commands.py` | 命令层：参数翻译、非法输入拦截、离线时如实报"连不上" |
| `test_events.py` | 任务事件桥：节流发信号、后台收流、核心未连时安静等待 |

## R19 未闭环项（风险登记册）

设计方案 §14 的 R19 记录：**测试框架与 CI 平台两轮评审均遗留未闭环**，须在 Phase 0 明确。

当前的实际选择（需要所有者确认后写进设计方案）：

| 项 | 现状 | 建议 |
|---|---|---|
| Go 测试框架 | 只用标准库 `testing`（**未引入 testify**） | 保持 —— 现有用例没有一处需要断言库；少一个依赖少一份维护 |
| Python 测试框架 | **本批次先用标准库 `unittest`**（未引入 pytest） | 保持或迁 pytest 都行。先用标准库的理由：框架在 R19 里还没定，先引依赖等于替所有者做了决定，而且以后还要迁一次 |
| CI 平台 | 未定 | **待所有者决定**（这是范围决策，不擅自选） |

## 跑测试

```bash
# Go（8 个包，87 个用例）
cd SagePT/core
go build ./... && go vet ./... && gofmt -l . && go test ./... -count=1

# Python（5 个文件，175 个用例）
cd SagePT
.venv/bin/python -m unittest discover -s tests/unit -t .

# 界面验收：无后端时的表现（页面能开、无假数据、占位文案统一）
QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/dev/audit_ui.py

# 界面验收：接上后端时的表现（真启动核心 → 造数据 → 看界面）
QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/dev/check_backend_ui.py
```

> `check_backend_ui.py` 会往 `.cache/backend_ui/` 写测试数据，**不碰** `data/`。
> 它验的是"从界面看过去该看到什么"，因此**不可省略** ——
> 第一批接入时它抓出了两个单元测试全绿的缺陷：接线顺序接反、
> "连不上"分支里函数名写错。
