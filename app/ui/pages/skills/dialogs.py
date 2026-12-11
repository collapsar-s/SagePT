"""技能中心页面的弹窗（集中一处，**必须可替换**）。

模态弹窗在离屏 E2E 里点不掉 —— 所以全部做成**模块级函数**，由页面经
`dialogs_module.xxx()` 调用（与 `ai_assistant/dialogs.py`、`workflow/dialogs.py`
同一条纪律）：验收脚本替换模块属性即可接管弹窗，主链路照常驱动到底。

⚠️ 调用方必须写成 `dialogs.confirm_delete_skill(...)`（**模块引用**），
不能 `from .dialogs import confirm_delete_skill` —— 后者是导入时绑定，
替换模块属性对它不生效，验收会变成"没换过"的假象。
"""

from __future__ import annotations

from PyQt6.QtWidgets import QWidget

from ...components.dialog import ConfirmDialog


def confirm_delete_skill(parent: QWidget | None, *, name: str) -> bool:
    """删除技能的二次确认。

    ⚠️ 文案里写清**后果**：删掉之后 AI 的能力清单里就没有它了 ——
    这句话比"此操作不可恢复"更有用（前者解释了为什么要犹豫一下）。
    """
    confirm = ConfirmDialog(
        "删除技能",
        f"确定删除技能「{name}」吗？\n\n"
        "删掉之后它就从 AI 能调用的能力清单里消失了，此操作不可恢复。",
        danger=True,
        parent=parent,
    )
    return bool(confirm.exec())
