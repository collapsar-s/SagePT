"""AI 助手页面的弹窗（集中一处，**必须可替换**）。

模态弹窗在离屏 E2E 里点不掉 —— 所以全部做成**模块级函数**，由页面经
`dialogs_module.xxx()` 调用（与 workflow/dialogs.py 同一条纪律）：
验收脚本替换模块属性即可接管弹窗，主链路照常驱动到底。
"""

from __future__ import annotations

from PyQt6.QtWidgets import QInputDialog, QWidget

from ...components.dialog import ConfirmDialog


def confirm_delete_session(parent: QWidget | None, *, title: str) -> bool:
    """删除会话的二次确认（需求原话："行内删除 + 二次确认"）。"""
    confirm = ConfirmDialog(
        "删除会话",
        f"确定删除「{title}」吗？\n\n会话里的消息会一并删除，此操作不可恢复。",
        danger=True,
        parent=parent,
    )
    return bool(confirm.exec())


def ask_session_name(parent: QWidget | None, *, current: str = "") -> tuple[str, bool]:
    """会话改名的输入框（**模态** —— 所以做成模块级函数，验收脚本可替换）。

    照本文件开头的纪律：模态弹窗在离屏 E2E 里点不掉、定时器也叫不醒，
    必须能被替换。返回 (名字, 是否点了确定)。
    """
    name, ok = QInputDialog.getText(
        parent, "重命名会话", "新的会话名称：", text=current)
    return name, bool(ok)
