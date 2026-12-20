"""模型服务通道的界面侧存取（第 1 批·模型配置中心的缝合层）。

## 这个模块为什么存在

模型服务通道是**客户端配置**：配置落在 `.config/ai.json`，密钥落在
`data/runtime/ai.keys.json`，都**不经过 Go 核心的数据源接口** —— 与
`DataProvider` 那条"界面 → 服务层 → 数据源"的路是两回事。

但界面（`app/ui/`）**不许**直接 import `ai/` 的内部模块到处伸手 ——
与本仓"取数收口"的同一纪律：这里把"读哪些文件、怎么校验、怎么写回"
收敛成一处，界面与服务层只认下面这几个函数。将来通道配置若改由核心托管
（AI 专线批次之后），改动范围只有这个文件。

## 写入永远是"完整通道"

界面弹窗每次交上来一套完整字段；本模块把超时 / 温度 / max_tokens 这些
弹窗**不编辑**的字段从现有配置里继承下来，再整体写回 ——
配合 `ai/core/config.py` 的"通道整体替换"合并语义，
不存在"半更新的通道"这种状态。
"""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any

from ai.core.config import (
    SUPPORTED_PROVIDERS,
    load_channels,
    read_local_raw,
    repo_root,
    write_local_raw,
)
from ai.core.credentials import (
    channel_key_source,
    delete_channel_key,
    load_channel_key,
    save_channel_key,
)
from ai.core.errors import AIError, ConfigError
from ai.llm.probe import ProbeOutcome, probe_channel

#: provider id → 界面显示名。**唯一出处**：
#: 键的集合必须与 `ai/core/config.SUPPORTED_PROVIDERS` 一致（单测盯着）。
PROVIDER_LABELS: dict[str, str] = {
    "openai_compat": "OpenAI 兼容",
    "anthropic": "Anthropic",
}

_LABEL_TO_ID = {label: pid for pid, label in PROVIDER_LABELS.items()}


def _base(root: Path | None) -> Path:
    return root or repo_root()


def _data_root(root: Path | None) -> Path:
    return _base(root) / "data"


def list_channels(root: Path | None = None, *, keyword: str = "") -> list[dict[str, Any]]:
    """全部通道，按"默认在最前"排列；`keyword` 对名称 / 模型 / 地址做过滤。"""
    base = _base(root)
    channels = load_channels(base)
    data_root = _data_root(root)

    rows: list[dict[str, Any]] = []
    for endpoint in channels.ordered():
        is_default = endpoint.channel_id == channels.default_id
        rows.append({
            "channel_id": endpoint.channel_id,
            "name": endpoint.display_name,
            "provider": endpoint.provider,
            "provider_label": PROVIDER_LABELS.get(endpoint.provider, endpoint.provider),
            "model": endpoint.model,
            "base_url": endpoint.base_url,
            "thinking": endpoint.thinking,
            "price_input_per_mtok": endpoint.price_input_per_mtok,
            "price_output_per_mtok": endpoint.price_output_per_mtok,
            "connect_timeout_seconds": endpoint.connect_timeout_seconds,
            "read_timeout_seconds": endpoint.read_timeout_seconds,
            "max_tokens": endpoint.max_tokens,
            "temperature": endpoint.temperature,
            "is_default": is_default,
            "key_source": channel_key_source(
                data_root, endpoint.channel_id, is_default=is_default
            ),
        })
    # 密钥状态单独算一行布尔，界面不用拿 source 字符串做判断
    for row in rows:
        row["key_configured"] = row["key_source"] != "未配置"

    if keyword:
        kw = keyword.strip().lower()
        rows = [
            r for r in rows
            if kw in f"{r['name']} {r['model']} {r['base_url']}".lower()
        ]
    return rows


def save_channel(values: dict[str, Any], *, root: Path | None = None) -> str:
    """新建或整体更新一个通道，返回 "" 表示成功，否则是给人看的错误。

    `values` 的键与 `ModelServiceDialog.values()` 对应：
    `channel_id`（空 = 新建）、`name`、`provider_label`、`base_url`、`model`、
    `key`（空 = 不改动）、`thinking`、`price_input`、`price_output`。
    """
    name = str(values.get("name", "")).strip()
    if not name:
        return "名称不能为空"

    provider_label = str(values.get("provider_label", "")).strip()
    provider = _LABEL_TO_ID.get(provider_label, "")
    if not provider:
        return f"接口格式不认识：{provider_label!r}（应为 {' / '.join(PROVIDER_LABELS.values())}）"

    base_url = str(values.get("base_url", "")).strip()
    if not base_url:
        return "服务地址不能为空"
    if not base_url.startswith(("http://", "https://")):
        return "服务地址必须以 http:// 或 https:// 开头（写到版本段为止，如 https://api.deepseek.com/v1）"

    model = str(values.get("model", "")).strip()
    if not model:
        return "模型名不能为空（如 deepseek-chat / gpt-4o-mini）"

    try:
        price_input = _parse_price(values.get("price_input"), "输入单价")
        price_output = _parse_price(values.get("price_output"), "输出单价")
    except AIError as exc:
        return str(exc.message)

    base = _base(root)

    # 现有通道读一次：新 id 要避开它们；编辑时运行参数要从旧通道继承。
    # 配置整体坏了不挡保存（比如用户手改坏了 .config/ai.json）——
    # 保存动作本身会写回一份合法的。
    try:
        existing = load_channels(base)
    except AIError:
        existing = None

    channel_id = str(values.get("channel_id", "")).strip()
    local = read_local_raw(base)
    if not channel_id:
        occupied = set(local.get("channels") or {})
        if existing is not None:
            occupied |= set(existing.by_id)
        channel_id = _new_channel_id(occupied)

    # 弹窗不编辑的运行参数：编辑已有通道时原样继承，新建用默认值 ——
    # 配合"通道整体替换"的合并语义，继承是防止手调过的超时/温度被静默重置的唯一办法。
    defaults: dict[str, Any] = {
        "connect_timeout_seconds": 10,
        "read_timeout_seconds": 60,
        "max_tokens": 4096,
        "temperature": 0.3,
    }
    if existing is not None:
        try:
            old = existing.get(channel_id)
        except AIError:
            old = None
        if old is not None:
            for key in defaults:
                defaults[key] = getattr(old, key)

    channel: dict[str, Any] = {
        "display_name": name,
        "provider": provider,
        "base_url": base_url.rstrip("/"),
        "model": model,
        "thinking": bool(values.get("thinking", False)),
        "price_input_per_mtok": price_input,
        "price_output_per_mtok": price_output,
        **defaults,
    }

    channels = dict(local.get("channels") or {})
    channels[channel_id] = channel
    # 重建的 id 不在删除名单里（同 id 既删除又定义时删除优先，见 config.load_channels）
    deleted = [x for x in (local.get("deleted_channels") or []) if x not in channels]
    payload: dict[str, Any] = {**local, "channels": channels}
    if deleted:
        payload["deleted_channels"] = deleted
    elif "deleted_channels" in payload:
        del payload["deleted_channels"]
    write_local_raw(base, payload)

    key = str(values.get("key", "")).strip()
    if key:
        try:
            save_channel_key(_data_root(root), channel_id, key)
        except AIError as exc:
            return f"通道已保存，但密钥没存上：{exc.message}"
    return ""


def delete_channel(channel_id: str, *, root: Path | None = None) -> str:
    """删除一个通道（连同它存的密钥）。返回 "" 表示成功，否则是给人看的错误。"""
    base = _base(root)
    try:
        channels = load_channels(base)
        endpoint = channels.get(channel_id)
    except AIError as exc:
        return str(exc.message)

    if len(channels) == 1:
        return f"「{endpoint.display_name}」是最后一个模型服务通道，删除后 AI 将无处可连 —— 请先添加新的再删"

    was_default = channel_id == channels.default_id
    local = read_local_raw(base)
    channels_map = dict(local.get("channels") or {})
    channels_map.pop(channel_id, None)

    deleted = [str(x) for x in (local.get("deleted_channels") or [])]
    if channel_id not in deleted:
        deleted.append(channel_id)

    payload: dict[str, Any] = {**local, "deleted_channels": deleted}
    if was_default:
        # 默认通道被删：从剩余通道里挑 id 最小的顶上，写进本机状态（明确、可查）
        remaining = sorted(k for k in load_channels(base).by_id if k != channel_id)
        payload["default_channel"] = remaining[0]
    payload["channels"] = channels_map
    write_local_raw(base, payload)

    delete_channel_key(_data_root(root), channel_id)
    return ""


def set_default_channel(channel_id: str, *, root: Path | None = None) -> str:
    """把某个通道设为默认（对话没指定通道时用它）。"""
    base = _base(root)
    try:
        load_channels(base).get(channel_id)
    except AIError as exc:
        return str(exc.message)

    local = read_local_raw(base)
    write_local_raw(base, {**local, "default_channel": channel_id})
    return ""


def probe_channel_by_id(channel_id: str, *, root: Path | None = None) -> ProbeOutcome:
    """对某个通道做一次真实连通探测（与 `selftest --live` 同一探测器）。

    ⚠️ 会发一次极小的真实请求（几十 token 量级）。
    通道不存在 / 没配密钥会抛 `AIError` —— 调用方捕获后把 `str(exc)` 讲给人听。
    """
    base = _base(root)
    channels = load_channels(base)
    endpoint = channels.get(channel_id)
    api_key = load_channel_key(
        _data_root(root), channel_id,
        is_default=channel_id == channels.default_id,
    )
    return probe_channel(endpoint, api_key)


def probe_safe(channel_id: str, *, root: Path | None = None) -> dict[str, Any]:
    """探测并把失败**翻译成结果** —— 界面不需要认识 AI 层的异常类型。

    返回 `{"ok", "detail", "elapsed_seconds", "error_code"}`；
    `detail` 永远是给人看的完整原因（含"想做什么"）。
    """
    started = time.monotonic()
    try:
        outcome = probe_channel_by_id(channel_id, root=root)
    except AIError as exc:
        return {
            "ok": False,
            "detail": str(exc),
            "elapsed_seconds": time.monotonic() - started,
            "error_code": exc.code,
        }
    return {
        "ok": outcome.ok,
        "detail": outcome.detail,
        "elapsed_seconds": outcome.elapsed_seconds,
        "error_code": outcome.error_code,
    }


def _new_channel_id(occupied: set[str]) -> str:
    """生成一个不与现有通道撞车的 id。人看的名字走 display_name，id 只当标识。"""
    while True:
        candidate = f"ch-{uuid.uuid4().hex[:8]}"
        if candidate not in occupied:
            return candidate


def _parse_price(raw: Any, label: str) -> float | None:
    """弹窗里的单价文本 → 数字。空 = 没填（不折算花费）；写了必须是非负数字。"""
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        raise ConfigError(
            f"{label}必须是数字（每百万 token 的价格），实际是 {text!r}",
            what_i_was_doing="校验模型服务单价",
        ) from None
    if value < 0:
        raise ConfigError(
            f"{label}不能是负数",
            what_i_was_doing="校验模型服务单价",
        )
    return value


__all__ = [
    "PROVIDER_LABELS",
    "delete_channel",
    "list_channels",
    "probe_safe",
    "save_channel",
    "set_default_channel",
]

# 防止"标签表与 provider 白名单分叉"—— 加一家 provider 时两处必须同步。
assert set(PROVIDER_LABELS) == set(SUPPORTED_PROVIDERS), (
    "PROVIDER_LABELS 与 ai/core/config.SUPPORTED_PROVIDERS 不一致："
    f"{sorted(PROVIDER_LABELS)} vs {sorted(SUPPORTED_PROVIDERS)}"
)
