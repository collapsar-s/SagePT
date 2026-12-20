"""智能体运行时（ai/agents/）。

设计依据：设计方案 V6.2 §6.3.4（子模块三：智能体）、§7.3.8.2（三张表）、
§8.2（agent.run / agent.cancel 专线方法）。

## 定位（§6.3.4 硬约束）

Agent 是**能根据目标自主规划、调用技能、观察结果、决定下一步**的执行单元。
它只能"决定下一步做什么"—— 安全边界全在核心，不在这里：

    能力清单（给哪些工具）  → 核心随 agent.run 载荷下发（唯一出处 tools.AITools）
    每次动手              → tool.invoke（唯一路径：建任务 → 执行器，审计 ai-agent）
    三级刹车 / 注入防护    → 全部复用 AI 助手那条链（Assistant 类），不另写一份

所以本包**很小**：只放智能体与对话不同的那部分 ——
纪律基座提示词（prompt.py）与取消登记表（loop.py）。循环本体在
`ai/assistant/service.Assistant.run`，这里不复制。

## 取消（agent.cancel）

运行是长任务，使用者随时可能点「中止」。专线是单请求单线程的 ——
`agent.cancel` 是**另一个线程**里的请求，它只能通过一个共享的登记表
把"该停了"告诉正在跑的 `agent.run`：

    agent.run   进来时 register(run_id) → 拿到 Event
                每轮迭代开始查一次（Assistant 的 should_stop 钩子）
    agent.cancel 对应的 Event.set() → 循环下一轮如实收尾（finish_reason=aborted）

登记表在本进程内存里：AI 进程重启后表是空的 —— 那时也没有运行在跑
（核心重启时会把中断的运行收成 failed，见 storage.FailStaleAgentRuns）。
"""
