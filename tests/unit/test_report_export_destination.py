"""报告默认导出目录的单测（2026-10-05 所有者裁定批）。

覆盖四件事：
1. 目录名清洗与重名加短 id（`exporter.safe_export_name` / `default_export_dir`）；
2. 同名不覆盖的序号避让（`exporter.next_available_path`）；
3. 目录建不出来 → 如实报原因（调用方据此降级「另存为」，绝不静默）；
4. 两个新弹窗按生产签名**真构造**（exec 不打桩也不会卡 —— 直接驱动按钮，
   与 test_knowledge_dialogs 同一纪律：谁改坏签名/组件参数，这里当场咬红）。
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402

from app.ui.components import exporter  # noqa: E402
from app.ui.pages.project_management.export import REPORT_FORMATS  # noqa: E402
from app.ui.pages.project_management.report_dialog import (  # noqa: E402
    ReportDestinationDialog,
)

_APP = QApplication.instance() or QApplication([])


class SafeExportNameTest(unittest.TestCase):
    def test_strips_unsafe_chars(self) -> None:
        self.assertEqual(exporter.safe_export_name('a/b:c*d?"<>|', "x"), "abcd")

    def test_empty_falls_back(self) -> None:
        self.assertEqual(exporter.safe_export_name("///", "fallback"), "fallback")
        self.assertEqual(exporter.safe_export_name("", "id12345678"), "id12345678")

    def test_trailing_dots_removed_middle_kept(self) -> None:
        self.assertEqual(exporter.safe_export_name("报告.", "x"), "报告")
        self.assertEqual(exporter.safe_export_name("报告 v1.2", "x"), "报告 v1.2")


class DefaultExportDirTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_creates_project_dir_under_data_root(self) -> None:
        directory, err = exporter.default_export_dir(
            "渗透项目", "1fcfa5cf-3f2b", data_root=self.root)
        self.assertEqual(err, "")
        self.assertEqual(directory, self.root / "exports" / "渗透项目")
        self.assertTrue(directory.is_dir(), "目录不存在要自动创建")

    def test_duplicate_project_name_appends_short_id(self) -> None:
        directory, err = exporter.default_export_dir(
            "临时项目", "1fcfa5cf-3f2b-4a86",
            data_root=self.root, taken_names={"临时项目", "别的项目"})
        self.assertEqual(err, "")
        self.assertEqual(directory, self.root / "exports" / "临时项目-1fcfa5cf",
                         "与其他项目重名 → 追加短 id 保唯一")

    def test_unusable_name_falls_back_to_short_id(self) -> None:
        directory, err = exporter.default_export_dir(
            "///", "abcdef12-3456", data_root=self.root)
        self.assertEqual(err, "")
        self.assertEqual(directory, self.root / "exports" / "abcdef12")

    def test_creation_failure_reports_reason(self) -> None:
        (self.root / "exports").write_text("占位文件挡住同名目录", encoding="utf-8")
        directory, err = exporter.default_export_dir("项目", "p-1", data_root=self.root)
        self.assertIsNone(directory, "建不出来必须如实返回 None，不许假装成功")
        self.assertIn("建不出来", err)
        self.assertTrue(err, "降级必须带人话原因")


class NextAvailablePathTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_fresh_name_untouched(self) -> None:
        self.assertEqual(exporter.next_available_path(self.dir, "报告", "md"),
                         self.dir / "报告.md")

    def test_existing_gets_sequence(self) -> None:
        (self.dir / "报告.md").write_text("x", encoding="utf-8")
        (self.dir / "报告-2.md").write_text("x", encoding="utf-8")
        self.assertEqual(exporter.next_available_path(self.dir, "报告", "md"),
                         self.dir / "报告-3.md", "同名绝不覆盖，序号递增")


class DisplayPathTest(unittest.TestCase):
    """界面路径展示口径（所有者 2026-10-05 裁定收敛）：项目根目录内一律
    **从 /SagePT 写起**（家目录不许上界面）；项目根外（使用者自选）原样
    显示，绝不自己裁假路径。"""

    def test_under_project_root_starts_with_sagept(self) -> None:
        root = Path("/tmp/fake-root")
        self.assertEqual(
            exporter.display_path(str(root / "data" / "exports" / "项目" / "报告.md"),
                                  project_root=root),
            "/SagePT/data/exports/项目/报告.md")

    def test_outside_project_root_untouched(self) -> None:
        self.assertEqual(
            exporter.display_path("/Users/someone/Documents/报告.md",
                                  project_root=Path("/tmp/fake-root")),
            "/Users/someone/Documents/报告.md",
            "项目根外的自选位置原样显示——不许裁出『看起来对』的假路径")

    def test_resolve_fallback_for_uneven_shapes(self) -> None:
        root = Path("/tmp/fake-root")
        self.assertEqual(
            exporter.display_path(str(root / "data" / "exports"),
                                  project_root=root),
            "/SagePT/data/exports")


class ReportDestinationDialogTest(unittest.TestCase):
    """目的地弹窗真构造：直接驱动按钮（不进 exec，天然不卡）。"""

    def _dialog(self, root: Path) -> ReportDestinationDialog:
        dlg = ReportDestinationDialog(
            "示例项目", root / "exports" / "示例项目",
            formats=REPORT_FORMATS, parent=None)
        dlg.set_stem("项目报告-20261005-0957-示例项目")
        return dlg

    def test_buttons_and_default_leg(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        dlg = self._dialog(root)
        texts = [b.text() for b in dlg.findChildren(QPushButton)]
        self.assertIn("导出到默认目录", texts, "主按钮文案（双栏清单 #2）")
        self.assertIn("选择其他位置…", texts, "次按钮文案（双栏清单 #4）")
        self.assertIn("取消", texts)
        dlg._accept_default()  # noqa: SLF001
        self.assertEqual(
            dlg.chosen, (str(root / "exports" / "示例项目"
                             / "项目报告-20261005-0957-示例项目.md"), "md"))
        self.assertFalse(dlg.custom_requested)

    def test_format_selection_changes_extension(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        dlg = self._dialog(root)
        dlg.format_combo.setCurrentIndex(dlg._fmt_keys.index("pdf"))  # noqa: SLF001
        dlg._accept_default()  # noqa: SLF001
        assert dlg.chosen is not None
        self.assertTrue(dlg.chosen[0].endswith(".pdf"), "显式选格式 → 后缀即所选")
        self.assertEqual(dlg.chosen[1], "pdf")

    def test_sequence_kick_in_on_existing_file(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        target = root / "exports" / "示例项目"
        target.mkdir(parents=True)
        (target / "报告.md").write_text("已有报告", encoding="utf-8")
        dlg = ReportDestinationDialog("示例项目", target,
                                      formats=REPORT_FORMATS, parent=None)
        dlg.set_stem("报告")
        dlg._accept_default()  # noqa: SLF001
        self.assertEqual(dlg.chosen, (str(target / "报告-2.md"), "md"),
                         "同名不覆盖：自动加序号")

    def test_custom_leg_requests_native_panel(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        dlg = self._dialog(Path(self._tmp.name))
        dlg._go_custom()  # noqa: SLF001
        self.assertTrue(dlg.custom_requested, "次按钮=改走原生「另存为」")
        self.assertIsNone(dlg.chosen, "自选腿的路径由 ask_save_path 带回")

    def test_long_dir_path_elided_with_full_tooltip(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        deep = Path(self._tmp.name) / ("很长的目录名" * 20)
        dlg = ReportDestinationDialog("项目", deep,
                                      formats=REPORT_FORMATS, parent=None)
        labels = [l for l in dlg.findChildren(QLabel) if "…" in l.text()]
        self.assertTrue(labels, "超长路径必须中段省略（风险点③）")
        self.assertEqual(labels[0].toolTip(), str(deep),
                         "悬停必须能看到完整路径")

    def test_dir_under_project_root_shows_sagept_anchor_never_home(self) -> None:
        """所有者 2026-10-05 裁定收敛：路径一律从 /SagePT（项目根目录）写起，
        `/Users/xxx/…` 这类家目录不许出现在界面上（含悬停）。"""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        dlg = ReportDestinationDialog(
            "项目", root / "data" / "exports" / "真机验收-临时项目",
            formats=REPORT_FORMATS, parent=None, project_root=root)
        relative = "/SagePT/data/exports/真机验收-临时项目"
        # 找到路径标签：以 /SagePT 锚点**开头**的那一行（绝对路径以 /tmp 或
        # /Users 开头——用起点断言才咬得住）
        dir_lines = [l for l in dlg.findChildren(QLabel)
                     if l.text().startswith("/SagePT/")]
        self.assertEqual(len(dir_lines), 1,
                         "路径行必须从 /SagePT 写起（家目录不许上界面）")
        self.assertTrue(dir_lines[0].text().startswith(relative),
                        f"锚点+数据段要完整：{dir_lines[0].text()!r}")
        self.assertTrue(dir_lines[0].toolTip().startswith(relative),
                        "悬停提示同样从 /SagePT 写起")
        captions = [l.text() for l in dlg.findChildren(QLabel)]
        self.assertTrue(any("/SagePT = 项目根目录" in t for t in captions),
                        "裁了必须说清 /SagePT 是什么，不让读者猜")


class ShowExportSuccessTest(unittest.TestCase):
    """成功弹窗真构造：按钮命名「打开所在文件夹」（所有者裁定）+ 接线证明。"""

    def setUp(self) -> None:
        import unittest.mock

        from app.ui.components import dialog as dialog_mod

        self.captured: dict = {}
        self.opened: list[str] = []

        def _fake_exec(inner, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
            self.captured["dialog"] = inner
            return 1

        p1 = unittest.mock.patch.object(
            dialog_mod.ModalDialog, "exec", _fake_exec, create=True)
        p1.start()
        self.addCleanup(p1.stop)
        p2 = unittest.mock.patch.object(
            exporter, "open_folder",
            lambda p: self.opened.append(str(p)))
        p2.start()
        self.addCleanup(p2.stop)

    def test_constructs_and_open_folder_is_wired(self) -> None:
        from app.ui.pages.project_management import export as pm_export

        pm_export.show_export_success(None, "/tmp/exports/示例项目/报告.md")
        dlg = self.captured.get("dialog")
        self.assertIsNotNone(dlg, "成功弹窗没有被构造出来")
        texts = [b.text() for b in dlg.findChildren(QPushButton)]
        self.assertIn("打开所在文件夹", texts, "按钮统一命名，不许回退成「在访达中显示」")
        self.assertIn("关闭", texts)
        body = "\n".join(lbl.text() for lbl in dlg.findChildren(QLabel))
        self.assertIn("/tmp/exports/示例项目/报告.md", body, "完整路径可复制")
        dlg._on_submit()  # noqa: SLF001 —— 点主按钮
        self.assertEqual(self.opened, ["/tmp/exports/示例项目/报告.md"],
                         "钩子收到文件路径；所在目录由 open_folder 解析（下一条用例）")

    def test_under_project_root_shows_sagept_anchor_with_note(self) -> None:
        """项目根内的成功反馈一律从 /SagePT 写起，并附锚点说明（家目录不上界面）。"""
        import tempfile as _tf
        from app.ui.pages.project_management import export as pm_export

        root = Path(_tf.mkdtemp())
        self.addCleanup(lambda: None)  # 沙箱目录留 /tmp 自然消亡
        target = root / "data" / "exports" / "项目" / "报告.md"
        pm_export.show_export_success(None, str(target), project_root=root)
        dlg = self.captured["dialog"]
        body = "\n".join(lbl.text() for lbl in dlg.findChildren(QLabel))
        self.assertIn("/SagePT/data/exports/项目/报告.md", body, "从 /SagePT 写起")
        self.assertNotIn(str(root), body, "绝对路径（含家目录）不许上弹窗")
        self.assertIn("/SagePT（项目根目录）", body, "裁了必须说清 /SagePT 是什么")


class OpenFolderTest(unittest.TestCase):
    """open_folder 的契约：收到**文件**路径 → 用系统文件管理器打开**所在目录**。"""

    def test_opens_parent_directory(self) -> None:
        import unittest.mock

        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices

        opened: list[QUrl] = []
        p = unittest.mock.patch.object(
            QDesktopServices, "openUrl",
            staticmethod(lambda url: opened.append(QUrl(url))))
        p.start()
        self.addCleanup(p.stop)
        exporter.open_folder("/tmp/exports/示例项目/报告.md")
        self.assertEqual(len(opened), 1)
        self.assertEqual(opened[0].toLocalFile(), "/tmp/exports/示例项目",
                         "打开的是文件所在目录")


class AskReportDestinationRoutingTest(unittest.TestCase):
    """ask_report_destination 的路由编排：降级必须带原因且落回「另存为」。"""

    def test_degrades_to_native_panel_with_reason(self) -> None:
        import unittest.mock

        from app.ui.pages.project_management import export as pm_export

        notify = unittest.mock.Mock()
        asks: list[str] = []
        with unittest.mock.patch.object(
                exporter, "default_export_dir",
                lambda *a, **k: (None, "默认导出目录建不出来（权限不足）")), \
                unittest.mock.patch.object(
                exporter, "ask_save_path",
                lambda _p, _b, **_kw: asks.append(str(_b)) or ("/tmp/x.md", "md")):
            got = pm_export.ask_report_destination(None, {"name": "项目", "id": "p1"},
                                                   notify)
        self.assertEqual(got, ("/tmp/x.md", "md"), "降级后仍要给出可用目的地")
        self.assertTrue(asks, "降级必须落到「另存为」面板，不许直接失败")
        reason = notify.call_args[0][0]
        self.assertIn("建不出来", reason, "降级必须带人话原因（绝不静默）")
        self.assertIn("手动选择", reason)

    def test_duplicate_names_request_detection(self) -> None:
        """默认腿要把"其他项目的名字"传给目录解析（重名加短 id 的依据）。"""
        import unittest.mock

        from app.ui.pages.project_management import export as pm_export

        seen: dict = {}

        def _fake_ddir(name, pid, *, data_root=None, taken_names=()):  # noqa: ANN001
            seen["name"] = str(name)
            seen["taken"] = set(taken_names)
            return None, "注入"  # 返回 (None, 原因) → 走降级腿，不弹真弹窗

        with unittest.mock.patch.object(
                pm_export.services.project, "list",
                lambda: [{"id": "p1", "name": "项目A"},
                         {"id": "p2", "name": "项目B"}]), \
                unittest.mock.patch.object(
                exporter, "default_export_dir", _fake_ddir), \
                unittest.mock.patch.object(
                exporter, "ask_save_path",
                lambda _p, _b, **_kw: ("/tmp/x.md", "md")):
            pm_export.ask_report_destination(
                None, {"name": "项目A", "id": "p1"}, unittest.mock.Mock())
        self.assertEqual(seen["name"], "项目A")
        self.assertEqual(seen["taken"], {"项目B"},
                         "名单=其他项目（不含自己），重名检测才有意义")


if __name__ == "__main__":
    unittest.main()
