#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全量导入自检 —— 把 app/ 下每一个模块都加载一遍。

为什么需要它：
    UI 验收脚本（audit_ui.py）主要验证「界面上能看到什么、能点什么」。
    如果某个模块被搬坏了、但界面上没有体现出来（例如只在某个分支里用到），
    验收脚本是发现不了的。本脚本补上这个盲区：有一个模块加载失败就报错。

用法：
    cd SagePT
    QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/dev/check_imports.py

退出码：0 = 全部加载成功；1 = 存在失败项。
"""
from __future__ import annotations

import importlib
import pathlib
import sys
import traceback

# 仓库根 = 本文件的上三级（scripts/dev/xxx.py -> scripts -> 仓库根）
ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

# 部分模块在导入期会构造 Qt 对象，需要一个 QApplication 实例
try:
    from PyQt6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication([])
except Exception:  # noqa: BLE001 - 无 Qt 环境时仍应能检查纯逻辑模块
    _app = None


def module_name_of(path: pathlib.Path, package_root: pathlib.Path) -> str | None:
    """把一个 .py 路径翻译成模块名；不是 app 包内的模块则返回 None。"""
    if path.name == "__init__.py":
        rel = path.parent.relative_to(package_root.parent)
    else:
        rel = path.relative_to(package_root.parent)
    parts = list(rel.with_suffix("").parts)
    if not parts:
        return None
    return ".".join(parts)


def main() -> int:
    package_root = ROOT / "app"
    if not package_root.is_dir():
        print(f"✗ 找不到 {package_root}")
        return 1

    targets: list[tuple[str, pathlib.Path]] = []
    for path in sorted(package_root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        name = module_name_of(path, package_root)
        if name:
            targets.append((name, path))

    ok, failed = [], []
    for name, path in targets:
        try:
            importlib.import_module(name)
            ok.append(name)
        except Exception as exc:  # noqa: BLE001 - 就是要报告任何异常
            failed.append((name, path, exc, traceback.format_exc()))

    print("=" * 78)
    print(f"全量导入自检 —— 共 {len(targets)} 个模块")
    print("=" * 78)
    for name, path, exc, _tb in failed:
        rel = path.relative_to(ROOT)
        print(f"✗ {name}")
        print(f"    文件：{rel}")
        print(f"    错误：{type(exc).__name__}: {exc}")

    print("-" * 78)
    print(f"成功 {len(ok)} / 失败 {len(failed)} / 合计 {len(targets)}")
    if failed:
        print("总体： 存在加载失败的模块 ❌")
        return 1
    print("总体： 全部加载成功 ✅")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
