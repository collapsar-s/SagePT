"""计划任务页 —— 到点自动发扫描任务的长期定义。

对应登记簿 §102①（2026-10-26 所有者拍板「按照你的推荐」）：简单档周期 /
错过不补 / source=scheduler / 同一计划同时只跑一个实例 / 第一版只支持扫描类。

⚠️ 页面只做编排（弹窗 → 服务层 → 提示 → 刷新），判据全在核心：
保存时拦"到期必然失败"，到期时 createTaskCore 再校验一遍（纵深防御）。
"""

from __future__ import annotations

from PyQt6.QtWidgets import QWidget

from ...components.dialog import ConfirmDialog
from ...widgets.button import PrimaryButton
from ....infrastructure.providers import backend as backend_state
from ....services import services
from ..base import BasePage
from .dialogs import PlanFormDialog
from .list_view import PlanListView


class PlansPage(BasePage):
    """计划任务页（导航：工作台 · 计划任务）。"""

    page_key = "plans"

    def __init__(self, window: QWidget | None = None):
        super().__init__(window, scroll=False)

        new_btn = PrimaryButton("新建计划", icon="plus")
        self.add_header(
            "计划任务",
            description="把一次扫描配置成长期任务：到点由核心自动发起（错过不补，原因如实记录）。",
            actions=[new_btn],
        )
        new_btn.clicked.connect(self._on_new_plan)

        self.plan_list = PlanListView(window)
        self.plan_list.editRequested.connect(self._on_edit_plan)
        self.plan_list.toggleRequested.connect(self._on_toggle_plan)
        self.plan_list.deleteRequested.connect(self._on_delete_plan)
        self.add(self.plan_list, 1)

    # -----------------------------------------------------------------
    def on_enter(self) -> None:
        if backend_state.BACKEND_READY:
            self.plan_list.refresh()

    def focus_plan(self, plan_id: str) -> bool:
        """跨页跳转：按真实计划编号定位到对应行（搜索框显示其名称）。"""
        if not backend_state.BACKEND_READY:
            return False
        try:
            rows = services.plan.list()
        except Exception:
            rows = []
        name = next((str(row.get("name") or "") for row in rows
                     if str(row.get("id") or "") == str(plan_id)), "")
        if not name:
            return False
        self.plan_list.set_search_text(name)
        return True

    # -----------------------------------------------------------------
    def _require_backend(self) -> bool:
        if not backend_state.BACKEND_READY:
            self.toast("核心未连接，暂时无法操作计划任务", icon="alert-triangle")
            return False
        return True

    def _project_id(self, project_name: str = "") -> str:
        """The plan inherits the scoped window project; names are display-only."""

        del project_name
        workspace = getattr(self.window_ref, "workspace", None)
        return workspace.project_id if workspace is not None else ""

    def _on_new_plan(self) -> None:
        if not self._require_backend():
            return
        dialog = PlanFormDialog(self.window_ref)
        if not dialog.exec():
            return
        values = dialog.values()
        project_id = str(values.get("project_id") or self._project_id())
        if not project_id:
            self.toast("所选项目不存在或已归档", icon="alert-triangle")
            return
        result = services.plan.upsert(
            name=values["name"],
            project_id=project_id,
            tool=values["tool"],
            target=values["target"],
            ports=values.get("ports") or [],
            schedule_kind=values["schedule_kind"],
            schedule_value=values["schedule_value"],
            enabled=values["enabled"],
        )
        if result.ok:
            self.toast(result.message, icon="check-circle")
            self.plan_list.refresh()
            return
        self.toast(result.message, icon="alert-triangle")

    def _on_edit_plan(self, row: dict) -> None:
        if not self._require_backend():
            return
        dialog = PlanFormDialog(self.window_ref, plan=row)
        if not dialog.exec():
            return
        values = dialog.values()
        project_id = str(values.get("project_id") or self._project_id())
        if not project_id:
            self.toast("所选项目不存在或已归档", icon="alert-triangle")
            return
        result = services.plan.upsert(
            id=row["id"],
            name=values["name"],
            project_id=project_id,
            tool=values["tool"],
            target=values["target"],
            ports=values.get("ports") or [],
            schedule_kind=values["schedule_kind"],
            schedule_value=values["schedule_value"],
            enabled=values["enabled"],
        )
        if result.ok:
            self.toast(result.message, icon="check-circle")
            self.plan_list.refresh()
            return
        self.toast(result.message, icon="alert-triangle")

    def _on_toggle_plan(self, row: dict) -> None:
        if not self._require_backend():
            return
        # 启停 = 只翻 enabled，其余定义原样提交（核心改了周期才重算 next_run）。
        result = services.plan.upsert(
            id=row["id"],
            name=row["name"],
            project_id=row["project_id"],
            tool=row["tool"],
            target=row["target"],
            ports=row.get("ports") or [],
            schedule_kind=row["schedule_kind"],
            schedule_value=row["schedule_value"],
            enabled=not row["enabled"],
        )
        if result.ok:
            verb = "已启用" if not row["enabled"] else "已停用"
            self.toast(f"{verb}计划「{row['name']}」", icon="check-circle")
            self.plan_list.refresh()
            return
        self.toast(result.message, icon="alert-triangle")

    def _on_delete_plan(self, row: dict) -> None:
        if not self._require_backend():
            return
        dialog = ConfirmDialog(
            "删除计划",
            f"确定删除计划「{row['name']}」吗？\n\n"
            "它发过的任务都还在任务中心（历史一条不动）；"
            "正在跑的那条不受影响，要停请去任务中心取消。",
            confirm_text="删除",
            danger=True,
            parent=self.window_ref,
        )
        if not dialog.exec():
            return
        result = services.plan.delete(row["id"])
        if result.ok:
            self.toast(result.message, icon="check-circle")
            self.plan_list.refresh()
            return
        self.toast(result.message, icon="alert-triangle")
