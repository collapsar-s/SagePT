"""AI 能力目录的界面投影。

唯一数据源是 Core 下发的 `AICapabilityContext`。这里只做分组、排序和
人话元信息，不判断某项能力是否允许使用。
"""

from __future__ import annotations

from typing import Any

from ...components.mention_menu import MentionItem

GROUP_DEFS = (
    ("knowledge", "知识库", "book"),
    ("workflow", "工作流", "workflow"),
    ("skill", "技能中心", "sparkles"),
    ("agent", "智能体", "bot"),
    ("project_report", "项目报告", "database"),
)

_GROUP_ORDER = {key: index for index, (key, _label, _icon) in enumerate(GROUP_DEFS)}
_GROUP_TEXT = {key: label for key, label, _icon in GROUP_DEFS}
_GROUP_ICON = {key: icon for key, _label, icon in GROUP_DEFS}

_PREFERENCE = {
    "knowledge.search": 0,
    "knowledge.list": 1,
    "knowledge.docs.list": 2,
    "knowledge.doc.get": 3,
    "knowledge.hybrid_search": 4,
    "knowledge.index_status": 5,
    "project.data.read": 0,
    "report.generate": 1,
    "workflow.list": 0,
    "workflow.get": 1,
    "workflow.nodes.list": 2,
    "workflow.draft.create": 3,
    "workflow.run": 4,
    "workflow.run_status": 5,
    "workflow.run_result": 6,
    "workflow.run_cancel": 7,
    "skill.list": 0,
    "skill.get": 1,
    "skill.analyze": 2,
    "skill.bound_tools": 3,
    "skill.risk_info": 4,
    "agent.get": 0,
    "agent.config": 1,
    "agent.list": 2,
    "agent.run_start": 3,
    "agent.run_status": 4,
    "agent.run_result": 5,
    "agent.run_resume": 6,
    "agent.run_cancel": 7,
}


def capability_group_key(capability_id: str) -> str:
    category = capability_id.split(".", 1)[0]
    if category in {"project", "report"}:
        return "project_report"
    return category if category in _GROUP_ORDER else "other"


def capability_icon(capability_id: str) -> str:
    group = capability_group_key(capability_id)
    if group == "project_report":
        return "file-text" if capability_id.startswith("report.") else "database"
    return _GROUP_ICON.get(group, "sparkles")


def capability_meta(capability_id: str, cap: dict[str, Any]) -> str:
    kind = {
        "read": "只读",
        "draft": "草稿",
        "write": "写入",
        "execute": "执行",
    }.get(str(cap.get("kind") or ""), str(cap.get("kind") or "能力"))
    if capability_id == "knowledge.search":
        return "只读 · 仅在明确要求时检索"
    if capability_id == "workflow.draft.create":
        return "草稿 · 不启用、不运行"
    if capability_id == "agent.run_status":
        return "只读 · 限定本会话绑定的运行"
    if cap.get("requires_project"):
        return f"{kind} · 限定当前项目"
    return kind


def capability_groups(context: dict[str, Any]) -> list[dict[str, Any]]:
    """返回按业务域聚合的能力组；组内只包含 Core 已放行的能力。"""
    grouped: dict[str, list[dict[str, Any]]] = {
        key: [] for key, _label, _icon in GROUP_DEFS
    }
    for cap in context.get("capabilities") or []:
        if not isinstance(cap, dict):
            continue
        cid = str(cap.get("capability_id") or "").strip()
        label = str(cap.get("display_name") or "").strip()
        if not cid or not label:
            continue
        key = capability_group_key(cid)
        grouped.setdefault(key, []).append({
            "capability_id": cid,
            "label": label,
            "icon": capability_icon(cid),
            "meta": capability_meta(cid, cap),
            "kind": str(cap.get("kind") or ""),
            "keywords": " ".join((
                cid,
                str(cap.get("tool_name") or ""),
                str(cap.get("description") or ""),
            )),
        })

    out: list[dict[str, Any]] = []
    for key, label, icon in GROUP_DEFS:
        items = grouped.get(key) or []
        if not items:
            continue
        items.sort(key=lambda item: (
            _PREFERENCE.get(str(item["capability_id"]), 99),
            str(item["capability_id"]),
        ))
        meta = ""
        if key == "agent":
            total = int(context.get("agent_total") or 0)
            direct = int(context.get("agent_direct_runnable") or 0)
            confirm = int(context.get("agent_requires_confirmation") or 0)
            unavailable = int(context.get("agent_unavailable") or 0)
            if total > 0:
                meta = f"{direct} 可启动 · {confirm} 需确认"
                if unavailable:
                    meta += f" · {unavailable} 不可启动"
        out.append({
            "key": key,
            "label": label,
            "icon": icon,
            "count": len(items),
            "meta": meta,
            "items": items,
        })

    leftovers = grouped.get("other") or []
    if leftovers:
        leftovers.sort(key=lambda item: str(item["label"]))
        out.append({
            "key": "other",
            "label": "其他能力",
            "icon": "sparkles",
            "count": len(leftovers),
            "meta": "",
            "items": leftovers,
        })
    return out


def capability_mentions(context: dict[str, Any]) -> list[MentionItem]:
    items: list[MentionItem] = []
    for group in capability_groups(context):
        for item in group["items"]:
            items.append(MentionItem(
                label=str(item["label"]),
                group=str(group["label"]),
                meta=str(item["meta"]),
                icon=str(item["icon"]),
                keywords=str(item["keywords"]),
                insert_name=str(item["label"]),
            ))
    return items


def capability_category_mentions(context: dict[str, Any]) -> list[MentionItem]:
    """输入 `@` 时的第一层候选：只给 5 个能力范围，不铺 29 项细节。

    分类关键词包含组内能力名与说明，因此输入 `@工作`、`@运行`、`@索引`
    等仍能筛到对应分类；真正执行哪项能力由模型和 Core 继续判定。
    """
    items: list[MentionItem] = []
    for group in capability_groups(context):
        keywords = " ".join(
            " ".join((
                str(item["label"]),
                str(item["capability_id"]),
                str(item["keywords"]),
            ))
            for item in group["items"]
        )
        items.append(MentionItem(
            label=str(group["label"]),
            group="",
            meta=f"{group['count']} 项能力",
            icon=str(group["icon"]),
            keywords=keywords,
            insert_name=str(group["label"]),
        ))
    return items


def capability_count(context: dict[str, Any]) -> int:
    return sum(group["count"] for group in capability_groups(context))


def capability_notes(context: dict[str, Any]) -> str:
    return "；".join(
        str(note).strip() for note in (context.get("notes") or [])
        if str(note).strip()
    )
