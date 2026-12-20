#!/usr/bin/env python3
"""Payloader 种子数据 → SagePT 速查台导入 JSON 一次性转换器（B2，不入产品包）。

输入：Payloader v2.0.1 的 `public-data.json`（约 10MB，本机解包目录）。
输出三份：
  1. 全量导入 JSON —— 给速查台「导入」入口用（reference/generated/，不入库）；
  2. 内置样例 JSON —— go:embed 随核心二进制发布（core/internal/server/payload_samples.json）；
  3. 导入模板 JSON —— 「导入」弹窗的格式样例（scripts/dev/payload_import_template.json）。

归一化口径（设计补章 §7.3.6.2 ②，清单 §三 预授权的"转换时统一归一化"）：
  · 只动**命令文本**（payload 执行步骤 / WAF 变体 / 工具命令），说明性散文一律不动；
  · 目标族默认值原文（整词边界）`target.com`、`192.168.1.100` 与四种显式写法
    （{{K}}/${K}/{K}/%K%，K ∈ 目标族）→ 统一 `{{目标}}`；
  · 条目 extra.default_target 记被替换的最高频原值，界面未填目标时复制回填它
    （字节级还原原文）。攻击者族（LHOST=10.10.14.5 等）与其余 190+ 变量键不动。

许可与出处（R-3）：每份输出与每个条目都带 source=Payloader / license=AGPL-3.0 /
上游 URL——AGPL-3.0 要求分发时保留出处，预置样例与导入数据同责。

用法：.venv/bin/python scripts/dev/convert_payloader.py [public-data.json 路径]
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_INPUT = Path.home() / "Documents/wiki/payloader_unpack/public-data.json"
OUT_FULL = ROOT / "reference/generated/payloader_full_import.json"
OUT_SAMPLE = ROOT / "core/internal/server/payload_samples.json"
OUT_TEMPLATE = ROOT / "scripts/dev/payload_import_template.json"

SOURCE = "Payloader"
SOURCE_VERSION = "2.0.1"
LICENSE = "AGPL-3.0"
UPSTREAM_URL = "https://github.com/3516634930/Payloader"

# 目标族变量键 → 默认值原文（与 Payloader 应用内变量表一致；只归一化这一族）。
TARGET_DEFAULTS = {
    "TARGET": "target.com",
    "TARGET_DOMAIN": "target.com",
    "HOST_HEADER": "target.com",
    "TARGET_IP": "192.168.1.100",
}
# 整词边界替换：两侧不能是字母/数字/下划线（https://target.com 的 `//`、
# `target.com.evil.jp` 的 `.` 都算边界——重绑定型载荷里替换成语义仍成立）。
# example.com 同属目标样例域（admin@example.com → admin@{{目标}} 语义不变）。
_LITERAL_RES = [
    (val, re.compile(r"(?<![A-Za-z0-9_])" + re.escape(val) + r"(?![A-Za-z0-9_])"))
    for val in ("target.com", "192.168.1.100", "example.com")
]
# 裸词占位约定：`nmap target` / `nmap -sT target_ip`（全库 529+55 处）。
# 前面不能是字母/数字/下划线/连字符——排除 `--target=` 旗标位与 `evil-target.com`
# 连字域名（实测各 12 处，误伤会把旗标名改成目标值）。
_BARE_RES = [
    (val, re.compile(r"(?<![A-Za-z0-9_-])" + re.escape(val) + r"(?![A-Za-z0-9_])"))
    for val in ("target", "target_ip")
]
# 四种显式写法（{{K}} 必须先于裸 {K} 处理，否则内层会先被吃掉）。
_EXPLICIT_RES = [
    re.compile(r"\{\{\s*(TARGET|TARGET_DOMAIN|TARGET_IP|HOST_HEADER)\s*\}\}"),
    re.compile(r"\$\{\s*(TARGET|TARGET_DOMAIN|TARGET_IP|HOST_HEADER)\s*\}"),
    re.compile(r"\{\s*(TARGET|TARGET_DOMAIN|TARGET_IP|HOST_HEADER)\s*\}"),
    re.compile(r"%(TARGET|TARGET_DOMAIN|TARGET_IP|HOST_HEADER)%"),
]

#: 预置样例清单（装上即有东西，照 SeedPresetSkills 先例；覆盖主要漏洞类型与常用工具）。
SAMPLE_PAYLOAD_IDS = [
    "sqli-mysql-basic", "sqli-boolean-blind", "sqli-time-mysql", "sqli-union-query",
    "xss-reflected", "xss-stored", "xss-dom", "xss-csp-bypass",
    "ssrf-basic", "ssrf-cloud-aws",
    "rce-command-injection", "rce-php", "rce-file-upload",
    "lfi-basic-marker-read-boundary", "ssti-jinja2",
    "xxe-basic", "xxe-oob", "csrf-basic", "cors-credentialed-read-boundary",
    "jwt-none-algorithm-rejection", "redirect-basic", "biz-idor",
    "websocket-cross-origin-boundary", "server-prototype-pollution-boundary",
    "log4j-message-lookup-policy-boundary", "thinkphp-rce",
    "fastjson-autotype-policy-boundary",
    "pass-the-hash", "lateral-smbexec", "file-upload-extension-normalization",
]
SAMPLE_TOOL_IDS = [
    "nmap", "sqlmap", "nuclei", "hydra", "john", "hashcat",
    "gobuster", "ffuf", "nikto", "impacket", "mimikatz-tool", "nc-reverse",
]


def zh(v):
    """{zh, en} → zh；纯字符串原样；空/缺 → ''。"""
    if isinstance(v, dict):
        return v.get("zh") or ""
    return v if isinstance(v, str) else ""


def normalize_command(text: str) -> tuple[str, Counter]:
    """命令文本归一化：目标族默认值/裸词/显式写法 → {{目标}}。

    返回 (新文本, 被替换原值计数)——计数用于挑该条目的 default_target。
    """
    hits: Counter = Counter()
    out = text
    for val, pat in _LITERAL_RES:
        n = len(pat.findall(out))
        if n:
            hits[val] += n
            out = pat.sub("{{目标}}", out)
    for pat in _EXPLICIT_RES:
        for m in pat.findall(out):
            hits[TARGET_DEFAULTS[m]] += 1
        out = pat.sub("{{目标}}", out)
    for val, pat in _BARE_RES:
        n = len(pat.findall(out))
        if n:
            hits[val] += n
            out = pat.sub("{{目标}}", out)
    return out, hits


def platform_union(values) -> str:
    """步骤级 platform 汇总成条目级：有 all 记 all，否则去重逗号连。"""
    vals = {v for v in values if isinstance(v, str) and v}
    if not vals:
        return ""
    if "all" in vals:
        return "all"
    return ",".join(sorted(vals))


def convert_payload(p: dict) -> dict:
    steps = []
    plat_vals, hit_counter = [], Counter()
    for ex in p.get("execution", []):
        cmd, hits = normalize_command(zh(ex.get("command")))
        hit_counter += hits
        plat_vals.append(ex.get("platform"))
        steps.append({
            "title": zh(ex.get("title")),
            "command": cmd,
            "description": zh(ex.get("description")),
            "platform": zh(ex.get("platform")),
            "requires_admin": bool(ex.get("requiresAdmin")),
            "breakdown": [
                {"part": b.get("part"), "explanation": zh(b.get("explanation")),
                 "type": b.get("type")}
                for b in ex.get("syntaxBreakdown", [])
            ],
        })
    waf = []
    for wb in p.get("wafBypass", []):
        cmd, hits = normalize_command(zh(wb.get("command")))
        hit_counter += hits
        plat_vals.append(wb.get("platform"))
        waf.append({
            "title": zh(wb.get("title")),
            "command": cmd,
            "description": zh(wb.get("description")),
            "platform": zh(wb.get("platform")),
        })
    tutorial = p.get("tutorial") or {}
    # content = 普通模式正文（步骤标题 + 命令），列表搜索与 B3 投影都吃这一列。
    content = "\n\n".join(f"{s['title']}\n{s['command']}" for s in steps if s["command"])
    return {
        "external_id": p["id"],
        "title": zh(p.get("name")),
        "category": zh(p.get("category")),
        "subcategory": zh(p.get("subCategory")),
        "tags": [zh(t) for t in p.get("tags", []) if zh(t)],
        "platform": platform_union(plat_vals),
        "difficulty": zh(tutorial.get("difficulty")),
        "content": content,
        "waf_variants": waf,
        "extra": {
            "description": zh(p.get("description")),
            "prerequisites": [zh(x) for x in p.get("prerequisites", []) if zh(x)],
            "execution": steps,
            "analysis": zh(p.get("analysis")),
            "opsec_tips": [zh(x) for x in p.get("opsecTips", []) if zh(x)],
            "attack_chain": [
                {"title": zh(a.get("title")), "description": zh(a.get("description"))}
                for a in p.get("attackChain", [])
            ],
            "tutorial": {
                "overview": zh(tutorial.get("overview")),
                "vulnerability": zh(tutorial.get("vulnerability")),
                "exploitation": zh(tutorial.get("exploitation")),
                "mitigation": zh(tutorial.get("mitigation")),
            },
            "default_target": hit_counter.most_common(1)[0][0] if hit_counter else "",
            "source": SOURCE,
            "license": LICENSE,
            "upstream_url": UPSTREAM_URL,
        },
    }


def convert_tool(t: dict) -> dict:
    cmds, plat_vals, hit_counter = [], [], Counter()
    for c in t.get("commands", []):
        cmd, hits = normalize_command(zh(c.get("command")))
        hit_counter += hits
        plat_vals.append(c.get("platform"))
        cmds.append({
            "title": zh(c.get("name")),
            "command": cmd,
            "description": zh(c.get("description")),
            "platform": zh(c.get("platform")),
            "breakdown": [
                {"part": b.get("part"), "explanation": zh(b.get("explanation")),
                 "type": b.get("type")}
                for b in c.get("syntaxBreakdown", [])
            ],
        })
    refs = []
    if t.get("externalUrl"):
        refs.append({"title": "上游项目", "url": t["externalUrl"]})
    for r in t.get("references", []):
        if isinstance(r, str):
            if r:
                refs.append({"title": r, "url": ""})
            continue
        title = zh(r.get("name")) or zh(r.get("title"))
        url = r.get("url") or ""
        if url:
            refs.append({"title": title, "url": url})
    return {
        "external_id": t["id"],
        "tool_name": zh(t.get("name")),
        "category": zh(t.get("category")),
        "platform": platform_union(plat_vals),
        "install": zh(t.get("installation")),
        "commands": cmds,
        "refs": refs,
        "extra": {
            "description": zh(t.get("description")),
            "default_target": hit_counter.most_common(1)[0][0] if hit_counter else "",
            "source": SOURCE,
            "license": LICENSE,
            "upstream_url": UPSTREAM_URL,
        },
    }


def main() -> int:
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_INPUT
    if not src.exists():
        print(f"找不到输入数据：{src}\n"
              "请先解包 Payloader 客户端（public-data.json），或把路径作为参数传入。")
        return 2
    data = json.loads(src.read_text(encoding="utf-8"))

    payloads = [convert_payload(p) for p in data["payloads"]]
    tools = [convert_tool(t) for t in data["tools"]]

    counts = {
        "payloads": len(payloads),
        "tools": len(tools),
        "tool_commands": sum(len(t["commands"]) for t in tools),
        "waf_variants": sum(len(p["waf_variants"]) for p in payloads),
        "execution_steps": sum(len(p["extra"]["execution"]) for p in payloads),
    }
    meta = {
        "source": SOURCE, "source_version": SOURCE_VERSION, "license": LICENSE,
        "upstream_url": UPSTREAM_URL,
        "exported_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "counts": counts,
    }

    full = {"meta": meta, "payloads": payloads, "tools": tools}
    OUT_FULL.parent.mkdir(parents=True, exist_ok=True)
    OUT_FULL.write_text(json.dumps(full, ensure_ascii=False, indent=1), encoding="utf-8")

    by_id = {p["external_id"]: p for p in payloads}
    missing = [i for i in SAMPLE_PAYLOAD_IDS if i not in by_id]
    if missing:
        print(f"⚠️ 样例清单里有 {len(missing)} 个 id 不存在：{missing}")
        return 2
    samples = {
        "meta": {**meta, "kind": "samples"},
        "payloads": [by_id[i] for i in SAMPLE_PAYLOAD_IDS],
        "tools": [t for t in tools if t["external_id"] in SAMPLE_TOOL_IDS],
    }
    OUT_SAMPLE.write_text(json.dumps(samples, ensure_ascii=False, indent=1),
                          encoding="utf-8")

    template = {
        "meta": {"source": SOURCE, "source_version": "x.y.z", "license": LICENSE,
                 "upstream_url": UPSTREAM_URL,
                 "_说明": "导入 JSON 的最小结构样例：payloads / tools 数组，字段见两条示例"},
        "payloads": [by_id["sqli-mysql-basic"]],
        "tools": [t for t in tools if t["external_id"] == "nmap"],
    }
    OUT_TEMPLATE.write_text(json.dumps(template, ensure_ascii=False, indent=1),
                            encoding="utf-8")

    sample_counts = {
        "payloads": len(samples["payloads"]),
        "tools": len(samples["tools"]),
    }
    print(f"全量：{OUT_FULL}（{OUT_FULL.stat().st_size >> 20}MB）{counts}")
    print(f"样例：{OUT_SAMPLE}（{OUT_SAMPLE.stat().st_size >> 10}KB）{sample_counts}")
    print(f"模板：{OUT_TEMPLATE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
