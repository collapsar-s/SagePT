"""工具与集成抽屉 —— 内置/外部工具、MCP、模型、API Key、第三方数据源。

对应设计方案 §3.8 的「系统管理 · 工具与集成」一行：
页面代码 `app/ui/pages/tools/`，主要 Core 模块 `tool/` `mcp/` `policy/`，
主要 AI 模块 `llm/`。

## 这一页是"能力接入"的台账，不是日常业务入口

六块内容分两类：

| 类别 | 内容 |
|---|---|
| **能力** | 内置工具 / 外部工具 / MCP / 模型 |
| **凭据与数据** | API Key / 第三方数据源 |

## 两条安全约定（写在这里提醒调用方）

1. **API Key 只展示脱敏值** —— 界面永远拿不到完整密钥，`api_keys()` 返回的
   `masked` 字段本身就是脱敏后的字符串。
2. **MCP 严格分双角色** —— 对内（stdio 子进程，不开放端口）与
   对外（Streamable HTTP + 独立令牌，经代理与白名单）不可混为一谈。

## 只提供界面用得上的方法

`DataProvider.source_types()`（数据源类型枚举）界面层没有调用者 ——
页面直接读规格常量。因此本抽屉**不提供**它。
"""

from __future__ import annotations

from typing import Any

from .base import Service


class ToolService(Service):
    """工具与集成抽屉。"""

    # ------------------------------------------------------------------
    # 内置工具
    # ------------------------------------------------------------------
    def builtin(
        self, *, keyword: str = "", kind: str = "", status: str = ""
    ) -> list[dict[str, Any]]:
        """内置工具台账（外部依赖 6 个 + 内置 Go 实现 6 个）。"""
        return self.provider.builtin_tools(keyword=keyword, kind=kind, status=status)

    def builtin_kinds(self) -> list[str]:
        """内置工具类别 —— 产品规格。"""
        return self.provider.builtin_tool_kinds()

    # ------------------------------------------------------------------
    # 外部工具
    # ------------------------------------------------------------------
    def external(
        self, *, keyword: str = "", mode: str = "", status: str = ""
    ) -> list[dict[str, Any]]:
        """外部工具（本地可执行文件 / Docker 容器 / 远程服务 / 自定义脚本）。"""
        return self.provider.external_tools(keyword=keyword, mode=mode, status=status)

    def external_modes(self) -> list[str]:
        """外部工具接入方式 —— 产品规格。"""
        return self.provider.external_tool_modes()

    # ------------------------------------------------------------------
    # 外部工具 · 写操作（走命令层，与同仓项目 / 漏洞的写路径同一纪律）
    # ------------------------------------------------------------------
    def register_external(
        self, *, tool_id: str = "", name: str, kind: str, command: str, note: str = ""
    ) -> Any:
        """添加 / 编辑外部工具（「添加外部工具」弹窗走这里）。

        界面不做任何业务判定（白名单 / 重名 / 重复路径由后台单点拦），
        这里只把弹窗收来的值原样转给命令层 —— 与「报告漏洞」同一流程。
        """
        from ..infrastructure import commands

        return commands.current().register_external_tool(
            tool_id=tool_id, name=name, kind=kind, command=command, note=note
        )

    def remove_external(self, *, tool_id: str, name: str = "") -> Any:
        """移除一个外部工具。"""
        from ..infrastructure import commands

        return commands.current().remove_external_tool(tool_id=tool_id, name=name)

    def set_external_state(self, *, tool_id: str, enabled: bool, name: str = "") -> Any:
        """启用 / 禁用一个外部工具。"""
        from ..infrastructure import commands

        return commands.current().set_external_tool_state(
            tool_id=tool_id, enabled=enabled, name=name
        )

    def detect_external(self, *, tool_id: str, name: str = "") -> Any:
        """现场检测一次（行内「测试」按钮走这里）。"""
        from ..infrastructure import commands

        return commands.current().detect_external_tool(tool_id=tool_id, name=name)

    # ------------------------------------------------------------------
    # 对外 MCP（2026-10-17 B4 起接真：本机对外服务的控制面）
    #
    # ⚠️ 这里原本还有 `mcp_stats()` / `mcp_servers()` 两条（旧「双角色 Server
    #    台账」的取数口）。台账形态与本机实际能力不符（本机只有**一个**对外
    #    服务），且 `ApiProvider` **从未实现过**这两个方法 —— 界面在构造期就调，
    #    核心一连上就整页 `AttributeError`。B4 重写界面时一并删除。
    # ------------------------------------------------------------------
    def mcp_status(self) -> dict[str, Any]:
        """本机对外服务的当前状态。空字典 = 核心没连上。"""
        return self.provider.mcp_status()

    def mcp_set_enabled(self, enabled: bool) -> dict[str, Any]:
        """开 / 关本机对外服务。失败原话带回（`error`），状态带在 `mcp` 里。"""
        return self.provider.mcp_set_enabled(enabled)

    def mcp_set_port(self, port: int) -> dict[str, Any]:
        """改端口。半成功（已退回旧端口）也带 `error`，界面照实提示。"""
        return self.provider.mcp_set_port(port)

    def mcp_set_high_risk(self, allowed: bool) -> dict[str, Any]:
        """高危档开关（默认关，不跨重启保留）。"""
        return self.provider.mcp_set_high_risk(allowed)

    def mcp_regenerate_token(self) -> dict[str, Any]:
        """换令牌：旧令牌立即作废，所有客户端要重新复制。"""
        return self.provider.mcp_regenerate_token()

    def mcp_doc(self) -> dict[str, Any]:
        """取接入说明书全文（核心生成；界面只落盘，不含令牌全文）。"""
        return self.provider.mcp_doc()

    def mcp_recent(self) -> dict[str, Any]:
        """外部客户端最近一次通过 MCP 建的任务（界面「外部接入」）。

        `ok=False` 表示**读不到**（核心没连上），与"确实没人调用过"是两件事，
        界面必须分开说 —— 混说会让人去重启核心排查一件根本没坏的事。
        """
        return self.provider.mcp_recent()

    def mcp_bind_project(self) -> dict[str, Any]:
        """将本机对外 MCP 显式绑定到当前窗口打开的项目作用域。"""
        return self.provider.mcp_bind_project()

    def mcp_unbind_project(self) -> dict[str, Any]:
        """撤销当前项目作用域上的 MCP 绑定。"""
        return self.provider.mcp_unbind_project()

    # ------------------------------------------------------------------
    # 模型服务通道（客户端配置 —— 不走数据源，见下）
    # ------------------------------------------------------------------
    def ai_channels(self, *, keyword: str = "", root: Any = None) -> list[dict[str, Any]]:
        """模型服务通道列表。

        ⚠️ 这是全服务层**唯一不经过 `self.provider`** 的取数：通道是客户端配置
        （`.config/ai.json` + `data/runtime/`），不属于 Go 核心的业务数据。
        收口在 `infrastructure/ai_channels.py`，界面不许绕过本抽屉直接碰它。
        """
        from ..infrastructure import ai_channels

        return ai_channels.list_channels(root, keyword=keyword)

    def save_ai_channel(self, values: dict[str, Any], *, root: Any = None) -> str:
        """新建 / 更新一个模型服务通道。返回 "" 表示成功，否则是给人看的错误。"""
        from ..infrastructure import ai_channels

        return ai_channels.save_channel(values, root=root)

    def delete_ai_channel(self, channel_id: str, *, root: Any = None) -> str:
        """删除一个模型服务通道（连同密钥）。返回 "" 表示成功。"""
        from ..infrastructure import ai_channels

        return ai_channels.delete_channel(channel_id, root=root)

    def set_default_ai_channel(self, channel_id: str, *, root: Any = None) -> str:
        """把某个通道设为默认。返回 "" 表示成功。"""
        from ..infrastructure import ai_channels

        return ai_channels.set_default_channel(channel_id, root=root)

    def probe_ai_channel(self, channel_id: str, *, root: Any = None) -> dict[str, Any]:
        """对某个通道做一次真实连通探测（⚠️ 发极小的真实请求，几十 token 量级）。

        返回 `{"ok", "detail", "elapsed_seconds", "error_code"}` ——
        失败已翻译成结果，界面不需要认识 AI 层的异常类型。
        """
        from ..infrastructure import ai_channels

        return ai_channels.probe_safe(channel_id, root=root)

    # ------------------------------------------------------------------
    # API Key
    # ------------------------------------------------------------------
    def api_keys(
        self, *, keyword: str = "", scope: str = "", status: str = ""
    ) -> list[dict[str, Any]]:
        """密钥台账。**返回的 `masked` 字段是脱敏值**，不含完整密钥。"""
        return self.provider.api_keys(keyword=keyword, scope=scope, status=status)

    def key_scopes(self) -> list[str]:
        """密钥用途枚举 —— 产品规格。"""
        return self.provider.key_scopes()

    # ------------------------------------------------------------------
    # 第三方数据源
    # ------------------------------------------------------------------
    def data_sources(
        self, *, keyword: str = "", type: str = "", status: str = ""
    ) -> list[dict[str, Any]]:
        """第三方数据源台账（标注可供哪些模块共同使用）。"""
        return self.provider.data_sources(keyword=keyword, type=type, status=status)

    # ------------------------------------------------------------------
    # 第三方数据源 · 总开关（设计 §6.4.2 硬约束 2）
    # ------------------------------------------------------------------
    def third_party_enabled(self) -> bool:
        """第三方数据源总开关。

        ⚠️ **核心没连上时返回 True**（= 不假装关着）。这个开关的语义是
        "禁止使用第三方 API"，拿不到状态就说"禁止了"，使用者会以为数据源坏了 ——
        "不知道"绝不许冒充"不正常"，反向也一样。
        """
        from ..infrastructure.providers import backend as backend_state

        if not backend_state.BACKEND_READY:
            return True
        return bool(self.provider.third_party_enabled())

    def set_third_party_enabled(self, *, enabled: bool) -> Any:
        """记下总开关。⚠️ 本批只落地开关本身，见 `commands.set_third_party_enabled`。"""
        from ..infrastructure import commands

        return commands.current().set_third_party_enabled(enabled=enabled)

    # ------------------------------------------------------------------
    # 写路径（走命令层，与外部工具登记 / 报告漏洞同一纪律）
    # ------------------------------------------------------------------
    def save_api_key(
        self,
        *,
        key_id: str = "",
        name: str,
        purpose: str,
        secret: str = "",
        expires_at: str = "",
    ) -> Any:
        """新建 / 编辑一条密钥台账（「新建 API Key」与行内「编辑」走这里）。

        ⚠️ `secret` 只在**新建**或**换密钥**时给值；留空 = 密钥值不动。
        界面从来拿不到完整密钥，所以它也不可能把旧值传回来。
        """
        from ..infrastructure import commands

        return commands.current().save_api_key(
            key_id=key_id, name=name, purpose=purpose, secret=secret, expires_at=expires_at
        )

    def delete_api_key(self, *, key_id: str, name: str = "") -> Any:
        """删除一条密钥台账（连同本机保存的密钥本体一起清掉）。"""
        from ..infrastructure import commands

        return commands.current().delete_api_key(key_id=key_id, name=name)

    def set_api_key_state(self, *, key_id: str, enabled: bool, name: str = "") -> Any:
        """启用 / 停用一条密钥（停用不删密钥本体，可恢复）。"""
        from ..infrastructure import commands

        return commands.current().set_api_key_state(
            key_id=key_id, enabled=enabled, name=name
        )

    def save_data_source(
        self,
        *,
        source_id: str = "",
        name: str,
        type: str,
        vendor: str = "",
        frequency: str = "",
        coverage: str = "",
        key_id: str = "",
    ) -> Any:
        """新建 / 编辑一条数据源台账（「添加数据源」与行内「编辑」走这里）。"""
        from ..infrastructure import commands

        return commands.current().save_data_source(
            source_id=source_id, name=name, type=type, vendor=vendor,
            frequency=frequency, coverage=coverage, key_id=key_id,
        )

    def delete_data_source(self, *, source_id: str, name: str = "") -> Any:
        """删除一条数据源台账。"""
        from ..infrastructure import commands

        return commands.current().delete_data_source(source_id=source_id, name=name)

    def set_data_source_state(self, *, source_id: str, enabled: bool, name: str = "") -> Any:
        """启用 / 停用一条数据源。"""
        from ..infrastructure import commands

        return commands.current().set_data_source_state(
            source_id=source_id, enabled=enabled, name=name
        )
