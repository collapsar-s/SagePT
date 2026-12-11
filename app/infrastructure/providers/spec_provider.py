"""SagePT 规格数据源。

只提供**规格**（枚举 / 选项 / 色调 / 图标 / 流程示意），不提供任何业务记录。
规格是产品预先定义好的结构，不随后端数据变化 —— 它是界面渲染所需的最少信息，
也是后续实现 Go 核心时的依据。

本模块被 `NotConnectedProvider` 作为委托对象使用：
    规格方法 → 直接返回本模块的结果
    其余方法 → 由 NotConnectedProvider 一律抹空（后端未接入）

**为什么只有规格方法**：因为业务数据必须由 Go 核心产生。这里没有、也不应该
有任何"看起来像数据"的东西 —— 想加一个方法前先问：它是产品定义，还是业务记录？
后者一律不加。

⚠️ **唯一的例外**（★ 2026-10-15）：`about_versions()` / `open_source_components()`
要**现读版本号**。它们不是"业务记录"（不进库、不随后端数据变化），但其中
**核心自己那一格**必须问后端 —— 所以本模块读了 `backend` 的**连接状态**。
理由与边界见 `_version_text()` 的说明：读不到就如实说，**绝不编一个数**。
"""

from __future__ import annotations

from typing import Any

from . import backend
from .specs import chat
from .specs import knowledge
from .specs import pocs
from .specs import recon
from .specs import settings
from .specs import skills
from .specs import tools
from .specs import workflows
from ...core import versions


def _version_text(version_from: str) -> str:
    """把"版本号从哪来"解析成**这一刻该显示的那串字**（★ 2026-10-15）。

    四种情形，**含义各不相同，不许合并**（本项目"两份含义相反的东西绝不合并"）：

    | `version_from` | 显示 | 含义 |
    |---|---|---|
    | `versions.SOURCE_CORE` | 核心真版本 / 「核心未连接」 | 要问后端，连不上就**如实说** |
    | `versions.SOURCE_*`（本地） | 本机真实版本 / `—` | 读不到 = 本该有但读不出来 |
    | `versions.FOLLOWS_CLIENT` | `随客户端` | **本来就没有独立版本号** |
    | `versions.INSTALLED_LOCALLY` | `随本机安装` | 外挂工具，平台量不到 |

    ⚠️ 后两种**不许**显示成 `—`：`—` 的意思是"坏了 / 查不到"，
    处置动作与"本来就没有"完全不同。

    ⚠️ 核心那一格**不许拿出厂默认或任何编的数顶上** —— 读不到就说读不到。
    """
    if version_from == versions.SOURCE_CORE:
        if not backend.BACKEND_READY:
            return backend.CORE_OFFLINE_TITLE
        return backend.core_version() or versions.NO_VERSION
    if version_from in (versions.FOLLOWS_CLIENT, versions.INSTALLED_LOCALLY):
        return version_from
    if versions.is_local(version_from):
        return versions.resolve(version_from) or versions.NO_VERSION
    # 认不出的来源：**不猜**，如实说读不到（加新来源时忘了登记就会走到这里）
    return versions.NO_VERSION


class SpecProvider:
    """规格数据源。只有规格方法，没有业务数据方法。"""

    @staticmethod
    def _clone_groups(groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """深拷贝一组"设置分组"。

        ⚠️ **说明型分组**（只有 `notice`、**没有 `items`**，★ 2026-10-13）也要能过 ——
        见 `settings.LOG_GROUPS` / `settings.RETENTION_GROUPS`：功能尚未建设的分组
        不再摆可点控件，只留一句如实说明，所以 `items` 键**不存在**。
        原实现无条件取 `group["items"]` → 会 `KeyError`（改结构时漏了这个消费方，
        是本次实测咬出来的）。
        """
        out: list[dict[str, Any]] = []
        for group in groups:
            cloned = dict(group)
            if "items" in group:
                cloned["items"] = [dict(item) for item in group["items"]]
            out.append(cloned)
        return out

    def recon_capabilities(self) -> list[dict[str, Any]]:
        return [dict(item) for item in recon.CAPABILITIES]
    def recon_default_params(self) -> list[dict[str, Any]]:
        return [dict(item) for item in recon.DEFAULT_PARAMS]
    def recon_result_rules(self) -> list[dict[str, Any]]:
        return [dict(item) for item in recon.RESULT_RULES]
    def chat_session_groups(self) -> list[str]:
        return list(chat.SESSION_GROUPS)
    def chat_quick_prompts(self) -> list[dict[str, Any]]:
        return chat.QUICK_PROMPTS
    def node_types(self) -> dict[str, dict[str, Any]]:
        return workflows.NODE_TYPES
    def node_categories(self) -> list[tuple[str, list[str]]]:
        return workflows.NODE_CATEGORIES
    def knowledge_search_strategies(self) -> list[str]:
        return list(knowledge.SEARCH_STRATEGIES)
    def knowledge_top_k_options(self) -> list[str]:
        return list(knowledge.TOP_K_OPTIONS)
    def knowledge_rag_pipeline(self) -> list[dict[str, Any]]:
        return [dict(item) for item in knowledge.RAG_PIPELINE]
    def knowledge_quick_queries(self) -> list[str]:
        return list(knowledge.SEARCH_QUICK_QUERIES)
    def knowledge_doc_types(self) -> list[str]:
        return list(knowledge.DOC_TYPES)
    def knowledge_categories(self) -> list[str]:
        return list(knowledge.DOC_CATEGORIES)
    def knowledge_ingest_pipeline(self) -> list[dict[str, Any]]:
        return [dict(item) for item in knowledge.INGEST_PIPELINE]
    def skill_categories(self) -> list[str]:
        return list(skills.SKILL_CATEGORIES)
    def builtin_tool_kinds(self) -> list[str]:
        # 直接读规格常量。原先是从"示例工具表"里遍历推导的 ——
        # 那让一个产品定义依赖了假数据，示例一删就断。
        return list(tools.BUILTIN_TOOL_KINDS)
    def poc_types(self) -> list[str]:
        # 给的是**界面显示名**（下拉里要给人看）；落库代号在 `pocs.POC_TYPES` 里成对存着。
        return [name for _code, name, _desc in pocs.POC_TYPES]
    def external_tool_modes(self) -> list[str]:
        return list(tools.EXTERNAL_MODES)
    def key_scopes(self) -> list[str]:
        return list(tools.KEY_SCOPES)
    def source_types(self) -> list[str]:
        # 给的是**界面显示名**（下拉里要给人看）；落库代号在 `tools.SOURCE_TYPES` 里成对存着。
        return list(tools.SOURCE_TYPE_NAMES)
    def basic_setting_groups(self) -> list[dict[str, Any]]:
        return self._clone_groups(settings.BASIC_GROUPS)
    def scan_setting_groups(self) -> list[dict[str, Any]]:
        return self._clone_groups(settings.SCAN_GROUPS)
    def log_setting_groups(self) -> list[dict[str, Any]]:
        return self._clone_groups(settings.LOG_GROUPS)
    def log_dir(self) -> str:
        return settings.LOG_DIR
    # ⚠️ 这里原先有 `data_resources()` —— 2026-10-13 已删（★ C-45）：
    #    它现在是真数据（核心实测占用），由 `ApiProvider.data_resources()` 覆盖，
    #    且已移出 `SPEC_METHODS` → 本方法再也无人调用，留着就是死代码。
    #    `settings.DATA_RESOURCES` 仍在使用（取数层按 key 合并产品定义），别一起删。
    def retention_groups(self) -> list[dict[str, Any]]:
        return self._clone_groups(settings.RETENTION_GROUPS)
    def about_versions(self) -> list[tuple[str, str, str]]:
        """版本表 —— **版本号现读**（★ 2026-10-15）。

        ⚠️ 为什么由**本层**拼而不是让 `about_view` 拼：取数的形状
        （`[(组件, 版本, 说明)]`）是 `DataProvider` 的接口约定，视图不该知道
        "版本从哪来"。`specs/settings.py` 只声明 `version_from`（来源），
        由这里翻成当下该显示的那串字。

        ⚠️ 本方法仍是 `SPEC_METHODS`（核心没连也要渲染出整张表）——
        所以核心那一格**不静默回落**，而是如实显示「核心未连接」。
        """
        return [(row["name"], _version_text(row["version_from"]), row["note"])
                for row in settings.ABOUT_VERSIONS]

    def open_source_components(self) -> list[dict[str, str]]:
        """开源组件与许可证清单 —— 版本号同样**现读**（★ 2026-10-15）。

        原先这张表 11 行里有 3 行是**编的**（版本全过期 + 列了两个平台不用的
        外部工具 + 一个根本没装的 Python 包），还漏了 4 个真依赖 —— 详见
        `specs/settings.py::OPEN_SOURCE` 上方那段。
        """
        return [{"name": row["name"],
                 "version": _version_text(row["version_from"]),
                 "license": row["license"],
                 "usage": row["usage"]}
                for row in settings.OPEN_SOURCE]
    def about_links(self) -> list[dict[str, str]]:
        return [dict(item) for item in settings.ABOUT_LINKS]
