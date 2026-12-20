"""导出：把一张表 / 一段文本存成使用者自己选的文件。

## 为什么导出放在界面层（而不是让核心生成）

所有者 2026-09-20 裁定：**导出在界面侧生成文件**。理由：

- 导出的是**展示层的产物**（当前列表 + 当前筛选），不是业务数据 ——
  界面手上已经有一份完整数据，绕一圈让核心再算一遍没有意义。
- 「Go Core 是唯一写者」管的是**业务库的写入**。这里写的是使用者自己挑的一个
  导出文件，既不进业务库、也不进审计链 —— 不违反那条红线。
  ⚠️ 但**将来核心若有了报告服务（含 PDF），正式交付物就该改走核心**：
  "生成一份对外交付的报告"与"把眼前这张表存下来"是两件事。

## 两种格式

- **Markdown**：给人看的报告（每条一段，可读性优先）
- **CSV**：给 Excel 看的表格（一行一条，可筛选可透视）

## 两个不能省的细节

- CSV 必须带 **UTF-8 BOM**，否则 Excel 打开是乱码（老问题）。
- 换行用 **CRLF**：Excel 与 Windows 记事本对纯 LF 的兼容性不如 CRLF。
"""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, NamedTuple

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QFileDialog, QWidget

from ...core.config import DATA_DIR, ROOT_DIR
from ..widgets.badge import BadgeSpec

#: 两种格式的（后缀, 文件对话框过滤器）
FORMATS: dict[str, tuple[str, str]] = {
    "md": ("md", "Markdown 报告 (*.md)"),
    "csv": ("csv", "CSV 表格 (*.csv)"),
}

#: 导出入口所在的**模块数据本身还没接入**时，统一的提示语。
#:
#: ⚠️ **一处定义、六个入口共用** —— 各写各的会慢慢漂移，而本项目
#:    "同一句话两处实现"已经复发过多次。
#:
#: ⚠️ **不要说成「后端未接入」**：后端是连上的，是**这个模块自己还没做**。
#:    说成后端未接入会让人以为是环境问题，跑去重连后端 —— 那是把人往错方向指。
#:    （2026-09-20 所有者裁定：源头没有数据的导出入口**不做**，只把话改准。
#:      做了只会导出空文件，那是"假装有功能"，比"未接入"更糟。）
NOT_READY_TEXT = "该模块数据尚未接入，暂无法导出"

#: 列表**有数据源但当前筛选出 0 条**时，统一的提示语（不写文件）。
#:
#: ⚠️ 与 `NOT_READY_TEXT` 是两件事，别混：
#:   · `NOT_READY_TEXT` = 这一块**根本没有数据源**（模块没做）
#:   · 本条 = 数据源在，只是**当前条件下没有记录**（筛选筛没了 / 真的还没发生）
#:
#: ⚠️ **一处定义、多入口共用**：页面里自己写一套的，就是"同一句话两处实现"。
EMPTY_ROWS_TEXT = "当前列表没有记录，未导出（导出空文件没有意义）"


def csv_text(headers: list[str], rows: list[list[str]]) -> str:
    """拼一份 CSV 文本（含 BOM + CRLF，Excel 直接双击能看）。"""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(headers)
    writer.writerows(rows)
    return "\ufeff" + buf.getvalue()


def ask_save_path(
    parent: QWidget | None,
    base_name: str,
    *,
    formats: dict[str, tuple[str, str]] | None = None,
) -> tuple[str, str] | None:
    """弹「另存为」。返回 `(落盘路径, 格式)`；使用者取消返回 `None`。

    ⚠️ **格式以对话框里选的过滤器为准，并把后缀对齐过去** ——
    使用者选了「CSV 表格」却留着 `.md` 后缀的话，导出的东西双击打不开。
    所以这里由"选的格式"决定最终后缀，而不是听路径里写了什么。

    为什么先问路径、再生成内容：CSV 与 Markdown 是**两份不同的内容**，
    得先知道使用者要哪种，才知道该拼哪一份。

    `formats` 不给时两种都提供；给了就只用给的那几种。**项目报告只出 Markdown** ——
    它是多块拼起来的（概况 + 资产 + 任务 + 漏洞），CSV 是一张表，塞不进多块。
    """
    table = formats or FORMATS
    first_ext = table[next(iter(table))][0]
    path, chosen = QFileDialog.getSaveFileName(
        parent, "导出", f"{base_name}.{first_ext}",
        ";;".join(f for _e, f in table.values()),
    )
    if not path:
        return None
    # 按选中的过滤器**反查**格式键；反查不中退回表里第一个。
    # ⚠️ 旧写法硬编码"CSV 否则 md"——工作流定义导出加进 json 之后，
    #    格式表不再是两种，硬编码会把 json 判成 md（后缀错、双击打不开）。
    #    默认表（md/csv）下行为与旧口径完全一致。
    fmt = next((k for k, (_e, f) in table.items() if f == chosen), next(iter(table)))
    stem = path
    tail = path.rsplit("/", 1)[-1]
    if "." in tail:
        stem = path[: -(len(tail) - tail.rindex("."))]
    return f"{stem}.{table[fmt][0]}", fmt


def write_text(path: str, content: str) -> None:
    """把内容写下去。

    ⚠️ **失败要抛出去**：调用者才能如实说"写不进去（磁盘满 / 没权限）"。
    这里若吞掉，界面只能把失败谎报成"你取消了" —— 把故障伪装成使用者的选择，
    本项目不允许。
    """
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(content)


def format_rows(
    rows: list[dict[str, Any]],
    columns: list[tuple[str, str]],
    *,
    transform: Callable[[str, Any], str] | None = None,
) -> tuple[list[str], list[list[str]]]:
    """按列定义把行摊平成（表头, 单元格）—— CSV 与 Markdown 共用。

    `transform(key, value)` 给调用者一个把"显示值"再加工的机会
    （例如把 `—` 换成空串，让 Excel 里不出现破折号噪声）。
    """
    headers = [title for _key, title in columns]
    body: list[list[str]] = []
    for row in rows:
        cells = []
        for key, _title in columns:
            value = row.get(key, "")
            text = "" if value is None else str(value)
            if transform is not None:
                text = transform(key, value)
            cells.append(text)
        body.append(cells)
    return headers, body


# ---------------------------------------------------------------------------
# 通用导出：**一份列定义 + 三行接线** = 一个能用的导出入口
# ---------------------------------------------------------------------------
#
# 为什么把流程也收进来：漏洞域那套（弹另存为 → 组装 → 写盘 → 三种结果分开报）
# 已经跑通并被验收过。其余模块若各写一遍，"取消不提示 / 失败报原因 / 空列表不写"
# 这些细节必然漂移 —— 本项目"同一语义两处实现"已经复发过多次。
# 所以这里只留**每个模块真正不同的东西**：列定义与标题。


class ExportSpec(NamedTuple):
    """一个列表页"能导出什么"。

    `columns` 的 key 必须与该页取数返回的字段对齐（给的是**显示值**，
    所以导出的是人话，不是落库代号）。
    """

    #: 列定义（key → 表头）。顺序即报告与 CSV 的列顺序。
    columns: list[tuple[str, str]]
    #: 报告 H1 与默认文件名前缀，如「资产台账」「漏洞报告」。
    title: str


#: 空值占位（`ApiProvider` 给的是这个）。导出时换成空串 ——
#: 表格里一列破折号没有信息量，Excel 筛选时还碍事。
PLACEHOLDER = "—"


def _clean(value: Any) -> str:
    # 图标列（`kind="icon_text"`）的值是 `{"text":…, "icon":…, "color":…}`：
    # 导出要的是**人看的那段字**。不处理的话 CSV / Markdown 里会出现一整段
    # Python 字典原文 —— 实测探测任务页的导出就是这样（2026-09-22 修），
    # 修在**这里**而不是各页面：一处修好，所有带图标列的导出都受益。
    if isinstance(value, BadgeSpec):
        value = value.text
    elif isinstance(value, dict):
        if "text" in value:
            value = value.get("text", "")
        elif "value" in value and "tone" in value:
            value = f"{value.get('value', 0)}%"
        else:
            value = ""
    text = "" if value is None else str(value)
    return "" if text == PLACEHOLDER else text


def default_base_name(title: str, count: int, now: datetime | None = None) -> str:
    """导出文件名的**基名**（不含后缀）：`资产台账-20260920-1830-共12条`。

    带时间与条数是有用的 —— 同一批数据导两次不会互相覆盖，
    事后也能从文件名看出这是哪一次导的。
    后缀由「另存为」里选的格式决定（见 `ask_save_path`）。
    """
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M")
    return f"{title}-{stamp}-共{count}条"


def csv_report_text(rows: list[dict[str, Any]], spec: ExportSpec) -> str:
    """给 Excel 的表格：一行一条。

    ⚠️ 名字**不能叫 `csv_text`** —— 那会覆盖上面那个低层拼装函数，而漏洞导出
    正 `import csv_text as _csv_text` 在用（同名会静默换掉实现，签名对不上就炸，
    而且炸在别的模块里）。**往本模块加函数前先看已有什么。**
    """
    headers, body = format_rows(
        rows, spec.columns, transform=lambda _k, v: _clean(v)
    )
    return csv_text(headers, body)


def report_text(
    rows: list[dict[str, Any]],
    spec: ExportSpec,
    *,
    scope_desc: str,
    filters_desc: str,
    now: datetime | None = None,
) -> str:
    """给人看的 Markdown 报告：标题 + 抬头 + 逐条一节。

    ⚠️ 空列表由 `export_rows` 提前挡住（**不写文件**），所以这里只管非空。
    """
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
    lines: list[str] = [
        f"# {spec.title}",
        "",
        f"- 生成时间：{stamp}",
        f"- 导出范围：{scope_desc}",
        f"- 筛选条件：{filters_desc}",
        f"- 共 {len(rows)} 条",
        "",
        "---",
        "",
    ]

    headline_key = spec.columns[0][0] if spec.columns else ""
    for index, row in enumerate(rows, 1):
        headline = _clean(row.get(headline_key)) or f"第 {index} 条"
        lines.append(f"## {index}. {headline}")
        lines.append("")
        for key, title in spec.columns:
            if key == headline_key:
                continue
            value = _clean(row.get(key))
            if value:
                lines.append(f"- **{title}**：{value}")
        lines += ["", "---", ""]

    return "\n".join(lines)


def export_rows(
    parent: QWidget | None,
    rows: list[dict[str, Any]],
    spec: ExportSpec,
    *,
    scope_desc: str,
    filters_desc: str,
    notify: Callable[[str], None],
) -> None:
    """把 rows 导出成文件。**四种结果如实分开报**，并挡住"导出空文件"。

    - **列表为空** → 不写文件，如实说没有记录。
      理由：写了会得到一个只有标题的空文件，使用者以为导出成功、
      打开什么都没有 —— 那是"假装有功能"，比说"没有"更糟。
      （2026-09-20 所有者裁定：源头没有数据的导出入口**不做**，只把话改准。）
    - **取消** → 不提示。那不是失败，不打扰。
    - **写不进去** → 报原因（磁盘满 / 没权限），不把故障伪装成使用者的选择。
    - **成功** → 报条数与路径。
    """
    if not rows:
        notify(EMPTY_ROWS_TEXT)
        return

    chosen = ask_save_path(parent, default_base_name(spec.title, len(rows)))
    if chosen is None:
        return
    path, fmt = chosen

    content = (
        csv_report_text(rows, spec)
        if fmt == "csv"
        else report_text(
            rows, spec, scope_desc=scope_desc, filters_desc=filters_desc
        )
    )
    try:
        write_text(path, content)
    except OSError as exc:
        notify(f"导出失败：{exc}")
        return
    notify(f"已导出 {len(rows)} 条到 {path}")


def export_view(view: Any, notify: Callable[[str], None]) -> None:
    """导出**某个子页**的列表 —— 给"页头按钮跟着当前页签走"用。

    为什么页头按钮要跟着页签走：它在**页签之外**，跟着眼前这个视图走
    最不容易让人困惑 —— 看到什么就导出什么。

    两种情形分开：
    - 子页实现了 `export_filtered`（列表页）→ 交给它；
    - 没有（例如「资产关系」现在显示"功能未完成开发"，根本没有列表）→
      **如实说没有列表**，不假装导出成功。
    """
    run = getattr(view, "export_filtered", None)
    if callable(run):
        run(notify)
        return
    notify("当前页签没有可导出的列表")


# ---------------------------------------------------------------------------
# 默认导出目录（2026-10-05 所有者裁定：<数据根>/exports/<项目名>/）
#
# 为什么放 exporter 层而不是报告模块里：这套机制刻意做成**通用件**——
# 报告先接（2026-10-05），知识库导出 / 资产导出将来零成本复用。
# 数据根跟 `<数据根>` 走（不进仓库根、不进系统设置），与"模型位置不挪
# data/models"同一隔离裁定：项目数据的衍生物跟着项目数据住。
# ---------------------------------------------------------------------------

#: 目录/文件名不允许出现的字符（macOS 与 Windows 常用集的并集）。
_UNSAFE_NAME_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def safe_export_name(name: Any, fallback: str) -> str:
    """把项目名/文件名清洗成能安全落盘的名字；清完为空则用 fallback。

    首尾的点也去掉（Windows 不允许目录名以点结尾）；名字中间的点保留
    （「报告 v1.2」是合法目录名）。
    """
    text = _UNSAFE_NAME_CHARS.sub("", str(name or "")).strip().strip(".")
    return text or fallback


def default_export_dir(
    project_name: Any,
    project_id: Any,
    *,
    data_root: Path | None = None,
    taken_names: Any = (),
) -> tuple[Path | None, str]:
    """项目专属导出目录：`<数据根>/exports/<清洗后项目名>/`，自动创建。

    返回 `(目录, "")`；创建失败返回 `(None, 人话原因)` —— 调用方如实提示并
    降级到「另存为」，**不拦着使用者导出**（降级必须带原因，绝不静默）。

    重名规则：`taken_names` 给其他项目的名字集合，清洗后与本项目相同的
    （两个项目同名）→ 目录名追加项目短 id（前 8 位）保唯一。
    """
    root = Path(data_root) if data_root is not None else DATA_DIR
    short = str(project_id or "")[:8] or "export"
    safe = safe_export_name(project_name, fallback=short)
    if any(safe_export_name(n, fallback="") == safe for n in taken_names):
        safe = f"{safe}-{short}"
    directory = root / "exports" / safe
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return None, f"默认导出目录建不出来（{exc}）"
    return directory, ""


def next_available_path(directory: Path, stem: str, ext: str) -> Path:
    """同名不覆盖：`报告.md` 在就换 `报告-2.md`、`报告-3.md`…（序号在后缀前）。"""
    candidate = directory / f"{stem}.{ext}"
    n = 2
    while candidate.exists():
        candidate = directory / f"{stem}-{n}.{ext}"
        n += 1
    return candidate


def open_folder(path: str) -> None:
    """用系统文件管理器打开文件所在文件夹。

    跨平台统一动作：macOS=访达 / Windows=资源管理器 / Linux=文件管理器。
    这是标准桌面集成，**不碰 L-1「GUI 不做执行」红线**——那条管的是
    工具/命令/payload 这类安全执行，不含打开文件管理器。
    """
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).parent)))


def open_directory(target: Path | str, *, label: str, missing: str) -> str:
    """用系统默认程序打开**一个目录**；返回**给使用者看的那句话**（★ 2026-10-15）。

    ## 为什么抽出来

    原先「基础设置 → 打开数据目录」与「日志 → 打开目录」是**同一件事的两个入口**，
    而只有前一个是真的 —— 后一个点了说"该功能尚未实现"。本项目把
    "同一件事两个入口、一真一死"当事故处理（先例：死掉的「重建向量索引」按钮），
    所以打开动作收敛到这一处，两处都调它。

    ## 三种结果，各说各的（零假数据口径：不许静默什么都不发生）

    · 目录不在 → 回 `missing`（**由调用方给**：数据目录不在是"核心可能尚未初始化"，
      日志目录不在是"日志系统尚未建设" —— 同一句"打不开"会把两件事说成一件事）；
    · 系统打开了 → `已打开{label}`；
    · 系统没有文件管理器（部分 Linux 环境）→ 退而打开它的**上一级**，并**如实说**
      打开的是上一级，不假装打开了目标。

    ⚠️ 与 `open_folder()` 的区别：那个收的是**文件**、开的是它所在的文件夹；
    这个是**目录**本身。把目录丢给 `open_folder()` 会打开它的上一级 —— 看着像成功，
    其实停错了一层。
    """
    path = Path(target)
    if not path.is_dir():
        return missing
    if QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
        return f"已打开{label}"
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
    return f"系统没有可用的文件管理器，已打开{label}的上一级"


def display_path(path: str, *, project_root: Path | None = None) -> str:
    """给**界面展示**用的路径：项目根目录内的一律**从 /SagePT 写起**。

    所有者 2026-10-05 三次裁定收敛（下载弹窗 → 导出目录 → 项目根锚点）：
    完整绝对路径会把使用者的家目录打出来（`/Users/xxx/…`，不许上界面）；
    只登数据目录那一段又看不出全貌 —— 统一锚定**项目根目录**：
    `/SagePT/data/exports/<项目>/报告.md`（`/SagePT` = 项目根目录）。
    项目根之外的路径（使用者自选位置）**原样显示**：那是使用者自己挑的，
    不存在"开发者路径"暴露问题，也绝不自己裁出一个"看起来对"的假路径。
    """
    root = Path(project_root) if project_root is not None else ROOT_DIR
    try:
        return "/SagePT/" + str(Path(path).relative_to(root))
    except ValueError:
        pass
    try:  # 符号链接 / 相对写法等形状不一致时，按解析结果再裁一次
        return "/SagePT/" + str(Path(path).resolve().relative_to(
            Path(root).resolve()))
    except (ValueError, OSError):
        return str(path)
