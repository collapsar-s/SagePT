"""与 Go 核心通信的通道（仅本机回环）。

| 文件 | 职责 |
|---|---|
| `endpoint.py` | 发现核心在哪、暗号是什么 |
| `client.py` | 建立并持有一条 gRPC 通道，统一带令牌与超时 |
| `core_process.py` | 需要时把核心进程拉起来，退出时收干净 |
| `mapping.py` | 把后台的枚举值 / 时间翻译成界面能显示的样子 |

## 一条铁律

**界面不直连数据库，也不写任何数据文件**（设计方案 §7.1「单写者」）。
本包对 `data/` 只有读操作，且只读两样东西：`runtime/endpoint.json` 与 `runtime/ipc_token`。

## 为什么生成物单独放 `gen/`

`gen/` 下全部是从 `proto/` 生成的派生产物，**不要手改**；改契约请改 `proto/`，
然后重跑 `scripts/dev/gen_python_proto.py`。
"""

from __future__ import annotations

from .client import CoreClient, CoreUnavailable
from .endpoint import Endpoint, discover_endpoint, read_token

__all__ = [
    "CoreClient",
    "CoreUnavailable",
    "Endpoint",
    "discover_endpoint",
    "read_token",
]
