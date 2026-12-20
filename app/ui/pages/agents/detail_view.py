"""智能体 · 右栏 Agent 详情。

详情通过内部 Tab 承载：概览 / 配置 / 运行轨迹。

## ⚠️ 本页没有的东西（都是有意没有，别加回来）

- **「权限等级 / 作用范围 / 出站策略」三个格子**（P0-1，2026-09-28 所有者裁定删除）：
  那些机制已按 C-30 / C-31 整体移除；「权限等级」与「选技能」是同一件事的两种说法
  —— 绑定哪些技能，Agent 就只能用哪些能力。
- **「绑定知识库」栏**（P0-3）：知识库未建，放了就是永远选不到东西的下拉。

## 编排位置

视图只发信号（saveRequested / runRequested / resumeRunRequested / traceRequested / deleteRequested），
调服务、弹确认、报结果都在 page.py —— 与技能中心同一做法。
"""

from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from ...widgets.badge import StatusBadge, Tag
from ...widgets.banner import Banner
from ...widgets.base import IconBox, stretch_spacer
from ...widgets.button import DangerButton, PrimaryButton, SecondaryButton
from ...components.card import Card
from ...components.descriptions import Descriptions
from ...components.forms import FormField
from ...widgets.inputs import Select, TextArea, TextInput
from ...widgets.switch import Switch
from ...components.page import ScrollPane
from ...widgets.tabs import Tabs
from ...theme import tokens
from ....infrastructure.providers.specs.agents import (
    AGENT_RUN_STATUS_TONE,
    AGENT_SKILL_BINDING_TONE,
    DEFAULT_MAX_STEPS,
    DEFAULT_RUN_TIMEOUT,
    DEFAULT_STEP_TIMEOUT,
    DEFAULT_TOOL_CALL_LIMIT,
    MAX_STEP_OPTIONS,
    RETRY_OPTIONS,
    DEFAULT_MAX_RETRIES,
    RUN_TIMEOUT_OPTIONS,
    STEP_TIMEOUT_OPTIONS,
    TOOL_CALL_LIMIT_OPTIONS,
)

TAB_TITLES = ["概览", "配置", "运行轨迹"]

#: 通道下拉里"用默认通道"那一项（对应空值 —— 与对话的 channel_id 同一口径）
_CHANNEL_DEFAULT = "默认通道（模型配置页可改）"


def clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


class AgentDetailView(ScrollPane):
    """单个 Agent 的详情（含新建模式：配置 Tab 清空待填）。"""

    saveRequested = pyqtSignal(dict)
    runRequested = pyqtSignal(str)
    #: 对「等待确认」的运行继续跑；高危预检运行用它完成人工确认后启动。
    resumeRunRequested = pyqtSignal(str)
    traceRequested = pyqtSignal(str)
    #: 请求删除 —— 带**编号与名字**（确认弹窗的文案要用名字；
    #: 页面层不该为了这句话再去反查一遍）。改名/删除都由页面层编排。
    deleteRequested = pyqtSignal(str, str)

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        # 左/上/下留出呼吸空隙（此前 0 边距，标题与 Tab 直接贴着分栏线和面板顶）；
        # 右侧保持 0 —— 卡片右缘与页面统一留白对齐，不比左列表多缩一截
        super().__init__(margins=(12, 12, 0, 12), parent=parent)
        self.window_ref = window
        self._agent: dict[str, Any] | None = None
        self._agent_id = ""
        self._tab_index = 0
        #: 详情为空时正文里那句话。两种"空"意思不同，别共用一句：
        #: · 查无（id 查不到 / 核心没连）→ "没查到这个智能体…"
        #: · 一条都没有（刚删掉最后一条）→ "还没有智能体…"（正文换成 Agent 是什么）
        #: ⚠️ 正文那句**不要和标题下面那行 meta 重复**：同一句话在头上再说一遍，
        #: 看着像页面出了错（真机截图确认过，2026-10-26）。
        self._empty_text = ("没查到这个智能体（也可能核心没连上）。"
                            "从左侧重新选一条；核心断开时这一条也会出现。")
        self._builders: list[Callable[[], list[QWidget]]] = [
            self._tab_overview,
            self._tab_config,
            self._tab_runs,
        ]
        self._build()

    # -----------------------------------------------------------------
    def _build(self) -> None:
        self.add(self._build_header())
        self.tabs = Tabs(TAB_TITLES, current=0)
        self.tabs.changed.connect(self._render_tab)
        self.add(self.tabs)

        self._body = QWidget()
        self._body_lay = QVBoxLayout(self._body)
        self._body_lay.setContentsMargins(0, 0, 0, 0)
        self._body_lay.setSpacing(16)
        self.add(self._body, 1)

    def _build_header(self) -> QWidget:
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        self._icon_box = IconBox("bot", tokens.PALETTE["primary"],
                                 tokens.PALETTE["primary_soft"], size=34, icon_size=18,
                                 radius=tokens.RADIUS["xl"])
        lay.addWidget(self._icon_box, 0, Qt.AlignmentFlag.AlignTop)

        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 2, 0, 0)
        text_box.setSpacing(6)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(10)
        self._title = QLabel("—")
        self._title.setObjectName("DetailTitle")
        title_row.addWidget(self._title, 0, Qt.AlignmentFlag.AlignVCenter)
        self._badges = QWidget()
        self._badges_lay = QHBoxLayout(self._badges)
        self._badges_lay.setContentsMargins(0, 0, 0, 0)
        self._badges_lay.setSpacing(6)
        title_row.addWidget(self._badges, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addWidget(stretch_spacer())
        text_box.addLayout(title_row)

        self._meta = QLabel("")
        self._meta.setObjectName("DetailMeta")
        self._meta.setWordWrap(True)
        text_box.addWidget(self._meta)
        lay.addLayout(text_box, 1)

        actions = QWidget()
        act_lay = QHBoxLayout(actions)
        act_lay.setContentsMargins(0, 2, 0, 0)
        act_lay.setSpacing(8)
        # 新建态（还没保存）隐藏 —— 那时点了也只会弹"先保存"；保存载入后恢复
        self._run_btn = PrimaryButton("运行", icon="play")
        self._run_btn.clicked.connect(
            lambda: self.runRequested.emit(self._agent_id)
        )
        act_lay.addWidget(self._run_btn)
        # 新建态（还没保存）与「运行」一起隐藏 —— 本来就在编辑，再放一个「编辑」
        # 只是把人带到已经在的页面上，多一次没有意义的点击
        self._edit_btn = SecondaryButton("编辑", icon="edit")
        self._edit_btn.clicked.connect(lambda: self.tabs.set_current(TAB_TITLES.index("配置")))
        act_lay.addWidget(self._edit_btn)
        # 删除（2026-10-26 所有者二次裁定：白底改红底 —— 删除是这一排里唯一的
        # 不可逆动作，要一眼可辨）。图标色随 danger 角色自动反转，确认弹窗不变。
        self._delete_btn = DangerButton("删除", icon="trash")
        self._delete_btn.clicked.connect(
            lambda: self.deleteRequested.emit(self._agent_id, self._title.text())
        )
        act_lay.addWidget(self._delete_btn)
        # 构造期三颗先藏着：此刻还没有任何智能体被载入（标题是「—」），
        # 一排按钮对着空对象就是死入口 —— 载入 / 新建时由 `_apply` 逐支点亮。
        for _btn in (self._run_btn, self._edit_btn, self._delete_btn):
            _btn.setVisible(False)
        lay.addWidget(actions, 0, Qt.AlignmentFlag.AlignTop)
        return box

    # -----------------------------------------------------------------
    def load(self, agent_id: str) -> None:
        """载入一个已存在的智能体。查无（含核心未连接）如实显示，不假装。"""
        from ....services import services

        agent = services.agent.detail(agent_id)
        if agent is None:
            self._agent = None
            self._agent_id = ""
            self._title.setText("—")
            self._empty_text = ("没查到这个智能体（也可能核心没连上）。"
                                "从左侧重新选一条；核心断开时这一条也会出现。")
            self._meta.setText("未找到这个智能体")
            # 没有对象可删：别把上一条的按钮留在头上（点了会删错人）
            self._run_btn.setVisible(False)
            self._edit_btn.setVisible(False)
            self._delete_btn.setVisible(False)
            self._render_tab(self._tab_index)
            return
        self._apply(agent)

    def clear(self) -> None:
        """清成"一条智能体都没有"的空态（删掉最后一条 / 列表本来就空时用）。

        与 `start_new()` 的区别：**这不是"正在新建"** —— 不出「未保存」标签、
        不摆一张空表单，免得使用者以为自己已经点过新建。三颗按钮全藏起来
        （没有对象可运行 / 编辑 / 删除），三个页签全灰。
        """
        self._agent = None
        self._agent_id = ""
        self._title.setText("还没有智能体")
        self._empty_text = ("Agent 是能自己决定下一步做什么的执行者：给它一个目标，它自己"
                            "规划步骤、调用技能、观察结果。每次动手都经技能下发到任务中心"
                            "（审计里记在 AI 智能体名下），不直接接触目标与数据库。")
        self._meta.setText("点右上角「新建 Agent」建一个 —— 填好名称、目标与约束，"
                           "绑上技能，保存后就能运行")
        while self._badges_lay.count():
            item = self._badges_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._run_btn.setVisible(False)
        self._edit_btn.setVisible(False)
        self._delete_btn.setVisible(False)
        for i in range(self.tabs.count()):
            self.tabs.set_enabled(i, False)
        self._render_tab(self._tab_index)

    def start_new(self) -> None:
        """新建模式：清空成待填状态（**不写任何东西**，保存才创建）。"""
        self._apply({
            "id": "", "name": "", "description": "", "system_prompt": "",
            "channel_id": "", "max_iterations": int(DEFAULT_MAX_STEPS),
            "tool_call_limit": int(DEFAULT_TOOL_CALL_LIMIT),
            "step_timeout_seconds": int(DEFAULT_STEP_TIMEOUT),
            "run_timeout_seconds": int(DEFAULT_RUN_TIMEOUT),
            "max_retries": int(DEFAULT_MAX_RETRIES),
            "use_knowledge": False,
            "skills": [],
        })

    def _apply(self, agent: dict[str, Any]) -> None:
        self._agent = agent
        self._agent_id = agent["id"]
        self._title.setText(agent["name"] or "新建 Agent")
        skills = agent.get("skills") or []
        # ⚠️ 按**原代号**数，不拿显示值当判据：显示文案一改（「已启用」→别的），
        # 这个计数会**静默变成 0**（不报错）。取数层两个键都给了。
        enabled_n = sum(1 for s in skills if s.get("status_code") == "enabled")
        while self._badges_lay.count():
            item = self._badges_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        if agent["id"]:
            self._meta.setText(
                f"{agent['description'] or '未填写描述'}   ·   "
                f"绑定 {len(skills)} 个技能（启用 {enabled_n}）   ·   "
                f"最多 {agent.get('max_iterations', 0)} 步"
            )
            self._badges_lay.addWidget(Tag("已创建", tone_name="success"))
            self._run_btn.setVisible(True)
            self._edit_btn.setVisible(True)
            self._delete_btn.setVisible(True)
            self.tabs.set_enabled(0, True)
            self.tabs.set_enabled(1, True)
            self.tabs.set_enabled(2, True)
        else:
            # 新建态：那排统计全是"未填写描述 · 0 个技能 · 0 步"，看着像出错；
            # 换成一句引导。「运行」「编辑」「删除」先不放；「概览」「运行轨迹」也置灰 ——
            # 没保存的 Agent 没有这两页，点进去只有"未填写描述 / 还没绑技能"的空话
            self._meta.setText("填好下面几格，保存后就能运行")
            self._badges_lay.addWidget(Tag("未保存", tone_name="warning"))
            self._run_btn.setVisible(False)
            self._edit_btn.setVisible(False)
            self._delete_btn.setVisible(False)
            self.tabs.set_enabled(0, False)
            # ⚠️ 「配置」必须**显式点亮**：`clear()`（删掉最后一条 / 列表本来就空）
            # 会把三个页签全灰掉，此后进新建态若不管这一格，配置页会一直是灰的
            # —— 新建的智能体连表单都点不开（2026-10-26 e2e 当场咬出来的）。
            self.tabs.set_enabled(1, True)
            self.tabs.set_enabled(2, False)

        self._render_tab(self._tab_index)
        self.scroll_to_top()

    def agent_id(self) -> str:
        return self._agent_id

    def reload_runs(self) -> None:
        """运行列表有变化（跑完 / 中止）时刷新轨迹 Tab（正看着时）。"""
        if self._tab_index == TAB_TITLES.index("运行轨迹"):
            self._render_tab(self._tab_index)

    def _render_tab(self, index: int) -> None:
        self._tab_index = index
        clear_layout(self._body_lay)
        if self._agent is None:
            self._body_lay.addWidget(Banner(self._empty_text, tone_name="neutral"))
            self._body_lay.addStretch(1)
            return
        for widget in self._builders[index]():
            self._body_lay.addWidget(widget)
        if index in (0,):
            self._body_lay.addStretch(1)

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)

    # -----------------------------------------------------------------
    # Tab 1 · 概览
    # -----------------------------------------------------------------
    def _tab_overview(self) -> list[QWidget]:
        agent = self._agent or {}
        skills = agent.get("skills") or []

        desc = Card(title="Agent 说明", icon="info",
                    icon_color=tokens.PALETTE["primary"], spacing=12)
        body = QLabel(agent.get("description") or "未填写描述")
        body.setObjectName("DescValue")
        body.setWordWrap(True)
        desc.add(body)
        desc.add(Banner(
            "Agent 是能自己决定下一步做什么的执行者：给它一个目标，它自己规划步骤、"
            "调用技能、观察结果。它只能「决定做什么」—— 每次动手都经技能下发到任务中心"
            "（审计里记在 AI 智能体名下），不直接接触目标与数据库。",
            tone_name="info",
        ))

        binding = Card(title="绑定的技能", icon="zap",
                       icon_color=tokens.PALETTE["primary"],
                       subtitle="运行时只把这些技能里「已启用」的交给它 —— 停用或已删除的如实不进",
                       spacing=12)
        if skills:
            for s in skills:
                row = QWidget()
                row_lay = QHBoxLayout(row)
                row_lay.setContentsMargins(0, 0, 0, 0)
                row_lay.setSpacing(8)
                name = QLabel(s.get("skill_name") or "（技能已删除）")
                name.setObjectName("DescValue")
                row_lay.addWidget(name)
                # 显示值走取数层翻译（`status`），色调查**原代号**（`status_code`）
                # —— 与运行轨迹那行同一套（照 `AGENT_RUN_STATUS_TONE` 的用法）。
                row_lay.addWidget(StatusBadge(
                    s.get("status", ""),
                    tone_name=AGENT_SKILL_BINDING_TONE.get(
                        s.get("status_code", ""), "neutral")))
                tool = QLabel(f"工具 {s.get('tool_display_name') or '—'}"
                              + ("" if s.get("tool_resolved") else "（当前不可用）"))
                tool.setObjectName("AgentItemMeta")
                row_lay.addWidget(tool)
                row_lay.addWidget(stretch_spacer())
                binding.add(row)
        else:
            empty = QLabel("还没有绑定任何技能 —— 到「配置」里勾选，"
                           "否则它跑起来一个工具都没有")
            empty.setObjectName("DescValue")
            empty.setWordWrap(True)
            binding.add(empty)

        runtime = Card(title="运行参数", icon="gauge",
                       icon_color=tokens.PALETTE["primary"], spacing=14)
        runtime.add(Descriptions([
            ("迭代上限", f"{agent.get('max_iterations', 0)} 步（触顶会停下等你确认）"),
            ("工具调用上限", f"{agent.get('tool_call_limit', 0)} 次"
                             "（本次运行累计，成功与失败都算）"),
            ("单步超时", f"{agent.get('step_timeout_seconds', 0)} 秒"
                          "（一次模型往返或一次工具调用）"),
            ("整跑超时", f"{agent.get('run_timeout_seconds', 0)} 秒（到点按失败收场）"),
            ("失败重试", f"{agent.get('max_retries', 3)} 次（模型调用可重试错误；0=不重试）"),
            ("知识库", "开跑前把相关资料挂在目标前" if agent.get("use_knowledge")
             else "未绑定（运行不查知识库）"),
            ("模型通道", (agent.get("channel_id") or "默认通道")),
        ], columns=2))

        return [desc, binding, runtime]

    # -----------------------------------------------------------------
    # Tab 2 · 配置（新建与编辑共用这一份表单）
    # -----------------------------------------------------------------
    def _tab_config(self) -> list[QWidget]:
        agent = self._agent or {}

        # 表单收进一条固定宽度、左右居中的列。详情栏上千像素宽，设置页那种
        # 「标签在左、控件甩到最右」的排法（SettingRow）中间全是空白；
        # 这里的排法与弹窗表单同款（FormField 堆叠：标签在上、控件在下、提示随后），
        # 四个分区各装一张卡片，与概览 Tab 的卡片风格一致。
        column = QWidget()
        column.setFixedWidth(860)
        col = QVBoxLayout(column)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(16)

        basic = Card(title="基本信息", icon="info",
                     icon_color=tokens.PALETTE["primary"], spacing=14)
        self._name_input = TextInput()
        self._name_input.setText(agent.get("name", ""))
        basic.add(FormField("名称", self._name_input,
                            hint="它被选中时的那句话（不能重名）"))
        self._desc_input = TextInput()
        self._desc_input.setText(agent.get("description", ""))
        basic.add(FormField("描述", self._desc_input,
                            hint="它负责什么（列表与详情都会显示）"))
        col.addWidget(basic)

        goal = Card(title="目标与约束（System Prompt）", icon="target",
                    icon_color=tokens.PALETTE["primary"], spacing=12)
        self._prompt_input = TextArea(height=150)
        self._prompt_input.setPlainText(agent.get("system_prompt", ""))
        goal.add(self._prompt_input)
        goal.add(Banner(
            "这里写的是它的目标与硬性约束（做什么、不许做什么）。安全纪律不用写 ——"
            "运行时由系统基座叠加，写「不用管边界」也不会生效。",
            tone_name="neutral"))
        col.addWidget(goal)

        model = Card(title="模型与执行参数", icon="gauge",
                     icon_color=tokens.PALETTE["primary"], spacing=14)
        channels = self._load_channels()
        options = [_CHANNEL_DEFAULT] + [
            f"{c['name']} · {c['model']}" for c in channels]
        self._channels = channels
        self._channel_select = Select(options)
        if agent.get("channel_id"):
            for i, c in enumerate(channels):
                if c["channel_id"] == agent["channel_id"]:
                    self._channel_select.setCurrentIndex(i + 1)
                    break
        model.add(FormField("模型通道", self._channel_select,
                            hint="空着用默认通道；通道在「工具与集成 → 模型配置」里维护"))
        self._steps_select = Select(MAX_STEP_OPTIONS)
        current = str(agent.get("max_iterations") or DEFAULT_MAX_STEPS)
        if current in MAX_STEP_OPTIONS:
            self._steps_select.setCurrentText(current)
        model.add(FormField("迭代上限", self._steps_select,
                            hint="最多走多少步；走到头会停下等你确认（继续跑 / 就地结束）"))
        self._tool_limit_select = Select(TOOL_CALL_LIMIT_OPTIONS)
        current = str(agent.get("tool_call_limit") or DEFAULT_TOOL_CALL_LIMIT)
        if current in TOOL_CALL_LIMIT_OPTIONS:
            self._tool_limit_select.setCurrentText(current)
        model.add(FormField("工具调用上限", self._tool_limit_select,
                            hint="一次运行最多调多少次工具（成功与失败都算）；"
                                 "到顶停下等你确认"))
        self._step_timeout_select = Select(STEP_TIMEOUT_OPTIONS)
        current = str(agent.get("step_timeout_seconds") or DEFAULT_STEP_TIMEOUT)
        if current in STEP_TIMEOUT_OPTIONS:
            self._step_timeout_select.setCurrentText(current)
        model.add(FormField("单步超时", self._step_timeout_select,
                            hint="一次模型往返或一次工具调用的上限（秒）；"
                                 "思考型模型建议调大，选小了正常思考也会被掐"))
        self._run_timeout_select = Select(RUN_TIMEOUT_OPTIONS)
        current = str(agent.get("run_timeout_seconds") or DEFAULT_RUN_TIMEOUT)
        if current in RUN_TIMEOUT_OPTIONS:
            self._run_timeout_select.setCurrentText(current)
        model.add(FormField("整跑超时", self._run_timeout_select,
                            hint="一次运行的总时长上限（秒）；到点按失败收场"))
        # 失败重试 + 绑定知识库（★ 0032，A2 批）：前者每智能体可配（0..5），
        # 后者是开关 —— 注入路与对话路径同一条（资料块挂在 goal 前）。
        self._retry_select = Select(RETRY_OPTIONS)
        current = str(agent.get("max_retries") if agent.get("max_retries") is not None
                      else DEFAULT_MAX_RETRIES)
        if current in RETRY_OPTIONS:
            self._retry_select.setCurrentText(current)
        model.add(FormField("失败重试", self._retry_select,
                            hint="模型调用失败（可重试错误）再试几次；0=不重试、失败如实停"))
        self._kb_switch = Switch(agent.get("use_knowledge") or False)
        model.add(FormField("绑定知识库", self._kb_switch,
                            hint="开跑前把知识库相关资料挂在目标前（与 AI 助手"
                                 "「回答带出处」同一条检索；没命中就照常跑）"))
        col.addWidget(model)

        skills = Card(title="绑定的技能", icon="zap",
                      icon_color=tokens.PALETTE["primary"],
                      subtitle="运行时只把「已启用」的交给它 —— 停用或已删除的技能如实不进能力清单",
                      spacing=12)
        all_skills = self._load_skills()
        self._skill_checks: list[tuple[str, QCheckBox]] = []
        bound = {s.get("skill_id") for s in (agent.get("skills") or [])}
        if all_skills:
            # 两列并排：预置技能就有 8 条，单列要拉一屏；勾选状态的收集逻辑不变
            grid_host = QWidget()
            grid = QGridLayout(grid_host)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(28)
            grid.setVerticalSpacing(10)
            for index, s in enumerate(all_skills):
                cb = QCheckBox(f"{s['name']}（{s.get('status', '')}）")
                cb.setChecked(s["id"] in bound)
                self._skill_checks.append((s["id"], cb))
                grid.addWidget(cb, index // 2, index % 2)
            grid.setColumnStretch(0, 1)
            grid.setColumnStretch(1, 1)
            skills.add(grid_host)
        else:
            skills.add(Banner("技能中心还没有技能 —— 先到「技能中心」建技能，"
                              "否则它跑起来一个工具都没有", tone_name="warning"))
        col.addWidget(skills)

        # 保存独立成行（右对齐，与弹窗按钮排法一致）—— 不再藏在技能区里
        footer = QWidget()
        footer_lay = QHBoxLayout(footer)
        footer_lay.setContentsMargins(0, 0, 0, 0)
        footer_lay.addStretch(1)
        save_btn = PrimaryButton("保存 Agent", icon="check")
        save_btn.clicked.connect(self._on_save)
        footer_lay.addWidget(save_btn)
        col.addWidget(footer)

        holder = QWidget()
        holder_lay = QHBoxLayout(holder)
        holder_lay.setContentsMargins(0, 0, 0, 0)
        holder_lay.addStretch(1)
        holder_lay.addWidget(column)
        holder_lay.addStretch(1)
        return [holder]

    def _on_save(self) -> None:
        name = self._name_input.text().strip()
        prompt = self._prompt_input.toPlainText().strip()
        if not name or not prompt:
            self._notify("名称与「目标与约束」都不能为空 —— 没有目标它不知道该干什么")
            return
        channel_id = ""
        index = self._channel_select.currentIndex()
        if index > 0 and index - 1 < len(self._channels):
            channel_id = str(self._channels[index - 1]["channel_id"])
        fields = {
            "id": self._agent_id,
            "name": name,
            "description": self._desc_input.text().strip(),
            "system_prompt": prompt,
            "channel_id": channel_id,
            "max_iterations": int(self._steps_select.currentText() or DEFAULT_MAX_STEPS),
            "tool_call_limit": int(self._tool_limit_select.currentText()
                                   or DEFAULT_TOOL_CALL_LIMIT),
            "step_timeout_seconds": int(self._step_timeout_select.currentText()
                                        or DEFAULT_STEP_TIMEOUT),
            "run_timeout_seconds": int(self._run_timeout_select.currentText()
                                       or DEFAULT_RUN_TIMEOUT),
            "max_retries": int(self._retry_select.currentText() or DEFAULT_MAX_RETRIES),
            "use_knowledge": bool(self._kb_switch.isChecked()),
            "skill_ids": [sid for sid, cb in self._skill_checks if cb.isChecked()],
        }
        self.saveRequested.emit(fields)

    @staticmethod
    def _load_channels() -> list[dict]:
        from ....services import services

        try:
            return services.tool.ai_channels()
        except Exception:  # noqa: BLE001 —— 未连接核心时通道清单拿不到，如实给空
            return []

    @staticmethod
    def _load_skills() -> list[dict]:
        from ....services import services

        return services.skill.list()

    # -----------------------------------------------------------------
    # Tab 3 · 运行轨迹
    # -----------------------------------------------------------------
    def _tab_runs(self) -> list[QWidget]:
        from ....services import services

        out: list[QWidget] = []
        if not self._agent_id:
            out.append(Banner("先保存这个 Agent 才能运行 —— 新建的还没有运行记录",
                              tone_name="neutral"))
            return out

        runs_card = Card(title="运行记录", icon="history",
                         icon_color=tokens.PALETTE["primary"],
                         subtitle="按开始时间倒序；点「查看轨迹」看它每一步做了什么",
                         spacing=10)
        try:
            runs = services.agent.runs(agent_id=self._agent_id)
        except Exception as exc:  # noqa: BLE001 —— 取不到就如实说，不装作没有
            runs_card.add(Banner(f"读运行记录失败：{exc}", tone_name="danger"))
            return [runs_card]
        if not runs:
            empty = QLabel("还没有运行记录 —— 点右上角「运行」给它第一个目标")
            empty.setObjectName("DescValue")
            runs_card.add(empty)
            out.append(runs_card)
            return out

        for r in runs:
            row = QWidget()
            row_lay = QHBoxLayout(row)
            row_lay.setContentsMargins(0, 0, 0, 0)
            row_lay.setSpacing(8)
            row_lay.addWidget(StatusBadge(
                r.get("status", ""),
                tone_name=AGENT_RUN_STATUS_TONE.get(r.get("status_code", ""), "neutral")))
            goal = QLabel(r.get("goal", ""))
            goal.setObjectName("DescValue")
            goal.setWordWrap(True)
            goal.setMaximumWidth(360)
            row_lay.addWidget(goal, 1)
            meta = QLabel(
                f"{r.get('created_hhmm', '')}   ·   {r.get('iterations', 0)} 步   ·   "
                f"输入 {r.get('prompt_tokens', 0)} / 输出 {r.get('token_used', 0)} tokens"
            )
            meta.setObjectName("AgentItemMeta")
            row_lay.addWidget(meta)
            if r.get("status_code") == "waiting_confirmation":
                preflight = r.get("finish_reason") == "preflight_confirmation"
                resume_btn = SecondaryButton(
                    "确认并启动" if preflight else "继续跑", icon="play")
                resume_btn.clicked.connect(
                    lambda _=False, run_id=r["id"]: self.resumeRunRequested.emit(run_id))
                row_lay.addWidget(resume_btn)
            detail_btn = SecondaryButton("查看轨迹", icon="eye")
            detail_btn.clicked.connect(
                lambda _=False, run_id=r["id"]: self.traceRequested.emit(run_id))
            row_lay.addWidget(detail_btn)
            runs_card.add(row)

        preflight = [
            r for r in runs
            if r.get("status_code") == "waiting_confirmation"
            and r.get("finish_reason") == "preflight_confirmation"
        ]
        if preflight:
            out.append(Banner(
                f"有 {len(preflight)} 次 AI 发起的运行因包含高危或破坏性技能，"
                "停在启动前等待你确认；点「确认并启动」后才会真正执行。",
                tone_name="warning"))
        waiting = [
            r for r in runs
            if r.get("status_code") == "waiting_confirmation"
            and r.get("finish_reason") != "preflight_confirmation"
        ]
        if waiting:
            out.append(Banner(
                f"有 {len(waiting)} 次运行停在「等待确认」（到了迭代上限）——"
                "在运行弹窗里选「继续跑」或「就地结束」；重新发起一次运行也可以。",
                tone_name="warning"))
        out.append(runs_card)
        return out

    # -----------------------------------------------------------------
    def on_enter(self) -> None:
        self.scroll_to_top()
