"""智能体页面 —— 左：Agent 列表 / 右：Agent 详情（概览 / 配置 / 运行轨迹）。

对应设计方案 §6.3.4（子模块三：智能体）+ §7.3.8.2（落地口径，裁定 C-41）。

## 这一页的能力边界（2026-09-28 接真，如实写明）

- ✅ **建 · 改 · 运行 · 中止 · 触顶确认 · 高危预检确认 · 看轨迹**，全部是真数据真写入
  （核心 `AgentService`，写路径走审计三段式）。
- ✅ 运行是**流式**的：它每调用一次工具、每吐一段话，运行弹窗里实时可见；
  轨迹随工具结果增量落库，中途关掉弹窗运行照常跑完。
- ⚠️ 「它真的会自己跑完」只有真模型能证明 —— 单测与端到端用的是假模型对端。

## 编排位置（与技能中心同一做法）

视图只**发信号**（保存 / 运行 / 看轨迹），真正调服务、守卫、报结果都在本页。
⚠️ 核心没连上时一律**不写不跑**（`backend_state.BACKEND_READY` 守卫）——
那时写下去只会拿到空形状，界面会把"没保存 / 没跑"显示成"成了"。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QSplitter, QWidget

from ...widgets.button import PrimaryButton
from ...components.page import PageHeader
from ..base import BasePage
from ....infrastructure.providers import backend as backend_state
from ....infrastructure.rpc.client import CoreUnavailable
from ....services import services
from . import dialogs
from .detail_view import AgentDetailView, TAB_TITLES
from .list_panel import AgentListPanel

_SPLIT_SIZES = [272, 940]


class AgentsPage(BasePage):
    """智能体。"""

    page_key = "agents"

    def __init__(self, window: QWidget | None = None):
        super().__init__(window, scroll=False)

        create_btn = PrimaryButton("新建 Agent", icon="plus")
        create_btn.clicked.connect(self._on_create)
        self.header = PageHeader(
            "智能体",
            description="Agent 负责自主规划、选择技能、执行任务并分析结果。"
                        "它通过技能调用工具，通过任务中心落库，不直接接触目标与数据库。",
            actions=[create_btn],
        )
        self.add(self.header)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setObjectName("ChatSplitter")
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(1)

        self.agent_list = AgentListPanel(window)
        self.agent_list.setMinimumWidth(232)
        self.detail_view = AgentDetailView(window)
        self.detail_view.setMinimumWidth(520)

        splitter.addWidget(self.agent_list)
        splitter.addWidget(self.detail_view)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes(_SPLIT_SIZES)
        self.splitter = splitter
        self.add(splitter, 1)

        # ---------------- 信号 ----------------
        self.agent_list.agentSelected.connect(self._on_agent_selected)
        self.detail_view.saveRequested.connect(self._on_save)
        self.detail_view.runRequested.connect(self._on_run)
        self.detail_view.resumeRunRequested.connect(self._on_resume_run)
        self.detail_view.traceRequested.connect(self._on_trace)
        self.detail_view.deleteRequested.connect(self._on_delete)

    # -----------------------------------------------------------------
    def _on_agent_selected(self, agent_id: str) -> None:
        self.detail_view.load(agent_id)

    def _on_create(self) -> None:
        """页头「新建 Agent」：右侧切到配置 Tab 并清空成新建状态（不写任何东西）。"""
        self.detail_view.start_new()
        self.detail_view.tabs.set_current(TAB_TITLES.index("配置"))
        self.toast("填好名称、目标与约束，绑上技能，点「保存 Agent」才会创建")

    def set_tab(self, index: int) -> None:
        """侧边栏三级导航「Agent」→ 定位到详情内部 Tab。"""
        if 0 <= index < self.detail_view.tabs.count():
            self.detail_view.tabs.set_current(index)

    # -----------------------------------------------------------------
    # 写路径（视图只发信号，编排都在这里）
    # -----------------------------------------------------------------
    def _require_backend(self, what: str) -> bool:
        """写 / 跑之前的守卫：核心没连上就别动（动了只会拿到空形状）。"""
        if backend_state.BACKEND_READY:
            return True
        self.toast(f"{what}：未连接核心，本次操作没有生效")
        return False

    def _on_save(self, fields: dict) -> None:
        if not self._require_backend("保存 Agent"):
            return
        try:
            result = services.agent.upsert(**fields)
        except CoreUnavailable as exc:
            self.toast(f"保存 Agent 失败：{exc}")
            return
        name = result["agent"]["name"]
        self.toast(f"Agent「{name}」已{'创建' if result['created'] else '保存'}")
        self.agent_list.reload()
        # 保存完停在刚保存的那条上（不要跳回空态，使用者多半还要接着运行）。
        self.agent_list.select(result["agent"]["id"])
        self.detail_view.load(result["agent"]["id"])

    def _on_run(self, agent_id: str) -> None:
        """「运行」：弹运行窗（流式 + 中止 + 触顶确认），关闭后刷新列表与轨迹。"""
        if not agent_id:
            self.toast("先保存这个 Agent 才能运行")
            return
        if not self._require_backend("运行 Agent"):
            return
        dialog = dialogs.AgentRunDialog(
            self.window_ref,
            agent={"name": self.detail_view._title.text() or agent_id},
            run_callable=lambda *a, **k: services.agent.run(*a, **k),
            resume_callable=lambda run_id, **k: services.agent.resume(run_id, **k),
            abort_callable=lambda run_id: services.agent.abort(run_id),
            projects=[],
        )
        dialog.exec()
        if dialog.was_running():
            self.agent_list.reload()
            self.detail_view.load(agent_id)
            self.detail_view.reload_runs()

    def _on_resume_run(self, run_id: str) -> None:
        """打开一条等待确认的运行：高危预检必须先点「确认并启动」。"""
        if not run_id or not self._require_backend("继续运行 Agent"):
            return
        try:
            run = services.agent.trace(run_id)
        except CoreUnavailable as exc:
            self.toast(f"读取待确认运行失败：{exc}")
            return
        if run is None:
            self.toast("找不到这次运行的记录")
            return
        agent_id = str(run.get("agent_id") or self.detail_view.agent_id() or "")
        dialog = dialogs.AgentRunDialog(
            self.window_ref,
            agent={"name": str(run.get("agent_name") or agent_id)},
            run_callable=lambda *a, **k: services.agent.run(*a, **k),
            resume_callable=lambda rid, **k: services.agent.resume(rid, **k),
            abort_callable=lambda rid: services.agent.abort(rid),
            projects=[],
            existing_run=run,
        )
        dialog.exec()
        if dialog.was_running():
            self.agent_list.reload()
            if agent_id:
                self.detail_view.load(agent_id)
            self.detail_view.reload_runs()

    def _on_delete(self, agent_id: str, name: str) -> None:
        """「删除」：二次确认 → 调核心真删 → 列表刷新 → 选中回退或回空态。

        口径（2026-10-26 所有者裁定，与核心侧一致）：
        · 确认弹窗**写清后果**（配置没了、运行记录留着）；
        · 还有没跑完的运行 → 核心拒绝，这里把它的原话转给使用者（先中止再删）；
        · 删完不跳空态给自己看：**优先选下一条**接着看，只剩空列表才回空态。
        """
        if not self._require_backend("删除智能体"):
            return
        # ⚠️ 经**模块属性**调（不是 from ... import）：验收要能把它换掉。
        if not dialogs.confirm_delete_agent(self.window_ref, name=name):
            return
        try:
            result = services.agent.delete(agent_id)
        except CoreUnavailable as exc:
            # 核心的拒绝文案本身就是人话（"还有 N 条运行没结束，先中止再删除"），
            # 原样转出去，别再套一层"删除失败："把它想说的话埋掉。
            self.toast(f"删除智能体失败：{exc}")
            return
        self.toast(f"智能体「{result.get('name') or name}」已删除")
        self.agent_list.reload()
        self._select_after_delete(agent_id)

    def _select_after_delete(self, deleted_id: str) -> None:
        """删完把选中挪到一条还在的；一条都没有就清成空态（不显示"未找到"）。"""
        rows = self.agent_list.agents()
        if not rows:
            self.detail_view.clear()
            return
        # 优先落到**当前看得见**的第一条（左侧有搜索词时，被筛掉的条目
        # 出现在右栏会让人以为"筛选里有它"）。都被筛掉就退回整表第一条 ——
        # 那至少是一条真记录，比对着空态说"还没有智能体"更诚实。
        ids = self.agent_list.visible_ids() or [rows[0]["id"]]
        target = ids[0]
        self.agent_list.select(target)
        self.detail_view.load(target)

    def _on_trace(self, run_id: str) -> None:
        """「查看轨迹」：读一次运行的完整记录（只读弹窗）。"""
        if not self._require_backend("查看运行轨迹"):
            return
        try:
            run = services.agent.trace(run_id)
        except CoreUnavailable as exc:
            self.toast(f"读取运行轨迹失败：{exc}")
            return
        if run is None:
            self.toast("找不到这次运行的记录")
            return
        dialogs.AgentTraceDialog(self.window_ref, run).exec()

    def open_run_trace(self, run_id: str) -> None:
        """跨页跳转：打开指定智能体运行的轨迹。"""
        self._on_trace(run_id)

    # -----------------------------------------------------------------
    def on_enter(self) -> None:
        self.agent_list.reload()
        current = self.agent_list.current_id()
        if current:
            self.detail_view.load(current)
        elif self.detail_view.agent_id():
            # 列表空了（或未连接）：详情别再显示上一条的残影
            self.detail_view.load(self.detail_view.agent_id())
        elif backend_state.BACKEND_READY and not self.agent_list.agents():
            # 库里一条都没有：给"还没有智能体"的空态，别留一张空白的详情页。
            # ⚠️ 只在核心连上时才这么判 —— 没连上时列表也是空的，
            # 那时说"还没有智能体"是假话（真相是"不知道"）。
            self.detail_view.clear()
