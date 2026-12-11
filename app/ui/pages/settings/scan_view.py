"""系统设置 · 扫描默认参数视图。"""

from __future__ import annotations

from PyQt6.QtWidgets import QWidget

from ...widgets.banner import Banner
from ....services import services
from .common import SettingGroupsView


class ScanSettingsView(SettingGroupsView):
    """扫描默认参数。

    ⚠️ 原设计承诺的「全局默认 / 项目级配置 / 出站通道」三层速率约束中：
      · 「项目级配置」**至今不存在** —— 实测核心与迁移里没有"项目级参数"这个概念；
      · 「出站通道」这一层**已由「全平台速率上限」承担**（2026-10-13 第四批：
        限速真的接进了执行链），但**只作用于内置扫描**，外挂工具不受约束。
    所以顶部提示条**按这两条的当前状态如实写**，不复述没有实现支撑的设计稿措辞。
    """

    def groups(self):
        return services.setting.scan_groups()

    def header_widgets(self) -> list[QWidget]:
        return [Banner(
            "已接入核心的项（默认 User-Agent、默认协议、**全平台速率上限**）"
            "改完需**重启核心**才生效。"
            "⚠️ 原设计中的三层速率约束（全局默认 / 项目级配置 / 出站通道）："
            "**「项目级配置」这一层仍然不存在**（平台没有项目级参数覆盖）；"
            "**「出站通道」那一层现在由「全平台速率上限」承担** —— "
            "但它**只作用于内置扫描**，外挂工具（nmap / nuclei / subfinder / httpx）不受它约束。"
            # ⚠️ 2026-10-15：这句原先把内部工具代号 `port_scan_full` 直接摆在界面上 ——
            #    工具代号要翻人话（本项目规矩），而且这一页是给使用者看的。
            "全端口扫描是独立工具，默认禁用。",
            tone_name="warning",
            icon="sliders",
        )]
