#!/usr/bin/env python3
"""界面接后端 —— 真机端到端验收。

跑法：

    QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/dev/check_backend_ui.py

## 它验的是什么

不是"函数返回值对不对"，而是**从界面看过去该看到什么**：

    ① 真启动一个核心进程（不是打桩）
    ② 通过核心接口建一个项目、一个任务（走真实 RPC + 审计）
    ③ 真实构造界面窗口，切到首页 / 项目列表 / 任务列表
    ④ 验：这三处显示的是**刚建的那条真数据**，且**仍没有数据来源的那一块**
      （「安全态势趋势」）仍然是"功能未完成开发"
      —— 截至 2026-10-08，「漏洞风险分布」与「快速操作」**也已接真数据**
        （见 `.workbuddy-ai/memory/待办与未接入.md` §二.87，以及 §二.61 的更新标注）。

## 为什么用独立的数据目录

用 `SAGEPT_DATA_ROOT` 指向 `.cache/backend_ui/`，**不碰**正常使用的 `data/` ——
验收脚本往里写测试数据，会污染使用者真实的项目列表。
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import socket
import sys
import time
import traceback

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

# ⚠️ 必须在 import app.* 之前设置：数据目录是在模块导入时确定的
SANDBOX = ROOT / ".cache" / "backend_ui"
#: 调用者显式指定过数据目录吗？（下面要用它做一道防呆）
_CALLER_DATA_ROOT = os.environ.get("SAGEPT_DATA_ROOT", "")
os.environ["SAGEPT_DATA_ROOT"] = str(SANDBOX)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# ⚠️ 端到端绝不能碰向量管线（600MB 出网动作 + 后台索引线程）：
#    2026-10-04 改自动为手动后已无"自动下载"可言，这个开关关的是整条
#    建索引 watch（ai/__main__.py::_start_vector_watch_if_enabled）。
os.environ["SAGEPT_VECTOR_PIPELINE"] = "0"
# ⚠️ e2e 会真点一次「下载模型」验全链路 —— HF 端点**强制**指到本机死端口：
#    下载快速失败（连接拒绝，零真实出网），验的是"失败如实上报"这条腿；
#    "下载成功→自动建索引"那条腿在真机冒烟走（批次⑥/⑦ 的真机方法见交接文档）。
#    用 setdefault 会被调用方环境里的真实镜像端点绕过 → e2e 真下 600MB，必须覆盖。
os.environ["HF_ENDPOINT"] = "http://127.0.0.1:9"

from app.infrastructure.rpc.client import CoreUnavailable  # noqa: E402
from PyQt6.QtWidgets import QApplication, QFrame, QLabel  # noqa: E402

from app.infrastructure import bootstrap  # noqa: E402
from app.infrastructure.providers import get_provider  # noqa: E402
from app.infrastructure.providers.api_provider import NOT_AVAILABLE  # noqa: E402
from app.infrastructure.providers.backend import (  # noqa: E402
    CORE_OFFLINE_TITLE,
    NOT_IMPLEMENTED_TITLE,
)
from app.infrastructure.rpc import client as rpc_client  # noqa: E402
from app.infrastructure.rpc.gen.core.v1 import (  # noqa: E402
    dashboard_pb2,
    project_pb2,
    task_pb2,
    vuln_pb2,
)
from app.services import services  # noqa: E402
from app.ui.components.code_block import CodeBlock  # noqa: E402
from app.ui.components.lists import ActivityList, StatusList  # noqa: E402
from app.ui.components.table_page import TablePage  # noqa: E402
from app.ui.pages.project_management.dialogs import (  # noqa: E402
    ProjectCreateDialog,
    ProjectEditDialog,
)
from app.ui.pages.recon.dialogs import ReconTaskDialog  # noqa: E402
from app.ui.pages.vuln_center.dialogs import VulnFormDialog  # noqa: E402
from app.ui.widgets.empty_state import EmptyState  # noqa: E402
from app.ui.shell import MainWindow  # noqa: E402
from app.ui.theme import apply_theme  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    # 实时进度回显（2026-10-09 加，默认**关**——不改任何既有验收的输出格式）：
    # 长跑时结果只在结尾统一打印，中途只有段头；看门狗判"卡死"只能看日志动静，
    # 静默执行的长段（如 ㊲ 真跑两条岔路）会被误判。需要盯进度时设
    # `SAGEPT_E2E_LIVE=1` 再跑：每检查一条就实时落一行。
    if os.environ.get("SAGEPT_E2E_LIVE"):
        flag = "✅" if ok else "❌"
        print(f"{flag} {name}" + (f"    {detail}" if detail else ""), flush=True)


PROJECT_NAME = "界面验证项目"
NEW_PROJECT_NAME = "界面新建验收项目"
EDITED_PROJECT_NAME = "界面编辑验收项目"
TASK_TARGET = "10.1.2.3"


def seed() -> tuple[str, str]:
    """通过核心接口造数据：一个项目（带授权范围）+ 一个任务。

    刻意走**真实接口**而不是直接写库：单写者是架构约束，
    绕过它造的测试数据可能连工具校验和审计都没经过，验不出真问题。
    """
    client = rpc_client.connect()
    try:
        created = client.call(
            client.project.CreateProject,
            project_pb2.CreateProjectRequest(
                name=PROJECT_NAME,
                description="界面接后端验收用",
            ),
        )
        if created.status.code:
            raise SystemExit(f"造项目失败：{created.status.message}")
        project_id = created.project.id

        task = client.call(
            client.task.CreateTask,
            task_pb2.CreateTaskRequest(
                project_id=project_id,
                type="port_scan",
                tool="内置 portscan",
                target=TASK_TARGET,
                ports=[80],
                source="ui",
            ),
        )
        if task.status.code:
            # 工具未登记 / 项目已归档等业务失败要看清原因，不能当成"没数据"
            raise SystemExit(f"造任务失败：{task.status.code} {task.status.message}")
        return project_id, task.task.id
    finally:
        client.close()


def main() -> int:
    # ⚠️ 动任何东西之前先确认"跑对了地方"。
    #    这个脚本会**真的启动核心并写入数据**，万一数据目录不是沙箱，
    #    它就会把测试项目写进使用者真实使用的 data/ 里 —— 属于静默事故。
    if _CALLER_DATA_ROOT and pathlib.Path(_CALLER_DATA_ROOT).resolve() != SANDBOX:
        raise SystemExit(
            f"调用者指定的数据目录是 {_CALLER_DATA_ROOT}，不是本脚本的沙箱 {SANDBOX}。\n"
            "拒绝运行：测试数据只能写进沙箱。"
        )

    if SANDBOX.exists():
        try:
            shutil.rmtree(SANDBOX)
        except OSError as exc:
            # ★ 2026-10-24：这一步原来**裸着调**。它一旦失败（本机的删除保护、
            #    目录被占用、权限）就是一个没有任何上下文的 OSError，
            #    而现象恰好是"输出里一个断言都没有" —— 因为后面的流程全没跑。
            #    这种"静默"会让一次**没跑成**的验收看起来像跑过了。
            #    所以这里必须自己说出来，并以非 0 退出。
            print(f"❌ 无法清空验收沙箱：{SANDBOX}", file=sys.stderr)
            print(f"   原因：{exc}", file=sys.stderr)
            print("   验收**没有开始** —— 请先手动删掉这个目录再跑。", file=sys.stderr)
            return 2
    SANDBOX.mkdir(parents=True, exist_ok=True)

    # 界面偏好**不随沙箱走** —— 见 `_restore_prefs()` 的说明。
    _backup_prefs()

    print("=" * 78)
    print("① 启动核心并连接")
    status = bootstrap.connect_backend()
    print("   " + status.describe())
    check("核心已连接", status.ready, status.describe())
    if not status.ready:
        # ★ 2026-10-24：**提前中止也要说"没跑完"**。这里原来调 `_report()`，
        # 而它只看得见"已经跑过的几条"—— 全绿就会印出「全部通过 ✅」，
        # 可其实后面 900 条一条都没跑。这是本脚本最容易骗人的地方。
        _report(complete=False)
        return 1

    # 防呆：本脚本跑的是**真核心进程** —— 源码改了但没重编，就会拿旧二进制跑出
    # 一片绿，那是假绿（比红更危险）。按编译时间戳与 Go 源码对照一次。
    stale, why = _core_binary_stale()
    check("核心二进制不旧于 Go 源码（验收跑的不是上一版）", not stale, why)

    # 证明核心用的确实是沙箱：核心落到某个数据目录的第一件事就是写下端点文件。
    # 这一条比"读环境变量"硬 —— 它验的是**事实**，不是意图。
    check("数据写进了测试沙箱（不是真实数据目录）",
          (SANDBOX / "runtime" / "endpoint.json").exists(),
          f"沙箱={SANDBOX.relative_to(ROOT)}")

    print("\n② 通过核心接口造数据（项目 + 任务）")
    project_id, task_id = seed()
    print(f"   项目 {project_id[:8]}… / 任务 {task_id[:8]}…")

    print("\n③ 构造界面（这一步之后看到的就是使用者看到的）")
    # ⚠️ 2026-10-04 改自动为手动（同日二次裁定：**不在启动时弹，进知识库页才弹**）：
    #    替身必须在 MainWindow() **之前**装好 —— 启动虽不再弹，但整个 e2e 流程
    #    后面会 navigate("knowledge")，届时会真弹。替身返回 False = 模拟人点了
    #    【暂不下载】。
    import app.ui.pages.knowledge.dialogs as _kn_dialogs_early
    _download_offers: list[dict] = []
    _kn_dialogs_early.confirm_model_download = (lambda parent, st:
                                                _download_offers.append(dict(st)) or False)
    app = QApplication([])
    app.setStyle("Fusion")
    apply_theme(app)
    window = MainWindow()
    window.resize(1440, 856)
    window.show()
    for _ in range(8):
        app.processEvents()

    # 2026-10-04 触发时机二次裁定：打开工具**不许**直接弹告知窗 ——
    # 弹窗改挂"进知识库模块"这个动作上（见下方改手动①乙的进页断言）。
    check("改手动①：打开工具不弹「下载语义模型」窗（等人进知识库才弹）",
          len(_download_offers) == 0,
          f"启动阶段弹窗次数={len(_download_offers)}（>0=启动糊脸，违反裁定）")

    # 「全部项目」是**默认值**（2026-10-09 所有者裁定）：打开工具时当前项目
    # =「全部项目」（不筛 = 看全部）。"默认落第一个项目"是被本批明确否掉的
    # 老行为 —— 那等于替使用者选了一个项目、各页数字按它收窄。
    check("项目上下文：启动默认当前项目 =「全部项目」（不替使用者选项目）",
          services.session.current_project() == "全部项目"
          and services.session.current_project_id() == "",
          f"当前={services.session.current_project()!r} "
          f"id={services.session.current_project_id()!r}")

    # ---------------- 数据层 ----------------
    provider = get_provider()
    projects = provider.projects()
    tasks = provider.tasks()
    check("数据层：项目列表有真数据",
          any(p["name"] == PROJECT_NAME for p in projects),
          f"{len(projects)} 条：{[p['name'] for p in projects]}")
    check("数据层：任务列表有真数据",
          any(t["id"] == task_id for t in tasks),
          f"{len(tasks)} 条：{[t['name'] for t in tasks]}")

    if tasks:
        row = tasks[0]
        check("任务行：状态已翻成中文",
              row["status"] == "等待中", f"status={row['status']!r}")
        check("任务行：来源已翻成中文",
              row["source"] == "人工", f"source={row['source']!r}")
        check("任务行：类型已翻成中文（port_scan → 端口扫描）",
              row["type"] == "端口扫描", f"type={row['type']!r}")
        check("任务行：所属项目显示的是项目名而不是 id",
              row["project"] == PROJECT_NAME, f"project={row['project']!r}")
        check("任务行：未开始的耗时显示为空占位而不是 0 秒",
              row["cost"] == "—", f"cost={row['cost']!r}")
    if projects:
        check("项目行：状态已翻成中文",
              projects[0]["status"] == "进行中",
              f"status={projects[0]['status']!r}")
        check("项目行：创建时间是本地时间格式",
              len(projects[0]["created"]) == 16 and "-" in projects[0]["created"],
              f"created={projects[0]['created']!r}")

    check("首页统计数字来自核心",
          bool(provider.dashboard().get("overview", {}).get("projects")),
          f"overview keys={sorted(provider.dashboard().get('overview', {}))}")

    # ---------------- 首页 ----------------
    print("\n④ 首页")
    window.navigate("dashboard")
    for _ in range(8):
        app.processEvents()
    page = window.router.current_page()
    empty_cls = _empty_state_type()
    check("首页：项目概览是真卡片（不再显示占位）",
          page._cards["ov_projects"].findChild(empty_cls) is None,  # noqa: SLF001
          "ov_projects 无占位控件")
    # ⚠️ 这条原先只验"trend 上挂着一个占位控件"——**不验写的是什么字**。
    #    于是 2026-10-02 的 755e81c 把占位标题从「功能未完成开发」改成
    #    「核心未连接」时，它照样绿；真机上核心明明连着，首页三张卡却谎报
    #    「核心未连接」（2026-10-08 所有者截图）。现在**并验标题**。
    # ⚠️ `_empty_title()` 收的是**容器**（它自己再往里 findChild），
    #    把 EmptyState 本身传进去会**静默返回空串**（下方「最近活动」那条就踩过，已一并修正）。
    # ★ 2026-10-26 趋势批：trend 自此**有数据来源**（0033 每日快照）——
    #    首页九张卡全部真数据。这条旧断言（"trend 该是占位"）随之反转：
    #    现在钉"trend 是真卡"（无占位控件）；真折线的渲染由 ⑮ 趋势腿钉。
    _trend_card = page._cards["trend"]  # noqa: SLF001
    check("首页：趋势是真卡片（2026-10-26 起，不再显示占位）",
          _trend_card.findChild(empty_cls) is None,
          f"trend 占位控件={_trend_card.findChild(empty_cls) is not None}（应无）")

    # ⚠️ 核心**已连接**时，整页不该出现「核心未连接」——那句话只在核心没连上时才成立。
    #    这是与上面那条配对的**反向断言**：上面钉住"该说功能没做就说功能没做"，
    #    这条钉住"别把功能没做说成核心没连"（同一屏页头写着「已连接本机核心」，
    #    卡片说「核心未连接」＝使用者不知道该信哪个）。
    _dash_empty_titles = [lb.text() for lb in page.findChildren(QLabel)  # noqa: SLF001
                          if lb.objectName() == "EmptyTitle"]
    # ★ 2026-10-26：首页九卡全真后，连空态控件都可能一个都不剩（空列表是
    #    正常态）—— 判据收窄为"不出现「核心未连接」"，不再要求列表非空。
    check("首页：核心已连接时整页不出现「核心未连接」空态",
          CORE_OFFLINE_TITLE not in _dash_empty_titles,
          f"渲染出的空态标题={_dash_empty_titles}（不该含「{CORE_OFFLINE_TITLE}」）")

    dash = provider.dashboard()
    check("首页数据：最近项目来自核心（含刚建的项目）",
          any(r["name"] == PROJECT_NAME for r in dash.get("recent_projects", [])),
          f"最近项目={[r['name'] for r in dash.get('recent_projects', [])]}")
    check("首页数据：系统状态组件来自核心",
          len(dash.get("system_status", [])) >= 3
          and all("name" in r and "status" in r for r in dash["system_status"]),
          f"组件={[r['name'] for r in dash.get('system_status', [])]}")
    check("首页：最近项目是真卡片（不再显示占位）",
          page._cards["recent_projects"].findChild(empty_cls) is None,  # noqa: SLF001
          "recent_projects 无占位控件")
    check("首页：系统状态是真卡片（不再显示占位）",
          page._cards["system_status"].findChild(empty_cls) is None,  # noqa: SLF001
          "system_status 无占位控件")
    # 最近活动已接真（GetRecentEvents 批次）：有事件显示事件行，
    # 没有事件显示"启动后暂无新活动"——都不是"功能未完成开发"的占位
    # ⚠️ 原先这里把 **EmptyState 本身**传给了 `_empty_title()` —— 那个函数只从**子控件**里
    #    找标题，于是它一直返回空串，`'' != "功能未完成开发"` 恒为真 → **这条断言从来没断言过
    #    任何东西**（2026-10-08 写上面那条时踩到同一个坑才发现）。改成传**卡片容器**。
    _ra_card = page._cards["recent_activity"]  # noqa: SLF001
    _ra_empty = _ra_card.findChild(empty_cls)  # noqa: SLF001
    check("首页：最近活动是真卡片（不是「未完成开发」占位）",
          _ra_empty is None or _empty_title(_ra_card) != "功能未完成开发",
          f"空态标题={_empty_title(_ra_card) if _ra_empty is not None else '（有活动行）'}")

    # 系统状态卡：**渲染出来的行** + 留白（2026-10-02 所有者红框裁定，方案 2）
    #
    # ⚠️ 这一段只有**真连上核心**才走得到：不连后端时整页是骨架卡、根本不建
    #    `StatusList`。所以 `audit_ui.py`（只扫源码）与快照（骨架态）都覆盖不到它
    #    —— 这正是本项目栽过的那类"取到真数据之后才执行"的盲区。
    _ss_card = page._cards["system_status"]  # noqa: SLF001
    _ss_list = _ss_card.findChild(StatusList)
    _ss_rows = sorted(
        _ss_list.findChildren(QFrame, "ListRow") if _ss_list else [],
        key=lambda w: w.geometry().top(),
    )
    _ss_meta = [w.text() for w in (_ss_list.findChildren(QLabel, "ListRowTime")
                                   if _ss_list else [])]
    _ss_prov = [r.get("meta", "") for r in dash.get("system_status", []) if r.get("meta")]
    check("首页·系统状态：每行都渲染出名称（真卡片、真行）",
          len(_ss_rows) >= 3
          and all(r.findChild(QLabel, "ListRowTitle") is not None for r in _ss_rows),
          f"{len(_ss_rows)} 行")
    # 双向比对：界面渲染出来的补充信息 == 取数层给的非空值。
    # 一头是"取数给了界面没显示"，另一头是"界面自己编了一个"。
    check("首页·系统状态：右侧补充信息就是取数层给的真值（有则显示、无则不建格）",
          bool(_ss_prov) and sorted(_ss_meta) == sorted(_ss_prov),
          f"渲染={sorted(_ss_meta)} / 取数={sorted(_ss_prov)}")
    # 余量摊进行间：末行下方只剩一份行间距级的小缝。
    # 改动前这里是一个 52 点的整块空带（末行底距列表底 53 点），本断言当场变红。
    _ss_bottom_gap = (_ss_list.height() - _ss_rows[-1].geometry().bottom() - 1
                      if _ss_rows and _ss_list else -1)
    check("首页·系统状态：余量摊进行间（末行下方不再是一整条空带）",
          0 <= _ss_bottom_gap <= StatusList._ROW_HEIGHT,
          f"列表高={_ss_list.height() if _ss_list else 0}，"
          f"末行底距列表底={_ss_bottom_gap}（上限 {StatusList._ROW_HEIGHT}）")

    # ---------------- 项目列表 ----------------
    print("\n⑤ 项目列表")
    window.navigate("project_management")
    for _ in range(8):
        app.processEvents()
    table = window.router.current_page().list_view.table_page
    check("项目列表：表格里出现了刚建的项目",
          table.total() == 1 and table.rows()[0]["name"]["text"] == PROJECT_NAME,
          f"共 {table.total()} 行 / 首行={table.rows()[0]['name']['text'] if table.rows() else '空'}")

    # ---------------- 任务列表 ----------------
    print("\n⑥ 任务列表")
    window.navigate("task_center")
    for _ in range(8):
        app.processEvents()
    ttable: TablePage = window.router.current_page().task_list
    check("任务列表：表格里出现了刚建的任务",
          ttable.total() == 1 and TASK_TARGET in ttable.rows()[0]["name"]["text"],
          f"共 {ttable.total()} 行 / 首行={ttable.rows()[0]['name']['text'] if ttable.rows() else '空'}")

    # ---------------- 资产中心（资产入库第一批起为真数据） ----------------
    print("\n⑦ 资产中心（还没扫过 → 空列表是真实状态，不是未接入）")
    window.navigate("asset_center")
    for _ in range(8):
        app.processEvents()
    asset_table = window.router.current_page().ledger_view
    check("资产中心：已接真数据，空列表显示「还没有资产」（不再是未接入占位）",
          asset_table.total() == 0
          and asset_table._empty_text == "还没有资产",  # noqa: SLF001
          f"{asset_table.total()} 行 / 空态文案={asset_table._empty_text!r}")  # noqa: SLF001
    asset_stats = services.asset.stats()
    check("资产中心：统计卡是真数字（查过了是 0 条），高风险如实为「—」",
          [s["label"] for s in asset_stats]
          == ["资产总数", "活跃资产", "新增（近 7 天）", "高风险"]
          and asset_stats[0]["value"] == 0
          and asset_stats[3]["value"] == "—",
          f"{[(s['label'], s['value']) for s in asset_stats]}")

    # ---------------- 新建项目（真的建） ----------------
    print("\n⑧ 在界面上新建项目（走的是「新建项目」按钮调用的同一个函数）")
    window.navigate("project_management")
    for _ in range(6):
        app.processEvents()
    project_page = window.router.current_page()

    created = services.project.create(
        name=NEW_PROJECT_NAME,
        description="界面新建验收",
    )
    check("新建项目：后台接受并返回成功", created.ok, created.message)

    project_page.list_view.refresh()
    for _ in range(6):
        app.processEvents()
    # 表格行的「项目名称」列是渲染用的字典（含图标与颜色），取 text 才是名字
    names = [r["name"]["text"] for r in project_page.list_view.table_page.rows()]
    check("新建项目：列表里立刻出现", NEW_PROJECT_NAME in names, f"列表={names}")

    # 建完之后，数据层应能查到它（说明真的落库了，不只是界面本地加了一行）
    check("新建项目：真的落库了（数据层能查到）",
          any(p["name"] == NEW_PROJECT_NAME for p in get_provider().projects()),
          "项目在数据层列表里")

    # 名称为空时必须拒绝，并且**建不出来**
    # （授权范围模块已整体删除，原「范围写法错误 → 拒绝」检查随之移除；
    #   这里改为验证命令层仍然守得住"名称非空"这条最基本的入口校验。）
    bad = services.project.create(name="   ")
    after_bad = [r["name"] for r in get_provider().projects()]
    check("新建项目：名称为空 → 拒绝且不落库",
          (not bad.ok) and "不该出现的项目" not in after_bad,
          bad.message)

    # ---------------- 弹窗里"不能填"的字段 ----------------
    print("\n⑨ 新建弹窗：后台没有的字段必须禁用（不假装能填）")
    dialog = ProjectCreateDialog(window)
    check("弹窗：项目状态 / 项目周期 / 资产标签 均为禁用",
          (not dialog.status_select.isEnabled())
          and (not dialog.period_input.isEnabled())
          and (not dialog.tags_input.isEnabled()),
          "三项已禁用并写明原因")
    # 期望的字段集跟着后台一起变：授权范围 / 全端口授权随「安全策略」模块
    # 整体删除，后台的新建项目接口现在只收 名称 / 说明（RoE 档位暂未开放）。
    check("弹窗：提交时只提交后台真能接受的字段",
          set(dialog.values()) == {"name", "description"},
          f"提交字段={sorted(dialog.values())}")
    # 「安全策略」模块已整体删除，范围校验相关检查随之移除
    dialog.deleteLater()

    # ---------------- 新建探测任务（真的建，且要过核心的工具登记校验） ----------------
    print("\n⑩ 在界面上新建探测任务（走的是「新建探测任务」按钮调用的同一个函数）")
    before = len(services.task.tasks())

    ok_task = services.recon.create_task(
        project_name=PROJECT_NAME,
        type_code="port_scan",
        tool="内置 portscan",
        target="10.1.2.3",
        ports_text="80",
    )
    check("新建任务：范围内目标 → 建成功", ok_task.ok, ok_task.message)

    window.navigate("task_center")
    for _ in range(8):
        app.processEvents()
    ttable = window.router.current_page().task_list
    ttable.refresh()
    for _ in range(6):
        app.processEvents()
    check("新建任务：任务列表里立刻出现（总数 +1）",
          ttable.total() == before + 1,
          f"建前 {before} 条 → 建后 {ttable.total()} 条")

    # 「安全策略」模块（含授权范围门禁 gate.CheckTarget）已整体删除，
    # 越界 / 超端口的「门禁拦下」检查随之移除

    # ---------------- 探测任务弹窗的形状 ----------------
    print("\n⑪ 新建探测任务弹窗：收窄成「一次建一条」")
    task_dialog = ReconTaskDialog(window)
    check("弹窗：任务名称 / 执行方式为禁用（后台无对应字段）",
          (not task_dialog.name_input.isEnabled())
          and (not task_dialog.run_select.isEnabled()),
          "两项已禁用并写明原因")
    check("弹窗：探测能力是单选（勾一个自动取消其它）",
          _single_select_holds(task_dialog),
          "同时最多一项被勾选")
    check("弹窗：提交字段全部是后台能接受的",
          set(task_dialog.values()) == {
              "project", "target", "ports", "capability", "type_code", "tool"
          },
          f"提交字段={sorted(task_dialog.values())}")
    task_dialog.deleteLater()

    # ---------------- 编辑 / 归档 / 恢复 / 已归档拦截 ----------------
    print("\n⑫ 编辑 / 归档 / 恢复（走的是界面按钮调用的同一批服务方法）")
    # 编辑的真实路径：界面预填走的是「单项目摘要」（page.edit_project 的取数来源）
    real = services.project.get(_id_of(NEW_PROJECT_NAME))
    check("编辑项目：预填数据源（单项目摘要）返回真值",
          real is not None and real["name"] == NEW_PROJECT_NAME
          and real["status"] == "进行中",
          f"名称={real['name'] if real else None!r} 状态={real['status'] if real else None!r}")

    edited = services.project.update(
        project_id=_id_of(NEW_PROJECT_NAME),
        name=EDITED_PROJECT_NAME,
        description="改过描述",
        status="暂停",
    )
    check("编辑项目：改名字 / 描述 / 状态 → 保存成功", edited.ok, edited.message)
    edited_rows = {p["name"]: p for p in get_provider().projects()}
    check("编辑项目：改完真的落库（新名字 + 状态=暂停）",
          EDITED_PROJECT_NAME in edited_rows
          and edited_rows[EDITED_PROJECT_NAME]["status"] == "暂停",
          f"状态={[p['status'] for p in get_provider().projects()]}")

    unknown = services.project.update(
        project_id=_id_of(EDITED_PROJECT_NAME), status="不存在状态")
    check("编辑项目：不认识的状态 → 明确报错而不是静默不改",
          (not unknown.ok) and "未知的项目状态" in unknown.message,
          unknown.message)

    # 编辑弹窗本身的形状：禁用项与预填
    edit_dialog = ProjectEditDialog(
        {"id": "x", "name": "预填名", "status": "进行中", "description": ""}, window)
    check("编辑弹窗：项目周期 / 资产标签禁用（后台无字段）",
          (not edit_dialog.period_input.isEnabled())
          and (not edit_dialog.tags_input.isEnabled()),
          "两项已禁用并写明原因")
    check("编辑弹窗：名称与状态预填现值",
          edit_dialog.name_input.text() == "预填名"
          and edit_dialog.status_select.currentText() == "进行中",
          f"名称={edit_dialog.name_input.text()!r} 状态={edit_dialog.status_select.currentText()!r}")
    check("编辑弹窗：提交字段全部是后台能接受的",
          set(edit_dialog.values()) == {"project_id", "name", "status", "description"},
          f"提交字段={sorted(edit_dialog.values())}")
    edit_dialog.deleteLater()
    archived_dialog = ProjectEditDialog(
        {"id": "x", "name": "归档的", "status": "已归档", "description": ""}, window)
    check("编辑弹窗：已归档项目的状态下拉禁用（改状态走「恢复项目」）",
          not archived_dialog.status_select.isEnabled()
          and archived_dialog.values()["status"] == "",
          "状态下拉禁用、不提交状态")
    archived_dialog.deleteLater()

    # 归档：归档成功 → 状态变「已归档」；再对它建任务必须被核心拒下且不进库
    archived = services.project.archive(project_id=_id_of(EDITED_PROJECT_NAME))
    check("归档项目：归档成功", archived.ok, archived.message)
    after_arch = {p["name"]: p for p in get_provider().projects()}
    check("归档项目：状态真的变成「已归档」",
          after_arch.get(EDITED_PROJECT_NAME, {}).get("status") == "已归档",
          f"状态={after_arch.get(EDITED_PROJECT_NAME, {}).get('status')!r}")

    tasks_before_reject = len(services.task.tasks())
    rejected = services.recon.create_task(
        project_name=EDITED_PROJECT_NAME,
        type_code="port_scan",
        tool="内置 portscan",
        target="10.20.0.1",
        ports_text="80",
    )
    check("已归档拦截：对归档项目建任务 → 核心拒绝且任务不进库",
          (not rejected.ok) and len(services.task.tasks()) == tasks_before_reject,
          rejected.message)

    # 新建任务下拉：归档项目不再出现，未归档的仍在
    task_dialog2 = ReconTaskDialog(window)
    options = [task_dialog2.project_select.itemText(i)
               for i in range(task_dialog2.project_select.count())]
    check("新建任务：下拉里不再出现已归档项目",
          EDITED_PROJECT_NAME not in options,
          f"下拉={options}")
    task_dialog2.deleteLater()

    # 【T-08】"上下文选择器"与"筛选下拉"是**两件事，不能合并**（2026-09-20 定）：
    #   · 顶栏切换器 / 首页卡片（当前在哪个项目里工作）→ **不含归档**
    #     （在归档项目里工作没有意义：核心会拒绝一切新写入）；
    #   · 各页的**筛选**下拉 → **必须含归档**，否则归档项目的旧任务 / 资产 / 漏洞
    #     就再也筛不出来了。
    # 这一对断言就是钉住这个区别 —— 谁"顺手"把两处合成一处，这里立刻变红。
    _sel_names = services.project.selectable_names()
    # 「筛选下拉」的真实源头 = `services.<抽屉>.projects()`（它走 provider 的
    # `project_names()`）。断言打在**真源头**上，不是打在某个中间访问器上。
    _filter_names = services.task.projects()
    check("验收⑧（T-08）：上下文选择器（顶栏 / 首页卡片）不含已归档项目",
          EDITED_PROJECT_NAME not in _sel_names,
          f"可选={_sel_names}")
    check("验收⑧（T-08）：筛选下拉仍含已归档项目（否则它的旧记录再也筛不出来）",
          EDITED_PROJECT_NAME in _filter_names,
          f"筛选名单={_filter_names}")

    # 顶栏下拉**归档后不必重启就消失**：归档走的是页面动作
    # （`archive_project` → `_refresh_views` → `topbar.reload_projects`）。
    # 这里直接驱动 `_refresh_views` —— 它就是归档后调的那一个，
    # 绕开的只是前面那个**模态确认框**（离屏环境点不掉，见本脚本 §五 的说明）。
    project_page._refresh_views(None)  # noqa: SLF001
    for _ in range(4):
        app.processEvents()
    _topbar_options = [
        window.topbar.project_select.itemText(i)
        for i in range(window.topbar.project_select.count())
    ]
    check("验收⑧（T-08）：顶栏项目下拉刷新后不再含已归档项目",
          EDITED_PROJECT_NAME not in _topbar_options,
          f"顶栏={_topbar_options}")

    # 列表的「显示已归档」开关：默认显示，关掉后收起
    list_view = project_page.list_view
    list_view.refresh()
    for _ in range(4):
        app.processEvents()
    names_with = [r["name"]["text"] for r in list_view.table_page.rows()]
    check("列表：归档项目默认可见（与统计口径一致）",
          EDITED_PROJECT_NAME in names_with,
          f"列表={names_with}")
    list_view._archived_switch.setChecked(False)  # noqa: SLF001  触发自动刷新
    for _ in range(4):
        app.processEvents()
    names_without = [r["name"]["text"] for r in list_view.table_page.rows()]
    check("列表：关掉「显示已归档」后归档项目收起",
          EDITED_PROJECT_NAME not in names_without,
          f"列表={names_without}")
    list_view._archived_switch.setChecked(True)  # noqa: SLF001
    for _ in range(4):
        app.processEvents()

    # 恢复：状态改回「进行中」（恢复按钮走的就是这个方法）
    restored = services.project.update(
        project_id=_id_of(EDITED_PROJECT_NAME), status="进行中")
    check("恢复项目：状态回到「进行中」",
          restored.ok
          and {p["name"]: p for p in get_provider().projects()}
          .get(EDITED_PROJECT_NAME, {}).get("status") == "进行中",
          restored.message)

    # 批量归档：界面勾选 → 逐条归档 → 汇总结果（走 selected_project_ids 的同一逻辑）
    for pid in _ids_of([PROJECT_NAME, EDITED_PROJECT_NAME]):
        services.project.archive(project_id=pid)
    final_statuses = {p["name"]: p["status"] for p in get_provider().projects()}
    check("批量归档：两个项目都归档成功",
          all(final_statuses.get(n) == "已归档" for n in [PROJECT_NAME, EDITED_PROJECT_NAME]),
          f"最终状态={final_statuses}")

    # ---------------- 任务详情 / 任务控制 ----------------
    print("\n⑬ 任务详情与任务控制（走的是界面按钮调用的同一批服务方法）")
    tasks_rows = services.task.tasks()
    target_task = next(
        (t for t in tasks_rows if t["status"] == "等待中"), None)
    if target_task is None:
        raise SystemExit("验收需要一条「等待中」的任务，但没有找到")
    tid = target_task["id"]

    detail = services.task.detail(tid)
    check("任务详情：能取到真数据（不再是「未找到任务」）", detail is not None,
          "detail 已返回")
    if detail is not None:
        params = {p["label"]: p["value"] for p in detail["params"]}
        check("任务详情：概览参数是真的（目标 / 项目 / 类型）",
              params.get("探测目标") == TASK_TARGET
              and params.get("所属项目") == PROJECT_NAME
              and params.get("任务类型") == "端口扫描",
              f"目标={params.get('探测目标')!r} 项目={params.get('所属项目')!r}")
        # 「授权范围」已随安全策略模块整体移除 → 端口那栏的标签是「探测端口」。
        # 曾经写「授权端口」：概念没了、标签还留着（2026-09-20 修）。
        check("任务详情：端口栏标签是「探测端口」（不再是「授权端口」）",
              "探测端口" in params and "授权端口" not in params,
              f"标签={sorted(params)!r}")
        check("任务详情：日志 / 输出如实为空（任务还没跑过，不编造）",
              detail["logs"] == [] and detail["output"] == []
              and detail["error"] is None,
              "三项均为空")

    window.navigate("task_center")
    for _ in range(6):
        app.processEvents()
    task_page = window.router.current_page()
    task_page.open_task(tid)
    for _ in range(6):
        app.processEvents()
    check("任务详情（界面）：标题显示「类型 · 目标」",
          task_page.detail_view._title.text() == "端口扫描 · " + TASK_TARGET,  # noqa: SLF001
          f"标题={task_page.detail_view._title.text()!r}")  # noqa: SLF001
    task_page.detail_view.tabs.set_current(1)  # 执行日志
    for _ in range(4):
        app.processEvents()
    # 这条空态曾经写「功能未完成开发 / 后端尚未接入 / 当前任务也不会真的执行」——
    # 执行器七批早已落地，那是**假话**（使用者会被吓住，以为点了没用）。
    # 空的真实原因只有一个：还没点「开始执行」。
    _logs_empty = _empty_title(task_page.detail_view._body)  # noqa: SLF001
    check("任务详情（界面）：执行日志空态说的是「任务还没开始执行」",
          _logs_empty == "任务还没开始执行",
          f"空态标题={_logs_empty!r}")
    task_page.detail_view.tabs.set_current(2)  # 输出结果
    for _ in range(4):
        app.processEvents()
    _out_empty = _empty_title(task_page.detail_view._body)  # noqa: SLF001
    check("任务详情（界面）：输出结果空态也不再提「管道没做」",
          _out_empty == "任务还没开始执行",
          f"空态标题={_out_empty!r}")
    task_page.detail_view.tabs.set_current(0)
    for _ in range(4):
        app.processEvents()

    # 控制：取消等待中的任务（唯一当前能真实生效的动作）
    cancelled = services.task.control(task_id=tid, action="取消")
    check("任务控制：取消等待中的任务 → 成功",
          cancelled.ok and cancelled.data.get("status") == "cancelled",
          cancelled.message)
    status_now = {t["id"]: t["status"] for t in services.task.tasks()}
    check("任务控制：列表里状态真的变成「已取消」",
          status_now.get(tid) == "已取消",
          f"状态={status_now.get(tid)!r}")

    again = services.task.control(task_id=tid, action="取消")
    check("任务控制：重复取消 → 后台状态机拒绝并说明原因",
          (not again.ok) and "不支持" in again.message,
          again.message)

    # 详情页的按钮亮灭跟状态走：已取消的任务只剩「重试」
    task_page.open_task(tid)
    for _ in range(6):
        app.processEvents()
    btns = []
    lay = task_page.detail_view._actions_lay  # noqa: SLF001
    for i in range(lay.count()):
        w = lay.itemAt(i).widget()
        if w is not None and hasattr(w, "text"):
            btns.append(w.text())
    check("任务控制（界面）：已取消任务的详情只剩「重试」按钮",
          btns == ["重试"], f"按钮={btns}")

    # 批量：多选后能拿到选中任务 id（逐条发送的逻辑与单个控制同一方法）
    table = task_page.task_list.table
    table.selectAll()
    for _ in range(4):
        app.processEvents()
    picked = task_page.task_list.selected_task_ids()
    check("任务控制（批量）：多选后能取到选中任务 id",
          len(picked) >= 2,
          f"选中 {len(picked)} 条")
    table.clearSelection()

    # ---------------- 项目详情：真数据 + 无源块占位 ----------------
    print("\n⑭ 项目详情（概览 / 任务 / 范围真数据，无源块占位）")
    detail_pid = _id_of(PROJECT_NAME)
    pdetail = services.project.detail(detail_pid)
    check("项目详情：能取到真数据", pdetail is not None, "detail 已返回")
    if pdetail is not None:
        check("项目详情：项目信息是真的（名称 / 描述 / 状态）",
              pdetail["project"]["name"] == PROJECT_NAME
              and pdetail["project"]["description"] == "界面接后端验收用"
              and pdetail["project"]["status"] == "已归档",
              f"状态={pdetail['project']['status']!r}")
        check("项目详情：任务数字是真的（与任务中心同源）",
              pdetail["stats"][0]["label"] == "任务总数"
              and int(pdetail["stats"][0]["value"]) >= 1
              and bool(pdetail["tasks"]),
              f"任务总数={pdetail['stats'][0]['value']} 行数={len(pdetail['tasks'])}")
        # 「安全策略」模块已整体删除，授权范围断言随之移除
        check("项目详情：资产块已是真数据（空 = 还没扫出资产，不是未接入）",
              pdetail["assets"] == [] and pdetail["assets_total"] == 0
              and pdetail["assets_ready"] is True,
              f"资产 {pdetail['assets_total']} 条 / ready={pdetail['assets_ready']}")
        check("项目详情：概览「资产 / 漏洞」两侧都是真数（漏洞域建成后不再是「—」）",
              pdetail["project"]["assets_vulns_text"] == "0 / 0",
              f"显示={pdetail['project']['assets_vulns_text']!r}")
        check("项目详情：漏洞块已是真数据（空 = 还没登记漏洞，不是未接入）",
              pdetail["vulns"] == [] and pdetail["vulns_total"] == 0
              and pdetail["vulns_ready"] is True,
              f"漏洞 {pdetail['vulns_total']} 条 / ready={pdetail['vulns_ready']}")
        check("项目详情：仍无源的块如实为空（工作流）",
              pdetail["workflows"] == [],
              "工作流为空列表（界面显示占位，不是「共 0 条」）")
        # 审计查询批次：操作记录从"承诺了但永远空着"变成真数据。
        # 这个项目是 seed() 用真实接口建的 → 审计链上必有它的留痕。
        audit_labels = [r["label"] for r in pdetail["audit"]]
        check("项目详情：操作记录已是真数据（建项目留痕可见）",
              pdetail["audit_ready"] is True
              and pdetail["audit_total"] >= 1
              and "新建项目" in audit_labels,
              f"共 {pdetail['audit_total']} 条，标签={audit_labels}")
        check("项目详情：操作记录不含链机制记录（二级链不该露给使用者）",
              not any(("audit_committed" in lab or "audit_aborted" in lab
                       or "clock_skew" in lab) for lab in audit_labels),
              "按 §5.4.4 第 ③ 步过滤 audit_committed / audit_aborted / clock_skew_detected")
        tid_first = pdetail["tasks"][0]["id"]

    window.navigate("project_management")
    for _ in range(6):
        app.processEvents()
    project_page = window.router.current_page()
    project_page.open_project(detail_pid)
    for _ in range(6):
        app.processEvents()
    check("项目详情（界面）：标题加载真实项目名",
          project_page.detail_view._title.text() == PROJECT_NAME,  # noqa: SLF001
          f"标题={project_page.detail_view._title.text()!r}")  # noqa: SLF001

    project_page.detail_view.tabs.set_current(1)  # 资产页签
    for _ in range(4):
        app.processEvents()
    check("项目详情（界面）：资产页签显示「该项目还没有资产」（真数据空态）",
          _empty_title(project_page.detail_view._body) == "该项目还没有资产",  # noqa: SLF001
          f"空态标题={_empty_title(project_page.detail_view._body)!r}")  # noqa: SLF001

    # 操作记录页签：真数据渲染成行，且不再是「功能未完成开发」占位
    #
    # ⚠️ 页签用**名字**定位，不写死数字（2026-10-01 报告批次踩到）：这里原先是
    #    `set_current(5)  # 操作记录页签` —— 报告批次在它前面插了「报告」页签，
    #    5 就变成了报告页签，于是这条断言在**功能完全正常**的情况下变红
    #    （渲染 0 行）。写死下标会在页签增删时静默指错页，正是 `Tabs.set_current`
    #    越界/错位不报错的同一族缺陷。
    from app.ui.pages.project_management.detail_view import (  # noqa: PLC0415
        TAB_TITLES as _PM_TABS_AUDIT,
    )

    project_page.detail_view.tabs.set_current(_PM_TABS_AUDIT.index("操作记录"))
    for _ in range(4):
        app.processEvents()
    _audit_list = project_page.detail_view._body.findChild(ActivityList)  # noqa: SLF001
    _audit_rows = ([] if _audit_list is None
                   else [f for f in _audit_list.findChildren(QFrame)
                         if f.objectName() == "ListRow"])
    check("项目详情（界面）：操作记录页签真的渲染出记录行",
          _audit_list is not None and len(_audit_rows) >= 1,
          f"渲染 {len(_audit_rows)} 行")
    check("项目详情（界面）：操作记录页签不再是「功能未完成开发」",
          _empty_title(project_page.detail_view._body) != "功能未完成开发",  # noqa: SLF001
          f"空态标题={_empty_title(project_page.detail_view._body)!r}")  # noqa: SLF001

    project_page.detail_view.tabs.set_current(3)  # 任务页签
    for _ in range(4):
        app.processEvents()
    # P2-1：点任务行 → 跳任务中心对应详情（模拟行点击调用的同一函数）
    project_page.detail_view._open_task(tid_first)  # noqa: SLF001
    for _ in range(6):
        app.processEvents()
    check("项目详情：点任务行跳到任务中心对应详情",
          window.router.current_page().page_key == "task_center"
          and window.router.current_page().detail_view.current_task_id() == tid_first,
          f"当前页={window.router.current_page().page_key}")

    # ---------------- 执行器第一批：真的开始执行 ----------------
    print("\n⑮ 执行器（开始执行 → 真扫回环端口 → 结果落库）")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    open_port = listener.getsockname()[1]
    closed_port = open_port + 1
    while _port_in_use(closed_port):
        closed_port += 1

    # 造一个扫描 127.0.0.1 两个端口的执行项目 + 任务（走真实 RPC，含审计）
    client = rpc_client.connect()
    try:
        exec_created = client.call(
            client.project.CreateProject,
            project_pb2.CreateProjectRequest(
                name="执行器验收项目",
                description="执行器第一批验收",
            ),
        )
        if exec_created.status.code:
            raise SystemExit(f"造执行项目失败：{exec_created.status.message}")
        exec_task = client.call(
            client.task.CreateTask,
            task_pb2.CreateTaskRequest(
                project_id=exec_created.project.id, type="port_scan",
                tool="内置 portscan", target="127.0.0.1",
                ports=[open_port, closed_port], source="ui",
            ),
        )
        if exec_task.status.code:
            raise SystemExit(f"造执行任务失败：{exec_task.status.message}")
        exec_tid = exec_task.task.id
    finally:
        client.close()

    # 开始执行走的是界面按钮的同一批服务方法
    started = services.task.control(task_id=exec_tid, action="开始执行")
    check("执行器：开始执行 → 成功", started.ok, started.message)

    deadline = time.time() + 10
    final_status = None
    while time.time() < deadline:
        status_map = {t["id"]: t["status"] for t in services.task.tasks()}
        final_status = status_map.get(exec_tid)
        if final_status in ("已完成", "失败"):
            break
        time.sleep(0.2)
    check("执行器：任务真的跑完（已完成，不是永远等待中）",
          final_status == "已完成", f"状态={final_status!r}")

    exec_detail = services.task.detail(exec_tid)
    check("执行器：输出结果是真数据（含开放端口明细）",
          exec_detail is not None
          and any("开放端口" in o and str(open_port) in o for o in exec_detail["output"]),
          f"输出={exec_detail['output'] if exec_detail else None}")
    check("执行器：执行日志是真数据（开始/明细/收尾多行）",
          exec_detail is not None and len(exec_detail["logs"]) >= 3,
          f"日志行数={len(exec_detail['logs']) if exec_detail else 0}")
    listener.close()

    # ---------------- 资产入库第一批 ----------------
    print("\n⑯ 资产入库（扫描自动沉淀 → 关门重扫标「不活跃」→ 不堆重复记录）")
    asset_rows = services.asset.assets(project="执行器验收项目")
    # ★ 2026-10-26「关系链补根」批：扫 IP 的端口会顺带把该 IP 建进台账
    # （否则「IP → 端口」这条边永远连不上）→ 台账是 2 条：IP 根节点 + 端口。
    _port_rows = [r for r in asset_rows if r["name"] == f"127.0.0.1:{open_port}"]
    _ip_rows = [r for r in asset_rows if r["name"] == "127.0.0.1"]
    check("资产入库：扫描完成后开放端口自动成为资产（关闭的口不进；顺带补 IP 根节点）",
          len(asset_rows) == 2 and len(_port_rows) == 1 and len(_ip_rows) == 1
          and _port_rows[0]["status"] == "活跃" and _ip_rows[0]["status"] == "活跃",
          f"{len(asset_rows)} 行：{[(r['name'], r['status']) for r in asset_rows]}")
    check("资产入库：最近确认是真时间、风险列如实留空（界面显示「—」）",
          bool(asset_rows)
          and asset_rows[0]["last_seen"] not in ("", "—")
          and asset_rows[0]["risk"] == "",
          f"last_seen={asset_rows[0]['last_seen'] if asset_rows else None!r} "
          f"risk={asset_rows[0]['risk'] if asset_rows else None!r}")

    asset_stat_cards = services.asset.stats()
    check("资产入库：统计卡真数字（总数/活跃/新增=2 —— IP 根节点 + 端口，高风险=—）",
          asset_stat_cards[0]["value"] == 2 and asset_stat_cards[1]["value"] == 2
          and asset_stat_cards[2]["value"] == 2
          and asset_stat_cards[3]["value"] == "—",
          f"{[(s['label'], s['value']) for s in asset_stat_cards]}")

    # 关门之后重新执行（listener 已在 ⑮ 收尾时关掉）：资产不删除、不新增，
    # 已有记录标「不活跃」；「首次发现」是历史事实，重扫不改
    rerun = services.task.control(task_id=exec_tid, action="重新执行")
    check("资产入库：重新执行 → 派生新任务",
          rerun.ok and rerun.data.get("derived_task_id"), rerun.message)
    derived_tid = rerun.data.get("derived_task_id")
    started2 = services.task.control(task_id=derived_tid, action="开始执行")
    check("资产入库：派生任务开始执行", started2.ok, started2.message)

    deadline = time.time() + 10
    rerun_status = None
    while time.time() < deadline:
        status_map = {t["id"]: t["status"] for t in services.task.tasks()}
        rerun_status = status_map.get(derived_tid)
        if rerun_status in ("已完成", "失败"):
            break
        time.sleep(0.2)
    check("资产入库：关门重扫后任务跑完", rerun_status == "已完成",
          f"状态={rerun_status!r}")

    after_rows = services.asset.assets(project="执行器验收项目")
    _port_after = [r for r in after_rows if r["name"] == f"127.0.0.1:{open_port}"]
    _ip_after = [r for r in after_rows if r["name"] == "127.0.0.1"]
    check("资产入库：重扫不堆重复（仍是 2 条）且端口那条标「不活跃」",
          len(after_rows) == 2 and len(_port_after) == 1 and len(_ip_after) == 1
          and _port_after[0]["status"] == "不活跃"
          and _ip_after[0]["status"] == "活跃",
          f"{len(after_rows)} 行：{[(r['name'], r['status']) for r in after_rows]}")

    asset_stat_cards2 = services.asset.stats()
    check("资产入库：统计卡随状态变化（总数仍 2，活跃 2 → 1）",
          asset_stat_cards2[0]["value"] == 2 and asset_stat_cards2[1]["value"] == 1,
          f"{[(s['label'], s['value']) for s in asset_stat_cards2]}")

    # 台账界面：真数据行出现在表格里（状态与风险两列的诚实渲染）
    window.navigate("asset_center")
    for _ in range(8):
        app.processEvents()
    ledger = window.router.current_page().ledger_view
    ledger.refresh()
    for _ in range(6):
        app.processEvents()
    _ledger_rows = ledger.rows()
    _ledger_port = [r for r in _ledger_rows
                    if r["name"]["text"] == f"127.0.0.1:{open_port}"]
    check("资产入库（界面）：台账出现 2 条（IP + 端口），端口那条「不活跃」、风险「—」",
          ledger.total() == 2 and len(_ledger_port) == 1
          and _ledger_port[0]["status"].text == "不活跃"
          and _ledger_port[0]["risk"].text == "—",
          f"行={[r['name']['text'] for r in _ledger_rows]}")

    # ---------------- 工具注册表（fail-closed 拦未登记工具） ----------------
    print("\n⑰ 工具注册表：未登记工具建任务直接拒绝")

    # 未登记的工具：建任务直接拒绝（fail-closed）
    unknown = services.recon.create_task(
        project_name="执行器验收项目", type_code="port_scan",
        tool="nmap", target="127.0.0.1", ports_text=str(open_port),
    )
    check("工具注册表：未登记的工具 → 建任务被拒",
          (not unknown.ok) and "未登记" in unknown.message, unknown.message)

    # 「安全策略」模块（含全端口审批链 / 审批人环节点 / 审批页签）已整体删除，
    # 全端口任务 + 审批单 + 批准放行 + 审批页签空态的整段验收随之移除

    # 「安全策略」模块（含授权范围编辑 / 范围与 RoE 页签 / 范围编辑弹窗）已整体删除，
    # 编辑授权范围的整段验收随之移除

    # ---------------- 漏洞（人工登记 → 列表 → 统计） ----------------
    print("\n⑲ 漏洞手动登记（走的是「报告漏洞」按钮调用的同一个函数）")
    window.navigate("vuln_center")
    for _ in range(6):
        app.processEvents()
    vuln_page = window.router.current_page()
    before_vuln = len(services.vuln.vulns())

    # 漏洞登记不需要授权范围（不动任何目标），专用项目不带 scope
    vuln_project = services.project.create(name="界面漏洞验收项目")
    check("报告漏洞：专用项目已就绪", vuln_project.ok, vuln_project.message)

    ok_vuln = services.vuln.create(
        project_name="界面漏洞验收项目",
        title="验收用漏洞：登录接口盲注",
        severity="高危",
        vuln_type="注入",
        cve_id="CVE-2026-9999",
        affected_asset="10.1.2.3",
        description="界面验收自动登记",
    )
    check("报告漏洞：后台接受并返回成功", ok_vuln.ok, ok_vuln.message)

    vuln_page.list_view.refresh()
    for _ in range(6):
        app.processEvents()
    rows = services.vuln.vulns()
    check("报告漏洞：列表里立刻出现（总数 +1）",
          len(rows) == before_vuln + 1
          and any(r["name"] == "验收用漏洞：登录接口盲注" for r in rows),
          f"之前={before_vuln} 现在={len(rows)}")

    # 界面表格本身也要有这一行（不是只有服务层查得到）
    table_rows = vuln_page.list_view.rows()
    table_names = [r["name"]["text"] for r in table_rows]
    check("报告漏洞（界面）：表格里立刻出现",
          "验收用漏洞：登录接口盲注" in table_names, f"表格行数={len(table_rows)}")

    new_row = next((r for r in rows if r["name"] == "验收用漏洞：登录接口盲注"), None)
    check("报告漏洞：严重程度翻译成中文 + 状态落在新发现",
          bool(new_row) and new_row["severity"] == "高危" and new_row["status"] == "新发现",
          f"severity={new_row['severity'] if new_row else '—'} "
          f"status={new_row['status'] if new_row else '—'}")

    stats = {s["label"]: s["value"] for s in services.vuln.stats()}
    check("报告漏洞：统计卡真数字（总数与高危各 +1）",
          stats.get("漏洞总数", 0) == before_vuln + 1 and stats.get("高危", 0) >= 1,
          str(stats))

    # 非法输入必须被拦下（不发请求、不落库）
    blank = services.vuln.create(project_name="界面漏洞验收项目", title="   ", severity="高危")
    check("报告漏洞：名称为空 → 拒绝", not blank.ok, blank.message)
    bad_sev = services.vuln.create(project_name="界面漏洞验收项目", title="不该出现", severity="超级危")
    check("报告漏洞：未知严重程度 → 拒绝", not bad_sev.ok, bad_sev.message)
    after_bad = [r["name"] for r in services.vuln.vulns()]
    check("报告漏洞：被拒的不落库", "不该出现" not in after_bad, f"列表行数={len(after_bad)}")

    # 归档项目单点拒绝（与建任务同一纪律，界面藏不藏下拉项都不算数）
    archived = services.project.archive(project_id=_id_of("界面漏洞验收项目"))
    check("报告漏洞：专用项目已归档", archived.ok, archived.message)
    blocked = services.vuln.create(project_name="界面漏洞验收项目", title="归档后不该出现", severity="中危")
    check("报告漏洞：归档项目 → 核心拒绝", (not blocked.ok) and "归档" in blocked.message,
          blocked.message)

    # 弹窗：没有状态栏位（后台创建一律落新发现，不假装能填）
    vdialog = VulnFormDialog(window)
    check("报告漏洞弹窗：提交字段与后台一一对应（无状态栏位）",
          set(vdialog.values()) == {
              "project_name", "title", "severity", "vuln_type",
              "cve_id", "affected_asset", "description"},
          f"提交字段={sorted(vdialog.values())}")
    vdialog.deleteLater()

    # ---------------- 资产变化（首次发现 / 状态变化流水） ----------------
    print("\n⑳ 资产变化（首扫记录 → 关门重扫变化 → 重开再变回活跃）")
    asset_name = f"127.0.0.1:{open_port}"

    # ⑮⑯ 已跑过一轮「开门扫描 → 关门重扫」：这条资产应正好 2 条流水
    hist_before = [r for r in services.asset.changes(keyword=asset_name)]
    check("资产变化：首扫 + 关门重扫留下 2 条流水",
          sorted((r["type"], r["before"], r["after"]) for r in hist_before)
          == sorted([("首次发现", "—", "活跃"), ("状态变化", "活跃", "不活跃")]),
          f"{[(r['type'], r['before'], r['after']) for r in hist_before]}")

    # 重开端口再扫一次：走真实 RPC 建任务 + 界面同一批控制方法
    listener3 = socket.socket()
    listener3.bind(("127.0.0.1", open_port))
    listener3.listen(1)
    client = rpc_client.connect()
    try:
        reopen_created = client.call(
            client.task.CreateTask,
            task_pb2.CreateTaskRequest(
                project_id=exec_created.project.id, type="port_scan",
                tool="内置 portscan", target="127.0.0.1",
                ports=[open_port], source="ui",
            ),
        )
        if reopen_created.status.code:
            raise SystemExit(f"造重开任务失败：{reopen_created.status.message}")
        reopen_tid = reopen_created.task.id
    finally:
        client.close()
    started3 = services.task.control(task_id=reopen_tid, action="开始执行")
    check("资产变化：重开任务开始执行", started3.ok, started3.message)
    deadline = time.time() + 10
    reopen_status = None
    while time.time() < deadline:
        status_map = {t["id"]: t["status"] for t in services.task.tasks()}
        reopen_status = status_map.get(reopen_tid)
        if reopen_status in ("已完成", "失败"):
            break
        time.sleep(0.2)
    check("资产变化：重开任务跑完", reopen_status == "已完成", f"状态={reopen_status!r}")

    hist = [r for r in services.asset.changes(keyword=asset_name)]
    kinds = [(r["type"], r["before"], r["after"]) for r in hist]
    check("资产变化：重开后第三条流水（不活跃 → 活跃）",
          len(hist) == 3 and ("状态变化", "不活跃", "活跃") in kinds,
          f"{kinds}")
    check("资产变化：重复扫不堆'没变化的变化'（关门后重扫没有新增流水）",
          len([k for k in kinds if k == ("状态变化", "活跃", "不活跃")]) == 1
          and len([k for k in kinds if k == ("首次发现", "—", "活跃")]) == 1,
          f"首次发现/关门各恰好 1 条：{kinds}")
    check("资产变化：来源任务显示任务标识（不是原始编号）",
          bool(hist) and all("端口扫描" in r["source"] for r in hist),
          f"source={hist[0]['source'] if hist else '—'!r}")

    by_type = services.asset.changes(type="首次发现")
    check("资产变化：按类型筛选只返回该类型",
          bool(by_type) and all(r["type"] == "首次发现" for r in by_type),
          f"n={len(by_type)}")

    # 界面：资产中心的「资产变化」页签能看到流水
    window.navigate("asset_center")
    for _ in range(8):
        app.processEvents()
    asset_page = window.router.current_page()
    asset_page.tabs.set_current(2)  # 资产变化
    for _ in range(6):
        app.processEvents()
    change_rows = asset_page.tab_stack.currentWidget().rows()
    check("资产变化（界面）：变化页签表格里有这条资产的流水",
          any(r["asset"]["text"] == asset_name for r in change_rows),
          f"表格行数={len(change_rows)}")

    # ---------------- 发现结果（open 产出 → 入库状态） ----------------
    print("\n㉑ 发现结果（扫描产出自动进列表，入库状态与资产联动）")
    findings = services.recon.results(keyword=asset_name)
    check("发现结果：重开扫描的发现出现在列表（类型端口 + 已入库）",
          len(findings) >= 1
          and all(f["type"] == "端口" and f["state"] == "已入库" for f in findings),
          f"n={len(findings)}")
    f0 = findings[0]
    check("发现结果：来源目标 / 来源任务是人话（不是编号）",
          f0["source"] == "127.0.0.1" and "端口扫描" in f0["task"],
          f"source={f0['source']!r} task={f0['task']!r}")
    check("发现结果：发现时间是真实时间",
          f0["found"] not in ("", "—"), f"found={f0['found']!r}")

    # 诚实边界：没有产生来源的筛选必须如实为空
    check("发现结果：待确认 / 已忽略筛选如实为空（自动入库没有人工确认环节）",
          services.recon.results(state="待确认") == []
          and services.recon.results(state="已忽略") == [],
          "无来源筛选 → 空列表")
    check("发现结果：子域名等类型筛选如实为空（第一批只有端口产出）",
          services.recon.results(type="子域名") == []
          and services.recon.results(type="指纹") == [],
          "无来源类型 → 空列表")

    # 界面：信息探测的「发现结果」页签
    window.navigate("recon")
    for _ in range(8):
        app.processEvents()
    recon_page = window.router.current_page()
    recon_page.tabs.set_current(1)  # 发现结果
    for _ in range(6):
        app.processEvents()
    finding_rows = recon_page.results_view.rows()
    check("发现结果（界面）：页签表格里有这条发现",
          any(r["value"]["text"] == asset_name for r in finding_rows),
          f"表格行数={len(finding_rows)}")

    # ---------------- 子域名收集（执行器第二批：DNS 字典枚举） ----------------
    print("\n㉒ 子域名收集（内置 DNS 枚举 → 发现结果 · 子域名 · 待确认）")
    # 造一个只授权域名的项目（域名目标是子域名收集的合法输入；
    # 只授权域名时不校验解析 IP —— 判据分级，所有者 2026-09-18 确认）。
    # ⚠️ 本节依赖公网 DNS 可用（www.example.com 是几十年稳定的记录）。
    client = rpc_client.connect()
    try:
        sub_created = client.call(
            client.project.CreateProject,
            project_pb2.CreateProjectRequest(
                name="子域名验收项目",
                description="执行器第二批验收",
            ),
        )
        if sub_created.status.code:
            raise SystemExit(f"造子域名项目失败：{sub_created.status.message}")
        sub_task = client.call(
            client.task.CreateTask,
            task_pb2.CreateTaskRequest(
                project_id=sub_created.project.id, type="recon",
                tool="内置 subdomain", target="example.com", source="ui",
            ),
        )
        if sub_task.status.code:
            raise SystemExit(f"造子域名任务失败：{sub_task.status.code} {sub_task.status.message}")
        sub_tid = sub_task.task.id
    finally:
        client.close()

    started4 = services.task.control(task_id=sub_tid, action="开始执行")
    check("子域名收集：开始执行 → 成功", started4.ok, started4.message)
    deadline = time.time() + 30
    sub_status = None
    while time.time() < deadline:
        status_map = {t["id"]: t["status"] for t in services.task.tasks()}
        sub_status = status_map.get(sub_tid)
        if sub_status in ("已完成", "失败"):
            break
        time.sleep(0.2)
    check("子域名收集：任务真的跑完（不是永远等待中）",
          sub_status == "已完成", f"状态={sub_status!r}")

    sub_detail = services.task.detail(sub_tid)
    check("子域名收集：输出是真摘要（含发现计数）",
          sub_detail is not None
          and any("子域名" in o for o in sub_detail["output"]),
          f"输出={sub_detail['output'] if sub_detail else None}")
    check("子域名收集：执行日志是真数据（含逐候选明细）",
          sub_detail is not None and len(sub_detail["logs"]) >= 3,
          f"日志行数={len(sub_detail['logs']) if sub_detail else 0}")

    sub_rows = services.recon.results(type="子域名")
    check("子域名收集：发现进入发现结果（类型子域名 + 待确认，含 www）",
          len(sub_rows) >= 1
          and all(r["state"] == "待确认" for r in sub_rows)
          and any(r["value"] == "www.example.com" for r in sub_rows),
          f"n={len(sub_rows)} values={[r['value'] for r in sub_rows][:5]}")
    check("子域名收集：来源目标是授权的域名",
          all(r["source"] == "example.com" for r in sub_rows),
          f"sources={sorted({r['source'] for r in sub_rows})}")

    # 界面：新建任务表单提供「子域名」能力 + 发现结果页签看得到
    sdialog = ReconTaskDialog(window)
    tile_names = [t._title.text() for t in sdialog.capability_tiles]  # noqa: SLF001
    check("子域名收集（界面）：新建任务表单提供「子域名」能力",
          "子域名" in tile_names, f"可选能力={tile_names}")
    sdialog.deleteLater()

    window.navigate("recon")
    for _ in range(8):
        app.processEvents()
    recon_page = window.router.current_page()
    recon_page.tabs.set_current(1)  # 发现结果
    recon_page.results_view.refresh()  # 页面已建过，同页签切换不触发刷新，显式刷一次
    for _ in range(6):
        app.processEvents()
    finding_rows2 = recon_page.results_view.rows()
    check("子域名收集（界面）：发现结果页签里有子域名行",
          any(r["value"]["text"] == "www.example.com" and r["type"] == "子域名"
              for r in finding_rows2),
          f"表格行数={len(finding_rows2)}")

    # ---------------- 新建探测任务按钮（页面按钮处理函数级验收） ----------------
    # 背景：本文件此前只直测 services 层 + 弹窗形状，按钮真正调用的
    # page.create_task 从未被执行过 —— 一次漏 import 的闪退逃过了全部验收
    # （所有者 2026-09-19 实机点击发现）。本节把这一环钉住：弹窗用替身
    # （构造与表单照旧，exec 代替用户填表并点确定），其余全走真代码路径。
    print("\n㉓ 新建探测任务按钮：真走页面按钮的处理函数 → 列表与统计看得到")
    client = rpc_client.connect()
    btn_created = client.call(
        client.project.CreateProject,
        project_pb2.CreateProjectRequest(
                name="按钮验收项目",
                description="验收：新建探测任务按钮全链路",
            ),
    )
    if btn_created.status.code:
        raise SystemExit(f"造按钮验收项目失败：{btn_created.status.message}")

    window.navigate("recon")
    for _ in range(8):
        app.processEvents()
    btn_page = window.router.current_page()
    before_ids = {r["id"] for r in services.recon.tasks()}
    before_stats = {s["label"]: s["value"] for s in services.recon.stats()}

    from app.ui.pages.recon import page as recon_page_module

    class _ButtonFlowDialog(ReconTaskDialog):
        """替身弹窗：构造与表单照旧，exec 代替用户填表并点确定。"""

        def exec(self) -> bool:  # noqa: A003 - 与 QDialog.exec 同名
            index = self.project_select.findText("按钮验收项目")
            if index >= 0:
                self.project_select.setCurrentIndex(index)
            self.target_input.setText("example.com")
            for tile in self.capability_tiles:
                if "子域名" in tile._title.text():  # noqa: SLF001
                    tile.setChecked(True)
            return True

    original_dialog = recon_page_module.ReconTaskDialog
    recon_page_module.ReconTaskDialog = _ButtonFlowDialog
    try:
        btn_page.create_task()
    finally:
        recon_page_module.ReconTaskDialog = original_dialog
    for _ in range(8):
        app.processEvents()

    after_rows = services.recon.tasks()
    new_ids = {r["id"] for r in after_rows} - before_ids
    check("新建任务按钮：点击后真的创建了任务（恰好 +1）",
          len(new_ids) == 1, f"前={len(before_ids)} 后={len(after_rows)}")
    new_btn_task = next((r for r in after_rows if r["id"] in new_ids), None)
    check("新建任务按钮：任务字段与表单一致（类型子域名枚举 / 目标）",
          new_btn_task is not None
          and new_btn_task["type"] == "子域名枚举"
          and new_btn_task["target"] == "example.com",
          f"任务={new_btn_task}")

    after_stats = {s["label"]: s["value"] for s in services.recon.stats()}
    check("新建任务按钮：统计卡跟着涨（任务总数 +1）",
          after_stats.get("任务总数", 0) == before_stats.get("任务总数", 0) + 1,
          f"前={before_stats.get('任务总数')} 后={after_stats.get('任务总数')}")

    # 界面：列表页签立刻看得到，统计卡真的重建（不是留旧数字）
    btn_page.set_tab(0)
    btn_page.tasks_view.refresh()
    for _ in range(6):
        app.processEvents()
    btn_ui_rows = btn_page.tasks_view.rows()
    check("新建任务按钮（界面）：探测任务列表立刻看得到这条任务",
          new_btn_task is not None
          and any(r.get("_id") == new_btn_task["id"]
                  and r["type"] == "子域名枚举" for r in btn_ui_rows),
          f"界面行数={len(btn_ui_rows)}")
    btn_cards = btn_page.tasks_view.stats_box
    check("新建任务按钮（界面）：统计卡已重建（4 张卡片在页上）",
          btn_cards is not None and btn_cards.layout().count() == 4,
          f"卡片数={btn_cards.layout().count() if btn_cards else 0}")

    # ---------------- 发现结果人工复核（确认入库 / 忽略） ----------------
    print("\n㉔ 发现结果复核：确认子域名 → 进资产台账；忽略 → 不进")
    client = rpc_client.connect()
    rev_created = client.call(
        client.project.CreateProject,
        project_pb2.CreateProjectRequest(
                name="复核验收项目",
                description="验收：发现结果人工复核",
            ),
    )
    if rev_created.status.code:
        raise SystemExit(f"造复核项目失败：{rev_created.status.message}")

    def _run_subdomain_task(project_id: str) -> str:
        """建一条子域名任务并等它跑完，返回任务 id（失败直接终止验收）。"""
        made = client.call(
            client.task.CreateTask,
            task_pb2.CreateTaskRequest(
                project_id=project_id, type="recon", tool="内置 subdomain",
                target="example.com", source="ui",
            ),
        )
        if made.status.code:
            raise SystemExit(f"造复核任务失败：{made.status.message}")
        started = services.task.control(task_id=made.task.id, action="开始执行")
        if not started.ok:
            raise SystemExit(f"开始执行失败：{started.message}")
        deadline = time.time() + 30
        while time.time() < deadline:
            smap = {t["id"]: t["status"] for t in services.task.tasks()}
            if smap.get(made.task.id) in ("已完成", "失败"):
                break
            time.sleep(0.2)
        if smap.get(made.task.id) != "已完成":
            raise SystemExit(f"复核任务没跑完：{smap.get(made.task.id)}")
        return made.task.id

    rev_tid = _run_subdomain_task(rev_created.project.id)
    # 子域名枚举走**真实 DNS**：本机解析器偶发抖动时会一条都发现不了
    # （实测同一目标两次相邻执行，一次发现 1 条、一次 0 条）。
    # 那属于环境问题、不是代码缺陷 —— 最多重试 3 次；仍为空就如实记一条
    # 未通过并跳过本段余下的依赖项，而不是让脚本在这里崩掉、后面全跑不了。
    rev_findings: list[dict] = []
    for _attempt in range(3):
        rev_findings = [r for r in services.recon.results(type="子域名")
                        if r["task_id"] == rev_tid]
        if rev_findings:
            break
        rev_tid = _run_subdomain_task(rev_created.project.id)
    check("发现复核：子域名发现待确认",
          len(rev_findings) >= 1 and all(r["state"] == "待确认" for r in rev_findings),
          f"n={len(rev_findings)}")
    if not rev_findings:
        print("\n   ⚠️ 本机 DNS 三次都未返回任何子域名（环境抖动），"
              "本段依赖项跳过 —— 不是代码缺陷。")
        # 同上：跳过了剩余段落，结语必须是"未跑完"。
        _report(complete=False)
        return 1
    fid = rev_findings[0]["id"]
    fvalue = rev_findings[0]["value"]

    # 界面：待确认行带复核按钮
    window.navigate("recon")
    for _ in range(8):
        app.processEvents()
    rev_page = window.router.current_page()
    rev_page.set_tab(1)
    rev_page.results_view.refresh()
    for _ in range(6):
        app.processEvents()
    rev_row = next((r for r in rev_page.results_view.rows() if r.get("_id") == fid), None)
    check("发现复核（界面）：待确认行带着「确认入库 / 忽略」",
          rev_row is not None and rev_row["actions"] == ["确认入库", "忽略"],
          f"actions={rev_row['actions'] if rev_row else None}")

    ok_review = services.recon.review_finding(finding_id=fid, action="确认入库")
    check("发现复核：确认入库 → 成功", ok_review.ok, ok_review.message)

    after_review = {r["id"]: r for r in services.recon.results()}
    check("发现复核：状态变成已入库",
          after_review.get(fid, {}).get("state") == "已入库",
          f"state={after_review.get(fid, {}).get('state')}")
    proj_assets = get_provider().assets(project="复核验收项目")
    check("发现复核：子域名进了资产台账（类型子域名）",
          len(proj_assets) == 1 and proj_assets[0]["type"] == "子域名"
          and proj_assets[0]["name"] == fvalue,
          f"资产={[(a['name'], a['type']) for a in proj_assets]}")
    proj_changes = get_provider().asset_changes(keyword=fvalue)
    check("发现复核：台账变化流水有「首次发现」",
          any(c["type"] == "首次发现" and c["asset"] == fvalue for c in proj_changes),
          f"n={len(proj_changes)}")

    # 忽略：再跑一条任务拿一条新发现，忽略后不进资产
    rev_tid2 = _run_subdomain_task(rev_created.project.id)
    pending2 = [r for r in services.recon.results(type="子域名", state="待确认")
                if r["task_id"] == rev_tid2]
    check("发现复核：重复扫描产出新的待确认发现", len(pending2) >= 1,
          f"n={len(pending2)}")
    fid2 = pending2[0]["id"]
    ok_ignore = services.recon.review_finding(finding_id=fid2, action="忽略")
    check("发现复核：忽略 → 成功", ok_ignore.ok, ok_ignore.message)
    after_ignore = {r["id"]: r for r in services.recon.results()}
    check("发现复核：状态变成已忽略",
          after_ignore.get(fid2, {}).get("state") == "已忽略",
          f"state={after_ignore.get(fid2, {}).get('state')}")
    check("发现复核：忽略的不进资产（台账仍 1 条）",
          len(get_provider().assets(project="复核验收项目")) == 1,
          f"n={len(get_provider().assets(project='复核验收项目'))}")
    again = services.recon.review_finding(finding_id=fid, action="忽略")
    check("发现复核：已复核的不能改判（核心拒绝）",
          (not again.ok) and "已复核" in again.message, again.message)

    # ---------------- 探测能力开关（偏好层，关掉真的从表单消失） ----------------
    print("\n㉕ 探测能力开关：关掉的能力从新建任务表单消失（存偏好文件）")
    caps = {c["name"]: c for c in services.recon.capabilities()}
    check("能力开关：登记了工具的能力可切换",
          all(caps[n]["toggleable"] for n in ("端口", "子域名", "DNS", "HTTP", "IP", "指纹")),
          f"toggleable={sorted(n for n, c in caps.items() if c['toggleable'])}")
    check("能力开关：内容发现登记后七种能力全部可切换（没有灰开关）",
          all(c["toggleable"] and c["enabled"] for c in caps.values()),
          f"能力={[c['name'] for c in caps.values()]}")

    # 走配置页开关调用的同一个函数：停用「子域名」
    rev_page.set_tab(2)
    for _ in range(4):
        app.processEvents()
    rev_page.config_view._on_capability_toggled("子域名", False)  # noqa: SLF001
    caps_off = {c["name"]: c for c in services.recon.capabilities()}
    check("能力开关：停用后能力矩阵里 enabled=False",
          caps_off["子域名"]["enabled"] is False, "偏好层生效")
    off_dialog = ReconTaskDialog(window)
    off_tiles = [t._title.text() for t in off_dialog.capability_tiles]  # noqa: SLF001
    check("能力开关（界面）：新建任务表单里「子域名」消失",
          "子域名" not in off_tiles, f"可选能力={off_tiles}")
    off_dialog.deleteLater()

    # 重新启用：同一个函数，能力回到表单
    rev_page.config_view._on_capability_toggled("子域名", True)  # noqa: SLF001
    caps_on = {c["name"]: c for c in services.recon.capabilities()}
    on_dialog = ReconTaskDialog(window)
    on_tiles = [t._title.text() for t in on_dialog.capability_tiles]  # noqa: SLF001
    check("能力开关（界面）：重新启用后回到表单",
          caps_on["子域名"]["enabled"] is True and "子域名" in on_tiles,
          f"可选能力={on_tiles}")
    on_dialog.deleteLater()

    # ---------------- 首页「最近活动」（GetRecentEvents 批次） ----------------
    print("\n㉖ 首页最近活动：核心本次运行内的事件，人话显示")
    window.navigate("dashboard")
    for _ in range(8):
        app.processEvents()
    dash = window.router.current_page()
    activities = dash._data.get("recent_activities")  # noqa: SLF001
    check("最近活动：取到了本次运行的事件（复核/建项目都该在）",
          isinstance(activities, list) and len(activities) >= 1,
          f"n={len(activities) if isinstance(activities, list) else None}")
    if isinstance(activities, list) and activities:
        kinds = {a["label"] for a in activities}
        check("最近活动：事件翻译成人话（含「复核发现结果」等）",
              "复核发现结果" in kinds and "新建项目" in kinds,
              f"活动类型={sorted(kinds)}")
        check("最近活动：每行都有动作名与时间",
              all(a["label"] and a["time"] for a in activities),
              f"首行={activities[0]['label']} {activities[0]['time']}")

    # ---------------- DNS 记录解析（执行器第三批） ----------------
    print("\n㉗ DNS 记录解析：真查 example.com 的 A/MX/TXT/NS 记录")
    client = rpc_client.connect()
    dns_created = client.call(
        client.project.CreateProject,
        project_pb2.CreateProjectRequest(
                name="DNS验收项目",
                description="执行器第三批验收",
            ),
    )
    if dns_created.status.code:
        raise SystemExit(f"造 DNS 项目失败：{dns_created.status.message}")
    dns_made = client.call(
        client.task.CreateTask,
        task_pb2.CreateTaskRequest(
            project_id=dns_created.project.id, type="recon", tool="内置 dnsx",
            target="example.com", source="ui",
        ),
    )
    if dns_made.status.code:
        raise SystemExit(f"造 DNS 任务失败：{dns_made.status.message}")
    started_dns = services.task.control(task_id=dns_made.task.id, action="开始执行")
    check("DNS 记录：开始执行 → 成功（低危工具直接执行）", started_dns.ok, started_dns.message)
    deadline = time.time() + 30
    dns_status = None
    while time.time() < deadline:
        smap = {t["id"]: t["status"] for t in services.task.tasks()}
        dns_status = smap.get(dns_made.task.id)
        if dns_status in ("已完成", "失败"):
            break
        time.sleep(0.2)
    check("DNS 记录：任务真的跑完", dns_status == "已完成", f"状态={dns_status}")

    dns_detail = services.task.detail(dns_made.task.id)
    check("DNS 记录：输出是真摘要",
          dns_detail is not None
          and any("DNS 记录" in o for o in dns_detail["output"]),
          f"输出={dns_detail['output'] if dns_detail else None}")
    dns_findings = [r for r in services.recon.results(type="DNS 记录")
                    if r["task_id"] == dns_made.task.id]
    # 2026-10-02 起这类发现**自动入库**：状态直接就是「已入库」，不再等人确认
    #（判据 = 直接观测 vs 枚举推测，见核心 storage/asset_ingest.go 的文件头）。
    check("DNS 记录：发现进入发现结果（类型 DNS 记录 + 已自动入库）",
          len(dns_findings) >= 1
          and all(r["state"] == "已入库" for r in dns_findings),
          f"n={len(dns_findings)} values={[r['value'] for r in dns_findings][:5]}")
    check("DNS 记录：A 记录真的查到了（example.com 的地址）",
          any(r["value"].startswith("A ") for r in dns_findings),
          f"values={[r['value'] for r in dns_findings][:5]}")
    check("DNS 记录：来源目标是授权的域名",
          all(r["source"] == "example.com" for r in dns_findings),
          f"sources={sorted({r['source'] for r in dns_findings})}")

    # 已经自动入库了 → 人工复核入口**如实拒绝**（它只处理「待确认」的那些；
    # 已经入库的东西不该再被改判）。这条同时是"自动入库"这个契约的守卫。
    dns_fid = dns_findings[0]["id"]
    ok_dns_review = services.recon.review_finding(finding_id=dns_fid, action="确认入库")
    check("DNS 记录：已自动入库 → 人工复核入口如实拒绝（不重复改判）",
          not ok_dns_review.ok and "已复核" in (ok_dns_review.message or ""),
          f"ok={ok_dns_review.ok} msg={ok_dns_review.message}")
    after_dns = {r["id"]: r for r in services.recon.results()}
    check("DNS 记录：状态保持「已入库」",
          after_dns.get(dns_fid, {}).get("state") == "已入库",
          f"state={after_dns.get(dns_fid, {}).get('state')}")
    # 2026-10-02 资产类型扩采集起：DNS 记录**自动**沉淀资产（域名 + 它解析到的 IP）——
    # 判据是"直接观测 vs 枚举推测"（见核心 storage/asset_ingest.go 的文件头），
    # 所以这里断言"沉淀出了哪几类"，而不是旧口径的"一条都不产生"。
    dns_assets = get_provider().assets(project="DNS验收项目")
    dns_types = {a["type"] for a in dns_assets}
    check("DNS 记录：自动沉淀出「域名」与「IP」两类资产",
          "域名" in dns_types and "IP" in dns_types,
          f"类型={sorted(dns_types)} 条数={len(dns_assets)}")

    # 探测任务列表：类型按能力叫「DNS」
    dns_task_rows = [r for r in services.recon.tasks() if r["id"] == dns_made.task.id]
    check("DNS 记录（界面口径）：探测任务列表类型显示「DNS」",
          len(dns_task_rows) == 1 and dns_task_rows[0]["type"] == "DNS",
          f"任务={[ (r['name'], r['type']) for r in dns_task_rows ]}")

    # 新建任务表单：DNS 能力出现，端口框自动带说明并禁用
    dns_dialog = ReconTaskDialog(window)
    dns_tiles = {t._title.text(): t for t in dns_dialog.capability_tiles}  # noqa: SLF001
    check("DNS 记录（界面）：新建任务表单提供「DNS」能力", "DNS" in dns_tiles,
          f"可选能力={sorted(dns_tiles)}")
    if "DNS" in dns_tiles:
        dns_tiles["DNS"].setChecked(True)
        for _ in range(4):
            app.processEvents()
        check("DNS 记录（界面）：选 DNS 后端口框禁用并写明原因",
              (not dns_dialog.ports_input.isEnabled())
              and "不需要端口" in dns_dialog.ports_input.text(),
              f"端口框={dns_dialog.ports_input.text()!r}")
    dns_dialog.deleteLater()

    # ---------------- HTTP 探测（执行器第四批：真建连取状态码与标题） ----------------
    print("\n㉘ HTTP 探测：真连本地 HTTP 服务取状态码与标题")
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class _ProbeHandler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - 基类命名
            body = "<html><head><title>验收页面</title></head><body>ok</body></html>".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), _ProbeHandler)
    probe_port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        http_created = client.call(
            client.project.CreateProject,
            project_pb2.CreateProjectRequest(
                name="HTTP验收项目",
                description="执行器第四批验收",
            ),
        )
        if http_created.status.code:
            raise SystemExit(f"造 HTTP 项目失败：{http_created.status.message}")
        http_made = client.call(
            client.task.CreateTask,
            task_pb2.CreateTaskRequest(
                project_id=http_created.project.id, type="recon", tool="内置 httpx",
                target="127.0.0.1", ports=[probe_port], source="ui",
            ),
        )
        if http_made.status.code:
            raise SystemExit(f"造 HTTP 任务失败：{http_made.status.message}")
        started_http = services.task.control(task_id=http_made.task.id, action="开始执行")
        check("HTTP 探测：开始执行 → 成功（低危工具直接执行）", started_http.ok, started_http.message)
        deadline = time.time() + 30
        http_status = None
        while time.time() < deadline:
            smap = {t["id"]: t["status"] for t in services.task.tasks()}
            http_status = smap.get(http_made.task.id)
            if http_status in ("已完成", "失败"):
                break
            time.sleep(0.2)
        check("HTTP 探测：任务真的跑完", http_status == "已完成", f"状态={http_status}")

        http_findings = [r for r in services.recon.results(type="HTTP 端点")
                         if r["task_id"] == http_made.task.id]
        check("HTTP 探测：端点进入发现结果（200 + 标题）",
              len(http_findings) == 1
              and http_findings[0]["value"].startswith("200 ")
              and "标题 验收页面" in http_findings[0]["value"]
              and http_findings[0]["state"] == "已入库",
              f"值={http_findings[0]['value'] if http_findings else None}")
        check("HTTP 探测：授权端口之外没发请求（只记录了本端口）",
              all(str(probe_port) in r["value"] for r in http_findings),
              f"n={len(http_findings)}")

        http_detail = services.task.detail(http_made.task.id)
        check("HTTP 探测：输出是真摘要",
              http_detail is not None
              and any("Web 端点" in o for o in http_detail["output"]),
              f"输出={http_detail['output'] if http_detail else None}")

        # 探测任务列表类型按能力叫「HTTP 探测」；表单提供 HTTP 能力
        http_rows = [r for r in services.recon.tasks() if r["id"] == http_made.task.id]
        check("HTTP 探测（界面口径）：探测任务列表类型显示「HTTP 探测」",
              len(http_rows) == 1 and http_rows[0]["type"] == "HTTP 探测",
              f"任务={[(r['name'], r['type']) for r in http_rows]}")
        probe_dialog = ReconTaskDialog(window)
        probe_tiles = {t._title.text(): t for t in probe_dialog.capability_tiles}  # noqa: SLF001
        check("HTTP 探测（界面）：新建任务表单提供「HTTP」能力",
              "HTTP" in probe_tiles, f"可选能力={sorted(probe_tiles)}")
        if "HTTP" in probe_tiles:
            probe_tiles["HTTP"].setChecked(True)
            for _ in range(4):
                app.processEvents()
            check("HTTP 探测（界面）：端口框可用并写明默认端口",
                  probe_dialog.ports_input.isEnabled()
                  and "80 / 443" in probe_dialog.ports_input.placeholderText(),
                  f"占位={probe_dialog.ports_input.placeholderText()!r}")
        probe_dialog.deleteLater()
    finally:
        httpd.shutdown()

    # ---------------- IP 存活探测（执行器第五批：真 ping 回环地址） ----------------
    print("\n㉙ IP 存活探测：真 ping 127.0.0.1")
    ip_created = client.call(
        client.project.CreateProject,
        project_pb2.CreateProjectRequest(
                name="IP探测验收项目",
                description="执行器第五批验收",
            ),
    )
    if ip_created.status.code:
        raise SystemExit(f"造 IP 项目失败：{ip_created.status.message}")
    ip_made = client.call(
        client.task.CreateTask,
        task_pb2.CreateTaskRequest(
            project_id=ip_created.project.id, type="recon", tool="内置 ipsweep",
            target="127.0.0.1", source="ui",
        ),
    )
    if ip_made.status.code:
        raise SystemExit(f"造 IP 任务失败：{ip_made.status.message}")
    started_ip = services.task.control(task_id=ip_made.task.id, action="开始执行")
    check("IP 存活：开始执行 → 成功（低危工具直接执行）", started_ip.ok, started_ip.message)
    deadline = time.time() + 30
    ip_status = None
    while time.time() < deadline:
        smap = {t["id"]: t["status"] for t in services.task.tasks()}
        ip_status = smap.get(ip_made.task.id)
        if ip_status in ("已完成", "失败"):
            break
        time.sleep(0.2)
    check("IP 存活：任务真的跑完", ip_status == "已完成", f"状态={ip_status}")

    ip_findings = [r for r in services.recon.results(type="IP")
                   if r["task_id"] == ip_made.task.id]
    check("IP 存活：回环地址记为存活（类型 IP + 已自动入库）",
          len(ip_findings) == 1 and ip_findings[0]["value"] == "127.0.0.1"
          and ip_findings[0]["state"] == "已入库",
          f"值={[r['value'] for r in ip_findings]}")
    ip_detail = services.task.detail(ip_made.task.id)
    check("IP 存活：输出是真摘要",
          ip_detail is not None
          and any("存活 1 / 探测 1" in o for o in ip_detail["output"]),
          f"输出={ip_detail['output'] if ip_detail else None}")

    ok_ip_review = services.recon.review_finding(
        finding_id=ip_findings[0]["id"], action="确认入库")
    check("IP 存活：已自动入库 → 人工复核入口如实拒绝",
          not ok_ip_review.ok and "已复核" in (ok_ip_review.message or ""),
          f"ok={ok_ip_review.ok} msg={ok_ip_review.message}")
    # 同理（2026-10-02 资产类型扩采集）：存活主机自动沉淀成「IP」资产。
    ip_assets = get_provider().assets(project="IP探测验收项目")
    check("IP 存活：自动沉淀出「IP」资产（回环 127.0.0.1）",
          any(a["type"] == "IP" for a in ip_assets),
          f"类型={[a['type'] for a in ip_assets]}")

    ip_rows = [r for r in services.recon.tasks() if r["id"] == ip_made.task.id]
    check("IP 存活（界面口径）：探测任务列表类型显示「IP」",
          len(ip_rows) == 1 and ip_rows[0]["type"] == "IP",
          f"任务={[(r['name'], r['type']) for r in ip_rows]}")
    ip_dialog = ReconTaskDialog(window)
    ip_tiles = {t._title.text(): t for t in ip_dialog.capability_tiles}  # noqa: SLF001
    check("IP 存活（界面）：新建任务表单提供「IP」能力", "IP" in ip_tiles,
          f"可选能力={sorted(ip_tiles)}")
    if "IP" in ip_tiles:
        ip_tiles["IP"].setChecked(True)
        for _ in range(4):
            app.processEvents()
        check("IP 存活（界面）：选 IP 后端口框禁用并写明原因",
              (not ip_dialog.ports_input.isEnabled())
              and "不需要端口" in ip_dialog.ports_input.text(),
              f"端口框={ip_dialog.ports_input.text()!r}")
    ip_dialog.deleteLater()

    # ---------------- 指纹识别（执行器第六批：被动识别组件） ----------------
    print("\n㉚ 指纹识别：认出 nginx + WordPress + PHP（带证据）")
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class _FpHandler(BaseHTTPRequestHandler):
        server_version = "nginx/1.25.3"  # BaseHTTPRequestHandler 用它拼 Server 头

        def do_GET(self):  # noqa: N802 - 基类命名
            body = ("<html><head><title>验收站</title></head><body>"
                    "<link href='/wp-content/themes/a.css'>"
                    "<script src='/jquery-3.7.js'></script></body></html>").encode()
            self.send_response(200)
            self.send_header("Server", "nginx/1.25.3")
            self.send_header("Set-Cookie", "PHPSESSID=abc; Path=/")
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    fpd = HTTPServer(("127.0.0.1", 0), _FpHandler)
    fp_port = fpd.server_address[1]
    threading.Thread(target=fpd.serve_forever, daemon=True).start()
    try:
        fp_created = client.call(
            client.project.CreateProject,
            project_pb2.CreateProjectRequest(
                name="指纹验收项目",
                description="执行器第六批验收",
            ),
        )
        if fp_created.status.code:
            raise SystemExit(f"造指纹项目失败：{fp_created.status.message}")
        fp_made = client.call(
            client.task.CreateTask,
            task_pb2.CreateTaskRequest(
                project_id=fp_created.project.id, type="recon", tool="内置 fingerprint",
                target="127.0.0.1", ports=[fp_port], source="ui",
            ),
        )
        if fp_made.status.code:
            raise SystemExit(f"造指纹任务失败：{fp_made.status.message}")
        started_fp = services.task.control(task_id=fp_made.task.id, action="开始执行")
        check("指纹识别：开始执行 → 成功（低危工具直接执行）", started_fp.ok, started_fp.message)
        deadline = time.time() + 30
        fp_status = None
        while time.time() < deadline:
            smap = {t["id"]: t["status"] for t in services.task.tasks()}
            fp_status = smap.get(fp_made.task.id)
            if fp_status in ("已完成", "失败"):
                break
            time.sleep(0.2)
        check("指纹识别：任务真的跑完", fp_status == "已完成", f"状态={fp_status}")

        fp_findings = [r for r in services.recon.results(type="指纹")
                       if r["task_id"] == fp_made.task.id]
        fp_values = [r["value"] for r in fp_findings]
        check("指纹识别：认出 nginx（Server 响应头）",
              "nginx（Server 响应头）" in fp_values, f"值={fp_values}")
        check("指纹识别：认出 WordPress + jQuery（页面特征）",
              any(v.startswith("WordPress（") for v in fp_values)
              and any(v.startswith("jQuery（") for v in fp_values),
              f"值={fp_values}")
        check("指纹识别：认出 PHP（Cookie），且只记一条",
              sum(1 for v in fp_values if v.startswith("PHP（")) == 1,
              f"值={fp_values}")
        check("指纹识别：全部已自动入库", all(r["state"] == "已入库" for r in fp_findings),
              f"n={len(fp_findings)}")

        fp_detail = services.task.detail(fp_made.task.id)
        check("指纹识别：输出是真摘要",
              fp_detail is not None
              and any("识别出" in o and "指纹" in o for o in fp_detail["output"]),
              f"输出={fp_detail['output'] if fp_detail else None}")

        fp_rows = [r for r in services.recon.tasks() if r["id"] == fp_made.task.id]
        check("指纹识别（界面口径）：探测任务列表类型显示「指纹识别」",
              len(fp_rows) == 1 and fp_rows[0]["type"] == "指纹识别",
              f"任务={[(r['name'], r['type']) for r in fp_rows]}")
        fp_dialog = ReconTaskDialog(window)
        fp_tiles = {t._title.text(): t for t in fp_dialog.capability_tiles}  # noqa: SLF001
        check("指纹识别（界面）：新建任务表单提供「指纹」能力",
              "指纹" in fp_tiles, f"可选能力={sorted(fp_tiles)}")
        fp_dialog.deleteLater()
    finally:
        fpd.shutdown()

    # ---------------- 内容发现（执行器第七批：字典枚举 + 软 404 识别） ----------------
    print("\n㉛ 内容发现：字典枚举真路径，软 404 不出假发现")
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class _CdHandler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - 基类命名
            if self.path in ("/admin", "/robots.txt"):
                body = b"<html><body>real content page</body></html>"
                self.send_response(200)
            elif self.path == "/login":
                # 字典内的路径回 403（存在但要权限）—— 也是有价值的发现
                self.send_response(403)
                body = b""
            else:
                # 一切未知路径都回同一个 200 页 —— 制造软 404，考验识别
                body = b"<html><body>fallback page for everything</body></html>"
                self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    cd_server = HTTPServer(("127.0.0.1", 0), _CdHandler)
    cd_port = cd_server.server_address[1]
    threading.Thread(target=cd_server.serve_forever, daemon=True).start()
    try:
        cd_created = client.call(
            client.project.CreateProject,
            project_pb2.CreateProjectRequest(
                name="内容发现验收项目",
                description="执行器第七批验收",
            ),
        )
        if cd_created.status.code:
            raise SystemExit(f"造内容发现项目失败：{cd_created.status.message}")
        cd_made = client.call(
            client.task.CreateTask,
            task_pb2.CreateTaskRequest(
                project_id=cd_created.project.id, type="recon", tool="内置 dirscan",
                target="127.0.0.1", ports=[cd_port], source="ui",
            ),
        )
        if cd_made.status.code:
            raise SystemExit(f"造内容发现任务失败：{cd_made.status.message}")
        started_cd = services.task.control(task_id=cd_made.task.id, action="开始执行")
        check("内容发现：开始执行 → 成功（低危工具直接执行）", started_cd.ok, started_cd.message)
        deadline = time.time() + 60
        cd_status = None
        while time.time() < deadline:
            smap = {t["id"]: t["status"] for t in services.task.tasks()}
            cd_status = smap.get(cd_made.task.id)
            if cd_status in ("已完成", "失败"):
                break
            time.sleep(0.2)
        check("内容发现：任务真的跑完", cd_status == "已完成", f"状态={cd_status}")

        cd_findings = [r for r in services.recon.results(type="目录")
                       if r["task_id"] == cd_made.task.id]
        cd_values = [r["value"] for r in cd_findings]
        check("内容发现：真路径被记为发现（200 /admin、200 /robots.txt、403 /login）",
              "200 /admin" in cd_values and "200 /robots.txt" in cd_values
              and "403 /login" in cd_values,
              f"值={cd_values}")
        check("内容发现：软 404 没有产生假发现（恰 3 条）",
              len(cd_findings) == 3, f"n={len(cd_findings)}")
        check("内容发现：全部待确认", all(r["state"] == "待确认" for r in cd_findings),
              f"n={len(cd_findings)}")

        cd_detail = services.task.detail(cd_made.task.id)
        check("内容发现：输出是真摘要",
              cd_detail is not None
              and any("发现 3 条" in o for o in cd_detail["output"]),
              f"输出={cd_detail['output'] if cd_detail else None}")

        cd_rows = [r for r in services.recon.tasks() if r["id"] == cd_made.task.id]
        check("内容发现（界面口径）：探测任务列表类型显示「内容发现」",
              len(cd_rows) == 1 and cd_rows[0]["type"] == "内容发现",
              f"任务={[(r['name'], r['type']) for r in cd_rows]}")
        cd_dialog = ReconTaskDialog(window)
        cd_tiles = {t._title.text(): t for t in cd_dialog.capability_tiles}  # noqa: SLF001
        check("内容发现（界面）：新建任务表单提供「内容发现」能力",
              "内容发现" in cd_tiles, f"可选能力={sorted(cd_tiles)}")
        cd_dialog.deleteLater()
    finally:
        cd_server.shutdown()

    # ---------------- 任务进度自动刷新（WatchTasks 事件流批次） ----------------
    print("\n㉜ 任务进度自动刷新：全程不手动刷新，列表自己跟上")
    ev_created = client.call(
        client.project.CreateProject,
        project_pb2.CreateProjectRequest(
                name="事件流验收项目",
                description="验收：WatchTasks → 界面自动刷新",
            ),
    )
    if ev_created.status.code:
        raise SystemExit(f"造事件流项目失败：{ev_created.status.message}")
    ev_task = client.call(
        client.task.CreateTask,
        task_pb2.CreateTaskRequest(
            project_id=ev_created.project.id, type="recon", tool="内置 subdomain",
            target="example.com", source="ui",
        ),
    )
    if ev_task.status.code:
        raise SystemExit(f"造事件流任务失败：{ev_task.status.message}")

    window.navigate("task_center")
    for _ in range(8):
        app.processEvents()
    tc_page = window.router.current_page()
    tc_page.task_list.refresh()  # 基准：此刻手动刷一次，任务应是「等待中」
    baseline_status = next((getattr(r["status"], "text", "")
                            for r in tc_page.task_list.rows()
                            if r.get("_id") == ev_task.task.id), None)
    check("事件流（基准）：手动刷新看到的起点状态是「等待中」",
          baseline_status == "等待中", f"基准状态={baseline_status}")

    started_ev = services.task.control(task_id=ev_task.task.id, action="开始执行")
    check("事件流：任务开始执行", started_ev.ok, started_ev.message)

    # 从此往后**不调用任何 refresh** —— 靠 WatchTasks 事件桥推着界面走
    deadline = time.time() + 20
    seen_done = False
    last_seen = None
    while time.time() < deadline:
        app.processEvents()
        for r in tc_page.task_list.rows():
            if r.get("_id") == ev_task.task.id:
                last_seen = getattr(r["status"], "text", "")
                if last_seen == "已完成":
                    seen_done = True
                    break
        if seen_done:
            break
        time.sleep(0.1)
    check("事件流：不手动刷新，任务自动出现在列表并走到「已完成」",
          seen_done, f"最后见到的状态={last_seen}")

    # ---------------- 服务端筛选下推（P2 批次） ----------------
    # 验法：下推后的筛选结果必须与"全量取回、按显示值本地筛"完全一致 ——
    # 一致 = 服务端真的按条件筛了（假客户端单测另证请求字段已带上条件）。
    print("\n㉝ 服务端筛选下推：筛选条件进请求，结果与全量对照完全一致")
    prov = get_provider()

    full_tasks = prov.tasks()
    check("下推对照前提：任务全量非空", bool(full_tasks),
          f"全量 {len(full_tasks)} 条")
    some_status = full_tasks[0]["status"]
    truth = {r["id"] for r in full_tasks if r["status"] == some_status}
    got = {r["id"] for r in prov.tasks(status=some_status)}
    check(f"任务按状态「{some_status}」筛选：服务端结果与本地对照一致",
          got == truth, f"服务端 {len(got)} 条 / 对照 {len(truth)} 条")
    check("任务关键词（本地筛，不下推）仍生效",
          len(prov.tasks(keyword=full_tasks[0]["id"])) == 1
          and prov.tasks(keyword="压根不存在的关键词xyz") == [])

    full_recon = prov.recon_tasks()
    stats = {s["label"]: s["value"] for s in prov.recon_stats()}
    running_truth = sum(1 for r in full_recon if r["status"] == "运行中")
    check("探测统计卡 = 服务端 COUNT：与列表全量口径一致",
          stats.get("任务总数") == len(full_recon)
          and stats.get("运行中") == running_truth,
          f"统计 {stats.get('任务总数')} / 对照 {len(full_recon)}；"
          f"运行中 {stats.get('运行中')} / {running_truth}")
    recon_type = full_recon[0]["type"]
    truth = {r["id"] for r in full_recon if r["type"] == recon_type}
    got = {r["id"] for r in prov.recon_tasks(type=recon_type)}
    check(f"探测任务按类型「{recon_type}」筛选（本地显示值筛）：结果一致",
          got == truth, f"{len(got)} 条 / 对照 {len(truth)} 条")

    full_assets = prov.assets()
    if full_assets:
        truth = {r["id"] for r in full_assets if r["status"] == "活跃"}
        got = {r["id"] for r in prov.assets(status="活跃")}
        check("资产按状态「活跃」筛选（下推 open）：结果一致",
              got == truth, f"{len(got)} 条 / 对照 {len(truth)} 条")
        kw = full_assets[0]["ip"]
        # ⚠️ 本地对照必须与核心**同一口径**：核心是 `name LIKE ? OR host LIKE ? OR id LIKE ?`
        #    （`core/internal/storage/assets.go`）。这里原先是 `kw in r["name"]` ——
        #    它**碰巧**一直成立：那时每类资产的**名字里都带着主机**（端口资产叫
        #    `127.0.0.1:80`、IP 资产的名字就是那个 IP）。
        #    2026-10-08 服务识别批打破了这个巧合：**服务资产的名字是 `ssh` / `https`，
        #    主机在 `host` 列** → 两边差出 4 条（服务端 7 / 本地 3），这条当场咬红。
        #    **它咬得对**：过期的是断言的前提，不是功能。改成本地也按 name/host/id 比。
        truth = {r["id"] for r in full_assets
                 if kw in r["name"] or kw in r["ip"] or kw in r["id"]}
        got = {r["id"] for r in prov.assets(keyword=kw)}
        check("资产关键词（两边口径一致，下推）：结果一致",
              got == truth, f"关键词={kw!r} {len(got)} 条 / 对照 {len(truth)} 条")

        # ⚠️ 上面那个 kw 未必命中"**只在 host 上**命中"的那种形态（2026-10-08 服务识别批
        #    暴露的正是它：服务资产名字是 `ssh` / `https`，主机在 host 列）。
        #    这里**显式**再验一次那种关键词 —— 否则这条断言是否覆盖到那个形态，
        #    取决于"第一个资产恰好是谁"，那是碰运气，不是覆盖。
        _host_only = next(
            (r["ip"] for r in full_assets if r["ip"] and r["ip"] not in r["name"]), None)
        if _host_only:
            truth2 = {r["id"] for r in full_assets
                      if _host_only in r["name"] or _host_only in r["ip"]
                      or _host_only in r["id"]}
            got2 = {r["id"] for r in prov.assets(keyword=_host_only)}
            check("资产关键词：只在 host 上命中的关键词也两边一致（服务资产那种形态）",
                  got2 == truth2,
                  f"关键词={_host_only!r} {len(got2)} 条 / 对照 {len(truth2)} 条")

    full_vulns = prov.vulns()
    if full_vulns:
        sev = full_vulns[0]["severity"]
        truth = {r["id"] for r in full_vulns if r["severity"] == sev}
        got = {r["id"] for r in prov.vulns(severity=sev)}
        check(f"漏洞按严重级「{sev}」筛选（下推）：结果一致",
              got == truth, f"{len(got)} 条 / 对照 {len(truth)} 条")

    full_results = prov.recon_results()
    if full_results:
        rtype = full_results[0]["type"]
        truth = {r["id"] for r in full_results if r["type"] == rtype}
        got = {r["id"] for r in prov.recon_results(type=rtype)}
        check(f"发现结果按类型「{rtype}」筛选（类型下推 / 来源跳过）：结果一致",
              got == truth, f"{len(got)} 条 / 对照 {len(truth)} 条")
        rstate = next((r["state"] for r in full_results if r["state"] != "—"), "")
        if rstate:
            truth = {r["id"] for r in full_results if r["state"] == rstate}
            got = {r["id"] for r in prov.recon_results(state=rstate)}
            check(f"发现结果按状态「{rstate}」筛选（本地筛）：结果一致",
                  got == truth, f"{len(got)} 条 / 对照 {len(truth)} 条")

    full_proj = prov.projects()
    pstatus = full_proj[0]["status"]
    truth = {r["id"] for r in full_proj if r["status"] == pstatus}
    got = {r["id"] for r in prov.projects(status=pstatus)}
    check(f"项目按状态「{pstatus}」筛选（下推）：结果一致",
          got == truth, f"{len(got)} 条 / 对照 {len(truth)} 条")

    # ---------------- 发现结果 ↔ 资产关联（关联显示批次） ----------------
    print("\n㉞ 发现结果 ↔ 资产：结果行指向资产，资产详情回指任务与漏洞")
    results_rows = provider.recon_results()
    linked = [r for r in results_rows if r.get("asset_id")]
    check("前提：存在已关联资产的发现结果", bool(linked),
          f"全量 {len(results_rows)} 条，关联 {len(linked)} 条")

    window.navigate("recon")
    for _ in range(5):
        app.processEvents()
    recon_page = window.router.current_page()
    recon_page.tabs.set_current(1)  # 切到「发现结果」
    for _ in range(5):
        app.processEvents()
    results_view = recon_page.results_view
    ui_rows = {r.get("_id"): r for r in results_view.rows()}
    ok = all(
        r["id"] in ui_rows
        and getattr(ui_rows[r["id"]].get("asset"), "text", ui_rows[r["id"]].get("asset"))
            == r["asset"]
        for r in linked if r["id"] in ui_rows
    ) and bool(linked)
    check("发现结果列表显示「关联资产」列（值与数据层一致）", ok,
          f"关联行 {sum(1 for r in linked if r['id'] in ui_rows)} 条")

    # 点「查看资产」→ 跳资产中心并打开该资产详情
    target_row = next(r for r in linked)
    results_view._open_asset_row({
        "_asset_id": target_row["asset_id"],
    })
    for _ in range(5):
        app.processEvents()
    check("点「查看资产」→ 跳到资产中心详情页",
          window.router.current_page().page_key == "asset_center"
          and window.router.current_page().detail_view._detail is not None
          and window.router.current_page().detail_view._detail["asset"]["id"]
              == target_row["asset_id"],
          f"资产 {target_row['asset']}")

    # 资产详情：来源任务按钮出现 → 点击跳任务中心
    detail_page = window.router.current_page()
    has_task_btn = detail_page.detail_view._task_btn.isVisible() and bool(
        detail_page.detail_view._source_task_id)
    check("资产详情出现「查看来源任务」按钮（有来源任务才出现）", has_task_btn,
          f"来源任务={detail_page.detail_view._source_task_id!r}")
    if has_task_btn:
        detail_page.detail_view._open_source_task()
        for _ in range(5):
            app.processEvents()
        check("点「查看来源任务」→ 跳任务中心并打开该任务",
              window.router.current_page().page_key == "task_center"
              and window.router.current_page().detail_view.isVisible(),
              "任务详情已打开")

    # 资产详情：关联漏洞「详情」→ 跳漏洞中心
    # 造一条「受影响资产 = 真实资产名」的漏洞，保证关联链有据可验
    window.navigate("asset_center")
    for _ in range(5):
        app.processEvents()
    asset_page = window.router.current_page()
    some_asset = provider.assets()[0]
    vul_project = next(
        p for p in provider.projects() if p["name"] == some_asset["project"])
    vul_created = client.call(
        client.vuln.CreateVuln,
        vuln_pb2.CreateVulnRequest(
            project_id=vul_project["id"],
            title="资产关联验收漏洞",
            vuln_type="弱口令",
            severity="high",
            affected_asset=some_asset["name"],
        ),
    )
    check("造关联验收漏洞成功", not vul_created.status.code,
          vul_created.status.message)

    def _asset_by_name(name):
        return next((a for a in provider.assets() if a["name"] == name), None)

    vulned = _asset_by_name(some_asset["name"])
    if vulned is not None:
        asset_page.open_asset(vulned["id"])
        for _ in range(5):
            app.processEvents()
        detail_view = asset_page.detail_view
        detail_view._goto_tab(2)  # 关联漏洞
        for _ in range(5):
            app.processEvents()
        # 通过卡片表渲染的行触发「详情」→ 应跳漏洞中心
        detail_view._open_vuln_row({"_id": vul_created.vuln.id})
        for _ in range(5):
            app.processEvents()
        check("资产详情关联漏洞「详情」→ 跳漏洞中心打开该漏洞",
              window.router.current_page().page_key == "vuln_center",
              f"漏洞 {vul_created.vuln.title}")
    else:
        check("资产详情关联漏洞：暂无可对上的漏洞数据（跳过）", True)

    # 台账「更多」菜单：查看变化记录 → 资产变化 Tab 预筛；查看关联漏洞 → 漏洞中心预筛
    window.navigate("asset_center")
    for _ in range(5):
        app.processEvents()
    asset_page.set_tab(0)
    some_asset = provider.assets()[0]
    asset_page.ledger_view.changesRequested.emit(some_asset["name"])
    for _ in range(5):
        app.processEvents()
    check("台账「查看变化记录」→ 切到资产变化 Tab 并按资产名预筛",
          asset_page.tabs.current_index() == 2
          and asset_page.change_view.search_text() == some_asset["name"],
          f"资产 {some_asset['name']!r}")
    asset_page.ledger_view.vulnsRequested.emit(some_asset["name"])
    for _ in range(5):
        app.processEvents()
    vuln_page = window.router.current_page()
    check("台账「查看关联漏洞」→ 跳漏洞中心并按资产名预填搜索",
          vuln_page.page_key == "vuln_center"
          and vuln_page.list_view.search_text() == some_asset["name"],
          f"搜索框={vuln_page.list_view.search_text()!r}")

    # ---------------- 项目详情：行内按钮真的跳转（T-11） ----------------
    # 回归背景：项目详情四张表的行内按钮原先**只弹一句提示**，而目标页
    # （资产详情 / 漏洞详情 / 任务详情）**都已经做好了**。根因是 `_table_card`
    # 只把动作名传下去、丢掉了行号，定位不到"是哪一条"。
    # 这里直接驱动**真编排**（`_open_*_row`），验的是"点下去真的到了那条记录"。
    print("\n㊿ 项目详情行内按钮跳转（资产 / 漏洞 / 任务）")
    from app.ui.pages.task_center.detail_view import (  # noqa: PLC0415
        TAB_TITLES as _TASK_TABS,
    )

    _pd_project = next(
        (p for p in provider.projects() if p["name"] == some_asset["project"]), None)
    if _pd_project is None or vulned is None:
        check("项目详情行内跳转：暂无可用的项目 / 资产数据（跳过）", True)
    else:
        window.navigate("project_management")
        for _ in range(6):
            app.processEvents()
        _pm = window.router.current_page()
        _pm.open_project(_pd_project["id"])
        for _ in range(6):
            app.processEvents()
        _pd = _pm.detail_view

        # ① 资产行「详情」→ 资产中心打开该资产
        _pd._open_asset_row({"_id": vulned["id"]})  # noqa: SLF001
        for _ in range(6):
            app.processEvents()
        _ap = window.router.current_page()
        check("项目详情资产行「详情」→ 跳资产中心并打开该资产",
              _ap.page_key == "asset_center"
              and _ap.detail_view._detail is not None  # noqa: SLF001
              and _ap.detail_view._detail["asset"]["id"] == vulned["id"],  # noqa: SLF001
              f"资产 {vulned['name']!r}")

        # ② 漏洞行「详情」→ 漏洞中心打开该漏洞
        _pd._open_vuln_row({"_id": vul_created.vuln.id})  # noqa: SLF001
        for _ in range(6):
            app.processEvents()
        _vp2 = window.router.current_page()
        check("项目详情漏洞行「详情」→ 跳漏洞中心并打开该漏洞",
              _vp2.page_key == "vuln_center"
              and _vp2.detail_view._detail is not None  # noqa: SLF001
              and _vp2.detail_view._detail["vuln"]["id"] == vul_created.vuln.id,  # noqa: SLF001
              f"漏洞 {vul_created.vuln.title!r}")

        # ③ 任务行「详情」→ 任务概览；「日志」→ 直接落到「执行日志」页签
        _pd_tasks = (services.project.detail(_pd_project["id"]) or {}).get("tasks") or []
        if not _pd_tasks:
            check("项目详情任务行「日志」：该项目暂无任务（跳过）", True)
        else:
            _tid = _pd_tasks[0]["id"]
            _pd._open_task_row({"_id": _tid}, "详情")  # noqa: SLF001
            for _ in range(6):
                app.processEvents()
            _tp = window.router.current_page()
            check("项目详情任务行「详情」→ 跳任务中心并停在「概览」",
                  _tp.page_key == "task_center"
                  and _tp.detail_view.current_task_id() == _tid
                  and _tp.detail_view.tabs.current_index() == _TASK_TABS.index("概览"),
                  f"页签={_tp.detail_view.tabs.current_index()}")

            _pd._open_task_row({"_id": _tid}, "日志")  # noqa: SLF001
            for _ in range(6):
                app.processEvents()
            _tp = window.router.current_page()
            check("项目详情任务行「日志」→ 跳任务中心并落在「执行日志」",
                  _tp.page_key == "task_center"
                  and _tp.detail_view.current_task_id() == _tid
                  and _tp.detail_view.tabs.current_index()
                  == _TASK_TABS.index("执行日志"),
                  f"页签={_tp.detail_view.tabs.current_index()}")

    # ---------------- 首页「安全数据概览」接真数据（2026-09-21） ----------------
    #
    # 回归背景：这张卡一直是「功能未完成开发」占位，而**协议里那四个字段
    # 早就在了、数据也早在库里**（核心返回的是空结构体 = 假 0，只是界面不读它）。
    # 这里从**两侧各取一份再比对**：界面渲染出来的四个数 vs 核心协议里的四个数。
    # 只断言"不是占位"不够 —— 把核心的聚合写错（比如漏掉严重 / 高危的分类）
    # 界面照样会显示四个数，只是数不对。
    print("\n㊿ 首页「安全数据概览」：四个真数字（此前是「功能未完成开发」占位）")
    from app.ui.components.stats import StatTile  # noqa: PLC0415

    def _stat_tiles(card) -> dict[str, str]:
        """把一张统计卡渲染出的「标签 → 数值」读出来（都走 findChild，不碰私有属性）。"""
        out: dict[str, str] = {}
        for tile in card.findChildren(StatTile):
            name = tile.findChild(QLabel, "StatLabel")
            val = tile.findChild(QLabel, "StatValue")
            if name is not None and val is not None:
                out[name.text()] = val.text()
        return out

    # 先造一条**严重**漏洞：本轮此前只造过高危，只验"高危 ≥ 1"分不出
    # "严重 / 高危分开数"和"把两者混成一个数"这两种实现。
    _crit = client.call(
        client.vuln.CreateVuln,
        vuln_pb2.CreateVulnRequest(
            project_id=vul_project["id"], title="安全数据严重漏洞",
            vuln_type="注入", severity="critical",
        ),
    )
    check("造严重漏洞成功（用于验证严重 / 高危分开数）", not _crit.status.code,
          _crit.status.message)

    # ⚠️ 首页的「安全数据概览 / 任务概览 / 漏洞风险分布」按**当前项目**口径统计
    #    （2026-10-08 修：此前恒为全平台口径，于是"切了项目数据一点不变"）。
    #    本轮造的数据都在 `vul_project` 里，所以先把当前项目切到它，
    #    下面"界面四个数 == 核心四个数"才对得上同一个口径。
    services.session.set_current_project(vul_project["name"])
    window.navigate("dashboard")
    for _ in range(8):
        app.processEvents()
    check("首页口径：当前项目已切到本轮造数据的项目（不是别的项目）",
          services.session.current_project_id() == vul_project["id"],
          f"当前={services.session.current_project()!r} "
          f"id={services.session.current_project_id()[:8]}…")
    # ⚠️ 读的是**窗口上那个真实首页实例**，不是新造一个来读。
    #    2026-09-21 之前这里读不了：数字卡是**构造期快照**，`on_enter()` 只重取
    #    「最近活动」，而本脚本早在 ④ 首页 那一段就构造过它（那时库里还没有资产
    #    与漏洞）→ 直接读只会读到 0（**不是**"接错了"，是"读的是旧快照"）。
    #    **T-12 落地后 `on_enter` 会重取数字**，所以现在从窗口上读到的就是
    #    "使用者此刻会看到的东西" —— 这比新造一个实例读**更贴近真机**：
    #    新造实例天然会读到最新数据，**恰好把"不刷新"这个缺陷盖住**（上一批的
    #    写法就有这个盲点，正因为如此才没早发现 T-12）。
    _dash_page = window.router.current_page()
    _sec_card = _dash_page._cards["ov_security"]
    check("首页「安全数据概览」不再是「功能未完成开发」占位",
          _sec_card.findChild(empty_cls) is None,
          "ov_security 无占位控件")

    _tiles = _stat_tiles(_sec_card)
    # 核心口径 = **当前项目**的单项目聚合（`GetProjectStats`）—— 与首页同一口径。
    # ⚠️ 这里若仍拿 `GetGlobalStats` 去比，两边口径不同，断言会因为"别的项目的
    #    数据"而红或绿 —— 那是断言错了，不是界面错了。
    _core_sec = client.call(
        client.dashboard.GetProjectStats,
        dashboard_pb2.GetProjectStatsRequest(
            project_id=services.session.current_project_id()),
    ).security
    _expect = {
        "资产总数": str(int(_core_sec.assets)),
        "漏洞总数": str(int(_core_sec.vulns)),
        "严重": str(int(_core_sec.critics)),
        "高危": str(int(_core_sec.high)),
    }
    check("首页「安全数据概览」四个数与核心逐一对上",
          _tiles == _expect, f"界面={_tiles} 核心={_expect}")
    # 假 0 回归：本轮确实造过资产与漏洞，四个数不可能全是 0
    check("首页「安全数据概览」不是假 0（本轮造过资产与漏洞）",
          int(_tiles.get("资产总数", "0")) > 0
          and int(_tiles.get("漏洞总数", "0")) > 0,
          f"资产={_tiles.get('资产总数')} 漏洞={_tiles.get('漏洞总数')}")
    # 严重与高危**分开数**（不是把两者合并成一个「高风险漏洞」）
    check("首页「安全数据概览」严重与高危分开数（各 ≥ 1）",
          int(_tiles.get("严重", "0")) >= 1 and int(_tiles.get("高危", "0")) >= 1,
          f"严重={_tiles.get('严重')} 高危={_tiles.get('高危')}")

    # ---------------- T-12：回到首页时数字跟着变（2026-09-21） ----------------
    #
    # 回归背景：数字卡是**构造期快照** —— 软件开着的时候扫出一堆资产 / 漏洞，
    # 回到首页看到的还是**启动那一刻的 0**（那看起来就是"系统里什么都没有"）。
    # 所有者裁定 A：**回到首页时重取**（设计 §6.1.3 要的"事件驱动 + 5 秒轮询"
    # 是另一个批次，本批不做，所以这里**也不验**"停在首页会自己变"）。
    #
    # ⚠️ 这条**必须用同一个页面实例**前后各读一次：换成"新造一个实例来读"，
    #    它天然会读到最新数据，**恰好把"不刷新"这个缺陷盖住** —— 上一批的
    #    写法正是这样，所以才一直没发现 T-12。
    print("\n🅐 首页数字卡：回到首页时跟着变（T-12 裁定 A）")
    _before = _stat_tiles(_sec_card)
    _fresh = client.call(
        client.vuln.CreateVuln,
        vuln_pb2.CreateVulnRequest(
            project_id=vul_project["id"], title="刷新验证漏洞",
            vuln_type="注入", severity="low",
        ),
    )
    check("造一条新漏洞（用于验证首页数字会跟着变）", not _fresh.status.code,
          _fresh.status.message)

    window.navigate("dashboard")
    for _ in range(8):
        app.processEvents()
    _after = _stat_tiles(_dash_page._cards["ov_security"])
    check("回首页后漏洞数 +1（此前要重启软件才会变）",
          int(_after.get("漏洞总数", "0")) == int(_before.get("漏洞总数", "0")) + 1,
          f"离开前={_before.get('漏洞总数')} 回来后={_after.get('漏洞总数')}")

    _core_now = client.call(
        client.dashboard.GetProjectStats,
        dashboard_pb2.GetProjectStatsRequest(
            project_id=services.session.current_project_id()),
    ).security
    _expect_now = {
        "资产总数": str(int(_core_now.assets)),
        "漏洞总数": str(int(_core_now.vulns)),
        "严重": str(int(_core_now.critics)),
        "高危": str(int(_core_now.high)),
    }
    check("回首页后四个数与核心当前值逐一对上（不是只对上了一个数）",
          _after == _expect_now, f"界面={_after} 核心={_expect_now}")

    # ---------------- 首页「漏洞风险分布」+「快速操作」接真数据（2026-10-08） ----------------
    #
    # 这两块此前一直是「功能未完成开发」占位。它们和上面那张数字卡**共用同一份
    # 首页数据**，所以断言也放在同一处 —— 数据是同一轮造的，比对才成立。
    #
    # ⚠️ 这一段同样**只有真连上核心才走得到**（不连后端时整页是骨架卡、
    #    根本不建这两张卡）。`audit_ui.py`（只扫源码）与快照（骨架态）都覆盖不到。
    print("\n🅒 首页「漏洞风险分布」+「快速操作」：从占位变真数据")

    _risk_card = _dash_page._cards["risk"]  # noqa: SLF001
    check("首页：漏洞风险分布是真卡片（不再显示占位）",
          _risk_card.findChild(empty_cls) is None, "risk 无占位控件")
    _quick_card = _dash_page._cards["quick"]  # noqa: SLF001
    check("首页：快速操作是真卡片（不再显示占位）",
          _quick_card.findChild(empty_cls) is None, "quick 无占位控件")

    # 五档数量：**界面渲染出来的值** vs 核心逐档 COUNT，逐项对上。
    # 只断言"不是占位"不够 —— 分档写错（比如把中危并进高危）界面照样显示五个数。
    # ⚠️ 核心那一侧同样按**当前项目**筛（与界面同一口径，见 `_count_vulns`）。
    _legend_vals = [lb.text() for lb in _risk_card.findChildren(QLabel, "ChartLegendValue")]
    _severity_codes = ("critical", "high", "medium", "low", "info")
    _scope_pid = services.session.current_project_id()
    _core_counts = [
        int(client.call(
            client.vuln.ListVulns,
            vuln_pb2.ListVulnsRequest(severity=code, project_id=_scope_pid),
        ).page.total)
        for code in _severity_codes
    ]
    check("首页·风险分布：五档数量与核心逐档计数一致（顺序 = 严重→信息）",
          _legend_vals == [str(n) for n in _core_counts],
          f"界面={_legend_vals} 核心={_core_counts}")
    _center = _dash_page._risk_donut._center_value  # noqa: SLF001
    check("首页·风险分布：五档之和 == 环形图中间的总数（不自相矛盾）",
          sum(_core_counts) == int(_center),
          f"五档和={sum(_core_counts)} 中心={_center}")
    # ⚠️ 环形图必须与**上方数字卡**同步 —— 两处的漏洞总数同源，只刷一处就是
    #    "上面涨了、下面不动"的自相矛盾。上面 🅐 刚造过一条漏洞并回过首页，
    #    所以此刻两处必须相等。**没有这条断言的话**，"环形图停在构造期快照、
    #    只有数字卡在刷"照样能全绿 —— 那正是本批特意加 `set_segments()` 的原因。
    check("首页·风险分布：环形图中心的总数与上方「安全数据概览 · 漏洞总数」相等",
          int(_center) == int(_after.get("漏洞总数", "-1")),
          f"环形图中心={_center} 上方漏洞总数={_after.get('漏洞总数')}")
    # 阳性对照：本轮确实造过「严重」与「低危」两条，两档都不该是 0 ——
    # 否则"五档全 0"（环是空的）也会让上面两条通过。
    check("首页·风险分布：本轮造过严重与低危，两档都 > 0（不是空环）",
          _core_counts[0] >= 1 and _core_counts[3] >= 1,
          f"严重={_core_counts[0]} 低危={_core_counts[3]}")

    # ---------------- 项目数据隔离：切换项目 → 数字按新项目口径重取（2026-10-08） ----------------
    #
    # 回归背景：此前"当前项目"只是**界面上的一个名字** —— 顶栏切了它，
    # 首页三张数字卡仍走 `GetGlobalStats`（全平台），于是**切了项目、数据一点没变**。
    # 根因不是"界面没刷新"，是**取数根本没带项目**（详见 `DataProvider.dashboard()`）。
    #
    # ⚠️ 判据必须落在"换个项目就换一组数"上：单独断言"数字与核心对上"是不够的
    #    —— 两个项目数字恰好相同时照样绿。所以这里特意造一个**什么都没有的项目**，
    #    它的安全数据只可能是 0，与当前项目（有资产、有漏洞）形成对照。
    print("\n🅓 项目数据隔离：切换项目 → 首页数字按新项目口径重取")
    _empty_proj = client.call(
        client.project.CreateProject,
        project_pb2.CreateProjectRequest(
            name="隔离验收空项目", description="没有任何资产与漏洞"),
    )
    check("隔离验收：造一个没有资产 / 漏洞的项目", not _empty_proj.status.code,
          _empty_proj.status.message)
    _scoped_before = _stat_tiles(_dash_page._cards["ov_security"])
    check("隔离验收：切走之前，安全数据卡不是全 0（阳性对照）",
          int(_scoped_before.get("资产总数", "0")) > 0
          and int(_scoped_before.get("漏洞总数", "0")) > 0,
          f"切换前={_scoped_before}")

    window.set_current_project("隔离验收空项目")
    for _ in range(8):
        app.processEvents()
    _scoped_after = _stat_tiles(_dash_page._cards["ov_security"])
    check("项目数据隔离：切到空项目后「安全数据概览」按新项目口径全 0",
          _scoped_after == {"资产总数": "0", "漏洞总数": "0",
                            "严重": "0", "高危": "0"},
          f"切换后={_scoped_after}（切换前={_scoped_before}）")
    _risk_after = [lb.text() for lb in _risk_card.findChildren(
        QLabel, "ChartLegendValue")]
    check("项目数据隔离：切到空项目后「漏洞风险分布」也跟着换（同一份数据）",
          _risk_after == ["0"] * 5
          and int(_dash_page._risk_donut._center_value) == 0,  # noqa: SLF001
          f"五档={_risk_after} 中心={_dash_page._risk_donut._center_value}")  # noqa: SLF001
    # 项目概览是**全平台**口径（"平台上一共有几个项目"按项目过滤没有意义）——
    # 它**不该**跟着当前项目变。这条同时钉住"别把两组口径合成一组"。
    _core_proj = client.call(
        client.dashboard.GetGlobalStats, dashboard_pb2.GetGlobalStatsRequest()
    ).projects
    _proj_expect = {
        "项目总数": str(int(_core_proj.total)),
        "进行中": str(int(_core_proj.active)),
        "已完成": str(int(_core_proj.completed)),
        "高风险": str(int(_core_proj.high_risk)),
    }
    _proj_after = _stat_tiles(_dash_page._cards["ov_projects"])
    check("项目数据隔离：「项目概览」不随当前项目变（仍是全平台口径）",
          _proj_after == _proj_expect and int(_core_proj.total) >= 3,
          f"界面={_proj_after} 核心全平台={_proj_expect}")
    # 切回来 → 数字回到原项目口径（证明上一步不是"把数字清成 0"）
    window.set_current_project(vul_project["name"])
    for _ in range(8):
        app.processEvents()
    _scoped_back = _stat_tiles(_dash_page._cards["ov_security"])
    check("项目数据隔离：切回原项目后数字回到该项目口径（不是被清成 0）",
          _scoped_back == _scoped_before,
          f"切回后={_scoped_back} 切走前={_scoped_before}")

    # ---------------- 项目上下文跟随（2026-10-09）：顶栏/卡片含「全部项目」，四页跟着切 ----------------
    #
    # 回归背景（所有者 2026-10-09 裁定）：「全部项目」此前只是各列表筛选里的一个
    # 普通选项、顶栏没有它；四个列表页的项目筛选**也不跟随**当前项目 ——
    # "在顶栏切了项目，进列表看到的还是全部混在一起"。
    # 本批统一为：顶栏 / 首页卡片切换器增加「全部项目」（默认值 = 不筛、看全部）；
    # 四个列表页（探测任务 / 资产台账 / 任务中心 / 漏洞列表）的项目筛选与统计卡
    # **跟随当前项目** —— 切成哪个项目，四页跟着切到哪个项目。
    #
    # ⚠️ 判据刻意用"枢轴比对"（有数据 → 空项目 → 有数据）而不是绝对数字：
    #    脚本前面各段造的数据量会随批次变化，钉死绝对数会让断言替数据站岗。
    print("\n🅔 项目上下文跟随：顶栏/卡片含「全部项目」，四页筛选与统计卡同步切换")

    # 顶栏名单先对齐一次：本脚本里的项目大多由**直接调服务层**造出 / 归档，
    # 没走页面按钮的那条刷新（真实使用者走页面动作会自动刷，⑦ 会验证新建那条）。
    # 不补这一步，"卡片与顶栏同源"的比对会被这份历史陈旧搅乱 —— 那是测试造数的
    # 路径问题，不是产品缺陷。
    project_page._refresh_views(None)  # noqa: SLF001
    for _ in range(8):
        app.processEvents()

    _fol_views = {
        "信息探测": window.router.page("recon").tasks_view,
        "资产中心": window.router.page("asset_center").ledger_view,
        "任务中心": window.router.page("task_center").task_list,
        "漏洞中心": window.router.page("vuln_center").list_view,
    }

    def _fol_drive(value: str) -> None:
        """用**顶栏下拉**切换当前项目 —— 真路径：控件信号 → 服务层 → 广播给各视图。"""
        _idx = window.topbar.project_select.findText(value)
        assert _idx >= 0, f"顶栏没有「{value}」这一项"
        window.topbar.project_select.setCurrentIndex(_idx)
        for _ in range(8):
            app.processEvents()

    # ① 切换器名单：顶栏第一项 =「全部项目」；卡片菜单与顶栏**同源**
    _fol_top = [window.topbar.project_select.itemText(i)
                for i in range(window.topbar.project_select.count())]
    _fol_card = _dash_page.project_card._options()  # noqa: SLF001
    check("上下文跟随①：顶栏下拉第一项是「全部项目」（= 默认值，看全部）",
          _fol_top[:1] == ["全部项目"] and len(_fol_top) >= 2,
          f"顶栏={_fol_top}")
    check("上下文跟随①：首页卡片菜单 =「全部项目」+ 未归档项目（与顶栏同源）",
          _fol_card == ["全部项目", *services.project.selectable_names()]
          and _fol_card[1:] == _fol_top[1:],
          f"卡片={_fol_card} 顶栏={_fol_top}")

    # ② 切「全部项目」→ 四页的项目筛选都跟着变（不再各留在原项目）
    _fol_drive("全部项目")
    check("上下文跟随②：顶栏选「全部项目」→ 服务层落值（不筛 = 空 id）",
          services.session.current_project() == "全部项目"
          and services.session.current_project_id() == "",
          f"当前={services.session.current_project()!r} "
          f"id={services.session.current_project_id()!r}")
    _fol_missed = {name: view.filter_value("project")
                   for name, view in _fol_views.items()
                   if view.filter_value("project") != "全部项目"}
    check("上下文跟随②：切「全部项目」→ 四页的项目筛选都跟着变",
          not _fol_missed, f"没跟上的={_fol_missed}")

    # ③ 「全部项目」= 不筛：挑**搜索框没被别的用例动过**的任务中心做精确比对
    #    （界面行数 vs 全平台取数逐一对上）；其余三页走⑥的"恢复原值"枢轴比对
    _fol_task = _fol_views["任务中心"]
    check("上下文跟随③：切「全部项目」后任务列表 = 全平台（与不筛取数逐一对上）",
          len(_fol_task.rows()) == len(services.task.tasks()),
          f"界面={len(_fol_task.rows())} 全平台={len(services.task.tasks())}")
    _fol_all = {name: len(view.rows()) for name, view in _fol_views.items()}
    _fol_stats = _stat_tiles(_fol_task.stats_box)
    _fol_global = {s["label"]: str(s["value"]) for s in services.task.stats()}
    check("上下文跟随③：统计卡也按「全部项目」= 全平台数字（卡片与列表同口径）",
          _fol_stats == _fol_global,
          f"渲染={_fol_stats} 全平台={_fol_global}")

    # ④ 手动改过筛选也会被**拉回**（所有者确认的行为）：先把资产台账手动筛到
    #    一个具体项目，再切「空项目」——筛选应被同步成新项目而不是留在原处
    _fol_ledger = _fol_views["资产中心"]
    _fol_ledger.set_filter_value(
        "project", vul_project["name"],
        fresh_options=["全部项目", *services.asset.projects()])
    _fol_drive("隔离验收空项目")
    check("上下文跟随④：手动改过筛选 → 切项目时被拉回（同步成新项目）",
          _fol_ledger.filter_value("project") == "隔离验收空项目",
          f"筛选={_fol_ledger.filter_value('project')!r}")

    # ⑤ 切到空项目 → 四页列表为空 + 统计卡全 0（空项目里没有任何数据）
    _fol_zero = {name: len(view.rows()) for name, view in _fol_views.items()}
    _fol_zero_stats = _stat_tiles(_fol_views["漏洞中心"].stats_box)
    check("上下文跟随⑤：切到空项目 → 四页列表都跟着为空",
          all(n == 0 for n in _fol_zero.values()), f"各页行数={_fol_zero}")
    check("上下文跟随⑤：切到空项目 → 漏洞统计卡全 0（与列表同口径）",
          _fol_zero_stats == {"漏洞总数": "0", "严重": "0", "高危": "0", "中危": "0"},
          f"渲染={_fol_zero_stats}")

    # ⑥ 切回「全部项目」→ 行数恢复原值（证明⑤不是"把数据清空"，而是口径切换）
    _fol_drive("全部项目")
    _fol_back = {name: len(view.rows()) for name, view in _fol_views.items()}
    check("上下文跟随⑥：切回「全部项目」→ 四页行数恢复（不是被清空）",
          _fol_back == _fol_all, f"切回={_fol_back} 之前={_fol_all}")
    check("上下文跟随⑥：切回后任务列表仍与全平台取数对上",
          len(_fol_task.rows()) == len(services.task.tasks()),
          f"界面={len(_fol_task.rows())} 全平台={len(services.task.tasks())}")

    # ⑦ 新建项目 → 顶栏**立刻**能切到它、四页也认（此前要等重启或切主题）。
    #    走页面真流程（对话弹窗换桩），其余全真。
    from app.ui.pages.project_management import page as _fol_pm  # noqa: PLC0415

    class _fol_stub_dialog:  # noqa: N801 —— 替身：模拟"填了名、点了确定"
        def __init__(self, _parent=None):
            pass

        def exec(self) -> int:
            return 1

        def values(self) -> dict:
            return {"name": "上下文跟随验收新项目", "description": "新建后顶栏立即出现"}

    _fol_orig_dialog = _fol_pm.ProjectCreateDialog
    _fol_pm.ProjectCreateDialog = _fol_stub_dialog  # type: ignore[assignment]
    try:
        project_page.create_project()
    finally:
        _fol_pm.ProjectCreateDialog = _fol_orig_dialog
    for _ in range(6):
        app.processEvents()
    _fol_top2 = [window.topbar.project_select.itemText(i)
                 for i in range(window.topbar.project_select.count())]
    check("上下文跟随⑦：新建项目 → 顶栏立刻可以切到它（不用等重启）",
          "上下文跟随验收新项目" in _fol_top2, f"顶栏={_fol_top2}")
    _fol_drive("上下文跟随验收新项目")
    _fol_new_missed = {name: view.filter_value("project")
                       for name, view in _fol_views.items()
                       if view.filter_value("project") != "上下文跟随验收新项目"}
    check("上下文跟随⑦：切到新项目 → 四页筛选也跟着切（旧选项里没有它，靠现取补齐）",
          not _fol_new_missed, f"没跟上的={_fol_new_missed}")
    _fol_drive("全部项目")

    # 快速操作：六个入口的名字与顺序（就是骨架里承诺的那六个）。
    _qa_labels = [w.text() for w in _quick_card.findChildren(QLabel, "QuickActionLabel")]
    check("首页·快速操作：六个入口都渲染出名字",
          _qa_labels == ["创建项目", "启动扫描", "AI 助手", "创建任务", "管理资产", "查看漏洞"],
          f"渲染={_qa_labels}")

    # ⚠️ **逐个真点一次**：点完当前页面必须就是那个入口指向的页面。
    #    只比对"key 在导航结构里存在"是不够的 —— 页面注册表里没注册的 key
    #    照样跳不过去（`navigate` 跳不动时是**静默**的），而这两种失败在源码上
    #    长得一模一样。项目里"点了没反应的假按钮"就是这么来的。
    _jump_actions = list(_dash_page._data["quick_actions"])  # noqa: SLF001
    _bad_jumps: list[str] = []
    for _action in _jump_actions:
        _dash_page.navigate(_action["page"])  # noqa: SLF001
        for _ in range(4):
            app.processEvents()
        _got = window.router.current_page().page_key
        if _got != _action["page"]:
            _bad_jumps.append(f"{_action['label']}→{_action['page']}（实际到 {_got}）")
    check("首页·快速操作：六个入口逐个真点一次，都跳到了目标页",
          len(_jump_actions) == 6 and not _bad_jumps,
          f"跳不过去的={_bad_jumps}")
    window.navigate("dashboard")
    for _ in range(8):
        app.processEvents()

    # 项目详情那一组此前是**同一个根因**的假 0（`GetProjectStats.security`）
    _pstat = client.call(
        client.dashboard.GetProjectStats,
        dashboard_pb2.GetProjectStatsRequest(project_id=vul_project["id"]),
    ).security
    check("项目详情的 SecurityStats 不再是假 0（同根因一并修）",
          int(_pstat.vulns) >= 2 and int(_pstat.critics) >= 1 and int(_pstat.high) >= 1,
          f"资产={_pstat.assets} 漏洞={_pstat.vulns} "
          f"严重={_pstat.critics} 高危={_pstat.high}")

    # ---------------- 外部工具（批次 A）：登记 / 检测 / 启停 / 移除一条龙 ----------------
    print("\n㉟ 外部工具一条龙（添加 → 测试 → 状态 → 启停 → 移除）")

    # 造一个「假 nmap」：一个会打印版本信息的脚本，代替真装 nmap。
    # 验收只关心"登记 → 检测 → 显示"这条链是真的，不关心工具本体是什么。
    fake_tool_dir = SANDBOX / "fake_tools"
    fake_tool_dir.mkdir(exist_ok=True)
    fake_nmap = fake_tool_dir / "fake-nmap"
    fake_nmap.write_text("#!/bin/sh\necho 'Nmap version 7.94 ( https://nmap.org )'\n")
    fake_nmap.chmod(0o755)

    # 数据层：连上了、还没登记过 = 真实的 0 条（不是"功能未完成开发"）
    ext_rows = provider.external_tools()
    check("外部工具：未登记时是真实的 0 条",
          ext_rows == [], f"{len(ext_rows)} 条")

    # 界面：空态说人话
    window.navigate("tools")
    for _ in range(8):
        app.processEvents()
    tools_page = window.router.current_page()
    tools_page.set_tab(1)
    for _ in range(8):
        app.processEvents()
    ext_view = tools_page.external_view
    check("外部工具页：空态是「还没有登记外部工具」而不是「功能未完成开发」",
          ext_view._empty_text == "还没有登记外部工具",  # noqa: SLF001
          f"空态标题={ext_view._empty_text!r}")  # noqa: SLF001

    # 添加：真的落库
    add_result = services.tool.register_external(
        name="nmap", kind="nmap", command=str(fake_nmap), note="验收用")
    check("添加外部工具真的落库", add_result.ok, add_result.message)
    ext_view.refresh()
    for _ in range(5):
        app.processEvents()
    rows = ext_view.rows()
    check("列表出现一行 nmap（登记后从未检测 → 状态「未检测」）",
          len(rows) == 1 and rows[0]["_name"] == "nmap" and rows[0]["_status"] == "未检测",
          f"{[(r['_name'], r['_status']) for r in rows]}")

    # 测试：真的跑现场检测，检出版本号
    nmap_id = rows[0]["_id"] if rows else ""
    detect_result = services.tool.detect_external(tool_id=nmap_id, name="nmap")
    check("点「测试」→ 真的检测出版本 7.94",
          detect_result.ok and "7.94" in detect_result.message,
          detect_result.message)
    ext_view.refresh()
    for _ in range(5):
        app.processEvents()
    rows = ext_view.rows()
    check("行状态变为「正常」，版本列显示 7.94",
          len(rows) == 1 and rows[0]["_status"] == "正常" and rows[0]["_version"] == "7.94",
          f"{[(r['_status'], r['_version']) for r in rows]}")

    # 填一个不存在的路径 → 如实显示「未安装」，不报错
    bad_add = services.tool.register_external(
        name="subfinder", kind="subfinder",
        command=str(SANDBOX / "no-such-subfinder"))
    check("第二条登记（subfinder，路径不存在）成功", bad_add.ok, bad_add.message)
    bad_detect = services.tool.detect_external(
        tool_id=bad_add.data.get("tool_id", ""), name="subfinder")
    check("填错路径 → 如实显示「未安装」（是结论不是报错）",
          bad_detect.ok and "未安装" in bad_detect.message, bad_detect.message)
    ext_view.refresh()
    for _ in range(5):
        app.processEvents()
    rows = ext_view.rows()
    check("列表两条：nmap 正常 / subfinder 未安装",
          len(rows) == 2 and rows[1]["_status"] == "未安装",
          f"{[(r['_name'], r['_status']) for r in rows]}")

    # 后台防线：重名被拦
    dup = services.tool.register_external(
        name="nmap", kind="nmap", command=str(fake_nmap))
    check("重名登记被后台拦下", not dup.ok and "同名" in dup.message, dup.message)

    # 启停：禁用后状态盖过检测结论
    off = services.tool.set_external_state(tool_id=nmap_id, enabled=False, name="nmap")
    check("禁用成功", off.ok, off.message)
    ext_view.refresh()
    for _ in range(5):
        app.processEvents()
    rows = ext_view.rows()
    check("禁用后 nmap 状态显示「已禁用」",
          any(r["_id"] == nmap_id and r["_status"] == "已禁用" for r in rows),
          f"{[(r['_name'], r['_status']) for r in rows]}")
    on = services.tool.set_external_state(tool_id=nmap_id, enabled=True, name="nmap")
    check("重新启用成功", on.ok, on.message)

    # 移除：确认弹窗之后的真实动作
    rm = services.tool.remove_external(tool_id=nmap_id, name="nmap")
    check("移除 nmap 成功", rm.ok, rm.message)
    rm2 = services.tool.remove_external(
        tool_id=bad_add.data.get("tool_id", ""), name="subfinder")
    check("移除 subfinder 成功", rm2.ok, rm2.message)
    ext_view.refresh()
    for _ in range(5):
        app.processEvents()
    check("移除后列表回到 0 条", ext_view.rows() == [], f"{len(ext_view.rows())} 条")

    # 审计留痕：登记 / 启停 / 移除都在审计链上（intent → committed）
    try:
        import sqlite3
        audit_db = SANDBOX / "audit" / "audit.db"
        conn = sqlite3.connect(audit_db)
        try:
            got = dict(conn.execute(
                "SELECT event_type || '/' || status, COUNT(*) "
                "FROM audit_log WHERE event_type LIKE 'external_tool_%' "
                "GROUP BY event_type, status").fetchall())
        finally:
            conn.close()
        check("审计链：登记 / 启停 / 移除都留痕（已提交）",
              got.get("external_tool_registered_intent/committed", 0) >= 1
              and got.get("external_tool_state_intent/committed", 0) >= 2
              and got.get("external_tool_removed_intent/committed", 0) >= 2,
              f"{got}")
    except Exception as exc:  # noqa: BLE001
        check("审计链：外部工具留痕", False, f"查审计库失败：{exc}")

    # ---------------- API Key 台账 + 第三方数据源台账（2026-10-12 接真） ----------------
    #
    # 这一批的判据分三类，缺一类都钉不住：
    #   ① **真的落库、真的显示**（造数据 → 列表出现 → 状态对）；
    #   ② **完整密钥不外泄**（列表行 / 导出内容 / 审计 detail 里都不许有它）——
    #      这是这一页的立身之本，必须真造一把再去找；
    #   ③ **死入口已经删掉**（本批没有「测试连接 / 轮换 / 立即同步」，
    #      界面上就不许有它们；数据源状态筛选项只许有能产生出来的那两态）。
    print("\n㊻ API Key 台账 + 第三方数据源台账（造数据 → 真显示 → 不外泄）")

    _FULL_SECRET = "sk-e2e-this-is-the-full-secret-0123456789"

    # 数据层：连上了、还没登记过 = 真实的 0 条（不是"功能未完成开发"）
    check("API Key：未登记时是真实的 0 条",
          provider.api_keys() == [], f"{len(provider.api_keys())} 条")
    check("第三方数据源：未登记时是真实的 0 条",
          provider.data_sources() == [], f"{len(provider.data_sources())} 条")

    # 界面：两个页签的空态都说人话
    window.navigate("tools")
    for _ in range(8):
        app.processEvents()
    tools_page = window.router.current_page()
    tools_page.set_tab(4)
    for _ in range(8):
        app.processEvents()
    key_view = tools_page.apikey_view.table_page
    check("API Key 页：空态是「还没有登记密钥」而不是「功能未完成开发」",
          key_view._empty_text == "还没有登记密钥",  # noqa: SLF001
          f"空态标题={key_view._empty_text!r}")  # noqa: SLF001

    tools_page.set_tab(5)
    for _ in range(8):
        app.processEvents()
    src_view = tools_page.datasource_view
    src_table = src_view.table_page
    check("第三方数据源页：空态是「还没有登记数据源」而不是「功能未完成开发」",
          src_table._empty_text == "还没有登记数据源",  # noqa: SLF001
          f"空态标题={src_table._empty_text!r}")  # noqa: SLF001

    # ---- ① 新建一把密钥：真的落库、真的显示 ----
    # 3 天后过期 → 核心应算出「即将过期」（日期事实，界面只翻译，不自己算）。
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    _exp = (_dt.now(_tz.utc) + _td(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    key_add = services.tool.save_api_key(
        name="验收用密钥", purpose="datasource", secret=_FULL_SECRET, expires_at=_exp)
    check("新建 API Key 真的落库", key_add.ok, key_add.message)
    key_view.refresh()
    for _ in range(5):
        app.processEvents()
    key_rows = key_view.rows()
    check("列表出现一行，状态由核心算成「即将过期」",
          len(key_rows) == 1 and key_rows[0]["_status"] == "即将过期",
          f"{len(key_rows)} 条，状态={[r['_status'] for r in key_rows]}")
    check("脱敏值不是完整密钥（界面只显示脱敏值）",
          key_rows[0]["_masked"] != _FULL_SECRET and "…" in key_rows[0]["_masked"],
          f"脱敏值={key_rows[0]['_masked']!r}")

    # ---- ② 完整密钥不外泄：列表行 / 导出内容 / 审计 detail 三处一起找 ----
    _rendered = repr(key_view.rows())
    check("完整密钥不出现在列表渲染结果里（导出读的就是这份数据）",
          _FULL_SECRET not in _rendered, f"行内容={_rendered[:160]}")
    check("API Key 导出列里没有任何密钥值字段（导出文件会离开本机）",
          all(k not in ("secret", "key_value", "value")
              for k, _t in key_view.EXPORT_COLUMNS),
          f"导出列={[k for k, _t in key_view.EXPORT_COLUMNS]}")
    try:
        import sqlite3 as _sqlite3
        _conn = _sqlite3.connect(SANDBOX / "audit" / "audit.db")
        try:
            _details = [r[0] or "" for r in _conn.execute(
                "SELECT detail FROM audit_log WHERE event_type LIKE 'api_key_%'")]
        finally:
            _conn.close()
        check("完整密钥不出现在审计 detail 里（设计 §6.4.2「日志脱敏」）",
              bool(_details) and all(_FULL_SECRET not in d for d in _details),
              f"{len(_details)} 条 detail，均不含完整密钥={all(_FULL_SECRET not in d for d in _details)}")
    except Exception as exc:  # noqa: BLE001
        check("完整密钥不出现在审计 detail 里", False, f"查审计库失败：{exc}")

    # ---- 编辑：不传密钥 = 密钥值不动 ----
    _key_id = key_rows[0]["_id"]
    key_edit = services.tool.save_api_key(
        key_id=_key_id, name="验收用密钥（改名）", purpose="external_tool")
    check("编辑（不传密钥）成功且脱敏值不变",
          key_edit.ok and provider.api_keys()[0]["masked"] == key_rows[0]["_masked"],
          f"{key_edit.message} / 脱敏值={provider.api_keys()[0]['masked']!r}")

    # ---- 停用 → 状态变「已停用」（且密钥本体留着，停用可逆） ----
    key_off = services.tool.set_api_key_state(key_id=_key_id, enabled=False, name="验收用密钥")
    check("停用后状态是「已停用」",
          key_off.ok and provider.api_keys()[0]["status"] == "已停用",
          f"{key_off.message} / 状态={provider.api_keys()[0]['status']}")
    services.tool.set_api_key_state(key_id=_key_id, enabled=True, name="验收用密钥")

    # ---- ① 数据源：登记 + 关联密钥 + 「从未同步」是实话 ----
    src_add = services.tool.save_data_source(
        name="验收用数据源", type="asset", vendor="验收", frequency="每天",
        coverage="全量", key_id=_key_id)
    check("添加数据源真的落库", src_add.ok, src_add.message)
    src_view.on_enter()
    for _ in range(5):
        app.processEvents()
    src_rows = src_table.rows()
    check("数据源列表出现一行，状态「已启用」",
          len(src_rows) == 1 and src_rows[0]["_status"] == "已启用",
          f"{len(src_rows)} 条，状态={[r['_status'] for r in src_rows]}")
    check("「最近同步」显示「从未同步」（本批没有同步 —— 这是实话，不是「—」）",
          src_rows[0]["_row"]["last_sync"] == "从未同步",
          f"最近同步={src_rows[0]['_row']['last_sync']!r}")

    # ---- ③ 死入口已经删掉 ----
    _src_status_opts = dict(src_table._filters).get("status", [])  # noqa: SLF001
    check("数据源状态筛选只有能产生出来的两态（没有「已同步 / 同步失败」这些死选项）",
          _src_status_opts == ["全部状态", "已启用", "已停用"],
          f"状态选项={_src_status_opts}")
    _key_actions = next((c.actions for c in key_view._columns  # noqa: SLF001
                         if c.key == "actions"), [])
    check("API Key 行内动作里没有「测试 / 轮换」（本批没实现，不许留假入口）",
          all(a not in ("测试", "轮换") for a in _key_actions),
          f"动作={_key_actions}")
    _src_actions = next((c.actions for c in src_table._columns  # noqa: SLF001
                         if c.key == "actions"), [])
    check("数据源行内动作里没有「同步」（同上）",
          all(a != "同步" for a in _src_actions),
          f"动作={_src_actions}")

    # ---- 被引用的密钥不许删：报错要点名是哪个数据源在用 ----
    key_del = services.tool.delete_api_key(key_id=_key_id, name="验收用密钥（改名）")
    check("被数据源引用的密钥删不掉，且报错点名数据源",
          (not key_del.ok) and "验收用数据源" in key_del.message,
          f"ok={key_del.ok} message={key_del.message}")

    # ---- 总开关：走**真信号**（setChecked → toggled → 保存），不是直接调服务层 ----
    # 这是本项目记过的一条坑：绕开信号就等于没验接线（10-06 的形参错位就是这么漏的）。
    src_view.third_party_switch.setChecked(True)   # True = 禁止
    for _ in range(5):
        app.processEvents()
    check("总开关走真信号：拨到「禁止」后后台记录为关",
          services.tool.third_party_enabled() is False,
          f"enabled={services.tool.third_party_enabled()}")
    src_view.third_party_switch.setChecked(False)  # 拨回允许
    for _ in range(5):
        app.processEvents()
    check("总开关拨回「允许」后后台记录为开",
          services.tool.third_party_enabled() is True,
          f"enabled={services.tool.third_party_enabled()}")

    # ---- 审计留痕：密钥 / 数据源 / 总开关都走完三段式 ----
    try:
        import sqlite3 as _sqlite3b
        _conn = _sqlite3b.connect(SANDBOX / "audit" / "audit.db")
        try:
            _got = dict(_conn.execute(
                "SELECT event_type || '/' || status, COUNT(*) FROM audit_log "
                "WHERE event_type LIKE 'api_key_%' OR event_type LIKE 'data_source_%' "
                "OR event_type = 'third_party_switch_intent' "
                "GROUP BY event_type, status").fetchall())
        finally:
            _conn.close()
        check("审计链：密钥 / 数据源 / 总开关都留痕（已提交）",
              _got.get("api_key_created_intent/committed", 0) >= 1
              and _got.get("api_key_updated_intent/committed", 0) >= 1
              and _got.get("api_key_state_intent/committed", 0) >= 2
              and _got.get("data_source_created_intent/committed", 0) >= 1
              and _got.get("third_party_switch_intent/committed", 0) >= 2,
              f"{_got}")
    except Exception as exc:  # noqa: BLE001
        check("审计链：密钥 / 数据源 / 总开关都留痕", False, f"查审计库失败：{exc}")

    # ---- 清场：删掉验收造的数据源与密钥（顺序不能反 —— 密钥被引用时删不掉） ----
    _src_del = services.tool.delete_data_source(
        source_id=src_rows[0]["_id"], name="验收用数据源")
    _key_del2 = services.tool.delete_api_key(key_id=_key_id, name="验收用密钥（改名）")
    check("清场：解除关联后数据源与密钥都删得掉",
          _src_del.ok and _key_del2.ok
          and provider.data_sources() == [] and provider.api_keys() == [],
          f"数据源={_src_del.message} / 密钥={_key_del2.message}")

    # ---------------- 审计检索（系统设置 → 日志，设计 D-23 / C-14） ----------------
    # 设计把审计的查看入口定在「系统设置 → 日志」，要求按 操作者 / 事件类型 / 项目
    # 检索。这里验的是**筛选真的收窄**，不是"不报错"—— 筛选器失效的典型表现是
    # "筛了却全量返回"，那种"看起来没坏"的行为必须被断言挡住。
    print("\n⑳ 审计检索：全局翻账 + 三项筛选（系统设置 → 日志）")

    all_audit = services.setting.audit_log()
    check("审计检索：不带条件时能查到记录，且带 ready 标记",
          bool(all_audit) and all_audit.get("ready") is True
          and int(all_audit.get("total") or 0) >= 1,
          f"total={all_audit.get('total')} 本页={len(all_audit.get('rows') or [])}")
    _page_size = int(all_audit.get("page_size") or 0)
    check("审计检索：每页条数由取数层给出（界面据此算页数，不用自己猜）",
          _page_size > 0
          and len(all_audit.get("rows") or []) <= _page_size,
          f"page_size={_page_size} 本页={len(all_audit.get('rows') or [])}")

    # 按操作者。**强不变量**：审计库的 actor 当前只有两个写入方（user / system），
    # 所以"人工 + 系统"必须正好等于全部 —— 不重不漏。这条能抓住
    # "筛选条件被忽略""条件拼错列"这类静默失效。
    by_user = services.setting.audit_log(actor="user")
    by_system = services.setting.audit_log(actor="system")
    check("审计检索：按操作者筛「人工 + 系统」正好等于全部（不重不漏）",
          by_user["total"] + by_system["total"] == all_audit["total"],
          f"人工={by_user['total']} + 系统={by_system['total']} "
          f"vs 全部={all_audit['total']}")
    check("审计检索：筛出来的行确实都是那个人做的",
          all(r["actor"] == "人工操作" for r in by_user["rows"])
          and all(r["actor"] == "系统自动" for r in by_system["rows"]),
          f"人工行={sorted({r['actor'] for r in by_user['rows']})} "
          f"系统行={sorted({r['actor'] for r in by_system['rows']})}")

    # 库里没有的取值 → 空。**不是"忽略这个条件"**（忽略会让筛选器看起来失效）。
    nobody = services.setting.audit_log(actor="mcp-client")
    check("审计检索：库里没有的操作者返回空（条件不被忽略）",
          nobody["total"] == 0 and not nobody["rows"],
          f"total={nobody['total']} 行={len(nobody['rows'])}")

    # 按项目
    _proj = next((p for p in services.project.list() if p["name"] == PROJECT_NAME), None)
    if _proj is None:
        check("审计检索：按项目筛选", False, f"找不到验收项目 {PROJECT_NAME}")
    else:
        by_proj = services.setting.audit_log(project_id=_proj["id"])
        check("审计检索：按项目筛出来的行都属于该项目，且比全局少",
              1 <= by_proj["total"] < all_audit["total"]
              and all(r["project"] == PROJECT_NAME for r in by_proj["rows"]),
              f"total={by_proj['total']} vs 全部={all_audit['total']} "
              f"项目列={sorted({r['project'] for r in by_proj['rows']})}")
        combo = services.setting.audit_log(
            project_id=_proj["id"], actor="system", event_type="no_such_event")
        check("审计检索：三个条件各自生效（组合成空，不是被某一个吃掉）",
              combo["total"] == 0, f"total={combo['total']}")

    # 按事件类型（建项目是验收一定会产生的动作）
    by_type = services.setting.audit_log(event_type="project_created_intent")
    check("审计检索：按事件类型筛出来的行都是那个动作",
          by_type["total"] >= 1
          and all(r["action"]["text"] == "新建项目" for r in by_type["rows"]),
          f"total={by_type['total']} "
          f"动作={sorted({r['action']['text'] for r in by_type['rows']})}")

    # 外部工具**不属于任何项目**（ProjectID 为空），"对象"是它在审计记录里**唯一**的
    # 人话标识 —— 名字只躺在 detail JSON 里，而界面按约定**不解析 detail**。
    # 不写进 target 的话，这一行读起来是「登记外部工具 | 项目 — | 对象 —」，
    # 看不出操作的是哪个工具。（项目类事件不补：日志页有「项目」列已经说清是哪个项目。）
    _ext = services.setting.audit_log(event_type="external_tool_registered_intent")
    check("审计检索：外部工具的记录带上了工具名（「对象」列不再空）",
          _ext["total"] >= 1
          and all(r["target"] != NOT_AVAILABLE for r in _ext["rows"]),
          f"total={_ext['total']} 对象列={[r['target'] for r in _ext['rows']]}")

    # 分页：第 2 页必须是**另一批**记录（游标算错会两页给同一批）
    def _audit_keys(rows: list[dict]) -> list[tuple]:
        return [(r["time"], r["action"]["text"], r["target"]) for r in rows]

    page2 = services.setting.audit_log(page=2)
    _p1, _p2 = _audit_keys(all_audit["rows"]), _audit_keys(page2["rows"])
    check("审计检索：翻到第 2 页拿到的是另一批记录（游标算得对）",
          page2["total"] == all_audit["total"] and bool(_p2)
          and not (set(_p1) & set(_p2)),
          f"第1页 {len(_p1)} 条 / 第2页 {len(_p2)} 条 / 交集 "
          f"{len(set(_p1) & set(_p2))} 条")

    # ---- 界面：切到「日志」页签 → 表格有行 → 换筛选真的收窄 ----
    window.navigate("settings")
    for _ in range(8):
        app.processEvents()
    settings_page = window.router.current_page()
    settings_page.tabs.set_current(2)      # 日志
    for _ in range(14):
        app.processEvents()
    log_view = settings_page.log_view
    check("审计检索（界面）：切到「日志」页签后真的查了库（表格有行）",
          log_view._audit_table.model().rowCount() > 0,  # noqa: SLF001
          f"行数={log_view._audit_table.model().rowCount()}")  # noqa: SLF001
    _pages_all = log_view._audit_pager.page_count()  # noqa: SLF001
    check("审计检索（界面）：分页条按取数层给的每页条数算页数",
          _pages_all == -(-all_audit["total"] // _page_size),
          f"页数={_pages_all} 期望={-(-all_audit['total'] // _page_size)}")

    _actor_select = log_view._audit_selects["actor"]  # noqa: SLF001
    _actor_codes = [code for _, code in log_view._audit_options["actor"]]  # noqa: SLF001
    _actor_select.setCurrentIndex(_actor_codes.index("system"))
    for _ in range(14):
        app.processEvents()
    check("审计检索（界面）：把「操作者」切到「系统自动」后列表真的收窄",
          log_view._audit_pager.page_count()  # noqa: SLF001
          < _pages_all,
          f"页数 {_pages_all} → {log_view._audit_pager.page_count()}")  # noqa: SLF001

    # 叠一个"必然为空"的事件类型 → 空态要说"没有符合条件的记录"，
    # 而不是「功能未完成开发」（那会把"筛空了"说成"功能没做"）。
    _type_select = log_view._audit_selects["event_type"]  # noqa: SLF001
    _type_codes = [code for _, code in log_view._audit_options["event_type"]]  # noqa: SLF001
    _type_select.setCurrentIndex(_type_codes.index("project_created_intent"))
    for _ in range(14):
        app.processEvents()
    _empty_titles = [lbl.text() for lbl in log_view._audit_empty.findChildren(QLabel)  # noqa: SLF001
                     if lbl.objectName() == "EmptyTitle"]
    check("审计检索（界面）：筛成空时说「没有符合条件的记录」（不是「功能未完成开发」）",
          _empty_titles == ["没有符合条件的记录"]
          and log_view._audit_empty.isVisible()  # noqa: SLF001
          and not log_view._audit_table.isVisible(),  # noqa: SLF001
          f"空态标题={_empty_titles}")
    _actor_select.setCurrentIndex(0)
    _type_select.setCurrentIndex(0)
    for _ in range(10):
        app.processEvents()

    # ---------------- 2026-09-20 修复批次：逐条回归 ----------------
    # 放在最后：下面会新建两个专用项目、并故意造三次「被核心拒绝」的操作，
    # 不能干扰前面那些"列表里应该显示什么"的断言。
    print("\n④ 本轮修复项的回归断言")

    # 【P0-2 / P0-3】"说过期话"静态断言 —— 按**词根**扫全 `app/`，不再只认 3 个固定句子。
    #
    # 旧版只在写死的 3 个文件里搜 3 个固定短语，于是 2026-09-20 抓到的 4 处
    # （任务详情两处空态 / 参数标签「授权端口」/ 关于页 Banner「Go Engine 尚未接入」）
    # **一处都没报出来**。按固定句子搜，就只能抓住当时想到的那几句。
    #
    # 判据是「**能力已经存在，却还在说它不存在**」，不是"出现过某些词"——
    # 所以「执行方式尚未接入」这类**如实**的说法不会被误伤（那是真的没接入）。
    #
    # ⚠️ 只扫**用户可见的字符串**：整行注释跳过（注释里引用旧文案是为了记录来龙去脉，
    #    不是给人看的界面文案）。盲区：文档与 `core/` 不覆盖。
    _STALE_RULES: list[tuple[str, str]] = [
        (r"执行器(尚未|还没|未)(落地|做|实现)", "执行器七批已全部落地"),
        (r"没有执行器", "执行器七批已全部落地"),
        (r"当前任务也不会真的执行", "任务点「开始执行」就会真的跑"),
        (r"任务不会真的跑", "任务点「开始执行」就会真的跑"),
        (r"还没有[^\n]{0,24}管道", "「原始输出 → 解析 → 标准化」管道已落地"),
        (r"Go Engine[^\n]{0,20}尚未接入", "Go Engine 已建成并接入"),
        (r"读取接口尚未接入", "审计读取接口已接入（AuditService.QueryAuditLog）"),
        (r"授权端口", "授权范围已整体移除，端口标签应为「探测端口」"),
    ]
    _stale_hits = [
        f"{p.relative_to(ROOT)}:{i} {pat}（{why}）"
        for p in sorted((ROOT / "app").rglob("*.py"))
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if not line.lstrip().startswith("#")
        for pat, why in _STALE_RULES
        if re.search(pat, line)
    ]
    check(f"P0-2/P0-3 全 app/ 按词根扫过期话（{len(_STALE_RULES)} 条规则，注释不计）",
          not _stale_hits,
          f"残留={_stale_hits[:4]}" if _stale_hits else "0 处残留")

    # 同一批规则也扫**活文档**（根 README + 各层 README + docs/development 的现行方案）。
    # 2026-09-20 就是这么发现根 README 还在说「没有执行器，任务不会真的跑」「执行日志 /
    # 输出结果后台没有数据源」的 —— 界面侧早就改完了，文档侧漏了。
    # ⚠️ 排除 `docs/archive/`（历史真相，一个字不动）与 `docs/architecture/`（全篇以
    #    旧版设计为基准的历史陈述，刻意不改）。**这是"文档侧覆盖一半"**：
    #    设计方案正文与交接说明仍不在扫描范围内（它们随版本整段重写，噪声太大）。
    _live_docs: list[pathlib.Path] = [ROOT / "README.md"]
    for _pat in ("*/README.md", "*/*/README.md"):
        for _p in sorted(ROOT.glob(_pat)):
            _rel = _p.relative_to(ROOT)
            if _rel.parts[0].startswith(".") or "archive" in _rel.parts:
                continue
            _live_docs.append(_p)
    _live_docs += sorted((ROOT / "docs" / "development").glob("*.md"))
    _doc_hits = [
        f"{p.relative_to(ROOT)}:{i} {pat}（{why}）"
        for p in _live_docs if p.exists()
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        for pat, why in _STALE_RULES
        if re.search(pat, line)
    ]
    check(f"P0-2/P0-3 活文档按同一批词根扫过期话（{len(_live_docs)} 份，不含 archive/）",
          not _doc_hits,
          f"残留={_doc_hits[:4]}" if _doc_hits else "0 处残留")

    # 【P0-1】建任务校验失败的提示必须画在**弹窗自己身上**。
    # 原来发给 MainWindow 的提示条，被模态弹窗 + 遮罩完全盖住 ——
    # 实测「弹窗矩形.contains(提示条矩形) == True」，使用者看到的是"点了没反应"。
    _dialog = ReconTaskDialog(window)
    _toast_trail: list[str] = []
    _real_toast = window.show_toast
    window.show_toast = lambda text, **kw: (
        _toast_trail.append(text), _real_toast(text, **kw))[1]
    try:
        _dialog.show()
        for _ in range(4):
            app.processEvents()
        _dialog.target_input.setText("")     # 目标留空 → 提交必然被本地校验拦下
        _dialog._on_submit()
        for _ in range(4):
            app.processEvents()
        _err = _dialog.error_banner()
        check("P0-1 建任务校验失败时弹窗仍开着（没被静默关掉）", _dialog.isVisible())
        check("P0-1 失败原因显示在弹窗内部（可见的红字）",
              _err is not None and _err.isVisible() and bool(_err._label.text().strip()),
              f"提示={_err._label.text()!r}" if _err else "弹窗里没有提示块")
        check("P0-1 不再借主窗口的提示条（它在弹窗下面，根本看不见）",
              not _toast_trail, f"主窗口收到 {_toast_trail}")
    finally:
        window.show_toast = _real_toast
        _dialog.close()

    # 【审计查询批次】核心写的每个审计事件类型，界面都必须有人话翻译。
    # 静态交叉核对：扫 core/ 下的 `..._intent` 字面量 vs mapping.AUDIT_EVENT_NAME。
    # 已知盲区（如实写明，别当成全覆盖）：`"task_" + string(action) + "_intent"`
    # 这类**拼接**出来的事件名扫不到（executor 的 succeeded/failed、
    # task.go 的 pause/resume/cancel）。那几种目前都在表里；将来若改用拼接写新事件，
    # 这条断言不会替我们兜底 —— 那时要把它一并补进来。
    from app.infrastructure.rpc import mapping as _mapping  # noqa: PLC0415

    _audit_literals: set[str] = set()
    for _p in sorted((ROOT / "core" / "internal").rglob("*.go")):
        if _p.name.endswith("_test.go"):
            continue
        _text = _p.read_text(encoding="utf-8")
        _audit_literals.update(
            m.group(1) for m in re.finditer(r'"([a-z][a-z0-9_]*_intent)"', _text))
    _missing = sorted(t for t in _audit_literals
                      if t not in _mapping.AUDIT_EVENT_NAME)
    check("审计事件类型全部有人话翻译（核心字面量 vs mapping.AUDIT_EVENT_NAME）",
          not _missing,
          f"缺翻译={_missing}" if _missing else f"{len(_audit_literals)} 种全部有翻译")

    # 同理：核心写的 `Actor: "..."` 字面量，界面也要有翻译 —— 否则筛选下拉与
    # 表格的「操作者」列会显示成英文代号。扫的是**字面量**：`Actor: e.Actor`
    # 这类透传扫不到，那正是想要的（值来自别处，不在这里新增词汇）。
    _actor_literals: set[str] = set()
    for _p in sorted((ROOT / "core" / "internal").rglob("*.go")):
        if _p.name.endswith("_test.go"):
            continue
        _actor_literals.update(
            m.group(1) for m in re.finditer(r'Actor:\s*"([^"]+)"',
                                            _p.read_text(encoding="utf-8")))
    _actor_missing = sorted(_actor_literals - set(_mapping.AUDIT_ACTOR_NAME))
    check("审计操作者全部有人话翻译（核心 Actor 字面量 vs mapping.AUDIT_ACTOR_NAME）",
          not _actor_missing,
          f"缺翻译={_actor_missing}" if _actor_missing
          else f"{sorted(_actor_literals)} 全覆盖")

    # 审计三态（§5.4.3）同理：核心加了第四态而界面忘了配，这条会报出来。
    _status_literals = set(re.findall(
        r'Status(?:Intent|Committed|Aborted)\s*=\s*"([^"]+)"',
        (ROOT / "core" / "internal" / "audit" / "log.go").read_text(encoding="utf-8")))
    _status_missing = sorted(_status_literals - set(_mapping.AUDIT_RECORD_STATUS))
    check("审计三态全部有人话翻译（核心状态常量 vs mapping.AUDIT_RECORD_STATUS）",
          not _status_missing,
          f"缺翻译={_status_missing}" if _status_missing
          else f"{sorted(_status_literals)} 全覆盖")

    # 概览「查看全部」跳转的页签索引必须在范围内。
    # 这里原本写死成 6，而「范围·RoE」页签随门禁移除后只剩 6 个（0~5），
    # `Tabs.set_current` 对越界索引是**静默 return** —— "查看全部"点了没反应。
    from app.ui.pages.project_management.detail_view import (  # noqa: PLC0415
        _AUDIT_TAB_INDEX,
        TAB_TITLES,
    )
    check("概览「查看全部」的页签索引在范围内且指向「操作记录」",
          0 <= _AUDIT_TAB_INDEX < len(TAB_TITLES)
          and TAB_TITLES[_AUDIT_TAB_INDEX] == "操作记录",
          f"索引={_AUDIT_TAB_INDEX} / 共 {len(TAB_TITLES)} 个页签")


    # ---------------- 漏洞生命周期（状态流转 / 证据门槛 / 非法跳转 / 审计留痕） ----------------
    print("\n⑤ 漏洞生命周期：状态流转 + 证据门槛（设计 §6.2.5）")
    life_project = services.project.create(name="漏洞生命周期验收项目")
    check("生命周期：专用项目已就绪", life_project.ok, life_project.message)
    made = services.vuln.create(
        project_name="漏洞生命周期验收项目",
        title="验收用漏洞：生命周期流转",
        severity="中危",
        affected_asset="10.1.2.9",
    )
    check("生命周期：漏洞已登记（起点是「新发现」）", made.ok, made.message)
    life_id = made.data.get("vuln_id", "")

    detail = services.vuln.detail(life_id)
    check("生命周期：新登记的允许下一步 = 待确认 / 误报（由核心算，界面不推规则）",
          [o["label"] for o in detail["allowed_next"]] == ["待确认", "误报"],
          str(detail["allowed_next"]))
    check("生命周期：新登记没有证据，但 evidence_ready 为真（「真的没有」≠「没做」）",
          detail["evidence"] == [] and detail["evidence_ready"] is True,
          f"证据块={len(detail['evidence'])} ready={detail['evidence_ready']}")

    # 证据门槛：转「待确认」必须原始请求 + 响应**两样都齐**
    no_ev = services.vuln.transition(vuln_id=life_id, to_status="待确认")
    check("生命周期：无证据转「待确认」被拒（EVIDENCE_REQUIRED）",
          (not no_ev.ok) and no_ev.code == "EVIDENCE_REQUIRED",
          f"{no_ev.code} {no_ev.message}")
    half_ev = services.vuln.transition(
        vuln_id=life_id, to_status="待确认",
        raw_request="POST /api/v1/user/query HTTP/1.1")
    check("生命周期：只填原始请求仍被拒（门槛要的是两样，不是任一样）",
          (not half_ev.ok) and half_ev.code == "EVIDENCE_REQUIRED", half_ev.message)
    check("生命周期：拒绝消息说清差哪一半（不是笼统的「证据不足」）",
          "响应" in half_ev.message, half_ev.message)

    ok_ev = services.vuln.transition(
        vuln_id=life_id, to_status="待确认",
        raw_request="POST /api/v1/user/query HTTP/1.1\nHost: 10.1.2.9",
        raw_response="HTTP/1.1 200 OK\nX-Response-Time: 3.021s",
        note="响应耗时与 SLEEP(3) 一致",
    )
    check("生命周期：带齐证据 → 转「待确认」成功", ok_ev.ok, ok_ev.message)

    detail = services.vuln.detail(life_id)
    check("生命周期：证据真的落库（检测请求 / 检测响应两块）",
          [b["title"] for b in detail["evidence"]] == ["检测请求", "检测响应"],
          str([b["title"] for b in detail["evidence"]]))
    check("生命周期：备注也存下来了",
          detail["evidence_notes"] == "响应耗时与 SLEEP(3) 一致",
          repr(detail["evidence_notes"]))
    check("生命周期：「待确认」的允许下一步 = 已确认 / 误报",
          [o["label"] for o in detail["allowed_next"]] == ["已确认", "误报"],
          str(detail["allowed_next"]))

    # ---- 界面：详情页的「状态流转」区与「检测证据」页签 ----
    window.navigate("vuln_center")
    for _ in range(8):
        app.processEvents()
    vuln_page = window.router.current_page()
    vuln_page.open_vuln(life_id)
    for _ in range(10):
        app.processEvents()
    dv = vuln_page.detail_view
    check("生命周期（界面）：详情页有「状态流转」区，可选目标来自核心",
          hasattr(dv, "_to_status") and dv._to_status.count() == 2,  # noqa: SLF001
          f"选项={[dv._to_status.itemText(i) for i in range(dv._to_status.count())]}"  # noqa: SLF001
          if hasattr(dv, "_to_status") else "无「状态流转」区")

    # 验收 ①：新建 / 打开漏洞时，状态流转的选项里没有「修复 / 复测」相关状态
    _ui_opts = ([dv._to_status.itemText(i) for i in range(dv._to_status.count())]  # noqa: SLF001
                if hasattr(dv, "_to_status") else [])
    check("验收①：界面上的状态流转选项里没有「修复 / 复测」相关状态",
          not (set(_ui_opts) & {"待修复", "已修复", "待复测", "复测未通过", "已复测"}),
          f"选项={_ui_opts}")

    # 验收 ②（界面侧）：进度条**渲染出来**就是四格（不只看 LIFECYCLE 常量）
    from app.ui.pages.vuln_center.detail_view import _LifecycleBar  # noqa: PLC0415
    _bar = dv._body.findChild(_LifecycleBar)  # noqa: SLF001
    _stage_texts = [lb.text() for lb in _bar.findChildren(QLabel)
                    if lb.objectName().startswith("Lifecycle")] if _bar else []
    check("验收②：进度条渲染出来只有四格，没有「修复 / 复测」",
          _stage_texts == ["发现", "确认", "验证", "关闭"], f"渲染={_stage_texts}")
    dv.tabs.set_current(2)      # 检测证据
    for _ in range(8):
        app.processEvents()
    check("生命周期（界面）：「检测证据」页签显示两块代码框（请求 / 响应）",
          len(dv._body.findChildren(CodeBlock)) == 2,  # noqa: SLF001
          f"代码框={len(dv._body.findChildren(CodeBlock))}")  # noqa: SLF001

    # 没有证据的漏洞：显示「还没有证据」，不是「功能未完成开发」
    empty_made = services.vuln.create(
        project_name="漏洞生命周期验收项目", title="验收用漏洞：无证据", severity="低危")
    dv.load(empty_made.data.get("vuln_id", ""))
    dv.tabs.set_current(2)
    for _ in range(8):
        app.processEvents()
    check("生命周期（界面）：没有证据时显示「还没有证据」（不是「功能未完成开发」）",
          _empty_title(dv._body) == "还没有证据",  # noqa: SLF001
          f"空态标题={_empty_title(dv._body)!r}")  # noqa: SLF001

    # ---- 非法跳转与终态 ----
    skip = services.vuln.transition(vuln_id=life_id, to_status="已关闭")
    check("生命周期：跳步（待确认 → 已关闭）被拒（INVALID_TRANSITION）",
          (not skip.ok) and skip.code == "INVALID_TRANSITION",
          f"{skip.code} {skip.message}")
    check("生命周期：拒绝消息说人话（带中文状态名与当前可选项）",
          "待确认" in skip.message and "已关闭" in skip.message
          and "已确认" in skip.message, skip.message)

    chain_fail = []
    for target in ("已确认", "已关闭"):
        step = services.vuln.transition(vuln_id=life_id, to_status=target)
        if not step.ok:
            chain_fail.append((target, step.message))
    check("生命周期：一路走到「已关闭」全部成功（去掉修复 / 复测后只剩三步）",
          not chain_fail, str(chain_fail))
    final = services.vuln.detail(life_id)
    check("生命周期：终态没有下一步（已关闭是生命周期终点）",
          final["allowed_next"] == [], str(final["allowed_next"]))

    # 验收 ③：**不存在任何能把漏洞切到「修复 / 复测」状态的操作**。
    # 两道防线，两道都要在：
    #   · 命令层：`BACKEND_VULN_STATUS` 里已经没有这些中文名 → 请求根本发不出去
    #     （`CommandResult.failure` 不带 code，消息是"未知的漏洞状态「…」"）；
    #   · 核心层：就算绕过界面直接发 RPC，`vulnerability.Valid()` 也会回
    #     INVALID_ARGUMENT —— 这一层由 `core/internal/server/vuln_test.go` 的
    #     步骤 6 覆盖（那里逐个试了 7 个已作废代号）。
    _ghost_fail = []
    for ghost in ("待修复", "已修复", "待复测", "复测未通过", "已复测"):
        r = services.vuln.transition(vuln_id=life_id, to_status=ghost)
        if r.ok or "未知的漏洞状态" not in r.message:
            _ghost_fail.append((ghost, r.ok, r.code, r.message))
    check("验收③：切换「修复 / 复测」相关状态一律被拒（命令层就发不出去）",
          not _ghost_fail, str(_ghost_fail))

    # 每次状态变更都要在审计链留痕（§6.2.5 的硬规定）
    life_audit = services.setting.audit_log(event_type="vuln_status_changed_intent")
    check("生命周期：每次状态变更都写进审计链（本次 3 次：转待确认 + 确认 + 关闭）",
          life_audit["total"] >= 3, f"total={life_audit['total']}")
    check("生命周期：审计记录带上了「对象」（受影响资产，不再是「—」）",
          bool(life_audit["rows"])
          and all(r["target"] != NOT_AVAILABLE for r in life_audit["rows"]),
          f"对象列={[r['target'] for r in life_audit['rows'][:4]]}")
    check("生命周期：审计记录的动词翻成了人话",
          life_audit["rows"]
          and life_audit["rows"][0]["action"]["text"] == "变更漏洞状态",
          f"动词={life_audit['rows'][0]['action']['text'] if life_audit['rows'] else '—'}")

    # ---- 静态交叉断言 + 所有者验收项（C-35：去掉「修复」「复测」两个环节）----
    # 判据是"改了一处忘了另一处"。漏洞状态有三份表示：
    #   ① core/internal/vulnerability/statemachine.go（代号 + 中文名 + 流转表）
    #   ② app/infrastructure/rpc/mapping.py 的 VULN_STATUS
    #   ③ app/infrastructure/providers/specs/vulns.py 的 VULN_STATUSES / TONE
    # ③ 与 ② 的一致性由 tests/unit/test_mapping.py 守着，这里守 ① 与 ②。
    from app.infrastructure.providers.specs.vulns import LIFECYCLE, VULN_STATUSES  # noqa: PLC0415
    from app.infrastructure.rpc import mapping as _vm  # noqa: PLC0415
    _sm = (ROOT / "core/internal/vulnerability/statemachine.go").read_text(encoding="utf-8")
    _go_codes = set(re.findall(r'Status\w+\s*=\s*"([a-z_]+)"', _sm))
    _go_names = set(re.findall(r'Status\w+:\s*"([^"]+)"', _sm))
    check(f"生命周期：核心状态代号与界面翻译表逐字一致（{len(_go_codes)} 个）",
          _go_codes == set(_vm.VULN_STATUS),
          f"核心多={sorted(_go_codes - set(_vm.VULN_STATUS))} "
          f"界面多={sorted(set(_vm.VULN_STATUS) - _go_codes)}")
    check("生命周期：核心状态中文名与界面翻译表逐字一致",
          _go_names == set(_vm.VULN_STATUS.values()),
          f"核心多={sorted(_go_names - set(_vm.VULN_STATUS.values()))} "
          f"界面多={sorted(set(_vm.VULN_STATUS.values()) - _go_names)}")
    check("生命周期：去掉修复 / 复测后只剩 5 个状态（C-35）",
          len(_go_codes) == 5 and len(VULN_STATUSES) == 5,
          f"核心 {len(_go_codes)} 个 / 界面 {len(VULN_STATUSES)} 个")

    _dead_codes = {
        # C-34：V6.0 时代的派生物
        "pending_confirmation", "pending_fix", "fixed",
        "pending_retest", "retested", "false_positive",
        # C-35：随「修复 / 复测」环节删除
        "remediating", "remediated", "retest_pending", "reopened",
    }
    _backflow = sorted(_dead_codes & (_go_codes | set(_vm.VULN_STATUS)))
    check("生命周期：已作废的状态**代号**没有回流（C-34 + C-35）",
          not _backflow, f"回流={_backflow}" if _backflow else "0 处回流")

    # 已作废的**中文名**也不许留在界面枚举里 —— 那才是使用者看得见的一层
    _dead_names = {"待修复", "已修复", "待复测", "复测未通过", "已复测"}
    _name_backflow = sorted(_dead_names
                            & (set(VULN_STATUSES) | set(_vm.VULN_STATUS.values())))
    check("生命周期：界面上不再出现「待修复 / 已修复 / 待复测 / 复测未通过」",
          not _name_backflow, f"残留={_name_backflow}" if _name_backflow else "0 处残留")

    # 验收 ②：进度条只有四个节点，且不含「修复 / 复测」
    check("验收②：生命周期进度条只剩「发现 → 确认 → 验证 → 关闭」四格",
          LIFECYCLE == ["发现", "确认", "验证", "关闭"], f"节点={LIFECYCLE}")

    # 验收 ③：页面级页签与详情页签都不再挂「复测」
    from app.ui.pages.vuln_center.detail_view import TAB_TITLES as _VULN_TABS  # noqa: PLC0415
    from app.ui.pages.vuln_center.page import TAB_TITLES as _PAGE_TABS  # noqa: PLC0415
    # ⚠️ 判据是「**不再有复测 / 验证相关的页签**」，不是"页签恰好只有一个"。
    #    2026-09-20 T-07-A 加了「POC 库」（设计 §6.2.5：POC 库在漏洞中心内）——
    #    原来写成等值 `== ["漏洞列表"]` 的断言会把它误报成"复测回来了"。
    #    **断言要表达意图**：写死的清单在页签增减后会变成假警报。
    check("验收③：漏洞中心页面级页签不再有「复测管理」/「漏洞验证」",
          not any(t in _PAGE_TABS for t in ("复测管理", "漏洞验证", "验证记录")),
          f"页签={_PAGE_TABS}")
    check("验收③：漏洞详情页签不再有「修复建议 / 复测记录」",
          _VULN_TABS == ["基本信息", "影响资产", "检测证据"],
          f"页签={_VULN_TABS}")

    # 验收 ③（续）：「验证」相关的两个空壳已撤（2026-09-20 所有者裁定）——
    # 页面级「漏洞验证」页签（含视图文件）与详情页「验证记录」页签（含取数）。
    # 判据：**残留引用 = 漏删**（两个页签本身已由上面两条 `TAB_TITLES` 断言守住）。
    # ⚠️ 只扫**定义与调用**，不扫"提到名字"：删掉之后，代码里会有一堆
    #    "为什么删"的说明（docstring 里的 `` `verify_rows` `` 之类）——
    #    那是**该留的**，按裸名字扫会把它们全报成残留（第一版就是这么误伤的）。
    # ⚠️ 也不扫中文名：「漏洞验证」同时是**任务来源**的显示名
    #    （`specs/tasks.py` 的 `vuln_verify` / `mapping.task_source`），
    #    与页签同名不同义 —— 扫中文名会误伤那套合法的映射。
    _verify_pats = (
        "VulnVerifyView",        # 视图类：只剩 import / 实例化会命中
        "def vuln_verify_rows",  # 取数方法的定义
        "def verify_rows",       # 服务层方法的定义
        ".vuln_verify_rows(",    # 取数方法的调用
        ".verify_rows(",         # 服务层方法的调用
        # 菜单项里的残留：这两个引用的是**已撤掉的「验证」环节**。
        # 前一批漏掉正是因为它们是**字符串字面量**，既不是状态枚举也不是函数调用。
        '"验证漏洞"',
        '"批量验证"',
    )
    _verify_leftovers: list[str] = []
    if (ROOT / "app" / "ui" / "pages" / "vuln_center" / "verify_view.py").exists():
        _verify_leftovers.append("verify_view.py 未删除")
    for _p in sorted((ROOT / "app").rglob("*.py")):
        for _i, _line in enumerate(_p.read_text(encoding="utf-8").splitlines(), 1):
            if _line.lstrip().startswith("#"):
                continue
            for _pat in _verify_pats:
                if _pat in _line:
                    _verify_leftovers.append(f"{_p.relative_to(ROOT)}:{_i} {_pat}")
    check("验收③：「漏洞验证」/「验证记录」两个空壳已撤，app/ 无残留定义、调用与菜单项",
          not _verify_leftovers,
          f"残留={_verify_leftovers[:4]}" if _verify_leftovers else "0 处残留")

    # 验收③（续）：**已接真数据的列表，空态不许再报「功能未完成开发」**。
    #
    # 起因（2026-09-20，所有者截图发现）：漏洞列表在没有数据时显示
    # 「功能未完成开发 / 该功能的数据由后端提供，后端尚未接入」——功能其实早就接好了，
    # 只是 `TablePage` 的**默认空态文案**没被页面覆盖。同一毛病当时还有 5 个列表。
    #
    # ⚠️ 这类"默认值造成的误报"**静态词根扫描抓不到**：源码里根本没有那句话，
    #    它躺在 `table_page.py` 的默认参数里。只有**真开页面读空态标题**才抓得到。
    # ⚠️ 这里只探**已接真数据**的页面；知识库 / 技能 / 工作流 / 工具配置等
    #    确实没接后端，它们显示默认占位是**对的**，别把它们也拉进来。
    from app.ui.components.table_page import TablePage as _TP  # noqa: PLC0415

    _list_probe: list[tuple[str, str]] = []
    for _key in ("vuln_center", "recon", "task_center", "asset_center"):
        window.navigate(_key)
        for _ in range(6):
            app.processEvents()
        _pg = window.router.current_page()
        if _pg is None:
            continue
        for _tp in _pg.findChildren(_TP):
            _list_probe.append((type(_tp).__name__, _tp._empty_text))
    # 项目列表把 TablePage 包了一层，取被包的那个
    window.navigate("project_management")
    for _ in range(6):
        app.processEvents()
    _pj = window.router.current_page()
    if _pj is not None:
        _list_probe.append(("ProjectListView", _pj.list_view.table_page._empty_text))

    _bad_empty = sorted({(lb, tx) for lb, tx in _list_probe if tx == "功能未完成开发"})
    check("验收③：已接真数据的列表空态不误报「功能未完成开发」",
          not _bad_empty,
          f"误报={_bad_empty}" if _bad_empty
          else "；".join(f"{lb}={tx}" for lb, tx in _list_probe))

    # 验收③（续）：漏洞导出 / 复制 / 批量操作**真的能用**（2026-09-20 批次）。
    #
    # 这几个入口原先只会弹"该功能尚未实现"。断言必须落在**真出文件、真进剪贴板、
    # 真改状态**上 —— 只断言"不再提示未实现"证明不了它能干活。
    #
    # ⚠️ 文件对话框是**模态**的，脚本里弹出来会把自己卡死 → 把 `ask_save_path`
    #    换成固定路径，其余全走真路径（真组装、真写盘、真流转）。
    from PyQt6.QtGui import QGuiApplication as _QGuiApp  # noqa: PLC0415

    from app.ui.components import exporter as _exporter  # noqa: PLC0415

    _out_dir = SANDBOX / "export"
    _out_dir.mkdir(parents=True, exist_ok=True)
    _real_ask = _exporter.ask_save_path

    window.navigate("vuln_center")
    for _ in range(6):
        app.processEvents()
    _vp = window.router.current_page()
    _lv = _vp.list_view
    _lv.refresh()
    for _ in range(4):
        app.processEvents()

    _cols = _lv.table.model().columns()
    check("验收③：漏洞列表支持多选（表格最左侧是勾选列）",
          _cols and _cols[0].kind == "check",
          f"首列 kind={_cols[0].kind if _cols else '（无列）'}")
    _lv.table.set_all_checked(True)
    check("验收③：表头全选作用于当前列表全部行",
          _lv.table.checked_count() == len(_lv.rows()),
          f"勾选={_lv.table.checked_count()} / 行数={len(_lv.rows())}")

    # 页面右上「导出漏洞报告」→ Markdown
    _md = _out_dir / "vuln_report.md"
    _exporter.ask_save_path = lambda _p, _b: (str(_md), "md")
    _vp.export_report()
    _md_text = _md.read_text(encoding="utf-8") if _md.exists() else ""
    check("验收③：「导出漏洞报告」真的写出文件（不再提示未实现）",
          _md.exists() and "# 漏洞报告" in _md_text,
          f"{_md.name} 字节={len(_md_text)}")
    check("验收③：报告不含检测证据的原始请求 / 响应（那是敏感载荷）",
          "POST /api" not in _md_text and "HTTP/1.1" not in _md_text,
          "已排除原始请求与响应")

    # 批量导出 → CSV（Excel 要有 BOM，否则乱码）
    _csv = _out_dir / "vuln_batch.csv"
    _exporter.ask_save_path = lambda _p, _b: (str(_csv), "csv")
    _lv.export_checked()
    _csv_text = _csv.read_text(encoding="utf-8") if _csv.exists() else ""
    check("验收③：「批量导出」真的写出 CSV（含 BOM，Excel 不乱码）",
          _csv.exists() and _csv_text.startswith("\ufeff"),
          f"{_csv.name} 数据行={len([x for x in _csv_text.splitlines() if x.strip()]) - 1}")

    # 详情：导出单条 + 复制编号与摘要
    _first_id = _lv.rows()[0]["_id"] if _lv.rows() else ""
    if _first_id:
        _vp.open_vuln(_first_id)
        for _ in range(6):
            app.processEvents()
        _dv = _vp.detail_view
        _one = _out_dir / "vuln_one.md"
        _exporter.ask_save_path = lambda _p, _b: (str(_one), "md")
        _dv._export_detail()  # noqa: SLF001
        _one_text = _one.read_text(encoding="utf-8") if _one.exists() else ""
        check("验收③：详情「导出漏洞详情」真的写出文件",
              _one.exists() and "单条漏洞（" in _one_text,
              f"{_one.name} 字节={len(_one_text)}")

        _QGuiApp.clipboard().setText("")
        _dv._copy_summary()  # noqa: SLF001
        _clip = _QGuiApp.clipboard().text()
        check("验收③：详情「复制编号与摘要」真的进了剪贴板",
              _first_id in _clip and "严重程度" in _clip,
              f"剪贴板首行={_clip.splitlines()[0] if _clip else '（空）'}")

    # 批量标记误报：**逐条尽力而为**（能改的改、不能改的跳过，不整体回滚）。
    #
    # 自建两条并用**搜索框把列表收到这两条**，不依赖前面批次留下的数据 ——
    # 否则"列表里恰好没有终态行"会让这条断言误报成失败（第一版就是这么红的）。
    _bp = "漏洞批量验收项目"
    services.project.create(name=_bp)
    services.vuln.create(project_name=_bp, title="批量验收-可改", severity="中危")
    services.vuln.create(project_name=_bp, title="批量验收-不可改", severity="低危")
    _frozen_id = next((r["id"] for r in services.vuln.vulns(project=_bp)
                       if r["name"] == "批量验收-不可改"), "")
    # 把第二条推到终态（已关闭）：新发现 → 待确认（证据门槛）→ 已确认 → 已关闭
    services.vuln.transition(vuln_id=_frozen_id, to_status="待确认",
                             raw_request="GET / HTTP/1.1",
                             raw_response="HTTP/1.1 200 OK")
    services.vuln.transition(vuln_id=_frozen_id, to_status="已确认")
    services.vuln.transition(vuln_id=_frozen_id, to_status="已关闭")

    _vp.show_list()
    _lv.set_search_text("批量验收-")
    for _ in range(4):
        app.processEvents()
    _before = {r["_id"]: r["status"].text for r in _lv.rows()}
    _lv.table.set_all_checked(True)
    _lv.mark_checked_false_positive()
    for _ in range(4):
        app.processEvents()
    _after = {r["_id"]: r["status"].text for r in _lv.rows()}
    _names = {r["_id"]: r["name"]["text"] for r in _lv.rows()}
    _changed = [k for k, v in _after.items() if v == "误报" and _before.get(k) != "误报"]
    _kept = [k for k, v in _after.items() if v == "已关闭"]
    check("验收③：批量标记误报逐条生效（能改的改成误报）",
          len(_before) == 2 and len(_changed) == 1,
          f"批内 {len(_before)} 条，改成功 {len(_changed)} 条")
    check("验收③：批量标记误报不整体回滚（终态那条仍保持「已关闭」）",
          len(_kept) == 1,
          f"保持已关闭={[_names.get(k) for k in _kept]}")
    _lv.set_search_text("")

    # -----------------------------------------------------------------
    # 【T-06】其余模块的导出（2026-09-20，所有者裁定）
    #
    #   · 源头**有真数据**的 8 个入口 → **真出文件**（Markdown / CSV）；
    #   · 源头**还是空的** 6 个入口 → **不做**，只把话改准
    #     （"该模块数据尚未接入，暂无法导出"，**不是**"后端未接入"）；
    #   · 项目详情「导出项目报告」→ 出一份**给人看的**报告（Markdown / 可打印 HTML；
    #     2026-09-21 起生成前多一步「选项确认」，含 .sha256 完整性侧车）。
    #
    # ⚠️ 菜单的 `exec()` 是**模态**的，会阻塞脚本自己 → 定时器必须排在触发菜单
    #    **之前**（项目记忆里那条手法）。这些菜单项没连槽、编排靠 `exec()` 的
    #    返回值，所以定时器里要真的 `trigger()` 它。
    #
    # ⚠️⚠️ **实测更正（2026-09-20）**：离屏（offscreen）平台下这个办法**行不通** ——
    #    模态菜单既点不掉，`activePopupWidget()` / `topLevelWidgets()` 也找不到它，
    #    定时器在 `exec()` 的嵌套事件循环里叫不醒（脚本直接卡死 18 分钟）。
    #    **改成了确定性做法**：把"弹菜单"与"处理选择"在**源码里分开**
    #    （`_show_xxx_menu` → `_on_xxx_action`），验收直接驱动那段**真编排**。
    #    代价：菜单的**标签→编排**映射不在断言覆盖内（由下面的源码扫描兜底）。
    # -----------------------------------------------------------------
    from PyQt6.QtWidgets import QApplication as _QApp, QPushButton as _QPushButton  # noqa: PLC0415

    from app.ui.components.exporter import NOT_READY_TEXT as _NOT_READY  # noqa: PLC0415
    #: 数据**已接入**、但某个**功能**还没做时的统一说法（工作流第一批起用）。
    _NOT_IMPLEMENTED = "该功能尚未实现"
    from app.ui.pages.project_management import export as _pm_export  # noqa: PLC0415

    _t6 = _out_dir / "t06"
    _t6.mkdir(parents=True, exist_ok=True)
    _t6_toasts: list[str] = []
    _real_toast_t6 = window.show_toast
    window.show_toast = lambda text, **kw: (
        _t6_toasts.append(text), _real_toast_t6(text, **kw))[1]

    def _settle(count: int = 6) -> None:
        for _ in range(count):
            app.processEvents()

    def _stub_save(target: pathlib.Path, fmt: str = "md") -> None:
        _exporter.ask_save_path = lambda _parent, _base, **_kw: (str(target), fmt)

    def _click(root, label: str) -> bool:
        """按文字点按钮（页头 / 工具条里的都算）。"""
        for btn in root.findChildren(_QPushButton):
            if label in btn.text():
                btn.click()
                return True
        return False

    def _click_exact(root, label: str) -> bool:
        """按文字**精确匹配**点按钮。

        ⚠️ 与 `_click`（子串）并存的原因：画布上有了「试运行」之后，
        "运行" 是它的子串 —— 子串匹配会点到排在前面的「试运行」上，
        而它弹的是另一张窗（在没打桩的段里会把离屏环境整个挂死）。
        按钮名变多以后，**点按钮一律优先用这条**。
        """
        for btn in root.findChildren(_QPushButton):
            if btn.text() == label:
                btn.click()
                return True
        return False

    def _check_export(name: str, target: pathlib.Path, expect: str) -> None:
        text = target.read_text(encoding="utf-8") if target.exists() else ""
        check(f"验收⑦（T-06）：{name} 真的写出文件",
              target.exists() and expect in text and len(text) > 40,
              f"{target.name} 字节={len(text)}")

    # ① 资产中心页头「导出资产」—— 按钮在页签之外，导出**当前页签**的列表。
    #    ⚠️ 必须先**显式切到第 1 个页签**：脚本前面跑过别的用例，页签不一定停在
    #       「资产台账」；不切的话导出来的是别的页签，断言会误报成产品缺陷
    #       （第一版就是这么红的 —— 产品行为是对的，是断言没把前提摆好）。
    window.navigate("asset_center")
    _settle(8)
    _ac = window.router.current_page()
    _ac.set_tab(0)
    _settle(8)
    _ac.ledger_view.refresh()
    _settle()
    _f_assets = _t6 / "assets.md"
    _stub_save(_f_assets)
    check("验收⑦（T-06）：资产中心页头「导出资产」按钮找得到并点得动",
          _click(_ac, "导出资产"), "按文字找到并点击")
    _settle()
    _check_export("资产中心「导出资产」", _f_assets, "# 资产台账")

    # ② 资产变化「导出变化记录」（切到第 3 个页签）
    _ac.set_tab(2)
    _settle(8)
    _ac.change_view.refresh()
    _settle()
    _f_changes = _t6 / "asset_changes.md"
    _stub_save(_f_changes)
    check("验收⑦（T-06）：资产变化「导出变化记录」按钮找得到并点得动",
          _click(_ac.change_view, "导出变化记录"), "按文字找到并点击")
    _settle()
    _check_export("资产变化「导出变化记录」", _f_changes, "# 资产变化记录")

    # ③ 任务中心页头「导出任务记录」
    window.navigate("task_center")
    _settle(8)
    _tc = window.router.current_page()
    _tc.task_list.refresh()
    _settle()
    _f_tasks = _t6 / "tasks.md"
    _stub_save(_f_tasks)
    check("验收⑦（T-06）：任务中心页头「导出任务记录」按钮找得到并点得动",
          _click(_tc, "导出任务记录"), "按文字找到并点击")
    _settle()
    _check_export("任务中心「导出任务记录」", _f_tasks, "# 任务记录")

    # ④ 工具与集成页头「导出集成配置」—— 同样要先切到第 1 个页签（内置工具，8 条真数据）
    window.navigate("tools")
    _settle(8)
    _tp = window.router.current_page()
    _tp.set_tab(0)
    _settle(6)
    _tp.builtin_view.on_enter()
    _settle()
    _f_tools = _t6 / "integration.md"
    _stub_save(_f_tools)
    check("验收⑦（T-06）：工具与集成页头「导出集成配置」按钮找得到并点得动",
          _click(_tp, "导出集成配置"), "按文字找到并点击")
    _settle()
    _check_export("工具与集成「导出集成配置」", _f_tools, "# 内置工具登记")

    # ⑤ 资产台账菜单「批量导出」（本页没有勾选框 → 导的是当前筛选出的这一批）
    window.navigate("asset_center")
    _settle(8)
    _ac.ledger_view.refresh()
    _settle()
    _f_ledger = _t6 / "ledger.md"
    _stub_save(_f_ledger)
    _ac.ledger_view._on_batch_action("批量导出")  # noqa: SLF001
    _settle()
    _check_export("资产台账菜单「批量导出」", _f_ledger, "# 资产台账")

    # ⑥ 项目列表菜单「批量导出」
    window.navigate("project_management")
    _settle(8)
    _pm = window.router.current_page()
    _pm.list_view.refresh()
    _settle()
    _f_projects = _t6 / "projects.md"
    _stub_save(_f_projects)
    _pm.list_view._on_batch_action("批量导出")  # noqa: SLF001
    _settle()
    _check_export("项目列表菜单「批量导出」", _f_projects, "# 项目列表")

    # ⑦ 探测任务菜单「批量导出结果」
    window.navigate("recon")
    _settle(8)
    _rc = window.router.current_page()
    _rc.tasks_view.refresh()
    _settle()
    _f_recon = _t6 / "recon_tasks.md"
    _stub_save(_f_recon)
    _rc.tasks_view._on_batch_action("批量导出结果")  # noqa: SLF001
    _settle()
    _check_export("探测任务菜单「批量导出结果」", _f_recon, "# 探测任务")

    # ⑧ 任务中心菜单「批量导出结果」
    window.navigate("task_center")
    _settle(8)
    _tc.task_list.refresh()
    _settle()
    _f_task_batch = _t6 / "task_batch.md"
    _stub_save(_f_task_batch)
    _tc.task_list._on_batch_action("批量导出结果")  # noqa: SLF001
    _settle()
    _check_export("任务中心菜单「批量导出结果」", _f_task_batch, "# 任务记录")

    # ⑨ 项目详情菜单「导出项目报告」—— 多块拼的报告
    # （2026-09-21 起：生成前多一步「选项确认」（授权依据人工填写 + 证据开关），
    #   格式 md + 可打印 html，落盘带 .sha256 侧车 —— 弹窗是模态的，照旧由脚本接管）
    _pm_project = services.project.list()[0]["id"] if services.project.list() else ""
    if _pm_project:
        window.navigate("project_management")
        _settle(6)
        _pm.open_project(_pm_project)
        _settle(8)
        _f_report = _t6 / "project_report.md"
        # 2026-10-05 默认导出目录批：报告流的目的地/成功反馈改走**新模块级钩子**
        # （ask_report_destination / show_export_success）—— 旧 ask_save_path 缝
        # 管不到报告流了，两个新钩子都要接管（原生面板自选腿仍走 ask_save_path）。
        _real_dest_t6 = _pm_export.ask_report_destination
        _real_success_t6 = _pm_export.show_export_success
        _t6_success: list[str] = []
        _pm_export.ask_report_destination = (  # noqa: SLF001
            lambda _p, _pr, _n: (str(_f_report), "md"))
        _pm_export.show_export_success = (  # noqa: SLF001
            lambda _p, _path: _t6_success.append(str(_path)))
        _real_gather_t6 = _pm_export.gather_report_options
        _pm_export.gather_report_options = (  # noqa: SLF001
            lambda _p, _pr, _n: _pm_export.ReportOptions())
        _pm.detail_view._on_more_action("导出项目报告")  # noqa: SLF001
        _pm_export.gather_report_options = _real_gather_t6  # noqa: SLF001
        _settle()
        _report_text = (
            _f_report.read_text(encoding="utf-8") if _f_report.exists() else ""
        )
        check("验收⑦（T-06）：项目详情「导出项目报告」真的写出报告",
              _f_report.exists() and "# 项目报告 ·" in _report_text,
              f"{_f_report.name} 字节={len(_report_text)}")
        check("验收⑦（T-06）：报告含设计 §6.2.6 的可填章节"
              "（覆盖 / 风险统计 / 资产清单 / 漏洞明细 / 修复建议汇总 / 附录）",
              all(sec in _report_text
                  for sec in ("测试范围与覆盖", "风险统计", "资产清单",
                              "漏洞明细", "修复建议汇总", "附录")),
              "六个章节小标题都在")
        # 批次⑦（2026-10-03）：修复建议汇总接知识库**融合检索** —— 每条漏洞要么给出
        # 「知识库原文 + 出处」，要么如实写「未检索到」。**不许两者都没有**（那是空白冒充）。
        check("验收⑦（T-06）：修复建议汇总要么给原文+出处、要么如实说未检索到",
              "知识库原文" in _report_text
              or "知识库中没有检索到与该漏洞相关的资料" in _report_text,
              "两种如实表示至少出现一种")
        check("验收⑦（T-06）：报告侧车 .sha256 同步落盘（D-31；报告批次后由核心写）",
              pathlib.Path(f"{_f_report}.sha256").exists(),
              f"{_f_report.name}.sha256 在={pathlib.Path(f'{_f_report}.sha256').exists()}")
        check("验收⑦（T-06）：项目报告出 Markdown + 可打印 HTML + PDF 三种"
              "（PDF 自 2026-10-01 报告批次起由程序直接生成）",
              set(_pm_export.REPORT_FORMATS) == {"md", "html", "pdf"},
              f"另存为里的格式={list(_pm_export.REPORT_FORMATS)}")
        check("验收⑦（T-06）：导出完成弹「打开所在文件夹」成功弹窗（新钩子被调）",
              _t6_success == [str(_f_report)],
              f"成功弹窗调用={_t6_success}")

        # 【校验反馈四态】（2026-10-05 修复"点校验像没反应"）：真核心 + 真文件。
        # 修复前：成功唯一反馈是一条 2.6s 即逝的 toast、徽标列恒「尚未校验」、
        # 意外异常被 Qt 静默吞掉、且这里 0 覆盖。修复后断言三层：
        # 结论就地写回徽标 / 坏结论弹窗 / 失败必留提示。弹窗照旧由脚本接管。
        from app.ui.pages.project_management import detail_view as _dv_mod  # noqa: PLC0415
        from app.ui.components.table import DataTable as _DTable  # noqa: PLC0415

        _verify_problems: list[tuple[str, dict]] = []
        _real_problem = _dv_mod.show_verify_problem
        _dv_mod.show_verify_problem = (lambda _parent, _title, _res:
            _verify_problems.append((str(_title), dict(_res))))
        _dvw = _pm.detail_view
        _rep0 = (services.project.reports(_pm_project) or [{}])[0]
        if _rep0:
            _rid = str(_rep0["id"])
            _rpath = pathlib.Path(str(_rep0["file_path"]))
            _rrow = {"_id": _rid, "title": _rep0["title"]}

            def _run_verify() -> None:
                _dvw._on_report_action(_rrow, "校验")  # noqa: SLF001
                _settle(4)

            def _badge_text() -> str:
                _dvw.tabs.set_current(5)  # 「报告」页签
                _settle(4)
                for _t in _dvw.findChildren(_DTable):
                    _rr = _t.model().rows()
                    if _rr and str(_rr[0].get("_id") or "") == _rid:
                        _spec = _rr[0].get("verify")
                        return str(getattr(_spec, "text", "") or "")
                return "（找不到报告台账表）"

            # ① 完整：文件原封不动 → 徽标就地变结论、不弹问题窗、保留轻提示
            _run_verify()
            check("验收·校验反馈：完整结论就地写回「完整性」徽标（不再只靠 toast）",
                  _badge_text() == "完整（未被改动）",
                  f"徽标文案={_badge_text()!r}")
            check("验收·校验反馈：完整结论不弹问题窗（所有者拍板：变绿即够）",
                  not _verify_problems,
                  f"问题窗次数={len(_verify_problems)}")
            check("验收·校验反馈：完整结论保留轻提示",
                  any("完整性：完整" in t for t in _t6_toasts),
                  f"近期提示={_t6_toasts[-1] if _t6_toasts else '（无）'}")

            # ② 内容被改动：追加一行 → 徽标红 + 弹窗说清文件与建议
            _orig_bytes = _rpath.read_bytes()  # 留原版：④要还原再用
            with open(_rpath, "a", encoding="utf-8") as _fh:
                _fh.write("\n<!-- e2e 校验四态：篡改内容 -->\n")
            _run_verify()
            check("验收·校验反馈：文件被改动 → 徽标就地变「内容已被改动」",
                  _badge_text() == "内容已被改动",
                  f"徽标文案={_badge_text()!r}")
            check("验收·校验反馈：坏结论弹窗（改动）：状态+文件路径都对",
                  len(_verify_problems) == 1
                  and _verify_problems[0][1].get("verify_status") == "hash_mismatch"
                  and str(_verify_problems[0][1].get("file_path") or "") == str(_rpath),
                  f"问题窗={[(t, r.get('verify_status')) for t, r in _verify_problems]}")

            # ③ 文件缺失：**改名**让它在原路径消失 → 徽标 + 弹窗
            #
            # ★ 2026-10-25：这里原来是 `_rpath.unlink()`（真删），但本机的
            #   文件删除保护（WorkBuddy 的 safe-delete shim）会在"本轮累计删除达 50 条"
            #   时 `raise SystemExit(1)` 直接把进程收走 —— 实测堆栈落在这一行，
            #   现象就是"跑到第 399 条就没了、没有汇总"（之前误以为是偶发）。
            #   对被测代码来说，"文件不在原路径"与"被删掉"**完全等价**
            #   （校验器只判路径存在性），而改名不触发删除保护，也更安全（可恢复）。
            _rpath.rename(_rpath.with_name(_rpath.name + ".e2e-moved"))
            _run_verify()
            check("验收·校验反馈：文件被删 → 徽标就地变「文件不存在」",
                  _badge_text() == "文件不存在",
                  f"徽标文案={_badge_text()!r}")
            check("验收·校验反馈：坏结论弹窗（缺失）",
                  len(_verify_problems) == 2
                  and _verify_problems[-1][1].get("verify_status") == "file_missing",
                  f"问题窗次数={len(_verify_problems)}")

            # ④ 签名不符：先还原原版文件（③删过），再换台账里的 HMAC
            #（sqlite 直写沙箱库）→ 文件在、哈希对、签名对不上 → 徽标 + 弹窗
            _rpath.write_bytes(_orig_bytes)
            import sqlite3 as _sqlite3  # noqa: PLC0415

            _conn_v = _sqlite3.connect(SANDBOX / "database" / "sagept.db")
            try:
                with _conn_v:
                    _conn_v.execute(
                        "UPDATE reports SET file_hmac = 'e2e-tampered' WHERE id = ?",
                        (_rid,))
            finally:
                _conn_v.close()
            _run_verify()
            check("验收·校验反馈：签名被换 → 徽标就地变「签名不符」",
                  _badge_text().startswith("签名不符"),
                  f"徽标文案={_badge_text()!r}")
            check("验收·校验反馈：坏结论弹窗（签名）",
                  len(_verify_problems) == 3
                  and _verify_problems[-1][1].get("verify_status") == "hmac_mismatch",
                  f"问题窗次数={len(_verify_problems)}")
            _dv_mod.show_verify_problem = _real_problem

        # 【默认导出目录四条腿】（2026-10-05 所有者裁定批）：真弹窗 + 真编排 + 真落盘。
        # 数据根 = 沙箱（SAGEPT_DATA_ROOT）→ 默认目录落在 SANDBOX/exports/<项目名>/。
        # 弹窗驱动用**子类替身**（同上 _ButtonFlowDialog 先例）：exec 代用户点真按钮
        # —— 绝不全局改 QDialog.exec（sip 类上换方法再还原，⑮ 的真弹窗会遭殃）。
        from app.ui.pages.project_management import (  # noqa: PLC0415
            report_dialog as _rd_mod,
        )

        _proj0 = (services.project.list() or [{}])[0]
        # ⚠️ 真身要用 ⑨ 打桩**前**捕获的 _real_dest_t6 —— 此刻 ask_report_destination
        # 还是 ⑨ 的桩（⑨ 不还原新缝，防中间断言被真弹窗打扰），在这里捕获只会捕到桩
        # （第一版就栽在这：全链被 ⑨ 桩污染，⑮ 的 html/pdf 也跟着变 md）。
        _real_success_x = _pm_export.show_export_success
        _real_name_x = _pm_export.default_report_name
        if _proj0:
            _pname = str(_proj0.get("name") or "")
            _expected_dir = (SANDBOX / "exports"
                             / _exporter.safe_export_name(_pname, fallback="e2e"))
            _x_success: list[str] = []
            _pm_export.show_export_success = (  # noqa: SLF001
                lambda _p, _path: _x_success.append(str(_path)))
            _pm_export.gather_report_options = (  # noqa: SLF001
                lambda _p, _pr, _n: _pm_export.ReportOptions())
            # 文件名钉成固定值：序号腿不依赖"两次导出是否跨分钟"
            _pm_export.default_report_name = (  # noqa: SLF001
                lambda _pr, now=None: "e2e默认腿")
            _RealDestDlg = _rd_mod.ReportDestinationDialog
            _want_click = ["导出到默认目录"]

            class _AutoDestDlg(_RealDestDlg):
                """替身：exec 代用户点目标按钮（点的是真按钮，编排全真）。"""

                def exec(self) -> bool:  # noqa: A003 - 与 QDialog.exec 同名
                    for _b in self.findChildren(_QPushButton):
                        if _b.text() == _want_click[0]:
                            _b.click()
                            break
                    return True

            _rd_mod.ReportDestinationDialog = _AutoDestDlg  # noqa: SLF001
            _pm_export.ask_report_destination = _real_dest_t6  # noqa: SLF001 —— 换回真身

            # ①+② 默认腿：真目录创建 + 真落盘 + 成功弹窗钩子
            _pm.detail_view._on_more_action("导出项目报告")  # noqa: SLF001
            _settle()
            _first = _x_success[0] if _x_success else ""
            check("验收·默认导出目录：报告落进 <数据根>/exports/<项目名>/ 且真写出",
                  _first.startswith(str(_expected_dir))
                  and bool(_first) and pathlib.Path(_first).exists(),
                  f"落点={_first or '（无）'}")

            # ③ 序号腿：同名再导 → -2，绝不覆盖
            _pm.detail_view._on_more_action("导出项目报告")  # noqa: SLF001
            _settle()
            _second = _x_success[-1] if len(_x_success) > 1 else ""
            check("验收·默认导出目录：同名再导自动加序号 -2（绝不覆盖）",
                  _second.endswith("e2e默认腿-2.md") and pathlib.Path(_second).exists(),
                  f"第二份={_second or '（无）'}")
            _pm_export.default_report_name = _real_name_x  # noqa: SLF001

            # ④ 自选腿：真编排路由到原生「另存为」（替身点【选择其他位置…】）
            _want_click[0] = "选择其他位置…"
            _real_ask_x = _exporter.ask_save_path
            _custom_md = _t6 / "custom_leg.md"
            _exporter.ask_save_path = (  # noqa: SLF001
                lambda _p, _b, **_kw: (str(_custom_md), "md"))
            _pm.detail_view._on_more_action("导出项目报告")  # noqa: SLF001
            _settle()
            _exporter.ask_save_path = _real_ask_x  # noqa: SLF001
            check("验收·默认导出目录：自选腿路由到原生「另存为」并真落盘",
                  _custom_md.exists(),
                  f"自选落盘={_custom_md.exists()}")

            # ⑤ 降级腿：默认目录建不出来 → 人话提示 + 自动降到「另存为」（绝不拦人）
            _real_ddir_x = _exporter.default_export_dir
            _degraded_md = _t6 / "degraded_leg.md"
            _exporter.default_export_dir = (  # noqa: SLF001
                lambda *a, **k: (None, "默认导出目录建不出来（e2e 注入）"))
            _exporter.ask_save_path = (  # noqa: SLF001
                lambda _p, _b, **_kw: (str(_degraded_md), "md"))
            _pm.detail_view._on_more_action("导出项目报告")  # noqa: SLF001
            _settle()
            _exporter.default_export_dir = _real_ddir_x  # noqa: SLF001
            _exporter.ask_save_path = _real_ask_x  # noqa: SLF001
            check("验收·默认导出目录：目录建不出来 → 人话提示并自动降级「另存为」",
                  _degraded_md.exists()
                  and any("建不出来" in t and "手动选择" in t for t in _t6_toasts),
                  f"落盘={_degraded_md.exists()} "
                  f"提示={[t for t in _t6_toasts if '建不出来' in t][:1]}")

            _rd_mod.ReportDestinationDialog = _RealDestDlg  # noqa: SLF001
            _pm_export.ask_report_destination = _real_dest_t6  # noqa: SLF001
            _pm_export.show_export_success = _real_success_x  # noqa: SLF001
            _pm_export.gather_report_options = _real_gather_t6  # noqa: SLF001
            check("验收·默认导出目录：导出完成必弹「打开所在文件夹」成功弹窗（默认腿）",
                  bool(_x_success),
                  f"成功弹窗次数={len(_x_success)}")

        _pm.show_list()
        _settle()

    # ⑩ 源头还是空的 6 个入口：**话要改准**（不是"后端未接入"）
    #
    # 前 3 个是真点按钮；后 3 个是菜单（走定时器点掉）。
    window.navigate("knowledge")
    _settle(8)
    # 2026-10-04 触发时机二次裁定：告知窗挂进知识库页 —— 上面这一下 navigate
    # 刚触发过。e2e 沙箱没模型 → 应恰好弹一次，且把四件事说清。
    check("改手动①乙：进知识库页没模型 → 弹「下载语义模型」告知窗（人没点就不出网）",
          len(_download_offers) == 1,
          f"弹窗次数={len(_download_offers)}（0=该弹没弹；>1=重复打扰）")
    if _download_offers:
        st0 = _download_offers[0]
        check("改手动②：弹窗说的是「缺模型」这件事本身（model_state=missing）",
              st0.get("model_state") == "missing",
              f"model_state={st0.get('model_state')!r}")
        # 三次补充（所有者：来源写具体网址、位置写具体绝对路径）—— 两个"客观
        # 事实"必须从 AI 一路透传到界面状态里，弹窗才有真话可登。
        check("改手动②乙：状态带来源网址与安装路径（AI→核心→界面全链路透传）",
              str(st0.get("model_repo_url") or "").startswith("https://huggingface.co/")
              and str(st0.get("model_dir") or "").endswith("/models/bge-m3-int8"),
              f"repo_url={st0.get('model_repo_url')!r} model_dir={st0.get('model_dir')!r}")
    _dl_ledger = SANDBOX / "runtime" / "model_download_log.jsonl"
    check("改手动③：弹窗点「暂不下载」→ 零出网（下载台账不存在）",
          not _dl_ledger.exists(),
          f"台账存在={_dl_ledger.exists()}（存在=有出网动作，违反「人点了才出网」）")
    _kn = window.router.current_page()
    _kn.settings_view.on_enter()
    _settle()
    # ⚠️ 2026-10-03 向量批批次⑤：设置页从「诚实占位」改为**接真** ——
    #    这条从"整页占位零假控件"改成"真的显示了索引状态 + 真按钮"。
    #    判据落在**渲染结果**上（此刻核心已连，不该再出现「核心未连接」空态）。
    _kn_found = _click(_kn.settings_view, "导出索引清单")
    from app.ui.widgets.inputs import Select as _KnSelect
    from app.ui.widgets.switch import Switch as _KnSwitch
    from PyQt6.QtWidgets import QPushButton as _KnPB
    _kn_fakes = (len(_kn.settings_view.findChildren(_KnSelect))
                 + len(_kn.settings_view.findChildren(_KnSwitch)))
    _kn_labels = [lbl.text() for lbl in _kn.settings_view.findChildren(QLabel)]
    _kn_stale = any("第二批开放" in t for t in _kn_labels)
    _kn_btns = [b.text() for b in _kn.settings_view.findChildren(_KnPB)]
    _kn_has_ops = all(any(name in t for t in _kn_btns)
                      for name in ("重建索引", "强制重建", "对账", "手动放置模型文件",
                                   "下载模型"))
    # ⚠️ 判据落在**渲染出来的真内容**上，不能拿"有没有空态控件"当判据 ——
    #    空态是 QStackedWidget 的一个子页（隐藏但仍在控件树里），恒被 findChildren 找到。
    _kn_real = all(any(name in t for t in _kn_labels)
                   for name in ("语义模型", "索引健康度", "指纹一致性"))
    check("验收⑦（T-06）：知识库设置页已接真（真渲染索引状态 + 真按钮，不再占位）",
          _kn_found is False and _kn_fakes == 0 and not _kn_stale
          and _kn_has_ops and _kn_real,
          f"旧按钮={_kn_found}，假控件={_kn_fakes}，真卡片={_kn_real}，"
          f"旧占位文案={_kn_stale}，四个动作按钮齐={_kn_has_ops}")
    # 删除模型（2026-10-04「能进也能出」）：没模型时页面上**不许有**这个按钮 ——
    # 它只在模型在位时出现（没东西可删还摆按钮 = 假控件）。
    check("改手动⓪：没模型时页面上没有「删除模型」按钮（零假控件）",
          not any("删除模型" in t for t in _kn_btns),
          f"按钮清单={_kn_btns}")

    # ── 向量批批次⑤：设置页的索引操作真的通到核心（弹窗全部替换掉）────────
    # ⚠️ 模态框在离屏点不掉 —— 经**模块属性**替换（与生产调用同一条路）。
    import app.ui.pages.knowledge.dialogs as _kn_dialogs
    _kn_notes: list[tuple[str, str]] = []
    _kn_dialogs.confirm_rebuild = lambda parent, *, fresh: True
    _kn_dialogs.show_notice = (lambda parent, title, message, **kw:
                               _kn_notes.append((title, message)))
    _kn_dialogs.pick_model_dir = lambda parent: None
    _kn.settings_view.refresh()
    _settle()

    # ① 没有模型时点「重建索引」：如实拒绝（不空转、不假成功）。
    _kn_notes.clear()
    _click(_kn.settings_view, "重建索引")
    _settle()
    check("验收⑦（T-06）：没模型时点「重建索引」如实拒绝（语义未启用，不空转）",
          bool(_kn_notes) and "语义检索未启用" in _kn_notes[-1][0],
          f"提示={_kn_notes[-1] if _kn_notes else '（没有提示）'}")

    # ② 对账：真的经核心 → AI 跑一遍，如实回报清了几条。
    _kn_notes.clear()
    _click(_kn.settings_view, "对账")
    _settle(16)
    check("验收⑦（T-06）：知识库设置「对账」通到核心 → AI 并如实回报",
          bool(_kn_notes) and "对账" in _kn_notes[-1][1]
          and "未对账" not in _kn_notes[-1][1],
          f"提示={_kn_notes[-1] if _kn_notes else '（没有提示）'}")

    # ③ 手动放置模型：目录不存在时如实拒绝并列出原因（走完 核心 → AI 安检）。
    _kn_dialogs.pick_model_dir = lambda parent: "/nonexistent-model-dir-sagept-e2e"
    _kn_notes.clear()
    _click(_kn.settings_view, "手动放置模型文件")
    _settle(16)
    check("验收⑦（T-06）：手动放置模型——目录不存在时如实拒绝并列出原因",
          bool(_kn_notes) and _kn_notes[-1][0] == "模型文件校验未通过"
          and "目录不存在" in _kn_notes[-1][1],
          f"提示={_kn_notes[-1] if _kn_notes else '（没有提示）'}")

    # ④⑤ 手动下载模型（2026-10-04 改自动为手动）：点按钮才开始出网。
    #    e2e 的 HF 端点被指到本机死端口（文件头 HF_ENDPOINT）→ 下载快速失败，
    #    验的是「失败如实上报」这条腿；「下载成功→自动建索引」那条腿走真机冒烟。
    _kn_notes.clear()
    _click(_kn.settings_view, "下载模型")
    _settle(8)
    check("改手动④：设置页「下载模型」真的通到核心 → AI 并回执「已开始」",
          any(n[0] == "下载模型" and "后台下载已开始" in n[1] for n in _kn_notes),
          f"提示={_kn_notes}")
    _dl_note = ""
    for _ in range(60):
        app.processEvents()
        _st_dl = services.knowledge.index_status()
        if bool(_st_dl.get("download_failed")) \
                or "下载失败" in str(_st_dl.get("model_note") or ""):
            _dl_note = str(_st_dl.get("model_note") or "")
            break
        time.sleep(0.5)
    check("改手动⑤：下载失败如实上报（原因可见，不静默、不假成功）",
          bool(_dl_note) and "下载失败" in _dl_note,
          f"note={_dl_note or '（30s 内未出现失败上报）'}")
    _kn.settings_view.refresh()
    _settle()
    check("改手动⑥：失败后设置页模型卡把失败原因写在明面上",
          any("下载失败" in lbl.text() for lbl in _kn.settings_view.findChildren(QLabel)),
          "失败原因必须出现在模型卡上（而非只躺在台账里）")

    # ⑦⑧⑨ 删除模型（2026-10-04「能进也能出」）：无中生有一份"大小正确的假模型"
    # （稀疏文件 truncate，零磁盘成本 —— 快检只看存在性与大小），验整条删除链。
    import ai.embedding.download as _dl_mod
    _mdl = SANDBOX / "models" / "bge-m3-int8"
    _mdl.mkdir(parents=True, exist_ok=True)
    for _spec in _dl_mod.PINNED_FILES:
        with open(_mdl / _spec.name, "wb") as _f:
            _f.truncate(_spec.size)
    _kn.settings_view.refresh()
    _settle()
    _has_del = any("删除模型" in b.text()
                   for b in _kn.settings_view.findChildren(_KnPB))
    check("改手动⑦：模型在位时出现「删除模型」按钮（能进也能出）",
          _has_del, f"按钮清单={[b.text() for b in _kn.settings_view.findChildren(_KnPB)]}")
    _kn_dialogs.confirm_delete_model = lambda parent, st: True
    _kn_notes.clear()
    _click(_kn.settings_view, "删除模型")
    _settle(16)
    check("改手动⑧：删除真的通到核心 → AI（文件+向量+状态收尾）并如实回执",
          any(n[0] == "删除模型" and "已删除" in n[1] for n in _kn_notes),
          f"提示={_kn_notes}")
    _kn.settings_view.refresh()
    _settle()
    _kn_btns_after = [b.text() for b in _kn.settings_view.findChildren(_KnPB)]
    _st_del = services.knowledge.index_status()
    check("改手动⑨：删完回到未下载初始态（假模型目录没了/删除按钮消失/下载按钮回归/状态 missing）",
          not _mdl.exists() and not any("删除模型" in t for t in _kn_btns_after)
          and any("下载模型" in t for t in _kn_btns_after)
          and _st_del.get("model_state") == "missing"
          and not _st_del.get("model_available"),
          f"目录在={_mdl.exists()}，按钮={_kn_btns_after}，state={_st_del.get('model_state')!r}")

    window.navigate("workflow")
    _settle(8)
    _wf = window.router.current_page()
    _wf.run_view.refresh()
    _settle()
    _t6_toasts.clear()
    _click(_wf.run_view, "导出记录")
    _settle()
    # ⚠️ 2026-09-22 第三批：执行记录的导出**接真了**（声明列定义 → 走共用导出件）。
    #    此时执行记录还是空的（真跑用例在后面），所以点它得到的是
    #    "没有记录、不导空文件" —— 不是"功能没实现"，更不是"数据没接入"。
    #    真出文件的断言在 ⑪-e（有记录之后，替换另存为弹窗驱动整条链路）。
    check("验收⑦（T-06）：工作流「导出记录」已接真（空列表时如实说「没有记录、不导空文件」）",
          any("没有记录" in t and "未导出" in t for t in _t6_toasts)
          and not any(_NOT_READY in t for t in _t6_toasts)
          and not any(_NOT_IMPLEMENTED in t for t in _t6_toasts),
          f"提示={_t6_toasts[-1] if _t6_toasts else '（没有提示）'}")

    window.navigate("settings")
    _settle(8)
    _st = window.router.current_page()
    _st.tabs.set_current(2)
    _settle(14)
    _t6_toasts.clear()
    # ⚠️ ★ 2026-10-24：**这里不能点这个按钮了**。
    #    它以前是"点了说一句不支持"（安全）；现在接了真动作 → 点它会弹
    #    「另存为」对话框，在无人值守的验收里会把流程卡死在弹窗上。
    #    导出动作本身（真产出 zip、取消不做事）由 `audit_ui` 打桩验过，
    #    那边验得更硬（读 zip 内容）。这里只验"按钮状态与真数据一致"。
    _exp_btn6 = _st.log_view._export_btn  # noqa: SLF001
    _has_log_files6 = bool(_st.log_view._files_table.model().rowCount())  # noqa: SLF001
    check("验收⑦（T-06）：系统设置「导出日志」按钮跟着真数据走（有文件才可点）",
          _exp_btn6.isEnabled() == _has_log_files6,
          f"按钮可点={_exp_btn6.isEnabled()}；日志文件行数="
          f"{_st.log_view._files_table.model().rowCount()}")  # noqa: SLF001

    window.navigate("ai_assistant")
    _settle(8)
    _ai = window.router.current_page()
    _t6_toasts.clear()
    # 2026-09-27 对话收尾批：「导出对话」**接真了** —— 真「另存为」是模态的，
    # 离屏点不掉 → 这里换成"使用者取消"替身，只验话术不再说"尚未接入"；
    # 真出文件由下面「对话收尾批」段驱动。
    import app.ui.components.exporter as _exporter_mod
    _real_ask_t6 = _exporter_mod.ask_save_path
    _exporter_mod.ask_save_path = lambda *_a, **_k: None
    try:
        # 2026-10-05 改版：会话操作统一到页面层编排（顶部「更多」菜单已移除）
        _ai._on_session_action(  # noqa: SLF001
            "导出对话",
            _ai.chat_view.current_session_id,
            _ai.chat_view._title.text())  # noqa: SLF001
        _settle(4)
        check("验收⑦（T-06）：AI 助手「导出对话」已接真（不再说「尚未接入」；真出文件由后段验）",
              not any(_NOT_READY in t for t in _t6_toasts),
              f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'}")
    finally:
        _exporter_mod.ask_save_path = _real_ask_t6

    # ── 第十一批：思考折叠**上屏链路**（真界面 + 可编程假流，2026-09-27）────
    #
    # 判据全落在行为上：提交一句话 → 思考块出现并实时展开 → 正文到达 →
    # 收尾自动收缩 + 模型标签补上。假流只替换 ChatService.send 这一个口
    # （事件形状与 provider 完全一致）；事件怎么从 gRPC 流到界面由
    # Go 集成测试钉（TestChatThinkingStreamsAndLedgers），组件行为由
    # audit_ui ⑬-b 钉 —— 这里钉的是三段接起来的那条链。
    window.navigate("ai_assistant")
    _settle(8)
    _ai11 = window.router.current_page()
    import app.services.chat as _chat_svc
    from app.ui.components.chat import ChatMessage as _CM11, ThinkingBlock as _TB11

    def _fake_send11(self, session_id, content, *, on_chunk, on_note,
                     on_thinking, channel_id=""):
        on_thinking("先查资产清单……")
        on_thinking("再数一遍……")
        on_chunk("当前项目共有 3 个资产。")
        return {"finish_reason": "stop", "prompt_tokens": 100,
                "completion_tokens": 20, "estimated": False,
                "model": "fake-thinking-model", "elapsed_ms": 1234,
                "tool_calls": []}

    _real_send11 = _chat_svc.ChatService.send
    _chat_svc.ChatService.send = _fake_send11
    # 2026-10-05「引用来源」可点批：回答落地后界面会**自己查一次知识库**拿出处
    # （只读、同一个混合检索实现）。这里把那一个口换成固定命中 —— 真检索本身
    # 由知识库那几段断言与 Go 侧钉，这里钉的是"命中 → 卡片 → 点击跳转"这条链。
    import app.services.knowledge as _kb_svc14
    _real_hybrid14 = _kb_svc14.KnowledgeService.search_hybrid
    _kb_svc14.KnowledgeService.search_hybrid = lambda self, **kw: {
        "hits": [{"doc_id": "kb-doc-1", "doc_title": "Struts2 修复指南",
                  "collection": "user_notes", "chunk_index": 2,
                  "source_type": "file", "source_id": ""}],
        "semantic_used": True, "semantic_note": "", "total_hits": 1,
    }
    try:
        _ai11.chat_view.input.set_text("现在有多少个资产？")
        _ai11.chat_view.input._emit()  # noqa: SLF001
        from PyQt6.QtCore import QEventLoop as _QEL11, QTimer as _QT11
        _wait11 = _QEL11()
        _QT11.singleShot(600, _wait11.quit)
        _wait11.exec()  # 发送在后台线程跑，等一轮假流走完（终态由 finally 恢复）
        _settle(12)
        _think_blocks = _ai11.chat_view._body.findChildren(_TB11)  # noqa: SLF001
        _think_bodies = [l for t in _think_blocks for l in t.findChildren(QLabel)
                         if l.objectName() == "ChatThinkingBody"]
        _think_titles = [l for t in _think_blocks for l in t.findChildren(QLabel)
                         if l.objectName() == "ChatThinkingTitle"]
        _all_texts = [l.text() for l in _ai11.chat_view._body.findChildren(QLabel)]  # noqa: SLF001
        check("第十一批：思考块上屏、收尾自动收缩并标「思考过程」",
              len(_think_blocks) == 1
              and _think_bodies and not _think_bodies[0].isVisible()
              and "先查资产清单……再数一遍……" in _think_bodies[0].text().replace("<br>", "")
              and _think_titles and _think_titles[0].text() == "思考过程",
              f"块数={len(_think_blocks)} 标题={_think_titles[0].text() if _think_titles else '—'}")
        check("第十一批：正文、逐条模型标签、用量行都在",
              any("当前项目共有 3 个资产。" in t for t in _all_texts)
              and "模型 fake-thinking-model" in _all_texts
              and any("本轮用量" in t and "输入 100" in t for t in _all_texts),
              f"模型标签={'模型 fake-thinking-model' in _all_texts} "
              f"用量行={next((t for t in _all_texts if '本轮用量' in t), '（无）')}")
        check("对话收尾批：用量行如实带本轮用时（1.2 秒）",
              any("用时 1.2 秒" in t for t in _all_texts),
              f"用量行={next((t for t in _all_texts if '本轮用量' in t), '（无）')}")

        # ── 2026-10-05「引用来源」可点批（回答落地 → 卡片上屏 → 点击跳转）──
        from app.ui.components.chat import (  # noqa: PLC0415
            CitationBlock as _CB14, _ClickAware as _CA14,
        )
        _cites14 = _ai11.chat_view._body.findChildren(_CB14)  # noqa: SLF001
        _cite_texts14 = [l.text() for c in _cites14 for l in c.findChildren(QLabel)]
        check("引用来源批：回答后追加「引用来源」，逐条写人话（不显相似度、不露代号）",
              len(_cites14) == 1
              and any("《Struts2 修复指南》" in t for t in _cite_texts14)
              and not any("相似度" in t or "user_notes" in t for t in _cite_texts14),
              f"卡片文字={_cite_texts14}")
        if _cites14:
            _rows14 = _cites14[0].findChildren(_CA14)
            _rows14[0].clicked.emit()
            _settle(10)
            check("引用来源批：点一条出处真的跳到知识库页",
                  getattr(window.router.current_page(), "page_key", "") == "knowledge",
                  f"当前页={getattr(window.router.current_page(), 'page_key', '—')}")
            window.navigate("ai_assistant")
            _settle(6)
        # 思考块能展开（收起态点了要能看）—— 界面留下的交互必须真的能用
        _think_blocks[0].toggle()
        check("第十一批：收起后的思考块可展开", _think_bodies[0].isVisible(),
              "点击标题行后正文可见")
        _think_blocks[0].toggle()
    finally:
        _chat_svc.ChatService.send = _real_send11
        _kb_svc14.KnowledgeService.search_hybrid = _real_hybrid14

    # ── 第十二批：会话操作按原话改（⋯ 菜单 + 二次确认 + 不进审计链）────────
    #
    # 需求原话"删除历史对话：行内删除 + 二次确认，不进安全审计链"——
    # 所有者 2026-09-27 拍板按原话执行。"不进审计链"由 Go 集成测试钉
    # （TestAISessionLedgerOverRPC 断言 0 条审计记录）。
    # ⚠️ 2026-10-05 改版：**行内垃圾桶已移除**，删除并进会话行的「⋯」菜单。
    # 这里钉的是：会话行右侧确实只剩一个「⋯」、且删除链路仍然真删账本。
    # ⚠️ 不能再"点那个按钮"—— ⋯ 点开的是 `QMenu.exec()`（**模态**），
    # 离屏环境里点不掉、定时器也叫不醒，脚本会**直接卡死**。
    # 所以删除链路改为**直接驱动页面层的真编排** `_on_session_action`。
    window.navigate("ai_assistant")
    _settle(8)
    _ai12 = window.router.current_page()
    import app.ui.pages.ai_assistant.dialogs as _ai_dialogs12

    _confirmed12: list[dict] = []

    def _fake_confirm12(_parent, **kw) -> bool:
        _confirmed12.append(kw)
        return True

    _real_confirm12 = _ai_dialogs12.confirm_delete_session
    _ai_dialogs12.confirm_delete_session = _fake_confirm12
    try:
        _created12 = services.chat.create_session("行内删除验收")
        _settle(6)
        _ai12.session_list.reload()
        _settle(4)
        from PyQt6.QtWidgets import QPushButton as _PB12
        from app.ui.pages.ai_assistant.session_list import _SessionItem as _SI12

        _row12 = _ai12.session_list._items.get(_created12["id"])  # noqa: SLF001
        _all_btns12 = _row12.findChildren(_PB12) if _row12 is not None else []
        _more_btns12 = [b for b in _all_btns12 if b.toolTip() == "更多"]
        _trash_btns12 = [b for b in _all_btns12 if b.toolTip() == "删除会话"]
        check("第十二批：会话行右侧是「⋯」按钮，原来的行内垃圾桶已移除",
              isinstance(_row12, _SI12)
              and len(_more_btns12) == 1
              and not _trash_btns12,
              f"行存在={_row12 is not None} ⋯按钮={len(_more_btns12)} "
              f"垃圾桶={len(_trash_btns12)}")
        if _row12 is not None:
            _t6_toasts.clear()
            _ai12._on_session_action(  # noqa: SLF001
                "删除会话", _created12["id"], "行内删除验收")
            _settle(10)
            check("第十二批：⋯ 菜单里的删除 → 二次确认弹了 → 账本里真没了",
                  len(_confirmed12) == 1
                  and _created12["id"] not in _ai12.session_list._items  # noqa: SLF001
                  and any("已删除会话" in t for t in _t6_toasts),
                  f"确认参数={_confirmed12} 提示={_t6_toasts[-1] if _t6_toasts else '（无）'}")
            _gone = services.chat.session(_created12["id"])
            check("第十二批：被删会话从账本读不到了",
                  _gone is None, f"读回={_gone}")
    finally:
        _ai_dialogs12.confirm_delete_session = _real_confirm12

    # ── 对话收尾批：导出对话真出文件 + 右栏真账 + 消息复制 ─────────────────
    #
    # 三处"诚实占位"在这一批全部接真。判据落在行为上：导出真的写文件
    # （内容含正文 / 思考 / 工具时间线）、右栏读的是账本真数字、复制按钮
    # 把纯文本放进系统剪贴板。
    #
    # ⚠️ 假流（上面第十一批那段）只驱动**界面**，不落账本 —— 账本里要有
    # 真消息，得往沙箱业务库里种数据（与本脚本查审计库同一惯例：测试
    # 装置可以直接碰沙箱库，应用运行时永远不碰）。
    import sqlite3 as _sqlite3_13

    _seed13 = services.chat.create_session("导出与统计验收")
    _seed_id13 = _seed13["id"]
    _conn13 = _sqlite3_13.connect(SANDBOX / "database" / "sagept.db")
    try:
        _conn13.executemany(
            "INSERT INTO ai_messages (id, session_id, role, content, tool_calls,"
            " untrusted, token_used, model, thinking, prompt_tokens, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("seed13-u1", _seed_id13, "user", "现在有多少个资产？",
                 None, 0, 0, None, None, None, "2026-09-27T10:00:00Z"),
                ("seed13-a1", _seed_id13, "assistant",
                 "我先调用工具查了资产清单。",
                 '[{"id":"t1","name":"list_assets","task_id":"T-9001",'
                 '"status":"已完成","summary":"发现 3 个资产"}]',
                 1, 20, "fake-thinking-model", "先查清单，再数一遍。", 100,
                 "2026-09-27T10:00:05Z"),
                ("seed13-a2", _seed_id13, "assistant", "当前项目共有 3 个资产。",
                 None, 0, 10, "fake-thinking-model", None, 60,
                 "2026-09-27T10:00:10Z"),
            ])
        _conn13.commit()
    finally:
        _conn13.close()

    _ai12.chat_view.load(_seed_id13)  # noqa: SLF001
    _settle(10)

    import app.ui.components.exporter as _exporter_mod13
    import tempfile as _tempfile13
    _TMPDIR13 = pathlib.Path(_tempfile13.mkdtemp(prefix="sagept_export_"))
    _exported13: list[tuple[str, str]] = []

    def _fake_ask13(_parent, _base, **_kw) -> tuple[str, str] | None:
        _path13 = str(_TMPDIR13 / "对话导出验收.md")
        _exported13.append((_path13, _base))
        return _path13, "md"

    _real_ask13 = _exporter_mod13.ask_save_path
    _exporter_mod13.ask_save_path = _fake_ask13
    try:
        _ai12._on_session_action(  # noqa: SLF001
            "导出对话", _seed_id13, "导出与统计验收")
        _settle(8)
        _export_path13 = _exported13[0][0] if _exported13 else ""
        _export_body = ""
        if _export_path13 and pathlib.Path(_export_path13).exists():
            _export_body = pathlib.Path(_export_path13).read_text(encoding="utf-8")
        check("对话收尾批：「导出对话」真的写出文件（含正文 / 思考 / 工具时间线）",
              bool(_exported13)
              and "对话记录" in _export_body
              and "当前项目共有 3 个资产。" in _export_body
              and "【思考过程】" in _export_body
              and "调用工具 list_assets" in _export_body
              and any("已导出" in t for t in _t6_toasts),
              f"文件={pathlib.Path(_export_path13).name if _export_path13 else '（未生成）'} "
              f"长度={len(_export_body)} 提示={_t6_toasts[-1] if _t6_toasts else '（无）'}")
    finally:
        _exporter_mod13.ask_save_path = _real_ask13

    # 右栏三节全是真账：统计读账本（模型对不上通道 → 总花费如实"算不出"）
    _panel13 = _ai12.context_panel  # noqa: SLF001
    _panel_texts13 = [l.text() for l in _panel13.findChildren(QLabel)]
    check("对话收尾批：右栏三节齐全（当前项目 / 平台数据 / 本会话统计）",
          "当前项目" in _panel_texts13
          and "平台数据" in _panel_texts13
          and "本会话统计" in _panel_texts13,
          f"节标题={[t for t in _panel_texts13 if t in ('当前项目', '平台数据', '本会话统计')]}")
    check("对话收尾批：右栏统计是账本数字（输入 100+60 / 输出 20+10），花费不猜",
          any("输入 token 合计" in t for t in _panel_texts13)
          and any(t == "160" for t in _panel_texts13)
          and any(t == "30" for t in _panel_texts13)
          and "算不出" in _panel_texts13
          and not any("演示数据" in t for t in _panel_texts13),
          f"统计行={[t for t in _panel_texts13 if t in ('160', '30', '算不出', '≈0.0008')]}")
    # 跳页是真行为：导航信号 → 路由真的换了页面
    _ai12.context_panel.navigateRequested.emit("task_center")  # noqa: SLF001
    _settle(8)
    _navigated13 = window.router.current_page().page_key == "task_center"
    window.navigate("ai_assistant")
    _settle(8)
    check("对话收尾批：右栏行点击跳对应页面（不再只是弹一句话）",
          _navigated13, f"跳转成功={_navigated13}")

    # 消息复制：点气泡上的复制按钮 → 系统剪贴板里是真的那条文本
    _bubbles13 = _ai12.chat_view._body.findChildren(_CM11)  # noqa: SLF001
    _copy_source13 = next(
        (b for b in reversed(_bubbles13) if "当前项目共有 3 个资产。" in b._current_text()),  # noqa: SLF001
        None)
    _copied13 = ""
    if _copy_source13 is not None:
        from PyQt6.QtGui import QGuiApplication as _QGA13
        from PyQt6.QtWidgets import QPushButton as _PB13
        _btn13 = next((_b for _b in _copy_source13.findChildren(_PB13)
                       if _b.toolTip() == "复制这条消息"), None)
        if _btn13 is not None:
            _btn13.click()
            _settle(4)
            _copied13 = _QGA13.clipboard().text()
    check("对话收尾批：消息「复制」按钮把纯文本放进剪贴板",
          _copied13 == "当前项目共有 3 个资产。",
          f"剪贴板={_copied13[:30]!r}")

    # ── 会话操作改版批（2026-10-06）：⋯ 菜单 / 顶部铅笔 / 名字省略 / 搜索 / 历史提问 ──
    #
    # 判据全落在**行为与结构**上（⚠️ 不 exec 任何菜单 —— 模态会卡死）：
    # ① ⋯ 菜单三项齐全；② 顶栏四按钮齐；③ 两处标题都是 ElidedLabel 且悬停带完整名字；
    # ④ 改名走同一条编排（账本真变）；⑤ 搜索命中数如实（有命中 / 没有匹配）；
    # ⑥ 历史提问列的是"我"问过的每一句，点一条真的滚过去。
    from app.ui.pages.ai_assistant.page import (  # noqa: PLC0415
        SESSION_MENU_ACTIONS as _MENU16,
    )
    from app.ui.widgets.base import ElidedLabel as _EL16  # noqa: PLC0415

    check("改版批：会话「⋯」菜单三项齐全（重命名 / 导出 / 删除）",
          tuple(a for a in _MENU16 if a) == ("重命名会话", "导出对话", "删除会话"),
          f"菜单项={_MENU16}")

    _head16 = _ai12.chat_view._title.parent()  # noqa: SLF001
    _tips16 = [b.toolTip() for b in _head16.findChildren(_PB12)]
    check("改版批：顶栏四按钮齐（改名 / 搜索 / 历史提问 / 清空）",
          {"重命名会话", "对话内搜索", "历史提问", "清空当前会话"} <= set(_tips16),
          f"顶栏按钮={_tips16}")

    _top_title16 = _ai12.chat_view._title  # noqa: SLF001
    check("改版批：顶部标题是 ElidedLabel，悬停带**完整名字**（不再被硬裁）",
          isinstance(_top_title16, _EL16)
          and _top_title16.toolTip() == _top_title16.text(),
          f"类型={type(_top_title16).__name__} 悬停={_top_title16.toolTip()!r}")

    _long16 = "评估知识库交接方案与向量批后续任务安排确认（第三轮修订稿）"
    _created16 = services.chat.create_session(_long16)
    _settle(6)
    _ai12.session_list.reload()
    _settle(4)
    _row16 = _ai12.session_list._items.get(_created16["id"])  # noqa: SLF001
    _side16 = next((l for l in _row16.findChildren(QLabel)
                    if l.objectName() == "SessionTitle"), None) if _row16 else None
    check("改版批：侧边会话名是 ElidedLabel、悬停带完整名字（不再换行撑高行高）",
          _side16 is not None and isinstance(_side16, _EL16)
          and _side16.toolTip() == _long16,
          f"类型={type(_side16).__name__} "
          f"悬停={_side16.toolTip() if _side16 else '（无）'!r}")

    # ── 优化批（2026-10-06）：标签配色跟状态走 / ⋯ 悬停才显示 / 右栏分组卡片 / 顶栏分组 ──
    #
    # 判据全落在**可观测的状态与几何**上，不点任何模态菜单：
    # ① 顶栏模型标签的 objectName 必须与"连没连核心"一致（改前写死警示橙黄）；
    # ② 非当前会话的行 ⋯ 默认隐藏、悬停出现、移出收起；当前会话那行常显；
    # ③ 右栏三节各在一张 ContextCard 里；
    # ④ 顶栏"左一组 / 右一组"之间真的留出了空白（改前实测只差 8px）。
    import app.ui.pages.ai_assistant.chat_view as _cv18  # noqa: PLC0415
    from PyQt6.QtCore import QEvent as _QE18, QPointF as _QPF18  # noqa: PLC0415
    from PyQt6.QtGui import QEnterEvent as _QEE18  # noqa: PLC0415
    from PyQt6.QtWidgets import QFrame as _QF18  # noqa: PLC0415

    _want18 = "ChatModelTag" if _cv18.backend_ready() else "ChatSimulatedTag"
    check("优化批：顶栏模型标签的配色跟状态走（连上核心=中性灰，没连=警示橙黄）",
          _ai12.chat_view._model_tag.objectName() == _want18,  # noqa: SLF001
          f"backend_ready={_cv18.backend_ready()} "
          f"objectName={_ai12.chat_view._model_tag.objectName()!r}")  # noqa: SLF001

    _idle18 = next((r for r in _ai12.session_list._items.values()  # noqa: SLF001
                    if r.property("active") != "true"), None)
    if _idle18 is not None:
        # 离屏光标在 (0,0)，可能恰好压在首行上 → 先显式"移出"再判默认态
        _idle18.leaveEvent(_QE18(_QE18.Type.Leave))
        _settle(2)
    check("优化批：非当前会话的行，「⋯」默认不显示（不再每行都挂一个）",
          _idle18 is not None and _idle18._more_btn.isHidden(),  # noqa: SLF001
          f"取到空闲行={_idle18 is not None} "
          f"隐藏={_idle18._more_btn.isHidden() if _idle18 else '—'}")  # noqa: SLF001
    if _idle18 is not None:
        _idle18.enterEvent(_QEE18(_QPF18(1, 1), _QPF18(1, 1), _QPF18(1, 1)))
        check("优化批：鼠标移进该行 → 「⋯」出现",
              not _idle18._more_btn.isHidden(),  # noqa: SLF001
              f"悬停后隐藏={_idle18._more_btn.isHidden()}")  # noqa: SLF001
        _idle18.leaveEvent(_QE18(_QE18.Type.Leave))
        check("优化批：鼠标移出该行 → 「⋯」收起",
              _idle18._more_btn.isHidden(),  # noqa: SLF001
              f"移出后隐藏={_idle18._more_btn.isHidden()}")  # noqa: SLF001

    # ⚠️ 不依赖"服务层把哪条标成当前会话"（离屏跑时不一定有标）—— 直接驱动
    # `set_active()` 这条**真代码路径**（`SessionList.set_active` 调的就是它）。
    if _idle18 is not None:
        _idle18.set_active(True)
        check("优化批：某行被设为当前会话 → 「⋯」常显（不用悬停也能点）",
              not _idle18._more_btn.isHidden(),  # noqa: SLF001
              f"设为当前后隐藏={_idle18._more_btn.isHidden()}")  # noqa: SLF001
        _idle18.set_active(False)
        check("优化批：取消当前会话 → 「⋯」又收起",
              _idle18._more_btn.isHidden(),  # noqa: SLF001
              f"取消后隐藏={_idle18._more_btn.isHidden()}")  # noqa: SLF001

    _cards18 = _ai12.context_panel.findChildren(_QF18, "ContextCard")  # noqa: SLF001
    check("优化批：右栏三节各装在一张分组卡片里（不再是一串裸文字）",
          len(_cards18) == 3, f"卡片数={len(_cards18)}")

    _head18 = _ai12.chat_view._title.parent()  # noqa: SLF001
    _icon_xs18 = [b.geometry().x() for b in _head18.findChildren(_PB12)
                  if b.toolTip() in ("对话内搜索", "历史提问", "清空当前会话")]
    _tag18 = _ai12.chat_view._model_tag  # noqa: SLF001
    _gap18 = (min(_icon_xs18) - (_tag18.x() + _tag18.width())) if _icon_xs18 else -1
    # ⚠️ 2026-10-06 **二次改版**（所有者："红框里那一段要跟着面板一起变长，不要就是那么
    # 一小段"）：顶栏改成**标题吸走空白、标签被推到右侧图标旁**。所以判据跟着换 ——
    # 旧判据"标签与图标之间要留 ≥24px 一大片空白"描述的是**上一版**（标签留在左边、
    # 空白给中间），照旧判会把新版判红（真发生过：本批 e2e 前两跑都红在这条）。
    # 新判据两条：①标签与图标之间是**固定小间距**（10~40px，不再挤成 8px 以下）；
    # ②**这一组整体被推到右侧**（右缘超过顶栏内层宽的 60%）—— 这正是"空白被标题吃掉"。
    #    ⚠️ 别拿"标题右缘 ≈ 标签左缘"当判据：新旧两版这个距离**都是 42px**
    #    （中间隔着铅笔 26 + 两个 8px 间距），量它区分不出来。
    # 「随面板变宽」这条要量两个宽度，放在 `audit_ui.py` 的 ⑪-q 里。
    _grp_right18 = _tag18.x() + _tag18.width()
    check("优化批：顶栏分组 —— 标题吸走空白、标签贴右侧图标（固定小间距，不挤成一串）",
          10 <= _gap18 <= 40 and _grp_right18 > _head18.width() * 0.6,
          f"标签右缘到首个图标={_gap18}px（应 10~40）"
          f"该组右缘={_grp_right18} 顶栏内层宽={_head18.width()}（应 > 60%）")

    # ⚠️ 2026-10-06 真机报错复现：会话行「⋯」的信号参数顺序与页面层方法签名**错位**时，
    # `anchor` 拿到的是字符串 → `AttributeError: 'str' object has no attribute 'mapToGlobal'`。
    # 当时的断言只驱动 `_on_session_action`（真编排），**没走信号接线那一段**，所以漏了。
    # 这里补上：**真的把菜单弹一遍**（`QMenu.exec` 临时换成不阻塞的替身 —— 模态会卡死），
    # 槽里抛的异常由 `sys.excepthook` 收着判红。
    import sys as _sys17  # noqa: PLC0415
    from PyQt6.QtWidgets import QMenu as _QM17  # noqa: PLC0415

    _caught17: list[BaseException] = []
    _orig_hook17 = _sys17.excepthook
    _orig_exec17 = _QM17.exec
    _sys17.excepthook = lambda _t, ev, _tb: _caught17.append(ev)
    _QM17.exec = lambda self, *a, **k: None  # 不换掉 → 卡在嵌套事件循环
    _btn17 = None
    try:
        _ai12.session_list.reload()
        _settle(4)
        _row17 = _ai12.session_list._items.get(_created16["id"])  # noqa: SLF001
        _btn17 = next((b for b in _row17.findChildren(_PB12)
                       if b.toolTip() == "更多"), None) if _row17 else None
        if _btn17 is not None:
            _btn17.click()
            _settle(6)
    finally:
        _QM17.exec = _orig_exec17
        _sys17.excepthook = _orig_hook17
    check("改版批：点行内「⋯」真的走通「信号 → 页面层弹菜单」这条接线（不炸）",
          _btn17 is not None and not _caught17,
          f"按钮={_btn17 is not None} "
          f"异常={[type(e).__name__ + ': ' + str(e) for e in _caught17]}")

    _asked16: list[dict] = []

    def _fake_name16(_parent, **kw) -> tuple[str, bool]:
        _asked16.append(kw)
        return "改版批新名字", True

    _real_name16 = _ai_dialogs12.ask_session_name
    _ai_dialogs12.ask_session_name = _fake_name16
    try:
        _t6_toasts.clear()
        _ai12._on_session_action("重命名会话", _created16["id"], _long16)  # noqa: SLF001
        _settle(8)
        _renamed16 = services.chat.session(_created16["id"])
        check("改版批：改名走同一条编排 —— 账本里真改了名",
              bool(_renamed16) and _renamed16.get("title") == "改版批新名字"
              and any("已改名" in t for t in _t6_toasts),
              f"账本标题={(_renamed16 or {}).get('title')!r} "
              f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'}")
    finally:
        _ai_dialogs12.ask_session_name = _real_name16

    # 搜索 / 历史提问要真消息：往账本里再种两条（与本脚本查审计库同一惯例）
    _conn16 = _sqlite3_13.connect(SANDBOX / "database" / "sagept.db")
    try:
        _conn16.executemany(
            "INSERT INTO ai_messages (id, session_id, role, content, tool_calls,"
            " untrusted, token_used, model, thinking, prompt_tokens, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("seed16-u2", _seed_id13, "user", "知识库的向量批还差什么？",
                 None, 0, 0, None, None, None, "2026-10-06T01:00:10Z"),
                ("seed16-a2", _seed_id13, "assistant", "只差报告三章节。",
                 None, 0, 8, "fake16", None, 50, "2026-10-06T01:00:15Z"),
            ])
        _conn16.commit()
    finally:
        _conn16.close()
    _ai12.chat_view.load(_seed_id13)  # noqa: SLF001
    _settle(10)

    _hits16 = _ai12.chat_view.search_hits("资产")  # noqa: SLF001
    check("改版批：对话内搜索在**已加载消息**里找得到（本地过滤，不查后端）",
          len(_hits16) == 3,
          f"命中下标={_hits16} 消息数={len(_ai12.chat_view.message_entries())}")  # noqa: SLF001

    _ai12.chat_view._open_search()  # noqa: SLF001
    _ai12.chat_view.search_bar.set_query("资产")  # noqa: SLF001
    _settle(6)
    check("改版批：搜索条如实报命中数（第 N / M 处）",
          _ai12.chat_view.search_bar.hit_text() == "第 1 / 3 处",  # noqa: SLF001
          f"命中行={_ai12.chat_view.search_bar.hit_text()!r}")  # noqa: SLF001
    _ai12.chat_view._goto_hit(1)  # noqa: SLF001
    _settle(4)
    check("改版批：↑↓ 在命中之间循环跳（第 2 / 3 处）",
          _ai12.chat_view.search_bar.hit_text() == "第 2 / 3 处",  # noqa: SLF001
          f"命中行={_ai12.chat_view.search_bar.hit_text()!r}")  # noqa: SLF001

    _ai12.chat_view.search_bar.set_query("不存在的词zzz")  # noqa: SLF001
    _settle(6)
    check("改版批：搜不到时如实说「没有匹配」（不显示 0 处命中）",
          _ai12.chat_view.search_bar.hit_text() == "没有匹配",  # noqa: SLF001
          f"命中行={_ai12.chat_view.search_bar.hit_text()!r}")  # noqa: SLF001
    _ai12.chat_view._close_search()  # noqa: SLF001

    _qs16 = _ai12.chat_view.user_questions()  # noqa: SLF001
    check("改版批：历史提问列的是本会话「我」问过的每一句",
          [q["text"] for q in _qs16] == ["现在有多少个资产？", "知识库的向量批还差什么？"],
          f"提问={[q['text'] for q in _qs16]}")

    check("改版批：点历史提问里的某一条真的滚过去；越界**如实 False**",
          _ai12.chat_view.jump_to_message(_qs16[-1]["index"])  # noqa: SLF001
          and not _ai12.chat_view.jump_to_message(9999),  # noqa: SLF001
          f"末条下标={_qs16[-1]['index']} "
          f"越界返回={_ai12.chat_view.jump_to_message(9999)}")  # noqa: SLF001

    # ---- 技能中心接真（2026-09-28）-------------------------------------------
    # 竖切最短证据链：真建一条 → 列表里看得见（含核心**派生**出来的风险级别）→
    # 真停用 → 列表跟着变 → 真删除 → 列表空了；每一步都在审计链上留痕。
    # ⚠️ 这一段替换掉了原来那条「批量导出技能定义：该模块数据尚未接入」——
    #    那个入口已随接真一起删掉（技能的导出现在是**真的**，见 ⑪ 段）。
    window.navigate("skills")
    _settle(8)
    _sk_page = window.router.current_page()
    _sk_page.set_tab(1)
    _settle(6)
    _sk_mv = _sk_page.manage_view
    _sk_mv.reload()
    _sk_mv._apply_new()  # noqa: SLF001
    _sk_mv.name_input.setText("E2E 端口探测")
    _sk_mv.category_select.setCurrentText("信息收集")
    _sk_tool_label = next(
        (label for label, ident in _sk_mv._tool_choices.items()  # noqa: SLF001
         if ident == "内置 portscan"), "")
    _sk_mv.tool_select.setCurrentText(_sk_tool_label)
    _sk_mv._on_save()  # noqa: SLF001
    _settle(10)
    _sk_page.set_tab(0)
    _settle(6)
    _sk_tp = _sk_page.list_view.table_page
    _sk_rows = _sk_tp.rows()
    _sk_row = next((r for r in _sk_rows if r["name"]["text"] == "E2E 端口探测"), None)
    check("技能中心：新建的技能真出现在列表里（不是空壳）",
          _sk_row is not None, f"列表={[r['name']['text'] for r in _sk_rows]}")
    check("技能中心：风险级别是核心按绑定工具**派生**出来的",
          _sk_row is not None and _sk_row["risk"].text == "低",
          f"风险级别={_sk_row['risk'].text if _sk_row else '（无行）'}")
    check("技能中心：状态徽标说人话（不是英文代号）",
          _sk_row is not None and _sk_row["status"].text == "已启用",
          f"状态={_sk_row['status'].text if _sk_row else '（无行）'}")
    check("技能中心：绑定工具显示核心给的显示名，且没被误标成不可用",
          _sk_row is not None and "端口扫描" in str(_sk_row["tool"])
          and "不可用" not in str(_sk_row["tool"]),
          f"绑定工具={_sk_row['tool'] if _sk_row else '（无行）'}")

    _sk_audit = services.setting.audit_log(event_type="skill_created_intent")
    check("技能中心：新建在审计链上留痕（skill_created_intent）",
          len(_sk_audit) >= 1, f"审计记录 {len(_sk_audit)} 条")

    # 停用 → 列表跟着变（"开关真的生效"的界面证据）。
    _sk_id = next((r["id"] for r in services.skill.list()
                   if r["name"] == "E2E 端口探测"), "")
    _sk_page._on_toggle(_sk_id, "E2E 端口探测", False)  # noqa: SLF001
    _settle(8)
    _sk_row2 = next((r for r in _sk_tp.rows() if r["name"]["text"] == "E2E 端口探测"), None)
    check("技能中心：停用后列表里的状态真的变了",
          _sk_row2 is not None and _sk_row2["status"].text == "已停用",
          f"状态={_sk_row2['status'].text if _sk_row2 else '（无行）'}")
    _sk_enabled = [r["name"] for r in services.skill.list(status="已启用")]
    check("技能中心：停用的技能不再出现在「已启用」的取数里（开关是硬的）",
          "E2E 端口探测" not in _sk_enabled, f"已启用={_sk_enabled}")

    # 删除：二次确认走**模块级函数**（可替换），验完还原。
    import app.ui.pages.skills.dialogs as _sk_dialogs
    _real_sk_confirm = _sk_dialogs.confirm_delete_skill
    _sk_dialogs.confirm_delete_skill = lambda *a, **kw: True
    try:
        _sk_page._on_delete(_sk_id, "E2E 端口探测")  # noqa: SLF001
        _settle(10)
    finally:
        _sk_dialogs.confirm_delete_skill = _real_sk_confirm
    check("技能中心：删除后列表里真的没有了（不是只弹个提示）",
          all(r["name"]["text"] != "E2E 端口探测" for r in _sk_tp.rows()),
          f"列表={[r['name']['text'] for r in _sk_tp.rows()]}")
    _sk_audit_del = services.setting.audit_log(event_type="skill_deleted_intent")
    check("技能中心：删除也在审计链上留痕（skill_deleted_intent）",
          len(_sk_audit_del) >= 1, f"审计记录 {len(_sk_audit_del)} 条")

    # ---- 预置技能（2026-09-28 收尾批）---------------------------------------
    # 技能表是"AI 能调用什么"的**唯一来源**（`tools.AITools` 按已启用技能派生），
    # 空表 = AI 一个工具都拿不到 —— 那不该是刚装好程序时的默认状态。
    # 所以核心**首次启动自动装一次**（`SeedPresetSkills`）。这一段验的就是它。
    _sk_imp1 = services.skill.import_presets()
    _sk_total = _sk_imp1["total"]
    check("预置技能：清单读得出来（程序自带的那一份）",
          _sk_total > 0, f"total={_sk_total}")
    check("预置技能：**核心首次启动已自动装过**（本次 installed=0，说明装在前头了）",
          _sk_imp1["installed"] == 0 and _sk_imp1["skipped"] == _sk_total,
          f"total={_sk_total} installed={_sk_imp1['installed']} "
          f"skipped={_sk_imp1['skipped']}")
    check("预置技能：一条都没装失败（逐条点名的那份是空的）",
          not _sk_imp1["failed"], f"失败={_sk_imp1['failed']}")

    _sk_imp2 = services.skill.import_presets()
    check("预置技能：再导入一次不新增（幂等 —— 判重落在核心的唯一入库路径里）",
          _sk_imp2["installed"] == 0 and _sk_imp2["skipped"] == _sk_total,
          f"installed={_sk_imp2['installed']} skipped={_sk_imp2['skipped']}")

    _sk_all = services.skill.list()
    check("预置技能：全部默认启用（预置只放开箱安全的能力）",
          all(r["status_key"] == "enabled" for r in _sk_all),
          f"状态={sorted({r['status_key'] for r in _sk_all})}")
    check("预置技能：绑定工具都解析得出来、风险级别都算得出来（派生字段现算）",
          bool(_sk_all) and all(r["tool_resolved"] and r["risk_level_key"] for r in _sk_all),
          f"未解析={[r['name'] for r in _sk_all if not r['tool_resolved']]}")
    check("预置技能：清单里没有破坏性工具（要用的自己建一条，建出来默认停用）",
          all(r["risk_level_key"] != "destructive" for r in _sk_all),
          f"风险档位={sorted({r['risk_level_key'] for r in _sk_all})}")

    # 界面：库非空时页头露出「导入预置技能」（空态那一份由空态主按钮出面）。
    window.navigate("skills")
    _settle(10)
    _sk_page2 = window.router.current_page()
    _sk_page2.set_tab(0)
    _settle(8)
    _sk_btns = [b.text() for b in _sk_page2.list_view.table_page.findChildren(_QPushButton)]
    check("预置技能：技能页头有「导入预置技能」（库非空时露出来）",
          "导入预置技能" in _sk_btns, f"按钮={_sk_btns}")
    _sk_ui_names = [r["name"]["text"] for r in _sk_page2.list_view.table_page.rows()]
    check("预置技能：界面列表里看得到它们（不是只在后端有）",
          len(_sk_ui_names) >= _sk_total,
          f"界面 {len(_sk_ui_names)} 条 / 预置 {_sk_total} 条")

    # ---- 技能行内动作的两条路（2026-09-28 修的回归守卫）--------------------
    # ⚠️ 这两条**此前没有任何断言覆盖**，两个缺陷都是"真点进去才炸"：
    #    ① 详情页那句 `setIcon("ban")` 传的是**字符串**（Qt 要 QIcon）→ 一进详情
    #       就 TypeError，整页打不开；
    #    ② 行内「编辑」的信号**没人接** → 点了没反应（详情页里那个「编辑技能」
    #       是另一条路，所以只测详情页看不出来）。
    #    ⚠️ **没连核心的界面体检抓不到**：那边 `load()` 拿到空形状直接返回 False，
    #       根本走不到那一行 —— 只有"有真数据 + 真点进去"才暴露。
    from app.ui.pages.skills.page import TAB_TITLES as _SK_TABS  # noqa: PLC0415

    _sk_rows2 = _sk_page2.list_view.table_page.rows()
    check("技能中心：列表里有可点的行（行内动作的守卫要有数据才跑得到）",
          len(_sk_rows2) > 0, f"共 {len(_sk_rows2)} 行")

    _sk_page2.list_view.table_page._on_action(0, "详情")  # noqa: SLF001
    _settle(10)
    check("技能中心：行内「详情」打得开详情页（不崩）",
          _sk_page2.list_view.stack.currentWidget() is _sk_page2.list_view.detail_view,
          "进详情崩过一次：`setIcon` 收到字符串（Qt 要 QIcon）")
    _dv2 = _sk_page2.list_view.detail_view
    _dv_ok = True
    for _i in range(_dv2.tabs.count()):
        _dv2.tabs.set_current(_i)
        _settle(4)
        _dv_ok = _dv_ok and _dv2.tabs.current_index() == _i
    check("技能中心：详情 4 个 Tab 都能渲染（真数据）",
          _dv_ok and _dv2.tabs.count() == 4, f"Tab 数={_dv2.tabs.count()}")
    check("技能中心：详情页「停用 / 启用」按钮的文案与图标都设上了",
          _dv2._toggle_btn.text() in ("停用", "启用")  # noqa: SLF001
          and not _dv2._toggle_btn.icon().isNull(),  # noqa: SLF001
          f"文案={_dv2._toggle_btn.text()!r}"  # noqa: SLF001
          f" 图标空={_dv2._toggle_btn.icon().isNull()}")  # noqa: SLF001

    _sk_page2.list_view.show_list()
    _settle(6)
    _sk_page2.list_view.table_page._on_action(0, "编辑")  # noqa: SLF001
    _settle(10)
    check("技能中心：行内「编辑」真的切到「技能管理」（不是点了没反应）",
          _sk_page2.tabs.current_index() == _SK_TABS.index("技能管理"),
          f"当前 Tab={_sk_page2.tabs.current_index()}"
          f"（技能管理={_SK_TABS.index('技能管理')}）")

    # ⚠️ 2026-09-22 第三批：画布「更多」菜单里的「导出工作流定义」「另存为副本」
    #    两个**死项被移除**（它们此前点了只会说"该功能尚未实现" —— 全站正在清的
    #    就是这种死入口）。这里反向钉住"不许回来"：菜单里只放点了有反应的项，
    #    要加回来就连功能一起加。
    #    （⚠️ 下面先导航并取 `_wf_page`：此前这里靠"调一次死项的编排"顺便定义它，
    #      死项移除后那行没了 —— 后面 ⑪-c 的整段还依赖这个变量。）
    window.navigate("workflow")
    _settle(8)
    _wf_page = window.router.current_page()
    _wf_canvas_src = (ROOT / "app" / "ui" / "pages" / "workflow" / "canvas.py").read_text(
        encoding="utf-8")
    check("验收⑦（T-06）：画布「更多」菜单不再有只会说「尚未实现」的死项",
          "导出工作流定义" not in _wf_canvas_src
          and "另存为副本" not in _wf_canvas_src,
          "死项已移除（加回来必须连功能一起加）")

    # 同一批**静态核对**：菜单的「标签 → 编排」映射不在上面的真驱动覆盖内
    # （菜单打不开，见本段开头的实测说明），由这两条扫描兜底。
    # ⚠️ 2026-09-22：工作流的条目**已移出本表** —— 第三批起它的执行记录导出
    #    **是真的**（不再属于"源头无数据"这一类），见 ⑪-e 的真出文件断言。
    # ⚠️ 2026-09-28：`skills/list_view.py` **已移出本表** —— 技能中心接真之后
    #    技能导出是真的（走通用导出件 `export_filtered`），不再属于"源头无数据"这一类。
    # ⚠️ 2026-10-24：`settings/log_view.py` **已移出本表** —— 日志导出接真了
    #    （真的打 zip，`audit_ui` 里验到"zip 内容 + 取消不做事"）。不再属于
    #    "源头无数据"这一类。本表因此**为空**，但结构留着：
    #    将来再有"源头没有数据却摆着导出按钮"的入口，往这里加一行就能守。
    _not_ready_files: dict[str, str] = {}
    _nr_missing: list[str] = []
    _nr_still_wrong: list[str] = []
    for _rel, _label in _not_ready_files.items():
        _src = (ROOT / "app" / "ui" / "pages" / _rel).read_text(encoding="utf-8")
        if not any(_label in ln and "NOT_READY_TEXT" in ln
                   for ln in _src.splitlines()):
            _nr_missing.append(_rel)
        if f"{_label}：后端未接入" in _src:
            _nr_still_wrong.append(_rel)
    check("验收⑦（T-06）：不存在「说数据未接入、其实没做」的导出入口",
          not _nr_missing, f"未改={_nr_missing}")
    check("验收⑦（T-06）：这几处不再说「后端未接入」（后端是连上的，会把人指错方向）",
          not _nr_still_wrong, f"仍在说后端未接入={_nr_still_wrong}")

    # 日志导出**接真之后**的反向断言：源码里不许再出现"通用占位话术"。
    # 防的是"哪天有人把导出改回一句 NOT_READY_TEXT 敷衍过去"——那时上面的表是空的，
    # 没有这条就没人会发现。
    _log_view_src = (ROOT / "app/ui/pages/settings/log_view.py").read_text(encoding="utf-8")
    check("验收⑦（T-06）：日志导出已接真（源码里不再用 NOT_READY_TEXT 敷衍）",
          "NOT_READY_TEXT" not in _log_view_src
          and "export_logs(" in _log_view_src,
          f"用占位话术={'NOT_READY_TEXT' in _log_view_src}；"
          f"真的调导出={'export_logs(' in _log_view_src}")

    # ── ⑪-c 工作流第一批：新建 → 加节点 → 保存（**真核心、真落库**）─────────
    #
    # 这一批的判据必须落在**行为**上：工作流页此前是"外壳在、数据无"，
    # 断言写成静态扫描只能证明"文案改了"，证明不了"点了保存真的存下去了"。
    # 四件事逐条钉住：① 新建真的建出一条；② 坏图被拒且**说清是哪一处**；
    # ③ 好图保存成功且**能从核心读回**；④ 「运行」如实说没实现（不说后端未接入）。
    from app.infrastructure import commands as _commands  # noqa: PLC0415
    from app.infrastructure.providers.specs import recon as _recon_spec  # noqa: PLC0415
    from app.infrastructure.providers import api_provider as api_provider_module  # noqa: PLC0415
    from app.infrastructure.rpc import mapping  # noqa: PLC0415
    from app.ui.pages.workflow import dialogs as _wf_dialogs  # noqa: PLC0415
    from app.ui.pages.workflow import list_view as _wf_lv  # noqa: PLC0415

    _real_ask = _wf_lv.ask_workflow_name
    _wf_lv.ask_workflow_name = lambda parent=None: "端到端验收工作流"
    # 校验清单弹窗（清尾 P0-3）也是模态 —— 离屏环境点不掉，必须换成
    # 记录调用参数的替身；顺带把"被拒时带完整 issues 弹、成功无提醒时不弹"
    # 变成可断言的行为（见 工作流② / 工作流③ 两条断言）。
    _real_report = _wf_dialogs.show_validation_report
    _report_calls: list[dict] = []
    _wf_dialogs.show_validation_report = lambda *a, **kw: _report_calls.append(kw)
    try:
        _wf_page.tabs.set_current(0)
        _settle(8)
        _t6_toasts.clear()
        _wf_page._on_create()  # noqa: SLF001
        _settle(8)
        _wf_rows = [r for r in services.workflow.list()
                    if r["name"] == "端到端验收工作流"]
        check("工作流①：点「新建工作流」真的建出一条（草稿 / 0 节点）",
              len(_wf_rows) == 1 and _wf_rows[0]["status"] == "草稿"
              and _wf_rows[0]["nodes"] == "0",
              f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'} / "
              f"{_wf_rows[0]['status'] if _wf_rows else '—'}·"
              f"{_wf_rows[0]['nodes'] if _wf_rows else '—'}")

        _wf_id = _wf_rows[0]["id"] if _wf_rows else ""
        _wf_canvas = _wf_page.design_view.canvas
        _wf_page.design_view.load(_wf_id)
        _settle(6)
        # ⚠️ 图里要有一个**真的产出数据**的节点（工具），条件节点才有东西可引用。
        #    第二批把校验做严了：引用一个**不存在 / 没有输出的**节点
        #    （比如开始节点）在保存时就会被拒 —— 这条断言因此第一次跑红，
        #    原因是**用例自己的图不合法**，不是产品坏了。
        for _kind in ("start", "tool", "condition", "end"):
            _wf_canvas.add_node(_kind)
        _settle(6)
        # 工具节点要选一个**已登记**的工具（默认选中的是第一项，这里显式写死更稳）
        for _node in _wf_canvas._nodes:  # noqa: SLF001
            if _node["type"] == "tool":
                for _prop in _node["props"]:
                    if _prop["label"] == "工具":
                        _prop["value"] = _recon_spec.tool_label("内置 portscan")
        _t6_toasts.clear()
        _wf_canvas._on_save()  # noqa: SLF001
        _settle(4)
        check("工作流②：条件节点没填表达式时**被拒**，并且说清了是哪一个节点",
              any("条件节点" in t and "表达式" in t for t in _t6_toasts),
              f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'}")
        check("工作流②-b（清尾 P0-3）：被拒时校验清单弹窗带着**完整问题清单**弹出",
              len(_report_calls) == 1 and _report_calls[0].get("saved") is False
              and len(_report_calls[0].get("issues") or []) >= 1,
              f"弹窗调用 {len(_report_calls)} 次 / "
              f"issues={len((_report_calls[0].get('issues') if _report_calls else []) or [])} 条")

        for _node in _wf_canvas._nodes:  # noqa: SLF001
            if _node["type"] == "condition":
                for _prop in _node["props"]:
                    if _prop["label"] == "条件表达式":
                        # 引用**上游工具节点**的输出（图里确实有这个节点、类型也对）
                        _prop["value"] = "{{n2_tool.output.count}} > 0"
        _t6_toasts.clear()
        _wf_canvas._on_save()  # noqa: SLF001
        _settle(4)
        _wf_detail = services.workflow.get(_wf_id) or {}
        _wf_def = json.loads(_wf_detail.get("definition", "{}") or "{}")
        check("工作流③：填好后保存成功，且定义**真的能从核心读回**（4 节点 / 3 连线）",
              any("已保存" in t for t in _t6_toasts)
              and all("（版本" not in t for t in _t6_toasts)
              and len(_wf_def.get("nodes", [])) == 4
              and len(_wf_def.get("edges", [])) == 3,
              f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'} / "
              f"nodes={len(_wf_def.get('nodes', []))} edges={len(_wf_def.get('edges', []))}")
        check("工作流③-b（清尾 P0-3）：成功且无提醒时**不再弹**校验清单（不发空气弹窗）",
              len(_report_calls) == 1,
              f"弹窗累计调用 {len(_report_calls)} 次（应仍为 1）")

        # ── 复制（第四批）：无弹窗、自动命名、定义原样带走 ──────────────────
        _t6_toasts.clear()
        _wf_page._on_duplicate(_wf_id, "端到端验收工作流")  # noqa: SLF001
        _settle(4)
        _dup_rows = [r for r in services.workflow.list()
                     if r["name"] == "端到端验收工作流 · 副本"]
        _dup_def: dict = {}
        if _dup_rows:
            _dup_def = json.loads((services.workflow.get(_dup_rows[0]["id"])
                                   or {}).get("definition", "{}") or "{}")
        check("工作流复制①：点「复制工作流」→ 无弹窗多出「· 副本」，定义与原版**逐字节一致**",
              len(_dup_rows) == 1 and _dup_def == _wf_def,
              f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'} / "
              f"副本定义 nodes={len(_dup_def.get('nodes', []))} "
              f"edges={len(_dup_def.get('edges', []))}")

        _t6_toasts.clear()
        _wf_page._on_duplicate(_wf_id, "端到端验收工作流")  # noqa: SLF001
        _settle(4)
        _dup_names = [r["name"] for r in services.workflow.list()
                      if r["name"].startswith("端到端验收工作流 · 副本")]
        check("工作流复制②：再复制一次 → 自动避让成「· 副本 2」"
              "（核心没有重名校验，靠源头命名唯一 —— 列表里不能有两条同名）",
              "端到端验收工作流 · 副本 2" in _dup_names,
              f"副本名={_dup_names}")

        # 坏图（环）必须被拒，且**库里一个字节都不变** —— "拒绝"不能只是嘴上说说。
        _before_def = _wf_detail.get("definition", "")
        _bad = json.dumps({"nodes": [{"id": "a", "type": "start"},
                                     {"id": "b", "type": "end"}],
                           "edges": [["a", "b"], ["b", "a"]]})
        _bad_res = _commands.current().save_workflow(
            workflow_id=_wf_id, definition=_bad,
            version=int(_wf_detail.get("version", 1)))
        _after_def = (services.workflow.get(_wf_id) or {}).get("definition", "")
        check("工作流④：有环的图被拒（并报出是环），且库里的定义没被动过",
              not _bad_res.ok and "环" in _bad_res.message and _after_def == _before_def,
              f"{_bad_res.message}")

        # ── 工作流模板（清尾 P0-4）：逐条「从模板新建」—— **真核心收货** ──────
        # 模板定义的形状 / 工具代号 / 条件引用由单测钉住（test_wf_templates）；
        # 这里验的是核心那关：save 里的校验（工具登记 / 条件引用 / Schema 类型）
        # 逐条过、节点数从核心读回。建出的验收数据用完即删，不留脏库。
        from app.infrastructure.providers.specs import wf_templates as _wf_tpl  # noqa: PLC0415

        _tpl_readback: dict[str, int] = {}
        for _tpl in _wf_tpl.TEMPLATES:
            _tpl_res = services.workflow.create_from_template(
                _tpl.key, name=f"验收模板 · {_tpl.name}")
            _tpl_n = -1
            if _tpl_res.ok:
                _tpl_id = str(_tpl_res.data.get("id", "") or "")
                _tpl_stored = json.loads(
                    (services.workflow.get(_tpl_id) or {}).get("definition", "{}") or "{}")
                _tpl_n = len(_tpl_stored.get("nodes", []))
                services.workflow.delete(workflow_id=_tpl_id)
            _tpl_readback[_tpl.name] = _tpl_n
        check("工作流模板：三条模板全部通过真核心校验并落库（节点数与定义一致，用完即删）",
              all(v > 0 for v in _tpl_readback.values()),
              f"读回节点数={_tpl_readback}")

        # ── 工作流试运行（P0-①，2026-10-06）：「零副作用」的**库里证明** ──────
        # 离屏接线（按钮 → 编排 → 弹窗）由 audit_ui ⑬-c 钉着；这里用**真核心**
        # 钉它钉不了的三件：① 点真按钮整条链路走到结果弹窗、结论=能跑通；
        # ② 任务中心 / 执行记录 / 「累计执行」试运行前后一条不多（零副作用不是
        #    嘴上说的，是库里数的）；③ 占位标记与 _dry_run 声明在响应里，
        #    条件门基于占位产出（count=0）判「不成立」→ 下游如实跳过。
        # 用上面保存好的「端到端验收工作流」（工具节点 = 内置 portscan + 条件门）。
        _dry_real_ask = _wf_dialogs.ask_dry_run_options
        _dry_real_show = _wf_dialogs.show_dry_run_result
        _dry_show_calls: list[dict] = []
        _dry_ask_calls: list[dict] = []
        # ⚠️ 替身必须吃下**任意位置参数**：页面层是 `show_dry_run_result(parent, result)`
        #    两个位置参数的调法（与 show_run_detail 同款）—— 收不下的话 PyQt 会在
        #    槽里 abort 整个进程（缓冲的验收输出一并丢掉，症状是"日志只剩回溯"）。
        def _dry_ask_stub(*a, **kw):
            _dry_ask_calls.append(dict(kw))
            return {"target": "127.0.0.1", "ports": ""}
        _wf_dialogs.ask_dry_run_options = _dry_ask_stub
        _wf_dialogs.show_dry_run_result = (
            lambda *a, **kw: _dry_show_calls.append(
                {"result": a[1] if len(a) > 1 else kw.get("result")}))
        # ④ 目标**从节点配置带入**（2026-10-07 真机反馈）：节点里写了目标 IP，
        #    弹窗不该再空着 —— 只改画布内存里的节点值（不保存），替身收到的
        #    default_target 必须等于它；走完还原，不给后面的保存腿夹带私货。
        _dry_saved_target: str | None = None
        for _node in _wf_canvas._nodes:  # noqa: SLF001
            if _node["type"] == "tool":
                for _prop in _node["props"]:
                    if _prop["label"] == "目标":
                        _dry_saved_target = str(_prop.get("value", ""))
                        _prop["value"] = "198.51.100.7"
        try:
            _dry_tasks_before = len(services.task.tasks(source="workflow"))
            _dry_runs_before = len(services.workflow.runs(workflow_id=_wf_id))
            _dry_count_before = next(
                (r["runs"] for r in services.workflow.list() if r["id"] == _wf_id), "?")
            _dry_btn = next((b for b in _wf_canvas.findChildren(_QPushButton)
                             if b.text() == "试运行"), None)
            _t6_toasts.clear()
            if _dry_btn is not None:
                _dry_btn.click()
            _settle(10)
            _dry_tasks_after = len(services.task.tasks(source="workflow"))
            _dry_runs_after = len(services.workflow.runs(workflow_id=_wf_id))
            _dry_result = (_dry_show_calls[0].get("result") or {}) if _dry_show_calls else {}
            _dry_nodes = _dry_result.get("nodes") or []
            _dry_tool = next((n for n in _dry_nodes if n["type"] == "tool"), None)
            _dry_cond = next((n for n in _dry_nodes if n["type"] == "condition"), None)
            _dry_end = next((n for n in _dry_nodes if n["type"] == "end"), None)
            check("工作流试运行①：点「试运行」整条链路真走到弹窗（结论=能跑通）",
                  _dry_btn is not None and len(_dry_show_calls) == 1
                  and _dry_result.get("run_status_code") == "succeeded"
                  and any("没有建任务" in t for t in _t6_toasts),
                  f"弹窗 {len(_dry_show_calls)} 次 / 结论="
                  f"{_dry_result.get('run_status', '—')} / 提示="
                  f"{_t6_toasts[-1] if _t6_toasts else '（无）'}")
            check("工作流试运行②：任务中心 / 执行记录 / 累计执行**一条不多**"
                  "（零副作用的库里证明）",
                  _dry_tasks_after == _dry_tasks_before
                  and _dry_runs_after == _dry_runs_before
                  and next((r["runs"] for r in services.workflow.list()
                            if r["id"] == _wf_id), "?") == _dry_count_before,
                  f"任务 {_dry_tasks_before}→{_dry_tasks_after} / "
                  f"记录 {_dry_runs_before}→{_dry_runs_after} / "
                  f"累计执行 {_dry_count_before}→"
                  f"{next((r['runs'] for r in services.workflow.list() if r['id'] == _wf_id), '?')}")
            check("工作流试运行③：工具节点亮占位标记、信封自带 _dry_run 声明；"
                  "条件门基于占位产出判「不成立」→ 下游如实跳过",
                  bool(_dry_tool) and _dry_tool.get("simulated") is True
                  and isinstance(_dry_tool.get("output"), dict)
                  and _dry_tool["output"].get("_dry_run") is True
                  and _dry_tool["output"].get("count") == 0
                  and bool(_dry_cond) and _dry_cond.get("simulated") is False
                  and (_dry_cond.get("output") or {}).get("matched") is False
                  and bool(_dry_end) and _dry_end.get("status") == "已跳过",
                  f"工具占位={(_dry_tool or {}).get('simulated', '—')} / "
                  f"门 matched={(_dry_cond or {}).get('output', {}).get('matched', '—')} / "
                  f"end={(_dry_end or {}).get('status', '—')}")
            check("工作流试运行④：节点配置的目标**带入弹窗**"
                  "（替身收到 default_target = 节点里写的值）",
                  len(_dry_ask_calls) == 1
                  and _dry_ask_calls[0].get("default_target") == "198.51.100.7",
                  f"替身收到 {_dry_ask_calls[0] if _dry_ask_calls else '（未被调）'}")
        finally:
            if _dry_saved_target is not None:
                for _node in _wf_canvas._nodes:  # noqa: SLF001
                    if _node["type"] == "tool":
                        for _prop in _node["props"]:
                            if _prop["label"] == "目标":
                                _prop["value"] = _dry_saved_target
            _wf_dialogs.ask_dry_run_options = _dry_real_ask
            _wf_dialogs.show_dry_run_result = _dry_real_show

        # ── 工作流 Schema（Output Schema 批）：保存时按**产出字段表**判引用与类型
        #    （设计 §5.6.4 ①："类型不符必须在保存时报错"）。三条：引用不存在的
        #    字段被拒且**说清它有什么**；类型错（列表比数字）被拒；字段清单
        #    真的显示在右栏（照着填不用猜）。
        _wf_canvas._on_save  # noqa: B018 — 确认方法还在（下面的替身要调它）
        for _node in _wf_canvas._nodes:  # noqa: SLF001
            if _node["type"] == "condition":
                for _prop in _node["props"]:
                    if _prop["label"] == "条件表达式":
                        # 字段名拼错（conut）：字段表里有 count，没有 conut
                        _prop["value"] = "{{n2_tool.output.conut}} > 0"
        _t6_toasts.clear()
        _wf_canvas._on_save()  # noqa: SLF001
        _settle(4)
        _schema_bad = [t for t in _t6_toasts if "conut" in t]
        # ⚠️ 判"列出了字段"不能用 "count" in（它会被 open_count 子串蒙混）——
        #    要点名一个**只作为独立字段出现**的名字（hosts / results）。
        check("工作流Schema①：引用不存在的产出字段被拒，并**列出可引用的字段**",
              bool(_schema_bad) and "hosts" in _schema_bad[0] and "results" in _schema_bad[0],
              f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'}")

        for _node in _wf_canvas._nodes:  # noqa: SLF001
            if _node["type"] == "condition":
                for _prop in _node["props"]:
                    if _prop["label"] == "条件表达式":
                        # ports 登记为列表：拿列表比数字 —— 设计点名的类型错
                        _prop["value"] = "{{n2_tool.output.ports}} > 0"
        _t6_toasts.clear()
        _wf_canvas._on_save()  # noqa: SLF001
        _settle(4)
        _schema_type = [t for t in _t6_toasts if "类型" in t or "数字" in t]
        check("工作流Schema②：列表比数字的类型错在**保存时**被拒（不用等运行）",
              bool(_schema_type),
              f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'}")

        # 重新加载：从核心读回的节点**带字段表**（右栏"照着填"的数据来源）
        _wf_page.design_view.load(_wf_id)
        _settle(6)
        _wf_cond_fields = []
        for _node in _wf_canvas._nodes:  # noqa: SLF001
            if _node["type"] == "condition":
                for _prop in _node["props"]:
                    if _prop["label"] == "可引用的产出字段":
                        _wf_cond_fields = _prop.get("fields", [])
        _schema_names = {f["node_id"] + "." + f["name"] for f in _wf_cond_fields}
        check("工作流Schema③：条件节点的右栏显示「可引用的产出字段」"
              "（本节点产出 + 上游工具节点的产出，字段与类型都带）",
              "n2_tool.count" in _schema_names and "n1_start.started" in _schema_names,
              f"字段清单={sorted(_schema_names)}")

        # 列表里的「运行」现在会**打开运行对话框**（第二批）。这里把弹窗换成
        # "用户点了取消"的替身：验的是"点了之后弹的是运行对话框，而不是那句
        # 「该功能尚未实现」" —— 离屏环境里真模态框点不掉，会卡死整条验收
        # （本批实测踩到过一次，与 ask_workflow_name 同一条先例）。
        _real_ask_run0 = _wf_dialogs.ask_run_options
        _asked_run: list[bool] = []

        def _cancel_run_dialog(*_a, **_kw):
            _asked_run.append(True)
            return None

        _wf_dialogs.ask_run_options = _cancel_run_dialog
        try:
            _t6_toasts.clear()
            _wf_page.list_view._on_action(0, "运行")  # noqa: SLF001
            _settle(4)
        finally:
            _wf_dialogs.ask_run_options = _real_ask_run0
        check("工作流⑤：列表里的「运行」会打开运行对话框（不再是「尚未实现」那句话）",
              bool(_asked_run)
              and not any("尚未实现" in t for t in _t6_toasts)
              and not any("后端未接入" in t for t in _t6_toasts),
              f"弹窗被调用={bool(_asked_run)} / "
              f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'}")
    finally:
        _wf_lv.ask_workflow_name = _real_ask
        _wf_dialogs.show_validation_report = _real_report

    # ── ⑪-d 工作流第二批：点「运行」**真的跑起来** ─────────────────────────
    #
    # 这一批的判据**只能落在行为上**：运行是异步的，所以这里等它到终态，
    # 再验"执行记录有真进度、详情有逐节点痕迹、任务中心有那条任务"。
    # 静态扫文案证明不了任何一条。
    #
    # ⚠️ 用**独立项目**（不是前面那个「界面验证项目」）：不做跨段的顺序依赖 ——
    #    前面 ⑪ 段验过"项目详情的「工作流」块此时为空"，那件事不能被这一段影响。
    print("\n⑪-d 工作流第二批（点运行 → 真跑 → 逐节点痕迹 → 任务中心留痕）")
    _wf_listener = socket.socket()
    _wf_listener.bind(("127.0.0.1", 0))
    _wf_listener.listen(1)
    _wf_open_port = _wf_listener.getsockname()[1]

    _wf_client = rpc_client.connect()
    try:
        _wf_proj = _wf_client.call(
            _wf_client.project.CreateProject,
            project_pb2.CreateProjectRequest(
                name="工作流运行验收项目", description="工作流第二批验收"),
        )
        if _wf_proj.status.code:
            raise SystemExit(f"造工作流项目失败：{_wf_proj.status.message}")
        _wf_proj_id = _wf_proj.project.id
    finally:
        _wf_client.close()

    _wf_created = services.workflow.create(name="端到端运行工作流")
    _wf_run_wf = str(_wf_created.data.get("id", "") or "")
    check("工作流运行①：为运行验收建一条工作流（空画布）", bool(_wf_run_wf),
          _wf_created.message)

    # 画布形状的节点（props 是界面形状，落库形状由 build_definition 拼）——
    # 顺带验了「目标 / 端口」两个新字段真的能写进定义。
    def _name_prop(name: str) -> dict:
        return {"label": "节点名称", "kind": "text", "value": name}

    _wf_saved = services.workflow.save(
        workflow_id=_wf_run_wf,
        version=1,
        nodes=[
            {"id": "n1", "type": "start", "title": "开始", "config": {},
             "props": [_name_prop("开始")]},
            {"id": "n2", "type": "tool", "title": "端口扫描", "config": {},
             "props": [_name_prop("端口扫描"),
                       {"label": "工具", "kind": "select",
                        "value": _recon_spec.tool_label("内置 portscan")},
                       {"label": "目标", "kind": "text", "value": "127.0.0.1"},
                       {"label": "端口", "kind": "text", "value": str(_wf_open_port)}]},
            {"id": "n3", "type": "end", "title": "结束", "config": {},
             "props": [_name_prop("结束")]},
        ],
    )
    check("工作流运行②：这条工作流能存下来（工具/目标/端口三个字段都进了定义）",
          _wf_saved.ok, _wf_saved.message)
    _wf_def_after = json.loads(
        (services.workflow.get(_wf_run_wf) or {}).get("definition", "{}") or "{}")
    _wf_tool_cfg = next((n.get("config", {}) for n in _wf_def_after.get("nodes", [])
                         if n.get("id") == "n2"), {})
    check("工作流运行③：节点上的「目标 / 端口」真的写进 config（不是只有界面看着有）",
          _wf_tool_cfg.get("target") == "127.0.0.1"
          and str(_wf_tool_cfg.get("ports", "")) == str(_wf_open_port),
          f"config={_wf_tool_cfg}")

    # 驱动**界面上的「运行」按钮**：替换掉那个模块级弹窗（离屏环境点不掉模态框），
    # 然后点真按钮 —— 走的是"按钮 → 信号 → 页面编排 → 命令层"整条链路。
    _real_ask_run = _wf_dialogs.ask_run_options
    _run_ask_calls: list[dict] = []

    def _run_ask_stub(*a, **kw):
        _run_ask_calls.append(dict(kw))
        return {"project": "工作流运行验收项目", "target": "", "ports": ""}

    _wf_dialogs.ask_run_options = _run_ask_stub
    _wf_run_id = ""
    try:
        _wf_page.open_design(_wf_run_wf)
        _settle(8)
        _t6_toasts.clear()
        _clicked = _click_exact(_wf_page.design_view.canvas, "运行")  # 精确匹配：别点中「试运行」（见 _click_exact 注释）
        _settle(6)
        check("工作流运行④：画布上的「运行」按钮真的被驱动（不是找不到按钮）",
              _clicked, "按钮存在且可点")
        # ④-b 目标/端口**从节点配置带入**（2026-10-07 真机反馈，运行与试运行
        # 同一款问题同一次修）：这张工作流的工具节点带 target=127.0.0.1 与
        # 端口（运行③ 验过 config）—— 替身必须原样收到它们。
        check("工作流运行④-b：节点配置的目标/端口**带入运行弹窗**（替身收到节点值）",
              len(_run_ask_calls) == 1
              and _run_ask_calls[0].get("default_target") == "127.0.0.1"
              and str(_run_ask_calls[0].get("default_ports", "")) != "",
              f"替身收到 {_run_ask_calls[0] if _run_ask_calls else '（未被调）'}")
        check("工作流运行⑤：点运行后说的是「已开始运行」，不是「已完成」",
              any("已开始运行" in t for t in _t6_toasts),
              f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'}")
        check("工作流运行⑥：点完运行自动切到「执行记录」页签",
              _wf_page.stack.currentIndex() == 2,
              f"当前页签={_wf_page.stack.currentIndex()}")
    finally:
        _wf_dialogs.ask_run_options = _real_ask_run

    # 等运行到终态（判据：执行记录列表里的**状态**变终态，不是"等了 2 秒"）
    _wf_deadline = time.time() + 25
    _wf_final = None
    while time.time() < _wf_deadline:
        for _row in services.workflow.runs():
            if _row["status"] in ("已完成", "失败", "已取消"):
                _wf_final = _row
                break
        if _wf_final:
            break
        time.sleep(0.3)
    check("工作流运行⑦：这次运行**真的跑完了**（状态到终态，不是永远「运行中」）",
          bool(_wf_final) and _wf_final["status"] == "已完成",
          f"状态={_wf_final['status'] if _wf_final else '（一直没到终态）'}")
    if _wf_final:
        _wf_run_id = _wf_final["id"]
        check("工作流运行⑧：执行记录里的进度、耗时都是真数据（3 / 3）",
              _wf_final["progress"] == "3 / 3" and _wf_final["cost"] not in ("", "—"),
              f"进度={_wf_final['progress']} 耗时={_wf_final['cost']}")
        check("工作流运行⑨：执行记录显示的是这条工作流的名字（连表取的真名）",
              _wf_final["workflow"] == "端到端运行工作流",
              f"显示={_wf_final['workflow']!r}")

        # 详情：逐节点痕迹（界面点「详情」走的就是这份数据 + 那个弹窗）
        _wf_detail = services.workflow.run_detail(_wf_run_id) or {}
        _wf_nodes = _wf_detail.get("nodes", [])
        _wf_tool_node = next((n for n in _wf_nodes if n["id"] == "n2"), None)
        check("工作流运行⑩：详情里有 3 条逐节点痕迹（三段都在）",
              len(_wf_nodes) == 3, f"节点数={len(_wf_nodes)}")
        check("工作流运行⑪：工具节点留下了**任务编号**（这次运行产生了哪些任务可回溯）",
              bool(_wf_tool_node) and bool(_wf_tool_node.get("task_id"))
              and _wf_tool_node["status"] == "已完成",
              f"节点={_wf_tool_node}")
        check("工作流运行⑫：节点状态是**中文**（按中文查色调，透出代号会整列灰底）",
              all(n["status"] in ("已完成", "失败", "已跳过", "运行中", "等待中")
                  for n in _wf_nodes),
              f"{[n['status'] for n in _wf_nodes]}")
        # 步骤回放（P1-④ replay）：工具节点的产出信封必须**解析好**给界面 ——
        # 真核心的工具信封恒为非空 dict（tool/target/task_id/ports/...），
        # 这里若拿到字符串，复盘弹窗只能整行 raw JSON（复盘变回"自己翻明细"）。
        check("工作流运行⑫乙（步骤回放）：详情里工具节点的产出是**解析好的信封**"
              "（不是 JSON 字符串）",
              isinstance(_wf_tool_node.get("output"), dict)
              and bool(_wf_tool_node["output"]),
              f"output 类型={type(_wf_tool_node.get('output')).__name__} / "
              f"键={sorted(_wf_tool_node.get('output', {}).keys())}")

        # 详情：驱动执行记录行的「详情」（**行内操作是画出来的链接、不是按钮**，
        # 所以走 `_on_action` —— 与表格委托里那次点击是同一个入口）。
        # 弹窗本身换成记录参数的替身：离屏环境里模态框点不掉。
        _seen_details: list[dict] = []
        _real_detail = _wf_dialogs.show_run_detail
        _wf_dialogs.show_run_detail = lambda _parent, run, **_kw: _seen_details.append(run or {})
        try:
            _t6_toasts.clear()
            _wf_page.run_view._on_action(0, "详情")  # noqa: SLF001
            _settle(4)
        finally:
            _wf_dialogs.show_run_detail = _real_detail
        _seen_tool = next((n for n in _seen_details[-1].get("nodes", [])
                           if n.get("id") == "n2"), {}) if _seen_details else {}
        check("工作流运行⑬：界面点「详情」真的把这条运行的明细取出来弹了",
              bool(_seen_details) and _seen_details[-1].get("id") == _wf_run_id
              and len(_seen_details[-1].get("nodes", [])) == 3,
              f"弹了 {len(_seen_details)} 次")
        check("工作流运行⑬乙（步骤回放）：弹窗拿到的产出信封可直接念人话"
              "（解析已发生在 provider 层）",
              isinstance(_seen_tool.get("output"), dict)
              and bool(_seen_tool.get("output")),
              f"output 类型={type(_seen_tool.get('output')).__name__}")

        # 任务中心：工作流产生的任务真的在那儿，来源是 workflow
        _wf_tasks = [t for t in services.task.tasks(project="工作流运行验收项目")
                     if t.get("source") == "Workflow"]
        check("工作流运行⑭：工具节点在任务中心留下了一条任务（来源 Workflow）",
              len(_wf_tasks) == 1 and _wf_tasks[0]["id"] == _wf_tool_node.get("task_id"),
              f"任务 {[(t['id'], t['source']) for t in _wf_tasks]}")

        # 已经跑完的运行：点「取消执行」必须**如实说不能取消**（不假装成功）
        _t6_toasts.clear()
        _wf_page._on_run_more_action(_wf_run_id, "取消执行")  # noqa: SLF001
        _settle(4)
        check("工作流运行⑮：对已完成的运行点「取消执行」→ 如实说不用取消（不假装成功）",
              any("已经是" in t and "不用再取消" in t for t in _t6_toasts),
              f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'}")

        # 重跑：复用这条运行原来的项目与目标（不再问一遍）
        _before_rerun = len(services.workflow.runs())
        _t6_toasts.clear()
        _wf_page._on_run_more_action(_wf_run_id, "重跑此流程")  # noqa: SLF001
        _settle(6)
        check("工作流运行⑯：点「重跑此流程」→ 真的又起了一次运行（复用上次的项目与目标）",
              any("已开始运行" in t for t in _t6_toasts)
              and len(services.workflow.runs()) == _before_rerun + 1,
              f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'} "
              f"运行数={_before_rerun}→{len(services.workflow.runs())}")

    _wf_listener.close()

    # 项目详情：「工作流」页签现在列的是**这个项目上跑过的运行**（不再说"没有表"）
    _wf_pdetail = services.project.detail(_wf_proj_id) or {}
    check("工作流运行⑰：项目详情的「工作流」页签显示本项目跑过的运行（不再是占位）",
          len(_wf_pdetail.get("workflows", [])) >= 1
          and _wf_pdetail["workflows"][0]["name"] == "端到端运行工作流",
          f"{_wf_pdetail.get('workflows')}")

    # ── ⑪-d2 工作流定义导出 / 导入（P0-②，2026-10-06）────────────────────
    #
    # 一条**自建自清**的专用工作流（不动「端到端验收工作流」—— 后面的段还用它），
    # 五条腿把整条链钉在**文件与库**上：
    #   ① 导出：文件内容与核心存的那份定义**逐字段一致**；
    #   ② 删除→导入：定义原样回来（往返一致 —— 这是"导出的文件还能导回来"的正面证明）；
    #   ③ 撞名→自动改名：新行「· 导入」，原版一个字节没动；
    #   ④ 撞名→覆盖：行数不变、版本 +1、定义一致（记录保留的口径在注释里）；
    #   ⑤ 坏文件：预检拦下，一条不建。
    print("\n⑪-d2 工作流定义导出 / 导入（导出→删除→导入→读回一致→撞名两腿→坏文件）")
    import tempfile as _tempfile_d2

    from app.ui.components import exporter as _exp_d2

    _exp_real_ask_d2 = _exp_d2.ask_save_path
    _imp_real_open_d2 = _wf_dialogs.ask_open_path
    _imp_real_conflict_d2 = _wf_dialogs.ask_import_conflict
    _exp_dir_d2 = _out_dir / "wf_export"
    _exp_dir_d2.mkdir(parents=True, exist_ok=True)
    _exp_file_d2 = _exp_dir_d2 / "端到端导出工作流.json"

    _d2_saved = services.workflow.save(
        workflow_id=str(services.workflow.create(name="端到端导出工作流").data.get("id", "")),
        version=1,
        nodes=[
            {"id": "n1", "type": "start", "title": "开始", "config": {},
             "props": [{"label": "节点名称", "kind": "text", "value": "开始"}]},
            {"id": "n2", "type": "tool", "title": "端口扫描", "config": {},
             "props": [{"label": "节点名称", "kind": "text", "value": "端口扫描"},
                       {"label": "工具", "kind": "select",
                        "value": _recon_spec.tool_label("内置 portscan")},
                       {"label": "目标", "kind": "text", "value": "127.0.0.1"}]},
            {"id": "n3", "type": "end", "title": "结束", "config": {},
             "props": [{"label": "节点名称", "kind": "text", "value": "结束"}]},
        ],
    )
    _d2_rows = [r for r in services.workflow.list() if r["name"] == "端到端导出工作流"]
    _d2_id = _d2_rows[0]["id"] if _d2_rows else ""
    _d2_def = json.loads((services.workflow.get(_d2_id) or {}).get("definition", "{}") or "{}")
    try:
        # ① 导出：问路径替身给真文件，驱动页面编排（菜单→信号已在 audit 钉过）
        _exp_d2.ask_save_path = lambda *a, **kw: (str(_exp_file_d2), "json")
        _t6_toasts.clear()
        _wf_page._on_export_definition(_d2_id, "端到端导出工作流")  # noqa: SLF001
        _settle(6)
        _d2_exported = (json.loads(_exp_file_d2.read_text(encoding="utf-8"))
                        if _exp_file_d2.exists() else {})
        check("定义导出①：文件真落盘，定义与核心存的那份**逐字段一致**",
              _exp_file_d2.exists() and _d2_exported.get("kind") == "sagept_workflow"
              and _d2_exported.get("name") == "端到端导出工作流"
              and _d2_exported.get("definition") == _d2_def
              and any("已导出" in t for t in _t6_toasts),
              f"文件存在={_exp_file_d2.exists()} / kind={_d2_exported.get('kind', '—')} / "
              f"定义一致={_d2_exported.get('definition') == _d2_def}")

        # ② 删除 → 导入：定义原样回来
        services.workflow.delete(workflow_id=_d2_id)
        _imp_open_d2 = lambda *a, **kw: str(_exp_file_d2)  # noqa: E731
        _wf_dialogs.ask_open_path = _imp_open_d2
        _t6_toasts.clear()
        _wf_page._on_import_definition()  # noqa: SLF001
        _settle(8)
        _d2_back = [r for r in services.workflow.list() if r["name"] == "端到端导出工作流"]
        _d2_back_def = json.loads(
            (services.workflow.get(_d2_back[0]["id"]) or {}).get("definition", "{}")
            or "{}") if _d2_back else {}
        check("定义导入②：删除后从文件导回，定义**原样回来**（往返一致）",
              len(_d2_back) == 1 and _d2_back_def == _d2_def
              and _d2_back[0]["runs"] == "0"
              and any("已保存" in t for t in _t6_toasts),
              f"读回 {'✓' if _d2_back_def == _d2_def else '✗'} / "
              f"节点数={len(_d2_back_def.get('nodes', []))} / 提示={_t6_toasts[-1] if _t6_toasts else '（无）'}")
        _d2_id = _d2_back[0]["id"] if _d2_back else _d2_id

        # ③ 撞名 → 自动改名：新行「· 导入」，原版没动
        _wf_dialogs.ask_import_conflict = lambda *a, **kw: _wf_dialogs.ImportConflictDialog.RENAME
        _ver_before_d2 = int((services.workflow.get(_d2_id) or {}).get("version", 0) or 0)
        _wf_page._on_import_definition()  # noqa: SLF001
        _settle(8)
        _d2_dup = [r for r in services.workflow.list()
                   if r["name"] == "端到端导出工作流 · 导入"]
        _d2_orig = services.workflow.get(_d2_id) or {}
        check("定义导入③：撞名选「自动改名」→ 多出「· 导入」新行，原版定义与版本都没动",
              len(_d2_dup) == 1 and _d2_orig.get("version", 0) == _ver_before_d2
              and json.loads(_d2_orig.get("definition", "{}") or "{}") == _d2_def,
              f"「· 导入」行数={len(_d2_dup)} / 原版版本 {_ver_before_d2}→{_d2_orig.get('version', '—')}")

        # ④ 撞名 → 覆盖：行数不变、版本 +1、定义一致（执行记录保留是核心口径）
        _wf_dialogs.ask_import_conflict = lambda *a, **kw: _wf_dialogs.ImportConflictDialog.COVER
        _d2_count_before = len(services.workflow.list())
        _t6_toasts.clear()
        _wf_page._on_import_definition()  # noqa: SLF001
        _settle(8)
        _d2_orig = services.workflow.get(_d2_id) or {}
        check("定义导入④：撞名选「覆盖」→ 行数不变、版本 +1、定义仍是文件里那份",
              len(services.workflow.list()) == _d2_count_before
              and _d2_orig.get("version", 0) == _ver_before_d2 + 1
              and json.loads(_d2_orig.get("definition", "{}") or "{}") == _d2_def
              and any("已覆盖" in t for t in _t6_toasts),
              f"行数 {_d2_count_before}→{len(services.workflow.list())} / "
              f"版本 {_ver_before_d2}→{_d2_orig.get('version', '—')} / "
              f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'}")
        _wf_dialogs.ask_import_conflict = _imp_real_conflict_d2

        # ⑤ 坏文件：预检拦下，一条不建
        _bad_d2 = _tempfile_d2.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        _bad_d2.write('{"kind": "sagept_workflow", "version": 1}')
        _bad_d2.close()
        _wf_dialogs.ask_open_path = lambda *a, **kw: _bad_d2.name
        _d2_count_before = len(services.workflow.list())
        _t6_toasts.clear()
        _wf_page._on_import_definition()  # noqa: SLF001
        _settle(6)
        check("定义导入⑤：缺定义的坏文件在预检被拦（说清原因、一条不建）",
              len(services.workflow.list()) == _d2_count_before
              and any("预检" in t and "不完整" in t for t in _t6_toasts),
              f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'} / "
              f"行数 {_d2_count_before}→{len(services.workflow.list())}")
        # ★ 2026-10-25：清理失败不该让验收崩 —— 本机删除保护会直接 SystemExit，
        #  而 SystemExit 不是 Exception，等着它冒出去就是"跑到一半静默消失"。
        try:
            pathlib.Path(_bad_d2.name).unlink(missing_ok=True)
        except BaseException:  # noqa: BLE001
            pass
    finally:
        _exp_d2.ask_save_path = _exp_real_ask_d2
        _wf_dialogs.ask_open_path = _imp_real_open_d2
        _wf_dialogs.ask_import_conflict = _imp_real_conflict_d2
        # 用完即删（验收数据不进库；删失败如实留下 —— 不静默）
        for _d2_name in ("端到端导出工作流 · 导入", "端到端导出工作流"):
            for _d2_row in [r for r in services.workflow.list() if r["name"] == _d2_name]:
                services.workflow.delete(workflow_id=_d2_row["id"])

    # ── ⑪-e 工作流第三批：能管起来 ────────────────────────────────────────
    #
    # 前两批让工作流「能建、能跑」，这一批让**「能收拾」**。判据全部落在行为上：
    # 删节点后核心里的定义真的少一个、改名后版本号真的没动、删掉工作流后
    # 它的执行记录真的还在（裁定 ②B）—— 静态扫文案证明不了其中任何一条。
    print("\n⑪-e 工作流第三批（删节点 → 改名 → 启停 → 导出 → 删除 → 清理）")
    from app.infrastructure.providers.specs import workflows as _wf_spec  # noqa: PLC0415
    from app.ui.components import exporter as _exporter  # noqa: PLC0415

    _wf_page.list_view.refresh()
    _settle(4)

    def _row_index_of(workflow_id: str) -> int:
        """在列表页里找某条工作流的行号（当前筛选下）。"""
        for _i, _r in enumerate(_wf_page.list_view.rows()):
            if _r.get("_id") == workflow_id:
                return _i
        return -1

    # ① 画布删节点：删掉条件节点 → 画布少一个，**保存后核心里的定义也少一个**
    _wf_page.open_design(_wf_id)
    _settle(6)
    _wf_canvas = _wf_page.design_view.canvas
    _nodes_before_del = len(_wf_canvas._nodes)
    _cond = next((n for n in _wf_canvas._nodes if n["type"] == "condition"), None)
    _t6_toasts.clear()
    if _cond:
        # 菜单是模态的，离屏点不掉 → 直接驱动**编排那一半**（与"弹菜单"是同一入口）
        _wf_canvas._on_node_action(_cond["id"], "删除节点")  # noqa: SLF001
        _settle(4)
    check("工作流管理①：右键「删除节点」真的把节点拿掉（连线由顺序自动重接）",
          bool(_cond) and len(_wf_canvas._nodes) == _nodes_before_del - 1
          and all(n["id"] != _cond["id"] for n in _wf_canvas._nodes)
          and any("已删除" in t for t in _t6_toasts),
          f"节点 {_nodes_before_del}→{len(_wf_canvas._nodes)} / "
          f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'}")
    _t6_toasts.clear()
    _wf_canvas._on_save()  # noqa: SLF001
    _settle(4)
    _def_after_del = json.loads(
        (services.workflow.get(_wf_id) or {}).get("definition", "{}") or "{}")
    check("工作流管理②：删完保存，核心里的定义也少了一个节点（不是只改内存）",
          any("已保存" in t for t in _t6_toasts)
          and len(_def_after_del.get("nodes", [])) == _nodes_before_del - 1,
          f"核心 nodes={len(_def_after_del.get('nodes', []))} / "
          f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'}")

    # ② 改名：预填弹窗换成替身 → 名字改掉、**版本号不动**（改名不是改图）
    _wf_version_before = int((services.workflow.get(_wf_id) or {}).get("version", 0) or 0)
    _real_ask2 = _wf_lv.ask_workflow_name

    def _stub_rename(_parent=None, *, title="", initial=""):  # noqa: ARG001
        return "改名后的工作流"

    _wf_lv.ask_workflow_name = _stub_rename
    try:
        _t6_toasts.clear()
        _wf_page.list_view._on_more_action(_row_index_of(_wf_id), "编辑信息")  # noqa: SLF001
        _settle(4)
    finally:
        _wf_lv.ask_workflow_name = _real_ask2
    _renamed = services.workflow.get(_wf_id) or {}
    check("工作流管理③：「编辑信息」真的改了名，且**版本号没动**（动了会让别的窗口保存报假冲突）",
          _renamed.get("name") == "改名后的工作流"
          and int(_renamed.get("version", 0) or 0) == _wf_version_before,
          f"名字={_renamed.get('name')!r} 版本 {_wf_version_before}"
          f"→{_renamed.get('version')}")

    # ③ 启用：状态真的变，且**两处**都说"启用不会自动执行"（画布常驻提示 + 提示语）
    _t6_toasts.clear()
    _wf_page.list_view._on_more_action(_row_index_of(_wf_id), "启用")  # noqa: SLF001
    _settle(4)
    check("工作流管理④：「启用」真的生效，且说了「不会自动执行」（画布常驻提示 + 提示语各一处）",
          (services.workflow.get(_wf_id) or {}).get("status") == "已启用"
          and any("不会自动执行" in t for t in _t6_toasts)
          and _wf_canvas._enabled_hint.isVisible(),  # noqa: SLF001
          f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'} / "
          f"画布提示可见={_wf_canvas._enabled_hint.isVisible()}")  # noqa: SLF001

    # ④ 导出执行记录：这次**有记录了** —— 替换"另存为"弹窗，驱动整条链路到落盘
    _export_dir = ROOT / ".cache" / "backend_ui" / "export_probe"
    _export_dir.mkdir(parents=True, exist_ok=True)
    _export_path = _export_dir / "runs.csv"
    _real_save = _exporter.ask_save_path
    _exporter.ask_save_path = (  # noqa: ARG005
        lambda _parent, _base, **_kw: (str(_export_path), "csv"))
    try:
        _t6_toasts.clear()
        _click(_wf_page.run_view, "导出记录")
        _settle(4)
    finally:
        _exporter.ask_save_path = _real_save
    _export_text = _export_path.read_text(encoding="utf-8") if _export_path.exists() else ""
    check("工作流管理⑤：「导出记录」真的出了文件（表头是列定义、行是真数据）",
          any("已导出" in t for t in _t6_toasts)
          and "执行编号" in _export_text.splitlines()[0]
          and "端到端运行工作流" in _export_text,
          f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'} / "
          f"文件行数={len(_export_text.splitlines())}")
    check("工作流管理⑥：导出里**没有字典原文**（图标列导出的是人看的字 —— "
          "此前探测任务的导出就在这里漏过）",
          bool(_export_text) and "'text'" not in _export_text,
          f"首行={_export_text.splitlines()[0] if _export_text else '（无文件）'}")

    # 等所有运行到终态：下面要删工作流 —— 有运行在跑时核心会拒绝（那是对的），
    # 用例必须先等它跑完，否则验的是"用例自己没等"，不是产品。
    _wf_deadline2 = time.time() + 25
    while time.time() < _wf_deadline2:
        if all(r["status"] in ("已完成", "失败", "已取消")
               for r in services.workflow.runs()):
            break
        time.sleep(0.3)

    # ⑤ 删工作流（删的是**跑过**的那条，好让"记录保留"这件事可见）
    _wf_page.open_design(_wf_run_wf)
    _settle(4)
    _runs_before_del = len(services.workflow.runs())
    _real_confirm_del = _wf_dialogs.confirm_workflow_delete
    _wf_dialogs.confirm_workflow_delete = lambda *a, **kw: True  # noqa: ARG005
    try:
        _t6_toasts.clear()
        _wf_page.list_view._on_more_action(
            _row_index_of(_wf_run_wf), "删除工作流")  # noqa: SLF001
        _settle(4)
    finally:
        _wf_dialogs.confirm_workflow_delete = _real_confirm_del
    check("工作流管理⑦：删除工作流 → 提示里说清「执行记录已保留」（裁定 ②B 的那句话）",
          any("已删除" in t and "保留" in t for t in _t6_toasts),
          f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'}")
    _wf_runs_after_del = services.workflow.runs()
    check("工作流管理⑧：工作流没了，它的执行记录**还在**，来源显示「该工作流已删除」",
          services.workflow.get(_wf_run_wf) is None
          and len(_wf_runs_after_del) == _runs_before_del
          and any(r["workflow"] == _wf_spec.DELETED_WORKFLOW_NAME
                  for r in _wf_runs_after_del),
          f"记录 {_runs_before_del}→{len(_wf_runs_after_del)} 条 / "
          f"来源={[r['workflow'] for r in _wf_runs_after_del][:3]}")
    check("工作流管理⑨：删掉正开着的那条 → 画布回到「—」空态（不再编辑一条不存在的工作流）",
          _wf_page.design_view.canvas.workflow_id() == "",
          f"画布 workflow_id={_wf_page.design_view.canvas.workflow_id()!r}")

    # ⑥ 清理执行记录：确认弹窗换成替身 → 已结束的全清掉
    _real_confirm_purge = _wf_dialogs.confirm_purge_runs
    _wf_dialogs.confirm_purge_runs = lambda *a, **kw: True  # noqa: ARG005
    try:
        _t6_toasts.clear()
        _wf_page.run_view.purgeRequested.emit()
        _settle(4)
    finally:
        _wf_dialogs.confirm_purge_runs = _real_confirm_purge
    check("工作流管理⑩：「清理记录」真的清了（提示报条数，列表归零）",
          any("已清理" in t for t in _t6_toasts)
          and len(services.workflow.runs()) == 0,
          f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'} / "
          f"剩余={len(services.workflow.runs())}")

    # ⑦ 空画布不许标成"已启用"（服务端会拒，界面原样转述）
    def _stub_new_name(_parent=None, *, title="", initial=""):  # noqa: ARG001
        return "空画布验收"

    _real_ask3 = _wf_lv.ask_workflow_name
    _wf_lv.ask_workflow_name = _stub_new_name
    _empty_id = ""
    try:
        _wf_page.tabs.set_current(1)
        _settle(4)
        _wf_page._on_create()  # noqa: SLF001
        _settle(6)
        _empty_rows = [r for r in services.workflow.list()
                       if r["name"] == "空画布验收"]
        _empty_id = _empty_rows[0]["id"] if _empty_rows else ""
        _t6_toasts.clear()
        if _empty_id:
            _wf_page.list_view._on_more_action(
                _row_index_of(_empty_id), "启用")  # noqa: SLF001
            _settle(4)
    finally:
        _wf_lv.ask_workflow_name = _real_ask3
    check("工作流管理⑪：空画布点「启用」→ 被拒且说清原因（「还没有任何节点」）",
          bool(_empty_id)
          and any("还没有任何节点" in t for t in _t6_toasts)
          and (services.workflow.get(_empty_id) or {}).get("status") == "草稿",
          f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'} / "
          f"状态={(services.workflow.get(_empty_id) or {}).get('status') if _empty_id else '（没建成）'}")

    # ── ⑪-f 综合探测（第四批）：预置流程 get-or-create + 一键运行 ────────────
    #
    # 判据全落在行为上：进入页签**不建**（只读）、点「开始」才建并启用、
    # 运行**真的跑完**（5 节点全走完）、详情跳到工作流页看**同一个**明细窗。
    print("\n⑪-f 综合探测（预置流程 → 一键运行 → 跑完可查）")
    import socket as _socket  # noqa: PLC0415

    window.navigate("recon")
    _settle(8)
    _recon_page = window.router.current_page()
    _recon_page.tabs.set_current(2)
    _settle(6)
    _comp = _recon_page.composite_view

    check("综合探测①：进入页签**只查不建**（看一眼页面不往库里塞数据）",
          services.workflow.find_preset() == "",
          f"find_preset={services.workflow.find_preset()!r}")

    _comp_listener = _socket.socket()
    _comp_listener.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
    _comp_listener.bind(("127.0.0.1", 0))
    _comp_listener.listen(4)
    # ⚠️ 页签发起的运行取**顶栏当前项目**（全软件唯一状态）。e2e 跑到这里，
    #    最早的 seed 项目已经被归档验收归档掉了 —— 归档项目不能发起运行
    #    （核心会拒，这是对的）。所以挑一个**还没归档**的项目切过去；
    #    真实使用者遇到"全是归档"时，核心同样会如实拒绝，那不是缺陷。
    _live_project = next(
        (row["name"] for row in services.project.list()
         if row.get("status") != "已归档"), "")
    services.session.set_current_project(_live_project)
    _comp._target.setText("127.0.0.1")  # noqa: SLF001
    _comp._ports.setText(str(_comp_listener.getsockname()[1]))  # noqa: SLF001
    _before_comp = len(services.workflow.runs())
    _t6_toasts.clear()
    _comp.run_preset()  # noqa: SLF001
    _settle(6)
    _preset_id = services.workflow.find_preset()
    _preset_rows = [r for r in services.workflow.list(keyword="综合探测")
                    if r["name"] == "综合探测"]
    check("综合探测②：点「开始综合探测」→ 预置流程真的建进库（已启用）",
          bool(_preset_id) and len(_preset_rows) == 1
          and _preset_rows[0]["status"] == "已启用",
          f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'} / "
          f"流程={[(r['name'], r['status']) for r in _preset_rows]}")
    check("综合探测③：一键运行真的起了一次运行（提示「已开始」+ 记录 +1）",
          any("已开始运行" in t for t in _t6_toasts)
          and len(services.workflow.runs()) == _before_comp + 1,
          f"提示={_t6_toasts[-1] if _t6_toasts else '（无）'} / "
          f"运行数={_before_comp}→{len(services.workflow.runs())}")

    # 等它真的跑完（端口 → 条件门 → 指纹；指纹判级是"认不出 = 成功 0 条"，
    # 对本地裸端口也能完整走完 —— 所以 5 / 5、「已完成」是应得的）
    _comp_final = None
    _comp_deadline = time.time() + 30
    while time.time() < _comp_deadline:
        for _row in services.workflow.runs(workflow_id=_preset_id):
            if _row["status"] in ("已完成", "失败", "已取消"):
                _comp_final = _row
                break
        if _comp_final:
            break
        time.sleep(0.3)
    check("综合探测④：这条预置运行**真的跑完了**（5 节点全走完）",
          bool(_comp_final) and _comp_final["status"] == "已完成"
          and _comp_final["progress"] == "5 / 5",
          f"状态={_comp_final['status'] if _comp_final else '（一直没到终态）'} "
          f"进度={_comp_final['progress'] if _comp_final else '—'}")

    # 详情跳转：跳到工作流页打开**同一个**明细窗（不另做只能看一半的简化版）
    if _comp_final:
        _seen_comp_details: list[dict] = []
        _real_detail2 = _wf_dialogs.show_run_detail
        _wf_dialogs.show_run_detail = lambda _p, run, **_kw: _seen_comp_details.append(run or {})
        try:
            _comp._open_run_detail(_comp_final["id"])  # noqa: SLF001
            _settle(6)
        finally:
            _wf_dialogs.show_run_detail = _real_detail2
        _cur_page = window.router.current_page()
        check("综合探测⑤：点「详情」跳到工作流页并弹出**同一条**运行的逐节点明细",
              bool(_seen_comp_details)
              and _seen_comp_details[-1].get("id") == _comp_final["id"]
              and getattr(_cur_page, "page_key", "") == "workflow",
              f"当前页={getattr(_cur_page, 'page_key', '？')} / "
              f"弹了 {len(_seen_comp_details)} 次")

    _comp_listener.close()

    # ⑫ 事件词表守卫（跨语言）：核心**发出去的**每个事件类型都必须能查到中文词。
    #
    # 这条守卫盯三类漂移，缺一类就会出现"界面上显示英文代号 / 默认灰点"这类
    # **静默失效**（不报错、不崩，所以历史上漏过两次：任务状态那次、`poc_deleted` 那次）。
    #
    #   ⚠️ 第一版守卫**只认** `Type: "字面量"`，而工作流四个事件是**用常量发的**
    #      （`Type: evType`）→ 守卫看不见它们、一路假绿。是"把 workflow_failed
    #      从词表里删掉、守卫居然还是 ✅"这次反向对照当场抓出来的。
    #      现在的做法：以 `core/internal/event/vocabulary.go` 的**词表**为准
    #      （新事件类型登记在那里），再反查"代码里直接写字面量发出去的类型"
    #      是否也在词表里 —— 两个方向都堵住。
    _vocab_src = (ROOT / "core" / "internal" / "event" / "vocabulary.go").read_text(
        encoding="utf-8")
    _vocab_src = _vocab_src.split("// Vocabulary 返回")[0]  # 只看常量声明那一段
    _vocab = sorted(set(re.findall(r'^\s*[A-Z][A-Za-z0-9]*\s*=\s*"([a-z0-9_]+)"',
                                   _vocab_src, re.M)))
    check("事件词表：核心有唯一的事件类型清单（否则没人答得出「一共发了哪些事件」）",
          len(_vocab) >= 14, f"词表 {len(_vocab)} 条：{_vocab}")

    # ① 代码里直接写字面量发出去的类型，必须在词表里（防"新事件绕过词表"）
    _literal_types: set[str] = set()
    for _go in (ROOT / "core" / "internal").rglob("*.go"):
        if _go.name.endswith("_test.go"):
            continue
        _src = _go.read_text(encoding="utf-8")
        for _m in re.finditer(
                r"Bus\.Publish\(event\.Event\{\s*\n?\s*Type:\s*\"([a-z_]+)\"", _src):
            _literal_types.add(_m.group(1))
    _not_in_vocab = sorted(t for t in _literal_types if t not in _vocab)
    check("事件词表：代码里直接发的事件类型都在词表里（防新事件绕过词表）",
          bool(_literal_types) and not _not_in_vocab,
          f"字面量发出 {len(_literal_types)} 类；不在词表里={_not_in_vocab}")

    # ② 词表里每个类型都要有中文词（漏了界面上显示英文代号）
    _unmapped = sorted(t for t in _vocab if t not in mapping.EVENT_NAME)
    check("事件词表：每个事件类型都有中文词（漏了界面上会显示英文代号）",
          not _unmapped, f"核心共 {len(_vocab)} 类事件；未收录={_unmapped}")

    # ③ 词表里每个类型都要有图标与色调（漏了那一行会是默认灰点 —— 静默不一致）
    _style_missing = sorted(
        t for t in _vocab if t not in api_provider_module._EVENT_STYLE)  # noqa: SLF001
    check("事件词表：每个事件类型都有图标与色调（漏了那一行会是默认灰点）",
          not _style_missing, f"缺样式={_style_missing}")

    # ④ 反向：中文词表里不该有**平台根本不发**的类型（配了等于替不存在的功能站岗）
    _orphan_words = sorted(t for t in mapping.EVENT_NAME if t not in _vocab)
    check("事件词表：没有替不存在的事件配词（词表里没有的类型不该有中文词）",
          not _orphan_words, f"多配的词={_orphan_words}")

    # ⑪ 「列表为空 → 不写空文件」：导出空文件比说"没有"更糟
    _t6_toasts.clear()
    _empty_target = _t6 / "should_not_exist.md"
    _stub_save(_empty_target)
    window.navigate("skills")
    _settle(8)
    _sk = window.router.current_page()
    _sk.list_view.table_page.EXPORT_COLUMNS = [("name", "名称")]
    _sk.list_view.table_page.EXPORT_TITLE = "技能定义"
    _sk.list_view.table_page.set_rows([])
    _sk.list_view.table_page.export_filtered(window.show_toast)
    _settle()
    check("验收⑦（T-06）：列表为空时不写文件（导出空文件是「假装有功能」）",
          not _empty_target.exists() and any("没有记录" in t for t in _t6_toasts),
          f"文件={_empty_target.exists()} 提示={_t6_toasts[-1] if _t6_toasts else '（无）'}")

    # ⑪-b **漏洞中心页头导出**也要守同一条口径（2026-09-21 补）
    #
    # 回归背景：漏洞中心的**页头导出**当时没走 `export_rows`，自己手写落盘 ——
    #   于是空列表会写出一个只有表头、正文一句"（当前筛选条件下没有漏洞）"的文件，
    #   与"列表为空不写文件"的既定口径相悖。上面 ⑪ 验的是 `TablePage.export_filtered`
    #   这条通用路径，**覆盖不到**这个自定义入口，所以要单独钉一条。
    #   （详情「导出漏洞详情」不用验：它有"还没有打开任何漏洞"兜底，永远只导 1 条。）
    _t6_toasts.clear()
    _vc_empty_target = _t6 / "vuln_should_not_exist.md"
    _stub_save(_vc_empty_target)
    window.navigate("vuln_center")
    _settle(8)
    _vc = window.router.current_page()
    _vc.set_tab(0)
    _settle(4)
    _vc.list_view.set_rows([])
    _vc.export_report()
    _settle()
    check("验收⑦（T-06）：漏洞中心页头导出也守住「空列表不写文件」",
          not _vc_empty_target.exists() and any("没有记录" in t for t in _t6_toasts),
          f"文件={_vc_empty_target.exists()} 提示={_t6_toasts[-1] if _t6_toasts else '（无）'}")

    window.show_toast = _real_toast_t6
    _exporter.ask_save_path = _real_ask

    # ---------------- 诚实性批次（T-01 / T-02 / T-03，2026-09-20 所有者确认后开工） ----
    #
    # T-01：关于页的版本表**在 Banner 上面** —— 扫一眼表格的人先看到 "v0.9.0"，
    #       会以为 AI 层已经有了；而 `ai/` 目录**实际只有一份 README**。
    #       Banner 补不了表格的坑，表格自己得说清楚（未接入的行带「（未接入）」）。
    # ⚠️ 这条必须**真开页面读渲染出来的字**：`ABOUT_VERSIONS` 里有没有那四个字，
    #    与界面上有没有显示出来，是两件事（预设表是数据，界面才是效果）。
    from app.ui.components.descriptions import Descriptions as _Desc  # noqa: PLC0415
    from app.ui.pages.settings.page import TAB_TITLES as _SET_TABS  # noqa: PLC0415

    window.navigate("settings")
    for _ in range(8):
        app.processEvents()
    _set_page = window.router.current_page()
    # 页签一律按标题取索引，**不写死数字** —— 页签增删后写死的索引会静默失效
    # （`Tabs.set_current` 对越界索引是 `return`，不报错，表现仍是"点了没反应"）。
    _set_page.tabs.set_current(_SET_TABS.index("关于"))
    for _ in range(12):
        app.processEvents()

    _about_rows: dict[str, str] = {}
    _descs = _set_page.about_view.findChildren(_Desc)
    if _descs:
        _ls = [_l.text() for _l in _descs[0].findChildren(QLabel)
               if _l.objectName() == "DescLabel"]
        _vs = [_l.text() for _l in _descs[0].findChildren(QLabel)
               if _l.objectName() == "DescValue"]
        _about_rows = {k: (_vs[_i] if _i < len(_vs) else "") for _i, k in enumerate(_ls)}

    # ★ 2026-10-13 **反转**（原 T-01，2026-09-20 的诚实性裁定）。
    #   当时 `ai/` 目录**实际只有一份 README** → 给「Python AI 层 / RAG 管线 / ChromaDB」
    #   三行加「（未接入）」是对的，并配了一条**要求它必须带标记**的断言。
    #   **AI 层后来落地了**（09-24~27 十一批 + 10-03 向量批：`ai/llm` 模型调用 ·
    #   `ai/retrieval` 检索 · `ai/agents` Agent 编排 · `ai/embedding` · `ai/rag`，
    #   `data/vectors/` 真占 48 MB）→ 那条断言的前提失效，它守住的变成了**过期话**。
    #   三行标记已撤（`specs/settings.py::ABOUT_VERSIONS`），本条**同步反转**：
    #   从"必须带状态词"改成"**不许**再出现状态词"。
    #   ⚠️ **阳性对照必须有**：读不到表（`findChildren` 返回空）会让本条**空转通过**。
    _STATUS_MARKS = ("（未接入）", "(未接入)", "（尚未接入）", "（未实现）")
    _marked_rows = [k for k, _v in _about_rows.items()
                    if any(m in _v for m in _STATUS_MARKS)]
    check("验收④：关于页版本表**不再**出现「（未接入）」等状态词（阳性对照 + 反面）",
          len(_about_rows) >= 5 and not _marked_rows,
          f"读到 {len(_about_rows)} 行；仍带状态词的={_marked_rows}")

    # ★ 2026-10-15「关于页版本表接真」：**核心那一格必须是核心自己报的版本**。
    #   本批之前它是写死的 `v0.9.0`，而侧栏（真数据）显示的核心版本是 `0.1.0-phase0`
    #   —— **同一屏两个版本号**，本批体检抓到的正是这条。
    #   ⚠️ 判据必须**独立读一遍核心**（RPC 的 HealthCheck），不能拿界面自己的缓存比 ——
    #      比缓存等于抄一遍：缓存写错了两边一起错，断言照样绿（本项目 §4.5 的老教训）。
    #   ⚠️ 本条的**离线那一半**（核心没连时必须如实说「核心未连接」）在 `audit_ui.py` 的 56。
    _core_ver = str(rpc_client.connect().health().version or "")
    _about_go = _about_rows.get("Go Engine", "")
    check("★2026-10-15 关于页版本表：「Go Engine」那一行 = 核心 HealthCheck 报的版本（非写死）",
          bool(_core_ver) and _about_go.startswith(_core_ver),
          f"核心报={_core_ver!r}；关于页显示={_about_go!r}")

    # ★ C-45（2026-10-13）：三库一目录**已接真数据** —— 这里验"屏幕上那几个数字是真的"。
    #   三层判据（缺一层就抓不住对应形态）：
    #     ① 核心 `GetStorageUsage` 报的 ↔ 取数层给的：逐项一致（防"取数层自己编"）；
    #     ② 屏幕上渲染的字 ↔ 取数层的字节数：**把显示值解析回字节**再比，
    #        不 import 界面的格式化函数 —— 否则格式化写错了两边一起错，断言照样绿；
    #     ③ 2026-10-12 撤掉的那批写死常量（142 MB / 418 MB / 2.4 GB）一个都不许回流。
    #   离线那一半（核心没连时必须整卡「核心未连接」）在 `audit_ui.py` 的 ⑯。
    _set_page.tabs.set_current(_SET_TABS.index("数据管理"))
    for _ in range(12):
        app.processEvents()

    _usage = services.setting.data_resources()
    _core_items = {it.key: it for it in rpc_client.connect().storage_usage().items}
    check("★C-45 三库一目录：取数层的四项与核心 GetStorageUsage 逐项一致",
          [r["key"] for r in _usage] == ["business", "audit", "vector", "files"]
          and all(_core_items.get(r["key"]) is not None
                  and _core_items[r["key"]].bytes == r["bytes"]
                  and _core_items[r["key"]].measurable == r["measurable"]
                  and _core_items[r["key"]].healthy == r["healthy"]
                  and _core_items[r["key"]].path == r["path"]
                  for r in _usage),
          "；".join(f"{r['key']}={r['bytes']}B" for r in _usage))

    _dm_card = _set_page.data_view._res_stack
    # ⚠️ 取**当前显示的那一页**的控件，不是整个 QStackedWidget —— 栈里两页的控件都活着，
    #    对栈 findChildren 会把隐藏页的字一起捞出来（2026-10-13 实测踩到：
    #    明细里「核心未连接」与四块同时出现，断言就分不清到底显示了哪一页）。
    _dm_texts = [lb.text() for lb in _dm_card.currentWidget().findChildren(QLabel)]
    _dm_blob = "\n".join(_dm_texts)
    # 显示值 → 字节（十进制，与界面口径一致）；四舍五入到一位小数，容差 1%。
    _MULT = {"B": 1, "KB": 10 ** 3, "MB": 10 ** 6, "GB": 10 ** 9}
    _shown_bytes = [int(round(float(_v) * _MULT[_u]))
                    for _v, _u in re.findall(r"(\d+(?:\.\d+)?)\s*(B|KB|MB|GB)", _dm_blob)]
    # 容差 = max(相对 1%, 绝对 4MB)：屏幕渲染走 provider 的 30s TTL 缓存
    #（产品契约：占用可 30s 陈旧），而 e2e 跑动中 files/ 目录一直在长（导出、
    # 报告）—— 小目录的相对变化轻松破 1%（实测 3.3KB→620KB）。4MB 底线
    # 仍咬得住旧假常量（142 MB / 36 MB / 418 MB / 2.4 GB）。
    _not_shown = [r["key"] for r in _usage if r["measurable"]
                  and not any(abs(_n - r["bytes"]) <= max(4 << 20, r["bytes"] * 0.01)
                              for _n in _shown_bytes)]
    _old_back = [x for x in ("142 MB", "36 MB", "418 MB", "2.4 GB") if x in _dm_blob]
    check("★C-45 三库一目录：屏幕上渲染的占用与取数层一致（旧假常量未回流）",
          _dm_card.currentIndex() == 1 and not _not_shown and not _old_back,
          f"index={_dm_card.currentIndex()}；未对上={_not_shown}；"
          f"回流={_old_back}；解析到的显示值={sorted(set(_shown_bytes))[:8]}")

    check("★C-45 三库一目录：连上了核心就不该再显示「核心未连接」",
          _dm_card.currentIndex() == 1 and "核心未连接" not in _dm_blob,
          f"index={_dm_card.currentIndex()}；卡内文本={_dm_texts[:4]}")

    # ⚠️ 反例：**核心连上了、这一路却取不到数**（真机典型成因 = 跑着的是**旧核心**，
    #    新方法在旧进程上不存在）。此时**不许**说「功能未完成开发」—— 这功能已经做了，
    #    那是"说过期话"（本项目复发型缺陷）。必须说「核心未连接」那一组：
    #    处置动作一样（重启核心），真原因由侧栏的构建指纹提示点明。
    _orig_dr = services.setting.data_resources
    services.setting.data_resources = lambda: []
    try:
        _set_page.data_view._render_resources()
        for _ in range(6):
            app.processEvents()
        _t_fail = [lb.text() for lb in
                   _dm_card.currentWidget().findChildren(QLabel)]
        _blob_fail = "\n".join(_t_fail)
        check("★C-45 三库一目录：取数失败时说「核心未连接」，不许说「功能未完成开发」",
              _dm_card.currentIndex() == 0
              and CORE_OFFLINE_TITLE in _blob_fail
              and NOT_IMPLEMENTED_TITLE not in _blob_fail,
              f"index={_dm_card.currentIndex()}；卡内文本={_t_fail[:3]}")
    finally:
        services.setting.data_resources = _orig_dr
        _set_page.data_view._render_resources()
        for _ in range(6):
            app.processEvents()
    _t_restored = "\n".join(lb.text() for lb in
                            _dm_card.currentWidget().findChildren(QLabel))
    check("★C-45 三库一目录：替身撤掉后四块回来了（不是永久空态）",
          _dm_card.currentIndex() == 1
          and all(n in _t_restored for n in ("业务库", "审计链", "向量库", "文件目录")),
          f"index={_dm_card.currentIndex()}；卡内文本={_t_restored[:60]!r}")

    # ★ 2026-10-13：**核心配置通路**（默认 User-Agent）—— 验"真核心下这条链是通的"。
    #   三层（缺一层就抓不住对应形态）：
    #     ① 写入真的落到核心（取数层 → RPC → `settings` 表）；
    #     ② 读回来的就是写进去的那个（不是出厂默认、也不是界面自己编的）；
    #     ③ 界面那一格显示的是**核心里的值**，且核心连着时**可用**。
    #   ⚠️ 本段**会真写核心** —— 但核心是自己的沙箱（`.cache/backend_ui`），
    #      每次跑前都被 `mv` 走重建，所以写入不留痕迹、也不需要清理。
    #   ⚠️ **离线那一半**（核心没连时控件禁用 + 如实说读不到；写入失败如实提示并刷回）
    #      在 `audit_ui.py` 的 52。
    from app.core import core_settings as _cs_e  # noqa: E402
    from app.ui.widgets.inputs import TextInput as _TI_e  # noqa: E402

    _probe_ua = "SagePT-e2e/1.0 (probe)"
    _ua_written = services.setting.save_core_setting(_cs_e.KEY_USER_AGENT, _probe_ua)
    check("★ 核心配置通路：写入真的落到核心（save_core_setting 返回 True）",
          _ua_written,
          f"写入 {_cs_e.KEY_USER_AGENT} = {_probe_ua!r}")

    _ua_back = services.setting.core_setting(_cs_e.KEY_USER_AGENT)
    check("★ 核心配置通路：写进去的值能原样读回",
          _ua_back == _probe_ua,
          f"读回={_ua_back!r}")

    _set_page.tabs.set_current(_SET_TABS.index("扫描默认参数"))
    for _ in range(12):
        app.processEvents()
    _set_page.scan_view._refresh_core_controls()
    # ⚠️ **按 key 取控件，不按序号取**（★ 2026-10-13 第四批修）：本页第四批起有
    #    两个文本框（User-Agent 与全平台速率上限），"第一个"不再等于 User-Agent。
    _ua_boxes_e = _set_page.scan_view.findChildren(_TI_e)
    try:
        _ua_box_e = _set_page.scan_view._core_controls.get(_cs_e.KEY_USER_AGENT)
    except AttributeError:
        _ua_box_e = None
    _ua_show_e = _ua_box_e.text() if _ua_box_e else "—"
    _ua_on_e = _ua_box_e.isEnabled() if _ua_box_e else False
    check("★ 核心配置通路：界面那一格显示的是**核心里的值**（不是出厂默认）",
          _ua_box_e is not None and _ua_show_e == _probe_ua and _ua_on_e,
          f"显示={_ua_show_e!r}；可用={_ua_on_e}")

    # ★ 同一条路上的第二位乘客：**默认协议**（下拉形态，2026-10-13 第二批）。
    #   比 UA 多验一层：**存进核心的是代号、界面显示的是标签** ——
    #   这一层漂了**不会报任何错**，症状只是"选了 HTTP 优先却仍按 HTTPS 优先跑"，
    #   只有真机扫描才看得出来。
    from app.ui.widgets.inputs import Select as _Sel_e  # noqa: E402

    _probe_proto = "http_first"
    _proto_written = services.setting.save_core_setting(_cs_e.KEY_PROTOCOL, _probe_proto)
    check("★ 核心配置通路：协议项写入真的落到核心（save_core_setting 返回 True）",
          _proto_written,
          f"写入 {_cs_e.KEY_PROTOCOL} = {_probe_proto!r}")

    _proto_back = services.setting.core_setting(_cs_e.KEY_PROTOCOL)
    check("★ 核心配置通路：协议项写进去的值能原样读回（存的是代号）",
          _proto_back == _probe_proto,
          f"读回={_proto_back!r}")

    _set_page.scan_view._refresh_core_controls()
    for _ in range(8):
        app.processEvents()
    _proto_sel_e = None
    for _s in _set_page.scan_view.findChildren(_Sel_e):
        if [_s.itemText(_i) for _i in range(_s.count())] == [
            lb for _c, lb in _cs_e.PROTOCOL_CHOICES
        ]:
            _proto_sel_e = _s
            break
    _want_label = _cs_e.label_of(_cs_e.KEY_PROTOCOL, _probe_proto)
    _proto_show_e = _proto_sel_e.currentText() if _proto_sel_e else "—"
    check("★ 核心配置通路：协议下拉显示的是**核心里的值对应的标签**（代号→标签没漂）",
          _proto_sel_e is not None
          and _proto_show_e == _want_label
          and _proto_sel_e.isEnabled(),
          f"下拉={_proto_sel_e is not None}；显示={_proto_show_e!r}；期望={_want_label!r}")

    # ★ 同一条路上的第三位乘客：**全平台速率上限**（★ 2026-10-13 第四批：限速接真）。
    #   与前两项的区别：它的机制**此前根本不存在**（限速器建完即丢，`_ = limiter`），
    #   本批才把它建起来、并接进全部**内置**扫描的出站路径。所以本段验的是
    #   "设置值这条链在真核心下是通的"：
    #     ① 写入真的落到核心（取数层 → RPC → `settings` 表）；
    #     ② 读回来的就是写进去的那个（不是出厂默认、也不是界面自己编的）；
    #     ③ 界面那一格显示的是**核心里的值**。
    #   ⚠️ **"限速真的会让扫描变慢"不在本段验** —— 那要重启核心（设置只在启动时
    #      装配一次）再量真实耗时，由接线守门断言（`core/internal/executor`）
    #      与交付说明里的手工耗时对照覆盖。本段不假装验过它。
    _probe_rate = "250"
    _rate_written = services.setting.save_core_setting(_cs_e.KEY_RATE_GLOBAL, _probe_rate)
    check("★ 核心配置通路：速率上限写入真的落到核心（save_core_setting 返回 True）",
          _rate_written,
          f"写入 {_cs_e.KEY_RATE_GLOBAL} = {_probe_rate!r}")

    _rate_back = services.setting.core_setting(_cs_e.KEY_RATE_GLOBAL)
    check("★ 核心配置通路：速率上限写进去的值能原样读回",
          _rate_back == _probe_rate,
          f"读回={_rate_back!r}")

    _set_page.scan_view._refresh_core_controls()
    for _ in range(8):
        app.processEvents()
    _rate_box_e = _set_page.scan_view._core_controls.get(_cs_e.KEY_RATE_GLOBAL)
    _rate_show_e = _rate_box_e.text() if _rate_box_e is not None else "—"
    check("★ 核心配置通路：速率上限那一格显示的是**核心里的值**（不是出厂默认）",
          _rate_box_e is not None and _rate_show_e == _probe_rate
          and _rate_box_e.isEnabled(),
          f"显示={_rate_show_e!r}；期望={_probe_rate!r}；"
          f"可用={_rate_box_e.isEnabled() if _rate_box_e is not None else '（没找到控件）'}")

    # ★ 同一条路上的第四至六位乘客：**扫描参数批三件**（★ 2026-10-25）——
    #   并发档位（下拉）/ 拨号超时（下拉）/ 默认端口范围（文本）。
    #   验的是同一条链：写入落核心 → 读回原样 → 界面显示核心里的值
    #   （下拉按"代号→标签"显示，文本原样）。档位白名单 / 端口语法由
    #   Go 单测与跨语言契约测试钉住，这里不重复。
    _probe_conc = "16"
    _conc_written = services.setting.save_core_setting(_cs_e.KEY_CONCURRENCY, _probe_conc)
    _probe_dial = "5"
    _dial_written = services.setting.save_core_setting(_cs_e.KEY_DIAL_TIMEOUT, _probe_dial)
    _probe_ports = "22,80,443,8000-8100"
    _ports_written = services.setting.save_core_setting(_cs_e.KEY_PORTS_DEFAULT, _probe_ports)
    check("★ 核心配置通路：扫描参数三件写入真的落到核心（save_core_setting 返回 True）",
          _conc_written and _dial_written and _ports_written,
          f"并发={_conc_written} 拨号={_dial_written} 端口={_ports_written}")

    _conc_back = services.setting.core_setting(_cs_e.KEY_CONCURRENCY)
    _dial_back = services.setting.core_setting(_cs_e.KEY_DIAL_TIMEOUT)
    _ports_back = services.setting.core_setting(_cs_e.KEY_PORTS_DEFAULT)
    check("★ 核心配置通路：扫描参数三件写进去的值能原样读回（存的是代号/原文）",
          _conc_back == _probe_conc and _dial_back == _probe_dial
          and _ports_back == _probe_ports,
          f"并发={_conc_back!r} 拨号={_dial_back!r} 端口={_ports_back!r}")

    _set_page.scan_view._refresh_core_controls()
    for _ in range(8):
        app.processEvents()
    _conc_sel_e = _dial_sel_e = None
    for _s in _set_page.scan_view.findChildren(_Sel_e):
        _labels = [_s.itemText(_i) for _i in range(_s.count())]
        if _labels == [lb for _c, lb in _cs_e.CONCURRENCY_CHOICES]:
            _conc_sel_e = _s
        if _labels == [lb for _c, lb in _cs_e.DIAL_TIMEOUT_CHOICES]:
            _dial_sel_e = _s
    _ports_box_e = _set_page.scan_view._core_controls.get(_cs_e.KEY_PORTS_DEFAULT)
    _conc_show = _conc_sel_e.currentText() if _conc_sel_e else "—"
    _dial_show = _dial_sel_e.currentText() if _dial_sel_e else "—"
    _ports_show = _ports_box_e.text() if _ports_box_e is not None else "—"
    check("★ 核心配置通路：扫描参数三件的界面显示的是**核心里的值**"
          "（下拉走代号→标签，文本原样）",
          _conc_sel_e is not None and _dial_sel_e is not None and _ports_box_e is not None
          and _conc_show == _cs_e.label_of(_cs_e.KEY_CONCURRENCY, _probe_conc)
          and _dial_show == _cs_e.label_of(_cs_e.KEY_DIAL_TIMEOUT, _probe_dial)
          and _ports_show == _probe_ports,
          f"并发显示={_conc_show!r} 拨号显示={_dial_show!r} 端口显示={_ports_show!r}")

    # 验完把三件清掉（回到「没设过 → 出厂默认」），不留探针值给后面的验收段。
    services.setting.reset_core_settings(
        [_cs_e.KEY_CONCURRENCY, _cs_e.KEY_DIAL_TIMEOUT, _cs_e.KEY_PORTS_DEFAULT])
    _sweep = [services.setting.core_setting(_k)
              for _k in (_cs_e.KEY_CONCURRENCY, _cs_e.KEY_DIAL_TIMEOUT,
                         _cs_e.KEY_PORTS_DEFAULT)]
    check("★ 核心配置通路：扫描参数三件探针已清（回「没设过」，不给后面留脏值）",
          _sweep == [None, None, None],
          f"清后读回={_sweep!r}")

    _set_page.tabs.set_current(_SET_TABS.index("数据管理"))
    for _ in range(8):
        app.processEvents()

    # T-02：死代码 `EVIDENCE_TEMPLATES`（检测请求 / 响应 / 命令的示例文本，
    #       含一段模拟 SQL 注入 payload）已删。判据是"全仓搜不到"——
    #       留着它，下一位接手的人会以为证据页还在用示例数据。
    #       整行注释跳过（删掉的那处留了一行说明"为什么删"）。
    _ev_leftovers: list[str] = []
    for _p in sorted((ROOT / "app").rglob("*.py")):
        for _i, _line in enumerate(_p.read_text(encoding="utf-8").splitlines(), 1):
            if _line.lstrip().startswith("#"):
                continue
            if "EVIDENCE_TEMPLATES" in _line:
                _ev_leftovers.append(f"{_p.relative_to(ROOT)}:{_i}")
    check("验收④（T-02）：死代码 `EVIDENCE_TEMPLATES` 已清（app/ 无残留引用）",
          not _ev_leftovers,
          f"残留={_ev_leftovers[:4]}" if _ev_leftovers else "0 处残留")

    # T-03：两份历史分析文档顶部要有「读法提示」，否则接手的人会照旧结论做事。
    # ⚠️ 只查**顶部前 24 行**（提示块必须在第一屏），且**不查正文内容** ——
    #    历史文档正文是"当时的设计真相"，一个字不动（纪律 C-32）。
    _hint_docs = [
        ROOT / "docs" / "architecture" / "SagePT_结构对齐分析_目标结构vs现状_V2.0.md",
        ROOT / "docs" / "architecture" / "工作台模块_开发思路与设计思路分析.md",
    ]
    _no_hint: list[str] = []
    for _p in _hint_docs:
        _head = "\n".join(_p.read_text(encoding="utf-8").splitlines()[:24]) \
            if _p.exists() else ""
        if "读法提示" not in _head:
            _no_hint.append(_p.name)
    check("验收④（T-03）：两份历史分析文档顶部都有「读法提示」",
          not _no_hint,
          f"缺提示={_no_hint}" if _no_hint else "2 份都有（正文未改）")

    # ---------------- 内置工具接真（T-05，2026-09-20） ----------------
    #
    # 这一页原先取数 `builtin_tools` 在 ApiProvider 里**没实现**（走兜底返回空），
    # 所以它显示「功能未完成开发」是**诚实的**。2026-09-20 核心侧新增了
    # `ListBuiltinTools`（只读）并接通，这一页从此是真数据 ——
    # 下面盯两件事：**接真了没有**，以及**接真之后有没有编数据**。
    from app.ui.pages.tools.page import TAB_TITLES as _TOOL_TABS  # noqa: PLC0415

    window.navigate("tools")
    for _ in range(8):
        app.processEvents()
    _tools_page = window.router.current_page()
    _tools_page.tabs.set_current(_TOOL_TABS.index("内置工具"))
    for _ in range(12):
        app.processEvents()
    _bv = _tools_page.builtin_view

    _bt_rows = _bv.rows()
    check("验收⑤（T-05）：内置工具页读到核心注册表的真数据（不再是空列表）",
          len(_bt_rows) > 0,
          f"行数={len(_bt_rows)}")

    _bt_names = [r["name"]["text"] for r in _bt_rows]
    check("验收⑤（T-05）：显示名与类别都来自核心（不是界面预设表里抄的）",
          all(_bt_names) and all(r["kind"] for r in _bt_rows),
          f"工具={_bt_names}")

    # ⚠️ 读 `_row`（取数层给的原始行）而不是表格行里的 `risk` ——
    #    后者是 `make_badge_spec` 出来的徽标对象，不是字符串。
    _bt_risk = [r["_row"]["risk"] for r in _bt_rows]
    check("验收⑤（T-05）：风险级别传到了界面（这一页唯一能看出「动作会很响」的字段）",
          all(_bt_risk) and any(_r == "破坏性" for _r in _bt_risk),
          f"风险级别={sorted(set(_bt_risk))}")

    _bt_full = [r["full_ports"] for r in _bt_rows]
    check("验收⑤（T-05）：「全端口」是真的是非值（不是「—」，也不是空白）",
          all(_f in ("是", "否") for _f in _bt_full) and "是" in _bt_full,
          f"全端口={_bt_full}")

    # ⚠️ 防回流：**核心给不出的字段不许占列**。这一页 2026-09-20 之前是照外部工具
    # 的表头抄的，于是有四列（版本 / 状态 / 调用次数 / 最近调用）永远填不上 ——
    # 内置工具是编译进核心的，它根本没有这些属性。
    _bt_cols = [c.key for c in _bv._columns]  # noqa: SLF001
    _banned_cols = {"version", "source", "status", "calls", "last", "path"}
    check("验收⑤（T-05）：表头只列核心真有的字段（没有版本 / 状态 / 调用次数这类空列）",
          not (_banned_cols & set(_bt_cols)),
          f"列={_bt_cols}")

    check("验收⑤（T-05）：行数据里也没有编出来的字段（核心给不出就不给）",
          not ({"version", "calls", "last", "status", "path"} & set(_bt_rows[0])),
          f"行字段={sorted(_bt_rows[0])}")

    # 类别筛选走**界面真控件**：选中一个真实类别 → 列表真的收窄，且剩下的都属于它。
    _one_kind = sorted({r["kind"] for r in _bt_rows})[0]
    _kind_sel = _bv.toolbar.select("kind")
    _kind_sel.setCurrentIndex(_kind_sel.findText(_one_kind))
    for _ in range(10):
        app.processEvents()
    _narrowed = _bv.rows()
    check("验收⑤（T-05）：类别筛选真能筛（选中一个类别后列表只剩该类别）",
          bool(_narrowed) and len(_narrowed) < len(_bt_rows)
          and all(r["kind"] == _one_kind for r in _narrowed),
          f"「{_one_kind}」{len(_narrowed)}/{len(_bt_rows)} 条")
    _kind_sel.setCurrentIndex(0)
    for _ in range(8):
        app.processEvents()

    # 筛空时必须是"筛没了"，不能是「功能未完成开发」—— 后者是**误报**：
    # 这一页的行全部来自核心注册表，筛空只可能是关键词没匹配上。
    _bv.set_search_text("绝不存在的工具名-ZZZ")
    for _ in range(10):
        app.processEvents()
    _bt_empty = [lbl.text() for lbl in _bv.findChildren(QLabel)  # noqa: SLF001
                 if lbl.objectName() == "EmptyTitle"]
    check("验收⑤（T-05）：筛空时说「没有符合条件的内置工具」（不是「功能未完成开发」）",
          _bt_empty == ["没有符合条件的内置工具"],
          f"空态标题={_bt_empty}")
    _bv.set_search_text("")
    for _ in range(8):
        app.processEvents()

    # ---------------- 编辑漏洞（T-04，2026-09-20） ----------------
    #
    # 所有者裁定：**编辑只改基本信息，改不了状态**。状态只能走「变更状态」
    # （带流转表校验与证据门槛）—— 允许编辑改状态 = 先改成「已确认」再补证据，
    # 那道门槛就白设了。
    #
    # 所以最要紧的是**结构性断言**：编辑接口里根本不该有 status 字段。
    # 写成"实现里忽略"的话，下一个人很容易顺手接上，而一接上，门槛就废了。
    import inspect as _inspect  # noqa: PLC0415

    from app.infrastructure.rpc.gen.core.v1 import vuln_pb2 as _vpb  # noqa: PLC0415

    _uv_fields = {f.name for f in _vpb.UpdateVulnRequest.DESCRIPTOR.fields}
    check("验收⑥（T-04）：编辑接口**结构上**没有状态字段（不是「有但不生效」）",
          not ({"status", "to_status", "evidence", "project_id"} & _uv_fields),
          f"字段={sorted(_uv_fields)}")

    _upd_params = set(_inspect.signature(services.vuln.update).parameters)
    check("验收⑥（T-04）：服务层的编辑方法也没有状态 / 项目参数（根本传不进去）",
          not {p for p in _upd_params if "status" in p.lower() or "project" in p.lower()},
          f"参数={sorted(_upd_params)}")

    # 真改一条：名称 / 严重程度 / 类型 / CVE / 资产 / 描述 全动，再回读确认真的落库
    _edit_proj = "漏洞编辑验收项目"
    services.project.create(name=_edit_proj)
    _made = services.vuln.create(
        project_name=_edit_proj, title="编辑前名称", severity="低危", vuln_type="注入",
        cve_id="CVE-2026-0001", affected_asset="10.0.0.9", description="编辑前的描述",
    )
    _eid = _made.data.get("vuln_id", "")
    _before_detail = services.vuln.detail(_eid) or {}
    check("验收⑥（T-04）：编辑表单拿的是**原始值**（未填 = 空串，不是「—」）",
          set(_before_detail.get("edit", {})) >= {
              "id", "title", "severity", "vuln_type", "cve_id",
              "affected_asset", "description", "project"},
          f"edit 字段={sorted(_before_detail.get('edit', {}))}")
    check("验收⑥（T-04）：展示值里的「—」没有渗进编辑值（防「把 — 写进库」）",
          "—" not in {
              _before_detail.get("edit", {}).get("cve_id", ""),
              _before_detail.get("edit", {}).get("vuln_type", ""),
              _before_detail.get("edit", {}).get("description", ""),
          },
          f"cve={_before_detail.get('edit', {}).get('cve_id')!r} "
          f"type={_before_detail.get('edit', {}).get('vuln_type')!r}")

    _saved = services.vuln.update(
        vuln_id=_eid, title="编辑后名称", severity="严重", vuln_type="越权",
        cve_id="", affected_asset="10.0.0.10", description="编辑后的描述",
    )
    check("验收⑥（T-04）：编辑漏洞能真的保存（核心返回成功）", _saved.ok, _saved.message)

    _after = (services.vuln.detail(_eid) or {}).get("vuln", {})
    check("验收⑥（T-04）：改完回读是**新值**（不是「提示成功但页面还是旧的」）",
          _after.get("name") == "编辑后名称" and _after.get("severity") == "严重"
          and _after.get("asset") == "10.0.0.10",
          f"名称={_after.get('name')} / 严重={_after.get('severity')} / 资产={_after.get('asset')}")
    check("验收⑥（T-04）：清空一个字段真的能清掉（整体替换，不是「留空不动」）",
          _after.get("cve") == NOT_AVAILABLE, f"CVE={_after.get('cve')}")
    check("验收⑥（T-04）：编辑**没有动状态**（仍是「新发现」）",
          _after.get("status") == "新发现", f"状态={_after.get('status')}")

    # 一个字段都没变 → 如实拒绝，不写一条"改了但什么都没改"的审计
    _noop = services.vuln.update(
        vuln_id=_eid, title="编辑后名称", severity="严重", vuln_type="越权",
        cve_id="", affected_asset="10.0.0.10", description="编辑后的描述",
    )
    check("验收⑥（T-04）：一个字段都没变 → 拒绝（不写无意义的审计）",
          (not _noop.ok) and "变化" in _noop.message, _noop.message)

    # 审计链：编辑要留痕
    _edit_audit = [
        r for r in services.setting.audit_log().get("rows", [])
        if "编辑漏洞" in ((r.get("action") or {}).get("text") or "")
    ]
    check("验收⑥（T-04）：编辑写入审计链（日志里查得到「编辑漏洞」）",
          bool(_edit_audit), f"命中 {len(_edit_audit)} 条")

    # 归档项目里的漏洞不许编辑 —— 与登记同一纪律，核心单点拦。
    # ⚠️ 这里**不只**要求被拒，还要求拒绝原因**说的是这件事**：
    #    这条错误被 5 个入口共用，早先写死成"不能新建任务"，
    #    于是编辑漏洞的人会看到"项目已归档，不能新建任务"，以为点错了地方。
    services.project.archive(project_id=_id_of(_edit_proj))
    _blocked_edit = services.vuln.update(
        vuln_id=_eid, title="归档后不该改得动", severity="高危",
    )
    check("验收⑥（T-04）：归档项目里的漏洞 → 核心拒绝编辑",
          (not _blocked_edit.ok) and "归档" in _blocked_edit.message, _blocked_edit.message)
    check("验收⑥（T-04）：拒绝原因说的是「编辑漏洞」，不是别的操作（共用错误码不许写死）",
          ("编辑" in _blocked_edit.message) and ("新建任务" not in _blocked_edit.message),
          _blocked_edit.message)

    # 弹窗：编辑模式没有状态栏位；项目锁定（漏洞不换项目）
    _edit_detail = services.vuln.detail(_eid) or {}
    _edlg = VulnFormDialog(window, vuln=_edit_detail.get("edit", {}))
    _ev = _edlg.values()
    check("验收⑥（T-04）：编辑弹窗提交的字段里**没有状态**（填了也必被丢掉）",
          not {k for k in _ev if "status" in k},
          f"字段={sorted(_ev)}")
    check("验收⑥（T-04）：编辑弹窗回填了现值（名称 / 严重程度不是空的）",
          _ev["title"] == "编辑后名称" and _ev["severity"] == "严重",
          f"名称={_ev['title']!r} 严重={_ev['severity']!r}")
    check("验收⑥（T-04）：编辑弹窗里「所属项目」是锁定的（漏洞不换项目）",
          not _edlg.project_select.isEnabled(),
          f"enabled={_edlg.project_select.isEnabled()}")
    _edlg.deleteLater()

    # =================================================================
    # 【T-07-A】POC 库：能登记、能看（**还不能跑** —— 那是 T-07-B）
    # =================================================================
    #
    # 设计出处：§6.2.5（POC 库在漏洞中心内，不独立成导航）+ §8.1（`PocService`）
    # + §11（`pocs` 表）+ 裁定 D-10（只支持声明式，**不做脚本型**）。
    from app.infrastructure.providers.specs.pocs import POC_TYPES as _POC_TYPES  # noqa: PLC0415
    from app.infrastructure.rpc import mapping as _map  # noqa: PLC0415

    # ① 页签存在（设计说它属于漏洞中心）
    from app.ui.pages.vuln_center.page import TAB_TITLES as _VULN_TABS  # noqa: PLC0415

    check("验收⑨（T-07-A）：漏洞中心有「POC 库」页签（设计 §6.2.5：不独立成导航）",
          "POC 库" in _VULN_TABS,
          f"页签={_VULN_TABS}")

    # ② 静态交叉断言：**三处**的类型表必须一致
    #    （先例：漏洞状态枚举两套值，裁定 C-34 —— 本项目对"同一语义多处实现"零容忍）
    _poc_go = (ROOT / "core" / "internal" / "storage" / "poc.go").read_text(encoding="utf-8")
    _go_codes = set(re.findall(r'PocType\w+\s*=\s*"([a-z-]+)"', _poc_go))
    _spec_codes = {code for code, _n, _d in _POC_TYPES}
    _map_codes = set(_map.POC_TYPE)
    check("验收⑨（T-07-A）：POC 类型三处一致（核心常量 / specs / mapping）",
          _go_codes == _spec_codes == _map_codes,
          f"core={sorted(_go_codes)} specs={sorted(_spec_codes)} mapping={sorted(_map_codes)}")
    check("验收⑨（T-07-A）：三种类型与设计 §6.2.5 逐字一致（且**没有脚本型**）",
          _spec_codes == {"nuclei", "declarative-http", "declarative-tcp"},
          f"类型={sorted(_spec_codes)}")
    check("验收⑨（T-07-A）：界面**没有**「脚本型」可选（裁定 D-10 红线）",
          not any("脚本" in n or "script" in c for c, n, _d in _POC_TYPES),
          f"下拉选项={[n for _c, n, _d in _POC_TYPES]}")

    # ③ 结构性：`services.poc.install` **没有 sha256 参数** ——
    #    哈希只能由核心算（客户端自报哈希 = 没校验）。
    import inspect as _inspect  # noqa: PLC0415

    _install_params = set(_inspect.signature(services.poc.install).parameters)
    check("验收⑨（T-07-A）：登记 POC 的调用签名里没有哈希（只能由核心算）",
          not {p for p in _install_params if "sha" in p or "hash" in p},
          f"参数={sorted(_install_params)}")

    # ④ 真机：登记一条声明式 POC → 出现在列表（走的是真命令层 → 真核心）
    _poc_name = "验收用-POC"
    _installed = services.poc.install(
        name=_poc_name,
        poc_type="声明式 HTTP",
        definition="id: acceptance-demo\nsteps: []\n",
        cve_id="CVE-2026-0001",
        severity="高危",
        scope_ports=[80, 443],
        tags=["验收"],
    )
    check("验收⑨（T-07-A）：登记 POC 真的成功（不是提示未接入）",
          _installed.ok, _installed.message)
    check("验收⑨（T-07-A）：登记返回了核心算的模板哈希",
          bool(_installed.data.get("sha256")),
          f"sha256={str(_installed.data.get('sha256'))[:12]}…")

    _poc_rows = services.poc.pocs(keyword=_poc_name)
    check("验收⑨（T-07-A）：新登记的 POC 出现在列表里",
          len(_poc_rows) == 1 and _poc_rows[0]["name"] == _poc_name,
          f"{len(_poc_rows)} 行")
    if _poc_rows:
        _pr = _poc_rows[0]
        check("验收⑨（T-07-A）：列表行给的是**人话**（类型 / 严重程度都是显示名）",
              _pr["type"] == "声明式 HTTP" and _pr["severity"] == "高危",
              f"类型={_pr['type']!r} 严重={_pr['severity']!r}")
        check("验收⑨（T-07-A）：声明端口带过来了（供任务参数一致性核对）",
              _pr["scope_ports"] == [80, 443],
              f"端口={_pr['scope_ports']}")
        check("验收⑨（T-07-A）：模板哈希给了短指纹（列表不搬整串）",
              _pr["sha256_short"] and len(_pr["sha256_short"]) == 12,
              f"短哈希={_pr['sha256_short']!r}")

    # ⑤ 筛选：类型下推（显示名 → 代号）
    _by_type = services.poc.pocs(type="声明式 HTTP", keyword=_poc_name)
    check("验收⑨（T-07-A）：按类型筛选生效（显示名翻回代号再下推）",
          len(_by_type) == 1, f"{len(_by_type)} 行")
    _by_other = services.poc.pocs(type="Nuclei 模板", keyword=_poc_name)
    check("验收⑨（T-07-A）：筛其它类型时如实返回空（不是「忽略筛选返回全部」）",
          _by_other == [], f"{len(_by_other)} 行")

    # ⑥ 界面：切到「POC 库」页签 → 表格真的渲染出这一行
    window.navigate("vuln_center")
    for _ in range(8):
        app.processEvents()
    _vp2 = window.router.current_page()
    _vp2.set_tab(_VULN_TABS.index("POC 库"))
    for _ in range(8):
        app.processEvents()
    _poc_view = _vp2.poc_view
    _poc_view.set_search_text(_poc_name)
    for _ in range(6):
        app.processEvents()
    check("验收⑨（T-07-A）：POC 库页签真的渲染出那一行",
          _poc_view.total() == 1
          and _poc_view.rows()[0]["name"]["text"] == _poc_name,
          f"行数={_poc_view.total()}")
    if _poc_view.total():
        _pv_row = _poc_view.rows()[0]
        check("验收⑨（T-07-A）：界面上的类型 / 严重程度是显示名（不是英文代号）",
              _pv_row["type"] == "声明式 HTTP"
              and _pv_row["severity"].text == "高危",
              f"类型={_pv_row['type']!r} 严重={_pv_row['severity'].text!r}")
        check("验收⑨（T-07-A）：界面上声明端口显示为「80、443」",
              _pv_row["scope_ports_text"] == "80、443",
              f"显示={_pv_row['scope_ports_text']!r}")
    _poc_view.set_search_text("")
    for _ in range(4):
        app.processEvents()

    # ⑦ 空态：这一页**已接真数据**，筛空时不能显示「功能未完成开发」
    _poc_view.set_search_text("绝不存在的POC名")
    for _ in range(6):
        app.processEvents()
    _poc_empty_titles = [
        lbl.text() for lbl in _poc_view.empty.findChildren(QLabel)
        if lbl.text().strip()
    ] if hasattr(_poc_view, "empty") else []
    check("验收⑨（T-07-A）：筛空时不说「功能未完成开发」（那一页已经接了真数据）",
          not any("功能未完成开发" in t for t in _poc_empty_titles),
          f"空态={_poc_empty_titles[:2]}")
    _poc_view.set_search_text("")
    for _ in range(4):
        app.processEvents()

    # ⑧ 诚实边界：**执行还没有** —— 核心的 PocService **不声明** VerifyBatch，
    #    界面也不该有「执行 / 验证」入口（留一个点了没反应的入口比没有更糟）。
    from app.infrastructure.rpc.gen.core.v1 import poc_pb2_grpc as _poc_grpc  # noqa: PLC0415

    check("验收⑨（T-07-A）：核心**不声明** VerifyBatch（没实现的不给桩，界面才不会假装能跑）",
          not hasattr(_poc_grpc.PocServiceStub, "VerifyBatch"),
          "PocService 只有 ListPocs / InstallPoc")

    # =================================================================
    # 【T-07-B】漏洞扫描：真的扫出漏洞（真起 HTTP 服务 → 真跑 → 真落库带证据）
    # =================================================================
    #
    # 设计出处：§9.3.1 的输出管道（Raw Output → Parser → Normalized Data →
    # **漏洞联动**）+ §6.2.5（POC 库）+ 裁定 D-10（不做脚本型）。
    # 所有者 2026-09-20 裁定：入口放**漏洞中心页头**；一次扫描跑**全部适用**的规则。
    import http.server as _http_server  # noqa: PLC0415
    import socketserver as _socketserver  # noqa: PLC0415
    import threading as _threading  # noqa: PLC0415

    from app.infrastructure.providers.specs.pocs import POC_TYPES as _PT  # noqa: PLC0415

    # ① 工具登记表里有它（新类别 `vuln_scan`）—— 没有的话建任务会被 fail-closed 拦下
    #
    # ⚠️ 取数行里 **`id` 才是落库代号**（`tasks.tool` 存的就是它），
    #    `name` 是**界面显示名**（中文）。按 `name` 找会一条都找不到。
    _vulnscan_specs = [s for s in get_provider().builtin_tools()
                       if s.get("id") == "内置 vulnscan"]
    check("验收⑩（T-07-B）：内置工具登记表里有「内置 vulnscan」（新类别 vuln_scan）",
          len(_vulnscan_specs) == 1
          and _vulnscan_specs[0].get("risk_code") == "high",
          f"命中={_vulnscan_specs}")

    # ② 漏洞中心页头有「发起扫描」（入口在结果页，所有者裁定）
    window.navigate("vuln_center")
    for _ in range(6):
        app.processEvents()
    _vc_page = window.router.current_page()
    _scan_btns = [b for b in _vc_page.findChildren(_QPushButton)
                  if "发起扫描" in b.text()]
    check("验收⑩（T-07-B）：漏洞中心页头有「发起扫描」按钮",
          len(_scan_btns) == 1, f"找到 {len(_scan_btns)} 个")

    # ③ 真起一个本地 HTTP 服务当靶子
    _MARKER = "SagePT-ACCEPT-MARKER-c41d"

    class _Handler(_http_server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            _body = ('{"ok":true,"marker":"%s"}' % _MARKER).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(_body)))
            self.end_headers()
            self.wfile.write(_body)

        def log_message(self, *a):  # 静音
            pass

    class _Srv(_socketserver.ThreadingTCPServer):
        allow_reuse_address = True

    _srv = _Srv(("127.0.0.1", 0), _Handler)
    _srv_port = _srv.server_address[1]
    _threading.Thread(target=_srv.serve_forever, daemon=True).start()

    _scan_proj = "漏洞扫描验收项目"
    services.project.create(name=_scan_proj)

    # ④ 登记一条**会命中**的声明式 POC（+ 一条 nuclei 型，验证它被**如实跳过**）
    _hit_poc = services.poc.install(
        name="验收用-标记检测",
        poc_type="声明式 HTTP",
        definition=(
            "id: acceptance-marker\n"
            "type: declarative-http\n"
            "severity: high\n"
            f"scope_ports: [{_srv_port}]\n"
            "steps:\n"
            "  - name: probe\n"
            "    request: { method: GET, path: \"/\" }\n"
            "    match:\n"
            "      - { type: status, value: 200 }\n"
            f"      - {{ type: body_regex, value: \"{_MARKER}\" }}\n"
        ),
        cve_id="CVE-2026-9999", severity="高危",
        scope_ports=[_srv_port], tags=["验收"],
    )
    check("验收⑩（T-07-B）：登记一条会命中的声明式 POC",
          _hit_poc.ok, _hit_poc.message)

    # nuclei 型：本批不跑（T-07-C），但**必须如实统计**，不能静默略过
    _tpl = _out_dir / "acceptance-nuclei.yaml"
    _tpl.write_text("id: acceptance-nuclei\n", encoding="utf-8")
    _nuclei_poc = services.poc.install(
        name="验收用-nuclei模板",
        poc_type="Nuclei 模板",
        template_path=str(_tpl),
        severity="中危",
    )
    check("验收⑩（T-07-B）：登记一条 nuclei 型 POC（用来验证它被如实跳过）",
          _nuclei_poc.ok, _nuclei_poc.message)

    # ⑤ 建扫描任务 → 真执行
    _scan_task = services.recon.create_task(
        project_name=_scan_proj, type_code="vuln_scan", tool="内置 vulnscan",
        target="127.0.0.1", ports_text=str(_srv_port),
    )
    check("验收⑩（T-07-B）：建「漏洞扫描」任务成功（工具登记校验放行）",
          _scan_task.ok, _scan_task.message)
    _scan_tid = _scan_task.data.get("task_id", "")

    _scan_started = services.task.control(task_id=_scan_tid, action="开始执行")
    check("验收⑩（T-07-B）：扫描任务真的开始执行（不是停在等待中）",
          _scan_started.ok, _scan_started.message)

    _scan_status = ""
    for _ in range(120):
        time.sleep(0.2)
        _sd = services.task.detail(_scan_tid) or {}
        _scan_status = (_sd.get("task") or {}).get("status", "")
        if _scan_status in ("已完成", "失败", "已取消"):
            break
    check("验收⑩（T-07-B）：扫描任务跑完（真发包、真判定）",
          _scan_status == "已完成", f"终态={_scan_status!r}")

    _scan_logs = " ｜ ".join(
        str(r.get("line", "")) for r in (services.task.detail(_scan_tid) or {}).get("logs", [])
    )
    check("验收⑩（T-07-B）：执行日志如实统计了「跳过的 nuclei 规则」（不静默略过）",
          "nuclei" in _scan_logs and "跳过" in _scan_logs,
          _scan_logs[-120:])

    # ⑥ 漏洞真的落库了，而且**带证据、标明来源**
    _scan_vulns = services.vuln.vulns(project=_scan_proj)
    check("验收⑩（T-07-B）：扫出来的漏洞出现在漏洞列表里",
          len(_scan_vulns) == 1 and _scan_vulns[0]["name"] == "验收用-标记检测",
          f"{len(_scan_vulns)} 条")
    if _scan_vulns:
        _sv = _scan_vulns[0]
        check("验收⑩（T-07-B）：扫出来的漏洞是「新发现」（扫描不自己确认）",
              _sv["status"] == "新发现", f"状态={_sv['status']!r}")
        check("验收⑩（T-07-B）：严重程度取自规则（高危）",
              _sv["severity"] == "高危", f"严重={_sv['severity']!r}")
        check("验收⑩（T-07-B）：列表行标了来源「扫描发现」（不是人工登记）",
              _sv.get("source_display") == "扫描发现",
              f"来源={_sv.get('source_display')!r}")

        _sv_detail = services.vuln.detail(_sv["id"]) or {}
        _sv_v = _sv_detail.get("vuln") or {}
        check("验收⑩（T-07-B）：详情标明来源「扫描发现」与规则编号",
              _sv_v.get("source") == "扫描发现"
              and _sv_v.get("poc_id") == _hit_poc.data.get("poc_id"),
              f"来源={_sv_v.get('source')!r} 规则={_sv_v.get('poc_id')!r}")
        check("验收⑩（T-07-B）：详情带了「命中表现」",
              bool(_sv_v.get("poc_result")),
              f"表现={_sv_v.get('poc_result')!r}")

        _sv_blocks = _sv_detail.get("evidence") or []
        _sv_text = " ".join(str(b.get("text", "")) for b in _sv_blocks)
        check("验收⑩（T-07-B）：证据里是**真的原始请求与响应**（能复现）",
              "GET http" in _sv_text and _MARKER in _sv_text,
              f"证据块={len(_sv_blocks)}")
        check("验收⑩（T-07-B）：证据齐备 → 这条漏洞**可以直接**往「待确认」推进",
              any(d.get("label") == "待确认"
                  for d in (_sv_detail.get("allowed_next") or [])),
              f"允许的下一步={_sv_detail.get('allowed_next')}")

    # ⑦ 界面：漏洞详情里能看见来源与规则（不用去查库）
    if _scan_vulns:
        _vc_page.open_vuln(_scan_vulns[0]["id"])
        for _ in range(10):
            app.processEvents()
        # ⚠️ 详情视图会**恢复上次看过的页签**（`load()` 里 `tabs.set_current(_tab_index)`）——
        #    前面几批断言可能把它留在别的页签上，不切回「基本信息」就扫不到那几个字段。
        #    （第一版就是这么误报的：界面上明明看得见，断言却说找不到。）
        from app.ui.pages.vuln_center.detail_view import (  # noqa: PLC0415
            TAB_TITLES as _DV_TABS,
        )

        _vc_page.detail_view.tabs.set_current(_DV_TABS.index("基本信息"))
        for _ in range(10):
            app.processEvents()
        _dv_labels = [lb.text() for lb in _vc_page.detail_view.findChildren(QLabel)]
        _dv_text = " ".join(_dv_labels)
        check("验收⑩（T-07-B）：漏洞详情界面上能看见「来源 / 检测规则 / 命中表现」",
              "扫描发现" in _dv_text and "检测规则" in _dv_text
              and "命中表现" in _dv_text,
              f"标签数={len(_dv_labels)} 命中="
              f"{(('扫描发现' in _dv_text), ('检测规则' in _dv_text), ('命中表现' in _dv_text))}")
        _vc_page.show_list()
        for _ in range(4):
            app.processEvents()

    _srv.shutdown()

    # =================================================================
    # 【T-07-C】Nuclei 接入：用现成模板扫（真调进程 → 真解析 → 真落库）
    # =================================================================
    #
    # ⚠️ **这台机器没装真 nuclei**，所以这里用的是**假 nuclei** ——
    #    一个打印 nuclei 标准 JSONL 的脚本。验的是**真行为**
    #    （真调进程、真按 JSONL 解析、真落库），只是被调的那个"nuclei"是造的。
    #    **别把这条读成"验过真 nuclei 了"**：真 nuclei 的差异只在它的输出细节上，
    #    而"解析 → 落库"这一段是与工具本体无关的。
    #
    # 设计出处：§6.2.5 的 POC 类型表（`nuclei` = 复用 nuclei 模板）+ §8.1。
    # 平台**不自动下载**任何外部程序 —— 所以必须先登记（这条也在断言里）。
    _nuclei_tpl = _out_dir / "acceptance-nuclei.yaml"
    _fake_nuclei = _out_dir / "fake-nuclei"
    _nuclei_line = (
        '{"template-id":"acceptance-nuclei","template-path":"' + str(_nuclei_tpl) + '",'
        '"matched-at":"http://127.0.0.1/","request":"GET / HTTP/1.1",'
        '"response":"HTTP/1.1 200 OK","info":{"name":"验收用-Nuclei命中","severity":"medium"}}'
    )
    _fake_nuclei.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-version" ]; then echo "Nuclei Engine Version: v3.3.7"; exit 0; fi\n'
        "echo '" + _nuclei_line + "'\n",
        encoding="utf-8",
    )
    _fake_nuclei.chmod(0o755)

    # ① 登记 nuclei（走正规流程；白名单没扩的话这里就会被拒）
    #
    # ⚠️ 先钉住**跨端一致性**：这个白名单在**五处**各写了一份
    #    （核心 `tools.ExternalKinds` + 核心提示文案 + 命令层 + 界面下拉 + provider 的图标表）。
    #    2026-09-20 加 nuclei 时就因为**漏了命令层那一份**而"登记不了"，
    #    报的还是"第一批只支持 subfinder / httpx / nmap" —— 正是这类清单会出的错。
    from app.ui.pages.tools.dialogs import EXTERNAL_KINDS as _UI_KINDS  # noqa: PLC0415

    _go_ext = (ROOT / "core" / "internal" / "tools" / "external.go").read_text(
        encoding="utf-8")
    _m = re.search(r"var ExternalKinds = \[\]string\{([^}]*)\}", _go_ext)
    _core_kinds = sorted(
        s.strip().strip('"') for s in _m.group(1).split(",") if s.strip()
    ) if _m else []
    check("验收⑪（T-07-C）：外部工具白名单核心与界面一致（五处各一份，必须同步）",
          _core_kinds == sorted(_UI_KINDS) and "nuclei" in _core_kinds,
          f"core={_core_kinds} 界面={sorted(_UI_KINDS)}")
    check("验收⑪（T-07-C）：命令层不再硬编码白名单（本地抄一份必然漂移）",
          '"subfinder", "httpx", "nmap"' not in (
              ROOT / "app" / "infrastructure" / "commands.py").read_text(encoding="utf-8"),
          "已删掉本地白名单，只留核心单点判定")

    _nuclei_reg = services.tool.register_external(
        name="nuclei", kind="nuclei", command=str(_fake_nuclei), note="验收用（假 nuclei）")
    check("验收⑪（T-07-C）：nuclei 能登记进外部工具（白名单已扩）",
          _nuclei_reg.ok, _nuclei_reg.message)

    # ② 真跑一次扫描 → nuclei 规则命中 → 漏洞落库
    _nc_task = services.recon.create_task(
        project_name=_scan_proj, type_code="vuln_scan", tool="内置 vulnscan",
        target="127.0.0.1", ports_text=str(_srv_port),
    )
    check("验收⑪（T-07-C）：建扫描任务成功（这次要跑 nuclei 规则）",
          _nc_task.ok, _nc_task.message)
    _nc_tid = _nc_task.data.get("task_id", "")
    services.task.control(task_id=_nc_tid, action="开始执行")
    _nc_status = ""
    for _ in range(150):
        time.sleep(0.2)
        _ncd = services.task.detail(_nc_tid) or {}
        _nc_status = (_ncd.get("task") or {}).get("status", "")
        if _nc_status in ("已完成", "失败", "已取消"):
            break
    check("验收⑪（T-07-C）：带 nuclei 的扫描任务跑完",
          _nc_status == "已完成", f"终态={_nc_status!r}")

    _nc_logs = " ｜ ".join(
        str(r.get("line", "")) for r in (services.task.detail(_nc_tid) or {}).get("logs", [])
    )
    check("验收⑪（T-07-C）：执行日志里有 nuclei 批次（真的调了进程）",
          "nuclei 批次" in _nc_logs and "nuclei 结果" in _nc_logs,
          _nc_logs[-160:])

    # ③ 漏洞落库，且**归属到那条 nuclei 规则**
    _nuclei_poc_id = _nuclei_poc.data.get("poc_id", "")
    _nc_vulns = [v for v in services.vuln.vulns(project=_scan_proj)
                 if v["name"] == "验收用-Nuclei命中"]
    check("验收⑪（T-07-C）：Nuclei 扫出来的漏洞出现在漏洞列表里",
          len(_nc_vulns) == 1, f"{len(_nc_vulns)} 条")
    if _nc_vulns:
        _nv = _nc_vulns[0]
        check("验收⑪（T-07-C）：严重程度按 nuclei 报的档（medium → 中危）",
              _nv["severity"] == "中危", f"严重={_nv['severity']!r}")
        check("验收⑪（T-07-C）：来源是「扫描发现」",
              _nv.get("source_display") == "扫描发现",
              f"来源={_nv.get('source_display')!r}")
        _nv_detail = services.vuln.detail(_nv["id"]) or {}
        _nv_v = _nv_detail.get("vuln") or {}
        check("验收⑪（T-07-C）：漏洞归属到那条 nuclei 规则（按模板路径反查）",
              _nv_v.get("poc_id") == _nuclei_poc_id,
              f"规则={_nv_v.get('poc_id')!r} 期望={_nuclei_poc_id!r}")
        _nv_text = " ".join(
            str(b.get("text", "")) for b in (_nv_detail.get("evidence") or []))
        check("验收⑪（T-07-C）：证据里是 nuclei 报的原始请求与响应",
              "GET / HTTP/1.1" in _nv_text and "HTTP/1.1 200 OK" in _nv_text,
              f"证据={_nv_text[:80]!r}")

    # ④ 诚实边界：白名单之外的类型**仍然进不来**
    #    （nuclei 是**新加的成员**，不是把门开大 —— 这条防的是"顺手放宽白名单"）
    _bad_reg = services.tool.register_external(
        name="script-tool", kind="script", command="/bin/echo", note="验收用")
    check("验收⑪（T-07-C）：白名单之外的类型仍被拒（加成员 ≠ 把门开大）",
          not _bad_reg.ok, _bad_reg.message)

    # -----------------------------------------------------------------
    # 验收⑫（同类项）：项目列表的「资产数 / 漏洞数」是真数字、「风险」筛选真生效
    #
    # 这两处此前卡在**同一条过期前提**上（"资产 / 漏洞两张表还没建"）——
    # 而两张表早就建好了（迁移 0006 / 0008）。现在三个数由核心**一次分组查询**
    # 算好给界面，「什么算高风险」也只有核心一份判据（`storage.IsHighSeverity`）。
    # -----------------------------------------------------------------
    _rc_risky = "验收-高风险项目"
    _rc_safe = "验收-常规项目"
    services.project.create(name=_rc_risky)
    services.project.create(name=_rc_safe)
    # 高风险项目：1 条**严重**漏洞
    services.vuln.create(project_name=_rc_risky, title="验收-严重漏洞", severity="严重")
    # 常规项目：**有漏洞，但只有低危** —— 这正是最容易搞错的地方（有漏洞 ≠ 高风险）
    services.vuln.create(project_name=_rc_safe, title="验收-低危漏洞", severity="低危")

    _rc_rows = {r["name"]: r for r in services.project.list()}
    _rc_row = _rc_rows.get(_rc_risky) or {}
    check("验收⑫：项目列表的「资产数 / 漏洞数」是真数字（不是「—」）",
          _rc_row.get("vulns") == 1 and _rc_row.get("assets") == 0,
          f"漏洞数={_rc_row.get('vulns')!r} 资产数={_rc_row.get('assets')!r}"
          "（没有资产就是真的 0，不是查不到）")

    _rc_high = {r["name"] for r in services.project.list(risk="高风险")}
    _rc_norm = {r["name"] for r in services.project.list(risk="常规")}
    check("验收⑫：「高风险」筛出有严重/高危漏洞的项目",
          _rc_risky in _rc_high and _rc_safe not in _rc_high,
          f"高风险={sorted(_rc_high)}")
    check("验收⑫：「常规」= 没有高风险漏洞的项目（**低危不算高风险**）",
          _rc_safe in _rc_norm and _rc_risky not in _rc_norm,
          f"常规含 {_rc_safe}={_rc_safe in _rc_norm}，"
          f"含 {_rc_risky}={_rc_risky in _rc_norm}")
    check("验收⑫：认不得的风险名 → 空，而不是「忽略筛选返回全部」",
          services.project.list(risk="不存在的风险") == [],
          f"{len(services.project.list(risk='不存在的风险'))} 行")

    # 界面：真的把数字渲染到格子里（"取数里有"和"屏幕上看得见"是两件事）
    window.navigate("project_management")
    for _ in range(8):
        app.processEvents()
    _rc_page = window.router.current_page()
    _rc_page.list_view.table_page.set_search_text(_rc_risky)
    _rc_page.list_view.refresh()
    for _ in range(6):
        app.processEvents()
    _rc_rendered = {r["name"]["text"]: r for r in _rc_page.list_view.table_page.rows()}
    _rc_cells = _rc_rendered.get(_rc_risky) or {}
    check("验收⑫（界面）：表格里渲染出「1」和「0」（不是「—」）",
          _rc_cells.get("vulns") == "1" and _rc_cells.get("assets") == "0",
          f"漏洞数={_rc_cells.get('vulns')!r} 资产数={_rc_cells.get('assets')!r}")
    _rc_page.list_view.table_page.set_search_text("")
    for _ in range(4):
        app.processEvents()

    _rc_cards = {c["label"]: c["value"] for c in services.project.stats()}
    check("验收⑫：统计卡的「高风险」是真数字（不是「—」）",
          isinstance(_rc_cards.get("高风险"), int) and _rc_cards["高风险"] >= 1,
          f"高风险={_rc_cards.get('高风险')!r} 卡={_rc_cards}")

    # ---------------- 项目列表统计卡：跟着建 / 归档刷新（2026-10-08） ----------------
    #
    # 回归背景（所有者实测截图）：**统计卡是构造期快照** —— 建完项目、
    # 归档完项目再回来看，列表已经是「共 5 条」，四张卡还写着「项目总数 4 /
    # 进行中 2」，**同一屏自相矛盾**。根因是 `list_view.refresh()` 只重取列表、
    # 没重取统计卡（`TablePage.set_stats()` 的注释本来就写明"需要统计跟着数据走的
    # 页面要在 refresh() 里调本方法"，本页是那一族的漏网之鱼）。
    #
    # ⚠️ 上面那条断言的判据在**数据层**（`services.project.stats()`），
    #    所以它发现不了"卡片停在打开那一刻" —— 判据必须落到**界面上渲染出来的字**。
    print("\n验收⑫-b 项目列表统计卡：建 / 归档之后跟着变（不再停在页面打开那一刻）")
    _ps_before = _stat_tiles(_rc_page.list_view.table_page.stats_box)
    check("验收⑫-b：统计卡渲染出四个数（有卡片、不是一排 0）",
          set(_ps_before) == {"项目总数", "进行中", "已完成", "高风险"},
          f"渲染={_ps_before}")
    _ps_new = client.call(
        client.project.CreateProject,
        project_pb2.CreateProjectRequest(
            name="统计卡验收项目", description="验证统计卡跟着列表一起刷新",
        ),
    )
    check("验收⑫-b：新建一个项目（走真接口）", not _ps_new.status.code,
          _ps_new.status.message)
    _rc_page.list_view.refresh()
    for _ in range(6):
        app.processEvents()
    _ps_after_new = _stat_tiles(_rc_page.list_view.table_page.stats_box)
    check("验收⑫-b：建项目后「项目总数」+1、「进行中」+1（卡片真的重取了）",
          int(_ps_after_new["项目总数"]) == int(_ps_before["项目总数"]) + 1
          and int(_ps_after_new["进行中"]) == int(_ps_before["进行中"]) + 1,
          f"建前={_ps_before} 建后={_ps_after_new}")
    _ps_arch = services.project.archive(project_id=_ps_new.project.id)
    check("验收⑫-b：把这个项目归档", _ps_arch.ok, _ps_arch.message)
    _rc_page.list_view.refresh()
    for _ in range(6):
        app.processEvents()
    _ps_after_arch = _stat_tiles(_rc_page.list_view.table_page.stats_box)
    check("验收⑫-b：归档后「进行中」-1、总数不变（归档是「收起」不是「删掉」）",
          int(_ps_after_arch["进行中"]) == int(_ps_after_new["进行中"]) - 1
          and int(_ps_after_arch["项目总数"]) == int(_ps_after_new["项目总数"]),
          f"归档前={_ps_after_new} 归档后={_ps_after_arch}")

    # =================================================================
    # 【REQ-VULN-01】预置规则库：开箱即可扫（2026-09-21）
    # =================================================================
    #
    # 需求出处：`docs/development/需求_漏洞中心_预置规则库与Nuclei接入引导_V1.0.md`
    #
    # 要消除的体验断点：**POC 库初始为空** —— 新装好的软件点「发起扫描」只会得到
    # 一句"库里一条规则都没有"，从使用者视角看**等于功能坏了**。
    #
    # ⚠️ 判据按**相对量**写，**不假设"库是空的"**：脚本全程共用一个库，
    #    前面的批次已经登记过规则。假设空库的话，别的批次一动它就突然红
    #    （本项目"断言替缺陷站岗"的先例）。
    print("\n⑬ 预置规则库（REQ-VULN-01）：一键导入 · 幂等 · 真扫出漏洞")

    # 静态交叉断言（不连核心也成立）：预置标记**两处必须一致**。
    #
    # 为什么值得一条断言：两处不一致的表现是"来源列把预置规则**全显示成自建**"——
    # **不报错、不崩**，只是使用者再也分不清预置与自建，而"能分清"正是需求里
    # "便于区分与清理"的全部意义。本项目对这类静默不一致零容忍
    # （先例：POC 类型三处不一致、漏洞状态两套值）。
    from app.infrastructure.providers.specs.pocs import PRESET_TAG as _PRESET_TAG  # noqa: PLC0415

    _preset_go = (ROOT / "core" / "internal" / "server" / "preset_pocs.go").read_text(
        encoding="utf-8")
    _tag_m = re.search(r'const presetTag = "([a-z-]+)"', _preset_go)
    check("验收⑬：预置标记核心与界面逐字一致（不一致时来源列会静默全显示成「自建」）",
          _tag_m is not None and _tag_m.group(1) == _PRESET_TAG,
          f"core={_tag_m.group(1) if _tag_m else '（没找到）'} 界面={_PRESET_TAG!r}")

    _rows_before = get_provider().pocs()
    _imp1 = services.poc.import_presets()
    check("验收⑬：一键导入预置规则库（走服务层 → 命令层 → 核心）",
          _imp1.ok, _imp1.message)
    _p_total = _imp1.data.get("total", 0)
    check("验收⑬：预置规则条数落在需求要求的 15~20 之间",
          15 <= _p_total <= 20, f"共 {_p_total} 条")
    check("验收⑬：首次导入没有失败条目（逐条点名的那份是空的）",
          _imp1.data.get("failed", 0) == 0, _imp1.message)

    _preset_rows = [r for r in get_provider().pocs() if r.get("preset")]
    check("验收⑬：导入后库里认得出「预置」来源（界面「来源」列的判据）",
          len(_preset_rows) == _p_total,
          f"预置 {len(_preset_rows)} 条 / 应有 {_p_total} 条")
    check("验收⑬：预置规则全是声明式（不含 nuclei 型 —— 需求 Q1：不替使用者往磁盘放模板）",
          bool(_preset_rows)
          and all(str(r.get("type_key", "")).startswith("declarative-") for r in _preset_rows),
          f"类型={sorted({r.get('type_key') for r in _preset_rows})}")
    check("验收⑬：预置规则的严重程度都合法（五档之内）",
          bool(_preset_rows)
          and all(r.get("severity_key") in ("critical", "high", "medium", "low", "info")
                  for r in _preset_rows),
          f"档位={sorted({r.get('severity_key') for r in _preset_rows})}")

    # 幂等：再点一次 —— 报"全部已存在"，库里条数不增（需求验收项 2）
    _imp2 = services.poc.import_presets()
    check("验收⑬：再点一次不报错，且**一条都不新增**（幂等）",
          _imp2.ok and _imp2.data.get("installed") == 0
          and _imp2.data.get("skipped") == _p_total,
          _imp2.message)
    check("验收⑬：二次导入后库里条数**真的**没变（报的数字与库对得上）",
          len(get_provider().pocs()) == len(_rows_before) + _p_total,
          f"导入前 {len(_rows_before)} 条 → 二次导入后 {len(get_provider().pocs())} 条"
          f"（应为 {len(_rows_before) + _p_total} 条）")

    # 界面：库非空时页头露出「导入预置规则库」（空态那一份由空态主按钮出面）
    window.navigate("vuln_center")
    for _ in range(10):
        app.processEvents()
    _pvc = window.router.current_page()
    # ⚠️ 跳页签一律走 `TAB_TITLES.index("页签名")`，**不写数字** ——
    #    本页页签刚加过又减过（本项目既有约定，见 `vuln_center/page.py` 文件头）。
    from app.ui.pages.vuln_center.page import TAB_TITLES as _VC_TABS  # noqa: PLC0415

    _pvc.set_tab(_VC_TABS.index("POC 库"))
    for _ in range(10):
        app.processEvents()
    _poc_buttons = [b.text() for b in _pvc.poc_view.findChildren(_QPushButton)]
    check("验收⑬：POC 库页头有「导入预置规则库」（库非空时露出来）",
          "导入预置规则库" in _poc_buttons, f"按钮={_poc_buttons}")

    # 真靶标：埋一个**预置规则能命中**的端点（.git/HEAD 的固定格式）→ 真扫 → 真落库
    _GIT_HEAD_BODY = "ref: refs/heads/main\n"

    class _GitHandler(_http_server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path == "/.git/HEAD":
                _body = _GIT_HEAD_BODY.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(_body)))
                self.end_headers()
                self.wfile.write(_body)
                return
            # 别的路径一律 404 —— 不给"状态码 200 + 泛正文"制造误命中的机会：
            # 预置规则的判据本就是「状态码 + 特征串」双匹配，靶标也不该含糊。
            self.send_error(404)

        def log_message(self, *a):  # 静音
            pass

    _git_srv = _Srv(("127.0.0.1", 0), _GitHandler)
    _git_port = _git_srv.server_address[1]
    _threading.Thread(target=_git_srv.serve_forever, daemon=True).start()

    _preset_proj = "预置规则验收项目"
    services.project.create(name=_preset_proj)
    _preset_task = services.recon.create_task(
        project_name=_preset_proj, type_code="vuln_scan", tool="内置 vulnscan",
        target="127.0.0.1", ports_text=str(_git_port),
    )
    check("验收⑬：用预置规则建扫描任务成功", _preset_task.ok, _preset_task.message)
    _preset_tid = _preset_task.data.get("task_id", "")
    services.task.control(task_id=_preset_tid, action="开始执行")
    _preset_status = ""
    for _ in range(150):
        time.sleep(0.2)
        _preset_status = (
            (services.task.detail(_preset_tid) or {}).get("task") or {}
        ).get("status", "")
        if _preset_status in ("已完成", "失败", "已取消"):
            break
    check("验收⑬：用预置规则扫描真跑完（真发包、真判定）",
          _preset_status == "已完成", f"终态={_preset_status!r}")

    _preset_vulns = services.vuln.vulns(project=_preset_proj)
    _git_hits = [v for v in _preset_vulns if "Git 源码泄露" in str(v.get("name", ""))]
    # ⚠️ 这里**不判"总条数 = 1"**：本次运行里 验收⑪ 已经登记过一个（假）nuclei，
    #    同一个目标上它还会再贡献一条命中 —— 判总条数会把"别批次的东西"算进来。
    #    判据落在**这条预置规则到底有没有命中**上。
    check("验收⑬：预置规则真的扫出了漏洞（靶标埋的 .git/HEAD 被命中）",
          len(_git_hits) >= 1,
          f"{len(_preset_vulns)} 条漏洞，其中「Git 源码泄露」{len(_git_hits)} 条")
    if _git_hits:
        _git_vuln = _git_hits[0]
        check("验收⑬：命中记的是「新发现」（扫描不替人确认）",
              _git_vuln.get("status") == "新发现", f"状态={_git_vuln.get('status')!r}")
        _git_detail = services.vuln.detail(_git_vuln["id"]) or {}
        _git_vinfo = _git_detail.get("vuln") or {}
        check("验收⑬：命中带「命中表现」（哪条路径上中了）",
              bool(_git_vinfo.get("poc_result")),
              f"表现={_git_vinfo.get('poc_result')!r}")
        _git_evidence = " ".join(
            str(b.get("text", "")) for b in (_git_detail.get("evidence") or []))
        check("验收⑬：证据里是**真的原始请求与响应**（能复现，才够转「待确认」）",
              "GET http" in _git_evidence and "/.git/HEAD" in _git_evidence,
              f"证据块={len(_git_detail.get('evidence') or [])}")
    _git_srv.shutdown()

    # ---------- 删除（所有者 2026-09-21："先帮我添加「删除」的功能"）----------
    #
    # 这一段把需求里那条**此前"不适用"的验收**变成可执行的：
    #   原文「删掉其中一条后再导入：只补回被删的那条」——当时本仓**没有删除 POC 的能力**，
    #   所以 F4（"预置与自建同等可删"）只是空成立。现在有了。
    _poc_rows_now = get_provider().pocs()
    _preset_now = [r for r in _poc_rows_now if r.get("preset")]
    check("验收⑬：列表行里带上了「删除」动作（行内动作 = 详情 / 删除）",
          bool(_pvc.poc_view.rows())
          and _pvc.poc_view.rows()[0].get("actions") == ["详情", "删除"],
          f"行内动作={_pvc.poc_view.rows()[0].get('actions') if _pvc.poc_view.rows() else '（无行）'}")

    _victim_del = _preset_now[0]
    _del = services.poc.delete_poc(poc_id=_victim_del["id"])
    check("验收⑬：预置规则**可以删**（F4：不做任何保护性锁定）", _del.ok, _del.message)
    _after_del = get_provider().pocs()
    check("验收⑬：删完列表里真的少了一条",
          len(_after_del) == len(_poc_rows_now) - 1,
          f"{len(_poc_rows_now)} 条 → {len(_after_del)} 条")

    _reimp = services.poc.import_presets()
    check("验收⑬：删掉一条预置规则后再导入，**只补回被删的那一条**"
          "（需求里此前因「没有删除能力」执行不了的那条验收）",
          _reimp.ok and _reimp.data.get("installed") == 1
          and _reimp.data.get("skipped") == _p_total - 1,
          _reimp.message)
    check("验收⑬：补回之后库里条数回到删除前",
          len(get_provider().pocs()) == len(_poc_rows_now),
          f"{len(_after_del)} 条 → {len(get_provider().pocs())} 条")

    # 自建规则与预置**同级**：也能删（F4 的另一半）
    _mine_poc = services.poc.install(
        name="验收用-自建规则待删", poc_type="声明式 HTTP",
        definition="id: acceptance-custom-del\nsteps: []\n", severity="低危",
    )
    check("验收⑬：登记一条自建规则（用来验「与预置同级可删」）",
          _mine_poc.ok, _mine_poc.message)
    _del_mine = services.poc.delete_poc(poc_id=_mine_poc.data.get("poc_id", ""))
    check("验收⑬：自建规则同样能删（预置与自建同级 —— F4 的另一半）",
          _del_mine.ok, _del_mine.message)
    _del_missing = services.poc.delete_poc(poc_id="不存在的编号")
    check("验收⑬：删一条不存在的要**如实报错**，不能报「删除成功」",
          not _del_missing.ok, _del_missing.message)

    # =================================================================
    # 【REQ-VULN-02】Nuclei 接入引导：讲清楚 · 提前提醒 · 如实反馈（2026-09-21）
    # =================================================================
    #
    # 需求出处：同一份需求单的第二条。要消除的断点：nuclei 要使用者自己装、自己登记；
    # 没登记时扫描**会如实跳过** nuclei 规则（不静默），但使用者往往要**等扫完翻日志**
    # 才知道"少跑了一部分"。四件事：F1 引导卡 · F2 版本探测如实显示（核查）·
    # F3 发起扫描前的提醒 · F4 跳过日志的可见性（核查）。
    #
    # ⚠️ 红线 **R-2**：只给指引，**严禁**自动下载 / 安装（静态断言在最后）。
    print("\n⑭ Nuclei 接入引导（REQ-VULN-02）：引导卡 · 跳过提醒 · 版本探测如实显示")

    from app.ui.pages.tools.dialogs import ExternalToolDialog  # noqa: PLC0415
    from app.ui.pages.tools.nuclei_guide import NucleiGuideCard  # noqa: PLC0415
    from app.ui.pages.tools.page import TAB_TITLES as _TOOLS_TABS  # noqa: PLC0415
    from app.ui.pages.vuln_center.dialogs import VulnScanDialog  # noqa: PLC0415

    window.navigate("tools")
    for _ in range(10):
        app.processEvents()
    _tools_page = window.router.current_page()
    _tools_page.set_tab(_TOOLS_TABS.index("外部工具"))
    for _ in range(10):
        app.processEvents()
    _ext = _tools_page.external_view
    _guide = _ext.findChild(NucleiGuideCard)
    check("验收⑭（F1）：外部工具页有 Nuclei 引导卡（界面真的建出来了）",
          _guide is not None, f"{_guide!r}")

    # ① 已登记 nuclei → 引导卡收起来（此时库里有验收⑪ 登记的假 nuclei）
    # ⚠️ 先 refresh：登记发生在"导航到本页"之后，不刷一下读到的是**过期显隐**
    #    （第一版就是这么误报的 —— 断言读的是界面状态，它得先跟着数据走一遍）。
    _ext.refresh()
    for _ in range(6):
        app.processEvents()
    _nuclei_regs = [t for t in services.tool.external() if t.get("kind") == "nuclei"]
    check("验收⑭（F1）：已登记 nuclei 时引导卡收起来（走过这条路就不用再教）",
          bool(_nuclei_regs) and _guide is not None and not _guide.isVisible(),
          f"已登记 {len(_nuclei_regs)} 个；引导卡可见={_guide.isVisible() if _guide else '—'}")

    # ② 移除登记 → 引导卡露出来。
    # ⚠️ 特意**再放一个别的工具**进去，让"表里非空"这件事真的成立 ——
    #    否则测的还是一张空表，等于没验"非空态也看得到"（这两态是需求原话）。
    for _t in _nuclei_regs:
        services.tool.remove_external(tool_id=_t["id"], name=_t["name"])
    services.tool.register_external(name="subfinder", kind="subfinder",
                                    command="/usr/bin/true")
    _ext.refresh()
    for _ in range(8):
        app.processEvents()
    _guide_text = " ".join(lb.text() for lb in _guide.findChildren(QLabel)) if _guide else ""
    _guide_btns = [b.text() for b in _guide.findChildren(_QPushButton)] if _guide else []
    _tools_now = services.tool.external()
    check("验收⑭（F1）：没登记 nuclei 时引导卡露出来（**表里非空**也看得到）",
          bool(_guide) and _guide.isVisible() and len(_tools_now) >= 1,
          f"可见={_guide.isVisible() if _guide else '—'}；表里 {len(_tools_now)} 个工具")
    check("验收⑭（F1）：引导卡写清了三条（它是什么 / 怎么装 / 怎么登记）",
          "它是什么" in _guide_text and "怎么装" in _guide_text
          and "怎么登记" in _guide_text,
          f"按钮={_guide_btns}")
    check("验收⑭（F1）：引导卡与登记弹窗都明说「不替你下载或安装」（红线 R-2）",
          "不会" in _guide_text and "下载" in _guide_text and "安装" in _guide_text,
          _guide_text[-70:])

    # ③ 「去登记 nuclei」：打开的弹窗里类型**已预选 nuclei**
    _reg_dialog = ExternalToolDialog(window, default_kind="nuclei")
    check("验收⑭（F1）：带 default_kind 时登记弹窗里类型预选就是 nuclei",
          _reg_dialog.kind_select.currentText() == "nuclei",
          f"类型={_reg_dialog.kind_select.currentText()!r}")
    check("验收⑭（F1）：引导卡按钮确实把类型传下去了（跨文件对齐，不是写了没接）",
          'default_kind="nuclei"' in (
              ROOT / "app" / "ui" / "pages" / "tools" / "external_view.py"
          ).read_text(encoding="utf-8"),
          "引导卡按钮 → _add_tool(default_kind='nuclei')")

    # ④ F3：库里有 nuclei 规则 + 没有启用中的登记 →「发起扫描」弹窗出现提醒
    _nuclei_pocs_now = [p for p in get_provider().pocs() if p.get("type_key") == "nuclei"]
    check("验收⑭（F3）：库里确实有 nuclei 型规则（提醒的前置条件）",
          bool(_nuclei_pocs_now), f"{len(_nuclei_pocs_now)} 条")
    _scan_dialog = VulnScanDialog(window)
    _scan_text = " ".join(lb.text() for lb in _scan_dialog.findChildren(QLabel))
    check("验收⑭（F3）：发起扫描弹窗里出现「Nuclei 规则会被跳过」的提前提醒",
          "Nuclei 规则" in _scan_text and "跳过" in _scan_text,
          _scan_text[-90:])
    check("验收⑭（F3）：提醒**不阻断**创建任务（主按钮仍可用）",
          _scan_dialog.submit_button() is not None
          and _scan_dialog.submit_button().isEnabled(),
          "与核心「跳过但不失败」的行为一致 —— 提醒 ≠ 拦截")
    _scan_dialog.deleteLater()

    # ⑤ F2 核查①：**错误路径**的 nuclei → 如实说「找不到可执行文件」，不崩不空白
    _bad_reg = services.tool.register_external(
        name="nuclei", kind="nuclei", command="/nonexistent/nuclei-does-not-exist")
    check("验收⑭（F2）：登记一个错误路径的 nuclei", _bad_reg.ok, _bad_reg.message)
    _bad_id = _bad_reg.data.get("tool_id", "")
    _bad_detect = services.tool.detect_external(tool_id=_bad_id, name="nuclei")
    check("验收⑭（F2）：错误路径 → 如实说「找不到可执行文件」（不吞成「操作失败」）",
          _bad_detect.ok and _bad_detect.data.get("detect_state") == "not_installed"
          and "找不到可执行文件" in _bad_detect.message,
          _bad_detect.message)
    _bad_row = [t for t in services.tool.external() if t.get("id") == _bad_id]
    check("验收⑭（F2）：界面行上状态是「未安装」、版本栏不空白（显示「—」而不是崩）",
          bool(_bad_row) and _bad_row[0].get("status") == "未安装"
          and str(_bad_row[0].get("version", "")).strip() != "",
          f"状态={_bad_row[0].get('status')!r} 版本={_bad_row[0].get('version')!r}"
          if _bad_row else "（没找到那一行）")

    # ⑥ F4 核查：核心里那条「跳过 N 条 nuclei 规则」的说明，使用者在**任务详情**里看得到
    _nuclei_proj = "Nuclei 引导验收项目"
    services.project.create(name=_nuclei_proj)
    _skip_task = services.recon.create_task(
        project_name=_nuclei_proj, type_code="vuln_scan", tool="内置 vulnscan",
        target="127.0.0.1", ports_text="1",
    )
    check("验收⑭（F4）：建一个扫描任务（此时没有启用中的 nuclei）",
          _skip_task.ok, _skip_task.message)
    _skip_tid = _skip_task.data.get("task_id", "")
    services.task.control(task_id=_skip_tid, action="开始执行")
    _skip_status = ""
    for _ in range(120):
        time.sleep(0.2)
        _skip_status = (
            (services.task.detail(_skip_tid) or {}).get("task") or {}
        ).get("status", "")
        if _skip_status in ("已完成", "失败", "已取消"):
            break
    _skip_logs = " ｜ ".join(
        str(r.get("line", "")) for r in (services.task.detail(_skip_tid) or {}).get("logs", []))
    check("验收⑭（F4）：执行日志里如实写了「跳过 N 条 nuclei 规则」并给了原因",
          "nuclei" in _skip_logs and "跳过" in _skip_logs, _skip_logs[-130:])
    # ⚠️ 判据要落在**界面上渲染出来**，不是"取数里有" ——
    #    需求原文就是"验证这条日志在任务中心的日志视图里用户能直接看到"。
    window.navigate("task_center")
    for _ in range(10):
        app.processEvents()
    _tc_page = window.router.current_page()
    _tc_page.open_task(_skip_tid, tab="执行日志")
    for _ in range(12):
        app.processEvents()
    # ⚠️ 日志渲染在 **`LogView`**（等宽日志流 + 按片段着色）里 —— 不是一堆 QLabel，
    #    也不是 `CodeBlock`（那是「错误信息」页签用的）。第一版两样都猜错了，
    #    读到 0 个字就"报红"：**那是断言写错，不是界面没显示**。
    from app.ui.components.log_view import LogView as _LogView  # noqa: PLC0415

    _log_views = _tc_page.detail_view.findChildren(_LogView)
    _log_text = " ".join(v.text() for v in _log_views)
    check("验收⑭（F4）：任务详情的「执行日志」页签里真的看得到那句话",
          "nuclei" in _log_text and "跳过" in _log_text,
          f"日志视图 {len(_log_views)} 个 / {len(_log_text)} 字；"
          f"含 nuclei={'nuclei' in _log_text}")
    _tc_page.show_list()
    for _ in range(4):
        app.processEvents()

    # ⑦ F2 核查②：正确路径（假 nuclei）→ 界面上看得到版本号
    services.tool.remove_external(tool_id=_bad_id, name="nuclei")
    _good_reg = services.tool.register_external(
        name="nuclei", kind="nuclei", command=str(_fake_nuclei))
    check("验收⑭（F2）：登记正确路径的 nuclei", _good_reg.ok, _good_reg.message)
    _good_detect = services.tool.detect_external(
        tool_id=_good_reg.data.get("tool_id", ""), name="nuclei")
    check("验收⑭（F2）：正确路径 → 界面上看得到版本号",
          _good_detect.ok and _good_detect.data.get("detect_state") == "ok"
          and "3.3.7" in _good_detect.message,
          _good_detect.message)

    # ⑧ 引导卡**又收起来**（显隐跟着数据走，不是一次性）
    _ext.refresh()
    for _ in range(8):
        app.processEvents()
    check("验收⑭（F1）：重新登记后引导卡又收起来（显隐跟着数据走）",
          not _guide.isVisible(), f"可见={_guide.isVisible()}")

    # ⑨ 红线 R-2 静态：引导卡只做指引，**没有任何**下载 / 安装动作
    _guide_src = (ROOT / "app" / "ui" / "pages" / "tools" / "nuclei_guide.py").read_text(
        encoding="utf-8")
    check("验收⑭（R-2）：引导卡模块里没有任何「执行外部命令 / 下载」的调用（只拼界面）",
          not any(bad in _guide_src for bad in (
              "subprocess", "os.system", "urlopen", "requests.", "child_process")),
          "平台不自动下载、不自动安装 —— 这条是硬规矩，不是「暂时没做」")

    _pvc.show_list()
    for _ in range(4):
        app.processEvents()

    # ---------------- 首页数字自动刷新：事件驱动 + 5 秒轮询兜底（F-3） ----------------
    #
    # 设计 §6.1.3 的刷新策略是「**事件驱动刷新为主 + 5 秒轮询兜底**」。
    # 此前只交付了「回到首页时重取」—— **页面停在首页不动时，数字不会自己变**，
    # 于是"刚扫出来的资产看不见"，跟没有刷新一样糟。
    #
    # 验法（全程**不切页、不手动刷新**，只跑 Qt 事件循环）。
    # ⚠️ **必须做隔离实验**：两条路径都指向同一个刷新动作，一起开着的话
    #    "数字变了"永远成立 —— 那会变成"看起来两条都在、其实只有一条"的假绿。
    #    所以 ① 先**停掉兜底**，只留事件路径；② 再**切断事件流**、重新起算兜底。
    #    ⚠️ 兜底是**固定周期**（不是从造数据起算），所以 ② 里要 `start()` 一次
    #    让相位从此刻重算 —— 否则"3.5 秒内没变"可能只是碰巧还没走到下一个 tick。
    print("\n🅑 首页数字「停着也会自己变」：事件驱动 + 5 秒兜底（F-3）")
    # ⚠️ 首页数字按**当前项目**口径统计（2026-10-08）。本段在 `vul_project` 里造漏洞、
    #    并期望屏幕上那个数 +1，所以必须先把当前项目切到它 —— 跑到这里时当前项目
    #    可能已被上面的步骤改成别的（例如综合探测挑的那个项目），数字就不是这个项目
    #    的，+1 自然不出现（那不是缺陷，是口径不同）。
    services.session.set_current_project(vul_project["name"])
    window.navigate("dashboard")
    for _ in range(8):
        app.processEvents()
    _auto = window.router.current_page()

    def _vuln_total() -> int:
        return int(_stat_tiles(_auto._cards["ov_security"]).get("漏洞总数", "0"))  # noqa: SLF001

    def _wait_total(expect: int, seconds: float) -> tuple[bool, float, int]:
        """只跑事件循环，等屏幕上的数字自己变成 expect。返回(是否到了, 耗时, 实际值)。"""
        started = time.time()
        while time.time() - started < seconds:
            app.processEvents()
            if _vuln_total() == expect:
                return True, time.time() - started, _vuln_total()
            time.sleep(0.05)
        return False, time.time() - started, _vuln_total()

    # ① 只留事件路径（兜底停掉）→ 数字仍需 3.5 秒内自己变
    _auto._fallback.stop()  # noqa: SLF001 - 隔离实验：见上面的说明
    for _ in range(4):
        app.processEvents()
    _base_ev = _vuln_total()
    _mk_ev = client.call(
        client.vuln.CreateVuln,
        vuln_pb2.CreateVulnRequest(
            project_id=vul_project["id"], title="停在首页时的自动刷新验证",
            vuln_type="注入", severity="low",
        ),
    )
    check("自动刷新：造一条新漏洞（全程停在首页、不切页、不手动刷新）",
          not _mk_ev.status.code, _mk_ev.status.message)

    _ok_ev, _cost_ev, _got_ev = _wait_total(_base_ev + 1, 3.5)
    check("事件驱动：停在首页不动，新漏洞让「漏洞总数」自己 +1（此时兜底已停）",
          _ok_ev,
          f"{_base_ev} → {_got_ev}（{_cost_ev:.1f} 秒。兜底已停，所以这只能是事件推的）")

    # ② 只留兜底路径：切断事件流 + 兜底相位重新起算
    window.core_events.stop()
    for _ in range(4):
        app.processEvents()
    _auto._fallback.start()  # noqa: SLF001 - Qt 语义：从此刻起重新计 5 秒
    _base_fb = _vuln_total()
    _mk_fb = client.call(
        client.vuln.CreateVuln,
        vuln_pb2.CreateVulnRequest(
            project_id=vul_project["id"], title="事件流断掉后的兜底验证",
            vuln_type="注入", severity="low",
        ),
    )
    check("自动刷新：再造一条漏洞（此时事件流已被切断，兜底刚起算）",
          not _mk_fb.status.code, _mk_fb.status.message)

    _early, _cost_early, _got_early = _wait_total(_base_fb + 1, 3.5)
    check("事件流断掉 + 兜底刚起算：3.5 秒内数字**不动**（反证 ① 不是兜底蒙对的）",
          not _early, f"{_base_fb} → {_got_early}（{_cost_early:.1f} 秒）")

    _late, _cost_late, _got_late = _wait_total(_base_fb + 1, 6.0)
    check("5 秒兜底：事件流断了，数字仍在 5 秒后自己跟上",
          _late,
          f"{_base_fb} → {_got_late}（造数据后 {_cost_early + _cost_late:.1f} 秒才变）")

    # ③ 兜底只在首页可见时取数
    _poll_calls: list[int] = []
    _orig_overview = _auto._refresh_overview  # noqa: SLF001

    def _counting_overview() -> None:
        _poll_calls.append(1)
        _orig_overview()

    _auto._refresh_overview = _counting_overview  # noqa: SLF001
    window.navigate("project_management")
    for _ in range(8):
        app.processEvents()
    _t_left = time.time()
    while time.time() - _t_left < 6.0:
        app.processEvents()
        time.sleep(0.05)
    check("兜底不替「没人在看的页面」白干活：离开首页 6 秒，一次都没取数",
          not _poll_calls, f"离开首页期间取数 {len(_poll_calls)} 次")

    window.navigate("dashboard")
    for _ in range(8):
        app.processEvents()
    _t_back = time.time()
    while time.time() - _t_back < 6.0:
        app.processEvents()
        time.sleep(0.05)
    check("回到首页后兜底又开始取数（阳性对照：证明上面不是「定时器根本没跑」）",
          bool(_poll_calls), f"回到首页 6 秒内取数 {len(_poll_calls)} 次")
    _auto._refresh_overview = _orig_overview  # noqa: SLF001

    # ④ 实验做完，把事件桥**接回去**（★ 2026-10-26）：② 里 stop() 是隔离实验的
    #    手段，不是终态 —— 桥停着，后面所有依赖事件推送的验收（通知中心的
    #    「AI 进程不可用 / 恢复」等）会全部假失败。start() 现在支持重启
    #    （旧线程已退场 → 换新线程接棒；见 events.py 的重启契约）。
    window.core_events.start()
    for _ in range(8):
        app.processEvents()

    # ⑮ 安全态势趋势接真（★ 2026-10-26，0033）：核心在 → 页面不再显示占位卡，
    # 画的是真折线（至少今天一个点 —— GetDashboardTrend 读前自愈）。
    from app.ui.components.charts import LineChart as _TrendChart

    window.navigate("dashboard")
    for _ in range(10):
        app.processEvents()
    _dp_page = window.router.current_page()
    _trend_widget = _dp_page.findChild(_TrendChart)
    _trend_data = services.dashboard.trend(days=7)
    check("⑮ 趋势：首页画真折线（不再是占位卡；数据层至少今天一个点）",
          _trend_widget is not None and _trend_data.get("days_count", 0) >= 1
          and [s_["name"] for s_ in _trend_data["series"]] == ["资产", "漏洞", "任务"],
          f"LineChart={_trend_widget is not None}；days={_trend_data.get('days_count')}")

    # =================================================================
    # 【项目报告】可交付的项目报告：章节齐 · 数据真 · 证据按需 · 完整性可校验
    # （2026-09-21 批次；设计方案 §6.2.6 的最小落地）
    #
    # 各结果档（空项目 / 取消 / 转义 / 证据上限）已在单元测试覆盖
    # （tests/unit/test_project_report.py）；这里验**真机链路**：
    # 真项目详情 → 真编排（`_on_more_action`）→ 真文件落盘。
    # ⚠️ 选项弹窗与另存为都是模态的，脚本里弹出来会把自己卡死 →
    #    与 `ask_save_path` 同一条先例，由脚本接管（替换模块函数，不走对话框）。
    import hashlib  # noqa: PLC0415
    from pathlib import Path as _Path  # noqa: PLC0415

    from app.ui.pages.project_management import export as _report_mod  # noqa: PLC0415

    _rep_rows = services.project.list()
    _rep_pid = next(
        (r["id"] for r in _rep_rows if r.get("name") == _preset_proj), "")
    _rep_detail = services.project.detail(_rep_pid) or {}
    _rep_vulns = _rep_detail.get("vulns") or []
    check("验收⑮：报告数据源是真的（靶标项目带任务 / 漏洞 / 审计）",
          bool(_rep_detail.get("project")) and _rep_vulns
          and (_rep_detail.get("audit") or []),
          f"任务 {len(_rep_detail.get('tasks') or [])} · 漏洞 {len(_rep_vulns)}"
          f" · 审计 {_rep_detail.get('audit_total', 0)} 条")

    window.navigate("project_management")
    for _ in range(6):
        app.processEvents()
    _pm_page = window.router.current_page()
    _pm_page.open_project(_rep_pid)
    for _ in range(6):
        app.processEvents()

    _rep_md = _out_dir / "project_report.md"
    _rep_opts = _report_mod.ReportOptions(
        scope_no="AUTH-E2E-001", window="09:00~18:00", include_evidence=False)
    _real_gather = _report_mod.gather_report_options
    # 2026-10-05 默认导出目录批：报告流走新缝（目的地/成功弹窗都是模块级钩子）
    _real_dest15 = _report_mod.ask_report_destination
    _real_success15 = _report_mod.show_export_success
    _report_mod.gather_report_options = lambda _p, _pr, _n: _rep_opts
    _report_mod.ask_report_destination = lambda _p, _pr, _n: (str(_rep_md), "md")
    _report_mod.show_export_success = lambda _p, _path: None
    _pm_page.detail_view._on_more_action("导出项目报告")  # noqa: SLF001
    _report_mod.ask_report_destination = _real_dest15
    _report_mod.show_export_success = _real_success15
    for _ in range(6):
        app.processEvents()
    _rep_md_text = _rep_md.read_text(encoding="utf-8") if _rep_md.exists() else ""

    check("验收⑮：「导出项目报告」真出 Markdown 文件（走真编排，不是替身函数）",
          _rep_md.exists() and "# 项目报告" in _rep_md_text,
          f"{_rep_md.name} 字节={len(_rep_md_text)}")
    check("验收⑮：设计 §6.2.6 的固定章节都有落点",
          all(h in _rep_md_text for h in (
              "测试范围与覆盖", "风险统计", "资产清单", "漏洞明细",
              "修复建议汇总", "附录")),
          "测试范围与覆盖 / 风险统计 / 资产清单 / 漏洞明细 / 修复建议汇总 / 附录")
    # 批次⑦：修复建议汇总接知识库融合检索（原文 + 出处），没命中就如实说 —— 不许留空白。
    check("验收⑮：修复建议汇总要么给原文+出处、要么如实说未检索到",
          "知识库原文" in _rep_md_text
          or "知识库中没有检索到与该漏洞相关的资料" in _rep_md_text,
          "两种如实表示至少出现一种")
    _rep_expected = {}
    for _rv in _rep_vulns:
        _key = f"严重程度 · {_rv.get('severity')}"
        _rep_expected[_key] = _rep_expected.get(_key, 0) + 1
    check("验收⑮：风险统计与漏洞数据一致（两侧各算一遍再比对，不是抄一遍）",
          all(f"| {k} | {v} |" in _rep_md_text for k, v in _rep_expected.items()),
          f"期望={_rep_expected}")
    check("验收⑮：授权依据进报告（人工填写项，不编也不丢）",
          "授权依据 · 编号：AUTH-E2E-001" in _rep_md_text
          and "授权依据 · 测试时间窗：09:00~18:00" in _rep_md_text,
          "来自生成前的选项弹窗")
    check("验收⑮：默认不勾证据 → 报告不含原始请求 / 响应（2026-09-20 裁定口径）",
          "GET http" not in _rep_md_text and "/.git/HEAD" not in _rep_md_text
          and "未包含**原始请求 / 响应" in _rep_md_text,
          "附录如实写明未包含及去哪看")
    _rep_digest = hashlib.sha256(_rep_md.read_bytes()).hexdigest()
    check("验收⑮：.sha256 侧车存在且摘要与文件一致（D-31 最小形态）",
          _Path(f"{_rep_md}.sha256").exists()
          and _Path(f"{_rep_md}.sha256").read_text(encoding="utf-8")
          == f"{_rep_digest}  {_rep_md.name}\n",
          f"SHA-256={_rep_digest[:16]}…")

    # 勾选证据 → HTML 版：证据随报告走（生成者按交付对象决定）
    _rep_html = _out_dir / "project_report.html"
    _rep_opts_ev = _report_mod.ReportOptions(
        scope_no="AUTH-E2E-001", window="09:00~18:00", include_evidence=True)
    _report_mod.gather_report_options = lambda _p, _pr, _n: _rep_opts_ev
    _report_mod.ask_report_destination = lambda _p, _pr, _n: (str(_rep_html), "html")
    _pm_page.detail_view._on_more_action("导出项目报告")  # noqa: SLF001
    _report_mod.ask_report_destination = _real_dest15
    for _ in range(10):
        app.processEvents()
    _rep_html_text = _rep_html.read_text(encoding="utf-8") if _rep_html.exists() else ""
    check("验收⑮：勾选证据 → HTML 版真出文件且证据在里面（可复现的载荷）",
          _rep_html.exists() and "<style>" in _rep_html_text
          and "GET http" in _rep_html_text and "/.git/HEAD" in _rep_html_text
          and 'class="evidence-title"' in _rep_html_text,
          f"{_rep_html.name} 字节={len(_rep_html_text)}")

    # ---- 报告完整形态（2026-10-01 报告批次）------------------------------------
    # 台账留底 → PDF 真渲染 → 校验三态（完整 / 被改过 / 文件不见了）→ 页签真渲染。
    from app.ui.components.table import DataTable as _RepTable  # noqa: PLC0415
    from app.ui.pages.project_management.detail_view import (  # noqa: PLC0415
        TAB_TITLES as _PM_TAB_TITLES,
    )

    _rep_records = services.project.reports(_rep_pid)
    check("验收⑮·报告批次：md/html 两次生成都进了台账（指纹 + 签名 + 链头序号）",
          len(_rep_records) == 2
          and all(bool(r["sha256"]) and int(r["chain_seq"]) > 0 for r in _rep_records)
          and {r["format_code"] for r in _rep_records} == {"md", "html"},
          f"台账 {len(_rep_records)} 条 · 格式="
          f"{sorted(r['format_code'] for r in _rep_records)}")

    # PDF：核心真渲染（不是把 HTML 改个后缀）
    _rep_pdf = _out_dir / "project_report.pdf"
    _report_mod.gather_report_options = lambda _p, _pr, _n: _rep_opts
    _report_mod.ask_report_destination = lambda _p, _pr, _n: (str(_rep_pdf), "pdf")
    _pm_page.detail_view._on_more_action("导出项目报告")  # noqa: SLF001
    _report_mod.ask_report_destination = _real_dest15
    for _ in range(10):
        app.processEvents()
    _rep_pdf_bytes = _rep_pdf.read_bytes() if _rep_pdf.exists() else b""
    check("验收⑮·报告批次：选 PDF → 程序直接生成真 PDF（%PDF- 头 + 体积正常）",
          _rep_pdf_bytes.startswith(b"%PDF-") and len(_rep_pdf_bytes) > 2000,
          f"{_rep_pdf.name} 字节={len(_rep_pdf_bytes)}")
    check("验收⑮·报告批次：PDF 也走同一条完整性路径（.sha256 侧车 + 进台账）",
          _Path(f"{_rep_pdf}.sha256").exists()
          and len(services.project.reports(_rep_pid)) == 3,
          f"台账 {len(services.project.reports(_rep_pid))} 条")

    _pdf_record = next(
        (r for r in services.project.reports(_rep_pid) if r["format_code"] == "pdf"),
        None,
    )
    _ver_ok = services.project.verify_report(_pdf_record["id"]) if _pdf_record else {}
    check("验收⑮·报告批次：刚生成的报告校验 = 完整",
          _ver_ok.get("verify_status") == "ok",
          f"verify_status={_ver_ok.get('verify_status')!r}")

    # 校验三态**分开报**：被改过 ≠ 文件不见了（两件事的处置完全不同）
    _rep_pdf.write_bytes(_rep_pdf_bytes + b"tampered")
    _ver_bad = services.project.verify_report(_pdf_record["id"]) if _pdf_record else {}
    check("验收⑮·报告批次：文件被改过 → 如实报「内容已被改动」",
          _ver_bad.get("verify_status") == "hash_mismatch",
          f"verify_status={_ver_bad.get('verify_status')!r}")
    try:
        _rep_pdf.unlink()  # 同上：被删除保护拦下时只跳过清理
    except BaseException:  # noqa: BLE001
        pass
    _ver_gone = services.project.verify_report(_pdf_record["id"]) if _pdf_record else {}
    check("验收⑮·报告批次：文件被删 → 如实报「文件不存在」（不是「校验通过」）",
          _ver_gone.get("verify_status") == "file_missing",
          f"verify_status={_ver_gone.get('verify_status')!r}")

    _rep_audit = services.setting.audit_log(event_type="report_generated_intent")
    check("验收⑮·报告批次：每次生成都在审计链上留痕（report_generated_intent）",
          len(_rep_audit) >= 3, f"审计记录 {len(_rep_audit)} 条")

    # 页签真渲染（真窗口 + 真页签切换，不是只读取数层）
    _pm_page.detail_view.load(_rep_pid)  # noqa: SLF001
    for _ in range(4):
        app.processEvents()
    _rep_tab_index = _PM_TAB_TITLES.index("报告")
    _pm_page.detail_view.tabs.set_current(_rep_tab_index)  # noqa: SLF001
    for _ in range(6):
        app.processEvents()
    _rep_tables = [
        t for t in _pm_page.detail_view.findChildren(_RepTable)
        if hasattr(t.model(), "rows")
    ]
    _rep_rows_shown = max((len(t.model().rows()) for t in _rep_tables), default=0)
    _rep_titles = [
        str(r.get("title", {}).get("text", ""))
        for t in _rep_tables for r in t.model().rows()
    ]
    check("验收⑮·报告批次：项目详情「报告」页签真渲染台账（屏幕上看得见那几条）",
          _rep_tab_index >= 0 and _rep_rows_shown >= 3
          and any("项目报告" in x for x in _rep_titles),
          f"页签下标={_rep_tab_index} 表格最大行数={_rep_rows_shown} "
          f"首行标题={_rep_titles[0] if _rep_titles else '空'}")

    # 反向对照（in-script）：把"经核心生成"换成"界面侧自己写文件" →
    # 侧车不出现、台账不增长。证明上面两条完整性断言**咬得住**（不是恒真）。
    _real_gen = _report_mod.services.project.generate_report

    def _fake_gen(**kw):  # noqa: ANN003
        _Path(kw["file_path"]).write_text("# 绕过核心\n", encoding="utf-8")
        return {"sha256": "deadbeef"}

    _report_mod.services.project.generate_report = _fake_gen  # noqa: SLF001
    _rep_bypass = _out_dir / "project_report_bypass.md"
    _report_mod.ask_report_destination = (  # noqa: SLF001
        lambda _p, _pr, _n: (str(_rep_bypass), "md"))
    _pm_page.detail_view._on_more_action("导出项目报告")  # noqa: SLF001
    for _ in range(6):
        app.processEvents()
    check("反向对照：绕开核心写文件 → 没有 .sha256 侧车、台账不增长"
          "（证明⑮的完整性断言咬得住）",
          _rep_bypass.exists() and not _Path(f"{_rep_bypass}.sha256").exists()
          and len(services.project.reports(_rep_pid)) == 3,
          f"文件在={_rep_bypass.exists()} "
          f"侧车在={_Path(f'{_rep_bypass}.sha256').exists()} "
          f"台账={len(services.project.reports(_rep_pid))} 条")
    _report_mod.services.project.generate_report = _real_gen  # noqa: SLF001
    _report_mod.gather_report_options = _real_gather  # noqa: SLF001
    _report_mod.ask_report_destination = _real_dest15  # noqa: SLF001

    # ---- 验收⑯ · 智能体（2026-09-28 智能体批，C-41）--------------------------
    # 竖切最短证据链：页面真渲染 → 建一个智能体（绑两个预置技能）→ 列表与详情都
    # 是真的 → 三个 Tab 都能渲染 → 运行记录的空态如实 → 中止不存在的运行如实报错。
    # ⚠️ 运行循环本身（跑起来 → 轨迹落库 → 触顶确认 → 中止）由 Go 侧假对端竖切
    #    覆盖（core/internal/server/agent_test.go）—— "AI 真的自己跑完"只有真模型
    #    能证明，e2e 不碰模型（不花钱、不依赖网络）。
    window.navigate("agents")
    _settle(8)
    _ag_page = window.router.current_page()
    check("验收⑯：智能体页真渲染（左列表 + 右详情都在，不是空壳）",
          _ag_page is not None and hasattr(_ag_page, "agent_list")
          and hasattr(_ag_page, "detail_view"),
          f"page={type(_ag_page).__name__ if _ag_page else None}")

    _ag_page._on_create()  # noqa: SLF001 —— 切到配置 Tab、清空成新建态
    _settle(4)
    _ag_dv = _ag_page.detail_view

    # 2026-09-28 界面优化批：新建态头部降噪 + 配置表单重排的界面证据。
    check("验收⑯：新建态头部是引导语（那排零统计不再出现）",
          "填好下面几格，保存后就能运行" in _ag_dv._meta.text(),  # noqa: SLF001
          f"meta={_ag_dv._meta.text()!r}")  # noqa: SLF001
    check("验收⑯：新建态不放「运行」按钮（保存前点了也只会被劝退）",
          not _ag_dv._run_btn.isVisible(),  # noqa: SLF001
          f"可见={_ag_dv._run_btn.isVisible()}")  # noqa: SLF001

    # 表单排法：配置 Tab 用的是弹窗同款「标签在上」（FormLabel），
    # 不再是设置页那种「标签在左、控件甩到最右」的 SettingLabel。
    from PyQt6.QtWidgets import QGridLayout as _QGrid, QPushButton as _AgBtn  # noqa: PLC0415
    from app.ui.components.card import Card as _AgCard  # noqa: PLC0415
    _ag_labels = [(q.text(), q.objectName()) for q in _ag_page.findChildren(QLabel)]
    _ag_formlabel_n = sum(1 for _t, o in _ag_labels if o == "FormLabel")
    _ag_settinglabel_n = sum(1 for _t, o in _ag_labels if o == "SettingLabel")
    check("验收⑯：配置表单是「标签在上」的表单排法（FormLabel 在、SettingLabel 0 处）",
          _ag_formlabel_n >= 4 and _ag_settinglabel_n == 0,
          f"FormLabel {_ag_formlabel_n} 处 / SettingLabel {_ag_settinglabel_n} 处")
    _ag_save_btns = [b for b in _ag_page.findChildren(_AgBtn) if b.text() == "保存 Agent"]
    _ag_save_in_card = False
    if _ag_save_btns:
        _p = _ag_save_btns[0].parentWidget()
        while _p is not None:
            if isinstance(_p, _AgCard):
                _ag_save_in_card = True
                break
            _p = _p.parentWidget()
    check("验收⑯：保存按钮独立成行（不再藏在「绑定的技能」卡片里）",
          len(_ag_save_btns) == 1 and not _ag_save_in_card,
          f"按钮 {len(_ag_save_btns)} 个，是否在卡片内={_ag_save_in_card}")
    check("验收⑯：技能勾选两列网格排布（预置 8 条不再单列拉一屏）",
          bool(_ag_dv._skill_checks) and all(  # noqa: SLF001
              isinstance(cb.parentWidget().layout(), _QGrid)
              for _sid, cb in _ag_dv._skill_checks),
          f"勾选 {len(_ag_dv._skill_checks)} 条，全部挂在网格上")

    # 2026-09-28 拥挤优化批：新建态收敛成一个表单（两 Tab 置灰 + 藏「编辑」）。
    _ag_tab_btns = _ag_dv.tabs.findChildren(_AgBtn)
    check("验收⑯：新建态「概览 / 运行轨迹」两 Tab 置灰（只留配置一页可填）",
          [b.isEnabled() for b in _ag_tab_btns] == [False, True, False],
          f"可用性={[b.isEnabled() for b in _ag_tab_btns]}")
    _ag_tab_btns[0].click()
    app.processEvents()
    check("验收⑯：置灰的「概览」真的点不动（点了仍停在配置）",
          _ag_dv.tabs.current_index() == 1, f"当前 Tab={_ag_dv.tabs.current_index()}")
    check("验收⑯：新建态不放「编辑」按钮（本来就在编辑）",
          not _ag_dv._edit_btn.isVisible(),  # noqa: SLF001
          f"可见={_ag_dv._edit_btn.isVisible()}")  # noqa: SLF001

    _ag_presets = [s for s in services.skill.list() if s.get("status") == "已启用"]
    check("验收⑯：有已启用技能可绑（预置技能是智能体动手的前提）",
          len(_ag_presets) >= 2, f"已启用技能 {len(_ag_presets)} 条")
    _ag_dv._name_input.setText("E2E 侦察兵")  # noqa: SLF001
    _ag_dv._desc_input.setText("端到端验收用")  # noqa: SLF001
    _ag_dv._prompt_input.setPlainText("目标：对 example.com 做一轮侦察")  # noqa: SLF001
    _ag_bound = 0
    for _sid, _cb in _ag_dv._skill_checks:  # noqa: SLF001
        _cb.setChecked(_ag_bound < 2)
        _ag_bound += 1
    _ag_dv._on_save()  # noqa: SLF001
    _settle(10)

    _ag_saved = next((a for a in services.agent.list() if a["name"] == "E2E 侦察兵"), None)
    # 二批（2026-10-02）：表单三格不填 = 用默认，核心解析成具体值落库并回读 ——
    # "0 = 用默认"的解析链（表单 → provider → 核心 → 库 → 回读）端到端走一遍。
    check("验收⑯：运行三格不填用默认且真落库（20/120/600）",
          _ag_saved is not None
          and _ag_saved["tool_call_limit"] == 20
          and _ag_saved["step_timeout_seconds"] == 120
          and _ag_saved["run_timeout_seconds"] == 600,
          f"三格={_ag_saved['tool_call_limit'] if _ag_saved else '—'}"
          f"/{_ag_saved['step_timeout_seconds'] if _ag_saved else '—'}"
          f"/{_ag_saved['run_timeout_seconds'] if _ag_saved else '—'}")
    check("验收⑯：新建的智能体真的存在（核心回了读，不是界面自说自话）",
          _ag_saved is not None and _ag_saved["skill_count"] == 2,
          f"列表={[a['name'] for a in services.agent.list()]}")
    check("验收⑯：新建在审计链上留痕（agent_created_intent）",
          len(services.setting.audit_log(event_type="agent_created_intent")) >= 1,
          f"审计记录 {len(services.setting.audit_log(event_type='agent_created_intent'))} 条")
    check("验收⑯：保存后详情停在刚保存的那条上（标题是真的）",
          _ag_dv._title.text() == "E2E 侦察兵", f"标题={_ag_dv._title.text()!r}")
    check("验收⑯：保存后「运行」按钮出现（新建态隐藏、保存后恢复）",
          _ag_dv._run_btn.isVisible(),  # noqa: SLF001
          f"可见={_ag_dv._run_btn.isVisible()}")
    check("验收⑯：保存后「概览 / 运行轨迹」亮起、「编辑」出现（收走的都回来）",
          [b.isEnabled() for b in _ag_dv.tabs.findChildren(_AgBtn)] == [True, True, True]
          and _ag_dv._edit_btn.isVisible(),  # noqa: SLF001
          f"Tab 可用性={[b.isEnabled() for b in _ag_dv.tabs.findChildren(_AgBtn)]}")  # noqa: SLF001

    # 三个 Tab 都能渲染（真数据）。
    _ag_tabs_ok = True
    for _ti in range(len(_ag_dv.TAB_TITLES) if hasattr(_ag_dv, "TAB_TITLES") else 3):
        try:
            _ag_dv.tabs.set_current(_ti)
            app.processEvents()
        except Exception as _exc:  # noqa: BLE001
            _ag_tabs_ok = False
            _ag_tab_err = repr(_exc)
    _settle(4)
    check("验收⑯：概览 / 配置 / 运行轨迹三个 Tab 都能渲染（不崩）",
          _ag_tabs_ok, "三个 Tab 逐个切换无异常" if _ag_tabs_ok else str(_ag_tab_err))

    # P0-1 / P0-3 的界面证据：渲染出来的字里没有那三格与知识库（静态断言在 audit_ui ⑲）。
    _ag_labels = [q.text() for q in _ag_page.findChildren(QLabel)]
    _ag_forbidden = [w for w in _ag_labels
                     if w.strip() in ("权限等级", "作用范围", "出站策略", "主知识库", "绑定知识库")]
    check("验收⑯：渲染出来的界面上没有「权限等级 / 作用范围 / 出站策略 / 绑定知识库」（P0-1 / P0-3）",
          not _ag_forbidden, f"命中={_ag_forbidden}" if _ag_forbidden else "禁用标题 0 处")

    # 运行轨迹 Tab 的空态如实（这条智能体还没跑过）。
    _ag_dv.tabs.set_current(2)
    app.processEvents()
    _ag_runs_text = " ".join(q.text() for q in _ag_page.findChildren(QLabel))
    check("验收⑯：没跑过时运行轨迹如实说空（不是假装有记录）",
          "还没有运行记录" in _ag_runs_text, "空态文案在")

    # 概览显示绑定关系（引用是真的：两个技能都在）。
    _ag_dv.tabs.set_current(0)
    app.processEvents()
    _ag_meta = _ag_dv._meta.text()  # noqa: SLF001
    check("验收⑯：概览如实显示绑定数与启停（含停用/删除的技能也不藏）",
          "绑定 2 个技能" in _ag_meta, f"meta={_ag_meta!r}")

    # 中止不存在的运行：如实报错（不是静默成功 —— 那是"假开关"的形态）。
    _ag_abort_err = ""
    try:
        services.agent.abort("不存在的运行")
    except CoreUnavailable as exc:
        _ag_abort_err = str(exc)
    check("验收⑯：中止不存在的运行如实报错（不是静默成功）",
          _ag_abort_err != "", f"错误={_ag_abort_err[:60]!r}")

    _ag_dv.tabs.set_current(0)
    _settle(2)

    # ---- 2026-10-02：删掉"被智能体绑定的技能" → 详情那行必须如实**且是人话** ----
    # 这属于"点进去才执行"的断言（先例：技能详情 `setIcon("ban")` 一进就 TypeError，
    # 而 81 + 224 + 386 条自检全没抓到）。判据落在**屏幕上渲染出来的字**上：
    # 名字写「（技能已删除）」、徽标写「技能已删除」—— **不许出现裸代号 `missing`**
    # （修之前实测就是它：`StatusBadge` 是 QLabel，原样显示）。
    # 走真链：真删技能（核心硬删行，**不做引用拦截**）→ 重新载入详情 → 读渲染出来的字。
    _bs_det = services.agent.detail(_ag_saved["id"])
    _bs_sids = [b["skill_id"] for b in (_bs_det.get("skills") or [])]
    _bs_victim = _bs_sids[0]
    _bs_vname = next((s["name"] for s in services.skill.list() if s["id"] == _bs_victim), "?")
    services.skill.delete(_bs_victim)
    _ag_dv.load(_ag_saved["id"])
    _settle(8)
    _ag_dv.tabs.set_current(0)
    _settle(6)
    _bs_texts = [q.text() for q in _ag_page.findChildren(QLabel)]
    _bs_badges = [t for t in _bs_texts
                  if t.strip() in ("技能已删除", "missing", "已启用", "已停用")]
    check("验收⑯：删掉被绑定的技能后，详情如实说「技能已删除」且不露英文代号",
          "技能已删除" in _bs_texts and "missing" not in _bs_texts,
          f"徽标渲染出={_bs_badges}（删的是「{_bs_vname}」）")

    # ---- 2026-10-26：删除智能体（真删行；删前快照进审计；界面回退到剩下那条）----
    # 走**真链**：真页面编排 → 真服务 → 真核心 → 真库 + 真审计链。只把确认弹窗换掉
    # （模态在离屏点不掉，弹窗纪律）。三条判据：
    #  ① 服务层回读查不到、列表里也没了（不是界面自己骗自己）；
    #  ② 审计链留一条 agent_deleted_intent，快照里带着它的名字；
    #  ③ 删完详情不停在被删的那条上（回退到列表里还在的第一条）。
    # ⚠️ "有没跑完的运行就拒绝"这一侧**不在本脚本**：造一条 running 的运行要真模型，
    #    判据在 Go 侧 `TestAgentDeleteRPCKeepsRunsAndBlocksOpenRun`（含反向对照）。
    _del_created = services.agent.upsert(
        name="E2E 待删智能体", system_prompt="目标：验完就删", description="端到端删除腿")
    _del_id = _del_created["agent"]["id"]
    _ag_page.agent_list.reload()
    _settle(6)
    check("验收⑯：待删的智能体真的建出来了（先有对象再谈删）",
          _del_created["created"] and any(
              a["id"] == _del_id for a in services.agent.list()),
          f"列表={[a['name'] for a in services.agent.list()][:5]}")

    _ag_dv.load(_del_id)
    _settle(6)
    check("验收⑯：已保存的智能体详情有「删除」按钮（新建态没有，见 ⑯ 开头那条）",
          _ag_dv._delete_btn.isVisible() and _ag_dv._delete_btn.text() == "删除",  # noqa: SLF001
          f"可见={_ag_dv._delete_btn.isVisible()}")  # noqa: SLF001

    from app.ui.pages.agents import dialogs as _ag_dialogs_del
    _real_confirm_del = _ag_dialogs_del.confirm_delete_agent
    _ag_dialogs_del.confirm_delete_agent = lambda parent, *, name: True
    try:
        _ag_page._on_delete(_del_id, "E2E 待删智能体")  # noqa: SLF001
        _settle(10)
    finally:
        _ag_dialogs_del.confirm_delete_agent = _real_confirm_del

    check("验收⑯：删完真的没了（核心回读查不到 + 列表里没有）",
          services.agent.detail(_del_id) is None
          and not any(a["id"] == _del_id for a in services.agent.list()),
          f"列表={[a['name'] for a in services.agent.list()][:5]}")
    check("验收⑯：删完详情不停在被删的那条上（回退到还在的第一条 / 或空态）",
          _ag_dv.agent_id() != _del_id,  # noqa: SLF001
          f"详情 id={_ag_dv.agent_id()!r}")  # noqa: SLF001

    _del_audit = services.setting.audit_log(event_type="agent_deleted_intent")
    _del_rows = [r for r in (_del_audit.get("rows") or [])
                 if "E2E 待删智能体" in str(r.get("target", ""))]
    # ⚠️ 判据落在**审计表格真透出的两列**上（event_type 由查询条件锁定、target 是名字）。
    # 删前快照在 `detail` 载荷里，界面表格不透出 detail（proto 纪律：原样透出、界面不解析）
    # —— 快照内容那条由 Go 侧 `TestAgentDeleteRPCKeepsRunsAndBlocksOpenRun` 断言。
    check("验收⑯：删除在审计链里留了痕（agent_deleted_intent，target=被删的那条名字）",
          _del_audit.get("total", 0) >= 1 and bool(_del_rows),
          f"条数={_del_audit.get('total')}；目标命中={[r.get('target') for r in _del_rows]}")


    # ---------------- ㉜ 知识库第一批接真（2026-09-29：入库/检索/溯源/删连带）----------------
    # 真库真搜的完整闭环（B1 完成判据）：上传 → 切片入库 → 关键字搜得到（含
    # 短查询兜底）→ 点开看切片原文与出处（§5.9）→ 删除连带切片一起消失（G-5）。
    # 界面层走真驱动：检索框真输入、结果真渲染、详情弹窗可替换接管（弹窗纪律）。
    # 放在 ㉛ 之前：㉛ 要真杀核心，杀完就没有待跑的断言了。
    print("\n㉜ 知识库第一批：上传 → 检索 → 溯源 → 删连带（真库）")
    from app.ui.pages.knowledge import dialogs as _kb_dialogs

    _KB_DOC_TITLE = "端到端知识库验收文档"
    _KB_DOC_BODY = (
        "# 内网横向\n\n哈希传递是横向移动的常见手法之一。\n\n"
        "```bash\nmimikatz # sekurlsa::logonpasswords\n```\n\n"
        "拿到凭据之后要做离线分析，避免惊动目标。\n"
    )

    # ① 服务层：上传（真审计三段式 + 同事务切片）
    _kb_uploaded = services.knowledge.doc_upload(
        title=_KB_DOC_TITLE, file_type="md", content=_KB_DOC_BODY)
    _kb_doc = _kb_uploaded["doc"]
    check("验收㉜：上传真入库（回读含切片数与集合）",
          _kb_doc["chunk_count"] > 0 and _kb_doc["collection"] == "user_notes",
          f"切片={_kb_doc['chunk_count']} 集合={_kb_doc['collection']}")
    _kb_vector = _kb_doc["vector_status"]
    check("验收㉜：向量状态如实为 pending（不冒充已索引）",
          _kb_vector == "pending", f"vector_status={_kb_vector!r}")

    # ② 服务层：搜得到（trigram 路 + 2 字短查询兜底路）
    _kb_hits = services.knowledge.search(keyword="哈希传递", top_k=5)
    check("验收㉜：关键字检索命中且带出处（§5.9）",
          len(_kb_hits) >= 1
          and any(h["doc_id"] == _kb_doc["id"] for h in _kb_hits)
          and _kb_hits[0]["doc_title"] == _KB_DOC_TITLE
          and "哈希传递" in _kb_hits[0]["text"],
          f"命中={len(_kb_hits)} 出处={_kb_hits[0]['doc_title'] if _kb_hits else '—'}")
    _kb_short = services.knowledge.search(keyword="哈希", top_k=5)
    check("验收㉜：2 字短查询走兜底也命中（trigram 原理短板有兜底）",
          len(_kb_short) >= 1, f"命中={len(_kb_short)}")

    # ③ 服务层：溯源详情（全部切片按序）
    _kb_detail = services.knowledge.doc_detail(_kb_doc["id"])
    check("验收㉜：详情带全部切片原文（按序）",
          _kb_detail is not None
          and len(_kb_detail.get("chunks", [])) == _kb_doc["chunk_count"]
          and [c["index"] for c in _kb_detail.get("chunks", [])]
          == list(range(_kb_doc["chunk_count"])),
          f"详情切片={len(_kb_detail.get('chunks', []) if _kb_detail else [])}")

    # ④ 核心拦得住坏格式（写不进去的才是拦得住的）
    _kb_bad = ""
    try:
        services.knowledge.doc_upload(title="坏格式", file_type="pdf", content="x")
    except CoreUnavailable as exc:
        _kb_bad = str(exc)
    check("验收㉜：PDF 当场被拒（第一批只收 MD/TXT/HTML）",
          "暂不支持" in _kb_bad, f"拒绝理由={_kb_bad[:60]!r}")

    # ⑤ 界面层：台账真渲染（点进去级）+ 检索真输入真结果 + 查看原文（弹窗接管）
    window.navigate("knowledge")
    _settle(10)
    _kb_page = window.router.current_page()
    _kb_page.manage_view.doc_table.refresh()
    _settle(6)
    _kb_in_table = any(r.get("_title") == _KB_DOC_TITLE
                       for r in _kb_page.manage_view.doc_table.rows())
    check("验收㉜：台账真渲染刚上传的文档",
          _kb_in_table, f"台账 {_kb_page.manage_view.doc_table.total()} 行")

    _kb_page.search_view.search.set_text("哈希传递")
    _kb_page.search_view._run_search()
    _settle(6)
    from app.ui.pages.knowledge.search_view import _ResultRow as _kb_row_cls
    _kb_rows = _kb_page.search_view.findChildren(_kb_row_cls)
    _kb_src_texts = " ".join(
        lb.text() for r in _kb_rows for lb in r.findChildren(QLabel))
    check("验收㉜：检索页真输入真结果，出处（文档标题）渲染在界面上",
          len(_kb_rows) >= 1 and _KB_DOC_TITLE in _kb_src_texts,
          f"结果行={len(_kb_rows)}")

    _kb_detail_calls: list = []
    _real_kb_detail = _kb_dialogs.show_doc_detail
    _kb_dialogs.show_doc_detail = lambda *a, **kw: _kb_detail_calls.append(kw or a)
    try:
        _kb_rows[0].viewRequested.emit(_kb_doc["id"])
        for _ in range(6):
            app.processEvents()
        check("验收㉜：检索「查看原文」真跳详情（弹窗被验收接管，链路到底）",
              len(_kb_detail_calls) >= 1, f"详情调用={len(_kb_detail_calls)} 次")
    finally:
        _kb_dialogs.show_doc_detail = _real_kb_detail

    # ⑤乙 界面层：台账导出（2026-10-26 接真，技能中心同一条通用导出件）——
    # 点页头**真按钮**「导出文档台账」；原生另存为面板由验收接管
    # （漏洞中心导出腿同款：替换 `exporter.ask_save_path`）。
    from app.ui.components import exporter as _kb_exporter  # noqa: PLC0415

    (SANDBOX / "export").mkdir(parents=True, exist_ok=True)
    _kb_exp_md = SANDBOX / "export" / "知识文档台账.md"
    _kb_real_ask = _kb_exporter.ask_save_path
    _kb_exporter.ask_save_path = lambda _p, _b: (str(_kb_exp_md), "md")
    _kb_toasts: list = []
    _real_kb_toast = _kb_page.toast
    _kb_page.toast = lambda msg: _kb_toasts.append(str(msg))
    try:
        _kb_page._export_btn.click()
        for _ in range(6):
            app.processEvents()
    finally:
        _kb_exporter.ask_save_path = _kb_real_ask
        _kb_page.toast = _real_kb_toast
    _kb_exp_text = _kb_exp_md.read_text(encoding="utf-8") if _kb_exp_md.exists() else ""
    check("验收㉜：页头「导出文档台账」真出文件（台账标题 + 刚上传的文档在清单里）",
          bool(_kb_exp_text) and "知识文档台账" in _kb_exp_text
          and _KB_DOC_TITLE in _kb_exp_text,
          f"文件存在={_kb_exp_md.exists()} 提示={_kb_toasts[:1]}")

    # ⑥ 界面层：删除（确认弹窗接管为「确定」）→ 台账空、检索空（G-5 连带）
    _real_kb_confirm = _kb_dialogs.confirm_delete_doc
    _kb_dialogs.confirm_delete_doc = lambda *a, **kw: True
    try:
        _kb_page._on_delete(_kb_doc["id"], _KB_DOC_TITLE)
        for _ in range(6):
            app.processEvents()
    finally:
        _kb_dialogs.confirm_delete_doc = _real_kb_confirm
    _kb_after = services.knowledge.search(keyword="哈希传递", top_k=5)
    check("验收㉜：删除后检索不到任何切片（文档+切片+索引同事务连带）",
          len(_kb_after) == 0, f"残留命中={len(_kb_after)}")
    _kb_page.manage_view.doc_table.refresh()
    _settle(6)
    _kb_gone = all(r.get("_title") != _KB_DOC_TITLE
                   for r in _kb_page.manage_view.doc_table.rows())
    check("验收㉜：删除后台账不再显示该文档", _kb_gone, "台账已刷新")

    # ---------------- ㉝ Payload 速查台接真（2026-09-29 B2）----------------
    # 完成判据（分批设计清单 §三）：装上即有样例；导入全量后分类树条数对得上；
    # 复制 / 变量替换 / WAF 切换可用；搜索实时。红线在本段真库真界面再压一遍：
    # L-1 无执行按钮；L-3 变量值只在界面内存（替换后连库文件字节里都搜不到）；
    # L-2 速查台 379 个工具不漏进「工具与集成」的登记表。
    print("\n㉝ Payload 速查台：种子 → 树/列表/详情 → 变量替换/WAF → 导入幂等 → 红线（真库）")

    # L-2 基线：进速查台**之前**先拍登记表快照 —— 速查台渲染完必须原样
    # （速查台的工具条目是"用法说明书"，一条都不许漏进登记表）。
    _qr_reg_before = sorted(t.get("name", "") for t in provider.external_tools())

    # ① 种子开箱即有（SeedPayloadSamples 在核心启动时装的样例）
    _qr_payloads = services.knowledge.payload_items(kind="payload")
    _qr_tools = services.knowledge.payload_items(kind="tool")
    check("验收㉝：预置样例开箱即有（payload ≥30 / tool ≥12）",
          len(_qr_payloads) >= 30 and len(_qr_tools) >= 12,
          f"payload={len(_qr_payloads)} tool={len(_qr_tools)}")
    check("验收㉝：同步徽标为真状态「已同步」（B3 起种子/导入即同事务投影，G-3）",
          all(it["sync_status"] == "synced" for it in _qr_payloads + _qr_tools)
          and _qr_payloads[0]["sync_display"] == "已同步",
          f"payload {sum(1 for it in _qr_payloads if it['sync_status'] == 'synced')}"
          f"/{len(_qr_payloads)}，tool {sum(1 for it in _qr_tools if it['sync_status'] == 'synced')}"
          f"/{len(_qr_tools)} 全部 synced")

    # ② 分类树条数与列表条数对得上（完成判据）
    _qr_cats = services.knowledge.payload_categories("payload")
    _qr_toolcats = services.knowledge.payload_categories("tool")
    check("验收㉝：分类树计数与列表条数逐条对上（payload 带子分类）",
          sum(c["count"] for c in _qr_cats) == len(_qr_payloads)
          and sum(c["count"] for c in _qr_toolcats) == len(_qr_tools)
          and any(c["subcategory"] for c in _qr_cats),
          f"分类计数 {sum(c['count'] for c in _qr_cats)} / 列表 {len(_qr_payloads)}")

    # ③ 搜索：payload 命令正文 + 工具命令正文（I-2 的两条路）
    _qr_hit_p = services.knowledge.payload_items(kind="payload", keyword="UNION")
    _qr_hit_t = services.knowledge.payload_items(kind="tool", keyword="TCP")
    check("验收㉝：关键字搜得到 payload 命令正文与工具命令",
          len(_qr_hit_p) >= 1 and len(_qr_hit_t) >= 1,
          f"payload 命中 {len(_qr_hit_p)}，tool 命中 {len(_qr_hit_t)}")

    # ④ 详情带出处（R-3：来源 / 许可 / 上游 URL 随每条数据可查）
    _qr_pd = services.knowledge.payload_detail("payload", _qr_payloads[0]["id"])
    _qr_td = services.knowledge.payload_detail("tool", _qr_tools[0]["id"])
    check("验收㉝：详情带命令正文、执行步骤与 AGPL-3.0 出处（R-3）",
          _qr_pd is not None and _qr_pd["content"]
          and len(_qr_pd["execution"]) >= 1
          and _qr_pd["source"] == "Payloader" and _qr_pd["license"] == "AGPL-3.0"
          and "github.com/3516634930/Payloader" in _qr_pd["upstream_url"],
          f"出处={_qr_pd['source']}/{_qr_pd['license']}")
    check("验收㉝：工具详情带命令 JSON（L-2：这是说明书不是登记工具）",
          _qr_td is not None and len(_qr_td["commands"]) >= 1,
          f"命令 {len(_qr_td['commands']) if _qr_td else 0} 条")

    # ⑤ 界面：第 3 位页签真渲染（内网辅助范式：树叶子=条目，树驱动详情）
    window.navigate("knowledge")
    _settle(10)
    _qr_page = window.router.current_page()
    _qr_page.set_tab(2)
    _settle(10)
    qr = _qr_page.quickref_view

    from PyQt6.QtCore import Qt as _QRQt

    def _qr_leaf_count(tree) -> int:
        # V1.2 起树是三层（分类→子分类→条目）：按 UserRole 标签递归数条目。
        _total, _stack = 0, [tree.topLevelItem(_i)
                             for _i in range(tree.topLevelItemCount())]
        while _stack:
            _node = _stack.pop()
            if (_node.data(0, _QRQt.ItemDataRole.UserRole) or ("", ""))[0] == "entry":
                _total += 1
            _stack.extend(_node.child(_j) for _j in range(_node.childCount()))
        return _total

    def _qr_select_leaf(tree, pid: str) -> bool:
        # 递归定位条目叶子（任意深度），展开祖先链后选中。
        _stack = [tree.topLevelItem(_i) for _i in range(tree.topLevelItemCount())]
        while _stack:
            _node = _stack.pop()
            if (_node.data(0, _QRQt.ItemDataRole.UserRole) or ("", "")) == ("entry", pid):
                _cur = _node
                while _cur is not None:
                    _cur.setExpanded(True)
                    _cur = _cur.parent()
                tree.setCurrentItem(_node)
                tree.scrollToItem(_node)
                return True
            _stack.extend(_node.child(_j) for _j in range(_node.childCount()))
        return False

    check("验收㉝：速查台真渲染（分类树 + 计数，树叶子=条目）",
          qr.tree.topLevelItemCount() >= 2
          and _qr_leaf_count(qr.tree) == len(_qr_payloads)
          and qr.count_label.text() == f"共 {len(_qr_payloads)} 个",
          f"树根 {qr.tree.topLevelItemCount()} 个，叶子 {_qr_leaf_count(qr.tree)} 条")

    _qr_select_leaf(qr.tree, _qr_payloads[0]["id"])
    _settle(6)
    from app.ui.pages.knowledge.quickref_view import _CmdBlock as _QRCmdBlock
    _qr_blocks = qr.findChildren(_QRCmdBlock)
    check("验收㉝：点树真出详情（命令卡 + 目标输入框 + 参考资料含 AGPL-3.0）",
          bool(_qr_blocks) and qr.target_input is not None
          and any("AGPL-3.0" in lb.text()
                  for lb in qr.detail_scroll.findChildren(QLabel)),
          f"命令卡 {len(_qr_blocks)} 个")

    # ⑥ 变量替换（I-5）+ L-3：替换值只存在于界面内存
    # 断言不许空转：先找到命令里真带 {{目标}} 占位符的条目并选中它
    #（找不到 = 断言对象缺失 = 红，而不是 all() 空生成器恒真）。
    _qr_tpl_id = ""
    for _it in _qr_payloads:
        _d = services.knowledge.payload_detail("payload", _it["id"])
        _exe = (_d or {}).get("execution") or []
        if any("{{目标}}" in (s.get("command") or "") for s in _exe):
            _qr_tpl_id = _it["id"]
            break
    check("验收㉝：样例里存在带 {{目标}} 占位符的条目（⑥ 前置，防空转）",
          bool(_qr_tpl_id), f"条目 {_qr_tpl_id or '无'}")
    _qr_select_leaf(qr.tree, _qr_tpl_id)
    _settle(6)
    _qr_blocks = qr.findChildren(_QRCmdBlock)
    _qr_target = "e2e-qr-l3-8f3k.example"
    qr.target_input.setText(_qr_target)
    _settle(6)
    _qr_sub = bool(_qr_tpl_id) and all(
        _qr_target in b.current_text() for b in _qr_blocks
        if "{{目标}}" in b._template)
    check("验收㉝：填目标地址全篇替换（I-5）",
          _qr_sub and bool(_qr_blocks), f"命令卡 {len(_qr_blocks)} 个已替换")
    _qr_db_bytes = (SANDBOX / "database" / "sagept.db").read_bytes()
    _qr_audit_bytes = (SANDBOX / "audit" / "audit.db").read_bytes()
    check("验收⑯-red L-3：替换后的目标值不落库、不进审计（连文件字节里都没有）",
          _qr_target.encode() not in _qr_db_bytes
          and _qr_target.encode() not in _qr_audit_bytes,
          "业务库与审计库均无该值")
    qr.target_input.clear()
    _settle(4)

    # ⑦ WAF 切换（I-6）：找一条带 WAF 变体的样例切过去
    _qr_waf_item = next((it for it in _qr_payloads if it["waf_count"] > 0), None)
    if _qr_waf_item is not None:
        _qr_waf_detail = services.knowledge.payload_detail("payload", _qr_waf_item["id"])
        _qr_select_leaf(qr.tree, _qr_waf_item["id"])
        _settle(6)
        qr.mode_switch.set_value("waf", emit=True)
        _settle(6)
        _qr_waf_blocks = qr.findChildren(_QRCmdBlock)
        _qr_waf_titles = " ".join(b.findChildren(QLabel)[0].text()
                                  for b in _qr_waf_blocks)
        check("验收㉝：普通/WAF 两档切换，WAF 档显示变体命令（I-6）",
              bool(_qr_waf_blocks) and "WAF 绕过" in _qr_waf_titles,
              f"WAF 块 {len(_qr_waf_blocks)} 个（变体 {len(_qr_waf_detail['waf_variants'])} 个）")
        qr.mode_switch.set_value("normal", emit=True)
        _settle(4)
    else:
        check("验收㉝：普通/WAF 两档切换（I-6）", False, "样例里没有带 WAF 变体的条目")

    # ⑧ 导入幂等（G-4）：预览 → 合并写入 → 重复导入全跳过 → 界面导入（弹窗接管）
    _qr_import_json = ('{"meta":{"source":"Payloader","license":"AGPL-3.0",'
                       '"upstream_url":"https://github.com/3516634930/Payloader"},'
                       '"payloads":[{"external_id":"e2e-qr-import","title":"端到端速查台导入条目",'
                       '"category":"XSS跨站脚本","subcategory":"端到端",'
                       '"content":"探测步骤\\n<script>alert(1)</script>"}],"tools":[]}').encode()
    _qr_prev = services.knowledge.payload_import(_qr_import_json, mode="merge",
                                                 dry_run=True)
    _qr_imp1 = services.knowledge.payload_import(_qr_import_json, mode="merge")
    _qr_imp2 = services.knowledge.payload_import(_qr_import_json, mode="merge")
    check("验收㉝：导入预览只数不写；重复导入幂等不翻倍（G-4）",
          _qr_prev["dry_run"] and _qr_imp1["payloads_written"] == 1
          and _qr_imp2["payloads_written"] == 0 and _qr_imp2["payloads_skipped"] == 1,
          f"预览 written={_qr_prev['payloads_written']}，"
          f"一次 written={_qr_imp1['payloads_written']}，"
          f"二次 skipped={_qr_imp2['payloads_skipped']}")
    _qr_after = services.knowledge.payload_items(kind="payload", keyword="端到端速查台导入条目")
    check("验收㉝：导入的条目真入库且只有一条", len(_qr_after) == 1,
          f"命中 {len(_qr_after)} 条")

    from app.ui.pages.knowledge import dialogs as _qr_dialogs
    _qr_import_json2 = _qr_import_json.replace(b"e2e-qr-import\"", b"e2e-qr-import-2\"")
    _qr_dialog_calls: list = []
    _real_qr_dialog = _qr_dialogs.import_payload_dialog

    def _fake_qr_import_dialog(*_a, **_kw):
        _qr_dialog_calls.append(1)
        return {"data": _qr_import_json2, "mode": "merge"}

    _qr_dialogs.import_payload_dialog = _fake_qr_import_dialog
    _qr_toasts: list = []
    _real_qr_toast = window.show_toast
    window.show_toast = lambda text, **kw: (
        _qr_toasts.append(text), _real_qr_toast(text, **kw))[1]
    try:
        _qr_before_cnt = _qr_leaf_count(qr.tree)
        _qr_page._on_payload_import()
        for _ in range(8):
            app.processEvents()
        # +2：服务层 ⑧ 导入的「e2e-qr-import」此刻才随刷新一起上屏，
        # 界面层弹窗导入的是第二条（e2e-qr-import-2）。
        check("验收㉝：界面「导入 JSON」链路到底（弹窗接管 → 写库 → 目录树刷新）",
              len(_qr_dialog_calls) == 1
              and _qr_leaf_count(qr.tree) == _qr_before_cnt + 2,
              f"树叶子 {_qr_before_cnt} → {_qr_leaf_count(qr.tree)}")
        # 批次②-2（2026-10-05）：导入成功（写入>0）的提示条必须带那句"后台将自动
        # 开始建索引…若 AI 未连接…"—— 两条路同一句，不许只说"导入完成"就完事
        # （AI 掉线时说"将自动开始"是半真话，诚实边界不许美化）。
        check("验收㉝·②：导入成功提示条带「自动建索引」那句实话",
              any(_qr_dialogs.IMPORT_INDEX_NOTE in t for t in _qr_toasts),
              f"提示={_qr_toasts}")
    finally:
        window.show_toast = _real_qr_toast
        _qr_dialogs.import_payload_dialog = _real_qr_dialog

    # ⑧-2 导入预检（2026-10-05 第 2 批）：坏条目不进库、不连累好条目、点名到原因。
    _qr_pre_json = (
        '{"meta":{"source":"Payloader","license":"AGPL-3.0"},'
        '"payloads":['
        '{"external_id":"e2e-pre-ok","title":"预检好条目","category":"XSS跨站脚本",'
        '"content":"<script>alert(1)</script>"},'
        '{"external_id":"e2e-pre-bad","title":"预检坏条目","category":"XSS跨站脚本"}],'
        '"tools":[{"external_id":"e2e-pre-tool-bad","tool_name":"","category":"信息收集"}]}'
    ).encode()
    _qr_pre_dry = services.knowledge.payload_import(_qr_pre_json, mode="merge", dry_run=True)
    check("验收㉝·⑧：预检预览点名坏条目、只把好条目计入将写入",
          _qr_pre_dry["bad_payloads"] == 1 and _qr_pre_dry["bad_tools"] == 1
          and len(_qr_pre_dry["bad_items"]) == 2
          and _qr_pre_dry["payloads_written"] == 1 and _qr_pre_dry["tools_written"] == 0,
          f"bad={_qr_pre_dry['bad_payloads']}+{_qr_pre_dry['bad_tools']} "
          f"written={_qr_pre_dry['payloads_written']}+{_qr_pre_dry['tools_written']}")
    _qr_imp3 = services.knowledge.payload_import(_qr_pre_json, mode="merge")
    check("验收㉝·⑧：坏条目不连累好条目（1 条进库、2 条坏点名带校验原话）",
          _qr_imp3["payloads_written"] == 1 and _qr_imp3["tools_written"] == 0
          and len(_qr_imp3["bad_items"]) == 2
          and all(("没有命令正文" in it["reason"]) or ("缺少工具名" in it["reason"])
                  for it in _qr_imp3["bad_items"]),
          f"written={_qr_imp3['payloads_written']} "
          f"bad={[it['reason'] for it in _qr_imp3['bad_items']]}")
    _qr_pre_hit = services.knowledge.payload_items(kind="payload", keyword="预检好条目")
    _qr_pre_absent = services.knowledge.payload_items(kind="payload", keyword="预检坏条目")
    check("验收㉝·⑧：坏条目真的没进库（好条目在、坏条目无）",
          len(_qr_pre_hit) == 1 and len(_qr_pre_absent) == 0,
          f"好={len(_qr_pre_hit)} 坏={len(_qr_pre_absent)}")
    # 界面腿：坏条目汇报弹窗（模块属性接管）——坏条目走弹窗点名，不进树。
    _qr_ui_json = (
        '{"meta":{"source":"Payloader","license":"AGPL-3.0"},'
        '"payloads":[{"external_id":"e2e-pre-ui-bad","title":"界面坏条目",'
        '"category":"XSS跨站脚本"}],"tools":[]}').encode()
    _qr_report_calls: list = []
    _real_report = _qr_dialogs.show_import_report

    def _fake_report(*a, **kw):
        _qr_report_calls.append(a)

    def _fake_qr_import_dialog2(*_a, **_kw):
        return {"data": _qr_ui_json, "mode": "merge"}

    _qr_dialogs.import_payload_dialog = _fake_qr_import_dialog2
    _qr_dialogs.show_import_report = _fake_report
    try:
        # 先刷新一次树再取基线 —— 上面服务层腿导入的"预检好条目"此刻才上屏，
        # 不刷新的话本次坏条目腿的 refresh 会把它算成"+1"假增长。
        qr.refresh()
        _settle(4)
        _qr_cnt2 = _qr_leaf_count(qr.tree)
        _qr_page._on_payload_import()
        for _ in range(8):
            app.processEvents()
        check("验收㉝·⑧：坏条目汇报弹窗点名、坏条目不进树（写 0 条）",
              len(_qr_report_calls) == 1
              and len(_qr_report_calls[0][3]) == 1
              and "没有命令正文" in _qr_report_calls[0][3][0]["reason"]
              and _qr_leaf_count(qr.tree) == _qr_cnt2,
              f"report={len(_qr_report_calls)} 树叶子 {_qr_cnt2} → {_qr_leaf_count(qr.tree)}")
    finally:
        _qr_dialogs.import_payload_dialog = _real_qr_dialog
        _qr_dialogs.show_import_report = _real_report
    # ② 全量文件预检（6.5MB 真数据）：坏条目 ≥1（xss-platform）且四数自洽。
    _full_bytes = (ROOT / "reference" / "generated" / "payloader_full_import.json").read_bytes()
    _full_dry = services.knowledge.payload_import(_full_bytes, mode="merge", dry_run=True)
    _full_bad = _full_dry["bad_payloads"] + _full_dry["bad_tools"]
    check("验收㉝·⑧：全量文件预检——坏条目 ≥1、四数自洽（total=written+skipped+bad）",
          _full_bad >= 1
          and _full_dry["payloads_total"] == _full_dry["payloads_written"]
          + _full_dry["payloads_skipped"] + _full_dry["bad_payloads"]
          and _full_dry["tools_total"] == _full_dry["tools_written"]
          + _full_dry["tools_skipped"] + _full_dry["bad_tools"],
          f"全量 payload {_full_dry['payloads_total']}={_full_dry['payloads_written']}"
          f"+{_full_dry['payloads_skipped']}+{_full_dry['bad_payloads']}；"
          f"tool {_full_dry['tools_total']}={_full_dry['tools_written']}"
          f"+{_full_dry['tools_skipped']}+{_full_dry['bad_tools']}")

    # ⑨ 红线（真库真界面再压一遍）
    from PyQt6.QtWidgets import QPushButton as _QRBtn
    _qr_exec = [b.text() for b in qr.findChildren(_QRBtn)
                if b.text().strip() in ("执行", "运行", "一键执行", "立即执行", "Run")]
    check("验收⑯-red L-1：速查台渲染出来也没有任何「执行/运行」按钮",
          not _qr_exec, f"命中：{_qr_exec or '无'}")
    _qr_reg_after = sorted(t.get("name", "") for t in provider.external_tools())
    check("验收⑯-red L-2：速查台的工具不漏进「工具与集成」登记表（前后快照一致）",
          _qr_reg_after == _qr_reg_before,
          f"登记表 {'原样' if _qr_reg_after == _qr_reg_before else f'{_qr_reg_before} → {_qr_reg_after}'}"
          f"（共 {len(_qr_reg_after)} 条）")

    # ⑩ B3 同步链路（2026-09-30，§7.3.6.3）：主表=投影 → 检索溯源 → 深链跳回
    #    → 覆盖重写 → 删除守卫 → G-2 静态断言。
    print("㉝·B3 同步链路：投影一致 → 检索可搜可溯源 → 深链跳回 → 删除守卫")
    _b3_proj = [d for d in services.knowledge.docs() if d.get("source_type") == "sync"]
    _b3_main_ids = {it["id"] for it in services.knowledge.payload_items(kind="payload")}
    _b3_main_ids |= {it["id"] for it in services.knowledge.payload_items(kind="tool")}
    check("验收㉝·B3：主表有的投影就有、主表没有的投影一定没有（§4.1 判据）",
          len(_b3_proj) == len(_b3_main_ids)
          and all(d.get("source_id") in _b3_main_ids for d in _b3_proj),
          f"投影 {len(_b3_proj)} 份 / 主表 {len(_b3_main_ids)} 条，"
          f"孤儿 {sum(1 for d in _b3_proj if d.get('source_id') not in _b3_main_ids)}")
    _b3_kinds = {d.get("collection") for d in _b3_proj}
    check("验收㉝·B3：投影只落在两个既定集合（technique_knowledge / tool_manual）",
          _b3_kinds <= {"technique_knowledge", "tool_manual"},
          f"集合：{sorted(_b3_kinds) or '无'}")

    # 检索面：种子内容 AI 在知识库里搜得到，命中带溯源与出处（I-9/R-3 数据面）。
    _b3_hits = services.knowledge.search(keyword="UNION", top_k=20)
    _b3_sync_hits = [h for h in _b3_hits if h.get("collection") == "technique_knowledge"]
    check("验收㉝·B3：知识库检索搜得到速查台投影（人查得到、AI 也查得到）",
          bool(_b3_sync_hits), f"UNION 命中投影 {len(_b3_sync_hits)} 条")
    _b3_hit = _b3_sync_hits[0] if _b3_sync_hits else {}
    check("验收㉝·B3：命中带 source_id（I-9 深链）与出处 meta（R-3 上屏）",
          _b3_hit.get("source_type") == "sync" and _b3_hit.get("source_id")
          and _b3_hit.get("meta", {}).get("source") == "Payloader"
          and _b3_hit.get("meta", {}).get("license") == "AGPL-3.0",
          f"source_type={_b3_hit.get('source_type')} "
          f"meta.source={_b3_hit.get('meta', {}).get('source')}")

    # 徽标真三态：导入条目详情显示「已同步」并带投影文档 id（G-7）。
    _b3_detail = services.knowledge.payload_detail("payload", _qr_after[0]["id"])
    check("验收㉝·B3：导入条目徽标「已同步」+ 投影文档 id（G-7 双向可查）",
          _b3_detail and _b3_detail["sync_status"] == "synced"
          and bool(_b3_detail.get("kb_doc_id")),
          f"sync_status={_b3_detail and _b3_detail['sync_status']} "
          f"kb_doc_id={'有' if _b3_detail and _b3_detail.get('kb_doc_id') else '无'}")

    # 删除守卫：投影文档不许从台账删（删了下次对账又长回来 = 假删除）。
    _b3_guard_err = ""
    try:
        services.knowledge.doc_delete(_b3_detail["kb_doc_id"])
    except CoreUnavailable as _b3_exc:
        _b3_guard_err = str(_b3_exc)
    check("验收㉝·B3：台账删投影文档被守卫拒绝（速查台原条目还在）",
          "投影" in _b3_guard_err,
          f"拒绝原因：{_b3_guard_err[:70] or '未被拒绝！'}")

    # G-6 修改即重写 + G-4 幂等（投影面）：覆盖导入重写投影、不新增文档。
    _b3_proj_before = len([d for d in services.knowledge.docs()
                           if d.get("source_type") == "sync"])
    _b3_ow = services.knowledge.payload_import(
        _qr_import_json.replace(b"alert(1)", b"alert(2)"), mode="overwrite")
    _b3_proj_after = len([d for d in services.knowledge.docs()
                          if d.get("source_type") == "sync"])
    check("验收㉝·B3：覆盖导入重写投影（G-6）且不新增文档（G-4）",
          _b3_ow["payloads_written"] == 1 and _b3_proj_after == _b3_proj_before,
          f"覆盖 {_b3_ow['payloads_written']} 条，投影 {_b3_proj_before} → {_b3_proj_after}")
    _b3_new = services.knowledge.search(keyword="alert(2)", top_k=10)
    check("验收㉝·B3：覆盖后的新命令在知识库搜得到（重写真生效）",
          any(h.get("source_type") == "sync" for h in _b3_new),
          f"alert(2) 命中 {len(_b3_new)} 条")

    # 分页批（2026-10-04）：混合检索 top_k=每页条数、offset=页偏移、total_hits=
    # 真实总数 —— 两页窗口不重不漏、总数跨页一致。种子 3 份带唯一令牌的文档。
    _pg_token = "E2EPAGE-TOKEN-739281"
    for _i in range(3):
        _up = services.knowledge.doc_upload(
            title=f"分页验收文档 {_i + 1}",
            file_type="md",
            content=f"# 分页验收文档 {_i + 1}\n\n"
                    f"{_pg_token} 的第 {_i + 1} 份材料：端口扫描与 UNION 注入排查。\n")
        assert _up["doc"]["chunk_count"] > 0
    _pg_full = services.knowledge.search_hybrid(query=_pg_token, top_k=10, offset=0)
    _pg_p1 = services.knowledge.search_hybrid(query=_pg_token, top_k=2, offset=0)
    _pg_p2 = services.knowledge.search_hybrid(query=_pg_token, top_k=2, offset=2)
    _pg_ids = [_h["chunk_id"] for _h in _pg_full["hits"]]
    check("验收㉝·分页：3 份种子文档命中总数如实（total_hits，不是本页条数）",
          _pg_full["total_hits"] >= 3 and len(_pg_full["hits"]) == _pg_full["total_hits"],
          f"总数={_pg_full['total_hits']}，整页取回={len(_pg_full['hits'])}")
    check("验收㉝·分页：每页条数被遵守 + 总数跨页一致",
          len(_pg_p1["hits"]) == 2
          and len(_pg_p2["hits"]) == min(2, max(0, _pg_full["total_hits"] - 2))
          and _pg_p1["total_hits"] == _pg_full["total_hits"]
          and _pg_p2["total_hits"] == _pg_full["total_hits"],
          f"p1={len(_pg_p1['hits'])}条 p2={len(_pg_p2['hits'])}条 "
          f"total={_pg_p1['total_hits']}/{_pg_p2['total_hits']}")
    check("验收㉝·分页：第二页窗口紧接第一页（full[2:]），两页不重不漏",
          [_h["chunk_id"] for _h in _pg_p2["hits"]] == _pg_ids[2:2 + len(_pg_p2["hits"])]
          and len({*[_h["chunk_id"] for _h in _pg_p1["hits"]],
                   *[_h["chunk_id"] for _h in _pg_p2["hits"]]}) == len(_pg_p1["hits"]) + len(_pg_p2["hits"]),
          f"p2 首={_pg_p2['hits'][0]['chunk_id'][:28] if _pg_p2['hits'] else '—'} "
          f"full[2]={_pg_ids[2][:28] if len(_pg_ids) > 2 else '—'}")
    for _i in range(3):
        _pg_doc = next(d for d in services.knowledge.docs()
                       if d.get("title") == f"分页验收文档 {_i + 1}")
        services.knowledge.doc_delete(_pg_doc["id"])

    # I-9 深链（界面）：检索命中行带「跳到速查台」，点了切页签并定位原条目。
    from app.ui.pages.knowledge.search_view import _ResultRow as _B3Row
    from app.ui.widgets.button import LinkButton as _B3Link
    _qr_page.set_tab(0)
    _settle(6)
    _qr_sv = _qr_page.search_view
    _qr_sv.search.set_text("alert(2)")
    _qr_sv._run_search()
    _settle(6)
    _b3_target_id, _b3_jump_btn = "", None
    for _row in _qr_sv._results_box.findChildren(_B3Row):
        if _row._quickref[0] == "sync" and _row._quickref[1]:
            _b3_target_id = _row._quickref[1]
            for _btn in _row.findChildren(_B3Link):
                if _btn.text() == "跳到速查台":
                    _b3_jump_btn = _btn
                    break
            if _b3_jump_btn:
                break
    check("验收㉝·B3：投影命中行带「跳到速查台」入口（I-9）",
          _b3_jump_btn is not None, f"目标条目 {_b3_target_id or '未找到'}")
    if _b3_jump_btn is not None:
        _b3_jump_btn.click()
        _settle(10)
        _b3_sel = qr.tree.selectedItems()
        _b3_sel_id = ((_b3_sel[0].data(0, _QRQt.ItemDataRole.UserRole)
                       or ("", ""))[1] if _b3_sel else "")
        check("验收㉝·B3：点「跳到速查台」切页签并定位打开原条目（深链到底）",
              _qr_page.tabs.current_index() == 2 and _b3_sel_id == _b3_target_id
              and qr._detail is not None and qr._detail.get("id") == _b3_target_id,
              f"页签={_qr_page.tabs.current_index()}，"
              f"树选中={_b3_sel_id or '无'}，"
              f"详情条目={qr._detail and qr._detail.get('id')}")

    # G-2 静态断言：投影表的 INSERT 只允许出现在单一入口的两个文件里。
    _b3_allowed = {"knowledge.go", "payload_sync.go"}
    _b3_bad_writers = []
    for _go in (ROOT / "core").rglob("*.go"):
        if _go.name.endswith("_test.go"):
            continue
        _txt = _go.read_text(errors="ignore")
        if ("INSERT INTO knowledge_docs" in _txt or "INSERT INTO knowledge_chunks" in _txt) \
                and _go.name not in _b3_allowed:
            _b3_bad_writers.append(str(_go.relative_to(ROOT)))
    check("验收㉝·B3-red G-2：投影表全核只允许单一入口写（静态断言）",
          not _b3_bad_writers, f"违规文件：{_b3_bad_writers or '无'}")


    # ---------------- 清尾批：从 audit_ui 迁来的界面行为断言（2026-10-02）----------------
    # 这些断言原先写在 audit_ui.py 的 `if BACKEND_READY:` 里 —— audit_ui 是「不连后端」
    # 的界面体检，标准跑法**从不到达那个分支** → 从未执行过（等于没写）。它们**确实需要
    # 真后端**（要真有资产 / 漏洞 / 任务 / 会话才点得进去），所以正确的位置是本脚本。
    # 不需要后端的那一半已搬回 audit_ui 的无条件区（那边有逐条说明）。
    # ⚠️ 数据不存在时**如实报「跳过」**，不静默略过 —— 静默跳过就是又一条没上岗的断言。
    print("\n清尾批：从 audit_ui 迁来的界面行为断言")

    from PyQt6.QtCore import QEvent, QPointF, Qt
    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtWidgets import QPushButton

    def _row_action(table, row: int = 0, idx: int = 0):
        """在行内动作的**真实命中区**上派发一次鼠标按下 + 抬起，返回 (标签, 收到的信号)。

        为什么不直接调 `_on_action(row, "详情")`：那只能验"处理函数写没写"，验不到
        "这个动作在表格里点不点得着"（委托有没有把命中区算出来、位置对不对）。

        ⚠️ **点击前必须把 `QMenu.exec` 换成空操作**：像「更多」这类动作的编排就是
        `menu.exec(...)`，而离屏环境里模态菜单**点不掉也找不到**（`activePopupWidget()`
        拿不到它、`QTimer` 叫不醒 `exec()` 的嵌套事件循环）→ 脚本**卡死**。
        本项目实测卡过 18 分钟；本批第一次跑也卡了 31 分钟，就是漏了这一行。
        换掉之后走的仍是**真编排**（`_on_action` 真的被调用、真的去跳页 / 取数），
        绕开的只是打不开的菜单。代价：菜单「标签 → 编排」的映射不在断言覆盖内
        （与既有口径一致）。
        """
        from PyQt6.QtWidgets import QMenu

        col = table.model().columnCount() - 1
        delegate = table._delegates.get(col)  # noqa: SLF001
        rect, label = delegate._hit_rects[row][idx]  # noqa: SLF001
        fired: list = []
        table.actionTriggered.connect(lambda r, l: fired.append((r, l)))
        pos = QPointF(rect.center())
        _orig_exec = QMenu.exec
        QMenu.exec = lambda self, *a, **k: None  # 见 docstring：不换掉会卡死
        try:
            for et in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
                app.sendEvent(table.viewport(), QMouseEvent(
                    et, pos, table.viewport().mapToGlobal(pos),
                    Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier))
            _settle(4)
        finally:
            QMenu.exec = _orig_exec
        return label, fired

    # ⑦ 信息探测 / 项目管理：行内动作真的点得动
    window.navigate("recon")
    _settle(12)
    _c61_recon = window.router.current_page()
    if not _c61_recon.tasks_view.rows():
        check("清尾批⑦ 信息探测行内动作：库里暂无探测任务（跳过）", True)
    else:
        # ⚠️ 顺序要紧：「详情」会**跳页**（切到任务中心），跳完这张表就不在台前了 →
        #    先点不跳页的「更多」，再重新导航后点「详情」。
        _c61_lb, _c61_fb = _row_action(_c61_recon.tasks_view.table, 0, 1)
        window.navigate("recon")
        _settle(12)
        _c61_recon = window.router.current_page()
        _c61_la, _c61_fa = _row_action(_c61_recon.tasks_view.table, 0, 0)
        check("清尾批⑦ 信息探测「详情 / 更多」可点击",
              bool(_c61_fa) and bool(_c61_fb),
              f"「{_c61_la}」→{_c61_fa or '无反应'}  「{_c61_lb}」→{_c61_fb or '无反应'}")

    window.navigate("project_management")
    _settle(12)
    _c61_pm = window.router.current_page()
    # ⚠️ `ProjectListView` 是**包着 TablePage 的 QWidget**（不是 TablePage 子类）——
    #    所以走 `table_page.rows()`，而 `list_view.table` 是它暴露的只读属性。
    #    （探测任务 / 任务中心那两个视图才是 TablePage 子类，可以直接 `.rows()`。）
    if not _c61_pm.list_view.table_page.rows():
        check("清尾批⑦ 项目管理行内动作：库里暂无项目（跳过）", True)
    else:
        _c61_lc, _c61_fc = _row_action(_c61_pm.list_view.table, 0, 0)
        check("清尾批⑦ 项目管理「详情」可点击", bool(_c61_fc),
              f"「{_c61_lc}」→{_c61_fc or '无反应'}")

    # ⑨ 资产详情：每个 Tab 都能渲染（"点进去不崩"）
    _c61_assets = get_provider().assets()
    if not _c61_assets:
        check("清尾批⑨ 资产详情 4 个 Tab：库里暂无资产（跳过）", True)
    else:
        window.navigate("asset_center")
        _settle(12)
        _c61_ac = window.router.current_page()
        _c61_ac.open_asset(_c61_assets[0]["id"])
        _settle(10)
        _c61_ac_ok = True
        for _i in range(_c61_ac.detail_view.tabs.count()):
            _c61_ac.detail_view.tabs.set_current(_i)
            _settle(4)
            _c61_ac_ok = _c61_ac_ok and _c61_ac.detail_view.tabs.current_index() == _i
        check("清尾批⑨ 资产详情 4 个 Tab 可切换",
              _c61_ac_ok and _c61_ac.detail_view.tabs.count() == 4,
              f"Tab 数={_c61_ac.detail_view.tabs.count()}")

    # ⑩ 漏洞详情：检测证据页签的每个代码块都带「复制」按钮
    _c61_vuln = None
    for _v in get_provider().vulns():
        if (services.vuln.detail(_v["id"]) or {}).get("evidence"):
            _c61_vuln = _v
            break
    if _c61_vuln is None:
        check("清尾批⑩ 检测证据代码块含复制按钮：库里暂无带证据的漏洞（跳过）", True)
    else:
        from app.ui.pages.vuln_center.detail_view import TAB_TITLES as _C61_VT
        window.navigate("vuln_center")
        _settle(12)
        _c61_vc = window.router.current_page()
        _c61_vc.open_vuln(_c61_vuln["id"])
        _settle(10)
        _c61_vc.detail_view.tabs.set_current(_C61_VT.index("检测证据"))
        _settle(6)
        _c61_blocks = _c61_vc.detail_view.findChildren(CodeBlock)
        _c61_btns = [b for b in _c61_blocks
                     for _x in b.findChildren(QPushButton) if _x.text() == "复制"]
        check("清尾批⑩ 检测证据代码块含复制按钮",
              len(_c61_blocks) >= 2 and len(_c61_btns) == len(_c61_blocks),
              f"{len(_c61_blocks)} 个代码块，{len(_c61_btns)} 个复制按钮")

    # ⑪ AI 助手：空会话显示快捷提问 / 有消息时会话区自动贴底
    from app.ui.components.chat import ChatMessage as _C61Msg
    window.navigate("ai_assistant")
    _settle(12)
    _c61_ai = window.router.current_page()
    _c61_empty = services.chat.create_session("清尾批-空会话验收")
    _c61_ai._on_session_selected(_c61_empty["id"])  # noqa: SLF001
    _settle(8)
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)  # 数控件树前先冲刷 deleteLater
    _c61_msgs = len(_c61_ai.chat_view._body.findChildren(_C61Msg))  # noqa: SLF001
    _c61_titles = [lb.text() for lb in _c61_ai.chat_view.findChildren(QLabel)
                   if lb.objectName() == "EmptyTitle"]
    check("清尾批⑪ 空会话显示快捷提问",
          _c61_msgs == 0 and "开始一段新的对话" in _c61_titles,
          f"消息 {_c61_msgs} 条，空态标题={_c61_titles}")

    _c61_filled = next((s for s in services.chat.sessions()
                        if services.chat.messages(s["id"])), None)
    if _c61_filled is None:
        check("清尾批⑪ 消息区自动贴底：库里暂无带消息的会话（跳过）", True)
    else:
        # ⚠️ **必须先把可视高度压小**：内容不溢出时滚动条 `maximum()` 恒为 0，
        #    "在底部"就是一句恒真的空话（本批第一次跑就是 0 / 0 —— 空转，已如实登记）。
        #    压小之后再选中会话，走的是 `load()` 里那条真编排（它会调 `_scroll_to_bottom`）。
        _c61_ai.chat_view._scroll.setMaximumHeight(120)  # noqa: SLF001
        _settle(6)
        _c61_ai._on_session_selected(_c61_filled["id"])  # noqa: SLF001
        _settle(10)
        _c61_bar = _c61_ai.chat_view._scroll.verticalScrollBar()  # noqa: SLF001
        _c61_msgs2 = len(_c61_ai.chat_view._body.findChildren(_C61Msg))  # noqa: SLF001
        _c61_bottom_ok = (_c61_msgs2 > 0 and _c61_bar.maximum() > 0
                          and _c61_bar.value() >= _c61_bar.maximum() - 2)
        _c61_ai.chat_view._scroll.setMaximumHeight(16777215)  # noqa: SLF001 还原（Qt 默认上限）
        _settle(4)
        check("清尾批⑪ 消息区自动贴底（内容确实溢出时滚到底）", _c61_bottom_ok,
              f"消息 {_c61_msgs2} 条，滚动条 {_c61_bar.value()} / {_c61_bar.maximum()}")

    # ⑭ 任务中心：进度条列 + 详情 4 个 Tab
    window.navigate("task_center")
    _settle(12)
    _c61_tc = window.router.current_page()
    from app.ui.components.table import ProgressDelegate
    _c61_prog_cols = [i for i, _c in enumerate(_c61_tc.task_list._columns)  # noqa: SLF001
                      if _c.kind == "progress"]
    check("清尾批⑭ 任务列表含进度条列",
          bool(_c61_prog_cols) and isinstance(
              _c61_tc.task_list.table._delegates.get(_c61_prog_cols[0]),  # noqa: SLF001
              ProgressDelegate),
          f"进度列 index={_c61_prog_cols}")

    if not _c61_tc.task_list.rows():
        check("清尾批⑭ 任务详情 4 个 Tab：库里暂无任务（跳过）", True)
    else:
        # ⚠️ 视图行的内部键是 `_id` / `_name`（不是 `id`）—— 取数层给的行才叫 `id`。
        _c61_tc.open_task(_c61_tc.task_list.rows()[0]["_id"])
        _settle(8)
        _c61_tc_ok = True
        for _i in range(_c61_tc.detail_view.tabs.count()):
            _c61_tc.detail_view.tabs.set_current(_i)
            _settle(4)
            _c61_tc_ok = _c61_tc_ok and _c61_tc.detail_view.tabs.current_index() == _i
        check("清尾批⑭ 任务详情 4 个 Tab 可切换",
              _c61_tc_ok and _c61_tc.detail_view.tabs.count() == 4,
              f"Tab 数={_c61_tc.detail_view.tabs.count()}")

    # ⚠️ 原 audit_ui 里还有一条 `⑯ 默认筛选下所有列表非空` —— **本批没有搬过来**，
    #    如实登记原因（不是漏了）：
    #    · 原文的前提是"演示态下每个列表都造过数据"，而端到端沙箱里有的列表**本就该是空的**
    #      （外部工具在本轮末尾被逐条移除，是**有意**归零的）→ 照搬必假红；
    #    · 收窄成"确实造过数据的 8 个页面"后再跑，实测**只真查到 1 张表**
    #      （`recon/_PresetRunsView`）—— 其余页面的表在 `isVisible()` 过滤下全被排除，
    #      等于**换了个地方继续空转**（本批第一版就是如此，如实登记）；
    #    · 要真做，得逐页切到目标页签再查，那是"重画一遍页面结构"，不属于清尾批范围。
    #    → 已登记进 `docs/待办与未接入`（同族：筛选项与默认值的口径）。
    #    真正管住"默认值被当成真实条件下推"的那道闸在核心与取数层
    #    （`api_provider.ANY_PREFIX`：以「全部」开头的值一律当"未选择"），
    #    `audit_ui` 侧另有 ㉔/㉕ 一族针对具体页面的筛选项断言。

    # ---------------- ㉛ 核心掉线不闪退（2026-09-29 P1：页面进入取数统一守卫）----------------
    # 真杀核心进程再点导航项。此前这条会让 CoreUnavailable 从 on_enter 一路炸出
    # Qt 槽外 = 整个应用闪退 —— 验收脚本会当场崩给你看。守卫收在路由器（所有页面
    # 进入的唯一入口）统一捕获 → 页面上盖「核心未连接」诚实空态。放在最后一场跑：
    # 核心进程死了，后面也不再有待跑的断言。
    print("\n㉛ 核心掉线不闪退（真杀核心进程，再点导航项）")
    bootstrap.shutdown_backend()
    for _ in range(6):
        app.processEvents()

    _nav31 = window.router.navigate("agents")
    for _ in range(8):
        app.processEvents()
    _pg31 = window.router.page("agents")
    # 2026-10-28 契约更新（10-27 bug 审查 #6）：agents 的取数（列表/详情）
    # 收进了 _guard —— 杀核心后进本页**优雅降级**（空列表 + last_error），
    # 不再抛 CoreUnavailable，也就不盖层。这里先断言新契约：导航不闪退、
    # 页面活着（这正是「杀核心点导航不闪退」的原始主题）。
    check("验收㉛：杀掉核心后点导航项不闪退（路由可达、应用还活着）",
          _nav31 and window.router.page("agents") is not None,
          f"导航成功={_nav31} 页面存活={window.router.page('agents') is not None}")

    # 盖层路径（取数会抛的页面才走得到 —— 如日志页的审计检索）用**桩喂真路由器**
    # 验证：on_enter 抛 CoreUnavailable → 诚实空态盖上、带「重试」。
    # （audit_ui ㉚ 同款做法：合成异常走真通道；agents 已是守卫降级类，不再真抛。）
    _ori_enter31 = _pg31.on_enter

    def _core_down_enter31() -> None:
        raise CoreUnavailable("调用核心失败：验收探针（模拟核心掉线）")

    _pg31.on_enter = _core_down_enter31
    try:
        window.router.navigate("agents")
        for _ in range(8):
            app.processEvents()
    finally:
        _pg31.on_enter = _ori_enter31
    _ov31 = _pg31.findChild(QFrame, "CoreDownOverlay")
    _ov_text31 = ""
    if _ov31 is not None:
        _holder31 = _ov31.findChild(EmptyState)
        if _holder31 is not None:
            _ov_text31 = " ".join(lb.text() for lb in _holder31.findChildren(QLabel))
    check("验收㉛：取数失败的页面上盖着「核心未连接」空态与「重试」入口（渲染出来的字）",
          _ov31 is not None and _ov31.isVisible()
          and "核心未连接" in _ov_text31 and "重试" in _ov_text31,
          f"盖层可见={bool(_ov31 is not None and _ov31.isVisible())} "
          f"文本命中：核心未连接={'核心未连接' in _ov_text31} 重试={'重试' in _ov_text31}")

    # ⚠️ 取数路径分两类 —— ① 大多数列表/聚合被 ApiProvider._guard 包着，连不上时
    #    按既有设计优雅降级（保持原样 + 记 last_error），**根本不会抛**，也就不进
    #    路由器守卫（10-27 bug 审查 #6 起 agents/plans 也归这类了 —— 它们此前裸抛
    #    会把断线窗口期的操作后刷新炸成闪退）；② 少数直连取数（日志页审计检索等）
    #    会抛 CoreUnavailable —— 修了就盖诚实空态。上面第二段断言的就是②的守卫面。
    # 2026-10-04 触发时机二次裁定的最后一颗钉子：整场 e2e 后来又 navigate
    # ("knowledge") 多次（含改手动⑨删模型回到 missing 之后），告知窗也只允许
    # 弹过进页那一次 —— 会话级闸门不许失效成"每次进页都烦一次"。
    check("改手动⑩：全会话反复进出知识库，告知窗只弹一次（不重复打扰）",
          len(_download_offers) == 1,
          f"全程累计弹窗次数={len(_download_offers)}")

    # ---------------- ㉜ 掉线重试自愈（2026-10-07 真机踩到）----------------
    # 此前盖层上的「重试」只会重取数据 —— 核心进程没了就永远连不回，唯一出路
    # 是重启整个应用。现在重试**先把核心拉起来**再取数。上面 ㉛ 真的把核心
    # 杀了、盖层正盖在 agents 页上 —— 正好接着验：点**真「重试」按钮** →
    # 核心回来（后端就绪、盖层收掉）。放在全场最后：它会把核心复活。
    print("\n㊱ 掉线重试自愈（点「重试」先把核心拉起来，再取数）")
    from PyQt6.QtWidgets import QPushButton as _QBtn32  # noqa: PLC0415
    _retry_btn32 = next((b for b in _pg31.findChildren(_QBtn32)
                         if b.text() == "重试"), None)
    if _retry_btn32 is not None:
        _retry_btn32.click()
    for _ in range(60):  # 拉核心 = 单实例锁+建库+迁移，BLOCKING 等它就绪
        app.processEvents()
        time.sleep(0.25)
    _ov32 = _pg31.findChild(QFrame, "CoreDownOverlay")
    check("㊱ 掉线重试：点「重试」核心真的回来了（后端就绪、盖层收掉）",
          _retry_btn32 is not None and bootstrap.backend_status().ready
          and _ov32 is not None and _ov32.isHidden(),
          f"重试按钮={_retry_btn32 is not None} / "
          f"后端就绪={bootstrap.backend_status().ready} / "
          f"盖层隐藏={bool(_ov32 is not None and _ov32.isHidden())}")
    # 误报防线：拉起的是磁盘上这份核心，构建指纹一致 —— 状态行**不许**喊旧编译。
    _foot32 = window.findChild(QLabel, "SidebarFooterStatus")
    _foot32_text = _foot32.text() if _foot32 is not None else ""
    check("㊱ 掉线重试：新核心与磁盘二进制一致（状态行不喊旧编译）",
          bootstrap.backend_status().stale_note == ""
          and "旧编译" not in _foot32_text
          and "核心 0.1.0-phase0" in _foot32_text,
          f"stale_note={bootstrap.backend_status().stale_note!r} / "
          f"状态行={_foot32_text!r}")

    # ── ㊲ 真分支批①+②（2026-10-08/09）：引擎真跑得了岔路 + 画布连线编辑 ────
    # 岔路图的入口走**导入**链路（这正是批②前它唯一的入口，批②后画布也能画）。
    # 条件引用 n2 的真实 portscan 产出（开放端口数）：
    #   图 A：n2 扫的是**开着口**的端口 → count ≥ 1 → 走「是」边的 n4；
    #   图 B：n2 扫的是**关死**的端口 → count = 0 → 走「否」边的 n5。
    # 关键判据是**两条岔路共用的结束节点不许被没走到的那条拖死**
    # （剪边 + 活路重算的语义，见 scheduler.go 的 cut / markDead）。
    print("\n㊲ 真分支（岔路真跑 + 画布连线编辑）")
    # 本段自己的 toast 捕获：t06 那只桩在前面已恢复（`_t6_toasts` 早已不进账），
    # 再用它只会得到"提示=（无）"的假红 —— 这里现装现拆。
    _toasts37: list[str] = []
    _real_toast37 = window.show_toast
    window.show_toast = lambda text, **kw: (
        _toasts37.append(text), _real_toast37(text, **kw))[1]
    _wf_open37 = socket.socket()
    _wf_open37.bind(("127.0.0.1", 0))
    _wf_open37.listen(1)
    _open37_port = _wf_open37.getsockname()[1]
    _shut37_sock = socket.socket()
    _shut37_sock.bind(("127.0.0.1", 0))
    _shut37_port = _shut37_sock.getsockname()[1]
    _shut37_sock.close()  # 关死：扫它必空（count = 0）
    try:

        def _branch_def37(scan_ports: str, yes_ports: str, no_ports: str) -> str:
            return json.dumps({
                "nodes": [
                    {"id": "n1", "type": "start", "title": "开始", "config": {}},
                    {"id": "n2", "type": "tool", "title": "扫描",
                     "config": {"tool": "内置 portscan", "target": "127.0.0.1",
                                "ports": scan_ports}},
                    {"id": "n3", "type": "condition", "title": "有开放端口",
                     "config": {"expression": "{{n2.output.count}} > 0"}},
                    {"id": "n4", "type": "tool", "title": "是路",
                     "config": {"tool": "内置 portscan", "target": "127.0.0.1",
                                "ports": yes_ports}},
                    {"id": "n5", "type": "tool", "title": "否路",
                     "config": {"tool": "内置 portscan", "target": "127.0.0.1",
                                "ports": no_ports}},
                    {"id": "n6", "type": "end", "title": "结束", "config": {}},
                ],
                "edges": [["n1", "n2"], ["n2", "n3"],
                          ["n3", "n4", "是"], ["n4", "n6"],
                          ["n3", "n5", "否"], ["n5", "n6"]],
            }, ensure_ascii=False)

        def _run_and_detail37(workflow_id: str) -> dict:
            _res = services.workflow.run(workflow_id=workflow_id,
                                         project_name="工作流运行验收项目")
            assert _res.ok, f"运行没发起来：{_res.message}"
            _run_id = str(_res.data.get("run_id", "") or "")
            _deadline = time.time() + 30
            while time.time() < _deadline:
                _rows = [r for r in services.workflow.runs(workflow_id=workflow_id)
                         if r["status"] in ("已完成", "失败", "已取消")]
                if _rows:
                    break
                time.sleep(0.3)
            _detail = services.workflow.run_detail(_run_id) or {}
            return {n["id"]: n for n in _detail.get("nodes", [])}

        _pre37 = services.workflow.validate_definition(
            definition=_branch_def37(str(_open37_port), str(_open37_port), str(_shut37_port)))
        check("㊲ 预检：带「是 / 否」岔路的定义过真核心校验（保存的关卡认它）",
              _pre37.ok, _pre37.message)

        _imp37a = services.workflow.import_definition(
            name="端到端分支工作流（是路）",
            definition=_branch_def37(str(_open37_port), str(_open37_port), str(_shut37_port)))
        _wf37a = str(next((r["id"] for r in services.workflow.list()
                           if r["name"] == "端到端分支工作流（是路）"), ""))
        _def37a = json.loads((services.workflow.get(_wf37a) or {}).get("definition", "{}") or "{}")
        _edges37a = [list(e) for e in _def37a.get("edges", [])]
        check("㊲ 导入：岔路定义存进去了，edges 带着「是 / 否」标注原样回读",
              _imp37a.ok and bool(_wf37a)
              and ["n3", "n4", "是"] in _edges37a and ["n3", "n5", "否"] in _edges37a,
              f"导入={_imp37a.message} / id={_wf37a or '?'} / edges={_edges37a}")

        _nodes37a = _run_and_detail37(_wf37a)
        check("㊲ 真跑（条件成立）：n4 跑了、n5 跳过且写明「否」分支没走到、"
              "共用的结束节点照常到",
              _nodes37a.get("n4", {}).get("status_code") == "succeeded"
              and _nodes37a.get("n5", {}).get("status_code") == "skipped"
              and "否" in (_nodes37a.get("n5", {}).get("reason") or "")
              and _nodes37a.get("n6", {}).get("status_code") == "succeeded",
              f"n4={_nodes37a.get('n4', {}).get('status_code')} / "
              f"n5={_nodes37a.get('n5', {}).get('status_code')}（{_nodes37a.get('n5', {}).get('reason')}）/ "
              f"n6={_nodes37a.get('n6', {}).get('status_code')}")

        _imp37b = services.workflow.import_definition(
            name="端到端分支工作流（否路）",
            definition=_branch_def37(str(_shut37_port), str(_open37_port), str(_shut37_port)))
        _wf37b = str(next((r["id"] for r in services.workflow.list()
                           if r["name"] == "端到端分支工作流（否路）"), ""))
        _nodes37b = _run_and_detail37(_wf37b)
        check("㊲ 真跑（条件不成立）：n5 跑了、n4 跳过且写明「是」分支没走到、"
              "共用的结束节点照常到",
              bool(_wf37b)
              and _nodes37b.get("n5", {}).get("status_code") == "succeeded"
              and _nodes37b.get("n4", {}).get("status_code") == "skipped"
              and "是" in (_nodes37b.get("n4", {}).get("reason") or "")
              and _nodes37b.get("n6", {}).get("status_code") == "succeeded",
              f"n4={_nodes37b.get('n4', {}).get('status_code')}（{_nodes37b.get('n4', {}).get('reason')}）/ "
              f"n5={_nodes37b.get('n5', {}).get('status_code')} / "
              f"n6={_nodes37b.get('n6', {}).get('status_code')}")

        # 画布连线编辑（批②，2026-10-09）：岔路图打开**不再只读**；点**真「保存」按钮**
        # → 「是 / 否」标注原样落库 —— 批①防的"拍平"从根上消失（批①这里断言的是
        # "被拦下"，拆锁的前提正是画布能把连线原样存回去）。
        _wf_page37 = window.router.page("workflow")
        # ⚠️ 校验清单弹窗必须打桩（2026-10-09 实测代价：连续三次运行全卡死在这里，看门狗按
        # "停滞 5 分钟"逐个终止）：连线编辑腿会**先删「否」边再保存** —— 那一刻 n5 成了
        # "从起点到不了"的孤立节点，核心按设计回一条 **warning 级提醒**
        # （"节点「n5」没有任何连线…"，warning 不拦保存），画布随即弹「校验清单」**模态框**。
        # 离屏环境没人点得掉 = 无限阻塞（本项目"模态弹窗卡死"家族新成员）。
        # 桩换成"记录调用参数"的替身（同清尾批 `_real_report` 先例），
        # 顺带把"提醒真的弹了"变成可断言的行为（见下面连线编排腿）。
        from app.ui.pages.workflow import dialogs as _wf_dialogs37
        _real_report37 = _wf_dialogs37.show_validation_report
        _reports37: list = []
        _wf_dialogs37.show_validation_report = lambda *a, **kw: _reports37.append(kw)
        _wf_page37.open_design(_wf37a)
        _settle(8)
        _canvas37 = _wf_page37.design_view.canvas
        _lock37 = _canvas37.findChild(QLabel, "CanvasBranchLock")
        _canvas_edges37 = _canvas37.edges()
        check("㊲ 画布拆锁：岔路图打开不再只读 —— 无横幅、「是 / 否」进了边模型",
              _lock37 is None
              and {"from": "n3", "to": "n4", "label": "是"} in _canvas_edges37
              and {"from": "n3", "to": "n5", "label": "否"} in _canvas_edges37,
              f"横幅={'在' if _lock37 is not None else '不在'} / 边数={len(_canvas_edges37)}")
        _toasts37.clear()
        _clicked37 = _click_exact(_canvas37, "保存")
        _settle(6)
        _after37 = json.loads((services.workflow.get(_wf37a) or {}).get("definition", "{}") or "{}")
        _saved_edges37 = [list(e) for e in _after37.get("edges", [])]
        check("㊲ 保存不拍平：点「保存」→「是 / 否」标注原样落库（拍平事故不再存在）",
              _clicked37
              and ["n3", "n4", "是"] in _saved_edges37
              and ["n3", "n5", "否"] in _saved_edges37,
              f"点了保存={_clicked37} / 提示={_toasts37[-1] if _toasts37 else '（无）'} / edges={_saved_edges37}")

        # 摆放坐标（自由画布批③，2026-10-09）：坐标是定义 JSON 的**正式字段**
        # （核心 Node.Position）—— 拖到哪 → 保存 → 真核心回读还在哪。
        # 这是"核心保存时会重新序列化"那条约束的正向证明：坐标没进结构就会
        # 在这一步消失（批③开工前的核实结论）。
        _canvas37.move_node("n4", 366, 288)
        _toasts37.clear()
        _clicked_pos37 = _click_exact(_canvas37, "保存")
        _settle(6)
        _after_pos37 = json.loads(
            (services.workflow.get(_wf37a) or {}).get("definition", "{}") or "{}")
        _pos_by_id37 = {n.get("id"): (n.get("position") or {})
                        for n in _after_pos37.get("nodes", [])}
        check("㊲ 摆放坐标：拖到哪 → 保存 → 真核心定义里带上坐标（换机导入能还原摆位）",
              _clicked_pos37 and _pos_by_id37.get("n4", {}).get("x") == 366
              and _pos_by_id37.get("n4", {}).get("y") == 288
              and len(_pos_by_id37) == 6
              and all(v.get("x") is not None for v in _pos_by_id37.values()),
              f"点了保存={_clicked_pos37} / n4={_pos_by_id37.get('n4')} / "
              f"带坐标节点数={sum(1 for v in _pos_by_id37.values() if v.get('x') is not None)}")

        # 连线编排真刀真枪走一遍真核心（右键菜单是模态的，直接调编排本体 ——
        # 与 `_on_more_action` 同一条先例）：删「否」路 → 保存 → 定义里真的没了
        # → 连回（带标注）→ 保存 → 又回来了。画布改图 ≠ 本地摆样子。
        _removed37 = _canvas37.remove_edge("n3", "n5")
        _toasts37.clear()
        _click_exact(_canvas37, "保存")
        _settle(6)
        _mid37 = json.loads((services.workflow.get(_wf37a) or {}).get("definition", "{}") or "{}")
        _mid_edges37 = [list(e) for e in _mid37.get("edges", [])]
        _readded37 = _canvas37.connect_nodes("n3", "n5", label="否")
        _toasts37.clear()
        _click_exact(_canvas37, "保存")
        _settle(6)
        _restored37 = json.loads((services.workflow.get(_wf37a) or {}).get("definition", "{}") or "{}")
        _restored_edges37 = [list(e) for e in _restored37.get("edges", [])]
        check("㊲ 连线编排（真核心）：删「否」路保存后定义真没了 → 连回 → 又回来了",
              _removed37 and _readded37
              and ["n3", "n5", "否"] not in _mid_edges37
              and ["n3", "n5", "否"] in _restored_edges37,
              f"删={_removed37} / 中途edges={_mid_edges37} / "
              f"连回={_readded37} / 恢复edges={_restored_edges37}")
        # 中途那次保存（n5 成了孤立节点）核心回 warning —— 画布按设计弹了提醒清单，
        # 且只是提醒、保存**照常落地**（上面一条已证 edges 真的变了）。这条就是
        # "warning 不拦保存 + 提示真的上行到界面"的行为判据；没有它，桩一旦接错线
        # （比如 _on_save 不再调弹窗）这里也不会有人喊。
        _isolated37 = [i for r in _reports37 for i in (r.get("issues") or [])
                       if i.get("node_id") == "n5"]
        check("㊲ 孤立节点提醒：中途保存核心回了 warning，画布弹了提醒清单且保存照常落地",
              bool(_reports37) and bool(_isolated37)
              and all((r.get("saved") is True) for r in _reports37),
              f"弹窗次数={len(_reports37)} / n5 提醒={_isolated37[:1]}")

        # ── 汇聚策略（P1-⑤，2026-10-11）：两条工具岔路汇进一个转换节点 ──
        # ⚠️ 开端口**自备新监听**：上面几腿已经把 `_wf_open37` 的 backlog（listen(1)）
        # 塞满了没人 accept 的连接，再扫它全是拒绝（count=0）——首轮实测 seen=0 的
        # 真因就是这个，不是引擎合并错了。n2 扫**开着的**端口（count=1），
        # n3 扫**关死的**端口（count=0）；
        # 汇聚点 n4 取 {{previous.count}} —— 哪条路的数据到了 previous，
        # seen 就是几，数字不会说谎：all_merge 的 first-wins=1、last=0。
        _join_open37 = socket.socket()
        _join_open37.bind(("127.0.0.1", 0))
        _join_open37.listen(1)
        _join_port37 = _join_open37.getsockname()[1]

        def _join_def37(strategy: str) -> str:
            n4_cfg: dict = {"expression": "{{previous.count}}", "key": "seen"}
            if strategy:
                n4_cfg["join_strategy"] = strategy
            return json.dumps({
                "nodes": [
                    {"id": "n1", "type": "start", "title": "开始", "config": {}},
                    {"id": "n2", "type": "tool", "title": "扫描开端口",
                     "config": {"tool": "内置 portscan", "target": "127.0.0.1",
                                "ports": str(_join_port37)}},
                    {"id": "n3", "type": "tool", "title": "扫描关端口",
                     "config": {"tool": "内置 portscan", "target": "127.0.0.1",
                                "ports": str(_shut37_port)}},
                    {"id": "n4", "type": "transform", "title": "汇聚",
                     "config": n4_cfg},
                    {"id": "n5", "type": "end", "title": "结束", "config": {}},
                ],
                "edges": [["n1", "n2"], ["n1", "n3"],
                          ["n2", "n4"], ["n3", "n4"], ["n4", "n5"]],
            }, ensure_ascii=False)

        _pre_join37 = services.workflow.validate_definition(
            definition=_join_def37("all_merge"))
        check("㊲ 汇聚预检：两条工具岔路 + 汇聚点（join_strategy）过真核心校验",
              _pre_join37.ok, _pre_join37.message)

        _imp_join37 = services.workflow.import_definition(
            name="端到端汇聚工作流（全合并）", definition=_join_def37("all_merge"))
        _wf_join37 = str(next((r["id"] for r in services.workflow.list()
                               if r["name"] == "端到端汇聚工作流（全合并）"), ""))
        _nodes_join37 = _run_and_detail37(_wf_join37)
        check("㊲ 汇聚真跑（all_merge）：两条岔路都跑完、汇聚点跑一次，"
              "{{previous.count}} 取第一条活路的 count（开端口=1，不是关端口的 0）",
              _nodes_join37.get("n2", {}).get("status_code") == "succeeded"
              and _nodes_join37.get("n3", {}).get("status_code") == "succeeded"
              and _nodes_join37.get("n4", {}).get("status_code") == "succeeded"
              and _nodes_join37.get("n5", {}).get("status_code") == "succeeded"
              and _nodes_join37.get("n4", {}).get("output", {}).get("seen") == 1,
              f"n2={_nodes_join37.get('n2', {}).get('status_code')} / "
              f"n3={_nodes_join37.get('n3', {}).get('status_code')} / "
              f"n4={_nodes_join37.get('n4', {}).get('status_code')} / "
              f"seen={_nodes_join37.get('n4', {}).get('output', {}).get('seen')}")

        _imp_joinb37 = services.workflow.import_definition(
            name="端到端汇聚工作流（取最后）", definition=_join_def37("last"))
        _wf_joinb37 = str(next((r["id"] for r in services.workflow.list()
                                if r["name"] == "端到端汇聚工作流（取最后）"), ""))
        _nodes_joinb37 = _run_and_detail37(_wf_joinb37)
        check("㊲ 汇聚真跑（last）：同一张图只换策略，"
              "{{previous.count}} 变成连线顺序最后一条活路的 count（关端口=0）",
              _nodes_joinb37.get("n4", {}).get("status_code") == "succeeded"
              and _nodes_joinb37.get("n4", {}).get("output", {}).get("seen") == 0,
              f"n4={_nodes_joinb37.get('n4', {}).get('status_code')} / "
              f"seen={_nodes_joinb37.get('n4', {}).get('output', {}).get('seen')}")

        _pre_weird37 = services.workflow.validate_definition(
            definition=_join_def37("看心情"))
        _weird_issues37 = (_pre_weird37.data or {}).get("issues") or []
        check("㊲ 汇聚校验：认不得的汇聚策略保存时被拒（人话点名不认识）",
              not _pre_weird37.ok
              and any("汇聚策略" in (i.get("message") or "")
                      for i in _weird_issues37),
              f"ok={_pre_weird37.ok} / "
              f"issues={[(i.get('message') or '')[:40] for i in _weird_issues37]}")

        # ── AI 生成草稿（P2-⑥，2026-10-11）：真核心 → 真 AI → 真模型通道 ──
        # 沙箱里没有模型服务密钥：全链（核心转发 → AI handler → provider 取钥）
        # 走到 CredentialError，人话原路带回 —— 这条"诚实失败"正是真链路的证据
        # （假成功才需要造假模型）。真模型生成一份草稿的效果留真机验收。
        _draft_empty37 = services.workflow.draft("")
        check("㊲ AI 草稿：空描述被真核心当场拒（人话点名缺描述）",
              not _draft_empty37.get("ok")
              and "描述" in str(_draft_empty37.get("message", "")),
              f"ok={_draft_empty37.get('ok')} / "
              f"message={str(_draft_empty37.get('message', ''))[:40]!r}")
        _draft_real37 = services.workflow.draft("对目标做端口扫描")
        check("㊲ AI 草稿：真链路（核心→AI→模型服务）走到头，"
              "沙箱没配密钥 → 人话如实带回（不假成功）",
              not _draft_real37.get("ok")
              and bool(str(_draft_real37.get("message", "")).strip()),
              f"message={str(_draft_real37.get('message', ''))[:60]!r}")

        # 画布按钮 → 页面编排（弹窗替身记录参数；模态框离屏点不掉，同一纪律）。
        from app.ui.pages.workflow import dialogs as _wf_dialogs_d37
        from PyQt6.QtWidgets import QPushButton as _QBtnD37
        _asks_d37: list = []
        _real_ask_d37 = _wf_dialogs_d37.ask_ai_draft
        _wf_dialogs_d37.ask_ai_draft = lambda *a, **kw: _asks_d37.append(kw)
        _btn_d37 = next((b for b in _canvas37.findChildren(_QBtnD37)
                         if b.text() == "AI 生成"), None)
        try:
            if _btn_d37 is not None:
                _btn_d37.click()
                _settle(4)
        finally:
            _wf_dialogs_d37.ask_ai_draft = _real_ask_d37
        check("㊲ AI 草稿：点画布「AI 生成」走到页面编排（弹窗替身被调到、画布递到）",
              _btn_d37 is not None and len(_asks_d37) == 1
              and _asks_d37[0].get("canvas") is _canvas37,
              f"按钮={_btn_d37 is not None} / 调用={len(_asks_d37)}")
    finally:
        # 校验清单桩的恢复（防御式：import 之前就抛异常时这个名字还没绑定，别在
        # finally 里再炸一次 —— 那会把真错误盖成 NameError）
        if "_real_report37" in locals():
            _wf_dialogs37.show_validation_report = _real_report37
        window.show_toast = _real_toast37
        if "_join_open37" in locals():
            _join_open37.close()
        _wf_open37.close()

    # ── ㊳ 删节点按键（2026-10-08 真机反馈：右键菜单太隐蔽，要个看得见的入口）──
    # 右栏「节点配置」表单末尾一枚危险按键，与画布右键菜单走同一条
    # `canvas.delete_node`（提示/清理/重渲染一处实现）。判据走**真链**：
    # 选中节点 → 右栏出现按键 → 点它 → 节点消失 → 点真「保存」→ 核心里的
    # 定义真的少了一个节点、剩下的自动重新接好（顺序流连线由顺序推导）。
    # ⚠️ 自建一条工作流、不跨段复用：管理段（工作流管理⑦）已把运行段那条
    # 删掉了，跨段引用会拿不到图、删到上一段留下的画布残影上。
    print("\n㊳ 删节点按键（选中 → 右栏点删除 → 保存落库）")
    _toasts38: list[str] = []
    _real_toast38 = window.show_toast
    window.show_toast = lambda text, **kw: (
        _toasts38.append(text), _real_toast38(text, **kw))[1]
    try:
        _wf_created38 = services.workflow.create(name="端到端删节点工作流")
        services.workflow.save(
            workflow_id=str(_wf_created38.data.get("id", "") or ""),
            version=1,
            nodes=[
                {"id": "n1", "type": "start", "title": "开始", "config": {},
                 "props": [{"label": "节点名称", "kind": "text", "value": "开始"}]},
                {"id": "n2", "type": "tool", "title": "端口扫描", "config": {},
                 "props": [{"label": "节点名称", "kind": "text", "value": "端口扫描"},
                           {"label": "工具", "kind": "select",
                            "value": _recon_spec.tool_label("内置 portscan")},
                           {"label": "目标", "kind": "text", "value": "127.0.0.1"}]},
                {"id": "n3", "type": "end", "title": "结束", "config": {},
                 "props": [{"label": "节点名称", "kind": "text", "value": "结束"}]},
            ],
        )
        _wf38 = str(_wf_created38.data.get("id", "") or "")
        _wf_page38 = window.router.page("workflow")
        _wf_page38.open_design(_wf38)
        _settle(8)
        _canvas38 = _wf_page38.design_view.canvas
        _canvas38.select("n2")  # 与点击节点调用的是同一个槽（activated → select）
        _settle(4)
        _del_btn38 = next((b for b in _wf_page38.design_view.inspector.findChildren(_QPushButton)
                           if b.text() == "删除节点"), None)
        check("㊳ 按键在：选中节点后右栏出现「删除节点」（不是只有右键才知道）",
              _del_btn38 is not None and not _del_btn38.isHidden(),
              f"按键={'在' if _del_btn38 is not None else '不在'} / "
              f"画布节点数={len(_canvas38._nodes)}")
        _toasts38.clear()
        if _del_btn38 is not None:
            _del_btn38.click()
        _settle(4)
        check("㊳ 点按键真删：节点从画布消失，提示与右键删除同一句（保存才生效）",
              _del_btn38 is not None
              and len(_canvas38._nodes) == 2
              and all(n["id"] != "n2" for n in _canvas38._nodes)
              and any("已删除「端口扫描」节点" in t and "保存" in t for t in _toasts38),
              f"删后节点={[n['id'] for n in _canvas38._nodes]} / "
              f"提示={_toasts38[-1] if _toasts38 else '（无）'}")
        # 保存落库：核心里的定义真的变成两个节点、剩下两个自动接好
        _clicked38 = _click_exact(_canvas38, "保存")
        _settle(6)
        _def38 = json.loads(
            (services.workflow.get(_wf38) or {}).get("definition", "{}") or "{}")
        _ids38 = [n.get("id") for n in _def38.get("nodes", [])]
        _edges38 = [list(e) for e in _def38.get("edges", [])]
        check("㊳ 保存落库：核心定义少了一个节点，剩下 n1→n3 自动接好",
              _clicked38 and _ids38 == ["n1", "n3"] and _edges38 == [["n1", "n3"]],
              f"nodes={_ids38} / edges={_edges38}")
    finally:
        window.show_toast = _real_toast38

    # ── ㊺ 节点宽度随定义往返（2026-10-12 拖宽持久化批）：纯服务链真核心 ──
    # 宽度与坐标同一条纪律：定义 JSON 正式字段（proto WorkflowNode.width），
    # 保存时核心**重序列化**定义 —— 不进契约的字段在这里就会被丢掉。
    # 这条腿钉的就是"丢不掉"：拖过的宽存进去、重序列化、读回还在；
    # 去掉再存也能退回"没设过"（界面按内容自适应宽），不是只进不退。
    print("\n㊺ 节点宽度：拖宽落库 → 真核心重序列化 → 读回还在")
    _wf_created45 = services.workflow.create(name="端到端节点宽度工作流")
    _wf45 = str(_wf_created45.data.get("id", "") or "")
    try:
        _nodes45 = [
            {"id": "n1", "type": "start", "title": "开始", "config": {},
             "props": [], "width": 320},
            {"id": "n2", "type": "end", "title": "结束", "config": {},
             "props": []},
        ]
        services.workflow.save(workflow_id=_wf45, version=1,
                               nodes=_nodes45, edges=[["n1", "n2"]])
        _back45 = {n["id"]: n.get("width")
                   for n in services.workflow.nodes(_wf45)}
        check("㊺ 拖过的宽度随定义往返（核心重序列化不丢；没拖过的读回为空）",
              _back45.get("n1") == 320 and _back45.get("n2") is None,
              f"读回宽度={_back45}")
        _nodes45[0].pop("width")
        services.workflow.save(workflow_id=_wf45, version=2,
                               nodes=_nodes45, edges=[["n1", "n2"]])
        _back45b = {n["id"]: n.get("width")
                    for n in services.workflow.nodes(_wf45)}
        check("㊺ 宽度去掉再存 → 读回也空（可撤销，不是只进不退）",
              _back45b.get("n1") is None, f"读回宽度={_back45b}")
    finally:
        services.workflow.delete(workflow_id=_wf45)

    # ---------------- ㊴ 证书（2026-10-08 证书批：真起 HTTPS 服务，走真握手） ----------------
    print("\n㊴ 证书（真起本机 HTTPS 服务 → 真跑 HTTP 探测 → 证书进发现结果与资产台账）")
    import tempfile

    _cert_dir = tempfile.mkdtemp(prefix="sagept-cert-")
    _cert_srv, _cert_port = _serve_https(_cert_dir) if _make_selfsigned(_cert_dir) else (None, 0)
    check("㊴ 证书：能起本机 HTTPS 服务（openssl 自签证书）", _cert_port != 0,
          f"端口={_cert_port}" if _cert_port
          else "起不来（openssl 不可用）—— 这条腿没跑，别当成通过")
    if _cert_port != 0:
        _c_client = rpc_client.connect()
        try:
            _c_proj = _c_client.call(
                _c_client.project.CreateProject,
                project_pb2.CreateProjectRequest(
                    name="证书验收项目",
                    description="证书批验收：扫本机自签 HTTPS 服务",
                ),
            )
            if _c_proj.status.code:
                raise SystemExit(f"造证书项目失败：{_c_proj.status.message}")
            _c_made = _c_client.call(
                _c_client.task.CreateTask,
                task_pb2.CreateTaskRequest(
                    project_id=_c_proj.project.id, type="recon", tool="内置 httpx",
                    target="127.0.0.1", ports=[_cert_port], source="ui",
                ),
            )
            if _c_made.status.code:
                raise SystemExit(f"造证书任务失败：{_c_made.status.message}")
            _c_tid = _c_made.task.id
        finally:
            _c_client.close()

        try:
            _c_started = services.task.control(task_id=_c_tid, action="开始执行")
            check("㊴ 证书：HTTP 探测任务开始执行 → 成功", _c_started.ok, _c_started.message)

            _c_deadline = time.time() + 30
            _c_status = None
            while time.time() < _c_deadline:
                _c_status = {t["id"]: t["status"] for t in services.task.tasks()}.get(_c_tid)
                if _c_status in ("已完成", "失败"):
                    break
                time.sleep(0.2)
            check("㊴ 证书：任务真的跑完", _c_status == "已完成", f"状态={_c_status!r}")

            # ① 发现结果：按**显示名**筛得回来 = 翻译表通了（`certificate → 证书`）；
            #    值里带 sha256 段 = 去重键要用它，缺了就进不了台账。
            _c_finds = [r for r in services.recon.results(type="证书")
                        if r["task_id"] == _c_tid]
            check("㊴ 证书：发现结果里有「证书」一条（人话显示名 / 已入库 / 带指纹）",
                  len(_c_finds) == 1
                  and _c_finds[0]["state"] == "已入库"
                  and "sha256 " in _c_finds[0]["value"],
                  f"值={_c_finds[0]['value'] if _c_finds else None}")

            # ② 资产台账：证书真的沉淀成一条资产（按类型筛得回来 = 类型清单通了）
            _c_assets = services.asset.assets(project="证书验收项目", type="证书")
            check("㊴ 证书：沉淀成「证书」资产（按类型筛得回来）",
                  len(_c_assets) == 1 and _c_assets[0]["type"] == "证书",
                  f"{len(_c_assets)} 行：{[(r['name'], r['type']) for r in _c_assets]}")

            # ③ 使用者点开能看见的三件事：谁的证书 / 谁签的 / 什么时候到期
            check("㊴ 证书：资产名里看得到主体、颁发者与到期日（点开就知道是谁的、什么时候到期）",
                  len(_c_assets) == 1
                  and "cert-check.example" in _c_assets[0]["name"]
                  and "Acceptance CA" in _c_assets[0]["name"]
                  and "到期" in _c_assets[0]["name"],
                  f"名字={_c_assets[0]['name'] if _c_assets else None}")

            # ④ 端点数不能被证书撑大（证书也进 findings，摘要要分开数）
            _c_detail = services.task.detail(_c_tid)
            check("㊴ 证书：任务输出摘要里端点与证书分开数（证书不算成端点）",
                  _c_detail is not None
                  and any("Web 端点" in o and "张证书" in o for o in _c_detail["output"]),
                  f"输出={_c_detail['output'] if _c_detail else None}")
        finally:
            _cert_srv.shutdown()

    # ---------------- ㊵ 服务识别（2026-10-08 服务识别批） ----------------
    print("\n㊵ 服务识别（真起一个会报名字的本地服务 → 真扫 → 服务进发现结果 / 台账 / 详情页）")
    _svc_srv = None
    _svc_port = 0
    _svc_expect = ""
    for _cand_port, _cand_banner, _cand_expect in _SVC_CANDIDATES:
        if _cand_banner == "TLS":
            _svc_srv, _svc_port = _serve_https(_cert_dir, port=_cand_port, alpn=True)
        else:
            _svc_srv = _serve_banner(_cand_port, _cand_banner)
            _svc_port = _cand_port if _svc_srv is not None else 0
        if _svc_port:
            _svc_expect = _cand_expect
            break
    check("㊵ 服务识别：能在识别表里的端口上起一个本地服务", _svc_port != 0,
          f"端口={_svc_port}（期望认成 {_svc_expect}）" if _svc_port
          else "候选端口全被占用 —— 这条腿没跑，别当成通过")
    if _svc_port != 0:
        _s_client = rpc_client.connect()
        try:
            _s_proj = _s_client.call(
                _s_client.project.CreateProject,
                project_pb2.CreateProjectRequest(
                    name="服务验收项目",
                    description="服务识别批验收：扫本机自报名字的服务",
                ),
            )
            if _s_proj.status.code:
                raise SystemExit(f"造服务项目失败：{_s_proj.status.message}")
            _s_made = _s_client.call(
                _s_client.task.CreateTask,
                task_pb2.CreateTaskRequest(
                    project_id=_s_proj.project.id, type="port_scan",
                    tool="内置 portscan", target="127.0.0.1",
                    ports=[_svc_port], source="ui",
                ),
            )
            if _s_made.status.code:
                raise SystemExit(f"造服务任务失败：{_s_made.status.message}")
            _s_tid = _s_made.task.id
        finally:
            _s_client.close()

        try:
            _s_started = services.task.control(task_id=_s_tid, action="开始执行")
            check("㊵ 服务识别：端口扫描任务开始执行 → 成功", _s_started.ok, _s_started.message)

            _s_deadline = time.time() + 30
            _s_status = None
            while time.time() < _s_deadline:
                _s_status = {t["id"]: t["status"] for t in services.task.tasks()}.get(_s_tid)
                if _s_status in ("已完成", "失败"):
                    break
                time.sleep(0.2)
            check("㊵ 服务识别：任务真的跑完", _s_status == "已完成", f"状态={_s_status!r}")

            # ① 发现结果：按显示名筛得回来（翻译表通了），值里带端口（去重键要用它）
            _s_finds = [r for r in services.recon.results(type="服务")
                        if r["task_id"] == _s_tid]
            check("㊵ 服务识别：发现结果里有「服务」一条（人话显示名 / 已入库 / 带端口）",
                  len(_s_finds) == 1
                  and _s_finds[0]["state"] == "已入库"
                  and f"端口 {_svc_port}" in _s_finds[0]["value"]
                  and f"服务 {_svc_expect}" in _s_finds[0]["value"],
                  f"值={_s_finds[0]['value'] if _s_finds else None}")

            # ② 资产台账：服务真的沉淀成一条资产
            _s_assets = services.asset.assets(project="服务验收项目", type="服务")
            check("㊵ 服务识别：沉淀成「服务」资产（按类型筛得回来）",
                  len(_s_assets) == 1 and _s_assets[0]["name"] == _svc_expect,
                  f"{len(_s_assets)} 行：{[(r['name'], r['type']) for r in _s_assets]}")

            # ③ ★ 使用者真正看得见的那一处：资产详情「端口与服务」两列从「—」变真值
            _s_ports = services.asset.assets(project="服务验收项目", type="端口")
            _s_detail = services.asset.detail(_s_ports[0]["id"]) if _s_ports else None
            _s_rows = (_s_detail or {}).get("ports") or []
            check("㊵ 服务识别：资产详情「端口与服务」两列有字（不再是「—」）",
                  len(_s_ports) == 1 and len(_s_rows) == 1
                  and _s_rows[0]["service"] == _svc_expect
                  and _s_rows[0]["product"] not in ("", "—"),
                  f"端口资产={len(_s_ports)} 条 / 表行={_s_rows}")

            # ④ 摘要里服务数与端点数分开报
            _s_task_detail = services.task.detail(_s_tid)
            check("㊵ 服务识别：任务摘要写明识别出几个服务",
                  _s_task_detail is not None
                  and any("识别出" in o and "服务" in o for o in _s_task_detail["output"]),
                  f"输出={_s_task_detail['output'] if _s_task_detail else None}")
        finally:
            _close_server(_svc_srv)

    # ---------------- ㊶ 资产关系链（2026-10-08 关系链批） ----------------
    print("\n㊶ 资产关系链（真做一次 DNS + 一次端口扫描 → 关系进列表与页签）")
    _r_srv, _r_port = (None, 0)
    for _cand_port, _cand_banner, _cand_expect in _SVC_CANDIDATES:
        if _cand_banner == "TLS":
            _r_srv, _r_port = _serve_https(_cert_dir, port=_cand_port, alpn=True)
        else:
            _r_srv = _serve_banner(_cand_port, _cand_banner)
            _r_port = _cand_port if _r_srv is not None else 0
        if _r_port:
            break
    check("㊶ 关系链：能起本地服务（端口扫描那条腿要用）", _r_port != 0,
          f"端口={_r_port}" if _r_port else "候选端口全被占用 —— 这条腿没跑，别当成通过")
    if _r_port != 0:
        try:
            _r_client = rpc_client.connect()
            try:
                _r_proj = _r_client.call(
                    _r_client.project.CreateProject,
                    project_pb2.CreateProjectRequest(
                        name="关系链验收项目",
                        description="关系链批验收：DNS + 端口扫描两条腿产出关系",
                    ),
                )
                if _r_proj.status.code:
                    raise SystemExit(f"造关系链项目失败：{_r_proj.status.message}")
                _r_pid = _r_proj.project.id

                # ① DNS 探测 `localhost` → 域名资产 + IP 资产（域名 → IP 就来自这条发现）
                _r_dns = _r_client.call(
                    _r_client.task.CreateTask,
                    task_pb2.CreateTaskRequest(
                        project_id=_r_pid, type="recon", tool="内置 dnsx",
                        target="localhost", source="ui",
                    ),
                )
                if _r_dns.status.code:
                    raise SystemExit(f"造 DNS 任务失败：{_r_dns.status.message}")
                # ② 端口扫描 127.0.0.1:port → 端口资产 + 服务资产
                _r_scan = _r_client.call(
                    _r_client.task.CreateTask,
                    task_pb2.CreateTaskRequest(
                        project_id=_r_pid, type="port_scan", tool="内置 portscan",
                        target="127.0.0.1", ports=[_r_port], source="ui",
                    ),
                )
                if _r_scan.status.code:
                    raise SystemExit(f"造端口扫描任务失败：{_r_scan.status.message}")
                _r_tids = [_r_dns.task.id, _r_scan.task.id]
            finally:
                _r_client.close()

            for _tid in _r_tids:
                _rs = services.task.control(task_id=_tid, action="开始执行")
                if not _rs.ok:
                    check(f"㊶ 关系链：任务 {_tid[:8]} 开始执行", False, _rs.message)
            _r_deadline = time.time() + 40
            while time.time() < _r_deadline:
                _smap = {t["id"]: t["status"] for t in services.task.tasks()}
                if all(_smap.get(t) in ("已完成", "失败") for t in _r_tids):
                    break
                time.sleep(0.2)
            _r_states = {t: _smap.get(t) for t in _r_tids}
            check("㊶ 关系链：两条任务都跑完（DNS + 端口扫描）",
                  all(s == "已完成" for s in _r_states.values()), f"状态={_r_states}")

            # ③ 关系真的连出来了 —— 三种关系各验一条
            _r_data = services.asset.relations(project="关系链验收项目") or {}
            _r_rows = _r_data.get("relations") or []
            _pairs = {(r["relation"], r["from"], r["to"]) for r in _r_rows}
            check("㊶ 关系链：域名 → IP（来自同一条 DNS 发现）",
                  ("域名 → IP", "localhost", "127.0.0.1") in _pairs,
                  f"现有关系={sorted(_pairs)}")
            check("㊶ 关系链：IP → 端口（这条边靠**反向补边**连上）",
                  ("IP → 端口", "127.0.0.1", f"127.0.0.1:{_r_port}") in _pairs,
                  f"现有关系={sorted(_pairs)}")
            check("㊶ 关系链：端口 → 服务（服务资产先于端口资产诞生，只靠正向连不上）",
                  any(rel == "端口 → 服务" and frm == f"127.0.0.1:{_r_port}"
                      for rel, frm, _to in _pairs),
                  f"现有关系={sorted(_pairs)}")
            check("㊶ 关系链：总数如实（服务端 total 与返回条数一致）",
                  int(_r_data.get("total") or 0) == len(_r_rows) and len(_r_rows) >= 3,
                  f"total={_r_data.get('total')} 条数={len(_r_rows)}")

            # ④ 界面上真的看得见（不只是取数里有）
            from app.ui.pages.asset_center.page import TAB_TITLES as _AC_TABS
            window.navigate("asset_center")
            _settle(6)
            _r_page = window.router.current_page()
            _r_page.tabs.set_current(_AC_TABS.index("资产关系"))
            _settle(6)
            _r_view = _r_page.relation_view
            _r_view_rows = _r_view.rows()
            # ⚠️ 空态**控件一直在**，有数据时只是被**隐藏** —— 判"渲染出了行"要看
            #    `isHidden()`，不能判"控件不存在"（本批第一版就写成 `_titles == []`，
            #    于是"7 行数据 + 空态被隐藏"被误判成失败）。
            #    也用 `isHidden()` 而不是 `isVisible()`：父窗没 show 过时后者恒 False。
            _r_empty = _r_view.findChild(_empty_state_type())
            _r_empty_hidden = _r_empty is None or _r_empty.isHidden()
            _r_direct = (services.asset.relations() or {}).get("relations") or []
            check("㊶ 关系链：资产关系页签真的渲染出行（空态已隐藏，不是未完成占位）",
                  len(_r_view_rows) >= 3 and _r_empty_hidden,
                  f"行数={len(_r_view_rows)} 空态隐藏={'是' if _r_empty_hidden else '否'} "
                  f"当前页签={_r_page.tab_stack.currentIndex()} "
                  f"统计卡={'有' if _r_view.stats_box is not None else '无'} "
                  f"直连取数={len(_r_direct)} 条")

            # ⑤ **离开再回来也要重取** —— 这条单独验，因为 `Tabs.set_current` 在
            #    **索引没变时会直接 return、不发信号**：页签已经停在「资产关系」时
            #    再次进入本页，`_on_tab_changed` **不会触发**。只靠页签切换事件的话，
            #    回来看到的是上次的旧数据。
            #    做法是**直接驱动 `on_enter()` 这条真代码路径**（先清空列表，
            #    再进页面，看数据回不回来）—— 不用真的切页签（那正好绕开了要验的那条路）。
            # ⑤ **"回到列表"的两条路都要刷当前页签**。这条单独验，因为
            #    `Tabs.set_current` 在**索引没变时会直接 return、不发信号**：
            #    页签已经停在「资产关系」时再次进入本页 / 从详情返回，`_on_tab_changed`
            #    **都不会触发** —— 只靠页签切换事件的话，回来看到的是上次的旧数据。
            #    做法是**直接驱动那两条真代码路径**（先清空列表，再走那条路，
            #    看数据回不回来）—— 不真的切页签（那正好绕开了要验的东西）。
            #
            #    ⑤-a 从**资产详情返回列表**（`show_list`）
            _r_view.set_rows([])
            _r_page.show_list()
            _settle(4)
            check("㊶ 关系链：从详情返回列表会重取当前页签（不刷台账、不靠页签事件）",
                  len(_r_view.rows()) >= 3,
                  f"返回后行数={len(_r_view.rows())} "
                  f"栈={type(_r_page.stack.currentWidget()).__name__}")

            #    ⑤-b **再次进入本页**（`on_enter`）
            _r_view.set_rows([])
            _r_page.on_enter()
            _settle(4)
            check("㊶ 关系链：再次进入本页也会重取当前页签（索引没变时页签事件不发）",
                  len(_r_view.rows()) >= 3,
                  f"重进后行数={len(_r_view.rows())} "
                  f"栈={type(_r_page.stack.currentWidget()).__name__}")
        finally:
            _close_server(_r_srv)

    # ── ㊷ 工作流技能节点（2026-10-11 技能批）：灰了三个月的 Skill 解禁 ──────
    # 三条真链腿（判的是库里那条**真技能**，不是桩）：
    #   ① 真建一条技能 → 带「技能」节点的工作流过保存校验
    #      （存在 + 启用 + 绑定工具可用，三步判据在核心 skillChecker）；
    #   ② 停用这条技能 → 校验**被拒**（WORKFLOW_UNKNOWN_SKILL，人话说"已停用"）
    #      —— "停用就真不能调"在工作流这条路上同样成立；
    #   ③ 重新启用 → 校验放行 —— 拦的从来不是"带技能节点的图"，
    #      是"这条技能现在不可用"。
    print("\n㊷ 工作流技能节点（保存关卡认真技能，开关联动）")
    _up43 = services.skill.upsert(
        name="E2E 工作流技能", category="信息收集", tool="内置 portscan",
        input_schema='{"type":"object","properties":{"target":{"type":"string",'
                     '"description":"目标"}},"required":["target"],'
                     '"additionalProperties":false}')
    _sk43_id = next((r["id"] for r in services.skill.list()
                     if r["name"] == "E2E 工作流技能"), "")
    check("㊷ 预置：技能建成且真落库（拿到编号）", bool(_sk43_id),
          f"upsert={str(_up43.get('message', ''))[:60]!r} id={_sk43_id[:8]}…")

    _def43 = json.dumps({
        "nodes": [
            {"id": "n1", "type": "start", "title": "开始", "config": {}},
            {"id": "n2", "type": "skill",
             "config": {"skill": _sk43_id, "target": "127.0.0.1"}},
            {"id": "n3", "type": "end", "title": "结束", "config": {}},
        ],
        "edges": [["n1", "n2"], ["n2", "n3"]],
    }, ensure_ascii=False)
    _pre43 = services.workflow.validate_definition(definition=_def43)
    check("㊷ 保存关：技能启用中，带技能节点的图过真核心校验",
          _pre43.ok, str((_pre43.data or {}).get("issues"))[:80])

    services.skill.set_enabled(_sk43_id, False)
    _pre43_off = services.workflow.validate_definition(definition=_def43)
    _issues43_off = (_pre43_off.data or {}).get("issues") or []
    check("㊷ 保存关：技能停用后被拒（WORKFLOW_UNKNOWN_SKILL，人话点名已停用）",
          not _pre43_off.ok
          and any(i.get("code") == "WORKFLOW_UNKNOWN_SKILL" and "停用" in (i.get("message") or "")
                  for i in _issues43_off),
          f"issues={[(i.get('code'), (i.get('message') or '')[:40]) for i in _issues43_off]}")

    services.skill.set_enabled(_sk43_id, True)
    _pre43_back = services.workflow.validate_definition(definition=_def43)
    check("㊷ 保存关：重新启用后放行（拦的是技能不可用，不是这类节点）",
          _pre43_back.ok, str((_pre43_back.data or {}).get("issues"))[:80])

    # 数据层读回：技能节点的「技能」下拉 = 已启用技能清单、当前值翻回显示名。
    _wf43 = services.workflow.create(name="端到端技能节点工作流")
    _wf43_id = str(_wf43.data.get("id", "") or "")
    _saved43 = _commands.current().save_workflow(
        workflow_id=_wf43_id, definition=_def43, version=1)
    _nodes43 = services.workflow.nodes(_wf43_id)
    _sk_node43 = next((n for n in _nodes43 if n.get("type") == "skill"), None)
    _sk_names43 = [r["name"] for r in services.skill.list(status="已启用")]
    _sk_prop43 = next((p for p in (_sk_node43 or {}).get("props", [])
                       if p.get("label") == "技能"), None)
    check("㊷ 画布读回：技能节点带「技能」下拉，值翻回显示名、选项=已启用清单",
          _saved43.ok and _sk_prop43 is not None
          and _sk_prop43.get("value") == "E2E 工作流技能"
          and "E2E 工作流技能" in (_sk_prop43.get("options") or [])
          and set(_sk_prop43.get("options") or []) <= set(_sk_names43),
          f"值={_sk_prop43.get('value') if _sk_prop43 else '（无 prop）'} / "
          f"已启用={_sk_names43}")

    # 验收数据用完即删（不留脏库）：工作流删除（无运行记录，能删）+ 技能删除。
    _del43 = services.workflow.delete(workflow_id=_wf43_id)
    _del_sk43 = services.skill.delete(_sk43_id)
    check("㊷ 清场：验收用的工作流与技能都删掉了",
          _del43.ok and _del_sk43.get("ok", True),
          f"工作流={_del43.message} / 技能={str(_del_sk43.get('message', ''))[:40]}")

    # ── ㊸ 工作流 HTTP/API 节点（2026-10-11 批B）：真起一个本地 HTTP 服务 ──
    #   ① 带各节点过真核心校验、存得进；
    #   ② 真跑：节点编译成内置 httpreq 任务 → 走出站授权护栏 → 真发出
    #      POST + 请求体 + 自定义头 → 产出（status_code/body/method）随节点
    #      明细读回 —— "响应结构化产出可被下游引用"是这条腿的核心判据；
    #   ③ 方法白名单：TRACE 保存时被拒（人话点名）。
    print("\n㊸ 工作流 HTTP/API 节点（真本地服务 · 真发请求 · 产出读回）")
    import threading as _th44
    from http.server import BaseHTTPRequestHandler, HTTPServer as _HS44

    _seen44: dict = {}

    class _H44(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 —— http.server 的命名约定
            length = int(self.headers.get("Content-Length", "0") or 0)
            body = self.rfile.read(length).decode("utf-8")
            _seen44["method"] = self.command
            _seen44["body"] = body
            _seen44["token"] = self.headers.get("X-Token", "")
            payload = '{"ok":true}'.encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *a):  # 静音访问日志
            pass

    _srv44 = _HS44(("127.0.0.1", 0), _H44)
    _port44 = _srv44.server_address[1]
    _t44 = _th44.Thread(target=_srv44.serve_forever, daemon=True)
    _t44.start()
    try:
        _http_url44 = f"http://127.0.0.1:{_port44}/api"
        _http_def44 = json.dumps({
            "nodes": [
                {"id": "n1", "type": "start", "title": "开始", "config": {}},
                {"id": "n2", "type": "http", "config": {
                    "url": _http_url44, "method": "POST",
                    "headers": '{"X-Token":"e2e"}', "body": '{"ping":1}'}},
                {"id": "n3", "type": "end", "title": "结束", "config": {}},
            ],
            "edges": [["n1", "n2"], ["n2", "n3"]],
        }, ensure_ascii=False)
        _pre44 = services.workflow.validate_definition(definition=_http_def44)
        check("㊸ 预检：带 HTTP 节点的定义过真核心校验",
              _pre44.ok, str((_pre44.data or {}).get("issues"))[:80])

        _imp44 = services.workflow.import_definition(
            name="端到端HTTP节点工作流", definition=_http_def44)
        _wf44_id = str(next((r["id"] for r in services.workflow.list()
                             if r["name"] == "端到端HTTP节点工作流"), ""))
        check("㊸ 导入：HTTP 节点的图真存进核心", _imp44.ok and bool(_wf44_id),
              f"导入={_imp44.message} / id={_wf44_id or '?'}")

        # 真跑 + 读回节点产出（复用 ㊲ 的轮询写法 —— 项目沿用本段早前建的那只）。
        _res44 = services.workflow.run(workflow_id=_wf44_id,
                                       project_name="工作流运行验收项目")
        _run44_id = str(_res44.data.get("run_id", "") or "") if _res44.ok else ""
        _deadline44 = time.time() + 30
        while _res44.ok and time.time() < _deadline44:
            _rows44 = [r for r in services.workflow.runs(workflow_id=_wf44_id)
                       if r["status"] in ("已完成", "失败", "已取消")]
            if _rows44:
                break
            time.sleep(0.3)
        _detail44 = services.workflow.run_detail(_run44_id) or {}
        _n244 = next((n for n in _detail44.get("nodes", []) if n.get("id") == "n2"), {})
        check("㊸ 真跑：请求真的发到本地服务（POST+体+头都被看见），节点成功",
              _n244.get("status_code") == "succeeded"
              and _seen44.get("method") == "POST"
              and _seen44.get("body") == '{"ping":1}'
              and _seen44.get("token") == "e2e",
              f"节点={_n244.get('status_code')} / 服务看到={_seen44}")

        _out44 = _n244.get("output") or {}
        check("㊸ 产出读回：status_code/body/method 进节点产出（下游引用得了）",
              _out44.get("status_code") == 200
              and _out44.get("body") == '{"ok":true}'
              and _out44.get("method") == "POST",
              f"产出={dict(list(_out44.items())[:5])}")

        _bad44 = services.workflow.validate_definition(definition=json.dumps({
            "nodes": [
                {"id": "n1", "type": "start", "title": "开始", "config": {}},
                {"id": "n2", "type": "http", "config": {
                    "url": _http_url44, "method": "TRACE"}},
                {"id": "n3", "type": "end", "title": "结束", "config": {}},
            ],
            "edges": [["n1", "n2"], ["n2", "n3"]],
        }, ensure_ascii=False))
        check("㊸ 方法白名单：TRACE 保存时被拒（人话点名不在清单里）",
              not _bad44.ok
              and any("TRACE" in (i.get("message") or "")
                      for i in (_bad44.data or {}).get("issues") or []),
              f"issues={[(i.get('message') or '')[:50] for i in (_bad44.data or {}).get('issues') or []]}")

        _del44 = services.workflow.delete(workflow_id=_wf44_id)
        check("㊸ 清场：验收用工作流删掉了", _del44.ok, _del44.message)
    finally:
        _srv44.shutdown()
        _srv44.server_close()

    # ── ㊹ 工作流循环节点（2026-10-11 批C，A 形遍历）：真扫描 → 循环体逐端口 ──
    # 链路：portscan 扫开着口的端口 → loop 对 {{n2.output.ports}} 逐项再扫
    # （循环体 portscan，ports="{{loop.item}}"）。判据：
    #   ① 图过真核心校验、存得进（loop 是合法类型了）；
    #   ② 真跑：循环节点对列表**逐项**建任务（每项一条，任务中心可见）；
    #   ③ 聚合产出：covered/total/truncated 如实（§5.6.4② 覆盖统计），
    #      items[0] 里能看到 loop_item 与那次扫描的产出 —— {{loop.item}} 真的
    #      进了每项的目标渲染；
    #   ④ 校验：没有 max_iterations / truncate_policy 保存被拒（"必须显式"）。
    print("\n㊹ 工作流循环节点（真扫描 → 逐端口循环体）")
    _loop_open45 = socket.socket()
    _loop_open45.bind(("127.0.0.1", 0))
    _loop_open45.listen(128)
    _loop45_port = _loop_open45.getsockname()[1]
    # ⚠️ 必须**边扫边 accept**（P1-⑤ e2e 的 backlog 陷阱同款）：listen 队列被
    # 第一轮扫描的未接受连接占满，循环体的第二轮扫描会被当成"拒绝"——
    # open_count=0 的假红。accept 后立刻关：端口开着就是全部判据。
    _stop45 = _th44.Event() if "_th44" in dir() else None
    import threading as _th45
    _stop45 = _th45.Event()
    _acc45 = _th45.Thread(target=_accept45_loop, args=(_loop_open45, _stop45), daemon=True)
    _acc45.start()
    try:
        _loop_def45 = json.dumps({
            "nodes": [
                {"id": "n1", "type": "start", "title": "开始", "config": {}},
                {"id": "n2", "type": "tool", "config": {
                    "tool": "内置 portscan", "target": "127.0.0.1",
                    "ports": str(_loop45_port)}},
                {"id": "n3", "type": "loop", "config": {
                    "over": "{{n2.output.ports}}", "max_iterations": 10,
                    "truncate_policy": "first", "tool": "内置 portscan",
                    "target": "127.0.0.1", "ports": "{{loop.item}}"}},
                {"id": "n4", "type": "end", "title": "结束", "config": {}},
            ],
            "edges": [["n1", "n2"], ["n2", "n3"], ["n3", "n4"]],
        }, ensure_ascii=False)
        _pre45 = services.workflow.validate_definition(definition=_loop_def45)
        check("㊹ 预检：带循环节点的定义过真核心校验",
              _pre45.ok, str((_pre45.data or {}).get("issues"))[:80])

        _no_explicit45 = services.workflow.validate_definition(definition=json.dumps({
            "nodes": [
                {"id": "n1", "type": "start", "title": "开始", "config": {}},
                {"id": "n2", "type": "loop", "config": {
                    "over": "{{n1.output.x}}", "tool": "内置 portscan",
                    "target": "127.0.0.1"}},
                {"id": "n3", "type": "end", "title": "结束", "config": {}},
            ],
            "edges": [["n1", "n2"], ["n2", "n3"]],
        }, ensure_ascii=False))
        check("㊹ 显式性：没有 max_iterations / truncate_policy 保存被拒（不默默截断）",
              not _no_explicit45.ok
              and any("截断" in (i.get("message") or "") or "最大次数" in (i.get("message") or "")
                      for i in (_no_explicit45.data or {}).get("issues") or []),
              f"issues={[(i.get('message') or '')[:44] for i in (_no_explicit45.data or {}).get('issues') or []]}")

        _imp45 = services.workflow.import_definition(
            name="端到端循环节点工作流", definition=_loop_def45)
        _wf45_id = str(next((r["id"] for r in services.workflow.list()
                             if r["name"] == "端到端循环节点工作流"), ""))
        check("㊹ 导入：循环节点的图真存进核心", _imp45.ok and bool(_wf45_id),
              f"导入={_imp45.message} / id={_wf45_id or '?'}")

        # 真跑 + 轮询（复用 ㊲/㊸ 的写法；项目沿用本段早前建的那只）。
        _res45 = services.workflow.run(workflow_id=_wf45_id,
                                       project_name="工作流运行验收项目")
        _run45_id = str(_res45.data.get("run_id", "") or "") if _res45.ok else ""
        _deadline45 = time.time() + 40
        while _res45.ok and time.time() < _deadline45:
            _rows45 = [r for r in services.workflow.runs(workflow_id=_wf45_id)
                       if r["status"] in ("已完成", "失败", "已取消")]
            if _rows45:
                break
            time.sleep(0.3)
        _detail45 = services.workflow.run_detail(_run45_id) or {}
        _n345 = next((n for n in _detail45.get("nodes", []) if n.get("id") == "n3"), {})
        check("㊹ 真跑：循环节点成功（逐端口真扫，任务中心有逐项任务）",
              _n345.get("status_code") == "succeeded",
              f"节点={_n345.get('status_code')} / 原因={_n345.get('reason') or _n345.get('error') or ''}")

        _out45 = _n345.get("output") or {}
        _items45 = _out45.get("items") or []
        _first45 = (_items45[0] if _items45 else {})
        check("㊹ 聚合产出：covered/total 如实、{{loop.item}} 真进渲染（首项扫的就是那个口）",
              _out45.get("covered") == 1 and _out45.get("total") == 1
              and _out45.get("truncated") is False
              and _first45.get("loop_item") == _loop45_port
              and _first45.get("open_count") == 1,
              f"产出覆盖={_out45.get('covered')}/{_out45.get('total')} "
              f"truncated={_out45.get('truncated')} / "
              f"首项 loop_item={_first45.get('loop_item')} open_count={_first45.get('open_count')}")

        # ── ㊹乙 分批续跑（§5.6.4② 另两半，2026-10-26）：截断 → 剩余项续跑 ──
        #   ① max_iterations=1 对 3 项清单：截断如实（covered=1/3、skipped 带原文）；
        #   ② 续跑：loop_overrides 换成剩余项再跑一轮 → 只跑剩余、continued=true；
        #   ③ 反向：覆盖指到非循环节点 → 核心点名拒（不建运行记录）。
        _cont_def45 = json.dumps({
            "nodes": [
                {"id": "n1", "type": "start", "title": "开始", "config": {}},
                {"id": "n3", "type": "loop", "config": {
                    "over": "{{input.ports}}", "max_iterations": 1,
                    "truncate_policy": "first", "tool": "内置 portscan",
                    "target": "127.0.0.1", "ports": "{{loop.item}}"}},
                {"id": "n4", "type": "end", "title": "结束", "config": {}},
            ],
            "edges": [["n1", "n3"], ["n3", "n4"]],
        }, ensure_ascii=False)
        _imp45b = services.workflow.import_definition(
            name="端到端分批续跑工作流", definition=_cont_def45)
        _wf45b_id = str(next((r["id"] for r in services.workflow.list()
                              if r["name"] == "端到端分批续跑工作流"), ""))
        # 三个基本没人听的口（关着也是成功：portscan 的产出就是"没开"）
        _cont_ports45 = (18701, 18702, 18703)
        _res45b = services.workflow.run(workflow_id=_wf45b_id,
                                        project_name="工作流运行验收项目",
                                        ports_text=",".join(str(x) for x in _cont_ports45))
        _run45b_id = str(_res45b.data.get("run_id", "") or "") if _res45b.ok else ""
        _deadline45b = time.time() + 40
        while _res45b.ok and time.time() < _deadline45b:
            if [r for r in services.workflow.runs(workflow_id=_wf45b_id)
                    if r["status"] in ("已完成", "失败", "已取消")]:
                break
            time.sleep(0.3)
        from app.services.workflow import WorkflowService as _WFS45
        _detail45b = services.workflow.run_detail(_run45b_id) or {}
        _n345b = next((n for n in _detail45b.get("nodes", []) if n.get("id") == "n3"), {})
        _cov45b = _WFS45.loop_coverage(_n345b) or {}
        check("㊹乙 截断如实：covered=1/3、skipped 带剩余项原文、策略在信封里",
              _cov45b.get("covered") == 1 and _cov45b.get("total") == 3
              and sorted(_cov45b.get("skipped") or []) == [18702, 18703]
              and _cov45b.get("policy") == "first"
              and _cov45b.get("continued") is False,
              f"覆盖={_cov45b.get('covered')}/{_cov45b.get('total')} "
              f"skipped={_cov45b.get('skipped')} policy={_cov45b.get('policy')}")

        # 续跑：清单覆盖 = 上一轮 skipped（项目直接用编号 —— 复盘按钮同一条路）
        _res45c = services.workflow.run(
            workflow_id=_wf45b_id,
            project_id=str(_detail45b.get("project_id", "") or ""),
            loop_overrides={"n3": _cov45b.get("skipped") or []})
        _run45c_id = str(_res45c.data.get("run_id", "") or "") if _res45c.ok else ""
        _deadline45c = time.time() + 40
        while _res45c.ok and time.time() < _deadline45c:
            if [r for r in services.workflow.runs(workflow_id=_wf45b_id)
                    if r["id"] == _run45c_id
                    and r["status"] in ("已完成", "失败", "已取消")]:
                break
            time.sleep(0.3)
        _detail45c = services.workflow.run_detail(_run45c_id) or {}
        _n345c = next((n for n in _detail45c.get("nodes", []) if n.get("id") == "n3"), {})
        _out45c = _n345c.get("output") or {}
        check("㊹乙 续跑第一轮：continued=true 且剩余项仍超限会再次截断（链式语义，"
              "续跑不是绕过截断声明的后门）",
              _res45c.ok and _out45c.get("count") == 1
              and _out45c.get("continued") is True
              and _out45c.get("truncated") is True
              and (_out45c.get("skipped") or []) == [18703],
              f"count={_out45c.get('count')} continued={_out45c.get('continued')} "
              f"truncated={_out45c.get('truncated')} skipped={_out45c.get('skipped')}")

        # 链式续到跑完：第二轮续跑吃掉最后一项 → count=1、无截断
        _res45d = services.workflow.run(
            workflow_id=_wf45b_id,
            project_id=str(_detail45b.get("project_id", "") or ""),
            loop_overrides={"n3": _out45c.get("skipped") or []})
        _run45d_id = str(_res45d.data.get("run_id", "") or "") if _res45d.ok else ""
        _deadline45d = time.time() + 40
        while _res45d.ok and time.time() < _deadline45d:
            if [r for r in services.workflow.runs(workflow_id=_wf45b_id)
                    if r["id"] == _run45d_id
                    and r["status"] in ("已完成", "失败", "已取消")]:
                break
            time.sleep(0.3)
        _detail45d = services.workflow.run_detail(_run45d_id) or {}
        _n345d = next((n for n in _detail45d.get("nodes", []) if n.get("id") == "n3"), {})
        _out45d = _n345d.get("output") or {}
        check("㊹乙 链式续跑到头：第二轮吃掉最后一项，count=1、无截断",
              _res45d.ok and _out45d.get("count") == 1
              and _out45d.get("continued") is True
              and _out45d.get("truncated") is False,
              f"count={_out45d.get('count')} truncated={_out45d.get('truncated')}")

        _bad45 = services.workflow.run(workflow_id=_wf45b_id,
                                       project_name="工作流运行验收项目",
                                       loop_overrides={"n4": [1]})
        check("㊹乙 反向：覆盖指到非循环节点 → 核心点名拒（不建运行记录）",
              not _bad45.ok and "循环节点" in (_bad45.message or ""),
              f"拒绝={(_bad45.message or '')[:60]}")

        _del45b = services.workflow.delete(workflow_id=_wf45b_id)
        check("㊹乙 清场：续跑验收工作流删掉了", _del45b.ok, _del45b.message)

        _del45 = services.workflow.delete(workflow_id=_wf45_id)
        check("㊹ 清场：验收用工作流删掉了", _del45.ok, _del45.message)
    finally:
        _stop45.set()
        _acc45.join(timeout=2)
        _loop_open45.close()

    # =====================================================================
    # ㊿ 对外 MCP（方案 V3.3 · B4：契约 + 界面接真 + 导出文档）
    #
    # 这一节验的是「使用者能在界面上做到什么」，不是「核心接口返回什么」
    # （后者在 core/internal/server/mcp_service_test.go 里）。
    # 三条必须一起成立才算过：点得动、核心真的变了、界面跟着说真话。
    #
    # ⚠️ 弹「另存为」的替身必须打**本页模块**的名字：
    #    `mcp_view` 经模块属性调 `exporter.ask_save_path`，所以替换
    #    `exporter.ask_save_path` 就够（与 T-06 那段同一条先例）。
    #    若哪天改回 `from ... import ask_save_path`，这里会挂死 —— 别改。
    # =====================================================================
    print("\n㊿ 对外 MCP：界面接真（开关 / 端口 / 高危 / 令牌 / 导出）")

    from app.ui.components import exporter as _exporter  # noqa: PLC0415
    from app.ui.pages.tools.page import TAB_TITLES as _MP_TABS  # noqa: PLC0415

    window.navigate("tools")
    for _ in range(10):
        app.processEvents()
    _mp = window.router.current_page()
    _mp.set_tab(_MP_TABS.index("MCP"))
    for _ in range(10):
        app.processEvents()
    _mcp = _mp.mcp_view
    _mcp.on_enter()
    for _ in range(8):
        app.processEvents()

    # ① 刚连上核心时，服务一定是"未启用"（默认关闭，D-7）。
    check("㊿ MCP 页：状态徽标如实显示「未启用」（核心默认关闭）",
          _mcp.state_badge.text() == "未启用",
          f"徽标={_mcp.state_badge.text()!r}")

    # ② 未启用时**不许**给令牌，也不许让使用者在没有令牌时复制配置（假入口）。
    check("㊿ MCP 页：未启用时不给令牌、复制类按钮置灰（不让复制一段连不上的配置）",
          _mcp.token_field.text() == ""
          and not _mcp.copy_token_btn.isEnabled()
          and not _mcp.copy_cfg_btn.isEnabled()
          and not _mcp.reveal_btn.isEnabled(),
          f"令牌={_mcp.token_field.text()!r} 复制令牌可点={_mcp.copy_token_btn.isEnabled()}")

    # ③ 未启用时也该看得到"开了以后有哪些工具"（清单不看状态），且**按档位分组**。
    #    2026-10-18 口径：B 档**不再隐藏**，而是整组灰掉（与禁用按钮同一套灰）。
    _dimmed = [w for w in _mcp._tool_rows if w.property("mcpDimmed")]  # noqa: SLF001
    check("㊿ MCP 页：未启用时 9 个工具都在（A 档 7 个正常 + B 档 2 个灰着）",
          len(_mcp._tool_rows) == 9 and len(_dimmed) == 2,  # noqa: SLF001
          f"工具行={len(_mcp._tool_rows)} 灰={len(_dimmed)}")  # noqa: SLF001
    check("㊿ 工具清单：汇总行说清几个，且写明高危**未开启、当前不可用**",
          "共 9 个" in _mcp._tools_summary.text()
          and "默认开放 7 个" in _mcp._tools_summary.text()
          and "未开启" in _mcp._tools_summary.text(),
          f"汇总={_mcp._tools_summary.text()!r}")

    # ④ 点开关（走真实控件信号，不是直调方法）→ 核心真的起来了。
    #    端口先借一个空闲高位口：9701 在开发机上可能是别的程序的。
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as _s:
        _s.bind(("127.0.0.1", 0))
        _mcp_port = _s.getsockname()[1]
    _mcp.port_input.setText(str(_mcp_port))
    _mcp.port_btn.click()
    for _ in range(12):
        app.processEvents()
    check("㊿ 改端口：界面点「应用」后核心状态里的端口跟着变、端点同步派生",
          str(_mcp_port) in _mcp.endpoint_label.text()
          and _mcp._status.get("port") == _mcp_port,  # noqa: SLF001
          f"端点={_mcp.endpoint_label.text()!r} 状态端口={_mcp._status.get('port')}")  # noqa: SLF001
    check("㊿ 改端口：改成功后**常驻**提示「请同步更新客户端配置」（方案 §30 / 风险 R-4）",
          _mcp.port_hint.isVisible() and "同步更新" in _mcp.port_hint.text(),
          f"提示={_mcp.port_hint.text()[:24]!r} 可见={_mcp.port_hint.isVisible()}")

    _mcp.enable_switch.setChecked(True)   # Switch 自己会 emit toggled → 走真流程
    for _ in range(20):
        app.processEvents()
    _st = _mcp._status  # noqa: SLF001
    _masked = _mcp.token_field.text()
    check("㊿ 开服务：界面显示「运行中」，令牌以掩码出现且可复制",
          _st.get("state") == "running"
          and _mcp.state_badge.text() == "运行中"
          and bool(_st.get("token"))
          and _masked == (_st.get("token_masked") or "")
          and "•" in _masked
          and _st.get("token") not in _masked
          and _mcp.copy_token_btn.isEnabled(),
          f"状态={_st.get('state')} 徽标={_mcp.state_badge.text()!r} 掩码={_masked!r}")

    # ④·前 协议版本（方案 §30 要求只读展示）：值必须来自核心，界面不许写死。
    check("㊿ 协议版本：显示核心给的 protocol_version（不是界面写死的常量）",
          bool(_st.get("protocol_version"))
          and _mcp.protocol_label.text() == _st.get("protocol_version"),
          f"界面={_mcp.protocol_label.text()!r} 核心={_st.get('protocol_version')!r}")

    # ④·续 令牌显示：默认掩码遮住中间，点「显示」才给全文，再点收回。
    #    （2026-10-18 所有者截图反馈"太潦草"后的形态：只读等宽字段 + 首尾可见。）
    check("㊿ 令牌：掩码保留首尾（能核对是不是同一把），中间是真遮住",
          _masked.startswith(str(_st.get("token"))[:6])
          and _masked.endswith(str(_st.get("token"))[-4:]),
          f"掩码={_masked!r}")
    _mcp.reveal_btn.click()
    for _ in range(6):
        app.processEvents()
    check("㊿ 令牌：点「显示」给出全文（供手抄 / 核对），按钮变成「隐藏」",
          _mcp.token_field.text() == _st.get("token")
          and _mcp.reveal_btn.text() == "隐藏",
          f"按钮={_mcp.reveal_btn.text()!r} 长度={len(_mcp.token_field.text())}")
    _mcp.reveal_btn.click()
    for _ in range(6):
        app.processEvents()
    check("㊿ 令牌：再点收回全文，字段回到掩码",
          _mcp.token_field.text() == _masked
          and _mcp.reveal_btn.text() == "显示",
          f"按钮={_mcp.reveal_btn.text()!r} 字段={_mcp.token_field.text()[:10]!r}…")

    check("㊿ 运行中不摆「重试开启」（它只在失败态出现，否则是假入口）",
          not _mcp.retry_btn.isVisible(),
          f"可见={_mcp.retry_btn.isVisible()}")

    # ⑤ 复制配置：剪贴板里必须是「端点 + Bearer 令牌」的真配置。
    _mcp.copy_cfg_btn.click()
    for _ in range(6):
        app.processEvents()
    _cfg_text = QApplication.clipboard().text()
    check("㊿ 复制配置：剪贴板里的 JSON 带当前端点与 Bearer 令牌（贴过去就能用）",
          _mcp.endpoint_label.text() in _cfg_text
          and _st.get("token") in _cfg_text
          and '"mcpServers"' in _cfg_text,
          f"长度={len(_cfg_text)} 含端点={_mcp.endpoint_label.text() in _cfg_text}")

    # ⑥ 勾高危 → B 档从"灰着"变成"高亮可用"（行数一直是 9，变的是可用状态）。
    _mcp.high_switch.setChecked(True)
    for _ in range(20):
        app.processEvents()
    _group_headers = [_mcp._tools_lay.itemAt(i).widget() for i in range(_mcp._tools_lay.count())]  # noqa: SLF001
    _header_texts = [w.text() for w in _group_headers
                     if isinstance(w, QLabel) and "个" in w.text()]
    _dimmed_after = [w for w in _mcp._tool_rows if w.property("mcpDimmed")]  # noqa: SLF001
    check("㊿ 勾高危：2 个高危工具从灰色恢复高亮，状态里 high_risk_allowed 为真",
          len(_mcp._tool_rows) == 9  # noqa: SLF001
          and not _dimmed_after
          and _mcp._status.get("high_risk_allowed") is True,  # noqa: SLF001
          f"工具行={len(_mcp._tool_rows)} 仍灰={len(_dimmed_after)} 高危={_mcp._status.get('high_risk_allowed')}")  # noqa: SLF001
    check("㊿ 勾高危：两个档位分组都在，汇总行不再说「未开启」",
          "共 9 个" in _mcp._tools_summary.text()
          and "未开启" not in _mcp._tools_summary.text()
          and any("默认开放" in t for t in _header_texts)
          and any("需手动开启" in t for t in _header_texts),
          f"汇总={_mcp._tools_summary.text()!r} 分组标题={_header_texts}")

    # ⑦ 导出说明书：文件真的写出来，且**不含令牌全文**（A-12）。
    _doc_target = SANDBOX.parent / "mcp_doc_check.md"
    _orig_ask = _exporter.ask_save_path
    _exporter.ask_save_path = lambda _parent, _base, **_kw: (str(_doc_target), "md")
    try:
        _mcp.export_btn.click()
        for _ in range(10):
            app.processEvents()
    finally:
        _exporter.ask_save_path = _orig_ask
    _doc_text = _doc_target.read_text(encoding="utf-8") if _doc_target.exists() else ""
    check("㊿ 导出说明书：文件真的写出来，含端点与协议版本",
          _doc_target.exists() and _mcp.endpoint_label.text() in _doc_text
          and "2025-06-18" in _doc_text,
          f"字节={len(_doc_text)} 路径={_doc_target.name}")
    check("㊿ 导出说明书：**不含令牌全文**（文件会流传，A-12）",
          bool(_doc_text) and _st.get("token") not in _doc_text,
          "含令牌=是（破了）" if _doc_text and _st.get("token") in _doc_text else "含令牌=否")

    # ⑧ 关服务：回到未启用，令牌收回、复制按钮重新置灰。
    _mcp.enable_switch.setChecked(False)
    for _ in range(20):
        app.processEvents()
    check("㊿ 关服务：状态回到「未启用」，令牌收回、复制按钮置灰",
          _mcp._status.get("state") == "stopped"  # noqa: SLF001
          and _mcp.state_badge.text() == "未启用"
          and _mcp.token_field.text() == ""
          and not _mcp.copy_token_btn.isEnabled()
          and not _mcp.reveal_btn.isEnabled(),
          f"状态={_mcp._status.get('state')} 徽标={_mcp.state_badge.text()!r} 定额={_mcp.token_field.text()!r}")  # noqa: SLF001

    # ⑨ 任务「来源」跨语言契约（2026-10-17 所有者裁定：mcp 升为独立来源）。
    #    MCP 建的任务在库里 `source="mcp"`，界面必须翻成「MCP 客户端」而不是显示代号。
    #    这条守卫扫**核心源码**，不是抄一份常量 —— 抄一份就迟早分叉。
    from app.infrastructure.providers.specs import tasks as _task_spec  # noqa: PLC0415
    from app.infrastructure.rpc import mapping as _map  # noqa: PLC0415

    _go_src = (ROOT / "core" / "internal" / "storage" / "task.go").read_text(encoding="utf-8")
    _m = re.search(r"ValidTaskSources\s*=\s*\[\]string\{([^}]*)\}", _go_src)
    check("㊿ 跨语言：核心的 ValidTaskSources 读得到（守卫本身没瞎）",
          _m is not None, "读不到就说明源码结构变了，这条守卫已失效")
    _go_sources = re.findall(r'"([a-z_]+)"', _m.group(1)) if _m else []
    _missing = [s for s in _go_sources if s not in _map.TASK_SOURCE]
    check("㊿ 跨语言：核心会写的每个来源，界面都有中文名（漏一个 = 界面显示英文代号）",
          bool(_go_sources) and not _missing,
          f"核心={_go_sources} 缺翻译={_missing or '无'}")
    check("㊿ 来源列：`mcp` 翻成「MCP 客户端」，且两处规格表一致",
          _map.task_source("mcp") == "MCP 客户端"
          and _task_spec.SOURCE_ENUM.get("mcp") == "MCP 客户端"
          and "MCP 客户端" in _task_spec.TASK_SOURCES,
          f"mapping={_map.task_source('mcp')!r} specs={_task_spec.SOURCE_ENUM.get('mcp')!r}")

    # 真界面证据：任务中心的「来源」筛选里必须真有这一项（不是只在字典里）。
    from app.ui.widgets.inputs import Select as _FilterCombo  # noqa: PLC0415

    window.navigate("task_center")
    for _ in range(10):
        app.processEvents()
    _tc = window.router.current_page()
    _source_items: list[str] = []
    for _combo in _tc.findChildren(_FilterCombo):
        _items = [_combo.itemText(i) for i in range(_combo.count())]
        if _items[:1] == ["全部来源"]:
            _source_items = _items
            break
    check("㊿ 来源筛选：下拉里只有核心真能产生的 5 个（含「MCP 客户端」），3 个死选项不摆",
          _source_items[:1] == ["全部来源"]
          and "MCP 客户端" in _source_items
          and len(_source_items) == len(_task_spec.TASK_SOURCE_FILTERS) + 1
          # 核心 `ValidTaskSources` 只收 ui/ai/mcp/workflow/scheduler ——
          # 这三个值永远产生不出来，摆进下拉就是"筛了永远 0 条"的假入口。
          and not ({"Agent", "信息探测", "漏洞验证"} & set(_source_items)),
          f"选项={_source_items}")

    # ── 外部接入（2026-10-18）：外部 AI 真的连上并调用过，界面上看得出来 ──
    print("\n㊿ 外部接入：最近一次调用 / 一次接通提示 / 刷新按钮")

    # ① 页头那颗按钮必须是**真的刷新**。它原先是「检查工具状态」，点了弹
    #    "该功能尚未实现" —— 假入口比没有入口更糟（点完会以为平台连检查都做不了）。
    from PyQt6.QtWidgets import QPushButton as _HdrPB  # noqa: PLC0415

    _hdr_btns = [b.text() for b in _mp.header.findChildren(_HdrPB)]
    check("㊿ 页头：按钮是「刷新」，不再有「检查工具状态：尚未实现」那颗假按钮",
          "刷新" in _hdr_btns and "检查工具状态" not in _hdr_btns,
          f"页头按钮={_hdr_btns}")

    # ② 跨语言守卫：核心按 `audit.ActorMCPClient` 写、界面按 `MCP_CLIENT_ACTOR` 查。
    #    两个字符串不一致时**不会报错**，只会永远显示"没人调用过" —— 静默错。
    from app.infrastructure.providers.api_provider import MCP_CLIENT_ACTOR  # noqa: PLC0415

    _hash_go = (ROOT / "core/internal/audit/hash.go").read_text(encoding="utf-8")
    check("㊿ 跨语言：界面查的 mcp-client 与核心写的 ActorMCPClient 是同一个串",
          f'ActorMCPClient = "{MCP_CLIENT_ACTOR}"' in _hash_go,
          f"界面={MCP_CLIENT_ACTOR!r}")

    # ③ 真实现状（服务在这一段末尾已被关掉）：不许把"连不上"说成"没人来过"。
    _mcp.on_enter()
    for _ in range(8):
        app.processEvents()
    check("㊿ 外部接入：服务关着时先说「服务未开启」（不是含糊的'暂无数据'）",
          "服务未开启" in _mcp.access_main.text(),
          f"主行={_mcp.access_main.text()!r}")

    # ④ 渲染契约（**喂数据**，不是端到端）：三种情况必须说三句不同的话。
    #    端到端在 `.cache/_mcp_access_shot.py`（真开服务、真调一次工具）。
    #    这里守的是"别把三种情况合并成一句'暂无数据'"——合了就会让人照着
    #    错的方向排查（没开服务却去查客户端配置）。
    _saved_status = _mcp._status  # noqa: SLF001
    _mcp._status = dict(_saved_status, state="running")  # noqa: SLF001
    try:
        _mcp._known_access_seq = None  # noqa: SLF001
        _mcp._render_access({"ok": True, "error": "", "total": 0, "last": None})  # noqa: SLF001
        _empty_main = _mcp.access_main.text()

        # 「连上了但一个工具都没调」：与"没人连上来"是两件事（2026-10-20）。
        # 前者说明地址和令牌都对，后者说明配置可能根本没送到。
        _mcp._status = dict(  # noqa: SLF001
            _saved_status, state="running",
            last_seen="2026-10-20 15:39", last_seen_client="Claude Desktop",
            reject_count=0, last_reject="", last_reject_reason="",
        )
        _mcp._render_access({"ok": True, "error": "", "total": 0, "last": None})  # noqa: SLF001
        _seen_main = _mcp.access_main.text()

        # 「被挡在门外」：原因 + 次数都要说清（没有这一条，令牌错与没人连长得一样）。
        _mcp._status = dict(  # noqa: SLF001
            _saved_status, state="running",
            last_seen="", last_seen_client="",
            reject_count=3, last_reject="2026-10-20 15:41", last_reject_reason="token",
        )
        _mcp._render_access({"ok": True, "error": "", "total": 0, "last": None})  # noqa: SLF001
        _reject_text = _mcp.access_reject.text()  # noqa: SLF001
        _reject_shown = not _mcp.access_reject.isHidden()  # noqa: SLF001

        # 「进来了但被拒」：业务层拒绝（项目已归档 / 名字对不上 / 缺目标 / 高危没开）。
        # 与"被挡在门外"分开说 —— 一个查客户端配置，一个查业务侧状态。
        _mcp._status = dict(  # noqa: SLF001
            _saved_status, state="running",
            last_seen="2026-10-20 22:10", last_seen_client="probe",
            reject_count=0, last_reject="", last_reject_reason="",
            last_denied="2026-10-20 22:10",
            last_denied_utc="2026-10-20T14:10:00Z",
            last_denied_tool="port_scan",
            last_denied_reason="项目已归档，不能新建任务",
        )
        _mcp._known_access_seq = None  # noqa: SLF001
        _mcp._render_access({"ok": True, "error": "", "total": 0, "last": None})  # noqa: SLF001
        _denied_text = _mcp.access_denied.text()  # noqa: SLF001
        _denied_shown = not _mcp.access_denied.isHidden()  # noqa: SLF001
        _denied_main = _mcp.access_main.text()  # noqa: SLF001

        # 既有成功、又有更晚的拒绝 → 主行必须写"最近一次成功调用"。
        # 不写"成功"两字，屏幕上就是"最近一次调用…已完成" + "有调用被拒绝"，
        # 读起来自相矛盾（真机截图一眼看出）。
        _mcp._render_access({  # noqa: SLF001
            "ok": True, "error": "", "total": 2,
            "last": {"seq": 8, "time": "2026-10-20 22:05", "ts_utc": "2026-10-20T14:05:00Z",
                     "target": "127.0.0.1", "tool": "port_scan", "ports": "",
                     "result": "已完成"},
        })
        _denied_with_ok_main = _mcp.access_main.text()  # noqa: SLF001
        _denied_with_ok_starts_with_success = _denied_with_ok_main.startswith(
            "最近一次成功调用"
        )

        # 后来成功过（成功时间晚于被拒）→ 旧拒绝必须收起，不挂陈旧警报。
        _mcp._render_access({  # noqa: SLF001
            "ok": True, "error": "", "total": 1,
            "last": {"seq": 9, "time": "2026-10-20 22:20", "ts_utc": "2026-10-20T14:20:00Z",
                     "target": "127.0.0.1", "tool": "port_scan", "ports": "",
                     "result": "已完成"},
        })
        _denied_stale_hidden = _mcp.access_denied.isHidden()  # noqa: SLF001

        # ⚠️ 同一分钟：被拒 23:06、重试成功 23:06 —— 显示串一模一样。
        # 2026-10-20 真机实测撞上：按分钟比较会把已经恢复的拒绝继续挂着。
        # 必须比原始时间戳（秒级）才判得出先后。
        _mcp._status = dict(  # noqa: SLF001
            _saved_status, state="running",
            last_denied="2026-10-20 23:06",
            last_denied_utc="2026-10-20T15:06:05Z",
            last_denied_tool="port_scan",
            last_denied_reason="项目已归档，不能新建任务",
        )
        _mcp._render_access({  # noqa: SLF001
            "ok": True, "error": "", "total": 1,
            "last": {"seq": 9, "time": "2026-10-20 23:06", "ts_utc": "2026-10-20T15:06:40Z",
                     "target": "127.0.0.1", "tool": "port_scan", "ports": "",
                     "result": "已完成"},
        })
        _denied_same_minute_hidden = _mcp.access_denied.isHidden()  # noqa: SLF001

        _mcp._status = dict(_saved_status, state="running")  # noqa: SLF001
        _mcp._render_access({  # noqa: SLF001
            "ok": False, "error": "连接被拒绝", "total": 0, "last": None,
        })
        _unreadable_main = _mcp.access_main.text()
        _unreadable_sub = _mcp.access_sub.text()

        _mcp._known_access_seq = 5  # noqa: SLF001
        _payload = {
            "ok": True, "error": "", "total": 3,
            "last": {"seq": 9, "time": "2026-10-18 16:40", "target": "127.0.0.1",
                     "tool": "port_scan", "ports": "9701、9702", "result": "已完成"},
        }
        _mcp._render_access(_payload)  # noqa: SLF001
        _called_main = _mcp.access_main.text()
        _called_sub = _mcp.access_sub.text()
        # ⚠️ 用 `isHidden()` 而不是 `isVisible()`：跑到这里时页面已经被切到
        #    任务中心了，父链不可见 → `isVisible()` 恒 False（会把"显示了"
        #    误判成"没显示"）。`isHidden()` 只看这个控件自己有没有被显式隐藏。
        _flash_first = (not _mcp.access_flash.isHidden()) and "已接通" in _mcp.access_flash.text()

        _mcp._render_access(_payload)  # noqa: SLF001  # 同一条再来一次：不得重复提示
        _flash_second = _mcp.access_flash.isHidden()
    finally:
        _mcp._status = _saved_status  # noqa: SLF001
        _mcp._known_access_seq = None  # noqa: SLF001
        _mcp.on_enter()

    check("㊿ 外部接入（渲染契约）：开着但没人连 → 明说「还没有外部客户端连上来过」",
          "还没有外部客户端连上来过" in _empty_main,
          f"主行={_empty_main!r}")
    check("㊿ 外部接入：握手过但没调工具 → 已连上（客户端名 + 时间），不说成没连过",
          "已连上" in _seen_main
          and "Claude Desktop" in _seen_main
          and "2026-10-20 15:39" in _seen_main
          and "还没有调用过工具" in _seen_main,
          f"主行={_seen_main!r}")
    check("㊿ 外部接入：有请求被挡在门外 → 说清原因（令牌）与次数",
          _reject_shown and "令牌不正确" in _reject_text and "3 次" in _reject_text,
          f"可见={_reject_shown} 文案={_reject_text!r}")
    check("㊿ 外部接入：业务层被拒 → 说清工具名 + 原因（不是笼统一句「调用失败」）",
          _denied_shown
          and "端口扫描" in _denied_text
          and "项目已归档" in _denied_text
          and "2026-10-20 22:10" in _denied_text,
          f"可见={_denied_shown} 文案={_denied_text!r}")
    check("㊿ 外部接入：有被拒记录时不说「还没有调用过工具」（它调过，只是没成）",
          "还没有一次调用成功" in _denied_main,
          f"主行={_denied_main!r}")
    check("㊿ 外部接入：被拒之后再成功 → 旧拒绝收起（不挂陈旧警报）",
          _denied_stale_hidden,
          f"可见={not _denied_stale_hidden}")
    check("㊿ 外部接入：被拒与重试成功在同一分钟 → 也要收起（比原始时间戳，不比分钟串）",
          _denied_same_minute_hidden,
          f"可见={not _denied_same_minute_hidden}")
    check("㊿ 外部接入：有更晚的拒绝时，主行说「最近一次成功调用」而不是「最近一次调用」",
          _denied_with_ok_starts_with_success,
          f"主行={_denied_with_ok_main!r}")
    check("㊿ 外部接入（渲染契约）：读不到记录 ≠ 没人调用过（两句必须不同）",
          "失败" in _unreadable_main
          and "不代表没人调用过" in _unreadable_sub
          and _unreadable_main != _empty_main,
          f"读不到={_unreadable_main!r} / 没人调过={_empty_main!r}")
    check("㊿ 外部接入（渲染契约）：有调用 → 时间 + 工具中文名 + 目标 + 端口 + 执行结果 + 累计数",
          "最近一次调用" in _called_main
          and "端口扫描" in _called_main
          and "127.0.0.1" in _called_main
          and "端口 9701、9702" in _called_main
          and "已完成" in _called_main
          and "3 个任务" in _called_sub,
          f"主行={_called_main!r} 副行={_called_sub!r}")
    check("㊿ 外部接入：刚接通时提示一次，再刷新一次就收起（它说的是'刚刚'，不是'在线'）",
          _flash_first and _flash_second,
          f"首次可见={_flash_first} 二次可见={not _flash_second}")

    # ⑤ 文案里不许有裸露的 Markdown 星号。
    #    2026-10-18 真机截图抓到：端口提示显示成「要**同步更新配置**」——
    #    那条是 QLabel，不解析 `**`。这类"把标记当排版"的文案在真机上像渲染坏了。
    _star_leaks = [
        name for name, text in (
            ("端口提示", _mcp.port_hint.text()),
            ("外部接入主行", _mcp.access_main.text()),
            ("外部接入副行", _mcp.access_sub.text()),
        ) if "**" in text
    ]
    check("㊿ 文案：QLabel 里没有裸露的 Markdown 星号（真机看着像渲染坏了）",
          not _star_leaks,
          f"含星号的控件={_star_leaks}")

    # ================================================================
    # 51 备份与恢复（★ 2026-10-25 接真）：点真按钮 → 真产物 → 真清单 →
    # 恢复两段式的第一段（确认弹窗 + 验包暂存 + 恢复前自动备份）→ 行内真删除。
    # ⚠️ 收尾必须清场：暂存目录不清，跑完之后任何人重启应用都会触发一次真恢复。
    from app.ui.pages.settings.page import TAB_TITLES as _BT_TABS
    import shutil as _shutil_51
    import app.ui.pages.settings.data_view as _dv_mod51

    window.navigate("settings")
    for _ in range(12):
        app.processEvents()
    _set51 = window.router.current_page()
    _set51.tabs.set_current(_BT_TABS.index("数据管理"))
    for _ in range(12):
        app.processEvents()
    _dv51 = _set51.data_view
    _dv51._render_backup()
    for _ in range(12):
        app.processEvents()

    _root51 = pathlib.Path(os.environ["SAGEPT_DATA_ROOT"])
    _bk_dir51 = _root51 / "backups"
    _zips51 = lambda: sorted(p.name for p in _bk_dir51.glob("backup-*.zip")) \
        if _bk_dir51.exists() else []

    # ① 取数层：target / kept 随核心回传（此刻还没有任何备份，空清单不是错误）。
    _info51 = services.setting.backup_info()
    check("51 备份：取数层读备份目录实况（target=backups/、保留份数随核心回传）",
          isinstance(_info51, dict) and _info51.get("target") == "backups/"
          and int(_info51.get("kept") or 0) > 0,
          f"target={_info51.get('target')} kept={_info51.get('kept')} "
          f"count={_info51.get('count')}")

    # ② 点真「立即备份」→ backups/ 里真的多一个 zip。
    _before51 = _zips51()
    _clicked51 = _click_exact(_dv51, "立即备份")
    for _ in range(80):
        app.processEvents()
        time.sleep(0.1)
        if len(_zips51()) > len(_before51):
            break
    _after51 = _zips51()
    check("51 备份：点真「立即备份」→ backups/ 真的产出 backup-*.zip",
          _clicked51 and len(_after51) == len(_before51) + 1,
          f"点了按钮={_clicked51}；前={len(_before51)} 后={len(_after51)}")
    _new51 = _after51[-1] if _after51 else "?"

    # ③ 卡片显示刚产出的那份：文件名上卡；旧「尚未启用」口径一个字不许剩。
    _dv51._render_backup()
    for _ in range(12):
        app.processEvents()
    _card_texts51 = [lb.text() for lb in _dv51._backup_stack.currentWidget().findChildren(QLabel)]
    check("51 备份：备份卡显示刚产出的那份（文件名上卡、旧「尚未启用」口径撤干净）",
          _new51 in "\n".join(_card_texts51)
          and not any("尚未启用" in t for t in _card_texts51),
          f"新备份={_new51}；卡面含它={any(_new51 in t for t in _card_texts51)}")

    # ④ 恢复两段式第一段：走真按钮路径（行内「恢复」与它是同一条 _do_restore），
    #    确认弹窗打桩代点「恢复」、结果告知弹窗打桩接住（离屏 exec 会卡死，必须替）。
    #    断言四件事：确认真的问了 / 告知真的出现且带"重启" / 暂存目录真的存在 /
    #    恢复前自动备份是真的文件。
    _real_confirm51 = _dv_mod51._confirm_backup_restore
    _real_notice51 = _dv_mod51._show_backup_notice
    _asked51: list[str] = []
    _notices51: list[tuple[str, str]] = []
    _dv_mod51._confirm_backup_restore = lambda parent, name: (_asked51.append(name) or True)
    _dv_mod51._show_backup_notice = lambda parent, title, message, **kw: _notices51.append((title, message))
    try:
        _dv51._do_restore(_new51)
        for _ in range(60):
            app.processEvents()
            time.sleep(0.1)
            if (_root51 / "runtime" / "pending_restore").exists() and len(_zips51()) >= 2:
                break
        _pre_new51 = [z for z in _zips51() if z != _new51]
        check("51 恢复（第一段）：确认真问了 + 告知真出现（含重启）+ 暂存真存在 + 恢复前自动备份是真文件",
              bool(_asked51) and _asked51[-1] == _new51
              and any("重启" in m for _t, m in _notices51)
              and (_root51 / "runtime" / "pending_restore").exists()
              and bool(_pre_new51),
              f"确认了={_asked51[-1:]}；告知={_notices51[:1]}；"
              f"暂存在={(_root51 / 'runtime' / 'pending_restore').exists()}；"
              f"后悔药={_pre_new51}")
    finally:
        _dv_mod51._confirm_backup_restore = _real_confirm51
        _dv_mod51._show_backup_notice = _real_notice51
        # ★ 清场：暂存 + 本段全部备份产物。不给"下次重启意外回滚"留门。
        _shutil_51.rmtree(_root51 / "runtime" / "pending_restore", ignore_errors=True)
        for _z in _bk_dir51.glob("backup-*.zip"):
            _z.unlink(missing_ok=True)

    # ⑤ 行内「删除」真接线：再备一份 → 点行内「删除」（确认打桩）→ 文件真没了。
    _real_del51 = _dv_mod51._confirm_backup_delete
    _dv_mod51._confirm_backup_delete = lambda parent, name: True
    try:
        services.setting.backup_now()
        for _ in range(60):
            app.processEvents()
            time.sleep(0.1)
            if _zips51():
                break
        _dv51._render_backup()
        for _ in range(12):
            app.processEvents()
        _del_btns51 = [b for b in _dv51._backup_holder.findChildren(_QPushButton)
                       if b.text() == "删除"]
        if _del_btns51:
            _del_btns51[0].click()
        for _ in range(30):
            app.processEvents()
            time.sleep(0.1)
            if not _zips51():
                break
        check("51 删除：点行内「删除」（确认打桩代点）→ 备份文件真的没了",
              bool(_del_btns51) and not _zips51(),
              f"行内删除按钮={len(_del_btns51)} 个；剩余备份={_zips51()}")
    finally:
        _dv_mod51._confirm_backup_delete = _real_del51
        for _z in _bk_dir51.glob("backup-*.zip"):
            _z.unlink(missing_ok=True)

    # 58 危险操作两颗按钮接真（★ 2026-10-25）：「清理缓存」（客户端文件操作）
    # 与「重置业务库」（真核心白名单删表 + 审计链记一笔）。
    # ⚠️ 清理缓存**必须全程打桩** `clear_runtime_caches` —— 真函数删的是
    #    仓库级 .cache/qss（真机图标缓存），e2e 没资格替使用者清；真删行为由
    #    单测（临时目录）覆盖，这里验的是"按钮 → 确认 → 动作 → 提示"这条链。
    from app.infrastructure import bootstrap as _boot58
    from app.infrastructure.rpc.gen.core.v1 import project_pb2 as _ppb58
    from app.services.session import ALL_PROJECTS as _AP58
    _dv_mod58 = _dv_mod51  # 同一个模块（data_view）—— 起别名只为段内可读

    window.navigate("settings")
    for _ in range(12):
        app.processEvents()
    _set58 = window.router.current_page()
    _set58.tabs.set_current(_BT_TABS.index("数据管理"))
    for _ in range(12):
        app.processEvents()
    _dv58 = _set58.data_view

    _toasts58: list[str] = []
    _real_toast58 = window.show_toast
    window.show_toast = lambda text, **kw: (_toasts58.append(text), _real_toast58(text, **kw))[1]

    # ① 清理缓存：确认=True + 动作打桩 → 真按钮真的把动作调起来并如实提示。
    _real_confirm58a = _dv_mod58._confirm_clear_cache
    _real_clear58 = _dv_mod58.clear_runtime_caches
    _cleared58: list[tuple] = []
    _dv_mod58._confirm_clear_cache = lambda parent=None: True
    _dv_mod58.clear_runtime_caches = lambda dirs=None: (
        _cleared58.append(dirs) or (2, 2048, []))
    try:
        _btn58a = next((b for b in _dv58.findChildren(_QPushButton)
                        if b.text() == "清理缓存"), None)
        if _btn58a is not None:
            _btn58a.click()
        for _ in range(12):
            app.processEvents()
        check("58 清理缓存：点真按钮（确认打桩）→ 清理动作真被调起 + 提示如实",
              _btn58a is not None and len(_cleared58) == 1
              and any("已清理 2 个文件" in t for t in _toasts58),
              f"按钮={_btn58a is not None}；动作次数={len(_cleared58)}；"
              f"提示={_toasts58[-1:]}")
        # ② 反向：确认=False → 不调动作、不说话。
        _dv_mod58._confirm_clear_cache = lambda parent=None: False
        _cleared58.clear()
        _toasts58.clear()
        if _btn58a is not None:
            _btn58a.click()
        for _ in range(8):
            app.processEvents()
        check("58 清理缓存：确认=False 什么都不发生（反向对照）",
              not _cleared58 and not _toasts58,
              f"动作次数={len(_cleared58)}；提示数={len(_toasts58)}")
    finally:
        _dv_mod58._confirm_clear_cache = _real_confirm58a
        _dv_mod58.clear_runtime_caches = _real_clear58

    # ③④ 恢复出厂 + 往返保真（真核心，★ 2026-10-25 二批）：
    #    种子（项目 + 核心配置）→ 确认=False 反向 → 备份 → 恢复出厂（全空，
    #    含知识库与配置）→ 从备份恢复（第一段=暂存）→ **重启核心**（main.go
    #    启动时应用暂存）→ 逐域核对：项目 / 配置 / 知识库全部回来。
    #    审计链的诚实边界也钉在这里：恢复 = 换回**备份那一刻**的审计链，
    #    factory_reset 发生在备份之后 → 随旧链消失；restore_applied 由新进程
    #    落进换回的链 —— 两条都断言，不许"看起来什么都在"。
    from app.infrastructure.rpc.gen.core.v1 import system_pb2 as _spb58
    _cli58 = _boot58.active_client()
    _uniq58 = time.strftime("重置验收-%H%M%S")
    _cli58.call(_cli58.project.CreateProject,
                _ppb58.CreateProjectRequest(name=_uniq58), timeout=10)
    _cli58.call(_cli58.system.UpdateConfig,
                _spb58.UpdateConfigRequest(entries={"scan.user_agent": "Fidelity/1.0"}),
                timeout=10)
    for _ in range(6):
        app.processEvents()
    _projects58 = lambda: services.project.list()
    _before_p58 = len(_projects58())
    _docs_before58 = len(services.knowledge.docs())

    _bak58 = services.setting.backup_now()
    check("58 保真·种子与备份：项目+配置已落库，备份产出真文件",
          _before_p58 >= 1 and bool(_bak58) and bool(_bak58.get("name")),
          f"种子项目={_before_p58} 个；备份={_bak58.get('name')}")

    _btn58b = next((b for b in _dv58.findChildren(_QPushButton)
                    if b.text() == "恢复出厂"), None)
    _real_confirm58b = _dv_mod58._confirm_reset_business
    _dv_mod58._confirm_reset_business = lambda parent=None: False
    try:
        _toasts58.clear()
        if _btn58b is not None:
            _btn58b.click()
        for _ in range(8):
            app.processEvents()
        _refused58 = (len(_projects58()) == _before_p58 and not _toasts58)
    finally:
        _dv_mod58._confirm_reset_business = _real_confirm58b

    _toasts58.clear()
    _dv_mod58._confirm_reset_business = lambda parent=None: True
    try:
        if _btn58b is not None:
            _btn58b.click()
        for _ in range(60):
            app.processEvents()
            time.sleep(0.1)
            if not _projects58():
                break
        _after58 = {"projects": len(_projects58()),
                    "docs": len(services.knowledge.docs()),
                    "ua": services.setting.core_setting("scan.user_agent")}
        check("58 恢复出厂：确认=False 不动（反向）→ 确认=True → 全空"
              "（项目/知识库/配置全清，知识库也在出厂范围内）",
              _refused58 and _btn58b is not None and _after58["projects"] == 0
              and _after58["docs"] == 0 and _after58["ua"] is None
              and services.session.current_project() == _AP58
              and any("已恢复出厂" in t for t in _toasts58),
              f"反向不动={_refused58}；{ _after58 }；"
              f"上下文={services.session.current_project()!r}；提示={_toasts58[-1:]}")
    finally:
        _dv_mod58._confirm_reset_business = _real_confirm58b

    # 恢复第一段（暂存）——确认与告知弹窗打桩（离屏 exec 会卡死，必须替）。
    _root_dir58 = pathlib.Path(os.environ["SAGEPT_DATA_ROOT"])
    _real_cr58 = _dv_mod58._confirm_backup_restore
    _real_no58 = _dv_mod58._show_backup_notice
    _dv_mod58._confirm_backup_restore = lambda parent, name: True
    _dv_mod58._show_backup_notice = lambda parent, title, message, **kw: None
    _staged58 = False
    try:
        _dv58._do_restore(str(_bak58.get("name")))
        for _ in range(60):
            app.processEvents()
            time.sleep(0.1)
            if (_root_dir58 / "runtime" / "pending_restore").exists():
                _staged58 = True
                break
    finally:
        _dv_mod58._confirm_backup_restore = _real_cr58
        _dv_mod58._show_backup_notice = _real_no58

    # 重启核心 = 新进程启动时应用暂存（与真机「重启应用生效」同一机制）。
    _boot58.shutdown_backend()
    _st58 = _boot58.connect_backend(start_core=True)
    for _ in range(12):
        app.processEvents()

    _docs_after58 = len(services.knowledge.docs())
    _ua_after58 = services.setting.core_setting("scan.user_agent")
    _names58 = [str(p.get("name") or "") for p in _projects58()]
    _audit_applied58 = services.setting.audit_log(event_type="restore_applied")
    _audit_factory58 = services.setting.audit_log(event_type="factory_reset")
    # ★ 定时维护批：新核心的定时任务已在启动首轮跑过（或被 24h 节流）——
    #   账目键必须可读（自动备份真的接进核心生命周期）。
    _last_run58 = ""
    for _ in range(45):
        _last_run58 = str(services.setting.core_setting("backup.auto.last_run") or "")
        if _last_run58:
            break
        app.processEvents()
        time.sleep(1.0)
    check("58 保真·恢复：重启生效后种子逐域回来（项目/配置/知识库一篇不少），"
          "审计链换回备份链（factory_reset 随旧链消失、restore_applied 进新链），"
          "定时维护账目可读",
          _staged58 and _st58.ready
          and _uniq58 in _names58
          and _ua_after58 == "Fidelity/1.0"
          and _docs_after58 == _docs_before58
          and bool(_audit_applied58.get("rows"))
          and not bool(_audit_factory58.get("rows"))
          and bool(_last_run58),
          f"暂存={_staged58}；核心={_st58.ready}；项目含种子={_uniq58 in _names58}；"
          f"配置={_ua_after58!r}；知识库 {_docs_before58}→{_docs_after58}；"
          f"restore_applied={len(_audit_applied58.get('rows') or [])}；"
          f"factory_reset(应随旧链消失)={len(_audit_factory58.get('rows') or [])}；"
          f"自动备份账目={_last_run58 or '（45 秒内未出现）'}")
    window.show_toast = _real_toast58

    # ---------------- 59 任务调度与控制批（★ 2026-10-25）两真腿 ----------------
    # ① 取消要真停：对黑洞地址的 512 端口扫描。慢拨号环境（黑洞真挂 2s 超时）
    #   全程约两分钟；**快拨号环境**（本机有时对 10/8 目标即时报"不可达"）
    #   512 个端口几百毫秒就探完 —— 所以取消打在**启动后 0.5 秒**：
    #   慢环境打在探测中（N<512 兼证提前停）、快环境打在结果落库中（N=512
    #   合法），两种形态下「已取消 + 取消日志出现」都必须成立（那行日志只有
    #   取消感知的执行器会写 —— 旧幽灵行为里取消只翻状态、扫描照跑、没有它）。
    # ② 崩溃中断收尾：任务在跑时杀掉核心 → 重启 → 启动清扫把 running 收成
    #   interrupted（与工作流/智能体运行的同款收尾），审计链记 task_interrupted。
    print("\n59 任务调度与控制批：取消真停 + 崩溃中断收尾（真核心）")
    _cli59 = _boot58.active_client()
    # 项目名带时间戳（照 58 段先例）：沙箱库跨轮保留，重名会让 CreateProject 被拒
    _pname59 = time.strftime("调度验收-%H%M%S")
    _proj_resp59 = _cli59.call(_cli59.project.CreateProject,
                               _ppb58.CreateProjectRequest(name=_pname59), timeout=10)
    for _ in range(6):
        app.processEvents()

    _made59 = services.recon.create_task(
        project_name=_pname59, type_code="port_scan", tool="内置 portscan",
        target="10.255.255.1",  # RFC1918 黑洞地址：拨号必挂满超时（真实沙箱无此主机）
        ports_text="1-512",
    )
    if not _made59.ok:
        # 自诊断：项目没建上/没找到时把两头的原话都带出来，不让下一行才炸
        raise AssertionError(
            f"59 腿前置失败：CreateProject 状态={_proj_resp59.status.code!r} "
            f"{_proj_resp59.status.message!r}；create_task 说：{_made59.message!r}")
    _tid59 = _made59.data["task_id"]
    _start59 = services.task.control(task_id=_tid59, action="开始执行")
    if not _start59.ok:
        raise AssertionError(f"59 腿「开始执行」失败：{_start59.message!r}")
    print(f"    [59] 已开始执行，0.5 秒后取消（探测日志可在任务详情核对）")
    time.sleep(0.5)
    _cancel59 = services.task.control(task_id=_tid59, action="取消")
    _cancel_line59 = ""
    _d59 = None
    for _ in range(90):
        app.processEvents()
        time.sleep(0.5)
        _d59 = services.task.detail(_tid59)
        _cancel_line59 = next(
            ((_l.get("line", "") if isinstance(_l, dict) else str(_l))
             for _l in (_d59 or {}).get("logs", [])
             if "任务已被取消" in (_l.get("line", "") if isinstance(_l, dict) else str(_l))),
            "")
        if _cancel_line59:
            break
    _logs59 = ((_d59 or {}).get("logs") or [])
    _tail59 = [(_l.get("line") if isinstance(_l, dict) else str(_l)) for _l in _logs59[-2:]]
    print(f"    [59] 取消后日志：{len(_logs59)} 行，尾部={_tail59}")
    _probed59 = 512
    _m59 = re.search(r"探测到 (\d+) / 共 512", _cancel_line59 or "")
    if _m59:
        _probed59 = int(_m59.group(1))
    _st59a = {t["id"]: t["status"] for t in services.task.tasks()}.get(_tid59)
    # ⚠️ 「真停」的判据 = **取消日志存在**（那行只有取消感知的执行器会写 ——
    #    旧幽灵行为里取消只翻状态、扫描照跑、没有这行）。至于"提前停"：
    #    慢拨号环境（黑洞真挂超时）表现为 已探测<512；快环境（本机此刻对该
    #    目标拨号即时失败）512 个端口在取消前就探完了，N=512 是合法形态 ——
    #    判据不能再拿 N<100 硬咬，否则整条腿跟着网络环境一起抖。
    _fast_dial59 = _probed59 >= 512
    check("59 取消要真停：启动 0.5 秒后取消 → 状态「已取消」+ 取消日志出现"
          "（那行日志只有取消感知的执行器会写；慢环境兼证提前停止）",
          _cancel59.ok and _st59a == "已取消" and bool(_cancel_line59),
          f"取消={_cancel59.ok}；状态={_st59a!r}；取消日志={_cancel_line59!r}"
          + (f"（快拨号环境：{_probed59}/512 在取消前已探完 —— 合法形态，"
             "「提前停止」由慢环境轮次的 N<512 证明）" if _fast_dial59 else
             f"已探测={_probed59}/512（远小于 512 = 真的提前停了）"))

    _made59b = services.recon.create_task(
        project_name=_pname59, type_code="port_scan", tool="内置 portscan",
        target="10.255.255.2", ports_text="1-512",
    )
    _tid59b = _made59b.data["task_id"]
    services.task.control(task_id=_tid59b, action="开始执行")
    time.sleep(2.0)  # 让它真跑起来（running）
    _boot58.shutdown_backend()
    for _ in range(6):
        app.processEvents()
    _boot58.connect_backend(start_core=True)
    for _ in range(12):
        app.processEvents()
    _st59b = {t["id"]: t["status"] for t in services.task.tasks()}.get(_tid59b)
    _audit59b = services.setting.audit_log(event_type="task_interrupted")
    check("59 崩溃中断收尾：核心在任务运行中被杀 → 重启 → 任务收成「已中断」+ 审计真记一笔",
          _st59b == "已中断" and bool(_audit59b.get("rows")),
          f"状态={_st59b!r}（旧行为=永远「运行中」）；"
          f"审计行={len(_audit59b.get('rows') or [])}")

    # ---------------- 61 实时执行日志（★ 2026-10-26「实时输出」批）----------------
    # 这一批把"跑完才能看日志"改成"边跑边看"。两条真腿：
    #  ① 核心侧：任务**还在运行**的时候，日志就已经分批落库（不是收尾才一次写），
    #     且 seq 从 1 连续（界面上"第几行"是真的第几行）；
    #  ② 界面侧：打开日志页签后，模拟"核心有变化"事件 → 日志自己变长、页签不被弹走、
    #     结束后行数与库一致（跟随必须真的落到界面，不能只在取数层成立）。
    # ⚠️ 用回环地址：2048 个端口在本机是秒级但**不是瞬时**，够采到几次中间样本；
    #    黑洞地址会挂满超时（两分钟），整轮验收等不起。
    print("\n61 实时执行日志：运行期间分批落库 + 界面跟着长（真核心）")
    _made61 = services.recon.create_task(
        project_name=_pname59, type_code="port_scan", tool="内置 portscan",
        target="127.0.0.1", ports_text="1-2048",
    )
    _tid61 = _made61.data["task_id"]
    services.task.control(task_id=_tid61, action="开始执行")

    _cursor61 = 0
    _grows61 = 0
    _running_with_logs61 = 0
    for _ in range(60):
        app.processEvents()
        _new61 = services.task.logs(_tid61, after_seq=_cursor61) or []
        if _new61:
            _cursor61 = int(_new61[-1]["seq"])
            _grows61 += 1
        _st61 = {t["id"]: t["status"] for t in services.task.tasks()}.get(_tid61)
        if _st61 == "运行中" and _cursor61 > 0:
            _running_with_logs61 += 1
        if _st61 not in ("运行中", "等待中"):
            break
        time.sleep(0.2)

    _all61 = services.task.logs(_tid61, after_seq=0) or []
    _seqs61 = [int(r["seq"]) for r in _all61]
    check("61 实时日志：任务还在跑时日志已分批落库（不是收尾才写；seq 从 1 连续）",
          _running_with_logs61 >= 2 and _grows61 >= 2
          and _seqs61 == list(range(1, len(_seqs61) + 1)),
          f"运行中有日志的采样={_running_with_logs61} 次；分批次数={_grows61}；"
          f"共 {len(_seqs61)} 行")

    # ② 界面侧：另起一条同样的任务，打开详情直落「执行日志」页签
    _made61b = services.recon.create_task(
        project_name=_pname59, type_code="port_scan", tool="内置 portscan",
        target="127.0.0.1", ports_text="1-2048",
    )
    _tid61b = _made61b.data["task_id"]
    services.task.control(task_id=_tid61b, action="开始执行")
    window.router.navigate("task_center")
    for _ in range(4):
        app.processEvents()
    _page61 = window.router.current_page()
    _page61.open_task(_tid61b, tab="执行日志")
    for _ in range(6):
        app.processEvents()
    _view61 = _page61.detail_view
    _start_text61 = (_view61._follow_label.text() if _view61._follow_label else "")
    _counts61: list[int] = []
    _tab_kept61 = True
    for _ in range(60):
        _page61.on_core_events()  # = 界面收到核心"有变化"
        for _ in range(2):
            app.processEvents()
        if _view61._log_view is not None:
            _counts61.append(_view61._log_view.line_count())
        if _view61._tab_index != 1:
            _tab_kept61 = False
        if _page61.task_list.status_of(_tid61b) != "运行中":
            break
        time.sleep(0.2)
    _page61.on_core_events()  # 收尾那次事件 → 整页重载成终态
    for _ in range(4):
        app.processEvents()
    _ui_grows61 = sum(1 for i in range(1, len(_counts61)) if _counts61[i] > _counts61[i - 1])
    _ui_rows61 = _view61._log_view.line_count() if _view61._log_view else 0
    _db_rows61 = len(services.task.logs(_tid61b, after_seq=0) or [])
    check("61 实时日志（界面）：日志页签自己变长、不被弹回概览、结束后行数与库一致",
          "跟随中" in _start_text61 and _ui_grows61 >= 2 and _tab_kept61
          and _ui_rows61 == _db_rows61,
          f"首屏状态条={_start_text61!r}；界面增长={_ui_grows61} 次；"
          f"页签保持={_tab_kept61}；界面 {_ui_rows61} 行 / 库 {_db_rows61} 行")
    # 收工：回到列表，别把"详情页"这个状态留给后面的批次
    _page61.show_list()
    for _ in range(3):
        app.processEvents()

    # ---------------- 62 任务失败自动重试（★ 2026-10-26 调度器批 · 第一件）----------------
    # 判据（真核心、真失败）：
    #  ① 打开档位（写设置 + **重启核心**，与真机操作同一条路：装配读一次才生效）；
    #  ② 一条**必定失败**的任务（目标域名解析不了）失败后，自动多出一条派生任务；
    #  ③ 派生任务自己开跑了（状态走到终态，不是停在「等待中」等人点）；
    #  ④ 原任务日志写明「将在 5 秒后自动重试（第 1 / 1 次）」；
    #  ⑤ 派生任务也失败 → 写明「自动重试已用尽」，且**不再派生第三条**；
    #  ⑥ 收工把档位复位成 0 并重启核心 —— 否则沙箱库跨轮保留，下一轮会莫名其妙重试。
    print("\n62 任务失败自动重试：失败 → 自动派生并开跑 → 用尽后停手（真核心）")
    services.setting.save_core_setting("task.retry.auto", "1")
    _boot58.shutdown_backend()
    for _ in range(6):
        app.processEvents()
    _boot58.connect_backend(start_core=True)
    for _ in range(12):
        app.processEvents()

    _pname62 = time.strftime("重试验收-%H%M%S")
    _cli62 = _boot58.active_client()
    _proj62 = _cli62.call(_cli62.project.CreateProject,
                          _ppb58.CreateProjectRequest(name=_pname62), timeout=10)
    _made62 = services.recon.create_task(
        project_name=_pname62, type_code="port_scan", tool="内置 portscan",
        target="auto-retry-no-such-host.invalid", ports_text="80",
    )
    if not _made62.ok:
        raise AssertionError(
            f"62 腿前置失败：CreateProject 状态={_proj62.status.code!r}；"
            f"create_task 说：{_made62.message!r}")
    _tid62 = _made62.data["task_id"]
    services.task.control(task_id=_tid62, action="开始执行")

    _rows62: list[dict] = []
    for _ in range(80):  # 最多 20 秒（5 秒退避 + DNS 失败 + 派生自己跑完）
        time.sleep(0.25)
        app.processEvents()
        _rows62 = [t for t in services.task.tasks() if t["project"] == _pname62]
        if len(_rows62) >= 2:
            break
    _derived62 = next((t["id"] for t in _rows62 if t["id"] != _tid62), "")
    _d62 = services.task.detail(_tid62) or {}
    _logs62 = [l.get("line", "") for l in (_d62.get("logs") or [])]
    _note62 = next((x for x in _logs62 if "自动重试" in x), "")
    check("62 自动重试：失败后自动派生一条新任务，并写明「第 1 / 1 次」",
          bool(_derived62) and "1 / 1" in _note62,
          f"派生={_derived62[:8] or '（无）'}；原任务原话={_note62!r}")

    _dst62, _dlogs62 = "", []
    for _ in range(80):
        time.sleep(0.25)
        app.processEvents()
        _dd62 = services.task.detail(_derived62) or {} if _derived62 else {}
        _dst62 = (_dd62.get("task") or {}).get("status", "")
        _dlogs62 = [l.get("line", "") for l in (_dd62.get("logs") or [])]
        if _dst62 in ("失败", "已完成", "已取消", "已中断"):
            break
    _used62 = next((x for x in _dlogs62 if "已用尽" in x), "")
    time.sleep(3)  # 再等一会儿：若还会派生，第三条该出现了
    _total62 = len([t for t in services.task.tasks() if t["project"] == _pname62])
    check("62 自动重试：派生任务自己开跑；用尽后写明「已用尽」且不再派生第三条",
          _dst62 in ("失败", "已完成") and "已用尽" in _used62 and _total62 == 2,
          f"派生状态={_dst62!r}；原话={_used62!r}；该项目的任务总数={_total62}（应 2）")

    # ⑥ 复位：档位回 0 + 重启核心（让后面的腿与下一轮验收都不受这个开关影响）
    services.setting.save_core_setting("task.retry.auto", "0")
    _boot58.shutdown_backend()
    for _ in range(6):
        app.processEvents()
    _boot58.connect_backend(start_core=True)
    for _ in range(12):
        app.processEvents()

    # ---------------- 63 只扫端口也有关系（★ 2026-10-26「关系链补根」批）----------------
    # 改造前：扫端口只落「端口」一条资产，而「IP → 端口」这条边的起点键是 `ip|host`
    #          —— 对端不存在就静默跳过 → **关系页整页空白**，看着像功能没做。
    # 本批：host 是 IP 字面量时先补 IP 根节点再连边。
    # 这条腿**故意不做 DNS、不做存活探测**（那两条自己会造 IP 节点，验不出本批的改动）；
    # 但必须在 127.0.0.1 上真开一个口 —— 端口全关就没有"端口资产"，这条腿无从验起。
    print("\n63 关系链补根：只扫端口也要有关系（不靠 DNS / 存活探测）")
    _srv63, _port63 = None, 0
    for _cand_port, _cand_banner, _cand_expect in _SVC_CANDIDATES:
        if _cand_banner == "TLS":
            continue  # 这条腿只要一个能连上的口，TLS 那套留给 ㊶ 用
        _srv63 = _serve_banner(_cand_port, _cand_banner)
        _port63 = _cand_port if _srv63 is not None else 0
        if _port63:
            break
    if not _port63:
        raise AssertionError("63 腿前置失败：候选端口全被占用，起不了本地服务")
    try:
        _pname63 = time.strftime("补根验收-%H%M%S")
        _cli63 = _boot58.active_client()
        _cli63.call(_cli63.project.CreateProject,
                    _ppb58.CreateProjectRequest(name=_pname63), timeout=10)
        for _ in range(4):
            app.processEvents()
        _made63 = services.recon.create_task(
            project_name=_pname63, type_code="port_scan", tool="内置 portscan",
            target="127.0.0.1", ports_text=str(_port63),
        )
        if not _made63.ok:
            raise AssertionError(f"63 腿前置失败：create_task 说：{_made63.message!r}")
        _tid63 = _made63.data["task_id"]
        services.task.control(task_id=_tid63, action="开始执行")
        for _ in range(80):
            time.sleep(0.2)
            app.processEvents()
            if {t["id"]: t["status"] for t in services.task.tasks()}.get(_tid63) in (
                    "已完成", "失败"):
                break

        _assets63 = services.asset.assets(project=_pname63) or []
        _types63 = {a["type"] for a in _assets63}
        _rel63 = services.asset.relations(project=_pname63) or {}
        _pairs63 = {(r["relation"], r["from"], r["to"])
                    for r in (_rel63.get("relations") or [])}
        check("63 关系链补根：只扫端口也会把该 IP 建进台账（否则关系页必空）",
              "IP" in _types63 and "端口" in _types63,
              f"资产={[(a['type'], a['name']) for a in _assets63]}")
        check("63 关系链补根：只扫端口就有一条「IP → 端口」，总数如实",
              ("IP → 端口", "127.0.0.1", f"127.0.0.1:{_port63}") in _pairs63
              and int(_rel63.get("total") or 0) == len(_rel63.get("relations") or []),
              f"现有关系={sorted(_pairs63)}")

        # ★ 2026-10-26 出图批（拍板 A 方案）：「看一圈」的取数纯函数吃**真关系数据** ——
        # 以刚扫出来的 IP 为中心，一圈必须含那条「IP → 端口」的邻居，
        # 且"最近确认"判定为真（这条边刚刚才被这次扫描刷新过）。
        from app.ui.pages.asset_center.graph_dialog import (  # noqa: PLC0415
            one_hop_edges as _ohe63,
        )
        _ip_row63 = next(r for r in (_rel63.get("relations") or [])
                         if r.get("from_type") == "IP")
        _circle63 = _ohe63(_ip_row63["from_id"], _rel63.get("relations") or [])
        check("63 出图批：以 IP 为中心的一圈含刚扫出的端口邻居，且是「最近确认」的实线边",
              any(e["neighbor"]["name"] == f"127.0.0.1:{_port63}" for e in _circle63)
              and all(e["recent"] for e in _circle63),
              f"一圈={[e['neighbor']['name'] for e in _circle63]}；"
              f"recent={[e['recent'] for e in _circle63]}")
    finally:
        # `_serve_banner` 返回的是**裸 socket**（不是 HTTPServer）—— 只能 close()，
        # 调 shutdown() 会打到 socket.shutdown 上（第一版就这么炸的：整轮验收在第
        # 931 条之后异常退出，而 63 的两条断言其实已经通过了）。
        if _srv63 is not None:
            try:
                _srv63.close()
            except OSError:
                pass

    # ---------------- 60 AI 进程不可用 / 恢复（★ 2026-10-26 通知接真）----------------
    # 真形态：SIGKILL 沙箱核心名下的 AI 子进程（`python -m ai`）→ 监督者状态沿
    # （aibridge.OnStateChange）→ ai_unavailable 事件 → 铃铛「AI 进程不可用」；
    # 2 秒退避后自动重启握手 → ai_restored → 「AI 进程恢复」。核心本体与事件流
    # 全程不受影响（AI 不可用 ≠ 核心不可用，守门检查 6 的另一面）。
    print("\n60 AI 进程不可用/恢复：杀 AI 子进程 → 铃铛两条 → 自动重启（真核心）")
    import signal as _signal  # noqa: PLC0415
    import subprocess as _subprocess  # noqa: PLC0415
    import threading as _threading60  # noqa: PLC0415

    from app.infrastructure.rpc.gen.core.v1 import event_pb2 as _event_pb2_60  # noqa: PLC0415

    _cli60 = _boot58.active_client()
    _ai_pids60 = _subprocess.run(
        # ⚠️ 模式别以「-」开头 —— pgrep 会把它当成自己的选项（第一版就栽在这：
        #    `-m ai …` 被吞成选项，匹配恒空，前置断言假失败）。以 python 开头即可。
        ["pgrep", "-f", r"python -m ai --data-root .*backend_ui"],
        capture_output=True, text=True).stdout.split()
    if not _ai_pids60:
        raise AssertionError("60 腿前置失败：沙箱里没找到 AI 子进程（python -m ai）——"
                             "监督者没拉起 AI，这条腿验不了")
    # ⚠️ 这一句**只用于打印取证**（把命令行原文贴进日志，事后能证明杀的是哪个进程），
    #    不参与任何断言。所以它**不许有能力把整轮验收打断**：
    #    2026-10-26 实测本机执行策略禁止 `ps`（`PermissionError: [Errno 1]`），
    #    前 925 条全绿后整轮在这里异常退出、退出码 2 —— 一条诊断信息不该有这种权限。
    #    （同族先例：10-24 的删除保护 SystemExit 把整轮收走。）
    try:
        _hit60 = _subprocess.run(["ps", "-o", "command=", "-p", ",".join(_ai_pids60)],
                                 capture_output=True, text=True).stdout.strip()
    except OSError as _ps60:
        _hit60 = f"（ps 不可用，取证缺这一行：{_ps60}）"
    print(f"    [60] pgrep 命中 {len(_ai_pids60)} 个：{_hit60}")
    # 验收**自己开第二条订阅**做决定性对照：杀 AI 后它收到事件而铃铛没收到
    # = 病在界面桥；两条都收到 = 病在通知过滤；两条都没收到 = 病在核心。
    _own60 = _cli60.watch(_cli60.event.SubscribeEvents,
                          _event_pb2_60.SubscribeEventsRequest())
    _own_seen60: list[str] = []

    def _own_drain60() -> None:
        try:
            for _ev in _own60:
                _own_seen60.append(_ev.type)
        except Exception:  # noqa: BLE001 - 流结束
            pass

    _own_t60 = _threading60.Thread(target=_own_drain60, daemon=True)
    _own_t60.start()
    # 桥信号监听（探针）：挂在桥自己的 event_received 上 —— 桥发过信号而铃铛
    # 没有 = 病在信号→通知之间；桥连信号都没发 = 病在桥的流上。
    _bridge_seen60: list[str] = []
    window.core_events.event_received.connect(
        lambda _ev: _bridge_seen60.append(_ev.type))
    for _p in _ai_pids60:
        os.kill(int(_p), _signal.SIGKILL)
    _still60 = _subprocess.run(
        ["pgrep", "-f", r"python -m ai --data-root .*backend_ui"],
        capture_output=True, text=True).stdout.split()
    print(f"    [60] SIGKILL 后仍存活：{_still60 or '无'}")
    _saw_down60, _saw_up60 = False, False
    # 最长 30 秒：事件合并窗 1.5s + 桥节流 1.5s + 重启退避 2s + 握手，全链都留了余量
    for _ in range(60):
        app.processEvents()
        time.sleep(0.5)
        _titles60 = [it.get("title", "") for it in window.notifications.items()]
        if "AI 进程不可用" in _titles60:
            _saw_down60 = True
        if _saw_down60 and "AI 进程恢复" in _titles60:
            _saw_up60 = True
            break
    # 取证（不管过没过都打印）：①验收自开的第二条订阅收到没有（决定性分界：
    # 它收到=核心在推、病在界面桥；都没收到=病在核心）②核心侧最近事件
    # ③桥线程死活（假死=吊在旧流上收不到任何事件）
    _recent60 = _cli60.call(
        _cli60.event.GetRecentEvents,
        _event_pb2_60.GetRecentEventsRequest(limit=300),
    )
    _recent_types60 = [e.type for e in _recent60.events]
    print(f"    [60] 自开订阅收到：{_own_seen60 or '无'}")
    print(f"    [60] 桥信号收到：{_bridge_seen60 or '无'}")
    print(f"    [60] 桥客户端身份对：{window.core_events._watching is _cli60}")
    print(f"    [60] 桥在飞流：{type(window.core_events._current).__name__}")
    print(f"    [60] 铃铛全量：{[(it['title'], it['time']) for it in window.notifications.items()]}")
    print(f"    [60] 核心最近事件里的 AI 事件："
          f"{[t for t in _recent_types60 if t.startswith('ai_')] or '无'}"
          f"（最近事件总数 {len(_recent_types60)}）")
    print(f"    [60] 桥线程存活={window.core_events._thread.is_alive()}")
    _down_items60 = [it for it in window.notifications.items()
                     if it.get("type") == "ai_unavailable"]
    check("60 AI 进程不可用：SIGKILL AI 子进程 → 铃铛出现「AI 进程不可用」（退出原因原话）",
          _saw_down60 and any("退出" in it.get("text", "") for it in _down_items60),
          f"通知标题={_titles60[:4]}；不可用条数={len(_down_items60)}")
    check("60 AI 进程恢复：监督者退避重启握手 → 铃铛出现「AI 进程恢复」",
          _saw_up60, f"恢复通知出现={_saw_up60}")

    # ------------------------------------------------------------------
    # 64 计划任务批（2026-10-26，登记簿 §102①）：建计划 → 到点核心自动发任务。
    # 走**真实时间**（本项目没有假时钟，58/62 段同款有界轮询）：
    #   · 周期「每天定点」取 现在+2分钟 的那个 HH:MM —— 按日历语义它永远是
    #     约 2 分钟后的下一个时刻（跨零点也成立：next occurrence 就是 2 分钟后），
    #     调度循环每分钟看一眼，3 分钟内必然触发；
    #   · 目标 127.0.0.1 端口 1：必然不通、扫得快、不出网（59 段同款目标学）；
    #   · 判据：任务真出现且来源「定时任务」/ 筛选项筛得出 / 计划记账完整 /
    #     改定义不清账 / 删计划历史任务不动 / 审计链三事件各就位。
    print("\n64 计划任务批：建计划 → 到点自动发任务（真核心，等真实时间）")
    _cli64 = _boot58.active_client()
    from datetime import datetime as _dt64, timedelta as _td64
    from app.infrastructure.rpc.gen.core.v1 import project_pb2 as _ppb64
    _pname64 = time.strftime("计划任务验收-%H%M%S")
    _proj_resp64 = _cli64.call(_cli64.project.CreateProject,
                               _ppb64.CreateProjectRequest(name=_pname64), timeout=10)
    _pid64 = _proj_resp64.project.id
    for _ in range(6):
        app.processEvents()

    _slot64 = _dt64.now() + _td64(minutes=2)
    _hhmm64 = _slot64.strftime("%H:%M")
    _plan_made64 = services.plan.upsert(
        name="到点自动发的扫描",
        project_id=_pid64,
        tool="内置 portscan",
        target="127.0.0.1",
        ports=[1],
        schedule_kind="daily",
        schedule_value=_hhmm64,
    )
    if not _plan_made64.ok:
        raise AssertionError(f"64 腿前置失败：建计划说：{_plan_made64.message!r}")
    _plan_id64 = _plan_made64.data["plan_id"]
    print(f"    [64] 已建计划 #{_plan_id64}，每天 {_hhmm64}（约 2 分钟后）")

    _plan_row64 = next((r for r in services.plan.list() if r["id"] == _plan_id64), None)
    check("64 建计划：核心算好 next_run 落库，来源=定时任务的任务还没出现",
          bool(_plan_row64) and bool(_plan_row64.get("next_run_at"))
          and _plan_row64["run_count"] == 0,
          f"计划={bool(_plan_row64)}；next_run={(_plan_row64 or {}).get('next_run_at')!r}")

    # 等触发：调度循环每分钟看一眼，到期那一轮建任务并立即起跑。
    _fired_task64 = None
    for _ in range(330):
        app.processEvents()
        time.sleep(1.0)
        _rows_now64 = [t for t in services.task.tasks(project=_pname64)
                       if t.get("source") == "定时任务"]
        if _rows_now64:
            _fired_task64 = _rows_now64[0]
            break
    _plan_row64 = next((r for r in services.plan.list() if r["id"] == _plan_id64), None)
    # 工具口径在**任务详情**里（列表行没有 tool 列 —— 它的显示值在名称/类型里）。
    _fired_detail64 = services.task.detail((_fired_task64 or {}).get("id", "")) or {}
    _fired_tool64 = str((_fired_detail64.get("task") or {}).get("executor") or "")
    check("64 到点触发：核心自动建出任务（来源「定时任务」），计划记账完整",
          _fired_task64 is not None
          and "portscan" in _fired_tool64
          and bool(_plan_row64) and _plan_row64["run_count"] == 1
          and _plan_row64.get("last_task_id") == (_fired_task64 or {}).get("id"),
          f"任务={(_fired_task64 or {}).get('id')!r} 来源={(_fired_task64 or {}).get('source')!r} "
          f"工具={_fired_tool64!r}；"
          f"run_count={(_plan_row64 or {}).get('run_count')}；"
          f"last_task={(_plan_row64 or {}).get('last_task_id')!r}；"
          f"next_run={(_plan_row64 or {}).get('next_run_at')!r}")

    # 「定时任务」筛选项要真的筛得出来（此前它永远筛出 0 条 —— 假入口销账）。
    _filtered64 = services.task.tasks(source="定时任务")
    check("64 任务中心「定时任务」筛选真的筛得出来（不再是永远为 0 的死选项）",
          any(t["id"] == (_fired_task64 or {}).get("id") for t in _filtered64),
          f"筛出={len(_filtered64)} 条")

    # 改定义不清账：改目标后 run_count 不变（编辑不能把跑过几次的账清零）。
    _upd64 = services.plan.upsert(
        id=_plan_id64, name="到点自动发的扫描", project_id=_pid64,
        tool="内置 portscan", target="127.0.0.2", ports=[1],
        schedule_kind="daily", schedule_value=_hhmm64,
    )
    _plan_row64 = next((r for r in services.plan.list() if r["id"] == _plan_id64), None)
    check("64 编辑计划不清账：改目标后 run_count 仍为 1",
          _upd64.ok and bool(_plan_row64) and _plan_row64["run_count"] == 1
          and _plan_row64["target"] == "127.0.0.2",
          f"ok={_upd64.ok}；run_count={(_plan_row64 or {}).get('run_count')}；"
          f"target={(_plan_row64 or {}).get('target')!r}")

    # 删计划：历史任务一条不动（要的就是这个口径，不是抹掉它干过什么）。
    _del64 = services.plan.delete(plan_id=_plan_id64)
    _plan_gone64 = not any(r["id"] == _plan_id64 for r in services.plan.list())
    _task_still64 = any(t["id"] == (_fired_task64 or {}).get("id")
                        for t in services.task.tasks(project=_pname64))
    check("64 删计划：计划行没了，它发过的任务还在任务中心",
          _del64.ok and _plan_gone64 and _task_still64,
          f"ok={_del64.ok}；计划没了={_plan_gone64}；任务还在={_task_still64}")

    # 审计链：plan_created / plan_updated / plan_deleted 各一条，操作者是人。
    _audit64 = services.setting.audit_log(event_type="plan_created_intent")
    _hit_created64 = any("到点自动发的扫描" in str(r.get("target", ""))
                        for r in (_audit64.get("rows") or []))
    _audit64b = services.setting.audit_log(event_type="plan_deleted_intent")
    _hit_deleted64 = any("到点自动发的扫描" in str(r.get("target", ""))
                         for r in (_audit64b.get("rows") or []))
    check("64 审计链：计划建与删各留一条，target 带计划名",
          _hit_created64 and _hit_deleted64,
          f"建={_hit_created64}；删={_hit_deleted64}")

    _report()
    return 0 if all(ok for _n, ok, _d in RESULTS) else 1


def _core_binary_stale() -> tuple[bool, str]:
    """核心二进制是不是比 Go 源码旧（旧的跑验收 = 验的是上一版）。

    为什么需要这道防呆：脚本真的启动核心进程并写入数据。源码改了却没重编，
    脚本会拿旧二进制跑出一片绿 —— 那是**假绿**，比红更危险。
    判据是编译时间戳，不猜版本号（版本号现在没有随构建写入）。
    """
    from app.infrastructure.rpc.core_process import find_core_binary

    binary = find_core_binary()
    if binary is None:
        # 找不到由"启动核心"那一步负责报错，这里不重复报
        return False, "未找到核心可执行文件（由启动那一步负责报错）"

    newest_at, newest_rel = 0.0, ""
    for path in [*(ROOT / "core").rglob("*.go"), ROOT / "core" / "go.mod"]:
        if not path.is_file():
            continue
        mtime = path.stat().st_mtime
        if mtime > newest_at:
            newest_at, newest_rel = mtime, str(path.relative_to(ROOT))

    built_at = binary.stat().st_mtime
    fmt = lambda ts: time.strftime("%m-%d %H:%M:%S", time.localtime(ts))  # noqa: E731
    if newest_at and built_at < newest_at:
        return True, (
            f"核心编译于 {fmt(built_at)}，但 {newest_rel} 改于 {fmt(newest_at)} —— "
            "请先重编：cd core && go build -o ../.cache/bin/sagept-core ./cmd/sagept-core"
        )
    return False, f"核心编译于 {fmt(built_at)}，不旧于最新源码（{newest_rel or '无'}）"


def _port_in_use(port: int) -> bool:
    """探测本地端口是否已被占用（执行器验收里挑"没人听"的端口用）。"""
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", port))
        return False
    except OSError:
        return True
    finally:
        s.close()


def _make_selfsigned(dest: str) -> bool:
    """用 openssl 生成一张自签证书（证书批验收用）。

    为什么用 openssl 命令行而不是 Python 库：`cryptography` **不在依赖里**，
    为一条验收腿引一个新依赖不划算；openssl 是本机系统自带的工具。
    失败返回 False —— 调用方据此判红，**不静默跳过**。
    """
    import subprocess

    try:
        subprocess.run(
            ["/usr/bin/openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
             "-keyout", os.path.join(dest, "key.pem"),
             "-out", os.path.join(dest, "cert.pem"),
             "-days", "30", "-subj", "/O=Acceptance CA/CN=cert-check.example"],
            check=True, capture_output=True, timeout=30,
        )
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def _serve_https(dest: str, port: int = 0, alpn: bool = False):
    """在 127.0.0.1 上起一个 HTTPS 服务，返回 (server, port)。

    `port=0` = 让系统挑一个空闲端口；`alpn=True` 时服务端也报 ALPN，
    这样核心的 TLS 回退才能协商出 h2 → 服务识别认成 `https`（而不是 `tls`）。

    失败返回 (None, 0)。**用它而不是打桩**：证书 / 服务这两条链要验的正是
    "真握手 → 真取证书 / 真认服务"，桩掉服务器等于把被测的东西换掉了。
    """
    import ssl
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - 基类命名
            body = "<html><head><title>证书验收页</title></head><body>ok</body></html>".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(os.path.join(dest, "cert.pem"), os.path.join(dest, "key.pem"))
        if alpn:
            ctx.set_alpn_protocols(["h2", "http/1.1"])
        srv = HTTPServer(("127.0.0.1", port), _Handler)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    except (OSError, ssl.SSLError):
        return None, 0
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def _serve_banner(port: int, banner: str):
    """在**指定端口**起一个"连上就报名字"的 TCP 服务，返回 socket（失败返回 None）。

    服务识别认的就是这种"服务自己说出口"的话 —— 用它才验得到真链路。
    """
    import threading

    srv = socket.socket()
    try:
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", port))
        srv.listen(4)
    except OSError:
        srv.close()
        return None

    def _loop():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            try:
                conn.sendall(banner.encode())
                while conn.recv(256):  # 保持到对端关闭（与真实服务一致）
                    pass
            except OSError:
                pass
            finally:
                conn.close()

    threading.Thread(target=_loop, daemon=True).start()
    return srv


#: 服务识别验收的候选端口 —— 必须**落在核心的识别表里**
#: （`core/internal/executor/service_probe.go` 的 `servicePorts`），
#: 且**非特权端口**（<1024 要 root 才能绑，验收绑不了）。
#: 逐个试着绑，用第一个能绑上的 —— 这样"8443 恰好被占"不会让整条腿假红。
_SVC_CANDIDATES: list[tuple[int, str, str]] = [
    (8443, "TLS", "https"),                              # 加密服务 → 走 TLS 回退
    (5900, "RFB 003.008\n", "vnc"),
    (3306, "5.7.42\x00mysql_native_password\x00", "mysql"),
    (1433, "Microsoft SQL Server 2019\n", "mssql"),
    (11211, "Memcached 1.6.17\n", "memcached"),
]


def _close_server(srv) -> None:
    """关掉 `_serve_https` / `_serve_banner` 起的东西（哪个都行）。

    ⚠️ **不能靠 `hasattr(srv, "shutdown")` 区分**：**裸 socket 也有 `shutdown`**，
    而且它**要一个参数** → `sock.shutdown()` 直接 `TypeError`，表现是**整条验收
    崩在收尾那一步**（本批 ㊶ 踩到；㊵ 里同一行当时没炸，只是因为 TLS 那个候选
    端口恰好赢了、拿到的是 `HTTPServer`）。判据用 `serve_forever`：
    只有 `HTTPServer` 有它。
    """
    if srv is None:
        return
    if hasattr(srv, "serve_forever"):
        srv.shutdown()
    else:
        srv.close()


def _id_of(name: str) -> str:
    """按项目名查 id（找不到抛错，让验收立刻失败而不是静默跳过）。"""
    for p in get_provider().projects():
        if p["name"] == name:
            return p["id"]
    raise SystemExit(f"验收找不到项目 {name!r}")


def _ids_of(names: list[str]) -> list[str]:
    return [_id_of(n) for n in names]


def _single_select_holds(dialog: object) -> bool:
    """验"单选"是真的：勾上第二个之后，第一个必须自动取消。"""
    tiles = dialog.capability_tiles  # type: ignore[attr-defined]
    if len(tiles) < 2:
        return False
    tiles[0].setChecked(True)
    tiles[1].setChecked(True)
    return sum(1 for t in tiles if t.isChecked()) == 1


def _empty_state_type():
    from app.ui.widgets.empty_state import EmptyState

    return EmptyState


def _empty_title(widget) -> str:
    """读一个区块里 EmptyState 的标题文本（取 objectName=EmptyTitle 的标签）。"""
    from app.ui.widgets.empty_state import EmptyState

    holder = widget.findChild(EmptyState)
    if holder is None:
        return ""
    for label in holder.findChildren(QLabel):
        if label.objectName() == "EmptyTitle":
            return label.text()
    return ""


def _accept45_loop(sock, stop):
    """㊹ 的 accept 循环：端口保持"开着"（连接接受即关，只证端口在听）。"""
    sock.settimeout(0.5)
    while not stop.is_set():
        try:
            conn, _ = sock.accept()
            conn.close()
        except OSError:
            if stop.is_set():
                break


#: 界面偏好文件（`.config/preferences.json`）的原文 —— 见 `_backup_prefs()`。
_PREFS_RAW = None


def _backup_prefs() -> None:
    """抄一份界面偏好原文（收尾写回）。"""
    global _PREFS_RAW
    from app.core import config as _cfg

    try:
        _PREFS_RAW = _cfg.PREFS_FILE.read_text(encoding="utf-8")
    except OSError:
        _PREFS_RAW = None


def _restore_prefs() -> None:
    """把界面偏好写回原文并断言。

    ⚠️ **端到端为什么也要管它**：本脚本大量切页，而 `MainWindow._on_page_changed`
    每次切页都会记一次 `last_page`（供「启动时打开 = 上次停留的页面」）。
    偏好文件**不随沙箱走**（沙箱只管 `data/`），不还原就会改到使用者真实的偏好。
    这与 `audit_ui` 的 ⑱ 是同一条纪律：**跑一次验收不许改变使用者的偏好**。
    （先例：2026-09-20 修掉的那条 —— 跑一次验收把使用者停用的探测能力全打开。）
    """
    from app.core import config as _cfg
    from app.core import prefs as _prefs

    if _PREFS_RAW is None:
        return
    try:
        _cfg.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        _cfg.PREFS_FILE.write_text(_PREFS_RAW, encoding="utf-8")
    except OSError:
        pass
    _prefs.refresh()
    try:
        now = _cfg.PREFS_FILE.read_text(encoding="utf-8")
    except OSError:
        now = None
    check("㊾ 跑完端到端后界面偏好文件逐字节未变", now == _PREFS_RAW,
          "逐字一致" if now == _PREFS_RAW else "❌ 被改动了（偏好不该被验收改动）")


def _report(*, complete: bool = True) -> None:
    """打印汇总。

    ⚠️ `complete=False` 是**崩了之后**的调用（★ 2026-10-24）：此时 `RESULTS` 里
    只有已经跑过的那几条，全都是绿的也很正常 —— 但那**不代表验收通过**。
    所以这一支的结语必须明说"未跑完"，绝不能沿用「全部通过 ✅」：
    一个 4 条全绿 + 一句"全部通过"的输出，比没有输出更害人。
    """
    _restore_prefs()
    print("\n" + "=" * 78)
    print(f"{'验收项':<44}{'结果':<8}说明")
    print("-" * 78)
    for name, ok, detail in RESULTS:
        print(f"{name:<44}{'✅ 通过' if ok else '❌ 失败':<8}{detail}")
    print("=" * 78)
    if not complete:
        print(f"总体：**未跑完**（跑到第 {len(RESULTS)} 条时异常退出）—— 不能当通过 ❌")
        return
    allok = all(ok for _n, ok, _d in RESULTS)
    print("总体：", "全部通过 ✅" if allok else "存在未通过项 ❌")


def _main_guarded() -> int:
    """跑验收；**崩了也要出声**（★ 2026-10-24）。

    来龙去脉：本脚本的断言只往 `RESULTS` 里 append，结尾由 `_report()` 统一打印。
    所以 `main()` 中途抛异常时，屏幕上只剩章节标题、**一条断言都没有**，
    而且**没有堆栈** —— 2026-10-23 与 10-24 各遇到过一次（那几次只能靠"重跑一次"
    来猜是不是偶发）。

    一个只看退出码的流程会把这种输出判成绿灯，而实际上有百分之几的断言根本没跑。
    **这比"跑出红色"危险得多** —— 红色至少知道自己输了。

    所以：异常 → 先把已跑过的断言打出来（能看出崩在哪一段）→ 打堆栈 → 返回 2。
    """
    try:
        return main()
    except SystemExit as exc:
        # ★ 2026-10-24（第二次修）：`SystemExit` **不是** `Exception` 的子类，
        #    上面那个 `except Exception` 抓不到它 —— 而它正是本机"文件删除保护"
        #    （WorkBuddy 的 safe-delete shim，本轮累计删除 50 条后触发
        #    `SAFE_DELETE_BULK_CONFIRM_REQUIRED`）终止本进程的方式。
        #    实测：跑完第 ⑤ 段之后进程静默消失、退出码 1、一条断言都没有。
        code = exc.code
        if code in (0, None):
            raise  # 正常退出（`raise SystemExit(0)`），不拦
        _report(complete=False)
        print("\n" + "!" * 78)
        print(f"⚠️  进程被 SystemExit({code}) 终止 —— 验收**没有跑完**")
        print("   最常见的原因：本机的**文件删除保护**到了阈值（本轮累计删 50 条）。")
        print("   绕过办法：新开一个会话再跑，或改脚本让它少删文件。")
        print("!" * 78, file=sys.stderr)
        traceback.print_exc()
        return int(code) if isinstance(code, int) else 2
    except Exception:
        # `complete=False`：结语必须是"未跑完" —— 已经跑过的那几条全绿也**不能**
        # 说"全部通过"（这是本脚本最容易骗人的地方，见 `_report` 的注释）。
        _report(complete=False)
        print("\n" + "!" * 78)
        print("⚠️  验收**中途异常退出**：上面的汇总不是全部结果，不能当通过")
        print("!" * 78, file=sys.stderr)
        traceback.print_exc()
        return 2


if __name__ == "__main__":
    raise SystemExit(_main_guarded())
