"""知识库弹窗的「真构造」回归（2026-10-04 启动崩溃的钉子）。

事故：confirm_model_download 给 ConfirmDialog 传了 cancel_text，而组件当时
不收这个参数 —— TypeError 崩在**真机启动**那一刻。为什么两层验收都没接住：

- e2e 把弹窗**替换**成记录器（模态框离屏点不掉是既有纪律）→ 真弹窗从不构造；
- 单测从不 import 弹窗模块 → 签名对不上也无人知晓。

本文件就是那条缝的钉子：**按生产代码的原样签名真构造一次**（离屏、exec
打桩不阻塞）—— 谁再改坏弹窗签名 / 组件参数，这里当场咬红，不用等真机。
"""

from __future__ import annotations

import os
import unittest
import unittest.mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import (  # noqa: E402
    QApplication,
    QLabel,
    QPushButton,
    QRadioButton,
    QWidget,
)

from app.ui.components import dialog as dialog_mod  # noqa: E402
from app.ui.pages.knowledge import dialogs  # noqa: E402

_APP = QApplication.instance() or QApplication([])


class KnowledgeDialogsConstructTest(unittest.TestCase):
    """弹窗构造签名回归：exec 打桩（构造全真，只短路"模态阻塞"那一下）。"""

    def setUp(self) -> None:
        captured: dict = {}

        def _fake_exec(self, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
            captured["dialog"] = self
            return 1  # QDialog.exec 的真值返回 = "确认了"

        self._captured = captured
        patcher = unittest.mock.patch.object(
            dialog_mod.ModalDialog, "exec", _fake_exec, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _buttons(self) -> list[str]:
        dlg = self._captured.get("dialog")
        assert dlg is not None, "弹窗没有被构造出来"
        return [b.text() for b in dlg.findChildren(QPushButton)]

    # ---------------------------------------------------------------- 下载告知
    def test_confirm_model_download_constructs_with_confirmed_wording(self) -> None:
        """下载告知窗（改自动为手动的本体）：按钮必须是【开始下载】【暂不下载】；
        状态里没带来源/位置字段（旧核心）时退回模糊说法，不显示空白。"""
        st = {"model_state": "missing", "registered_docs": 0, "registered_chunks": 0}
        self.assertIs(dialogs.confirm_model_download(None, st), True)
        texts = self._buttons()
        self.assertIn("开始下载", texts)
        self.assertIn("暂不下载", texts, "确认清单定的按钮文案，不许退化成「取消」")
        # 2026-10-04 二次裁定后弹窗出现在知识库页**内** —— 指路文案说「本页」，
        # 不许回退成跨模块旧路标（「知识库 → 知识库设置」）。
        dlg = self._captured["dialog"]
        body = "\n".join(lbl.text() for lbl in dlg.findChildren(QLabel))
        self.assertIn("本页的「知识库设置」", body)
        self.assertNotIn("知识库 → 知识库设置", body)
        # 兜底腿（旧核心字段为空）：模糊但完整，不许出现空行/空值
        self.assertIn("公开模型仓库（HuggingFace）", body)
        self.assertIn("SagePT 数据目录的 models 子目录", body)

    def test_confirm_model_download_shows_repo_url_and_concrete_dir(self) -> None:
        """三次补充（所有者 2026-10-04）：来源要写到具体网址、位置要写到具体
        路径 —— 事实由 AI 状态报上来，弹窗照登，不许自己编。

        本用例走**路径不在数据目录下**那条腿（验收沙箱就是这种）：裁不动就
        原样登，绝不自己拼一个"看起来对"的路径。"""
        st = {"model_state": "missing", "registered_docs": 0, "registered_chunks": 0,
              "model_repo_url": "https://huggingface.co/hotchpotch/"
                                "vespa-onnx-BAAI-bge-m3-only-dense",
              "model_dir": "/tmp/sagept-e2e-sandbox/models/bge-m3-int8"}
        self.assertIs(dialogs.confirm_model_download(None, st), True)
        body = "\n".join(
            lbl.text() for lbl in self._captured["dialog"].findChildren(QLabel))
        self.assertIn("https://huggingface.co/hotchpotch/"
                      "vespa-onnx-BAAI-bge-m3-only-dense", body)
        self.assertIn("/tmp/sagept-e2e-sandbox/models/bge-m3-int8", body)
        # 具体路径在位时，「只放这个位置」的承诺跟着出现；模糊兜底话术退场
        self.assertIn("模型不会写到数据目录外面", body)
        self.assertNotIn("公开模型仓库（HuggingFace）", body)

    def test_confirm_model_download_trims_data_dir_prefix(self) -> None:
        """四次裁定（所有者 2026-10-04，截图红框）：「位置」只要 `/SagePT/data`
        **后面**那一段，前面不要 —— 完整绝对路径会把使用者的家目录一路打出来。

        反向腿就在上一条用例里（不在数据目录下 → 原样登）。"""
        from app.core.config import DATA_DIR  # noqa: PLC0415

        st = {"model_state": "missing",
              "model_repo_url": "https://huggingface.co/hotchpotch/"
                                "vespa-onnx-BAAI-bge-m3-only-dense",
              "model_dir": str(DATA_DIR / "models" / "bge-m3-int8")}
        self.assertIs(dialogs.confirm_model_download(None, st), True)
        body = "\n".join(
            lbl.text() for lbl in self._captured["dialog"].findChildren(QLabel))
        self.assertIn("/models/bge-m3-int8", body)
        self.assertNotIn(str(DATA_DIR), body,
                         "数据目录那一截（含使用者家目录）不许登出来")
        self.assertIn("相对 SagePT 数据目录；模型不会写到数据目录外面", body,
                      "收短之后必须说清是相对谁，否则读者不知道 /models 在哪")

    # ---------------------------------------------------------------- 删除确认
    def test_confirm_delete_model_constructs_and_is_danger(self) -> None:
        st = {"model_state": "ready", "registered_docs": 42,
              "registered_chunks": 342, "model_available": True}
        self.assertIs(dialogs.confirm_delete_model(None, st), True)
        self.assertIn("删除", self._buttons())
        # 后果要带着真实数字说（42 篇 / 342 片来自状态卡，不许写死空话）
        dlg = self._captured["dialog"]
        body = "\n".join(lbl.text() for lbl in dlg.findChildren(QLabel))
        self.assertIn("42 篇", body)

    # ---------------------------------------------------------------- 既有弹窗
    def test_confirm_rebuild_and_delete_doc_still_construct(self) -> None:
        """既有的确认弹窗一并钉住 —— 组件加参数不许碰坏老调用方。"""
        self.assertIs(dialogs.confirm_rebuild(None, fresh=False), True)
        self.assertIs(dialogs.confirm_rebuild(None, fresh=True), True)
        self.assertIs(dialogs.confirm_delete_doc(
            None, name="示例文档", chunk_count=3), True)

    def test_show_notice_constructs(self) -> None:
        dialogs.show_notice(None, "标题", "说明文字", danger=True)
        self.assertIn("关闭", self._buttons())

    # ------------------------------------------------------- 文档详情 · 向量行
    def test_show_doc_detail_vector_note_speaks_human(self) -> None:
        """2026-10-05 修正：向量批落地后详情里的向量行不许再说"第二批开放"；
        四个真实状态都说人话，认不得的状态原样透出（不猜）。"""
        from PyQt6.QtWidgets import QDialog

        def _fake_exec(inner, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
            self._captured["dialog"] = inner
            return 1

        cases = {
            "pending": "待建索引",
            "in_progress": "建索引中",
            "done": "已建索引",
            "failed": "建索引失败",
            "some_new_state": "some_new_state",
        }
        for status, expect in cases.items():
            with self.subTest(status=status), unittest.mock.patch.object(
                    QDialog, "exec", _fake_exec, create=True):
                dialogs.show_doc_detail(None, {"title": "示例", "chunks": [],
                                               "vector_status": status})
                dlg = self._captured["dialog"]
                body = "\n".join(lbl.text() for lbl in dlg.findChildren(QLabel))
                self.assertIn(expect, body)
                self.assertNotIn("第二批", body,
                                 "向量批已落地，『随第二批开放』类旧话术不许回潮")

    # ------------------------------------------------------- 导入预览弹窗（批次①）
    @staticmethod
    def _fake_services(summary: dict):
        """替身服务：`_build_import_preview_dialog` 靠 `services.knowledge.payload_import`
        取 dry_run 结果（模块级 import，替换模块属性即可注入）。"""
        fake = unittest.mock.Mock()
        fake.knowledge.payload_import.return_value = dict(summary)
        return fake

    _MERGE_SUMMARY = {
        "payloads_written": 3, "tools_written": 1,
        "payloads_skipped": 2, "tools_skipped": 0,
        "bad_payloads": 0, "bad_tools": 0, "bad_items": [],
    }

    def test_import_preview_dialog_constructs_and_hides_bad_section(self) -> None:
        """①-1/①-2：预览弹窗按生产签名可**直构**（不碰 QFileDialog，故单测能建）。

        无坏条目时「坏条目」整块隐藏；「覆盖代价」默认（合并）也隐藏 ——
        这两条是所有者图1/图2/图3 的直接诉求。"""
        with unittest.mock.patch.object(
                dialogs, "services", self._fake_services(self._MERGE_SUMMARY)):
            dlg = dialogs._build_import_preview_dialog(None, b"{}", {
                "source": "Payloader", "license": "AGPL-3.0",
                "payloads": 5, "tools": 1})
        # ⚠️ 用 isHidden() 而不是 isVisible()：弹窗没 show() 过，isVisible() 恒 False，
        #    那样断言会"永远通过"（假绿）。isHidden() 只看有没有被显式 hide()。
        self.assertTrue(dlg.findChild(QWidget, "BadSection").isHidden(),
                        "无坏条目时坏条目块必须整块隐藏")
        self.assertTrue(dlg.findChild(QWidget, "OverwriteCost").isHidden(),
                        "默认是「合并」，覆盖代价提示必须隐藏")
        body = "\n".join(lbl.text() for lbl in dlg.findChildren(QLabel))
        self.assertIn("来源", body)          # ① 事实区
        self.assertIn("导入预览", body)       # ② 预览小节标题
        self.assertIn("将新导入载荷 3 条", body)

    def test_import_preview_dialog_shows_bad_items_and_overwrite_cost(self) -> None:
        """①-2：有坏条目时出现独立小节（标题+列表）；选「覆盖」时代价提示出现、
        `import_mode` 跟着变（调用方靠这个属性取回选择）。"""
        bad = {"payloads_written": 1, "tools_written": 0,
               "payloads_skipped": 0, "tools_skipped": 0,
               "bad_payloads": 1, "bad_tools": 0,
               "bad_items": [{"kind": "payload", "name": "坏条目",
                              "reason": "载荷条目「坏条目」没有命令正文"}]}
        with unittest.mock.patch.object(
                dialogs, "services", self._fake_services(bad)):
            dlg = dialogs._build_import_preview_dialog(None, b"{}", {
                "source": "Payloader", "license": "AGPL-3.0",
                "payloads": 2, "tools": 0})
            self.assertFalse(dlg.findChild(QWidget, "BadSection").isHidden(),
                             "有坏条目时坏条目块必须出现")
            self.assertIn("坏条目（1 条将跳过",
                          dlg.findChild(QLabel, "BadTitle").text())
            self.assertIn("没有命令正文",
                          dlg.findChild(QLabel, "BadLabel").text())
            self.assertTrue(dlg.findChild(QWidget, "OverwriteCost").isHidden())
            radios = {r.text()[:2]: r for r in dlg.findChildren(QRadioButton)}
            radios["覆盖"].setChecked(True)
            self.assertFalse(dlg.findChild(QWidget, "OverwriteCost").isHidden(),
                             "选「覆盖」后代价提示必须出现")
            self.assertEqual(dlg.property("import_mode"), "overwrite")
            radios["合并"].setChecked(True)
            self.assertEqual(dlg.property("import_mode"), "merge")

    def test_show_import_report_is_single_button_report(self) -> None:
        """①-4：汇报弹窗是**汇报**不是确认 —— 只有一个「知道了」，
        不许出现「确定/取消」（那会让人以为还要做选择）。"""
        dialogs.show_import_report(
            None, written=3, skipped=2,
            bad_items=[{"kind": "tool", "name": "XSS 平台",
                        "reason": "工具条目缺少工具名"}])
        texts = self._buttons()
        self.assertIn("知道了", texts)
        self.assertNotIn("确定", texts)
        self.assertNotIn("取消", texts)
        body = "\n".join(
            lbl.text() for lbl in self._captured["dialog"].findChildren(QLabel))
        self.assertIn("新写入", body)
        self.assertIn("XSS 平台", body)
        self.assertIn("工具条目缺少工具名", body)
        # 坏条目原因**不许带机器码前缀**（核心侧已去码，界面照登人话）
        self.assertNotIn("INVALID_ARGUMENT", body)

    # ------------------------------------------------- 汇报弹窗 · 自动建索引那句
    def test_show_import_report_mentions_auto_index_when_written(self) -> None:
        """②-2：真写入了新条目 → 汇报里必须带那句"后台将自动开始建索引…
        若 AI 未连接…"（与提示条同一句，见 IMPORT_INDEX_NOTE）。"""
        dialogs.show_import_report(None, written=5, skipped=0, bad_items=[])
        body = "\n".join(
            lbl.text() for lbl in self._captured["dialog"].findChildren(QLabel))
        self.assertIn(dialogs.IMPORT_INDEX_NOTE, body)
        self.assertIn("若 AI 未连接", body)

    def test_show_import_report_omits_auto_index_when_nothing_written(self) -> None:
        """②-2 反向腿：写入 0（全是已存在 / 坏条目）→ 没有新数据要建索引，
        不许说"将自动开始"（那是假承诺）。"""
        dialogs.show_import_report(
            None, written=0, skipped=3,
            bad_items=[{"kind": "tool", "name": "X", "reason": "工具条目缺少工具名"}])
        body = "\n".join(
            lbl.text() for lbl in self._captured["dialog"].findChildren(QLabel))
        self.assertNotIn("后台将自动开始建索引", body)


if __name__ == "__main__":
    unittest.main()
