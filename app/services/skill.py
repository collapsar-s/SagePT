"""技能中心抽屉 —— 技能清单与技能定义。

对应设计方案 §3.8 的「AI 辅助 · 技能中心」一行：
页面代码 `app/ui/pages/skills/`，主要 Core 模块 `skill/`，主要 AI 模块 `skills/`。

## 技能是"工具"与"Agent"之间的抽象层

```
工具是 Nmap / Nuclei        技能是「端口探测 / 漏洞检测」
```

技能把"调哪个工具、传什么参数"打包成一个可复用的能力，
Agent 与工作流调用的是技能，而不是直接调工具。

## 数据来源（2026-09-28 起为真数据）

技能**不是界面自带内容**，它存在核心的 `skills` 表里（迁移 0023），
唯一写者是 Go Core（`storage/skills.go`），本抽屉只搬运。

⚠️ **三样东西是核心算好的派生值，界面不许自己算**：
风险级别、绑定工具的显示名与可用性、产出结构 —— 它们都来自**绑定的那个工具**
（设计 §7.3.8 派生表）。界面这边只做"代号 → 中文"的翻译（`mapping.skill_*`）。

⚠️ **技能没有"命令"**：执行只能是"用哪个已登记工具 + 传什么参数"，
所以本抽屉与页面里**都不该出现命令模板**（红线：命令参数化、禁 shell 拼接）。
"""

from __future__ import annotations

from typing import Any

from .base import Service


class SkillService(Service):
    """技能中心抽屉。"""

    def stats(self) -> list[dict[str, Any]]:
        """列表页顶部的统计卡。**0 是真的 0 条**（核心真查过）。"""
        return self.provider.skill_stats()

    def list(
        self, *, keyword: str = "", category: str = "", status: str = ""
    ) -> list[dict[str, Any]]:
        """技能列表（分类 / 状态 / 关键词下推给核心筛）。"""
        return self.provider.skills(keyword=keyword, category=category, status=status)

    def enabled_options(self) -> tuple[list[str], dict[str, str]]:
        """**已启用**技能的"显示名清单 + 名字→id 对照"（工作流技能节点用）。

        为什么收在这一处：画布加节点 / 打开定义 / 数据层读回节点都要同一份
        下拉数据 —— 三处各取一遍迟早一份忘了按「已启用」筛，停用的技能就会
        出现在能选的清单里（而核心侧保存时按同一判据拒绝，表现是"选得进、存不下"）。

        返回 `(names, codes)`：names 按名字排序（同一批技能永远同一份清单）；
        codes 是 `{显示名: 技能id}`，随 prop 落到 `build_definition` 翻回 id。
        核心没连上时如实给空 —— 调用方照常渲染（下拉空着），不给假选项。
        """
        rows = self.list(status="已启用")
        pairs = sorted(
            (str(r.get("name", "") or ""), str(r.get("id", "") or ""))
            for r in rows
        )
        names = [name for name, _ in pairs if name]
        return names, {name: sid for name, sid in pairs if name and sid}

    def enabled_choices(self) -> list[dict[str, Any]]:
        """已启用技能的选择器数据（含绑定能力 / 简短说明，供可搜索选择器用）。

        与 ``enabled_options`` 同一判据：只列状态为「已启用」的技能。
        ``available`` 如实反映绑定工具是否可用 —— 不可用的技能仍给出名字与原因，
        但调用方不能把它当成可直接创建/替换的可用项。
        """
        try:
            rows = self.list(status="已启用")
        except Exception:  # noqa: BLE001 — 读不到就空着，界面照常打不开假选项
            return []
        choices: list[dict[str, Any]] = []
        for row in sorted(rows, key=lambda r: str(r.get("name", "") or "")):
            name = str(row.get("name", "") or "")
            skill_id = str(row.get("id", "") or "")
            if not name or not skill_id:
                continue
            tool_display = str(row.get("tool_display", "") or "")
            description = str(row.get("description", "") or "")
            available = bool(row.get("tool_resolved", True))
            parts: list[str] = []
            if tool_display and tool_display != "—":
                parts.append(f"绑定能力：{tool_display}")
            if not available:
                parts.append("绑定工具当前不可用")
            choices.append({
                "value": skill_id,
                "label": name,
                "description": " · ".join(parts) or description or "已启用技能",
                "detail": description,
                "group": str(row.get("category", "") or "已启用技能"),
                "available": available,
                "unavailable": not available,
            })
        return choices

    def categories(self) -> list[str]:
        """技能分类 —— 产品规格（显示名清单）。"""
        return self.provider.skill_categories()

    def get(self, skill_id: str) -> dict[str, Any] | None:
        """单个技能（技能管理页载入编辑用）。"""
        return self.provider.skill(skill_id)

    def detail(self, skill_id: str) -> dict[str, Any] | None:
        """技能详情（与 `get()` 同源：核心那条技能消息已经带齐详情要显示的东西）。"""
        return self.provider.skill_detail(skill_id)

    # ------------------------------------------------------------------ 写路径
    # ⚠️ 三个写方法都要求核心已连上 —— 调用方（页面）**必须**先用
    # `backend_state.BACKEND_READY` 守卫，否则核心没连时会拿到空形状，
    # 界面就会把"没保存"显示成"保存成功"。
    def upsert(self, **fields: Any) -> dict[str, Any]:
        """新建或编辑一个技能（核心侧走审计三段式）。"""
        return self.provider.skill_upsert(**fields)

    def set_enabled(self, skill_id: str, enabled: bool) -> dict[str, Any]:
        """启用 / 停用。返回**回读过的**那条技能。"""
        return self.provider.skill_set_enabled(skill_id, enabled)

    def delete(self, skill_id: str) -> dict[str, Any]:
        """删除技能（硬删行）。返回删掉的那条名字，界面要如实报告删了哪个。"""
        return self.provider.skill_delete(skill_id)

    def import_presets(self) -> dict[str, Any]:
        """导入**随程序发布**的预置技能（幂等：同名已存在的算「跳过」）。

        纯增量，**不弹确认** —— 判据不是"操作重不重要"，而是"**能不能撤销**"
        （与删除正好相反，见 POC 的 `import_preset_pocs`）。
        """
        return self.provider.skill_import_presets()
