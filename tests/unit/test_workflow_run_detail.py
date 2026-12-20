"""执行记录详情弹窗的「步骤回放」回归（P1-④ replay，2026-10-11）。

复盤断言钉三层：

- 工具节点的**产出**必须看得到（"第几步输出了什么"是复盘的主判据）；
- **没有**产出的节点不造「产出：—」的空行（跳过不是失败，也没有产出可念）；
- provider 层给的 output 必须是**解析好的信封** —— 万一哪天有人把
  JSON 字符串原样透下来，界面就会整行 raw JSON，复盘变回"自己翻明细"。

构造方式沿 `test_knowledge_dialogs.py` 先例：离屏、按生产签名**真构造**、
不 exec（构造只建控件树，模态阻塞那一步不存在）。
"""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QLabel  # noqa: E402

from app.ui.pages.workflow.dialogs import RunDetailDialog  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def _run(nodes: list[dict]) -> dict:
    """一份执行记录详情的最小形状（与 provider 层 `_workflow_run_node_view` 对齐）。"""
    return {
        "id": "run-1",
        "workflow": "审计样例流程",
        "status": "已完成",
        "status_tone": "success",
        "progress": "3 / 3",
        "cost": "1.2 秒",
        "detail_error": "",
        "error": "",
        "nodes": nodes,
    }


def _node(node_id: str, status: str, **extra) -> dict:
    base = {
        "id": node_id,
        "type": "tool",
        "name": f"节点 {node_id}",
        "type_name": "工具",
        "status": status,
        "status_code": "succeeded" if status == "已完成" else "skipped",
        "started": "2026-10-11 10:00:00",
        "cost": "120 毫秒",
        "error_code": "",
        "error": "",
        "reason": "",
        "task_id": "",
        "output": {},
    }
    base.update(extra)
    return base


def _texts(dialog: RunDetailDialog) -> list[str]:
    return [l.text() for l in dialog.findChildren(QLabel)]


class RunDetailDialogReplayTest(unittest.TestCase):
    """详情弹窗 = 步骤回放：产出看得到、没产出不造行。"""

    def test_tool_node_output_is_shown(self) -> None:
        """工具节点的产出信封念进「产出」行，开始时间也看得到。"""
        dlg = RunDetailDialog(None, run=_run([
            _node("n2", "已完成", task_id="t-1",
                  output={"tool": "nmap", "target": "1.2.3.4", "count": 3}),
        ]))
        texts = _texts(dlg)
        self.assertTrue(any("产出：" in t and "count=3" in t for t in texts),
                        f"产出行没出现：{texts}")
        self.assertTrue(any("开始 " in t for t in texts), f"时间行没出现：{texts}")
        self.assertTrue(any("任务 t-1" in t for t in texts))
        dlg.deleteLater()

    def test_skipped_node_has_no_output_line(self) -> None:
        """跳过节点没有产出 → 不造「产出：—」；跳过原因照常显示。"""
        dlg = RunDetailDialog(None, run=_run([
            _node("n2", "已完成", output={"tool": "nmap", "count": 3}),
            _node("n5", "已跳过", status_code="skipped",
                  reason="「否」分支没有走到", output={}),
        ]))
        texts = _texts(dlg)
        self.assertEqual(sum("产出：" in t for t in texts), 1,
                         f"产出行应该只有成功节点那一行：{texts}")
        self.assertTrue(any("跳过原因：" in t for t in texts))
        dlg.deleteLater()

    def test_non_json_output_shown_as_is(self) -> None:
        """provider 解析不了的原样字符串也要显示（不编形状、也不吞掉）。"""
        dlg = RunDetailDialog(None, run=_run([
            _node("n3", "已完成", output="纯文本产出"),
        ]))
        self.assertTrue(any("产出：纯文本产出" in t for t in _texts(dlg)))
        dlg.deleteLater()

    def test_provider_output_must_be_parsed_envelope(self) -> None:
        """钉死数据形状：详情节点行拿到的 output 是 dict（JSON 字符串在 provider 解析）。

        这个断言钉在 **provider 层**：`_workflow_run_node_view` 若退回透传
        字符串，这里当场咬红 —— 否则只有真机才能发现"整行 raw JSON"。
        """
        from app.infrastructure.providers.api_provider import _workflow_run_node_view

        class _Ns:  # WorkflowNodeState 的最小替身（只取用到的字段）
            node_id = "n2"
            type = "tool"
            title = "端口扫描"
            status = "succeeded"
            started_at = "2026-10-11T10:00:00Z"
            duration_ms = 120
            error_code = ""
            error = ""
            reason = ""
            task_id = "t-1"
            output = '{"tool":"nmap","count":3}'

        view = _workflow_run_node_view(_Ns(), "已完成")
        self.assertIsInstance(view["output"], dict)
        self.assertEqual(view["output"], {"tool": "nmap", "count": 3})
        # 坏 JSON → 如实空 dict（界面不显示产出行），不是把半截字符串念出来
        _Ns.output = "{oops"
        self.assertEqual(_workflow_run_node_view(_Ns(), "已完成")["output"], {})


if __name__ == "__main__":
    unittest.main()
