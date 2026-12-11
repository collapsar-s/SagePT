"""SagePT 固定导航结构 —— 全平台唯一的信息架构定义。

严格对应《SagePT 最新版功能架构与模块职责说明》§2 的目录结构：
    工作台 / 安全项目 / AI 辅助 / 系统管理

约束（不可违反）：
    - 不允许新增 / 删除一级导航
    - 不允许把技术实现模块提升为一级导航
    - 三级能力（知识检索、内置工具、MCP ...）不作为侧边栏常驻项，
      而是承载在二级页面的内部 Tab 中。
    - **侧边栏不再有任何组内展开**（2026-10-09 所有者裁定，延续 2026-09-28
      AI 辅助组平铺的同一方向）：AI 辅助组先行一级平铺；系统管理组
      （工具与集成 / 系统设置）随后跟进 —— 侧边栏条目行为与普通同级项一致，
      点击直达页面，所有子页面切换统一在主界面区域的页内 Tab 完成。
      audit_ui ㉙ 有断言钉住不回流
"""

from __future__ import annotations

from typing import Any

# ---------------------------------------------------------------------
# 导航树
# ---------------------------------------------------------------------
NAV_GROUPS: list[dict[str, Any]] = [
    {
        "key": "workspace",
        "title": "工作台",
        "icon": "layout-dashboard",
        "items": [
            {"key": "dashboard", "title": "仪表盘", "icon": "gauge", "page": "dashboard"},
            {"key": "ai_assistant", "title": "AI 助手", "icon": "message", "page": "ai_assistant"},
            {"key": "workflow", "title": "工作流", "icon": "workflow", "page": "workflow"},
            {"key": "task_center", "title": "任务中心", "icon": "tasks", "page": "task_center"},
            # 2026-10-26 所有者拍板新增（登记簿 §102①「界面『计划任务』页」）：
            # 计划 = 到点自动发扫描任务的长期定义，产物在任务中心（来源=定时任务）。
            # 二级条目原本就需所有者裁定 —— 本次拍板即该裁定。
            {"key": "plans", "title": "计划任务", "icon": "clock", "page": "plans"},
        ],
    },
    {
        "key": "security",
        "title": "安全项目",
        "icon": "shield",
        "items": [
            {"key": "project_management", "title": "项目管理", "icon": "folder", "page": "project_management"},
            {"key": "recon", "title": "信息探测", "icon": "radar", "page": "recon"},
            {"key": "asset_center", "title": "资产中心", "icon": "database", "page": "asset_center"},
            {"key": "vuln_center", "title": "漏洞中心", "icon": "bug", "page": "vuln_center"},
        ],
    },
    {
        "key": "ai",
        "title": "AI 辅助",
        "icon": "sparkles",
        "items": [
            # 2026-09-28 所有者裁定：AI 辅助组一级平铺、不做二级展开 ——
            # 子模块切换用页面内部 Tab（知识库 3 Tab / 技能中心 2 Tab / 智能体详情 3 Tab）。
            {"key": "knowledge", "title": "知识库", "icon": "book", "page": "knowledge"},
            {"key": "skills", "title": "技能中心", "icon": "zap", "page": "skills"},
            {"key": "agents", "title": "智能体", "icon": "bot", "page": "agents"},
        ],
    },
    {
        "key": "system",
        "title": "系统管理",
        "icon": "cog",
        "items": [
            # 2026-10-09 所有者裁定：与 AI 辅助组同批 —— 系统管理组一级平铺，
            # 不带 children（侧边栏不再出现展开箭头与子菜单）。原三级条目
            # （内置工具 / 外部工具 / MCP / 模型配置 / API Key / 第三方数据源；
            # 基础设置 / 扫描默认参数 / 日志 / 数据管理 / 关于）与 tools /
            # settings 两页的页内 Tab 一一对应，子页面切换只在主界面区域完成。
            {"key": "tools", "title": "工具与集成", "icon": "sliders", "page": "tools"},
            {"key": "preferences", "title": "系统设置", "icon": "settings-2", "page": "settings"},
        ],
    },
]


# ---------------------------------------------------------------------
# 索引与查询辅助
# ---------------------------------------------------------------------
def iter_items():
    """遍历所有二级导航项，产出 (group, item)。"""
    for group in NAV_GROUPS:
        for item in group["items"]:
            yield group, item


def iter_all_nodes():
    """遍历所有节点（二级 + 三级），产出 (group, item, child_or_None)。"""
    for group, item in iter_items():
        yield group, item, None
        for child in item.get("children", []) or []:
            yield group, item, child


def page_keys() -> list[str]:
    """返回所有需要注册的页面 key（去重，保持顺序）。"""
    seen: list[str] = []
    for _group, item in iter_items():
        if item["page"] not in seen:
            seen.append(item["page"])
    return seen


def find_item(nav_key: str) -> tuple[dict, dict] | None:
    """按二级导航 key 查找 (group, item)。"""
    for group, item in iter_items():
        if item["key"] == nav_key:
            return group, item
    return None


def find_page_of(nav_key: str) -> str | None:
    """按二级导航 key 取其页面 key。"""
    found = find_item(nav_key)
    return found[1]["page"] if found else None


def find_nav_key_of_page(page_key: str) -> str | None:
    """按页面 key 反查其所属二级导航 key。"""
    for _group, item in iter_items():
        if item["page"] == page_key:
            return item["key"]
    return None


def breadcrumb(page_key: str) -> tuple[str, str]:
    """返回页面所在的一级分组标题与二级导航标题，用于 TopBar 面包屑。"""
    for group, item in iter_items():
        if item["page"] == page_key:
            return group["title"], item["title"]
    return "工作台", "仪表盘"


def default_page() -> str:
    """默认落地页 —— 取值来自「系统设置 → 基础设置 → 启动时打开」。

    ⚠️ **必须校验过再返回**：`Router.navigate()` 对未注册的 `page_key` 返回
    `False` 且**不切页** —— 落到一个不存在的 key 上，应用会停在空白栈上
    （侧栏不高亮、主区什么都没有）。偏好文件是文本，可以被手改坏，
    所以这里用 `page_keys()` 兜底，兜不住就回仪表盘。

    取值口径（`prefs.startup_page()` 已把「上次停留的页面」解析成具体 key）：
    仪表盘 / AI 助手 / 任务中心 —— 三者都在 `NAV_GROUPS` 里，天然过校验。
    """
    # 函数内 import：本模块是导航结构的**纯数据定义**，不该在导入期就依赖
    # app.core（`prefs` 会连带读 `.config/`）。照 `services/recon.py` 的先例。
    from ...core import prefs

    key = prefs.startup_page()
    return key if key in page_keys() else "dashboard"
