"""知识库页面的弹窗（集中一处，**必须可替换**）。

模态弹窗在离屏 E2E 里点不掉 —— 所以全部做成**模块级函数**，由页面经
`dialogs_module.xxx()` 调用（与 `skills/dialogs.py` 同一条纪律）：验收脚本
替换模块属性即可接管弹窗，主链路照常驱动到底。

⚠️ 调用方必须写成 `dialogs.confirm_delete_doc(...)`（**模块引用**），
不能 `from .dialogs import confirm_delete_doc` —— 后者是导入时绑定，
替换模块属性对它不生效，验收会变成"没换过"的假象。
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont, QFontMetrics
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ....core.config import DATA_DIR
from ...components.dialog import ConfirmDialog, InfoDialog, ModalDialog
from ...components.descriptions import Descriptions
from ...theme import tokens
from ....services import services


#: 导入后自动建索引的如实说明 —— **两条路（汇报弹窗 / 底部提示条）共用同一句**。
#: ⚠️ 只在**真的写入了新条目**时才说：写入 0 说明没有新数据，不会触发建索引，
#: 这时说"将自动开始"就是假承诺。⚠️ 带"若 AI 未连接…"是因为**它恒真**：
#: AI 掉线时触发不会发生，靠每 600 秒的巡检兜底 —— 不许说半真话（诚实边界）。
IMPORT_INDEX_NOTE = (
    "后台将自动开始建索引（进度见「知识库设置」页）；"
    "若 AI 未连接，等它就绪后自动补跑"
)


def _dir_display(path: str) -> str:
    """位置行只显示「SagePT 数据目录」**之后**那一段。

    2026-10-04 所有者裁定：位置行只要 `/SagePT/data` 后面部分，前面不要 ——
    原来登的是完整绝对路径，把使用者的家目录一路打出来了
    （`/Users/<名字>/…/SagePT/data/models/bge-m3-int8` → `/models/bge-m3-int8`）。

    ⚠️ 只在**确实落在数据目录下**时才裁；裁不动（路径在别处，例如验收沙箱）
    就原样登 —— 界面不自己拼一个"看起来对"的路径（不编事实）。
    """
    try:
        rel = Path(path).resolve().relative_to(DATA_DIR)
    except ValueError:
        return path
    return path if rel == Path(".") else "/" + rel.as_posix()


def confirm_delete_doc(parent: QWidget | None, *, name: str, chunk_count: int) -> bool:
    """删除文档的二次确认。

    ⚠️ 文案里写清**后果**：切片连带着一起消失（G-5）——
    这句话比"此操作不可恢复"更有用（前者解释了删掉的范围有多大）。
    """
    confirm = ConfirmDialog(
        "删除文档",
        f"确定删除文档「{name}」吗？\n\n"
        f"它的 {chunk_count} 个切片会连着一起从知识库消失（同一个事务），"
        "检索里再也搜不到，此操作不可恢复。",
        danger=True,
        parent=parent,
    )
    return bool(confirm.exec())


def show_doc_detail(parent: QWidget | None, detail: dict) -> None:
    """文档详情：基本信息 + 全部切片原文（按序）。

    溯源的终点站 —— 检索结果点「查看原文」跳进来的就是这里。
    切片**全文展示**，不截断：检索给的是"哪一片"，这里给"这一片的全部"。
    """
    dialog = QDialog(parent)
    dialog.setWindowTitle(f"文档详情 · {detail.get('title', '')}")
    dialog.setModal(True)
    dialog.resize(720, 560)

    lay = QVBoxLayout(dialog)
    lay.setContentsMargins(16, 16, 16, 16)
    lay.setSpacing(12)

    # 向量状态 → 人话（2026-10-05 修正：向量批落地后旧文案"第二批开放"已过期；
    # 认不得的状态原样透出，不猜 —— 与 mapping 同口径）
    _vector_notes = {
        "pending": "待建索引（后台建索引排队中，关键词检索不受影响）",
        "in_progress": "建索引中",
        "done": "已建索引（语义检索可命中）",
        "failed": "建索引失败（可在「知识库设置」重试）",
    }
    vector_note = _vector_notes.get(
        str(detail.get("vector_status", "")), str(detail.get("vector_status", "")))
    lay.addWidget(Descriptions([
        ("标题", str(detail.get("title", ""))),
        ("格式", str(detail.get("format_display", ""))),
        ("集合", str(detail.get("collection_display", ""))),
        ("切片数", str(detail.get("chunk_count", 0))),
        ("向量索引", vector_note),
        ("更新时间", str(detail.get("updated", ""))),
    ], columns=3))

    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.Shape.NoFrame)
    inner = QWidget()
    inner_lay = QVBoxLayout(inner)
    inner_lay.setContentsMargins(0, 0, 0, 0)
    inner_lay.setSpacing(8)

    for chunk in detail.get("chunks", []):
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        idx = QLabel(f"切片 {chunk.get('index', 0) + 1}")
        idx.setObjectName("SettingLabel")
        head.addWidget(idx)
        head.addStretch(1)
        tk = QLabel(f"约 {chunk.get('tokens', 0)} tokens")
        tk.setObjectName("SettingDesc")
        head.addWidget(tk, 0, Qt.AlignmentFlag.AlignVCenter)
        inner_lay.addLayout(head)

        body = QLabel(str(chunk.get("text", "")))
        body.setObjectName("DescValue")
        body.setWordWrap(True)
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.setStyleSheet(
            f"background: {tokens.PALETTE['bg_app']};"
            f"border: 1px solid {tokens.PALETTE['border']};"
            "border-radius: 6px; padding: 10px;"
        )
        inner_lay.addWidget(body)

    inner_lay.addStretch(1)
    scroll.setWidget(inner)
    lay.addWidget(scroll, 1)
    dialog.exec()


#: 导入单文件上限（与核心一致：14MB，16MB 通道留余量）。
_MAX_IMPORT_BYTES = 14 << 20


#: 覆盖模式的代价提示（**独立一行**，只在选「覆盖」时出现）。
#: 口径：Spike 实测全量重建约 18 分钟（见 知识库全量导入链路_交付说明 V1.0）。
_OVERWRITE_COST = (
    "覆盖会让全部条目的知识库索引重新计算（后台重算，全量数据约 18 分钟；"
    "期间语义检索暂不可用，关键词检索照常）。"
)

#: 坏条目列表的限高（点）：条目多时**内部滚动**，不把窗口撑到没边。
_BAD_LIST_MAX_HEIGHT = 180


def _section_title(text: str) -> QLabel:
    """小节标题（预览 / 坏条目）—— 拉开层级，别把三块信息混成一坨长文本。"""
    lbl = QLabel(text)
    lbl.setWordWrap(True)
    lbl.setStyleSheet(
        f"color: {tokens.PALETTE['text_secondary']};"
        f" font-size: {tokens.FONT_SIZE['caption']}px; font-weight: 600;"
    )
    return lbl


def _bad_item_lines(bad_items: list[dict]) -> list[str]:
    """坏条目逐条成行：「· [工具] XSS 平台 —— 原因」。"""
    lines = []
    for it in bad_items:
        name = it.get("name") or "（未命名）"
        kind = "载荷" if it.get("kind") == "payload" else "工具"
        lines.append(f"· [{kind}] {name} —— {it.get('reason')}")
    return lines


def _build_import_preview_dialog(parent: QWidget | None, data: bytes,
                                 meta: dict) -> QDialog:
    """构造「导入 Payload 数据」预览弹窗（**不碰 QFileDialog** → 单测可直构）。

    `meta` = {"source": str, "license": str, "payloads": int, "tools": int}。

    三块互不混排：
      ① 事实区   Descriptions（来源 / 许可 / 载荷条目 / 工具条目）
      ② 导入预览 小节标题 + 预览句（+ 覆盖代价提示，仅覆盖选中时显示）
      ③ 坏条目   小节标题 + 列表（限高滚动；**无坏条目时整块隐藏**）

    ⚠️ 尺寸交给**内容**管：`setMinimumWidth(520)` + 每次刷新后 `adjustSize()`
    —— 早先写死 `resize(520, 300)`，内容一多标签就被纵向裁半截（所有者图1/图2）。
    """
    from PyQt6.QtWidgets import QButtonGroup, QDialogButtonBox, QRadioButton

    dialog = QDialog(parent)
    dialog.setWindowTitle("导入 Payload 数据")
    dialog.setModal(True)
    dialog.setMinimumWidth(520)
    lay = QVBoxLayout(dialog)
    lay.setContentsMargins(16, 16, 16, 16)
    lay.setSpacing(12)

    # ① 事实区：这份文件是什么
    lay.addWidget(Descriptions([
        ("来源", meta.get("source") or "（未声明来源）"),
        ("许可", meta.get("license") or "（未声明许可）"),
        ("载荷条目", str(meta.get("payloads", 0))),
        ("工具条目", str(meta.get("tools", 0))),
    ], columns=2))

    # ② 导入预览：会发生什么
    lay.addWidget(_section_title("导入预览"))
    preview_label = QLabel("正在生成预览…")
    preview_label.setWordWrap(True)
    lay.addWidget(preview_label)

    #: 覆盖代价：从预览句里**拆出来**独立一行（原先拼成一坨长文本，读着费劲）。
    overwrite_cost = QLabel(_OVERWRITE_COST)
    overwrite_cost.setObjectName("OverwriteCost")
    overwrite_cost.setWordWrap(True)
    overwrite_cost.setStyleSheet(
        f"color: {tokens.PALETTE['text_secondary']};"
        f" font-size: {tokens.FONT_SIZE['caption']}px;")
    overwrite_cost.hide()
    lay.addWidget(overwrite_cost)

    # ③ 坏条目：哪些将被跳过（无坏条目时整块隐藏）
    bad_section = QWidget()
    bad_section.setObjectName("BadSection")
    bad_lay = QVBoxLayout(bad_section)
    bad_lay.setContentsMargins(0, 0, 0, 0)
    bad_lay.setSpacing(6)
    bad_title = QLabel("")
    bad_title.setObjectName("BadTitle")
    bad_title.setWordWrap(True)
    bad_title.setStyleSheet(
        f"color: {tokens.PALETTE['text_secondary']};"
        f" font-size: {tokens.FONT_SIZE['caption']}px; font-weight: 600;")
    bad_lay.addWidget(bad_title)
    #: ⚠️ 容器样式表**必须带选择器**（本项目硬约定）：裸声明会下发到后代。
    #: 内层那个 `> QWidget > QWidget` 是 QScrollArea 的 viewport，不写它会留白底。
    bad_scroll = QScrollArea()
    bad_scroll.setObjectName("BadScroll")
    bad_scroll.setWidgetResizable(True)
    bad_scroll.setMaximumHeight(_BAD_LIST_MAX_HEIGHT)
    bad_scroll.setFrameShape(QFrame.Shape.NoFrame)
    bad_scroll.setStyleSheet(
        "QScrollArea#BadScroll, QScrollArea#BadScroll > QWidget > QWidget"
        " { background: transparent; border: none; }")
    bad_label = QLabel("")
    bad_label.setObjectName("BadLabel")
    bad_label.setWordWrap(True)
    bad_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    bad_scroll.setWidget(bad_label)
    bad_lay.addWidget(bad_scroll)
    bad_section.hide()
    lay.addWidget(bad_section)

    merge_radio = QRadioButton("合并：已存在的条目跳过，只导入新条目（推荐）")
    overwrite_radio = QRadioButton("覆盖：已存在的条目整条替换为文件内容")
    merge_radio.setChecked(True)
    group = QButtonGroup(dialog)
    group.addButton(merge_radio)
    group.addButton(overwrite_radio)
    lay.addWidget(merge_radio)
    lay.addWidget(overwrite_radio)

    def _refresh_preview() -> None:
        mode = "merge" if merge_radio.isChecked() else "overwrite"
        # 调用方/单测靠这个属性取回选择，不依赖控件私有名。
        dialog.setProperty("import_mode", mode)
        overwrite_cost.setVisible(mode == "overwrite")
        try:
            summary = services.knowledge.payload_import(data, mode=mode, dry_run=True)
        except Exception as exc:  # noqa: BLE001 —— 预览失败要显示成人话
            preview_label.setText(f"预览失败：{exc}")
            bad_section.hide()
            dialog.adjustSize()
            return
        if mode == "merge":
            preview_label.setText(
                f"将新导入载荷 {summary['payloads_written']} 条、"
                f"工具 {summary['tools_written']} 个；"
                f"已存在跳过 {summary['payloads_skipped'] + summary['tools_skipped']} 条。")
        else:
            preview_label.setText(
                f"将写入载荷 {summary['payloads_written']} 条、"
                f"工具 {summary['tools_written']} 个（已存在的整条替换）。")
        bad_total = summary["bad_payloads"] + summary["bad_tools"]
        lines = _bad_item_lines(summary.get("bad_items") or [])
        if bad_total and lines:
            bad_title.setText(f"坏条目（{bad_total} 条将跳过，不影响其他条目导入）")
            bad_label.setText("\n".join(lines))
            bad_section.show()
        else:
            bad_section.hide()
        # ⚠️ 每次刷新都调：切到「覆盖」时文字更长，只在首轮调会再被裁。
        dialog.adjustSize()

    merge_radio.toggled.connect(lambda _: _refresh_preview())
    _refresh_preview()

    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.button(QDialogButtonBox.StandardButton.Ok).setText("导入")
    buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    lay.addWidget(buttons)

    return dialog


def import_payload_dialog(parent: QWidget | None) -> dict | None:
    """「导入 JSON」弹窗：选文件 → 解析 → 预览（dry_run）→ 选合并/覆盖 → 返回。

    返回 {"data": bytes, "mode": str}；取消 / 文件不合法返回 None（调用方不动）。
    预览走核心的 dry_run（只数不写）：合并模式下"已存在会被跳过"的条数要
    在导入前就让人看见 —— 重复导入不产生重复条目（G-4 口径），这行数字就是证据。

    ⚠️ 弹窗本体拆在 `_build_import_preview_dialog`（不碰 QFileDialog）→ 单测可直构。
    """
    from PyQt6.QtWidgets import QFileDialog

    path, _ = QFileDialog.getOpenFileName(
        parent, "选择导入 JSON", "", "JSON 文件 (*.json);;所有文件 (*)")
    if not path:
        return None
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as exc:
        ConfirmDialog("导入 JSON", f"文件读不出来：{exc}", danger=True, parent=parent).exec()
        return None
    if len(data) > _MAX_IMPORT_BYTES:
        ConfirmDialog("导入 JSON",
                      f"文件超过上限（{_MAX_IMPORT_BYTES >> 20} MB）：先拆分再导入。",
                      danger=True, parent=parent).exec()
        return None

    import json as _json
    try:
        parsed = _json.loads(data)
        raw_meta = parsed.get("meta") or {}
        meta = {
            "source": str(raw_meta.get("source", "")),
            "license": str(raw_meta.get("license", "")),
            "payloads": len(parsed.get("payloads", []) or []),
            "tools": len(parsed.get("tools", []) or []),
        }
    except ValueError:
        ConfirmDialog("导入 JSON", "不是合法的 JSON 文件。", danger=True, parent=parent).exec()
        return None
    if meta["payloads"] == 0 and meta["tools"] == 0:
        ConfirmDialog("导入 JSON", "文件里没有 payloads / tools 条目，没什么可导入的。",
                      danger=True, parent=parent).exec()
        return None

    dialog = _build_import_preview_dialog(parent, data, meta)
    if not dialog.exec():
        return None
    return {"data": data, "mode": str(dialog.property("import_mode") or "merge")}


def show_import_report(
    parent: QWidget | None,
    written: int, skipped: int, bad_items: list[dict],
) -> None:
    """⑧ 导入完成且有坏条目时的汇报弹窗（警示色、点名；模块级=验收可替换）。

    口径：坏条目是"跳过"不是"失败"——好条目已经正常进库，别让汇报吓到人；
    也不冒充全成功（坏条目一条就是一条，点名+原因，绝不汇总成一句含糊话）。

    ⚠️ 用 **InfoDialog（单按钮「知道了」）** 而不是 ConfirmDialog —— 这是**汇报**、
    不是要人做选择，别摆一个「取消」让人犹豫。函数名与验收缝不变。
    """
    desc = "\n".join(_bad_item_lines(bad_items))
    # 真的写入了新条目 → 补一句"后台会自动建索引"（与提示条同一句，见 IMPORT_INDEX_NOTE）。
    if written > 0:
        desc = f"{desc}\n\n{IMPORT_INDEX_NOTE}" if desc else IMPORT_INDEX_NOTE
    InfoDialog(
        "导入完成（部分条目被跳过）",
        [("新写入", f"{written} 条"),
         ("跳过已存在", f"{skipped} 条"),
         ("坏条目跳过", f"{len(bad_items)} 条")],
        description=desc,
        description_tone="warning",
        close_text="知道了",
        parent=parent,
    ).exec()


# ---------------------------------------------------------------------------
# 向量批批次⑤（2026-10-03）：索引管理的弹窗
# 同样全部做成模块级函数 —— 模态框在离屏 E2E 里点不掉，验收脚本替换模块属性
# 即可接管（调用方必须写 `dialogs.xxx(...)`，不能 from-import）。
# ---------------------------------------------------------------------------


def pick_model_dir(parent: QWidget | None) -> str | None:
    """选一个「模型文件所在目录」（离线手动放置的源目录）。取消返回 None。"""
    from PyQt6.QtWidgets import QFileDialog

    path = QFileDialog.getExistingDirectory(parent, "选择模型文件所在目录")
    return path or None


def confirm_rebuild(parent: QWidget | None, *, fresh: bool) -> bool:
    """重建索引的二次确认。

    ⚠️ 文案写清**后果**：普通重建只补没算完的；强制重建会把已算好的向量
    **全部作废**再重算（换模型才需要）—— 两者代价差一个数量级，必须让人看清。
    """
    if fresh:
        message = (
            "确定执行「强制重建」吗？\n\n"
            "这会把知识库已算好的全部向量作废，按当前本机模型从头重算一遍"
            "（换模型后才需要这么做）。重算期间语义检索不可用，"
            "关键词检索与 AI 引用出处照常。"
        )
    else:
        message = (
            "确定重建索引吗？\n\n"
            "只会补算「还没算完 / 失败」的文档，已算好的不动。"
            "进度见「索引健康度」面板。"
        )
    return bool(ConfirmDialog(
        "重建索引", message,
        confirm_text="强制重建" if fresh else "开始重建",
        danger=fresh, parent=parent,
    ).exec())


def confirm_model_download(parent: QWidget | None, st: dict) -> bool:
    """进知识库模块时的「下载语义模型」告知弹窗（2026-10-04 改自动为手动）。

    把四件事一次说清：**下载什么 / 从哪下、放哪（具体到路径） / 干什么用 /
    要不要联网** —— 使用者点了【开始下载】才真的出网（启动路径绝不自动下载，
    所有者裁定；同日二次裁定：不在启动时弹，进知识库模块且没模型才弹；
    同日三次补充：来源写具体网址、位置写具体绝对路径，事实由 AI 状态报上来，
    旧核心没这些字段时退回模糊说法，不显示空白）。
    返回 True = 用户同意开始下载。

    ⚠️ 只在"本机确实没有可用模型"（model_state=missing）时调用 ——
    "没模型"是合法状态，弹窗说清代价（语义检索暂不可用、关键词照常），
    不装"软件坏了"。

    2026-10-04 红框截图诊断后的排布修订（所有者逐条确认）：
        - 事实卡样式表**带选择器**：裸声明会漏到卡内每个标签上（实测 11 个
          多余方框，看着像能点的输入框）；
        - 标签列宽由写死 36 改为**按最长标签实测**（以后加更长的标签也不会挤）；
        - 「联网」前加一条分组线：上半是"这个模型是什么"、下半是"要付什么代价"；
        - 关键代价（体积 / 唯一一次出网）加重，扫读时先看到；
        - 值列统一可选中复制（原先只有网址与路径能选）。
    """
    repo_url = str(st.get("model_repo_url") or "").strip()
    model_dir = str(st.get("model_dir") or "").strip()

    dialog = ModalDialog("下载语义模型", width=480, parent=parent,
                         submit_text="开始下载", cancel_text="暂不下载")

    intro = QLabel("SagePT 需要下载一个语义模型，才能提供「按意思搜索」和「AI 回答带出处」。")
    intro.setWordWrap(True)
    intro.setStyleSheet(
        f"color: {tokens.PALETTE['text_primary']}; font-size: {tokens.FONT_SIZE['body']}px;")
    dialog.add(intro)

    #: 事实块：标签列对齐 + 值列换行（逐行好扫读）。
    #: ⚠️ 样式表**必须带选择器**（`QWidget#ModelFactCard`）。Qt 里没有选择器的
    #: 样式表会下发到该控件**及其全部后代** —— 早先这里是裸声明，卡内 5 个标签
    #: + 6 个值各自被画上一个 bg_app + 边框 + 圆角的方框，看着像能点的输入框
    #: （2026-10-04 红框截图诊断实测，已修）。
    card = QWidget()
    card.setObjectName("ModelFactCard")
    card.setStyleSheet(
        f"QWidget#ModelFactCard {{"
        f" background: {tokens.PALETTE['bg_app']};"
        f" border: 1px solid {tokens.PALETTE['border']};"
        f" border-radius: {tokens.RADIUS['md']}px; }}"
    )
    card_lay = QVBoxLayout(card)
    card_lay.setContentsMargins(14, 12, 14, 12)
    card_lay.setSpacing(10)

    def _value(text: str) -> QLabel:
        """值列：可选中复制（网址 / 路径 / 体积都可能被抄走）。"""
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lbl.setStyleSheet(
            f"color: {tokens.PALETTE['text_primary']}; font-size: {tokens.FONT_SIZE['body']}px;")
        return lbl

    def _em(text: str) -> str:
        """加重关键串 —— 让"多大 / 会不会联网"先被看到。"""
        return f'<span style="font-weight:600">{text}</span>'

    #: 行先收集、最后统一建：标签列宽要按**最长标签**实测，不能写死。
    #: `None` = 一条分组线。
    rows: list[tuple[str, list[QLabel]] | None] = []

    def _row(label: str, *values: QLabel) -> None:
        rows.append((label, list(values)))

    def _group_line() -> None:
        rows.append(None)

    _row("模型", _value(f"BAAI/bge-m3 压缩版（INT8），约 {_em('587MB')}"))
    if repo_url:
        _row("来源", _value(repo_url))
    else:  # 旧核心没带这个字段 → 退回模糊说法（不显示空白）
        _row("来源", _value("公开模型仓库（HuggingFace）"))
    _row("用途", _value("知识库语义检索、报告引用知识库原文"))
    if model_dir:
        #: 位置收短之后必须说清"相对谁" —— 否则 `/models/…` 看着像从根目录起的
        #: 绝对路径（其实不是）。这句话同时保留原承诺：不写出数据目录。
        note = QLabel("相对 SagePT 数据目录；模型不会写到数据目录外面")
        note.setWordWrap(True)
        note.setStyleSheet(
            f"color: {tokens.PALETTE['text_tertiary']};"
            f" font-size: {tokens.FONT_SIZE['caption']}px;")
        _row("位置", _value(_dir_display(model_dir)), note)
    else:  # 同上：退回模糊说法
        _row("位置", _value("SagePT 数据目录的 models 子目录（不写出项目文件夹）"))
    _group_line()
    _row("联网", _value(f"这是软件{_em('唯一一次')}主动请求下载；本次下载会记入出网账本，"
                        "完成后永不再自动出网"))

    #: 标签列宽 = 最宽标签实测 + 4 点余量。用 12px（caption）量 —— 标签字号
    #: 由样式表给定，`card.fontMetrics()` 拿不到，所以显式建一个同字号的字体。
    _tag_font = QFont(card.font())
    _tag_font.setPixelSize(tokens.FONT_SIZE["caption"])
    _fm = QFontMetrics(_tag_font)
    tag_w = max(_fm.horizontalAdvance(item[0]) for item in rows if item is not None) + 4

    for item in rows:
        if item is None:
            rule = QFrame()
            rule.setFixedHeight(1)
            rule.setStyleSheet(f"background: {tokens.PALETTE['border']}; border: none;")
            card_lay.addWidget(rule)
            continue
        label, values = item
        row = QHBoxLayout()
        row.setSpacing(12)
        tag = QLabel(label)
        tag.setFixedWidth(tag_w)
        tag.setStyleSheet(
            f"color: {tokens.PALETTE['text_secondary']};"
            f" font-size: {tokens.FONT_SIZE['caption']}px; font-weight: 500;")
        row.addWidget(tag, 0, Qt.AlignmentFlag.AlignTop)
        box = QVBoxLayout()
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(2)
        for value in values:
            box.addWidget(value)
        row.addLayout(box, 1)
        card_lay.addLayout(row)

    dialog.add(card)

    footer_note = QLabel(
        "暂不下载也可以正常使用软件 —— 只是语义检索暂不可用，"
        "关键词搜索与 AI 引用出处照常（之后可在本页的「知识库设置」里随时下载）。")
    footer_note.setWordWrap(True)
    footer_note.setStyleSheet(
        f"color: {tokens.PALETTE['text_secondary']};"
        f" font-size: {tokens.FONT_SIZE['body']}px;")
    dialog.add(footer_note)

    return bool(dialog.exec())


def confirm_delete_model(parent: QWidget | None, st: dict) -> bool:
    """「删除模型」的二次确认（破坏性动作，2026-10-04 所有者拍板「能进也能出」）。

    丑话说在前面的三件事：语义退回未启用 / 已算好的向量一并清掉（重算要时间）/
    想再用要重新下载约 587MB。返回 True = 用户确认删除。
    """
    docs = int(st.get("registered_docs") or 0)
    chunks = int(st.get("registered_chunks") or 0)
    index_note = (f"已算好的向量索引（{docs} 篇 / {chunks} 片）会一并清掉，"
                  "以后重新下载模型后要重算（42 篇约半分钟，全量资料约 17 分钟）。"
                  if docs else "已算好的向量索引会一并清掉，重新下载模型后要重算。")
    message = (
        "确定删除本机的语义模型吗？\n\n"
        f"· 语义检索会退回「未启用」（关键词搜索与 AI 引用出处照常）\n"
        f"· {index_note}\n"
        "· 想再用的话，要重新下载约 587MB（下载账本里留痕）\n\n"
        "此操作会同时删除模型文件与向量库内容，确认后立即执行。"
    )
    return bool(ConfirmDialog(
        "删除语义模型", message,
        confirm_text="删除", danger=True, parent=parent,
    ).exec())


def show_notice(parent: QWidget | None, title: str, message: str, *,
                danger: bool = False) -> None:
    """通用结果告知（重建 / 对账 / 放置模型的回执、模型不可用说明）。

    用 InfoDialog（只有一个「关闭」）—— 告知不是选择，别摆一个"取消"让人犹豫。
    """
    InfoDialog(title, [], description=message,
               description_tone="danger" if danger else "info",
               parent=parent).exec()


def confirm_publish_to_platform(parent: QWidget | None, preview: dict) -> bool:
    """发布到平台前展示脱敏预览并要求明确确认（不自动摘要、不自动发布）。"""
    redacted = preview.get("redacted_fields") or []
    content = str(preview.get("sanitized_content") or "")
    if len(content) > 1600:
        content = content[:1600] + "\n…（预览截断）"
    detail = (
        f"标题：{preview.get('sanitized_title', '')}\n"
        f"已移除/脱敏字段：{', '.join(redacted) if redacted else '无'}\n\n"
        f"脱敏后正文预览：\n{content}\n\n"
        "确认后核心会创建一个独立平台草稿并发布为新版本；"
        "原项目文档保持不变，其他项目看不到项目原文件或元数据。"
    )
    return bool(ConfirmDialog("发布为平台共享知识（预览确认）", detail,
                              confirm_text="确认发布", parent=parent).exec())
