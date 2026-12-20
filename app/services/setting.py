"""系统设置抽屉 —— 基础设置、扫描默认参数、日志、数据管理、关于。

对应设计方案 §3.8 的「系统管理 · 系统设置」一行：
页面代码 `app/ui/pages/settings/`，主要 Core 模块 `storage/` `event/`，
主要 AI 模块 `core/`。

## 这一页的内容几乎全是"产品定义"，不是后端记录

设置分组、扫描默认参数、保留策略、数据资源说明、关于页的版本与开源清单 ——
这些是**界面自带的配置结构**，后端未接入时也照常返回。所以本抽屉里
"规格"的比例远高于其他抽屉。

## 两处必须分清的概念

| | 是什么 | 存在哪 |
|---|---|---|
| **系统日志** | 程序运行日志（排障用） | 文件，`log_dir()` |
| **审计日志** | 谁在什么时候对什么目标做了什么（合规用） | 审计链（独立 `audit.db`） |

两者**不能混用**：清空系统日志不影响审计链，反之亦然。

## 界面不直接碰存储

数据管理页展示"三库一目录"的**实测占用与可用性**（★ C-45，2026-10-13 接真：
占用字节数由核心走一遍数据目录量出来；中文名与「上限策略」是界面侧的产品定义），
但**界面不直连数据库** —— 业务数据只经 Go Core 单写者（五条红线之一）。
本抽屉只取展示用的信息。
"""

from __future__ import annotations

from typing import Any

from .base import Service


class SettingService(Service):
    """系统设置抽屉。"""

    # ------------------------------------------------------------------
    # 各设置页的分组定义（产品定义）
    # ------------------------------------------------------------------
    def basic_groups(self) -> list[dict[str, Any]]:
        """基础设置分组（平台信息 / 界面 / 通知 / 时间格式 / 存储路径）。"""
        return self.provider.basic_setting_groups()

    def scan_groups(self) -> list[dict[str, Any]]:
        """扫描默认参数分组（并发与超时 / 速率与范围 / 请求特征）。"""
        return self.provider.scan_setting_groups()

    def log_groups(self) -> list[dict[str, Any]]:
        """日志设置分组（各组件日志级别 / 保留与轮转）。"""
        return self.provider.log_setting_groups()

    # ------------------------------------------------------------------
    # 日志文件
    # ------------------------------------------------------------------
    def log_dir(self) -> str:
        """系统日志所在目录（**不含审计链**）。"""
        return self.provider.log_dir()

    def log_files(self) -> list[dict[str, Any]]:
        """日志文件清单（组件 / 大小 / 最近写入）。"""
        return self.provider.log_files()

    def log_lines(
        self, *, component: str = "", level: str = "", keyword: str = "",
        limit: int = 200, since: str = "",
    ) -> dict[str, Any]:
        """日志**内容**（★ 2026-10-24）。三个条件都是"空串 = 不过滤"。

        返回 `{"lines": [...], "scanned": N, "truncated": bool, "note": str}`；
        核心没连时是**空字典**（不是"0 条"）—— 界面据此把
        「读不到」与「没有符合条件的记录」分开说。
        ⚠️ **没有分页、没有总数**：日志是文件，精确总数要全扫（见核心 `log_query.go`）。
        ★ `since`（实时跟随用）：只回**严格晚于**它的行；空串 = 全量。
        """
        return self.provider.log_lines(
            component=component, level=level, keyword=keyword, limit=limit, since=since
        )

    # ------------------------------------------------------------------
    # 审计记录检索（设计 D-23 / C-14：审计查看入口就在本页）
    # ------------------------------------------------------------------
    def audit_log(
        self,
        *,
        project_id: str = "",
        actor: str = "",
        event_type: str = "",
        page: int = 1,
    ) -> dict[str, Any]:
        """全局检索审计记录。三个条件都是"空串 = 不过滤"。

        返回 `{"rows": [...], "total": N, "page_size": M, "ready": True}`；
        后端未接入时是**空字典**（不是"0 条"）—— 界面据此区分
        「功能未完成开发」与「没有符合条件的记录」。
        """
        return self.provider.audit_log(
            project_id=project_id, actor=actor, event_type=event_type, page=page,
        )

    def audit_actor_options(self) -> list[dict[str, str]]:
        """「操作者」筛选下拉的选项（显示名 + 落库代号）。"""
        return self.provider.audit_actor_options()

    def audit_event_options(self) -> list[dict[str, str]]:
        """「事件类型」筛选下拉的选项（显示名 + 落库代号）。"""
        return self.provider.audit_event_options()

    # ------------------------------------------------------------------
    # 核心配置项（★ 2026-10-13「默认 User-Agent」第一批）
    #
    # 这类设置**存在核心 `settings` 表里**（不是客户端偏好，别与 `prefs.py` 混）。
    # 键名与出厂默认值的唯一出处 = `app/core/core_settings.py`。
    # ⚠️ **写进去 ≠ 生效**：扫描参数是「**重启核心**才生效」（读方在核心启动装配处）。
    # ------------------------------------------------------------------
    def core_setting(self, key: str) -> str | None:
        """读一个核心配置项的当前值。

        `None` = **没设过**（跟随出厂默认）**或**读不到（核心没连 / 报错）——
        两种情形的界面动作相同，且从返回里本来就分不出来。
        """
        return self.provider.core_setting(key)

    def save_core_setting(self, key: str, value: str) -> bool:
        """写一个核心配置项；返回是否**真的存进去了**（没连 / 被拒 → False）。"""
        return self.provider.save_core_setting(key, value)

    def reset_core_settings(self, keys: list[str]) -> tuple[bool, list[str]]:
        """删一组核心配置项 = 「恢复出厂默认」（★ 2026-10-26 页头「恢复默认」批）。

        返回 `(是否成功, 实际删掉的键)`；核心没连 / 被拒 → `(False, [])`。

        ⚠️ 传什么键：调用方应传 `core_settings.DEFAULTS` 的键全集
        （唯一出处），不要在调用点另抄一份清单。
        ⚠️ **删掉 ≠ 生效** —— 与 `save_core_setting` 同一条口径，
        扫描 / 日志参数要「重启核心」才回到出厂默认。
        """
        return self.provider.reset_core_settings(keys)

    def reset_business_data(self, *, factory: bool = False) -> dict[str, Any]:
        """重置业务库 / 恢复出厂（★ 2026-10-25「危险操作」卡接真；同日二批加出厂档）。

        返回 `{"deleted": {表: 行数}, "total": N, "vector_swept": bool}`；
        核心没连 / 被拒 → `{}`。

        ⚠️ `factory=True`（恢复出厂）= 业务库全部用户表清空（含工作流 / 技能 /
        POC / AI 会话 / 知识库 / 配置与密钥）+ 尽力清向量库孤儿 ——
        重启后即是全新工具；审计链与磁盘文件目录两种档都不碰。
        """
        return self.provider.reset_business_data(factory=factory)

    # ------------------------------------------------------------------
    # 数据管理
    # ------------------------------------------------------------------
    def data_resources(self) -> list[dict[str, Any]]:
        """「三库一目录」：业务库 / 审计链 / 向量库 / 文件目录。

        每行 = **产品定义**（中文名 / 技术形态 / 职责说明 / 上限策略）
        + **核心实测**（`bytes` / `measurable` / `healthy` / `unhealthy_reason` / `path`）。
        核心连不上时返回**空列表** → 界面显示「核心未连接」（不是四块 0）。
        """
        return self.provider.data_resources()

    def retention_groups(self) -> list[dict[str, Any]]:
        """数据保留策略分组。"""
        return self.provider.retention_groups()

    def backup_info(self) -> dict[str, Any]:
        """备份目录实况。核心没连时是**空字典**（与"一个备份都没有"是两回事）。"""
        return self.provider.backup_info()

    def backup_now(self) -> dict[str, Any]:
        """「立即备份」。返回 `{name, path}`；失败时为空字典（原因在 provider
        的 `last_error`，界面拿它原话提示）。"""
        return self.provider.backup_now()

    def restore_backup(self, name: str) -> dict[str, Any]:
        """「从备份恢复」第一段：验包 + 暂存。**重启应用后才生效**；
        被拒（坏包 / 叠加）时是空字典，原因原话在 `last_error`。"""
        return self.provider.restore_backup(name)

    def delete_backup(self, name: str) -> bool:
        """删除一个备份文件。"""
        return self.provider.delete_backup(name)

    # ------------------------------------------------------------------
    # 关于
    # ------------------------------------------------------------------
    def about_versions(self) -> list[tuple[str, str, str]]:
        """各组件版本（组件 / 版本 / 说明）。"""
        return self.provider.about_versions()

    def open_source_components(self) -> list[dict[str, str]]:
        """开源组件与许可证清单。"""
        return self.provider.open_source_components()

    def about_links(self) -> list[dict[str, str]]:
        """文档与支持入口。"""
        return self.provider.about_links()
