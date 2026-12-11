"""漏洞中心 · 漏洞表单（报告漏洞 / 编辑漏洞，**共用同一份**）。"""

from __future__ import annotations

from PyQt6.QtWidgets import QPlainTextEdit, QWidget

from ...components.dialog import ModalDialog
from ...components.forms import FormField, FormRow, FormSection
from ...widgets.banner import Banner
from ...widgets.inputs import Select, TextInput
from ....services import services

#: 漏洞类型下拉里"不指定"那一项的文案 —— 它对应**空值**，不是真的类型。
_TYPE_NONE = "不指定"

_TYPE_OPTIONS = [
    _TYPE_NONE, "业务逻辑", "信息泄露", "加密缺陷", "反序列化", "弱口令",
    "未授权访问", "权限提升", "注入", "认证绕过", "越权", "跨站脚本",
    "路径穿越", "远程代码执行", "配置缺陷",
]


class VulnFormDialog(ModalDialog):
    """漏洞表单：新增（报告漏洞）与编辑（编辑漏洞）**共用同一份**。

    ## 为什么不分两个类

    两种模式的差别只有三处，都写在下面；开第二个类把七个字段抄一遍，
    改一处就得记得改另一处 —— 而"忘了改另一处"正是本项目反复踩的坑
    （`SEVERITY_KEY` 曾有三份副本、漏洞状态有三处表示，都是这么来的）。

    | 差别 | 新增 | 编辑 |
    |---|---|---|
    | 标题 / 主按钮 | 报告漏洞 / 登记漏洞 | 编辑漏洞 / 保存修改 |
    | 字段初值 | 空 | 取 `detail["edit"]`（**原始值**，见下） |
    | 所属项目 | 可选（未归档项目） | **锁定**（漏洞不换项目） |

    ## ⚠️ 回填用 `detail["edit"]`，**不能**用 `detail["vuln"]`

    详情里 `vuln` 那份是**展示用**的：未填的字段显示「—」。拿它回填表单，
    保存时就会**真的把「—」写进库**，而且界面上看起来"有内容"。
    所以取数层另给了一份 `edit`（未填 = 空串），表单只认那一份 ——
    这种错**结构上发生不了**，不靠"记得转换"。

    ## 这里没有状态栏位（新增、编辑都没有）

    后台创建一律落「新发现」（生命周期必须从起点开始，否则会造出
    "跳过发现直接已关闭"的无痕记录）；**编辑也改不了状态** —— 状态只能走
    详情页的「变更状态」（带流转表校验与证据门槛）。在这里给一个状态下拉，
    轻则让你填一个必被丢掉的值，重则**给证据门槛开后门**（先改成已确认、
    再补证据即可绕过）。

    ## 影响资产是录入文本

    第一批不与资产台账做外键关联（资产是"IP+端口"记录，漏洞影响的
    可能是域名 / 网址 / 组件），先自由填写，后续批次再定关联规则。
    """

    def __init__(self, parent: QWidget | None = None, vuln: dict | None = None):
        #: 编辑模式 = 带了现值进来。**判据只看这一个**，不在别处再判一次。
        self._editing = vuln is not None
        self._vuln_id: str = (vuln or {}).get("id", "")
        cur: dict = vuln or {}

        super().__init__(
            "编辑漏洞" if self._editing else "报告漏洞",
            subtitle=(
                "修改漏洞的基本信息。状态与所属项目都改不了 —— "
                "状态走「变更状态」（带证据门槛），项目登记后固定。"
                if self._editing else
                "人工登记一条漏洞记录，登记后立即出现在漏洞列表并进入生命周期起点"
            ),
            width=600,
            max_height=640,
            submit_text="保存修改" if self._editing else "登记漏洞",
            parent=parent,
        )

        # ---------------- 基本信息 ----------------
        self.project_select = Select(self._project_options(cur.get("project", "")))
        self.title_input = TextInput("例如：登录接口存在布尔盲注")
        if self._editing:
            self.project_select.setCurrentText(cur.get("project", ""))
            # 漏洞不换项目：换项目会打断审计链上"这条漏洞属于哪个项目"的归属。
            # 禁用 + 写明原因，不假装能改（与新建项目表单里那几个禁用字段同一做法）。
            self.project_select.setEnabled(False)
        self.title_input.setText(cur.get("title", ""))

        basic = FormSection("基本信息")
        basic.add(FormField(
            "所属项目", self.project_select,
            required=not self._editing,
            hint="漏洞不换项目 —— 登记后归属固定" if self._editing else None,
        ))
        basic.add(FormField("漏洞名称", self.title_input, required=True))

        # ---------------- 定级与归类 ----------------
        self.severity_select = Select(["严重", "高危", "中危", "低危", "信息"])
        self.type_select = Select(_TYPE_OPTIONS)
        if self._editing:
            self.severity_select.setCurrentText(cur.get("severity", ""))
            # 未填的类型回填成「不指定」（空串在选项里匹配不到，会静默停在第一项）
            self.type_select.setCurrentText(cur.get("vuln_type") or _TYPE_NONE)

        classify = FormSection("定级与归类")
        classify.add(FormRow([
            FormField("严重程度", self.severity_select, required=True),
            FormField("漏洞类型", self.type_select),
        ]))

        # ---------------- 关联信息 ----------------
        self.cve_input = TextInput("例如：CVE-2026-1234（没有可留空）")
        self.asset_input = TextInput("例如：10.10.10.5 或 www.example.com")
        if self._editing:
            self.cve_input.setText(cur.get("cve_id", ""))
            self.asset_input.setText(cur.get("affected_asset", ""))

        related = FormSection("关联信息")
        related.add(FormRow([
            FormField("CVE 编号", self.cve_input),
            FormField("影响资产", self.asset_input),
        ]))

        # ---------------- 描述 ----------------
        self.desc_input = QPlainTextEdit()
        self.desc_input.setPlaceholderText(
            "发现过程、复现方式、危害说明等（登记后可在详情里补充证据）"
        )
        self.desc_input.setFixedHeight(80)
        if self._editing:
            self.desc_input.setPlainText(cur.get("description", ""))

        self.add(basic)
        self.add(classify)
        self.add(related)
        self.add(FormField("漏洞描述", self.desc_input))

    # -----------------------------------------------------------------
    @staticmethod
    def _project_options(current: str = "") -> list[str]:
        """「所属项目」下拉的选项 = **未归档**的项目。

        与新建探测任务同一做法：从项目列表按状态过滤，让"选不到已归档项目"
        发生在填表单的时候 —— 就算绕过界面，核心在登记时也会拒绝
        （单点强制在核心那份实现里）。

        ⚠️ 编辑模式要把**当前项目**补进选项：漏洞所属项目可能已经归档，
        而选项里只有未归档项目。不补的话 `setCurrentText` 匹配不到，
        下拉会**静默停在第一项** —— 界面上看起来"这条漏洞属于另一个项目"。
        """
        rows = services.project.list()
        options = [row["name"] for row in rows if row["status"] != "已归档"]
        if current and current not in options:
            options = [current, *options]
        return options

    def values(self) -> dict[str, str]:
        """表单当前值；「不指定」类型按空处理。

        ⚠️ 编辑模式下**也**返回 `project_name`（= 当前项目，只读），
        但 `services.vuln.update()` **不接受这个参数** —— 漏洞不换项目。
        保留它只是为了让 `create()` 的调用方不必区分两种模式；
        "改项目"这件事在调用点就传不进去。
        """
        vuln_type = self.type_select.currentText()
        return {
            "project_name": self.project_select.currentText(),
            "title": self.title_input.text().strip(),
            "severity": self.severity_select.currentText(),
            "vuln_type": "" if vuln_type == _TYPE_NONE else vuln_type,
            "cve_id": self.cve_input.text().strip(),
            "affected_asset": self.asset_input.text().strip(),
            "description": self.desc_input.toPlainText().strip(),
        }

    def _on_submit(self) -> None:
        # 每次提交先清掉上一次的提示，免得旧原因留在上面误导人
        self.clear_error()
        # 编辑模式下项目是锁定的，不必再校验它 —— 但这条判断留着无害，
        # 且能兜住"项目列表为空"这种极端情况。
        if not self.project_select.currentText().strip():
            self.show_error("请选择所属项目")
            return
        if not self.title_input.text().strip():
            self.show_error("请填写漏洞名称", self.title_input)
            return
        self.submitted.emit()
        self.accept()


#: 严重程度下拉里"不指定"那一项的文案 —— 它对应**空值**，不是真的严重级。
_SEVERITY_NONE = "不指定"


class PocFormDialog(ModalDialog):
    """登记一条 POC（POC 库页签的「登记 POC」）。

    ## 为什么只有"新增"、没有"编辑"

    设计 §8.1 给 `PocService` 定的方法只有 `ListPocs` / `InstallPoc` / `VerifyBatch`
    —— **没有 `UpdatePoc`**。而且"改一条已经用过的检测规则"本身有语义问题
    （模板哈希会变，历史命中记录指回哪一版？），所以**不擅自加**。
    要改就重新登记一条 —— `sha256` 会让两条区分得开。

    ## 表单里为什么没有「模板哈希」

    哈希由**核心算**（对声明式定义或模板文件内容）。让使用者填一个哈希，
    等于这条护栏没校验 —— 所以请求消息里**结构上就没有**这个字段。
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(
            "登记 POC",
            subtitle="把一条检测规则加进 POC 库。"
                     "登记只做登记 —— 拿它去扫目标的能力（漏洞扫描任务）还没做。",
            width=640,
            max_height=680,
            submit_text="登记 POC",
            parent=parent,
        )

        self.name_input = TextInput("例如：登录接口布尔盲注")
        self.type_select = Select(services.poc.types())
        self.severity_select = Select([_SEVERITY_NONE, "严重", "高危", "中危", "低危", "信息"])
        self.cve_input = TextInput("例如：CVE-2026-1234（没有可留空）")
        self.ports_input = TextInput("例如：80,443（留空 = 不声明）")
        self.tags_input = TextInput("例如：注入,登录（逗号分隔）")

        basic = FormSection("基本信息")
        basic.add(FormRow([
            FormField("POC 名称", self.name_input, required=True),
            FormField("类型", self.type_select, required=True),
        ]))
        basic.add(FormRow([
            FormField("严重程度", self.severity_select),
            FormField("CVE 编号", self.cve_input),
        ]))
        basic.add(FormRow([
            FormField("声明端口", self.ports_input,
                      hint="这条规则只对哪些端口有意义"),
            FormField("标签", self.tags_input),
        ]))

        self.definition_input = QPlainTextEdit()
        self.definition_input.setPlaceholderText(
            "声明式 POC 的本体（YAML）。例如：\n"
            "id: CVE-2026-1234\n"
            "type: declarative-http\n"
            "steps:\n"
            "  - name: probe\n"
            "    request: { method: GET, path: \"/login\" }\n"
            "    match: [ { type: status, value: 200 } ]"
        )
        self.definition_input.setFixedHeight(150)

        self.template_input = TextInput("/path/to/template.yaml")

        content = FormSection("检测内容")
        content.add(FormField(
            "声明式定义", self.definition_input,
            hint="声明式 POC（HTTP / TCP）的本体；与「模板路径」**至少填一个**",
        ))
        content.add(FormField(
            "模板路径", self.template_input,
            hint="Nuclei 模板在磁盘上的路径 —— 只登记路径，不把模板内容抄进库",
        ))

        self.add(basic)
        self.add(content)

    # -----------------------------------------------------------------
    @staticmethod
    def _split_csv(raw: str) -> list[str]:
        """逗号分隔 → 去空去重保序的列表（中英文逗号都认）。"""
        parts = [p.strip() for p in raw.replace("，", ",").split(",")]
        out: list[str] = []
        for p in parts:
            if p and p not in out:
                out.append(p)
        return out

    def values(self) -> dict:
        """表单当前值。「不指定」的严重程度按**空串**处理（它对应"没定级"）。"""
        severity = self.severity_select.currentText()
        ports: list[int] = []
        for token in self._split_csv(self.ports_input.text()):
            try:
                ports.append(int(token))
            except ValueError:
                # 非法端口不在这里猜 —— 原样交给核心拒（错误原因由核心给，
                # 界面不复制一份"什么算合法端口"的规则）。
                ports.append(-1)
        return {
            "name": self.name_input.text().strip(),
            "poc_type": self.type_select.currentText(),
            "definition": self.definition_input.toPlainText().strip(),
            "template_path": self.template_input.text().strip(),
            "cve_id": self.cve_input.text().strip(),
            "severity": "" if severity == _SEVERITY_NONE else severity,
            "scope_ports": ports,
            "tags": self._split_csv(self.tags_input.text()),
        }

    def _on_submit(self) -> None:
        # 每次提交先清掉上一次的提示，免得旧原因留在上面误导人
        self.clear_error()
        if not self.name_input.text().strip():
            self.show_error("请填写 POC 名称", self.name_input)
            return
        # 与核心同一条规则：没有内容就无从计算模板哈希。
        # 这里先拦一道只是为了**少一次往返**，真正说了算的是核心
        # （`storage.PocHash`）—— 界面不复制"什么算合法"的规则。
        if not self.definition_input.toPlainText().strip() \
                and not self.template_input.text().strip():
            self.show_error(
                "「声明式定义」与「模板路径」至少要填一个 —— 没有内容就无从计算模板哈希",
                self.definition_input,
            )
            return
        self.submitted.emit()
        self.accept()


class VulnScanDialog(ModalDialog):
    """发起一次漏洞扫描（漏洞中心页头「发起扫描」）。

    ## 它建的是什么

    一条 **`vuln_scan`（漏洞扫描）任务** —— 落进任务中心，和其它任务一样走
    「等待中 → 人工点开始执行 → 真跑」。**不在弹窗里直接跑**：
    执行是任务中心的职责（"所有异步执行统一进入 Task"是设计红线），
    弹窗只负责收参数。

    ## 跑哪些规则

    **全部适用的**（所有者 2026-09-20 裁定）：核心会把 POC 库里所有规则过一遍，
    按规则自己声明的 `scope_ports` 与本任务端口求交集 —— 没有交集的自动跳过，
    并在执行日志里如实统计。所以这个表单里**没有"选规则"这一栏**。

    ## 为什么要先选项目

    漏洞是挂在项目下的（`vulns.project_id`），扫描出来的漏洞得知道归谁。
    项目列表用 `selectable_names()`（**不含已归档**）—— 与"新建时选项目"同一口径。
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(
            "发起漏洞扫描",
            subtitle="用 POC 库里的规则扫一个目标；命中的漏洞会带着证据进漏洞列表。"
                     "创建后任务是「等待中」—— 到任务中心点「开始执行」才真跑。",
            width=600,
            max_height=560,
            submit_text="创建扫描任务",
            parent=parent,
        )

        self.project_select = Select(services.project.selectable_names())
        self.target_input = TextInput("例如：10.10.10.5 或 www.example.com")
        self.ports_input = TextInput("例如：80,443（留空 = 默认 80,443）")

        basic = FormSection("扫描对象")
        basic.add(FormField("所属项目", self.project_select, required=True))
        basic.add(FormField("扫描目标", self.target_input, required=True))
        basic.add(FormField(
            "端口", self.ports_input,
            hint="只对这些端口跑规则；规则自己声明的端口与它没交集的会被跳过",
        ))

        self.add(basic)

        # 扫描前的可见提醒（需求 REQ-VULN-02 的 F3）：库里**有** nuclei 规则、
        # 但**没有启用中的** nuclei 登记时，把"这次会跳过它们"提前说出来 ——
        # 否则使用者要等扫完、翻执行日志才知道少跑了一部分（核心是如实记的，只是太晚）。
        _hint = self._nuclei_skip_hint()
        if _hint:
            self.add(Banner(_hint, tone_name="warning"))

    @staticmethod
    def _nuclei_skip_hint() -> str:
        """该不该提醒"Nuclei 规则会被跳过"：给就返回那句话，不给返回空串。

        判据**两条都成立**才提醒：
          ① POC 库里有 nuclei 型规则（一条都没有的话，"跳过"无从谈起）；
          ② 没有**启用中**的 nuclei 登记（登记了但被禁用 = 核心一样会跳过）。

        ⚠️ 数据全部来自**既有取数**（POC 列表 + 外部工具列表）—— 需求写明"不新增 RPC"。
        ⚠️ 它只是**告知**，调用方绝不能拿它挡住"创建任务"：与核心"**跳过但不失败**"
           的行为保持一致；提醒与拦截是两件事。
        ⚠️ 文案里给的是**路径**而不是可点的跳转链接：这是个填了一半的模态弹窗，
           点一下就把它关掉会让使用者丢掉刚填的目标与端口 —— 提醒不该有副作用。
        """
        try:
            nuclei_pocs = [p for p in services.poc.pocs()
                           if str(p.get("type_key", "")) == "nuclei"]
            if not nuclei_pocs:
                return ""
            usable = [t for t in services.tool.external()
                      if str(t.get("kind", "")) == "nuclei" and t.get("enabled")]
            if usable:
                return ""
        except Exception:  # noqa: BLE001 - 提醒是**锦上添花**，取数失败不该挡住正事
            return ""
        return (f"库里有 {len(nuclei_pocs)} 条 Nuclei 规则，但**没有启用中的 nuclei 登记**"
                " —— 本次扫描会**跳过**它们（其余规则照跑）。"
                "要用上它们：先到「工具与集成 → 外部工具」登记 nuclei，再回来重新发起。")

    def values(self) -> dict[str, str]:
        return {
            "project_name": self.project_select.currentText().strip(),
            "target": self.target_input.text().strip(),
            "ports_text": self.ports_input.text().strip(),
        }

    def _on_submit(self) -> None:
        self.clear_error()
        if not self.project_select.currentText().strip():
            self.show_error("请选择所属项目（还没有项目的话先去项目管理新建一个）")
            return
        if not self.target_input.text().strip():
            self.show_error("请填写扫描目标", self.target_input)
            return
        self.submitted.emit()
        self.accept()


__all__ = ["PocFormDialog", "VulnFormDialog", "VulnScanDialog"]
