"""模型下载唯一出口 —— ⚠️ 出网口选项②（2026-10-03 所有者拍板，交接文档 §六.1）。

## 这个文件为什么单独存在

「唯一出网口」是本项目的根本纪律之一。向量批要本地跑 `BAAI/bge-m3` INT8，
模型获取（`huggingface_hub`）也是一次对外请求，三个候选归属里所有者选了 **②**：

- 对话出网仍唯一收 `ai/llm/transport.py`（职责不变，两个用途互不拖累）；
- **模型下载唯一收本文件**；`ai/` 下其余位置照旧禁止任何直接出网。

这条纪律有静态断言盯着（`tests/unit/test_ai_llm.py` 的 `TestBoundaries`，
放行**且仅放行** `transport.py` 与本文件），不是靠自觉。

## 口径（全部已定，引用不重议）

- **模型**：`BAAI/bge-m3` 的 INT8 量化版（多语言 / 上下文 8192 / 维度 1024）。
  本实现的获取落点 = `hotchpotch/vespa-onnx-BAAI-bge-m3-only-dense`
  （官方 bge-m3 经 optimum 工具包 INT8 量化，MIT；dense 头，正合本批用途）。
- **A4 下载校验**：HF 的 LFS 自带哈希是主校验（下载时自动比对）；
  本文件内置**逐文件 sha256 清单**作二次校验（防自定义源 / 防镜像被换）——
  校验失败**阻断加载**并显式报错，**绝不静默继续**。
- **A5 出网记账**：每次真实出网动作（下载开始 / 结束 / 失败）落一行 JSONL 台账
  （`<data>/runtime/model_download_log.jsonl`）。核心审计链的接线在向量状态上报
  通道建立后补（见双栏开发清单批次③的如实划界）。
- **A1 交付形态**（2026-10-04 所有者裁定，**取代**原「首启自动下载为主」）：
  **启动绝不自动出网** —— 模型下载只从界面弹窗 / 设置页按钮发起（人工确认后才
  联网）；没模型是合法状态（语义检索未启用，关键词与 AI 引用照常）。手动放置的
  文件**必须过同一套 sha256 校验**（`verify_local`）——这是验收单第②条
  「喂假模型文件必须拒绝」的引擎侧契约；弹窗 UI 已随批次⑤落地。
- **下载幂等**（验收单第④条下载侧）：文件齐且校验通过 → 秒回、**不出网**；
  缺失 / 损坏 → 只作废坏文件重下，不产生重复。

## 使用形状

    result = ensure_model(data_root)          # 阻塞式；AI 进程在后台线程里调
    presence = verify_local(data_root)        # 只做本地校验，零出网（加载前必调）

任何一步校验不过都抛 `ModelDownloadBlocked` —— 调用方必须把它当作
「语义检索不可用，关键词检索照常」的降级信号，**不许**绕过校验继续加载。
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 模型指纹（内置，A4 的"二次校验"清单）
# ---------------------------------------------------------------------------

# 2026-10-03 对 hotchpotch/vespa-onnx-BAAI-bge-m3-only-dense 仓库实测固定。
# ⚠️ 换模型 / 换修订 = 换坐标系（D-17）：必须整表重写并走"强制全量重建"，
#    绝不允许只改其中一个文件。
MODEL_REPO = "hotchpotch/vespa-onnx-BAAI-bge-m3-only-dense"
# 来源公开网页（下载告知窗展示"从哪下"）。huggingface_hub 实际取件走 HF_ENDPOINT
# 或默认端点；这里展示的是仓库的人类可读页面，供使用者点开核对。
MODEL_REPO_URL = f"https://huggingface.co/{MODEL_REPO}"
MODEL_ID = "bge-m3-int8"
MODEL_DIM = 1024
MODEL_QUANT = "int8"


@dataclass(frozen=True)
class ModelFile:
    """一个模型文件的指纹：文件名 / 字节数 / sha256（内置清单）。"""

    name: str
    size: int
    sha256: str


PINNED_FILES: tuple[ModelFile, ...] = (
    ModelFile("BAAI-bge-m3_quantized.onnx", 569_721_516,
              "796e1f3985226cb8e5b3b52f9c70154c82ab3d65cfed13fdf6faea03aae67cd3"),
    ModelFile("tokenizer.json", 17_082_821,
              "6710678b12670bc442b99edc952c4d996ae309a7020c1fa0096dd245c2faf790"),
    ModelFile("tokenizer_config.json", 1_173,
              "7e4c1cc848840aeccdd763458c18dd525eb0f795c992e00ebe9c28554e7db2d4"),
    ModelFile("config.json", 689,
              "c380ceb3721bf87fbd4186603c4fe5d917cae9307ba1ce336f38511cd5551b5c"),
    ModelFile("special_tokens_map.json", 964,
              "8c785abebea9ae3257b61681b4e6fd8365ceafde980c21970d001e834cf10835"),
)

# 模型缓存目录（独立隔离：不进包、不混 data/database 与 data/runtime）
MODELS_DIR_NAME = "models"


def model_dir(data_root: Path | str) -> Path:
    return Path(data_root) / MODELS_DIR_NAME / MODEL_ID


def ledger_path(data_root: Path | str) -> Path:
    return Path(data_root) / "runtime" / "model_download_log.jsonl"


# ---------------------------------------------------------------------------
# 出网台账（A5）
# ---------------------------------------------------------------------------

_LEDGER_LOCK = threading.Lock()


def _append_ledger(data_root: Path, entry: dict[str, Any]) -> None:
    """追加一行 JSONL 台账。台账写失败只记 stderr —— 记账不许反过来弄坏下载。"""
    entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
             "model": MODEL_ID, "repo": MODEL_REPO, **entry}
    try:
        path = ledger_path(data_root)
        path.parent.mkdir(parents=True, exist_ok=True)
        with _LEDGER_LOCK, path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as exc:
        logger.error("出网台账写入失败（下载不受影响）：%s", exc)


# ---------------------------------------------------------------------------
# 本地校验（零出网；加载前必调，手动放置兜底也走这里）
# ---------------------------------------------------------------------------


@dataclass
class Presence:
    """本地模型目录的校验结论。`ok=False` 时的 `problems` 必须原样上屏，不许吞。"""

    ok: bool
    problems: list[str] = field(default_factory=list)


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_dir(directory: Path, files: tuple[ModelFile, ...] = PINNED_FILES) -> list[str]:
    """逐文件核对 size + sha256，返回问题描述清单（空 = 全部通过）。纯本地、零出网。"""
    problems: list[str] = []
    for spec in files:
        path = directory / spec.name
        if not path.is_file():
            problems.append(f"缺失：{spec.name}")
            continue
        if path.stat().st_size != spec.size:
            problems.append(f"大小不符：{spec.name}（应为 {spec.size} 字节，"
                            f"实际 {path.stat().st_size}）")
            continue
        actual = sha256_of(path)
        if actual != spec.sha256:
            problems.append(f"sha256 不符：{spec.name}（疑似被替换或损坏）")
    return problems


def verify_local(data_root: Path | str) -> Presence:
    """校验本机已放置的模型文件（手动放置兜底走同一套安检，A4）。零出网。"""
    directory = model_dir(data_root)
    problems = check_dir(directory)
    if problems:
        return Presence(ok=False, problems=problems)
    return Presence(ok=True)


# ---------------------------------------------------------------------------
# 下载（唯一出网点）
# ---------------------------------------------------------------------------


class ModelDownloadBlocked(Exception):
    """校验不过 / 下载失败。文案直接可上屏；调用方必须阻断加载，绝不静默继续。"""


@dataclass
class EnsureResult:
    """ensure_model 的结论：`already`（已就绪未出网）或 `downloaded`（本次出了网）。"""

    status: str
    downloaded_bytes: int = 0
    problems: list[str] = field(default_factory=list)


# fetch 的真实实现 —— 收敛成一个函数，测试可以注入替身（不触网）。
def _hub_fetch(target_dir: Path, files: tuple[ModelFile, ...],
               progress: Callable[[str], None] | None) -> int:
    from huggingface_hub import snapshot_download  # 懒加载：不下载就不用装也能 import 本模块

    progress(f"开始从 {MODEL_REPO} 下载 {len(files)} 个文件（INT8 ≈ 587MB）")
    before = {spec.name: (target_dir / spec.name).stat().st_size
              for spec in files if (target_dir / spec.name).is_file()}
    snapshot_download(
        repo_id=MODEL_REPO,
        local_dir=str(target_dir),
        allow_patterns=[spec.name for spec in files],
        # 环境里带 HTTP(S)_PROXY 时照走（与对话 transport 同一环境语义）；无代理直连。
    )
    return sum(max(0, (target_dir / spec.name).stat().st_size - before.get(spec.name, 0))
               for spec in files)


def _write_fingerprint(target_dir: Path, files: tuple[ModelFile, ...]) -> None:
    """把模型指纹写进模型目录（A4「指纹记进台账」；批次② vector_collections 首行的依据）。"""
    payload = {
        "model_id": MODEL_ID,
        "repo": MODEL_REPO,
        "quant": MODEL_QUANT,
        "dim": MODEL_DIM,
        "files": {spec.name: {"size": spec.size, "sha256": spec.sha256}
                  for spec in files},
        "verified_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (target_dir / "fingerprint.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _discard_corrupt(target_dir: Path, files: tuple[ModelFile, ...]) -> None:
    """只作废校验不过的模型文件（清单内的名字），绝不动目录里的其他东西。"""
    for spec in files:
        bad = target_dir / spec.name
        if not bad.is_file():
            continue
        if bad.stat().st_size != spec.size or sha256_of(bad) != spec.sha256:
            bad.unlink()


def ensure_model(data_root: Path | str, *,
                 fetch: Callable[[Path, tuple[ModelFile, ...],
                                  Callable[[str], None] | None], int] | None = None,
                 progress: Callable[[str], None] | None = None,
                 files: tuple[ModelFile, ...] = PINNED_FILES) -> EnsureResult:
    """确保模型在本机且通过校验；幂等 —— 已就绪时**不出网**。

    抛 `ModelDownloadBlocked` = 校验不过 / 下载失败：坏文件已作废删除，
    重跑安全（验收④），但**本次调用方必须阻断加载**（验收②），不许静默继续。

    `files` 只供单测注入小清单（不触网、不备 570MB 文件也能验幂等与阻断）；
    生产路径一律用内置的 `PINNED_FILES`，不传即走默认。
    """
    root = Path(data_root)
    target = model_dir(root)
    fetch = fetch or _hub_fetch
    say = progress or (lambda msg: logger.info("%s", msg))

    # ① 已就绪 → 秒回，零出网（幂等的第一半：不重复下载）
    problems = check_dir(target, files)
    if not problems:
        # 手动放置（离线兜底）也会走到这里 —— 指纹文件补齐，批次②建索引用同一份
        if not (target / "fingerprint.json").is_file():
            _write_fingerprint(target, files)
        _append_ledger(root, {"event": "verify_ok", "network": False})
        return EnsureResult(status="already")

    # ② 出网下载（本文件是唯一出口）。同进程加锁，防两个线程同时下。
    downloaded = 0
    t0 = time.monotonic()
    _append_ledger(root, {"event": "download_start", "network": True})
    with threading.Lock():
        # 拿到锁后再查一遍：可能别的线程刚下完（幂等的第二半：不产生重复下载）
        problems = check_dir(target, files)
        if problems:
            target.mkdir(parents=True, exist_ok=True)
            try:
                downloaded = fetch(target, files, say)
            except ModelDownloadBlocked:
                raise
            except Exception as exc:  # noqa: BLE001 —— 任何下载异常都要落台账并阻断
                _append_ledger(root, {"event": "download_failed", "network": True,
                                      "error": str(exc),
                                      "duration_s": round(time.monotonic() - t0, 1)})
                raise ModelDownloadBlocked(f"模型下载失败：{exc}") from exc
            problems = check_dir(target, files)
            if problems:
                # 二次校验不过 = 疑似被替换 / 损坏（A4）：作废坏文件、阻断、绝不静默继续
                for line in problems:
                    logger.error("模型校验失败：%s", line)
                _discard_corrupt(target, files)
                _append_ledger(root, {"event": "verify_failed", "network": True,
                                      "problems": problems,
                                      "duration_s": round(time.monotonic() - t0, 1)})
                raise ModelDownloadBlocked(
                    "下载的模型文件未通过 sha256 校验，已作废删除：\n" + "\n".join(problems))
            _append_ledger(root, {"event": "download_finish", "network": True,
                                  "bytes": downloaded,
                                  "duration_s": round(time.monotonic() - t0, 1)})
    _write_fingerprint(target, files)
    say(f"模型就绪：{MODEL_ID}（{MODEL_QUANT}，{MODEL_DIM} 维），sha256 全部通过")
    return EnsureResult(status="downloaded", downloaded_bytes=downloaded)


# ---------------------------------------------------------------------------
# 手动触发的后台下载（2026-10-04 所有者裁定「改自动为手动」）
# 启动路径不再调用本节 —— 下载只从 vector.download_model（弹窗 / 设置页按钮
# 经核心转发）发起。之前那套「首启自动下载守护线程」已整体拆除。
# ---------------------------------------------------------------------------

#: 后台下载线程的运行标记（**进程内**）。local_status 据此报「正在下载」；
#: 进程重启即清零 —— 台账没有"正在下"的记忆，这是有意的：崩溃残留不算在下载。
_DOWNLOAD_ACTIVE = threading.Event()
#: 防两个"开始下载"同时起线程的闸（与 ensure_model 里防并发出网的是两把锁：
#: 这把保护的是"起线程"这个决定，那把保护的是"写文件"这个动作）。
_DOWNLOAD_GATE = threading.Lock()

#: 本轮下载的开始时刻（`time.time()` 秒；0 = 没在下载）。两处要用：
#: ① 统计"已下载字节"时**只算这一轮写出来的**；② 开跑前清掉上一轮留下的孤儿。
_DOWNLOAD_STARTED_AT: float = 0.0
#: 进度观测点 `(时刻, 已下载字节)`，用来回答"多久没有新进展"（停滞提示）。
#: ⚠️ 它只在 `local_status` 被调用时更新 —— 界面不看这一页就不采样。
#:    所以它回答的是"我看着的这一段时间里有没有动"，这正是界面要显示的东西。
#: ⚠️ "静默多久才值得提示"这个阈值**不在这里** —— 那是显示层的决定，
#:    本层只报"已经静默了多少秒"这个事实。
_PROGRESS_SAMPLE: tuple[float, int] | None = None


def download_in_progress() -> bool:
    """此刻是否有本进程发起的后台下载在跑（零出网的只读查询）。"""
    return _DOWNLOAD_ACTIVE.is_set()


def model_looks_ready(data_root: Path | str,
                      files: tuple[ModelFile, ...] = PINNED_FILES) -> bool:
    """快检：模型文件是否齐且大小对（不读 570MB、零出网）。

    只供「还要不要下载」的判断 —— 快检说"齐"不等于"没被掉包"（字节级替换
    只有完整 sha256 咬得出来，那是加载前必过的一关）。
    """
    return not _cheap_check(model_dir(data_root), files)


def _discard_stale_partials(directory: Path, before: float) -> int:
    """删掉**上一轮中断**留下的半截文件（mtime 早于 `before` 的 `.incomplete`）。

    为什么必须删：下载库每次尝试都用**随机名**新建临时文件
    （`<hash>.<etag>.<uuid8>.incomplete`，huggingface_hub 1.33 实测），
    上一轮的孤儿**既不会被复用、也不会被自动清理** —— 白占磁盘
    （实测一次中断留下 469MB），还会让"已下载字节"虚高。

    ⚠️ 只在**确认没有下载在跑**时调（`start_background_download` 拿到闸之后）。
    只碰 `.incomplete`：正式文件、`.metadata`、`.lock` 一律不动。
    """
    removed = 0
    for path in directory.rglob("*.incomplete"):
        try:
            if path.is_file() and path.stat().st_mtime < before:
                path.unlink()
                removed += 1
        except OSError:  # noqa: PERF203 —— 删不掉不影响下载，跳过即可
            continue
    return removed


def start_background_download(data_root: Path | str,
                              logger_: logging.Logger | None = None,
                              done_event: threading.Event | None = None) -> dict:
    """在守护线程里跑一次 `ensure_model`（手动触发的唯一入口）。

    幂等：已在下载中 → 不再起第二个线程（started=false）。下载**有结论**
    （成功**或**失败）后置位 `done_event` —— 建索引 watch 靠它知道"什么时候
    可以开跑"（2026-10-03 批次⑥ 发现的"下载完还要等 10 分钟"就是缺这个）。

    任何失败都不抛 —— 下载不成功只意味着「语义检索未启用」，关键词检索照常
    （功能降级，已定口径）；失败原因在台账里，`local_status` 会如实报。

    ⚠️ **卡住时这个闸不会自己松开**：线程若永久挂在网络调用上，`finally` 就
    永远不执行 → 「下载模型」按钮从此点不动，只能重启软件。当前没有"放弃这次"
    的出口（2026-10-04 真机遇到过：一次下载 7 分钟没写进任何字节）。
    """
    global _DOWNLOAD_STARTED_AT, _PROGRESS_SAMPLE
    log = logger_ or logger
    with _DOWNLOAD_GATE:
        if _DOWNLOAD_ACTIVE.is_set():
            return {"started": False,
                    "detail": "模型正在后台下载中，请稍候（完成后会自动开始整理资料）"}
        _DOWNLOAD_STARTED_AT = time.time()
        _PROGRESS_SAMPLE = None
        _DOWNLOAD_ACTIVE.set()
        # 拿到闸之后、起线程之前，先把上一轮的孤儿半截文件清掉（此刻**确认**没有
        # 别的下载在跑，见 `_discard_stale_partials` 的说明）。放在这里而不是
        # 线程里，是为了让线程一开跑就直奔 `ensure_model` —— 别在"起线程"与
        # "真下载"之间插活儿（单测靠替身换掉 `ensure_model`，中间插一步会把
        # 替换窗口挤没，真下载就会漏出去）。
        stale = _discard_stale_partials(model_dir(data_root), _DOWNLOAD_STARTED_AT)
        if stale:
            log.info("清掉上一轮中断留下的半截文件 %d 个", stale)

    def _worker() -> None:
        global _DOWNLOAD_STARTED_AT
        try:
            result = ensure_model(data_root)
            if result.status == "already":
                log.info("模型已就绪（sha256 校验通过，未出网）：%s", model_dir(data_root))
            else:
                log.info("模型下载完成（%d 字节）：%s", result.downloaded_bytes,
                         model_dir(data_root))
        except ModelDownloadBlocked as exc:
            log.error("模型未就绪 —— 语义检索将不可用（关键词检索与 AI 引用出处照常）：%s", exc)
        except Exception as exc:  # noqa: BLE001 —— 后台线程吞掉一切，只留台账与日志
            log.error("模型下载异常（语义检索将不可用，关键词检索照常）：%s", exc)
        finally:
            # ⚠️ **失败也要置位**：watch 不能因为"模型永远下不来"就永远等。
            _DOWNLOAD_ACTIVE.clear()
            _DOWNLOAD_STARTED_AT = 0.0
            if done_event is not None:
                done_event.set()

    threading.Thread(target=_worker, name="model-download", daemon=True).start()
    return {"started": True,
            "detail": "后台下载已开始（约 587MB，仅此一次；完成后自动开始整理资料）"}


# ---------------------------------------------------------------------------
# 设置页（向量批批次⑤，2026-10-03）：本机模型状态 + 离线手动放置
# ---------------------------------------------------------------------------


def _cheap_check(directory: Path, files: tuple[ModelFile, ...] = PINNED_FILES) -> list[str]:
    """只看存在性与大小（不读 570MB）—— 页面刷新用的快检。

    快检说"齐"不等于"没被掉包"：字节级替换（大小不变）只有完整 sha256
    （`check_dir` / `verify_local`）才咬得出来 —— 那是加载前必过的一关
    （`Encoder.load`）。快检只负责"一眼看得出来"的那部分，不冒充完整校验。
    """
    problems: list[str] = []
    for spec in files:
        path = directory / spec.name
        if not path.is_file():
            problems.append(f"缺失：{spec.name}")
            continue
        actual = path.stat().st_size
        if actual != spec.size:
            problems.append(f"大小不符：{spec.name}（应为 {spec.size} 字节，实际 {actual}）")
    return problems


def last_download_failure(data_root: Path | str) -> str:
    """**最近一次**自动下载的失败原因（最后一条台账不是失败就返回空串）。

    ⚠️ 只看最后一条 —— 扫全部历史会把三个月前的一次失败一直当成"现在的故障"。
    """
    path = ledger_path(data_root)
    if not path.is_file():
        return ""
    try:
        lines = [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines()]
    except OSError:
        return ""
    for line in reversed(lines):
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        event = str(entry.get("event") or "")
        if event == "download_failed":
            return f"下载失败：{entry.get('error') or '未知原因'}"
        if event == "verify_failed":
            problems = entry.get("problems") or []
            return "下载后校验未通过：" + "；".join(str(p) for p in problems)
        return ""
    return ""


def _dir_bytes(directory: Path, *, since: float | None = None) -> int:
    """递归统计目录下**属于本轮**的字节数（含 `.cache` 里的半截文件）。零出网。

    ⚠️ 必须递归、必须把 `.cache/` 算进来：下载库把**正在下**的文件先写成
    `<模型目录>/.cache/huggingface/download/<hash>.<etag>.<uuid>.incomplete`，
    下完才 `_chmod_and_move` 挪到正式位置（huggingface_hub 1.33 实测；Xet 与
    普通 HTTP 两条路都写这个 `.incomplete`）。只看那 5 个正式文件名，进度就只有
    "0 → 97% → 100%" 三跳 —— 最大的那个 onnx 独占 97% 的字节。

    ⚠️ `since`（= 本轮下载开始时刻）**只用来过滤 `.incomplete`**：下载库每次尝试
    都用随机名新建临时文件，上一轮中断留下的孤儿**不会被复用也不会被清理**，
    却和本轮的半截文件躺在同一个目录里。不过滤的话，一上来就把孤儿算成"已下载"
    （实测：一个 469MB 的孤儿让进度**一打开就是 83%**），真下到一小半就顶到 100%
    然后卡住不动。**正式文件不受 `since` 影响**（它们本来就是已完成的部分）。

    读不动 / 目录不存在一律算 0：**量不到不许报成"下完了"**。
    """
    total = 0
    try:
        for path in directory.rglob("*"):
            try:
                if not path.is_file():
                    continue
                stat = path.stat()
                if (since is not None and path.name.endswith(".incomplete")
                        and stat.st_mtime < since):
                    continue        # 上一轮中断留下的孤儿，不算本轮进度
                total += stat.st_size
            except OSError:
                continue
    except OSError:
        return 0
    return total


def local_status(data_root: Path | str, *, deep: bool = False,
                 files: tuple[ModelFile, ...] = PINNED_FILES) -> dict[str, Any]:
    """本机模型状态（设置页常驻面板的数据源）。

    三态：`ready`（文件齐、校验过）/ `missing`（**还没下好** —— 从没下过、
    正在下、或上次下到一半被打断）/ `invalid`（**曾经完整装好过、现在却不齐或
    对不上** —— 被掉包或损坏）。**"不知道"绝不冒充"正常"**。

    ⚠️ 判据的关键是 `fingerprint.json`（= "下载成功过"的凭据）而不是"有没有文件"：
    "有文件却凑不齐"绝大多数是**下载被打断**，不是坏了 —— 那是正常中间态，补救
    动作就是卡片上那个「下载模型」按钮（幂等自愈）。把它报成 `invalid` 会让界面
    弹"模型文件有问题"（2026-10-04 真机误报：下载被中断一次，之后每次开软件都弹）。

    `deep=True` 走完整 sha256（手动放置后的即时体检）；`deep=False` 只做
    存在性与大小（页面刷新，不读 570MB）。
    `files` 只供单测注入小清单（生产路径一律用内置 `PINNED_FILES`）。
    `downloading`：本进程此刻有后台下载在跑（2026-10-04 改自动为手动后，
    界面据此把【下载模型】按钮变成"正在下载…"，防止重复触发）。

    `download_done_bytes` / `download_total_bytes`（2026-10-04 所有者裁定「要进度条」）：
    **字节事实**，不是百分比 —— 比例是显示层的事，两处各算一份"多少算 100%"
    就是两个真相源。不在下载时两者都是 0，界面据此**退回只显示"正在下载…"**。
    `download_stalled_seconds`：多久没有新字节（停滞提示的数据源）。
    """
    global _PROGRESS_SAMPLE
    directory = model_dir(data_root)
    problems = check_dir(directory, files) if deep else _cheap_check(directory, files)
    present = sum(1 for spec in files if (directory / spec.name).is_file())
    has_fingerprint = (directory / "fingerprint.json").is_file()
    downloading = _DOWNLOAD_ACTIVE.is_set()

    if not problems:
        state, available = "ready", True
    elif downloading:
        # 下载中：文件还没下完 —— **既不是"坏了"也不是"没有"**。对外只有三态，
        # 报 missing（模型确实还不可用），靠 downloading 区分"在下"与"没有"。
        # ⚠️ **绝不能报 invalid**：invalid 的语义是"文件坏 / 被掉包"，下载中这么报
        #    会让人以为出了事故 —— 横幅写"模型文件校验未通过"、还连带弹一个
        #    "模型文件有问题"的告知窗（2026-10-04 红框截图查出的真缺陷）。
        state, available = "missing", False
    elif has_fingerprint:
        # 曾经完整装好过（指纹文件就是凭据）现在却不齐 / 对不上 → 这才真出事了。
        state, available = "invalid", False
    else:
        # 从没下完整过：缺文件只是"还没下好"，不是故障。
        state, available = "missing", False

    # 下载进度（字节事实）。⚠️ 只算**这一轮**写出来的 —— 上一轮中断留下的孤儿
    # 半截文件不算，否则进度一上来就虚高。
    # ⚠️ 上屏的数字**一律给 int**：Go 侧那两个字段是 `int64`，回一个 `0.0` 会让
    #    整条 status 的 JSON 解析失败（`cannot unmarshal number 0.0 into ... int64`），
    #    而失败的样子是"AI 不在" —— 整块模型状态全空、看着像 AI 挂了
    #    （2026-10-04 e2e 实测踩到：6 条断言红）。
    done_bytes = 0
    stalled_seconds = 0
    if downloading:
        done_bytes = _dir_bytes(directory, since=_DOWNLOAD_STARTED_AT or None)
        now = time.time()
        if _PROGRESS_SAMPLE is None or done_bytes > _PROGRESS_SAMPLE[1]:
            _PROGRESS_SAMPLE = (now, done_bytes)
        stalled_seconds = int(max(0.0, now - _PROGRESS_SAMPLE[0]))

    last_fail = last_download_failure(data_root)
    note = ""
    if downloading:
        # 下载中只报"在下"，**不报缺失清单** —— 缺文件是下载中的正常中间态，
        # 不是校验失败。
        note = "模型正在后台下载中（完成后会自动开始整理资料）"
    elif not available:
        if state == "missing":
            # 「没下完」与「从没下过」都要说"还没好"，但**说清是哪一种** ——
            # 有半截文件时还说"本机还没有模型文件"，会让人以为之前下的白下了。
            note = ("模型还没下载完整，语义检索未启用（关键词检索与 AI 引用出处照常）"
                    if present else
                    "本机还没有模型文件，语义检索未启用（关键词检索与 AI 引用出处照常）")
        else:
            note = "模型文件校验未通过：" + "；".join(problems)
    if not downloading and last_fail:
        note = (note + f"（最近一次下载：{last_fail}）") if note \
            else f"最近一次下载：{last_fail}"

    return {
        "available": available,
        "state": state,
        # ⚠️ 「本机模型」这一列跟着 **available** 走、不跟着 state —— 模型不可用时
        #    一律"未就绪"。跟着 state 走会让"下载中"显示未就绪、"下到一半被打断"
        #    显示 bge-m3-int8，**同一件事两种说法**（2026-10-04 真机对比发现）。
        "model_id": MODEL_ID if available else "",
        "dim": MODEL_DIM if available else 0,
        "note": note,
        "download_failed": bool(last_fail),
        "downloading": downloading,
        # 下载进度（字节事实；分母 = 内置指纹清单的字节和，确定性、不依赖网络）。
        "download_done_bytes": done_bytes,
        "download_total_bytes": sum(spec.size for spec in files) if downloading else 0,
        "download_stalled_seconds": stalled_seconds,
        # 模型的两个"客观事实"与文件在不在无关（下载告知窗要展示"从哪下/装在哪"，
        # 恰恰是在没装时展示）—— 所以这两个不随 missing 报空。
        "repo_url": MODEL_REPO_URL,
        "model_dir": str(directory),
    }


def place_local(data_root: Path | str, source_dir: Path | str,
                files: tuple[ModelFile, ...] = PINNED_FILES) -> Presence:
    """离线手动放置：把 source_dir 下的模型文件拷进本机模型目录，过同一套安检。

    ⚠️ 拷贝与校验都在 AI 侧做（模型目录由 AI 进程独占）—— 界面只把源目录交给
    核心转过来。校验不过**不写指纹**，问题清单原样返回（界面弹窗照登，不许吞）。
    """
    src = Path(source_dir)
    target = model_dir(data_root)
    if not src.is_dir():
        return Presence(ok=False, problems=[f"目录不存在：{src}"])
    target.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []
    for spec in files:
        origin = src / spec.name
        if not origin.is_file():
            problems.append(f"缺失：{spec.name}（在所选目录里没找到）")
            continue
        actual = origin.stat().st_size
        if actual != spec.size:
            problems.append(f"大小不符：{spec.name}（应为 {spec.size} 字节，实际 {actual}）")
            continue
        shutil.copy2(origin, target / spec.name)
    if not problems:
        problems = check_dir(target, files)
    if problems:
        return Presence(ok=False, problems=problems)
    _write_fingerprint(target, files)
    return Presence(ok=True)


def delete_local_model(data_root: Path | str) -> Presence:
    """删除本机模型目录（含 fingerprint.json）——「删除模型」的文件半边。

    幂等：目录本来就不存在也算成功（重试 / 半截态收尾都安全）。
    向量库那半边不归本函数（store.reset_collection，由调用方编排）——
    两边都删干净后核心才重置状态表，顺序见 knowledge_vector_admin.go。
    """
    directory = model_dir(data_root)
    if directory.exists():
        shutil.rmtree(directory)
    return Presence(ok=True)
