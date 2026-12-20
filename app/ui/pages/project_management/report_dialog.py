"""项目报告 · 生成前的一次确认（授权依据人工填写 + 证据是否随报告导出）。

## 为什么要有这一步

设计方案 §6.2.6 规定报告的「测试范围与依据」（授权书编号 / 时间窗）是
**人工填写**的 —— 平台没有这块数据，也不该编。生成前问一次，填了的进报告，
没填的报告里如实写「未填写」。

## 为什么「包含原始请求 / 响应」默认不勾

证据里往往有**真实攻击载荷与内网地址**（2026-09-20 所有者裁定：漏洞列表导出
**不带**证据，就是这条理由）。但设计 §6.2.6 又要求正式报告的漏洞明细**必含**
原始请求 / 响应（证据门槛）—— 两者不矛盾：列表导出是"把表存下来"，报告是
"对外交付物"，证据该不该随报告走**由生成者按交付对象决定**。所以做成
**默认不勾的选择项**，而不是替人决定。

⚠️ 本对话框是**模态**的：验收脚本会替换 `project_export.gather_report_options`
（不替换会把脚本自己卡死），所以选项收集必须是**模块级函数**，不能在
`export_report` 里内联 `exec()` —— 与 `exporter.ask_save_path` 同一条先例。
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QVBoxLayout

from ...theme import tokens
from ...components import exporter
from ...widgets.button import GhostButton, PrimaryButton, SecondaryButton
from ...widgets.inputs import TextInput


class ReportOptionsDialog(QDialog):
    """「生成项目报告」的选项弹窗：授权依据（人工填写）+ 证据开关。"""

    def __init__(self, project_name: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("生成项目报告")
        self.setModal(True)
        self.setMinimumWidth(460)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)

        title = QLabel(f"为「{project_name}」生成一份可交付的项目报告")
        title.setStyleSheet(
            f"color: {tokens.PALETTE['text_primary']};"
            f" font-size: {tokens.FONT_SIZE['body']}px; font-weight: 500;"
        )
        layout.addWidget(title)

        hint = QLabel(
            "授权依据两项为人工填写（设计方案 §6.2.6）：填了会写进报告，"
            "不填报告里如实写「未填写」。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(
            f"color: {tokens.PALETTE['text_secondary']};"
            f" font-size: {tokens.FONT_SIZE['caption']}px;"
        )
        layout.addWidget(hint)

        layout.addWidget(QLabel("授权书编号（可选）"))
        self.scope_input = TextInput("例如：AUTH-2026-001")
        layout.addWidget(self.scope_input)

        layout.addWidget(QLabel("测试时间窗（可选）"))
        self.window_input = TextInput("例如：2026-09-21 09:00 ~ 18:00")
        layout.addWidget(self.window_input)

        self.evidence_check = QCheckBox("包含原始请求 / 响应（检测证据）")
        self.evidence_check.setChecked(False)
        layout.addWidget(self.evidence_check)

        evidence_hint = QLabel(
            "默认不勾：证据里往往有真实攻击载荷与内网地址（2026-09-20 裁定）。"
            "勾选后仅随报告文件写出，平台不留副本。"
        )
        evidence_hint.setWordWrap(True)
        evidence_hint.setStyleSheet(
            f"color: {tokens.PALETTE['text_secondary']};"
            f" font-size: {tokens.FONT_SIZE['caption']}px;"
        )
        layout.addWidget(evidence_hint)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = SecondaryButton("取消")
        cancel.clicked.connect(self.reject)
        ok = PrimaryButton("继续导出")
        ok.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(ok)
        layout.addLayout(buttons)

    # ------------------------------------------------------------------
    def options(self) -> tuple[str, str, bool]:
        """（授权书编号, 测试时间窗, 是否包含证据）。"""
        return (
            self.scope_input.text().strip(),
            self.window_input.text().strip(),
            self.evidence_check.isChecked(),
        )


class ReportDestinationDialog(QDialog):
    """「导出到哪里」弹窗（2026-10-05 所有者裁定）：

    - 主按钮【导出到默认目录】→ 本项目专属文件夹（`<数据根>/exports/<项目名>/`），
      落盘前查同名自动加序号，**绝不覆盖**已有文件；
    - 次按钮【选择其他位置…】→ 原生「另存为」面板（既有行为一行不改）；
    - 格式选择保留（md / 可打印 HTML / PDF **显式选择**——顺带修掉原生过滤器
      只认 md/csv 的旧缺陷：以前报告流选 HTML/PDF 会被错判成 md 导出）。

    结果经属性带回：`chosen = (落盘路径, 格式)`；`custom_requested=True` 表示
    使用者要走原生面板。取消 = 两者都空。
    """

    def __init__(self, project_name: str, default_dir: Path,
                 formats: dict[str, tuple[str, str]], parent=None,
                 project_root: Path | None = None):
        super().__init__(parent)
        self.setWindowTitle("导出项目报告")
        self.setModal(True)
        self.setMinimumWidth(520)
        self._dir = Path(default_dir)
        self._project_root = project_root
        self._formats = formats
        self._fmt_keys = list(formats)
        self.chosen: tuple[str, str] | None = None
        self.custom_requested = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)

        title = QLabel(f"把「{project_name}」的报告导出到哪里？")
        title.setStyleSheet(
            f"color: {tokens.PALETTE['text_primary']};"
            f" font-size: {tokens.FONT_SIZE['body']}px; font-weight: 500;"
        )
        layout.addWidget(title)

        hint = QLabel(
            "默认导出到本项目的专属文件夹；想存别处可选「其他位置」。"
            "同名文件自动加序号，不会覆盖已有报告。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(
            f"color: {tokens.PALETTE['text_secondary']};"
            f" font-size: {tokens.FONT_SIZE['caption']}px;"
        )
        layout.addWidget(hint)

        # 「从 /SagePT（项目根目录）写起」（所有者 2026-10-05 裁定收敛）：
        # 绝对路径会把家目录打出来，只登数据段又看不出全貌。
        layout.addWidget(QLabel("默认位置（/SagePT = 项目根目录）"))
        dir_label = QLabel()
        self._set_elided(dir_label, exporter.display_path(
            str(self._dir), project_root=self._project_root))
        dir_label.setToolTip(exporter.display_path(
            str(self._dir), project_root=self._project_root))
        dir_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        dir_label.setStyleSheet(
            f"color: {tokens.PALETTE['text_secondary']};"
            f" font-size: {tokens.FONT_SIZE['caption']}px;"
        )
        layout.addWidget(dir_label)

        layout.addWidget(QLabel("文件名"))
        self.name_input = TextInput("项目报告")
        layout.addWidget(self.name_input)

        layout.addWidget(QLabel("格式"))
        self.format_combo = QComboBox()
        for key in self._fmt_keys:
            ext, filt = formats[key]
            human = filt.split(" (")[0]
            self.format_combo.addItem(f"{human}（.{ext}）")
        layout.addWidget(self.format_combo)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = GhostButton("取消")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        custom = SecondaryButton("选择其他位置…")
        custom.clicked.connect(self._go_custom)
        buttons.addWidget(custom)
        ok = PrimaryButton("导出到默认目录")
        ok.clicked.connect(self._accept_default)
        buttons.addWidget(ok)
        layout.addLayout(buttons)

    # ------------------------------------------------------------------
    def set_stem(self, stem: str) -> None:
        """预填文件名（不含后缀）。"""
        self.name_input.setText(exporter.safe_export_name(stem, fallback="项目报告"))

    def current_fmt(self) -> str:
        return self._fmt_keys[self.format_combo.currentIndex()]

    def _accept_default(self) -> None:
        stem = exporter.safe_export_name(self.name_input.text(), fallback="项目报告")
        fmt = self.current_fmt()
        ext = self._formats[fmt][0]
        path = exporter.next_available_path(self._dir, stem, ext)
        self.chosen = (str(path), fmt)
        self.accept()

    def _go_custom(self) -> None:
        self.custom_requested = True
        self.accept()

    @staticmethod
    def _set_elided(label: QLabel, text: str, width: int = 440) -> None:
        """超长路径中段省略（全文在 tooltip，可选中复制）——长路径溢出的处置。"""
        label.setText(label.fontMetrics().elidedText(
            text, Qt.TextElideMode.ElideMiddle, width))
