"""AI 层的错误模型。

## 为什么每条错误都带 `what_i_was_doing`

项目硬约定：**共用错误码文案必须带"想做什么"**。
用户看到"连接失败"没有用；看到"想调用模型服务（https://api.openai.com/v1）时连接失败"
才知道该去查什么 —— 是网线断了、是代理拦了、还是 base_url 填错了。

## 为什么要分类，而不是一个 Exception 打天下

分类的唯一目的是让**上层能据此决定重试策略**：

| 错误 | 重试有意义吗 |
|---|---|
| `TransportError`（连不上 / 读超时） | ✅ 有意义 —— 网络抖一下就过去了 |
| `RateLimitError`（429） | ✅ 有意义，但要**退避**后再试 |
| `ProviderError`（5xx） | ⚠️ 看情况 —— 服务端自己挂了，试几次可以 |
| `AuthError`（401 / 403） | ❌ 没有 —— 密钥错了，重试一万次还是错 |
| `ConfigError` / `CredentialError` | ❌ 没有 —— 配置问题，得人去改 |
| `ProtocolError`（响应格式看不懂） | ❌ 没有 —— 多半是 base_url 指到了不是模型服务的地方 |

把这些判断塞进错误字符串里，上层就只能靠 `"401" in str(e)` 猜 —— 这是本项目
最忌讳的那类写法（"能猜对"和"不会猜错"是两件事）。
"""

from __future__ import annotations


class AIError(Exception):
    """AI 层所有错误的基类。

    三个字段缺一不可：
    - `code`：给程序看的稳定标识（界面上要按它查文案表，别拿 message 做判断）
    - `message`：给人看的原因
    - `what_i_was_doing`：**给人看的上下文** —— 出错那一刻正在做什么
    """

    code: str = "AI_ERROR"
    retryable: bool = False

    def __init__(self, message: str, *, what_i_was_doing: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.what_i_was_doing = what_i_was_doing

    def __str__(self) -> str:
        if self.what_i_was_doing:
            return f"{self.message}（想{self.what_i_was_doing}）"
        return self.message


class ConfigError(AIError):
    """端点配置有问题：文件缺失、字段缺失、取值不合法。"""

    code = "AI_CONFIG_INVALID"


class CredentialError(AIError):
    """拿不到模型服务的密钥。

    ⚠️ 注意：`message` 里**永远不许出现密钥本身**（哪怕是前几位）。
    这条不是洁癖 —— 错误信息会进日志、进界面提示条、进审计，一条都不能漏。
    """

    code = "AI_CREDENTIAL_MISSING"


class TransportError(AIError):
    """网络层失败：连不上、超时、TLS 握手失败。"""

    code = "AI_TRANSPORT_FAILED"
    retryable = True


class AuthError(AIError):
    """密钥被拒绝（401 / 403）。"""

    code = "AI_AUTH_REJECTED"


class RateLimitError(AIError):
    """被限流（429）。"""

    code = "AI_RATE_LIMITED"
    retryable = True


class ProviderError(AIError):
    """模型服务认为**这次请求**不合法（4xx）。

    典型原因：模型名写错、`base_url` 少了版本段、参数超出该模型的范围。
    ⚠️ 不可重试 —— 同一份请求再发一次，结果还是一样。
    """

    code = "AI_PROVIDER_ERROR"


class ServerError(AIError):
    """模型服务自己出问题了（5xx）。

    与 `ProviderError` 分开，唯一理由就是**重试策略不同**：
    服务端 502 抖一下是常态，退避后重试往往就好了；4xx 重试没有意义。
    """

    code = "AI_SERVER_ERROR"
    retryable = True


class ProtocolError(AIError):
    """响应格式不符合预期 —— 多半是 `base_url` 指向了不是模型服务的地方。"""

    code = "AI_PROTOCOL_UNEXPECTED"
