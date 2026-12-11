"""备份与恢复取数层单测（★ 2026-10-25 接真批）。

跑法：

    .venv/bin/python -m unittest discover -s tests/unit -t .

这里用**假客户端**（不连真核心），验三件事：
  · `backup_info` 的字段映射（含"空目录"与"核心没连"两回事分开）；
  · `backup_now` 的流消费：只认收尾帧、收尾帧带错误时原话带回、
    没有收尾帧（流提前断）按核心不可用处理；
  · `restore_backup` 成功映射与"被拒原话带回"。
真机链路（真核心、真 zip、真重启生效）由 `scripts/dev/check_backend_ui.py` 验。
"""

from __future__ import annotations
import unittest
from types import SimpleNamespace

from app.infrastructure.providers.api_provider import ApiProvider
from app.infrastructure.rpc.client import CoreUnavailable
from app.infrastructure.rpc.gen.core.v1 import common_pb2, system_pb2


def _err(code: str, message: str) -> common_pb2.Status:
    return common_pb2.Status(code=code, message=message)


class _FakeBackupClient:
    """只实现备份四方法用到的面：call / watch / system。"""

    def __init__(self, *, list_resp=None, restore_resp=None, delete_resp=None,
                 frames=(), fail=False):
        self._list_resp = list_resp
        self._restore_resp = restore_resp
        self._delete_resp = delete_resp
        self._frames = list(frames)
        self._fail = fail
        self.system = SimpleNamespace(
            ListBackups=lambda req: self._list_resp,
            RestoreData=lambda req: self._restore_resp,
            DeleteBackup=lambda req: self._delete_resp,
            BackupData=lambda req: iter(self._frames),
        )

    def call(self, method, request, *, timeout=None):  # noqa: ARG002
        if self._fail:
            raise CoreUnavailable("调用核心失败：连不上")
        return method(request)

    def watch(self, method, request, *, timeout=None):  # noqa: ARG002
        if self._fail:
            raise CoreUnavailable("调用核心失败：连不上")
        return method(request)


class BackupInfoTests(unittest.TestCase):
    def test_maps_fields_with_items(self):
        resp = system_pb2.ListBackupsResponse(
            items=[system_pb2.BackupFile(
                name="backup-20261025T000000Z.zip", bytes=1234,
                created_at="2026-10-25T00:00:00Z")],
            target="backups/", kept=10,
        )
        p = ApiProvider(_FakeBackupClient(list_resp=resp))
        info = p.backup_info()
        self.assertEqual(info["target"], "backups/")
        self.assertEqual(info["kept"], 10)
        self.assertEqual(info["count"], 1)
        self.assertEqual(info["last_time"], "2026-10-25T00:00:00Z")
        self.assertEqual(info["last_size"], 1234)
        self.assertEqual(info["items"][0]["name"], "backup-20261025T000000Z.zip")
        # 产品口径（含什么不含什么）随 info 一起给，界面不许自己编。
        self.assertIn("业务库", info["note"])
        self.assertIn("不含向量库", info["note"])

    def test_empty_directory_is_empty_list_not_offline(self):
        resp = system_pb2.ListBackupsResponse(target="backups/", kept=10)
        p = ApiProvider(_FakeBackupClient(list_resp=resp))
        info = p.backup_info()
        self.assertEqual(info["count"], 0)
        self.assertEqual(info["items"], [])
        self.assertEqual(info["last_time"], "")

    def test_core_unavailable_gives_empty_dict(self):
        p = ApiProvider(_FakeBackupClient(list_resp=system_pb2.ListBackupsResponse(), fail=True))
        self.assertEqual(p.backup_info(), {})
        self.assertIn("连不上", p.last_error)


class BackupNowTests(unittest.TestCase):
    def test_consumes_stream_until_done_frame(self):
        frames = [
            system_pb2.BackupDataProgress(percent=10, current="业务库"),
            system_pb2.BackupDataProgress(percent=90, current="打包"),
            system_pb2.BackupDataProgress(
                percent=100, done=True, path="backups/backup-20261025T000000Z.zip"),
        ]
        p = ApiProvider(_FakeBackupClient(frames=frames))
        result = p.backup_now()
        self.assertEqual(result["name"], "backup-20261025T000000Z.zip")
        self.assertTrue(result["path"].endswith(".zip"))

    def test_done_frame_error_is_surfaced_verbatim(self):
        frames = [system_pb2.BackupDataProgress(
            done=True, status=_err("INTERNAL_ERROR", "备份业务库失败：磁盘满"))]
        p = ApiProvider(_FakeBackupClient(frames=frames))
        # 家规：CoreUnavailable 不穿透 `_guard` —— 调用方拿默认值 + last_error 原话。
        self.assertEqual(p.backup_now(), {})
        self.assertIn("备份业务库失败：磁盘满", p.last_error)

    def test_stream_without_done_frame_is_unavailable(self):
        frames = [system_pb2.BackupDataProgress(percent=50, current="打包")]
        p = ApiProvider(_FakeBackupClient(frames=frames))
        self.assertEqual(p.backup_now(), {})
        self.assertIn("没给收尾帧", p.last_error)

    def test_offline_gives_empty_dict(self):
        p = ApiProvider(_FakeBackupClient(fail=True))
        self.assertEqual(p.backup_now(), {})


class RestoreAndDeleteTests(unittest.TestCase):
    def test_restore_maps_staged_fields(self):
        resp = system_pb2.RestoreDataResponse(
            status=common_pb2.Status(), staged=True, restart_required=True,
            message="备份已通过校验并暂存，重启应用后生效。",
            pre_backup="backup-20261025T000001Z.zip",
        )
        p = ApiProvider(_FakeBackupClient(restore_resp=resp))
        result = p.restore_backup("backup-20261025T000000Z.zip")
        self.assertTrue(result["staged"])
        self.assertTrue(result["restart_required"])
        self.assertIn("重启", result["message"])
        self.assertEqual(result["pre_backup"], "backup-20261025T000001Z.zip")

    def test_restore_rejection_brings_reason_verbatim(self):
        resp = system_pb2.RestoreDataResponse(
            status=_err("INVALID_ARGUMENT", "备份里的审计链校验未通过（TAMPERED）：第 2 条"))
        p = ApiProvider(_FakeBackupClient(restore_resp=resp))
        # 家规同上：被拒原因原话落在 last_error，界面原样展示（不吞不译）。
        self.assertEqual(p.restore_backup("backup-x.zip"), {})
        self.assertIn("TAMPERED", p.last_error)

    def test_delete_true_then_not_found_false(self):
        ok = system_pb2.DeleteBackupResponse(status=common_pb2.Status())
        missing = system_pb2.DeleteBackupResponse(
            status=_err("NOT_FOUND", "备份不存在：backup-x.zip"))
        p = ApiProvider(_FakeBackupClient(delete_resp=ok))
        self.assertTrue(p.delete_backup("backup-x.zip"))
        p = ApiProvider(_FakeBackupClient(delete_resp=missing))
        self.assertFalse(p.delete_backup("backup-x.zip"))
        self.assertIn("备份不存在", p.last_error)


if __name__ == "__main__":
    unittest.main()
