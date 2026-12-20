"""智能体抽屉 —— Agent 列表、详情、运行与执行轨迹。

对应设计方案 §3.8 的「AI 辅助 · 智能体」一行：
页面代码 `app/ui/pages/agents/`，主要 Core 模块 `server/agent.go`（编排）
与 `aibridge/`（专线），主要 AI 模块 `agents/`（循环，复用助手链）。

## Agent 与 Skill / Tool 的区别

| | 是什么 |
|---|---|
| 工具 | 具体程序（Nmap / Nuclei） |
| 技能 | 打包好的能力（端口探测 / 漏洞检测） |
| **Agent** | **能自己决定下一步做什么的执行者** —— 按目标规划、调用技能与工具、循环推进 |

## 数据来源（2026-09-28 起为真数据）

智能体存在核心的 `agents` / `agent_skills` / `agent_runs` 三张表里（迁移 0024），
唯一写者是 Go Core（`storage/agents.go`），本抽屉只搬运。

⚠️ **能力清单是核心算好的**：Agent 跑一轮时给模型的工具 = 绑定技能里当前启用的
那部分 → 绑定工具 → `tools.AITools`（裁定 C-40 / C-42）。界面不自己算。

⚠️ **安全边界不归 Agent**：它只能"决定下一步做什么"，每次动手都经技能 →
建任务 → 执行器（审计 `actor=ai-agent`）。本抽屉与页面里**不出现**任何
"权限等级 / 作用范围 / 出站策略"（P0-1：那些机制已按 C-30/C-31 整体移除）
与"绑定知识库"（P0-3：知识库未建，不放假下拉）。
"""

from __future__ import annotations

from typing import Any

from .base import Service


class AgentService(Service):
    """智能体抽屉。"""

    def list(self, *, keyword: str = "") -> list[dict[str, Any]]:
        """Agent 列表（左栏：名称 / 描述 / 绑定技能数 / 迭代上限）。"""
        return self.provider.agents(keyword=keyword)

    def detail(self, agent_id: str) -> dict[str, Any] | None:
        """Agent 详情（含绑定技能与各自的当前可用性 —— 引用，不是副本）。"""
        return self.provider.agent_detail(agent_id)

    # ------------------------------------------------------------------ 写路径
    # ⚠️ 写方法都要求核心已连上 —— 调用方（页面）**必须**先用
    # `backend_state.BACKEND_READY` 守卫，否则空形状会把"没跑"显示成"跑完了"。
    def upsert(self, **fields: Any) -> dict[str, Any]:
        """新建或编辑一个智能体（核心侧走审计三段式；绑定整组替换）。"""
        return self.provider.agent_upsert(**fields)

    def delete(self, agent_id: str) -> dict[str, Any]:
        """删除一个智能体（硬删行，核心侧走审计三段式并留删除前快照）。

        ⚠️ 两条同批口径（2026-10-26 所有者裁定）：
        · **运行记录保留** —— 删的是"以后不能用"，不是抹掉它干过什么；
        · **还有没跑完的运行就拒绝**（核心报 CONFLICT，文案里说清"先中止"）——
          这条判断只在核心做一次，界面只负责把这句话原样转给使用者。
        """
        return self.provider.agent_delete(agent_id)

    def runs(self, agent_id: str = "") -> list[dict[str, Any]]:
        """运行列表（按开始时间倒序；agent_id 空 = 全部智能体的运行）。"""
        return self.provider.agent_runs(agent_id=agent_id)

    def trace(self, run_id: str) -> dict[str, Any] | None:
        """一次运行的完整轨迹（轨迹详情视图）。"""
        return self.provider.agent_trace(run_id)

    def run(
        self, agent_id: str, goal: str, project_id: str, *,
        channel_id: str = "", on_chunk: Any, on_note: Any,
        on_thinking: Any = lambda _delta: None,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """给一个目标跑一轮智能体，**阻塞到终态** —— 调用方必须放后台线程。

        增量经 `on_chunk` / 思考经 `on_thinking` / 过程经 `on_note` 回调送回
        （回调里 emit Qt 信号 → 主线程渲染）。返回终态 dict；
        `waiting_confirmation` = 迭代触顶等确认（P0-2，界面出「继续跑 / 就地结束」）。
        `meta` 若给了，首个事件一到就带 run_id —— 中止按钮在流中途就要知道停哪条。
        """
        return self.provider.agent_run(
            agent_id, goal, project_id, channel_id=channel_id,
            on_chunk=on_chunk, on_note=on_note, on_thinking=on_thinking, meta=meta)

    def resume(self, run_id: str, *, on_chunk: Any, on_note: Any,
               on_thinking: Any = lambda _delta: None,
               meta: dict[str, Any] | None = None) -> dict[str, Any]:
        """「继续跑」：只接「等待确认」的运行，上限再抬一轮，阻塞到下一轮终态。"""
        return self.provider.agent_resume(
            run_id, on_chunk=on_chunk, on_note=on_note, on_thinking=on_thinking, meta=meta)

    def abort(self, run_id: str) -> dict[str, Any]:
        """中止一次运行（先落结论再通知循环停；审计留痕）。返回回读的那条运行。"""
        return self.provider.agent_abort(run_id)
