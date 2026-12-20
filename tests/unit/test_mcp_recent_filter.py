"""「外部接入」的累计数只能数**建任务**，不能把执行记录也算进去。

2026-10-18 真机抓到过的 bug：R-12 修好后「开始执行」也记 `actor=mcp-client`，
而 `mcp_recent` 原先**只按 actor 过滤** —— 同一个任务因此产生两条记录：

  ① 累计数翻倍（1 个任务显示成 2 个）；
  ② "最新一条"取到的是 start 记录，它**不含 `tool` 字段** → 界面那行工具名变空。

修法是同时按 `event_type = task_created_intent` 收窄。这条用例盯住那个查询参数：
把 `event_type` 删掉，它立刻红（不需要真连核心 —— 验的是"问对了没有"）。
"""

from types import SimpleNamespace
import unittest

from app.infrastructure.providers.api_provider import ApiProvider


class _FakeClient:
    """只满足 `mcp_recent` 需要的最小接口：`client.audit.QueryAuditLog` + `call`。"""

    def __init__(self) -> None:
        self.audit = SimpleNamespace(QueryAuditLog=object())
        self.requests: list[object] = []

    def call(self, method, request):  # noqa: ANN001, ANN201 - 测试桩
        self.requests.append(request)
        return SimpleNamespace(records=[], page=SimpleNamespace(total=0))


class TestMcpRecentOnlyCountsTaskCreation(unittest.TestCase):
    def test_query_is_narrowed_to_task_created_intent(self) -> None:
        client = _FakeClient()
        ApiProvider(client).mcp_recent()

        self.assertEqual(len(client.requests), 1)
        req = client.requests[0]
        self.assertEqual(
            req.actor,
            "mcp-client",
            "外部调用的操作者是 mcp-client（与核心 audit.ActorMCPClient 同串）",
        )
        self.assertEqual(
            req.event_type,
            "task_created_intent",
            "必须按事件类型收窄 —— 否则执行记录也会被算成一次调用",
        )


if __name__ == "__main__":
    unittest.main()
