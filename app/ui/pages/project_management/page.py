"""项目管理页面 —— 列表 ↔ 详情 的子视图切换。"""

from __future__ import annotations

from PyQt6.QtWidgets import QStackedWidget, QWidget

from ...components.dialog import ConfirmDialog
from ...components.page import AutoSizeStack  # noqa: F401  (统一从这里取用)
from ..base import BasePage
from ....services import services
from .detail_view import ProjectDetailView
from .dialogs import ProjectCreateDialog, ProjectEditDialog
from .list_view import ProjectListView


class ProjectManagementPage(BasePage):
    """项目管理。

    参考设计图 A-01 只覆盖"项目列表"；项目详情按产品规格通过内部 Tab 承载，
    因此这里用子视图切换（列表 ↔ 详情）而不是新增一级导航。
    """

    page_key = "project_management"

    def __init__(self, window: QWidget | None = None):
        super().__init__(window, scroll=False)

        self.stack = QStackedWidget()
        self.add(self.stack, 1)

        self.list_view = ProjectListView(window)
        self.list_view.openRequested.connect(self.open_project)
        self.list_view.createRequested.connect(self.create_project)
        self.list_view.editRequested.connect(self.edit_project)
        self.list_view.archiveRequested.connect(self.archive_project)
        self.list_view.restoreRequested.connect(self.restore_project)
        self.list_view.batchArchiveRequested.connect(self.batch_archive)

        self.detail_view = ProjectDetailView(window)
        self.detail_view.backRequested.connect(self.show_list)
        self.detail_view.editRequested.connect(self.edit_project)
        self.detail_view.archiveRequested.connect(self.archive_project)
        self.detail_view.restoreRequested.connect(self.restore_project)

        self.stack.addWidget(self.list_view)
        self.stack.addWidget(self.detail_view)

    # -----------------------------------------------------------------
    def open_project(self, project_id: str) -> None:
        self.detail_view.load(project_id)
        self.stack.setCurrentWidget(self.detail_view)

    def show_list(self) -> None:
        self.stack.setCurrentWidget(self.list_view)
        self.list_view.refresh()

    def create_project(self) -> None:
        """新建项目 —— 真的建，不是提示"未接入"。

        两种结果都如实反馈：成功则刷新列表（新项目立刻可见）；
        失败则原样显示后台给的原因，不吞成"操作失败"。
        """
        dialog = ProjectCreateDialog(self.window_ref)
        if not dialog.exec():
            return

        values = dialog.values()
        result = services.project.create(
            name=values["name"],
            description=values["description"],
        )

        if result.ok:
            self.toast(result.message, icon="check-circle")
            self.show_list()  # 刷新列表，新建的项目立刻可见
            # 新建的项目**立刻能在顶栏切到**：它的选项只在构造时取一次，
            # 不刷的话刚建的项目要等切主题或重启才出现（与归档同一条纪律）。
            self._reload_switchers()
            return

        self.toast(result.message, icon="alert-triangle")

    # -----------------------------------------------------------------
    def edit_project(self, project_id: str) -> None:
        """编辑项目：取现值 → 弹窗预填 → 保存 → 两个视图同步刷新。

        现值用 `get()`（单项目摘要）而不是 `detail()`（七块详情）——
        详情页的资产 / 漏洞等数据后台还没接齐，而编辑只需要项目本身这几样。
        且以后台现取为准，不用行数据：取的时候可能已经别处改过。
        """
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
        self._refresh_views(values["project_id"])

    def archive_project(self, project_id: str) -> None:
        """归档项目：先确认再动手。归档后核心会拒绝再对它建任务。"""
        name = self._project_name(project_id)
        if not self._confirm(
            f"确定归档项目「{name}」吗？",
            "归档后项目变为只读留档，不能再对它新建探测任务；"
            "随时可在列表或详情里「恢复项目」。",
        ):
            return
        result = services.project.archive(project_id=project_id)
        if not result.ok:
            self.toast(result.message, icon="alert-triangle")
            return
        self.toast(f"已归档项目「{name}」", icon="check-circle")
        self._refresh_views(project_id)

    def restore_project(self, project_id: str) -> None:
        """恢复（撤销归档）：状态改回「进行中」，同样先确认。"""
        name = self._project_name(project_id)
        if not self._confirm(f"确定恢复项目「{name}」吗？", "恢复后项目回到「进行中」，可以继续建探测任务。"):
            return
        result = services.project.update(project_id=project_id, status="进行中")
        if not result.ok:
            self.toast(result.message, icon="alert-triangle")
            return
        self.toast(f"已恢复项目「{name}」", icon="check-circle")
        self._refresh_views(project_id)

    def batch_archive(self) -> None:
        """批量归档：后台没有批量指令，逐条发（所有者已知晓逐条语义）。

        部分成功就如实说部分成功，不把失败藏进一句"已完成"里。
        """
        ids = self.list_view.selected_project_ids()
        if not ids:
            self.toast("请先勾选要归档的项目（按住 Ctrl 可多选）", icon="alert-triangle")
            return
        names = [self._project_name(pid) or pid for pid in ids]
        if not self._confirm(
            f"确定归档选中的 {len(ids)} 个项目吗？",
            "、".join(names) + " —— 归档后不能再对它们新建探测任务。",
        ):
            return
        ok_count = 0
        failed: list[str] = []
        for pid in ids:
            result = services.project.archive(project_id=pid)
            if result.ok:
                ok_count += 1
            else:
                failed.append(f"{self._project_name(pid) or pid}：{result.message}")
        if failed:
            self.toast(
                f"已归档 {ok_count}/{len(ids)} 个；失败：{'；'.join(failed)}",
                icon="alert-triangle",
            )
        else:
            self.toast(f"已归档 {ok_count} 个项目", icon="check-circle")
        self._refresh_views(None)

    # -----------------------------------------------------------------
    def _confirm(self, title: str, message: str) -> bool:
        dialog = ConfirmDialog(title, message, parent=self.window_ref)
        return bool(dialog.exec())

    def _project_name(self, project_id: str) -> str:
        project = services.project.get(project_id)
        if not project:
            return ""
        return project.get("name", "")

    def _reload_switchers(self) -> None:
        """刷新「当前项目」两个切换器的名单（新建 / 归档 / 恢复 / 改名都要调）。

        顶栏下拉的选项只在构造时取一次，不刷的话刚建 / 刚归档的项目
        要等切主题或重启才出现（看起来像"操作没生效"）。
        首页卡片的名单是**弹菜单时现取**的（2026-10-09 起改的行为），
        天然不会陈旧，这里只需要管顶栏；「当前项目」落回哪由
        `MainWindow.sync_project_context()` 统一收口。
        """
        topbar = getattr(self.window_ref, "topbar", None)
        reload_projects = getattr(topbar, "reload_projects", None)
        if callable(reload_projects):
            reload_projects()

    def _refresh_views(self, project_id: str | None) -> None:
        """列表必刷；详情若正显示这个项目也重载（状态徽标立即跟着变）。

        还要**刷新顶栏的项目下拉**：它的选项只在构造时取一次，不刷的话刚归档的
        项目会一直留在里面（要等切主题或重启），看起来像"归档没生效"。

        ⚠️ 最后还要 `sync_project_context()`：**刚归档的可能正是当前项目** ——
        顶栏换了选项（`set_options` 屏蔽信号，不会写回状态），状态却还停在那个
        已归档项目上，首页数字就还在按它统计。由窗口把上下文落回可选值
        （现在落回「全部项目」，见 `MainWindow.sync_project_context`）。
        """
        self.list_view.refresh()
        current_detail_id = self.detail_view._current_project_id()  # noqa: SLF001
        if project_id and current_detail_id == project_id:
            self.detail_view.load(project_id)
        self._reload_switchers()
        sync = getattr(self.window_ref, "sync_project_context", None)
        if callable(sync):
            sync()

    # -----------------------------------------------------------------
    def set_tab(self, index: int) -> None:
        """由侧边栏三级导航驱动时，回到列表视图。"""
        self.show_list()

    def on_enter(self) -> None:
        current = self.stack.currentWidget()
        if current is self.list_view:
            self.list_view.refresh()
