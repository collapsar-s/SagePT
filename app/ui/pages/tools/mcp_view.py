"""工具与集成 · MCP 视图（2026-10-17 B4 起接真：本机对外服务）。

## 这一页是什么

它管的是「那扇门」—— **本机的对外 MCP 服务**。具体四件事：

    · 看着它（状态 / 端点 / 端口 / 工具清单）
    · 开关它
    · 换端口、换令牌、放不放高危工具
    · 把「怎么接」交给别人（复制配置 / 导出说明书）

外部 AI 真正调工具**不经过这一页**（那是端点上的一问一答）。这里是控制台。

## 三条不能混的口径

1. **核心未连接 ≠ 未启用。** 前者是环境问题（去把核心跑起来），后者是
   使用者没开开关（去点开关）。取数返回空字典 = 核心没连上。
2. **状态与文案的唯一翻译处是 `specs/tools.py`**（`MCP_STATE_LABEL` /
   `MCP_STATE_TONE` / `MCP_TIER_LABEL`）。核心只给代号，界面在这里翻。
3. **令牌只在「运行中」才拿得到**（核心口径：`Status()` 只在 running 时填
   `Token`）。所以服务没开时「复制令牌 / 复制配置」是禁用的，并写明原因 ——
   让使用者复制一段贴进客户端连不上的配置，比不给这个按钮更糟。

## 旧版的那些东西去哪了

旧页是「双角色 Server 台账 + 假数据」（对内 / 对外两类 Server 的虚构列表），
B4 起撤掉：本机只有**一个**对外服务，台账形态不再成立；假数据按零假数据口径
一并删除（`mcp_servers` / `mcp_stats` 两条取数通路同时移除）。
"""

from __future__ import annotations

import json

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from ...components import exporter
from ...components.card import Card
from ...components.dialog import ConfirmDialog
from ...components.forms import SettingRow
from ...components.page import ScrollPane
from ...theme import tokens
from ...widgets.badge import StatusBadge
from ...widgets.banner import Banner
from ...widgets.button import SecondaryButton
from ...widgets.empty_state import EmptyState
from ...widgets.inputs import TextInput
from ...widgets.switch import Switch
from ....infrastructure.providers import backend as backend_state
from ....infrastructure.runtime_context import current_runtime
from ....infrastructure.providers.specs.tools import (
    MCP_REJECT_REASON,
    MCP_STATE_LABEL,
    MCP_STATE_TONE,
    MCP_TIER_LABEL,
    RISK_TONE,
)
from ....services import services

#: 档位 → 徽标色调（A = 默认开放，B = 高危需手动开）。
#: ⚠️ 档位本身由核心派生（`Spec.RiskLevel`），这里只配色 —— 不重算档位。
_TIER_TONE: dict[str, str] = {"A": "info", "B": "danger"}

#: 导出说明书的格式表（只出一种 —— 说明书是 Markdown，不是表格）。
_DOC_FORMATS = {"md": ("md", "Markdown 说明书 (*.md)")}


class McpView(QWidget):
    """对外 MCP 控制台：一个服务，四项操作，一份工具清单。"""

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.window_ref = window

        #: 渲染期间为 True —— 用它挡住 `Switch.setChecked()` 触发的 `toggled`
        #: 回环：否则一次刷新会变成"刷到 running → 开关置 True → 又发一次开启"。
        self._updating = False
        #: 最近一次取到的状态（复制令牌 / 复制配置要用其中的 endpoint 与 token）。
        self._status: dict = {}
        #: 令牌是否处于「显示全文」状态。离开本页 / 令牌消失时自动收回（见 hideEvent）。
        self._token_revealed = False
        #: 使用者手动改成功的端口（0 = 没改过）。用来挂「请同步更新客户端配置」那条提示 ——
        #: 只对他自己改过的那次负责，刷新 / 重启后自然消失。
        self._port_changed_to: int = 0
        #: 工具行控件（分组标题不算）—— 验收脚本按它数工具，不数布局里的控件数。
        self._tool_rows: list[QWidget] = []
        #: 上一次看到的「外部接入」记录序号（None = 还没取到基线）。
        #:
        #: 只用来判断"刚刚有新接入"，**不落盘**：落盘会让"昨天看过"影响今天，
        #: 而这个提示的价值只在"你刚配完客户端、想确认通没通"那一刻。
        self._known_access_seq: int | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        pane = ScrollPane(margins=(0, 0, 0, 0), spacing=16)
        root.addWidget(pane)
        lay = pane.content()

        lay.addWidget(Banner(
            "对外 MCP 让**别的 AI 客户端**驱动 SagePT 跑它已登记的工具。"
            "服务只监听本机回环（127.0.0.1），别的机器连不上；"
            "每个请求都要带令牌，每次调用都会在任务中心留痕（来源记为 mcp-client）。"
            "**核心启动后本服务一律是关闭的**，开启是当次动作，重启后要重新开。",
            tone_name="info",
            icon="plug",
        ))
        lay.addWidget(Banner(
            "外部 MCP 不接收项目名称或 ID。请先在某个窗口中打开项目，再把本机服务"
            "显式绑定到当前打开项目；绑定只在本次窗口作用域内有效，关闭、切换、"
            "解绑、服务停用或核心重启后立即失效。",
            tone_name="warning",
            icon="alert-triangle",
        ))

        # 核心没连上：整页只留一句"为什么"，不放任何点了必然失败的入口。
        self.offline = EmptyState(
            icon="plug",
            title=backend_state.CORE_OFFLINE_TITLE,
            description=backend_state.CORE_OFFLINE_DESC,
        )
        self.offline.setVisible(False)
        lay.addWidget(self.offline)

        self.service_card = self._build_service_card()
        lay.addWidget(self.service_card)

        self.access_card = self._build_access_card()
        lay.addWidget(self.access_card)

        self.tools_card = self._build_tools_card()
        lay.addWidget(self.tools_card)
        lay.addStretch(1)

        self.refresh()

    # ------------------------------------------------------------------
    # 构建
    # ------------------------------------------------------------------
    def _build_service_card(self) -> Card:
        card = Card(title="对外 MCP 服务", icon="plug", subtitle="只监听 127.0.0.1")

        # ── 第一行：状态徽标 + 端点 + 两个"交出去"的按钮 ─────────────────
        head = QWidget()
        h = QHBoxLayout(head)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(10)

        self.state_badge = StatusBadge("未启用")
        h.addWidget(self.state_badge, 0)

        self.endpoint_label = QLabel("—")
        self.endpoint_label.setObjectName("McpEndpoint")
        self.endpoint_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.endpoint_label.setStyleSheet(
            f"#McpEndpoint {{ color: {tokens.PALETTE['text_secondary']};"
            f" font-size: {tokens.FONT_SIZE['small']}px; }}"
        )
        h.addWidget(self.endpoint_label, 1)

        self.copy_cfg_btn = SecondaryButton("复制配置", icon="copy")
        self.copy_cfg_btn.clicked.connect(self._copy_config)
        h.addWidget(self.copy_cfg_btn, 0)

        self.export_btn = SecondaryButton("导出说明书", icon="download")
        self.export_btn.clicked.connect(lambda: self._export_doc(self._notify))
        h.addWidget(self.export_btn, 0)

        card.add(head)

        # ── 服务开关 ─────────────────────────────────────────────────────
        self.enable_switch = Switch(False)
        self.enable_switch.toggled.connect(self._toggle_service)
        card.add(SettingRow(
            "开启对外服务",
            self.enable_switch,
            description="关闭时端口不监听 —— 不监听就是最硬的不暴露。",
        ))

        # ── 端口 ─────────────────────────────────────────────────────────
        port_box = QWidget()
        pb = QHBoxLayout(port_box)
        pb.setContentsMargins(0, 0, 0, 0)
        pb.setSpacing(8)
        self.port_input = TextInput("9701")
        self.port_input.setFixedWidth(110)
        pb.addWidget(self.port_input)
        self.port_btn = SecondaryButton("应用")
        self.port_btn.clicked.connect(self._apply_port)
        pb.addWidget(self.port_btn)
        card.add(SettingRow(
            "端口",
            port_box,
            description="改完立即生效并记住（下次启动沿用）。新端口起不来会退回旧端口，"
                        "状态里会写明原因。范围与占用由核心判定。",
            control_width=200,
        ))

        # ── 高危档 ───────────────────────────────────────────────────────
        self.high_switch = Switch(False)
        self.high_switch.toggled.connect(self._toggle_high_risk)
        card.add(SettingRow(
            "允许高危工具",
            self.high_switch,
            description="不勾时仍可执行端口扫描、子域名、指纹等 7 个常规扫描工具；"
                        "勾上后「全端口扫描 / 漏洞扫描」才对外可用。默认关闭，用完建议关回去。",
        ))

        # ── 协议版本（只读）──────────────────────────────────────────────
        #
        # 方案 §30 要求这一行只读展示。它的用处不是"给你看个数字"，而是
        # **对不上时能一眼看出来**：客户端握手会带着它自己支持的版本，
        # 两边不一致时连接会失败在"根本没有 MCP 那个错觉"里。
        # 值一律取核心给的 `protocol_version`，界面**不写死** —— 协议升级时
        # 只有核心那一处要改。
        self.protocol_label = QLabel("—")
        self.protocol_label.setObjectName("McpProtocol")
        self.protocol_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.protocol_label.setStyleSheet(
            f"#McpProtocol {{ color: {tokens.PALETTE['text_secondary']};"
            f" font-family: \"{tokens.mono_family()}\";"
            f" font-size: {tokens.FONT_SIZE['small']}px; }}"
        )
        card.add(SettingRow(
            "协议版本",
            self.protocol_label,
            description="对外宣告的 MCP 协议版本，客户端握手时按它协商。"
                        "客户端连不上又不报鉴权错时，先看这一行和它支持的版本是否一致。",
            control_width=200,
        ))

        # ── 令牌 ─────────────────────────────────────────────────────────
        #
        # 2026-10-18 重做（所有者截图反馈「太潦草」）：原来是一个 QLabel 里塞
        # `71ad9a…` —— 看着像一段被截断的乱码，既不知道有多长，也没法核对
        # 客户端里配的是不是这一把，更不能看一眼。
        # 现在：
        #   · 只读输入框（等宽字体）→ 视觉上明确「这是一个值」，可选中、可复制；
        #   · 掩码改成「前 6 位 + 点 + 后 4 位」→ 一眼看出是密钥，且能核对首尾；
        #   · 「显示 / 隐藏」→ 需要手抄时能看全文；离开本页自动收回（见 hideEvent）。
        token_box = QWidget()
        tv = QVBoxLayout(token_box)
        tv.setContentsMargins(0, 0, 0, 0)
        tv.setSpacing(8)

        self.token_field = TextInput()
        self.token_field.setReadOnly(True)
        self.token_field.setPlaceholderText("服务运行中才显示")
        self.token_field.setToolTip("令牌只在本服务运行中可用")
        self.token_field.setStyleSheet(
            "QLineEdit {"
            f" font-family: \"{tokens.mono_family()}\";"
            f" color: {tokens.PALETTE['text_primary']};"
            " }"
        )
        # 字段占满整行（不再和按钮抢宽度）—— 全文 64 位在 560px 里放得下，
        # 点「显示」时不会被省略号截掉一截。
        tv.addWidget(self.token_field)

        token_actions = QWidget()
        ta = QHBoxLayout(token_actions)
        ta.setContentsMargins(0, 0, 0, 0)
        ta.setSpacing(8)
        ta.addStretch(1)

        self.reveal_btn = SecondaryButton("显示", icon="eye")
        self.reveal_btn.setToolTip("显示完整令牌（只在本服务运行中可用）")
        self.reveal_btn.clicked.connect(self._toggle_token_visible)
        ta.addWidget(self.reveal_btn)

        self.copy_token_btn = SecondaryButton("复制令牌", icon="copy")
        self.copy_token_btn.clicked.connect(self._copy_token)
        ta.addWidget(self.copy_token_btn)

        self.regen_btn = SecondaryButton("重新生成", icon="refresh")
        self.regen_btn.clicked.connect(self._regenerate_token)
        ta.addWidget(self.regen_btn)
        tv.addWidget(token_actions)

        card.add(SettingRow(
            "访问令牌",
            token_box,
            description="外部客户端每次请求都要带它（64 位）。只在本服务运行中可取；"
                        "重新生成后旧令牌立即失效，已接入的客户端要同步改配置。",
            control_width=560,
        ))

        # ── 致命原因 / 非致命提示（两种事实分开说）───────────────────────
        #
        # 「重试」只在 failed 态出现（方案 §31：「未启用：端口 X 被占用」+ 重试）。
        # 为什么要有它：失败之后**开关已经是关着的**，若只让使用者去拨开关，
        # 他分不清"再拨一次"与"先改端口再拨"——给一个明确的动作，比让他猜好。
        self.retry_btn = SecondaryButton("重试开启", icon="refresh")
        self.retry_btn.clicked.connect(self._retry_enable)
        self.retry_btn.setVisible(False)
        card.add(self.retry_btn)

        self.error_label = QLabel("")
        self.error_label.setWordWrap(True)
        self.error_label.setVisible(False)
        self.error_label.setStyleSheet(
            f"color: {tokens.PALETTE['danger']};"
            f" background: {tokens.PALETTE['danger_soft']};"
            f" border-radius: {tokens.RADIUS['sm']}px; padding: 8px 10px;"
            f" font-size: {tokens.FONT_SIZE['small']};"
        )
        card.add(self.error_label)

        self.notice_label = QLabel("")
        self.notice_label.setWordWrap(True)
        self.notice_label.setVisible(False)
        self.notice_label.setStyleSheet(
            f"color: {tokens.PALETTE['warning']};"
            f" background: {tokens.PALETTE['warning_soft']};"
            f" border-radius: {tokens.RADIUS['sm']}px; padding: 8px 10px;"
            f" font-size: {tokens.FONT_SIZE['small']};"
        )
        card.add(self.notice_label)

        # 改端口之后的**常驻**提示（方案 §30 / 风险 R-4：改完提示「请同步更新客户端配置」）。
        # 不用 toast 一条就完 —— 使用者改完端口往往接着去别处，回来时那句早消失了，
        # 而"客户端连不上"会在半小时后才暴露。所以挂到下一次改端口为止。
        self.port_hint = QLabel("")
        self.port_hint.setWordWrap(True)
        self.port_hint.setVisible(False)
        self.port_hint.setStyleSheet(
            f"color: {tokens.PALETTE['info']};"
            f" background: {tokens.PALETTE['info_soft']};"
            f" border-radius: {tokens.RADIUS['sm']}px; padding: 8px 10px;"
            f" font-size: {tokens.FONT_SIZE['small']};"
        )
        card.add(self.port_hint)

        return card

    def _build_access_card(self) -> Card:
        """「外部接入」—— 回答"外面那个 AI 真的连上我了吗、它调了什么"。

        ⚠️ 这里**不显示"在线 / 已连接"**：本服务是一问一答（无状态、无长连接），
        客户端调完就走。任何"绿灯"都会在它离开后继续亮着 —— 那是假话。
        能诚实说的只有"最近一次是什么时候、干了什么"。
        """
        card = Card(
            title="外部接入",
            icon="link",
            subtitle="外部 AI 客户端通过 MCP 干过什么（一问一答，没有「在线」这个概念）",
        )

        # 刚接通时的一句提示：只在**本次打开这一页期间**从"没有"变成"有"时出现。
        # 不做弹窗 —— 你没打开这个页面时被打断，比看不到更烦。
        self.access_flash = QLabel("")
        self.access_flash.setWordWrap(True)
        self.access_flash.setVisible(False)
        self.access_flash.setStyleSheet(
            f"color: {tokens.PALETTE['success']};"
            f" background: {tokens.PALETTE['success_soft']};"
            f" border-radius: {tokens.RADIUS['sm']}px; padding: 8px 10px;"
            f" font-size: {tokens.FONT_SIZE['small']};"
        )
        card.add(self.access_flash)

        self.binding_main = QLabel("—")
        self.binding_main.setWordWrap(True)
        card.add(self.binding_main)
        binding_actions = QWidget()
        ba = QHBoxLayout(binding_actions)
        ba.setContentsMargins(0, 0, 0, 0)
        ba.setSpacing(8)
        self.bind_btn = SecondaryButton("绑定到当前打开项目", icon="link")
        self.bind_btn.clicked.connect(self._bind_project)
        ba.addWidget(self.bind_btn)
        self.unbind_btn = SecondaryButton("解绑当前项目")
        self.unbind_btn.clicked.connect(self._unbind_project)
        ba.addWidget(self.unbind_btn)
        ba.addStretch(1)
        card.add(binding_actions)

        self.access_main = QLabel("—")
        self.access_main.setWordWrap(True)
        card.add(self.access_main)

        self.access_sub = QLabel("")
        self.access_sub.setWordWrap(True)
        self.access_sub.setVisible(False)
        self.access_sub.setStyleSheet(
            f"color: {tokens.PALETTE['text_tertiary']};"
            f" font-size: {tokens.FONT_SIZE['small']};"
        )
        card.add(self.access_sub)

        # 「有人来过、但被挡在门外」—— 单独一行，警示色。
        #
        # 这一行是这一批的核心：没有它，「令牌填错」与「根本没人连」在界面上
        # 一模一样，使用者会为了一个填错的令牌去反复重启服务。
        # ⚠️ 用 warning 而不是 danger：服务本身没坏，是**来的人**没通过检查。
        self.access_reject = QLabel("")
        self.access_reject.setWordWrap(True)
        self.access_reject.setVisible(False)
        self.access_reject.setStyleSheet(
            f"color: {tokens.PALETTE['warning']};"
            f" background: {tokens.PALETTE['warning_soft']};"
            f" border-radius: {tokens.RADIUS['sm']}px; padding: 8px 10px;"
            f" font-size: {tokens.FONT_SIZE['small']};"
        )
        card.add(self.access_reject)

        # 「进来了、但业务上没干成」—— 与上面那行是**两件不同的事**。
        #
        # 上面那行：请求没进来（令牌 / 地址 / 跨站）→ 去查客户端配置；
        # 这一行：进来了但被拒（项目已归档、项目名对不上、缺目标、高危没开、
        # 工具刚被关掉）→ 去查业务侧状态。
        # 合成一行只能写"有请求被拒"，使用者仍要自己猜是哪一种。
        self.access_denied = QLabel("")
        self.access_denied.setWordWrap(True)
        self.access_denied.setVisible(False)
        self.access_denied.setStyleSheet(
            f"color: {tokens.PALETTE['warning']};"
            f" background: {tokens.PALETTE['warning_soft']};"
            f" border-radius: {tokens.RADIUS['sm']}px; padding: 8px 10px;"
            f" font-size: {tokens.FONT_SIZE['small']};"
        )
        card.add(self.access_denied)

        # 数据取于何时（不做定时刷新，所以要说清"这是几点的数"）。
        self.access_updated = QLabel("")
        self.access_updated.setStyleSheet(
            f"color: {tokens.PALETTE['text_tertiary']};"
            f" font-size: {tokens.FONT_SIZE['small']};"
        )
        card.add(self.access_updated)
        return card

    def _build_tools_card(self) -> Card:
        card = Card(title="对外工具清单", icon="wrench")

        #: 汇总一行（方案 §29 的「工具数」列）—— 从实际清单数出来，不写死。
        self._tools_summary = QLabel("")
        self._tools_summary.setStyleSheet(
            f"color: {tokens.PALETTE['text_secondary']};"
            f" font-size: {tokens.FONT_SIZE['small']};"
        )
        card.add(self._tools_summary)

        self._tools_lay = QVBoxLayout()
        self._tools_lay.setContentsMargins(0, 0, 0, 0)
        self._tools_lay.setSpacing(10)
        card.body().addLayout(self._tools_lay)
        self._tools_empty = QLabel("")
        self._tools_empty.setWordWrap(True)
        self._tools_empty.setStyleSheet(
            f"color: {tokens.PALETTE['text_tertiary']};"
            f" font-size: {tokens.FONT_SIZE['small']};"
        )
        self._tools_empty.setVisible(False)
        card.add(self._tools_empty)
        return card

    # ------------------------------------------------------------------
    # 取数与渲染
    # ------------------------------------------------------------------
    def refresh(self) -> None:
        """重新取状态并整页渲染。**唯一数据来源是核心**，界面不自己推导。

        P2 只读取平台层的服务状态与工具目录；外部接入记录来自项目审计，
        属于项目业务数据，平台页不查询也不展示。
        """
        status = services.tool.mcp_status()

        if not status:
            # 空字典 = 核心没连上。这里**不说成"未启用"** —— 两件事相反。
            self._status = {}
            self.offline.set_text(
                backend_state.CORE_OFFLINE_TITLE, backend_state.CORE_OFFLINE_DESC
            )
            self.offline.setVisible(True)
            self.service_card.setVisible(False)
            self.access_card.setVisible(False)
            self.tools_card.setVisible(False)
            return

        self._status = status
        self.offline.setVisible(False)
        self.service_card.setVisible(True)
        self.access_card.setVisible(True)
        self.tools_card.setVisible(True)
        self._render(status)
        self._render_binding(status)
        self._render_access_unavailable()

    def _render_access_unavailable(self) -> None:
        """Avoid project audit/task data on this platform-control page."""

        self.access_flash.setVisible(False)
        self.access_main.setStyleSheet("")
        self.access_main.setText("外部 MCP 调用记录随项目作用域隔离")
        self.access_sub.setText(
            "平台控制页不读取项目任务或审计内容；请到当前项目任务中心查看来源为 MCP 的任务。"
        )
        self.access_sub.setVisible(True)
        self.access_reject.setVisible(False)
        self.access_denied.setVisible(False)
        self.access_updated.setText("")

    def _render_binding(self, status: dict) -> None:
        runtime = current_runtime()
        current_project = str(getattr(runtime, "project_id", "") or "").strip()
        bound = bool(status.get("project_bound"))
        bound_project = str(status.get("bound_project_id") or "").strip()
        if bound and current_project and bound_project == current_project:
            self.binding_main.setText(
                f"已绑定当前打开项目（{bound_project}）。关闭或切换本窗口后将自动撤销。"
            )
            self.bind_btn.setEnabled(False)
            self.unbind_btn.setEnabled(True)
            return
        if bound and current_project:
            self.binding_main.setText(
                f"服务当前绑定到项目 {bound_project}；不能用于本窗口打开的其他项目。"
                "请切回该项目的窗口解绑后再绑定。"
            )
            self.bind_btn.setEnabled(False)
            self.unbind_btn.setEnabled(False)
            return
        if bound:
            self.binding_main.setText(
                f"服务已绑定到项目 {bound_project}；请先打开该项目窗口后再解绑。"
            )
            self.bind_btn.setEnabled(False)
            self.unbind_btn.setEnabled(False)
            return
        if current_project:
            self.binding_main.setText(
                "尚未绑定当前打开项目；此时外部 tools/call 会被核心拒绝。"
            )
            self.bind_btn.setEnabled(True)
            self.unbind_btn.setEnabled(False)
            return
        self.binding_main.setText(
            "尚未绑定项目。请先在项目入口打开一个项目，再回来显式绑定。"
        )
        self.bind_btn.setEnabled(False)
        self.unbind_btn.setEnabled(False)

    def _bind_project(self) -> None:
        result = services.tool.mcp_bind_project()
        if not result.get("ok"):
            self._notify(
                f"绑定 MCP 项目失败：{result.get('error') or '原因未知'}",
                icon="alert-triangle",
            )
            return
        self._render_binding(result.get("mcp") or self._status)
        self._notify("已把外部 MCP 服务绑定到当前打开项目")

    def _unbind_project(self) -> None:
        result = services.tool.mcp_unbind_project()
        if not result.get("ok"):
            self._notify(
                f"解绑 MCP 项目失败：{result.get('error') or '原因未知'}",
                icon="alert-triangle",
            )
            return
        self._render_binding(result.get("mcp") or self._status)
        self._notify("已解绑当前项目的 MCP 服务")

    def _render_access(self, recent: dict) -> None:
        """渲染「外部接入」：最近一次外部调用 + 累计建了多少任务。

        三种"看起来一样、其实完全不同"的情况必须分开说：
          · 读不到记录（核心问题）—— 不许说成"没人调用过"；
          · 服务没开（使用者没点开关）—— 外部根本连不上；
          · 开着但没人来过（事实结论）—— 去查客户端配置。
        混成一句"暂无数据"会让人照着错的方向排查。
        """
        if not recent.get("ok"):
            self.access_main.setText(
                f"读取外部接入记录失败：{recent.get('error') or '原因未知'}"
            )
            self.access_main.setStyleSheet(f"color: {tokens.PALETTE['danger']};")
            self.access_sub.setText("这不代表没人调用过 —— 是记录读不到。")
            self.access_sub.setVisible(True)
            # 读不到就不摆"被拒"那一行：此刻的拒答数也是旧的，摆出来会被当成现在的事。
            self.access_reject.setVisible(False)
            self.access_denied.setVisible(False)
            return

        self.access_main.setStyleSheet("")

        # 「有人来过、但被挡在门外」—— 与"没人来过"分开说（2026-10-20）。
        # 它只在**本次启动**有记录时出现；重启后核心清零，不会挂着上周的警报。
        reject_count = int(self._status.get("reject_count") or 0)
        reject_at = str(self._status.get("last_reject") or "")
        if reject_count > 0 and reject_at:
            reason_code = str(self._status.get("last_reject_reason") or "")
            reason = MCP_REJECT_REASON.get(reason_code, "原因未记录")
            self.access_reject.setText(
                f"有请求被挡在门外：{reason}（最近一次 {reject_at}，"
                f"本次启动累计 {reject_count} 次）。"
            )
            self.access_reject.setVisible(True)
        else:
            self.access_reject.setVisible(False)

        last = recent.get("last") or None
        seq = int(last.get("seq") or 0) if last else 0
        # 一次性提示：只有**本次已取到过基线**之后、序号变大时才出现。
        # 首次取（基线 None）只记不报 —— 否则"历史上有过记录"会被说成"刚刚接通"。
        #
        # `new_arrival` 同时负责**收起**：这一句说的是"刚刚发生了一件事"，
        # 不是"现在在线"。如果它一直挂着，就会变成一个假的在线指示灯
        # （本服务无状态、客户端调完就走）—— 那正是这一页刻意不做的东西。
        new_arrival = False
        if self._known_access_seq is None:
            self._known_access_seq = seq
        elif seq > self._known_access_seq:
            self._known_access_seq = seq
            new_arrival = True
            self._flash_access(last)
        elif seq < self._known_access_seq:
            # 序号倒退 = 审计库被清空 / 换了数据目录。只更新基线，不当作"新接入"。
            self._known_access_seq = seq
        if not new_arrival:
            self.access_flash.setVisible(False)

        # 「进来了但被拒」——只在**它晚于最近一次成功调用**时显示。
        #
        # 为什么加这个条件：后来成功过就说明问题已经解决（典型的"项目归档 →
        # 取消归档 → 重试成功"）。旧拒绝继续挂在最上面，会变成一条陈旧警报，
        # 让人以为现在还坏着 —— 与"已接通提示只出现一次"是同一条原则。
        shown_denied = False
        denied_at = str(self._status.get("last_denied") or "")
        denied_reason = str(self._status.get("last_denied_reason") or "")
        if denied_at and denied_reason:
            # 比较必须用**原始时间戳**，不能用显示用的分钟串：
            # "被拒 → 改对 → 重试成功"常常发生在同一分钟（2026-10-20 真机实测：
            # 23:06 被拒、23:06 重试成功，分钟串相等被判成"未恢复"，旧的拒绝
            # 一直挂在新成功记录上面）。原始值是 RFC3339 UTC，字典序即时间序。
            denied_key = str(self._status.get("last_denied_utc") or "") or denied_at
            last_key = (
                str(last.get("ts_utc") or "") if last else ""
            ) or (str(last.get("time") or "") if last else "")
            if not last_key or denied_key >= last_key:
                tool = self._tool_display_name(
                    str(self._status.get("last_denied_tool") or "")
                )
                who = f"「{tool}」 · " if tool else ""
                self.access_denied.setText(
                    f"有调用被拒绝：{who}{denied_reason}（最近一次 {denied_at}）。"
                )
                self.access_denied.setVisible(True)
                shown_denied = True
        if not shown_denied:
            self.access_denied.setVisible(False)

        running = str(self._status.get("state") or "") == "running"

        if last is None:
            if running:
                # 握手过、但一个工具都没调 —— 与"没人连上来"是两件事：
                # 前者说明地址和令牌都对（握手成功才过得了门卫），
                # 后者说明配置可能根本没送到。分开说，排查方向才不跑偏。
                seen = str(self._status.get("last_seen") or "")
                client = str(self._status.get("last_seen_client") or "")
                if seen:
                    who = f"「{client}」" if client else "外部客户端"
                    # 有被拒记录时不能说"还没有调用过工具" —— 它调过，只是没成。
                    # 一句话说错方向，使用者会去查网络，而不是去查项目状态。
                    self.access_main.setText(
                        f"已连上{who}（{seen}），但还没有一次调用成功。"
                        if shown_denied
                        else f"已连上{who}（{seen}），但还没有调用过工具。"
                    )
                    self.access_sub.setText(
                        "能握手说明地址和令牌都对；被拒的原因见下一行。"
                        if shown_denied
                        else "能握手说明地址和令牌都对。调用被拒的记录在「最近活动」里"
                             "（事件名「MCP 调用被拒」）。"
                    )
                    self.access_sub.setVisible(True)
                else:
                    # 有被拒记录时不能说"没人连上来过" —— 有人来，只是没通过校验。
                    # 两句话必须不同，否则下面那行"被挡在门外"就成了自相矛盾。
                    self.access_main.setText(
                        "服务已开启，但还没有请求通过校验。"
                        if reject_count > 0
                        else "服务已开启，但还没有外部客户端连上来过。"
                    )
                    self.access_sub.setVisible(False)
            else:
                self.access_main.setText(
                    "服务未开启 —— 外部客户端现在连不上。"
                    "开启后，外部每调用一次都会记在这里。"
                )
                self.access_sub.setVisible(False)
            return

        bits = [str(last.get("time") or "—")]
        tool = self._tool_display_name(str(last.get("tool") or ""))
        if tool:
            bits.append(tool)
        target = str(last.get("target") or "")
        if target:
            bits.append(target)
        ports = str(last.get("ports") or "")
        if ports:
            # 端口要不要显示，是"扫了 2 个还是扫了 1-1000"的区别 —— 对使用者是两件事。
            bits.append(f"端口 {ports}")
        # 这次跑成没跑成（2026-10-20）：取不到就少这一句，不编。
        result = str(last.get("result") or "")
        if result:
            bits.append(result)
        line = " · ".join(bits)

        if running:
            # 有更晚的拒绝时，这一行实际是"最近一次**成功**调用" —— 不写"成功"，
            # 使用者会问"既然成功了，下面为什么说被拒"（真机截图一眼看出）。
            self.access_main.setText(
                f"最近一次成功调用：{line}" if shown_denied else f"最近一次调用：{line}"
            )
        else:
            self.access_main.setText(f"服务未开启。上次外部调用：{line}")

        total = int(recent.get("total") or 0)
        self.access_sub.setText(
            # "（重复请求不重复计）"不是啰嗦：外部 AI 常把同一次请求重发一遍
            # （网络抖动、自己重试），那些只算一条任务 —— 不写清，使用者会
            # 拿界面上的数字和客户端日志对不上，然后怀疑记录丢了。
            f"外部客户端累计通过 MCP 创建过 {total} 个任务（重复请求不重复计）。"
            "明细在任务中心（来源「MCP 客户端」）。"
        )
        self.access_sub.setVisible(True)

    def _flash_access(self, last: dict) -> None:
        """"刚接通"的一句提示（同一次打开期间只出现一次）。"""
        tool = self._tool_display_name(str(last.get("tool") or ""))
        what = f"「{tool}」" if tool else "一个工具"
        self.access_flash.setText(f"已接通：外部客户端刚通过 MCP 调用了{what}。")
        self.access_flash.setVisible(True)

    def _tool_display_name(self, name: str) -> str:
        """工具名 → 界面显示名（从核心给的工具清单里反查）。

        ⚠️ 不自己维护"英文名 → 中文名"的表：那张表与核心注册表必然分叉，
           分叉的表现是"清单里叫端口扫描、这里叫 port_scan"。查不到就退回
           原名 —— 宁可难看，也不编一个中文名。

        ⚠️ 必须**同时**比对 `name` 与 `alias`：清单里 `name` 是注册表的内部名
           （实测形如 `内置 portscan`），`alias` 才是对外别名（`port_scan`）。
           审计的 `detail.tool` 存的是前者，而外部客户端看到的是后者 ——
           只比对其中一个，另一半调用就会显示成内部名。
        """
        if not name:
            return ""
        for tool in self._status.get("tools") or []:
            if name in (str(tool.get("name") or ""), str(tool.get("alias") or "")):
                return str(tool.get("display_name") or name)
        return name

    def _render(self, st: dict) -> None:
        state = str(st.get("state") or "")

        self.state_badge.set_tone(
            MCP_STATE_TONE.get(state, "neutral"),
            MCP_STATE_LABEL.get(state, state or "未知"),
        )
        self.endpoint_label.setText(st.get("endpoint") or "—")
        # 协议版本：一律取核心给的值，取不到就「—」（不拿常量冒充"当前值"）。
        self.protocol_label.setText(str(st.get("protocol_version") or "—"))

        # 渲染期间屏蔽 toggled 回环（见 `_updating` 的说明）。
        self._updating = True
        try:
            self.enable_switch.setChecked(bool(st.get("enabled")))
            self.high_switch.setChecked(bool(st.get("high_risk_allowed")))
            # 端口：正在编辑时**不回填** —— 否则使用者打到一半被刷掉。
            if not self.port_input.hasFocus():
                self.port_input.setText(str(st.get("port") or ""))
        finally:
            self._updating = False

        # 令牌：只有运行中才有（核心口径）。
        #
        # 展示分两态（2026-10-18）：
        #   · 隐藏（默认）= 核心给的掩码「前 6 + 点 + 后 4」，一眼看出是密钥、能核对首尾；
        #   · 显示 = 全文，供手抄 / 核对；离开本页自动收回（hideEvent）。
        # 没有令牌时**留空 + 占位文案**，而不是塞一个「—」：
        # 空输入框本身就是「现在没有」，比一个符号更清楚（所有者截图反馈）。
        token = st.get("token") or ""
        masked = st.get("token_masked") or ""
        has_token = bool(token)
        if not has_token:
            self._token_revealed = False
        self._render_token(show_full=self._token_revealed and has_token)
        self.reveal_btn.setEnabled(has_token)
        self.copy_token_btn.setEnabled(has_token)
        self.copy_cfg_btn.setEnabled(has_token)
        self.regen_btn.setEnabled(has_token)

        # 致命原因与非致命提示是两种事实，不能塞进同一个框里。
        err = str(st.get("error") or "")
        self.error_label.setText(f"启动失败：{err}" if err else "")
        self.error_label.setVisible(bool(err))
        # 「重试开启」只在 failed 态出现（方案 §31）。别的状态下它是**假入口**：
        # 服务好好跑着，摆一个"重试开启"只会让使用者以为哪里出了问题。
        self.retry_btn.setVisible(state == "failed")

        notice = str(st.get("notice") or "")
        self.notice_label.setText(notice)
        self.notice_label.setVisible(bool(notice))

        # 改过端口才提醒「客户端要同步改配置」（方案 §30 / R-4）。
        # 只在当前端口仍是那次改成的端口时显示 —— 后端退回旧端口后，
        # 这条提示就不该再挂着（否则是在替一次失败的操作邀功）。
        cur_port = int(st.get("port") or 0)
        if self._port_changed_to and cur_port == self._port_changed_to:
            # ⚠️ 这里**不能写 Markdown 星号**：本行是 QLabel，不解析 `**`。
            #    2026-10-18 真机截图实测：星号原样显示成「**同步更新配置**」，
            #    看着像渲染坏了。要强调就靠语序，不靠标记（Banner 才吃 Markdown）。
            self.port_hint.setText(
                f"端口已改为 {cur_port} —— 已经接入的客户端要同步更新配置"
                f"（旧地址已失效，点「复制配置」拿新的）"
            )
            self.port_hint.setVisible(True)
        else:
            self.port_hint.setVisible(False)

        self._render_tools(
            st.get("tools") or [],
            high_allowed=bool(st.get("high_risk_allowed")),
        )

    def _render_tools(self, tools: list[dict], *, high_allowed: bool) -> None:
        self._tool_rows: list[QWidget] = []
        while self._tools_lay.count():
            item = self._tools_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                # ⚠️ 必须先 `setParent(None)` 再 `deleteLater()`。
                #
                # `deleteLater()` 只是**排队**等事件循环回收，而 `takeAt` 已经把
                # 它从布局里摘掉了 —— 于是它既不在布局里、又还没被销毁，
                # 仍然按**旧的几何**留在原位继续画。紧接着 addWidget 加进来的
                # 新行会画在同一块地方 → 两行字叠在一起。
                # 2026-10-17 真机截图实测：勾高危后清单下半屏文字互相重叠。
                # `setParent(None)` 当场把它从父级摘走（立刻不再绘制），
                # `deleteLater()` 再负责回收内存。
                widget.setParent(None)
                widget.deleteLater()

        if not tools:
            self._tools_summary.setText("当前没有对外工具")
            self._tools_empty.setText(
                "当前一个工具都没有 —— 若刚打开高危档，请刷新状态。"
            )
            self._tools_empty.setVisible(True)
            return
        self._tools_empty.setVisible(False)

        # 按档位分组（方案 §29/§30：「按档位分组列出」）。
        #
        # 为什么不平铺：档位决定"要不要手动开"，而这是使用者要做的**动作**。
        # 平铺时 7 个「默认开放」会把 2 个「要手动开」淹掉 ——
        # 他看不到那 2 个，就不会去开。分组标题把这件事说在明面上。
        # ⚠️ 档位与顺序**都来自核心**（`tier` 由 `Spec.RiskLevel` 派生），
        #    界面只管分组与计数，不重算档位。
        low = [t for t in tools if str(t.get("tier") or "") == "A"]
        high = [t for t in tools if str(t.get("tier") or "") != "A"]
        # 汇总行按"看得见几个"数（B 档现在始终列出来，只是灰着）。
        # 未开启时补一句"（未开启）"：不能让使用者把 9 个都当成现在就能用。
        self._tools_summary.setText(
            f"共 {len(tools)} 个 —— 默认开放 {len(low)} 个 · "
            f"高危需手动开启 {len(high)} 个"
            + ("" if high_allowed or not high else "（未开启，当前不可用）")
        )

        # 按档位分组（方案 §29/§30：「按档位分组列出」）。
        #
        # ⚠️ 2026-10-18（所有者截图反馈）：B 档**未开启时不再隐藏，而是整组灰掉**
        # —— 与页面上「显示 / 复制」按钮的禁用态同一套灰。
        # 只隐藏的话使用者不知道"勾上之后能得到什么"，也就不会去开。
        # 灰掉不是"可点的假入口"：行里没有任何可点控件，纯粹是预告。
        for items, title, dimmed in (
            (low, "默认开放", False),
            (high, "高危 · 需手动开启", not high_allowed),
        ):
            if not items:
                continue
            suffix = "（未开启）" if dimmed else ""
            header = QLabel(f"{title} · {len(items)} 个{suffix}")
            header.setStyleSheet(
                f"color: {tokens.PALETTE['text_disabled' if dimmed else 'text_secondary']};"
                f" font-weight: 600; font-size: {tokens.FONT_SIZE['small']};"
                f" padding-top: 4px;"
            )
            self._tools_lay.addWidget(header)
            for tool in items:
                row = self._tool_row(tool, dimmed=dimmed)
                self._tool_rows.append(row)
                self._tools_lay.addWidget(row)
        # 让新行**立刻**按新几何排好（不等下一次事件循环）：
        # 否则紧接着的截图 / 尺寸测量会拿到旧几何。
        self._tools_lay.activate()

    @staticmethod
    def _tool_row(tool: dict, *, dimmed: bool = False) -> QWidget:
        """一行工具。`dimmed=True` = 该档位没开启，整行按**禁用态**灰掉。

        ⚠️ 只改颜色，不加任何控件：灰掉是为了"看得见、知道开了能得到什么"，
        不是给一个点了没用的假入口。
        """
        row = QWidget()
        # 给验收脚本一个可判断的标记（不去猜颜色）。
        row.setProperty("mcpDimmed", dimmed)
        lay = QVBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(3)

        line = QHBoxLayout()
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(8)

        muted = tokens.PALETTE["text_disabled"]
        name = QLabel(str(tool.get("display_name") or tool.get("alias") or ""))
        name.setStyleSheet(
            "font-weight: 600;"
            + (f" color: {muted};" if dimmed else "")
        )
        line.addWidget(name, 0)

        alias = QLabel(str(tool.get("alias") or ""))
        alias.setStyleSheet(
            f"color: {muted if dimmed else tokens.PALETTE['text_tertiary']};"
            f" font-size: {tokens.FONT_SIZE['small']};"
        )
        line.addWidget(alias, 0)

        tier = str(tool.get("tier") or "")
        line.addWidget(StatusBadge(
            MCP_TIER_LABEL.get(tier, tier or "—"),
            tone_name="neutral" if dimmed else _TIER_TONE.get(tier, "neutral"),
        ), 0)

        risk = str(tool.get("risk_level") or "")
        line.addWidget(StatusBadge(
            str(tool.get("risk_label") or risk or "—"),
            tone_name="neutral" if dimmed else RISK_TONE.get(risk, "neutral"),
        ), 0)
        line.addStretch(1)
        lay.addLayout(line)

        desc = str(tool.get("description") or "")
        if desc:
            hint = QLabel(desc)
            hint.setWordWrap(True)
            hint.setStyleSheet(
                f"color: {muted if dimmed else tokens.PALETTE['text_tertiary']};"
                f" font-size: {tokens.FONT_SIZE['small']};"
            )
            lay.addWidget(hint)
        return row

    # ------------------------------------------------------------------
    # 动作（每个动作都**真的调核心**，失败原话带回）
    # ------------------------------------------------------------------
    def _toggle_service(self, checked: bool) -> None:
        if self._updating:
            return
        result = services.tool.mcp_set_enabled(bool(checked))
        self._report(result, "服务已开启" if checked else "服务已关闭")

    def _toggle_high_risk(self, allowed: bool) -> None:
        if self._updating:
            return
        result = services.tool.mcp_set_high_risk(bool(allowed))
        self._report(
            result,
            "已允许高危工具（清单已更新）" if allowed else "已关闭高危工具",
        )

    def _apply_port(self) -> None:
        raw = self.port_input.text().strip()
        # 只判"是不是整数"：范围（1024–65535）与占用由**核心**判 ——
        # 两处各写一份范围，迟早分叉（这里只做格式补全，不做校验）。
        if not raw.isdigit():
            self._notify("端口必须是数字", icon="alert-triangle")
            return
        port = int(raw)
        result = services.tool.mcp_set_port(port)
        if result.get("ok"):
            # 只有真换成了才挂那条"客户端要同步改配置"的提示。
            # 半成功（已退回旧端口）不算 —— 提示会与真实端点打架。
            self._port_changed_to = port
        self._report(
            result,
            f"端口已改为 {port} —— 请同步更新已接入客户端的配置（旧地址已失效）",
        )

    def _retry_enable(self) -> None:
        """失败态的「重试开启」（方案 §31）。

        与拨开关**不是同一条路**：开关此刻是关着的，使用者再拨一下也能重试，
        但那个动作读起来像"重新打开一个我从没开成的东西"；
        按钮写「重试开启」，说的是"我知道刚才失败了，再来一次"。
        """
        result = services.tool.mcp_set_enabled(True)
        self._report(result, "已重新开启服务")

    def _regenerate_token(self) -> None:
        dialog = ConfirmDialog(
            "重新生成访问令牌？",
            # ⚠️ 同样不许写星号：`ConfirmDialog` 的正文是普通 QLabel（不解析 Markdown）。
            "生成后旧令牌立即失效 —— 已经接入的 AI 客户端会立刻连不上，"
            "需要把新令牌重新填进去（「复制配置」里带的就是新的）。",
            confirm_text="重新生成",
            danger=True,
            parent=self.window_ref,
        )
        if not dialog.exec():
            return
        result = services.tool.mcp_regenerate_token()
        self._report(result, "令牌已重新生成（旧令牌已失效）")

    # ------------------------------------------------------------------
    # 令牌显示
    # ------------------------------------------------------------------
    def _render_token(self, *, show_full: bool) -> None:
        """把令牌写进只读字段（全文或掩码）。

        ⚠️ 掩码来自**核心**（`token_masked`），界面不自己截字符串 ——
        两处各截一份，迟早出现"界面显示的掩码与日志里对不上"。
        """
        token = str(self._status.get("token") or "")
        masked = str(self._status.get("token_masked") or "")
        self.token_field.setText(token if show_full and token else masked)
        # 长令牌默认从**开头**看（QLineEdit 聚焦后光标会跑到末尾）。
        self.token_field.setCursorPosition(0)
        self.reveal_btn.setText("隐藏" if show_full else "显示")

    def _toggle_token_visible(self) -> None:
        """显示 / 隐藏全文。没有令牌时按钮是灰的，这里只做兜底提示。"""
        token = str(self._status.get("token") or "")
        if not token:
            self._notify("服务未开启，当前没有令牌可显示", icon="alert-triangle")
            return
        self._token_revealed = not self._token_revealed
        self._render_token(show_full=self._token_revealed)
        if self._token_revealed:
            self._notify("令牌已显示全文 —— 离开本页会自动收回", icon="eye")

    def hideEvent(self, event):  # noqa: N802 - Qt 签名
        """离开本页（切页签 / 最小化）→ 收回全文。

        为什么必须收回：令牌只在运行中可见，而"显示"往往只是为了核对手抄；
        让一把可用密钥一直明晃晃挂在屏幕上，是屏幕共享 / 旁人路过时最没必要的暴露。
        """
        self._token_revealed = False
        # 「已接通」那句是"刚刚发生"的提示，不该跨页面挂着：离开就收掉，
        # 回来时由 `_known_access_seq` 决定还要不要报（已经报到过的不会再报）。
        self.access_flash.setVisible(False)
        super().hideEvent(event)

    def _copy_token(self) -> None:
        token = str(self._status.get("token") or "")
        if not token:
            self._notify("服务未开启，当前没有可复制的令牌", icon="alert-triangle")
            return
        QApplication.clipboard().setText(token)
        self._notify("令牌已复制到剪贴板（贴的时候注意别发到群里）",
                     icon="check-circle")

    def _copy_config(self) -> None:
        """复制一段能直接贴进 MCP 客户端的配置（含令牌）。"""
        token = str(self._status.get("token") or "")
        endpoint = str(self._status.get("endpoint") or "")
        if not token:
            self._notify("先开启服务再复制配置 —— 没有令牌的配置贴过去也连不上",
                         icon="alert-triangle")
            return
        payload = {
            "mcpServers": {
                "sagept": {
                    "url": endpoint,
                    "headers": {"Authorization": f"Bearer {token}"},
                }
            }
        }
        QApplication.clipboard().setText(
            json.dumps(payload, ensure_ascii=False, indent=2)
        )
        self._notify("配置已复制（含令牌，贴进客户端的 MCP 配置里即可）",
                     icon="check-circle")

    def _export_doc(self, notify) -> None:
        """导出「给外部 agent 看的说明书」。

        ⚠️ 内容由**核心生成**（唯一出处），界面只负责落盘 ——
        界面自己拼一份说明书，迟早与核心的实际口径分叉。
        文档里不含令牌全文（文件会流传）。
        """
        result = services.tool.mcp_doc()
        if not result.get("ok"):
            notify(f"导出失败：{result.get('error') or '核心未连接'}")
            return
        doc = str(result.get("doc") or "")
        if not doc.strip():
            notify("导出失败：核心返回的说明书是空的")
            return

        suggested = str(result.get("suggested_name") or "SagePT-MCP-接入说明.md")
        base_name = suggested[:-3] if suggested.lower().endswith(".md") else suggested
        # ⚠️ 经**模块属性**调（不是 `from ... import ask_save_path` 直引名字）：
        # 验收脚本要能把"另存为"换成替身（离屏环境弹真对话框会挂死整条验收），
        # 而直引名字会在导入时把函数对象钉死在本地命名空间，替换模块属性对它无效。
        # 与 `exporter.ask_save_path` 同一条先例。
        chosen = exporter.ask_save_path(
            self.window_ref, base_name, formats=_DOC_FORMATS
        )
        if chosen is None:
            return  # 使用者取消 —— 不是失败，不打扰
        path, _fmt = chosen
        try:
            exporter.write_text(path, doc)
        except OSError as exc:
            notify(f"导出失败：{exc}")
            return
        notify(f"说明书已导出到 {path}")

    # ------------------------------------------------------------------
    # 页面级导出口（页头「导出集成配置」跟着页签走时会调它）
    # ------------------------------------------------------------------
    def export_filtered(self, notify) -> None:
        self._export_doc(notify)

    # ------------------------------------------------------------------
    def _report(self, result: dict, ok_text: str) -> None:
        """写操作统一收尾：成功报成功、失败报**原话**，然后无论如何重新取一次状态。

        为什么无论成败都刷新：核心可能"半成功"（改端口失败已退回旧端口），
        那种情况下界面必须显示真实状态，而不是停在操作前的样子。
        """
        if result.get("ok"):
            self._notify(ok_text, icon="check-circle")
        else:
            self._notify(result.get("error") or "操作失败：核心没有给出原因",
                         icon="alert-triangle")
        self.refresh()

    def _notify(self, text: str, icon: str = "") -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            if icon:
                show(text, icon=icon)
            else:
                show(text)

    # ------------------------------------------------------------------
    def on_enter(self) -> None:
        self.refresh()
