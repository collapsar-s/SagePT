"""SagePT 规格常量 —— POC 库

产品定义（不随后端数据变化）：三种 POC 类型与它们的色调 / 说明。

⚠️ **本表与 `core/internal/storage/poc.go` 的 `PocType*` 常量必须逐字一致**
（`check_backend_ui.py` 有静态交叉断言守着）—— 三处各写一份、内容不一致，
是本项目复发过的缺陷（先例：漏洞状态枚举两套值，裁定 C-34）。

⚠️ **没有「脚本型」，而且将来也不加**（裁定 D-10）：
"允许任意脚本 = 开任意代码执行后门"。这条是安全红线，不是"暂时没做"。
"""

from __future__ import annotations

#: 三种 POC 类型：(落库代号, 界面显示名, 说明)。
#:
#: 顺序即下拉顺序 —— 按"最常用 / 生态最大"排：nuclei 在前（模板现成），
#: 声明式两种在后（要自己写）。
POC_TYPES: list[tuple[str, str, str]] = [
    ("nuclei", "Nuclei 模板", "复用现成的 nuclei 模板（需要先装 nuclei）"),
    ("declarative-http", "声明式 HTTP", "用 YAML 描述一串 HTTP 请求与匹配条件"),
    ("declarative-tcp", "声明式 TCP", "用 YAML 描述一次 TCP 交互与匹配条件"),
]

#: 类型 → 色调。三种都是"检测规则"，不按风险分级 —— 风险在具体 POC 的严重程度上，
#: 不在类型上（所以这里给的都是中性偏"信息"的色调，不制造"某类更危险"的错觉）。
POC_TYPE_TONE: dict[str, str] = {
    "nuclei": "primary",
    "declarative-http": "info",
    "declarative-tcp": "info",
}

#: 类型代号 → 界面显示名（列表列用）。
POC_TYPE_NAME: dict[str, str] = {code: name for code, name, _ in POC_TYPES}


# ---------------------------------------------------------------------------
# 预置规则（2026-09-21，需求 REQ-VULN-01）
# ---------------------------------------------------------------------------

#: 预置规则在 `pocs.tags` 里的标记。
#:
#: ⚠️ **唯一出处是核心**：`core/internal/server/preset_pocs.go` 的同名常量。
#:    这里是**镜像** —— 界面拿它把「预置 / 自建」分开显示。
#:    两处不一致的表现是"来源列把所有规则都显示成自建"（**不会报错**），
#:    所以有一条静态交叉断言钉着（`check_backend_ui.py`）。
#:
#: ⚠️ 标记为什么用**标签**而不是"名称加前缀「预置-」"：名称会进漏洞记录
#:    （扫描命中时漏洞标题就是规则名），加前缀等于让每条预置规则扫出来的
#:    漏洞标题都带噪声。标签是既有列、详情页已在显示、还能被关键词搜到。
PRESET_TAG = "preset"

#: 规则来源显示名（列表「来源」列）。
#: 判据只有一条：tag 里有 `PRESET_TAG` 就是预置，否则是使用者自建。
POC_SOURCE_NAME: dict[str, str] = {"preset": "预置", "manual": "自建"}
