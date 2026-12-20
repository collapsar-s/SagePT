"""智能体页面的弹窗：运行（流式 + 中止 + 触顶确认）与执行轨迹详情。

## 编排位置（与技能中心同一条规矩）

视图只**发信号 / 调注入进来的可调用**，真正碰 `services.agent` 的编排都在
页面（`page.py`）。本模块拿到的 `run_callable / resume_callable / abort_callable`
都是页面包好的 —— 验收把它换掉就能测弹窗行为，不用真跑模型。

## 运行弹窗的三段状态

    填目标与项目 → 运行中（流式输出 + 可中止）→ 终态或「等待确认」

「等待确认」（P0-2）是核心把迭代触顶的运行停下来的那一档：界面给
「继续跑」（ResumeAgentRun，上限再抬一轮）与「就地结束」（AbortAgent）
两个按钮 —— **不自动做任何决定**。

## 关掉弹窗 ≠ 中止

运行在后台线程里阻塞到终态（RPC 的自然行为），弹窗只是视觉壳 ——
中途关掉弹窗，运行照常跑完、轨迹照常落库，运行列表里看得到结局。
弹窗里真正"叫停"只有两个按钮：运行中的「中止」与等待确认时的「就地结束」
（都走 AbortAgent：先落结论、再尽力通知循环停）。
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QPlainTextEdit, QVBoxLayout, QWidget

from ....infrastructure.rpc.scope import current_scope
from ....infrastructure.runtime_context import (
    bind_runtime,
    current_runtime,
)
from ...components.dialog import ConfirmDialog, ModalDialog
from ...components.descriptions import Descriptions
from ...components.forms import FormField
from ...widgets.badge import StatusBadge
from ...widgets.base import stretch_spacer
from ...widgets.banner import Banner
from ...widgets.button import PrimaryButton, SecondaryButton
from ...widgets.inputs import Select
from ....infrastructure.providers.specs.agents import (
    AGENT_FINISH_REASON_NAME,
    AGENT_RUN_STATUS_TONE,
)
from ....infrastructure.rpc import mapping
from ...project_context import active_project, current_project_label


def _format_note(note: dict[str, Any]) -> str:
    """工具过程 → 一行人话（与 AI 助手页 `_on_note` 同一份措辞口径）。"""
    if note.get("kind") == "retry":
        # 单步重试（二批 P0-1）：正在自动重试必须如实上屏 —— 静默重试是
        # 排障时最坑的假象来源。
        return (f"↻ 第 {note.get('step', '?')} 步模型调用失败，"
                f"正在自动重试（{note.get('attempt', '?')}/{note.get('max', '?')}）："
                f"{note.get('reason', '原因未知')}")
    if note.get("kind") == "tool_call":
        return f"▶ AI 决定调用工具「{note.get('name', '?')}」……"
    text = (f"✔ 工具「{note.get('name', '?')}」→ 任务 {note.get('task_id', '?')}"
            f"（{mapping.task_status(note.get('status', '?'))}）")
    if note.get("summary"):
        text += f"：{note['summary']}"
    return text


def _swap_body(dialog: ModalDialog, widget: QWidget) -> None:
    """整体换掉弹窗内容（三段状态各是一块内容）。

    ⚠️ 只清 `ModalDialog._body` 这一层（弹窗自己的内容区）——
    借用 detail_view 的 clear_layout 递归清空后 add 回去。
    """
    while dialog.body().count():
        item = dialog.body().takeAt(0)
        w = item.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()
    dialog.body().addWidget(widget)


class AgentRunDialog(ModalDialog):
    """运行智能体：填目标与项目 → 流式看它跑 → 中止 / 触顶确认。"""

    _chunk = pyqtSignal(str)
    _thinking = pyqtSignal(str)
    _note = pyqtSignal(dict)
    _finished = pyqtSignal(dict)

    def __init__(
        self,
        parent: QWidget | None,
        *,
        agent: dict[str, Any],
        run_callable: Callable[..., dict[str, Any]],
        resume_callable: Callable[..., dict[str, Any]],
        abort_callable: Callable[[str], dict[str, Any]],
        projects: list[str],
        existing_run: dict[str, Any] | None = None,
    ):
        preflight = bool(
            existing_run and existing_run.get("finish_reason") == "preflight_confirmation")
        title = (f"确认启动 · {agent['name']}" if preflight
                 else f"继续运行 · {agent['name']}" if existing_run
                 else f"运行 · {agent['name']}")
        super().__init__(
            title,
            subtitle=("该智能体包含高危或破坏性技能；确认前不会执行"
                      if preflight else
                      "等待确认的运行会从上次停下的位置继续"
                      if existing_run else
                      "给一个目标，它自己规划步骤、调用技能、直到完成或需要你确认"),
            width=640, max_height=680, parent=parent, submit_text="开始运行",
        )
        self._agent = agent
        self._run = run_callable
        self._resume = resume_callable
        self._abort = abort_callable
        self._run_id = str((existing_run or {}).get("id", "") or "")
        self._preflight = preflight
        self._phase = "configure"  # configure / running / waiting / done
        self._thinking_seen = False
        self._scope_current = None

        self._chunk.connect(self._on_chunk)
        self._thinking.connect(self._on_thinking)
        self._note.connect(self._on_note)
        self._finished.connect(self._on_finished)

        del projects
        self._project = active_project(parent)
        self.project_label = current_project_label(parent)
        self.goal_input = QPlainTextEdit()
        self.goal_input.setObjectName("AgentGoalInput")
        self.goal_input.setPlaceholderText(
            "例如：对 example.com 做一轮子域名发现与存活探测，把发现汇总成清单")
        self.goal_input.setFixedHeight(96)
        if existing_run:
            self._render_running()
            self._phase = "waiting"
            if preflight:
                self._append(
                    "这次运行包含高危或破坏性技能，目前尚未执行。\n"
                    f"目标：{existing_run.get('goal', '')}\n"
                    "确认风险后点「确认并启动」；取消则什么都不会跑。\n")
            else:
                self._append(
                    f"这次运行停在「{existing_run.get('status', '等待确认')}」，"
                    "可继续跑或就地结束。\n")
            self._render_actions()
        else:
            self._render_configure()

    # ------------------------------------------------------------------
    # 段 1 · 填目标与项目
    # ------------------------------------------------------------------
    def _render_configure(self) -> None:
        self._phase = "configure"
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        lay.addWidget(FormField(
            "当前项目",
            self.project_label,
            hint="Agent 运行产生的任务归属当前窗口打开的项目",
        ))
        lay.addWidget(FormField("这次的目标", self.goal_input))
        _swap_body(self, box)

    # ------------------------------------------------------------------
    # 提交（开始运行）
    # ------------------------------------------------------------------
    def on_submit(self) -> None:
        if self._phase in ("running", "waiting"):
            return  # 底部按钮只在 configure / done 段可见；防呆不靠它
        if self._phase == "done":
            self.accept()
            return
        goal = self.goal_input.toPlainText().strip()
        if not goal:
            self.show_error("目标不能为空 —— 告诉它要做什么，它才知道从哪一步开始")
            return
        if self._project is None:
            self.show_error("请先从项目入口打开一个项目")
            return
        project = self._project.project_name or self._project.project_id
        self._render_running()
        self._start(self._run, self._agent["id"], goal, project)

    # ------------------------------------------------------------------
    # 段 2 · 运行中（流式输出 + 中止）
    # ------------------------------------------------------------------
    def _render_running(self) -> None:
        self._phase = "running"
        self.clear_error()
        btn = self.submit_button()
        if btn is not None:
            btn.setVisible(False)
        self.output = QPlainTextEdit()
        self.output.setObjectName("AgentRunOutput")
        self.output.setReadOnly(True)
        self.output.setPlaceholderText("（它每做一步都会出现在这里）")
        self.output.setFixedHeight(340)

        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self._actions_row = QHBoxLayout()
        lay.addWidget(self.output, 1)
        lay.addLayout(self._actions_row)
        _swap_body(self, box)
        self._render_actions()

    def _render_actions(self) -> None:
        """底部动作区随阶段换：运行中=中止；等待确认=继续跑 + 就地结束。"""
        while self._actions_row.count():
            item = self._actions_row.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self._actions_row.addStretch(1)
        if self._phase == "running":
            abort_btn = SecondaryButton("中止", icon="stop")
            abort_btn.clicked.connect(self._on_abort)
            self._actions_row.addWidget(abort_btn)
        elif self._phase == "waiting":
            stop_btn = SecondaryButton(
                "取消启动" if self._preflight else "就地结束", icon="stop")
            stop_btn.clicked.connect(self._on_abort)
            resume_btn = PrimaryButton(
                "确认并启动" if self._preflight else "继续跑", icon="play")
            resume_btn.clicked.connect(self._on_resume)
            self._actions_row.addWidget(stop_btn)
            self._actions_row.addWidget(resume_btn)

    def _start(self, call: Callable[..., dict[str, Any]], *args: Any, **kwargs: Any) -> None:
        meta: dict[str, Any] = {}
        self._meta = meta
        binding = current_runtime()
        scope = current_scope()
        self._scope_current = binding.is_current if binding is not None else None

        def work() -> None:
            try:
                if binding is not None:
                    with bind_runtime(binding, scope):
                        outcome = call(
                            *args,
                            on_chunk=self._chunk.emit, on_note=self._note.emit,
                            on_thinking=self._thinking.emit, meta=meta, **kwargs)
                else:
                    outcome = call(
                        *args,
                        on_chunk=self._chunk.emit, on_note=self._note.emit,
                        on_thinking=self._thinking.emit, meta=meta, **kwargs)
            except Exception as exc:  # noqa: BLE001 —— 后台线程里的一切都如实带回
                outcome = {"error": {"code": "RUN_FAILED", "message": str(exc)}}
            outcome["_meta"] = meta
            self._finished.emit(outcome)

        threading.Thread(target=work, daemon=True, name="agent-run").start()

    def _scope_still_current(self) -> bool:
        guard = self._scope_current
        return guard is None or bool(guard())

    # ------------------------------------------------------------------
    # 流式渲染
    # ------------------------------------------------------------------
    def _append(self, text: str) -> None:
        self.output.moveCursor(self.output.textCursor().MoveOperation.End)
        self.output.insertPlainText(text)
        self.output.moveCursor(self.output.textCursor().MoveOperation.End)

    def _on_thinking(self, delta: str) -> None:
        if not self._scope_still_current():
            return
        if not self._thinking_seen:
            self._thinking_seen = True
            self._append("〔思考〕")
        self._append(delta)

    def _on_chunk(self, delta: str) -> None:
        if not self._scope_still_current():
            return
        if self._thinking_seen:
            self._thinking_seen = False
            self._append("\n\n〔回答〕")
        self._append(delta)

    def _on_note(self, note: dict[str, Any]) -> None:
        if not self._scope_still_current():
            return
        run_id = note.get("run_id") or ""
        if run_id and not self._run_id:
            self._run_id = run_id
        self._append("\n" + _format_note(note) + "\n")

    # ------------------------------------------------------------------
    # 终态 / 中止 / 续跑
    # ------------------------------------------------------------------
    def _on_finished(self, outcome: dict[str, Any]) -> None:
        if not self._scope_still_current():
            return
        self._run_id = self._run_id or (outcome.get("_meta") or {}).get("run_id", "")
        error = outcome.get("error")
        if error:
            self._phase = "done"
            self._render_actions()
            self._append(f"\n✖ 这次运行没有完成：{error.get('message', '原因未知')}")
            self.show_error(error.get("message", "原因未知"))
            btn = self.submit_button()
            if btn is not None:
                btn.setText("关闭")
                btn.setVisible(True)
            return
        status_code = outcome.get("status_code", "")
        self._append(f"\n—— 运行结束（{outcome.get('status', status_code)}，"
                     f"共 {outcome.get('iterations', 0)} 步）——\n")
        if status_code == "waiting_confirmation":
            self._phase = "waiting"
            reason = outcome.get("finish_reason", "")
            if reason == "tool_call_limit":
                why = (f"工具调用到了上限（{outcome.get('tool_calls', 0)} / "
                       f"{outcome.get('max_tool_calls', 0)} 次）")
                more = "「继续跑」会再给一轮工具额度"
            elif reason == "step_failed":
                why = "模型调用连续失败（重试也没能跨过去）"
                more = "「继续跑」会再试一轮；若是密钥/网络问题，先到模型配置页看看"
            else:
                why = f"已到迭代上限（{outcome.get('iterations', 0)} / {outcome.get('max_iterations', 0)} 步）"
                more = "「继续跑」会再给一轮步数"
            self._append(f"{why}，停下来等你决定：{more}；「就地结束」按现状收尾。\n")
            self._render_actions()
            return
        self._phase = "done"
        self._render_actions()
        parts = [f"模型 {outcome.get('model') or '—'}"]
        if outcome.get("estimated"):
            parts.append(f"输入 {outcome.get('prompt_tokens', 0)} · "
                         f"输出 {outcome.get('completion_tokens', 0)} tokens（本地估算）")
        else:
            parts.append(f"输入 {outcome.get('prompt_tokens', 0)} · "
                         f"输出 {outcome.get('completion_tokens', 0)} tokens")
        parts.append(f"用时 {outcome.get('elapsed_ms', 0)} ms")
        self._append("｜ ".join(parts) + "\n")
        btn = self.submit_button()
        if btn is not None:
            btn.setText("关闭")
            btn.setVisible(True)

    def _on_abort(self) -> None:
        """中止 / 就地结束：都是 AbortAgent（先落结论再通知循环停）。"""
        if not self._run_id:
            self.show_error("还没拿到运行编号（流可能还没开始）—— 稍后再试")
            return
        try:
            self._abort(self._run_id)
        except Exception as exc:  # noqa: BLE001 —— 弹窗里如实说，不静默
            self.show_error(f"中止失败：{exc}")
            return
        if self._phase == "waiting":
            self._phase = "done"
            self._render_actions()
            if self._preflight:
                self._append("—— 已取消启动，本次没有执行 ——\n")
            else:
                self._append("—— 已就地结束（结论与已发生的步骤见运行轨迹）——\n")
            btn = self.submit_button()
            if btn is not None:
                btn.setText("关闭")
                btn.setVisible(True)
            return
        self._append("\n· 已请求中止，等循环停下……\n")

    def _on_resume(self) -> None:
        """「继续跑」（P0-2）：上限再抬一轮，回到流式视图。"""
        if not self._run_id:
            self.show_error("还没拿到运行编号 —— 稍后再试")
            return
        self._render_running()
        self._thinking_seen = False
        if self._preflight:
            self._preflight = False
            self._append("—— 已由使用者确认，开始启动 ——\n")
        else:
            self._append("—— 继续跑（迭代上限已再抬一轮）——\n")
        self._start(self._resume, self._run_id)

    def was_running(self) -> bool:
        """页面在弹窗关闭后判断要不要刷新运行列表。"""
        return self._run_id != ""


class AgentTraceDialog(ModalDialog):
    """一次运行的轨迹详情（只读）：概况 + 逐步工具过程 + 最终回答 + 思考。"""

    def __init__(self, parent: QWidget | None, run: dict[str, Any]):
        super().__init__(
            f"运行轨迹 · {run.get('agent_name') or run.get('agent_id', '')}",
            subtitle=run.get("goal", ""),
            width=640, max_height=680, parent=parent,
            submit_text="关闭", show_footer=False,
        )
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        status_row = QWidget()
        row_lay = QHBoxLayout(status_row)
        row_lay.setContentsMargins(0, 0, 0, 0)
        row_lay.setSpacing(8)
        row_lay.addWidget(StatusBadge(
            run.get("status", ""),
            tone_name=AGENT_RUN_STATUS_TONE.get(run.get("status_code", ""), "neutral")))
        row_lay.addWidget(stretch_spacer())
        lay.addWidget(status_row)

        elapsed = run.get("elapsed_ms") or 0
        finish = run.get("finish_reason", "")
        lay.addWidget(Descriptions([
            ("目标", run.get("goal", "")),
            ("项目", run.get("project_id", "")),
            ("开始时间", run.get("created_hhmm", "")),
            ("迭代步数", f"{run.get('iterations', 0)} / {run.get('max_iterations', 0)}"),
            ("工具调用", f"{len(run.get('tool_calls') or [])} / "
                          f"{run.get('max_tool_calls', 0)} 次"),
            ("收尾原因", AGENT_FINISH_REASON_NAME.get(finish, finish) or "—"),
            ("模型", run.get("model") or "—"),
            ("用时", f"{elapsed} ms" if elapsed else "—"),
            ("Token", f"输入 {run.get('prompt_tokens', 0)} · "
                      f"输出 {run.get('token_used', 0)}"),
        ], columns=2))

        calls = run.get("tool_calls") or []
        if calls:
            steps_text = QPlainTextEdit()
            steps_text.setObjectName("AgentRunOutput")
            steps_text.setReadOnly(True)
            lines = []
            for i, c in enumerate(calls, 1):
                line = f"{i}. 调用 {c.get('name', '?')}({c.get('arguments', '')})"
                if c.get("task_id"):
                    line += f" → 任务 {c['task_id']}（{mapping.task_status(c.get('status', ''))}）"
                    if c.get("summary"):
                        line += f"：{c['summary']}"
                    if c.get("error"):
                        line += f"，错误：{c['error']}"
                elif c.get("error"):
                    line += f" → 失败：{c['error']}"
                lines.append(line)
            steps_text.setPlainText("\n".join(lines))
            steps_text.setFixedHeight(min(320, 40 + 20 * len(lines)))
            lay.addWidget(steps_text)

        if run.get("text"):
            final_box = QPlainTextEdit()
            final_box.setObjectName("AgentRunOutput")
            final_box.setReadOnly(True)
            final_box.setPlainText(run["text"])
            final_box.setFixedHeight(min(240, 60 + 18 * min(12, run["text"].count("\n") + 1)))
            lay.addWidget(final_box)
        if run.get("thinking"):
            lay.addWidget(Banner("这次运行带思考过程（展开见下），收起是默认状态",
                                 tone_name="neutral"))
            think_text = QPlainTextEdit()
            think_text.setObjectName("AgentRunOutput")
            think_text.setReadOnly(True)
            think_text.setPlainText(run["thinking"])
            think_text.setFixedHeight(200)
            lay.addWidget(think_text)
        if run.get("error"):
            lay.addWidget(Banner(f"这次运行记为失败：{run['error']}", tone_name="danger"))

        self.add(box)


# ---------------------------------------------------------------------------
# 删除确认（模块级函数，**必须可替换** —— 与技能中心 `confirm_delete_skill` 同一条纪律）
# ---------------------------------------------------------------------------
def confirm_delete_agent(parent: QWidget | None, *, name: str) -> bool:
    """删除智能体的二次确认。

    ⚠️ 文案里写清**两件后果**，缺一件都会让人判断错：
    · 删掉后它从列表消失、不能再运行（这是他要的）；
    · **它过去跑过的运行记录会保留**（2026-10-26 所有者裁定 ①A）——
      不写这句，使用者会以为"连历史一起清了"，于是不敢删或者删完追问。

    ⚠️ 调用方必须写成 `dialogs.confirm_delete_agent(...)`（**模块引用**），
    不能 `from .dialogs import confirm_delete_agent` —— 后者是导入时绑定，
    验收替换模块属性对它不生效，会变成"没换过"的假象。
    """
    confirm = ConfirmDialog(
        "删除智能体",
        f"确定删除智能体「{name}」吗？\n\n"
        "删掉后它会从列表里消失、不能再运行；它过去的运行记录会保留"
        "（审计与复盘还要用）。此操作不可恢复。",
        danger=True,
        parent=parent,
    )
    return bool(confirm.exec())
