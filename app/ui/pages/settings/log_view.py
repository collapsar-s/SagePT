"""系统设置 · 日志视图。

系统日志与审计日志必须区分（§40）：
    系统日志回答「系统是怎么运行的？」
    审计日志回答「用户做了什么？」

设计 D-23 / C-14 把**审计的查看入口**定在这一页：按 操作者 / 事件类型 / 项目
检索（原「安全策略 → 审计日志」页签的检索能力并入此处）。所以本页有两块：
系统日志（级别 / 保留策略 / 日志文件）与**审计记录检索**。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ...widgets.badge import make_badge_spec
from ...widgets.banner import Banner
from ...widgets.button import SecondaryButton
from ...widgets.empty_state import EmptyState
from ...widgets.inputs import SearchBox, Select
from ...widgets.pagination import Pagination
from ...widgets.switch import Switch
from ...components.card import Card, CardHeader
from ...components.exporter import ask_save_path, open_directory
from ...components.log_view import LogView
from ...components.table import Column, DataTable
from ....core import config
from ....infrastructure.log_export import export_logs
from ....infrastructure.providers import backend
from ....infrastructure.providers.backend import (
    NOT_IMPLEMENTED_DESC,
    NOT_IMPLEMENTED_TITLE,
    empty_state_notice,
)
from ....services import services
from ...theme import tokens
from .common import SettingGroupsView
# 大小显示与「数据管理 → 三库一目录」用**同一个函数**：两页挨着，同一个
# "2.4 MB" 在两处显示成不同精度会立刻被看出来（口径只能有一份）。
from .data_view import _format_size

_FILE_STATUS_TONE = {"正常": "success", "有告警": "warning"}

#: 审计表格的行高与表头高。行高比业务列表矮一点：审计是"翻账"，
#: 一屏能多看一眼就多看一眼。
_AUDIT_ROW_HEIGHT = 40
_AUDIT_HEADER_HEIGHT = 38

#: 三个筛选下拉的（键, 显示名, 取数方法）。显示名是给人看的，落库代号在
#: `_audit_options` 里按下标一一对应 —— 见 `_audit_card` 的说明。
_AUDIT_FILTERS: tuple[tuple[str, str], ...] = (
    ("project", "全部项目"),
    ("event_type", "全部类型"),
    ("actor", "全部操作者"),
)


def _format_updated(raw: str) -> str:
    """ISO 时间（核心给的是 UTC）→ 本地 `YYYY-MM-DD HH:MM`。

    核心回空串或格式认不出 → 返回 "—"，**不显示"刚刚"这类猜出来的话**
    （全平台「查不到显示「—」」）。秒不显示：日志页看的是"哪一天的哪一分钟"。
    """
    if not raw:
        return "—"
    try:
        moment = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return "—"
    return moment.astimezone().strftime("%Y-%m-%d %H:%M")


#: 日志内容卡的三个筛选项 —— `(键, 显示名, 选项)`。
#:
#: ⚠️ 级别传的是**代号**（`WARN`），不是标签：核心按代号比大小（"警告及以上"含 ERROR）。
#:    与审计那三个下拉"显示人话、传落库代号"是同一条做法。
_CONTENT_COMPONENTS: tuple[tuple[str, str], ...] = (
    ("", "全部组件"),
    ("core", "核心"),
    ("ai", "AI 层"),
    ("app", "界面"),
)
_CONTENT_LEVELS: tuple[tuple[str, str], ...] = (
    ("", "全部级别"),
    ("WARN", "警告及以上"),
    ("ERROR", "仅错误"),
)

#: 实时跟随的轮询间隔（毫秒）。
#:
#: ⚠️ 用**定时拉**而不是长连接：审计检索那边记过一条教训 ——
#:    流式推送在界面线程上没有超时兜底，核心一卡就把界面无限挂住。
#:    2 秒一次的 unary 调用有天然上限，最坏只是"这次没拉到"。
_FOLLOW_INTERVAL_MS = 2000

#: 视图里最多保留多少行（跟随开一整天会攒几万行，必须有头）。
#: 超过就丢**最旧的** —— 跟随场景下使用者要看的是最近的。
_CONTENT_MAX_ROWS = 500


def _default_export_name() -> str:
    """导出默认文件名：`SagePT日志-2026-10-24`。

    带日期是为了**同一天导两次不互相覆盖**（第二次会由对话框自己加 -2）。
    不带时分：文件名太长反而不好认，使用者要区分时自己改。
    """
    return f"SagePT日志-{datetime.now().strftime('%Y-%m-%d')}"


def _line_tone(text: str, **_kw: object) -> str:
    """按行首级别着色（级别已被取数层放在正文最前面）。

    返回空串 = 不着色（普通正文）。这样 ERROR 一眼能扫出来，
    而 INFO 不会整片染蓝（整片彩色等于没重点）。
    """
    if text.startswith("ERROR"):
        return "danger"
    if text.startswith("WARN"):
        return "warning"
    return ""


class LogSettingsView(SettingGroupsView):
    """日志：级别 / 保留策略 / 日志文件 / 审计记录检索。"""

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        # 这几个状态必须在基类构造**之前**就位 —— 基类构造里会调 footer_widgets()
        self._audit_page = 1
        self._audit_selects: dict[str, Select] = {}
        self._audit_options: dict[str, list[tuple[str, str]]] = {}
        # ★ 日志内容 / 实时跟随（2026-10-24）：
        #   `_content_rows` = 当前视图持有的原始行（含 `raw_time`，跟随要靠它做锚点）；
        #   `_follow_since` = 上一次最后一行的**原始时间**（下次只拉比它新的）。
        self._content_rows: list[dict] = []
        self._follow_since = ""
        super().__init__(window, parent)

    def groups(self):
        return services.setting.log_groups()

    def header_widgets(self) -> list[QWidget]:
        # ★ 2026-10-23 扩成三种：原来只讲"系统日志 vs 审计日志"两种。
        #   而平台里还有**任务执行日志**（`task_logs` 表，入口在任务详情）——
        #   使用者拿着"日志"两个字找扫描过程，在本页是找不到的，得说清楚。
        return [Banner(
            "**平台上有三种日志，不是一种**：① **系统日志**（本页上半部）回答"
            "「系统是怎么运行的」，按天切分、保留 7 天；② **审计日志**（下方「审计记录」）"
            "回答「用户做了什么」，存在独立 audit.db 中，**只追加、不轮转、不可清理**；"
            "③ **任务执行日志**记的是某一次扫描具体跑了什么，入口在**任务详情**里，不在本页。",
            tone_name="info",
            icon="list",
        )]

    def footer_widgets(self) -> list[QWidget]:
        return [self._files_card(), self._content_card(), self._audit_card()]

    # -----------------------------------------------------------------
    def on_enter(self) -> None:
        """切到本页签时才去查审计库、才去填筛选下拉。

        懒加载的理由写在 `_audit_card` 的注释里（一句话：系统设置的 5 个子页是
        一次性全部构造的，在这里直接取数等于每次打开设置都白查一次审计库）。
        """
        super().on_enter()
        self._fill_audit_filters()
        self._refresh_audit()
        # 日志文件清单也重取一次：将来 `log_files` 接上了真数据，这份清单是**会变**的
        # （⚠️ 它的空态文案本身**不随核心连接状态变** —— 见 `_render_files` 的说明）。
        self._render_files()
        # 日志内容（★ 2026-10-24）：**有锚点就只拉增量**。
        #
        # 原来每次切回本页都全量重取 + 重建 200 行渲染 —— 实测 175~190 ms，
        # 而其中绝大多数时候一条新日志都没有。现在：
        #   · 有锚点（不是第一次进来）→ 只拉比它新的；没有新行就**一点都不重绘**；
        #   · 没锚点（首次 / 改过筛选）→ 全量。
        # ⚠️ 增量拿到新行时**不滚到底**：使用者的滚动位置是他自己的。
        if self._follow_since:
            if self._pull_incremental():
                self._render_content_rows()
        else:
            self._refresh_content()

    # -----------------------------------------------------------------
    def _files_card(self) -> Card:
        card = Card(padding=0, spacing=0)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        head = QWidget()
        head.setObjectName("CardToolbar")
        head_lay = QHBoxLayout(head)
        head_lay.setContentsMargins(16, 14, 16, 12)
        head_lay.setSpacing(8)
        header = CardHeader(
            "日志文件", icon="file-text", icon_color=tokens.PALETTE["primary"],
            # ★ 2026-10-23 改准：日志系统已落地（核心写 core/、AI 写 ai/、界面写 app/）。
            #    此前这里写「规划位置…（⚠️ 目录尚未创建）」—— 那在当时是事实，
            #    现在不成立了，留着就成了反向的谎（明明有文件却说没有）。
            subtitle="位置：data/logs/（核心 / AI / 界面各一个子目录，按天切分、保留 7 天）",
        )
        head_lay.addWidget(header, 1)
        # 两个按钮**缺的东西不一样**，话要各说各的：
        #   · 「打开目录」**已经接真了**（★ 2026-10-15）—— 它不需要后端，
        #     与「基础设置 → 打开数据目录」是同一个动作（收敛在
        #     `components/exporter.open_directory()`）；目录还没建就如实说"尚未创建"。
        #   · 「导出日志」缺的是"打包导出"这个动作本身（P2 才做）——
        #     所以**没有文件时置灰**（没有可导出的东西，点它只会弹一句废话），
        #     有文件时如实说"下一批提供"。这两句话不一样，别合并。
        open_btn = SecondaryButton("打开目录", icon="folder")
        open_btn.clicked.connect(self._open_log_dir)
        head_lay.addWidget(open_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        export_btn = SecondaryButton("导出日志", icon="download")
        export_btn.setEnabled(False)
        # ★ 2026-10-24：**接真了** —— 打包三个组件的日志成 zip。
        # 之前在两种"假"里换过一次：先是「该功能尚未实现」，后是「数据尚未接入」——
        # 后者在 T1+T2 之后已经不成立（数据早就在了）。现在没有假的成分。
        export_btn.clicked.connect(lambda _=False: self._export_logs())
        head_lay.addWidget(export_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self._export_btn = export_btn
        lay.addWidget(head)

        columns = [
            Column("name", "文件", kind="icon_text", stretch=True),
            Column("component", "组件", kind="muted", width=120),
            Column("level", "级别", kind="muted", width=96),
            Column("size", "大小", kind="muted", width=100),
            Column("updated", "最后写入", kind="muted", width=170),
            Column("status", "状态", kind="badge", width=104),
        ]
        self._files_table = DataTable(columns, [], row_height=44, header_height=38,
                                      table_id="日志文件")
        self._files_table.setObjectName("TableScroll")
        lay.addWidget(self._files_table)

        # ⚠️ 空态**必须有** —— 见 `_render_files` 的说明（2026-10-13）。
        self._files_empty = EmptyState(icon="file-text", compact=True)
        self._files_empty.setVisible(False)
        lay.addWidget(self._files_empty)

        card.add(inner, 1)
        self._render_files()
        return card

    def _render_files(self) -> None:
        """日志文件清单（★ 2026-10-23 接真）。

        改造前：`ApiProvider` 没有 `log_files`，这张表**永远只有表头**，配一句
        「日志系统尚未建设」。现在核心真的在写文件，清单也就真的有了。

        ⚠️ **空列表有两种含义，必须分开说**（本项目最容易犯的错就是把它们合并）：
          · 核心连上了、确实没有文件 → 「还没有日志文件」（刚装好 / 刚开启）；
          · 核心没连上（`_guard` 兜底的空列表）→ 「核心未连接」。
        前者等一会儿就有了，后者要去把核心跑起来 —— 处置完全不同。
        """
        rows = services.setting.log_files()

        display = [{
            "name": {"text": row["name"], "icon": "file-text",
                     "color": tokens.PALETTE["text_secondary"]},
            "component": row["component"],
            # 空串 = 核心不知道（界面进程自己的级别之类）→ 「—」。
            # **不填 INFO 冒充知道**：那会让使用者以为"这文件现在记的就是 INFO"。
            "level": row["level"] or "—",
            "size": _format_size(row["bytes"]),
            "updated": _format_updated(row["updated_at"]),
            "status": make_badge_spec(
                "正常" if row["writable"] else "有告警",
                _FILE_STATUS_TONE["正常" if row["writable"] else "有告警"],
            ),
        } for row in rows]

        has_rows = bool(display)
        self._files_table.set_rows(display)
        self._files_table.setMinimumHeight(84 + 44 * len(display))
        self._files_table.setVisible(has_rows)
        # 没有可导出的东西时，按钮就该是灰的 —— 点下去弹一句"尚未实现"
        # 只是把"这里没内容"又说了一遍，还多一次交互。
        self._export_btn.setEnabled(has_rows)

        if not has_rows:
            if backend.backend_ready():
                self._files_empty.set_text(
                    "还没有日志文件",
                    "平台会往 data/logs/ 下按组件各写一个文件。现在一个都没有 —— "
                    "刚装好或日志功能刚开启时就是这样，跑起来一会儿就会出现。",
                )
            else:
                self._files_empty.set_text(*empty_state_notice())
        self._files_empty.setVisible(not has_rows)

    def _open_log_dir(self) -> None:
        """打开系统日志目录（★ 2026-10-15 接线；2026-10-23 目录真实存在了）。

        目录名**取自规格**（`services.setting.log_dir()`，相对数据根），不在这里
        另写一份 —— 卡片副标题显示的就是它，两处各写一遍就会漂。

        `missing` 那一支仍然保留：核心与界面都没跑过、或目录被手工删掉时，
        目录确实可能不存在。那时如实说"还没创建"，**不说"该功能尚未实现"**——
        动作已经做出来了，只是目标不存在（这是两件事）。
        """
        target = config.DATA_DIR / str(services.setting.log_dir()).strip("/")
        self._notify(open_directory(
            target,
            label="日志目录",
            missing="打不开日志目录：它还没被创建（核心与界面都还没写过日志）",
        ))

    def _export_logs(self) -> None:
        """把三个组件的日志打包成 zip（★ 2026-10-24 接真）。

        ⚠️ **先问路径、再打包**：打包是不可逆的写动作，问清楚再动手。
        使用者取消就什么都不做 —— 不生成临时文件、不留半成品。

        ⚠️ **导出后不自动弹文件管理器**：那是"顺手多做一步"，在远程桌面或
        批量操作里很烦人。导出了什么由提示说清（个数 + 大小 + 文件名），
        要看目录有「打开目录」这个明确的动作。
        """
        picked = ask_save_path(
            self, _default_export_name(), formats={"zip": ("zip", "ZIP 压缩包")},
        )
        if not picked:
            return  # 使用者取消 —— 不是错误，什么都不做
        path, _fmt = picked
        result = export_logs(path)
        if not result.ok:
            # 失败原因必须原样说出来（目录没建 / 太大 / 没权限）——
            # 一句"导出失败"等于把原因藏起来。
            self._notify(f"导出日志：{result.reason}")
            return
        self._notify(
            f"已导出 {result.files} 个日志文件（{_format_size(result.bytes)}）："
            f"{Path(result.path).name}")

    # -----------------------------------------------------------------
    # 日志内容（★ 2026-10-24，T4 第一步）
    # -----------------------------------------------------------------
    def _content_card(self) -> Card:
        """按 组件 / 级别 / 关键字 看日志正文。

        ⚠️ **构造期不取数**（与审计卡同一条懒加载纪律）：系统设置的 5 个子页是
        一次性全部构造的，在这里直接去读 4 MB 文件，等于每次打开设置都白读一遍。

        ⚠️ **不显示"共 N 条"、没有翻页**，因为这页的诚实口径是"从最新往回读，
        读满就停"（见核心 `log_query.go`）。所以底部那行说明**必须**把
        "看了多少行、有没有被截断"写出来 —— 否则使用者会以为"日志就这么点"。
        """
        card = Card(padding=0, spacing=0)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        head = QWidget()
        head.setObjectName("CardToolbar")
        head_lay = QVBoxLayout(head)
        head_lay.setContentsMargins(16, 14, 16, 12)
        head_lay.setSpacing(10)

        top = QWidget()
        top_lay = QHBoxLayout(top)
        top_lay.setContentsMargins(0, 0, 0, 0)
        top_lay.setSpacing(8)
        top_lay.addWidget(CardHeader(
            "日志内容", icon="list", icon_color=tokens.PALETTE["primary"],
            subtitle="最近的一截正文 —— 从最新往回读，读满就停（不是全量、没有翻页）",
        ), 1)
        refresh_btn = SecondaryButton("刷新", icon="refresh")
        refresh_btn.clicked.connect(lambda _=False: self._refresh_content())
        top_lay.addWidget(refresh_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        head_lay.addWidget(top)

        filters = QWidget()
        f_lay = QHBoxLayout(filters)
        f_lay.setContentsMargins(0, 0, 0, 0)
        f_lay.setSpacing(8)
        self._content_component = Select(width=132, variant="filled")
        self._content_component.addItems([label for _, label in _CONTENT_COMPONENTS])
        self._content_component.currentIndexChanged.connect(self._on_content_filter)
        f_lay.addWidget(self._content_component)
        self._content_level = Select(width=140, variant="filled")
        self._content_level.addItems([label for _, label in _CONTENT_LEVELS])
        self._content_level.currentIndexChanged.connect(self._on_content_filter)
        f_lay.addWidget(self._content_level)
        self._content_keyword = SearchBox("搜索日志内容…（回车）", width=240)
        # ⚠️ 只认**回车**，不认 `textChanged`：每敲一个字都去读一遍磁盘，
        #    在大文件上会明显卡（而且没人需要那么快的响应）。
        self._content_keyword.submitted.connect(lambda _t="": self._refresh_content())
        f_lay.addWidget(self._content_keyword)
        f_lay.addStretch(1)
        # ★ 实时跟随（2026-10-24）：**默认关**。
        #   默认开的后果：每次进日志页都在后台每 2 秒读一次磁盘，而多数人只是
        #   "看一眼就走"。要跟随时自己打开 —— 这是使用者的决定，不是默认替他做的。
        self._follow = Switch()
        self._follow.setChecked(False)
        self._follow.toggled.connect(self._on_follow_toggled)
        f_lay.addWidget(self._follow, 0, Qt.AlignmentFlag.AlignVCenter)
        follow_text = QLabel("实时跟随")
        follow_text.setObjectName("CardSubtitle")
        f_lay.addWidget(follow_text, 0, Qt.AlignmentFlag.AlignVCenter)
        head_lay.addWidget(filters)
        lay.addWidget(head)

        self._content_view = LogView([], max_height=380, time_width=112, tone_of=_line_tone)
        lay.addWidget(self._content_view)

        self._content_hint = QLabel("")
        self._content_hint.setObjectName("CardSubtitle")
        self._content_hint.setWordWrap(True)
        hint_wrap = QWidget()
        hint_lay = QHBoxLayout(hint_wrap)
        hint_lay.setContentsMargins(16, 0, 16, 14)
        hint_lay.addWidget(self._content_hint, 1)
        lay.addWidget(hint_wrap)

        card.add(inner, 1)

        # 跟随用的定时器：**定时拉**，不用长连接。
        # 改造前审计检索那边记过一条教训：流式推送在界面线程上没有超时兜底，
        # 核心一卡就把界面无限挂住。这里 2 秒一次的 unary 调用有天然的上限，
        # 顶多"这次没拉到"，绝不会让界面动不了。
        self._follow_timer = QTimer(self)
        self._follow_timer.setInterval(_FOLLOW_INTERVAL_MS)
        self._follow_timer.timeout.connect(self._tick)
        return card

    def _content_filter(self, values: tuple[tuple[str, str], ...], select: Select) -> str:
        """当前选中的**代号**（「全部…」= 空串 = 不过滤）。"""
        index = select.currentIndex()
        return values[index][0] if 0 <= index < len(values) else ""

    def _on_content_filter(self, _index: int = 0) -> None:
        self._refresh_content()

    def _refresh_content(self) -> None:
        """**全量**重取（手动刷新 / 改筛选 / 进页面）。

        ⚠️ 全量 = 不带 `since`，并且把跟随锚点重置成"最后一行的原始时间"。
           不重置的话：改完筛选后拿旧锚点去拉增量，会**一条都拉不到**
           （筛出来的都是旧行，全都比锚点早），看起来像"筛选把日志筛没了"。
        """
        data = services.setting.log_lines(
            component=self._content_filter(_CONTENT_COMPONENTS, self._content_component),
            level=self._content_filter(_CONTENT_LEVELS, self._content_level),
            keyword=self._content_keyword._edit.text().strip(),  # noqa: SLF001
        )
        if not data:
            # 取数层给的是**空字典**（不是"0 条"）—— 与审计检索同一条口径：
            # 「读不到」与「没有符合条件的记录」处置完全不同。
            self._content_rows = []
            self._follow_since = ""
            self._content_view.set_lines([])
            self._content_hint.setText("核心未连接 —— 读不到日志内容。")
            return

        self._content_rows = list(data.get("lines") or [])
        self._follow_since = (
            self._content_rows[-1]["raw_time"] if self._content_rows else ""
        )
        self._render_content_rows(
            note=str(data.get("note") or ""),
            scanned=int(data.get("scanned") or 0),
            truncated=bool(data.get("truncated")),
        )

    def _on_follow_toggled(self, on: bool) -> None:
        """开关「实时跟随」。"""
        if on:
            self._follow_timer.start()
            # 先重绘一次：把提示里的"跟随中"显示出来。
            # ⚠️ 不能只靠 `_tick()` —— 它"没有新行就不重绘"，打开开关时
            #    恰恰通常没有新行，于是使用者看不到任何"已经开了"的反馈。
            self._render_content_rows()
            # 立刻拉一次：别让使用者打开开关后盯着旧内容等满一个周期。
            self._tick()
        else:
            self._follow_timer.stop()
            # 重绘一次，把提示里的"跟随中"去掉。
            self._render_content_rows()

    def _pull_incremental(self) -> bool:
        """只拉比锚点新的行并接到 `_content_rows` 末尾；**不负责重绘**。

        返回"有没有拿到新行"。抽出来是因为两个调用方要的东西不同：
          · `_tick`（跟随心跳）拿到新行就重绘并滚到底；
          · `on_enter`（切回本页）拿到新行只重绘、**不滚** —— 使用者的滚动位置
            是他自己的，切回来就把他拽到底部很没礼貌。

        ⚠️ 没有锚点（首次进页面）时直接返回 False，由调用方走全量。
        """
        if not self._follow_since:
            return False
        data = services.setting.log_lines(
            component=self._content_filter(_CONTENT_COMPONENTS, self._content_component),
            level=self._content_filter(_CONTENT_LEVELS, self._content_level),
            keyword=self._content_keyword._edit.text().strip(),  # noqa: SLF001
            since=self._follow_since,
        )
        if not data:
            return False
        fresh = data.get("lines") or []
        if not fresh:
            return False
        self._content_rows.extend(fresh)
        # 上限：跟随开一整天会攒几万行，视图要有个头（保留最近的）。
        self._content_rows = self._content_rows[-_CONTENT_MAX_ROWS:]
        self._follow_since = fresh[-1]["raw_time"]
        return True

    def _tick(self) -> None:
        """跟随的一次心跳：**只拉新的**（`since` = 上次最后一条的原始时间）。

        三个"什么都不做"的分支都是刻意的 —— 每 2 秒重绘一次会让内容闪，
        而这个功能的全部价值就是"安静地跟着"。
        """
        if not self._follow.isChecked():
            self._follow_timer.stop()
            return
        if self.isHidden():
            # 页面不在前台（切到别的页签 / 整个设置页被关掉）：不拉。
            # 切回来时 `on_enter` 会补一次增量重取，不会漏。
            return
        if not self._pull_incremental():
            return  # 没有新行：不重绘、不滚（否则每 2 秒跳一下）
        self._render_content_rows(scroll_to_end=True)

    def _render_content_rows(
        self,
        *,
        note: str = "",
        scanned: int = 0,
        truncated: bool = False,
        scroll_to_end: bool = False,
    ) -> None:
        """把 `self._content_rows` 画到视图上（唯一入口 —— 三处调用都走这里）。"""
        rows = self._content_rows[-_CONTENT_MAX_ROWS:]
        # `LogView` 只认 `seq / time / line` —— 在这里裁一次，不把内部字段漏进去。
        self._content_view.set_lines([
            {"seq": i + 1, "time": r["time"], "line": r["line"]}
            for i, r in enumerate(rows)
        ])

        parts: list[str] = []
        if note:
            parts.append(note)
        if rows:
            parts.append(f"显示最近 {len(rows)} 条")
        if scanned:
            parts.append(f"已扫 {scanned} 行")
        if truncated:
            # ⚠️ 这句必须有：没它的话，"只看了 4 MB"看起来就是"日志只有这些"。
            parts.append("每个文件只读了尾部 4 MB —— 更早的请「打开目录」或导出")
        if self._follow.isChecked():
            parts.append(f"跟随中（每 {_FOLLOW_INTERVAL_MS // 1000} 秒）")
        self._content_hint.setText(" · ".join(parts) if parts else "")

        if scroll_to_end:
            self._content_view.scroll_to_bottom()

    # -----------------------------------------------------------------
    # 审计记录检索（设计 D-23 / C-14）
    # -----------------------------------------------------------------
    def _audit_card(self) -> Card:
        """审计记录检索区。

        ⚠️ **整块都是懒的**：构造时只建控件，填筛选选项与查库都在 `on_enter()`
        （切到本页签）时做。两个理由：
          1. 系统设置的 5 个子页是**一次性全部构造**的（`SettingsPage.__init__`）——
             在这里直接取数，等于每次打开「系统设置」都白查一次审计库 + 一次项目名单，
             而多数人是来看基础设置的；
          2. 「界面零变化」基线记录的正是**构造期的取数轨迹**。懒加载让这次改动
             不改动任何其它页面的取数行为 —— 基线仍然逐项相同，那是真信号，
             而不是"改了但没覆盖到"。

        筛选下拉显示的是**人话**，传给后台的是**落库代号**：两者在 `_audit_options`
        里按下标一一对应，所以不会出现"两个代号共用一个显示名"时筛错
        （其它列表页传显示名，是因为那些筛选在本地做）。
        """
        card = Card(padding=0, spacing=0)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        head = QWidget()
        head.setObjectName("CardToolbar")
        head_lay = QVBoxLayout(head)
        head_lay.setContentsMargins(16, 14, 16, 12)
        head_lay.setSpacing(10)
        head_lay.addWidget(CardHeader(
            "审计记录", icon="activity", icon_color=tokens.PALETTE["primary"],
            subtitle="谁在什么时候做了什么 —— 全部项目的操作记录，可按三项筛选",
        ))

        filter_row = QWidget()
        row_lay = QHBoxLayout(filter_row)
        row_lay.setContentsMargins(0, 0, 0, 0)
        row_lay.setSpacing(8)
        for key, _first in _AUDIT_FILTERS:
            # 选项在**首次进入本页签**时才填（`_fill_audit_filters`）——
            # 整个卡片都是"只在看它的时候才动"，构造期填会白白多出三次取数。
            select = Select(width=156, variant="filled")
            select.currentIndexChanged.connect(self._on_audit_filter_changed)
            self._audit_selects[key] = select
            row_lay.addWidget(select)
        row_lay.addStretch(1)
        head_lay.addWidget(filter_row)
        lay.addWidget(head)

        columns = [
            Column("time", "时间", kind="muted", width=150),
            Column("action", "操作", kind="icon_text", stretch=True),
            Column("actor", "操作者", kind="muted", width=92),
            Column("project", "项目", kind="muted", width=150),
            Column("target", "对象", kind="muted", width=170),
            Column("status", "状态", kind="badge", width=90),
        ]
        self._audit_table = DataTable(
            columns, [], row_height=_AUDIT_ROW_HEIGHT,
            header_height=_AUDIT_HEADER_HEIGHT,
            table_id="审计记录",
        )
        self._audit_table.setObjectName("TableScroll")
        self._audit_table.setMinimumHeight(_AUDIT_HEADER_HEIGHT + _AUDIT_ROW_HEIGHT)
        lay.addWidget(self._audit_table)

        self._audit_empty = EmptyState(
            icon="activity", title=NOT_IMPLEMENTED_TITLE,
            description=NOT_IMPLEMENTED_DESC, compact=True,
        )
        self._audit_empty.setVisible(False)
        lay.addWidget(self._audit_empty)

        footer = QWidget()
        footer.setObjectName("CardFooter")
        footer_lay = QHBoxLayout(footer)
        footer_lay.setContentsMargins(16, 0, 16, 14)
        footer_lay.setSpacing(0)
        # 每页条数由**取数层**在返回值里给出（`page_size`）：视图不 import 取数层的
        # 常量，也就不会出现"分页条按 10 算、实际每页 20 条"的错位。
        # 初值给 1 只是占位，第一次取数后就会被纠正。
        self._audit_pager = Pagination(total=0, page=1, page_size=1)
        self._audit_pager.pageChanged.connect(self._on_audit_page)
        footer_lay.addWidget(self._audit_pager)
        lay.addWidget(footer)

        card.add(inner, 1)
        return card

    # -----------------------------------------------------------------
    def _fill_audit_filters(self) -> None:
        """（重新）填三个筛选下拉的选项，**保住使用者当前的选择**。

        每次进入本页签都重填一次：项目名单会变（新建了项目），而"下拉里没有
        刚建的那个项目"会让人以为筛选坏了。重填按**落库代号**定位旧选择，
        所以重填不会把使用者的筛选悄悄重置成"全部"。

        `blockSignals` 是必须的：清空 + 重填会发 `currentIndexChanged`，
        不挡就会在进入页面的瞬间多刷一次。
        """
        previous = {key: self._audit_code(key) for key in self._audit_selects}
        self._audit_options = {
            "project": [("全部项目", "")]
                       + [(p["name"], p["id"]) for p in services.project.list()],
            "event_type": [("全部类型", "")]
                          + [(o["label"], o["value"])
                             for o in services.setting.audit_event_options()],
            "actor": [("全部操作者", "")]
                     + [(o["label"], o["value"])
                        for o in services.setting.audit_actor_options()],
        }
        for key, _first in _AUDIT_FILTERS:
            options = self._audit_options[key]
            select = self._audit_selects[key]
            codes = [code for _, code in options]
            wanted = previous.get(key, "")
            select.blockSignals(True)
            select.clear()
            select.addItems([label for label, _ in options])
            select.setCurrentIndex(codes.index(wanted) if wanted in codes else 0)
            select.blockSignals(False)

    def _audit_code(self, key: str) -> str:
        """当前下拉选中的**落库代号**（「全部X」= 空串 = 不过滤）。"""
        options = self._audit_options.get(key, [])
        select = self._audit_selects.get(key)
        if select is None:
            return ""
        index = select.currentIndex()
        return options[index][1] if 0 <= index < len(options) else ""

    def _on_audit_filter_changed(self, _index: int = 0) -> None:
        # 换了筛选条件就回第一页 —— 留在第 5 页看新条件，多半是空页。
        if self._audit_pager.current_page() != 1:
            self._audit_pager.go_to(1)   # 发 pageChanged → 由 _on_audit_page 刷新
            return
        self._refresh_audit()

    def _on_audit_page(self, page: int) -> None:
        self._audit_page = page
        self._refresh_audit()

    def _refresh_audit(self) -> None:
        data = services.setting.audit_log(
            project_id=self._audit_code("project"),
            actor=self._audit_code("actor"),
            event_type=self._audit_code("event_type"),
            page=self._audit_page,
        )
        if not data:
            # 取数层给的是**空字典**（不是"0 条"）—— 空字典 = 核心没连上，
            # 空 rows 才是"真的没有记录"。两者必须分得开：处置完全不同
            # （一个去把核心跑起来，一个是换个筛选条件）。
            self._audit_table.setVisible(False)
            self._audit_empty.set_text(*empty_state_notice())
            self._audit_empty.setVisible(True)
            self._audit_pager.set_total(0)
            return

        self._audit_pager.set_page_size(int(data.get("page_size") or 1))
        total = int(data.get("total") or 0)
        rows = data.get("rows") or []

        # 状态列要的是徽标规格：语义（已生效 / 已中止）由取数层翻好，
        # 色调也在那边定 —— 这里只把两者拼成组件要的形状。
        self._audit_table.set_rows([
            {**row, "status": make_badge_spec(row["status"], row["tone"])}
            for row in rows
        ])
        self._audit_table.setMinimumHeight(
            _AUDIT_HEADER_HEIGHT + _AUDIT_ROW_HEIGHT * max(1, len(rows))
        )
        has_rows = bool(rows)
        self._audit_table.setVisible(has_rows)
        if not has_rows:
            filtered = any(self._audit_code(k) for k, _ in _AUDIT_FILTERS)
            self._audit_empty.set_text(
                "没有符合条件的记录" if filtered else "还没有操作记录",
                "换个筛选条件试试。" if filtered else "平台上的操作会记在这里。",
            )
        self._audit_empty.setVisible(not has_rows)

        self._audit_pager.set_total(total)
        clamped = self._audit_pager.current_page()
        if clamped != self._audit_page:
            # `set_total()` 会把越界的当前页夹到最后一页，而且**不发信号** ——
            # 不补一次请求的话，分页条说"第 2 页"、表格却是空的。
            self._audit_page = clamped
            self._refresh_audit()
