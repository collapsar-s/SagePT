"""AI 层自检：模型服务通道到底通不通。

跑法（在仓库根目录）：

    # ① 离线检查：配置读得到吗、密钥配了吗、适配器造得出来吗（不发任何网络请求）
    .venv/bin/python -m ai.selftest

    # ② 把密钥存起来（输入时不回显；--channel 省略时写默认通道）
    .venv/bin/python -m ai.selftest --set-key [--channel openai]

    # ③ 真连一次模型 —— ⚠️ 会发一次极小的真实请求，消耗一点额度
    .venv/bin/python -m ai.selftest --live [--channel openai]

## 为什么把"离线检查"和"真连一次"分成两步

因为它们的**失败含义完全不同**，而这两类失败在日志里长得几乎一样：

- 离线检查失败 = 配置问题（文件没写对、密钥没配）→ 不用怀疑网络
- `--live` 失败 = 真的连不上（网络 / 代理 / 密钥无效 / 模型名不对）

混在一起跑，用户看到"失败"根本不知道该去查哪边。分开之后，
第一步过了、第二步没过，答案就只剩一种。

## 为什么 `--live` 要显式传参才跑

它会**真的花钱**（按 token 计费）。默认替用户发一次真实请求是不礼貌的，
哪怕只花一分钱。与界面「模型配置」页的「测试」按钮共用同一个探测器
（`ai/llm/probe.py`）—— 两处看到的结果永远一致。
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from ai.core.config import (
    DEFAULT_RELATIVE_PATH,
    LOCAL_RELATIVE_PATH,
    load_channels,
    repo_root,
)
from ai.core.credentials import (
    ENV_VAR,
    channel_key_source,
    keys_path,
    load_channel_key,
    save_channel_key,
)
from ai.core.errors import AIError
from ai.llm import build_provider
from ai.llm.probe import probe_channel

#: 离线检查共 3 步（真实连通是可选的第 4 步）
_TOTAL = 3


def _data_root(root: Path) -> Path:
    return root / "data"


def _print_section(index: int, title: str) -> None:
    print(f"\n[{index}/{_TOTAL}] {title}")


def _cmd_set_key(root: Path, channel_id: str) -> int:
    """把密钥写进 data/runtime/ai.keys.json（0600）。"""
    data_root = _data_root(root)
    print(f"将写入通道 {channel_id!r} 的密钥 → {keys_path(data_root)}")
    print("（输入时不回显。直接粘贴，然后回车）")

    if sys.stdin.isatty():
        raw = getpass.getpass("密钥: ")
    else:
        # 非交互环境（管道 / CI）里 getpass 会退化并告警，这里直接读一行
        raw = sys.stdin.readline()

    if not raw.strip():
        print("❌ 什么都没输入，未做任何改动。")
        return 1

    try:
        saved = save_channel_key(data_root, channel_id, raw)
    except AIError as exc:
        print(f"❌ {exc}")
        return 1

    print(f"✅ 已写入 {saved}（权限 0600）")
    print("   `data/` 已在 .gitignore 里整目录排除，所以它不会进版本库。")
    print(f"   提示：环境变量 {ENV_VAR} 对**默认通道**优先级更高，若你设过，以环境变量为准。")
    return 0


def _run_offline_checks(root: Path) -> int:
    """跑前三步离线检查。返回退出码。"""
    data_root = _data_root(root)

    _print_section(1, "通道配置")
    try:
        channels = load_channels(root)
    except AIError as exc:  # noqa: BLE001 —— 自检要把错误原样讲给人听
        print(f"      ❌ {exc}")
        print(f"\n      默认模板应在：{root / DEFAULT_RELATIVE_PATH}")
        print(f"      本机状态在：{root / LOCAL_RELATIVE_PATH}")
        return 1
    for endpoint in channels.ordered():
        marker = "（默认）" if endpoint.channel_id == channels.default_id else ""
        print(f"      · {endpoint.describe()}{marker}")
    print("      ✅ 通过")

    _print_section(2, "密钥")
    missing: list[str] = []
    for endpoint in channels.ordered():
        is_default = endpoint.channel_id == channels.default_id
        source = channel_key_source(data_root, endpoint.channel_id, is_default=is_default)
        print(f"      · {endpoint.channel_id}: {source}")
        if source == "未配置":
            missing.append(endpoint.channel_id)
    if len(missing) == len(channels):
        print("      ❌ 一个通道的密钥都没配 —— AI 现在连不上任何模型服务。")
        print(f"         修法：在「工具与集成 → 模型配置」页给通道填密钥，")
        print(f"         或运行 `.venv/bin/python -m ai.selftest --set-key`。")
        return 1
    if missing:
        print(f"      ⚠️ {len(missing)} 个通道未配密钥（不影响其它通道使用）：{' / '.join(missing)}")
    print("      ✅ 通过")

    _print_section(3, "适配器")
    for endpoint in channels.ordered():
        is_default = endpoint.channel_id == channels.default_id
        try:
            api_key = load_channel_key(
                data_root, endpoint.channel_id, is_default=is_default, required=False
            )
            provider = build_provider(endpoint, api_key)
        except AIError as exc:
            print(f"      ❌ {endpoint.channel_id}: {exc}")
            return 1
        note = "" if api_key else "（未配密钥，仅验适配器能构造）"
        print(f"      · {endpoint.channel_id}: ✅（{provider.provider_name}）{note}")
    print("      ✅ 通过")

    return 0


def _run_live_probe(root: Path, channel_id: str) -> int:
    """真发一次极小的请求（与界面「测试」按钮同一个探测器）。"""
    data_root = _data_root(root)
    channels = load_channels(root)
    endpoint = channels.get(channel_id)
    is_default = channel_id == channels.default_id

    print(f"\n[4/4] 真实连通（--live，通道 {channel_id!r}）")
    print("      ⚠️ 这会发一次极小的真实请求，按 token 计费。")

    api_key = load_channel_key(data_root, channel_id, is_default=is_default)
    outcome = probe_channel(endpoint, api_key)

    if not outcome.ok:
        print(f"      ❌ 失败（耗时 {outcome.elapsed_seconds:.1f}s）")
        print(f"         {outcome.detail}")
        print(f"         错误码：{outcome.error_code}")
        return 1

    print(f"      ✅ 通过（耗时 {outcome.elapsed_seconds:.1f}s）")
    print(f"      {outcome.detail}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ai.selftest",
        description="SagePT AI 层自检（模型服务通道）",
    )
    parser.add_argument(
        "--set-key",
        action="store_true",
        help="交互式把某通道的密钥写入 data/runtime/ai.keys.json（0600）",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="真连一次模型服务（⚠️ 会发极小的真实请求、消耗额度）",
    )
    parser.add_argument(
        "--channel",
        default="",
        help="通道 id（省略时用默认通道）",
    )
    parser.add_argument(
        "--root",
        default=None,
        help="仓库根目录（默认自动推断）",
    )
    args = parser.parse_args(argv)

    root = Path(args.root).resolve() if args.root else repo_root()

    print("=" * 62)
    print("SagePT AI 层自检 · 模型服务通道")
    print(f"仓库根：{root}")
    print("=" * 62)

    if args.set_key:
        return _cmd_set_key(root, args.channel)

    if _run_offline_checks(root) != 0:
        print("\n结论：❌ 离线检查没过。先解决上面标 ❌ 的那一步，再跑 --live。")
        return 1

    if not args.live:
        print("\n结论：✅ 离线检查全过（配置、密钥、适配器都就位）。")
        print("      要确认真的连得上，再跑一次：")
        print("          .venv/bin/python -m ai.selftest --live")
        return 0

    return _run_live_probe(root, args.channel)


if __name__ == "__main__":
    raise SystemExit(main())
