"""知识库 · 知识库设置视图（向量批批次⑤，2026-10-03 接真）。

这一页显示**真实生效**的东西：索引是用哪个语义模型建的、多少维、算好了多少 /
失败多少、本机模型与索引登记一不一致。

⚠️ **参数设置区有意不显示**（所有者 2026-10-03 裁定「不显示参数区」）：切片大小 /
Top K / 相似度阈值这些当前都写死在核心与 AI 层（512/64、Top K 5、无阈值、
无重排、只用本地模型），摆成可调的下拉就是"骗人能调"（全仓零假数据口径）。

四个动作（都经核心 → AI 专线；向量库由 Python 进程独占，核心只转发）：
    重建索引 / 强制重建（换模型后） / 手动对账 / 手动放置模型文件

⚠️ 弹窗一律经 `dialogs.xxx(...)` 模块属性调用（离屏 E2E 要能替换掉）。
⚠️ 核心没连上时整页显示「核心未连接」—— 取值只走 `empty_state_notice()`，
在**显示空态的那一刻**取。
"""

from __future__ import annotations

from time import monotonic

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ...components.card import Card
from ...components.descriptions import Descriptions
from ...components.page import ScrollPane
from ...widgets.badge import StatusBadge
from ...widgets.banner import Banner
from ...widgets.button import DangerButton, PrimaryButton, SecondaryButton, SoftButton
from ...widgets.empty_state import EmptyState
from ...widgets.meter import Meter
from ....infrastructure.providers import backend as backend_state
from ....services import services
from . import dialogs


def _mb(n: int) -> str:
    """字节 → 人话 MB。**十进制**（1 MB = 1e6 字节）—— 与「约 587MB」同一口径。

    ⚠️ 别改成 MiB：文案里的 587MB 是按十进制写的（5 个模型文件合计
    586,807,163 字节），两套口径混着用，进度条上会出现"560 / 587"这种对不上的数。
    """
    return f"{max(0, int(n)) / 1_000_000:.0f} MB"


def _eta_text(seconds: float) -> str:
    """剩余秒数 → 「约剩 …」。量不出来（<=0）返回空串，界面据此不显示这一句。"""
    if seconds <= 0:
        return ""
    if seconds < 60:
        return f"约剩 {int(seconds)} 秒"
    if seconds < 3600:
        return f"约剩 {int(seconds // 60)} 分 {int(seconds % 60)} 秒"
    return f"约剩 {int(seconds // 3600)} 小时 {int((seconds % 3600) // 60)} 分"


#: 下载静默多久就在卡片上直说"没有新进展"（秒）。下载库是**持续写**的，
#: 静默这么久基本就是卡住 / 在反复重试网络 —— 不说的话，进度条停住时人分不清
#: 是"网慢"还是"死了"（2026-10-04 真机遇到过：7 分钟一个字节没写）。
#: ⚠️ 阈值放在**显示层**：取数层只报"已经静默了多少秒"这个事实。
_STALLED_NOTICE_SECONDS = 60.0


def _stalled_text(seconds: float) -> str:
    """静默时长 → 「已经 N 秒/分钟没有新进展」。"""
    if seconds < 120:
        return f"已经 {int(seconds)} 秒没有新进展"
    return f"已经 {int(seconds // 60)} 分钟没有新进展"


#: 建索引静默多久就直说"没有新进展"（秒）。
#: ⚠️ 比下载那条（60 秒）宽 —— 建索引的粒度是**一篇文档**，一篇特别大的文档
#: 逐片编码几十秒是正常的，60 秒会把"正常的大文档"误报成卡住。
#: ⚠️ 与下载一样，阈值放**显示层**：取数层只报"已经静默了多少秒"这个事实。
_INDEX_STALLED_NOTICE_SECONDS = 90.0


def _clear(layout) -> None:
    """清空一个布局里的全部控件（重绘用）。"""
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        elif item.layout() is not None:
            _clear(item.layout())


def _pending_hint_text(st: dict) -> str | None:
    """「有 N 篇待建索引但还没开跑」时那句实话；其余情况返回 None（不显示）。

    条件 = 待处理>0 且 处理中=0 且 **没在跑** —— 三者同时满足才是"排着队但没人
    动手"（2026-10-05 图4 的困惑：导入完看着像没反应，其实在等 600 秒巡检）。
    """
    if bool(st.get("index_running")):
        return None
    pending = int(st.get("docs_pending") or 0)
    if pending <= 0 or int(st.get("docs_in_progress") or 0) > 0:
        return None
    return (f"有 {pending} 篇待建索引 —— 后台将自动开始"
            "（AI 未连接时等它就绪后自动补跑）；也可点「重建索引」立即开始")


class KnowledgeSettingsView(ScrollPane):
    """知识库设置 —— 索引管理（接真）。"""

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(margins=(0, 0, 0, 0), parent=parent)
        self.window_ref = window
        self._status: dict = {}
        #: 模型异常（文件坏 / 上次下载失败）的弹窗每次会话只弹一次
        self._anomaly_notified = False
        #: 下载进度控件（只有下载中才建；`_render` 每次重建前先清空）。
        #: 留住引用是为了**就地刷新**：1 秒一次的那次只改这几个控件，不重建整页。
        self._prog_bar: Meter | None = None
        self._prog_pct: QLabel | None = None
        self._prog_detail: QLabel | None = None
        #: 估"约剩多久"用的第一个采样 (monotonic 秒, 已下字节)。
        #: 用**全程平均速率**而不是每秒瞬时差 —— 瞬时差抖得厉害，"约剩"会乱跳。
        self._prog_sample: tuple[float, int] | None = None
        #: 建索引进度控件（只有真在算才建；与下载共用同一套就地刷新机制）。
        #: ⚠️ 与下载的 `_prog_*` **分开存**：两件事可以各自独立发生，共用一份引用
        #: 会在"下载完但还在建索引"这类重叠态里互相踩。
        self._idx_bar: Meter | None = None
        self._idx_pct: QLabel | None = None
        self._idx_detail: QLabel | None = None
        #: 「索引健康度」那排数字（文档总数 / 已完成 / 待处理 / …）—— 建索引期间
        #: 要**就地改**，否则上面写着"待处理 26"、下面进度条写着"已处理 16 / 42"，
        #: 同屏自相矛盾。
        self._health_counts: Descriptions | None = None
        #: 「有 N 篇待建索引但还没开跑」那行实话（②-3）—— 条件不满足时整条隐藏，
        #: 也要能就地显隐（`_apply_health_counts` 里改）。
        self._pending_hint: Banner | None = None
        #: 模型下载 / 建索引都是后台长动作 —— 期间 1 秒刷一次，进度条才是"走"的
        #: （原来 5 秒一跳，一格一格地蹦）。
        self._live_timer = QTimer(self)
        self._live_timer.setInterval(1_000)
        self._live_timer.timeout.connect(lambda: self._tick())

        self._stack = QStackedWidget()

        self._notice_holder = QWidget()
        nlay = QVBoxLayout(self._notice_holder)
        nlay.setContentsMargins(0, 0, 0, 0)
        nlay.addStretch(1)
        self._notice = EmptyState(icon="plug", title="", description="", compact=True)
        nlay.addWidget(self._notice, 0)
        nlay.addStretch(1)

        self._content = QWidget()
        self._body = QVBoxLayout(self._content)
        self._body.setContentsMargins(0, 0, 0, 0)
        self._body.setSpacing(16)

        self._stack.addWidget(self._notice_holder)
        self._stack.addWidget(self._content)
        self.add(self._stack, 1)

        # 构造期先把空态文案摆对（此刻若核心没连上就是「核心未连接」）——
        # 别等 on_enter 才填，否则页签刚建出来的一瞬间标题是空的。
        _title, _desc = backend_state.empty_state_notice()
        self._notice.set_text(_title, _desc)

    # ------------------------------------------------------------------ 生命周期
    def on_enter(self) -> None:
        self.scroll_to_top()
        self.refresh()

    @staticmethod
    def _live(st: dict) -> bool:
        """还有长动作在后台跑吗（模型下载 / 建索引）—— 有就开定时刷新。"""
        return bool(st.get("downloading")) or bool(st.get("index_running"))

    def refresh(self) -> None:
        """重取并**整页重绘**。核心没连上 → 「核心未连接」整页空态。

        ⚠️ 长动作期间（下载 / 建索引）**别**每秒调这个 ——
        定时器走 `_tick()`（只就地改进度控件）。
        """
        if not backend_state.BACKEND_READY:
            title, desc = backend_state.empty_state_notice()
            self._notice.set_text(title, desc)
            self._stack.setCurrentIndex(0)
            self._live_timer.stop()
            return
        self._status = services.knowledge.index_status()
        self._render(self._status)
        self._stack.setCurrentIndex(1)
        self._warn_if_anomaly()
        # 还有长动作在跑 → 继续定时刷；都了结（就绪 / 失败 / 算完）→ 停。
        if self._live(self._status):
            self._live_timer.start()
        else:
            self._live_timer.stop()
            # 下载结束 → 丢掉速率基线：下一次下载从零重采，
            # 免得拿上一轮的速率给新一轮算"约剩"。
            self._prog_sample = None

    def _tick(self) -> None:
        """长动作期间的定时刷新：**只就地改控件，不重建整页**。

        ⚠️ 不能每秒调 `refresh()`：那会 `_clear()` 掉三张卡重画 —— 会闪，还会把
        滚动位置顶跑（首页数字卡当年踩过同一个坑，改法是就地改标签）。
        只有"形状变了"（下完了 / 算完了 / 卡片被重建过）才回去走整页重绘 ——
        判据是**该出现的块有没有出现**，不是某个数字变没变。
        """
        if not backend_state.BACKEND_READY:
            self._live_timer.stop()
            return
        st = services.knowledge.index_status()
        dl_live = bool(st.get("downloading")) and not bool(st.get("model_available"))
        idx_live = bool(st.get("index_running"))
        # 形状对不上（该出现的块没出现 / 不该出现的块出现了）→ 整页重绘。
        if (dl_live != (self._prog_bar is not None)
                or idx_live != (self._idx_bar is not None)):
            self.refresh()
            return
        self._status = st
        self._apply_progress(st)
        self._apply_index_progress(st)
        self._apply_health_counts(st)

    # ------------------------------------------------------------------ 绘制
    def _render(self, st: dict) -> None:
        # 重建前先清空就地刷新用的引用 —— 旧控件马上会被 deleteLater，
        # 留着引用会让 1 秒一次的定时器去改一个已销毁的对象。
        self._prog_bar = None
        self._prog_pct = None
        self._prog_detail = None
        self._idx_bar = None
        self._idx_pct = None
        self._idx_detail = None
        self._health_counts = None
        self._pending_hint = None
        _clear(self._body)
        self._body.addWidget(self._model_card(st))
        self._body.addWidget(self._health_card(st))
        self._body.addWidget(self._ops_card(st))
        self._body.addStretch(1)

    def _model_card(self, st: dict) -> Card:
        registered = bool(st.get("registered"))
        available = bool(st.get("model_available"))
        consistent = bool(st.get("consistent"))
        downloading = bool(st.get("downloading"))

        card = Card(title="语义模型", icon="cpu",
                    subtitle="索引是用哪个模型建的 · 本机模型现在能不能用")
        if consistent:
            badge = StatusBadge("一致", tone_name="success", dot=True)
        elif not registered:
            badge = StatusBadge("尚未建立索引", tone_name="neutral", dot=True)
        elif not available:
            # 本机模型还没就绪（从没下过 / 下到一半 / 正在下）→ **还没法比**，
            # 不是"不一致"。标红会让人以为出故障（2026-10-04 真机反馈：
            # 下载中挂着一个红字"不一致"，看着像坏了）。
            badge = StatusBadge("待模型就绪后比对", tone_name="neutral", dot=True)
        else:
            badge = StatusBadge("不一致", tone_name="danger", dot=True)
        card.add(Descriptions([
            ("索引所用模型", st.get("registered_model") or "—"),
            ("向量维度", st.get("registered_dim") or "—"),
            ("本机模型", st.get("local_model") or "未就绪"),
            ("指纹一致性", badge),
        ], columns=4))

        if not available:
            # 降级态如实说（验收③的 UI 半边）：语义未启用 ≠ 知识库不可用。
            # ⚠️ 下载中横幅走 **info** 色：那会儿 `model_note` 已经是纯"正在下载"
            #    的人话（AI 侧不再把"文件还没下完"报成"校验未通过"），再配 warning
            #    橙底会把正常下载显示得像故障（2026-10-04 红框截图查出的真缺陷）。
            card.add(Banner(
                st.get("model_note")
                or "语义检索未启用（关键词检索与 AI 引用出处照常）",
                tone_name="info" if downloading else "warning"))
            if downloading:
                # 进度条（2026-10-04 所有者裁定）：字节事实来自 AI，
                # 比例是这里算的 —— 唯一落点 `_apply_progress()`。
                card.add(self._build_progress(st))
            # 手动下载入口（2026-10-04 改自动为手动）：缺模型 / 模型坏了都可以
            # 从这里补 —— 下载会自愈（缺失重下、损坏作废重下，幂等）。
            # 下载中按钮禁用变"正在下载…"，防重复触发（幂等闸在 AI 侧，这里防误会）。
            dl_row = QHBoxLayout()
            dl_row.setContentsMargins(0, 0, 0, 0)
            dl_row.setSpacing(10)
            if downloading:
                dl_btn = SoftButton("正在下载模型…", icon="download")
                dl_btn.setEnabled(False)
            else:
                dl_btn = PrimaryButton("下载模型", icon="download")
                dl_btn.clicked.connect(lambda _=False: self._on_download_model())
            dl_row.addWidget(dl_btn)
            dl_row.addStretch(1)
            card.add_layout(dl_row)
            hint = QLabel(
                "下载期间可以照常用关键词检索与 AI 引用出处；离开这一页也会继续下。"
                if downloading else
                "点「下载模型」才开始联网下载（约 587MB，仅此一次）；"
                "完成后自动开始整理资料。")
            hint.setObjectName("SettingDesc")
            hint.setWordWrap(True)
            card.add(hint)
        else:
            # 删除模型（2026-10-04「能进也能出」）：只有模型在位时才出现 ——
            # 它是"彻底关闭语义功能"的唯一干净出口（连带清向量索引与登记），
            # 手动删文件夹会留幽灵索引误导人。破坏性动作：二次确认 + 审计留底。
            dl_row = QHBoxLayout()
            dl_row.setContentsMargins(0, 0, 0, 0)
            dl_row.setSpacing(10)
            del_btn = DangerButton("删除模型", icon="trash-2")
            del_btn.clicked.connect(lambda _=False: self._on_delete_model())
            dl_row.addWidget(del_btn)
            dl_row.addStretch(1)
            card.add_layout(dl_row)
            hint = QLabel("不要语义检索了？点「删除模型」腾出约 587MB —— "
                          "已算好的向量索引会一并清掉，想再用随时重新下载。")
            hint.setObjectName("SettingDesc")
            hint.setWordWrap(True)
            card.add(hint)
            if registered and not consistent:
                card.add(Banner(
                    "本机模型与索引登记的不是同一个 —— 语义检索会被指纹校验拒绝，"
                    "请用「强制重建」按当前模型重算。", tone_name="danger"))
        return card

    def _health_card(self, st: dict) -> Card:
        card = Card(title="索引健康度", icon="database",
                    subtitle="文档向量状态分布 · 真数据，来自核心状态表")
        if bool(st.get("registered")):
            card.add(Descriptions([
                ("已索引文档", f"{int(st.get('registered_docs') or 0)} 篇"),
                ("已索引切片", f"{int(st.get('registered_chunks') or 0)} 片"),
                ("最近建成", st.get("registered_at") or "—"),
                ("向量集合", "按作用域分区（系统/平台版本/项目）"),
            ], columns=4))
        else:
            card.add(Banner("还没有建立过向量索引 —— 语义检索当前不参与检索结果。",
                            tone_name="info"))
        # 留住引用：建索引期间 `_tick()` 就地改这五个数（不重建整页）——
        # 进度条在走、上面的分布数字却冻着，同屏就是两个说法。
        self._health_counts = Descriptions([
            ("文档总数", str(int(st.get("docs_total") or 0))),
            ("已完成", str(int(st.get("docs_done") or 0))),
            ("待处理", str(int(st.get("docs_pending") or 0))),
            ("处理中", str(int(st.get("docs_in_progress") or 0))),
            ("失败", str(int(st.get("docs_failed") or 0))),
        ], columns=5)
        card.add(self._health_counts)

        # ②-3（2026-10-05）：排着队但没在跑时**如实说** —— 导入后自动触发与巡检
        # 兜底都在后台，人却看不到"还没开始"这个中间态（图4 的困惑正来自这里）。
        # 条件不满足（真在跑 / 没事可做）→ 整条隐藏，不占地方（快照也不受影响）。
        hint = _pending_hint_text(st)
        self._pending_hint = Banner(hint or "", tone_name="info")
        self._pending_hint.setVisible(hint is not None)
        card.add(self._pending_hint)
        return card

    def _ops_card(self, st: dict) -> Card:
        card = Card(title="索引操作", icon="cog",
                    subtitle="向量库由 AI 进程独占；界面只发指令，核心转发")
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)

        # 正在算 → 这一排全禁用：AI 侧本来就会拒第二个请求（单飞锁），
        # 但按钮可点却不响应是"点了没反应"，不如当场变灰说清在忙什么。
        running = bool(st.get("index_running"))
        if running:
            rebuild = SoftButton("正在重建索引…", icon="refresh")
            rebuild.setEnabled(False)
        else:
            rebuild = PrimaryButton("重建索引", icon="refresh")
            rebuild.clicked.connect(lambda _=False: self._on_rebuild(fresh=False))
        force = SecondaryButton("强制重建（换模型后）", icon="alert-triangle")
        force.clicked.connect(lambda _=False: self._on_rebuild(fresh=True))
        reconcile = SoftButton("对账", icon="check-circle")
        reconcile.clicked.connect(lambda _=False: self._on_reconcile())
        place = SoftButton("手动放置模型文件", icon="folder")
        place.clicked.connect(lambda _=False: self._on_place_model())
        for btn in (rebuild, force, reconcile, place):
            if running:
                btn.setEnabled(False)
            row.addWidget(btn)
        row.addStretch(1)
        card.add_layout(row)

        if running:
            # 进度条（2026-10-05 所有者裁定）：事实来自 AI，比例是这里算的 ——
            # 唯一落点 `_apply_index_progress()`。
            card.add(self._build_index_progress(st))

        hint = QLabel(
            "重建期间可以照常用关键词检索与 AI 引用出处；离开这一页也会继续算，"
            "回来后进度条还在。"
            if running else
            "没网时：把模型文件放在同一个目录里，点「手动放置模型文件」选中它 —— "
            "会走同一套 sha256 校验，通过后才启用。")
        hint.setObjectName("SettingDesc")
        hint.setWordWrap(True)
        card.add(hint)
        return card

    # ------------------------------------------------------------------ 长动作进度
    @staticmethod
    def _progress_block(prefix: str) -> tuple[QWidget, Meter, QLabel, QLabel]:
        """进度块骨架：进度条 + 右侧百分比 + 下面一行明细。

        下载与建索引**长得一样、语义不同**（一个是字节、一个是篇数），所以只共用
        这层骨架，各自的比例与明细文案留在各自的 `_apply_*` 里。
        """
        holder = QWidget()
        lay = QVBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        bar = Meter(0, max_value=100, tone_name="primary", height=8)
        bar.setObjectName(f"{prefix}Progress")
        pct = QLabel("")
        pct.setObjectName(f"{prefix}Percent")
        row.addWidget(bar, 1)
        row.addWidget(pct, 0)
        lay.addLayout(row)

        detail = QLabel("")
        detail.setObjectName("SettingDesc")
        detail.setWordWrap(True)
        lay.addWidget(detail)
        return holder, bar, pct, detail

    def _build_progress(self, st: dict) -> QWidget:
        """模型下载进度块（「已下载 X / Y · 约剩 …」）。

        ⚠️ 控件引用留在 `self._prog_*` 上 —— 下载期间 1 秒一次的 `_tick()` 只改
        这几个控件，**不重建整页**（重建会闪、还会顶跑滚动位置）。
        """
        holder, bar, pct, detail = self._progress_block("Download")
        self._prog_bar, self._prog_pct, self._prog_detail = bar, pct, detail
        self._apply_progress(st)
        return holder

    def _build_index_progress(self, st: dict) -> QWidget:
        """建索引进度块（「已处理 X / Y 篇 · 正在处理《…》」）。

        ⚠️ 与下载那条同一套就地刷新机制：引用留在 `self._idx_*` 上，
        `_tick()` 只改控件、不重建整页。
        """
        holder, bar, pct, detail = self._progress_block("Index")
        self._idx_bar, self._idx_pct, self._idx_detail = bar, pct, detail
        self._apply_index_progress(st)
        return holder

    def _apply_progress(self, st: dict) -> None:
        """把字节事实写进进度控件（**唯一落点**：建块时与每秒刷新都走这里）。

        ⚠️ 量不到总量（旧核心 / AI 不在）→ 不画比例、不显示百分比，只留一句
        「正在下载…」。**绝不编一个百分比** —— "不知道"不许冒充"0%"。

        ⚠️ 「约剩」是**估算**：用全程平均速率算（不是每秒瞬时差，那个抖得厉害）。
        采样不足 2 秒就先不显示 —— 宁可不说，也不给一个乱跳的数。

        ⚠️ 长时间没有新字节 → 进度条转警告色 + 直说"已经 N 分钟没有新进展"：
        条停住时人分不清是"网慢"还是"卡死了"，而这两种情况的处置完全不同。
        """
        if self._prog_bar is None or self._prog_pct is None or self._prog_detail is None:
            return
        done = int(st.get("download_done_bytes") or 0)
        total = int(st.get("download_total_bytes") or 0)
        stalled = float(st.get("download_stalled_seconds") or 0)
        stall_note = _stalled_text(stalled) if stalled >= _STALLED_NOTICE_SECONDS else ""
        self._prog_bar.set_tone("warning" if stall_note else "primary")

        if total <= 0:
            # 量不到总量 → 不画比例（绝不编一个百分比），但"卡住了"照样要说
            self._prog_bar.setVisible(False)
            self._prog_pct.setText("正在下载…")
            self._prog_detail.setText(stall_note)
            return
        done = min(max(done, 0), total)   # 元数据文件会多出几 KB，别让"已下载"超过总量
        now = monotonic()
        if self._prog_sample is None or done < self._prog_sample[1]:
            # 第一次采样，或字节数倒退（= 换了一轮下载）→ 重设速率基线
            self._prog_sample = (now, done)
        self._prog_bar.setVisible(True)
        self._prog_bar.set_value(done / total * 100)
        self._prog_pct.setText(f"{done / total * 100:.0f}%")

        detail = f"已下载 {_mb(done)} / {_mb(total)}"
        elapsed = now - self._prog_sample[0]
        moved = done - self._prog_sample[1]
        if elapsed >= 2.0 and moved > 0:
            rate = moved / elapsed
            eta = _eta_text((total - done) / rate) if rate > 0 else ""
            if eta:
                detail += f" · {eta}"
        if stall_note:
            detail += f" · {stall_note}"
        self._prog_detail.setText(detail)

    def _apply_index_progress(self, st: dict) -> None:
        """把"这一轮建索引跑到哪了"写进进度控件（**唯一落点**）。

        ⚠️ 与下载那条同口径：量不到总量（旧核心 / AI 不在）→ 不画比例、不显示
        百分比，只留一句「正在建索引…」。**绝不编一个百分比** ——
        "不知道"不许冒充"0%"。

        ⚠️ 分母是**本轮**要处理的篇数（`index_run_total`），不是全库篇数 ——
        全库那 42 篇里 39 篇早就好了，用全库数字一上来就 93%（见 proto 注释）。

        ⚠️ **不做「约剩」**（2026-10-05 所有者裁定）：每篇文档大小差很多，按
        篇/秒估出来的数会一会儿跳"约剩 30 秒"、一会儿跳"约剩 5 分钟"，反而添乱。
        下载那条能估是因为字节流速稳定，篇数流速不稳定 —— 两件事不能照抄。
        """
        if self._idx_bar is None or self._idx_pct is None or self._idx_detail is None:
            return
        done = int(st.get("index_run_done") or 0)
        total = int(st.get("index_run_total") or 0)
        title = str(st.get("index_current_title") or "")
        stalled = float(st.get("index_stalled_seconds") or 0)
        stall_note = (_stalled_text(stalled)
                      if stalled >= _INDEX_STALLED_NOTICE_SECONDS else "")
        self._idx_bar.set_tone("warning" if stall_note else "primary")

        if total <= 0:
            # 量不到本轮总量 → 不画比例（绝不编一个百分比），但"卡住了"照样要说
            self._idx_bar.setVisible(False)
            self._idx_pct.setText("正在建索引…")
            self._idx_detail.setText(stall_note)
            return
        done = min(max(done, 0), total)
        self._idx_bar.setVisible(True)
        self._idx_bar.set_value(done / total * 100)
        self._idx_pct.setText(f"{done / total * 100:.0f}%")

        detail = f"已处理 {done} / {total} 篇"
        if title:
            # 42 篇这个量级，"正在处理哪一篇"比百分比更让人踏实（每篇耗时不一样）。
            detail += f" · 正在处理：《{title}》"
        if stall_note:
            detail += f" · {stall_note}"
        self._idx_detail.setText(detail)

    def _apply_health_counts(self, st: dict) -> None:
        """就地刷新「索引健康度」那排数字（与进度条同一次 tick）。

        ⚠️ 不重建控件：`Descriptions.set_values()` 只改文本（见其 docstring）。
        """
        if self._health_counts is None:
            return
        self._health_counts.set_values([
            int(st.get("docs_total") or 0),
            int(st.get("docs_done") or 0),
            int(st.get("docs_pending") or 0),
            int(st.get("docs_in_progress") or 0),
            int(st.get("docs_failed") or 0),
        ])
        # ②-3 那行实话也跟着就地显隐（条件变了不必整页重绘）。
        if self._pending_hint is not None:
            hint = _pending_hint_text(st)
            if hint is None:
                self._pending_hint.setVisible(False)
            else:
                self._pending_hint.set_text(hint)
                self._pending_hint.setVisible(True)

    # ------------------------------------------------------------------ 动作
    def _parent(self) -> QWidget | None:
        return self.window_ref or self

    def _on_rebuild(self, *, fresh: bool) -> None:
        if not backend_state.BACKEND_READY:
            return
        st = self._status or services.knowledge.index_status()
        if not bool(st.get("model_available")):
            # 没有可用模型时重建是空转（AI 侧直接 model_unavailable）——
            # 与其让它静默无事发生，不如当场说清为什么。
            dialogs.show_notice(
                self._parent(), "语义检索未启用",
                st.get("model_note") or "本机没有可用的模型文件，先放置模型再重建。",
                danger=True)
            return
        if not dialogs.confirm_rebuild(self._parent(), fresh=fresh):
            return
        result = services.knowledge.rebuild_index(fresh=fresh)
        started = bool(result.get("started"))
        # 「没有待处理的文档」是**中性**的（索引已是最新，不是出错）—— 标红会让人
        # 以为坏了（2026-10-04「指纹不一致」红字同款教训）。判据本身在核心
        # （它才是文档状态表的唯一写者），这里只决定**颜色**：拿刚取到的状态
        # 判断"本来就没活可干"。
        idle_work = (not fresh) and (
            int(st.get("docs_pending") or 0)
            + int(st.get("docs_in_progress") or 0)) == 0
        dialogs.show_notice(self._parent(), "重建索引",
                            str(result.get("detail") or "已提交"),
                            danger=not started and not idle_work)
        self.refresh()

    def _on_reconcile(self) -> None:
        if not backend_state.BACKEND_READY:
            return
        result = services.knowledge.reconcile_index()
        dialogs.show_notice(self._parent(), "对账",
                            str(result.get("detail") or "对账完成"))
        self.refresh()

    def _on_place_model(self) -> None:
        if not backend_state.BACKEND_READY:
            return
        source = dialogs.pick_model_dir(self._parent())
        if not source:
            return
        result = services.knowledge.place_model(source)
        if bool(result.get("ok")):
            self._anomaly_notified = False
            dialogs.show_notice(self._parent(), "放置模型文件",
                                str(result.get("detail") or "模型已就位并通过校验"))
        else:
            problems = list(result.get("problems") or [])
            text = str(result.get("detail") or "模型校验未通过")
            if problems:
                text += "\n\n" + "\n".join(f"· {p}" for p in problems)
            dialogs.show_notice(self._parent(), "模型文件校验未通过", text, danger=True)
        self.refresh()

    def _on_download_model(self) -> None:
        """手动下载模型（2026-10-04 改自动为手动）：点按钮 = 人工确认出网。

        回执立即弹（started 与否都说人话）；真实进度交给定时刷新 ——
        「正在下载…」→「已就绪 / 失败+原因」不用人再刷。
        """
        if not backend_state.BACKEND_READY:
            return
        result = services.knowledge.download_model()
        dialogs.show_notice(self._parent(), "下载模型",
                            str(result.get("detail") or "已提交"),
                            danger=not bool(result.get("started")))
        self.refresh()

    def _on_delete_model(self) -> None:
        """删除模型（破坏性，2026-10-04）：二次确认后走 核心 → AI 一并删干净。

        AI 删文件+向量 → 核心收尾（状态表打回 pending、撤销索引登记）；
        拒绝（在飞 / AI 不在）与失败都原话上屏 —— "删没删成"绝不含糊。
        """
        if not backend_state.BACKEND_READY:
            return
        st = self._status or services.knowledge.index_status()
        if not dialogs.confirm_delete_model(self._parent(), st):
            return
        result = services.knowledge.delete_model()
        dialogs.show_notice(self._parent(), "删除模型",
                            str(result.get("detail") or "已提交"),
                            danger=not bool(result.get("deleted")))
        self._anomaly_notified = False
        self.refresh()

    def _warn_if_anomaly(self) -> None:
        """进入页面时，模型**异常**（文件坏 / 上次下载失败）弹一次窗告知。

        ⚠️ 「本机还没放模型」是**合法状态**（语义检索未启用、关键词照常），
        常驻卡片显示即可，**不弹窗** —— 每次进页面都弹会把人烦到不再看弹窗。
        """
        st = self._status or {}
        # ⚠️ **下载中一律不算异常**：文件本来就没下完，这时候弹"模型文件有问题"
        #    是纯误报（新一轮下载正跑着，`download_failed` 可能还挂着上一轮的失败）。
        #    2026-10-04 红框截图查出的真缺陷：下载中一进这页就弹红窗说"语义检索已停用"。
        if bool(st.get("downloading")):
            return
        anomaly = (st.get("model_state") == "invalid") or bool(st.get("download_failed"))
        if not anomaly or self._anomaly_notified:
            return
        self._anomaly_notified = True
        dialogs.show_notice(
            self._parent(), "模型文件有问题",
            st.get("model_note") or "本机模型文件未通过校验，语义检索已停用。",
            danger=True)
