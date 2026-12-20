"""ai · SagePT 的 Python 智能层（"想得清楚"）。

依据：设计方案 V6.2 §3.7.3（内部分层）、§8.2（Go Core ↔ Python AI）。

## 本批次（P0-1「模型端点」）落地了什么

只落地整条链路里最靠下的一段：

    configs/ai.default.json  →  ai/core/config.py      （端点配置）
    data/runtime/ai.key      →  ai/core/credentials.py （密钥，0600）
                               ai/llm/                 （模型适配：OpenAI 兼容 + Anthropic）

**没有**落地的东西，不要以为已经有了：

- 向量检索 / RAG（`ai/rag/` `ai/embedding/` `ai/rerank/`）—— 未建
  （报告「修复建议 / 漏洞原理 / 引用来源」三章节在等它们，属知识库二批）
- 技能派生目录（`ai/skills/`）—— 未建（技能定义在核心侧，AI 层按需读）

> ⚠️ 上面这段随 `ai/` 推进更新过：早先它还写着"会话编排 / Agent 循环 /
> 专线 / 提示注入防护都未建"，那几项已分别随第六批、智能体批、P1-2 专线批落地；
> `ai/retrieval/` 也已于 2026-10-02 建（只装本机知识库的关键字检索）。

即：**现在能把话说给模型、能把回复收回来，但还没有人替用户组织这场对话。**
对话编排是下一批（见 `docs/development/SagePT_AI对话模块合并落地方案_V1.0.md` 的双栏清单）。
"""

from __future__ import annotations

__all__ = ["__version__"]

# 与设计方案 §3.9 的版本口径一致；`ai/` 独立于 core 的版本号演进。
__version__ = "0.1.0-p0-1"
