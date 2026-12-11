"""工作流定义导出 / 导入（P0-②）—— 纯函数单测。

判据落在 specs/workflows.py 的三个纯函数上（不碰 Qt、不碰核心）：

    · export_payload        —— 文件形状（kind / version 唯一出处）；
    · parse_export_file     —— 分层拒收（坏在哪一层就报哪一层的话）；
    · import_avoidance_name —— 重名避让（「· 导入」「· 导入 2」）。

文件格式是契约：这几条钉住的是"导出的文件将来还能导回来"。
"""

from __future__ import annotations

import json
import unittest

from app.infrastructure.providers.specs.workflows import (
    EXPORT_KIND,
    EXPORT_VERSION,
    export_payload,
    import_avoidance_name,
    parse_export_file,
)

_DEF = {"nodes": [{"id": "n1", "type": "start"}], "edges": []}


def _payload_text(**over) -> str:
    payload = export_payload("端口扫描", "描述", _DEF, "2026-10-06 10:00:00")
    payload.update(over)
    return json.dumps(payload, ensure_ascii=False)


class TestExportPayload(unittest.TestCase):
    """导出文件的形状 —— kind / version 是契约本身。"""

    def test_kind_and_version_are_the_contract(self) -> None:
        payload = export_payload("X", "", _DEF, "t")
        self.assertEqual(payload["kind"], EXPORT_KIND)
        self.assertEqual(EXPORT_KIND, "sagept_workflow")
        self.assertEqual(payload["version"], EXPORT_VERSION)
        self.assertEqual(EXPORT_VERSION, 1)

    def test_definition_passed_through_verbatim(self) -> None:
        payload = export_payload("X", "d", _DEF, "t")
        self.assertEqual(payload["definition"], _DEF)
        self.assertEqual(payload["description"], "d")

    def test_roundtrip_parse_accepts_own_output(self) -> None:
        text = json.dumps(export_payload("X", "", _DEF, "t"), ensure_ascii=False)
        payload, err = parse_export_file(text)
        self.assertEqual(err, "")
        self.assertIsNotNone(payload)
        self.assertEqual(payload["name"], "X")  # type: ignore[index]


class TestParseExportFile(unittest.TestCase):
    """分层拒收：坏在哪一层，就报哪一层的话（不笼统说"文件坏了"）。"""

    def test_rejects_broken_json(self) -> None:
        payload, err = parse_export_file("{不是 json")
        self.assertIsNone(payload)
        self.assertIn("JSON", err)

    def test_rejects_non_object(self) -> None:
        payload, err = parse_export_file("[1,2]")
        self.assertIsNone(payload)
        self.assertIn("JSON 对象", err)

    def test_rejects_wrong_kind(self) -> None:
        payload, err = parse_export_file(_payload_text(kind="other"))
        self.assertIsNone(payload)
        self.assertIn("sagept_workflow", err)

    def test_rejects_unknown_version(self) -> None:
        payload, err = parse_export_file(_payload_text(version=99))
        self.assertIsNone(payload)
        self.assertIn("版本", err)

    def test_rejects_missing_definition(self) -> None:
        payload, err = parse_export_file(_payload_text(definition=None))
        self.assertIsNone(payload)
        self.assertIn("definition", err)

    def test_rejects_definition_without_nodes(self) -> None:
        payload, err = parse_export_file(_payload_text(definition={"edges": []}))
        self.assertIsNone(payload)
        self.assertIn("nodes", err)

    def test_rejects_missing_name(self) -> None:
        payload, err = parse_export_file(_payload_text(name="  "))
        self.assertIsNone(payload)
        self.assertIn("名字", err)


class TestImportAvoidanceName(unittest.TestCase):
    """重名避让：与「· 副本」同一条命名纪律（核心无重名校验，源头唯一）。"""

    def test_first_choice_is_dao_ru_suffix(self) -> None:
        self.assertEqual(import_avoidance_name("端口扫描", set()), "端口扫描 · 导入")

    def test_avoids_existing_and_counts_up(self) -> None:
        taken = {"端口扫描 · 导入"}
        self.assertEqual(import_avoidance_name("端口扫描", taken), "端口扫描 · 导入 2")
        taken.add("端口扫描 · 导入 2")
        self.assertEqual(import_avoidance_name("端口扫描", taken), "端口扫描 · 导入 3")

    def test_original_name_conflict_starts_at_first_suffix(self) -> None:
        # 原名冲突时避让名从「· 导入」起算，而不是「· 导入 2」——
        # 第一次导入没有被占用过的避让名，没有理由跳号。
        self.assertEqual(import_avoidance_name("X", {"X"}), "X · 导入")


class _FakeCommands:
    """命令层替身：记录调用，save 可编程失败（验补偿纪律用）。"""

    def __init__(self, save_ok: bool):
        self.save_ok = save_ok
        self.created: list[str] = []
        self.saved: list[tuple[str, int]] = []
        self.deleted: list[str] = []

    def create_workflow(self, *, name: str, description: str = ""):
        from app.infrastructure.commands import CommandResult

        self.created.append(name)
        return CommandResult.success("已创建", id="wf-new", version=1)

    def save_workflow(self, *, workflow_id: str, definition: str, version: int):
        from app.infrastructure.commands import CommandResult

        self.saved.append((workflow_id, version))
        if self.save_ok:
            return CommandResult.success("已保存", id=workflow_id, version=version)
        return CommandResult.failure("保存被拒（校验不过）")

    def delete_workflow(self, *, workflow_id: str):
        self.deleted.append(workflow_id)
        from app.infrastructure.commands import CommandResult

        return CommandResult.success("已删除")


class _FakeCurrent:
    """替换 `commands.current()` 的入口（services 经它取命令层）。"""

    def __init__(self, fake: _FakeCommands):
        self._fake = fake

    def __call__(self):
        return self._fake


class TestImportDefinitionCompensation(unittest.TestCase):
    """导入的第三段：新建路线必须带**补偿**（save 失败删空壳）。"""

    def _import(self, save_ok: bool, **kw):
        import app.infrastructure.commands as commands_mod
        from app.services.workflow import WorkflowService

        fake = _FakeCommands(save_ok=save_ok)
        original = commands_mod.current
        commands_mod.current = _FakeCurrent(fake)
        try:
            service = WorkflowService.__new__(WorkflowService)  # 不触发出参构造
            result = service.import_definition(name="X", definition="{}", **kw)
        finally:
            commands_mod.current = original
        return result, fake

    def test_new_route_save_failure_deletes_the_shell(self) -> None:
        result, fake = self._import(save_ok=False)
        self.assertFalse(result.ok)
        self.assertEqual(fake.created, ["X"])
        self.assertEqual(fake.saved, [("wf-new", 1)])
        self.assertEqual(fake.deleted, ["wf-new"], "save 失败必须删掉刚建的空壳（补偿纪律）")

    def test_new_route_success_does_not_delete(self) -> None:
        result, fake = self._import(save_ok=True)
        self.assertTrue(result.ok)
        self.assertEqual(fake.deleted, [], "导入成功不该触发补偿删除")

    def test_overwrite_route_saves_in_place(self) -> None:
        result, fake = self._import(
            save_ok=True, overwrite_id="wf-old", overwrite_version=7)
        self.assertTrue(result.ok)
        self.assertEqual(fake.created, [], "覆盖不新建")
        self.assertEqual(fake.saved, [("wf-old", 7)])
        self.assertEqual(fake.deleted, [], "覆盖更不该删")


if __name__ == "__main__":
    unittest.main()
