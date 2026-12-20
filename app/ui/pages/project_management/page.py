"""平台项目中心 —— 项目元数据管理与进入工作空间。"""

from __future__ import annotations

from PyQt6.QtWidgets import QWidget

from ...components.dialog import ConfirmDialog
from ..base import BasePage
from ....services import services
from ....services.workspace import WorkspaceController
from .dialogs import ProjectCreateDialog, ProjectEditDialog
from .list_view import ProjectListView


class ProjectManagementPage(BasePage):
    """Platform entry: manage metadata and open a project into a workspace."""

    page_key = "project_management"

    def __init__(self, window: QWidget | None = None):
        super().__init__(
            window,
            scroll=False,
            margins=(0, 0, 0, 0),
            spacing=0,
        )

        self.list_view = ProjectListView(window)
        self.notice = self.list_view.notice
        self.list_view.openRequested.connect(self.open_project)
        self.list_view.createRequested.connect(self.create_project)
        self.list_view.editRequested.connect(self.edit_project)
        self.list_view.archiveRequested.connect(self.archive_project)
        self.list_view.restoreRequested.connect(self.restore_project)
        self.list_view.batchArchiveRequested.connect(self.batch_archive)
        self.add(self.list_view, 1)

    # ------------------------------------------------------------------
    def set_workspace_notice(self, reason: str) -> None:
        self.list_view.set_workspace_notice(reason)

    # ------------------------------------------------------------------
    def _open_project(self, project_id: str, name: str) -> bool:
        opener = getattr(self.window_ref, "open_project", None)
        if not callable(opener):
            self.toast("当前窗口不支持打开项目", icon="alert-triangle")
            self.set_workspace_notice("当前窗口不支持打开项目")
            return False
        ok = bool(opener(project_id, name))
        if not ok:
            workspace = getattr(self.window_ref, "workspace", None)
            reason = ""
            if workspace is not None:
                reason = workspace.snapshot().reason
            try:
                self.set_workspace_notice(reason or "打开项目失败，请稍后重试")
            except RuntimeError:
                pass
        return ok

    def open_project(self, project_id: str) -> None:
        project = services.project.get(project_id)
        name = str((project or {}).get("name") or "")
        self._open_project(project_id, name)

    def create_project(self) -> None:
        dialog = ProjectCreateDialog(self.window_ref)
        if not dialog.exec():
            return
        values = dialog.values()
        result = services.project.create(
            name=values["name"],
            description=values["description"],
        )
        if not result.ok:
            self.set_workspace_notice(result.message)
            self.toast(result.message, icon="alert-triangle")
            return

        project_id = str(result.data.get("project_id") or "")
        name = str(result.data.get("name") or values["name"])
        if not project_id:
            message = "项目已创建，但核心没有返回项目编号，无法打开工作空间"
            self.set_workspace_notice(message)
            self.toast(message, icon="alert-triangle")
            return

        self.set_workspace_notice("")
        self.list_view.refresh()
        # 创建成功后直接使用现有 open_project 打开新项目。
        if self._open_project(project_id, name):
            self.toast(result.message, icon="check-circle")

    def edit_project(self, project_id: str) -> None:
        project = services.project.get(project_id)
        if not project:
            self.toast("找不到该项目", icon="alert-triangle")
            return
        dialog = ProjectEditDialog(project, self.window_ref)
        if not dialog.exec():
            return
        values = dialog.values()
        result = services.project.update(
            project_id=values["project_id"],
            name=values["name"],
            description=values["description"],
            status=values["status"],
        )
        if not result.ok:
            self.toast(result.message, icon="alert-triangle")
            return
        self.toast(result.message, icon="check-circle")
        if values.get("status") == "已归档":
            self._archive_invalidated(project_id)
            return
        self._sync_current_project_name(project_id, str(values.get("name") or ""))
        self._refresh_views()

    def archive_project(self, project_id: str) -> None:
        name = self._project_name(project_id)
        if not self._confirm(
            f"确定归档项目「{name}」吗？",
            "归档会立即使该项目在所有窗口中的工作空间失效，"
            "不能继续建任务或操作业务数据；之后可在项目目录中恢复，再显式重新打开。",
        ):
            return
        result = services.project.archive(project_id=project_id)
        if not result.ok:
            self.toast(result.message, icon="alert-triangle")
            return
        self.toast(f"已归档项目「{name}」", icon="check-circle")
        self._archive_invalidated(project_id)

    def restore_project(self, project_id: str) -> None:
        name = self._project_name(project_id)
        if not self._confirm(
            f"确定恢复项目「{name}」吗？",
            "恢复后项目回到「进行中」；之前已失效的工作空间不会自动打开，需要重新选择并打开。",
        ):
            return
        result = services.project.update(project_id=project_id, status="进行中")
        if not result.ok:
            self.toast(result.message, icon="alert-triangle")
            return
        self.toast(f"已恢复项目「{name}」，请重新打开项目", icon="check-circle")
        self._refresh_views()

    def batch_archive(self) -> None:
        ids = self.list_view.selected_project_ids()
        if not ids:
            self.toast("请先勾选要归档的项目", icon="alert-triangle")
            return
        names = [self._project_name(pid) or pid for pid in ids]
        if not self._confirm(
            f"确定归档选中的 {len(ids)} 个项目吗？",
            "、".join(names) + " —— 归档后它们在所有窗口的工作空间立即失效。",
        ):
            return
        archived: list[str] = []
        failed: list[str] = []
        for pid in ids:
            result = services.project.archive(project_id=pid)
            if result.ok:
                archived.append(pid)
            else:
                failed.append(f"{self._project_name(pid) or pid}：{result.message}")
        if archived:
            workspace = getattr(self.window_ref, "workspace", None)
            current_id = workspace.project_id if workspace is not None else ""
            for pid in archived:
                WorkspaceController.invalidate_project_everywhere(
                    pid, "项目已归档，先在项目中心恢复再重新打开"
                )
            if current_id in archived:
                return
        if failed:
            self.toast(
                f"已归档 {len(archived)}/{len(ids)} 个；失败：{'；'.join(failed)}",
                icon="alert-triangle",
            )
        elif archived:
            self.toast(f"已归档 {len(archived)} 个项目", icon="check-circle")
        self.list_view.set_batch_mode(False)
        self._refresh_views()

    # ------------------------------------------------------------------
    def _archive_invalidated(self, project_id: str) -> None:
        workspace = getattr(self.window_ref, "workspace", None)
        active_id = workspace.project_id if workspace is not None else ""
        WorkspaceController.invalidate_project_everywhere(
            project_id, "项目已归档，先在项目中心恢复再重新打开"
        )
        if active_id != project_id:
            self._refresh_views()

    def _sync_current_project_name(self, project_id: str, name: str) -> None:
        workspace = getattr(self.window_ref, "workspace", None)
        if workspace is not None and workspace.project_id == project_id and name:
            updater = getattr(workspace, "update_project_name", None)
            if callable(updater):
                updater(name)
            topbar = getattr(self.window_ref, "topbar", None)
            if topbar is not None:
                topbar.set_project(name, project_id)
            sidebar = getattr(self.window_ref, "sidebar", None)
            if sidebar is not None:
                sidebar.set_workspace(workspace.snapshot())

    def _confirm(self, title: str, message: str) -> bool:
        return bool(ConfirmDialog(title, message, parent=self.window_ref).exec())

    def _project_name(self, project_id: str) -> str:
        project = services.project.get(project_id)
        return str((project or {}).get("name") or "")

    def _refresh_views(self) -> None:
        self.list_view.refresh()
        topbar = getattr(self.window_ref, "topbar", None)
        reload_projects = getattr(topbar, "reload_projects", None)
        if callable(reload_projects):
            reload_projects()

    def on_enter(self) -> None:
        self.list_view.refresh()
        workspace = getattr(self.window_ref, "workspace", None)
        if workspace is not None:
            snapshot = workspace.snapshot()
            if not snapshot.is_open:
                self.set_workspace_notice(snapshot.reason)
