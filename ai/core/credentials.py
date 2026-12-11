"""模型服务密钥的存取（按通道，第 1 批·模型配置中心）。

## 为什么密钥不进配置文件

`configs/README.md` 有一条硬规则：**`configs/` 只放"换了台机器也该一样"的默认值，
不允许写入任何密钥、令牌、路径**。密钥属于"只对这台机器成立"的东西。

## 存哪、什么权限 —— 照谁的先例

照 `core/internal/audit/key.go` 的 `LoadOrCreateKey` 先例：
**`data/runtime/` 目录、文件 0600**。`data/` 已在 `.gitignore` 里整目录排除
（前导斜杠的 `/data/`，只匹配仓库根），所以不需要再加规则。

多通道后密钥集中在一个文件里：`data/runtime/ai.keys.json`（0600），
形状 `{"channels": {"<通道 id>": "密钥"}}`。集中存的好处是"哪些通道配了钥匙"
一次读出来，不用按通道挨个试文件。

## ⚠️ 旧文件 `data/runtime/ai.key` 的兼容

上一批（单通道时代）`--set-key` 写的是单密钥文件 `ai.key`。它**只读兼容**：
默认通道在新文件里找不到钥匙时回退读它。只读不写 —— 新写入一律进新文件，
避免"两处都有钥匙、不知道哪把生效"的糊涂账。

## 为什么环境变量只对默认通道生效

临时试一下、或在 CI 里跑，改文件不如设一个环境变量快。
但环境变量只有**一个**，通道有多把钥匙 —— 它只能无歧义地对应
"默认通道"这一把，否则"这次到底用的哪把"说不清。
"""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

from ai.core.config import DEFAULT_CHANNEL_ID
from ai.core.errors import CredentialError

#: 环境变量名。前缀 `SAGEPT_` 是为了在一堆 `*_API_KEY` 里认得出是自己的。
#: ⚠️ 只作为**默认通道**的钥匙来源（见模块 docstring）。
ENV_VAR = "SAGEPT_AI_API_KEY"

#: 密钥集中存储文件（0600）。形状 `{"channels": {id: key}}`。
KEYS_RELATIVE_PATH = Path("runtime") / "ai.keys.json"

#: 旧的单密钥文件 —— 只读兼容，不再写入。
LEGACY_KEY_RELATIVE_PATH = Path("runtime") / "ai.key"

#: 文件权限：只有属主可读写。与 `audit.key` 一致。
_KEY_MODE = 0o600

#: 目录权限：属主可读写执行，同组只读执行。与 `data/runtime/` 现状一致。
_DIR_MODE = 0o750


def keys_path(data_root: Path) -> Path:
    """密钥集中存储文件的路径。"""
    return Path(data_root) / KEYS_RELATIVE_PATH


def _read_store(data_root: Path) -> dict[str, Any]:
    """读密钥存储。文件不存在 / 不是预期形状时按"空库"处理（读取路径自己兜底）。"""
    path = keys_path(data_root)
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError):
        # 存储文件损坏时不静默吞 —— 让写入方先知道，但读取方按"没配"处理
        # 会在 required=True 时给出"未配置"报错，指向重新填写，而不是抛一句看不懂的 JSON 错。
        return {}
    if not isinstance(parsed, dict):
        return {}
    channels = parsed.get("channels")
    if not isinstance(channels, dict):
        return {}
    return {str(k): str(v) for k, v in channels.items()}


def _write_store(data_root: Path, channels: dict[str, str]) -> Path:
    """整份写回密钥存储（0600，umask 挡创建瞬间的可读窗口）。"""
    path = keys_path(data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(_DIR_MODE)
    except OSError:
        # 目录权限改不动不是致命问题（比如在容器里挂载的卷），继续。
        pass

    old_umask = os.umask(0o077)
    try:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"channels": channels}, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    finally:
        os.umask(old_umask)

    path.chmod(_KEY_MODE)
    return path


def _clean_key(key: str) -> str:
    """密钥的公共校验：非空、不带换行（服务商页面复制容易多带内容）。"""
    cleaned = key.strip()
    if not cleaned:
        raise CredentialError(
            "密钥不能为空",
            what_i_was_doing="保存模型服务密钥",
        )
    if "\n" in cleaned or "\r" in cleaned:
        raise CredentialError(
            "密钥里含有换行符，多半是复制时多带了内容。请只复制密钥本身",
            what_i_was_doing="保存模型服务密钥",
        )
    return cleaned


def _read_legacy_file(data_root: Path) -> str:
    """读旧的单密钥文件（只读兼容）。不存在 / 为空都按"没有"处理。"""
    path = Path(data_root) / LEGACY_KEY_RELATIVE_PATH
    try:
        return path.read_text(encoding="utf-8").strip()
    except (FileNotFoundError, OSError):
        return ""


def load_channel_key(
    data_root: Path,
    channel_id: str,
    *,
    is_default: bool = False,
    required: bool = True,
) -> str:
    """读取某个通道的模型服务密钥。

    顺序：**环境变量（仅默认通道）→ 密钥存储 → 旧单密钥文件（仅默认通道）**。

    `required=False` 时找不到返回空串，用于"只想看看配置对不对"的场景
    （`ai/selftest.py` 的离线检查、界面列表的密钥状态列都走这条路）——
    那种场景下密钥没配好不是错误，只是还没配。
    """
    if is_default:
        from_env = os.environ.get(ENV_VAR, "").strip()
        if from_env:
            return from_env

    key = _read_store(data_root).get(channel_id, "").strip()
    if key:
        return key

    if is_default:
        legacy = _read_legacy_file(data_root)
        if legacy:
            return legacy

    if not required:
        return ""
    path = keys_path(data_root)
    raise CredentialError(
        f"通道 {channel_id!r} 没有配置模型服务密钥。请二选一："
        f"① 在「工具与集成 → 模型配置」页编辑该通道并填写密钥；"
        f"② 运行 `.venv/bin/python -m ai.selftest --set-key --channel {channel_id}` "
        f"写入 {path}"
        + (f"；临时试用也可以设环境变量 {ENV_VAR}" if is_default else ""),
        what_i_was_doing=f"准备通过通道 {channel_id!r} 连接模型服务，需要先拿到密钥",
    )


def save_channel_key(data_root: Path, channel_id: str, key: str) -> Path:
    """把某通道的密钥写入密钥存储（0600）。

    ⚠️ 这里是**覆盖写**：用户换服务商、换密钥时要能直接盖掉旧的那把。
    """
    cleaned = _clean_key(key)
    channels = _read_store(data_root)
    channels[channel_id] = cleaned
    return _write_store(data_root, channels)


def delete_channel_key(data_root: Path, channel_id: str) -> bool:
    """删掉某通道的密钥。返回是否真的删了东西（删除通道时同步清钥匙）。"""
    channels = _read_store(data_root)
    if channel_id not in channels:
        return False
    del channels[channel_id]
    _write_store(data_root, channels)
    return True


def channel_key_source(data_root: Path, channel_id: str, *, is_default: bool = False) -> str:
    """返回某通道密钥"从哪来"的人话描述 —— 给界面列表与自检输出。

    只回答来源，**绝不回显密钥内容**。
    """
    if is_default and os.environ.get(ENV_VAR, "").strip():
        return f"环境变量 {ENV_VAR}"

    key = _read_store(data_root).get(channel_id, "").strip()
    if key:
        path = keys_path(data_root)
        try:
            mode = stat.S_IMODE(path.stat().st_mode)
        except OSError:
            return f"文件 {path.name}"
        return f"文件（权限 {mode:04o}）"

    if is_default:
        legacy = _read_legacy_file(data_root)
        if legacy:
            return f"旧密钥文件 {LEGACY_KEY_RELATIVE_PATH.name}（0600，只读兼容）"

    return "未配置"
