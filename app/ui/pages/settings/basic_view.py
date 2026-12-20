"""系统设置 · 基础设置视图。"""

from __future__ import annotations

from PyQt6.QtWidgets import QWidget

from ...widgets.banner import Banner
from ...widgets.button import SecondaryButton
from ...components.card import Card
from ...components.descriptions import Descriptions
from ...components.exporter import open_directory
from ....core import config
from ....services import services
from ...theme import tokens
from .common import SettingGroupsView

#: 存储路径说明。
#: ⚠️ **描述必须与实况一致**。2026-10-13 那批把 `logs/` `backups/` `tmp/`
#:    三条标成"尚未启用"（当时确实如此：日志 / 备份 / 定时清理都还没建）。
#:    ★ 2026-10-23：**日志那条已经不成立了** —— 核心 / AI / 界面各写
#:    `logs/core/`、`logs/ai/`、`logs/app/`，按天切、保留 7 天。留着"尚未启用"
#:    就是反向的谎（明明有文件）。改回功能描述。
#:    ★ 2026-10-25：**备份那条同理接真** —— 「立即备份」真的往 `backups/`
#:    写 `backup-*.zip`（含业务库 + 审计链 + 审计密钥）。反向的谎同样不留。
#:    ★ 2026-10-25 二批：**tmp/ 那条改准** —— 实测全仓没有任何写入方
#:    （设计中的"扫描中间产物"从未落此目录），按"不写画饼描述"的规矩
#:    改成"尚未启用 + 指向真正的运行时临时产物位置"。
STORAGE_PATHS = [
    ("数据目录", "data/", "业务库、审计链、向量库与文件目录的根路径"),
    ("日志目录", "logs/", "核心 / AI / 界面各自一个子目录，按天切分、保留 7 天"),
    ("缓存目录", ".cache/", "QSS 图标 PNG 缓存、模型加载缓存（可安全删除）"),
    ("备份目录", "backups/", "「立即备份」与每日自动备份的产物（backup-*.zip，含业务库全部内容 + 审计链 + 审计密钥），保留 10 份"),
    ("临时目录", "tmp/", "⚠️ 尚未启用 —— 当前没有任何写入方（设计中的扫描中间产物未落此目录）；真正的运行时临时产物在 data/runtime/，由「临时产物自动清理」负责"),
]


class BasicSettingsView(SettingGroupsView):
    """基础设置。"""

    def groups(self):
        return services.setting.basic_groups()

    def header_widgets(self) -> list[QWidget]:
        return [Banner(
            "SagePT 是**单操作者、最高权限**的桌面工具，不存在账号体系与角色划分；"
            "全部本地服务强制绑定 127.0.0.1。界面提供**浅色（默认）与深色**两套主题，"
            "切换后立即生效并记住选择；顶栏右侧有快捷切换按钮。",
            tone_name="info",
            icon="monitor",
        )]

    def footer_widgets(self) -> list[QWidget]:
        # ⚠️ **「更改目录」按钮已于 2026-10-21 整体删除**（所有者裁定：该项**不再开发**）。
        #    它一直是个死按钮（点了只弹"该功能尚未实现"）：真要改核心的数据根目录，
        #    得连带迁移业务库 / 审计链 / 向量库 / 文件目录，是"迁移"级工程。
        #    决定不做的功能就不该在界面上留按钮 —— 留一个点了说"没做"的按钮，
        #    比不摆更糟（使用者会以为"这里本该能改"）。
        #    副标题原先那句「更改后需要重启并迁移数据」是**给这个按钮做的承诺**，
        #    一并撤掉（保留它就是一句没有实现支撑的话）。
        #    本卡只剩一个真动作：打开数据目录。
        card = Card(
            title="存储路径", icon="hard-drive",
            icon_color=tokens.PALETTE["primary"],
            subtitle="相对应用根目录",
            spacing=14,
        )
        assert card.header is not None
        open_btn = SecondaryButton("打开数据目录", icon="folder")
        open_btn.clicked.connect(self._open_data_dir)
        card.header.add_extra(open_btn)

        card.add(Descriptions(
            [(label, f"{path}   ·   {desc}") for label, path, desc in STORAGE_PATHS],
            columns=1,
        ))
        return [card]

    # -----------------------------------------------------------------
    def _open_data_dir(self) -> None:
        """打开数据根目录（★ 2026-10-13 接线；2026-10-15 收敛到公共动作）。

        - **路径实时解析**（`config.DATA_DIR`），**不写死绝对路径** —— 应用可能从任意位置
          启动，且该目录可被环境变量 `SAGEPT_DATA_ROOT` 覆盖（开发 / 测试会用另一个目录）；
        - 打不开时**如实说** —— 不许静默什么都不发生（零假数据口径）。

        ⚠️ 动作本身已抽到 `components/exporter.open_directory()` —— 「日志 → 打开目录」
        是**同一件事**，两处各写一遍就又是一次"同一件事两个入口"。
        """
        self._notify(open_directory(
            config.DATA_DIR,
            label="数据目录",
            missing="打不开数据目录：目录还不存在（核心可能尚未初始化）",
        ))
