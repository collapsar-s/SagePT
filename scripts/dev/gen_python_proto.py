#!/usr/bin/env python3
"""把 `proto/core/v1/*.proto` 生成为界面侧可用的 Python 代码。

## 为什么需要这个脚本，而不是直接敲一条 protoc 命令

`protoc` 生成 Python 时会把跨文件引用写成**绝对导入**，例如 `project.proto`
里 `import "core/v1/common.proto"` 会生成：

    from core.v1 import common_pb2 as core_dot_v1_dot_common__pb2

而我们把它放在 `app/infrastructure/rpc/gen/` 下，`core` 并不是一个可导入的顶层
包 —— 直接跑会 `ModuleNotFoundError`。两种解法：

| 解法 | 代价 |
|---|---|
| 把 `gen/` 塞进 `sys.path` | 全局改动导入搜索路径，本地能找到的模块变得依赖"谁先 import 过" |
| **把生成的绝对导入改写成相对导入**（本脚本采用） | 只在生成阶段做一次文本替换，运行期没有任何额外机制 |

选后者：生成物是**派生产物**，让它在自己的包内自洽，比让运行环境迁就它更干净。

## 用法

    .venv/bin/python scripts/dev/gen_python_proto.py

契约（`proto/`）是唯一事实源；本脚本只做"翻译"，**不要手改生成物** ——
下次重跑就没了。
"""

from __future__ import annotations

import pathlib
import re
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
PROTO_DIR = ROOT / "proto"
OUT_DIR = ROOT / "app" / "infrastructure" / "rpc" / "gen"

#: 生成物所在的顶层包名（与 proto 的 `core/v1/` 目录结构对应）
GEN_PACKAGE = "core"

#: `from core.v1 import xxx_pb2 as yyy` → `from . import xxx_pb2 as yyy`
_ABS_IMPORT = re.compile(
    r"^from (core\.v1|core\.v1\.[A-Za-z0-9_]+) import ([A-Za-z0-9_]+) as ([A-Za-z0-9_]+)$",
    re.MULTILINE,
)
#: `import core.v1.xxx_pb2 as yyy` 形态（protoc 在部分版本上用这种写法）
_ABS_IMPORT_PLAIN = re.compile(
    r"^import (core\.v1\.[A-Za-z0-9_]+_pb2) as ([A-Za-z0-9_]+)$",
    re.MULTILINE,
)


def _run_protoc() -> None:
    protos = sorted((PROTO_DIR / GEN_PACKAGE / "v1").glob("*.proto"))
    if not protos:
        raise SystemExit(f"没有找到任何 .proto：{PROTO_DIR / GEN_PACKAGE / 'v1'}")

    cmd = [
        sys.executable,
        "-m",
        "grpc_tools.protoc",
        f"-I{PROTO_DIR}",
        f"--python_out={OUT_DIR}",
        f"--grpc_python_out={OUT_DIR}",
        "--pyi_out=" + str(OUT_DIR),
        *[str(p) for p in protos],
    ]
    print("$ " + " ".join(cmd))
    subprocess.run(cmd, check=True)


def _rewrite_imports() -> int:
    touched = 0
    for path in sorted(OUT_DIR.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        new = _ABS_IMPORT.sub(r"from . import \2 as \3", text)
        new = _ABS_IMPORT_PLAIN.sub(r"from . import \1 as \2", new)
        if new != text:
            path.write_text(new, encoding="utf-8")
            touched += 1
    return touched


def _ensure_packages() -> None:
    """生成物目录要有 `__init__.py`，否则相对导入不成立。"""
    base = OUT_DIR
    parts = [GEN_PACKAGE, "v1"]
    for depth in range(len(parts) + 1):
        d = base.joinpath(*parts[:depth])
        d.mkdir(parents=True, exist_ok=True)
        init = d / "__init__.py"
        if not init.exists():
            init.write_text(
                '"""protoc 生成物所在包。**不要手改**，重新生成即可覆盖。"""\n',
                encoding="utf-8",
            )


def main() -> int:
    if OUT_DIR.exists():
        shutil.rmtree(OUT_DIR)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    _run_protoc()
    _ensure_packages()
    touched = _rewrite_imports()

    files = sorted(OUT_DIR.rglob("*.py"))
    print(f"生成 {len(files)} 个文件（改写导入 {touched} 个）-> {OUT_DIR.relative_to(ROOT)}")
    for f in files:
        print("  " + str(f.relative_to(ROOT)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
