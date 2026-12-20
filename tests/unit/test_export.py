"""通用导出件的单元测试（tests/unit）。

这里只钉**共用件本身**的行为 —— 各页面自己的列定义与取数在各自的功能验收里。

## 为什么专门给"字典单元格"立一条

图标列（`kind="icon_text"`）的行值是 `{"text":…, "icon":…, "color":…}` 字典。
导出件若不认识它，就会把**字典原文**写进 CSV / Markdown ——
2026-09-22 实测：探测任务页的导出就是这样（共用件的缺陷，修一处全体受益）。
这条测试钉住"导出的是人看的字"，谁再动 `_clean` 它会先红。
"""

from __future__ import annotations

import unittest

from app.ui.components.exporter import csv_report_text, report_text, ExportSpec

#: 图标列在行数据里的真实形状（与 `set_rows` 的映射一致）。
ICON_CELL = {"text": "端口扫描", "icon": "radar", "color": "#123456"}

SPEC = ExportSpec(columns=[("name", "名称"), ("status", "状态")], title="探测任务")


class IconTextCellExportTests(unittest.TestCase):
    """图标列导出的是显示文本，不是字典原文。"""

    def test_csv_exports_display_text(self) -> None:
        text = csv_report_text([{"name": ICON_CELL, "status": "运行中"}], SPEC)
        self.assertIn("端口扫描", text)
        # 字典原文的特征串：一旦出现，Excel 里那一格就是垃圾
        self.assertNotIn("'text'", text)
        self.assertNotIn("icon", text.replace("名称", ""))

    def test_markdown_exports_display_text(self) -> None:
        text = report_text(
            [{"name": ICON_CELL, "status": "运行中"}], SPEC,
            scope_desc="当前列表的筛选结果", filters_desc="全部（未筛选）")
        self.assertIn("端口扫描", text)
        self.assertNotIn("'text'", text)

    def test_plain_string_and_placeholder_unchanged(self) -> None:
        text = csv_report_text([{"name": "纯文本", "status": "—"}], SPEC)
        self.assertIn("纯文本", text)
        # 占位符「—」清成空串（表格里一列破折号没有信息量，还碍筛选）
        self.assertNotIn("—", text)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
