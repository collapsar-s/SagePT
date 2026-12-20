"""系统设置 · 数据管理视图。

管理 SagePT 自身的数据（§41）：**三库一目录** ——
业务库 / 审计链 / 向量库 / 文件目录。四者职责不同、一致性边界不同，
因此这里把它们分开呈现，而不是笼统给一个"数据库"。
"""

from __future__ import annotations

import shutil
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QButtonGroup,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QRadioButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ...widgets.badge import StatusBadge
from ...widgets.banner import Banner
from ...widgets.base import IconBox, stretch_spacer
from ...widgets.button import DangerButton, PrimaryButton, SecondaryButton
from ...widgets.empty_state import EmptyState
from ...components.card import Card
from ...components.dialog import ConfirmDialog, InfoDialog, ModalDialog
from ...components.descriptions import Descriptions
from ...components.exporter import open_directory
from ...components.forms import SettingRow
from ...widgets.meter import Meter
from ...components.page import ScrollPane
from ....core import config
from ....infrastructure.providers import backend as backend_state
from ....infrastructure.providers.specs import settings as settings_spec
from ....infrastructure.rpc import mapping
from ....services import services
from ....services.workspace import WorkspaceController
from ...theme import tokens

#: 「量不到」的显示值 —— 全平台口径：**查不到显示「—」，不显示 0**。
#: （"量不到"与"真的是 0 字节"是两回事，核心用 `measurable` 区分。）
NOT_MEASURED = "—"


def _format_size(n: int) -> str:
    """字节 → 人话。**十进制**（1 KB = 1000 B）。

    口径与 `app/ui/pages/knowledge/settings_view.py` 一致 —— 那里有注释说明
    为什么不用 MiB（文案里的数字是按十进制写的）。
    整数值不拖小数点（`2 GB` 而不是 `2.0 GB`），带小数的留一位（`17.5 MB`）。
    """
    n = max(0, int(n))
    for unit, step in (("GB", 1_000_000_000), ("MB", 1_000_000), ("KB", 1_000)):
        if n >= step:
            value = n / step
            if value == int(value):
                return f"{value:.0f} {unit}"
            return f"{value:.1f} {unit}"
    return f"{n} B"


# ---------------------------------------------------------------- 验收缝
# 恢复 / 删除的二次确认与结果告知都是**模块级函数** —— 端到端按知识库弹窗的
# 同一条先例在这里打桩替换（类方法打桩会连实例一起换，模块属性最干净）。


def _confirm_backup_restore(parent: QWidget | None, name: str) -> bool:
    """恢复的二次确认（破坏性动作）：覆盖后果 / 自动后悔药 / 要重启，三句都说全。"""
    return bool(ConfirmDialog(
        "从备份恢复",
        f"确定恢复「{name}」吗？\n\n"
        "· 当前**全部业务数据与审计记录**会被备份内容覆盖\n"
        "· 恢复前会自动把当前数据先备份一份（后悔药）\n"
        "· 恢复完成后需要**重启应用**才生效\n",
        confirm_text="恢复", danger=True, parent=parent,
    ).exec())


def _confirm_backup_delete(parent: QWidget | None, name: str) -> bool:
    """删除备份的二次确认：备份删了没有别处能找回来。"""
    return bool(ConfirmDialog(
        "删除备份",
        f"确定删除备份「{name}」吗？\n删除后无法找回（它只存在本机 backups/ 目录）。",
        confirm_text="删除", danger=True, parent=parent,
    ).exec())


def _confirm_clear_cache(parent: QWidget | None) -> bool:
    """清理缓存的二次确认（★ 2026-10-25 接真）。删什么、不删什么，写清。"""
    return bool(ConfirmDialog(
        "清理缓存与临时文件",
        "删除以下**可再生**的内容：\n"
        "· 图标缓存（.cache/qss —— 用时会自动重建）\n"
        "· 临时目录（tmp/ —— 扫描中间产物）\n\n"
        "不触碰业务数据、审计链与备份。建议在无任务运行时执行。",
        confirm_text="清理", danger=True, parent=parent,
    ).exec())


def _confirm_reset_business(parent: QWidget | None) -> bool:
    """「恢复出厂」的二次确认 —— 全平台最重的破坏性动作，范围一个字都不许含糊。"""
    return bool(ConfirmDialog(
        "恢复出厂",
        "将把本工具**恢复为全新状态**（不可撤销）：\n"
        "· 清空：项目 / 资产 / 漏洞 / 任务，以及工作流 / 技能 / POC /\n"
        "  智能体 / AI 会话历史 / 知识库（文档与向量）/ 配置与 API 密钥；\n"
        "· 保留：审计链（合规留痕，永远不清）、备份文件、模型缓存；\n"
        "· 报告 / 证据 / 上传文档等磁盘文件**保留不动** —— 备份包不含它们，\n"
        "  留在原位才能保证「恢复出厂 → 从备份恢复」后数据完整回来。\n\n"
        "建议先在上方点一次「立即备份」—— 这是唯一的后悔药。",
        confirm_text="恢复出厂", danger=True, parent=parent,
    ).exec())


def clear_runtime_caches(dirs: list[Path] | None = None) -> tuple[int, int, list[str]]:
    """清理可再生的缓存目录，返回 `(删掉的文件数, 释放字节数, 失败明细)`。

    ⚠️ 目标**刻意收窄为两处**（★ 2026-10-25 接真时的范围裁定）：
      · `.cache/qss/` —— 图标 PNG 缓存，丢了会自动重建；
      · `tmp/`        —— 扫描中间产物。
    .cache/ 下**不是**什么都可删：`bin/` 是核心程序本体（删了应用起不来）、
    `logs/` 是核心的控制台日志（归日志页管）、`ui_snapshot/` 是界面基线
    （删了要重录）—— 清理越权碰它们就是事故，所以只点名这两处。

    目录不存在按"没有可清的"算（不算失败）；单个条目删不掉（权限 / 占用）
    → 进失败明细，其余照删 —— 尽力而为 + 如实回报。
    ⚠️ 测试（audit_ui / 单测）传 `dirs` 覆盖目标，**绝不**碰真实缓存。
    """
    if dirs is None:
        dirs = [config.QSS_ASSET_DIR, config.ROOT_DIR / "tmp"]
    files = 0
    freed = 0
    errors: list[str] = []
    for root in dirs:
        if not root.exists():
            continue
        for entry in sorted(root.iterdir()):
            try:
                if entry.is_dir() and not entry.is_symlink():
                    count = sum(1 for f in entry.rglob("*") if f.is_file())
                    size = sum(f.stat().st_size for f in entry.rglob("*") if f.is_file())
                    shutil.rmtree(entry)
                else:
                    size = entry.stat().st_size
                    count = 1
                    entry.unlink()
                files += count
                freed += size
            except OSError as exc:
                errors.append(f"{entry.name}：{exc}")
    return files, freed, errors


def _show_backup_notice(parent: QWidget | None, title: str, message: str,
                        *, danger: bool = False) -> None:
    """备份 / 恢复的结果告知（成功与失败都是"读完即走"的告知，不是选择）。"""
    InfoDialog(title, [], description=message,
               description_tone="danger" if danger else "info",
               parent=parent).exec()


def _ask_pick_backup(parent: QWidget | None, items: list[dict]) -> str:
    """多份备份时选一份（单份时调用方直接跳过本缝）。返回文件名；取消返回空串。"""
    dlg = ModalDialog("从备份恢复", width=500, parent=parent,
                      submit_text="下一步", cancel_text="取消")
    group = QButtonGroup(dlg)
    group.setExclusive(True)
    radios: list[QRadioButton] = []
    for it in items:
        text = (f"{it['name']}   ·   {mapping.format_time(str(it.get('created_at') or ''))}"
                f"   ·   {_format_size(int(it.get('bytes') or 0))}")
        radio = QRadioButton(text)
        if not radios:
            radio.setChecked(True)
        group.addButton(radio)
        radios.append(radio)
        dlg.add(radio)
    if dlg.exec() != ModalDialog.DialogCode.Accepted:
        return ""
    checked = group.checkedButton()
    if checked is None:
        return ""
    return items[radios.index(checked)]["name"]


class DataManagementView(ScrollPane):
    """数据管理。"""

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(margins=(0, 0, 0, 0), parent=parent)
        self.window_ref = window
        self._build()

    # -----------------------------------------------------------------
    def _build(self) -> None:
        self.add(Banner(
            "SagePT 采用 **三库一目录**：业务库、审计链、向量库、文件目录各司其职。"
            "审计链与业务库**物理隔离** —— 业务数据的写入与回滚不会影响审计留痕。",
            tone_name="info",
            icon="database",
        ))
        self.add(self._resources_card())
        self.add(self._backup_card())
        self.add(self._retention_card())
        self.add(self._danger_card())

    # -----------------------------------------------------------------
    def _resources_card(self) -> Card:
        card = Card(
            title="三库一目录", icon="database",
            icon_color=tokens.PALETTE["primary"],
            subtitle="各存储的实测占用与职责边界",
            spacing=16,
        )

        # 核心没连上 → **整卡**换「核心未连接」（话术只走 `empty_state_notice()`，
        # 它是全仓唯一出处）；连上 → 四块实测卡片。
        # ⚠️ 判据是"核心连没连"，不是"列表空不空" —— 用空列表兜会把
        #    "核心没起"显示成"功能没做"，把人往错的方向指。
        self._res_notice = EmptyState(icon="database")
        self._res_holder = QWidget()
        self._res_grid = QGridLayout(self._res_holder)
        self._res_grid.setContentsMargins(0, 0, 0, 0)
        self._res_grid.setHorizontalSpacing(16)
        self._res_grid.setVerticalSpacing(16)
        self._res_stack = QStackedWidget()
        self._res_stack.addWidget(self._res_notice)
        self._res_stack.addWidget(self._res_holder)
        card.add(self._res_stack)

        # ⚠️ 「配额」是**产品定义的上限策略**，不是量出来的 —— 必须说清楚，
        #    否则它看起来和旁边的实测占用一样真（那正是 2026-10-12 撤掉
        #    那批写死假数据的同一个坑：数字看起来像测出来的）。
        card.add(Banner(
            "占用为**核心实测**（走一遍数据目录）；「配额」是**产品定义的上限策略**，"
            "不是实测值，现状也不做超限告警。",
            tone_name="neutral", icon="info", slim=True,
        ))

        # 构造期先渲染一次（此刻核心没连上就是「核心未连接」）——
        # 别等 on_enter 才填，否则刚建出来的一瞬间是空白。
        self._render_resources()
        return card

    def _render_resources(self) -> None:
        """重取四块并重绘。**核心没连上 → 「核心未连接」整卡空态。**"""
        if not backend_state.BACKEND_READY:
            title, desc = backend_state.empty_state_notice()
            self._res_notice.set_text(title, desc)
            self._res_stack.setCurrentIndex(0)
            return

        rows = services.setting.data_resources()
        if not rows:
            # 核心连上了却一行都没有 = **这一路取不到数**（典型成因：跑着的是**旧核心**
            # 进程，`GetStorageUsage` 在它上面根本不存在 → unknown method）。
            # ⚠️ 这里**不能**走 `empty_state_notice()` —— 那个在"已连接"分支会给
            #    「功能未完成开发」，而**这功能已经做了**，那是"说过期话"（本项目复发型缺陷）。
            #    取「核心未连接」那一组常量：处置动作一样（重启核心），
            #    真正的原因由侧栏的构建指纹提示点明（`core_process.stale_core_note`）。
            self._res_notice.set_text(
                backend_state.CORE_OFFLINE_TITLE, backend_state.CORE_OFFLINE_DESC)
            self._res_stack.setCurrentIndex(0)
            return

        while self._res_grid.count():
            item = self._res_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                # ⚠️ **必须 setParent(None) 再 deleteLater()**：只调 deleteLater 的话，
                #    控件要等事件循环处理 DeferredDelete 才真消失 —— 在那之前
                #    `findChildren(QLabel)` 会把**新旧两套文本都捞出来**，
                #    断言看到的是"渲染了两遍"（2026-10-13 实测踩到）。
                #    setParent(None) 立刻脱离父级，findChildren 当场就看不到它了。
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        for index, row in enumerate(rows):
            self._res_grid.addWidget(self._resource_tile(row), index // 2, index % 2)
        self._res_grid.setColumnStretch(0, 1)
        self._res_grid.setColumnStretch(1, 1)
        self._res_stack.setCurrentIndex(1)

    def _resource_tile(self, row: dict) -> QWidget:
        """一块存储 = **核心实测**（占用 / 可用性 / 量的是哪里）+ **产品定义**。

        ⚠️ 三个"空"要分清（本项目最容易混的一处）：
          · `measurable=False` → 大小显示「—」：**量不到**（读不了），不是 0；
          · `measurable=True, bytes=0` → 显示 `0 B`：**真的是空的**（目录还没建）；
          · `healthy=False` → 红标「异常」+ 把核心给的人话原因显示出来
            （只给红标不给人话，使用者不知道该怎么办）。
        """
        fg, bg = tokens.tone(row.get("tone", "primary"))
        measurable = bool(row.get("measurable"))
        healthy = bool(row.get("healthy"))
        quota_bytes = int(row.get("quota_bytes") or 0)

        box = QWidget()
        box.setObjectName("CapabilityCard")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(14, 12, 14, 14)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(9)
        head.addWidget(
            IconBox(row["icon"], fg, bg, size=28, icon_size=15,
                    radius=tokens.RADIUS["lg"]),
            0, Qt.AlignmentFlag.AlignVCenter,
        )
        name_box = QVBoxLayout()
        name_box.setContentsMargins(0, 0, 0, 0)
        name_box.setSpacing(1)
        name = QLabel(row["name"])
        name.setObjectName("CapabilityTitle")
        name_box.addWidget(name)
        # 技术形态 · 量的是哪里。路径来自**核心实测**（不是界面拼的）；
        # 核心没给路径时**整段不显示**，不留一个孤零零的分隔符。
        meta = row["tech"]
        if row.get("path"):
            meta = f"{meta}   ·   {row['path']}"
        tech = QLabel(meta)
        tech.setObjectName("AgentItemMeta")
        name_box.addWidget(tech)
        head.addLayout(name_box, 1)
        # ⚠️ 徽章按**核心实测的可用性**上色。此前这里恒传 `success`（永远绿），
        #    是"零假数据"的另一个破口。
        head.addWidget(
            StatusBadge("正常" if healthy else "异常",
                        tone_name="success" if healthy else "danger"),
            0, Qt.AlignmentFlag.AlignVCenter,
        )
        lay.addLayout(head)

        size_row = QHBoxLayout()
        size_row.setContentsMargins(0, 0, 0, 0)
        size_row.setSpacing(8)
        size = QLabel(_format_size(row["bytes"]) if measurable else NOT_MEASURED)
        size.setObjectName("DescValue")
        size_row.addWidget(size)
        size_row.addWidget(stretch_spacer())
        if quota_bytes > 0:
            quota = QLabel(f"配额 {_format_size(quota_bytes)}")
            quota.setObjectName("AgentItemMeta")
            size_row.addWidget(quota)
        lay.addLayout(size_row)

        # 比例条：**只有"量得到 + 有上限"才画**。
        # 量不到时画一根 0% 的条 = 编一个"占用很小"出来，比不画糟。
        if measurable and quota_bytes > 0:
            lay.addWidget(Meter(row["bytes"] * 100.0 / quota_bytes, max_value=100,
                                tone_name=row.get("tone", "primary"), height=6))

        note = QLabel(row["note"])
        note.setObjectName("CapabilityItem")
        note.setWordWrap(True)
        lay.addWidget(note)

        if not healthy and row.get("unhealthy_reason"):
            reason = QLabel("⚠️ " + row["unhealthy_reason"])
            reason.setObjectName("SettingDesc")
            reason.setWordWrap(True)
            lay.addWidget(reason)
        return box

    def _backup_card(self) -> Card:
        card = Card(
            title="备份与恢复", icon="package",
            icon_color=tokens.PALETTE["primary"],
            # 含什么不含什么写在这里（产品口径唯一出处 = specs）——
            # 不让"备份"看起来比实际覆盖面大（2026-10-13「画饼」教训的反面：
            # 现在功能真的在，但覆盖边界一样要如实）。
            subtitle="手动备份本机数据 —— " + settings_spec.BACKUP_CONTENT_NOTE,
            spacing=14,
        )
        assert card.header is not None
        self._backup_btn = PrimaryButton("立即备份", icon="download")
        self._backup_btn.clicked.connect(self._on_backup_now)
        card.header.add_extra(self._backup_btn)
        pick_btn = SecondaryButton("从备份恢复", icon="refresh")
        pick_btn.clicked.connect(self._on_restore_pick)
        card.header.add_extra(pick_btn)
        # ★ 2026-10-25 二批：备份生成后一键到达存储位置（与报告导出「打开所在
        #   文件夹」同一诉求；目录级入口，行内另有同款小按钮）。
        loc_btn = SecondaryButton("打开所在文件夹", icon="folder")
        loc_btn.clicked.connect(self._open_backup_dir)
        card.header.add_extra(loc_btn)

        # 核心没连上 → 整卡「核心未连接」（与三库一目录同一判据：判"连没连"，
        # 不判"有没有备份"——用空列表兜会把"核心没起"显示成"没备份过"）。
        self._backup_notice = EmptyState(icon="package")
        self._backup_holder = QWidget()
        self._backup_lay = QVBoxLayout(self._backup_holder)
        self._backup_lay.setContentsMargins(0, 0, 0, 0)
        self._backup_lay.setSpacing(10)
        self._backup_stack = QStackedWidget()
        self._backup_stack.addWidget(self._backup_notice)
        self._backup_stack.addWidget(self._backup_holder)
        card.add(self._backup_stack)

        # 构造期先渲染一次（离线就是「核心未连接」），连上后 on_enter 重量。
        self._render_backup()
        return card

    def _render_backup(self) -> None:
        """重取备份目录实况并重绘（备份是会变的：每次进页签重取）。"""
        if not backend_state.BACKEND_READY:
            title, desc = backend_state.empty_state_notice()
            self._backup_notice.set_text(title, desc)
            self._backup_stack.setCurrentIndex(0)
            return
        info = services.setting.backup_info()
        if not info:
            self._backup_notice.set_text(
                backend_state.CORE_OFFLINE_TITLE, backend_state.CORE_OFFLINE_DESC)
            self._backup_stack.setCurrentIndex(0)
            return

        while self._backup_lay.count():
            item = self._backup_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

        last_time = mapping.format_time(str(info.get("last_time") or ""))
        last_size = int(info.get("last_size") or 0)
        self._backup_lay.addWidget(Descriptions([
            ("最近备份", last_time or "—（还没有备份）"),
            ("最近备份大小", f"{_format_size(last_size)}" if last_time else "—"),
            ("备份数量", f"{int(info.get('count') or 0)} 份"
                         f"（保留 {int(info.get('kept') or 0)} 份，超出自动删最旧）"),
            ("备份目录", str(info.get("target") or "backups/")),
        ], columns=2))

        items = list(info.get("items") or [])
        if not items:
            empty = QLabel("还没有备份 —— 点「立即备份」创建第一份。")
            empty.setObjectName("SettingDesc")
            self._backup_lay.addWidget(empty)
        for it in items:
            self._backup_lay.addWidget(self._backup_row(it))
        self._backup_stack.setCurrentIndex(1)

    def _backup_row(self, it: dict) -> QWidget:
        """一行备份 = 文件名 + 时间 + 大小 +【位置】【恢复】【删除】。"""
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        name = str(it.get("name") or "")
        label = QLabel(
            f"{name}   ·   {mapping.format_time(str(it.get('created_at') or ''))}"
            f"   ·   {_format_size(int(it.get('bytes') or 0))}")
        label.setObjectName("AgentItemMeta")
        lay.addWidget(label, 1)
        loc_btn = SecondaryButton("位置", size="sm", icon="folder")
        loc_btn.clicked.connect(lambda _=False: self._open_backup_dir())
        lay.addWidget(loc_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        restore_btn = SecondaryButton("恢复", size="sm")
        restore_btn.clicked.connect(lambda _=False, n=name: self._do_restore(n))
        lay.addWidget(restore_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        del_btn = DangerButton("删除", size="sm")
        del_btn.clicked.connect(lambda _=False, n=name: self._do_delete(n))
        lay.addWidget(del_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    # -----------------------------------------------------------------
    def _open_backup_dir(self) -> None:
        """打开备份所在目录（★ 2026-10-25 二批接真）。

        与「基础设置 → 打开数据目录」走**同一个公共动作**
        （`exporter.open_directory`）：路径实时解析、打不开时如实说 ——
        没备份过时目录还不存在，那句话要指路而不是装成功。
        """
        self._notify(open_directory(
            config.DATA_DIR / "backups",
            label="备份目录",
            missing="打不开备份目录：还没有任何备份（首次「立即备份」时会创建）",
        ))

    # -----------------------------------------------------------------
    def _require_core(self) -> bool:
        """动作前置：核心没连上就如实说，不把动作打到一个必然失败的调用上。"""
        if backend_state.BACKEND_READY:
            return True
        title, desc = backend_state.empty_state_notice()
        self._notify(f"{title} —— {desc}")
        return False

    def _last_error(self) -> str:
        """最近一次取数 / 动作的失败原因（provider 原话，不翻译不吞）。"""
        return str(getattr(services.setting.provider, "last_error", "") or "原因未知")

    def _on_backup_now(self) -> None:
        if not self._require_core():
            return
        self._backup_btn.setEnabled(False)
        try:
            result = services.setting.backup_now()
        finally:
            self._backup_btn.setEnabled(True)
        if result and result.get("name"):
            self._notify(f"备份完成：{result['name']}")
        else:
            self._notify(f"备份失败：{self._last_error()}")
        self._render_backup()

    def _on_restore_pick(self) -> None:
        if not self._require_core():
            return
        info = services.setting.backup_info()
        items = list((info or {}).get("items") or [])
        if not items:
            self._notify("还没有备份 —— 先点「立即备份」创建第一份")
            return
        if len(items) == 1:
            self._do_restore(str(items[0]["name"]))
            return
        name = _ask_pick_backup(self.window_ref, items)
        if name:
            self._do_restore(name)

    def _do_restore(self, name: str) -> None:
        if not _confirm_backup_restore(self.window_ref, name):
            return
        result = services.setting.restore_backup(name)
        if result and result.get("staged"):
            msg = str(result.get("message") or "已暂存，重启应用后生效。")
            pre = str(result.get("pre_backup") or "")
            if pre:
                msg += f"\n\n恢复前已自动备份当前数据为 {pre}（它也被保留在备份列表里）。"
            _show_backup_notice(self.window_ref, "从备份恢复", msg)
        else:
            _show_backup_notice(self.window_ref, "从备份恢复",
                                f"恢复没有执行：{self._last_error()}", danger=True)
        self._render_backup()

    def _do_delete(self, name: str) -> None:
        if not _confirm_backup_delete(self.window_ref, name):
            return
        if services.setting.delete_backup(name):
            self._notify(f"已删除备份：{name}")
        else:
            self._notify(f"删除失败：{self._last_error()}")
        self._render_backup()

    def _retention_card(self) -> Card:
        """数据保留策略 —— ★ 2026-10-25「定时维护」批改为**指路 + 如实划界**。

        自动定时备份与临时产物清理已建成（开关在「基础设置 → 自动维护」，
        每轮现读、下一轮生效）；任务历史 / 证据 / 报告的保留时长仍未建设。
        文案唯一出处 = `specs/settings.py::RETENTION_GROUPS`（本卡按它渲染）。
        """
        groups = services.setting.retention_groups()
        first = groups[0] if groups else {}
        card = Card(
            title=str(first.get("title") or "数据保留策略"),
            icon=str(first.get("icon") or "info"),
            icon_color=tokens.PALETTE["primary"],
            subtitle=first.get("subtitle"),
            spacing=18,
        )
        for group in groups:
            notice = group.get("notice")
            if notice:
                card.add(Banner(str(notice), tone_name="neutral", icon="info"))
        return card

    def _danger_card(self) -> Card:
        card = Card(
            title="危险操作", icon="alert-triangle",
            icon_color=tokens.PALETTE["danger"],
            # ⚠️ 自动定时备份已建成（2026-10-25 定时维护批，开关在基础设置），
            #    "当前没有自动备份"是过期话；但自动备份是每天一份，
            #    动手前手动点一次拿到的才是**当刻**的最新备份 —— 这句仍要保留。
            subtitle="这些操作不可撤销。执行前建议先在上方点一次「立即备份」—— "
                     "自动备份每天一份，动手前手动点一次才是当刻的最新",
            spacing=16,
        )

        # ★ 2026-10-25 两颗按钮**接真**（此前是点了弹"该功能尚未实现"的死按钮，
        #   挂账「诚实性清尾」文档）。两个动作各自一条路：
        #   清理缓存 = 纯客户端文件操作（不经过核心）；重置业务库 = 核心 RPC
        #   （白名单删表 + 审计链记一笔，范围见 core/server/business_reset.go）。
        rows = (
            ("清理缓存与临时文件",
             "删除图标缓存（.cache/qss）与临时目录（tmp/）中的中间产物，不影响业务数据",
             "清理缓存", "trash", self._on_clear_cache),
            ("恢复出厂（清空全部数据）",
             "清空项目 / 资产 / 漏洞 / 任务，以及工作流 / 技能 / POC / 智能体 / "
             "AI 会话 / 知识库 / 配置与密钥 —— 重启后即是全新工具；审计链与备份保留",
             "恢复出厂", "alert-circle", self._on_reset_business),
        )
        for label, description, text, icon, handler in rows:
            row = QWidget()
            lay = QHBoxLayout(row)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(20)

            text_box = QVBoxLayout()
            text_box.setContentsMargins(0, 0, 0, 0)
            text_box.setSpacing(3)
            name = QLabel(label)
            name.setObjectName("SettingLabel")
            text_box.addWidget(name)
            desc = QLabel(description)
            desc.setObjectName("SettingDesc")
            desc.setWordWrap(True)
            text_box.addWidget(desc)
            lay.addLayout(text_box, 1)

            btn = DangerButton(text, icon=icon)
            btn.clicked.connect(handler)
            lay.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
            card.add(row)

        # 「重建向量索引」曾在这里放一个**死按钮**：点了只说"该功能尚未实现"，
        # 而同一件事在「知识库 → 知识库设置」里是真能用的（二次确认 + 进度条 +
        # 换模型后的「强制重建」）。同一件事两个入口、一真一死 —— 本项目把这类
        # 当事故处理（2026-10-13 所有者裁定收口）。
        # 这里**只留指路、不再放按钮**：死按钮点一次就骗人一次，指路文字不会。
        moved = QLabel("已移至「知识库 → 知识库设置」→「重建索引」")
        moved.setObjectName("SettingDesc")
        card.add(SettingRow(
            "重建向量索引", moved,
            description="重新解析全部文档并重新生成向量；期间检索仍可用旧索引",
        ))

        card.add(Banner(
            "审计链与业务库物理隔离：重置业务库**不会**删除审计记录，"
            "这是合规留痕的硬要求。",
            tone_name="danger",
            icon="shield-check",
        ))
        return card

    # -----------------------------------------------------------------
    def _on_clear_cache(self) -> None:
        """「清理缓存」（★ 2026-10-25 接真）。

        结果**如实说** —— 包括"本来就是干净的"（说"已清理 0 个文件"是
        如实，什么都不说才会让人以为没生效）。
        """
        if not _confirm_clear_cache(self.window_ref):
            return
        files, freed, errors = clear_runtime_caches()
        parts = [f"已清理 {files} 个文件（{_format_size(freed)}）"]
        if errors:
            head = "；".join(errors[:3])
            parts.append(f"{len(errors)} 项没能删除：{head}" + ("…" if len(errors) > 3 else ""))
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show("；".join(parts), icon="trash")

    def _on_reset_business(self) -> None:
        """「恢复出厂」（★ 2026-10-25 二批：由「重置业务库」升级）。

        ⚠️ 成功后平台会撤销所有项目作用域并返回项目入口，旧项目内容不得
        继续留在当前窗口。
        ⚠️ `vector_swept=False` 不算失败（AI 不在时向量清不了）：如实转告
        "残留会随「对账」清理"，不许含糊成一句"已恢复出厂"糊过去。
        """
        if not _confirm_reset_business(self.window_ref):
            return
        result = services.setting.reset_business_data(factory=True)
        if not result:
            show = getattr(self.window_ref, "show_toast", None)
            if callable(show):
                show("恢复出厂失败：核心未连接，或核心拒绝了这次操作",
                     icon="alert-circle")
            return
        text = (f"已恢复出厂：清空 {int(result.get('total', 0))} 行"
                "（逐表明细已记入审计链）")
        if not result.get("vector_swept", False):
            text += "；向量库残留将随「对账」清理"
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text, icon="alert-circle")
        WorkspaceController.invalidate_all_windows(
            "平台已执行恢复出厂，项目作用域已失效，请重新打开项目"
        )

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)

    def on_enter(self) -> None:
        self.scroll_to_top()
        # 占用是会变的（跑任务、导报告、建索引都会长）→ 每次进来重量一次。
        # ⚠️ 只重绘**卡片内容区**，不整页重建（整页重建会闪、还会把滚动位置顶跑）。
        self._render_resources()
        # 备份列表同理：上一次进页面之后可能又备份 / 删除过。
        self._render_backup()
