"""系统设置 · 关于视图。"""

from __future__ import annotations

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from ...widgets.badge import Tag
from ...widgets.banner import Banner
from ...widgets.base import IconLabel, stretch_spacer
from ...widgets.button import LinkButton
from ...components.card import Card, CardHeader
from ...components.descriptions import Descriptions
from ...components.exporter import open_folder
from ...components.page import ScrollPane
from ...components.table import Column, DataTable
from ....core.config import ROOT_DIR
from ....services import services
from ...theme import tokens


class AboutView(ScrollPane):
    """关于。"""

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(margins=(0, 0, 0, 0), parent=parent)
        self.window_ref = window
        self._build()

    # -----------------------------------------------------------------
    def _build(self) -> None:
        self.add(self._version_card())
        self.add(self._components_card())
        self.add(self._links_card())

    # -----------------------------------------------------------------
    def _version_card(self) -> Card:
        versions = services.setting.about_versions()
        card = Card(
            title="版本信息", icon="info",
            icon_color=tokens.PALETTE["primary"],
            subtitle="客户端与各后端子系统的版本",
            spacing=14,
        )
        assert card.header is not None
        # ⚠️ 原先这里有个「检查更新」按钮（点了弹「该功能尚未实现」）——
        #    ★ 2026-10-25「任务调度与控制批」**整颗撤掉**（所有者已确认）：
        #    本地单机工具没有发布渠道，"检查更新"接不了真，摆着就是假入口。
        #    版本事实由下面这份版本表如实呈现，不再留按钮。
        card.add(Descriptions(
            [(name, f"{version}   ·   {note}") for name, version, note in versions],
            columns=1,
        ))
        # ★ 2026-10-25：横幅不再**点名**具体能力 —— 点过的两个例子双双过期：
        #    「对外 MCP」10-18 已接真收口（bb246ef），「重排 Rerank」所有者已裁定
        #    不做（后续任务安排 V1.2 §知识库二批写明「重排（已定不做）」）。
        #    批次完工时没人会想起来改这条横幅，例子必然过期（已发生过一次）；
        #    不点名后，这句话只剩「还有能力在后续批次」这一个需要维护的断言。
        card.add(Banner(
            "SagePT 处于 **Stage 10+（界面 / Go 核心 / Python AI 层均已建成）** 阶段："
            "探测 / 任务 / 资产 / 审计都是真执行的；"
            "**Python AI 层（模型调用 / 检索 / Agent 编排）也已接入并可用** —— "
            "对话带知识库出处、向量检索与混合融合都在跑。"
            "少数能力仍在后续批次，相关入口会如实提示「该功能尚未实现」。",
            tone_name="info",
            icon="sparkles",
        ))
        return card

    def _components_card(self) -> Card:
        components = services.setting.open_source_components()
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
        head_lay.addWidget(CardHeader(
            "开源组件", icon="package", icon_color=tokens.PALETTE["primary"],
            subtitle="SagePT 依赖的第三方组件与其许可证",
        ), 1)
        head_lay.addWidget(Tag(f"{len(components)} 项", tone_name="neutral"), 0,
                           Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(head)

        columns = [
            Column("name", "组件", kind="icon_text", stretch=True),
            Column("version", "版本", kind="muted", width=140),
            Column("license", "许可证", kind="muted", width=250),
            Column("usage", "用途", kind="muted", width=320),
        ]
        rows = [{
            "name": {"text": row["name"], "icon": "package",
                     "color": tokens.PALETTE["text_secondary"]},
            "version": row["version"],
            "license": row["license"],
            "usage": row["usage"],
        } for row in components]

        table = DataTable(columns, rows, row_height=44, header_height=38)
        table.setObjectName("TableScroll")
        table.setMinimumHeight(84 + 44 * len(rows))
        lay.addWidget(table)
        card.add(inner, 1)
        return card

    def _links_card(self) -> Card:
        card = Card(
            title="文档与支持", icon="book-open",
            icon_color=tokens.PALETTE["primary"],
            subtitle="设计与计划材料随项目分发 · 点击用系统默认程序打开",
            spacing=12,
        )
        for link in services.setting.about_links():
            row = QWidget()
            lay = QHBoxLayout(row)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(10)
            lay.addWidget(
                IconLabel(link["icon"], tokens.PALETTE["primary"], 15), 0,
                Qt.AlignmentFlag.AlignVCenter,
            )
            btn = LinkButton(link["label"], icon="external-link")
            btn.clicked.connect(lambda _=False, l=link: self._open_doc(l))
            lay.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
            lay.addWidget(stretch_spacer())
            card.add(row)
        return card

    def _open_doc(self, link: dict) -> None:
        """打开一条文档链接（2026-10-13 接线）。

        旧版四条链接点了只弹「该功能尚未实现」，而目标文件**实测全都不存在**
        （旧文件名 + 过期版本号 V3.1）—— 死链与过期话凑到一起。
        现在目标改准（见 `specs/settings.py::ABOUT_LINKS`）+ 点击真的打开。

        ⚠️ 路径**实时解析**（`ROOT_DIR / target`），不写死绝对路径：应用可能从
        任意位置启动；且家目录不许上界面（见 `exporter.display_path`）。
        """
        target = str(link.get("target") or "")
        path = ROOT_DIR / target
        if not path.exists():
            # 文件真没了就说没了 —— 不许静默什么都不发生（零假数据口径）。
            self._notify(f"打不开「{link['label']}」：文件不在（{target}）")
            return
        if QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            return
        # 系统没有关联程序（.md 在部分机器上没默认应用）→ 回落到打开所在文件夹：
        # 至少让人看得到文件，而不是"点了没反应"。
        open_folder(str(path))
        self._notify(f"已打开「{link['label']}」所在文件夹")

    # -----------------------------------------------------------------
    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)

    def on_enter(self) -> None:
        self.scroll_to_top()
