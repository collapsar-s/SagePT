"""工具与集成 · 模型服务通道视图（第 1 批·模型配置中心）。

⚠️ 本页签的数据**不来自 Go 核心**：模型服务通道是客户端配置 ——
通道在 `.config/ai.json`，密钥在 `data/runtime/ai.keys.json`（0600），
经 `services.tool.ai_channels()` → `infrastructure/ai_channels.py` 读写。

所以本页与业务数据列表的规矩**正好相反**：
"核心没连上"与"这里有没有数据"互不相干，空态与列表在任何后端状态下都显示实话，
不走 `BACKEND_READY` 守卫。`ModelTable.CLIENT_DATA = True` 就是这个事实的声明，
`audit_ui.py` 的 ⓪（无假数据）与 ㉘（本页签的豁免依据）都盯着它。
"""

from __future__ import annotations

import threading
from typing import Any

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QMenu, QVBoxLayout, QWidget

from ...widgets.badge import make_badge_spec
from ...widgets.banner import Banner
from ...widgets.button import PrimaryButton
from ...components.dialog import ConfirmDialog, InfoDialog
from ...components.table import Column
from ...components.table_page import TablePage
from ....services import services
from ...theme import tokens
from .dialogs import ModelServiceDialog

_DEFAULT_TONE_BY_PROVIDER = {"openai_compat": "primary", "anthropic": "purple"}


class _ProbeSignals(QObject):
    """探测结果从工作线程回到界面线程的桥（Qt 信号跨线程自动排队）。"""

    done = pyqtSignal(str, object)


class ModelTable(TablePage):
    """模型服务通道台账（客户端配置数据）。"""

    #: ⚠️ 数据来自客户端配置而非 Go 核心 —— audit_ui ⓪ 的"无后端时不许有行"
    #: 检查据此豁免本表（豁免只此一家，有 ㉘ 断言盯着不许乱发）。
    CLIENT_DATA = True

    #: 「测试」的过程与结果走**行内常驻横条**（外层 ModelsView 挂着显示），
    #: 不再用一闪而过的 toast —— 2.6 秒自动消失的提示曾被当成"点了没反应"。
    probeStarted = pyqtSignal(str)
    probeOutcome = pyqtSignal(str, object)

    #: 导出列（见 `TablePage.export_spec`）。⚠️ 刻意**没有**任何密钥字段 ——
    #: 导出文件会离开本机，密钥只存在 `data/runtime/`（0600）里。
    EXPORT_COLUMNS = [
        ("name", "名称"),
        ("provider_label", "接口格式"),
        ("model", "模型"),
        ("base_url", "服务地址"),
        ("key_source", "密钥状态"),
        ("is_default", "默认"),
    ]
    EXPORT_TITLE = "模型服务通道"

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window
        self._probe_signals = _ProbeSignals()
        self._probe_signals.done.connect(self._on_probe_done)

        add_btn = PrimaryButton("添加模型服务", icon="plus")
        super().__init__(
            self._columns(),
            stat_specs=self._stats(),
            placeholder="搜索名称、模型、服务地址...",
            search_width=240,
            buttons=[add_btn],
            row_height=50,
            parent=parent,
        )
        self.filterChanged.connect(self.refresh)
        self.actionTriggered.connect(self._on_action)
        add_btn.clicked.connect(self._add_channel)
        # 客户端配置数据：无论核心连没连，这句话都是实话 —— 不走 BACKEND_READY 守卫。
        self.set_empty_text(
            "还没有模型服务",
            "点右上「添加模型服务」，填上服务商给的地址与密钥即可开始",
        )
        self.refresh()

    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("name", "名称", kind="icon_text", stretch=True),
            Column("provider", "接口格式", kind="badge", width=120),
            Column("model", "模型", kind="muted", width=190),
            Column("key", "密钥", kind="badge", width=104),
            Column("is_default", "默认", kind="badge", width=76),
            Column("actions", "操作", kind="actions", width=224,
                   actions=["详情", "设为默认", "测试", "更多"]),
        ]

    # -----------------------------------------------------------------
    def refresh(self) -> None:
        self.set_stats(self._stats())
        rows = services.tool.ai_channels(keyword=self.search_text())
        self.set_rows([{
            "name": {
                "text": row["name"],
                "icon": "brain",
                "color": tokens.tone(
                    _DEFAULT_TONE_BY_PROVIDER.get(row["provider"], "primary")
                )[0],
            },
            "provider": make_badge_spec(
                row["provider_label"],
                _DEFAULT_TONE_BY_PROVIDER.get(row["provider"], "neutral"),
            ),
            "model": row["model"],
            "key": make_badge_spec(
                "已配置" if row["key_configured"] else "未配置",
                "success" if row["key_configured"] else "warning",
            ),
            "is_default": make_badge_spec(
                "默认" if row["is_default"] else "—",
                "primary" if row["is_default"] else "neutral",
            ),
            "actions": ["详情", "设为默认", "测试", "更多"],
            "_row": row,
        } for row in rows])

    def _stats(self) -> list[dict[str, str]]:
        """统计卡。**刷新时重建** —— 通道增删后数字与"默认通道"要跟着变。"""
        rows = services.tool.ai_channels()
        configured = sum(1 for r in rows if r["key_configured"])
        default_name = next(
            (r["name"] for r in rows if r["is_default"]), "—"
        )
        return [
            {"label": "服务总数", "value": str(len(rows)), "icon": "brain",
             "tone": "primary"},
            {"label": "已配密钥", "value": str(configured), "icon": "key",
             "tone": "success"},
            {"label": "未配密钥", "value": str(len(rows) - configured), "icon": "key",
             "tone": "warning"},
            {"label": "默认通道", "value": default_name, "icon": "cpu",
             "tone": "neutral"},
        ]

    # -----------------------------------------------------------------
    def _on_action(self, index: int, action: str) -> None:
        row = self.row(index).get("_row", {})
        if not row:
            return
        if action == "详情":
            self._show_detail(row)
            return
        if action == "设为默认":
            self._set_default(row)
            return
        if action == "测试":
            self._probe(row)
            return
        menu = QMenu(self)
        menu.addAction("编辑")
        menu.addAction("删除")
        chosen = menu.exec(self.table.action_menu_pos(index, action))
        if chosen is None:
            return
        if chosen.text() == "编辑":
            self._edit(row)
        elif chosen.text() == "删除":
            self._delete(row)

    # -----------------------------------------------------------------
    def _add_channel(self) -> None:
        dialog = ModelServiceDialog(self.window_ref)
        if not dialog.exec():
            return
        error = services.tool.save_ai_channel(dialog.values())
        if error:
            self._notify(f"保存失败：{error}")
            return
        name = dialog.values().get("name", "")
        self._notify(f"已添加模型服务「{name}」。建议点一次「测试」确认真能连上")
        self.refresh()

    def _edit(self, row: dict[str, Any]) -> None:
        dialog = ModelServiceDialog(self.window_ref, channel=row)
        if not dialog.exec():
            return
        error = services.tool.save_ai_channel(dialog.values())
        if error:
            self._notify(f"保存失败：{error}")
            return
        self._notify(f"已保存「{row['name']}」的修改")
        self.refresh()

    def _delete(self, row: dict[str, Any]) -> None:
        note = ""
        if row["is_default"]:
            note = "\n\n这是默认通道，删除后默认会自动切到剩下的通道。"
        confirm = ConfirmDialog(
            "删除模型服务",
            f"确定删除「{row['name']}」吗？它保存的密钥会一并删除，"
            f"此操作不可恢复。{note}",
            danger=True,
            parent=self.window_ref,
        )
        if not confirm.exec():
            return
        error = services.tool.delete_ai_channel(row["channel_id"])
        if error:
            self._notify(f"删除失败：{error}")
            return
        self._notify(f"已删除「{row['name']}」")
        self.refresh()

    def _set_default(self, row: dict[str, Any]) -> None:
        error = services.tool.set_default_ai_channel(row["channel_id"])
        if error:
            self._notify(f"设置失败：{error}")
            return
        self._notify(f"已把「{row['name']}」设为默认模型服务")
        self.refresh()

    # -----------------------------------------------------------------
    def _probe(self, row: dict[str, Any]) -> None:
        """连通测试在后台线程跑（真网络请求不能卡界面），结果经信号回主线程。"""
        self.probeStarted.emit(row["name"])

        channel_id = row["channel_id"]

        def work() -> None:
            outcome = services.tool.probe_ai_channel(channel_id)
            self._probe_signals.done.emit(row["name"], outcome)

        threading.Thread(
            target=work, daemon=True, name=f"probe-{channel_id}"
        ).start()

    def _on_probe_done(self, name: str, outcome: dict[str, Any]) -> None:
        self.probeOutcome.emit(name, outcome)

    def _show_detail(self, row: dict[str, Any]) -> None:
        price_in = row.get("price_input_per_mtok")
        price_out = row.get("price_output_per_mtok")
        items = [
            ("通道编号", row["channel_id"]),
            ("接口格式", row["provider_label"]),
            ("模型", row["model"]),
            ("服务地址", row["base_url"]),
            ("密钥状态", row["key_source"]),
            ("思考过程", "开" if row["thinking"] else "关"),
            ("输入单价", "未填（不折算花费）" if price_in is None else f"{price_in:g} / 每百万 token"),
            ("输出单价", "未填（不折算花费）" if price_out is None else f"{price_out:g} / 每百万 token"),
            ("超时", f"连接 {row['connect_timeout_seconds']:g}s / 读取 {row['read_timeout_seconds']:g}s"),
            ("采样", f"temperature={row['temperature']:g} · max_tokens={row['max_tokens']}"),
        ]
        dialog = InfoDialog(
            row["name"],
            items,
            subtitle="模型服务通道" + ("（默认）" if row["is_default"] else ""),
            width=640,
            parent=self.window_ref,
        )
        dialog.exec()

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)


class ModelsView(QWidget):
    """模型服务通道：说明 + 通道台账。"""

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)

        lay.addWidget(Banner(
            "AI 用的模型服务在这里配：**接口格式支持 OpenAI 兼容**（大多数服务商通用）"
            "**与 Anthropic 两种**，可添加多个并随时把任一个设为默认。"
            "密钥只写入本机 `data/runtime/`（0600 权限），不进版本库，界面不回显。"
            "「测试」会向该服务发一次极小的真实请求（几十 token 量级）。",
            tone_name="info",
            icon="cpu",
        ))

        # 「测试」结果的**行内常驻横条**：显示在说明条正下方，
        # 结果留着不走（下测一次才替换）—— 不再一闪而过
        self._probe_bar = Banner("", tone_name="info", icon="cpu")
        self._probe_bar.hide()
        lay.addWidget(self._probe_bar)

        self.table_page = ModelTable(window)
        lay.addWidget(self.table_page, 1)
        self.table_page.probeStarted.connect(self._on_probe_started)
        self.table_page.probeOutcome.connect(self._on_probe_outcome)

    def _on_probe_started(self, name: str) -> None:
        self._show_probe_bar(
            f"正在测试「{name}」……（会发一次极小的真实请求）", "info")

    def _on_probe_outcome(self, name: str, outcome: dict[str, Any]) -> None:
        elapsed = outcome.get("elapsed_seconds", 0.0)
        if outcome.get("ok"):
            self._show_probe_bar(
                f"「{name}」连通正常（耗时 {elapsed:.1f}s）—— {outcome.get('detail', '')}",
                "success")
        else:
            self._show_probe_bar(
                f"「{name}」测试失败（{elapsed:.1f}s）：{outcome.get('detail', '')}",
                "danger")

    def _show_probe_bar(self, text: str, tone: str) -> None:
        self._probe_bar.set_tone(tone, text)
        self._probe_bar.show()

    def refresh(self) -> None:
        self.table_page.refresh()

    def on_enter(self) -> None:
        self.refresh()
