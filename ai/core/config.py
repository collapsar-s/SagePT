"""模型服务通道配置的加载（多通道，第 1 批·模型配置中心）。

## 配置从哪来（优先级从低到高）

| 来源 | 入库 | 放什么 |
|---|---|---|
| `configs/ai.default.json` | ✅ | **默认模板**：换了台机器也该一样的值 |
| `.config/ai.json` | ❌ | **本机状态**：界面「模型配置」页写到这里（可只写要改的部分） |

依据：`configs/README.md` 的两条硬规则 —— 默认值入库、本机状态不入库。
判断标准就是那一句：**换了台机器也该一样的，放 `configs/`；只对这台机器有意义的，放 `.config/`。**

## 多通道的合并语义（⚠️ 与顶层键不同）

- **顶层标量键**（`default_channel`）：本机写了就整个用它，没写用默认模板的 ——
  与旧版"只覆盖写了的键"同一逻辑。
- **`channels` 内的通道**：**按通道 id 整体替换，不做字段级合并**。
  理由：半更新的通道配置最难查 —— "改了 base_url 却忘了带上模型名"会静默落到
  默认值上，而界面弹窗每次交上来的是**完整通道**，整体替换天然成立；
  手写 JSON 的人也只需抄一个通道块，而不是字段级 diff。

## 密钥为什么不在这里

同一份规则写明 `configs/` **不允许写入任何密钥**。密钥走 `ai/core/credentials.py`，
按通道落 `data/runtime/ai.keys.json`（0600）。

## 兼容旧的单端点格式

只写过 `provider` / `base_url` / `model` 等顶层键、没有 `channels` 的旧配置
（本批之前的格式）按**一个匿名通道 `default`** 对待 —— 不要求老用户迁移。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ai.core.errors import ConfigError

#: 入库的默认模板
DEFAULT_RELATIVE_PATH = Path("configs") / "ai.default.json"

#: 本机状态（`/` 前缀在 .gitignore 里排除了 `/.config/`，不入库）
LOCAL_RELATIVE_PATH = Path(".config") / "ai.json"

#: 支持的 provider 取值。加一家要同时改这里与 `ai/llm/registry.py`。
SUPPORTED_PROVIDERS = ("openai_compat", "anthropic")

#: 旧格式（无 `channels`）兼容时使用的匿名通道 id
DEFAULT_CHANNEL_ID = "default"

#: 通道 id 的形状：小写字母 / 数字开头，可含 `-` `_`，最长 64。
#: 只当"程序内部标识"用；人看的名字走 `display_name`，不受此限制。
_CHANNEL_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def is_valid_channel_id(channel_id: str) -> bool:
    return bool(_CHANNEL_ID_PATTERN.match(channel_id))


@dataclass(frozen=True)
class LLMEndpoint:
    """一次模型调用的全部"去哪儿、找谁"信息（含所属通道）。

    刻意做成 frozen：加载一次之后就不该再变。
    否则"这一轮对话到底用的哪个模型"会变成一笔糊涂账 ——
    而方案 §4.1 要求把 `Model` 作为**运行时定义快照**存进会话记录。
    """

    channel_id: str = ""
    display_name: str = ""
    provider: str = ""
    base_url: str = ""
    model: str = ""
    #: 该通道是否让模型输出"思考过程"。⚠️ 模型本身要支持（如 DeepSeek-R1 /
    #: Claude 思考模式）；不支持的模型上开了也不报错，只是没有思考内容。
    thinking: bool = False
    #: 每百万 token 的单价（输入 / 输出，币种随服务商口径）。
    #: `None` = 没填单价 → 界面只显示 token 数，**不折算钱数**（不猜账）。
    price_input_per_mtok: float | None = None
    price_output_per_mtok: float | None = None
    connect_timeout_seconds: float = 10.0
    read_timeout_seconds: float = 60.0
    max_tokens: int = 4096
    temperature: float = 0.3

    def describe(self) -> str:
        """人话描述，用于自检输出与日志。**不含密钥**。"""
        name = self.display_name or self.channel_id
        return f"{name}（{self.provider} · {self.model} @ {self.base_url}）"


@dataclass(frozen=True)
class AIChannels:
    """全部模型服务通道 + 默认通道。

    同样 frozen：会话进行到一半配置变了，"这条消息用的是哪个模型"必须答得出。
    """

    by_id: dict[str, LLMEndpoint] = field(default_factory=dict)
    default_id: str = ""

    def __len__(self) -> int:
        return len(self.by_id)

    def __bool__(self) -> bool:
        return bool(self.by_id)

    def get(self, channel_id: str) -> LLMEndpoint:
        endpoint = self.by_id.get(channel_id)
        if endpoint is None:
            known = " / ".join(sorted(self.by_id)) or "（一个都没有）"
            raise ConfigError(
                f"没有叫 {channel_id!r} 的模型服务通道。现有的：{known}",
                what_i_was_doing="按通道 id 找模型服务配置",
            )
        return endpoint

    def default(self) -> LLMEndpoint:
        return self.get(self.default_id)

    def ordered(self) -> list[LLMEndpoint]:
        """默认通道排最前，其余按 id 稳定排列 —— 给界面列表用。"""
        rest = sorted(k for k in self.by_id if k != self.default_id)
        return [self.by_id[self.default_id], *[self.by_id[k] for k in rest]]


def repo_root() -> Path:
    """仓库根目录。

    `ai/core/config.py` 上溯三层：`ai/core/` → `ai/` → 仓库根。
    本项目不把 `ai/` 装成 site-packages 包，只从仓库根运行，所以这样算得住。
    """
    return Path(__file__).resolve().parents[2]


def _read_json(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ConfigError(
            f"读取配置失败：{exc}",
            what_i_was_doing=f"读取 {path}",
        ) from exc

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(
            f"配置不是合法 JSON（第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}）",
            what_i_was_doing=f"解析 {path}",
        ) from exc

    if not isinstance(parsed, dict):
        raise ConfigError(
            f"配置的顶层必须是一个对象，实际是 {type(parsed).__name__}",
            what_i_was_doing=f"解析 {path}",
        )
    # 允许 `_` 开头的键做注释用途（JSON 没有注释语法），加载时忽略。
    return {k: v for k, v in parsed.items() if not k.startswith("_")}


def read_local_raw(root: Path | None = None) -> dict[str, Any]:
    """读 `.config/ai.json` 的原始内容（界面侧写入前先读它做增量合并）。"""
    base = root or repo_root()
    return _read_json(base / LOCAL_RELATIVE_PATH)


def write_local_raw(root: Path, payload: dict[str, Any]) -> Path:
    """把本机状态写回 `.config/ai.json`。

    ⚠️ `_` 开头的注释键会在读取时被剥掉，因此整份写回时它们不保留 ——
    这是"注释不参与语义"的自然结果，写进文档而不是悄悄发生。
    """
    base = root or repo_root()
    target = base / LOCAL_RELATIVE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return target


def _as_positive_number(raw: dict[str, Any], key: str, default: float, where: str) -> float:
    if key not in raw:
        return default
    value = raw[key]
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
        raise ConfigError(
            f"`{key}` 必须是大于 0 的数字，实际是 {value!r}",
            what_i_was_doing=f"校验 {where} 里的配置",
        )
    return float(value)


def _as_positive_int(raw: dict[str, Any], key: str, default: int, where: str) -> int:
    if key not in raw:
        return default
    value = raw[key]
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ConfigError(
            f"`{key}` 必须是大于 0 的整数，实际是 {value!r}",
            what_i_was_doing=f"校验 {where} 里的配置",
        )
    return value


def _as_temperature(raw: dict[str, Any], default: float, where: str) -> float:
    if "temperature" not in raw:
        return default
    value = raw["temperature"]
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ConfigError(
            f"`temperature` 必须是数字，实际是 {value!r}",
            what_i_was_doing=f"校验 {where} 里的配置",
        )
    if not 0.0 <= float(value) <= 2.0:
        raise ConfigError(
            f"`temperature` 应在 0 到 2 之间，实际是 {value}",
            what_i_was_doing=f"校验 {where} 里的配置",
        )
    return float(value)


def _as_optional_price(raw: dict[str, Any], key: str, where: str) -> float | None:
    """单价字段：不填 / null = 没有单价；填了必须是非负数字（bool 不算数字）。"""
    if key not in raw or raw[key] is None:
        return None
    value = raw[key]
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
        raise ConfigError(
            f"`{key}` 必须是非负数字或 null（不填 = 不折算花费），实际是 {value!r}",
            what_i_was_doing=f"校验 {where} 里的配置",
        )
    return float(value)


def _as_thinking(raw: dict[str, Any], where: str) -> bool:
    value = raw.get("thinking", False)
    if not isinstance(value, bool):
        raise ConfigError(
            f"`thinking` 必须是 true / false，实际是 {value!r}",
            what_i_was_doing=f"校验 {where} 里的配置",
        )
    return value


def _parse_channel(
    channel_id: str, raw: dict[str, Any], where: str
) -> LLMEndpoint:
    """校验并解析一个通道。字段缺失 / 取值不合法都在这里拦下。"""
    if not is_valid_channel_id(channel_id):
        raise ConfigError(
            f"通道 id {channel_id!r} 不合法：须以小写字母或数字开头，"
            "只能含小写字母 / 数字 / - / _，最长 64（人看的名字请填 display_name）",
            what_i_was_doing=f"校验 {where} 里的配置",
        )

    provider = str(raw.get("provider", "")).strip()
    if not provider:
        raise ConfigError(
            f"通道 {channel_id!r} 缺少 `provider`。可选值：" + " / ".join(SUPPORTED_PROVIDERS),
            what_i_was_doing=f"校验 {where} 里的配置",
        )
    if provider not in SUPPORTED_PROVIDERS:
        raise ConfigError(
            f"通道 {channel_id!r} 的 `provider` 不认识：{provider!r}。可选值："
            + " / ".join(SUPPORTED_PROVIDERS),
            what_i_was_doing=f"校验 {where} 里的配置",
        )

    base_url = str(raw.get("base_url", "")).strip()
    if not base_url:
        raise ConfigError(
            f"通道 {channel_id!r} 缺少 `base_url`（模型服务的地址）",
            what_i_was_doing=f"校验 {where} 里的配置",
        )
    if not base_url.startswith(("http://", "https://")):
        raise ConfigError(
            f"通道 {channel_id!r} 的 `base_url` 必须以 http:// 或 https:// 开头，"
            f"实际是 {base_url!r}",
            what_i_was_doing=f"校验 {where} 里的配置",
        )

    model = str(raw.get("model", "")).strip()
    if not model:
        raise ConfigError(
            f"通道 {channel_id!r} 缺少 `model`（要调用哪个模型，如 gpt-4o-mini / deepseek-chat）",
            what_i_was_doing=f"校验 {where} 里的配置",
        )

    display_name = str(raw.get("display_name", "")).strip() or channel_id

    return LLMEndpoint(
        channel_id=channel_id,
        display_name=display_name,
        provider=provider,
        base_url=base_url.rstrip("/"),
        model=model,
        thinking=_as_thinking(raw, where),
        price_input_per_mtok=_as_optional_price(raw, "price_input_per_mtok", where),
        price_output_per_mtok=_as_optional_price(raw, "price_output_per_mtok", where),
        connect_timeout_seconds=_as_positive_number(
            raw, "connect_timeout_seconds", 10.0, where
        ),
        read_timeout_seconds=_as_positive_number(
            raw, "read_timeout_seconds", 60.0, where
        ),
        max_tokens=_as_positive_int(raw, "max_tokens", 4096, where),
        temperature=_as_temperature(raw, 0.3, where),
    )


def load_channels(root: Path | None = None) -> AIChannels:
    """加载全部模型服务通道：默认模板 + 本机状态。

    两份文件都没有通道时**不是**"静默用内置默认值"，而是明确报错 ——
    内置默认值会让人以为"我配好了"，其实用的是别人替你选的服务商。
    """
    base = root or repo_root()
    default_path = base / DEFAULT_RELATIVE_PATH
    local_path = base / LOCAL_RELATIVE_PATH
    where = f"{DEFAULT_RELATIVE_PATH} + {LOCAL_RELATIVE_PATH}"

    default_raw = _read_json(default_path)
    local_raw = _read_json(local_path)
    # 顶层标量键：本机写了就整个用它（与旧版"只覆盖写了的键"同一逻辑）。
    merged = {**default_raw, **local_raw}
    # channels 单独按 id 合并：同 id 的通道由本机**整体替换**（见模块 docstring），
    # 不同 id 的通道两边都保留 —— 界面加通道不能把默认模板里的通道挤掉。
    channels_raw: Any = {
        **(default_raw.get("channels") or {}),
        **(local_raw.get("channels") or {}),
    }

    if not merged and not channels_raw:
        raise ConfigError(
            f"没有找到任何 AI 模型服务配置。请确认 {default_path} 存在"
            f"（或在本机文件 {local_path} 里添加通道）",
            what_i_was_doing="加载 AI 模型服务配置",
        )

    if not channels_raw:
        # 旧的单端点格式：顶层就是一套 provider/base_url/model。
        if "provider" in merged:
            channels_raw = {DEFAULT_CHANNEL_ID: dict(merged)}
        else:
            raise ConfigError(
                "配置里既没有 `channels`，也不是旧的单端点格式（缺 `provider`）。"
                "请对照 configs/ai.default.json 的形状检查",
                what_i_was_doing=f"解析 {where}",
            )

    if not isinstance(channels_raw, dict) or not channels_raw:
        raise ConfigError(
            "`channels` 必须是非空对象（键 = 通道 id，值 = 通道配置）",
            what_i_was_doing=f"解析 {where}",
        )

    by_id: dict[str, LLMEndpoint] = {}
    for channel_id, raw in channels_raw.items():
        if not isinstance(raw, dict):
            raise ConfigError(
                f"通道 {channel_id!r} 的配置必须是一个对象，实际是 {type(raw).__name__}",
                what_i_was_doing=f"解析 {where}",
            )
        by_id[channel_id] = _parse_channel(channel_id, raw, where)

    # 本机可以"删掉"默认模板里的通道：`deleted_channels` 列出要屏蔽的 id。
    # 纯增量合并表达不了"删除"，所以删除单独记账；删除优先于定义 ——
    # 同一个 id 既出现在 channels 又出现在删除名单里时，按删掉处理。
    deleted_ids = {
        str(x) for x in (local_raw.get("deleted_channels") or []) if isinstance(x, str)
    }
    for gone in deleted_ids & by_id.keys():
        del by_id[gone]
    if not by_id:
        raise ConfigError(
            "所有模型服务通道都被删掉了。请在「工具与集成 → 模型配置」页"
            f"重新添加，或清空 {local_path} 里的 `deleted_channels`",
            what_i_was_doing=f"解析 {where}",
        )

    default_id = str(merged.get("default_channel", "")).strip()
    if not default_id:
        if len(by_id) == 1:
            default_id = next(iter(by_id))
        else:
            raise ConfigError(
                f"配置了 {len(by_id)} 个通道但没写 `default_channel`（对话默认用哪个）。"
                f"现有通道：" + " / ".join(sorted(by_id)),
                what_i_was_doing=f"解析 {where}",
            )
    if default_id not in by_id:
        raise ConfigError(
            f"`default_channel` 指向的 {default_id!r} 不在 channels 里。"
            f"现有通道：" + " / ".join(sorted(by_id)),
            what_i_was_doing=f"解析 {where}",
        )

    return AIChannels(by_id=by_id, default_id=default_id)


def load_endpoint(root: Path | None = None) -> LLMEndpoint:
    """加载**默认通道**（兼容旧调用方；多通道请用 `load_channels`）。"""
    return load_channels(root).default()
