"""工具与集成 · 弹窗。"""

from __future__ import annotations

from PyQt6.QtWidgets import QFileDialog, QHBoxLayout, QWidget, QLineEdit

from ...widgets.banner import Banner
from ...components.dialog import ModalDialog
from ...components.forms import FormField, FormRow
from ...widgets.button import SecondaryButton
from ...widgets.inputs import Select, TextArea, TextInput
from ...widgets.switch import Switch
from ....infrastructure.providers.specs.tools import KEY_PURPOSES, SOURCE_TYPES

#: 外部工具白名单（**唯一出处 = 核心的 `tools.ExternalKinds`**）——
#: 这里是**镜像**，加类型时两处要同步（`check_backend_ui.py` 有静态断言盯着这件事）。
#:
#: 所有者 2026-09-19 P0 定案三种（subfinder / httpx / nmap）；
#: **nuclei 于 2026-09-20 T-07-C 加入** —— 它只服务「漏洞扫描」（模板来自 POC 库），
#: **不会出现在探测任务的能力里**（见 `api_provider.recon_capabilities`）。
EXTERNAL_KINDS: list[str] = ["subfinder", "httpx", "nmap", "nuclei"]


#: 用途显示名 → 代号。下拉里给人看的是显示名，交给后台的是代号。
#: **唯一出处是 `specs/tools.py` 的 `KEY_PURPOSES`**（加用途只改那一处）。
_KEY_PURPOSE_BY_LABEL: dict[str, str] = {v: k for k, v in KEY_PURPOSES.items()}

#: 数据源类型显示名 → 代号，同上。
_SOURCE_TYPE_BY_LABEL: dict[str, str] = {v: k for k, v in SOURCE_TYPES.items()}

#: 数据源「关联密钥」下拉里"不关联"那一项。空串是后台约定的"未关联"。
_NO_KEY_LABEL = "不关联密钥"


def _to_rfc3339(raw: str) -> str:
    """把界面上填的日期补成后台要的 RFC 3339。

    ⚠️ 这是**格式补全，不是校验** —— 合法性仍由后台单点判（它会给一句人话）。
    这里只处理最常见的一种写法（`2027-01-01`），认不出来就原样透传。
    """
    text = (raw or "").strip()
    if not text:
        return ""
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        return f"{text}T00:00:00Z"
    return text


def _date_part(raw: str) -> str:
    """把后台的 RFC 3339 还原成界面上填的那种日期（回填编辑表单用）。"""
    text = (raw or "").strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return text


class ApiKeyDialog(ModalDialog):
    """新建 / 编辑 API Key（2026-10-12 接真）。

    一个弹窗承载两种用法（与后台 `UpsertApiKey`「id 空 = 新增」对应）：
    不传 `key` 是新建；传入已有行是编辑（预填当前值，保存为整体替换）。

    ⚠️ **编辑时密钥输入框留空 = 密钥值不动。** 界面从来拿不到完整密钥
    （列表回的是脱敏值），所以它也不可能把旧值传回去 —— 这条不是"忘了做"，
    是这一页的立身之本。
    """

    def __init__(self, parent: QWidget | None = None, key: dict | None = None):
        editing = key is not None
        self._key_id = str(key.get("id", "")) if editing else ""
        super().__init__(
            "编辑 API Key" if editing else "新建 API Key",
            subtitle="密钥写在本机数据目录（权限 0600）；界面与日志只显示脱敏值",
            width=580,
            max_height=600,
            parent=parent,
            submit_text="保存" if editing else "创建",
        )

        self.name_input = TextInput("例如：FOFA 查询密钥")
        self.purpose_select = Select(list(KEY_PURPOSES.values()), variant="outlined")
        self.secret_input = TextInput(
            "已配置 —— 留空表示不修改" if editing else "粘贴第三方服务提供的密钥"
        )
        self.secret_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.expires_input = TextInput("例如 2027-01-01（留空表示不过期）")

        self.add(FormRow([
            FormField("名称", self.name_input, required=True),
            FormField("用途", self.purpose_select),
        ]))
        self.add(FormRow([
            FormField("密钥值", self.secret_input, required=not editing,
                      hint="输入后立即落盘到本机密钥文件；界面不再回显完整值"),
            FormField("过期时间", self.expires_input),
        ]))

        self.add(Banner(
            "密钥只写在本机数据目录的密钥文件里（权限 0600，只有本人可读），"
            "**界面、导出与审计里一律只显示脱敏值**，完整密钥不会再次回显。"
            "本批只做台账：「测试连接」与「轮换」还没有实现，界面上没有这两个入口。",
            tone_name="info",
            icon="lock",
        ))

        if editing:
            assert key is not None
            self.name_input.setText(str(key.get("name", "")))
            label = str(key.get("purpose", ""))
            if label in _KEY_PURPOSE_BY_LABEL:
                self.purpose_select.setCurrentText(label)
            self.expires_input.setText(_date_part(str(key.get("expires_at", ""))))

    # -----------------------------------------------------------------
    def values(self) -> dict[str, str]:
        return {
            "key_id": self._key_id,
            "name": self.name_input.text().strip(),
            "purpose": _KEY_PURPOSE_BY_LABEL.get(
                self.purpose_select.currentText(), self.purpose_select.currentText()
            ),
            "secret": self.secret_input.text().strip(),
            "expires_at": _to_rfc3339(self.expires_input.text()),
        }


class DataSourceDialog(ModalDialog):
    """添加 / 编辑第三方数据源（2026-10-12 接真）。

    与 `ApiKeyDialog` 同一模式：不传 `source` 是添加；传入已有行是编辑。

    `keys` 是**已登记的密钥**列表（由调用方从取数层取好传进来）——
    弹窗不自己去取数，取数收口在服务层那一处。
    """

    def __init__(
        self,
        parent: QWidget | None = None,
        source: dict | None = None,
        *,
        keys: list[dict] | None = None,
    ):
        editing = source is not None
        self._source_id = str(source.get("id", "")) if editing else ""
        super().__init__(
            "编辑数据源" if editing else "添加数据源",
            subtitle="统一登记外部情报服务，供信息探测 / 资产中心 / 漏洞中心 / AI 助手 共用",
            width=600,
            max_height=620,
            parent=parent,
            submit_text="保存" if editing else "添加",
        )

        self._keys = list(keys or [])
        # 「关联密钥」的选项 = 不关联 + 已登记的密钥名。名称可能重名（后台按名称拦重，
        # 所以实际不会重），这里仍按"名称 → id"建表，取不到就退回"不关联"。
        self._key_id_by_label: dict[str, str] = {
            str(k.get("name", "")): str(k.get("id", "")) for k in self._keys
        }

        self.name_input = TextInput("例如：FOFA")
        self.type_select = Select(list(SOURCE_TYPES.values()), variant="outlined")
        self.vendor_input = TextInput("例如：白帽汇 / 奇安信 / 自建")
        self.frequency_input = TextInput("例如：每天 / 每周一（本批只记录，不执行）")
        self.coverage_input = TextInput("例如：全量资产 / 仅 IP 段")
        key_labels = [_NO_KEY_LABEL, *self._key_id_by_label.keys()]
        self.key_select = Select(key_labels, variant="outlined")

        self.add(FormRow([
            FormField("名称", self.name_input, required=True),
            FormField("类型", self.type_select),
        ]))
        self.add(FormRow([
            FormField("提供方", self.vendor_input),
            FormField("同步频率", self.frequency_input),
        ]))
        self.add(FormRow([
            FormField("数据覆盖", self.coverage_input),
            FormField("关联密钥", self.key_select,
                      hint="选一个已登记的密钥；也可以先登记数据源，之后再关联"),
        ]))

        self.add(Banner(
            "本批只做**台账**：登记、编辑、启停与总开关。"
            "平台还不会真的去拉数据（「立即同步」在后续批次），"
            "所以列表里的「最近同步」会一直显示「从未同步」—— 那是实话。",
            tone_name="info",
            icon="cloud",
        ))

        if editing:
            assert source is not None
            self.name_input.setText(str(source.get("name", "")))
            label = str(source.get("type", ""))
            if label in _SOURCE_TYPE_BY_LABEL:
                self.type_select.setCurrentText(label)
            vendor = str(source.get("vendor", ""))
            self.vendor_input.setText("" if vendor == "—" else vendor)
            freq = str(source.get("frequency", ""))
            self.frequency_input.setText("" if freq == "—" else freq)
            coverage = str(source.get("coverage", ""))
            self.coverage_input.setText("" if coverage == "—" else coverage)
            # ⚠️ 当前关联的密钥若已不在名单里（被删了 / 取数失败），
            # `setCurrentText` 会**静默停在第一项**（= 不关联）—— 那会把
            # "关联着一个取不到的密钥"显示成"没关联"。这里显式补进选项。
            current_key_id = str(source.get("key_id", ""))
            if current_key_id:
                matched = next(
                    (lb for lb, kid in self._key_id_by_label.items() if kid == current_key_id),
                    "",
                )
                if not matched:
                    matched = f"（已失效）{current_key_id}"
                    self.key_select.set_options([_NO_KEY_LABEL, *self._key_id_by_label, matched])
                self.key_select.setCurrentText(matched)

    # -----------------------------------------------------------------
    def values(self) -> dict[str, str]:
        label = self.key_select.currentText()
        return {
            "source_id": self._source_id,
            "name": self.name_input.text().strip(),
            "type": _SOURCE_TYPE_BY_LABEL.get(
                self.type_select.currentText(), self.type_select.currentText()
            ),
            "vendor": self.vendor_input.text().strip(),
            "frequency": self.frequency_input.text().strip(),
            "coverage": self.coverage_input.text().strip(),
            "key_id": self._key_id_by_label.get(label, ""),
        }


class ExternalToolDialog(ModalDialog):
    """添加 / 编辑外部工具（外部工具批次 A）。

    一个弹窗承载两种用法（与后台 RegisterExternalTool「id 空 = 新增」对应）：
    不传 `tool` 是添加；传入已有行是编辑（表单预填当前值，保存为整体替换）。
    """

    def __init__(self, parent: QWidget | None = None, tool: dict | None = None,
                 *, default_kind: str = ""):
        editing = tool is not None
        self._tool_id = str(tool.get("id", "")) if editing else ""
        super().__init__(
            "编辑外部工具" if editing else "添加外部工具",
            subtitle="平台不自动下载任何外部程序：请自行安装后，把可执行文件路径填在这里",
            width=560,
            max_height=520,
            parent=parent,
            submit_text="保存" if editing else "添加",
        )

        self.name_input = TextInput("例如：nmap")
        self.kind_select = Select(EXTERNAL_KINDS, variant="outlined")
        # 引导卡（需求 REQ-VULN-02 的 F1）带过来的默认类型：走 Nuclei 引导时
        # 一进来类型就是 nuclei —— 少一步选择就少一次选错的机会。
        # ⚠️ 只在**新增**时生效：编辑已有工具时下面按 `tool` 预填的才是真值，
        #    这里覆盖会把它改坏。
        if default_kind and not editing:
            self.kind_select.setCurrentText(default_kind)

        self.command_input = TextInput("例如：/usr/local/bin/nmap（或 PATH 上的命令名）")
        browse_btn = SecondaryButton("浏览…")
        browse_btn.clicked.connect(self._browse)
        command_row = QWidget()
        command_lay = QHBoxLayout(command_row)
        command_lay.setContentsMargins(0, 0, 0, 0)
        command_lay.setSpacing(8)
        command_lay.addWidget(self.command_input, 1)
        command_lay.addWidget(browse_btn)

        self.note_input = TextArea("用途说明（可选）", height=64)

        self.add(FormRow([
            FormField("工具名称", self.name_input, required=True),
            FormField("工具类型", self.kind_select),
        ]))
        self.add(FormField("命令路径", command_row, required=True,
                           hint="填错路径不会被拦 —— 保存后点「测试」，列表会如实显示「未安装」"))
        self.add(FormField("备注", self.note_input))

        self.add(Banner(
            "登记 / 修改 / 移除都会记入审计链，改了什么事后可查。"
            "保存后建议立即点一次「测试」确认真能跑起来。",
            tone_name="info",
            icon="shield",
        ))

        if editing:
            self.name_input.setText(str(tool.get("name", "")))
            kind = str(tool.get("kind", ""))
            if kind in EXTERNAL_KINDS:
                self.kind_select.setCurrentText(kind)
            self.command_input.setText(str(tool.get("command", "")))
            self.note_input.setPlainText(str(tool.get("note", "")))

    # -----------------------------------------------------------------
    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择可执行文件")
        if path:
            self.command_input.setText(path)

    def values(self) -> dict[str, str]:
        return {
            "tool_id": self._tool_id,
            "name": self.name_input.text().strip(),
            "kind": self.kind_select.currentText(),
            "command": self.command_input.text().strip(),
            "note": self.note_input.toPlainText().strip(),
        }


class ModelServiceDialog(ModalDialog):
    """添加 / 编辑模型服务通道（第 1 批·模型配置中心）。

    与 `ExternalToolDialog` 同一模式：不传 `channel` 是添加；传入已有行是编辑
    （表单预填当前值，保存为整体替换）。编辑时密钥**留空 = 不改动**。
    """

    def __init__(self, parent: QWidget | None = None, channel: dict | None = None):
        from ....infrastructure.ai_channels import PROVIDER_LABELS

        editing = channel is not None
        self._channel_id = str(channel.get("channel_id", "")) if editing else ""
        super().__init__(
            "编辑模型服务" if editing else "添加模型服务",
            subtitle="密钥只写入本机 data/runtime/（0600 权限），不进版本库，界面不回显",
            width=600,
            max_height=640,
            parent=parent,
            submit_text="保存" if editing else "添加",
        )

        self.name_input = TextInput("例如：DeepSeek 主力 / Claude 备用")
        self.provider_select = Select(list(PROVIDER_LABELS.values()), variant="outlined")
        self.base_url_input = TextInput(
            "例如：https://api.deepseek.com/v1（写到版本段为止）"
        )
        self.model_input = TextInput("例如：deepseek-chat / gpt-4o-mini / claude-sonnet-4-5")

        self.key_input = TextInput(
            "已配置 —— 留空表示不修改" if editing else "粘贴服务商提供的 API 密钥（sk-…）"
        )
        self.key_input.setEchoMode(QLineEdit.EchoMode.Password)

        self.thinking_switch = Switch()
        self.price_in_input = TextInput("每百万 token 的输入单价（留空 = 不折算花费）")
        self.price_out_input = TextInput("每百万 token 的输出单价（留空 = 不折算花费）")

        self.add(FormRow([
            FormField("名称", self.name_input, required=True),
            FormField("接口格式", self.provider_select),
        ]))
        self.add(FormRow([
            FormField("服务地址", self.base_url_input, required=True),
            FormField("模型名", self.model_input, required=True),
        ]))
        self.add(FormRow([
            FormField("API 密钥", self.key_input),
            FormField("思考过程", self.thinking_switch,
                      hint="开启后对话会显示模型的思考过程（要求模型本身支持）"),
        ]))
        self.add(FormRow([
            FormField("输入单价", self.price_in_input),
            FormField("输出单价", self.price_out_input),
        ]))

        self.add(Banner(
            "「测试」会向该服务发一次极小的真实请求（几十 token 量级）。"
            "密钥填错不会被拦下 —— 保存后点「测试」即可验出。",
            tone_name="info",
            icon="cpu",
        ))

        if editing:
            assert channel is not None
            self.name_input.setText(str(channel.get("name", "")))
            label = str(channel.get("provider_label", ""))
            if label in PROVIDER_LABELS.values():
                self.provider_select.setCurrentText(label)
            self.base_url_input.setText(str(channel.get("base_url", "")))
            self.model_input.setText(str(channel.get("model", "")))
            self.thinking_switch.setChecked(bool(channel.get("thinking", False)))
            price_in = channel.get("price_input_per_mtok")
            price_out = channel.get("price_output_per_mtok")
            if price_in is not None:
                self.price_in_input.setText(f"{price_in:g}")
            if price_out is not None:
                self.price_out_input.setText(f"{price_out:g}")

    # -----------------------------------------------------------------
    def values(self) -> dict[str, object]:
        return {
            "channel_id": self._channel_id,
            "name": self.name_input.text().strip(),
            "provider_label": self.provider_select.currentText(),
            "base_url": self.base_url_input.text().strip(),
            "model": self.model_input.text().strip(),
            "key": self.key_input.text().strip(),
            "thinking": self.thinking_switch.isChecked(),
            "price_input": self.price_in_input.text().strip(),
            "price_output": self.price_out_input.text().strip(),
        }
