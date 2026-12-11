"""外部工具页的 **Nuclei 引导卡**（需求 REQ-VULN-02 的 F1）。

## 为什么要有它

Nuclei 这条路有个**隐性门槛**：它要使用者自己装、自己登记。没登记时扫描
**会如实跳过** nuclei 型规则（不静默），但使用者往往要**等扫完翻执行日志**才知道
"少跑了一部分"。这张卡把那件事**提前**讲清楚：它是什么 / 怎么装 / 怎么登记。

## 三条硬边界（照需求单的红线 R-2）

1. **只给指引，不替使用者执行** —— 平台**不下载、不安装**任何外部程序。
   所以这里**没有**「一键安装」这类按钮，**将来也不加**（不是"暂时没做"）。
2. **不联网**：文案是静态的，**不探测**"你装没装、装的什么版本" ——
   那是行内「测试」（核心的版本探测）的活，这里只负责讲清楚。
3. **登记之后这张卡自己收起来**（判据 = 外部工具列表里有没有 nuclei）——
   一张"教你怎么做"的卡，在你做到之后还赖着不走只会碍事。

## 为什么不是一条 Banner

`Banner` 的文案走 `rich_text()`，而它**只认 `**加粗**`、并把尖括号转义**——
**换行表达不出来**，三步硬挤成一行没法读。所以这里用 `Card` 拼一张卡：
步骤各占一行；样式全部复用既有 objectName（`#CardTitle` / `#CardSubtitle` / `#Banner`），
**不新增任何 QSS** —— 新增样式意味着两套主题的对比度都要重新校一遍。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QFrame, QLabel, QVBoxLayout, QWidget

from ...widgets.banner import Banner
from ...widgets.button import SecondaryButton

#: 引导卡认的工具类型代号。
#: ⚠️ **唯一出处是核心的 `tools.ExternalKinds`**，界面这份是镜像
#: （与 `tools/dialogs.py` 的 `EXTERNAL_KINDS` 同一份白名单，加类型时要一起改）。
NUCLEI_KIND = "nuclei"

#: 三步引导的正文。**静态内容**（需求单要求：不做联网检测版本）。
#: 每条一段，卡片里一条一行 —— 挤成一行没法读。
_STEPS: list[str] = [
    "① **它是什么**：开源的漏洞扫描引擎。接上之后能用社区现成的上万个模板，"
    "不用自己写规则。",
    "② **怎么装（这一步得你自己来）**：按官方说明装 —— 项目在 "
    "github.com/projectdiscovery/nuclei；macOS 上最常见的是 brew install nuclei。",
    "③ **怎么登记**：装好后点下面的「去登记 nuclei」——类型已经是 nuclei，"
    "**命令路径填可执行文件的绝对路径**（终端里 which nuclei 能看到）；"
    "保存后点行内「测试」，认出「正常」就成了。",
]


def nuclei_registered(rows: list[dict]) -> bool:
    """外部工具列表里有没有登记 nuclei。

    ⚠️ **判据只看 `kind`，不看启用 / 禁用状态**：这张卡回答的是
    "这条路怎么走通" —— 登记过就说明走通过；把它**有意禁用**之后再教人"怎么装"
    才是碍事。而"禁用了 → 扫描会跳过"是**另一件事**，由「发起扫描」弹窗里的
    提醒负责（需求 F3），两处各管一段，别合并。
    """
    return any(str(r.get("kind", "")) == NUCLEI_KIND for r in rows)


class NucleiGuideCard(QFrame):
    """三步引导卡。`on_register` 是「去登记 nuclei」按钮的落点（页面层编排）。"""

    def __init__(self, *, on_register=None, parent: QWidget | None = None):
        super().__init__(parent)
        # 复用既有卡片样式（不新增 QSS）。
        self.setObjectName("Card")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)

        title = QLabel("还没接上 Nuclei？")
        title.setObjectName("CardTitle")
        lay.addWidget(title)

        subtitle = QLabel("三步就能用；接上之后，漏洞扫描就能跑 nuclei 型规则。")
        subtitle.setObjectName("CardSubtitle")
        lay.addWidget(subtitle)

        for step in _STEPS:
            label = QLabel(step)
            label.setWordWrap(True)
            # 步骤正文用默认正文样式（可读优先）—— 不套 muted 小字，
            # 也不要 `rich_text()`：那会把 `**` 当标记、把尖括号转义，
            # 而这里要原样显示 `which nuclei` 这类命令。
            label.setTextFormat(Qt.TextFormat.PlainText)
            lay.addWidget(label)

        # 红线 R-2 单独用提示条压出来：它比三步里任何一句都重要。
        lay.addWidget(Banner(
            "平台**不会**替你下载或安装任何外部程序 —— 这里只做指引与检测。",
            tone_name="warning",
        ))

        btn = SecondaryButton("去登记 nuclei", icon="plus")
        if on_register is not None:
            btn.clicked.connect(lambda _=False: on_register())
        lay.addWidget(btn, 0, Qt.AlignmentFlag.AlignLeft)
