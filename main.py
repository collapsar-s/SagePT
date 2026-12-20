#!/usr/bin/env python3
"""SagePT 桌面客户端启动入口。

运行方式：
    cd SagePT
    python main.py

## 启动顺序里有一件事不能省

**先接后端，再建界面。** 界面在构造时就会去取数（首页统计、项目名单…），
如果那一刻还没接上后端，它拿到的就是空数据、显示成"功能未完成开发"；
之后再接上，界面**不会自动重画** —— 使用者会看到"核心明明起来了、界面还是空的"。

所以顺序固定为：`connect_backend()` → `MainWindow()`。
"""

from __future__ import annotations

import sys
from pathlib import Path

# 允许在任意工作目录下以 `python /path/to/SagePT/main.py` 启动
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PyQt6.QtWidgets import QApplication  # noqa: E402

from app.core import config  # noqa: E402
from app.infrastructure import bootstrap  # noqa: E402
from app.infrastructure import logging as applog  # noqa: E402
from app.ui.shell import MainWindow  # noqa: E402
from app.ui.shell.workspace_context import install_workspace_event_context  # noqa: E402
from app.ui.theme import apply_theme  # noqa: E402


def main() -> int:
    # ★ 界面日志（2026-10-23）：**第一件事就是开日志**。
    # 之后任何一步崩了都有堆栈可查 —— 改造前界面崩了什么都不留，
    # 使用者只会说"它闪退了"，我们手上没有任何线索。
    #
    # ⚠️ 开不起来不拦启动（`data/logs/app/` 不可写时返回空串）：
    #    日志是增强件，不是前置条件。如实提示一句即可。
    log_path = applog.init()
    applog.install_excepthook()
    applog.get_logger().info(
        "界面启动 · 数据目录 %s · 日志文件 %s", config.DATA_DIR, log_path or "（未启用）")

    app = QApplication(sys.argv)
    install_workspace_event_context(app)
    app.setApplicationName(config.APP_NAME)
    app.setOrganizationName(config.ORG_NAME)
    app.setOrganizationDomain(config.ORG_DOMAIN)

    # Fusion 样式对 QSS 的支持最完整，保证 Design System 在各平台表现一致
    app.setStyle("Fusion")
    apply_theme(app)

    # 接后端。**连不上不是错误，是一种正常状态**（界面照旧显示"功能未完成开发"），
    # 所以这里拿到的是状态而不是异常。原因会记进 backend.BACKEND_ERROR，
    # 界面侧据此如实说明"为什么是空的"。
    status = bootstrap.connect_backend()
    print(f"[ui] {status.describe()}")
    # 连没连上要落进日志：这是事后判断"那天为什么界面是空的"的第一凭据。
    applog.get_logger().info("后端连接：%s", status.describe())
    if not log_path:
        print(f"[ui] ⚠️ 界面日志未启用（{applog.log_dir()} 不可写）—— 本次不落文件")

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
