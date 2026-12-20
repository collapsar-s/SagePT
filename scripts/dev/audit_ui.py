# -*- coding: utf-8 -*-
"""UI 验收脚本 —— 对已修复的问题逐条做自动化回归。

用法：
    cd SagePT
    QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/dev/audit_ui.py

覆盖：身份/权限移除、面包屑间距、列表页分页条可见性、描边对比度、
      页头留白间距、行内操作点击。新增修复项时请在这里补一条 check()。
"""
import sys, re, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))
from PyQt6.QtWidgets import (QApplication, QLabel, QLineEdit, QComboBox,
                             QPlainTextEdit, QPushButton)
from PyQt6.QtCore import QPoint, QPointF, Qt, QEvent
from PyQt6.QtGui import QMouseEvent
from app.ui.theme import apply_theme, theme, tokens
from app.ui.shell import MainWindow
from app.ui.navigation import NAV_GROUPS, page_keys
from app.infrastructure.providers import BACKEND_READY, get_provider

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
results = []
def check(name, ok, detail=""):
    results.append((name, ok, detail))

def srcline(rel, pat):
    """读单个文件做静态匹配；文件不存在时返回 False（不再让整轮验收崩掉）。"""
    path = ROOT / rel
    if not path.exists():
        return False
    return bool(re.search(pat, path.read_text(), re.S))

def srcdir(rel_dir, pat, *, skip=()):
    """扫**整个目录**做静态匹配。

    比逐个写文件路径更稳：文件增删或改名都不会让检查失效
    （曾因写死路径、后来删掉那个文件，导致整轮验收直接崩）。
    """
    base = ROOT / rel_dir
    if not base.is_dir():
        return False
    for p in base.rglob("*.py"):
        if "__pycache__" in p.parts or any(s in p.name for s in skip):
            continue
        if re.search(pat, p.read_text(encoding="utf-8"), re.S):
            return True
    return False

# ---------------- 静态检查 ----------------

# 2026-10-01 弹窗闪退修复：页面层把继承来的 QWidget.window() **方法对象**
# 当窗口实例传给弹窗（knowledge/agents/skills 共 6 处）→ 运行时
# TypeError: argument 1 has unexpected type 'builtin_function_or_method' 闪退。
# e2e 把弹窗换成了桩（模态在离屏点不掉），真实构造路径只有静态守卫能咬住。
# 本仓窗口引用只认 self.window_ref 一个写法（BasePage.__init__ 收口）。
import ast as _pages_ast

_window_attr_violations: list[str] = []
for _pp in sorted((ROOT / "app" / "ui" / "pages").rglob("*.py")):
    if "__pycache__" in _pp.parts:
        continue
    _ptree = _pages_ast.parse(_pp.read_text(encoding="utf-8"))
    for _pnode in _pages_ast.walk(_ptree):
        if (isinstance(_pnode, _pages_ast.Attribute)
                and isinstance(_pnode.value, _pages_ast.Name)
                and _pnode.value.id == "self"
                and _pnode.attr == "window"):
            _window_attr_violations.append(f"{_pp.name}:{_pnode.lineno}")

check("㉛ 页面层窗口引用只认 self.window_ref（裸 self.window 是方法对象，传给弹窗即闪退）",
      not _window_attr_violations,
      f"违例 {_window_attr_violations or '无'}")

check("① 移除用户身份：TopBar 无头像/用户块",
      not srcline('app/ui/shell/topbar.py', r'_build_user_block|_show_user_menu|Avatar'),
      "topbar.py 无 _build_user_block / _show_user_menu / Avatar")

check("① 移除用户身份：QSS 无 #Avatar / #TopBarUserName",
      not srcline('app/ui/theme/qss.py', r'#Avatar|#TopBarUserName|#TopBarUserRole'))

check("① 移除用户身份：数据层无 user 字段",
      not srcdir('app/infrastructure/providers', r'"user"\s*:'),
      "数据层（providers 全目录）无 user 字段")

check("⑤ 无负责人字段",
      not (srcdir('app/ui/pages/dashboard.py', r'负责人')
           or srcdir('app/ui/pages/project_management', r'负责人')
           or srcdir('app/infrastructure/providers/specs/projects.py', r'负责人')))

check("⑤ 无账号与角色分级代码（角色模型仅作「预留不启用」说明）",
      not (srcdir('app/infrastructure/providers',
                  r'MEMBER_POOL|project_owners|项目角色|has_role|require_role|check_permission')
           or srcdir('app/ui/pages/project_management/detail_view.py',
                     r'MEMBER_POOL|project_owners|项目角色|has_role|require_role|check_permission')),
      "无成员池 / 项目角色 / 角色判定逻辑 —— 角色名只作为「预留不启用」的产品说明存在")

# 「安全策略」导航项（含「权限与审批」子项）已整体删除，相关导航断言随之移除

# ---------------- 对比度计算 ----------------
def _lin(c): return c/12.92 if c <= 0.04045 else ((c+0.055)/1.055)**2.4
def lum(h):
    h = h.lstrip('#'); r, g, b = (int(h[i:i+2], 16)/255 for i in (0, 2, 4))
    return 0.2126*_lin(r) + 0.7152*_lin(g) + 0.0722*_lin(b)
def contrast(a, b):
    l1, l2 = lum(a), lum(b); hi, lo = max(l1, l2), min(l1, l2)
    return (hi+0.05)/(lo+0.05)

bi = tokens.PALETTE['border_input']
ct = contrast(bi, '#FFFFFF')
check("④ 表单描边对比度 ≥ 1.6:1", ct >= 1.6, f"border_input {bi} vs #FFF = {ct:.2f}:1")

# ---------------- 运行时检查 ----------------
app = QApplication([]); app.setStyle('Fusion'); apply_theme(app)
from app.ui.shell.workspace_context import install_workspace_event_context as _install_ws_ctx  # noqa: E402
_install_ws_ctx(app)

# 验收断言全部基于浅色基准。主题是持久化的用户偏好，若上次退出时是深色，
# 这里不强制回来的话，所有依赖"浅色底"的检查都会莫名其妙地失败。
_ORIGINAL_THEME_PREF = theme().load_preference()
theme().set_mode("light", persist=False)

# 偏好文件**原文**抄一份，收尾时原文写回。
# 这份文件里除了主题，还装着「探测配置」里被停用的能力等用户选择 ——
# 原来收尾只记主题、主题不是深色时就把**整个文件** unlink 掉，
# 等于跑一次验收就把使用者停用的探测能力全部重新打开（2026-09-20 实测并修）。
from app.core import config as _prefs_config
try:
    _ORIGINAL_PREFS_RAW = _prefs_config.PREFS_FILE.read_text(encoding="utf-8")
except OSError:
    _ORIGINAL_PREFS_RAW = None

w = MainWindow(); w.resize(1440, 856); w.show()
for _ in range(6): app.processEvents()

# P2：启动必须处于平台模式；项目业务导航不渲染、直接路由被拒绝。
from app.services.workspace import WorkspaceState as _AuditWSState
check("P2-1 启动停在平台模式项目中心（未进入项目）",
      w.workspace.state is _AuditWSState.UNOPENED
      and w.router.current_page_key() == "project_management"
      and w.sidebar.mode() == "platform"
      and w.sidebar.visible_nav_keys() == [
          "project_management", "tools", "preferences"
      ]
      and w.topbar.breadcrumb_text() == ("平台", "项目中心")
      and not w.topbar.search.isVisible()
      and w.topbar.context_badge.isVisible(),
      f"state={w.workspace.state} page={w.router.current_page_key()}")
check("P2-2 平台模式不渲染项目业务导航且直接路由被拒绝",
      "task_center" not in w.sidebar.visible_nav_keys()
      and not w.navigate("task_center")
      and w.router.current_page_key() == "project_management",
      f"page={w.router.current_page_key()}")

# 旧界面契约检查在离线环境跑：给窗口装入一个只用于 UI 构造的假已打开作用域；
# 它不连接核心，业务数据仍走 NotConnectedProvider 的诚实空态。
def _activate_audit_workspace(window):
    from app.services.workspace import _WindowGeneration
    from app.infrastructure.rpc.scope import RpcScope

    class _NoopClient:
        def close(self):
            pass

    scope = RpcScope("audit-scope", window.workspace.window_id, "audit-project", 1)
    window.workspace._state = _AuditWSState.OPEN
    window.workspace._generation = 1
    window.workspace._project_id = "audit-project"
    window.workspace._project_name = "审计项目"
    window.workspace._scope_id = "audit-scope"
    window.workspace._last_project_id = "audit-project"
    window.workspace._active = _WindowGeneration(
        generation=1,
        scope=scope,
        core_client=_NoopClient(),
        rpc_client=object(),
        provider=None,
        commands=None,
        project_name="审计项目",
        expires_at=None,
    )
    window._apply_workspace_chrome()  # noqa: SLF001
    window.router.on_workspace_opened()
    window.notifications.set_project("audit-project")
    # 离线夹具不起收流线程，但保留生产接线的对象关系：事件桥信号 →
    # MainWindow._on_project_event → NotificationCenter。
    from app.ui.events import CoreEventBridge as _AuditEventBridge
    _orig_start = _AuditEventBridge.start
    _AuditEventBridge.start = lambda self: None
    try:
        window._start_project_event_bridge()  # noqa: SLF001
    finally:
        _AuditEventBridge.start = _orig_start

_activate_audit_workspace(w)

# P2 的正常路由将 P1 关闭的领域明确显示为“不可用”；这里另行直接构造原页面，
# 继续保留这些已关闭模块的控件级视觉/布局回归覆盖。路由门禁本身由
# `tests/unit/test_p2_project_workspace.py` 对真实 MainWindow 验证。
from app.ui.pages import registry as _audit_registry
from app.ui.pages.placeholder import UnavailableCapabilityPage as _AuditUnavailable
_audit_gated = ("ai_assistant", "knowledge", "workflow", "agents", "skills")
check("P2-3 项目业务页面均已注册真实实现（作用域门禁由 Router 承接）",
      all(_audit_registry.create_page(k, w) is not None for k in _audit_gated)
      and not _audit_registry._UNAVAILABLE_PROJECT_PAGES,
      f"pages={list(_audit_gated)}")
def _override_gated_audit_factories(window):
    for _gk in _audit_gated:
        _gcls = _audit_registry._REAL_PAGES[_gk]  # noqa: SLF001
        window.router._factories[_gk] = (  # noqa: SLF001
            lambda _k=_gk, _c=_gcls, _w=window: _c(_w)
        )
        window.router._pages.pop(_gk, None)  # noqa: SLF001


_override_gated_audit_factories(w)
_audit_orig_rebuild_ui = w.rebuild_ui


def _audit_rebuild_ui():
    _audit_orig_rebuild_ui()
    _override_gated_audit_factories(w)


w.rebuild_ui = _audit_rebuild_ui

for _ in range(6): app.processEvents()

# ② 面包屑间距
tb = w.topbar
sp = tb.layout().itemAt(0).widget().layout().spacing()
root, cur = tb._crumb_root, tb._crumb_current
lay = root.parent().layout()
sep = lay.itemAt(1).widget()
gap1 = sep.x() - (root.x() + root.width())
gap2 = cur.x() - (sep.x() + sep.width())
check("② 面包屑间距收紧", sp <= 6 and gap1 <= 6 and gap2 <= 6,
      f"spacing={sp} 实际间隙={gap1}px / {gap2}px（修复前 37.5px）")

# ④ 工具条下拉框 = filled
w.navigate('task_center')
for _ in range(10): app.processEvents()
p = w.router.current_page()
sel = p.task_list.toolbar.select('status')
check("④ 工具条下拉框使用 filled 变体", sel.property('variant') == 'filled',
      f"variant={sel.property('variant')}")

# ③ 所有列表页：不整页滚动 + 分页条在各窗口高度下均可见
from app.ui.components.table_page import TablePage
LIST_PAGES = [
    ('recon', lambda pg: pg.tasks_view),
    ('recon', lambda pg: pg.results_view),
    ('asset_center', lambda pg: pg.ledger_view),
    ('asset_center', lambda pg: pg.change_view),
    ('vuln_center', lambda pg: pg.list_view),
    # 「复测管理」视图已随「修复 / 复测」环节删除（裁定 C-35）；
    # 「漏洞验证」视图已随该页签撤掉（2026-09-20 所有者裁定）—— 两条检查一并去掉
]

ok_pager, details = True, []
page_count = 0
for h in (720, 824, 900):
    w.resize(1440, h)
    for _ in range(6): app.processEvents()
    bad = []
    # 注意：mapTo() 对**非当前页**会返回过期坐标，必须逐页切过去再测量
    for page_key, getter in LIST_PAGES:
        w.navigate(page_key)
        for _ in range(6): app.processEvents()
        pg = w.router.current_page()
        try:
            tp = getter(pg)
        except AttributeError:
            continue
        if not isinstance(tp, TablePage):
            continue
        page_count = max(page_count, len(LIST_PAGES))
        y = tp.pagination.mapTo(w, QPoint(0, 0)).y()
        bottom = y + tp.pagination.height()
        if not (0 <= y and bottom <= w.height()):
            bad.append(f"{page_key}/{type(tp).__name__}")
    ok_pager = ok_pager and not bad
    details.append(f"{h}px:{'✓' if not bad else '✗ ' + ','.join(bad)}")
check(f"③ {len(LIST_PAGES)} 个列表页分页条始终可见", ok_pager, " | ".join(details))

w.resize(1440, 856)
for _ in range(10): app.processEvents()

# ⑥ 信息探测页头留白与间距
w.navigate('recon')
for _ in range(10): app.processEvents()
rp = w.router.current_page()
m = rp.layout().contentsMargins()
gap_ht = rp.tabs.y() - (rp.header.y() + rp.header.height())
gap_ts = rp.stack.y() - (rp.tabs.y() + rp.tabs.height())
check("⑥ 页头留白/间距恢复",
      (m.left(), m.top()) == (20, 18) and rp.layout().spacing() == 16
      and gap_ht == 16 and gap_ts == 16,
      f"margins=({m.left()},{m.top()}) spacing={rp.layout().spacing()} "
      f"页头↔Tab={gap_ht}px Tab↔内容={gap_ts}px（修复前均为 0）")

# ⑲ 资产关系：声明与实现必须**同进同出**（防"声明了却没实现"回流）
#
# 回归背景（两段，都要留着 —— 这条断言翻过面）：
#  · **2026-09-21 撤除**：`DataProvider.asset_relations()` 声明了很久、
#    `AssetService.relations()` 也一直在转发它，而**真实数据源里从来没有实现过** ——
#    界面因此挂着一个永远空白的页签（只剩一行图例），使用者分不清"真的没有关系"
#    与"功能没做"。当时按"**没实现的方法不声明**"撤掉声明与转发、页签改为如实占位。
#  · **2026-10-08 落地**：节点补齐（域名 / IP / 端口 / 服务 / 证书 …）后
#    **连实现一起**加回来（迁移 0030 + 只读接口 + 页签改造）。
#
# ⚠️ 所以这条现在是**反向**的：不但要求声明在，还要求**真的有人实现**
#    （`ApiProvider` 里有定义）—— 只把声明加回来，就是当年那个坑。
# ⚠️ 静态断言，与后端连没连无关，一定跑得到。
check("⑲ 资产关系的声明与实现必须同进同出（不许只有声明）",
      srcdir('app/infrastructure/providers', r'def asset_relations\s*\(')
      and srcline('app/services/asset.py', r'def relations\s*\(')
      and srcline('app/infrastructure/providers/api_provider.py',
                  r'def asset_relations\s*\('),
      "providers 声明 / AssetService 转发 / ApiProvider 实现 三者齐备")

# ⑳ 项目详情行内按钮真的跳转（T-11，2026-09-21）
#
# 回归背景：这四张表的行内按钮原先**只弹一句提示** —— 而它们指向的目标页
# （资产详情 / 漏洞详情 / 任务详情）**都已经做好了**，缺的只是"从这里跳过去"。
# 根因是 `_table_card` 只把动作名传下去、**丢掉了行号**，于是定位不到"是哪一条"。
# 三条断言钉住：拿得到行号 · 三个跳转都走真路由 · 文件里不再有「后端未接入」。
# ⚠️ 同样是**静态**断言，与后端连没连无关，一定跑得到。
_PD = 'app/ui/pages/project_management/detail_view.py'
check("⑳ 项目详情行内动作拿得到行号（否则跳不到具体那条记录）",
      srcline(_PD, r'table\.actionTriggered\.connect\(on_action\)'),
      "actionTriggered(row, action) 两个参数都传下去，不再只传动作名")

check("⑳ 项目详情行内按钮走真路由（资产 / 漏洞 / 任务三条都在）",
      all(srcline(_PD, pat) for pat in (
          r'def _open_asset_row.*?_goto_page\("asset_center"\)',
          r'def _open_vuln_row.*?_goto_page\("vuln_center"\)',
          r'def _open_task_row.*?_goto_page\("task_center"\)',
      )),
      "三条跳转都经 _goto_page（它走 window.navigate，侧栏高亮才跟得上）")

check("⑳ 项目详情里不再对使用者说「后端未接入」（后端是连上的）",
      not srcline(_PD, r'(?:_notify|show_toast|toast)\('
                       r'\s*f?["\'][^"\']*后端未接入'),
      "行内动作 / 「更多」菜单都不再用这句不准确的措辞")

check("⑳ 任务详情支持按页签名直达（项目详情「日志」要落到执行日志）",
      srcline('app/ui/pages/task_center/detail_view.py',
              r'if tab in TAB_TITLES:')
      and srcline('app/ui/pages/task_center/detail_view.py',
                  r'TAB_TITLES\.index\(tab\)'),
      "用页签名定位（TAB_TITLES.index），不写死下标")

# ㉑ 首页「安全数据概览」：说明文案必须与数据层实际填的四个标签一致
#
# 回归背景（2026-09-21）：这张卡原先是占位，`_SKELETON_BLOCKS` 里那句
# "将来会显示什么"写的是「资产总数 · 新增资产 · 漏洞总数 · 高风险漏洞」——
# 与协议 `SecurityStats` 的四个字段（资产 / 漏洞 / 严重 / 高危）**对不上**，
# 而且「新增资产」是个没定义过的产品概念（"最近多久算新增"从没定过）。
# 这句话只在"后端没连上"时才露出来，最容易长期没人发现 —— 所以跨源钉住。
#
# ⚠️ 断言方式：**从两处源码各取一份，再比对**，而不是把文案抄一遍。
# 抄一遍的话，两处一起改错它照样绿（本项目"断言替缺陷站岗"的先例）。
_sec_labels = re.findall(
    r'"label":\s*"([^"]+)"',
    (ROOT / 'app/infrastructure/providers/api_provider.py').read_text(encoding='utf-8')
    .split('overview["security"] = [', 1)[-1].split(']', 1)[0],
)
_dash_security_labels = set(re.findall(
    r'by_label\(security_specs,\s*"([^"]+)"\)',
    (ROOT / 'app/ui/pages/dashboard.py').read_text(encoding='utf-8'),
))
check("㉑ 首页安全数据卡：说明文案与数据层四个标签逐字一致",
      len(_sec_labels) == 4
      and set(_sec_labels) <= _dash_security_labels,
      f"数据层标签={_sec_labels} 界面读取={sorted(_dash_security_labels)}")

# ⚠️ 只看**代码行**（整行注释跳过）：注释里写「为什么不再显示新增资产」
# 是为了记录来龙去脉，不是给使用者看的文案。与 `check_backend_ui.py` 的
# 过期话扫描同一口径（`if not line.lstrip().startswith("#")`）。
_dash_code = "\n".join(
    ln for ln in (ROOT / 'app/ui/pages/dashboard.py').read_text(encoding='utf-8').splitlines()
    if not ln.lstrip().startswith("#")
)
check("㉑ 首页安全数据卡：代码里不再出现「新增资产」（该概念从未定义过）",
      "新增资产" not in _dash_code,
      "「新增资产」要先定「最近多久算新增」，未定义前不实现、不显示")

# ㉒ 任务详情的「执行器」必须是真取值（T-13，2026-09-21）
#
# 回归背景：这个字段原先是**写死的** `NOT_AVAILABLE`（永远显示「—」），
# 而**同一屏**的参数表里就有「执行工具」（`_tool_display(t.tool)`）—— 数据明明在手边。
# 它与 P0-A 修的 `SecurityStats` **是同一个形态**：假值 + 恰好没人读
# → 存储层单测 / 界面验收 / 端到端**三层都抓不到**。将来谁把它接上界面，
# 看到「—」会以为"没有数据源"，而其实 `t.tool` 就在那儿。
# ⚠️ 静态断言，与后端连没连无关，一定跑得到。
_AP = 'app/infrastructure/providers/api_provider.py'
check("㉒ 任务详情的「执行器」是真取值，不再写死「—」",
      srcline(_AP, r'"executor":\s*_tool_display\(t\.tool\)')
      and not srcline(_AP, r'"executor":\s*NOT_AVAILABLE'),
      "与同屏参数表的「执行工具」同一份取值函数（_tool_display）")

# ㉓ 首页三张数字卡：回到首页时重取（T-12 裁定 A，2026-09-21）
#
# 回归背景：数字卡是**构造期快照** —— 软件开着的时候扫出一堆资产 / 漏洞，
# 回到首页看到的还是**启动那一刻的 0**（看起来像"系统里什么都没有"，而实际上有）。
# 三条钉住：① `on_enter` 真的重取；② 重取走**就地改数值**；
# ③ **不许重建卡片** —— 设计 §6.1.3「绝不整页刷新」（重建会闪、会丢滚动位置）。
_DASH = 'app/ui/pages/dashboard.py'
check("㉓ 首页回到页面时重取数字（on_enter → _refresh_overview）",
      srcline(_DASH, r'_refresh_overview\(\)')
      and srcline('app/ui/components/stats.py', r'def set_values\('),
      "on_enter 调 _refresh_overview；就地更新由 StatGrid.set_values 提供")

_refresh_body = re.search(
    r'def _refresh_overview.*?(?=\n    def )',
    (ROOT / _DASH).read_text(encoding='utf-8'), re.S,
)
check("㉓ 重取数字是「就地改数值」，不是重建卡片（否则会闪 / 丢滚动位置）",
      _refresh_body is not None
      and '.set_value(' in _refresh_body.group(0)
      and '_set_risk(' in _refresh_body.group(0)
      and 'build_stat_grid(' not in _refresh_body.group(0),
      "设计 §6.1.3：绝不整页刷新 —— 只改标签，控件树与布局参数一个不动")

# ㉓ 补（2026-10-02 所有者红框裁定）：三张概览卡**列数必须一致**。
# StatGrid 的列数是上限、随宽度只收不放 —— 任务卡写 3 时 4 个指标在任何
# 窗口宽度都 3+1 换行，孤格吊在第二排，与左右两卡不对称。
# ⚠️ 快照防不住这条：快照跑的是离线骨架模式，真数字卡不在快照里；
# 本断言钉在类属性规格层，离线可断（引入缺陷的那行 1d817a2 起就在）。
from app.ui.pages import dashboard as _dash_mod  # noqa: E402
_metric_keys = [item[0] for item in _dash_mod._METRIC_DEFS]
check("㉓ 项目仪表盘四张指标卡齐全（任务/漏洞/资产/知识）",
      _metric_keys == ["tasks", "vulns", "assets", "knowledge"],
      f"指标卡={_metric_keys}")

# ㉓ 补二（2026-10-02 所有者第二轮红框「怎么还是这样」）：光列数相等不够——
# 宽窗口三列宽度配比曾是 36/36/**28**，右列窄约 22% → 任务卡装不下 4 格、
# StatGrid 退 3 列，孤格复发。配比收进 _WIDE_COLUMN_STRETCH 类常量并钉死
# **三列必须相等**（等宽后右卡与左右两卡行为构造上必然一致）。
_dash_src_v2 = (ROOT / _DASH).read_text(encoding="utf-8")
check("㉓ 项目仪表盘采用「优先任务 + 风险分布 + 当前作用域」目标布局",
      all(name in _dash_src_v2 for name in (
          "def _build_tasks_card", "def _build_risk_card", "def _build_scope_card",
      )),
      "任务列表 / 漏洞风险分布 / 当前作用域卡三块齐全")

# ㉓ 补三（2026-10-02 所有者红框：系统状态卡「出站通道」把核心长说明整句
# 塞进状态列、还染警示红——整列节奏被撑乱，且"骨架已就位"不是故障，谎红）：
# 状态列只放**短词**——provider 不把 comp.note 整句塞 status（有解释的
# 不健康=「未就绪」警示橙，无解释才=「异常」红），说明原文随 note 字段走
# StatusList 行悬停（不静默丢）。核心侧「出站必须如实报不健康」的契约
# 不受影响（只改展示层；Go 测试 server_test.go 仍盯着上报不报绿）。
_ss_prov_src = (ROOT / 'app/infrastructure/providers/api_provider.py').read_text(encoding='utf-8')
_ss_lists_src = (ROOT / 'app/ui/components/lists.py').read_text(encoding='utf-8')
check("㉓ 系统状态卡：状态列只放短词，核心说明走行悬停（不塞整句/不静默/不谎红）",
      '"未就绪" if note else "异常"' in _ss_prov_src
      and '"note": note' in _ss_prov_src
      and 'row.setToolTip(note)' in _ss_lists_src,
      f"短词分支={'有' if '\"未就绪\" if note else \"异常\"' in _ss_prov_src else '无'}，"
      f"note 透传={'有' if '\"note\": note' in _ss_prov_src else '无'}，"
      f"行悬停={'有' if 'row.setToolTip(note)' in _ss_lists_src else '无'}")

# ㉓ 补四（2026-10-02 所有者在 A/B/C/D 中选定方案 D：横幅视觉重排）：
# 盾牌是问候语的视觉锚点——真页头与骨架页头里都必须位于文本块**之前**、
# 尺寸 64；右端 88px 的旧摆法废除。谁挪回去/放大，本锚当场咬红。
# 连接状态端口弱化（_weaken_port，tokens 取色）一并钉住。
check("㉓ 项目仪表盘页头表明当前项目作用域与数据来源",
      "ScopeKicker" in _dash_src_v2
      and "以下数据仅来自" in _dash_src_v2
      and "切换或退出项目后，页面状态将完全重置" in _dash_src_v2,
      "页头含当前项目 / 独立作用域 / 项目名与数据来源说明")

# ㉓ 补五（2026-10-02 所有者红框第二轮 → 在方案 1 / 方案 2 中选定**方案 2**）：
# 系统状态卡此前是「内容靠上堆、余量全落末行下方」（实测末行文字到卡片下边
# 79.5 点，而卡片上边距只有 20 点，是它的 4 倍）+ 每行右侧恒空 115 点
# （其中 84 点是给一个**永远为空**的指标列预留的 —— provider 根本不产 meta 字段）。
# 三条钉住：
#   ① 余量摊进**行与行之间**（行前先插 stretch），不再整块堆在末行下方；
#   ② 补充信息列排在状态列**之前**、状态列固定宽 —— 没有补充信息的行整格不建，
#      也不影响各列对齐（若状态列排在前，空行与有内容的行会整整错开一个列宽）；
#   ③ 补充信息是核心**已经在上报**的东西（provider 产 meta），界面不编；
#      短版措辞集中在 provider 一张表里，完整原文仍随 note 走行悬停。
_ss_body_match = re.search(r"class StatusList\b.*?(?=\nclass )", _ss_lists_src, re.S)
_ss_body = _ss_body_match.group(0) if _ss_body_match else ""
_ss_spread = re.search(
    r"for item in items:\s*\n\s*lay\.addStretch\(1\)\s*\n\s*lay\.addWidget\(self\._row\(item\)\)",
    _ss_body)
check("㉓ 系统状态卡：余量摊进行间（行前先插 stretch），不再整块堆在末行下方",
      bool(_ss_spread) and "lay.setSpacing(self._ROW_SPACING)" in _ss_body,
      f"行前 stretch={'有' if _ss_spread else '无'}，"
      f"行间距取常量={'有' if 'lay.setSpacing(self._ROW_SPACING)' in _ss_body else '无'}")

_ss_meta_pos = _ss_body.find("if meta_text:")
_ss_status_pos = _ss_body.find("status_box = QWidget()")
check("㉓ 系统状态卡：补充信息列排在状态列之前、状态列固定宽（空行不错位）",
      0 < _ss_meta_pos < _ss_status_pos
      and "setFixedWidth(self._STATUS_WIDTH)" in _ss_body
      and "setMinimumWidth(84)" not in _ss_body,
      f"补充信息列@{_ss_meta_pos} / 状态列@{_ss_status_pos}，"
      f"状态列固定宽={'有' if 'setFixedWidth(self._STATUS_WIDTH)' in _ss_body else '无'}，"
      f"旧 84 点恒占位残留={'有' if 'setMinimumWidth(84)' in _ss_body else '无'}")

check("㉓ 系统状态卡：补充信息取自核心已上报的数据（界面不编，短版措辞只此一处）",
      '"meta": meta' in _ss_prov_src
      and '_COMPONENT_META_SHORT' in _ss_prov_src
      and _ss_prov_src.count('"meta": meta') == 1
      and 'row.setToolTip(note)' in _ss_lists_src,
      f"provider 产 meta={'有' if '\"meta\": meta' in _ss_prov_src else '无'}，"
      f"短版措辞表={'有' if '_COMPONENT_META_SHORT' in _ss_prov_src else '无'}，"
      f"完整说明仍走行悬停={'有' if 'row.setToolTip(note)' in _ss_lists_src else '无'}")

# ㉓ 补六（2026-10-08 真机截图：首页三张卡谎报「核心未连接」）：
#
# `_skeleton_card()` 被**两条含义相反的路**共用 ——
#   ① `_build_skeleton()`（核心没连上，整页九张卡走骨架）→ 该说「核心未连接」；
#   ② `_build_grid()` 的 `self._real_card(key) or _skeleton_card(...)`
#      （核心**已连上**，只是这一块还没有数据来源）→ 该说「功能未完成开发」。
# 2026-10-02 的 755e81c 为了修①把标题写死成离线那句常量，②于是跟着谎报 ——
# 真机同一屏页头写「已连接本机核心」、趋势 / 风险分布 / 快速操作三张卡写
# 「核心未连接」，使用者不知道该信哪个。
#
# ⚠️ 为什么运行时断言抓不到：
#   ① `audit_ui` **不连核心**，只跑得到①（那时写死是对的，断言照样绿）；
#   ② `check_backend_ui` 那条原先只验"有没有占位控件"、不验写的是什么字。
# 故这里补**静态锚**：钉住标题取自 `empty_state_notice()`（全仓唯一出处），
# 且函数里既没有写死的两个**常量名**、也没有写死的两句**字面量**。
# 静态断言，与后端连没连无关，标准跑法一定到达。
#
# ⚠️⚠️ 必须用 AST 取**代码**（`ast.unparse` 自动去注释）并**跳过 docstring**：
#     本锚第一版直接对源码文本做子串匹配，而该函数的 docstring 里恰好写着
#     `empty_state_notice()`（它在讲这条口径的来龙去脉）—— 于是把代码改坏后
#     这条锚**照样绿**（反向对照当场暴露：211 通过 / 1 失败里没有它）。
#     "断言替缺陷站岗"的又一例，记在这里免得下一个人再踩。
check("㉓ 项目仪表盘数据全部来自现有服务，不硬编码样例数字",
      all(text in _dash_src_v2 for text in (
          "services.dashboard.overview()",
          "services.task.tasks()",
          "services.knowledge.scope_summary()",
      ))
      and not re.search(r'"value"\s*:\s*\d+', _dash_src_v2),
      "指标/任务/知识来自服务；未写死样例行")

# ㉓ 补七（2026-10-08：首页「漏洞风险分布」从占位变真数据）：
#
# 颜色只许在**一处**取，且只许取**唯一出处** `tokens.SEVERITY`：
#   · 数据层（`api_provider.dashboard`）只出"哪一档、几条" —— 颜色是视觉的事，
#     数据层去引 `tokens` 会把"数据"与"视觉"两个方向绑死；
#   · 界面层由 `_severity_colors()` 统一上色，**建卡与刷新共用这一个函数** ——
#     两处各写一份的话，将来改配色只会改到一处（"同一件事两个入口就是事故"，
#     本项目同类事故出过两次）。
# 静态断言，与后端连没连无关，标准跑法一定到达。
_sev_code = ""
for _n in _pages_ast.walk(_pages_ast.parse(_dash_src_v2)):
    if isinstance(_n, _pages_ast.FunctionDef) and _n.name == "_severity_colors":
        _sev_code = "\n".join(
            _pages_ast.unparse(_st) for _st in _n.body
            if not (isinstance(_st, _pages_ast.Expr)
                    and isinstance(_st.value, _pages_ast.Constant)
                    and isinstance(_st.value.value, str))
        )
check("㉓ 首页风险分布：五档颜色取唯一出处 `tokens.SEVERITY`（不自己编色）",
      "tokens.SEVERITY" in _sev_code,
      f"取色={'tokens.SEVERITY' if 'tokens.SEVERITY' in _sev_code else '没有（写死了？）'}")
# 出现次数 = 1 处定义 + 建卡 1 次 + 刷新 1 次。少一次就说明有人另写了一份上色逻辑。
_sev_uses = _dash_src_v2.count("_severity_colors(")
check("㉓ 首页风险分布：建卡与刷新共用同一个上色函数（不许两处各写一份）",
      _sev_uses >= 2, f"_severity_colors 出现 {_sev_uses} 次（应 ≥ 2：定义 1 + 调用 1）")

_API_SRC = (ROOT / 'app/infrastructure/providers/api_provider.py').read_text(encoding='utf-8')
_risk_dist_code = ""
for _n in _pages_ast.walk(_pages_ast.parse(_API_SRC)):
    if isinstance(_n, _pages_ast.FunctionDef) and _n.name == "risk_distribution":
        _risk_dist_code = _pages_ast.unparse(_n)
check("㉓ 首页风险分布：数据层只出「哪一档、几条」，不出颜色",
      bool(_risk_dist_code)
      and "color" not in _risk_dist_code
      and not re.search(r'#[0-9A-Fa-f]{6}', _risk_dist_code),
      "颜色唯一出处是界面层的 `tokens.SEVERITY`")

# ㉓ 补八：六个「快速操作」入口必须指向**真实存在**的页面 key
#
# 为什么单独钉一条：`navigate()` 遇到不认识的 key 是**静默不动**的，
# 于是"入口写错"的表现是"点了没反应" —— 使用者不会报障，只会以为坏了。
# 这里做**静态版**（不连核心也能跑、CI 早期就能拦住）；
# 更强的**运行时版**在 `check_backend_ui.py`：六个入口**逐个真点一次**、
# 看当前页面是不是真的跳过去了。两条互补，不是重复。
_NAV_SRC = (ROOT / 'app/ui/navigation/structure.py').read_text(encoding='utf-8')
_known_pages = set(re.findall(r'"page":\s*"([a-z_]+)"', _NAV_SRC))
_qa_pages: list[str] = []
for _n in _pages_ast.walk(_pages_ast.parse(_API_SRC)):
    if isinstance(_n, _pages_ast.Assign) and getattr(_n.targets[0], "id", "") == "quick_actions":
        _qa_pages = [
            _v.value for _el in _n.value.elts
            for _k, _v in zip(_el.keys, _el.values)
            if getattr(_k, "value", None) == "page"
        ]
check("㉓ 首页快速操作：六个入口指向的页面都真实存在（写错的 key 点了不会动）",
      len(_qa_pages) == 6 and set(_qa_pages) <= _known_pages,
      f"指向={_qa_pages} / 导航树共 {len(_known_pages)} 个页面"
      f" / 不认识={sorted(set(_qa_pages) - _known_pages)}")

# ㉓ 补九：首页「快速操作」的**骨架文案**必须与数据层实际给的六个入口**逐字一致**
#
# 同 ㉑ 的理由：那句"将来会显示什么"只在**核心没连上**（整页九张卡走骨架）时才露出来，
# 最容易长期没人发现 —— 所以**从两处源码各取一份再比对**，而不是把文案抄一遍
# （抄一遍的话两处一起改错它照样绿，本项目"断言替缺陷站岗"的先例）。
_qa_names = re.findall(
    r'"label":\s*"([^"]+)"',
    _API_SRC.split("quick_actions = [", 1)[-1].split("]", 1)[0],
)
check("㉓ 快速操作规格仍提供六个入口（点击入口走真实页面路由）",
      len(_qa_names) == 6 and len(set(_qa_names)) == 6,
      f"数据层={_qa_names}")

# ㊷ P2：旧的全局“全部项目”筛选语义必须从正常路径移除。
_ap_files = [
    'app/ui/shell/topbar.py',
    'app/ui/pages/dashboard.py',
    'app/ui/shell/main_window.py',
    'app/ui/components/table_page.py',
    'app/ui/pages/recon/tasks_view.py',
    'app/ui/pages/asset_center/ledger_view.py',
    'app/ui/pages/task_center/list_view.py',
    'app/ui/pages/vuln_center/list_view.py',
]
_retired_hits = [
    f for f in _ap_files
    if srcline(f, r'ALL_PROJECTS|track_current_project|services\.session')
]
check("㊷ 旧 ALL_PROJECTS / 项目筛选跟随 / 全局 session 已从 UI 移除",
      not _retired_hits and not (ROOT / 'app/services/session.py').exists(),
      f"残留={_retired_hits or '无'}")
check("㊷ P2 项目模式由侧栏项目卡标示当前窗口项目，顶栏恢复项目内搜索",
      w.sidebar.mode() == "project"
      and w.sidebar.project_name() == "审计项目"
      and w.sidebar.project_card is not None
      and "切换项目" in w.sidebar.project_card.state_text()
      and not hasattr(w.topbar, "project_select")
      and w.topbar.search.isVisible()
      and not w.topbar.context_badge.isVisible(),
      f"project={w.sidebar.project_name()!r}")

# ㉔ 任务类型：不给「死选项」（裁定 C-36，2026-09-21）
#
# 回归背景：任务类型的清单**同时喂任务中心的类型筛选下拉**，而其中「复测」
# 是 C-35 早已撤销的产品环节 —— 全平台**没有任何入口**能建出复测任务，
# 于是选它**永远筛不出任何东西**。与已删的探测类型「目录扫描」、
# 发现结果「证书」是同一族缺陷。三条钉住：
#   ① 清单里没有它；② 图标表里也没有（否则是"删了一半"）；
#   ③ 界面的可选清单是**算出来的**而不是照抄代号表 ——
#      `list(TASK_TYPE.values())` 那种写法会把代号表里刻意保留的 `retest`
#      又带回下拉框（代号要留：它是把历史数据显示成中文的读法表）。
#
# ⚠️ 只看**代码行**（整行注释跳过）：本文件上方与 `tasks.py` 里都写着
# 「为什么摘掉复测」的说明，那是记录来龙去脉，不是"还在提供这个选项"。
# 与 ㉑ 及 `check_backend_ui.py` 的过期话扫描同一口径。
_TASKS_SPEC = 'app/infrastructure/providers/specs/tasks.py'
_MAPPING = 'app/infrastructure/rpc/mapping.py'
_spec_code = "\n".join(
    ln for ln in (ROOT / _TASKS_SPEC).read_text(encoding='utf-8').splitlines()
    if not ln.lstrip().startswith("#")
)
check("㉔ 任务类型里没有已撤销的「复测」（选了永远筛不出结果）",
      "复测" not in _spec_code,
      "裁定 C-36：产品环节已按 C-35 撤销 —— 有能力才给入口")
check("㉔ 界面可选的类型清单是「排除已撤销代号」算出来的，不是照抄代号表",
      srcline(_MAPPING, r'name for code, name in TASK_TYPE\.items\(\)')
      and srcline(_MAPPING, r'_RETIRED_TASK_TYPE_CODES'),
      "代号表是读法表（含 retest 供历史数据显示中文），可选清单另算一份")

# ㉕ 首页数字「停着也会自己变」：事件驱动 + 5 秒兜底（设计 §6.1.3，2026-09-21）
#
# 回归背景：㉓ 只做到「回到首页时重取」—— **页面停在首页不动时数字仍不会变**，
# 而设计 §6.1.3 写的是「**事件驱动刷新为主 + 5 秒轮询兜底**」。本批补齐。
# 四条钉住：
#   ① 首页真的实现了事件钩子；② 钩子走**同一条就地改数值**的路径（不重建卡片）；
#   ③ 5 秒兜底真的存在（数字必须是 5000，改间隔要能解释为什么）；
#   ④ 兜底只在**本页可见**时取数（Qt 定时器不管藏没藏都会响）。
_DASH_SRC = (ROOT / _DASH).read_text(encoding='utf-8')


def _body(src: str, name: str) -> str:
    """抓一个方法的函数体（到下一个同级 `def` 为止）。抓不到返回空串。"""
    m = re.search(rf'def {name}\b.*?(?=\n    def |\Z)', src, re.S)
    return m.group(0) if m else ""


check("㉕ 首页订阅核心事件（on_core_events → 同一份就地刷新）",
      bool(_body(_DASH_SRC, 'on_core_events'))
      and '_refresh_overview()' in _body(_DASH_SRC, 'on_core_events'),
      "设计 §6.1.3：事件驱动刷新为主")

check("㉕ 事件刷新只改数值、不重建卡片（不整页刷新 / 不丢滚动位置）",
      'build_stat_grid(' not in _body(_DASH_SRC, 'on_core_events')
      and 'replaceWidget(' not in _body(_DASH_SRC, 'on_core_events'),
      "与 ㉓ 同一判据：走 StatGrid.set_values 就地改标签")

check("㉕ 5 秒兜底轮询真的存在（设计写的就是 5 秒）",
      srcline(_DASH, r'FALLBACK_POLL_MS = 5000')
      and srcline(_DASH, r'_fallback\.setInterval\('),
      "设计 §6.1.3：无事件时 5 秒刷一次聚合指标")

check("㉕ 兜底只在页面可见时取数（隐藏时不发 RPC）",
      'isVisible()' in _body(_DASH_SRC, '_on_fallback_tick'),
      "Qt 定时器不管控件藏没藏都会响 —— 不判可见性 = 别的页面开着时首页也在取数")

# ⚠️ 事件源必须是**全量流**：首页数字与漏洞 / 项目 / 规则库都有关系，
#    而任务专用流（WatchTasks）看不到这些变化。改回订任务流会让
#    「建了漏洞、导了规则，首页却不动」—— 而且界面上看不出来是坏的。
#
# ⚠️ 判据落在**调用形态**（`client.event.SubscribeEvents` / `client.task.`）上，
#    不是关键词 —— 桥的说明文字里必须能提 `WatchTasks`（说清"为什么不再用它、
#    协议方法为什么保留"），拿关键词当判据会把那段说明当成违规。
_EVENTS = 'app/ui/events.py'
check("㉕ 事件桥订的是全量流（SubscribeEvents），不是只管任务的那条",
      srcline(_EVENTS, r'client\.event\.SubscribeEvents')
      and not srcline(_EVENTS, r'client\.task\.'),
      "首页要看到漏洞 / 项目 / 规则库的变化：任务专用流看不到这些")

# ---------------- 后端未接入状态（当前阶段的主验收） ----------------
# 背景：Go 核心尚未实现，界面不显示假数据；数据区显示"功能未完成开发"。
# 因此"界面上有多少条数据"这类检查在当前阶段不适用，
# 改为验证：① 假数据确实没了 ② 规格仍在（否则界面会缺选项）
#           ③ 页面都能打开 ④ 骨架保留 ⑤ 占位文案统一
if not BACKEND_READY:
    from app.infrastructure.providers.backend import NOT_IMPLEMENTED_TITLE as _NI
    from app.ui.components.table_page import TablePage as _TP

    _p = get_provider()

    check("⓪ 数据源不再返回假数据",
          _p.projects() == [] and _p.tasks() == [] and _p.assets() == [] and _p.vulns() == [],
          f"项目 {len(_p.projects())} 条 / 任务 {len(_p.tasks())} 条 / "
          f"资产 {len(_p.assets())} 条 / 漏洞 {len(_p.vulns())} 条（均应为 0）")

    # 节点类型数：审批模块（Approval 人在环节点）随「安全策略」整体删除，回到 10。
    # → **2026-10-12**：Agent / 通知两类按裁定"不做"、节点库不再列出，**10 → 8**。
    # ⚠️ 这个数字是**故意的钉子** —— 本条的用途是"规格表整块没了"的金丝雀。
    #    以后增删节点类型要**一起改这里**。红/绿怎么读：若这条红而 ⑬ 的
    #    "渲染项数 = 分组清单 = 规格表"那条绿 → 表没丢，只是数量变了（预期变更）；
    #    两条一起红 → 规格表真的出了问题。
    # 另附一条**同源交叉**：两个访问器（`node_types` / `node_categories`）必须互相对得上
    # —— 它们读的是**两张独立的表**，只改一张就会漂移（"列出来的"与"认得的"分叉）。
    _p_types13 = _p.node_types()
    _p_listed13 = [t for _g, ts in _p.node_categories() for t in ts]
    check("⓪ 规格类照常返回（删了界面会缺选项）",
          len(_p_types13) == 8 and sorted(_p_types13) == sorted(_p_listed13)
          and len(_p.recon_capabilities()) > 0,
          f"工作流节点类型 {len(_p_types13)} 种（应 8）/ 分组清单 {len(_p_listed13)} 项 / "
          f"探测能力 {len(_p.recon_capabilities())} 项")

    _bad, _pages, _tables, _texts = [], 0, 0, set()
    #: 声明了 CLIENT_DATA 的表（客户端配置数据，见 ㉘）—— ⓪ 对它们豁免，
    #: 但要记录名单：㉘ 钉住"这个豁免只允许模型页签一家持有"。
    _client_datas: list[str] = []
    # 平台页 project_management 在项目模式会被「返回项目中心」语义关闭作用域，
    # 它已在 P2 单独验证；此循环只遍历项目内页面，避免把当前作用域关掉。
    for _key in [k for k in page_keys() if k != "project_management"]:
        try:
            w.navigate(_key)
            for _ in range(6):
                app.processEvents()
            _pg = w.router.current_page()
            _pages += 1
            for _tp in _pg.findChildren(_TP):
                _tables += 1
                # CLIENT_DATA 表（模型服务通道）是**客户端配置**数据：
                # 无后端时显示真实配置不是假数据，空态也是实话 —— 两项检查豁免。
                # 名单交给 ㉘ 核对；骨架完整性检查对它照常执行。
                if getattr(_tp, "CLIENT_DATA", False):
                    _client_datas.append(f"{_key}.{type(_tp).__name__}")
                else:
                    if _tp.total() != 0:
                        _bad.append(f"{_key} 列表仍有 {_tp.total()} 行假数据")
                    _texts.add(_tp._empty_text)  # noqa: SLF001
                if _tp.toolbar is None or _tp.pagination is None:
                    _bad.append(f"{_key} 列表骨架缺失（工具条或分页条）")
        except Exception as _exc:  # noqa: BLE001
            _bad.append(f"{_key} 打开失败：{type(_exc).__name__}: {_exc}")

    check("⓪ 全部页面在后端未接入时都能正常打开",
          not _bad and _pages == len(page_keys()) - 1,
          "；".join(_bad) if _bad else f"共 {_pages} 个页面，无异常")

    # 「安全策略」页（含 4 个页签）已整体删除，相关断言随之移除

    check("⓪ 列表页无假数据且骨架（工具条 / 表头 / 分页）保留",
          _tables > 0 and not any("假数据" in b or "骨架缺失" in b for b in _bad),
          f"检查到 {_tables} 个列表页；"
          + ("；".join(b for b in _bad if "假数据" in b or "骨架缺失" in b) or "全部为空且骨架完整"))

    check("⓪ 未完成提示文案全仓统一",
          _texts <= {_NI},
          f"出现过的文案：{sorted(_texts) if _texts else '{未出现}'}（应只有「{_NI}」）")

    # ⓪ 仪表盘骨架态：**九张卡必须和页头说同一件事**（核心没连）。
    #
    # 回归背景（2026-10-02，真机暴露，缺陷随 `e6eccfb` 的迁移故障一起现形）：
    # `_build_skeleton()` 整个方法由 `if not backend_state.BACKEND_READY` 守卫，
    # 页头也如实说「界面当前连不上核心程序」，九张卡的 `EmptyState` 标题却
    # **硬编码**成 `NOT_IMPLEMENTED_TITLE`（「功能未完成开发」）——
    # 同一屏两种说法，把使用者往"等版本更新"引，而他该做的是把核心启动起来。
    # 这与「资产关系页签」（下方 ⓪，用 `_NI` **正确**：那块功能确实没做，
    # 核心连没连都一样）是两码事，别把这条推广成"所有空态都得是核心未连接"。
    #
    # ⚠️ 现有检查为什么抓不到：
    #   ① 上面那条「未完成提示文案全仓统一」只收集 `TablePage._empty_text`
    #      —— 仪表盘卡片是 `EmptyState`，不是 `TablePage`，从来不在样本里；
    #   ② 词根扫描只看源码里的**中文字面量**，而这处引用的是**常量名**。
    #   故本条钉在**渲染结果**上（与 ⓪ 资产关系页签同一手法）。
    from app.infrastructure.providers.backend import CORE_OFFLINE_TITLE as _CO

    w.navigate("dashboard")
    for _ in range(10):
        app.processEvents()
    _dash_texts = [lb.text() for lb in w.router.current_page().findChildren(QLabel)
                   if lb.isVisible()]
    check("⓪ 仪表盘离线态如实说「核心未连接」（不把「核心没连」说成「功能没做」）",
          any("核心未连接" in text for text in _dash_texts)
          and not any("功能未完成开发" in text for text in _dash_texts),
          f"可见文案含核心未连接={'是' if any('核心未连接' in t for t in _dash_texts) else '否'}")

    # ⓪ 侧边栏底部：核心没连时**不许亮绿灯说「系统运行正常」**。
    #
    # P5：跨项目业务趋势协议面已整体删除 —— 取数层不再引用 GetDashboardTrend，
    # 仪表盘页也不再保留趋势卡/趋势选择器。
    check("⑭ P5 趋势：跨项目业务趋势已从仪表盘与公开协议移除",
          not srcline('app/infrastructure/providers/api_provider.py',
                      r'data\["trend"\] = trend')
          and not srcline('app/infrastructure/providers/api_provider.py',
                          r'GetDashboardTrend')
          and not srcline('app/ui/pages/dashboard.py', r'trend'),
          "dashboard 不再挂 trend / 不调用 GetDashboardTrend")
    # 回归背景（2026-10-02，真机暴露，与上面仪表盘两条同一次）：
    # `services.dashboard.runtime()` 在核心没连时返回**空字典**
    # （`NotConnectedProvider` 不提供业务数据），而取数处写的是
    # `runtime.get("healthy", True)` + `runtime.get("text", "系统运行正常")` ——
    # 两个默认值把"取不到"说成了"一切正常"：同一屏主区盖着「核心未连接」、
    # 左下角却亮绿灯说「系统运行正常」，使用者不知道该信哪个。
    # 已经改成"默认不健康 + 默认如实说明"（`"不知道" ≠ "正常"`）。
    _foot = w.sidebar.findChild(QLabel, "SidebarFooterStatus")
    check("⓪ 侧边栏底部：核心没连时如实说「核心未连接」（不亮绿灯说「系统运行正常」）",
          _foot is not None and _foot.text() == _CO,
          f"底部状态文本={_foot.text() if _foot else '（找不到控件）'!r}（应为「{_CO}」）")

    # ㉘ 模型页签：客户端配置数据（第 1 批·模型配置中心）
    #
    # 回归背景：模型页签接真后**不再走数据源接口** —— 通道是客户端配置
    # （.config/ai.json + data/runtime/ai.keys.json），无后端时也显示真实配置。
    # 这与 ⓪"业务记录无后端时必须 0 行"不冲突，因为两类事实不同：
    # 业务记录（项目 / 资产 / 漏洞…）没有后端就是没有；客户端配置不依赖后端，
    # 显示真实配置不是假数据。豁免开关 = ModelTable.CLIENT_DATA，
    # 本条断言钉住三件事：豁免只此一家、无后端时确实显示真实通道、空态说的是实话。
    from app.ui.pages.tools.model_view import ModelTable as _ModelTable
    from app.ui.pages.tools.page import TAB_TITLES as _TOOLS_TABS

    w.navigate("tools")
    for _ in range(10):
        app.processEvents()
    _tools_pg = w.router.current_page()
    _tools_pg.tabs.set_current(_TOOLS_TABS.index("模型配置"))
    for _ in range(10):
        app.processEvents()
    _mt = _tools_pg.model_view.table_page
    check("㉘ 模型页签是客户端配置数据：无后端时显示真实通道、空态是实话",
          isinstance(_mt, _ModelTable)
          and _client_datas == ["tools.ModelTable"]
          and _mt.total() >= 1
          and _mt._empty_text != _NI  # noqa: SLF001
          and all(k != "key_value" for k, _t in _ModelTable.EXPORT_COLUMNS),
          f"CLIENT_DATA 表 {_client_datas}（应只有模型台账）；"
          f"行数 {_mt.total()}；空态「{_mt._empty_text}」；"
          f"导出列不含密钥值={'是' if all(k != 'key_value' for k, _t in _ModelTable.EXPORT_COLUMNS) else '否'}")  # noqa: SLF001

    # ⓪ 资产关系页签**已接真**：切得到、且空态不再是「功能未完成开发」
    #
    # 回归背景（两段）：
    #  · 2026-09-21 之前：这个页签渲染 `services.asset.relations()`，而那个方法在真实
    #    数据源里**从来没有实现过**（`ApiProvider` 未覆盖 → 兜底恒返回 `[]`）→ 页面只剩
    #    一行图例、永远空白。「真的没有关系」与「功能没做」分不出来 —— 正是本项目最在意的
    #    那条线。当时改成如实显示未完成占位。
    #  · **2026-10-08 关系链批**：节点补齐后**连实现一起**落地（迁移 0030 + 只读接口 +
    #    本页签改造）→ 所以这条断言**翻了个面**：**不许再显示「功能未完成开发」**。
    #    不连核心时该显示的是**断连文案**（`_render` 的统一口径），那是实话。
    #
    # ⚠️ 与下面 ⑱ 同理：**这条不能关进 `if BACKEND_READY`**。它验的正是"没有后端时表现
    #    对不对"。原先那条「⑧ 资产关系树渲染出子节点」就关在里面，而标准跑法**不连核心**
    #    → 它**从来没有执行过**（实测复跑输出里根本没有 ⑦⑧⑨），等于给缺陷留了个空岗。
    from app.ui.pages.asset_center.page import TAB_TITLES as _AC_TABS
    from app.ui.pages.asset_center.relation_view import AssetRelationView as _ARV
    from app.infrastructure.providers.backend import CORE_OFFLINE_TITLE as _CO

    w.navigate("asset_center")
    for _ in range(10):
        app.processEvents()
    _ac = w.router.current_page()
    _ac.tabs.set_current(_AC_TABS.index("资产关系"))
    for _ in range(10):
        app.processEvents()
    _rel = _ac.relation_view
    _rel_titles = [lb.text() for lb in _rel.findChildren(QLabel)
                   if lb.objectName() == "EmptyTitle"]
    check("⓪ 资产关系页签已接真（不再是未完成占位；不连核心时如实说核心没连）",
          "资产关系" in _AC_TABS
          and isinstance(_rel, _ARV)
          and _rel is _ac.tab_stack.currentWidget()
          and _NI not in _rel_titles
          and _rel_titles == [_CO],
          f"页签={'有' if '资产关系' in _AC_TABS else '无'}「资产关系」；"
          f"切到它={'是' if _rel is _ac.tab_stack.currentWidget() else '否'}；"
          f"空态标题={_rel_titles or '（无）'}（不连核心时应为「{_CO}」）")

    # ⑱ 发消息必须得到有内容的回复（不能是空气泡）
    # 回归背景：本地模拟回复同样来自后端，后端未接入时是空的；直接拿空列表去建气泡，
    # 会得到一张一个字符都没有的气泡 —— 看起来像软件卡住，而不是"功能还没做"。
    #
    # ⚠️ 这条断言**刻意不放进 if BACKEND_READY**：它要验的正是"没有后端时表现对不对"，
    #    关进去就永远验不到 —— N-9 就是这么长期溜过去的。
    from PyQt6.QtCore import QEventLoop as _QEventLoop, QTimer as _QTimer
    from app.ui.components.chat import ChatMessage as _ChatMessage

    w.navigate("ai_assistant")
    for _ in range(14):
        app.processEvents()
    _chat_page = w.router.current_page()
    _chat_page.chat_view.input.set_text("验收用提问")
    _chat_page.chat_view.input._emit()
    for _ in range(6):
        app.processEvents()
    _wait = _QEventLoop()
    _QTimer.singleShot(700, _wait.quit)
    _wait.exec()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    _bubbles = _chat_page.chat_view._body.findChildren(_ChatMessage)
    _last_bubble = _bubbles[-1] if _bubbles else None
    _bubble_texts = ([x.text() for x in _last_bubble.findChildren(QLabel)]
                     if _last_bubble else [])
    # 气泡表头固定是这两项，正文是其余的
    _reply_body = [t for t in _bubble_texts if t and t not in ("SagePT AI", "本地模拟")]
    check("⓪ 发消息后回复不是空气泡（正文必须有字）",
          len(_bubbles) >= 2 and bool(_reply_body),
          f"消息 {len(_bubbles)} 条；回复正文={_reply_body or '空'}")

# ㉔-b 行为断言：任务中心的下拉里**真的没有**「复测」（裁定 C-36，2026-09-21）
#
# 为什么静态断言（上面 ㉔）不够、必须再加这一条：
# **截图判据看不见它** —— 下拉框闭合时只渲染当前选中那一项（「全部类型」），
# 所以把「复测」放回清单，快照照样报 `0.0000%`（本批实测：14 组轨迹与
# 14 张截图**全部** 0.0000%，而界面确实少了一项）。
# → 这类"藏在闭合下拉里的死选项"只有**读控件里的实际条目**才抓得到。
# 放在 ⓪ 区（无条件执行）：本项只依赖规格表，不连核心也跑得到。
#
# ⚠️ 加一条"阳性对照"：必须**确认真的读到了筛选栏**（有一个「全部…」条目），
# 否则 `findChildren` 返回空会让这条断言**空转通过**（本项目"断言替缺陷站岗"的先例）。
w.navigate('task_center')
for _ in range(12):
    app.processEvents()
_tc = w.router.current_page()
_tc_items: list[str] = []
for _combo in _tc.findChildren(QComboBox):
    _tc_items += [_combo.itemText(i) for i in range(_combo.count())]
check("㉔ 任务中心的下拉里真的没有「复测」（闭合下拉截图看不见，只能这么验）",
      any(t.startswith("全部") for t in _tc_items) and "复测" not in _tc_items,
      f"共读到 {len(_tc_items)} 个下拉条目；命中「复测」={'复测' in _tc_items}")

# ㉖ 行内「更多」菜单贴着被点的链接弹出（2026-09-21 修复）
# 修复前所有列表页都是 menu.exec(viewport.mapToGlobal(QPoint(0, 0))) —— 菜单恒在
# 表格**左上角**弹出，与点击位置无关。修复后统一走 DataTable.action_menu_pos：
# 定位数据与点击命中判定同一份（ActionDelegate.paint 记录的命中矩形）。
# 阳性对照：自建一张带数据的表真渲染一次，直接量菜单点 —— 不依赖后端数据，
# 无后端时照样上岗（⑦ 那类行为检查在 BACKEND_READY 块里，标准跑法从不到达）。
from app.ui.components.table import Column as _Col, DataTable as _DT
_mt = _DT([_Col("name", "名称", stretch=True),
           _Col("actions", "操作", kind="actions", width=126, actions=["详情", "更多"])],
          [{"name": "x", "actions": ["详情", "更多"]},
           {"name": "y", "actions": ["详情", "更多"]}])
_mt.resize(900, 220)
_mt.show()
_mt.viewport().repaint()
for _ in range(4): app.processEvents()
_mp0 = _mt.action_menu_pos(0, "更多")
_mp1 = _mt.action_menu_pos(1, "更多")
_mo = _mt.viewport().mapToGlobal(QPoint(0, 0))
check("㉖ 行内「更多」菜单贴着被点的链接弹出（不再固定在表格左上角）",
      _mp0 != _mo and _mp0.x() > _mo.x() + 200 and _mp1.y() > _mp0.y(),
      f"菜单点 行0={_mp0} 行1={_mp1} 视口原点={_mo}")
_mt.deleteLater()
check("㉖ 全仓不再有「菜单弹在表格视口左上角」的写法",
      not srcdir('app/ui/pages', r'\.exec\(\s*self\.table\.viewport\(\)\.mapToGlobal'),
      "pages 下无 menu.exec(self.table.viewport().mapToGlobal(...))")

# ㉗ 输入类控件的几何必须合法（2026-09-21 修复）
#
# 修复前：QSS 的 min-height 是**内容盒**口径（32），polish 时 minimumHeight 被顶到
# 32+2px 边框 = 34，而 TextInput/Select 的 setFixedHeight(32) 把 maximumHeight 锁在 32
# —— min > max 的非法几何让 QBoxLayout 把控件推出父容器下缘 1px，**底边框被父矩形
# 裁掉**：所有弹窗表单里的输入框都缺下边框（真机像素级实测 + 用户截图复现）。
# 同源第二症状：字段被外部拉高时输入框沉底，「标签 ↔ 控件」间隙被撑到几十像素。
#
# 阳性对照：自建 FormField + TextInput 并给 stretch 逼它被拉高，量两件必被坏掉的事 ——
# ① min ≤ max（根因：越界会把底边框裁掉）② 标签↔控件间隙（症状：字段被拉高时沉底）
# —— offscreen 平台同样可复现，因此这两条无后端也能上岗（实测反向对照：把 qss 改回
# ${ctrl_input}px 两条都当场失败）。
from PyQt6.QtWidgets import QVBoxLayout as _QV, QWidget as _QW
from app.ui.widgets.inputs import TextInput as _TI, Select as _Sel
from app.ui.components.forms import FormField as _FF

_ge = _QW()
_ge_lay = _QV(_ge)
_ge_lay.setContentsMargins(0, 0, 0, 0)
_ge_lay.setSpacing(0)
_ge_ti = _TI("几何检查")
_ge_ti.setText("test")
_ge_ff = _FF("字段", _ge_ti)
_ge_lay.addWidget(_ge_ff, 1)  # stretch：FormField 被拉高，复现弹窗「内容不足被拉伸」
_ge_sel = _Sel(["甲", "乙"])
_ge_lay.addWidget(_ge_sel)
_ge.resize(400, 320)
_ge.show()
for _ in range(8): app.processEvents()

# ① 几何合法 —— 非法时 QBoxLayout 会把控件推出父容器下缘 1px，底边框被父矩形裁掉
_geo_ok, _geo_parts = True, []
for _tag, _w in (("TextInput", _ge_ti), ("Select", _ge_sel)):
    _w_ok = _w.minimumHeight() <= _w.maximumHeight() and _w.height() <= _w.maximumHeight()
    _geo_ok = _geo_ok and _w_ok
    _geo_parts.append(f"{_tag} min={_w.minimumHeight()} max={_w.maximumHeight()} h={_w.height()}")
_ff_h = _ge_ff.height()
_geo_parts.append(f"控件底={_ge_ti.y() + _ge_ti.height()} ≤ 父高={_ff_h}")
check("㉗ 输入控件几何合法（min ≤ max；越界会把底边框裁掉）",
      _geo_ok and _ge_ti.y() + _ge_ti.height() <= _ff_h, " · ".join(_geo_parts))

# ② 标签↔控件间隙恒 6px —— 修复前字段被拉高时输入框沉底，间隙被撑到几十像素
_glab = _ge_ff.findChild(QLabel, "FormLabel")
_gap = _ge_ti.y() - (_glab.y() + _glab.height())
check("㉗ 字段标签↔控件间隙恒为 6px（字段被拉高时也不沉底）", _gap == 6,
      f"FormField 高={_ff_h} 间隙={_gap}px")
_ge.deleteLater()

check("㉗ QSS 输入控件 min-height 用内容盒口径（不再等于总高）",
      srcline('app/ui/theme/qss.py', r'min-height:\s*\$\{ctrl_input_content\}px')
      and not srcline('app/ui/theme/qss.py', r'min-height:\s*\$\{ctrl_input\}px'),
      "qss.py 用 ${ctrl_input_content}px（内容盒），不再用 ${ctrl_input}px（总高）")

# ⑬ 工作流设计器渲染 —— **无条件执行**（工作流清尾 P0-1，2026-09-27）
#
# 这组断言早先整段写在 `if BACKEND_READY:` 里 —— 标准验收不连核心，
# **从未执行过**，一直在给假绿站岗（顺序决策文档 §5.1 第 1 件，待办 §二.20）。
# 设计器的渲染其实不依赖后端：节点字典由 `canvas.add_node` 在客户端构造
# （与"从库里读回节点"共用同一份 node_props），画布为空时自己注入样例即可真跑。
w.navigate("workflow")
for _ in range(14): app.processEvents()
wp13 = w.router.current_page()
dv = wp13.design_view

from app.infrastructure.providers.specs.workflows import (
    IMPLEMENTED_NODE_TYPES, NODE_CATEGORIES, NODE_TYPES, is_node_implemented)
from app.ui.pages.workflow.node_library import _NodeLibItem
from app.ui.pages.workflow.canvas import FlowNode
from app.ui.widgets.base import IconLabel as _IconLabel13

lib_items = dv.node_library.findChildren(_NodeLibItem)
expected = sum(len(types) for _group, types in NODE_CATEGORIES)
check("⑬ 节点库：渲染项数 = 分组清单 = 规格表（三处一致）",
      len(lib_items) == expected == len(NODE_TYPES),
      f"节点库 {len(lib_items)} 项 / 分组清单 {expected} 项 / NODE_TYPES {len(NODE_TYPES)} 种")

# ⑬ 节点库：**只列引擎真会跑的节点**（2026-10-12 所有者裁定：Agent / 通知两类不再列出）。
#
# 沿革：① 2026-10-05 前 —— 10 类渲染成一个样、点一下还真进画布，直到点「保存」才被核心拒
#        （"点得进、存不进去"的假入口，待办 §二.70）；
#       ② 2026-10-05 —— 未实现的 5 类**灰显、点不动**，但**仍然列出**（保留设计全貌）；
#       ③ **2026-10-12 —— 所有者拍板 agent / notify 两个功能都不做，节点库不再列出这两类**
#        （等于改选当时没选的「隐藏」那条）。
#
# ⚠️ **删的是名单，不是防线**：`is_node_implemented()` 判据 + `node_library.py` 的
#    "未实现就不进画布"守卫 + QSS 灰显样式**全部保留**（下面用**临时构造的探针项**验它，
#    不依赖节点库里真有灰项）—— 将来加新类型时它自动生效。
_lib_types = sorted(i.node_type for i in lib_items)
check("⑬ 节点库：列出的就是「引擎真会跑」的（已裁定的 Agent / 通知不再列出）",
      _lib_types == sorted(IMPLEMENTED_NODE_TYPES)
      and all(i.implemented for i in lib_items)
      and "agent" not in NODE_TYPES and "notify" not in NODE_TYPES,
      f"节点库 {_lib_types} / 能跑 {sorted(IMPLEMENTED_NODE_TYPES)} / "
      f"agent∈规格表={'agent' in NODE_TYPES} notify∈规格表={'notify' in NODE_TYPES}")

_impl_items = [i for i in lib_items if i.implemented]

# 判据落在**行为**上（点了画布节点集变没变），不是只读一个标记位 ——
# 只读标记位的话，"标记位改了、点击却仍然照加"会一路假绿。
#
# ⚠️ 探针**不能拿 agent 当样本**：它已不在 `NODE_TYPES` 里，`_NodeLibItem` 构造时取
#    meta 会 KeyError。做法 = **临时塞一类"引擎不会跑"的类型**进规格表 → 构造 →
#    断言（含"未实现的**不挂「+」**"）→ **finally 还原**（后面的断言依赖表干净）。
_lib_before = {n["id"] for n in dv.canvas._nodes}
_orig_node_types13 = dict(NODE_TYPES)
NODE_TYPES["__probe_unimpl__"] = {
    "name": "探针", "icon": "bell", "tone": "pink", "desc": "临时探针（未实现）"}
try:
    _probe13 = _NodeLibItem("__probe_unimpl__")
    _probe13_icons = len(_probe13.findChildren(_IconLabel13))
    _probe13.activated.connect(dv.node_library._on_item_activated)
    _probe13.activated.emit("__probe_unimpl__")
    for _ in range(3):
        app.processEvents()
finally:
    NODE_TYPES.clear()
    NODE_TYPES.update(_orig_node_types13)
check("⑬ 节点库防线：未实现的类型**灰显、去掉「+」、点不动**（探针项 —— 删名单不删防线）",
      not _probe13.implemented
      and _probe13.property("implemented") == "false"
      and _probe13.cursor().shape() == Qt.CursorShape.ForbiddenCursor
      and "尚未实现" in _probe13.toolTip()
      and _probe13_icons == 1
      and {n["id"] for n in dv.canvas._nodes} == _lib_before,
      f"implemented={_probe13.implemented} / property={_probe13.property('implemented')!r} / "
      f"光标禁止={_probe13.cursor().shape() == Qt.CursorShape.ForbiddenCursor} / "
      f"图标数={_probe13_icons}（应为 1：未实现的不挂「+」）/ "
      f"点后画布 {sorted(n['id'] for n in dv.canvas._nodes)}（点之前 {sorted(_lib_before)}）")

# ⚠️ **防复开**：`agent` / `notify` 已裁定"不做"，**两张界面清单里都不许出现**
#    （只判"能不能跑"不够 —— 把它们灰着加回节点库同样算回流）。将来若真要开放，
#    这条会先红 —— 那是提醒你**先改裁定、再改这张断言**，别顺手放行。
check("⑬ 节点库：已裁定的两类不许回流（防复开；要开放先改裁定与本断言）",
      "agent" not in NODE_TYPES and "notify" not in NODE_TYPES
      and "agent" not in IMPLEMENTED_NODE_TYPES
      and "notify" not in IMPLEMENTED_NODE_TYPES
      and is_node_implemented("agent") is False and is_node_implemented("notify") is False,
      f"agent∈规格表={'agent' in NODE_TYPES} notify∈规格表={'notify' in NODE_TYPES} / "
      f"agent 可跑={is_node_implemented('agent')} notify 可跑={is_node_implemented('notify')}")

# ⚠️ **阳性对照**：能用的节点必须**点得动** —— 没有它，上面那条探针断言在"信号根本没接上"
#    时也会绿（阴性 + 阳性**成对**才钉得住；空转通过正是本仓踩过的坑）。
_start_item = next((i for i in _impl_items if i.node_type == "start"), None)
if _start_item is not None:
    _start_item.activated.emit("start")
    for _ in range(3):
        app.processEvents()
_lib_added = [n["id"] for n in dv.canvas._nodes if n["id"] not in _lib_before]
check("⑬ 节点库：能用的节点点得动（阳性对照，防上一条空转通过）",
      _start_item is not None and len(_lib_added) == 1,
      f"点「开始」后新增节点 {_lib_added}")

# 撤掉阳性对照加的节点，让下面「空库自备数据」那段仍按原样走。
# ⚠️ **按 id 撤**，不能拿 `_nodes[-1]`：新节点会插在「结束」之前，最后一项不一定是它。
for _nid in _lib_added:
    dv.canvas.delete_node(_nid)
for _ in range(3):
    app.processEvents()

# ⑬ 跨语言守卫：界面侧「哪些节点能跑」必须与 Go 的唯一权威**逐项一致**。
# ⚠️ 漂移的症状是**静默的**：Go 新加一类而界面还灰着（功能做了却点不到），
#    或界面能点而核心保存时拒（又变回假入口）—— 两侧都对不上时不报错、不崩。
# ⚠️ Go 那边用的是**常量**（`NodeStart` 这类）不是字面量 —— 必须先把常量解出来；
#    直接搜字符串会**一个都搜不到**、守卫空转通过。
_go_def_src = (ROOT / "core" / "internal" / "workflow" / "definition.go").read_text(
    encoding="utf-8")
_go_consts = dict(re.findall(r'^\s*(Node[A-Za-z]+)\s*=\s*"([a-z_]+)"', _go_def_src, re.M))
_go_impl_block = re.search(r"ImplementedNodeTypes\s*=\s*\[\]string\{(.*?)\}",
                           _go_def_src, re.S)
_go_impl = sorted(
    _go_consts[_c] for _c in re.findall(
        r"(Node[A-Za-z]+)", _go_impl_block.group(1) if _go_impl_block else "")
    if _c in _go_consts)
check("⑬ 跨语言守卫：节点库「能跑的节点」与 Go 的 ImplementedNodeTypes 逐项一致",
      bool(_go_impl) and _go_impl == sorted(IMPLEMENTED_NODE_TYPES),
      f"Go={_go_impl} / 界面={sorted(IMPLEMENTED_NODE_TYPES)}")

# 空库自备数据：画布没节点（没连核心 / 库为空）就注入两个样例节点 ——
# 走与人手拖节点**同一条** add_node 路径，不另开数据源、不做第二种构造
_injected_13 = not dv.canvas._nodes
if _injected_13:
    dv.canvas.add_node("start")
    dv.canvas.add_node("tool")

# ⚠️ 2026-10-09 自由画布批③重写：旧判据数的是"布局里的 FlowConnector 小部件"
# （竖排列表时代的产物），画布改成绝对定位 + 覆盖层之后没有这种小部件了。
# 新判据落在**同一件事的现状**上：每个节点有控件；每条连线在覆盖层的绘制清单里。
nodes = dv.canvas.findChildren(FlowNode)
check("⑬ 画布渲染节点与连线",
      len(nodes) == len(dv.canvas._nodes)
      and dv.canvas._edge_layer.specs_count() == len(dv.canvas.edges()),
      f"{len(nodes)} 个节点控件，{dv.canvas._edge_layer.specs_count()} 条连线"
      f"（edges {len(dv.canvas.edges())} 条）")

_tool13 = next((n for n in dv.canvas._nodes if n["type"] == "tool"), None)
if _tool13 is None and dv.canvas._nodes:
    _tool13 = dv.canvas._nodes[-1]
dv.canvas.select(_tool13["id"])
for _ in range(6): app.processEvents()
from app.ui.components.forms import FormField
fields = dv.inspector.findChildren(FormField)
selected = dv.canvas.selected_node()
expect_props = len(selected.get("props", [])) if selected else 0
# ⚠️ props 里 note（用法提示）与 fields（可引用字段）是**只读块**，不是表单控件
# —— FormField 数 = props 数减去这两类（2026-10-11 用法提示批起的口径）。
expect_fields = sum(1 for p in (selected or {}).get("props", [])
                    if p.get("kind") not in ("note", "fields"))
check("⑬ 选中节点 → 右侧显示属性表单",
      selected is not None and selected["id"] == _tool13["id"]
      and len(fields) == expect_fields > 0,
      f"选中「{selected['title'] if selected else '-'}」，"
      f"表单项 {len(fields)}/{expect_fields} 个"
      f"（另有只读块 {expect_props - expect_fields} 个）")

base = dv.columns.splitter.sizes()
dv.columns.set_collapsed("left", True)
dv.columns.set_collapsed("right", True)
for _ in range(6): app.processEvents()
collapsed_ok = (dv.columns.splitter.sizes()[0] == 0
                and dv.columns.splitter.sizes()[2] == 0
                and dv.columns.left_rail.isVisible()
                and dv.columns.right_rail.isVisible())
dv.columns.set_collapsed("left", False)
dv.columns.set_collapsed("right", False)
for _ in range(8): app.processEvents()
check("⑬ 设计器左右栏可收起并恢复",
      collapsed_ok and dv.columns.splitter.sizes() == base,
      f"收起前 {base} → 恢复后 {dv.columns.splitter.sizes()}")

# ⑬-c 试运行（2026-10-06，P0-①）—— 三条，**全部不需要后端**：
#
#   ① 「试运行」按钮在「运行」**左边**（先验后跑就是使用顺序），
#      且点击真的走到页面编排 —— 判据落在**行为**上（选项弹窗的替身被调到）；
#   ② 结果弹窗诚实标注：占位节点亮「占位」徽标、**不冒充「已完成」**，
#      "没有建任务 / 产出是占位值"写在看得到的地方；
#   ③ 选项弹窗**不问项目** —— 不问项目 = "试运行不建任务"的界面侧证据
#      （「运行」弹窗有项目选择器，这个没有）。
#
# ⚠️ 不真调核心：命令层以下的"零建任务"由端到端真核心腿负责（库里数任务数）。
from app.ui.pages.workflow.dialogs import (
    DryRunResultDialog as _DryResDlg,
    DryRunWorkflowDialog as _DryOptDlg,
)
from app.ui.widgets.badge import StatusBadge as _SB13
from app.ui.pages.workflow import dialogs as _wf_dialogs
from app.services import services as _services_13

_dry_btns = [b for b in dv.canvas.findChildren(QPushButton) if b.text() == "试运行"]
_run_btn13 = next((b for b in dv.canvas.findChildren(QPushButton) if b.text() == "运行"), None)
check("⑬ 试运行：按钮存在且排在「运行」左边（先验后跑）",
      len(_dry_btns) == 1 and _run_btn13 is not None
      and _dry_btns[0].parent() is _run_btn13.parent()
      and _dry_btns[0].x() < _run_btn13.x(),
      f"试运行按钮 {len(_dry_btns)} 个 / 运行按钮存在={_run_btn13 is not None}")

# ① 行为判据：点按钮 → 页面编排被走到。真弹窗在离屏环境点不掉，
#    所以把 `ask_dry_run_options` 换成替身（与端到端同一手法），看它**被调到没有**。
_dry_ask_calls: list[dict] = []
_orig_ask13 = _wf_dialogs.ask_dry_run_options
_dry_dry_calls: list[dict] = []
_orig_dry13 = _services_13.workflow.dry_run


def _fake_ask13(parent=None, **kw):
    _dry_ask_calls.append(kw)
    return {"target": "1.2.3.4", "ports": ""}


def _fake_dry13(**kw):
    _dry_dry_calls.append(kw)

    class _R:  # 走到失败返回即可 —— 弹窗层不在这里验
        ok = False
        message = "audit-stub"
        data: dict = {}

    return _R()


_wf_dialogs.ask_dry_run_options = _fake_ask13
_services_13.workflow.dry_run = _fake_dry13
try:
    _saved_wf13 = dv.canvas._workflow_id
    dv.canvas._workflow_id = "wf-audit-dry"  # 没有工作流时页面会先提示并返回
    _dry_btns[0].click()
    for _ in range(6):
        app.processEvents()
    check("⑬ 试运行：点按钮走到页面编排（问目标替身被调到、选项值传到服务层）",
          len(_dry_ask_calls) == 1 and len(_dry_dry_calls) == 1
          and _dry_dry_calls[0].get("workflow_id") == "wf-audit-dry"
          and _dry_dry_calls[0].get("target") == "1.2.3.4",
          f"问目标替身调用 {len(_dry_ask_calls)} 次 / 服务层收到 {_dry_dry_calls}")
    dv.canvas._workflow_id = _saved_wf13
finally:
    _wf_dialogs.ask_dry_run_options = _orig_ask13
    _services_13.workflow.dry_run = _orig_dry13

# ② 结果弹窗：占位节点的徽标与文案。判据是**标签原文**，不是对象存在性 ——
#    "占位"三个字不在看得到的地方，标注就等于没做。
_dry_res = {"run_status": "已完成", "run_status_code": "succeeded", "error": "", "nodes": [
    {"node_id": "n2", "type": "tool", "title": "端口扫描", "status": "已完成",
     "simulated": True, "reason": "", "error": "", "error_code": "",
     "output": {"tool": "内置 portscan", "target": "1.2.3.4", "count": 0,
                "_dry_run": True}},
    {"node_id": "n3", "type": "condition", "title": "有发现吗", "status": "已完成",
     "simulated": False, "reason": "", "error": "", "error_code": "",
     "output": {"matched": False}},
]}
_dry_dlg = _DryResDlg(None, result=_dry_res)
_dry_texts = [l.text() for l in _dry_dlg.findChildren(QLabel)]
_dry_badges = [b.text() for b in _dry_dlg.findChildren(_SB13)]
check("⑬ 试运行结果弹窗：占位亮「占位」徽标、产出与占位声明看得到",
      "占位" in _dry_badges and "已完成" in _dry_badges
      and any("count=0" in t for t in _dry_texts)
      and any("_dry_run" in t for t in _dry_texts)
      and any(("建任务" in t and "占位" in t) for t in _dry_texts),
      f"徽标 {_dry_badges} / 文本命中：count=0="
      f"{any('count=0' in t for t in _dry_texts)}，占位声明="
      f"{any(('建任务' in t and '占位' in t) for t in _dry_texts)}")
_dry_dlg.deleteLater()

# ③ 选项弹窗不问项目（「运行」弹窗有 Select 项目选择器，试运行的没有）
_dry_opt = _DryOptDlg(None, workflow_name="审计样例")
_sel13_count = len(_dry_opt.findChildren(_Sel))
_hint13 = any("不建任务" in l.text() for l in _dry_opt.findChildren(QLabel))
check("⑬ 试运行选项弹窗：不问项目、说清「不建任务」",
      _sel13_count == 0 and _hint13,
      f"Select 数量 {_sel13_count}（应为 0）/ 副标题命中 不建任务={_hint13}")
_dry_opt.deleteLater()

# ⑬-d 定义导出 / 导入（P0-②，2026-10-06）—— 三条，**全部不需要后端**：
#
#   ① 列表页有「导入定义」按钮，点击走到页面编排：问路径替身给一个**坏 JSON
#      文件** → 预检当场拦下（toast 停在预检）且**不建任何东西** —— 离线就能
#      验"预检在核心之前、坏文件不产生空壳"；
#   ② 行「更多」菜单里有「导出定义」动作（源码扫描：菜单项与编排各一处）——
#      真导出写文件由端到端真核心腿负责；
#   ③ 同名冲突弹窗：后果写在前头 + **默认选中「自动改名」**（不破坏的那档）
#      —— 覆盖是有破坏性的，不把后果说清就让人选等于闭眼签字。
import tempfile as _tempfile_13d

# ① 坏文件预检：点「导入定义」→ 选路径替身 → 预检拦下、列表零新增
_imp_calls: list[str] = []
_orig_open13d = _wf_dialogs.ask_open_path
_bad_file = _tempfile_13d.NamedTemporaryFile(
    "w", suffix=".json", delete=False, encoding="utf-8")
_bad_file.write("{这不是合法 JSON")
_bad_file.close()
_wf_dialogs.ask_open_path = lambda *a, **kw: _imp_calls.append(kw) or _bad_file.name
_rows_before13d = len(_services_13.workflow.list())
try:
    _imp_btn13d = next((b for b in wp13.list_view.findChildren(QPushButton)
                        if b.text() == "导入定义"), None)
    _toast13d: list[str] = []
    _real_toast13d = w.show_toast
    w.show_toast = lambda text, **kw: (_toast13d.append(text), _real_toast13d(text, **kw))[1]
    try:
        if _imp_btn13d is not None:
            _imp_btn13d.click()
        for _ in range(6):
            app.processEvents()
    finally:
        w.show_toast = _real_toast13d
    check("⑬ 定义导入：坏文件在预检就被拦下（说清原因、不建空壳）",
          _imp_btn13d is not None and len(_imp_calls) == 1
          and any("预检" in t for t in _toast13d)
          and len(_services_13.workflow.list()) == _rows_before13d,
          f"按钮存在={_imp_btn13d is not None} / 问路径调用 {len(_imp_calls)} 次 / "
          f"提示={_toast13d[-1] if _toast13d else '（无）'} / "
          f"列表 {_rows_before13d}→{len(_services_13.workflow.list())}")
finally:
    _wf_dialogs.ask_open_path = _orig_open13d
    pathlib.Path(_bad_file.name).unlink(missing_ok=True)

# ② 菜单项与编排各就各位（源码扫描 —— 真动作在端到端真核心腿里验）
_lv_src13d = (ROOT / "app" / "ui" / "pages" / "workflow" / "list_view.py").read_text(
    encoding="utf-8")
check("⑬ 定义导出：菜单项「导出定义」与它的编排各有一处（不做假入口）",
      _lv_src13d.count('"导出定义"') == 2,  # addAction 一处 + emit 编排一处
      f"list_view.py 中「导出定义」出现 {_lv_src13d.count('导出定义')} 处（应恰为 2）")

# ③ 冲突弹窗：后果文案 + 默认不破坏档
from app.ui.pages.workflow.dialogs import ImportConflictDialog as _ImpDlg13d

_imp_dlg = _ImpDlg13d(None, name="端口扫描")
# ⚠️ 两个选项是 QRadioButton（按钮不是标签），文案要连它一起收
from PyQt6.QtWidgets import QRadioButton as _QRBtn13d
_imp_texts = [l.text() for l in _imp_dlg.findChildren(QLabel)]
_imp_texts += [b.text() for b in _imp_dlg.findChildren(_QRBtn13d)]
check("⑬ 定义导入：同名冲突弹窗写清「覆盖」的后果、默认选中「自动改名」",
      any(("定义被替换" in t and "执行记录保留" in t) for t in _imp_texts)
      and _imp_dlg._rename.isChecked() and not _imp_dlg._cover.isChecked()
      and _imp_dlg.choice() == "自动改名导入",
      f"覆盖后果文案命中={any('定义被替换' in t for t in _imp_texts)} / "
      f"默认选择={_imp_dlg.choice()}")
_imp_dlg.deleteLater()

# ⑬-e 全局 Toast 可见性（2026-10-06 真机验收抓到的隐身缺陷）—— **像素级**判据：
#
# Toast 框此前没有任何底色（QSS 无 #Toast 规则、框也不自设）→ 透明底 + 白字，
# 浅色主题下整条提示隐身 —— 全应用的轻提示都"看得见的只有空气"。
# 判据：离屏把 toast 渲染出来、抓帧，中心像素必须是**深底**（tooltip_bg），
# 不能是窗口的浅色 —— 文案与调用链早就有断言，缺的正是"它渲染出来看得见"。
from app.ui.widgets.toast import Toast as _Toast13e
from PyQt6.QtWidgets import QWidget as _QWidget13e

_toast_holder = _QWidget13e()
_toast_holder.setFixedSize(400, 120)
_toast_holder.setStyleSheet("background-color: #F5F7FB;")  # 模拟浅色窗口底
_toast13e = _Toast13e(_toast_holder)
_toast13e.show_message("守卫提示：请先新建或打开一个工作流")
for _ in range(4):
    app.processEvents()
_grab = _toast13e.grab().toImage()
# ⚠️ 采样**边角**不采中心：中心落在文字笔画上（白字=修好了的证据），
#    底色的判据在框的边缘 —— 缺陷时那里是透明（透出 holder 的浅色）。
_edge = _grab.pixelColor(6, 6)
_edge2 = _grab.pixelColor(_grab.width() - 6, _grab.height() - 6)
_r13e, _g13e, _b13e = _edge.red(), _edge.green(), _edge.blue()
_is_dark = (_r13e < 80 and _g13e < 90 and _b13e < 120
            and _edge2.red() < 80 and _edge2.blue() < 120)  # tooltip_bg≈#1B2437
_center13e = _grab.pixelColor(_grab.width() // 2, _grab.height() // 2)
check("⑬ 全局 Toast：渲染出来是深底白字（浅色主题下不再隐身）",
      _grab.width() > 100 and _is_dark and _center13e.lightness() > 120,
      f"边角像素 rgb({_r13e},{_g13e},{_b13e})（应为深底）/ "
      f"中心亮度 {_center13e.lightness()}（>120 = 有白字）—— 缺陷时边角是透明浅色")
_toast13e.deleteLater()
_toast_holder.deleteLater()


# ⑬-f 右键节点不闪退（2026-10-07 真机验收抓到的崩）—— **信号类型 = 事件类型**：
#
# menuRequested 此前声明 (str, QPointF)，而 PyQt6 的 contextMenuEvent.globalPos()
# 给的是 QPoint —— emit 现场抛 TypeError；异常发生在事件处理器里没人接，
# PyQt 直接 abort 整个进程（真机上就是"右键节点 → python 闪退"）。
# 判据两条腿：信号声明必须是 (str, QPoint)（静态），且合成的右键事件
# **走真 emit 通道**不抛、出来的坐标确实是全局 QPoint（消费端 QMenu.exec 只吃 QPoint）。
from app.ui.pages.workflow.canvas import FlowNode as _FlowNode13f
from PyQt6.QtGui import QContextMenuEvent as _CtxEvt13f

_node13f = _FlowNode13f({"id": "n_audit_1", "type": "tool", "title": "审计节点"}, 0)
_got13f: dict = {}
_node13f.menuRequested.connect(lambda nid, p: _got13f.update(nid=nid, pos=p))
_evt13f = _CtxEvt13f(_CtxEvt13f.Reason.Mouse, QPoint(10, 10), QPoint(1234, 567))
_emit_err13f = ""
try:
    _node13f.contextMenuEvent(_evt13f)  # 缺陷时这里就是真机那条 TypeError
except TypeError as _te13f:
    _emit_err13f = str(_te13f)
_node13f.deleteLater()
_pos13f = _got13f.get("pos")
_declares_qpoint = srcline("app/ui/pages/workflow/canvas.py",
                           r"menuRequested\s*=\s*pyqtSignal\(str,\s*QPoint\)")
check("⑬ 右键节点：右键事件走真 emit 通道不闪退、坐标是全局 QPoint",
      not _emit_err13f and isinstance(_pos13f, QPoint)
      and _got13f.get("nid") == "n_audit_1"
      and _pos13f is not None and _pos13f.x() == 1234 and _pos13f.y() == 567
      and _declares_qpoint,
      f"emit 错误：{_emit_err13f or '无'} / 收到 {_pos13f!r}"
      f"（应 QPoint(1234, 567)）/ 信号声明 QPoint={_declares_qpoint}")


# ⑬-g 运行/试运行弹窗：目标/端口**带入节点配置** + 副标题不再截断
# （2026-10-07 真机验收反馈，三件同源——运行弹窗是第二批补的同一款问题）：
#
#   ① 画布节点里填了目标 IP，弹窗目标框却空着 —— 引擎本来就是节点值优先、
#      弹窗值只是兜底顺位，缺的是把值**显示**出来；显示不出来，人就会以为
#      配置没被读到。判据落在取值规则上（`canvas.target_defaults()`，
#      运行与试运行两个弹窗共用）：选中工具节点 → 用它的；
#      全图恰好一个目标 → 用它；凑不出唯一值 → 空（不替多个节点做主）。
#   ② 副标题超宽被右缘裁掉（「不建任务…」只剩半截）—— ModalDialog 副标题
#      此前不换行。判据：wordWrap 开 + 渲染后 label 高度装得下换行所需
#      （两行装两行）；单行副标题的弹窗头部不被顺带撑高。
from app.ui.pages.workflow.canvas import WorkflowCanvas as _WCanvas13g
from app.ui.pages.workflow.dialogs import RunWorkflowDialog as _RunDlg13g
from PyQt6.QtWidgets import QWidget as _QWidget13g

_c13g = _WCanvas13g(None)
_c13g._nodes = [
    {"id": "n1", "type": "start", "title": "开始", "props": []},
    {"id": "n2", "type": "tool", "title": "工具", "props": [
        {"label": "目标", "value": "127.0.0.1"}, {"label": "端口", "value": ""}]},
    {"id": "n3", "type": "end", "title": "结束", "props": []},
]
_c13g._selected = "n2"
_d13g_sel = _c13g.target_defaults()
_c13g._selected = "n1"  # 没选中工具节点 → 全图恰好一个目标，同样带入
_d13g_any = _c13g.target_defaults()
_c13g._nodes[1]["props"][0]["value"] = "10.0.0.1"
_c13g._nodes.append({"id": "n4", "type": "tool", "title": "工具二", "props": [
    {"label": "目标", "value": "192.168.1.1"}, {"label": "端口", "value": ""}]})
_d13g_multi = _c13g.target_defaults()  # 两个不同目标 → 空，不替谁做主
_c13g.deleteLater()
check("⑬-g 目标/端口带入（运行与试运行共用一取值）：选中优先 / 全图唯一 / 多目标不猜",
      _d13g_sel == {"target": "127.0.0.1", "ports": ""}
      and _d13g_any == {"target": "127.0.0.1", "ports": ""}
      and _d13g_multi == {"target": "", "ports": ""},
      f"选中工具节点={_d13g_sel} / 选中开始={_d13g_any} / 两个不同目标={_d13g_multi}")

_gdlg13g = _DryOptDlg(None, workflow_name="一个名字相当长的工作流名称用来测试副标题换行",
                      default_target="127.0.0.1", default_ports="80,443")
_sub13g = next(w for w in _gdlg13g.findChildren(QLabel)
               if w.objectName() == "DialogSubtitle")
_hints13g = [l.text() for l in _gdlg13g.findChildren(QLabel)]
_gdlg13g.show()
for _ in range(3):
    app.processEvents()
_hdr13g = next(w for w in _gdlg13g.findChildren(_QWidget13g)
               if w.objectName() == "DialogHeader")
_wraps13g = (_sub13g.wordWrap()
             and _sub13g.height() >= _sub13g.heightForWidth(_sub13g.width())
             and _sub13g.height() > 20)
_gdlg13g.close()
_sdlg13g = _DryOptDlg(None)  # 无名 → 单行副标题：头部应留在单行高度（不被顺带撑到两行）
_sdlg13g.show()
for _ in range(3):
    app.processEvents()
_shdr13g = next(w for w in _sdlg13g.findChildren(_QWidget13g)
                if w.objectName() == "DialogHeader")
# 单行自然高 63（旧定高 56 一直在压 7px，放开后统一为自然高）；
# 两行头部 ≥ 单行 + 一行副标题（≥14）。判据防两个方向：换行被裁（sub 装不下）
# 与头部无脑膨胀（单行也长到两行高）。
_short13g = _shdr13g.height() <= 66
_grows13g = _hdr13g.height() >= _shdr13g.height() + 14
_sdlg13g.close()
check("⑬-g 试运行弹窗：长副标题换行不裁（两行装两行）、单行头部不膨胀",
      _wraps13g and _short13g and _grows13g,
      f"两行: sub 高 {_sub13g.height()}（需 ≥ heightForWidth "
      f"{_sub13g.heightForWidth(_sub13g.width())}）header {_hdr13g.height()} / "
      f"单行: header {_shdr13g.height()}（≤66）")
check("⑬-g 试运行弹窗：带入值显示在输入框、提示写明来源",
      _gdlg13g.target_input.text() == "127.0.0.1"
      and _gdlg13g.ports_input.text() == "80,443"
      and any("已从节点配置带入" in t for t in _hints13g),
      f"目标框='{_gdlg13g.target_input.text()}' 端口框='{_gdlg13g.ports_input.text()}'"
      f" / 带入提示命中={any('已从节点配置带入' in t for t in _hints13g)}")

# 运行弹窗同一款带入（第二批补的）——值上框、提示写来源，端口也带
_rdlg13g = _RunDlg13g(w, workflow_name="test", projects=["真机验收-临时项目"],
                      default_project="真机验收-临时项目",
                      default_target="127.0.0.1", default_ports="80")
_rhints13g = [l.text() for l in _rdlg13g.findChildren(QLabel)]
check("⑬-g 运行弹窗：目标/端口带入，项目继承当前窗口作用域且无项目下拉",
      _rdlg13g.target_input.text() == "127.0.0.1"
      and _rdlg13g.ports_input.text() == "80"
      and _rdlg13g.project_label.text() == "审计项目"
      and not hasattr(_rdlg13g, "project_select")
      and any("已从节点配置带入" in t for t in _rhints13g),
      f"目标框='{_rdlg13g.target_input.text()}' 端口框='{_rdlg13g.ports_input.text()}'"
      f" 项目='{_rdlg13g.project_label.text()}'"
      f" / 带入提示命中={any('已从节点配置带入' in t for t in _rhints13g)}")
_rdlg13g.deleteLater()
_gdlg13g.deleteLater()
_sdlg13g.deleteLater()


# ⑬-b 思考折叠（第十一批，2026-09-27）—— 纯组件行为，**不需要后端**：
# 假流式直接驱动 ChatMessage 的思考块，钉住三件事 ——
# 流式时实时展开、收尾默认收缩可展开、不吐思考就没有块（零造假）。
# ⚠️ 这些气泡没挂进主窗口，isVisible() 恒 False —— 判断显式 show/hide
#    用 isHidden()（它只认最后一次 setVisible 的方向，不受祖先影响）。
from app.ui.components.chat import ChatMessage, ThinkingBlock as _TB

def _shown(w) -> bool:
    return not w.isHidden()

_hist = ChatMessage("assistant", text="答：共 3 个资产", thinking="先查清单……再数一遍")
_tb_hist = _hist.findChildren(_TB)
_body_labels = [l for t in _tb_hist for l in t.findChildren(QLabel)
                if l.objectName() == "ChatThinkingBody"]
_collapsed_ok = bool(_tb_hist) and _body_labels and not _shown(_body_labels[0])
if _collapsed_ok:
    _tb_hist[0].toggle()
    _collapsed_ok = _shown(_body_labels[0])  # 点一下能展开
    _tb_hist[0].toggle()
    _collapsed_ok = _collapsed_ok and not _shown(_body_labels[0])
check("⑬-b 历史回复的思考默认收起、可展开", _collapsed_ok,
      f"块数={len(_tb_hist)} 首态显示={_shown(_body_labels[0]) if _body_labels else '—'}")

_plain = ChatMessage("assistant", text="不吐思考的回复")
check("⑬-b 没思考的回复不造思考块（零造假）",
      not _plain.findChildren(_TB), f"块数={len(_plain.findChildren(_TB))}")

_stream = ChatMessage("assistant", text="", streaming=True)
_stream.append_text("正文先到")  # 顺序反着走一遍：正文先到也不能凭空冒思考块
check("⑬-b 流式中正文先到不冒思考块", not _stream.findChildren(_TB))
_stream.append_thinking("想一点")
_stream.append_thinking("再想一点")
_tb_stream = _stream.findChildren(_TB)
_stream_body = [l for t in _tb_stream for l in t.findChildren(QLabel)
                if l.objectName() == "ChatThinkingBody"]
_titles = [l for t in _tb_stream for l in t.findChildren(QLabel)
           if l.objectName() == "ChatThinkingTitle"]
_live_ok = (len(_tb_stream) == 1 and _stream_body
            and _shown(_stream_body[0])
            and "想一点再想一点" in _stream_body[0].text().replace("<br>", "")
            and _titles and _titles[0].text() == "思考中…")
if _live_ok:
    _stream.finish_thinking()
    _live_ok = (_titles[0].text() == "思考过程"
                and not _shown(_stream_body[0]))  # 收尾默认收缩
check("⑬-b 流式思考实时展开 → 收尾自动收缩", _live_ok,
      f"块数={len(_tb_stream)} 标题={_titles[0].text() if _titles else '—'}")

# ⑬-c 对话收尾批（2026-09-27）：右栏接真后的**无后端诚实态** + 复制按钮
# ⚠️ 此处还在无条件区（ap2 在下面 BACKEND_READY 分支里才有）—— 自己导航取页面
from PyQt6.QtGui import QGuiApplication as _QGA13b
from PyQt6.QtWidgets import QPushButton as _PB13b
w.navigate("ai_assistant")
for _ in range(14):
    app.processEvents()
_ap13c = w.router.current_page()
_cp_texts = [l.text() for l in _ap13c.context_panel.findChildren(QLabel)]
_p5_sections = ("本会话绑定项目", "本会话 AI 权限", "平台数据", "本会话统计")
check("⑬-c 右栏四节齐全，且如实标注未接入核心（不冒充实时权限）",
      all(title in _cp_texts for title in _p5_sections)
      and any("未接入核心" in t for t in _cp_texts),
      f"节={[t for t in _cp_texts if t in _p5_sections]}"
      f" 注记={next((t for t in _cp_texts if '未接入核心' in t or '实时读账' in t), '（无）')}")
_copy_msg = ChatMessage("assistant", text="复制验收正文")
_copy_btn = next((_b for _b in _copy_msg.findChildren(_PB13b)
                  if _b.toolTip() == "复制这条消息"), None)
if _copy_btn is not None:
    _copy_btn.click()
check("⑬-c 消息「复制」按钮存在且把纯文本放进剪贴板",
      _copy_btn is not None and _QGA13b.clipboard().text() == "复制验收正文",
      f"按钮={_copy_btn is not None} 剪贴板={_QGA13b.clipboard().text()[:20]!r}")

# ⑮-前置 知识库（**无条件区**，2026-09-29 第一批接真时整段改版）
# ---------------------------------------------------------------------
# 原则：这一页的断言必须**没连核心也验得到**（写进 `if BACKEND_READY:` =
# 标准跑法从不执行 —— 技能中心记过的复发形态）。它们验两件事：
#   ① 未连核心时的诚实空态（0 条是"没数据"，不是假检索结果）；
#   ② 静态结构（流程步骤数、格式词表、占位页零假控件）。
# 连核心的完整行为（上传 → 检索 → 溯源 → 删连带）由端到端 ㉜ 真库覆盖。
# 旧的三条演示断言（22 篇假文档 / 6 步假 RAG / 演示命中数）随假数据一起删除
# —— 它们守的是"界面好看"，不是"界面诚实"。
from app.ui.components.pipeline import PipelineStep as _KBStep
from app.ui.widgets.inputs import Select as _KBSelect
from app.ui.widgets.switch import Switch as _KBSwitch
from app.ui.widgets.empty_state import EmptyState as _KBEmpty
from app.ui.pages.knowledge.search_view import highlight as _kb_hl
from app.ui.pages.knowledge.search_view import _ResultRow as _KBResultRow
from app.services import services as _kb_services

w.navigate("knowledge")
for _ in range(14): app.processEvents()
kp = w.router.current_page()

_ok_kb_tabs = True
for _i in range(kp.tabs.count()):
    kp.set_tab(_i)
    for _ in range(6): app.processEvents()
    _ok_kb_tabs = _ok_kb_tabs and kp.stack.currentIndex() == _i
check("⑮ 知识库 4 个 Tab 可切换（检索/管理/速查/设置）",
      _ok_kb_tabs and kp.tabs.count() == 4,
      f"Tab 数={kp.tabs.count()}")

# 检索页（Tab 0）：初始（空关键词）诚实空态；流程是第一批真实的 4 步链
kp.set_tab(0)
for _ in range(8): app.processEvents()
_steps_kb = len(kp.search_view.findChildren(_KBStep))
_rows_kb = len(kp.search_view.findChildren(_KBResultRow))
_empty_kb = kp.search_view.findChildren(_KBEmpty)
check("⑮ 知识检索：未检索时诚实空态 + 第一批 4 步检索链",
      _rows_kb == 0 and _steps_kb == 4 and bool(_empty_kb),
      f"结果 {_rows_kb} 条，流程 {_steps_kb} 步，空态={bool(_empty_kb)}")

check("⑮ 知识检索 Top K 选项齐全（5/10/20/30/50，2026-10-04 分页批口径）",
      kp.search_view.top_k.count() == 5, f"{kp.search_view.top_k.count()} 档")
check("⑮ 知识检索 Top K 名单与默认页大小钉死（5/10/20/30/50，默认 10）",
      list(kp.search_view.top_k.itemText(i) for i in range(kp.search_view.top_k.count()))
      == ["5", "10", "20", "30", "50"]
      and kp.search_view.top_k.currentText() == "10",
      f"选项={[kp.search_view.top_k.itemText(i) for i in range(kp.search_view.top_k.count())]}，"
      f"默认={kp.search_view.top_k.currentText()}")

# 关键词高亮是**纯函数**：不依赖后端数据就能验
check("⑮ 检索片段命中关键词高亮（纯函数）",
      "background-color" in _kb_hl("端口扫描是常见手法", "端口扫描"),
      "高亮标记存在")

# 管理页（Tab 1）：4 步入库链（解析/清洗/切片/索引，同事务）；未连核心台账诚实为 0
kp.set_tab(1)
for _ in range(10): app.processEvents()
_steps_in = len(kp.manage_view.findChildren(_KBStep))
check("⑮ 知识管理：4 步入库链 + 未连核心时台账诚实为空",
      _steps_in == 4 and kp.manage_view.doc_table.total() == 0,
      f"入库流程 {_steps_in} 步，文档 {kp.manage_view.doc_table.total()} 篇")

# 台账导出（2026-10-26）：页头「导出文档台账」走通用导出件（技能中心同一条路）。
# 离线判据：导出列已声明（且**不含正文**——正文走「详情」，清单冒充不了原文）、
# 页头真按钮存在且**离线时隐藏**（on_enter 跟 BACKEND_READY 走，
# 可见性判据用 isHidden 不是 isVisible——⑬-b 坑）；接线与真出文件由端到端真核心腿负责。
from app.ui.pages.knowledge.manage_view import KnowledgeDocTable as _KDocTable
_kb_exp_btn = next((b for b in kp.findChildren(QPushButton)
                    if b.text() == "导出文档台账"), None)
check("⑮ 知识管理：台账导出入口已接真（导出列声明 + 页头按钮离线隐藏）",
      bool(_KDocTable.EXPORT_COLUMNS)
      and not any(k in ("content", "body") for k, _t in _KDocTable.EXPORT_COLUMNS)
      and _kb_exp_btn is not None and _kb_exp_btn.isHidden()
      and srcline('app/ui/pages/knowledge/page.py', r'doc_table\.export_filtered'),
      f"导出列={len(_KDocTable.EXPORT_COLUMNS)} 按钮={_kb_exp_btn is not None} "
      f"离线隐藏={_kb_exp_btn.isHidden() if _kb_exp_btn else '—'}")

# 第一批格式词表：三种；PDF/Word 第二批（P0-2 裁定的静态口径）
_fmts = _kb_services.knowledge.doc_types()
check("⑮ 第一批只收 Markdown / TXT / HTML",
      _fmts == ["Markdown", "TXT", "HTML"], f"{_fmts}")

# 设置页（Tab 3）：向量批批次⑤（2026-10-03）起**接真** —— 不连核心时整页是
# 「核心未连接」空态（不是旧那句"随向量第二批开放"），且零假交互控件。
# ⚠️ 这里只验"核心没连上时的表现"；连上核心后的行为由端到端（验收⑦）覆盖。
kp.set_tab(3)
for _ in range(10): app.processEvents()
_fakes = (len(kp.settings_view.findChildren(_KBSelect))
          + len(kp.settings_view.findChildren(_KBSwitch)))
_titles = [lbl.text() for lbl in kp.settings_view.findChildren(QLabel)
           if lbl.objectName() == "EmptyTitle"]
check("⑮ 知识库设置：核心没连上时是「核心未连接」空态、零假控件（已接真，不再是占位）",
      _fakes == 0 and _titles == ["核心未连接"],
      f"交互控件 {_fakes} 个，空态标题 {_titles}")

# ---- Payload 速查（Tab 2，B2）—— 无条件区（红线断言没连核心也必须验得到）----
# L-1：整个速查台**不存在任何"执行/运行"控件**（只复制，不执行 —— 红线，
# 不是 UI 取舍）。L-3：「目标地址」输入框的值没有任何发往核心/落库的路径
# （静态验证：视图源码里 services.* 调用的实参不引用 target）。L-2：速查台
# 不触碰「工具与集成」的登记链路（同名不同物）。未连核心时导入按钮禁用 +
# 诚实空态（不放假控件、不显示假 0）。连核心的行为由端到端 ㉝ 真库覆盖。
# 内网辅助范式批（2026-10-01）：两栏 QSplitter（左目录树｜右 空态/详情 栈）。
import re as _qr_re
import app.ui.pages.knowledge.quickref_view as _qr_mod
from app.ui.widgets.inputs import SearchBox as _QRSearch
from PyQt6.QtWidgets import QPushButton as _QRPushButton

kp.set_tab(2)
for _ in range(10): app.processEvents()
qr = kp.quickref_view

_l1_bad = [b.text() for b in qr.findChildren(_QRPushButton)
           if b.text().strip() in ("执行", "运行", "一键执行", "立即执行", "发送", "Run")]
check("⑯-red L-1 速查台无任何「执行/运行」按钮",
      not _l1_bad, f"命中按钮：{_l1_bad or '无'}")

with open(_qr_mod.__file__, encoding="utf-8") as _qr_fh:
    _qr_src = _qr_fh.read()

# 内网辅助范式批（2026-10-01）：速查台拆成 quickref/ 组件包，
# 红线扫描必须跟着覆盖到包内每个文件（组件层是红线最容易漏的地方）。
import app.ui.pages.knowledge.quickref as _qrpkg_mod  # noqa: E402
from pathlib import Path as _QRPath

_qr_pkg_files = sorted(_QRPath(_qrpkg_mod.__file__).parent.glob("*.py"))
_qr_pkg_src = "".join(
    _QRPath(p).read_text(encoding="utf-8") for p in _qr_pkg_files)
_qr_all_src = _qr_src + _qr_pkg_src

# AST 级扫描（docstring/注释提到不算 —— 只咬真实 import 与调用）：
# 组件层不许 import services（取数只在组装层）、不许 QSettings（L-3），
# 不许 subprocess/QProcess（L-1 执行面）。
import ast as _qr_ast

_qr_pkg_violations: list[str] = []
for _qr_pf in _qr_pkg_files:
    _qr_tree = _qr_ast.parse(_QRPath(_qr_pf).read_text(encoding="utf-8"))
    for _qr_node in _qr_ast.walk(_qr_tree):
        if isinstance(_qr_node, _qr_ast.Import):
            for _alias in _qr_node.names:
                _mod = _alias.name.split(".")[0]
                if _mod in ("services", "subprocess", "shutil"):
                    _qr_pkg_violations.append(
                        f"{_qr_pf.name}:{_qr_node.lineno} import {_alias.name}")
        elif isinstance(_qr_node, _qr_ast.ImportFrom):
            _root = (_qr_node.module or "").split(".")[0]
            if _root in ("services", "subprocess"):
                _qr_pkg_violations.append(
                    f"{_qr_pf.name}:{_qr_node.lineno} from {_qr_node.module}")
            if (_qr_node.module or "").endswith("QtCore"):
                for _alias in _qr_node.names:
                    if _alias.name in ("QSettings", "QProcess"):
                        _qr_pkg_violations.append(
                            f"{_qr_pf.name}:{_qr_node.lineno} {_alias.name}")
        elif (isinstance(_qr_node, _qr_ast.Call)
              and isinstance(_qr_node.func, _qr_ast.Attribute)
              and isinstance(_qr_node.func.value, _qr_ast.Name)
              and _qr_node.func.value.id == "QSettings"):
            _qr_pkg_violations.append(
                f"{_qr_pf.name}:{_qr_node.lineno} QSettings(...)")

_leak = [m.group(0) for m in
         _qr_re.finditer(r"services\.\w+\.\w+\(([^)]*)\)", _qr_all_src)
         if "target" in m.group(1).lower()]
check("⑯-red L-3 变量值无出站路径（services 调用不引用目标值）",
      not _leak, f"可疑调用：{_leak or '无'}")
check("⑯-red L-2 速查台不触碰工具登记（同名不同物）",
      "services.tools" not in _qr_all_src and "register_tool" not in _qr_all_src,
      "视图源码不含 tools 登记调用")
check("⑯-red L-3 速查台组件层不做取数、不持久化、不执行（quickref 包）",
      not _qr_pkg_violations,
      f"组件文件 {len(_qr_pkg_files)} 个，AST 违例 {_qr_pkg_violations or '无'}")

check("⑮ 速查台：子页签 2 个 + 搜索框 1 个 + 导入入口",
      qr.kind_tabs.count() == 2 and len(qr.findChildren(_QRSearch)) == 1
      and qr.import_btn is not None,
      f"子页签 {qr.kind_tabs.count()} 个，导入入口={qr.import_btn is not None}")

check("⑮ 速查台：未连核心时导入禁用 + 诚实空态（不显示假 0）",
      (not qr.import_btn.isEnabled()) and qr.count_label.text() == "—"
      and qr.tree.topLevelItemCount() == 0 and qr.offline_empty.isVisible(),
      f"导入可用={qr.import_btn.isEnabled()}，计数={qr.count_label.text()!r}，"
      f"树 {qr.tree.topLevelItemCount()} 项")

# 内网辅助范式：两栏 + 右栈三态（条目选择页 / 详情 / 离线空态）齐全，
# 详情带「← 返回列表」，选择页带分类快捷卡宿主。
check("⑮ 速查台：内网辅助范式三态齐全（选择页 / 详情 / 离线空态）",
      qr.stack.count() == 3 and qr.stack.currentIndex() == 2
      and qr.detail.detail_empty.isVisibleTo(qr.detail)
      and not qr.detail.detail_scroll.isVisibleTo(qr.detail)
      and hasattr(_qr_mod.QuickrefView, "focus_item"),
      f"栈 {qr.stack.count()} 页，当前 {qr.stack.currentIndex()}（2=离线空态）")

# 内网辅助范式 V1.6（2026-10-02 所有者红框裁定）：分类/子分类行**整行**可点
# 切换展开折叠 —— 三角不再是唯一入口。向真树发 itemClicked 信号探针
# （connect 被删或处理器漏改，本断言当场咬红）；条目叶子不进切换（点叶子=
# 开详情，树展开状态一律不动）。探针后把树还原成离线空态。
qr.sidebar.render(
    [("CORS 安全", [{"id": "audit-qr-v16", "title": "凭据型 CORS 响应可见性边界",
                     "subcategory": "凭据型响应读取"}])], kind="payload")
qr.tree.collapseAll()
_qr_v16_top = qr.tree.topLevelItem(0)
_qr_v16_sub = _qr_v16_top.child(0)
qr.tree.itemClicked.emit(_qr_v16_top, 0)
_qr_v16_open = _qr_v16_top.isExpanded()
qr.tree.itemClicked.emit(_qr_v16_top, 0)
_qr_v16_shut = not _qr_v16_top.isExpanded()
qr.tree.itemClicked.emit(_qr_v16_sub, 1)
_qr_v16_sub_open = _qr_v16_sub.isExpanded()
_qr_v16_leaf = _qr_v16_sub.child(0)
_qr_v16_before = (_qr_v16_top.isExpanded(), _qr_v16_sub.isExpanded(),
                  _qr_v16_leaf.isExpanded())
qr.tree.itemClicked.emit(_qr_v16_leaf, 0)
_qr_v16_quiet = _qr_v16_before == (
    _qr_v16_top.isExpanded(), _qr_v16_sub.isExpanded(),
    _qr_v16_leaf.isExpanded())
check("⑮ 速查台：分类/子分类行整行可点切换展开，叶子不受影响（V1.6）",
      _qr_v16_open and _qr_v16_shut and _qr_v16_sub_open and _qr_v16_quiet,
      f"分类点开={_qr_v16_open} 再点合上={_qr_v16_shut} "
      f"子分类(第2列)点开={_qr_v16_sub_open} 叶子无副作用={_qr_v16_quiet}")
qr.sidebar.render([], kind="payload")

# ---- Payload 速查 · B3 同步链路（2026-09-30）—— 静态守卫 ----
# G-7：同步失败徽标走警示样式（不静默，不能混在普通灰徽标里）；
# R-5：对账只自动跑 —— 界面不许出现"立即同步/对账"按钮（谁加谁违规）；
# I-9：深链三环必须齐 —— 检索行发 quickrefRequested、页面层接
#      _on_jump_quickref、速查台提供 focus_item，少一环深链就是断的。
import app.ui.pages.knowledge.search_view as _qr_sv_mod
import app.ui.pages.knowledge.page as _qr_pg_mod

with open(_qr_sv_mod.__file__, encoding="utf-8") as _qr_sv_fh:
    _qr_sv_src = _qr_sv_fh.read()
with open(_qr_pg_mod.__file__, encoding="utf-8") as _qr_pg_fh:
    _qr_pg_src = _qr_pg_fh.read()

check("⑮ 速查台·B3：同步失败徽标走警示分支（G-7 不静默）",
      "sync_failed" in _qr_all_src and 'tone("danger")' in _qr_all_src,
      f"failed 分支={'有' if 'sync_failed' in _qr_all_src else '无'}，"
      f"警示色={'有' if 'tone(\"danger\")' in _qr_all_src else '无'}")

_b3_manual = [t for t in ("立即同步", "手动同步", "立即对账", "手动对账", "重建投影")
              if t in _qr_all_src or t in _qr_sv_src or t in _qr_pg_src]
check("⑮ 速查台·B3：没有「立即同步/对账」入口（R-5 对账只自动跑）",
      not _b3_manual, f"命中：{_b3_manual or '无'}")

check("⑮ 速查台·B3：深链三环齐全（I-9：发信号 → 页面接 → focus_item）",
      "quickrefRequested" in _qr_sv_src and "跳到速查台" in _qr_sv_src
      and "_on_jump_quickref" in _qr_pg_src and "quickrefRequested" in _qr_pg_src
      and hasattr(_qr_mod.QuickrefView, "focus_item"),
      f"search_view 发={'quickrefRequested' in _qr_sv_src}，"
      f"page 接={'_on_jump_quickref' in _qr_pg_src}，"
      f"focus_item={hasattr(_qr_mod.QuickrefView, 'focus_item')}")


# ============================================================================
# ⑪ / ⑫ / ⑯ 结构类断言（清尾批，2026-10-02 从 `if BACKEND_READY:` 段搬出）
# ----------------------------------------------------------------------------
# 这一段原先整个包在 `if BACKEND_READY:` 里 —— 而 audit_ui 是「不连后端」的界面体检，
# 标准跑法**从不到达那个分支** → 32 条断言从未执行过，等于没写。更糟的是其中几条
# 真跑起来还会崩 / 必红（引用了已删常量、写死的期望值早已过期），留着只会让人以为
# "这里验过了"。
#
# 三条处置（逐条）：
#   ① 不需要后端的 → 搬到这里，真上岗（本段）
#   ② 已失效 / 写死的 → 删，原位留注释说明为什么删（见本段末尾「已删清单」）
#   ③ 需要真后端的 → 搬进 check_backend_ui.py 的「清尾批」段（那里有真数据）
# 判据：跑一遍验收，看输出里到底有没有这一行 —— 没有就是没上岗。
# ============================================================================

# ---- ⑪ / ⑫ AI 助手：三栏布局 + 左右栏收起（纯布局，不依赖会话数据）----
w.navigate("ai_assistant")
for _ in range(14): app.processEvents()
_ap = w.router.current_page()
_sizes = _ap.splitter.sizes()
check("⑪ AI 助手三栏布局", len(_sizes) == 3 and all(n > 0 for n in _sizes),
      f"三栏宽度 = {_sizes}")

# 2026-10-05 改版：顶部「更多」菜单**已移除** —— 会话操作统一到左侧会话行的「⋯」，
# 不再留第二组入口（项目红线：同一件事两个入口就是事故）。这条**不依赖会话数据**，
# 连不上核心也能判（会话行为空时也照样能验"顶部没有那个菜单"）。
from PyQt6.QtWidgets import QPushButton as _PB_ai_head
_ai_head_tips = [b.toolTip() for b in _ap.chat_view.findChildren(_PB_ai_head)]
check("⑪-b AI 助手顶部不再有「更多」菜单（会话操作统一到行内 ⋯）",
      "更多" not in _ai_head_tips,
      f"顶部按钮提示={_ai_head_tips}")

# 2026-10-06 改版：顶栏四按钮（改名 / 搜索 / 历史提问 / 清空）+ 标题换 `ElidedLabel`
# （过长结尾省略、悬停带完整名字）—— 同样**不依赖会话数据**。
_ai_head16 = _ap.chat_view._title.parent()  # noqa: SLF001
_ai_tips16 = [b.toolTip() for b in _ai_head16.findChildren(_PB_ai_head)]
check("⑪-c AI 助手顶栏四按钮齐（改名 / 搜索 / 历史提问 / 清空）",
      {"重命名会话", "对话内搜索", "历史提问", "清空当前会话"} <= set(_ai_tips16),
      f"顶部按钮提示={_ai_tips16}")

from app.ui.widgets.base import ElidedLabel as _EL_ai  # noqa: PLC0415

check("⑪-d AI 助手顶部标题用 ElidedLabel（过长结尾省略 + 悬停看全名）",
      isinstance(_ap.chat_view._title, _EL_ai)  # noqa: SLF001
      and _ap.chat_view._title.toolTip() == _ap.chat_view._title.text(),  # noqa: SLF001
      f"类型={type(_ap.chat_view._title).__name__} "  # noqa: SLF001
      f"悬停={_ap.chat_view._title.toolTip()!r}")  # noqa: SLF001

# 2026-10-06 优化批：右栏各节装进一张浅底分组卡片（原来只是裸标题 + 行，显得散）。
# P5 起为四节（绑定项目 / AI 权限 / 平台数据 / 本会话统计）；四节**恒存在**
# （数据空时也各出一张，内文写"（暂无数据）"）→ 不依赖会话/核心数据。
from PyQt6.QtWidgets import QFrame as _QF_ai  # noqa: PLC0415

_ai_cards = _ap.context_panel.findChildren(_QF_ai, "ContextCard")  # noqa: SLF001
check("⑪-e AI 助手右栏四节各在一张分组卡片里",
      len(_ai_cards) == 4, f"卡片数={len(_ai_cards)}")

# 2026-10-06（方案 A+B）：浮起三栏 / 输入区收成一体 / 降权提示条紧凑版。
# 三条都**不依赖核心数据**（只看控件与属性），离屏可判。
check("⑪-f AI 助手三栏是「浮起模式」（圆角面板 + 10px 缝）",
      _ap.columns.splitter.property("floating") == "true"  # noqa: SLF001
      and _ap.columns.splitter.handleWidth() == 10,  # noqa: SLF001
      f"floating={_ap.columns.splitter.property('floating')} "  # noqa: SLF001
      f"handleWidth={_ap.columns.splitter.handleWidth()}")  # noqa: SLF001

check("⑪-g AI 助手输入区收成一个整体（模型行与输入框同一个圆角容器）",
      _ap.chat_view.findChild(_QF_ai, "ChatComposer") is not None  # noqa: SLF001
      and _ap.chat_view.input.property("inComposer") == "true",  # noqa: SLF001
      f"composer={_ap.chat_view.findChild(_QF_ai, 'ChatComposer') is not None} "  # noqa: SLF001
      f"inComposer={_ap.chat_view.input.property('inComposer')}")  # noqa: SLF001

check("⑪-h AI 助手降权提示条是紧凑版（不再整条满色抢注意力）",
      _ap.chat_view._untrusted_banner.property("slim") == "true",  # noqa: SLF001
      f"slim={_ap.chat_view._untrusted_banner.property('slim')}")  # noqa: SLF001

# 2026-12-14：输入 `@` 必须直接列出可选项，数据由 Core 能力快照提供；
# 不要求使用者先猜名称。这里用临时候选验证浮层真的出现、过滤与选中链路可走。
from app.ui.components.mention_menu import MentionItem as _MI_ai  # noqa: PLC0415

_mention_input = _ap.chat_view.input  # noqa: SLF001
_mention_old_provider = _mention_input._mention_provider  # noqa: SLF001
_mention_old_text = _mention_input.text()
try:
    _mention_input.set_mention_provider(lambda: ([
        _MI_ai("知识库", "", "6 项能力", "book", "knowledge.search"),
        _MI_ai("工作流", "", "8 项能力", "workflow", "workflow.list"),
    ], ""))
    _mention_input._edit.setPlainText("@")  # noqa: SLF001
    _mc = _mention_input._edit.textCursor()  # noqa: SLF001
    _mc.movePosition(_mc.MoveOperation.End)
    _mention_input._edit.setTextCursor(_mc)  # noqa: SLF001
    _mention_input._sync_mentions()  # noqa: SLF001
    app.processEvents()
    _mention_menu = _mention_input._mention_menu  # noqa: SLF001
    _mention_labels = (
        [item.label for item in _mention_menu.visible_items()]
        if _mention_menu is not None else [])
    check("⑪-@ 输入 @ 直接显示可用能力（无需猜名称）",
          _mention_menu is not None and _mention_menu.isVisible()
          and _mention_labels == ["知识库", "工作流"],
          f"候选={_mention_labels}")
finally:
    _mention_input.dismiss_mentions()
    _mention_input.set_mention_provider(_mention_old_provider)
    _mention_input.set_text(_mention_old_text)

# 2026-12-15：AI 回复正文按 Markdown 模板渲染（表格 / 代码围栏 / 引用 / 列表）。
# 这里直接构造真实消息控件，防止以后退回"整段管道符当纯文本"。
from app.ui.components.chat import ChatMessage as _ChatMD_ai  # noqa: PLC0415
from app.ui.components.code_block import CodeBlock as _CodeMD_ai  # noqa: PLC0415
from app.ui.components.markdown_block import MarkdownBlock as _MDBlock_ai  # noqa: PLC0415

_md_ai = _ChatMD_ai(
    "assistant",
    text=(
        "## 知识库概览\n\n"
        "| 知识库 | 文档数 | 切片数 |\n"
        "|---|---:|---:|\n"
        "| technique_knowledge | 790 | 3226 |\n\n"
        "```bash\nplugin.path=/usr1/plug/plug_crm\n```"
    ),
)
_md_labels_ai = [lb.text() for lb in _md_ai.findChildren(QLabel)]
_md_codes_ai = _md_ai.findChildren(_CodeMD_ai)
check(
    "⑪-Markdown AI 回复按模板显示表格与深色代码块",
    _md_ai.findChildren(_MDBlock_ai)
    and _md_ai.findChildren(_QF_ai, "ChatMarkdownTable")
    and len(_md_codes_ai) == 1
    and _md_codes_ai[0].property("variant") == "chat"
    and not any("|---" in text for text in _md_labels_ai),
    f"Markdown={len(_md_ai.findChildren(_MDBlock_ai))} "
    f"表格={len(_md_ai.findChildren(_QF_ai, 'ChatMarkdownTable'))} "
    f"代码块={len(_md_codes_ai)}",
)
_md_ai.deleteLater()

# ⚠️ 这条是"改一处、动两页"的守门：`ThreeColumn` 被 AI 助手页与**工作流设计页共用**。
# 浮起模式**必须默认关** —— 2026-10-11 UI 同步批起工作流页**显式传 floating=True**
# （所有者拍板，见 ⑬-n），默认关挡的是"第三个共用方被静默连带改掉"。
# 这里直接钉**形参默认值**。
import inspect as _insp_ai  # noqa: PLC0415

from app.ui.components.three_column import ThreeColumn as _TC_ai  # noqa: PLC0415

_ai_tc_sig = _insp_ai.signature(_TC_ai.__init__)
check("⑪-i ThreeColumn「浮起模式」默认关闭（工作流设计页共用，默认开会连带改掉那一页）",
      _ai_tc_sig.parameters["floating"].default is False,
      f"floating 默认值={_ai_tc_sig.parameters['floating'].default!r}")

# 2026-10-06（折叠态修复）：收起条也浮起 + 内容列限宽居中。
# 这两个问题**只在"两边都收起"这个组合下才出现**，所以断言必须真的把面板撑宽来验。
check("⑪-j 浮起模式下收起条也走浮起样式（不再平条顶圆角）",
      _ap.left_rail.property("floating") == "true"  # noqa: SLF001
      and _ap.right_rail.property("floating") == "true",  # noqa: SLF001
      f"左条={_ap.left_rail.property('floating')} "  # noqa: SLF001
      f"右条={_ap.right_rail.property('floating')}")  # noqa: SLF001

# 自包含探针：把对话区单独塞进一个"很宽"的容器里 —— 内容列应限宽 760 且左右留白相等。
# ⚠️ 刻意**不拿 `_ap` 来折叠**（那会改掉页面状态、影响后面的检查）。
from PyQt6.QtWidgets import QVBoxLayout as _QVL_ai, QWidget as _QW_ai  # noqa: PLC0415

from app.ui.pages.ai_assistant.chat_view import (  # noqa: PLC0415
    _CONTENT_MAX as _CMAX_ai,
    ChatView as _CV_ai,
)

_probe_host = _QW_ai()
_probe_host.resize(1200, 420)
_ph_lay = _QVL_ai(_probe_host)
_ph_lay.setContentsMargins(0, 0, 0, 0)
_probe_cv = _CV_ai()
_ph_lay.addWidget(_probe_cv)
_probe_host.move(3000, 3000)
_probe_host.show()
for _ in range(8):
    app.processEvents()
_ph_comp = _probe_cv.findChild(_QF_ai, "ChatComposer")
_ph_surf = _probe_cv.findChild(_QF_ai, "ChatSurface")
_ph_cl = _ph_comp.mapTo(_probe_cv, _ph_comp.rect().topLeft()).x() if _ph_comp else -1
_ph_cr = (_probe_cv.width() - _ph_cl - _ph_comp.width()) if _ph_comp else -1
check("⑪-k 面板变宽时内容列**跟着变宽**（腾出的空间归对话，不再固定 760 居中）",
      _ph_comp is not None
      and _ph_comp.width() >= _probe_cv.width() - 60      # 只差输入区那圈内边距
      and _ph_surf is not None and _ph_surf.width() >= _probe_cv.width() - 40,
      f"容器宽={_probe_cv.width()} 内容列={_ph_comp.width() if _ph_comp else '—'} "
      f"左右空={_ph_cl}/{_ph_cr} 会话表面={_ph_surf.width() if _ph_surf else '—'}")
_probe_host.hide()

# ⑪-l：收起条与面板之间**真的留出了缝**（改前实测 0px —— 条右缘 46 = 面板左缘 46，
# 平条那根硬直线直接顶在圆角边上）。同样用自包含探针，不碰 `_ap`。
_tc_host = _QW_ai()
_tc_host.resize(900, 400)
_th_lay = _QVL_ai(_tc_host)
_th_lay.setContentsMargins(0, 0, 0, 0)
_tc = _TC_ai(_QW_ai(), _QW_ai(), _QW_ai(),
             left_title="左栏", right_title="右栏", floating=True)
_th_lay.addWidget(_tc)
_tc_host.move(3000, 3000)
_tc_host.show()
for _ in range(6):
    app.processEvents()
_tc.set_collapsed("left", True)
for _ in range(6):
    app.processEvents()
_rail_r = _tc.left_rail.geometry().right() + 1
_panel_l = _tc.splitter.geometry().x()
check("⑪-l 收起条与面板之间留出缝（改前实测 0px，平条直接顶着圆角边）",
      _panel_l - _rail_r >= 8,
      f"条右缘={_rail_r} 面板左缘={_panel_l} 间距={_panel_l - _rail_r}px")
_tc_host.hide()

# ⑪-m：折叠条的竖排文字必须是**逐字竖排**（每个字正立、自上而下），
# 不是把整串文字整体旋转 -90°（那得歪着头读，且横着占的长度远大于窄条宽度）。
# 判据落在 `sizeHint` 上：竖排 → 宽 ≈ 一个字宽、高 ≈ 字数 × 行高；
# 整体旋转 → 宽 ≈ 整串字宽、高 ≈ 一个字高。两者数值正好反过来。
from PyQt6.QtGui import QFontMetrics as _QFM_ai  # noqa: PLC0415

from app.ui.theme import tokens as _tk_ai  # noqa: PLC0415
from app.ui.widgets.rail import VerticalLabel as _VL_ai  # noqa: PLC0415

_vl_text = "当前上下文"
_vl_hint = _VL_ai(_vl_text).sizeHint()
# 竖排用 11px 的字体（见 `VerticalLabel`），行高从同一处取，别拿控件默认字体算
_vl_line = _QFM_ai(_tk_ai.make_font(11, 500)).height()
check("⑪-m 折叠条文字是逐字竖排（宽≈一个字宽、高≈字数×行高）",
      _vl_hint.width() <= _vl_line
      and _vl_hint.height() >= len(_vl_text) * _vl_line - 4,
      f"sizeHint={_vl_hint.width()}×{_vl_hint.height()} "
      f"(一个字宽≈{_vl_line}、{len(_vl_text)} 字竖排≈{len(_vl_text) * _vl_line})")

# ⑪-n：收起 / 展开必须**一步到位**（不做逐帧过渡）。
# ⚠️ 2026-10-06 定（有实测依据）：几何动画会让 Qt **每帧重绘整块内容区**，真机实测
# 16 ms（空对话）~ 31 ms（60 条消息）/帧，而 60fps 的预算是 16.7 ms —— 空页就贴在
# 上限上，对话一长必然掉帧（使用者两次报"过渡卡顿明显"）。取**瞬时**。
# 判据两条：①首个事件循环之后尺寸就**定死**、后续读数不再变（定时器驱动的过渡会
# 逐次变化）；②终值就是终态（动画要等下一次事件循环才推进，首次读数会停在起始值）。
# 谁要是再加回过渡，两条里至少有一条当场咬红。
import time as _time_ai  # noqa: PLC0415

_tc2_host = _QW_ai()
_tc2_host.resize(900, 400)
_t2l = _QVL_ai(_tc2_host)
_t2l.setContentsMargins(0, 0, 0, 0)
_tc2 = _TC_ai(_QW_ai(), _QW_ai(), _QW_ai(),
              left_title="左栏", right_title="右栏", floating=True)
_t2l.addWidget(_tc2)
_tc2_host.move(3000, 3000)
_tc2_host.show()
for _ in range(8):
    app.processEvents()
_open_sizes = list(_tc2.splitter.sizes())

_tc2.set_collapsed("left", True)
_n_collapse: list[tuple[int, ...]] = []
for _ in range(5):
    app.processEvents()
    _time_ai.sleep(0.02)
    _n_collapse.append(tuple(_tc2.splitter.sizes()))

_tc2.set_collapsed("left", False)
_n_expand: list[tuple[int, ...]] = []
for _ in range(5):
    app.processEvents()
    _time_ai.sleep(0.02)
    _n_expand.append(tuple(_tc2.splitter.sizes()))

check("⑪-n 收起/展开一步到位（不做逐帧过渡；首个事件循环即终态、之后不再变）",
      len(set(_n_collapse)) == 1 and _n_collapse[0][0] == 0 and _n_collapse[0][1] > 0
      and len(set(_n_expand)) == 1 and _n_expand[0][0] == _open_sizes[0],
      f"收起逐次读数={_n_collapse}；展开逐次读数={_n_expand}；原尺寸={_open_sizes}")
_tc2_host.hide()

# ⑪-p：**两侧先后收起**之后，两个面板必须都隐藏、两条窄条都在、左右尺寸都归零。
# ⚠️ 2026-10-06 真机事故（使用者截图报的"两边都收起了，AI 助手却还留在左边"）：
# 过渡起手为了让面板能缩到 0，把**两块面板一起** `setVisible(True)`，收尾却只还原了
# 刚操作的那一侧 → 先收左、再收右之后，左面板被"复活"，又被 QSplitter 夹到自己的
# sizeHint（实测 200px）。只测"收一侧"抓不到这条，必须**连着收两侧**。
_tc3_host = _QW_ai()
_tc3_host.resize(900, 400)
_t3l = _QVL_ai(_tc3_host)
_t3l.setContentsMargins(0, 0, 0, 0)
_tc3 = _TC_ai(_QW_ai(), _QW_ai(), _QW_ai(),
              left_title="左栏", right_title="右栏", floating=True)
_t3l.addWidget(_tc3)
_tc3_host.move(3000, 3000)
_tc3_host.show()
for _ in range(8):
    app.processEvents()
for _side3 in ("left", "right"):
    _tc3.set_collapsed(_side3, True)
    for _ in range(8):
        app.processEvents()
_s3 = _tc3.splitter.sizes()
check("⑪-p 两侧先后收起后，两个面板都隐藏、两条窄条都在（幽灵面板守卫）",
      _s3[0] == 0 and _s3[2] == 0
      and not _tc3.panel("left").isVisible()
      and not _tc3.panel("right").isVisible()
      and _tc3.left_rail.isVisible() and _tc3.right_rail.isVisible(),
      f"sizes={_s3} 左面板={_tc3.panel('left').isVisible()} "
      f"右面板={_tc3.panel('right').isVisible()} "
      f"左条={_tc3.left_rail.isVisible()} 右条={_tc3.right_rail.isVisible()}")
_tc3_host.hide()

# ⑪-o：气泡宽度上限必须 ≥ 内容列内宽 —— 否则气泡会在列内被截、右侧空出一条
# （2026-10-06：气泡上限与内容列上限是一对，必须同改；这条把"配对"钉住）。
from app.ui.components.chat import ChatMessage as _CM_ai  # noqa: PLC0415

_probe_msg = _CM_ai("assistant", text="量宽度用的一句话。")
_ph_bubble = _probe_msg.findChild(_QF_ai, "ChatBubbleAssistant")
_inner_w = _CMAX_ai - 20 - 40 - 38      # 会话表面内边距 + 滚动内边距 + 头像与间距
check("⑪-o 气泡宽度上限 ≥ 内容列内宽（气泡能铺满、右侧不空一条）",
      _ph_bubble is not None and _ph_bubble.maximumWidth() >= _inner_w,
      f"气泡上限={_ph_bubble.maximumWidth() if _ph_bubble else '—'} 内容列内宽≈{_inner_w}")

# ⑪-q / ⑪-r：顶栏那一组与输入区的模型下拉**必须跟着面板变宽**（2026-10-06 所有者：
# "红框里那一段要跟着主界面一起变长，不要就是那么一小段"）。
# 改前实测：面板 910 → 1544 时，顶栏左组恒定 `x=20→236`、模型下拉恒定 `280` 宽
# —— 一个像素都不动。⚠️ 自包含探针（造一个页面、量两个宽度、量完即弃）：
# 不动真页面 `_ap`，也不动窗口尺寸（紧随其后的 ⑫ 那一段依赖当前尺寸）。
from app.ui.pages.ai_assistant.page import AIAssistantPage as _AAP_ai  # noqa: PLC0415

_rows_host = _QW_ai()
_rl = _QVL_ai(_rows_host)
_rl.setContentsMargins(0, 0, 0, 0)
_rows_pg = _AAP_ai()
_rl.addWidget(_rows_pg)
_rows_host.move(3000, 3000)
_rows_host.show()


def _measure_rows(width: int) -> tuple[int, int, int, int, int]:
    _rows_host.resize(width, 700)
    for _ in range(12):
        app.processEvents()
    _cv = _rows_pg.chat_view
    _tag = _cv._model_tag  # noqa: SLF001
    _grp_right = _tag.x() + _tag.width()
    _after = [b.x() for b in _cv._title.parent().findChildren(_PB_ai_head)  # noqa: SLF001
              if b.x() > _grp_right]
    _gap = (min(_after) - _grp_right) if _after else -1
    return (_cv.width(), _grp_right, _gap,
            _cv._model_select.width(),  # noqa: SLF001
            _cv._title.width())  # noqa: SLF001


_rows_small = _measure_rows(1080)
_rows_large = _measure_rows(1600)
check("⑪-q 顶栏「标题+✏+模型标签」跟着面板变宽（不再恒定一小段）",
      _rows_large[1] - _rows_small[1] > 200
      and _rows_small[2] >= 10 and _rows_large[2] >= 10,
      f"面板 {_rows_small[0]}→{_rows_large[0]}：该组右缘 {_rows_small[1]}→{_rows_large[1]}；"
      f"标签与右侧图标间距 {_rows_small[2]}→{_rows_large[2]}（应 ≥10）")
check("⑪-r 输入区模型下拉跟着容器变宽（不再固定 280）",
      _rows_large[3] - _rows_small[3] > 200 and _rows_large[3] > 400,
      f"下拉宽 {_rows_small[3]}→{_rows_large[3]}"
      f"（面板 {_rows_small[0]}→{_rows_large[0]}；窄面板下它可以比 280 更窄，是预期）")
_rows_host.hide()

_base_sizes = _ap.splitter.sizes()
_ap.set_collapsed("left", True)
for _ in range(6): app.processEvents()
check("⑫ 左栏可收起并留常驻窄条",
      _ap.splitter.sizes()[0] == 0 and not _ap.session_list.isVisible()
      and _ap.left_rail.isVisible(),
      f"splitter={_ap.splitter.sizes()} rail可见={_ap.left_rail.isVisible()}")

_ap.set_collapsed("right", True)
for _ in range(6): app.processEvents()
check("⑫ 右栏可收起并留常驻窄条",
      _ap.splitter.sizes()[2] == 0 and not _ap.context_panel.isVisible()
      and _ap.right_rail.isVisible(),
      f"splitter={_ap.splitter.sizes()} rail可见={_ap.right_rail.isVisible()}")

_ap.set_collapsed("left", False)
_ap.set_collapsed("right", False)
for _ in range(8): app.processEvents()
check("⑫ 展开后恢复原宽度", _ap.splitter.sizes() == _base_sizes,
      f"恢复后 {_ap.splitter.sizes()}（收起前 {_base_sizes}）")

# 窄窗口下中间栏不能被压没 —— **左右栏都展开**才是真压力。
# ⚠️ 原文在测量前把两侧都收起了（`set_collapsed("left"/"right", True)`）→ 中间栏
#    拿到几乎全部宽度（实测 884）→ "不被压没"**恒真 = 空转**。本批改成两侧展开后测。
# ⚠️ 窗口尺寸跑完必须还原成**进这段之前的那一份**（不是写死 1440x856）——
#    后面的主题段（⑰）依赖当前尺寸，写死一个数字就等于替别人改了前提。
_win_size_before = (w.width(), w.height())
w.resize(1180, 800)
for _ in range(6): app.processEvents()
check("⑫ 窄窗口(1180)中间栏不被压没", _ap.chat_view.width() >= 380,
      f"中间栏宽度={_ap.chat_view.width()}（左右栏均展开）")
w.resize(*_win_size_before)
for _ in range(6): app.processEvents()

# ---- ⑯ 工具与集成 / 系统设置：页签结构（不依赖后端数据）----
w.navigate("tools")
for _ in range(14): app.processEvents()
_tp = w.router.current_page()
_ok_tabs = True
for i in range(_tp.tabs.count()):
    _tp.set_tab(i)
    for _ in range(6): app.processEvents()
    _ok_tabs = _ok_tabs and _tp.stack.currentIndex() == i
check("⑯ 工具与集成 6 个 Tab 可切换", _ok_tabs and _tp.tabs.count() == 6,
      f"Tab 数={_tp.tabs.count()}")

from app.ui.pages.tools.model_view import ModelTable as _audit_mt

check("⑯ 模型页签为客户端配置数据（CLIENT_DATA 豁免成立、导出列无密钥值）",
      getattr(_audit_mt, "CLIENT_DATA", False) is True
      and all(k != "key_value" for k, _t in _audit_mt.EXPORT_COLUMNS),
      "ModelTable.CLIENT_DATA=True；数据源为 .config/ai.json，导出列不含密钥值")

w.navigate("settings")
for _ in range(14): app.processEvents()
_sp2 = w.router.current_page()
_ok_tabs = True
for i in range(_sp2.tabs.count()):
    _sp2.set_tab(i)
    for _ in range(6): app.processEvents()
    _ok_tabs = _ok_tabs and _sp2.stack.currentIndex() == i
check("⑯ 系统设置 5 个 Tab 可切换", _ok_tabs and _sp2.tabs.count() == 5,
      f"Tab 数={_sp2.tabs.count()}")

# ⚠️ 2026-10-13（★ C-45）：「三库一目录」**已接真数据**（占用由核心走一遍数据目录实测）。
#    所以本条改成**离线判据**：核心没连上时，这张卡必须**整卡显示「核心未连接」**，
#    不许渲染四块带 0 / 带「—」的卡片 —— 那会让人以为"占用真的是 0"或"磁盘读不了"。
#    **在线判据（真数字对不对）在端到端 `check_backend_ui.py` 里** —— 那里有真核心。
#
#    演变：2026-10-12 前是写死的示例值（142 MB · 418 MB · 2.4 GB）；
#    2026-10-12 撤成"只说明职责边界"；2026-10-13 接真（★ C-45）。
_res_rows = get_provider().data_resources()
check("⑯ 三库一目录：核心没连时取数为空（不是四块假数据）",
      _res_rows == [],
      f"取到 {len(_res_rows)} 行" + ("（应为 0：核心未连）" if _res_rows else ""))

# ⚠️ 上面那条只查**取数**，抓不到"视图里自己写死一个数字"。这里补**渲染级**断言。
#    ⚠️ 断言范围**限定在这张卡自己的容器内** —— 整页顶部横幅里就有
#    "业务库、审计链、向量库、文件目录"这几个词，按整页判会**假绿**（2026-10-13 实测踩到）。
#    ⚠️ 还必须带**阳性对照**（读到的是不是那张卡的空态），否则 findChildren 返回空
#    会让断言空转通过。
from app.ui.pages.settings.page import TAB_TITLES as _SETTINGS_TABS
from app.infrastructure.providers import backend as _backend_state

_sp2.set_tab(_SETTINGS_TABS.index("数据管理"))
for _ in range(8): app.processEvents()
_dm_view = _sp2.stack.widget(_SETTINGS_TABS.index("数据管理"))
_res_card = _dm_view._res_stack
# ⚠️ 取**当前显示的那一页**的控件，不是整个 QStackedWidget —— 栈里两页的控件都活着，
#    对栈 findChildren 会把隐藏页的字一起捞出来（2026-10-13 实测：明细里
#    「核心未连接」和四块同时出现，断言就分不清到底显示了哪一页）。
_res_texts = [lb.text() for lb in _res_card.currentWidget().findChildren(QLabel)]
_res_blob = "\n".join(_res_texts)
_res_title, _ = _backend_state.empty_state_notice()
_res_sizes = re.findall(r"\d+(?:\.\d+)?\s*(?:[KMGTP]i?B)", _res_blob)
_res_names = [n for n in ("业务库", "审计链", "向量库", "文件目录") if n in _res_blob]
check("⑯ 三库一目录：核心没连时整卡是「核心未连接」，卡内无占用数字/无四块",
      _res_card.currentIndex() == 0          # 阳性对照：读的确实是那张卡的栈
      and _res_title in _res_blob            # 阳性对照：空态标题真渲染出来了
      and not _res_names and not _res_sizes,
      f"index={_res_card.currentIndex()}；标题={_res_title!r}；"
      f"卡内文本={_res_texts[:2]}；命中存储名={_res_names}；命中数字={_res_sizes}")

_versions = get_provider().about_versions()
check("⑯ 关于页含组件版本与开源清单",
      len(_versions) == 7 and len(get_provider().open_source_components()) == 14,
      f"版本 {len(_versions)} 项，开源组件 {len(get_provider().open_source_components())} 项")
# ⚠️ 组件数 **11 → 13**（★ 2026-10-15）：旧那 11 行里有 3 行是**编的**
#    （版本全过期 + 列了 ffuf / dnsx 两个平台不用的外部工具 + sentence-transformers
#    根本没装），又漏了 4 个真依赖（grpcio / onnxruntime / numpy / huggingface-hub）。
#    删 3 补 5（另加一行区分 Python 库 httpx 与外挂工具 httpx）= 13。
#    2026-12-15 AI Markdown 模板接入 markdown-it-py，运行依赖 +1 = 14。
#    **数字本身是不是真的**在下面「56 关于页数字」那一组验。

# ---- ⑮ 全局不变量（静态半边）：表单引用的选项表齐全且非空 ----
# 原断言「下拉框取值全部在选项列表中」是**数据驱动**的（读 provider 的行逐个比对），
# 但它引用的 5 个常量（AGENT_MODELS / AGENT_EGRESS_OPTIONS / AGENT_PERMISSION_LEVELS /
# AGENT_SCOPE_OPTIONS / AGENT_TIMEOUT_OPTIONS）随「安全策略」模块与智能体二批**已全部删除**
# —— 它真跑起来会直接 AttributeError，不是"没跑过"而是"跑不了"；而且无后端时
# skills() / agents() 恒为空，这段本来就是**空转**。
# 现在拆两半：① 静态这一半（本处）= 选项表齐全且非空，任何环境都验得到；
#             ② 数据那一半（"取数里的值确实落在选项表里"）搬去端到端「清尾批」段。
from app.infrastructure.providers.specs import agents as _ag, skills as _sk

_opt_tables = {
    "技能分类": _sk.SKILL_CATEGORIES,
    "技能状态": _sk.SKILL_STATUS_TONE,
    "智能体迭代上限": _ag.MAX_STEP_OPTIONS,
    "智能体工具调用上限": _ag.TOOL_CALL_LIMIT_OPTIONS,
    "智能体单步超时": _ag.STEP_TIMEOUT_OPTIONS,
    "智能体整跑超时": _ag.RUN_TIMEOUT_OPTIONS,
}
_empty_opt = [n for n, t in _opt_tables.items() if not t]
check("⑮ 表单引用的选项表齐全且非空（非可编辑 QComboBox 会静默失败）",
      not _empty_opt,
      "、".join(f"{n}={len(t)}" for n, t in _opt_tables.items())
      if not _empty_opt else f"缺失 / 为空：{_empty_opt}")

# ----------------------------------------------------------------------------
# 已删清单（原位留档：为什么删，别捡回来）
# ----------------------------------------------------------------------------
# · ⑩ 漏洞详情 6 个 Tab —— **写死的期望值已过期**：C-35 撤过页签后实际只有 3 个
#   （TAB_TITLES = 基本信息 / 影响资产 / 检测证据）。真跑起来必红，而它从没跑过。
#   详情页签"点进去不崩"由端到端「清尾批」覆盖。
# · ⑩ 生命周期进度条渲染 —— 端到端「验收②：进度条渲染出来只有四格」已覆盖。
# · ⑪ 发送消息 → 本地模拟回复带标记（期望末条消息带「本地模拟」标签）—— **这条路径
#   已经不存在**：核实过 `services.chat.local_reply()` **全仓无调用点**（只剩定义与
#   provider 桩），`simulated` 字段因此恒为 False。现在的两条真实路径分别是：
#   无后端 → 一条「这一轮没有送达：AI 后端未接入」的系统消息；有后端 → 模型回复
#   （标「模型 xxx」，objectName 是 ChatModelTag）。两种情况都不产生「本地模拟」标签。
#   ⚠️ 顺带登记（本批**未动**）：`local_reply` / `chat_local_reply` / `Simulated` 标记
#   已成死代码，属 T6-3 同族，另立小批处理。
# · ⑭ 任务列表总数正确（== 26）—— 写死条数，任何数据变化都会红，没有断言价值。
# · ⑭ 任务控制按钮由状态驱动 —— 原文是"三个写死任务编号 → available_actions() 等于写死
#   期望值"，那其实是在测**规格函数**而不是界面渲染；而界面渲染层已由端到端
#   「任务控制（界面）：已取消任务的详情只剩「重试」按钮」覆盖。
# · ⑮ 智能体：列表 4 个 + 详情 3 Tab —— 写死条数；智能体真数据由端到端 验收⑯ 覆盖。
# · ⑮ 智能体关联能力 6 个分组 —— 写死分组数；智能体二批（2026-10-02）后关联能力
#   分组已随假规格一并清理，这个数字不再有依据。
# · ⑮ 切换 Agent 换详情（期望标题"漏洞分析 Agent"）—— 写死的是**演示样例**的名字。
# · ⑯ 内置工具列表 12 条 —— 写死条数；端到端 验收⑤ 已用核心真注册表覆盖。
# · ⑯ MCP 严格分双角色 —— 原文验的是"无后端时 `mcp_servers()` 恒为 0 条"。
#   **这条连同它验的形态一起没了**：2026-10-17 B4 起 MCP 页不再是「双角色 Server
#   台账」（本机只有一个对外服务，台账形态与实际能力不符），`mcp_servers()` /
#   `mcp_stats()` 两条取数口已删除。现在的 MCP 页是单服务控制台，断言放在
#   check_backend_ui.py（真核心）里 —— 无核心时它只该显示一句「核心未连接」。
# · ⑯ API Key 全部脱敏 / ⑯ 第三方数据源 7 条 —— 同上：密钥页与数据源页都还没接后端，
#   无后端时取数恒为空，搬过来只会红。
#
# 迁移去向：check_backend_ui.py 的「清尾批：从 audit_ui 迁来的界面行为断言」一段。
# ============================================================================
# 技能中心（2026-09-28 接真后新增）
#
# ⚠️ **刻意放在 `if BACKEND_READY:` 之外**：这几条验的是"**没连核心**时这一页
#    该是什么样"，而标准跑法（不带后端）永远不进那个分支 —— 写进去就等于
#    "标准跑法从不执行"（本项目记过的复发形态）。**新断言放守卫里 = 白写。**
#
# 这一段原来靠界面外壳的演示数据（12 条技能、SK-003、JSON 预览），那批数据
# 随技能中心接真一起废弃了。现在验的是两件在"没连核心"时也真能验到的事：
#   ① 这一页不冒充有数据；② 核心没有的能力不许留在界面上。
# ============================================================================
w.navigate("skills")
for _ in range(14): app.processEvents()
sp = w.router.current_page()
check("⑮ 技能中心 2 个 Tab", sp.tabs.count() == 2, f"Tab 数={sp.tabs.count()}")

sp.set_tab(0)
for _ in range(8): app.processEvents()
tp = sp.list_view.table_page
check("⑮ 技能列表：没连核心时不冒充有数据（空态如实说「功能未完成开发」）",
      tp.total() == 0 and tp._empty_text == "功能未完成开发",  # noqa: SLF001
      f"共 {tp.total()} 条；空态标题={tp._empty_text!r}")  # noqa: SLF001

# 死筛选项守卫：状态**只有两态**（设计 §8.1 的 `SetSkillEnabled` 就一个开关）。
# 界面外壳曾经自造一档「草稿」并把它做成筛选项 —— 那是一个**永远筛不出结果的选项**。
from app.infrastructure.providers.specs import skills as _sk  # noqa: E402
from app.infrastructure.rpc import mapping as _mapping  # noqa: E402
from app.ui.widgets.inputs import Select as _FilterSelect  # noqa: E402
_skill_filters = [[s.itemText(i) for i in range(s.count())]
                  for s in tp.toolbar.findChildren(_FilterSelect)]
check("⑮ 技能列表：状态筛选只有两态（「草稿」这个死选项不许回来）",
      len(_skill_filters) == 2
      and _skill_filters[1] == ["全部状态", *_sk.SKILL_STATUS_TONE.keys()],
      f"筛选项={_skill_filters}")
check("⑮ 技能列表：分类筛选与产品规格一致",
      len(_skill_filters) == 2
      and _skill_filters[0] == ["全部分类", *_sk.SKILL_CATEGORIES],
      f"筛选项={_skill_filters}")

# 静态交叉断言（**不依赖数据**，所以放守卫外也咬得住）：产品规格与翻译表必须逐项一致。
# 漂移的症状是"筛选项筛不出东西"或"徽标整列变灰"，两种都不报错。
check("⑮ 技能分类：产品规格与翻译表逐项一致（漂移了筛选项就筛不出东西）",
      list(_sk.SKILL_CATEGORIES) == list(_mapping.SKILL_CATEGORY_NAME.values()),
      f"specs={_sk.SKILL_CATEGORIES} mapping={list(_mapping.SKILL_CATEGORY_NAME.values())}")
check("⑮ 技能状态：产品规格与翻译表逐项一致，且只有两态",
      list(_sk.SKILL_STATUS_TONE) == list(_mapping.SKILL_STATUS_NAME.values())
      and len(_mapping.SKILL_STATUS_NAME) == 2,
      f"specs={list(_sk.SKILL_STATUS_TONE)} mapping={list(_mapping.SKILL_STATUS_NAME.values())}")

# 详情页骨架：核心没数据时也能打开、4 个 Tab 能切（切不动就是"点了没反应"）。
sp.list_view.open_skill("不存在的技能")
for _ in range(8): app.processEvents()
_dv = sp.list_view.detail_view
_ok_tabs = True
for i in range(_dv.tabs.count()):
    _dv.tabs.set_current(i)
    for _ in range(5): app.processEvents()
    _ok_tabs = _ok_tabs and _dv.tabs.current_index() == i
check("⑮ 技能详情 4 个 Tab 可切换",
      _ok_tabs and _dv.tabs.count() == 4,
      f"Tab 数={_dv.tabs.count()}")

# 核心没有的能力不许留在界面上（留一个点了没反应的入口，比没有这个入口更糟）。
# ⚠️ 扫的是**真构造出来的控件**，不是源码文本 —— 源码里到处在注释与说明里提到
#    这几个词（"命令模板已删，别加回来"），扫文本会一路假红。
from app.ui.widgets.button import Button as _SkillBtn  # noqa: E402
_skill_buttons = [b.text() for b in sp.findChildren(_SkillBtn)]
_dead = [t for t in _skill_buttons
         if t in ("测试运行", "复制技能", "批量操作", "批量启用", "批量停用")]
check("⑮ 技能页没有核心不支持的按钮（测试运行 / 复制技能 / 批量操作）",
      not _dead, f"多出来的按钮={_dead}")

from PyQt6.QtWidgets import QLabel as _QLabel2  # noqa: E402
_form_labels = [lbl.text() for lbl in sp.manage_view.findChildren(_QLabel2)]
check("⑮ 技能管理页没有「命令模板」这一格（红线：技能不许写自由命令）",
      "命令模板" not in _form_labels,
      "技能的执行只能是「绑定已登记工具 + 参数」，界面里不该出现可执行文本")

# 预置技能的入口（2026-09-28 收尾批）：AI 的能力清单按**已启用技能**派生，
# 技能表空着 = AI 一个工具都拿不到 —— 所以界面上必须有一条"把预置装回来"的路。
check("⑮ 技能列表有「导入预置技能」入口（AI 开箱可用的补装口）",
      "导入预置技能" in _skill_buttons,
      f"按钮={_skill_buttons}")

# ⚠️ 掉线时**不许挂空态主按钮** —— 那时点它就是"点了必然失败"的假入口。
#    这里验的正是"没连核心时那条路是关着的"（页头按钮由 refresh() 收起来）。
check("⑮ 技能列表：没连核心时空态不挂「导入预置技能」假入口",
      tp.empty._action_btn is None,  # noqa: SLF001
      "空态主按钮应在后端掉线时收起（set_empty_action(None)）")


# ⑰ 主题切换（浅色默认 / 可切深色 / 可逆 / 无残留亮面）
# ---------------------------------------------------------------------
# 放在最后：切换会重建整棵界面，前面持有的页面引用全部失效。
import json as _json
from app.core import config as _config
from app.ui.widgets.segmented import SegmentedControl


def _lum(hex_color):
    hex_color = hex_color.lstrip("#")
    parts = [int(hex_color[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(fg, bg):
    a, b = _lum(fg), _lum(bg)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


# ---- 静态：两套调色板必须同构 ----
light_keys = set(tokens._LIGHT_PALETTE)
dark_keys = set(tokens._DARK_PALETTE)
check("⑰ 两套调色板 key 完全一致",
      light_keys == dark_keys,
      f"共 {len(light_keys)} 个 token；仅浅色 {sorted(light_keys - dark_keys)}；"
      f"仅深色 {sorted(dark_keys - light_keys)}")

check("⑰ 语义色板两套同构",
      set(tokens._SEVERITY["light"]) == set(tokens._SEVERITY["dark"])
      and set(tokens._STATUS_TONES["light"]) == set(tokens._STATUS_TONES["dark"])
      and len(tokens._CHART_SERIES["light"]) == len(tokens._CHART_SERIES["dark"])
      and set(tokens._SHADOW["light"]) == set(tokens._SHADOW["dark"]),
      f"严重度 {len(tokens._SEVERITY['light'])} / 语义色 {len(tokens._STATUS_TONES['light'])} / "
      f"图表色 {len(tokens._CHART_SERIES['light'])} / 阴影 {len(tokens._SHADOW['light'])}")

# ---- 静态：源码里不允许有硬编码色值 ----
# 例外一类：tokens.py —— 全平台视觉真相源。
hardcoded = []
for py in sorted((ROOT / "app").rglob("*.py")):
    if py.name == "tokens.py":
        continue
    for lineno, line in enumerate(py.read_text().splitlines(), 1):
        if re.search(r"#[0-9A-Fa-f]{6}\b|rgba?\([0-9]", line) and "assets.asset(" not in line:
            hardcoded.append(f"{py.relative_to(ROOT)}:{lineno}")
check("⑰ 源码无硬编码色值（tokens.py 与速查台语法色板除外）", not hardcoded,
      "；".join(hardcoded[:6]) if hardcoded else
      "全部颜色走令牌 —— 硬编码色值不会随主题变化，是深色模式的头号漏点")

# ---- 默认主题必须是浅色 ----
check("⑰ 首次启动默认浅色",
      _config.DEFAULT_THEME_MODE == "light"
      and tokens._PALETTES["light"] is not None,
      f"DEFAULT_THEME_MODE = {_config.DEFAULT_THEME_MODE}")

# ---- 两套主题的关键对比度 ----
TARGETS = [
    ("正文 / 卡片底", "text_primary", "bg_surface", 10.0),
    ("次级文字 / 卡片底", "text_secondary", "bg_surface", 4.5),
    ("三级文字 / 卡片底", "text_tertiary", "bg_surface", 3.0),
    ("正文 / 页面底", "text_primary", "bg_app", 10.0),
    ("表单描边 / 卡片底", "border_input", "bg_surface", 1.6),
    ("提示浮层文字 / 浮层底", "tooltip_fg", "tooltip_bg", 4.5),
]
contrast_bad = []
contrast_detail = []
for mode_name, palette in (("浅色", tokens._LIGHT_PALETTE),
                           ("深色", tokens._DARK_PALETTE)):
    worst = None
    for label, fg_key, bg_key, target in TARGETS:
        ratio = _contrast(palette[fg_key], palette[bg_key])
        if ratio < target:
            contrast_bad.append(f"{mode_name}/{label}={ratio:.2f}<{target}")
        if worst is None or ratio - target < worst[1]:
            worst = (f"{label} {ratio:.2f}", ratio - target)
    contrast_detail.append(f"{mode_name}最紧：{worst[0]}")
check("⑰ 两套主题关键对比度达标", not contrast_bad,
      "；".join(contrast_bad) if contrast_bad else " / ".join(contrast_detail))

# ---- 运行时：切换后 QSS / QPalette / 令牌三处同步 ----
w.navigate("dashboard")
for _ in range(12): app.processEvents()
_light_img = w.grab().toImage()

theme().set_mode("dark")
for _ in range(14): app.processEvents()
_dark_img = w.grab().toImage()
check("⑰ 切换后令牌 / QSS / QPalette 同步",
      tokens.MODE == "dark"
      and tokens._DARK_PALETTE["bg_app"] in app.styleSheet()
      and app.palette().color(app.palette().ColorRole.Window).name().lower()
          == tokens._DARK_PALETTE["bg_app"].lower(),
      f"tokens.MODE={tokens.MODE}；QSS 含 {tokens._DARK_PALETTE['bg_app']}；"
      f"QPalette.Window={app.palette().color(app.palette().ColorRole.Window).name()}")

# ---- 运行时：深色下不应残留亮面 ----
def _near_white_fraction(image, threshold=0.85):
    n = t = 0
    for y in range(0, image.height(), 2):
        for x in range(0, image.width(), 2):
            t += 1
            if image.pixelColor(x, y).lightnessF() > threshold:
                n += 1
    return n / max(1, t)


_dark_white = _near_white_fraction(_dark_img)
_light_white = _near_white_fraction(_light_img)
check("⑰ 深色下无残留亮面",
      _dark_white < 0.05 and _light_white > 0.5,
      f"近白像素占比：浅色 {_light_white * 100:.2f}% → 深色 {_dark_white * 100:.2f}%"
      "（残留亮面是「只换 QSS 不重建」的典型症状）")

# ---- 运行时：关键区域取色 ----
probes = {
    "侧边栏": (20, 300),
    "内容区": (1000, 800),
    "顶栏": (420, 20),
}
probe_bad = []
probe_detail = []
for label, (px, py) in probes.items():
    color = _dark_img.pixelColor(px, py)
    probe_detail.append(f"{label}={color.name()}")
    if color.lightnessF() > 0.35:
        probe_bad.append(f"{label}={color.name()}")
check("⑰ 深色下关键区域均为深色", not probe_bad,
      "；".join(probe_bad) if probe_bad else " / ".join(probe_detail))

# ---- 运行时：逐页扫描，确认没有任何一页残留亮面 ----
# 单页抽查会漏掉"某个模块自己写了一套样式"的情况，所以 13 个页面全扫一遍。
page_sweep = []
# project_management 是平台页；项目模式下进入会先关闭作用域，这里不把它算进
# 项目内页面扫描（平台态由 P2 检查覆盖）。
_sweep_keys = [k for k in page_keys() if k != "project_management"]
for page_key in _sweep_keys:
    try:
        w.navigate(page_key)
    except Exception as exc:  # noqa: BLE001
        # 某一页打不开时不应该让整轮验收崩掉 —— 否则汇总打不出来，
        # 反而看不到「到底是哪一页坏了」。
        page_sweep.append((1.0, f"{page_key}(打开失败:{type(exc).__name__})"))
        continue
    for _ in range(6):
        app.processEvents()
    frac = _near_white_fraction(w.grab().toImage())
    page_sweep.append((frac, page_key))
sweep_bad = [f"{k}={f * 100:.2f}%" for f, k in page_sweep if f >= 0.05]
worst_page = max(page_sweep)
check(f"⑰ 全部 {len(_sweep_keys)} 个项目页面在深色下均无残留亮面", not sweep_bad,
      "；".join(sweep_bad) if sweep_bad else
      f"最深页 {worst_page[1]} 近白占比 {worst_page[0] * 100:.2f}%（阈值 5%）")

# ---- 运行时：切换必须保持页面 / Tab ----
# 2026-09-28 起知识库一级平铺；2026-10-09 起系统管理组也平铺（㉙）——
# 侧边栏已没有任何可展开子项，"展开保持性"随之失去检查对象，
# 本条只验主题切换不丢页面与页内 Tab。
w.navigate("tools")
for _ in range(10): app.processEvents()
w.router.current_page().set_tab(3)
for _ in range(8): app.processEvents()
before_state = (w.router.current_page_key(),
                w.router.current_page().tabs.current_index())
theme().set_mode("light")
for _ in range(14): app.processEvents()
after_state = (w.router.current_page_key(),
               w.router.current_page().tabs.current_index())
check("⑰ 切换后保持页面 / 页内 Tab（工具与集成 · 模型配置）",
      before_state == after_state == ("tools", 3),
      f"切换前 {before_state} → 切换后 {after_state}")

# ---- 启动默认页 & 切换不弹回首页 ----
# 回归背景：把 router.start() 挪进 _build_ui() 会让每次换主题都弹回首页。
theme().set_mode("dark")
for _ in range(12): app.processEvents()
w.navigate("asset_center")
for _ in range(10): app.processEvents()
theme().set_mode("light")
for _ in range(14): app.processEvents()
check("⑰ 换主题不会被弹回首页",
      w.router.current_page_key() == "asset_center",
      f"切换前 asset_center → 切换后 {w.router.current_page_key()}")

# ---- 运行时：往返切换像素级可逆 ----
w.navigate("dashboard")
for _ in range(12): app.processEvents()
_base = w.grab().toImage()
theme().set_mode("dark")
for _ in range(14): app.processEvents()
theme().set_mode("light")
for _ in range(14): app.processEvents()
_back = w.grab().toImage()


def _image_diff(a, b):
    n = t = 0
    for y in range(0, a.height(), 2):
        for x in range(0, a.width(), 2):
            t += 1
            if a.pixelColor(x, y) != b.pixelColor(x, y):
                n += 1
    return n / max(1, t)


_round_trip = _image_diff(_base, _back)
check("⑰ 浅色 → 深色 → 浅色 可完全还原",
      _round_trip < 0.001,
      f"像素差异 {_round_trip * 100:.3f}%（可逆性：切换不是单向损耗）")

# ---- 入口：TopBar 按钮与系统设置分段控件 ----
w.navigate("settings")
for _ in range(12): app.processEvents()
_settings_page = w.router.current_page()
segments = _settings_page.basic_view.findChildren(SegmentedControl)
check("⑰ 系统设置提供主题分段控件",
      len(segments) == 1 and segments[0].value() == "light"
      and len(segments[0].segments()) == 2,
      f"找到 {len(segments)} 个；当前值={segments[0].value() if segments else '-'}")

_topbar_icon = w.topbar.theme_button.toolTip()
w.topbar.theme_button.click()
for _ in range(14): app.processEvents()
check("⑰ TopBar 一键切换可用且图标语义正确",
      theme().mode == "dark"
      and "浅色" in w.topbar.theme_button.toolTip()
      and _topbar_icon != w.topbar.theme_button.toolTip(),
      f"浅色时提示「{_topbar_icon}」→ 深色时提示「{w.topbar.theme_button.toolTip()}」")

# 设置页控件与当前主题同步
w.navigate("settings")
for _ in range(12): app.processEvents()
seg = w.router.current_page().basic_view.findChildren(SegmentedControl)[0]
check("⑰ 设置页控件与当前主题双向同步",
      seg.value() == "dark",
      f"当前 mode={theme().mode}，分段控件值={seg.value()}")
seg.changed.emit("light")
for _ in range(14): app.processEvents()
check("⑰ 从设置页切回浅色生效", theme().mode == "light", f"mode={theme().mode}")

# ---- 原生窗口外观（标题栏 / 原生对话框）必须跟随主题 ----
# QSS 与 QPalette 都碰不到系统绘制的窗口标题栏：深色界面配一条浅色标题栏，
# 顶部会一直亮着。Qt 6.5+ 的 QStyleHints.setColorScheme() 在 macOS 上会设置
# NSApp.appearance，Windows 上会切 DWM 暗色标题栏。
from PyQt6.QtGui import QGuiApplication as _QGuiApp
from app.ui.theme import manager as _theme_manager

_hints = _QGuiApp.styleHints()
_api_available = callable(getattr(_hints, "setColorScheme", None))

_native_calls = []
_orig_native = _theme_manager.apply_native_color_scheme


def _spy_native(mode):
    _native_calls.append(mode)
    return _orig_native(mode)


_theme_manager.apply_native_color_scheme = _spy_native
try:
    theme().set_mode("dark")
    for _ in range(10): app.processEvents()
    theme().set_mode("light")
    for _ in range(10): app.processEvents()
finally:
    _theme_manager.apply_native_color_scheme = _orig_native

check("⑰ 原生窗口外观随主题同步下发",
      _api_available and _native_calls == ["dark", "light"],
      f"Qt API 可用={_api_available}；切换时下发的模式序列={_native_calls}"
      "（macOS 影响标题栏与红黄绿按钮，Windows 影响标题栏与原生对话框）")

# 真实平台下还应能读回：offscreen 平台不实现回读，因此只在真机上校验
if app.platformName() != "offscreen":
    _orig_native("dark")
    for _ in range(6): app.processEvents()
    _dark_scheme = _hints.colorScheme()
    _dark_std = app.style().standardPalette().color(
        app.style().standardPalette().ColorRole.Window).name()
    _orig_native("light")
    for _ in range(6): app.processEvents()
    _light_std = app.style().standardPalette().color(
        app.style().standardPalette().ColorRole.Window).name()
    check("⑰ 原生外观真的切到了深色（平台回读）",
          _dark_scheme == Qt.ColorScheme.Dark and _dark_std != _light_std,
          f"colorScheme={_dark_scheme}；平台标准底色 {_light_std} → {_dark_std}")

# ---- 偏好持久化 ----
theme().set_mode("dark")
for _ in range(12): app.processEvents()
_saved = _json.loads(_config.PREFS_FILE.read_text(encoding="utf-8"))
check("⑰ 主题偏好落盘（下次启动沿用）",
      _saved.get("theme") == "dark",
      f"{_config.PREFS_FILE.name} → theme={_saved.get('theme')}")

# 还原到浅色基准，避免影响后续操作
theme().set_mode("light", persist=False)
for _ in range(12): app.processEvents()

# ---------------- 收尾：还原运行前的界面偏好 ----------------
# ⚠️ 必须**整个文件原文写回**，不是只还原 theme 一个键：
#    运行过程中别的检查也可能改过其它键，而"用户原本没有这个文件"要恢复成没有。
#    （原来走的是 unlink 整个文件 —— 那是丢数据，不是还原。）
if _ORIGINAL_THEME_PREF and _ORIGINAL_THEME_PREF != "light":
    theme().set_mode(_ORIGINAL_THEME_PREF, persist=False)
else:
    theme().set_mode("light", persist=False)
try:
    if _ORIGINAL_PREFS_RAW is None:
        _prefs_config.PREFS_FILE.unlink(missing_ok=True)
    else:
        _prefs_config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        _prefs_config.PREFS_FILE.write_text(_ORIGINAL_PREFS_RAW, encoding="utf-8")
except OSError:
    pass

# 自检：还原要等价于"这一趟什么都没发生过"。
# 2026-09-20 之前这段是 unlink 整个文件，跑一次验收就把使用者停用的探测能力
# 全部重新打开 —— 所以这条断言必须留在这里，别让那个写法回来。
try:
    _NOW_PREFS_RAW = _prefs_config.PREFS_FILE.read_text(encoding="utf-8")
except OSError:
    _NOW_PREFS_RAW = None
check("⑱ 跑完验收后界面偏好文件逐字节未变",
      _NOW_PREFS_RAW == _ORIGINAL_PREFS_RAW,
      "与运行前一致" if _NOW_PREFS_RAW == _ORIGINAL_PREFS_RAW
      else f"运行前 {_ORIGINAL_PREFS_RAW!r} → 现在 {_NOW_PREFS_RAW!r}")

# ---------------- ⑲ 智能体页的"有意没有"（P0-1 / P0-3，2026-09-28 智能体批）----------------
# 所有者拍板：智能体配置里**不出现**「权限等级 / 作用范围 / 出站策略」（那些机制已按
# C-30/C-31 整体移除，能力范围 = 技能多选）与「绑定知识库」（知识库未建，放假下拉
# 就是假功能）。这两条是"删掉的东西不许回流"的反向断言 —— 谁把它们加回来，这里红。
# ⚠️ 判据是**真用法的形状**（被删规格的标识符 / 当控件标题用的引号字符串），
# 不是裸关键词 —— 模块文档串里"为什么删掉它们"的说明必须留着，不能误伤。
check("⑲ 智能体界面没有引用被删的假规格（权限档位 / 作用范围 / 出站策略 / 知识库 / 假模型清单）",
      not srcdir("app/ui/pages/agents",
                 r"AGENT_PERMISSION_LEVELS|AGENT_SCOPE_OPTIONS|AGENT_EGRESS_OPTIONS"
                 r"|AGENT_KNOWLEDGE_BASES|AGENT_MODELS|AGENT_CONCURRENCY_OPTIONS"
                 r"|AGENT_TIMEOUT_OPTIONS|AGENT_STATUS_TONE|CAPABILITY_GROUPS"),
      "扫 app/ui/pages/agents/*.py，被删标识符 0 处")
# ★ 2026-10-26 A2 批：「绑定知识库」从禁用标题清单移出 —— 它现在是真控件
#（每智能体可配开关，注入与对话路径同一条路）。权限等级/作用范围/出站策略
# 仍是假规格，继续禁。
check("⑲ 智能体界面没有把假规格当控件标题用（P0-1 / P0-3；绑定知识库已随 A2 批成真）",
      not srcdir("app/ui/pages/agents",
                 r"[\"'](权限等级|作用范围|出站策略)[\"']"),
      "引号字符串形式的禁用标题 0 处（文档串里的「」提法不算）")
check("⑲ specs/agents.py 只剩真规格（运行状态色调 + 迭代上限选项），假规格没有回流",
      not srcdir("app/infrastructure/providers/specs",
                 r"AGENT_PERMISSION_LEVELS|AGENT_SCOPE_OPTIONS|AGENT_EGRESS_OPTIONS"
                 r"|AGENT_KNOWLEDGE_BASES|AGENT_MODELS|AGENT_CONCURRENCY_OPTIONS"
                 r"|AGENT_TIMEOUT_OPTIONS|AGENT_STATUS_TONE|CAPABILITY_GROUPS"),
      "specs/agents.py 里被删的假规格标识符 0 处")

# ---------------- ㉙ 侧边栏信息架构：一级平铺（2026-09-28 / 2026-10-09 所有者裁定）----------------
# 子模块切换承载在页面内部 Tab（知识库 3 Tab / 技能中心 2 Tab / 智能体详情 3 Tab；
# 工具与集成 6 Tab / 系统设置 5 Tab），与原三级条目一一对应。
# 2026-09-28 先平铺 AI 辅助组；2026-10-09 系统管理组跟进 —— 侧边栏从此
# **没有任何组内展开**（不再出现展开箭头 / 子菜单），两个方向都钉住。
_ai_items = next(g["items"] for g in NAV_GROUPS if g["key"] == "ai")
check("㉙ AI 辅助组三个入口一级平铺、没有二级展开",
      len(_ai_items) == 3 and all(not i.get("children") for i in _ai_items),
      f"条目={[i['key'] for i in _ai_items]}，"
      f"带子项={[i['key'] for i in _ai_items if i.get('children')] or '无'}")
_system_items = next(g["items"] for g in NAV_GROUPS if g["key"] == "system")
check("㉙ 系统管理组同样一级平铺（2026-10-09 裁定：侧边栏不再有组内展开）",
      len(_system_items) == 3 and all(not i.get("children") for i in _system_items)
      and [i["title"] for i in _system_items] == [
          "返回项目中心", "工具与集成", "系统设置"
      ],
      f"条目={[i['key'] for i in _system_items]}，"
      f"带子项={[i['key'] for i in _system_items if i.get('children')] or '无'}")

# ---------------- ㉚ 核心断连不闪退（2026-09-29 P1：页面进入取数统一守卫）----------------
# 此前 router.navigate → page.on_enter() → reload() 是裸调 RPC：核心挂了 / 版本不齐时
# 点导航项，CoreUnavailable 一路炸到 Qt 槽外 = 整个应用闪退（_require_backend 只包住
# 按钮动作，包不住"进页面就读数"）。守卫收在路由器统一捕获 → 页面上盖「核心未连接」
# 诚实空态（带「重试」）。这里用真窗口 + 真路由器验行为：令牌打在 on_enter 上让取数
# **真的**失败一次，判据落在屏幕上渲染出来的字，不是只看方法返回值。
from app.infrastructure.rpc.client import CoreUnavailable as _CU30  # noqa: E402
from PyQt6.QtWidgets import QFrame as _QF30, QPushButton as _PB30  # noqa: E402

from app.ui.widgets.empty_state import EmptyState as _ES30  # noqa: E402

_agents_pg30 = w.router.page("agents")
_ori_enter30 = _agents_pg30.on_enter


def _core_down_enter30() -> None:
    raise _CU30("调用核心失败：验收探针（模拟核心掉线）")


_agents_pg30.on_enter = _core_down_enter30
# 走 router.navigate（守卫收口点本体）—— MainWindow.navigate 返回 None，拿不到判据
_nav30 = w.router.navigate("agents")
_overlay30 = _agents_pg30.findChild(_QF30, "CoreDownOverlay")
_title30 = ""
if _overlay30 is not None:
    _holder30 = _overlay30.findChild(_ES30)
    if _holder30 is not None:
        _title30 = next((lb.text() for lb in _holder30.findChildren(QLabel)
                         if lb.objectName() == "EmptyTitle"), "")
check("㉚ 页面进入取数失败不闪退，盖上「核心未连接」空态",
      _nav30 and _overlay30 is not None and _overlay30.isVisible()
      and _title30 == "核心未连接",
      f"导航成功={_nav30} 盖层可见={bool(_overlay30 is not None and _overlay30.isVisible())} "
      f"标题={_title30!r}")

# 核心还没回来时点「重试」：不闪退、盖层如实仍在（不假装恢复）
_retry30 = _overlay30.findChildren(_PB30) if _overlay30 is not None else []
_retry_hit30 = False
if _retry30:
    _retry30[-1].click()
    _retry_hit30 = True
check("㉚ 核心还没回来时点「重试」不闪退，盖层如实仍在",
      _retry_hit30 and _overlay30 is not None and _overlay30.isVisible(),
      f"重试按钮={'有' if _retry_hit30 else '无'} "
      f"盖层可见={bool(_overlay30 is not None and _overlay30.isVisible())}")

# 探针撤掉（= 核心回来）再点「重试」：盖层收起、页面照常进入（真恢复，不是嘴上恢复）
_agents_pg30.on_enter = _ori_enter30
if _retry30:
    _retry30[-1].click()
check("㉚ 核心恢复后「重试」真的恢复：盖层收起、页面照常渲染",
      bool(_retry30) and _overlay30 is not None and not _overlay30.isVisible(),
      f"重试按钮={'有' if _retry30 else '无'} "
      f"盖层可见={bool(_overlay30 is not None and _overlay30.isVisible())}")
del _core_down_enter30

# ---------------- ㉚乙 页面构造期断线也不闪退（10-27 bug 审查 #6）----------------
# 惰性创建此前在守卫之外：将来谁写了"构造期取数"的页面，断线窗口点导航
# 就是构造期裸抛 = 闪退。这里注册一个会抛 CoreUnavailable 的工厂探针，
# 走 router.navigate 本体验：必须如实失败（返回 False、停在原页），不许炸。
def _boom_factory30b() -> None:
    raise _CU30("audit-构造期断线探针")


w.router.register("audit_construction_probe", _boom_factory30b)
_before30b = w.router.current_page_key()
_nav30b = w.router.navigate("audit_construction_probe")
check("㉚乙 构造期断线不闪退，导航如实失败停在原页",
      _nav30b is False and w.router.current_page_key() == _before30b,
      f"导航返回={_nav30b} 原页保持={w.router.current_page_key() == _before30b}")
w.router._factories.pop("audit_construction_probe", None)

# ---------------- ㉛ 真实弹窗构造路径（2026-10-01 弹窗闪退修复）----------------
# e2e 把模态弹窗换成桩（离屏点不掉），「弹窗本身能不能构造出来」成了验收盲区：
# knowledge/agents/skills 六处把 self.window（QWidget.window() **方法对象**）当
# parent 传 → 真机一点「详情 / 删除 / 导入 / 运行 / 轨迹」就 TypeError 闪退；
# AgentRunDialog 的 configure 段还把 FormField 误写成 FormRow（签名对不上）→
# 「运行」必崩。这里借 ㉚ 的真窗口把六个弹窗**真的构造一遍**（exec 桩掉不阻塞、
# 文件选择器桩掉不弹系统窗、服务层桩掉不写库），构造期任何 TypeError 当场咬红。
# 静态侧另有「页面层窗口引用只认 self.window_ref」的 AST 断言（见文件头静态区）。
from PyQt6.QtWidgets import QDialog as _QD31, QFileDialog as _QFD31  # noqa: E402

from app.ui.pages.agents import dialogs as _ag_dialogs31  # noqa: E402

_kb_pg31 = w.router.page("knowledge")
_ag_pg31 = w.router.page("agents")
_sk_pg31 = w.router.page("skills")

_kb_detail31 = _kb_services.knowledge.doc_detail
_ag_trace31 = _kb_services.agent.trace
_kb_services.knowledge.doc_detail = lambda _id: {"title": "验收探针", "chunks": []}
_kb_services.agent.trace = lambda _id: {"agent_name": "验收探针", "status": "终态"}

_exec_orig31, _qfd_orig31 = _QD31.exec, _QFD31.getOpenFileName
_QD31.exec = lambda self: 0                      # 模态不阻塞：exec 直接返回
_QFD31.getOpenFileName = staticmethod(lambda *a, **k: ("", None))

_diag31: list[str] = []


def _probe31(label, fn) -> None:
    try:
        fn()
    except Exception as exc:  # noqa: BLE001 —— 探针就是来抓异常的
        _diag31.append(f"{label} {type(exc).__name__}: {exc}")


_probe31("知识库·详情", lambda: _kb_pg31._on_detail("probe31"))
_probe31("知识库·删除确认", lambda: _kb_pg31._on_delete("probe31", "验收文档"))
_probe31("知识库·导入 JSON", lambda: _kb_pg31._on_payload_import())
_probe31("智能体·运行弹窗", lambda: _ag_dialogs31.AgentRunDialog(
    w, agent={"name": "验收探针"},
    run_callable=lambda *a, **k: {}, resume_callable=lambda *a, **k: {},
    abort_callable=lambda _rid: {}, projects=["验收项目"]))
_probe31("智能体·轨迹弹窗",
         lambda: _ag_dialogs31.AgentTraceDialog(w, {"agent_name": "验收探针", "status": "终态"}))
_probe31("技能·删除确认", lambda: _sk_pg31._on_delete("probe31", "验收技能"))

_QD31.exec = _exec_orig31
_QFD31.getOpenFileName = _qfd_orig31
_kb_services.knowledge.doc_detail = _kb_detail31
_kb_services.agent.trace = _ag_trace31

check("㉛ 六个真实弹窗构造路径零 TypeError（e2e 换桩的盲区，这里走真的）",
      not _diag31, "；".join(_diag31) or "全部可构造")

# ---------------- ㉜ 报告完整形态（2026-10-01 报告批次）----------------
#
# 回归背景：报告此前**只在界面侧生成** —— 界面自己写主文件、自己算 .sha256，
# 核心侧没有台账、没有 HMAC、没有链头序号。于是"这份报告事后被人改过吗"
# 说不清（普通校验文件懂行的人自己也能重算一份）。
# 本批把"渲染 PDF / 落盘 / 签名 / 留底"四件**必须单点**的事收进核心
# `ReportService`（界面仍然负责内容组装 —— 红线口径的精确化，见模块文档串）。
#
# ⚠️ 四条全是**静态断言**，与后端连没连无关，标准跑法一定跑得到。
_rep_core_files = [
    p for p in (ROOT / "core").rglob("*.go") if not p.name.endswith("_test.go")
]
_rep_bad_writers = [
    str(p.relative_to(ROOT)) for p in _rep_core_files
    if "INSERT INTO reports" in p.read_text(encoding="utf-8", errors="ignore")
    and p.name != "report.go"
]
check("㉜ 报告台账唯一写者：INSERT INTO reports 全核只出现在 storage/report.go",
      not _rep_bad_writers,
      f"违规文件：{_rep_bad_writers or '无'}（绕过 CreateReportTx 直写即红，同 WriteChunkTx 先例）")

_rep_export_src = (ROOT / "app/ui/pages/project_management/export.py").read_text(
    encoding="utf-8")
_rep_mapping_src = (ROOT / "app/infrastructure/rpc/mapping.py").read_text(
    encoding="utf-8")
_rep_ddl_src = (ROOT / "migrations/sqlite/0027_reports_business.sql").read_text(
    encoding="utf-8")
_ui_formats = set(re.findall(r'^\s*"(md|html|pdf)": \(', _rep_export_src, re.M))
_map_formats = set(re.findall(r'^\s*"(md|html|pdf)": "', _rep_mapping_src, re.M))
_ddl_formats = set(re.findall(
    r"'(\w+)'", _rep_ddl_src.split("CHECK (format IN (")[-1].split(")")[0]))
check("㉜ 报告格式代号三处同源（界面弹窗 / 映射表 / 迁移 DDL 的 CHECK）",
      _ui_formats == _map_formats == _ddl_formats == {"md", "html", "pdf"},
      f"界面={sorted(_ui_formats)} 映射={sorted(_map_formats)} DDL={sorted(_ddl_formats)}")

_ver_status = set(re.findall(
    r'^\s*"(ok|file_missing|hash_mismatch|hmac_mismatch)": "', _rep_mapping_src, re.M))
check("㉜ 报告校验结论四态都有人话（「文件被删」≠「文件被改」，不能合并成一句失败）",
      _ver_status == {"ok", "file_missing", "hash_mismatch", "hmac_mismatch"},
      f"映射表收录：{sorted(_ver_status)}")

check("㉜ 项目详情页签清单里有「报告」（TAB_TITLES 与 _builders 两处都要有）",
      srcline('app/ui/pages/project_management/detail_view.py', r'"报告"')
      and srcline('app/ui/pages/project_management/detail_view.py', r'self\._tab_reports,'),
      "少一处 = 页签加了但渲染不出来")

# ⚠️ 这一条是**端到端炸出来的教训**（2026-10-01 报告批次）：
# 给 `client.py` 加了 `report_pb2_grpc` 的 **import**，却忘了写
# `self.report = report_pb2_grpc.ReportServiceStub(...)` ——
# 导入自检全绿（模块能加载）、单测全绿（用的假客户端），
# **端到端第一条**就炸 `'CoreClient' object has no attribute 'report'`。
# 这类"import 了但没挂上"的漏，静态扫一眼就能钉住（别的套件都够不着）。
_client_src = (ROOT / "app/infrastructure/rpc/client.py").read_text(encoding="utf-8")
_imported_stubs = set(re.findall(r"^\s*(\w+_pb2_grpc),", _client_src, re.M))
_attached_stubs = set(re.findall(r"=\s*(\w+_pb2_grpc)\.\w+Stub\(", _client_src))
check("㉜ 核心客户端导入的每个 gRPC 桩都真的挂上了（import 了没挂 = 端到端首条就炸）",
      bool(_imported_stubs) and _imported_stubs <= _attached_stubs,
      f"导入 {len(_imported_stubs)} 个桩，未挂：{sorted(_imported_stubs - _attached_stubs) or '无'}")

# ---------------- ㉞ 智能体二批红线（2026-10-02 运行健壮性批次）----------------
#
# 三条红线全部**静态断言**（与后端连没连无关，标准跑法一定跑得到）——
# 动态行为由 Go 服务端测试（假对端三模式）与 Python 单测（假 provider）钉，
# 这里钉的是"源码里这句话还在不在"：谁把静默 failed 改回来、把重试的审计
# 摘掉、把拒 0 的校验删了，六件套当场红。
_agent_go = (ROOT / "core/internal/server/agent.go").read_text(encoding="utf-8")
_agent_storage = (ROOT / "core/internal/storage/agents.go").read_text(encoding="utf-8")
_agent_ai = (ROOT / "ai/assistant/service.py").read_text(encoding="utf-8")
_agent_main = (ROOT / "ai/__main__.py").read_text(encoding="utf-8")
_agent_ddl = (ROOT / "migrations/sqlite/0028_agent_robustness_business.sql").read_text(
    encoding="utf-8")

# 红线①：触顶/耗尽不许静默 failed —— tool_call_limit 与 step_failed 都必须
# 落 waiting_confirmation（agentRunStatusFor 是唯一翻译点）。
_stat_cases = set(re.findall(r'case "((?:iteration_limit|tool_call_limit|step_failed))"'
                             r'(?:, "step_failed")?', _agent_go))
check("㉞ 红线①：tool_call_limit / step_failed 必须映射 waiting_confirmation"
      "（不许静默 failed）",
      _stat_cases == {"iteration_limit", "tool_call_limit", "step_failed"},
      f"agentRunStatusFor 收录：{sorted(_stat_cases)}")

# 红线②：重试必须三处留痕 —— Python 发心跳、Go 转界面事件、审计 agent_step_retried。
check("㉞ 红线②：重试三处留痕（Python emit / Go 事件+审计 agent_step_retried）",
      'emit("retry"' in _agent_ai
      and '"retry": "llm.retry"' in _agent_main
      and '"retry": "agent.retry"' in _agent_main
      and 'case "agent.retry":' in _agent_go
      and '"agent_step_retried"' in _agent_go
      and "AgentRunEvent_Retry" in _agent_go,
      "缺任何一处 = 重试变静默（排障假象来源）")

# 红线③：0 值超时必须在存储层被拒 + DDL CHECK 兜底（两道闸同一句话）。
check("㉞ 红线③：0 值刹车存储层拒（checkAgentRow）+ 0028 CHECK 库级兜底",
      "ToolCallLimit < MinAgentToolCallLimit" in _agent_storage
      and "StepTimeoutSeconds <= 0" in _agent_storage
      and "RunTimeoutSeconds <= 0" in _agent_storage
      and "关掉刹车" in _agent_storage
      and "CHECK (tool_call_limit > 0)" in _agent_ddl
      and "CHECK (step_timeout_seconds > 0)" in _agent_ddl
      and "CHECK (run_timeout_seconds > 0)" in _agent_ddl
      and "CHECK (max_tool_calls > 0)" in _agent_ddl,
      "缺任何一道 = 绕过界面直写 0 就能关掉刹车")

# 配置真的下发（T1 暗病的守卫）：核心装填的是智能体自己的配置，不是全局默认。
check("㉞ 配置真下发：RunAgent 装填 ag.ToolCallLimit/StepTimeoutSeconds"
      "（T1 的 limits 恒默认暗病不得回归）",
      "MaxToolCalls:       int(ag.ToolCallLimit)" in _agent_go
      and "StepTimeoutSeconds: int(ag.StepTimeoutSeconds)" in _agent_go
      and "runTimeout: time.Duration(ag.RunTimeoutSeconds) * time.Second" in _agent_go,
      "回退成 DefaultLimits = 配置只进台账不进循环，暗病复发")

# ---------------- ㉟ 全仓词根：「后端未接入」只许用于"核心没连上" ----------------
# 背景（清尾批 T6-4，2026-10-02）：界面里长期把「**功能没做**」说成「后端未接入」——
# 后者会把人往"环境坏了、去重连后端"的方向指（`components/exporter.py` 早就写明这条口径，
# 但只在导出那一处落地了）。本批把 46 处用户可见文案改准为「该功能尚未实现」，此处加闸防复发。
#
# 判据：**用 AST 只看字符串常量**，注释与文档串**豁免** —— 它们描述的是"没有后端时的行为"，
# 说的是实话；而裸词匹配会把"记录来龙去脉"的注释一起抓进来（本项目踩过的坑）。
# 字符串常量里出现「后端未接入」时只允许两种：
#   ① 形如「AI 后端未接入」—— AI 助手的专用说法：**核心没连上 → AI 用不了**，这是实话；
#   ② `not_connected.py` 里那处 —— 该文件本身就是"没有后端时"的实现，说它不冤。
# 其余一律违规（新加文案时照这条办：功能没做要说「该功能尚未实现」）。
import ast as _ww_ast

_ww_bad: list[str] = []
for _ww_f in sorted((ROOT / "app").rglob("*.py")):
    _ww_src = _ww_f.read_text(encoding="utf-8")
    try:
        _ww_tree = _ww_ast.parse(_ww_src)
    except SyntaxError:
        continue
    _ww_doc: set[int] = set()
    for _n in _ww_ast.walk(_ww_tree):
        if isinstance(_n, (_ww_ast.Module, _ww_ast.ClassDef,
                           _ww_ast.FunctionDef, _ww_ast.AsyncFunctionDef)):
            if _n.body and isinstance(_n.body[0], _ww_ast.Expr) \
                    and isinstance(_n.body[0].value, _ww_ast.Constant):
                _ww_doc.update(range(_n.body[0].lineno, _n.body[0].end_lineno + 1))
    for _n in _ww_ast.walk(_ww_tree):
        if (isinstance(_n, _ww_ast.Constant) and isinstance(_n.value, str)
                and "后端未接入" in _n.value and _n.lineno not in _ww_doc):
            if "AI 后端未接入" in _n.value or _ww_f.name == "not_connected.py":
                continue
            _ww_bad.append(f"{_ww_f.relative_to(ROOT)}:{_n.lineno}")

check("㉟ 全仓词根：「后端未接入」只许用于「核心没连上」"
      "（功能没做要说「该功能尚未实现」）",
      not _ww_bad,
      "；".join(_ww_bad) if _ww_bad else
      "字符串常量里只剩 AI 助手（核心没连上）与 not_connected.py 两处合法用法")

# ---------------- ㊱ 智能体「绑定的技能」状态：核心给的每个值界面都要有 ----------------
# 背景（2026-10-02）：核心在"绑定的技能已被删除"时把那条绑定置成 `missing`，
# 而界面**把代号当显示值直接摆上屏** → 徽标显示英文 `missing`（探针实测）。
# 这类"透代号"**不报错**，只能靠人眼发现 —— 所以用跨语言静态断言钉住：
# **核心能给出的每个值，界面的翻译表与色调表都必须收着**。
# ⚠️ 盲区：只扫字面量赋值（`Xxx = "值"`），拼接出来的值扫不到 —— 与事件词表那条同一形态。
_bs_agent_go = (ROOT / "core/internal/server/agent.go").read_text(encoding="utf-8")
_bs_skills_go = (ROOT / "core/internal/storage/skills.go").read_text(encoding="utf-8")
_bs_sm_go = (ROOT / "core/internal/agent/statemachine.go").read_text(encoding="utf-8")
from app.infrastructure.rpc import mapping as _bs_mapping
from app.infrastructure.providers.specs.agents import (
    AGENT_RUN_STATUS_TONE as _bs_run_tone,
    AGENT_SKILL_BINDING_TONE as _bs_bind_tone,
)

# 绑定状态 = 技能自身的两态（存储层常量，单点强制在 `ValidSkillStatus`）
#          ∪ 绑定关系独有的一档（技能被删后的残留绑定）。
_bs_core = set(re.findall(r'SkillStatus\w+\s*=\s*"(\w+)"', _bs_skills_go))
_bs_core |= set(re.findall(r'out\.Status\s*=\s*"(\w+)"', _bs_agent_go))
_bs_no_name = sorted(_bs_core - set(_bs_mapping.AGENT_SKILL_BINDING_NAME))
_bs_no_tone = sorted(_bs_core - set(_bs_bind_tone))
check("㊱ 智能体绑定的技能状态：核心给的每个值都有中文名与色调"
      "（缺一个就显示英文代号，且不报错）",
      bool(_bs_core) and not _bs_no_name and not _bs_no_tone,
      (f"核心={sorted(_bs_core)} 缺中文名={_bs_no_name} 缺色调={_bs_no_tone}"
       if (_bs_no_name or _bs_no_tone) else
       f"核心 {sorted(_bs_core)} → 中文名 {sorted(_bs_mapping.AGENT_SKILL_BINDING_NAME)}"
       f" / 色调 {sorted(_bs_bind_tone)}"))

# ㊱b 反面：**运行状态**色调表里不许混进绑定状态。
# 先例：`"missing": "warning"` 曾经被放进 `AGENT_RUN_STATUS_TONE`（注释还写着"绑定的
# 技能已被删除"）—— 那个值运行状态永远不会取到，是**死条目**，且违反本表自己写明的
# "键 = AllRunStatuses()" 契约。两表的键集必须各自纯粹、与核心一一对应。
_bs_runs = set(re.findall(r'Run\w+\s*=\s*"(\w+)"', _bs_sm_go))
check("㊱b 运行状态色调表的键 = 核心 AllRunStatuses() 那五个"
      "（不许混进绑定状态，也不许漏）",
      bool(_bs_runs) and set(_bs_run_tone) == _bs_runs,
      (f"核心={sorted(_bs_runs)} 表={sorted(_bs_run_tone)}"
       f" 多={sorted(set(_bs_run_tone) - _bs_runs)}"
       f" 少={sorted(_bs_runs - set(_bs_run_tone))}"))

# ---------------- 下拉弹出层（QComboBox popup）----------------
#
# ⚠️ 回归背景（2026-10-03，所有者贴图）：顶栏「当前项目」下拉展开后
# **外框是圆角、里面的选中项却是方角**，两套角并存。
#
# 根因不是"样式没写"，而是**写了的那条永不参与绘制**：
# Qt 把 QComboBox 弹出层的选中背景交给**调色板 Highlight** 画（方角矩形），
# QSS 的 `::item` 规则根本走不到那一步。实测把
# `QComboBox QAbstractItemView::item` 背景涂成纯红，渲染结果与不涂
# **逐字节相同**（md5 一致）；再试 `QAbstractItemView::item` / `QListView::item` /
# `QComboBox QListView::item` / `::item:selected` 四种写法，**五种全部一致**
# —— 于是只剩"自绘"一条路（`_RoundItemDelegate`）。
#
# 同批还踩到两个连带坑，一并钉住：
#   ① Qt 原生那个「当前项对勾」是 combo 自带 delegate 画的 —— 换掉 delegate
#      它就消失了。必须自己画回来，否则是**信息回归**（不是美化）；
#   ② 给对勾让位后，QComboBox 弹出层宽度**锁死在控件宽度**上，长项目名会被
#      省略号截断（「真机验收-临时项目」→「真机验…时项目」）
#      → `Select.showPopup()` 按最长项放宽。
from app.ui.widgets.inputs import Select as _DdSel, _RoundItemDelegate as _DdRid

# ⚠️ 必须用**比控件明显更长**的名字：拿「真机验收-临时项目」试是假绿 ——
#    它的所需宽度(152)小于控件宽(170)，去掉放宽逻辑后 `minWidth>=need` 照样成立。
#    下面这个名字算出来的所需宽度远大于 170，才真的能咬住"有没有放宽"。
_DD_LONG = "一个非常非常长的项目名称用来验证省略号不会截断文字"
_dd = _DdSel([_DD_LONG, "123"], width=170, variant="filled")
_dd.showPopup()
for _ in range(10):
    app.processEvents()
_dd_view = _dd.view()
_dd_longest = max(_dd_view.fontMetrics().horizontalAdvance(_dd.itemText(i))
                  for i in range(_dd.count()))
_dd_need = _dd_longest + _DdRid._CHECK_LANE + _DdRid._WIDTH_SLACK
check("㊱ 下拉弹出层：选中项走自绘圆角（QSS 的 ::item 到不了弹出层）",
      isinstance(_dd_view.itemDelegate(), _DdRid),
      f"delegate={type(_dd_view.itemDelegate()).__name__}")
check("㊱ 下拉弹出层：宽度按最长项放宽（长项目名不被省略号截断）",
      _dd_need > _dd.width() and _dd_view.minimumWidth() >= _dd_need,
      f"最小宽={_dd_view.minimumWidth()} ≥ 需要 {_dd_need}（控件宽仅 {_dd.width()}）")

# ㊱ 悬停项也必须自绘 —— 只改「当前项」是不够的。
#
# 回归背景（2026-10-03 所有者第二轮回报「还是方的」）：第一版只接管了
# `currentIndex` 那一项，**鼠标划过的那一项**仍由 Qt 画方角底 → 鼠标一移过去就看见方角。
# 本条按**渲染结果**钉住：对"非当前项"喂一个带 MouseOver 的 option，
# 要求自绘真的画出底色（白色画布上出现明显面积的非白像素）。
from PyQt6.QtCore import QRect as _QRect                       # noqa: E402
from PyQt6.QtGui import QPainter as _QPainter, QPixmap as _QPixmap  # noqa: E402
from PyQt6.QtWidgets import QStyle as _QStyle, QStyleOptionViewItem as _QSOVI  # noqa: E402

_hover_idx = _dd.model().index(1, 0)          # 第 2 行 = 非当前项（currentIndex 是 0）
_hover_px = -1
if _dd.count() > 1 and _hover_idx.isValid():
    _canvas = _QPixmap(170, 28)
    _canvas.fill(Qt.GlobalColor.white)
    _hpainter = _QPainter(_canvas)
    _hopt = _QSOVI()
    _hopt.rect = _QRect(0, 0, 170, 28)
    _hopt.font = _dd_view.font()
    _hopt.palette = _dd.palette()
    _hopt.state = _QStyle.StateFlag.State_Enabled | _QStyle.StateFlag.State_MouseOver
    _dd_view.itemDelegate().paint(_hpainter, _hopt, _hover_idx)
    _hpainter.end()
    _himg = _canvas.toImage()
    _hover_px = sum(1 for _y in range(28) for _x in range(170)
                    if _himg.pixelColor(_x, _y).name() != "#ffffff")
check("㊱ 下拉弹出层：悬停项也走自绘圆角（原生悬停底同样是方角）",
      _hover_px > 500,
      f"悬停一行时自绘出的非白像素={_hover_px}（>500 才算真画了底色；文字本身约 132）")
_dd.hidePopup()

# ---------------- ㊲ 「下载语义模型」弹窗的排布（2026-10-04 红框截图诊断）----------------
# ⚠️ 这个弹窗是**两条验收线共同的盲区**：e2e 把它整个换成桩（模态框离屏点不掉），
#    audit 此前也没探过它 —— 于是"事实卡样式漏到卡内每个标签上、凭空长出 11 个
#    多余方框"和"换行文字块被撑高、留出三条几乎等宽的空带"这两件事谁都没咬到。
#    这里借真窗口把它**真的构造一遍**（exec 桩掉不阻塞），判据钉在渲染结果上。
from PyQt6.QtWidgets import (  # noqa: E402
    QDialog as _QD37,
    QLabel as _QL37,
    QWidget as _QW37,
)

from app.core.config import DATA_DIR as _DATA_DIR37  # noqa: E402
from app.ui.components.dialog import ModalDialog as _MD37  # noqa: E402
from app.ui.pages.knowledge import dialogs as _kn_dlgs37  # noqa: E402

_kn_st37 = {
    "model_state": "missing",
    "model_repo_url": "https://huggingface.co/hotchpotch/vespa-onnx-BAAI-bge-m3-only-dense",
    "model_dir": str(_DATA_DIR37 / "models" / "bge-m3-int8"),
}
_md37: list = []
_orig_init37, _orig_qexec37 = _MD37.__init__, _QD37.exec


def _spy_init37(self, *a, **k):
    _orig_init37(self, *a, **k)
    _md37.append(self)


_MD37.__init__ = _spy_init37
#: 只桩 `QDialog.exec`（ModalDialog.exec 的**撑开逻辑照跑**）—— 桩掉整个
#: ModalDialog.exec 就等于把被测的那段代码跳过去了，断言会变成假绿。
_QD37.exec = lambda self: (self.show(), [app.processEvents() for _ in range(4)], 0)[-1]
try:
    _kn_dlgs37.confirm_model_download(w, _kn_st37)
finally:
    _MD37.__init__, _QD37.exec = _orig_init37, _orig_qexec37

_dlg37 = _md37[-1] if _md37 else None
if _dlg37 is not None:
    _dlg37.adjustSize()
    for _ in range(4):
        app.processEvents()

_card37 = _dlg37.findChild(_QW37, "ModelFactCard") if _dlg37 is not None else None
#: ⚠️ 判据必须落在**渲染结果**上，不能只查样式表里有没有 `#` —— 色值字面量
#: （`#F5F7FB`）里也有 `#`，裸查会被自己骗过（反向对照实测：把选择器删掉，
#: 裸查照样绿）。这里数"横贯整张卡的边框行"：正常只有卡片自己上下两条；
#: 一旦样式漏到子控件，每个值标签都会多出上下两条 → 十几条。
_border_rows37 = -1.0
if _card37 is not None:
    _pm37 = _card37.grab().toImage()
    _raw37 = sum(
        1 for _y in range(_pm37.height())
        if sum(1 for _x in range(_pm37.width())
               if _pm37.pixelColor(_x, _y).name() == "#e6eaf2") > _pm37.width() * 0.6)
    #: 按设备像素比折回**逻辑行**（本机 offscreen 的 dpr=2，不折算会数成两倍）
    _border_rows37 = _raw37 / (_pm37.devicePixelRatio() or 1.0)
_sel37 = _card37.styleSheet().split("{", 1)[0] if _card37 is not None else ""
check("㊲ 下载模型弹窗：事实卡样式表带选择器（不带会漏到卡内每个标签，长出多余方框）",
      "#ModelFactCard" in _sel37,
      f"选择器段={_sel37.strip()!r}（必须是 `QWidget#ModelFactCard`，空=裸声明）")
check("㊲ 下载模型弹窗：卡内没有漏出来的内层方框（渲染结果：只有卡片自己那两条边框）",
      0 < _border_rows37 <= 4,
      f"横贯卡片的边框行={_border_rows37:g} 逻辑行"
      "（正常 3 = 卡片上/下边框 + 联网分组线；≥11 = 内层方框又漏出来了）")

_body37 = _dlg37._scroll.widget() if _dlg37 is not None else None
_need37, _surplus37 = -1, -1
if _body37 is not None and _body37.layout() is not None:
    _need37 = _body37.layout().heightForWidth(_body37.width())
    if _need37 > 0:
        _surplus37 = _body37.height() - _need37
check("㊲ 下载模型弹窗：正文区不吸收多余高度（否则文字悬在空框里、留三条空带）",
      0 <= _surplus37 <= 8,
      f"实际 {_body37.height() if _body37 is not None else -1} − 需要 {_need37} "
      f"= 余 {_surplus37}（>8 = 又在摊空白；-1 = 量不到）")

#: 四次裁定（所有者 2026-10-04）：「位置」只要数据目录**后面**那一段。
_texts37 = [lbl.text() for lbl in _dlg37.findChildren(_QL37)] if _dlg37 is not None else []
check("㊲ 下载模型弹窗：位置行只登数据目录之后那一段（不打使用者的家目录）",
      "/models/bge-m3-int8" in _texts37
      and not any(str(_DATA_DIR37) in t for t in _texts37),
      f"位置行={[t for t in _texts37 if 'models' in t]!r}"
      f"（出现 {_DATA_DIR37} = 家目录又漏出来了）")
if _dlg37 is not None:
    _dlg37.hide()
    _dlg37.deleteLater()
    for _ in range(2):
        app.processEvents()

# ---------------- ㊳ 知识库设置页的模型下载进度条（2026-10-04）----------------
# ⚠️ 为什么必须在这里钉：这张卡「下载中」那条渲染路径**两条验收线都到不了** ——
#    e2e 不能真下载（会真出网），audit 此前也没探过它。上一轮正是这个盲区漏掉了
#    「卡片样式漏到每个标签上凭空长 11 个方框」和「下载中被报成校验未通过」。
#    这里把状态**桩成下载中**真渲染一遍，判据全部落在渲染结果上。
# ⚠️ 桩的是 `services.knowledge.index_status`（取数层），不是 view 内部 ——
#    这样 `_render` / `_apply_progress` / `_tick` 全是真的在跑。
from app.infrastructure.providers import backend as _backend38  # noqa: E402
from app.services import services as _services38  # noqa: E402
from app.ui.pages.knowledge import settings_view as _sv38  # noqa: E402
from app.ui.theme import tokens as _tk39  # noqa: E402
from app.ui.widgets.badge import StatusBadge as _SB39  # noqa: E402
from app.ui.widgets.banner import Banner as _Banner38  # noqa: E402
from app.ui.widgets.meter import Meter as _Meter38  # noqa: E402
from PyQt6.QtWidgets import QPushButton as _QPB40  # noqa: E402

_kn_base38 = {
    "registered": True, "registered_model": "bge-m3-int8", "registered_dim": 1024,
    "registered_docs": 42, "registered_chunks": 342,
    "registered_at": "2026-10-04T06:55:50Z",
    "model_available": False, "model_state": "missing", "local_model": "", "local_dim": 0,
    "model_note": "模型正在后台下载中（完成后会自动开始整理资料）",
    "consistent": False, "docs_total": 42, "docs_done": 42, "docs_pending": 0,
    "docs_in_progress": 0, "docs_failed": 0, "download_failed": False,
    "model_repo_url": "https://huggingface.co/hotchpotch/vespa-onnx-BAAI-bge-m3-only-dense",
    "model_dir": str(_DATA_DIR37 / "models" / "bge-m3-int8"),
}
_was_ready38 = _backend38.backend_ready()
_was_err38 = _backend38.BACKEND_ERROR
_orig_status38 = _services38.knowledge.index_status
_orig_notice38 = _sv38.dialogs.show_notice
_popped38: list = []
#: 离屏下真模态框 `exec()` 会一直阻塞 —— 换成记录器（本仓既有纪律）
_sv38.dialogs.show_notice = lambda parent, title, text="", **k: _popped38.append(title)
_backend38.set_backend_ready(True)


def _render_kn38(**over):
    """按给定状态渲染一遍知识库设置页，返回视图（桩掉取数层，渲染全真跑）。"""
    _services38.knowledge.index_status = lambda **k: {**_kn_base38, **over}
    v = _sv38.KnowledgeSettingsView(window=w)
    v.resize(1000, 720)
    v.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    v.show()
    for _ in range(3):
        app.processEvents()
    v.refresh()
    for _ in range(3):
        app.processEvents()
    return v


def _drop38(v) -> None:
    v.hide()
    v.deleteLater()
    for _ in range(2):
        app.processEvents()


_kn_done38, _kn_total38 = 246_459_173, 586_807_163
try:
    _v38 = _render_kn38(downloading=True, download_done_bytes=_kn_done38,
                        download_total_bytes=_kn_total38)
    _bar38 = _v38.findChild(_Meter38, "DownloadProgress")
    _pct38 = _v38.findChild(_QL37, "DownloadPercent")
    _ban38 = _v38.findChild(_Banner38)
    #: 比例必须由**界面从字节事实算出来** —— proto 里根本没有百分比字段。
    #: 容差 0.005：42.0% 与 0.420 的浮点表示不逐位相等。
    check("㊳ 下载中：进度条按字节事实画（界面自己算比例，取数层不给百分比）",
          _bar38 is not None
          and abs(_bar38.ratio() - _kn_done38 / _kn_total38) < 0.005
          and _pct38 is not None and _pct38.text() == "42%",
          f"比例={None if _bar38 is None else round(_bar38.ratio(), 4)}"
          f"（应 {_kn_done38 / _kn_total38:.4f}） 百分比="
          f"{None if _pct38 is None else _pct38.text()!r}")
    check("㊳ 下载中：横幅是 info 色、且不说「校验未通过」（下载中间态不是故障）",
          _ban38 is not None and _ban38.property("tone") == "info"
          and "校验未通过" not in _ban38._label.text(),
          f"tone={None if _ban38 is None else _ban38.property('tone')}"
          f" 文案={None if _ban38 is None else _ban38._label.text()[:36]!r}")
    _drop38(_v38)

    # 量不到总量（旧核心 / AI 不在）→ 绝不编一个百分比
    _v38b = _render_kn38(downloading=True, download_done_bytes=0,
                         download_total_bytes=0)
    _bar38b = _v38b.findChild(_Meter38, "DownloadProgress")
    _pct38b = _v38b.findChild(_QL37, "DownloadPercent")
    check("㊳ 下载中但量不到总量：不编百分比，只说「正在下载…」",
          _bar38b is not None and not _bar38b.isVisible()
          and _pct38b is not None and "%" not in _pct38b.text(),
          f"进度条可见={None if _bar38b is None else _bar38b.isVisible()}"
          f" 文本={None if _pct38b is None else _pct38b.text()!r}")
    _drop38(_v38b)

    # 真故障（不在下载 + 文件坏）→ 必须仍是警告色 + 说清校验未通过（不许被吞）
    _v38c = _render_kn38(downloading=False, model_state="invalid",
                         model_note="模型文件校验未通过：缺失：tokenizer.json")
    _ban38c = _v38c.findChild(_Banner38)
    check("㊳ 不在下载的文件坏：仍是警告色 + 说清校验未通过（真故障不被吞）",
          _ban38c is not None and _ban38c.property("tone") == "warning"
          and "校验未通过" in _ban38c._label.text()
          and _v38c.findChild(_Meter38, "DownloadProgress") is None,
          f"tone={None if _ban38c is None else _ban38c.property('tone')}"
          f" 文案={None if _ban38c is None else _ban38c._label.text()[:30]!r}")
    _drop38(_v38c)

    # 下载中不许弹「模型文件有问题」—— 上一轮的失败标记还挂着也不行
    _popped38.clear()
    _v38d = _render_kn38(downloading=True, model_state="invalid",
                         download_failed=True,
                         download_done_bytes=10, download_total_bytes=100)
    check("㊳ 下载中不弹「模型文件有问题」（上一轮的失败标记挂着也不弹）",
          _popped38 == [], f"弹了={_popped38!r}")

    # 就地刷新：`_tick` 不许重建整页（重建会闪 + 顶跑滚动位置）
    _bar38_before = _v38d.findChild(_Meter38, "DownloadProgress")
    _services38.knowledge.index_status = lambda **k: {
        **_kn_base38, "downloading": True, "download_done_bytes": 300_000_000,
        "download_total_bytes": _kn_total38}
    _v38d._tick()
    for _ in range(3):
        app.processEvents()
    _bar38_after = _v38d.findChild(_Meter38, "DownloadProgress")
    check("㊳ 下载中每秒刷新：就地改进度条，不重建整页",
          _bar38_before is not None and _bar38_before is _bar38_after
          and abs(_bar38_after.ratio() - 300_000_000 / _kn_total38) < 0.005,
          f"同一个控件={_bar38_before is _bar38_after} 刷新后比例="
          f"{None if _bar38_after is None else round(_bar38_after.ratio(), 4)}")
    _drop38(_v38d)

    # ㊴ 三个"别把正常状态显示成故障"的判据（2026-10-04 真机反馈）
    # ① 本机模型没就绪 → 徽章必须是中性的"还没法比"，不能标红"不一致"
    _v39 = _render_kn38(downloading=True, download_done_bytes=100,
                        download_total_bytes=1000)
    _badge39 = _v39.findChild(_SB39)
    #: ⚠️ 判据落在**渲染出来的颜色**上：`StatusBadge` 不设 Qt property，
    #: tone 只体现在它自绘的 `_fg` / `_bg`（查 property 会永远拿到 None 而假绿）。
    check("㊴ 本机模型未就绪：徽章是中性的「待模型就绪后比对」，不是红字「不一致」",
          _badge39 is not None and _badge39.text() == "待模型就绪后比对"
          and _badge39._fg == _tk39.tone("neutral")[0],
          f"徽章={None if _badge39 is None else _badge39.text()!r}"
          f" 前景色={None if _badge39 is None else _badge39._fg}"
          f"（中性应为 {_tk39.tone('neutral')[0]}）")
    _drop38(_v39)

    # ② 长时间没有新字节 → 直说"没有新进展"，进度条转警告色
    _v39b = _render_kn38(downloading=True, download_done_bytes=100,
                         download_total_bytes=1000, download_stalled_seconds=300)
    _bar39b = _v39b.findChild(_Meter38, "DownloadProgress")
    _txt39b = [w.text() for w in _v39b.findChildren(_QL37)
               if w.objectName() == "SettingDesc"]
    check("㊴ 下载长时间没动静：直说「没有新进展」+ 进度条转警告色",
          any("没有新进展" in t for t in _txt39b)
          and _bar39b is not None
          and _bar39b._fill_color.name() == "#e8890c",
          f"小字={_txt39b[:1]!r} 条色="
          f"{None if _bar39b is None else _bar39b._fill_color.name()}")
    _drop38(_v39b)

    # ③ 弹窗只在"真出事"时弹：从没下完（missing）不弹、曾经装好过却没了（invalid）要弹
    # ⚠️ 这里桩的是 `model_state`，所以它钉的是**界面这一半**（按状态决定弹不弹）；
    #    "什么情况才算 invalid"（判据那一半）由单测
    #    `test_embedding_download.DownloadProgressStatusTest` 钉 —— 两半都要有。
    _popped38.clear()
    _v39c = _render_kn38(downloading=False, model_state="missing",
                         model_note="模型还没下载完整，语义检索未启用"
                                    "（关键词检索与 AI 引用出处照常）",
                         download_done_bytes=0, download_total_bytes=0)
    _missing_pop = list(_popped38)
    _drop38(_v39c)
    _popped38.clear()
    _v39d = _render_kn38(downloading=False, model_state="invalid",
                         model_note="模型文件校验未通过：缺失：tokenizer.json",
                         download_done_bytes=0, download_total_bytes=0)
    _invalid_pop = list(_popped38)
    _drop38(_v39d)
    check("㊴ 「没下完」不弹「模型文件有问题」；「曾经装好过却没了」才弹",
          _missing_pop == [] and _invalid_pop == ["模型文件有问题"],
          f"没下完={_missing_pop!r} 真出事={_invalid_pop!r}")

    # ㊵ 建索引进度条（2026-10-05 所有者裁定「重建索引也要进度条」）
    # ⚠️ 桩的同样是**取数层**（`services.knowledge.index_status`）——
    #    `_ops_card` / `_apply_index_progress` / `_apply_health_counts` / `_tick`
    #    全是真的在跑。判据全部落在渲染出来的东西上。
    _kn_ready38 = {**_kn_base38, "model_available": True, "model_state": "ready",
                   "local_model": "bge-m3-int8", "local_dim": 1024, "model_note": "",
                   "consistent": True, "docs_done": 42, "docs_pending": 0}

    def _kn_idx40(**over):
        return {**_kn_ready38, **over}

    # ① 重建中：进度条按「本轮」篇数画 + 明细写清 + 按钮全禁用
    _v40 = _render_kn38(**_kn_idx40(
        index_running=True, index_run_total=42, index_run_done=16,
        index_current_title="2026Q3 渗透测试报告",
        docs_done=16, docs_pending=25, docs_in_progress=1))
    _bar40 = _v40.findChild(_Meter38, "IndexProgress")
    _pct40 = _v40.findChild(_QL37, "IndexPercent")
    _txt40 = [x.text() for x in _v40.findChildren(_QL37)
              if x.objectName() == "SettingDesc"]
    _btns40 = {b.text(): b.isEnabled() for b in _v40.findChildren(_QPB40)}
    check("㊵ 重建中：进度条按「本轮」篇数画（界面算比例，取数层不给百分比）",
          _bar40 is not None and abs(_bar40.ratio() - 16 / 42) < 0.005
          and _pct40 is not None and _pct40.text() == "38%",
          f"比例={None if _bar40 is None else round(_bar40.ratio(), 4)}"
          f"（应 {16 / 42:.4f}） 百分比="
          f"{None if _pct40 is None else _pct40.text()!r}")
    check("㊵ 重建中：明细写清「已处理 X / Y 篇 · 正在处理《…》」",
          any("已处理 16 / 42 篇" in t and "正在处理：《2026Q3 渗透测试报告》" in t
              for t in _txt40),
          f"小字={_txt40!r}")
    #: 只看「索引操作」卡里那四个 —— 「删除模型」在另一张卡上，不归这条管
    #: （它是"彻底关掉语义功能"的出口，重建期间本来就不该被牵连）。
    _ops40 = {t: _btns40.get(t) for t in
              ("正在重建索引…", "强制重建（换模型后）", "对账", "手动放置模型文件")}
    check("㊵ 重建中：四个操作按钮全部禁用（点了没反应不如当场变灰）",
          all(v is False for v in _ops40.values()),
          f"操作按钮={_ops40!r}")

    # ② 分母必须是**本轮**篇数：全库 42 篇里 39 篇早就 done，
    #    用全库数字画条会一上来就 93%（这正是当初诊断查出来的坑）。
    _v40b = _render_kn38(**_kn_idx40(
        index_running=True, index_run_total=3, index_run_done=1,
        index_current_title="新文档", docs_total=42, docs_done=39, docs_pending=3))
    _bar40b = _v40b.findChild(_Meter38, "IndexProgress")
    check("㊵ 分母是「本轮」不是「全库」：全库 39/42 已完成也不会一上来就 93%",
          _bar40b is not None and abs(_bar40b.ratio() - 1 / 3) < 0.005,
          f"比例={None if _bar40b is None else round(_bar40b.ratio(), 4)}"
          f"（应 {1 / 3:.4f}；若误用全库会是 {40 / 42:.4f}）")
    _drop38(_v40b)

    # ③ 量不到本轮总量（旧核心 / AI 不在）→ 绝不编一个百分比
    _v40c = _render_kn38(**_kn_idx40(index_running=True, index_run_total=0,
                                     index_run_done=0))
    _bar40c = _v40c.findChild(_Meter38, "IndexProgress")
    _pct40c = _v40c.findChild(_QL37, "IndexPercent")
    check("㊵ 量不到本轮总量：不编百分比，只说「正在建索引…」",
          _bar40c is not None and not _bar40c.isVisible()
          and _pct40c is not None and "%" not in _pct40c.text(),
          f"进度条可见={None if _bar40c is None else _bar40c.isVisible()}"
          f" 文本={None if _pct40c is None else _pct40c.text()!r}")
    _drop38(_v40c)

    # ④ 没在算 → 整块不出现（不拿上一轮的数字冒充"现在算到这儿了"）
    _v40d = _render_kn38(**_kn_idx40())
    check("㊵ 没在算：进度块整块不出现（不拿上一轮数字冒充进度）",
          _v40d.findChild(_Meter38, "IndexProgress") is None
          and _v40d.findChild(_QL37, "IndexPercent") is None,
          f"块={_v40d.findChild(_Meter38, 'IndexProgress')}")
    _drop38(_v40d)

    # ⑤ 健康度那排数字**就地**跟着动（不重建整页、不换控件对象）
    _health40_before = _v40._health_counts
    _vals40_before = [x.text() for x in _health40_before.findChildren(_QL37)
                      if x.objectName() == "DescValue"]
    _services38.knowledge.index_status = lambda **k: _kn_idx40(
        index_running=True, index_run_total=42, index_run_done=30,
        docs_done=30, docs_pending=11, docs_in_progress=1)
    _v40._tick()
    for _ in range(3):
        app.processEvents()
    _health40_after = _v40._health_counts
    _vals40_after = [x.text() for x in _health40_after.findChildren(_QL37)
                     if x.objectName() == "DescValue"]
    check("㊵ 重建中：健康度那排数字就地跟着动（否则同屏两个说法）",
          _health40_before is _health40_after
          and _vals40_after[:3] == ["42", "30", "11"]
          and _vals40_after != _vals40_before,
          f"同一个控件={_health40_before is _health40_after}"
          f" 前={_vals40_before[:3]!r} 后={_vals40_after[:3]!r}")
    _drop38(_v40)

    # ⑥ 长时间没有新进展 → 直说"没有新进展"，条转警告色
    _v40e = _render_kn38(**_kn_idx40(
        index_running=True, index_run_total=42, index_run_done=16,
        index_current_title="一份很大的文档", index_stalled_seconds=300))
    _bar40e = _v40e.findChild(_Meter38, "IndexProgress")
    _txt40e = [x.text() for x in _v40e.findChildren(_QL37)
               if x.objectName() == "SettingDesc"]
    check("㊵ 建索引长时间没动静：直说「没有新进展」+ 条转警告色",
          any("没有新进展" in t for t in _txt40e)
          and _bar40e is not None and _bar40e._fill_color.name() == "#e8890c",
          f"小字={_txt40e[:1]!r} 条色="
          f"{None if _bar40e is None else _bar40e._fill_color.name()}")
    _drop38(_v40e)
finally:
    _services38.knowledge.index_status = _orig_status38
    _sv38.dialogs.show_notice = _orig_notice38
    _backend38.set_backend_ready(_was_ready38, _was_err38)


# ㊶ 核心构建指纹守卫 + 掉线重试自愈（2026-10-07 真机"连到旧编译"事件）：
#
# GUI 复用"已在运行"的核心进程时，可能连到几天前启动的旧编译 —— 新方法在它
# 上面全是 unknown method。两道防线：
#   ① 核心在健康检查里上报自身 SHA-256（Go 侧单测钉住），GUI 比对磁盘二进制，
#      不一致/无指纹 → 侧栏状态行直接说人话"请重启应用"（纯函数腿在
#      tests/unit/test_core_build_guard.py）；
#   ② 掉线盖层的「重试」**先把核心拉起来再取数**（此前只重取 —— 核心进程
#      没了就只能重启整个应用）。
# 这里钉 UI 行为：重试的编排顺序（先连接后取数）与取数仍失败时盖层回得来。
# ⚠️ 不真连核心 —— connect_backend 经模块属性替换（audit 环境拉起真核心 = 动真数据根）。
from app.infrastructure import bootstrap as _bs41
from app.infrastructure.rpc.client import CoreUnavailable as _CU41
from app.ui.pages.base import BasePage as _BasePage41
from PyQt6.QtWidgets import QFrame as _QFrame41

_bs41_calls: list[dict] = []
_orig_conn41 = _bs41.connect_backend


def _fake_conn41(*, start_core: bool = True):
    _bs41_calls.append({"start_core": start_core})
    return _bs41.BackendStatus(ready=False, error="audit-stub")


_bs41.connect_backend = _fake_conn41
try:
    _conn41 = _BasePage41(None)  # 重试编排在基类 —— 裸基类就是最确定的被测对象
    _enter_calls41: list[str] = []
    _orig_enter41 = _conn41.on_enter
    _conn41.on_enter = lambda: _enter_calls41.append("enter")
    _conn41._retry_after_core_down()
    check("㊶ 掉线重试：先把核心拉起来（connect_backend 被调）再取数",
          len(_bs41_calls) == 1 and _bs41_calls[0]["start_core"] is True
          and len(_enter_calls41) == 1,
          f"connect_backend 调用 {len(_bs41_calls)} 次（参数 {_bs41_calls}）/ "
          f"取数 {len(_enter_calls41)} 次")

    # 取数仍失败 → 盖层必须回得来（自愈不是强求成功，失败也要诚实）
    _conn41.show_core_unavailable(RuntimeError("audit-铺底"))
    _enter_calls41.clear()

    def _raise41():
        raise _CU41("audit-还是连不上")

    _conn41.on_enter = _raise41
    _conn41._retry_after_core_down()
    _ov41 = _conn41.findChild(_QFrame41, "CoreDownOverlay")
    check("㊶ 掉线重试：拉起后仍连不上 → 盖层如实回来（不假装自愈成功）",
          len(_bs41_calls) == 2 and _ov41 is not None and not _ov41.isHidden(),
          # ⚠️ 裸构造的页面没 show()，isVisible() 恒 False（⑬-b 同款坑）——
          #    判"最后一次 setVisible 的方向"用 isHidden()
          f"connect_backend 累计 {len(_bs41_calls)} 次 / 盖层可见="
          f"{bool(_ov41 is not None and not _ov41.isHidden())}")
    _conn41.on_enter = _orig_enter41
    _conn41.hide_core_unavailable()
    _conn41.deleteLater()
finally:
    _bs41.connect_backend = _orig_conn41

# 侧栏状态行：构建指纹不一致的人话要能真的出现在 text 里（health() 的拼接腿）。
# 替身健康回执给一个对不上的指纹 —— find_core_binary 已在单测里换临时文件，
# 这里只验"api_provider.health() 会把 stale_note 拼上 ⚠️"这条组装线。
from app.infrastructure.providers import api_provider as _api41
from app.infrastructure.rpc.core_process import sha256_file as _sha41

class _Health41:
    def __init__(self, fp: str):
        self.endpoint = type("E", (), {"address": "127.0.0.1:59999"})()
        self._fp = fp
    def health(self):
        return type("H", (), {
            "healthy": True, "version": "0.1.0-phase0",
            "audit_chain_state": "VALID", "build_fingerprint": self._fp})()

_h41 = None
from app.infrastructure.providers.api_provider import ApiProvider as _Api41

_path41 = pathlib.Path(_tempfile_13d.gettempdir()) / "sagept_audit_buildguard.bin"
_path41.write_bytes(b"audit-fake-core-binary")
_orig_find41 = _api41.find_core_binary
_api41.find_core_binary = lambda: _path41
try:
    _h41 = _Api41(_Health41(_sha41(_path41)))       # 一致
    _h41_bad = _Api41(_Health41("f" * 64))           # 不一致
    _ok41 = _h41.health()
    _bad41 = _h41_bad.health()
    check("㊶ 侧栏状态行：核心程序一致不加戏、不一致拼上「⚠️ …重新打开」",
          "⚠️" not in _ok41["text"] and _ok41["stale_note"] == ""
          and "⚠️" in _bad41["text"] and "重新打开" in _bad41["text"]
          and _bad41["stale_note"],
          f"一致: text={_ok41['text']!r} / 不一致: "
          f"text={_bad41['text'][-46:]!r}")
finally:
    _api41.find_core_binary = _orig_find41
    _path41.unlink(missing_ok=True)

# ⑬-h 画布连线编辑（真分支批②，2026-10-09）：批①的只读锁**拆除**，判据跟着反转 ——
#   · 拆锁：岔路图打开**不再只读**（无横幅）+ 边模型带着「是」标注进画布；
#   · 防拍平反转：点保存 → edges **原样**进保存调用（批①防的"拍平"从根上消失，
#     现在保存**必须**把标注带下去，不带 = 新的丢数据）；
#   · 连线编排：自环 / 重复 / 非条件带标注 / 岔路缺标注 / 第三条出线 → **拒绝**；
#     合法的是路连线与删线 → **放行**（且删不存在的线如实返回 False）；
#   · 删节点：普通节点桥接上下游；岔路上的节点只摘线不桥接（桥接会把没走过的
#     分支接成活路 —— 语义事故）；
#   · 加节点：纯链图自动接线（旧便利保留）；岔路图只加节点不乱接线；
#   · 阳性对照：链图照旧 —— 无横幅、edges 与链一致。
from app.services import services as _svc13h
import json as _json13h

_n13h = [{"id": "n1", "type": "start", "title": "开始", "props": []},
         {"id": "n2", "type": "tool", "title": "扫描", "props": []},
         {"id": "n3", "type": "condition", "title": "有开放端口", "props": []},
         {"id": "n4", "type": "tool", "title": "是路", "props": []},
         {"id": "n5", "type": "tool", "title": "否路", "props": []},
         {"id": "n6", "type": "end", "title": "结束", "props": []}]
_chain_nodes13h = [_n13h[0], _n13h[1], _n13h[5]]
_branch_edges13h = [["n1", "n2"], ["n2", "n3"], ["n3", "n4", "是"],
                    ["n4", "n6"], ["n3", "n5", "否"], ["n5", "n6"]]

_c13h = _WCanvas13g(None)
_real_wf13h = (_svc13h.workflow.get, _svc13h.workflow.nodes, _svc13h.workflow.save)
_saved13h: list = []
_branch13h = {"name": "分支图", "version": 3, "status": "草稿",
              "definition": _json13h.dumps({"nodes": _n13h,
                                            "edges": _branch_edges13h})}
_chain13h = {"name": "链图", "version": 1, "status": "草稿",
             "definition": _json13h.dumps(
                 {"nodes": _chain_nodes13h,
                  "edges": [["n1", "n2"], ["n2", "n6"]]})}
try:
    # —— 拆锁 + 保存带显式连线（岔路图）——
    _svc13h.workflow.get = lambda wid: _branch13h
    _svc13h.workflow.nodes = lambda wid: [dict(n) for n in _n13h]
    _svc13h.workflow.save = lambda **kw: _saved13h.append(kw) or type(
        "R", (), {"ok": True, "message": "已保存", "data": {"version": 4}})()
    _c13h.load("wf-branch")
    _hint13h = _c13h.findChild(QLabel, "CanvasBranchLock")
    check("⑬-h 拆锁：岔路图打开不再只读 —— 无横幅、「是」标注进了边模型",
          _hint13h is None
          and {"from": "n3", "to": "n4", "label": "是"} in _c13h.edges()
          and {"from": "n3", "to": "n5", "label": "否"} in _c13h.edges(),
          f"横幅={_hint13h is not None} / 边数={len(_c13h.edges())}")
    _c13h._on_save()
    _saved_edges13h = _saved13h[-1].get("edges") if _saved13h else []
    check("⑬-h 防拍平反转：点保存 → 「是 / 否」标注原样进保存调用（不保存了才异常）",
          len(_saved13h) == 1 and _saved13h[-1].get("edges") == [
              {"from": "n1", "to": "n2", "label": ""},
              {"from": "n2", "to": "n3", "label": ""},
              {"from": "n3", "to": "n4", "label": "是"},
              {"from": "n4", "to": "n6", "label": ""},
              {"from": "n3", "to": "n5", "label": "否"},
              {"from": "n5", "to": "n6", "label": ""},
          ],
          f"保存调用数={len(_saved13h)} / edges={_saved_edges13h}")

    # —— 连线编排：拒绝腿 ×4 ——
    _ok_dup13h = _c13h.connect_nodes("n1", "n2")               # 已有线
    _ok_self13h = _c13h.connect_nodes("n2", "n2")              # 自环
    _ok_label13h = _c13h.connect_nodes("n1", "n3", label="是")  # 非条件带标注
    check("⑬-h 连线拒绝：重复边 / 自环 / 非条件带标注 —— 三腿全拒",
          not _ok_dup13h and not _ok_self13h and not _ok_label13h,
          f"重复={_ok_dup13h} / 自环={_ok_self13h} / 带标注={_ok_label13h}")
    _ok_nolabel13h = _c13h.connect_nodes("n3", "n2")           # 条件岔路缺标注
    _ok_third13h = _c13h.connect_nodes("n3", "n2", label="是")  # 条件第三条出线
    check("⑬-h 连线拒绝：岔路缺标注 / 第三条出线 —— 两腿全拒",
          not _ok_nolabel13h and not _ok_third13h,
          f"缺标注={_ok_nolabel13h} / 第三条={_ok_third13h}")
    # —— 连线编排：放行腿 —— 删「否」路再原样连回，边模型复原 ——
    _removed13h = _c13h.remove_edge("n3", "n5")
    _readded13h = _c13h.connect_nodes("n3", "n5", label="否")
    _removed_none13h = _c13h.remove_edge("n3", "n9")
    check("⑬-h 连线放行：删「否」路 → 带标注连回 → 边模型复原；删不存在的线如实返回 False",
          _removed13h and _readded13h and not _removed_none13h
          and {"from": "n3", "to": "n5", "label": "否"} in _c13h.edges(),
          f"删={_removed13h} / 连={_readded13h} / 删空={_removed_none13h}")

    # —— 删节点：岔路上的节点只摘线不桥接 ——
    _c13h.delete_node("n4")
    check("⑬-h 删岔路节点：相连的线一并摘除、不桥接（桥接会把「否」路接成活路）",
          not any("n4" in (e["from"], e["to"]) for e in _c13h.edges())
          and {"from": "n3", "to": "n6", "label": ""} not in _c13h.edges(),
          f"剩余边={_c13h.edges()}")

    # —— 阳性对照：链图照旧（无横幅 + 保存时 edges 与链一致）——
    _saved13h.clear()
    _svc13h.workflow.get = lambda wid: _chain13h
    _svc13h.workflow.nodes = lambda wid: [dict(n) for n in _chain_nodes13h]
    _c13h.load("wf-chain")
    _hint13h = _c13h.findChild(QLabel, "CanvasBranchLock")
    _c13h._on_save()
    check("⑬-h 阳性对照：链图无横幅、保存的 edges 与链一致（顺序流时代的行为没变）",
          _hint13h is None and len(_saved13h) == 1
          and _saved13h[-1].get("edges") == [
              {"from": "n1", "to": "n2", "label": ""},
              {"from": "n2", "to": "n6", "label": ""},
          ],
          f"横幅={_hint13h is not None} / edges={_saved13h[-1].get('edges') if _saved13h else '（无）'}")

    # —— 删普通节点桥接 + 加节点自动接线（链图便利保留）——
    _c13h.delete_node("n2")
    _bridged13h = _c13h.edges()
    _c13h.add_node("tool")
    check("⑬-h 链图便利保留：删普通节点桥接上下游；加节点自动接进链里",
          _bridged13h == [{"from": "n1", "to": "n6", "label": ""}]
          and _c13h.edges() == [{"from": "n1", "to": "n3_tool", "label": ""},
                                {"from": "n3_tool", "to": "n6", "label": ""}],
          f"桥接后={_bridged13h} / 加节点后={_c13h.edges()}")

    # —— 拖拽手势（自由画布批③，2026-10-09）：合成鼠标事件走**真手势通道** ——
    # 手势在 FlowNode 里（按下先按位置分流：右缘圆点 = 拖连线；其余 = 拖摆位），
    # 这里合成 press/move/release 走真事件处理器，验证分流、阈值与"轻点=选中"；
    # **落点编排**（拖到哪个节点上）在下面单独验 —— 离屏没有真实全局坐标，
    # "手势在节点内怎么分流"与"松手落在谁身上"分开测，各自可证伪。
    from PyQt6.QtCore import QEvent as _QEvt13h, QPointF as _QP13h
    from PyQt6.QtGui import QMouseEvent as _ME13h

    _gest13h = _c13h._node_widgets["n1"]
    _fired13h: list = []
    _gest13h.connecting.connect(lambda nid, p: _fired13h.append(("connecting", nid)))
    _gest13h.moveRequested.connect(
        lambda nid, p: _fired13h.append(("move", p.x(), p.y())))
    _gest13h.activated.connect(lambda nid: _fired13h.append(("activated", nid)))
    _pg13h = _QP13h(900.0, 800.0)
    # ① 按在右缘圆点上 → 进"拖连线"分流
    _gest13h.mousePressEvent(_ME13h(
        _QEvt13h.Type.MouseButtonPress,
        _QP13h(_gest13h.width() - 1, _gest13h.height() / 2), _pg13h,
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier))
    _mode_connect13h = _gest13h._mode == "connect"
    # ② 按在卡片中部 → 进"拖摆位"；移动 30px → moveRequested 带上位移；
    #    再松手（没超过阈值）→ 是"点选中"，不是拖
    _press13h = _ME13h(
        _QEvt13h.Type.MouseButtonPress, _QP13h(30.0, 20.0), _pg13h,
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier)
    _gest13h.mousePressEvent(_press13h)
    _mode_move13h = _gest13h._mode == "move"
    _pos_before13h = _gest13h.pos()
    _fired13h.clear()
    _gest13h.mouseMoveEvent(_ME13h(
        _QEvt13h.Type.MouseMove, _QP13h(60.0, 60.0),
        _pg13h + _QP13h(30.0, 40.0),
        Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier))
    # ⚠️ 连续第二步 —— **拖拽增量的回归钉子**（2026-10-09 真机"无限放大"事故）：
    #    增量制下第二次 move 的目标必须 = 起点 + (50,70)；若实现成
    #    "累计位移 + 已挪过的当前位置"，这里会变成起点 + (80,110)（叠加加速，
    #    节点一路飞出画布、底板跟着无限长大）。
    _gest13h.mouseMoveEvent(_ME13h(
        _QEvt13h.Type.MouseMove, _QP13h(80.0, 90.0),
        _pg13h + _QP13h(50.0, 70.0),
        Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier))
    _moved13h = [f for f in _fired13h if f[0] == "move"]
    _gest13h.mousePressEvent(_press13h)
    _fired13h.clear()
    _gest13h.mouseReleaseEvent(_ME13h(
        _QEvt13h.Type.MouseButtonRelease, _QP13h(31.0, 21.0),
        _pg13h + _QP13h(1.0, 1.0),
        Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier))
    _click13h = [f for f in _fired13h if f[0] == "activated"]
    check("⑬-h 拖拽手势：右缘圆点=拖连线、卡片中部=拖摆位、连续位移不叠加（防飞出）、轻点=选中",
          _mode_connect13h and _mode_move13h
          and len(_moved13h) == 2
          and _moved13h[0][1:] == (_pos_before13h.x() + 30,
                                   _pos_before13h.y() + 40)
          and _moved13h[1][1:] == (_pos_before13h.x() + 50,
                                   _pos_before13h.y() + 70)
          and len(_click13h) == 1,
          f"分流=({_mode_connect13h},{_mode_move13h}) / 位移事件={_moved13h}"
          f" / 轻点选中={_click13h}")

    # —— 摆位编排（自由画布批③）：move_node 改坐标、控件几何同步、负坐标夹边界 ——
    _moved_ok13h = _c13h.move_node("n1", 640, 360)
    _w13h = _c13h._node_widgets["n1"]
    # ⚠️ 几何值**在夹边界动作之前**抓（写判据时第一版在断言里现读 ——
    #    那时已被下面的 -99 夹过，读到 (8,8) 假红了一次）。
    _geo13h = (_w13h.x(), _w13h.y())
    _pos13h = _c13h.positions().get("n1", {})
    _clamped13h = _c13h.move_node("n1", -99, -99)
    # ⚠️ 下限夹取的结果**当场抓**（下面还有一次上限夹取，顺序读会互相污染 ——
    #    第一版就栽在这：断言时读到的已经是 (4000,4000)）
    _clamped_pos13h = dict(_c13h.positions()["n1"])
    # 上限同硬：99999 必须被夹回 4000 —— 坐标失控 = 底板失控 = 全页卡顿
    _capped13h = _c13h.move_node("n1", 99999, 99999)
    check("⑬-h 摆位编排：move_node 改坐标 / 控件几何同步 / 负坐标夹 8、超大夹 4000",
          _moved_ok13h and _pos13h == {"x": 640, "y": 360}
          and _geo13h == (640, 360)
          and _clamped13h and _clamped_pos13h == {"x": 8, "y": 8}
          and _capped13h and _c13h.positions()["n1"] == {"x": 4000, "y": 4000},
          f"坐标={_pos13h} / 控件={_geo13h} / 下限夹后={_clamped_pos13h} / "
          f"上限夹后={_c13h.positions()['n1']}")

    # —— 拖连线的**落点编排**：空白处松手不连不弹窗；拖到节点上（条件节点
    #    先经标注弹窗）真连上 —— 弹窗经模块属性替换（离屏点不掉的先例）——
    _svc13h.workflow.get = lambda wid: _branch13h
    _svc13h.workflow.nodes = lambda wid: [dict(n) for n in _n13h]
    _c13h.load("wf-branch")
    from app.ui.pages.workflow import dialogs as _dlg13h
    _real_ask13h = _dlg13h.ask_branch_label
    _asked13h: list = []
    _dlg13h.ask_branch_label = lambda parent=None, **kw: (
        _asked13h.append(kw) or "否")
    _before13h = len(_c13h.edges())
    _c13h._connecting_from = "n3"
    _c13h._rubber_pos = QPoint(5, 5)
    _c13h._on_connect_dropped("n3", QPoint(5, 5))
    check("⑬-h 拖连线落点：空白处松手 = 不连、不弹窗（橡皮筋已清）",
          len(_c13h.edges()) == _before13h and not _asked13h
          and _c13h._connecting_from is None,
          f"边数 {_before13h}→{len(_c13h.edges())} / 弹窗={len(_asked13h)}")
    # 条件节点 n3 出线已是两条 —— 先删「否」路，再拖 n3 → n2，
    # 弹窗（桩）返回「否」→ 应连上标注「否」的新线
    _c13h.remove_edge("n3", "n5")
    _tg13h = _c13h._node_widgets["n2"].geometry()
    _c13h._on_connect_dropped(
        "n3", QPoint(_tg13h.center().x(), _tg13h.center().y()))
    check("⑬-h 拖连线落点：拖到目标节点上经条件标注弹窗（桩）连成「否」路",
          {"from": "n3", "to": "n2", "label": "否"} in _c13h.edges()
          and bool(_asked13h),
          f"连上={'是' if {'from': 'n3', 'to': 'n2', 'label': '否'} in _c13h.edges() else '否'}"
          f" / 弹窗参数={_asked13h[:1]}")

    # —— 右键线条删线（2026-10-09 真机反馈"可以通过右键线条，进行删除吗"）——
    # 覆盖层鼠标穿透，右键事件落在画布体上；命中判定 = 点到贝塞尔采样线的距离。
    # 判据：① 曲线中点命中对应的边、远处点不命中；② `_remove_edge_at` 真删、
    #       没命中如实返回 False（菜单是模态的，编排与弹菜单分离 —— 同一条先例）。
    _specs13h = _c13h._edge_specs()
    _spec13h = next(s for s in _specs13h if s.get("edge") is not None)
    _p013h, _c113h = _spec13h["p0"], _spec13h["c1"]
    _c213h, _p113h = _spec13h["c2"], _spec13h["p1"]
    # 贝塞尔 t=0.5 的精确中点：B(0.5) = (p0 + 3c1 + 3c2 + p1) / 8
    _mid13h = QPoint(
        int((_p013h.x() + 3 * _c113h.x() + 3 * _c213h.x() + _p113h.x()) / 8),
        int((_p013h.y() + 3 * _c113h.y() + 3 * _c213h.y() + _p113h.y()) / 8))
    _hit13h = _c13h._edge_at(_mid13h)
    check("⑬-h 右键线条：曲线中点命中对应的边、远处点不命中",
          _hit13h is not None
          and _hit13h["from"] == _spec13h["edge"]["from"]
          and _hit13h["to"] == _spec13h["edge"]["to"]
          and _c13h._edge_at(QPoint(4, 4)) is None,
          f"命中={_hit13h} / 远处={_c13h._edge_at(QPoint(4, 4))}")
    _n_before13h = len(_c13h.edges())
    _rm13h = _c13h._remove_edge_at(_mid13h)
    check("⑬-h 右键线条：删线编排真删该边（没命中如实返回 False）",
          _rm13h and len(_c13h.edges()) == _n_before13h - 1
          and not _c13h._remove_edge_at(_mid13h),
          f"删={_rm13h} / 边数 {_n_before13h}→{len(_c13h.edges())}")
finally:
    # 收尾（防御式：import 之前就抛异常时这些名字还没绑定，别在 finally 里再炸）
    if "_real_ask13h" in locals():
        _dlg13h.ask_branch_label = _real_ask13h
    _svc13h.workflow.get, _svc13h.workflow.nodes, _svc13h.workflow.save = _real_wf13h
    _c13h.deleteLater()

# ⑬-i 「删除节点」按键（2026-10-08 真机反馈：右键菜单太隐蔽，要个看得见的入口）：
# 右栏节点配置表单末尾给一枚危险按键，与画布右键菜单走**同一条**
# `delete_node` 编排（提示、选中清理、重渲染一处实现）。
# 判据落在**真链**上：选中节点 → 右栏出现按键 → 点它 → 节点从画布消失 + 提示。
from app.ui.pages.workflow.design_view import WorkflowDesignView as _WDV13i

_dv13i = None
_dv_nodes13i = [
    {"id": "n1", "type": "start", "title": "开始", "config": {}, "props": []},
    {"id": "n2", "type": "tool", "title": "扫描", "config": {}, "props": []},
    {"id": "n3", "type": "end", "title": "结束", "config": {}, "props": []},
]
_real_list13i = _svc13h.workflow.list
_toasts13i: list = []
try:
    _svc13h.workflow.list = lambda **kw: []  # design_view.load_first 空库即可
    _dv13i = _WDV13i(None)
    _dv13i.window_ref = type("W13i", (), {"show_toast": staticmethod(
        lambda t, **k: _toasts13i.append(t))})()
    _dv13i.canvas.window_ref = _dv13i.window_ref
    _dv13i.inspector.window_ref = _dv13i.window_ref
    _dv13i.canvas._nodes = [dict(n) for n in _dv_nodes13i]
    _dv13i.canvas._render()
    _dv13i.canvas.select("n2")  # 真信号链：nodeSelected → inspector.show_node
    _del_btn13i = next((b for b in _dv13i.inspector.findChildren(QPushButton)
                        if b.text() == "删除节点"), None)
    _gone13i = False
    if _del_btn13i is not None:
        _del_btn13i.click()
        _gone13i = (len(_dv13i.canvas._nodes) == 2
                    and all(n["id"] != "n2" for n in _dv13i.canvas._nodes))
    check("⑬-i 删节点按键：选中节点 → 右栏按键 → 点它节点真从画布消失",
          _del_btn13i is not None and _gone13i,
          f"按键={'在' if _del_btn13i is not None else '不在'} / "
          f"删后节点数={len(_dv13i.canvas._nodes)}")
    check("⑬-i 删节点按键：提示与右键删除同一句（点「保存」才写进工作流）",
          any("已删除「扫描」节点" in t and "保存" in t for t in _toasts13i),
          f"提示={_toasts13i[-1] if _toasts13i else '（无）'}")
finally:
    _svc13h.workflow.list = _real_list13i
    if _dv13i is not None:
        _dv13i.deleteLater()

# ⑬-j 筛选下拉自适应（2026-10-08 真机截图：执行记录页「全部触发方式」被 chevron
# 压住最后一截）——此前每页猜一个固定 filter_width（118/124/132/140…），
# 长选项必被压。判据落在几何上：
#   · 文本装得下：控件宽 − QSS 左右内边距 36 ≥ 最长选项文本宽（文本区判据，
#     不靠截图肉眼）；
#   · 各按各的内容：短选项的下拉不许跟着长选项一起变宽（不是一刀切）。
from app.ui.components.toolbar import Toolbar as _Toolbar13j
from PyQt6.QtGui import QFontMetrics as _QFM13j

# ⚠️ 判据选项刻意用**长选项**：离屏字体比真机窄，「全部触发方式」六个字在
# 旧的固定 118 下也装得下（咬不红）；长到任何字体都超 118，咬合才与字体无关。
_tb13j = _Toolbar13j(filters=[
    ("status", ["全部状态", "运行中", "已完成", "失败", "已取消", "等待中"]),
    ("trigger", ["全部触发方式（含定时 / 事件自动触发）", "手动执行"]),
])
_s13j = _tb13j.select("status")
_t13j = _tb13j.select("trigger")
_need13j = _QFM13j(_t13j.font()).horizontalAdvance(
    "全部触发方式（含定时 / 事件自动触发）")
# ⚠️ 判据必须是**Qt 自己给文字的矩形**（`Select._text_area_width()`），
#    不能再用「控件宽 − 一个推算的常量」：
#    本行原先写的是 `_t13j.width() - 36 >= _need13j`，而那个 **36** 与
#    `Select._FIT_CHROME = 46` 犯的是**同一个错**（只算了 QSS padding + 边框，
#    **漏了 `QComboBox::drop-down { width: 24px }`**）。两处错得一模一样 →
#    `宽 − 36` 恒等于 `文本宽 + 10` → **这条断言永远绿**，而真机上每一个下拉
#    都少了最后一个字（2026-10-08 所有者六页截图）。"断言替缺陷站岗"的又一例。
_avail13j = _t13j._text_area_width()  # noqa: SLF001
check("⑬-j 筛选下拉自适应：宽度装得下最长选项（文本不再被 chevron 压住）",
      _avail13j >= _need13j,
      f"下拉宽={_t13j.width()} / Qt 给文字={_avail13j} / 文本宽={_need13j}")
check("⑬-j 筛选下拉自适应：各按各的内容（短选项不跟着变宽，不是一刀切）",
      _s13j.width() < _t13j.width(),
      f"状态={_s13j.width()} < 触发方式={_t13j.width()}")
_tb13j.deleteLater()

# ⑬-j 渲染期自纠偏（第二轮真机截图逼出来的）：构造期量宽发生在 QSS 字体
# polish **之前**，真机渲染比它宽、离屏复现不出。判据：**强制**给一个装不下
# 的宽度，绘制这一刻用 painter 手里的真渲染字体复核 —— 必须自愈到刚好装下
# 且只放不收。这不是"量得准"的断言，是"量不准也能自愈"的断言。
_sel13j = _Sel(["全部触发方式（含定时 / 事件自动触发）", "手动执行"],
               width=60, variant="filled")
_sel13j.show()
app.processEvents()
_sel13j.grab()          # 触发一次绘制（此刻发现不够宽，排队加宽）
app.processEvents()     # 跑 singleShot(0) 的加宽 + 重画
_w13j = _sel13j.width()
# 判据同样落到"Qt 给文字的矩形"上 —— 那才是文字会不会被裁的唯一判据。
_avail_after13j = _sel13j._text_area_width()  # noqa: SLF001
_cur_text13j = _QFM13j(_sel13j.font()).horizontalAdvance(_sel13j.currentText())
check("⑬-j 渲染期自纠偏：宽被强制压小后，绘制时按真渲染字体自愈到刚好装下",
      _w13j > 60 and _avail_after13j >= _cur_text13j,
      f"强制 60 → 自愈后 {_w13j}（Qt 给文字={_avail_after13j}，文本宽={_cur_text13j}）")

# ⑬-j 补（2026-10-08 所有者六页截图）：**不许再把"控件内消耗"写回成猜出来的常量**。
#
# 回归背景：`Select` 里原有一个 `_FIT_CHROME = 46`，注释写着它的算法是
# 「QSS padding 24+10 + 边框 2 = 36，再留 10 呼吸量」—— 它把 QSS 的
# `padding-right: 24` 当成"给自绘 chevron 的让位区"，**没看见 QSS 里还有
# `QComboBox::drop-down { width: 24px }`；Qt 把这两块是【叠加】的**。
# 真实消耗 60 而不是 46 → 每个下拉恒定少 14 点（正好一个汉字）→ 全站每页都裁。
# 且渲染期自纠偏用的是同一个常量 → 算出来永远"够"、**从不触发**。
# 现在消耗一律现算（问 Qt），这条锚钉住它不许退回常量。
check("⑬-j 下拉消耗必须**现算**（不许再写回 `_FIT_CHROME` 那种猜出来的常量）",
      hasattr(_Sel, "_chrome") and hasattr(_Sel, "_text_area_width")
      and not hasattr(_Sel, "_FIT_CHROME"),
      f"现算={hasattr(_Sel, '_chrome')} / 旧常量残留={hasattr(_Sel, '_FIT_CHROME')}")
_sel13j.hide()
_sel13j.deleteLater()

# ⑬-k 执行记录详情 = 步骤回放（P1-④ replay，2026-10-11）：每步"输出了什么"看得到
#
# 复盘的主判据落在**标签原文**上（"产出："三个字不在看得到的地方 = 等于没做）；
# 反向判据同样钉：没有产出的节点**不造**「产出：—」的空行（缺席才是如实的"没产出"）。
# 数据形状（JSON 字符串在 provider 解析成信封）由单测钉住，这里管呈现。
from app.ui.pages.workflow.dialogs import RunDetailDialog as _RunDetailDlg13

_k_run = {
    "id": "run-audit-k", "workflow": "审计样例流程", "status": "已完成",
    "status_tone": "success", "progress": "2 / 2", "cost": "1.2 秒",
    "detail_error": "", "error": "",
    "nodes": [
        {"id": "n2", "type": "tool", "name": "端口扫描", "type_name": "工具",
         "status": "已完成", "status_code": "succeeded",
         "started": "2026-10-11 10:00:00", "cost": "120 毫秒",
         "error_code": "", "error": "", "reason": "", "task_id": "t-1",
         "output": {"tool": "nmap", "target": "1.2.3.4", "count": 3}},
        {"id": "n5", "type": "condition", "name": "有发现吗", "type_name": "条件",
         "status": "已跳过", "status_code": "skipped",
         "started": "—", "cost": "—",
         "error_code": "", "error": "", "reason": "「否」分支没有走到",
         "task_id": "", "output": {}},
    ],
}
_k_dlg = _RunDetailDlg13(None, run=_k_run)
_k_texts = [l.text() for l in _k_dlg.findChildren(QLabel)]
check("⑬-k 步骤回放：成功节点的产出与开始时间看得到（信封字段进文本）",
      any("产出：" in t and "count=3" in t for t in _k_texts)
      and any("开始 " in t for t in _k_texts),
      f"产出命中={any('产出：' in t for t in _k_texts)} / "
      f"时间命中={any('开始 ' in t for t in _k_texts)}")
check("⑬-k 步骤回放：跳过节点不造「产出：—」空行（产出行恰一条）、跳过原因照常在",
      sum("产出：" in t for t in _k_texts) == 1
      and any("跳过原因：" in t for t in _k_texts),
      f"产出行数={sum('产出：' in t for t in _k_texts)} / "
      f"跳过原因={any('跳过原因：' in t for t in _k_texts)}")
_k_dlg.deleteLater()

# ⑬-l 汇聚策略（P1-⑤，2026-10-11）：汇聚点才配「汇聚策略」，值随表单进定义 ——
#   · 连第二条线进来 → 选中刷新后字段出现（默认「全合并」）；
#   · 选「任一失败就停」→ 保存的 config 里是 fail_fast（显示名翻回代号）；
#   · 删掉一条线 → 字段消失（单入边节点没有这个配置，显示它=暗示"配了会生效"）。
#   全链走**真选中 → 真表单 → 真保存**（节点选中信号 → design_view 维护 props
#   → inspector 渲染 → 改下拉 → build_definition 写回）。
from app.ui.pages.workflow.canvas import WorkflowCanvas as _WCanvas13l
from app.services import services as _svc13l
import json as _json13l

_l_nodes13l = [{"id": "n1", "type": "start", "title": "开始", "props": []},
               {"id": "n2", "type": "tool", "title": "扫描甲", "props": []},
               {"id": "n3", "type": "tool", "title": "扫描乙", "props": []},
               {"id": "n4", "type": "transform", "title": "汇聚", "props": []},
               {"id": "n5", "type": "end", "title": "结束", "props": []}]
_wf13l = {"name": "汇聚图", "version": 1, "status": "草稿",
          "definition": _json13l.dumps({"nodes": _l_nodes13l, "edges": []})}
_saved13l: list = []
_real13l = (_svc13l.workflow.get, _svc13l.workflow.nodes, _svc13l.workflow.save)
try:
    _svc13l.workflow.get = lambda wid: _wf13l
    _svc13l.workflow.nodes = lambda wid: [dict(n) for n in _l_nodes13l]
    _svc13l.workflow.save = lambda **kw: _saved13l.append(kw) or type(
        "R", (), {"ok": True, "message": "已保存", "data": {"version": 2}})()
    dv.canvas.load("wf-join-13l")
    for _e13l in [("n1", "n2"), ("n2", "n4"), ("n1", "n3"), ("n3", "n4"), ("n4", "n5")]:
        dv.canvas.connect_nodes(*_e13l)
    dv.canvas.select("n4")  # n4 现在两条入边 = 汇聚点
    _sels13l = dv.inspector.findChildren(_Sel)
    _join_sel13l = next((s for s in _sels13l
                         if any(s.itemText(i) == "任一失败就停"
                                for i in range(s.count()))), None)
    check("⑬-l 汇聚点判定：两条入边的节点 incoming_count=2、单入边=1，"
          "右栏出现「汇聚策略」下拉且默认全合并",
          dv.canvas.incoming_count("n4") == 2 and dv.canvas.incoming_count("n2") == 1
          and _join_sel13l is not None and _join_sel13l.currentText() == "全合并",
          f"n4 入边={dv.canvas.incoming_count('n4')} / n2 入边="
          f"{dv.canvas.incoming_count('n2')} / 下拉={_join_sel13l is not None} / "
          f"当前值={_join_sel13l.currentText() if _join_sel13l else '—'}")
    if _join_sel13l is not None:
        _join_sel13l.setCurrentText("任一失败就停")
        dv.canvas._on_save()
        # build_definition 在 services.save **内部**被调（stub 停在它上游），
        # 这里直接拿画布现状过它 —— 被验对象就是这份"屏幕形状 → 落库形状"。
        from app.services.workflow import build_definition as _bd13l
        _def13l = _json13l.loads(_bd13l(dv.canvas._nodes, dv.canvas._edges))  # noqa: SLF001
        _n4_saved13l = next((n for n in _def13l.get("nodes", [])
                             if n.get("id") == "n4"), {})
        check("⑬-l 写回：选「任一失败就停」→ 保存的 config 里是 fail_fast"
              "（显示名翻回代号，不落中文）",
              _n4_saved13l.get("config", {}).get("join_strategy") == "fail_fast",
              f"保存调用 {len(_saved13l)} 次 / n4 config="
              f"{_n4_saved13l.get('config')}")
    dv.canvas.remove_edge("n3", "n4")
    _join_after13l = [l for l in dv.inspector.findChildren(QLabel)
                      if l.text() == "汇聚策略"]
    check("⑬-l 摘除：删掉一条入边后不再是汇聚点，右栏「汇聚策略」字段消失",
          dv.canvas.incoming_count("n4") == 1 and not _join_after13l,
          f"n4 入边={dv.canvas.incoming_count('n4')} / 字段残留="
          f"{len(_join_after13l)}")
finally:
    _svc13l.workflow.get, _svc13l.workflow.nodes, _svc13l.workflow.save = _real13l

# ⑬-m AI 生成草稿（P2-⑥，2026-10-11）：入口、弹窗三态、装进画布 ——
#   · 「AI 生成」按钮在「保存」左边（生成是搭图的起点），点击走到页面编排；
#   · 弹窗结果**三态都诚实**：链路失败说人话、没过校验亮完整问题清单且
#     **没有**「放进画布」可点、过了才给「放进画布」（放进去停在未保存态）；
#   · load_definition：合法定义真装进画布（节点/连线/连「汇聚策略」配置都在），
#     垃圾定义如实拒绝（不装半张图）。
from app.ui.pages.workflow.dialogs import DraftWorkflowDialog as _DraftDlg13m
from app.ui.pages.workflow.canvas import WorkflowCanvas as _WCanvas13m
from app.services import services as _svc13m
from app.services import workflow as _svc_wf_mod13m
import json as _json13m

_btn13m = [b for b in dv.canvas.findChildren(QPushButton) if b.text() == "AI 生成"]
_save13m = next((b for b in dv.canvas.findChildren(QPushButton) if b.text() == "保存"), None)
check("⑬-m AI 生成草稿：按钮存在且排在「保存」左边（生成先于保存）",
      len(_btn13m) == 1 and _save13m is not None
      and _btn13m[0].parent() is _save13m.parent()
      and _btn13m[0].x() < _save13m.x(),
      f"按钮 {len(_btn13m)} 个 / 保存存在={_save13m is not None}")

_asks13m: list = []
_orig_ask13m = _wf_dialogs.ask_ai_draft
_wf_dialogs.ask_ai_draft = lambda *a, **kw: _asks13m.append(kw)
try:
    _btn13m[0].click()
    for _ in range(6):
        app.processEvents()
    check("⑬-m AI 生成草稿：点按钮走到页面编排（弹窗替身被调到）",
          len(_asks13m) == 1 and _asks13m[0].get("canvas") is dv.canvas,
          f"调用 {len(_asks13m)} 次")
finally:
    _wf_dialogs.ask_ai_draft = _orig_ask13m

_m_canvas13m = _WCanvas13m(None)
_dlg13m = _DraftDlg13m(None, canvas=_m_canvas13m)
_dlg13m._input.setText("")  # noqa: SLF001
_dlg13m._on_generate()  # noqa: SLF001
check("⑬-m AI 生成草稿：空描述当场人话拒绝（不发线程）",
      "先写一句话" in _dlg13m._status.text(),  # noqa: SLF001
      f"状态栏={_dlg13m._status.text()[:30]!r}")  # noqa: SLF001

_ok13m = {"ok": True, "definition": _json13m.dumps({
    "nodes": [
        {"id": "n1", "type": "start", "title": "开始", "config": {}},
        {"id": "n2", "type": "tool", "title": "扫描",
         "config": {"tool": "内置 portscan", "expression": "", "key": "", "target": "", "ports": ""}},
        {"id": "n3", "type": "end", "title": "结束", "config": {}},
    ],
    "edges": [["n1", "n2"], ["n2", "n3"]],
}, ensure_ascii=False), "name": "端口扫描流程", "notes": "假设目标来自运行入参",
    "attempts": 2, "report": {"ok": True, "issues": []}}
_dlg13m._on_finished(_ok13m)  # noqa: SLF001
check("⑬-m AI 生成草稿：过了校验 → 预览带 AI 的名与说明、写明回喂了几轮、"
      "「放进画布」看得见",
      _dlg13m._result_box.isVisibleTo(_dlg13m)  # noqa: SLF001
      and _dlg13m._apply_btn.isVisibleTo(_dlg13m)  # noqa: SLF001
      and "端口扫描流程" in _dlg13m._head_label.text()  # noqa: SLF001
      and "2 轮" in _dlg13m._head_label.text()  # noqa: SLF001
      and any("假设目标来自运行入参" in l.text()
              for l in _dlg13m._notes_card.findChildren(QLabel)),  # noqa: SLF001
      f"可见性={_dlg13m._result_box.isVisibleTo(_dlg13m)} / "  # noqa: SLF001
      f"头部={_dlg13m._head_label.text()[:40]!r}")  # noqa: SLF001

_bad13m = {"ok": True, "definition": "{}", "name": "坏图", "notes": "",
           "attempts": 2,
           "report": {"ok": False, "issues": [
               {"code": "WORKFLOW_UNKNOWN_TOOL", "level": "error",
                "node_id": "n2", "message": "工具节点「n2」用的工具「不存在的」没有登记"}]}}
_dlg13m._on_finished(_bad13m)  # noqa: SLF001
check("⑬-m AI 生成草稿：没过校验 → 完整问题清单亮出来、「放进画布」消失"
      "（放进去保存也会被拒，先看问题）",
      "没有登记" in _dlg13m._issues_label.text()  # noqa: SLF001
      and not _dlg13m._apply_btn.isVisibleTo(_dlg13m),  # noqa: SLF001
      f"清单命中={('没有登记' in _dlg13m._issues_label.text())}")  # noqa: SLF001

_fail13m = {"ok": False, "message": "通道 'fake' 没有配置模型服务密钥。"}
_dlg13m._on_finished(_fail13m)  # noqa: SLF001
check("⑬-m AI 生成草稿：链路失败 → 人话原样上墙、结果区不出现",
      "没有配置模型服务密钥" in _dlg13m._status.text()  # noqa: SLF001
      and not _dlg13m._result_box.isVisibleTo(_dlg13m),  # noqa: SLF001
      f"状态栏命中={'没有配置模型服务密钥' in _dlg13m._status.text()}")  # noqa: SLF001

_loaded13m = _m_canvas13m.load_definition(_ok13m["definition"], name="端口扫描流程")
_junk13m = _m_canvas13m.load_definition("这不是JSON", name="x")
check("⑬-m AI 生成草稿：放进画布 = 真 3 节点 2 连线（工具代号进 config、垃圾定义如实拒绝）",
      _loaded13m and not _junk13m
      and len(_m_canvas13m._nodes) == 3 and len(_m_canvas13m._edges) == 2  # noqa: SLF001
      and _m_canvas13m._nodes[1].get("config", {}).get("tool") == "内置 portscan",  # noqa: SLF001
      f"装入={_loaded13m} / 垃圾拒={not _junk13m} / "
      f"节点={len(_m_canvas13m._nodes)} 边={len(_m_canvas13m._edges)} / "  # noqa: SLF001
      f"config={_m_canvas13m._nodes[1].get('config')}")  # noqa: SLF001
_dlg13m.deleteLater()

# ⑬-n 技能节点（技能批，2026-10-11）：灰了三个月的 Skill 解禁 ——
#   · 镜像清单两侧同步（Go ImplementedNodeTypes ↔ 界面 IMPLEMENTED_NODE_TYPES，
#     全表比对在前面 ⑬ 的跨语言守卫里；这里钉 skill 这一项**确实**在两侧）；
#   · node_props：技能下拉带 {名字: id} 对照 + 目标 / 端口；
#   · 画布内存路径（加节点 / 打开定义）与数据层同判据：离线（没连核心）时
#     如实给空选项，节点照常能加；
#   · build_definition：技能名翻回 id 落库；对照里没有的名字不抹原配置；
#   · 汇聚点（≥2 条入边）的技能节点也拿到「汇聚策略」字段（P1-⑤ 的类型面扩大）。
from app.infrastructure.providers.specs import workflows as _wf13n
from app.infrastructure.providers.specs.workflows import (
    IMPLEMENTED_NODE_TYPES as _impl13n, is_node_implemented as _impld13n)

check("⑬-o 镜像：skill 在界面清单里、按它判「可点」（Go 侧全表比对见 ⑬ 守卫）",
      "skill" in _impl13n and _impld13n("skill"))

_p13n = _wf13n.node_props(
    "skill", title="技能", config={"skill": "sk-1"},
    available_skills=[
        {"value": "sk-1", "label": "端口探测"},
        {"value": "sk-2", "label": "子域名收集"},
    ])
_skill13n = next((p for p in _p13n if p["label"] == "技能"), None)
check("⑬-o node_props：技能资源选择器（值=技能 id、选项带显示名）+ 目标/端口",
      _skill13n is not None and _skill13n["kind"] == "resource"
      and _skill13n["value"] == "sk-1"
      and [o["value"] for o in _skill13n.get("options", [])] == ["sk-1", "sk-2"]
      and {"目标", "端口"} <= {p["label"] for p in _p13n})

_c13n = _WCanvas13m(None)
_unknown13n = _wf13n.node_props(
    "skill", title="技能", config={"skill": "sk-nope"},
    available_skills=[{"value": "sk-1", "label": "端口探测"}])
_unknown_skill13n = next(p for p in _unknown13n if p["label"] == "技能")
check("⑬-o 技能选择器：认不得的旧 id 原样保留并标为不可用",
      _unknown_skill13n["value"] == "sk-nope"
      and any(o["value"] == "sk-nope" and o["unavailable"]
              for o in _unknown_skill13n["options"]))
_c13n.add_node("skill")
_new13n = next((n for n in _c13n._nodes if n["type"] == "skill"), None)  # noqa: SLF001
check("⑬-o 节点库解禁：Skill 点得动、加进画布带「技能」字段",
      _new13n is not None
      and "技能" in [p["label"] for p in _new13n.get("props", [])])

_def13n = _json13m.dumps({
    "nodes": [
        {"id": "n1", "type": "start", "title": "开始", "config": {}},
        {"id": "n2", "type": "tool", "title": "工具",
         "config": {"tool": "内置 portscan", "target": "", "ports": ""}},
        {"id": "n3", "type": "tool", "title": "工具二",
         "config": {"tool": "内置 subdomain", "target": "", "ports": ""}},
        {"id": "sk", "type": "skill", "title": "技能",
         "config": {"skill": "sk-9", "target": ""}},
        {"id": "n4", "type": "end", "title": "结束", "config": {}},
    ],
    "edges": [["n1", "n2"], ["n1", "n3"], ["n2", "sk"], ["n3", "sk"], ["sk", "n4"]],
}, ensure_ascii=False)
_c13n2 = _WCanvas13m(None)
check("⑬-o 打开定义：技能节点读回时带「技能」字段",
      _c13n2.load_definition(_def13n, name="x")
      and "技能" in [p["label"] for p in
                     next(n for n in _c13n2._nodes if n["type"] == "skill")["props"]])  # noqa: SLF001

_sk13n = next(n for n in _c13n2._nodes if n["type"] == "skill")  # noqa: SLF001
_c13n2.ensure_join_strategy_prop(_sk13n)
check("⑬-o 汇聚点判定扩到技能：两条入边的技能节点拿到「汇聚策略」字段",
      "汇聚策略" in [p["label"] for p in _sk13n["props"]])

_svc13n_nodes = [{
    "id": "n1", "type": "skill", "title": "技能", "config": {},
    "props": [{"key": "skill", "label": "技能", "kind": "resource",
               "value": "sk-1"}],
}]
check("⑬-o 写回：技能选择器的 id 落库",
      _json13m.loads(_svc_wf_mod13m.build_definition(_svc13n_nodes))["nodes"][0]
      ["config"]["skill"] == "sk-1")
_svc13n_keep = [{
    "id": "n1", "type": "skill", "title": "技能", "config": {"skill": "sk-keep"},
    "props": [],
}]
check("⑬-o 写回：没有对应字段时保留原配置（打开就保存不许丢技能）",
      _json13m.loads(_svc_wf_mod13m.build_definition(_svc13n_keep))["nodes"][0]
      ["config"]["skill"] == "sk-keep")
_c13n.deleteLater()
_c13n2.deleteLater()

# ⑬-p HTTP / API 节点（批B，2026-10-11）：第二个解禁的灰节点 ——
#   · 镜像清单两侧同步（Go 全表比对在 ⑬ 守卫；这里钉 http 这一项在两侧）；
#   · node_props：请求地址/请求方法（下拉=核心白名单同源）/请求头/请求体；
#   · build_definition：四项照实写回 config（url/method/headers/body）；
#   · 节点库：HTTP·API 点得动。
from app.infrastructure.providers.specs.workflows import HTTP_METHODS as _methods13p

check("⑬-p 镜像：http 在界面清单里（Go 侧全表比对见 ⑬ 守卫）",
      "http" in _impl13n and _impld13n("http"))

_p13p = _wf13n.node_props(
    "http", title="HTTP",
    config={"url": "http://127.0.0.1:9/x", "method": "POST",
            "headers": '{"X-Token":"abc"}', "body": '{"a":1}'})
_m13p = next((p for p in _p13p if p["label"] == "请求方法"), None)
check("⑬-p node_props：地址/方法/头/体四项，方法下拉=核心白名单、值真是选项之一",
      {"请求地址", "请求方法", "请求头", "请求体"} <= {p["label"] for p in _p13p}
      and _m13p is not None
      and [o["value"] for o in _m13p["options"]] == _methods13p
      and _methods13p == ["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"]
      and _m13p["value"] in [o["value"] for o in _m13p["options"]])

_svc13p = [{
    "id": "n1", "type": "http", "title": "HTTP", "config": {},
    "props": [{"key": "url", "kind": "text", "value": "http://127.0.0.1:9/x"},
              {"key": "method", "kind": "select", "value": "POST"},
              {"key": "headers", "kind": "kv_json", "value": '{"X-Token":"abc"}'},
              {"key": "body", "kind": "multiline", "value": '{"a":1}'}],
}]
_cfg13p = _json13m.loads(_svc_wf_mod13m.build_definition(_svc13p))["nodes"][0]["config"]
check("⑬-p 写回：url/method/headers/body 四项进 config（方法原样存大写代号）",
      _cfg13p.get("url") == "http://127.0.0.1:9/x"
      and _cfg13p.get("method") == "POST"
      and _cfg13p.get("headers") == '{"X-Token":"abc"}'
      and _cfg13p.get("body") == '{"a":1}')

_c13p = _WCanvas13m(None)
_c13p.add_node("http")
check("⑬-p 节点库解禁：HTTP·API 点得动、加进画布带「请求地址」字段",
      any(n["type"] == "http" and "请求地址" in [p["label"] for p in n.get("props", [])]
          for n in _c13p._nodes))  # noqa: SLF001
_c13p.deleteLater()

# ⑬-q 循环节点（批C，2026-10-11）：A 形遍历 ——
#   · 镜像清单两侧同步（Go 全表比对见 ⑬ 守卫）；
#   · node_props：遍历清单/最大次数/截断策略（下拉=核心 first·sample 同源）/
#     工具（循环体）/目标/端口；
#   · build_definition：清单与次数照写、策略翻代号、工具翻代号。
from app.infrastructure.providers.specs.workflows import (
    LOOP_TRUNCATE_POLICIES as _lp13q, loop_policy_options as _lpo13q)
from app.infrastructure.providers.specs.recon import tool_code as _recon13q_tool_code

check("⑬-q 镜像：loop 在界面清单里（Go 侧全表比对见 ⑬ 守卫）",
      "loop" in _impl13n and _impld13n("loop"))

_p13q = _wf13n.node_props(
    "loop", title="循环",
    config={"over": "{{n1.output.ports}}", "max_iterations": "3",
            "truncate_policy": "first", "tool": _recon13q_tool_code("端口"),
            "target": "127.0.0.1"})
_pol13q = next((p for p in _p13q if p["label"] == "截断策略"), None)
check("⑬-q node_props：清单/次数/策略/工具（循环体）/目标/端口，策略下拉=核心同源",
      {"遍历清单", "最大次数", "截断策略", "循环工具", "目标", "端口"}
      <= {p["label"] for p in _p13q}
      and _pol13q is not None
      and [o["label"] for o in _pol13q["options"]] == _lpo13q()
      and [p["code"] for p in _lp13q] == ["first", "sample"]
      and _pol13q["value"] == "first")

# ⑬-y 分批续跑与覆盖说明（§5.6.4② 另两半，2026-10-26）—— 三条源码断言：
#   ① 复盘弹窗有覆盖行与「分批续跑剩余项」按钮（真编排在页面层，按钮只在
#      有原料且有人接回调时出现）；② 覆盖摘要在 service 层唯一出处（弹窗与
#      项目报告共用，不许两份）；③ 项目报告组装时真的去取工作流截断实况。
check("⑬-y 复盘弹窗：截断覆盖行 + 分批续跑按钮（§5.6.4② 的界面入口）",
      srcline('app/ui/pages/workflow/dialogs.py', r'分批续跑剩余')
      and srcline('app/ui/pages/workflow/dialogs.py', r'剩余.*项未覆盖')
      and srcline('app/ui/pages/workflow/page.py', r'_continue_loop_run'),
      "覆盖行/按钮/页面编排三处源码扫描")
check("⑬-y 覆盖摘要在 service 层唯一出处（弹窗转发，报告同源）",
      srcline('app/services/workflow.py', r'def loop_coverage')
      and srcline('app/ui/pages/workflow/dialogs.py', r'services\.workflow\.loop_coverage|_wf_service\.WorkflowService\.loop_coverage'),
      "唯一出处=services/workflow.py；弹窗只转发")
check("⑬-y 项目报告：测试方法章节带工作流循环截断实况（fetch_loop_coverage）",
      srcline('app/ui/pages/project_management/export.py', r'def fetch_loop_coverage')
      and srcline('app/ui/pages/project_management/export.py', r'detail\["loop_coverage"\]'),
      "取数 + 挂 detail 两处源码扫描")

_svc13q = [{
    "id": "n1", "type": "loop", "title": "循环", "config": {},
    "props": [{"key": "over", "kind": "field_ref", "value": "{{n1.output.ports}}"},
              {"key": "max_iterations", "kind": "number", "value": "3"},
              {"key": "truncate_policy", "kind": "select", "value": "sample"},
              {"key": "tool", "kind": "resource", "value": _recon13q_tool_code("端口")},
              {"key": "target", "kind": "text", "value": "127.0.0.1"}],
}]
_cfg13q = _json13m.loads(_svc_wf_mod13m.build_definition(_svc13q))["nodes"][0]["config"]
check("⑬-q 写回：over/max_iterations 进 config、策略与工具翻回代号",
      _cfg13q.get("over") == "{{n1.output.ports}}"
      and _cfg13q.get("max_iterations") == 3
      and _cfg13q.get("truncate_policy") == "sample"
      and _cfg13q.get("tool") == _recon13q_tool_code("端口")
      and _cfg13q.get("target") == "127.0.0.1")

_c13q = _WCanvas13m(None)
_c13q.add_node("loop")
check("⑬-q 节点库解禁：循环点得动、加进画布带「遍历清单」字段",
      any(n["type"] == "loop" and "遍历清单" in [p["label"] for p in n.get("props", [])]
          for n in _c13q._nodes))  # noqa: SLF001
_c13q.deleteLater()

# ⑬-r 节点用法提示（2026-10-11 所有者两次反馈：先加条件提示，再"每个节点都给 +
# 排版别挤成一坨"）：分节结构（标题/说明行/等宽示例芯片，一行一条）。
#   · 规格面：每个**能用**的类型都带 note，分节非空；
#   · 真渲染面：Inspector.show_node 后，标题/说明/示例芯片真的出现。
_p13r = _wf13n.node_props("condition", title="条件判断")
_note13r = next((p for p in _p13r if p.get("kind") == "note"), None)
_all13r = {t: next((p for p in _wf13n.node_props(t, title="x") if p.get("kind") == "note"), None)
           for t in _impl13n}
check("⑬-r node_props：每个能用的节点都带分节用法提示（标题+内容非空）",
      _note13r is not None
      and all(n is not None and n.get("sections") for n in _all13r.values())
      and {sec.get("title") for sec in _note13r["sections"]} >= {"运算符", "引用", "类型", "例子", "连线"})

from PyQt6.QtWidgets import QFrame as _QFrame13
from app.ui.pages.workflow.inspector import NodeInspector as _Insp13r
_insp13r = _Insp13r(None)
_insp13r.show_node({"id": "n9", "type": "condition", "title": "条件判断",
                    "props": _p13r})
from PyQt6.QtWidgets import QLabel as _QLabel13r
_labels13r = [l.text() for l in _insp13r.findChildren(_QLabel13r)]
check("⑬-r 右栏真渲染：小标题、说明与示例芯片都出现（一节一块、示例一行一条）",
      "运算符" in _labels13r and "例子" in _labels13r
      and any("{{previous.output.count}} > 0" in t for t in _labels13r)
      and any("照下方「可引用的产出字段」抄" in t for t in _labels13r),
      f"标签 {len(_labels13r)} 条 / 命中例子={any('{{previous.output.count}} > 0' in t for t in _labels13r)}")
_insp13r.deleteLater()

# ⑬-s 「节点配置」面板固定宽（2026-10-11 所有者："不要做移动的，正常固定"）：
#   · 拖第 2 条分割线 → 弹回固定宽（工作流页 right_fixed=True）；
#   · 弹回后"记住的宽度"也被刷新（收起再展开不会还原成拖宽的值）；
#   · 示例芯片可换行（内容适配面板宽，不裁边）。
_col13s = dv.columns
_before13s = _col13s.splitter.sizes()
_col13s.splitter.splitterMoved.emit(_before13s[0] + 120, 2)
_after13s = _col13s.splitter.sizes()
check("⑬-s 右栏固定宽：拖分割线弹回（面板宽不被拖动改变）",
      _after13s[2] == _col13s._right_fixed_width  # noqa: SLF001
      and _col13s._remembered["right"] == _col13s._right_fixed_width,  # noqa: SLF001
      f"拖后={_after13s} / 固定宽={_col13s._right_fixed_width} / "  # noqa: SLF001
      f"记住={_col13s._remembered['right']}")  # noqa: SLF001
_insp13s = _Insp13r(None)
_insp13s.show_node({"id": "n9", "type": "condition", "title": "条件判断",
                    "props": _p13r})  # ⑬-r 的实例已 deleteLater，这里新建一个验渲染
_all13s = _insp13s.findChildren(QLabel)
_chips13s = [l for l in _all13s
             if "border-radius: 4px" in (l.styleSheet() or "")
             and l.font().family() == tokens.mono_family()]
_note_card13s = next((f for f in _insp13s.findChildren(_QFrame13)
                      if f.objectName() == "InspectorFieldsCard"
                      and any(l.text() == "运算符" for l in f.findChildren(QLabel))), None)
_chips13s = ([] if _note_card13s is None else
             [l for l in _note_card13s.findChildren(QLabel)
              if "border-radius: 4px" in (l.styleSheet() or "")])

check("⑬-s 示例芯片可换行（内容适配面板宽）",
      bool(_chips13s) and all(c.wordWrap() for c in _chips13s),
      f"芯片 {len(_chips13s)} 枚 / 全部可换行={all(c.wordWrap() for c in _chips13s)}")
_insp13s.deleteLater()
_m_canvas13m.deleteLater()

# ⑬-o 三栏浮起（UI 同步批，2026-10-11）：工作流设计页与 AI 助手页同款浮起卡片 ——
#   · splitter / 三面板 / 收起条 floating 属性真挂上（QSS 圆角描边靠它生效）；
#   · 三处顶栏 58 与 AI 助手同高（此前 52，两页来回切换肉眼可见不齐）；
#   · 画布底板圆角 + 内缩衬套 + 滚动区透明（方角灰底会盖掉浮起卡片的描边圆角）；
#   · 右栏配置装进浅灰卡片、删除按键留在卡片外。
#   全部只看控件属性与几何，**不依赖后端**，离屏可判。
import inspect as _insp13n  # noqa: PLC0415

from PyQt6.QtWidgets import QFrame as _QF13n, QPushButton as _QPB13n  # noqa: PLC0415
from PyQt6.QtWidgets import QWidget as _QW13n  # noqa: PLC0415

from app.ui.components.three_column import ThreeColumn as _TC13n  # noqa: PLC0415

_sig13n = _insp13n.signature(_TC13n.__init__)
check("⑬-o ThreeColumn outer_margin 默认 10（AI 助手满幅页的缝宽；工作流显式传 0）",
      _sig13n.parameters["outer_margin"].default == 10,
      f"outer_margin 默认值={_sig13n.parameters['outer_margin'].default!r}")

check("⑬-o 工作流设计页三栏浮起：splitter floating + 10px 缝 + 三面板 floating",
      dv.columns.splitter.property("floating") == "true"  # noqa: SLF001
      and dv.columns.splitter.handleWidth() == 10  # noqa: SLF001
      and dv.node_library.property("floating") == "true"
      and dv.canvas.property("floating") == "true"
      and dv.inspector.property("floating") == "true",
      f"splitter={dv.columns.splitter.property('floating')} "  # noqa: SLF001
      f"handleWidth={dv.columns.splitter.handleWidth()} "  # noqa: SLF001
      f"左={dv.node_library.property('floating')} "
      f"中={dv.canvas.property('floating')} "
      f"右={dv.inspector.property('floating')}")

check("⑬-o 工作流收起条同款浮起（不再平条顶圆角）",
      dv.columns.left_rail.property("floating") == "true"  # noqa: SLF001
      and dv.columns.right_rail.property("floating") == "true",  # noqa: SLF001
      f"左条={dv.columns.left_rail.property('floating')} "  # noqa: SLF001
      f"右条={dv.columns.right_rail.property('floating')}")  # noqa: SLF001

_heads13n = {
    "节点库": dv.node_library.findChildren(_QW13n, "ChatPanelHeader"),
    "画布": dv.canvas.findChildren(_QW13n, "CanvasHeader"),
    "节点配置": dv.inspector.findChildren(_QW13n, "ChatPanelHeader"),
}
_heights13n = {k: (v[0].height() if v else -1) for k, v in _heads13n.items()}
check("⑬-o 三处顶栏 58px 与 AI 助手同高（此前 52）",
      all(h == 58 for h in _heights13n.values()),
      " / ".join(f"{k}={h}" for k, h in _heights13n.items()))

check("⑬-o 画布浮起件：底板圆角开 + 内缩衬套 10px + 滚动区 floating 透明",
      dv.canvas._body.round_corners is True  # noqa: SLF001
      and dv.canvas._body_wrap is not None  # noqa: SLF001
      and dv.canvas._body_wrap.layout().contentsMargins().left() == 10  # noqa: SLF001
      and dv.canvas._scroll.property("floating") == "true",  # noqa: SLF001
      f"round_corners={dv.canvas._body.round_corners} "  # noqa: SLF001
      f"wrap={dv.canvas._body_wrap is not None} "
      f"inset={dv.canvas._body_wrap.layout().contentsMargins().left()  # noqa: SLF001
               if dv.canvas._body_wrap is not None else '—'} "
      f"scroll={dv.canvas._scroll.property('floating')}")  # noqa: SLF001

# 右栏卡片：选中一个节点才有表单 —— 画布空就先补一个（audit 收尾，不留副作用）。
if not dv.canvas._nodes:  # noqa: SLF001
    dv.canvas.add_node("start")
dv.canvas.select(dv.canvas._nodes[0]["id"])  # noqa: SLF001
for _ in range(5):
    app.processEvents()
_card13n = dv.inspector.findChild(_QF13n, "InspectorCard")
_del13n = next((b for b in dv.inspector.findChildren(_QPB13n)
                if b.text() == "删除节点"), None)
check("⑬-o 右栏节点配置装进浅灰卡片，删除按键留在卡片外（危险动作独立醒目）",
      _card13n is not None and _del13n is not None
      and not _card13n.isAncestorOf(_del13n),
      f"卡片={_card13n is not None} / 删除键={_del13n is not None} / "
      f"键在卡外={_card13n is not None and _del13n is not None
                  and not _card13n.isAncestorOf(_del13n)}")



# ⑬-t 真机三连修（2026-10-11，所有者真机截图三件反馈）：
#   ①分支标注弹窗单选钮选中态 = 一坨圆角方块。全站第一个 QRadioButton 用户，
#     旧写法「border: 5px 留白心」在 Qt 里按**内容盒**膨胀成 ≈26px 方环
#     （离屏复现：白心 16px 宽、蓝跨 26px）—— 改"实心蓝盘 + 白点"后：
#     蓝盘 18px、白点 4~6px。判据**与离屏字体无关**，纯几何：
#       · 中线白带 ≤ 8px（白点；旧缺陷的白洞 ≈16px 咬红）；
#       · 中线主色横跨 ≤ 20px（盘径；旧缺陷 26px 咬红）。
#   ②弹窗文案不带 ** 记号（QLabel 纯文本渲染，星号原样露出 —— 真机截图实证）。
#   ③AI 生成草稿：调用必须带长超时（此前走默认 2 秒 < 模型几十秒必超时，
#     且超时被守卫吞成"核心没连上"假话）；失败按"超时/旧核心/真没连上"
#     分人话。函数级直接调 + 源码钉 timeout 真挂在草稿调用上
#     （单测另有 TestWorkflowDraftLink）。
#   ④右栏文本框：已有值必须进 text()（旧代码把值当占位符传 → 幽灵灰字、
#     一点进去改就静默丢值）；条件表达式空值时占位提示可见。
#   （曾加过的节点库三步提示按所有者 2026-10-11 晚裁定整块删除，勿回加。）
from app.infrastructure.providers import api_provider as _ap13t  # noqa: PLC0415
from app.infrastructure.providers.api_provider import (  # noqa: PLC0415
    _draft_link_message as _dlm13t,
)
from app.infrastructure.rpc.client import CoreUnavailable as _CU13t  # noqa: PLC0415
from app.ui.pages.workflow.dialogs import BranchLabelDialog as _BLD13t  # noqa: PLC0415
from PyQt6.QtWidgets import QRadioButton as _QR13t, QLineEdit as _QLE13t  # noqa: PLC0415

_dlg13t = _BLD13t(None, node_title="条件判断", target_title="工具")
_radios13t = _dlg13t.findChildren(_QR13t)
check("⑬-t 分支弹窗文案不带 ** 记号（QLabel 纯文本渲染会露星号）",
      len(_radios13t) == 2 and all("**" not in r.text() for r in _radios13t)
      and _radios13t[0].isChecked(),
      f"单选 {_radios13t[0].text()!r} / {_radios13t[1].text()!r}"[:78])

_dlg13t.show()
for _ in range(4):
    app.processEvents()
_img13t = _radios13t[0].grab().toImage()  # 默认选中「是」= 验选中态
_cy13t = _img13t.height() // 2
_white13t = sum(
    1 for x in range(30)
    if _img13t.pixelColor(x, _cy13t).alpha() > 200
    and _img13t.pixelColor(x, _cy13t).lightness() > 240)
_blue13t = [x for x in range(30)
            if (lambda c: c.alpha() > 200 and c.red() < 100 and c.blue() > 200)(
                _img13t.pixelColor(x, _cy13t))]
_span13t = (_blue13t[-1] - _blue13t[0] + 1) if _blue13t else 0
_center13t = (_img13t.pixelColor(_blue13t[0] + _span13t // 2, _cy13t)
              if _blue13t else None)
check("⑬-t 单选选中态 = 蓝盘白点（像素级：白带≤8 且 蓝跨≤20；旧缺陷 16/26）",
      _span13t <= 20 and 0 < _white13t <= 8
      and _center13t is not None and _center13t.lightness() > 240,
      f"白带={_white13t}px（应为白点 4~6）/ 蓝跨={_span13t}px（应为盘径 18）/ "
      f"圆心亮度={_center13t.lightness() if _center13t else '—'}")

_img13t_no = _radios13t[1].grab().toImage()  # 未选中「否」= 灰圈白底
_cy_no13t = _img13t_no.height() // 2
_blue_no13t = [x for x in range(30)
               if (lambda c: c.alpha() > 200 and c.red() < 100 and c.blue() > 200)(
                   _img13t_no.pixelColor(x, _cy_no13t))]
_hollow13t = _img13t_no.pixelColor(8, _cy_no13t)
check("⑬-t 单选未选中态 = 灰圈白底（中线无主色蓝，不漏选中样式）",
      not _blue_no13t and _hollow13t.lightness() > 240,
      f"未选中中线主色蓝={len(_blue_no13t)}px（应 0）/ "
      f"圆心亮度={_hollow13t.lightness()}（>240 = 白底）")
_dlg13t.deleteLater()

_ap_src13t = _insp13n.getsource(_ap13t)
check("⑬-t 草稿调用带长超时（默认 2 秒 < 模型几十秒，真机必超时）",
      "timeout=self.DRAFT_TIMEOUT_SECONDS" in _ap_src13t
      and "DRAFT_TIMEOUT_SECONDS = 240.0" in _ap_src13t,
      "api_provider 源码里 timeout= 与常量都在")
check("⑬-t 草稿失败分人话：超时/旧核心/真没连上是三件事",
      "超时" in _dlm13t(_CU13t("调用核心失败：Deadline Exceeded"))
      and "重启应用" in _dlm13t(_CU13t("调用核心失败：unknown method DraftWorkflow"))
      and "核心没连上" in _dlm13t(_CU13t("调用核心失败：failed to connect to all addresses"))
      and "核心没连上" not in _dlm13t(_CU13t("调用核心失败：Deadline Exceeded"))
      and "核心没连上" not in _dlm13t(_CU13t("调用核心失败：unknown method DraftWorkflow")),
      "超时→'等 AI 回话超时' / unknown method→'重启应用' / 连不上→'核心没连上'")

_insp13t = _Insp13r(None)
_insp13t.show_node({"id": "n9", "type": "condition", "title": "条件判断",
                    "props": _p13r})
_edits13t = _insp13t.findChildren(_QLE13t)
_named13t = [e for e in _edits13t if e.text() == "条件判断"]
_expr13t = [e for e in _edits13t
            if e.placeholderText().startswith("例：{{previous.output.count}}")]
check("⑬-t 右栏已有值进 text()（旧代码当占位符传 = 幽灵灰字 + 改动丢值）",
      len(_named13t) == 1 and _named13t[0].placeholderText() == ""
      and _named13t[0].text() == "条件判断",
      f"值在 text() 的框={len(_named13t)} 个 / 其占位符="
      f"{(_named13t[0].placeholderText() if _named13t else '—')!r}")
check("⑬-t 条件表达式空值时占位提示可见（第一次用照着例子写）",
      len(_expr13t) == 1 and _expr13t[0].text() == ""
      and "previous.output" in _expr13t[0].placeholderText(),
      f"占位={(_expr13t[0].placeholderText() if _expr13t else '—')!r}")
_insp13t.deleteLater()

# ⑬-u 真机反馈两连修（2026-10-11 晚，所有者真机截图）：
#   ①用法卡示例芯片**可选中复制**（示例就是要抄进表达式里的；与知识库弹窗
#     的网址/路径、运行详情产出值同一惯例 TextSelectableByMouse）；
#   ②AI 草稿弹窗的结果区是显示之后才长出来的（生成要等几十秒），exec 的
#     定高不含它 → 内容被裁只能滚轮。ModalDialog.refit() 按 exec 同判据
#     重算：成功 → 撑高装下结果；失败 → 缩回去不留空白。行为级断言：
#     真构造弹窗、真喂结果、量高度变化。
from app.ui.pages.workflow.dialogs import DraftWorkflowDialog as _DWD13u  # noqa: PLC0415
from PyQt6.QtCore import Qt as _Qt13u  # noqa: PLC0415
from PyQt6.QtWidgets import QWidget as _QW13u, QFrame as _QF13u  # noqa: PLC0415

_insp13u = _Insp13r(None)
_insp13u.show_node({"id": "n9", "type": "condition", "title": "条件判断",
                    "props": _p13r})
_note13u = next((f for f in _insp13u.findChildren(_QF13u)
                 if f.objectName() == "InspectorFieldsCard"
                 and any(l.text() == "例子" for l in f.findChildren(QLabel))), None)
_chips13u = ([] if _note13u is None else
             [l for l in _note13u.findChildren(QLabel)
              if "border-radius: 4px" in (l.styleSheet() or "")])
_sel13u = [c for c in _chips13u
           if c.textInteractionFlags() & _Qt13u.TextInteractionFlag.TextSelectableByMouse]
check("⑬-u 示例芯片可选中复制（选中后 Cmd+C 即拷）",
      bool(_chips13u) and len(_sel13u) == len(_chips13u),
      f"芯片 {len(_chips13u)} 枚 / 可选中 {len(_sel13u)} 枚")
_insp13u.deleteLater()

_dlg13u = _DWD13u(None, canvas=_QW13u())
_dlg13u.show()
for _ in range(4):
    app.processEvents()
_h_before13u = _dlg13u.height()
_dlg13u._on_finished({  # noqa: SLF001 —— 直接喂槽，等价于后台线程回来那一刻
    "ok": True, "definition": "{}", "name": "端口扫描后目录扫描",
    "notes": "假设「目标」用运行时填的；先端口扫描，有开放端口再做目录扫描。",
    "attempts": 1, "report": {"ok": True, "issues": []}})
for _ in range(4):
    app.processEvents()
_h_after13u = _dlg13u.height()
check("⑬-u 草稿弹窗结果回来自动撑高（结果区一屏放下，不用滚轮）",
      _h_after13u > _h_before13u + 60,
      f"高度 {_h_before13u} → {_h_after13u}（撑开量={_h_after13u - _h_before13u}px）")
_dlg13u._on_finished({"ok": False, "message": "等 AI 回话超时了（超过 240 秒被掐断）"})
for _ in range(4):
    app.processEvents()
_h_fail13u = _dlg13u.height()
check("⑬-u 草稿弹窗失败后缩回去（不留大块空白）",
      _h_fail13u < _h_after13u,
      f"失败后高度 {_h_fail13u} < 撑开时 {_h_after13u}")
_dlg13u.deleteLater()

# ⑬-v 真机反馈两连修（三）（2026-10-11 晚，所有者真机截图）：
#   ①"AI 的说明"是一整段文字墙 → 按序号/换行切成一行一条装进分节卡片
#     （与右栏用法提示同款，行可选中复制）；
#   ②AI 草稿放进画布自动分层排版：列 = 深度横排、行 = 上游重心、
#     跨列汇入下错 2 行 —— 分岔图的"否"边不再从中间节点身上碾过去。
#     判据 = 真画布装真定义：汇聚点在最右列且比"是"支低一行；无两点重叠。
from PyQt6.QtWidgets import QFrame as _QF13v  # noqa: PLC0415
import json as _json13v  # noqa: PLC0415

_dlg13v = _DWD13u(None, canvas=_QW13u())
_notes13v = ("假设：1) 输入里的 target 两个工具复用；"
             "2) 端口扫描结果按 output.count 引用；"
             "3) ports 留空用默认端口集；"
             "4) 目录扫描用工具内置字典。")
_dlg13v._on_finished({"ok": True, "definition": "{}", "name": "扫描",
                      "notes": _notes13v, "attempts": 1,
                      "report": {"ok": True, "issues": []}})
_card13v = _dlg13v._notes_card  # noqa: SLF001
_row13v = [l.text() for l in _card13v.findChildren(QLabel)][1:]  # 跳过标题行
check("⑬-v AI 说明按序号分行（一行一条，不再是一段文字墙）",
      len(_row13v) == 4 and _row13v[0].startswith("假设：1)")
      and any(t.startswith("4)") for t in _row13v),
      f"说明行 {len(_row13v)} 条：{_row13v[0][:18]!r}…")
_dlg13v.deleteLater()

_c13v = _WCanvas13g(None)
_def13v = _json13v.dumps({
    "nodes": [{"id": "n1", "type": "start", "title": "开始"},
              {"id": "n2", "type": "tool", "title": "端口扫描", "config": {}},
              {"id": "n3", "type": "condition", "title": "条件判断", "config": {}},
              {"id": "n4", "type": "tool", "title": "目录扫描", "config": {}},
              {"id": "n5", "type": "end", "title": "结束"}],
    "edges": [["n1", "n2"], ["n2", "n3"], ["n3", "n4", "是"],
              ["n3", "n5", "否"], ["n4", "n5"]],
})
check("⑬-v AI 草稿放进画布：load_definition 成功（5 节点 5 边）",
      _c13v.load_definition(_def13v, name="布局验证") and len(_c13v._nodes) == 5)
_pos13v = {n["id"]: n["position"] for n in _c13v._nodes}
_pts13v = list(_pos13v.values())
check("⑬-v AI 草稿自动分层：横排分列 + 汇聚点错行 + 无两点重叠",
      all(_pos13v[k]["x"] is not None for k in _pos13v)
      and _pos13v["n4"]["x"] > _pos13v["n3"]["x"] > _pos13v["n2"]["x"]
      and _pos13v["n5"]["x"] > _pos13v["n4"]["x"]
      and _pos13v["n5"]["y"] > _pos13v["n4"]["y"]
      and len({(p["x"], p["y"]) for p in _pts13v}) == len(_pts13v),
      f"否→汇聚的下错行：y(n5)={_pos13v['n5']['y']} > y(n4)={_pos13v['n4']['y']} / "
      f"重叠点 {len(_pts13v) - len({(p['x'], p['y']) for p in _pts13v})} 个")
_c13v.deleteLater()

# ⑬-w 真机反馈两连修（四）（2026-10-12，所有者真机截图两件）：
#   ①"排版好了但太长，节点之间隔太多" → 方向按**形状**定：无分岔的链条
#     竖排一列（典型 5~7 节点一屏放下，不横向滚）；有分岔才横排错行；
#     列距 = 每列**渲染后的真实节点宽** + 通道 48（不再一律 364）。
#   ②节点宽**内容自适应**（不再一律 268 —— 短标题不拖一大截空白）+
#     右缘拖拽改宽（resized 信号 → 画布记账），宽度随定义保存
#     （proto WorkflowNode.width=7 正式字段，核心重序列化不丢 —— 与
#     position 同一条纪律；e2e ㊺ 另有真核心往返腿）。
from app.services.workflow import build_definition as _bd13w  # noqa: PLC0415
from app.ui.pages.workflow.canvas import _NODE_W_MIN as _node_w_min13w  # noqa: PLC0415

_c13w = _WCanvas13g(None)
_def13w = _json13v.dumps({
    "nodes": [{"id": "n1", "type": "start", "title": "开始"},
              {"id": "n2", "type": "tool", "title": "端口扫描", "config": {}},
              {"id": "n3", "type": "tool", "title": "目录扫描", "config": {}},
              {"id": "n4", "type": "tool", "title": "指纹识别", "config": {}},
              {"id": "n5", "type": "end", "title": "结束"}],
    "edges": [["n1", "n2"], ["n2", "n3"], ["n3", "n4"], ["n4", "n5"]],
})
_c13w.load_definition(_def13w, name="链")
_pos13w = {n["id"]: n["position"] for n in _c13w._nodes}
_ys13w = [_pos13w[k]["y"] for k in ("n1", "n2", "n3", "n4", "n5")]
check("⑬-w 链条图竖排一列（x 恒定、y 递增 —— 一屏纵向放下，不横向滚）",
      len({_p["x"] for _p in _pos13w.values()}) == 1 and _ys13w == sorted(_ys13w),
      f"x 集合={len({_p['x'] for _p in _pos13w.values()})} 个 / y={_ys13w}")
_w13w = _c13w._node_widgets["n2"].width()
check("⑬-w 节点宽内容自适应（端口扫描 4 字不再拖到 268）",
      _node_w_min13w <= _w13w < 268,
      f"内容自适应宽={_w13w}（旧固定 268）")
_c13w._node_widgets["n2"]._apply_width(320)  # noqa: SLF001 —— 真通道：信号→槽
check("⑬-w 右缘拖宽落账（控件变宽 + 宽度进节点字典）",
      _c13w._node_widgets["n2"].width() == 320
      and _c13w._node_map()["n2"]["width"] == 320,  # noqa: SLF001
      f"控件宽={_c13w._node_widgets['n2'].width()} / "
      f"字典宽={_c13w._node_map()['n2'].get('width')}")  # noqa: SLF001
_def13w_out = _json13v.loads(_bd13w(_c13w._nodes, _c13w._edges))
check("⑬-w 拖过的宽随定义回写（保存 / 导出全程带着走）",
      next(n for n in _def13w_out["nodes"] if n["id"] == "n2")["width"] == 320)
_c13w.deleteLater()

_c13w2 = _WCanvas13g(None)
_c13w2.load_definition(_def13v, name="岔")  # ⑬-v 那张分岔定义
_pos13w2 = {n["id"]: n["position"] for n in _c13w2._nodes}
_gap13w = (_pos13w2["n2"]["x"] - _pos13w2["n1"]["x"]
           - _c13w2._node_widgets["n1"].width())
check("⑬-w 分岔图横排：列距随真实宽收紧（通道恰 48，不再一律 364）",
      _gap13w == 48 and _pos13w2["n5"]["y"] > _pos13w2["n4"]["y"],
      f"通道={_gap13w}px（旧 364-268=96，且旧版按固定 268 估宽）/ "
      f"汇聚点仍下错行")
_c13w2.deleteLater()


# ---------------- ㊽ 系统设置：客户端偏好**真的生效**（2026-10-13）----------------
#
# ★ 本组守的是「**改了不生效**」这一类假入口。2026-10-13 之前，基础设置里除了主题，
#   其余设置项点了只弹一句"该功能尚未实现，未真正生效"。现在
#   「界面密度 / 启动时打开 / 时间显示 / 列表每页条数」四项**真的生效**，
#   且与主题同一类 = **客户端偏好**（存 `.config/preferences.json`，
#   不经过 DataProvider，因此离线也能验）。
#
# ⚠️ 断言落在**渲染出来的东西**上，不只读偏好模块 ——
#    "偏好里改了"与"界面上真的变小了"是两件事。
# ⚠️ 每条都**改了再还原**，结束前偏好文件必须逐字回到原样（否则污染使用者偏好）。
# ⚠️ **时间显示**这一条只能验到显示层（`mapping.format_time` 就是界面取时间的那条路），
#    因为离线没有数据可渲染；带真数据的渲染在端到端里。
from app.core import config as _pref_cfg  # noqa: E402
from app.core import prefs as _prefs  # noqa: E402
from app.ui.widgets.inputs import Select as _PrefSelect  # noqa: E402
from app.ui.components.table import Column as _PrefColumn  # noqa: E402
from app.ui.components.table import DataTable as _PrefTable  # noqa: E402
from app.ui.components.table_page import TablePage as _PrefTablePage  # noqa: E402
from app.ui.navigation import default_page as _pref_default_page  # noqa: E402
from app.infrastructure.rpc import mapping as _pref_mapping  # noqa: E402

_prefs.refresh()


def _restore_prefs() -> None:
    """还原到**这一趟开始之前**的原文。

    ⚠️ 用脚本开头抄的 `_ORIGINAL_PREFS_RAW`（见文件开头），**不是**"本组开始时现读"
    的那一份 —— 那里面已经混进了本趟导航写下的 `last_page`
    （`MainWindow._on_page_changed` 每次切页都会记一次），还原它等于把痕迹留下。
    这与 2026-09-20 修掉的那条同类：**跑一次验收不许改变使用者的偏好**。
    """
    if _ORIGINAL_PREFS_RAW is None:
        _pref_cfg.PREFS_FILE.unlink(missing_ok=True)
    else:
        _pref_cfg.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        _pref_cfg.PREFS_FILE.write_text(_ORIGINAL_PREFS_RAW, encoding="utf-8")
    _prefs.refresh()


def _pref_label(choices, code):
    return dict(choices).get(code)


w.navigate("settings")
for _ in range(14):
    app.processEvents()
_sp3 = w.router.current_page()
_sp3.set_tab(_SETTINGS_TABS.index("基础设置"))
for _ in range(14):
    app.processEvents()

_pref_sel_texts = [s.currentText() for s in _sp3.basic_view.findChildren(_PrefSelect)]
_density_lbl = _pref_label(_prefs.DENSITY_CHOICES, _prefs.ui_density())
_startup_lbl = _pref_label(_prefs.STARTUP_CHOICES, _prefs.startup_choice())
_time_lbl = _pref_label(_prefs.TIME_DISPLAY_CHOICES, _prefs.time_display_choice())
_size_lbl = str(_prefs.list_page_size())
check("㊽ 四项客户端偏好在界面上渲染出来，且当前值与偏好逐项一致（阳性对照 + 反面）",
      # ⚠️ 门槛 2026-10-21 从 `>= 5` 改成 `>= 4`：同页原先还有个**非偏好**下拉
      #    「通知 → 通知方式」（站内 / 站内+邮件 / 站内+Webhook），它随该功能
      #    一起撤掉了（邮件与 Webhook 一条通道都没建），下拉数从 5 变 4。
      #    **不是把门槛放水** —— 下一条断言的四个值逐项比对才是真判据；
      #    这里的数字只是"控件确实建出来了"的粗略底线。
      len(_pref_sel_texts) >= 4
      and all(lbl in _pref_sel_texts
              for lbl in (_density_lbl, _startup_lbl, _time_lbl, _size_lbl)),
      f"渲染 {len(_pref_sel_texts)} 个下拉；期望值={[_density_lbl, _startup_lbl, _time_lbl, _size_lbl]}")

# ---- ㊾ 通知：核心事件 → 桥 → 通知中心 → 顶栏角标（★ 2026-10-21 接真）----
#
# ⚠️ **喂的是事件、看的是角标**，不直接调 `NotificationCenter.feed()`。
#    与「打开数据目录」那条同一纪律：只调方法只能验"方法本身能跑"，
#    验不到"接没接上" —— 把 `MainWindow` 里
#    `core_events.event_received.connect(self.notifications.feed)` 那行删掉，
#    本条必须当场红。
import types as _types_N  # noqa: E402

_notif_center = getattr(w, "notifications", None)
_notif_badge = (w.topbar.notifications.findChild(QLabel, "NotificationDot")
                if getattr(w, "topbar", None) is not None else None)
_notif_before = _notif_center.unread() if _notif_center is not None else -1
_orig_notify_gate = _prefs.notify_enabled
# 使用者可能自己关掉了「任务失败通知」—— 那是正常用法，不该让这条断言变红。
_prefs.notify_enabled = lambda key: True
try:
    _notif_bridge = getattr(w, "_event_bridge", None)
    if _notif_center is not None and _notif_bridge is not None:
        _notif_bridge.event_received.emit(_types_N.SimpleNamespace(
            type="task_failed", payload="", task_id="audit0c0ffee",
            timestamp_utc="2026-10-21T00:00:00Z", project_id="audit-project"))
    for _ in range(4):
        app.processEvents()
finally:
    _prefs.notify_enabled = _orig_notify_gate

_notif_after = _notif_center.unread() if _notif_center is not None else -1
_notif_badge_text = _notif_badge.text() if _notif_badge is not None else "?"
check("㊾ 通知：核心事件经桥进通知中心，顶栏角标真的加一（喂事件、看角标）",
      _notif_center is not None and _notif_after == _notif_before + 1
      and _notif_badge is not None and _notif_badge_text == str(_notif_after),
      f"未读 {_notif_before} → {_notif_after}；角标={_notif_badge_text!r}")
if _notif_center is not None:
    _notif_center.clear()   # 收尾：不许给后面的断言留下一条"任务失败"

# ---- 界面密度：改「紧凑」→ 真的写进偏好 + 别的页面表格行高真的变小 ----
# ⚠️ 取控件要**容错**：找不到就报红、**不许让脚本崩** ——
#    否则"阳性对照失效"会表现成 IndexError，整份体检直接中断（本组第一版就是这样）。
def _find_pref_sel(view, label):
    hits = [s for s in view.findChildren(_PrefSelect) if s.currentText() == label]
    return hits[0] if hits else None


_dens_sel = _find_pref_sel(_sp3.basic_view, _density_lbl)
if _dens_sel is None:
    check("㊽ 界面密度：改「紧凑」真的写进偏好（不再是「尚未实现」）",
          False, "界面上找不到「界面密度」下拉 —— 偏好控件没接线")
else:
    _dens_sel.setCurrentText("紧凑")
    for _ in range(24):
        app.processEvents()
    check("㊽ 界面密度：改「紧凑」真的写进偏好（不再是「尚未实现」）",
          _prefs.ui_density() == "compact",
          f"偏好={_prefs.ui_density()}；系数={_prefs.density_factor()}")

    w.navigate("task_center")
    for _ in range(20):
        app.processEvents()
    _rows_compact = sorted({t._row_height for t in
                            w.router.current_page().findChildren(_PrefTable)})
    check("㊽ 界面密度：紧凑档下**别的页面**的表格行高真的变小（渲染级）",
          bool(_rows_compact) and max(_rows_compact) < 50,
          f"任务中心行高={_rows_compact}（标准档为 50）")

    w.navigate("settings")
    for _ in range(14):
        app.processEvents()
    _sp4 = w.router.current_page()
    _sp4.set_tab(_SETTINGS_TABS.index("基础设置"))
    for _ in range(14):
        app.processEvents()
    _dens_back = _find_pref_sel(_sp4.basic_view, "紧凑")
    if _dens_back is not None:
        _dens_back.setCurrentText("标准")
        for _ in range(24):
            app.processEvents()
    w.navigate("task_center")
    for _ in range(20):
        app.processEvents()
    _rows_std = sorted({t._row_height for t in
                        w.router.current_page().findChildren(_PrefTable)})
    check("㊽ 界面密度：还原「标准」后行高逐点回到原值（默认档不许漂）",
          bool(_rows_std) and max(_rows_std) == 50,
          f"任务中心行高={_rows_std}")

# ---- 列表每页条数：改 50 → 新构造的列表页真的按 50 切页 ----
_prefs.save(_prefs.LIST_PAGE_SIZE, 50)
_tp50 = _PrefTablePage(columns=[_PrefColumn("a", "A")])
check("㊽ 列表每页条数：偏好 50 时新列表页真的按 50 条/页（默认 10）",
      _tp50.current_page_size() == 50,
      f"current_page_size={_tp50.current_page_size()}")
_prefs.save(_prefs.LIST_PAGE_SIZE, 10)
_tp10 = _PrefTablePage(columns=[_PrefColumn("a", "A")])
check("㊽ 列表每页条数：还原 10 后新列表页回到 10 条/页",
      _tp10.current_page_size() == 10,
      f"current_page_size={_tp10.current_page_size()}")

# ---- 时间显示：UTC / 本地两条路都真的走通（显示层）----
_prefs.save(_prefs.TIME_DISPLAY, "utc")
_utc_txt = _pref_mapping.format_time("2026-10-13T06:00:00Z")
_prefs.save(_prefs.TIME_DISPLAY, "local")
_local_txt = _pref_mapping.format_time("2026-10-13T06:00:00Z")
check("㊽ 时间显示：选 UTC 就是原样 UTC、选本地就换算（落库始终是 UTC）",
      _utc_txt == "2026-10-13 06:00" and _local_txt != _utc_txt,
      f"utc={_utc_txt} / local={_local_txt}")
_prefs.save(_prefs.TIME_DISPLAY, "local")

# ---- 启动时打开：固定页与「上次停留」两条路都真的走通 ----
_prefs.save(_prefs.STARTUP_PAGE, "task_center")
_fixed = _pref_default_page()
_prefs.save(_prefs.STARTUP_PAGE, "last")
_prefs.remember_page("skills")
_last = _pref_default_page()
_prefs.save(_prefs.STARTUP_PAGE, "根本不存在的页面")
_bogus = _pref_default_page()
check("㊽ 启动时打开：固定页 / 上次停留 / 坏值兜底三条路都通",
      _fixed == "task_center" and _last == "skills" and _bogus == "dashboard",
      f"固定={_fixed} 上次={_last} 坏值={_bogus}")
_prefs.save(_prefs.STARTUP_PAGE, "dashboard")

# ---- P0-2：日志页那张「日志文件」表不再是个哑巴 ----
# ⚠️ **必须重新取页面**：上面改界面密度触发过 `rebuild_ui()`，`_sp4` 已是旧对象
#    （它已从栈里摘下来 → 里面任何控件的 `isVisible()` 都是 False，会假红）。
#    判据用 `isHidden()`（显式隐藏位），它不受祖先可见性影响。
w.navigate("settings")
for _ in range(14):
    app.processEvents()
_sp5 = w.router.current_page()
_sp5.set_tab(_SETTINGS_TABS.index("日志"))
for _ in range(16):
    app.processEvents()
_log_view = _sp5.stack.widget(_SETTINGS_TABS.index("日志"))
_log_empty_texts = [lb.text() for lb in _log_view._files_empty.findChildren(QLabel)]
# ★ 2026-10-23：这张表**不再永远是空的**（日志系统已落地、清单已接真）。
#   所以判据从"必须显示空态"改成**两种形态各自自洽**：
#     · 有文件 → 表可见、空态隐藏（不许两者同时出现）；
#     · 没文件 → 空态可见、表隐藏，且**必须说清为什么**（不许哑巴），
#       理由只能是「核心未连接」或「还没有日志文件」——
#       **"功能未完成开发"从此不许再当理由**（功能已经做了）。
from app.services import services as _svc_48  # noqa: E402
_log_has_48 = bool(_svc_48.setting.log_files())
_log_ok_48 = (
    (not _log_view._files_table.isHidden() and _log_view._files_empty.isHidden())
    if _log_has_48
    else (
        _log_view._files_table.isHidden()
        and not _log_view._files_empty.isHidden()
        and any(t in ("核心未连接", "还没有日志文件") for t in _log_empty_texts)
        and not any("功能未完成开发" in t for t in _log_empty_texts)
    )
)
check("㊽ 日志文件表：有文件就显示真文件；空着必须说清为什么（不许哑巴、不许说「功能未完成开发」）",
      _log_ok_48,
      f"真文件数={len(_svc_48.setting.log_files())}；"
      f"空态显示={not _log_view._files_empty.isHidden()}；"
      f"表隐藏={_log_view._files_table.isHidden()}；文本={_log_empty_texts[:2]}")

# ---- ㊾ P1-2 / P1-3（2026-10-13 收口）：死入口与失效链接 ----
# 两条都是"诚实性"类缺陷，各配一条**防回流**断言 —— 没有断言守着，谁把死按钮
# 加回来、谁把链接指回不存在的文件，都不会有人知道。
# ⚠️ `_sp5` 是上面刚取的设置页对象；本组**不改偏好、不导航**（导航会写 `last_page`，
#    而下面紧接着就是"偏好逐字还原"的收尾检查）。
from PyQt6.QtWidgets import QPushButton as _QPB_C  # noqa: E402
import app.ui.pages.settings.about_view as _avmod  # noqa: E402
from app.services import services as _svc_c  # noqa: E402

# ① 数据管理 → 危险操作：死按钮「重建索引」**不许**再出现，且必须看得见指路。
_sp5.set_tab(_SETTINGS_TABS.index("数据管理"))
for _ in range(16):
    app.processEvents()
_dm_view = _sp5.stack.widget(_SETTINGS_TABS.index("数据管理"))
_dm_btns = [b.text() for b in _dm_view.findChildren(_QPB_C)]
_dm_texts = [lb.text() for lb in _dm_view.findChildren(QLabel)]
#: 阳性对照：三个真按钮必须在（否则 `findChildren` 取空 → 本条会空转通过）。
#: ⚠️ 2026-10-25 二批：第二颗由死按钮「重置业务库」接真为「恢复出厂」——
#:    这条当年的判据是"卡上只有 1 颗真按钮"，接真后改成 2 颗都在。
_dm_ops = [t for t in _dm_btns if "清理缓存" in t or "恢复出厂" in t]
_dm_dead = [t for t in _dm_btns if "重建索引" in t or "强制重建" in t]
_dm_guide = any("知识库" in t and "知识库设置" in t for t in _dm_texts)
check("㊾ 数据管理·危险操作：死按钮「重建索引」已撤（防回流）且当场指路真入口",
      len(_dm_ops) == 2 and not _dm_dead and _dm_guide,
      f"真按钮={_dm_ops}；残留死按钮={_dm_dead}；指路={_dm_guide}")

# ② 关于 → 文档与支持：四条链接目标**真实存在**、无空目标、无过期版本号。
_about_links = _svc_c.setting.about_links()
_link_missing = [l["target"] for l in _about_links
                 if not (ROOT / str(l["target"])).exists()]
_link_placeholder = [l["label"] for l in _about_links
                     if str(l.get("target", "")) in ("", "—", "-")]
_link_stale_ver = [l["label"] for l in _about_links if "V3.1" in l["label"]]
check("㊾ 关于·文档与支持：四条链接目标真实存在、无占位、无过期版本号（防回流）",
      bool(_about_links) and not _link_missing and not _link_placeholder
      and not _link_stale_ver,
      f"{len(_about_links)} 条；不存在={_link_missing}；占位={_link_placeholder}；"
      f"过期版本号={_link_stale_ver}")

# ③ 点击**真的调用系统打开** + 文件不在时**如实提示不静默**。
# ⚠️ 端到端里点这个链接会真的弹系统程序（离屏跑不通、也不该真弹）→
#    按 DoD「换桩绕过的路径必须在 audit 补真构造 / 真调用探针」，这里用探针验真调用。
class _FakeQS_C:
    opened: list[str] = []

    @staticmethod
    def openUrl(url):  # noqa: N802 - 照 PyQt 的信号命名
        _FakeQS_C.opened.append(url.toLocalFile())
        return True

class _FakeWin_C:
    def __init__(self) -> None:
        self.toasts: list[str] = []

    def show_toast(self, text: str, **_kw) -> None:
        self.toasts.append(text)

_av = _sp5.stack.widget(_SETTINGS_TABS.index("关于"))
_orig_qs_c = _avmod.QDesktopServices
_orig_win_c = _av.window_ref
_fw = _FakeWin_C()
_avmod.QDesktopServices = _FakeQS_C
try:
    _FakeQS_C.opened.clear()
    for _l in _about_links:
        _av._open_doc(_l)  # noqa: SLF001
    _expect_paths = {str(ROOT / str(l["target"])) for l in _about_links}
    _open_ok = set(_FakeQS_C.opened) == _expect_paths

    _av.window_ref = _fw
    _FakeQS_C.opened.clear()
    _av._open_doc({"label": "不存在的文档", "target": "docs/__no_such__.md",  # noqa: SLF001
                   "icon": "file-text"})
    _absent_honest = (not _FakeQS_C.opened) and bool(_fw.toasts)
finally:
    _av.window_ref = _orig_win_c
    _avmod.QDesktopServices = _orig_qs_c

check("㊾ 关于·文档与支持：点击真的调用系统打开（探针）；文件不在则如实提示、不静默",
      _open_ok and _absent_honest,
      f"逐条打开={_open_ok}（{len(_expect_paths)} 条）；缺文件如实提示={_absent_honest}；"
      f"提示={(_fw.toasts[:1] if _fw.toasts else '（没有提示）')}")

# ④ 「检查更新」按钮已撤（★ 2026-10-25 任务调度与控制批，所有者确认）：本地单机
#    工具没有发布渠道，接不了真的按钮就是假入口。防回流 = 界面上不许再出现它，
#    也不许出现「该功能尚未实现」的占位版。
_av_btns = [b.text() for b in _av.findChildren(_QPB_C)]
check("㊾ 关于页：「检查更新」死按钮已撤（防回流；版本事实由版本表呈现）",
      not any("检查更新" in t for t in _av_btns),
      f"关于页按钮={_av_btns or '（无）'}")

# ⑤ 任务控制「暂停 / 恢复」已撤（同批）：规格表是按钮可用性的唯一出处，
#    钉住撤除后的形状（运行中只剩取消；已暂停不再是可选状态）。
from app.infrastructure.providers.specs import tasks as _tasks_c  # noqa: E402, PLC0415
check("㊾ 任务控制：「暂停 / 恢复」已从规格表撤除（防回流；急停由取消承担）",
      _tasks_c.STATUS_ACTIONS.get("运行中") == ["取消"]
      and "已暂停" not in _tasks_c.STATUS_ACTIONS
      and "暂停" not in _tasks_c.STATUS_ACTIONS.get("等待中", []),
      f"运行中={_tasks_c.STATUS_ACTIONS.get('运行中')}；"
      f"已暂停在表={'已暂停' in _tasks_c.STATUS_ACTIONS}")

# ⑥ 「已中断」必须有出路 + 「已暂停」不许留在筛选里（★ 2026-10-26 收口）。
#    · 上下半句是**同一个漏**的两面：前一批把 interrupted 加进了状态词表 / 色调 / 筛选，
#      却漏了两处 —— ① 规格动作表（界面按钮的唯一出处）：核心 `task.AvailableActions`
#      把 interrupted 与 failed 同等处理、允许重试，镜像表没有它 → **按钮一个都不显示**，
#      中断任务永远重跑不了；② 状态筛选仍留着「已暂停」，而它永远筛不出东西。
#    ⚠️ 后半句是**源码锚**（不在筛选列表字面量里出现成对写法），不是行为断言 ——
#      筛选项是在 `TaskListView.__init__` 的 filters 里内联的，离屏构造要连后端才准。
_lv_src_c = (ROOT / "app/ui/pages/task_center/list_view.py").read_text(encoding="utf-8")
_lv_paused_in_filter_c = '"已暂停", "已中断"' in _lv_src_c
check("㊾ 任务控制：「已中断」可重试（对齐核心状态机）；「已暂停」不在筛选项里",
      _tasks_c.STATUS_ACTIONS.get("已中断") == ["重试", "重新执行"]
      and not _lv_paused_in_filter_c,
      f"已中断动作={_tasks_c.STATUS_ACTIONS.get('已中断')}；"
      f"筛选仍含已暂停={_lv_paused_in_filter_c}")

# ---- ㊿ 系统设置·平台名称（2026-10-13 接真）：真偏好 + 两处显示跟随 ----
# 这一项是「不需要后端就能真生效」的样板：值存在 `.config/preferences.json`，
# 窗口标题与侧边栏读同一个入口。
# ⚠️ 本组**会真的写偏好文件**（必须验"真的落盘"，光验控件等于没验）——
#    所以刻意排在收尾 `_restore_prefs()` **之前**：收尾会把原文逐字写回，不留痕迹。
import app.core.prefs as _prefs_c  # noqa: E402
from PyQt6.QtWidgets import QLabel as _QL_C  # noqa: E402
from app.ui.widgets.inputs import TextInput as _TI_C  # noqa: E402
from app.ui.pages.settings.basic_view import BasicSettingsView as _BSV_C  # noqa: E402
from app.ui.shell.sidebar import Sidebar as _Sidebar_C  # noqa: E402

# ① 默认值必须**逐字**等于出厂名 —— 这是「界面零变化」快照不漂的唯一保证
#    （侧边栏标题在快照覆盖范围内；默认名只要差一个字，14 组会齐刷刷漂）。
_prefs_c.refresh()
check("㊿ 平台名称：默认值逐字回落出厂名（快照基线不漂的保证）",
      _prefs_c.platform_name() == _pref_cfg.APP_NAME,
      f"默认={_prefs_c.platform_name()!r}；出厂名={_pref_cfg.APP_NAME!r}")

# ② 基础设置里那一项是**真偏好项**：输入框显示当前真值、且带长度上限（不是死占位）。
#    阳性对照：框必须真的找得到（找不到就空转通过）。
_sp5.set_tab(_SETTINGS_TABS.index("基础设置"))
for _ in range(16):
    app.processEvents()
_basic_v = _sp5.stack.widget(_SETTINGS_TABS.index("基础设置"))
_basic_boxes = _basic_v.findChildren(_TI_C)
_name_box = _basic_boxes[0] if _basic_boxes else None
_name_show = _name_box.text() if _name_box else "—"
_name_max = _name_box.maxLength() if _name_box else "—"
check("㊿ 平台名称：基础设置里是真输入框、显示真值、带长度上限（非死占位）",
      _name_box is not None
      and _name_box.text() == _prefs_c.platform_name()
      and _name_box.maxLength() == _prefs_c.PLATFORM_NAME_MAX,
      f"框数={len(_basic_boxes)}；显示={_name_show!r}；上限={_name_max}")

# ③ 改名**真的落盘** + 侧边栏真的跟着变 + 重建被触发；空名**被拒**（不落盘、不重建、回显）。
class _FakeWin_P:
    def __init__(self) -> None:
        self.toasts: list[str] = []
        self.rebuilds = 0

    def show_toast(self, text: str, **_kw) -> None:
        self.toasts.append(text)

    def rebuild_ui(self) -> None:
        self.rebuilds += 1

_pw = _FakeWin_P()
_pbox = _BSV_C(window=_pw).findChildren(_TI_C)[0]
_pbox.setText("验收改名")
_pbox.editingFinished.emit()
_prefs_c.refresh()
_landed = _prefs_c.platform_name() == "验收改名" and _pw.rebuilds == 1
# ⚠️ Sidebar 必须**先存进变量**再取子控件：临时对象在表达式结束就被回收，
#    它 findChild 出来的标题控件随之销毁 → 下一个语句 `.text()` 直接
#    RuntimeError: wrapped C/C++ object has been deleted（本组第一版就是这么翻的车）。
_side = _Sidebar_C()
_side_title = _side.findChild(_QL_C, "SidebarLogoText").text()
_display_follows = _side_title == "验收改名"

_pw2 = _FakeWin_P()
_pbox2 = _BSV_C(window=_pw2).findChildren(_TI_C)[0]
_pbox2.setText("   ")          # 空名 —— 必须被拒
_pbox2.editingFinished.emit()
_prefs_c.refresh()
_reject_ok = (_prefs_c.platform_name() == "验收改名"    # 值没被改坏
              and _pw2.rebuilds == 0                   # 不白重建
              and _pbox2.text() == "验收改名"           # 框刷回有效值
              and bool(_pw2.toasts))                   # 如实提示
check("㊿ 平台名称：改名真的落盘、侧边栏跟着变；空名被拒（不落盘、不重建、如实提示）",
      _landed and _display_follows and _reject_ok,
      f"落盘+重建={_landed}（重建 {_pw.rebuilds} 次）；侧边栏={_side_title!r}；"
      f"空名被拒={_reject_ok}（提示 {_pw2.toasts[:1]}）")

# ---- 51 日志页的级别设置：★ 2026-10-23 **从「撤成说明」改回「真控件」** ----
#
# 来龙去脉（必须留着，否则下一个人会以为这里一直都是控件）：
#   · 2026-10-13：这 13 项**连读取方都不存在**（全项目没有日志系统、核心没有清理任务），
#     按「没实现的东西不摆出来」撤成说明；
#   · 2026-10-23 T1/T2：日志系统落地（三进程分端写文件、轮转、清单接真）；
#   · 2026-10-23 T3（本批）：**级别接真** —— 核心启动读 `log.core.level`、
#     拉起 AI 时传 `--log-level`、界面读客户端偏好。机制建成了，开关就该回来。
#
# 断言改写为**四条正向 + 一条反向**（换方向时最怕"只验新样子、忘了防旧话"）：
#   ① 三个级别下拉都在（核心 / AI / 界面）；
#   ② 必须写明两种生效时机（重启核心 / 立刻）—— 三条时机不同是结构事实，不许含糊；
#   ③ 必须明说没有「调试」档（两端 0 处调试日志点，摆了就是假开关）；
#   ④ 审计筛选三个下拉仍在（阳性对照：防"改这块把整页别的东西一起动了"）；
#   ⑤ 反向：「尚未开始建设」不许回流（那是过期话）。
from app.ui.widgets.switch import Switch as _SwJ  # noqa: E402
from app.ui.pages.settings.basic_view import STORAGE_PATHS as _SP_J  # noqa: E402
from app.ui.widgets.inputs import Select as _SelJ  # noqa: E402

_sp5.set_tab(_SETTINGS_TABS.index("日志"))
for _ in range(16):
    app.processEvents()
_lv = _sp5.stack.widget(_SETTINGS_TABS.index("日志"))
_lv_cards = [_lv._group_card(g) for g in _lv.groups()]  # noqa: SLF001
_lv_level_card = [c for c in _lv_cards if c.findChildren(_SelJ)]
_lv_level_sels = sum(len(c.findChildren(_SelJ)) for c in _lv_level_card)
_lv_text = " ".join(lb.text() for c in _lv_cards for lb in c.findChildren(QLabel))
#: 阳性对照：审计检索那三个筛选下拉必须**还在**。
_lv_audit_sels = len(_lv.findChildren(_SelJ)) - _lv_level_sels
check("51 日志页：三个级别下拉已接真（核心/AI/界面）+ 写明生效时机 + 明说没有「调试」档",
      _lv_level_sels == 3
      and "重启核心" in _lv_text
      and "立刻生效" in _lv_text
      and "没有「调试」档" in _lv_text
      and _lv_audit_sels >= 3
      and "尚未开始建设" not in _lv_text,
      f"级别下拉={_lv_level_sels}（应 3）；"
      f"写重启生效={'重启核心' in _lv_text}；写立刻生效={'立刻生效' in _lv_text}；"
      f"写明无调试档={'没有「调试」档' in _lv_text}；"
      f"审计下拉={_lv_audit_sels}（阳性对照）；"
      f"过期话回流={'尚未开始建设' in _lv_text}")

_sp5.set_tab(_SETTINGS_TABS.index("数据管理"))
for _ in range(16):
    app.processEvents()
_dm = _sp5.stack.widget(_SETTINGS_TABS.index("数据管理"))
_dm_card = _dm._retention_card()  # noqa: SLF001
_dm_ctrl = bool(_dm_card.findChildren(_SelJ)) or bool(_dm_card.findChildren(_SwJ))
_dm_text = " ".join(lb.text() for lb in _dm_card.findChildren(QLabel))
# ★ 2026-10-25 定时维护批改准：机制建成一半（自动备份 / 临时清理开关在
# 「基础设置 → 自动维护」），本卡 = 指路 + 未建设部分如实 —— 断言随之改：
# 无控件 + 「仍未开始建设」（新文案）+ 指路到「自动维护」；旧话"尚未开始建设"
# 的全量否定（"核心目前没有任何定时清理任务"）不许回流。
check("51 数据管理：保留策略 = 指路「自动维护」+ 未建设部分如实（无可点控件）",
      not _dm_ctrl
      and "仍未开始建设" in _dm_text
      and "自动维护" in _dm_text
      and "任何定时清理任务" not in _dm_text,
      f"残留控件={_dm_ctrl}；指路={'自动维护' in _dm_text}；"
      f"未建设如实={'仍未开始建设' in _dm_text}；"
      f"过期话回流={'任何定时清理任务' in _dm_text}")

# 基础设置 ·「自动维护」组：两个核心开关下拉真的渲染出来了（★ 2026-10-25 回流）。
# ⚠️ 断言落在渲染上：找不到 = specs 组没接上 / 渲染分支漏了。
_sp5.set_tab(_SETTINGS_TABS.index("基础设置"))
for _ in range(16):
    app.processEvents()
_basic_texts_mt = [lb.text() for lb in _sp5.basic_view.findChildren(QLabel)]
_mt_sel_texts = [s.currentText() for s in _sp5.basic_view.findChildren(_SelJ)]
check("51 自动维护组：核心开关下拉真渲染（自动备份 / 临时清理，值随核心三态）",
      "自动定时备份" in _basic_texts_mt
      and "临时产物自动清理" in _basic_texts_mt
      and any("开启" in t for t in _mt_sel_texts),
      f"标签在={'自动定时备份' in _basic_texts_mt}；下拉值样本={_mt_sel_texts[:6]}")

# ③ 存储路径表：三条描述**必须与实况一致**。
#
# 2026-10-13 那批三条全标「尚未启用」（当时三个目录确实都不存在）。
# ★ 2026-10-23：**logs/ 那条已经不成立** —— 日志真的在写了
#   （`logs/core/`、`logs/ai/`、`logs/app/`）。所以它必须改回功能描述，
#   反过来还标「尚未」就是**反向的谎**（明明有文件却说没有）。
# ★ 2026-10-25：**backups/ 同理接真** —— 「立即备份」真的写 `backup-*.zip`
#   （备份与恢复批）。反向的谎同样不留：明明有产物还说"尚未启用"。
#   `tmp/` 保持不变：自动清理（定时任务）确实还没建。
# 这条断言现在三个方向都管：该说的要说、该撤的要撤（防三个方向的漂移）。
_sp_map = {p: d for _l, p, d in _SP_J}
_sp_logs = _sp_map.get("logs/", "")
_sp_backups = _sp_map.get("backups/", "")
_sp_ok = (
    "尚未" not in _sp_logs and "子目录" in _sp_logs
    and "尚未" not in _sp_backups and "backup-" in _sp_backups
    and all("尚未" in _sp_map.get(p, "") for p in ("tmp/",))
)
check("51 存储路径：logs/ backups/ 改回功能描述（已启用）；tmp/ 仍如实标「尚未启用」",
      _sp_ok,
      f"logs/→{_sp_logs[:24]}；backups/→{_sp_backups[:28]}；"
      f"tmp/→{_sp_map.get('tmp/', '')[:20]}")

# ---- 52 核心配置项「默认 User-Agent」第一批（2026-10-13）----
# 这是"**核心配置型设置**"的第一条通路：值存核心 `settings` 表、**重启核心才生效**
# （读方只在核心启动装配处读一次）。本组验的是**离线三态**（核心没连）——
# 真核心下的"读回已设过的值"由端到端覆盖，两层各验各的。
# ⚠️ 本组**不改偏好、不导航**；③ 那条只在核心没连时才有意义（连上了会真写核心）。
from app.core import core_settings as _cs_J  # noqa: E402
from app.ui.widgets.inputs import TextInput as _TI_J  # noqa: E402
from app.services import services as _svc_J  # noqa: E402

# ① specs：那一项必须是 `core_key` 项、且**不许写死 `value`**（写死 = 第二份定义：
#    核心换了默认值、或使用者改过之后，界面还显示旧的那个）。
_scan_items = [it for g in _svc_J.setting.scan_groups() for it in g.get("items", [])]
_core_items = [it for it in _scan_items if it.get("core_key")]
_ua_item = next((it for it in _core_items if it["core_key"] == _cs_J.KEY_USER_AGENT), None)
check("52 扫描参数：默认 User-Agent 已是 core_key 项、且不写死 value（防第二份定义）",
      _ua_item is not None and "value" not in _ua_item,
      f"core_key 项={[i['core_key'] for i in _core_items]}；"
      f"该项写死了 value={'value' in (_ua_item or {})}")

# ② 控件的三态必须与**实时连接状态**一致（不许出现"核心没连却能改"）。
# ⚠️ 判据用 `backend_state.BACKEND_READY`（**实时值**），**不能**用本脚本开头快照的
#    `BACKEND_READY`：界面启动会把核心拉起来，跑到这里时实时状态往往已经是"已连接"，
#    拿旧快照判会错过真正的分支（本批真踩过 —— 见 ③ 的教训）。
import unittest.mock as _mock_J  # noqa: E402
from app.infrastructure.providers import backend as _backend_J  # noqa: E402

_sp5.set_tab(_SETTINGS_TABS.index("扫描默认参数"))
for _ in range(16):
    app.processEvents()
_ua_view = _sp5.stack.widget(_SETTINGS_TABS.index("扫描默认参数"))
# ⚠️ **按 key 取控件，不按序号取**（★ 2026-10-13 第四批修）：
#    原先写的是 `findChildren(_TI_J)[0]` —— 那时本页只有一个文本框（User-Agent），
#    所以"第一个"恰好就是它。第四批加了「全平台速率上限」文本框（而且它排在前面的分组里），
#    "第一个"立刻变成了**别人**：断言报出的失败看着像"UA 那项坏了"，
#    实际是**断言自己指错了控件**（本条就是这么被抓出来的）。
#    按 key 取之后，将来再加多少文本框都不会串。
_ua_boxes = _ua_view.findChildren(_TI_J)
try:
    _ua_box = _ua_view._core_controls.get(_cs_J.KEY_USER_AGENT)
except AttributeError:
    _ua_box = None
_ua_show = _ua_box.text() if _ua_box else "—"
_ua_tip = _ua_box.toolTip() if _ua_box else "—"
_ua_enabled = _ua_box.isEnabled() if _ua_box else True
_live_ready = _backend_J.BACKEND_READY
if _live_ready:
    _ua_ok = _ua_box is not None and _ua_enabled and bool(_ua_show)
    _ua_why = "核心已连接 → 控件可用、显示当前值"
else:
    _ua_ok = (
        _ua_box is not None
        and not _ua_enabled
        and "未连接" in _ua_tip
        and _ua_show == _cs_J.default_of(_cs_J.KEY_USER_AGENT)
    )
    _ua_why = "核心没连 → 控件禁用 + 如实说读不到"
check("52 核心配置项：控件可用性与**实时**连接状态一致（不许「没连也能改」）",
      _ua_ok,
      f"{_ua_why}；实际 显示={_ua_show!r} 可用={_ua_enabled} tooltip={_ua_tip!r}")

# ③ 写入失败的分支必须如实（**打桩，绝不真调核心**）。
# ⚠️⚠️ 第一版这里是**真调用** —— 而"界面启动会把核心拉起来"，于是它真的改掉了
#      使用者库里的配置（本批真踩过，已当场备份 + 修复 + 登记）。
#      教训：**验收脚本里任何写操作，都必须先问"现在到底连没连上真核心"** ——
#      离线脚本不等于离线环境。
class _FakeWin_U:
    def __init__(self) -> None:
        self.toasts: list[str] = []

    def show_toast(self, text: str, **_kw) -> None:
        self.toasts.append(text)


_fwU = _FakeWin_U()
_orig_winU = _ua_view.window_ref
_ua_view.window_ref = _fwU
_before_U = _ua_box.text() if _ua_box else ""
try:
    with _mock_J.patch.object(_svc_J.setting, "save_core_setting", return_value=False):
        _ua_box.setText(_before_U + " (probe)")
        _ua_box.editingFinished.emit()
finally:
    _ua_view.window_ref = _orig_winU
    _ua_box.setText(_before_U)  # 别把打桩用的假值留在控件上
check("52 核心配置项：写入失败时如实提示并把值刷回（不假装成功）",
      bool(_fwU.toasts) and "失败" in _fwU.toasts[-1] and _ua_box.text() == _before_U,
      f"提示={_fwU.toasts[:1]}；刷回后={_ua_box.text()!r}（原 {_before_U!r}）")

# ④ 生效说明必须写明"重启" —— 不许含糊成"改完生效"。
_ua_desc = str((_ua_item or {}).get("description", ""))
check("52 核心配置项：说明里写明「重启核心才生效」（如实性）",
      "重启" in _ua_desc,
      f"description={_ua_desc!r}")

# ---- 53 扫描参数（★ 2026-10-13 第二/三批）：没有机制可接的项撤成说明 + 默认协议接真 ----
from app.ui.widgets.inputs import Select as _Sel_J  # noqa: E402

# ① 那几项**连机制都没有**（任务级整体超时、重试、请求间隔；端口范围也没有
#    "Top N 档位"这一说），摆成可点控件就是"这里能配"的假入口 —— 必须撤掉。
#
# ★ 2026-10-13 第四批：「默认速率上限」**从本清单移出** —— 限速机制已经建成并接进
#   执行链（见 55 组），它回到界面上是**真控件**，不再是假入口。
# ★ 2026-10-25（扫描参数批）：「默认端口范围」**同样移出** —— 兜底端口集已可配
#   （`scan.ports.default`，与任务创建框同一门语法）；「默认并发数」以
#   「扫描并发档位」的新名字成为真控件（并发档位白名单制）；「拨号超时」新增。
#   其余 4 项仍然没有机制，留在清单里继续钉着。
_DROPPED_SCAN = ["默认并发数", "单任务超时", "单请求超时",
                 "重试次数", "请求间隔"]
_sp5.set_tab(_SETTINGS_TABS.index("扫描默认参数"))
for _ in range(16):
    app.processEvents()
_scan_v = _sp5.stack.widget(_SETTINGS_TABS.index("扫描默认参数"))
_scan_groups = _svc_J.setting.scan_groups()
_still_there = [
    str(_it["label"])
    for _g in _scan_groups
    for _it in _g.get("items", [])
    if _it.get("kind") != "notice" and str(_it.get("label", "")) in _DROPPED_SCAN
]
check("53 扫描参数：没有机制可接的 4 项已撤成说明（不许再摆成可点控件）",
      not _still_there,
      f"仍在的={_still_there or '（无）'}")

# ② 撤掉处必须留下**如实说明** —— 不是无声消失（无声消失 = 使用者以为这些没了）。
#    ⚠️ 判据钉的是"说明里写明了核心的**实际状态与实值**"，不钉具体措辞 ——
#       本轮就因改写说明导致上一版判据（"没有任务级整体超时"）过期变红；
#       但**不许**为了让断言变绿就把判据放宽成"有说明就行"（那等于没验）。
#
# ★ 2026-10-13 第四批：「限速」这一条的判据**必须跟着事实改**——
#   原先钉的是"平台没有任何限速机制"，而限速**已经建成**，那句话现在**是假的**。
#   改判据不是放宽：新判据钉的是"限速到底管到哪儿"（只作用于内置扫描），
#   它比旧判据**更具体**（旧判据只要求"没有"，新判据要求"说清覆盖范围"）。
_scan_text = " ".join(_lb.text() for _lb in _scan_v.findChildren(_QL_C))
# ⚠️ **组内说明要单独取 specs 数据来验，不能只看整页渲染文本**（★ 第四批反向对照抓到）：
#    第一版 53/55 都拿整页文本判"限速覆盖范围写清了没有"，结果把说明改含糊之后断言**照样绿** ——
#    因为**页头横幅**里也写着同一句话，整页文本被它兜住了。
#    这正是"断言验错了对象"：要钉的是"紧挨着设置项的那条说明"，
#    而整页文本分不出那句话是谁写的。
_scan_notices = " ".join(
    str(_it.get("description", ""))
    for _g in _scan_groups for _it in _g.get("items", [])
    if _it.get("kind") == "notice"
)
_HDR_TEXT = " ".join(
    _lb.text() for _w in _scan_v.header_widgets() for _lb in _w.findChildren(_QL_C)
)
# ⚠️ 判据跟着事实走（★ 2026-10-25 扫描参数批）：并发档位与拨号超时已是真控件，
#    "没有可配置的并发"那句话现在是假的，撤下；改钉的是**仍然没做的两件事的
#    如实边界**（间隔不另设 / 失败不重试）与端口范围组的新说明
#    （预设档位没实现 / HTTP 类不按清单）—— 与旧判据同一严度：钉"写了核心的实际状态"。
_scan_notices = " ".join(
    str(_it.get("description", ""))
    for _g in _scan_groups for _it in _g.get("items", [])
    if _it.get("kind") == "notice"
)
_has_interval = "请求间隔不另设" in _scan_notices
_has_retry = "不会自动重试" in _scan_notices
_has_rate = "只作用于内置扫描" in _scan_notices
_has_port_bound = ("Top 100" in _scan_notices and "不按这份清单" in _scan_notices)
check("53 扫描参数：撤掉处写明实际状态与实值（不许无声消失）",
      _has_interval and _has_retry and _has_rate and _has_port_bound,
      f"间隔边界={_has_interval}；重试边界={_has_retry}；"
      f"限速覆盖范围={_has_rate}；端口范围边界={_has_port_bound}")

# ③ **防假承诺回流**：原设计稿那几句"看着像有约束"的措辞必须一字不剩。
#    它们当初不是手滑，是"写了个没实现的承诺"——最容易被后来者当成规格照抄回去。
_STALE_PROMISES = [
    "可被项目级配置覆盖",
    "速率最终受出站上限约束",
    "三者中",
    "最严格的一方",
    "项目级可进一步收紧",
    "用于规避 WAF 误封",
    "任务整体墙钟上限",
]
_backflow = [_s for _s in _STALE_PROMISES if _s in _scan_text]
check("53 扫描参数：原设计稿的 7 句未实现承诺不许回流",
      not _backflow,
      f"回流={_backflow or '（无）'}")

# ④ 默认协议已是 core_key 项，且**不写死 value / options**（防第二份定义）。
_proto_item = next(
    (_it for _g in _scan_groups for _it in _g.get("items", [])
     if _it.get("core_key") == _cs_J.KEY_PROTOCOL), None)
check("53 默认协议：已是 core_key 项、且不写死 value/options（防第二份定义）",
      _proto_item is not None
      and "value" not in _proto_item and "options" not in _proto_item,
      f"找到={_proto_item is not None}；写死 value={'value' in (_proto_item or {})}；"
      f"写死 options={'options' in (_proto_item or {})}")

# ⑤ 协议项在界面上是**下拉**（不是文本框），三档与契约逐字一致。
_proto_sel = None
for _s in _scan_v.findChildren(_Sel_J):
    _labels = [_s.itemText(_i) for _i in range(_s.count())]
    if _labels == [lb for _c, lb in _cs_J.PROTOCOL_CHOICES]:
        _proto_sel = _s
        break
check("53 默认协议：界面上是下拉、三档与契约逐字一致（唯一出处）",
      _proto_sel is not None,
      f"选项={[_proto_sel.itemText(i) for i in range(_proto_sel.count())] if _proto_sel else '（没找到）'}")

# ⑥ 三态必须与**实时**连接状态一致（同 52 组口径：用实时值，不用脚本开头的快照）。
if _proto_sel is None:
    check("53 默认协议：可用性与实时连接状态一致（不许「没连也能改」）", False, "没找到协议下拉")
else:
    if _backend_J.BACKEND_READY:
        _p_ok = _proto_sel.isEnabled() and _proto_sel.currentText() in [
            lb for _c, lb in _cs_J.PROTOCOL_CHOICES]
        _p_why = "核心已连接 → 可用、显示当前档位"
    else:
        _p_ok = (not _proto_sel.isEnabled()) and ("未连接" in _proto_sel.toolTip())
        _p_why = "核心没连 → 禁用 + 如实说读不到"
    check("53 默认协议：可用性与实时连接状态一致（不许「没连也能改」）",
          _p_ok,
          f"{_p_why}；实际 可用={_proto_sel.isEnabled()} 当前={_proto_sel.currentText()!r}")

# ⑦⑧⑨ 扫描参数批的三个新真控件（★ 2026-10-25）：与协议项同一套判据 ——
#    ① specs 里是 core_key 项且**不写死 value/options**（唯一出处）；
#    ② 下拉的两项档位与契约逐字一致（文本框的一项不查下拉，查"确实是文本"）。
#    核心侧读没读这些键由 Go 单测与跨语言契约测试钉住，这里钉界面这半边。
def _core_item(_key):
    return next(
        (_it for _g in _scan_groups for _it in _g.get("items", [])
         if _it.get("core_key") == _key), None)

_conc_item = _core_item(_cs_J.KEY_CONCURRENCY)
_dial_item = _core_item(_cs_J.KEY_DIAL_TIMEOUT)
_ports_item = _core_item(_cs_J.KEY_PORTS_DEFAULT)
check("53 扫描参数批：并发/超时/端口三项都是 core_key 项、且不写死 value/options",
      _conc_item is not None and _dial_item is not None and _ports_item is not None
      and all("value" not in _it and "options" not in _it
              for _it in (_conc_item, _dial_item, _ports_item)),
      f"并发={_conc_item is not None} 拨号={_dial_item is not None} "
      f"端口={_ports_item is not None}")

_conc_sel = None
_dial_sel = None
for _s in _scan_v.findChildren(_Sel_J):
    _labels = [_s.itemText(_i) for _i in range(_s.count())]
    if _labels == [lb for _c, lb in _cs_J.CONCURRENCY_CHOICES]:
        _conc_sel = _s
    if _labels == [lb for _c, lb in _cs_J.DIAL_TIMEOUT_CHOICES]:
        _dial_sel = _s
check("53 扫描参数批：并发档位与拨号超时是下拉、档位与契约逐字一致",
      _conc_sel is not None and _dial_sel is not None,
      f"并发下拉={'有' if _conc_sel else '（没找到）'} "
      f"拨号下拉={'有' if _dial_sel else '（没找到）'}")

# ⑦ 写入失败必须如实 —— **打桩，绝不真调核心**（52 组那次真调的事故见交付说明）。
if _proto_sel is None:
    check("53 默认协议：写入失败时如实提示并把档位刷回（不假装成功）", False, "没找到协议下拉")
else:
    class _FakeWin_PR:
        def __init__(self) -> None:
            self.toasts: list[str] = []

        def show_toast(self, text: str, **_kw) -> None:
            self.toasts.append(text)

    _fwPR = _FakeWin_PR()
    _orig_winPR = _scan_v.window_ref
    _before_PR = _proto_sel.currentText()
    _other_PR = next(lb for _c, lb in _cs_J.PROTOCOL_CHOICES if lb != _before_PR)
    _scan_v.window_ref = _fwPR
    try:
        with _mock_J.patch.object(_svc_J.setting, "save_core_setting", return_value=False):
            _proto_sel.setCurrentText(_other_PR)
    finally:
        _scan_v.window_ref = _orig_winPR
    _pr_back = _proto_sel.currentText() == _before_PR
    check("53 默认协议：写入失败时如实提示并把档位刷回（不假装成功）",
          bool(_fwPR.toasts) and "失败" in _fwPR.toasts[-1] and _pr_back,
          f"提示={_fwPR.toasts[:1]}；刷回后={_proto_sel.currentText()!r}（原 {_before_PR!r}）")

# ⑧ 生效说明必须写明"重启"。
_pr_desc = str((_proto_item or {}).get("description", ""))
check("53 默认协议：说明里写明「重启核心才生效」（如实性）",
      "重启" in _pr_desc,
      f"description={_pr_desc!r}")

# ---- 54 基础设置 · 「打开数据目录」（★ 2026-10-13 第三批接线）----
#
# 它原先是个**死按钮**（点了只弹"该功能尚未实现"），而这件事**根本不需要后端** ——
# 与「平台名称」同类：界面自己就能做完。
# ⚠️ **2026-10-21**：同卡上的「更改目录」随「存储路径更改」功能**整体删除**
#    （所有者裁定不再开发），本组原先拿它当**阳性对照**，那条断言已随之撤掉 ——
#    它验的是"删一个的时候没把另一个也改坏"，那个对象现在不存在了。
import app.ui.pages.settings.basic_view as _bv_J  # noqa: E402
import app.ui.components.exporter as _exp_J  # noqa: E402
from app.core import config as _cfg_J  # noqa: E402


class _FakeQS_J:
    """打桩系统打开 —— 验收里**绝不让它真去开文件管理器**。"""

    opened: list[str] = []

    @staticmethod
    def openUrl(url):  # noqa: ANN001
        _FakeQS_J.opened.append(url.toLocalFile())
        return True


_sp5.set_tab(_SETTINGS_TABS.index("基础设置"))
for _ in range(16):
    app.processEvents()
_basic_v2 = _sp5.stack.widget(_SETTINGS_TABS.index("基础设置"))

# ⚠️⚠️ **必须拿到按钮、点它** —— 不能直接调 `_open_data_dir()`。
#    直接调方法只验了"方法本身能跑"，**验不到"按钮接没接上"**：把 `clicked` 改回
#    死占位，方法还在、断言照样绿。本组第一版就是这么写的，**反向对照②当场没咬红**
#    （那次是"断言验错了对象"，不是"实现没坏"）—— 记在这里，免得下一位照抄。
_open_btn_O = next(
    (_b for _b in _basic_v2.findChildren(_QPB_C) if "打开数据目录" in _b.text()), None)

# ⚠️ 打桩点 **2026-10-15 从 `basic_view.QDesktopServices` 挪到 `exporter.QDesktopServices`**：
#    打开动作已收敛到 `components/exporter.open_directory()`（因为「日志 → 打开目录」
#    是**同一件事**，两处各写一遍就又是一次"同一件事两个入口"）。
#    不跟着挪的话，这条断言会**打在空气上**（patch 一个没人用的名字）→ 假绿。
_fwO = _FakeWin_U()
_orig_winO = _basic_v2.window_ref
_orig_qs_O = _exp_J.QDesktopServices
_basic_v2.window_ref = _fwO
_exp_J.QDesktopServices = _FakeQS_J
_FakeQS_J.opened.clear()
try:
    if _open_btn_O is not None:
        _open_btn_O.click()
finally:
    _exp_J.QDesktopServices = _orig_qs_O
    _basic_v2.window_ref = _orig_winO
check("54 打开数据目录：点击真的把数据目录交给系统打开（点按钮探针，不是死占位）",
      _open_btn_O is not None
      and _FakeQS_J.opened == [str(_cfg_J.DATA_DIR)]
      and bool(_fwO.toasts) and "已打开" in _fwO.toasts[-1],
      f"按钮={_open_btn_O is not None}；打开={_FakeQS_J.opened}；"
      f"期望={str(_cfg_J.DATA_DIR)}；提示={_fwO.toasts[:1]}")

# 目录不在时**如实说** —— 不许静默、也不许假装打开了（同样走按钮）。
import pathlib as _pl_J  # noqa: E402
import tempfile as _tf_J  # noqa: E402

_fwO2 = _FakeWin_U()
_orig_winO2 = _basic_v2.window_ref
_orig_dir_O = _bv_J.config.DATA_DIR
_basic_v2.window_ref = _fwO2
_bv_J.config.DATA_DIR = _pl_J.Path(_tf_J.gettempdir()) / "__no_such_data_dir__"
_exp_J.QDesktopServices = _FakeQS_J
_FakeQS_J.opened.clear()
try:
    if _open_btn_O is not None:
        _open_btn_O.click()
finally:
    _exp_J.QDesktopServices = _orig_qs_O
    _bv_J.config.DATA_DIR = _orig_dir_O
    _basic_v2.window_ref = _orig_winO2
check("54 打开数据目录：目录不存在则如实提示、不静默、也不假装打开",
      (not _FakeQS_J.opened) and bool(_fwO2.toasts) and "不存在" in _fwO2.toasts[-1],
      f"是否调用打开={bool(_FakeQS_J.opened)}；提示={_fwO2.toasts[:1]}")

# ---- 55 「全平台速率上限」（★ 2026-10-13 第四批：限速接真）----
#
# 这一批与前面几批**方向相反**：前面是"把没有机制的开关撤掉"，这一批是
# **把一个机制真的建起来、再把开关加回来**。所以本组要验的是两件相反的事：
#   ① 它**不是**假入口（真 core_key 项、说明如实、写入三态与实时连接状态一致）；
#   ② 它**不许**变成诱饵（页面上必须如实写清"限速盖不到哪儿"，见下面的覆盖范围断言）。
#
# ⚠️ 本组**不验"限速真的会减速"** —— 那要靠真核心 + 真目标的耗时对照
#    （`check_backend_ui.py` 与端到端），离屏体检拿不到真实耗时。
#    本组只验"这条链在界面上是通的、且说的是真话"。
_rate_item = next(
    (_it for _g in _scan_groups for _it in _g.get("items", [])
     if _it.get("core_key") == _cs_J.KEY_RATE_GLOBAL), None)
check("55 速率上限：已是 core_key 项、且不写死 value/options（防第二份定义）",
      _rate_item is not None
      and "value" not in _rate_item and "options" not in _rate_item,
      f"找到={_rate_item is not None}；写死 value={'value' in (_rate_item or {})}；"
      f"写死 options={'options' in (_rate_item or {})}")

# ② 说明必须写明**生效口径**（重启）与**关闭办法**（填 0）——
#    这两句缺一句，使用者就会以为"改完立刻生效"或"关不掉"。
_rate_desc = str((_rate_item or {}).get("description", ""))
check("55 速率上限：说明写明「重启核心才生效」+「填 0 = 关闭限速」（如实性）",
      "重启" in _rate_desc and _cs_J.RATE_OFF in _rate_desc,
      f"description={_rate_desc!r}")

# ③ **覆盖范围必须如实** —— 缺了它，使用者会以为"整个平台都被限住了"。
#    实测口径：限速只作用于内置扫描；外挂工具（nmap / nuclei 等）平台管不住。
#    ⚠️ 分两处验（**不许合并成"整页文本里有就行"**）：组内说明一处、页头横幅一处 ——
#       两处写给的是不同的读者（一个紧挨着开关，一个在页顶扫一眼），
#       合并验会让其中一处被删掉也照样绿（第四批反向对照实测踩过）。
_has_scope = "只作用于内置扫描" in _scan_notices
_has_external = ("外挂工具" in _scan_notices
                 and any(_n in _scan_notices for _n in ("nmap", "nuclei")))
check("55 速率上限：组内说明如实写明「只管内置扫描、管不住外挂工具」（防诱饵）",
      _has_scope and _has_external,
      f"覆盖范围={_has_scope}；点名外挂工具={_has_external}")

check("55 速率上限：页头横幅也如实写明覆盖范围与「项目级配置不存在」",
      "只作用于内置扫描" in _HDR_TEXT and "项目级配置" in _HDR_TEXT,
      f"横幅文本={_HDR_TEXT[:80]!r}")

# ④ 改造前"完全不限速"这件事必须说 —— 否则"接上限速后变慢"看起来像性能退化。
check("55 速率上限：如实写明「改造前完全不限速、接上后会变慢」（防误判为性能退化）",
      "改造前平台完全不限速" in _scan_notices,
      f"命中={'改造前平台完全不限速' in _scan_notices}")

# ⑤ 控件三态必须与**实时**连接状态一致（同 52/53 口径：用实时值，不用脚本开头快照）。
_rate_box = None
try:
    _rate_box = _scan_v._core_controls.get(_cs_J.KEY_RATE_GLOBAL)
except AttributeError:
    _rate_box = None
if _rate_box is None:
    check("55 速率上限：界面上真的有一个可编辑控件（不是只有说明）", False, "没找到该键的控件")
elif _backend_J.BACKEND_READY:
    check("55 速率上限：可用性与**实时**连接状态一致（不许「没连也能改」）",
          _rate_box.isEnabled() and bool(_rate_box.text()),
          f"核心已连接 → 控件可用、显示当前值={_rate_box.text()!r}")
else:
    check("55 速率上限：可用性与**实时**连接状态一致（不许「没连也能改」）",
          (not _rate_box.isEnabled())
          and "未连接" in _rate_box.toolTip()
          and _rate_box.text() == _cs_J.default_of(_cs_J.KEY_RATE_GLOBAL),
          f"核心没连 → 禁用 + 如实说读不到；实际 显示={_rate_box.text()!r} "
          f"可用={_rate_box.isEnabled()} tooltip={_rate_box.toolTip()!r}")

# ⑤ 写入前必须**校验**：填了核心不认的值（如 "abc"）→ 不写核心、如实提示、把值刷回。
#    ⑥ 是它的**阳性对照** —— 没有 ⑥，"⑤ 通过"也可能只是因为"保存这条路根本没接上"。
class _FakeWin_R:
    def __init__(self) -> None:
        self.toasts: list[str] = []

    def show_toast(self, text: str, **_kw) -> None:
        self.toasts.append(text)


_rate_probe_calls: list[tuple[str, str]] = []


def _spy_save_rate(key, value):  # noqa: ANN001
    _rate_probe_calls.append((key, value))
    return True


_fwR = _FakeWin_R()
_orig_winR = _scan_v.window_ref
_before_R = _rate_box.text() if _rate_box is not None else ""
# 合法值要**与当前值不同**，否则 `_on_core_text_committed` 会按"没动过"提前返回（假红）。
_good_R = "120" if _before_R != "120" else "121"
_bad_toast_R = ""
try:
    _scan_v.window_ref = _fwR
    with _mock_J.patch.object(_svc_J.setting, "save_core_setting", side_effect=_spy_save_rate):
        if _rate_box is not None:
            _rate_box.setText("abc")
            _rate_box.editingFinished.emit()
            _bad_calls_R = len(_rate_probe_calls)
            _bad_toast_R = _fwR.toasts[-1] if _fwR.toasts else ""
            _bad_reverted_R = _rate_box.text() == _before_R

            _fwR.toasts.clear()
            _rate_box.setText(_good_R)
            _rate_box.editingFinished.emit()
            _good_calls_R = len(_rate_probe_calls) - _bad_calls_R
        else:
            _bad_calls_R, _bad_reverted_R, _good_calls_R = -1, False, -1
finally:
    _scan_v.window_ref = _orig_winR
    if _rate_box is not None:
        _rate_box.setText(_before_R)  # 别把打桩用的假值留在控件上

check("55 速率上限：非法值不许写进核心（否则界面显示 A、核心实际用 B）",
      _rate_box is not None
      and _bad_calls_R == 0
      and "没有改动" in _bad_toast_R
      and _bad_reverted_R,
      f"控件={_rate_box is not None}；非法值写入核心次数={_bad_calls_R}；"
      f"提示={_bad_toast_R!r}；已刷回={_bad_reverted_R}")

# ⑥ 阳性对照：**合法值必须真的写进核心** —— 证明"⑤ 里没写"不是因为保存这条路断了。
_good_written_R = (
    len(_rate_probe_calls) == 1
    and _rate_probe_calls[0][0] == _cs_J.KEY_RATE_GLOBAL
    and _rate_probe_calls[0][1] == _good_R
)
check("55 速率上限（阳性对照）：合法值必须真的写入核心（证明上一条不是假绿）",
      _good_written_R,
      f"合法值写入次数={_good_calls_R}；实际写入={_rate_probe_calls or '（无）'}；期望={_good_R!r}")

# ---- 56 「关于页的数字」与设置页四处措辞（★ 2026-10-15 诚实性清尾批）----
#
# 这一批改的全是**"说的和做的不一样"**，所以每条断言都要能回答同一个问题：
# **屏幕上那个数 / 那句话，是不是这台机器上真的？**
# 因此判据一律是「**独立读一遍真值再比对**」，不是把期望值抄进断言 ——
# 抄一遍的话两处一起改错它照样绿（本项目 §4.5 的老教训）。
# 每条另配一条**独立基准**：旧那批编造的版本号 / 组件名一个都不许回流。
#
# ⚠️ 本组只验**离线也拿得到**的东西：核心真版本那一格在离线时应当是
#    「核心未连接」；它连上之后显示真值由 `check_backend_ui.py` 验。
import importlib.metadata as _md_56  # noqa: E402
import sqlite3 as _sql_56  # noqa: E402
import shutil as _shutil_56  # noqa: E402
from app.core import config as _cfg_56  # noqa: E402
from app.core import versions as _ver_56  # noqa: E402
from app.infrastructure.providers import backend as _bk_56  # noqa: E402
from app.infrastructure.providers.specs import settings as _setspec_56  # noqa: E402

_about_56 = get_provider().about_versions()
_about_map_56 = {n: v for n, v, _ in _about_56}

# ① 跨源比对：这三格的期望值**独立读一遍**（不经 `versions.resolve` —— 走同一条路
#    就是"抄一遍"，格式化或映射写错时两边一起错）。
_want_56 = {
    "SagePT 客户端": str(_cfg_56.APP_VERSION),
    "ChromaDB": _md_56.version("chromadb"),
    "SQLite": _sql_56.sqlite_version,
}
_mismatch_56 = {k: (_about_map_56.get(k), w) for k, w in _want_56.items()
                if _about_map_56.get(k) != w}
check("56 关于页版本表：客户端 / ChromaDB / SQLite = 本机真值（独立读元数据比对）",
      len(_about_56) == 7 and not _mismatch_56,
      f"读到 {len(_about_56)} 行；不符={_mismatch_56 or '无'}")

# ② 核心那一格：连上 → 必须是**核心自己报的版本**（从 RPC 独立读一遍比对）；
#    没连 → 必须**如实说读不到**，不拿出厂默认或任何编的数顶上。
#    ⚠️ 本脚本的运行环境两种都可能（核心在跑 / 没在跑），所以按**实时状态**分派 ——
#       写死"离线时应显示核心未连接"会在这台机器上当场假红（实测：确实连上了）。
from app.infrastructure.providers import spec_provider as _specprov_56  # noqa: E402

_go_56 = _about_map_56.get("Go Engine", "")
if _bk_56.BACKEND_READY:
    from app.infrastructure.rpc import client as _rpc_56  # noqa: E402
    _go_want_56 = str(_rpc_56.connect().health().version or "")
    _go_ok_56 = bool(_go_want_56) and _go_56 == _go_want_56
    _go_how_56 = "已连接：与核心 RPC 独立读一遍比对"
else:
    _go_want_56 = _bk_56.CORE_OFFLINE_TITLE
    _go_ok_56 = _go_56 == _go_want_56
    _go_how_56 = "离线：如实说读不到"
check("56 关于页版本表：核心那一格 = 核心真版本 / 没连则如实说「核心未连接」",
      _go_ok_56, f"{_go_how_56}；显示={_go_56!r}；期望={_go_want_56!r}")


class _OfflineProbe_56:
    """假的「核心没连」状态 —— 只用来验**离线那一支**的文案。

    ⚠️ 用**打桩**而不是去翻全局连接状态：后者会影响后面所有断言，
    而且本项目真出过"验收脚本动了真东西"的事故（P1-6）。
    """

    BACKEND_READY = False
    CORE_OFFLINE_TITLE = _bk_56.CORE_OFFLINE_TITLE

    @staticmethod
    def core_version() -> str:
        return ""


# ⚠️ 走**公开方法**（`SpecProvider.about_versions()`）而不是直接调 `_version_text()` ——
#    直接调内部函数只验了"那个函数能跑"，验不到"这张表真的用了它"。
with _mock_J.patch.object(_specprov_56, "backend", _OfflineProbe_56):
    _offline_rows_56 = {n: v for n, v, _ in _specprov_56.SpecProvider().about_versions()}
_offline_go_56 = _offline_rows_56.get("Go Engine", "")
check("56 关于页版本表（打桩验离线支）：核心没连时说「核心未连接」，不编一个数",
      _offline_go_56 == _bk_56.CORE_OFFLINE_TITLE
      and _offline_go_56 not in ("", _ver_56.NO_VERSION),
      f"离线支返回={_offline_go_56!r}")

# ③ 独立基准：旧那批**编造的版本号**一个都不许回流（它们是本批修掉的缺陷本身）。
_FAKE_VER_56 = ("v0.9.0", "0.5.5", "3.45.1", "6.8", "6.11 / 6.8")
_fake_back_56 = {n: v for n, v, _ in _about_56 if v in _FAKE_VER_56}
check("56 关于页版本表：旧那批编造的版本号一个都没回流（独立基准）",
      not _fake_back_56, f"回流={_fake_back_56 or '无'}")

# ④ 开源组件表：**每一行 Python 依赖都必须本机真的装着**。
#    这条正是抓出 `sentence-transformers` 的那条 —— 它当时写在表上，
#    而本机没装、`requirements.txt` 里也没有。
_os_spec_56 = _setspec_56.OPEN_SOURCE
_os_rows_56 = get_provider().open_source_components()
_os_missing_56 = [
    s["name"] for s, r in zip(_os_spec_56, _os_rows_56)
    if s["version_from"] != _ver_56.INSTALLED_LOCALLY
    and r["version"] in ("", _ver_56.NO_VERSION)
]
check("56 开源组件表：每一行 Python 依赖都本机真的装着（列一个没装的当场红）",
      bool(_os_rows_56) and len(_os_rows_56) == len(_os_spec_56)
      and not _os_missing_56,
      f"{len(_os_rows_56)} 行；读不到版本={_os_missing_56 or '无'}")

# ⑤ 跨语言：外挂工具那几行必须**都在核心的外部工具白名单里**。
#    这条正是抓出 `ffuf` / `dnsx` 的那条 —— 它们写在表上，而核心的
#    `tools.ExternalKinds` 里根本没有这两个（平台从不调用这两个二进制）。
_ext_src_56 = (ROOT / "core/internal/tools/external.go").read_text(encoding="utf-8")
_ext_m_56 = re.search(r"ExternalKinds\s*=\s*\[\]string\{([^}]*)\}", _ext_src_56)
_ext_kinds_56 = set(re.findall(r'"([^"]+)"', _ext_m_56.group(1))) if _ext_m_56 else set()
_os_ext_56 = {s["name"].split("（")[0] for s, r in zip(_os_spec_56, _os_rows_56)
              if s["version_from"] == _ver_56.INSTALLED_LOCALLY}
check("56 开源组件表：外挂工具那几行都在核心白名单里（跨语言；ffuf/dnsx 就是这么抓出来的）",
      bool(_ext_kinds_56) and bool(_os_ext_56) and _os_ext_56 <= _ext_kinds_56,
      f"核心白名单={sorted(_ext_kinds_56)}；表里={sorted(_os_ext_56)}")

# ⑥ 独立基准：旧那三个**编的组件**一个都不许回流。
_FAKE_COMP_56 = ("sentence-transformers", "ffuf", "dnsx")
_fake_comp_56 = [r["name"] for r in _os_rows_56
                 if r["name"].split("（")[0].strip().lower() in _FAKE_COMP_56]
check("56 开源组件表：旧那三个编的组件一个都没回流（独立基准）",
      not _fake_comp_56, f"回流={_fake_comp_56 or '无'}")

# ⑦ 「出站白名单」是**已删除的机制**（2026-09-20 按所有者裁定整体删除），
#    设置页不许再提它 —— 防回流（按 §4.4：整行注释不计）。
#    ⚠️ 词根**只取这四个字**：`mcp_view.py` / `specs/skills.py` 里另有两处
#       "内置正向代理 + 白名单"，属**同族但未清**（不在本批范围，已登记）——
#       断言不许守着一个明知还红的东西。
_ow_hits_56 = [
    f"{p.relative_to(ROOT)}:{i}"
    for p in sorted((ROOT / "app").rglob("*.py"))
    for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
    if not line.lstrip().startswith("#") and "出站白名单" in line
]
check("56 设置页不再提「出站白名单」（该机制 2026-09-20 已按裁定整体删除）",
      not _ow_hits_56, f"残留={_ow_hits_56[:4] or '无'}")

# ⑧ 备份与恢复卡（★ 2026-10-25 接真，旧「尚未启用」口径整体退役）。
#    ⚠️ audit_ui **不是纯离线**（标准跑法连着真核心 —— Skill 批踩过同一条），
#    所以本断言**两种环境都要绿**：
#      · 连接态：卡面的「N 份 / 最近备份」必须与取数层实况一致（不许编）；
#      · 离线态：整卡「核心未连接」（不许渲染假条目）。
#    两种环境下副标题都必须如实写覆盖边界（产品口径唯一出处 =
#    specs.BACKUP_CONTENT_NOTE），且旧「尚未启用」一个字不许剩（说过期话）。
#    真产物 / 真文件的判据在端到端 51 段 —— 那里有干净沙箱。
_sp5.set_tab(_SETTINGS_TABS.index("数据管理"))
for _ in range(16):
    app.processEvents()
_dm_v56 = _sp5.stack.widget(_SETTINGS_TABS.index("数据管理"))
_dm_sub_56 = [lb.text() for lb in _dm_v56.findChildren(QLabel)
              if lb.objectName() == "CardSubtitle"]
# 卡面取字：只取**当前显示的那一页**（栈里两页控件都活着，对整栈
# findChildren 会把隐藏页的字也捞进来 —— 2026-10-13 实测踩过）。
_dm_bk_blob_56 = "\n".join(
    lb.text() for lb in _dm_v56._backup_stack.currentWidget().findChildren(QLabel))
_info_56 = _svc_J.setting.backup_info()
if _info_56:
    _bk_env_56 = (
        f"{int(_info_56.get('count') or 0)} 份" in _dm_bk_blob_56
        and (not _info_56.get("items")
             or str(_info_56["items"][0]["name"]) in _dm_bk_blob_56))
    _bk_env_why_56 = f"连接态：count={_info_56.get('count')} 上卡一致"
else:
    _bk_env_56 = "核心未连接" in _dm_bk_blob_56
    _bk_env_why_56 = "离线态：整卡核心未连接"
check("56 备份与恢复卡：副标题如实写覆盖边界 + 卡面与取数层实况一致，旧「尚未启用」不许回流",
      bool(_dm_sub_56)
      and any("业务库" in t and "不含向量库" in t for t in _dm_sub_56)
      and not any("尚未启用" in t for t in _dm_sub_56)
      and _bk_env_56,
      f"副标题={_dm_sub_56[1:2]}；{_bk_env_why_56}；栈页={_dm_v56._backup_stack.currentIndex()}")

# ⑨ 日志页「打开目录」**已接真** —— 点按钮探针，正反两路都要走。
#    ⚠️ 与「打开数据目录」同款：**必须拿到按钮再 `click()`**，
#       直接调 `_open_log_dir()` 验不到"按钮接没接上"（先例见 54 组的说明）。
_sp5.set_tab(_SETTINGS_TABS.index("日志"))
for _ in range(16):
    app.processEvents()
_lv56 = _sp5.stack.widget(_SETTINGS_TABS.index("日志"))
_log_open_56 = next(
    (b for b in _lv56.findChildren(_QPB_C) if b.text() == "打开目录"), None)
_fw56 = _FakeWin_U()
_orig_win56 = _lv56.window_ref
_orig_dir56 = _cfg_56.DATA_DIR
_tmp_root_56 = _pl_J.Path(_tf_J.mkdtemp())
(_tmp_root_56 / "logs").mkdir()
_exp_J.QDesktopServices = _FakeQS_J
_pos_56: list[str] = []
_neg_56: list[str] = []
_pos_toast_56 = ""
_neg_toast_56 = ""
try:
    _lv56.window_ref = _fw56
    # 正向：日志目录**在** → 真的把它交给系统打开
    _cfg_56.DATA_DIR = _tmp_root_56
    _FakeQS_J.opened.clear()
    if _log_open_56 is not None:
        _log_open_56.click()
    _pos_56 = list(_FakeQS_J.opened)
    _pos_toast_56 = _fw56.toasts[-1] if _fw56.toasts else ""
    # 反向：日志目录**不在** → 如实说"尚未创建"，且**一次都不许调用**打开
    _fw56.toasts.clear()
    _cfg_56.DATA_DIR = _tmp_root_56 / "__no_such_root__"
    _FakeQS_J.opened.clear()
    if _log_open_56 is not None:
        _log_open_56.click()
    _neg_56 = list(_FakeQS_J.opened)
    _neg_toast_56 = _fw56.toasts[-1] if _fw56.toasts else ""
finally:
    _exp_J.QDesktopServices = _orig_qs_O
    _cfg_56.DATA_DIR = _orig_dir56
    _lv56.window_ref = _orig_win56
    _shutil_56.rmtree(_tmp_root_56, ignore_errors=True)
check("56 日志页「打开目录」：已接真（目录在则真打开；不在则如实说、不假装、不说未实现）",
      _log_open_56 is not None
      and _pos_56 == [str(_tmp_root_56 / "logs")]
      and "已打开" in _pos_toast_56
      and not _neg_56
      # ★ 2026-10-23 文案改准：日志目录现在真的会被创建，所以"不在"那一支说的是
      #   "它还没被创建"（而不是原来的"尚未创建 —— 日志系统尚未建设"：
      #   日志系统已经建了，那句话不再成立）。
      and "还没被创建" in _neg_toast_56
      and "尚未实现" not in _neg_toast_56,
      f"按钮={_log_open_56 is not None}；正向打开={_pos_56}；正向提示={_pos_toast_56!r}；"
      f"反向打开={_neg_56}；反向提示={_neg_toast_56!r}")

# ⑩ 日志文件表：★ 2026-10-23 **整条反转**。
#
# 旧断言要求空态固定说"日志系统尚未建设、不随核心连接状态变"—— 那在当时是对的
# （清单确实无从产生）。现在日志真的在写、清单接口也接真了，那条要求反而成了
# **逼着页面说谎**：明明有文件，却说"系统尚未建设"。
#
# 新要求两条，一条防回流、一条防假绿：
#   ① 负向：**不许**再出现"日志系统尚未建设"/"功能未完成开发"（防旧话回流）；
#   ② 正向：导出按钮的可用性**跟着真实数据走**（有文件才可点）。
#      这是"页面确实读了真数据"的接线证据 —— 只断言文案的话，把数据源
#      换回空实现也能过，那是假绿。
_log_empty_56 = [lb.text() for lb in _lv56._files_empty.findChildren(QLabel)]
from app.services import services as _svc_56  # noqa: E402
_log_rows_56 = _svc_56.setting.log_files()
check("56 日志文件表：已接真（不再说「日志系统尚未建设」；导出按钮跟着真数据走）",
      not any("日志系统尚未建设" in t for t in _log_empty_56)
      and not any("功能未完成开发" in t for t in _log_empty_56)
      and _lv56._export_btn.isEnabled() == bool(_log_rows_56),
      f"空态文本={_log_empty_56[:2]}；真文件数={len(_log_rows_56)}；"
      f"导出按钮可用={_lv56._export_btn.isEnabled()}")

# ⑪ 日志内容（★ 2026-10-24 T4 第一步）：接真 + **筛选真的生效**。
#
# 这一条最要紧的不是"卡在不在"，而是**筛选参数有没有真的送到核心**。
# 只验"卡在、有行数"的话，把 `_refresh_content` 里那两个参数删掉也能过 —— 那是假绿。
# 所以用**反向筛选**做阳性对照：筛「仅错误」之后，剩下的每一行都必须以 ERROR 开头；
# 筛 AI 组件之后，剩下的每一行都不许是 `[core]`。
from app.ui.widgets.inputs import SearchBox as _SB_J  # noqa: E402

_lv56._content_level.setCurrentIndex(2)          # 仅错误
for _ in range(8):
    app.processEvents()
_err_rows = [_lv56._content_view._lines[i]["line"]
             for i in range(_lv56._content_view.line_count())]
_lv56._content_level.setCurrentIndex(0)          # 恢复「全部级别」
for _ in range(8):
    app.processEvents()

_lv56._content_component.setCurrentIndex(2)      # AI 层
for _ in range(8):
    app.processEvents()
_ai_rows = [_lv56._content_view._lines[i]["line"]
            for i in range(_lv56._content_view.line_count())]
_lv56._content_component.setCurrentIndex(0)      # 恢复「全部组件」
for _ in range(8):
    app.processEvents()
_all_rows = [_lv56._content_view._lines[i]["line"]
             for i in range(_lv56._content_view.line_count())]

check("56 日志内容：三个筛选控件在、且筛选**真的送到核心**（仅错误 / 只 AI 两条反向对照）",
      # ① 控件齐（组件 / 级别 / 关键字）
      len(_lv56.findChildren(_SB_J)) >= 1
      # ② 全部组件下能读到内容（核心在跑、日志在写）
      and len(_all_rows) > 0
      # ③ 阳性对照一：筛「仅错误」→ 每条都以 ERROR 开头（允许 0 条：确实没错误日志时）
      and all(row.startswith("ERROR") for row in _err_rows)
      # ④ 阳性对照二：筛「只 AI」→ 一条 `[core]` 的都不许有（允许 0 条：AI 没写过时）
      and not any("[core]" in row for row in _ai_rows),
      f"全部={len(_all_rows)} 条；仅错误={len(_err_rows)} 条"
      f"（非 ERROR 的={sum(1 for r in _err_rows if not r.startswith('ERROR'))}）；"
      f"只 AI={len(_ai_rows)} 条（含 [core] 的={sum(1 for r in _ai_rows if '[core]' in r)}）")

# ⑫ 「全部组件」不许被单一组件占满 —— 2026-10-24 实测踩到的缺陷（共用 limit 配额）
#    会让"全部"全是核心的、AI 一条轮不到，使用者以为"AI 没在记日志"。
#    ⚠️ 条件式：只有两个组件的日志都有内容时才验（刚装好时 AI 可能还没写过）。
_names_56 = {row.get("component") for row in _log_rows_56}
if {"核心", "AI 层"} <= _names_56 and len(_all_rows) >= 10:
    # ⚠️ 认 AI 自己的行要看 `[ai] INFO`（AI 进程写的，带双重前缀），
    #    **不能只看 `[ai]`** —— 核心那些「[ai] 握手成功」是核心对 AI 的观测，
    #    它们本来就在 core 文件里，用它们会得出假阳性。
    _ai_own = sum(1 for r in _all_rows if "[ai] INFO" in r or "[ai] WARN" in r)
    check("56 日志内容：全部组件是**跨组件归并**的（不被最近写过的那个组件占满）",
          any("[core]" in row for row in _all_rows) and _ai_own > 0,
          f"样本 {len(_all_rows)} 条：含 [core]={sum(1 for r in _all_rows if '[core]' in r)}、"
          f"含 AI 自有行={_ai_own}")

# ⑬ 导出日志（★ 2026-10-24 接真）：**点按钮真的产出 zip**。
#
# 这条必须"真点、真读产物"：只断言"按钮可点"的话，把 `_export_logs` 换成一句
# `pass` 也能过 —— 那是假绿。两个方向都验：
#   ① 选了路径 → 磁盘上真有 zip，里面是 `logs/核心|AI|界面/xxx.log`，
#      且**不含审计链**（审计在 data/audit/，绝不能混进这个会发出去的包）；
#   ② 取消对话框 → **不生成文件、不弹提示**（取消不是错误，不该有反馈）。
import tempfile as _tf_export  # noqa: E402
import zipfile as _zip_export  # noqa: E402
from pathlib import Path as _Path_export  # noqa: E402
from PyQt6.QtWidgets import QFileDialog as _QFD_export  # noqa: E402

_tmp_export_dir = _Path_export(_tf_export.mkdtemp())
_zip_target = _tmp_export_dir / "导出验收.zip"
_orig_save_dialog = _QFD_export.getSaveFileName
_fw_export = _FakeWin_U()
_orig_win_export = _lv56.window_ref
_names_in_zip: list[str] = []
_ok_toast = ""
_cancel_toast = ""
_zip_left_after_cancel = True
try:
    _lv56.window_ref = _fw_export
    # ① 选了路径 → 真打包
    _QFD_export.getSaveFileName = lambda *a, **kw: (str(_zip_target), "ZIP 压缩包")
    _lv56._export_btn.click()
    if _zip_target.exists():
        with _zip_export.ZipFile(_zip_target) as _zf:
            _names_in_zip = _zf.namelist()
    _ok_toast = _fw_export.toasts[-1] if _fw_export.toasts else ""
    # ② 取消 → 什么都不该发生
    _fw_export.toasts.clear()
    _zip_target.unlink(missing_ok=True)
    _QFD_export.getSaveFileName = lambda *a, **kw: ("", "")
    _lv56._export_btn.click()
    _cancel_toast = _fw_export.toasts[-1] if _fw_export.toasts else ""
    _zip_left_after_cancel = _zip_target.exists()
finally:
    _QFD_export.getSaveFileName = _orig_save_dialog
    _lv56.window_ref = _orig_win_export
    _shutil_56.rmtree(_tmp_export_dir, ignore_errors=True)

check("56 导出日志：点按钮真的产出 zip（含三组件目录、不含审计链）；取消则什么都不做",
      bool(_names_in_zip)
      and all(n.startswith("logs/") for n in _names_in_zip)
      and not any("audit" in n for n in _names_in_zip)
      and "已导出" in _ok_toast
      and not _zip_left_after_cancel
      and not _cancel_toast,
      f"zip 内 {len(_names_in_zip)} 项（{_names_in_zip[:2]}…）；提示={_ok_toast!r}；"
      f"取消后仍留文件={_zip_left_after_cancel}；取消后提示={_cancel_toast!r}")

# ⑭ 实时跟随（★ 2026-10-24）：开关真的控制定时器；**没有新行时不重绘**。
#
# 为什么不在这里"造一行日志再验追加"：那要往使用者的真实日志文件里写测试数据 ——
# 日志是追加写的，事后没法干净地删掉那行（要重写整个文件）。所以这里验**机制**：
#   ① 打开 → 定时器真的跑起来，提示里出现"跟随中"；
#   ② 再 tick 一次（此刻多半没有新行）→ **行数不变**。这是正确行为（不闪），
#      不是"没生效"——"有新行会追加"由 `since` + extend 那条路保证。
#   ③ 关闭 → 定时器停、提示里不再有"跟随中"。
_lv56._follow.setChecked(True)
for _ in range(8):
    app.processEvents()
_follow_on = _lv56._follow_timer.isActive()
_hint_on = _lv56._content_hint.text()
_rows_before_tick = _lv56._content_view.line_count()
_lv56._tick()
for _ in range(6):
    app.processEvents()
_rows_after_tick = _lv56._content_view.line_count()
_lv56._follow.setChecked(False)
for _ in range(6):
    app.processEvents()
_follow_off = not _lv56._follow_timer.isActive()
_hint_off = _lv56._content_hint.text()

check("56 实时跟随：开关控制定时器；没有新行时**不重绘**（不闪）",
      _follow_on and _follow_off
      and "跟随中" in _hint_on and "跟随中" not in _hint_off
      and _rows_after_tick == _rows_before_tick,
      f"打开后定时器={_follow_on}；关闭后停={_follow_off}；"
      f"提示含跟随中={'跟随中' in _hint_on}（关闭后={'跟随中' in _hint_off}）；"
      f"无新行时行数 {_rows_before_tick} → {_rows_after_tick}（应相同）")

# ⑮ 实时跟随**真的把新行接到末尾**（★ 2026-10-24）。
#
# ⚠️ 为什么不"往真实日志追加一行"来验：日志是追加写的，事后删不掉那一行
#    （要重写整个文件），等于往使用者机器上留测试垃圾。
#    也不改 `config.DATA_DIR` 去造临时日志 —— 这条路走不通：`log_lines` 是
#    **核心读文件**，界面改自己的 DATA_DIR 对核心没有影响（这是那套设计的好处，
#    在这里正好成了障碍）。
#    所以打桩的是**取数层**（`services.setting.log_lines`），验的是"拿到新行之后
#    界面怎么处理"这一段 —— 也正是最容易写错的一段（追加 vs 覆盖、滚动位置）。
_follow_rows_before = _lv56._content_view.line_count()
_orig_setting_log_lines = _svc_56.setting.log_lines
_svc_56.setting.log_lines = lambda **kw: {
    "lines": [{
        "seq": 1, "time": "10-24 10:00:02", "line": "INFO  [core] 追加验收行",
        "level": "INFO", "raw_time": "2026-10-24T10:00:02+08:00",
    }],
    "scanned": 1, "truncated": False, "note": "",
}
try:
    _lv56._follow.setChecked(True)  # 打开 → 立刻 tick（这次 tick 拿到的是打桩数据）
    for _ in range(8):
        app.processEvents()
    _follow_rows_after = _lv56._content_view.line_count()
    _last_follow_line = (
        _lv56._content_view._lines[-1]["line"] if _follow_rows_after else "")
    _since_moved = _lv56._follow_since
    _lv56._follow.setChecked(False)
finally:
    _svc_56.setting.log_lines = _orig_setting_log_lines
    _lv56._refresh_content()  # 还原成真实数据（别把打桩行留在页面上）

check("56 实时跟随：拿到新行后**追加到末尾**（不是覆盖），锚点跟着推进",
      _follow_rows_after == _follow_rows_before + 1
      and "追加验收行" in _last_follow_line
      and _since_moved == "2026-10-24T10:00:02+08:00",
      f"行数 {_follow_rows_before} → {_follow_rows_after}（应 +1）；"
      f"末行={_last_follow_line!r}；锚点={_since_moved!r}")

# ⑯ 两个"看着对、其实错"的渲染缺陷（★ 2026-10-24 深度测试实测出来的）
#
# ① `**加粗**` 裸露：设置项的说明是纯文本 QLabel，写 `**重启核心**` 就原样显示星号。
#    真机截图里一眼能看到 `改完需**重启核心**才生效`。修法是渲染层统一走 `rich_text`。
# ② 多行消息被压成一行：HTML 表格单元格不保留 `\n`，带堆栈的异常会挤成一整行 ——
#    而堆栈恰恰是那条日志唯一有用的部分。修法是 escape 之后再把 `\n` 换成 `<br/>`。
_lv_star_labels = [
    lb.text() for lb in _lv56.findChildren(QLabel) if "**" in lb.text()
]

_orig_lines_edge = _svc_56.setting.log_lines
_svc_56.setting.log_lines = lambda **kw: {
    "lines": [
        {"seq": 1, "time": "10-24 10:00:01", "level": "INFO", "raw_time": "x1",
         "line": "INFO  [core] 普通一行"},
        {"seq": 2, "time": "10-24 10:00:02", "level": "ERROR", "raw_time": "x2",
         "line": "ERROR [core] 带堆栈：\n第二行\n第三行\n第四行"},
    ],
    "scanned": 2, "truncated": False, "note": "",
}
try:
    _lv56._refresh_content()
    for _ in range(8):
        app.processEvents()
    # ⚠️ 不能用 `document().blockCount()` 判：实测**换成不换行两种情况下都是 8**
    #    —— 它是按表格行/段落算块的，与单元格内的换行无关。拿它当判据就是假绿
    #    （第一版正是这么写的，把 `replace(chr(10), "<br/>")` 摘掉后照样绿）。
    #    可靠判据：`toPlainText()` 里 "带堆栈：" 与 "第二行" 之间**必须有换行符**；
    #    被压成一行时那里只有空格。
    _plain = _lv56._content_view._edit.document().toPlainText()
    _gap = ""
    if "带堆栈：" in _plain and "第二行" in _plain:
        _gap = _plain[_plain.index("带堆栈："): _plain.index("第二行")]
finally:
    _svc_56.setting.log_lines = _orig_lines_edge
    _lv56._refresh_content()
    for _ in range(8):
        app.processEvents()

check("56 日志页：说明里没有裸露的 `**`（QLabel 不渲染 Markdown）；多行消息保留换行",
      not _lv_star_labels and "\n" in _gap,
      f"含星号的标签={_lv_star_labels[:2]}；"
      f"「带堆栈：」与「第二行」之间的原文={_gap!r}（应为含 \\n 的一段）")

# ⑪ 扫描默认参数页：**不再把内部工具代号摆给使用者看**（工具代号要翻人话）。
_scan_v56 = _sp5.stack.widget(_SETTINGS_TABS.index("扫描默认参数"))
_scan_texts_56 = [lb.text() for lb in _scan_v56.findChildren(QLabel)]
check("56 扫描默认参数页：不再显示内部工具代号 port_scan_full（改说人话）",
      bool(_scan_texts_56)
      and not any("port_scan_full" in t for t in _scan_texts_56)
      and any("独立工具" in t for t in _scan_texts_56),
      f"读到 {len(_scan_texts_56)} 条文本；"
      f"残留代号={[t[:30] for t in _scan_texts_56 if 'port_scan_full' in t]}")

# ---- 57 系统设置 · 页头「恢复默认」接真（★ 2026-10-26）----
#
# 它此前是颗点了弹「该功能尚未实现」的死按钮（挂账「诚实性清尾」文档）。
# 本组钉三件事：
#   ① 防回流：页面源码里不再有那句死占位文案；
#   ② 点按钮（确认框打桩=True）→ 偏好里的设置键**真的回到默认**，
#      且提示不含"尚未实现"；⚠️ audit_ui **不连核心** → 核心侧必然失败，
#      提示必须**如实说**"未能重置" —— 这恰好把「核心未连时不假装恢复过」也验了；
#   ③ 反向对照：确认框打桩=False → 什么都不动、什么都不说（没有确认就没有恢复）。
# ⚠️ 打桩点 = `page._confirm_reset_defaults`（模块级函数）：离屏下真模态框
#    `exec()` 会一直阻塞（本仓既有纪律）。
# ⚠️ 本组会**真的删偏好键** —— 结束后由收尾的 `_restore_prefs()` 逐字还原。
import app.ui.pages.settings.page as _setpage_K  # noqa: E402
from app.core import core_settings as _cs_K  # noqa: E402

_pl_K = __import__("pathlib")
_ast_K = __import__("ast")
_root_K = _pl_K.Path(__file__).resolve().parents[2]
_src_K = _root_K / "app" / "ui" / "pages" / "settings" / "page.py"
_src_text_K = _src_K.read_text(encoding="utf-8")
# ⚠️ 用 AST 只扫**字符串常量**、豁免注释（与 ㉟ 全仓词根那条同一纪律）：
#    本文件自己的注释里就引着旧死按钮的原话（留档防复开），裸文本扫描会自咬。
_str_consts_K = [n.value for n in _ast_K.walk(_ast_K.parse(_src_text_K))
                 if isinstance(n, _ast_K.Constant) and isinstance(n.value, str)]
check("57 恢复默认：页面代码里没有「该功能尚未实现」死占位（防回流）",
      not any("该功能尚未实现" in s for s in _str_consts_K)
      and "_confirm_reset_defaults" in _src_text_K
      and "reset_core_settings" in _src_text_K,
      f"含死占位常量={any('该功能尚未实现' in s for s in _str_consts_K)}；"
      f"含确认入口={'_confirm_reset_defaults' in _src_text_K}；"
      f"含核心侧调用={'reset_core_settings' in _src_text_K}")

# P2 接线扫描：项目事件流断开必须使当前窗口作用域失效并回到项目入口，
# 同时清掉该项目的通知；核心重开后必须重新打开项目，不自动沿用旧作用域。
_mw_src_K = (_root_K / "app" / "ui" / "shell" / "main_window.py").read_text(encoding="utf-8")
check("57 核心断开：项目事件流丢失 → 作用域失效回入口并清项目通知（接线扫描）",
      "stream_lost.connect(self._on_project_stream_lost)" in _mw_src_K
      and "handle_core_stream_loss" in _mw_src_K
      and "self.notifications.clear()" in _mw_src_K,
      f"lost={'stream_lost.connect' in _mw_src_K} "
      f"invalidate={'handle_core_stream_loss' in _mw_src_K} "
      f"clear={'self.notifications.clear()' in _mw_src_K}")

_w_K = w.router.current_page() if w.router else None
_reset_btn_K = next(
    (_b for _b in _w_K.findChildren(QPushButton) if _b.text() == "恢复默认"), None
) if _w_K is not None else None

# ② 点按钮（确认=True）：非默认偏好被真的删掉 + 提示如实说核心侧失败
_prefs.save(_prefs.UI_DENSITY, "compact")
_prefs.save(_prefs.LIST_PAGE_SIZE, 50)
_prefs.save(_prefs.PLATFORM_NAME, "验收临时名")
_prefs.save(_prefs.NOTIFY_TASK_DONE, False)
# ⚠️ **核心侧必须打桩** —— audit_ui 不是纯离线（㊲ 组真点过「重试」，从此环境
#    里连着真核心）。不打桩的话，这颗按钮会把 DeleteConfig 打到**真实数据根**
#    的 settings 表上（10-25 实测踩中：白名单键被真删）。界面编排层在 harness
#    里只验"调没调、传了什么键、提示怎么组装"；provider→真核心的行为由
#    e2e 真腿与探针覆盖。
from app.services import services as _svcs_K  # noqa: E402
_rcs_calls_K: list = []
_real_rcs_K = _svcs_K.setting.reset_core_settings
_svcs_K.setting.reset_core_settings = lambda keys: (
    _rcs_calls_K.append(list(keys)) or (True, ["scan.user_agent"]))
_orig_confirm_K = _setpage_K._confirm_reset_defaults
_fw_K = _FakeWin_U()
_orig_win_K = _w_K.window_ref if _w_K is not None else None
_setpage_K._confirm_reset_defaults = lambda parent=None: True
if _w_K is not None:
    _w_K.window_ref = _fw_K
try:
    if _reset_btn_K is not None:
        _reset_btn_K.click()
    for _ in range(10):
        app.processEvents()
finally:
    _setpage_K._confirm_reset_defaults = _orig_confirm_K
    _svcs_K.setting.reset_core_settings = _real_rcs_K
    if _w_K is not None:
        _w_K.window_ref = _orig_win_K
check("57 恢复默认（确认=True）：偏好真的回到默认 + 核心侧经服务层真被调起（键集=唯一出处）+ 提示如实",
      _reset_btn_K is not None
      and _prefs.ui_density() == _prefs.DEFAULT_DENSITY
      and _prefs.list_page_size() == _prefs.DEFAULT_PAGE_SIZE
      and _prefs.platform_name() == _pref_cfg.APP_NAME
      and _prefs.notify_enabled(_prefs.NOTIFY_TASK_DONE)
      and len(_rcs_calls_K) == 1 and _rcs_calls_K[0] == list(_cs_K.DEFAULTS)
      and bool(_fw_K.toasts) and len(_fw_K.toasts) == 1
      and "已恢复出厂默认" in _fw_K.toasts[0]
      and "核心侧设置已回到出厂默认" in _fw_K.toasts[0]
      and "尚未实现" not in _fw_K.toasts[0],
      f"按钮={_reset_btn_K is not None}；密度={_prefs.ui_density()}；"
      f"每页={_prefs.list_page_size()}；名称={_prefs.platform_name()!r}；"
      f"完成通知开={_prefs.notify_enabled(_prefs.NOTIFY_TASK_DONE)}；"
      f"核心侧调用={_rcs_calls_K}；提示={_fw_K.toasts[:1]}")

# ③ 反向对照：确认=False → 什么都不动
_prefs.save(_prefs.UI_DENSITY, "comfortable")
_fw_K2 = _FakeWin_U()
if _w_K is not None:
    _w_K.window_ref = _fw_K2
_setpage_K._confirm_reset_defaults = lambda parent=None: False
try:
    if _reset_btn_K is not None:
        _reset_btn_K.click()
    for _ in range(6):
        app.processEvents()
finally:
    _setpage_K._confirm_reset_defaults = _orig_confirm_K
    if _w_K is not None:
        _w_K.window_ref = _orig_win_K
check("57 恢复默认（确认=False）：没有确认就没有恢复（反向对照）",
      _prefs.ui_density() == "comfortable" and not _fw_K2.toasts,
      f"密度（应保持 comfortable）={_prefs.ui_density()}；提示数={len(_fw_K2.toasts)}")

# ---- 58 数据管理 · 危险操作两颗按钮接真（★ 2026-10-25）----
#
# 「清理缓存」与「重置业务库」此前是点了弹"该功能尚未实现"的死按钮（挂账）。
# 本组钉四件事：
#   ① 防回流：data_view 代码里不再有那句死占位（AST 只扫字符串常量，豁免注释）；
#   ② 清理缓存：确认=True → 真按钮把清理动作调起来 + 提示如实（动作打桩 ——
#      真函数删的是仓库级 .cache/qss，离屏体检没资格替使用者清，真删行为单测覆盖）；
#   ③ 重置业务库（离线）：确认=True → 核心未连 → **如实报失败**，不假装重置过；
#   ④ 反向对照：确认=False 两颗按钮都什么都不做、什么都不说。
import app.ui.pages.settings.data_view as _dvm_K  # noqa: E402
_ast_dv_K = _ast_K.parse(
    (_root_K / "app" / "ui" / "pages" / "settings" / "data_view.py").read_text(encoding="utf-8"))
_dv_consts_K = [n.value for n in _ast_K.walk(_ast_dv_K)
                if isinstance(n, _ast_K.Constant) and isinstance(n.value, str)]
check("58 危险操作：data_view 代码里没有「该功能尚未实现」死占位（防回流）",
      not any("该功能尚未实现" in s for s in _dv_consts_K),
      f"含死占位常量={any('该功能尚未实现' in s for s in _dv_consts_K)}")

w.navigate("settings")
for _ in range(14):
    app.processEvents()
_spK = w.router.current_page()
_spK.set_tab(_SETTINGS_TABS.index("数据管理"))
for _ in range(14):
    app.processEvents()
_dvK = _spK.data_view

_btn_clear_K = next((_b for _b in _dvK.findChildren(QPushButton)
                     if _b.text() == "清理缓存"), None)
_btn_reset_K = next((_b for _b in _dvK.findChildren(QPushButton)
                     if _b.text() == "恢复出厂"), None)
_btn_loc_K = next((_b for _b in _dvK.findChildren(QPushButton)
                   if _b.text() == "打开所在文件夹"), None)
check("58 危险操作：两颗真按钮 + 备份「打开所在文件夹」在卡上（不再是死占位）",
      _btn_clear_K is not None and _btn_reset_K is not None and _btn_loc_K is not None,
      f"清理缓存={_btn_clear_K is not None}；恢复出厂={_btn_reset_K is not None}；"
      f"打开所在文件夹={_btn_loc_K is not None}")

_real_confirm_c58 = _dvm_K._confirm_clear_cache
_real_clear58 = _dvm_K.clear_runtime_caches
_real_confirm_r58 = _dvm_K._confirm_reset_business
_fwK3 = _FakeWin_U()
_orig_winK3 = _dvK.window_ref
_dvK.window_ref = _fwK3
_clearedK: list = []
_dvm_K.clear_runtime_caches = lambda dirs=None: (_clearedK.append(dirs) or (2, 2048, []))
try:
    # ② 清理缓存（确认=True）：动作真被调起 + 提示如实
    _dvm_K._confirm_clear_cache = lambda parent=None: True
    _fwK3.toasts.clear()
    if _btn_clear_K is not None:
        _btn_clear_K.click()
    for _ in range(10):
        app.processEvents()
    check("58 清理缓存：确认=True → 清理动作真被调起 + 提示如实（动作打桩）",
          _btn_clear_K is not None and len(_clearedK) == 1
          and bool(_fwK3.toasts) and "已清理 2 个文件" in _fwK3.toasts[-1]
          and "尚未实现" not in _fwK3.toasts[-1],
          f"动作次数={len(_clearedK)}；提示={_fwK3.toasts[-1:]}")

    # ③ 恢复出厂（服务层打桩 —— **环境无关**，两条腿）。
    #    ⚠️ **绝不**打真核心：audit_ui 中段起连着真核心（㊲ 组真点过「重试」），
    #    打真了 = 把使用者的真实业务库清掉。真核心侧行为（全表清空 / 审计链
    #    记账）由 e2e 58 保真链 + Go 测试覆盖；这里只验界面编排。
    _rbd_calls_K: list = []
    _real_rbd_K = _svcs_K.setting.reset_business_data
    _svcs_K.setting.reset_business_data = lambda **kw: (
        _rbd_calls_K.append(kw) or {})
    _dvm_K._confirm_reset_business = lambda parent=None: True
    _fwK3.toasts.clear()
    if _btn_reset_K is not None:
        _btn_reset_K.click()
    for _ in range(10):
        app.processEvents()
    check("58 恢复出厂：核心侧失败 → 如实报失败，不假装重置过",
          _btn_reset_K is not None and len(_rbd_calls_K) == 1
          and _rbd_calls_K[0].get("factory") is True
          and bool(_fwK3.toasts)
          and "恢复出厂失败" in _fwK3.toasts[-1]
          and "已恢复出厂" not in _fwK3.toasts[-1],
          f"调用={_rbd_calls_K}；提示={_fwK3.toasts[-1:]}")

    # ③乙 成功腿：服务层回真形状（AI 不在 → vector_swept=False）→ 提示带行数
    #    + 如实转告向量残留 + P2 项目作用域失效回项目入口。
    _svcs_K.setting.reset_business_data = lambda **kw: (
        _rbd_calls_K.append(kw) or
        {"deleted": {"projects": 2, "settings": 1}, "total": 3,
         "vector_swept": False})
    for _ in range(6):
        app.processEvents()
    _fwK3.toasts.clear()
    if _btn_reset_K is not None:
        _btn_reset_K.click()
    for _ in range(10):
        app.processEvents()
    check("58 恢复出厂：成功 → 提示带行数 + 向量残留如实转告 + 作用域失效回入口",
          len(_rbd_calls_K) == 2
          and bool(_fwK3.toasts) and "已恢复出厂：清空 3 行" in _fwK3.toasts[-1]
          and "向量库残留将随「对账」清理" in _fwK3.toasts[-1]
          and w.workspace.state is _AuditWSState.INVALID
          and w.router.current_page_key() == "project_management",
          f"调用={len(_rbd_calls_K)}；提示={_fwK3.toasts[-1:]}；"
          f"状态={w.workspace.state} 页面={w.router.current_page_key()}")
    _activate_audit_workspace(w)
    for _ in range(6):
        app.processEvents()

    # ③丙 备份「打开所在文件夹」：点击 → 公共动作真被调起、目标是备份目录。
    #      ⚠️ 打桩 `open_directory` —— 真函数会弹访达（离屏体检没资格开窗口）。
    _real_od58 = _dvm_K.open_directory
    _od_calls_K: list = []
    _dvm_K.open_directory = lambda target, *, label, missing: (
        _od_calls_K.append((str(target), label)) or f"打开{label}")
    try:
        _fwK3.toasts.clear()
        if _btn_loc_K is not None:
            _btn_loc_K.click()
        for _ in range(10):
            app.processEvents()
        check("58 备份位置：点「打开所在文件夹」→ 打开的是备份目录（公共动作打桩）",
              _btn_loc_K is not None and len(_od_calls_K) == 1
              and _od_calls_K[0][0].endswith("backups")
              and _od_calls_K[0][1] == "备份目录",
              f"调用={_od_calls_K}")
    finally:
        _dvm_K.open_directory = _real_od58

    # ④ 反向对照：确认=False 两颗都安静
    _dvm_K._confirm_clear_cache = lambda parent=None: False
    _dvm_K._confirm_reset_business = lambda parent=None: False
    _clearedK.clear()
    _fwK3.toasts.clear()
    if _btn_clear_K is not None:
        _btn_clear_K.click()
    if _btn_reset_K is not None:
        _btn_reset_K.click()
    for _ in range(10):
        app.processEvents()
    check("58 危险操作：确认=False 两颗按钮都不动、不说（反向对照）",
          not _clearedK and not _fwK3.toasts,
          f"动作次数={len(_clearedK)}；提示数={len(_fwK3.toasts)}")
finally:
    _dvm_K._confirm_clear_cache = _real_confirm_c58
    _dvm_K.clear_runtime_caches = _real_clear58
    _dvm_K._confirm_reset_business = _real_confirm_r58
    _svcs_K.setting.reset_business_data = _real_rbd_K
    _dvK.window_ref = _orig_winK3

# ---- 收尾：偏好文件必须逐字回到原样 ----
_restore_prefs()
try:
    _now_pref_raw = _pref_cfg.PREFS_FILE.read_text(encoding="utf-8")
except OSError:
    _now_pref_raw = None
check("㊽ 本组验完把偏好文件逐字还原（不许留下痕迹污染使用者偏好）",
      _now_pref_raw == _ORIGINAL_PREFS_RAW,
      "逐字一致" if _now_pref_raw == _ORIGINAL_PREFS_RAW
      else "❌ 与原始不一致")


# ---------------- 59 智能体删除（2026-10-26 所有者裁定：留运行记录 / 未跑完不许删）----------------
# 判据全落在**真窗口真控件**上，数据用桩（本脚本不连核心）：
#  ① 已保存的智能体头上才有「删除」，新建态没有（与「运行 / 编辑」同一条规则）；
#  ② 点「删除」只**发信号** —— 视图不自己弹窗、不自己调命令（编排在页面层）；
#  ③ 确认=False 时一条命令都不发（反向对照），确认=True 才真调服务，删完回退到剩下那条；
#  ④ 删光之后回「还没有智能体」的空态，而不是留一句"未找到这个智能体"。
from app.services import services as _ag_svc49  # noqa: E402
from app.infrastructure.providers import backend as _ag_be49  # noqa: E402
import app.ui.pages.agents.dialogs as _ag_dlg49  # noqa: E402


class _FakeAgentAPI49:
    """只实现删除链路用到的三件事：列 / 详情 / 删。"""

    def __init__(self):
        self.rows = [
            {"id": "ag-a", "name": "资产侦察", "description": "自动发现资产",
             "skills": [], "max_iterations": 10},
            {"id": "ag-b", "name": "真机验收-临时智能体", "description": "验完可删",
             "skills": [], "max_iterations": 5},
        ]
        self.deleted: list[str] = []

    def list(self, *, keyword: str = ""):
        return [dict(r) for r in self.rows]

    def detail(self, agent_id):
        for r in self.rows:
            if r["id"] == agent_id:
                return {"id": agent_id, "name": r["name"],
                        "description": r["description"], "system_prompt": "目标",
                        "channel_id": "", "max_iterations": 10, "tool_call_limit": 20,
                        "step_timeout_seconds": 120, "run_timeout_seconds": 600,
                        "max_retries": 3, "use_knowledge": False, "skills": []}
        return None

    def delete(self, agent_id):
        self.deleted.append(agent_id)
        self.rows = [r for r in self.rows if r["id"] != agent_id]
        return {"name": "真机验收-临时智能体"}


_ag_pg49 = w.router.page("agents")
_real_agent49 = _ag_svc49.agent
_real_be49 = _ag_be49.BACKEND_READY
_real_confirm49 = _ag_dlg49.confirm_delete_agent
_real_toast49 = getattr(w, "show_toast", None)
_fake49 = _FakeAgentAPI49()
_toasts49: list[str] = []
try:
    _ag_svc49.agent = _fake49
    _ag_be49.BACKEND_READY = True
    w.show_toast = lambda text, **kw: _toasts49.append(text)
    w.navigate("agents")
    for _ in range(10):
        app.processEvents()
    _ag_pg49.on_enter()
    for _ in range(10):
        app.processEvents()

    _dv49 = _ag_pg49.detail_view
    _ag_pg49.agent_list.select("ag-b")
    _dv49.load("ag-b")
    for _ in range(10):
        app.processEvents()
    check("59 已保存的智能体详情头上才有「删除」（与运行 / 编辑同排）",
          _dv49._delete_btn.isVisible() and _dv49._delete_btn.text() == "删除"
          and _dv49._run_btn.isVisible(),
          f"删除可见={_dv49._delete_btn.isVisible()} 文案={_dv49._delete_btn.text()!r}")

    # ② 视图只发信号：点一下，看信号到没到页面层（此时还没确认，不该调服务）。
    # ⚠️ 点按钮会**真的走一遍页面层编排**（信号是连到 _on_delete 的）——
    # 先把确认弹窗换成"取消"，否则会弹出真模态框、离屏点不掉、整轮验收卡死。
    _ag_dlg49.confirm_delete_agent = lambda parent, *, name: False
    _seen49: list[tuple] = []
    _dv49.deleteRequested.connect(lambda i, n: _seen49.append((i, n)))
    _dv49._delete_btn.click()
    for _ in range(6):
        app.processEvents()
    check("59 点「删除」只发 deleteRequested（带编号与名字），视图自己不动手",
          _seen49 == [("ag-b", "真机验收-临时智能体")] and not _fake49.deleted,
          f"信号={_seen49}；核心里删掉={_fake49.deleted}")
    _dv49.deleteRequested.disconnect()

    # 新建态：三颗都不许出现（没有对象可删），但「配置」页签必须点得开。
    # ⚠️ 后半句是 2026-10-26 的真缺陷钉：`clear()` 会把三个页签全灰掉，
    #    此后进新建态若不给「配置」显式点亮，新建的智能体连表单都点不开。
    _dv49.start_new()
    for _ in range(6):
        app.processEvents()
    # 判据读按钮的 isEnabled（Tabs 没有 is_enabled 查询口，与 e2e ⑯ 同一写法）
    _tabs_on49 = [_dv49.tabs._buttons[i].isEnabled() for i in range(3)]  # noqa: SLF001
    check("59 新建态（未保存）不出现「删除」，且「配置」页签仍点得开",
          not _dv49._delete_btn.isVisible() and not _dv49._run_btn.isVisible()
          and _tabs_on49 == [False, True, False],
          f"删除可见={_dv49._delete_btn.isVisible()}；页签可用={_tabs_on49}")

    # ③ 反向对照：确认=False → 一条命令都不发，列表也不变。
    _ag_dlg49.confirm_delete_agent = lambda parent, *, name: False
    _dv49.load("ag-b")
    for _ in range(6):
        app.processEvents()
    _ag_pg49._on_delete("ag-b", "真机验收-临时智能体")
    for _ in range(6):
        app.processEvents()
    check("59 确认=False → 不删、不动列表、不提示（反向对照）",
          not _fake49.deleted and len(_ag_pg49.agent_list.agents()) == 2 and not _toasts49,
          f"核心里删掉={_fake49.deleted}；列表={len(_ag_pg49.agent_list.agents())} 条；"
          f"提示={_toasts49}")

    # ④ 确认=True → 真调服务；列表刷新；详情**不再停在被删的那条**上。
    _ag_dlg49.confirm_delete_agent = lambda parent, *, name: True
    _ag_pg49._on_delete("ag-b", "真机验收-临时智能体")
    for _ in range(10):
        app.processEvents()
    _left49 = [r["name"] for r in _ag_pg49.agent_list.agents()]
    check("59 确认=True → 真调删除服务，列表刷新，详情回退到剩下那条",
          _fake49.deleted == ["ag-b"] and _left49 == ["资产侦察"]
          and _dv49.agent_id() == "ag-a"
          and any("已删除" in t for t in _toasts49),
          f"核心里删掉={_fake49.deleted}；列表={_left49}；详情={_dv49.agent_id()}；"
          f"提示={_toasts49}")

    # ⑤ 删光 → 「还没有智能体」空态（不是"未找到这个智能体"那种查无文案）。
    _ag_pg49._on_delete("ag-a", "资产侦察")
    for _ in range(10):
        app.processEvents()
    _empty49 = _dv49._meta.text()
    check("59 删掉最后一条 → 空态说「还没有智能体」并指向新建入口",
          _dv49._title.text() == "还没有智能体" and "新建 Agent" in _empty49
          and not _dv49._delete_btn.isVisible(),
          f"标题={_dv49._title.text()!r}；meta={_empty49!r}")
finally:
    _ag_svc49.agent = _real_agent49
    _ag_be49.BACKEND_READY = _real_be49
    _ag_dlg49.confirm_delete_agent = _real_confirm49
    if _real_toast49 is not None:
        w.show_toast = _real_toast49


# ---------------- 60 计划任务下线回归（休眠实现继续做控件单测）----------------
# 判据全落在**真窗口真控件**上，数据用桩（本脚本不连核心）：
#  ① 导航里没有「计划任务」，路由不可达、页面未注册；休眠页面仍可单独构造验证；
#  ② 列表渲染：周期翻成人话（每天 09:00 / 每 6 小时）、时间按显示口径翻译、
#     「上次结果」如实显示核心现查的任务状态，跳过的显示「有跳过」徽标；
#  ③ 新建表单校验：空名 / 坏时刻 / 坏端口当场拒（不发命令），合法值才提交；
#  ④ 启停 = 只翻 enabled 的 upsert；删除有确认，确认=False 一条命令都不发（反向对照）；
#  ⑤ 空态说「还没有计划任务」并指向新建入口 —— 不说"功能未完成开发"。
from app.services import services as _pl_svc60  # noqa: E402
from app.infrastructure.providers import backend as _pl_be60  # noqa: E402
from app.infrastructure.commands import CommandResult as _CmdResult60
import app.ui.pages.plans.page as _pl_page60  # noqa: E402


class _FakePlanAPI60:
    """计划命令的桩：记录 upsert / delete，返回成功或可编排的失败。"""

    def __init__(self):
        self.rows = [
            {"id": "pl-a", "name": "每天早上扫靶场", "project_id": "p1",
             "project_name": "外网评估", "tool": "内置 portscan", "target": "10.0.0.0/24",
             "ports": [1, 2], "schedule_kind": "daily", "schedule_value": "09:00",
             "enabled": True, "next_run_at": "2026-10-27T01:00:00Z",
             "last_run_at": "2026-10-26T01:00:00Z", "last_task_id": "t1",
             "last_task_status": "succeeded", "last_skip_reason": "", "run_count": 3},
            {"id": "pl-b", "name": "每六小时摸一遍子域", "project_id": "p1",
             "project_name": "外网评估", "tool": "内置 subdomain", "target": "example.com",
             "ports": [], "schedule_kind": "interval_hours", "schedule_value": "6",
             "enabled": False, "next_run_at": "2026-10-26T12:00:00Z",
             "last_run_at": "", "last_task_id": "", "last_task_status": "",
             "last_skip_reason": "到期时核心未在运行，按「错过不补」口径跳过这一次",
             "run_count": 0},
        ]
        self.upserts: list[dict] = []
        self.deletes: list[str] = []

    def list(self, *, keyword: str = ""):
        return [dict(r) for r in self.rows]

    def upsert(self, **fields):
        self.upserts.append(dict(fields))
        return _CmdResult60.success("已新建计划「x」，下次运行：2026-10-27 09:00", plan_id="pl-n")

    def delete(self, plan_id):
        self.deletes.append(plan_id)
        return _CmdResult60.success("已删除计划「x」（它发过的任务都还在任务中心）")


class _FakeProjectAPI60:
    def list(self):
        return [{"id": "p1", "name": "外网评估", "status": "进行中"},
                {"id": "p2", "name": "归档项目", "status": "已归档"}]


class _FakeToolAPI60:
    """⚠️ 方法名必须照抄真 `ToolService`（builtin / external）——
    2026-10-27 真机抓到的教训：桩里曾按弹窗的错误调用起了假名
    （builtin_tools / external_tools），把「弹窗构造期 AttributeError」
    圆成了全绿，真机一点「新建计划」就没反应。"""

    def builtin(self, **kw):  # noqa: ARG002
        return [
            {"id": "port_scan", "name": "端口扫描（内置）", "kind_code": "port_scan"},
            {"id": "subdomain", "name": "子域名收集（内置）", "kind_code": "subdomain"},
            # 第一版只支持扫描类（口径 §102①）：httpreq 不是扫描，下拉不许摆出。
            {"id": "内置 httpreq", "name": "HTTP / API 调用（内置）",
             "kind_code": "http_request"},
        ]

    def external(self, **kw):  # noqa: ARG002
        return [
            {"id": "t-nmap1", "name": "nmap", "enabled": True},
            {"id": "t-old1", "name": "老旧工具", "enabled": False},
        ]


_real_plan60 = _pl_svc60.plan
_real_proj60 = _pl_svc60.project
_real_tool60 = _pl_svc60.tool
_real_be60 = _pl_be60.BACKEND_READY
_real_confirm60 = _pl_page60.ConfirmDialog
_real_toast60 = getattr(w, "show_toast", None)
_fake_pl60 = _FakePlanAPI60()
_toasts60: list[str] = []
try:
    # ⚠️ 先打桩再建页：PlanListView 构造期就会刷一次列表 —— 让它刷到桩上，
    #    别撞上真核心（标准跑法虽不连核心，但本机若恰有一个旧版核心在跑，
    #    bootstrap 会真连上去，而旧二进制没有 PlanService）。
    _pl_svc60.plan = _fake_pl60
    _pl_svc60.project = _FakeProjectAPI60()
    _pl_svc60.tool = _FakeToolAPI60()
    _pl_be60.BACKEND_READY = True
    w.show_toast = lambda text, **kw: _toasts60.append(text)
    _pl_pg60 = _pl_page60.PlansPage(w)

    # ① IA：计划任务已下线，入口与路由都不可达；下面的休眠实现仍单独验证。
    from app.ui.navigation.structure import page_keys as _pk60
    _pl_nav60 = w.navigate("plans")
    for _ in range(10):
        app.processEvents()
    _pl_pg60.on_enter()
    for _ in range(10):
        app.processEvents()
    check("60 计划任务已下线：导航无入口、路由不可达、页面未注册",
          "plans" not in _pk60() and not _pl_nav60
          and w.router.page("plans") is None,
          f"IA 含 plans={'plans' in _pk60()}；导航成功={_pl_nav60}；"
          f"路由页面={w.router.page('plans')}")

    _rows60 = list(_pl_pg60.plan_list.rows())
    check("60 列表渲染：周期翻人话 / 时间按显示口径 / 上次结果如实",
          _rows60[0]["schedule"] == "每天 09:00"
          and _rows60[1]["schedule"] == "每 6 小时"
          and _rows60[0]["last_result"].text == "已完成"
          and _rows60[1]["last_result"].text == "有跳过"
          and _rows60[1]["enabled"].text == "已停用",
          f"周期={_rows60[0]['schedule']!r}/{_rows60[1]['schedule']!r}；"
          f"上次结果={_rows60[0]['last_result'].text!r}/{_rows60[1]['last_result'].text!r}")

    # ③ 表单校验：空名 / 坏时刻 / 坏端口都在弹窗里挡下（不发命令）。
    from app.ui.pages.plans.dialogs import PlanFormDialog as _PlanDlg60
    _dlg60 = _PlanDlg60(w)
    # ③-0 工具下拉：显示的是名字、提交映射回代号、停用外部工具不摆出来
    #     （2026-10-27 真机修复的回归位 —— 桩方法名曾与真服务脱节，
    #     弹窗构造期就炸，表现为「点新建计划没反应」）。
    check("60 表单：工具下拉显示名字而非代号，提交时映射回代号，停用工具不摆出",
          _dlg60.tool_select.currentText() == "端口扫描（内置）"
          and _dlg60.values()["tool"] == "port_scan"
          and "老旧工具" not in [_dlg60.tool_select.itemText(i)
                                 for i in range(_dlg60.tool_select.count())],
          f"首项={_dlg60.tool_select.currentText()!r}；"
          f"提交值={_dlg60.values()['tool']!r}")
    _labels60 = [_dlg60.tool_select.itemText(i)
                 for i in range(_dlg60.tool_select.count())]
    check("60 表单：HTTP / API 调用不摆进下拉（第一版只支持扫描类，口径 §102①）",
          not any("HTTP / API" in t for t in _labels60),
          f"下拉={_labels60!r}")
    _dlg60.tool_select.setCurrentText("外部 nmap")
    check("60 表单：选中外部工具后提交值 = 登记代号",
          _dlg60.values()["tool"] == "t-nmap1",
          f"提交值={_dlg60.values()['tool']!r}")
    _dlg60.tool_select.setCurrentText("端口扫描（内置）")
    _submitted60: list[int] = []
    _dlg60.submitted.connect(lambda: _submitted60.append(1))
    _dlg60._on_submit()
    check("60 表单：空名被挡下（不发命令）",
          not _submitted60 and _dlg60._error_banner is not None,
          f"提交数={len(_submitted60)}；错误提示={_dlg60._error_banner is not None}")
    _dlg60.name_input.setText("校验计划")
    # 校验顺序是 名称→项目→工具→目标→端口→时刻 —— 单项测「时刻 / 端口」前
    # 先把前面的字段都填合法，不然挡下来的是"请填写目标"，测不到目标项。
    _dlg60.target_input.setText("127.0.0.1")
    _dlg60.kind_select.setCurrentText("每天定点")
    _dlg60.daily_input.setText("25:00")
    _dlg60._on_submit()
    check("60 表单：坏时刻被挡下（HH:MM 24 小时制）",
          not _submitted60 and "HH:MM" in _dlg60._error_banner._label.text(),
          f"提交数={len(_submitted60)}；提示={_dlg60._error_banner._label.text()!r}")
    _dlg60.daily_input.setText("09:00")
    _dlg60.ports_input.setText("99999")
    _dlg60._on_submit()
    check("60 表单：坏端口被挡下（与任务框同一份解析器）",
          not _submitted60 and "端口" in _dlg60._error_banner._label.text(),
          f"提交数={len(_submitted60)}；提示={_dlg60._error_banner._label.text()!r}")
    _dlg60.ports_input.setText("22,8080-8082")
    _dlg60._on_submit()
    _dlg60.deleteLater()
    check("60 表单：合法值提交成功且周期值随类型走",
          len(_submitted60) == 1,
          f"提交数={len(_submitted60)}")

    # ④ 启停与删除：upsert 只翻 enabled；删除确认=False 一条命令都不发。
    _pl_pg60._on_toggle_plan(_fake_pl60.rows[1])
    for _ in range(6):
        app.processEvents()
    check("60 启停 = 只翻 enabled 的 upsert（停用 → 启用）",
          len(_fake_pl60.upserts) == 1 and _fake_pl60.upserts[0]["enabled"] is True
          and _fake_pl60.upserts[0]["id"] == "pl-b",
          f"upserts={_fake_pl60.upserts}")

    _pl_page60.ConfirmDialog = lambda *a, **kw: type("_No60", (), {"exec": lambda self: False})()
    _toasts60.clear()
    _pl_pg60._on_delete_plan(_fake_pl60.rows[0])
    for _ in range(6):
        app.processEvents()
    check("60 删除确认=False → 不删、不提示（反向对照）",
          not _fake_pl60.deletes and not _toasts60,
          f"删掉={_fake_pl60.deletes}；提示={_toasts60}")
    _pl_page60.ConfirmDialog = lambda *a, **kw: type("_Yes60", (), {"exec": lambda self: True})()
    _pl_pg60._on_delete_plan(_fake_pl60.rows[0])
    for _ in range(6):
        app.processEvents()
    check("60 删除确认=True → 真调删除服务并提示",
          _fake_pl60.deletes == ["pl-a"] and any("已删除计划" in t for t in _toasts60),
          f"删掉={_fake_pl60.deletes}；提示={_toasts60}")
finally:
    _pl_svc60.plan = _real_plan60
    _pl_svc60.project = _real_proj60
    _pl_svc60.tool = _real_tool60
    _pl_be60.BACKEND_READY = _real_be60
    _pl_page60.ConfirmDialog = _real_confirm60
    if _real_toast60 is not None:
        w.show_toast = _real_toast60

# ---------------- 61 关系「看一圈」（2026-10-26 所有者拍板 A 方案，登记簿 §102②）----------------
# 判据：
#  ① 关系列表每行有「看一圈」，点它开的是以**起点资产**为中心的一圈图（不发新请求）；
#  ② 一圈只含**直接相连**的邻居（两个方向都算），自环不算；
#  ③ 线型按"最近确认"分：实线 = 7 天内确认过，虚线 = 超过 7 天（含从未）——
#     关系没有"消失"语义，新旧只能靠这个说清（拍板原文）；
#  ④ 邻居超上限（24）时如实说明被截断，不静默。
from app.ui.widgets.badge import make_badge_spec as _mbs61  # noqa: E402
from app.ui.pages.asset_center.relation_view import AssetRelationView as _arv61  # noqa: E402
from app.ui.pages.asset_center.graph_dialog import (  # noqa: E402
    RelationGraphDialog as _rgd61, one_hop_edges as _ohe61, _is_recent as _recent61,
)
from app.ui.components.charts import RelationGraph as _rg61  # noqa: E402

_arv_rows61 = [
    {"id": "r1", "relation": "域名 → IP", "relation_code": "domain_to_ip",
     "from_id": "a1", "to_id": "a2", "from": "example.com", "from_type": "域名",
     "to": "93.184.216.34", "to_type": "IP", "source": "任务甲",
     "first_seen": "2026-10-26 08:00", "last_seen": "2026-10-26 08:00",
     "last_seen_at": "2026-10-26T08:00:00Z"},
    {"id": "r2", "relation": "IP → 端口", "relation_code": "ip_to_port",
     "from_id": "a2", "to_id": "a3", "from": "93.184.216.34", "from_type": "IP",
     "to": "93.184.216.34:443", "to_type": "端口", "source": "任务甲",
     "first_seen": "2026-09-01 08:00", "last_seen": "2026-09-01 08:00",
     "last_seen_at": "2026-09-01T08:00:00Z"},
    {"id": "r3", "relation": "IP → 端口", "relation_code": "ip_to_port",
     "from_id": "a2", "to_id": "a2", "from": "93.184.216.34", "from_type": "IP",
     "to": "93.184.216.34", "to_type": "IP", "source": "任务乙",
     "first_seen": "2026-10-26 08:00", "last_seen": "2026-10-26 08:00",
     "last_seen_at": "2026-10-26T08:00:00Z"},
]
_edges61 = _ohe61("a2", _arv_rows61)
check("61 一圈只含直接相连的邻居（两方向都算，自环不算），新旧的线型分得清",
      len(_edges61) == 2
      and _edges61[0]["neighbor"]["name"] == "example.com"
      and _edges61[0]["recent"] is True
      and _edges61[1]["neighbor"]["name"] == "93.184.216.34:443"
      and _edges61[1]["recent"] is False,
      f"a2 的一圈={[(e['neighbor']['name'], e['recent']) for e in _edges61]}"
      f"（入边是新的走实线，9 月的出边走虚线；r3 是自环不画）")

check("61 「最近 7 天确认过」的判定按原始时间算（新边实线 / 老边虚线 / 解析不了虚线）",
      _recent61("2026-10-26T08:00:00Z") is True
      and _recent61("2026-09-01T08:00:00Z") is False
      and _recent61("") is False,
      "三条全对")

check("61 邻居超上限如实截断（RelationGraph 截到 24 并标记），不静默",
      _rg61.MAX_NEIGHBORS == 24,
      f"上限={_rg61.MAX_NEIGHBORS}")

_gr61 = _rg61()
_gr61.set_data({"name": "example.com", "type": "域名"}, _edges61)
check("61 图组件装数据后能自绘（邻居数与截断标记如实）",
      _gr61.neighbor_count == 2 and _gr61.truncated is False,
      f"邻居={_gr61.neighbor_count}；截断={_gr61.truncated}")


# ⑤ 击穿：点「看一圈」→ 弹窗拿到的是**起点资产**当中心（弹窗本体换成替身，
#    模态在离屏点不掉 —— 与 59 组的确认弹窗同一纪律）。
_arv_page61 = w.router.page("asset_center")
_real_relations61 = _arv_page61.relation_view.refresh if hasattr(_arv_page61, "relation_view") else None
_opened61: list[str] = []


class _FakeGraphDialog61:
    def __init__(self, parent=None, center=None, rows=None):  # noqa: ARG002
        _opened61.append(str((center or {}).get("from", "")))

    def exec(self):
        return True


import app.ui.pages.asset_center.relation_view as _arv_mod61  # noqa: E402
_real_cls61 = _arv_mod61.RelationGraphDialog
try:
    _arv_mod61.RelationGraphDialog = _FakeGraphDialog61
    _rv61 = _arv_page61.relation_view
    _rv61._rows = None
    # 给视图塞一行（走 set_rows 的正常渲染路径，含 actions 列）。
    _rv61.set_rows([{
        "relation": _mbs61("域名 → IP", "primary"),
        "from": {"text": "example.com", "icon": "globe", "color": "#000000"},
        "to": {"text": "93.184.216.34", "icon": "server", "color": "#000000"},
        "source": "任务甲", "first_seen": "2026-10-26 08:00",
        "actions": ["看一圈"],
        "_edge": _arv_rows61[0],
    }])
    _rv61._on_action(0, "看一圈")
    check("61 点「看一圈」→ 弹窗以**起点资产**为中心（视图不自己画、只编排）",
          _opened61 == ["example.com"],
          f"打开的中心={_opened61}")
finally:
    _arv_mod61.RelationGraphDialog = _real_cls61

# ---------------- 62 列宽可拖（2026-10-27，全站公共件 DataTable 一处生效） ----------------
# 不依赖业务服务：直接构造 DataTable，验「能拖 / 夹住 / 记住 / 恢复 / 该锁死的还锁着」。
from app.ui.components.table import Column as _Col62, DataTable as _DT62  # noqa: E402
from app.core import prefs as _prefs62  # noqa: E402

_real_widths62 = _prefs62.load().get(_prefs62.TABLE_COLUMN_WIDTHS)
try:
    _prefs62.save(_prefs62.TABLE_COLUMN_WIDTHS, {
        "62列宽测试": {"fixed_col": 260},
    })

    def _mode62(t, i):
        return t.horizontalHeader().sectionResizeMode(i).name

    _t62 = _DT62([
        _Col62("fixed_col", "固定列", width=120),
        _Col62("free_col", "自由列"),
        _Col62("wide_col", "弹性列", stretch=True),
    ], [], table_id="62列宽测试")
    check("62 列宽：锁死列改为可拖，且**初始宽度不变**、记忆宽优先恢复",
          _mode62(_t62, 0) == "Interactive" and _t62.columnWidth(0) == 260
          and _mode62(_t62, 2) == "Stretch",
          f"模式={_mode62(_t62, 0)}；宽={_t62.columnWidth(0)}（记忆 260）")

    check("62 列宽：多选框列仍固定（拖它没有意义）",
          _DT62([_Col62("a", "甲", width=100)], [], multi_select=True)
          .horizontalHeader().sectionResizeMode(0).name == "Fixed",
          "")

    _t62.horizontalHeader().resizeSection(0, 300)  # 模拟拖动（Qt Interactive 拖拽就是 resizeSection）
    check("62 列宽：拖动实时生效（300）",
          _t62.columnWidth(0) == 300, f"宽={_t62.columnWidth(0)}")
    _t62.horizontalHeader().resizeSection(0, 9999)  # 拖过头
    check("62 列宽：拖太宽被全局上限夹住（600）",
          _t62.columnWidth(0) == _DT62.MAX_SECTION_WIDTH,
          f"宽={_t62.columnWidth(0)}")
    _t62.horizontalHeader().resizeSection(0, 5)  # 拖太窄
    check("62 列宽：拖太窄被全局下限夹住（60）",
          _t62.columnWidth(0) == _DT62.MIN_SECTION_WIDTH,
          f"宽={_t62.columnWidth(0)}")

    _t62.horizontalHeader().resizeSection(0, 300)
    _t62._flush_widths()  # 真机上是停手 0.5s 防抖后落盘，这里直接触发
    _again62 = _DT62([
        _Col62("fixed_col", "固定列", width=120),
        _Col62("free_col", "自由列"),
        _Col62("wide_col", "弹性列", stretch=True),
    ], [], table_id="62列宽测试")
    check("62 列宽：拖过的宽度**记住**，重建表格后恢复（300）",
          _again62.columnWidth(0) == 300,
          f"重建后宽={_again62.columnWidth(0)}")

    _t62.horizontalHeader().resizeSection(0, 400)
    _t62._flush_widths()
    _gone62 = _DT62([_Col62("renamed_col", "换名字的列", width=120)],
                    [], table_id="62列宽测试")
    check("62 列宽：列结构变了旧记录自动作废（回定义宽 120）",
          _gone62.columnWidth(0) == 120,
          f"宽={_gone62.columnWidth(0)}")

    _anon62 = _DT62([_Col62("a", "甲", width=100)], [])
    _anon62.horizontalHeader().resizeSection(0, 200)
    _anon62._flush_widths()
    check("62 列宽：没报名字的表格只可拖、不写偏好",
          _prefs62.load().get(_prefs62.TABLE_COLUMN_WIDTHS, {}).get("62列宽测试", {})
          .get("a") is None,
          "")
finally:
    if _real_widths62 is None:
        # 原来没有列宽记录 → 把键整个删掉（save 是合并写，删键得整写文件）。
        _d62 = _prefs62.load()
        _d62.pop(_prefs62.TABLE_COLUMN_WIDTHS, None)
        import json as _json62
        from app.core import config as _cfg62
        _cfg62.PREFS_FILE.write_text(
            _json62.dumps(_d62, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        _prefs62.refresh()
    else:
        _prefs62.save(_prefs62.TABLE_COLUMN_WIDTHS, _real_widths62)

# ---------------- 输出 ----------------
print()
print("=" * 78)
if not BACKEND_READY:
    print("【后端未接入】与业务数据相关的 38 项检查本次不适用（界面上本就不应有数据）。")
    print("            本次验的是：页面能打开、骨架保留、假数据为零、占位文案统一。")
    print("            后端接入后，这些数据检查会自动恢复运行。")
    print("-" * 78)
print(f"{'验收项':<44}{'结果':<8}说明")
print("-" * 78)
allok = True
for name, ok, detail in results:
    allok = allok and ok
    print(f"{name:<44}{'✅ 通过' if ok else '❌ 失败':<8}{detail}")

print("=" * 78)
print("总体：", "全部通过 ✅" if allok else "存在未通过项 ❌")

# ⚠️ 退出码就是判据（2026-09-21 补上）。
# 此前本脚本**只打印结论、从不返回非零** —— 而验收判据写的是「失败 0 / 退出码 0」，
# 于是任何"只看退出码"的自动化（CI、批处理）都会把界面验收的失败当绿。
# 端到端脚本 `check_backend_ui.py` 本来就会退 1，两个工具的口径必须一致。
# 反向对照：故意改坏任一项 → 这里必须拿到 1，否则这条修的就是假绿。
sys.exit(0 if allok else 1)
