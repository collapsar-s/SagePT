# configs · 系统配置默认模板（入库）

> 依据：设计方案 V6.2 §3.7.2 / §7.1 的**两条硬规则**。
>
> **本目录（`configs/`）与本机用户状态（`.config/`）严格区分**：
>
> | 目录 | 性质 | 是否入库 | 例子 |
> |---|---|---|---|
> | `configs/`（本目录） | **默认模板**，随代码走，新机器首次启动用它 | ✅ 入库 | 默认并发数、默认日志级别 |
> | `.config/`（仓库根） | **本机用户状态**，因机而异 | ❌ 不入库 | 主题偏好、窗口位置 |
>
> 判断标准很简单：**换了台机器也该一样的，放这里；只对这台机器有意义的，放 `.config/`。**

## 当前状态：⚠️ 部分落地（2026-09-23 起）

### ✅ 已落地：`ai.default.json`（AI 模型服务通道，多通道）

`ai/` 层（Python）的模型服务配置，由 `ai/core/config.py` 读取；
界面「工具与集成 → 模型配置」页读写本机文件（见 `app/infrastructure/ai_channels.py`）。

| 文件 | 性质 | 入库 |
|---|---|---|
| `ai.default.json`（本目录） | **默认模板**（出厂带一个 `openai` 通道做样子） | ✅ |
| `.config/ai.json`（仓库根） | **本机状态**（界面在这里添加 / 修改通道） | ❌ |

**合并语义分两级**（`load_channels`）：

- 顶层标量（`default_channel`）：本机写了就整个用它；
- `channels` 里的通道：按 id **整体替换** —— 半更新的通道配置当场报错，不静默回落。

删除默认模板里的通道：本机写 `deleted_channels: ["id", …]` 记账（纯增量合并表达不了删除）。

通道字段：

| 字段 | 说明 |
|---|---|
| `display_name` | 人看的名字（列表显示用）；缺省用通道 id |
| `provider` | `openai_compat`（主路，多数服务商通用）或 `anthropic` |
| `base_url` | 模型服务地址。**要写到版本段为止**，如 `https://api.deepseek.com/v1` |
| `model` | 模型名，如 `deepseek-chat`、`gpt-4o-mini` |
| `thinking` | 是否输出思考过程（模型本身要支持；不支持的模型上开了也不报错） |
| `price_input_per_mtok` / `price_output_per_mtok` | 每百万 token 单价；不填（null）= 界面只显示 token 数，**不折算钱数** |
| `connect_timeout_seconds` / `read_timeout_seconds` | 连接 / 读取超时（秒） |
| `max_tokens` | 单次回复的 token 上限 |
| `temperature` | 采样温度（0~2）。安全作业场景建议偏低 |

⚠️ **密钥不放这里**。按通道存 `data/runtime/ai.keys.json`（0600，`data/` 已整目录不入库）；
环境变量 `SAGEPT_AI_API_KEY` 只对**默认通道**生效；上一批的旧文件 `ai.key` 只读兼容。

### ❌ 未落地：`core.default.json`（核心运行参数）

Phase 0 第一批里，核心的运行参数走**命令行参数**：

```
sagept-core -data-root data -migrations migrations/sqlite -listen 127.0.0.1:0
```

等核心的配置项收敛到一定数量（现在的几个参数还不值得引入配置文件格式与解析器），
再在这里放 `core.default.json` 并在核心启动时读取。

**一个已确定的约束**：本目录的内容永远是**默认值**，不允许写入任何密钥、令牌、路径
等"只对某台机器成立"的东西 —— 那些一律进 `.config/` 或 `data/runtime/`。
