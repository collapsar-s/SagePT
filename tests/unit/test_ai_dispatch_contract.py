"""ai/__main__.py 两条事件分发表的契约守卫（2026-10-02 真机验收咬红后立）。

缺陷史：Assistant 循环 T1 批起每轮必发 `iteration` 心跳，agent.run 的分发表
加了它，llm.chat 的分发表没加 —— 字典直查 KeyError，**所有真实对话在调模型
前就死**。全自动化套件没抓到：e2e 换桩 mock 后端、单测注入 emit、配置页
探针不走循环 —— 只有真机/真进程路径会踩。本测试把「循环能发的 kind ⊆
两条分发表的 key」钉成契约，动态 kind（非字面量 emit）一律咬红。
"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MAIN_PY = ROOT / "ai" / "__main__.py"
SERVICE_PY = ROOT / "ai" / "assistant" / "service.py"


def _emit_kinds(service_src: str) -> set[str]:
    """AST 扫 service.py：收集 emit("字面量", ...) 的全部 kind。
    出现非字面量第一参 = 循环在动态发 kind，契约覆盖不了，直接咬红。"""
    tree = ast.parse(service_src)
    kinds: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Name) and func.id == "emit"):
            continue
        if not node.args:
            raise AssertionError("emit() 无参调用 —— 契约扫描无法覆盖，请改回显式 kind")
        first = node.args[0]
        if not isinstance(first, ast.Constant) or not isinstance(first.value, str):
            raise AssertionError(
                "emit 的 kind 是动态值（非字面量）—— 分发表契约覆盖不了，"
                "请在 service.py 改回显式 kind，或同步更新本守卫"
            )
        kinds.add(first.value)
    if not kinds:
        raise AssertionError("service.py 扫不到任何 emit 调用 —— 扫描器失灵，别信绿")
    return kinds


def _dispatch_dicts(main_src: str) -> dict[str, set[str]]:
    """AST 扫 __main__.py：取 _llm_chat 与 _agent_run 里 `method = {...}[kind]`
    的字典字面量 key 集合（嵌套 on_event 里的也扫到）。"""
    tree = ast.parse(main_src)
    found: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name not in ("_llm_chat", "_agent_run"):
            continue
        for inner in ast.walk(node):
            if not isinstance(inner, ast.Assign) or len(inner.targets) != 1:
                continue
            target = inner.targets[0]
            if not (isinstance(target, ast.Name) and target.id == "method"):
                continue
            value = inner.value
            if isinstance(value, ast.Subscript) and isinstance(value.value, ast.Dict):
                found[node.name] = {
                    k.value for k in value.value.keys
                    if isinstance(k, ast.Constant) and isinstance(k.value, str)
                }
    if set(found) != {"_llm_chat", "_agent_run"}:
        raise AssertionError(
            f"__main__.py 里两条分发表没扫全（扫到 {sorted(found)}）—— "
            "函数改名/换写法时本守卫必须跟着改，别让它静默失效"
        )
    return found


class TestDispatchContract(unittest.TestCase):
    """循环 emit 的每种 kind，chat 与 agent 两条分发路径都必须认识。"""

    def test_both_dispatches_cover_all_emitted_kinds(self) -> None:
        kinds = _emit_kinds(SERVICE_PY.read_text(encoding="utf-8"))
        dicts = _dispatch_dicts(MAIN_PY.read_text(encoding="utf-8"))
        for path, keys in dicts.items():
            missing = kinds - keys
            self.assertEqual(
                missing, set(),
                f"{path} 的分发表缺 kind {sorted(missing)} —— 循环发到它会 "
                f"KeyError，真实对话/智能体在调模型前就死（e2e 换桩测不到这条路）",
            )

    def test_two_dispatches_are_in_sync(self) -> None:
        dicts = _dispatch_dicts(MAIN_PY.read_text(encoding="utf-8"))
        self.assertEqual(
            dicts["_llm_chat"], dicts["_agent_run"],
            "对话与智能体两条分发表 key 不一致 —— 同一条循环的两个出口，"
            "认识的 kind 必须一样多（本测试因 llm.chat 缺 iteration 而立）",
        )


if __name__ == "__main__":
    unittest.main()
