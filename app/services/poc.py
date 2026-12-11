"""POC 库抽屉 —— 检测规则的登记与查看。

对应设计方案 §3.8 的「安全项目 · 漏洞中心」里的 **POC 库**（§6.2.5 明确：
**在漏洞中心内，不独立成导航**），主要 Core 模块 `vulnerability/` `executor/`。

## 这个抽屉现在能做什么、不能做什么（如实写明）

- ✅ **登记**（`install`）与**查看**（`pocs` / `types`）。
- ❌ **执行还没有** —— "让扫描任务自己扫出漏洞"是 T-07-B。
  界面上对应的地方如实显示"还不能跑"，**不假装点了会有结果**。

## POC 是全局的

`pocs` 表没有 `project_id`：一条检测规则不该绑定某个项目 ——
同一条 POC 在任何项目里都能用。所以本抽屉的方法**没有 project 参数**。

## 为什么没有 `detail`

设计 §8.1 给 `PocService` 定的方法只有 `ListPocs` / `InstallPoc` / `VerifyBatch`
—— **没有 `GetPoc`**。所以定义（YAML）必须由**列表**带回来，界面拿列表行里的
`definition` 展开详情即可，不另开一个接口（多一个接口就多一处会不同步的真相）。
"""

from __future__ import annotations

from typing import Any

from .base import Service


class PocService(Service):
    """POC 库抽屉。"""

    def types(self) -> list[str]:
        """POC 类型的**显示名**（筛选下拉的选项来源）。

        产品定义，不随后端数据变化 —— 与 `provider.pocs()` 返回行里的 `type`
        是同一套显示名（翻译只有一份：`mapping.POC_TYPE`）。
        """
        return self.provider.poc_types()

    def pocs(
        self,
        *,
        keyword: str = "",
        type: str = "",
        severity: str = "",
    ) -> list[dict[str, Any]]:
        """POC 列表。三个筛选参数是**长期契约**（接入后直接变成后端查询条件）。"""
        return self.provider.pocs(keyword=keyword, type=type, severity=severity)

    # ------------------------------------------------------------------ 写
    def install(
        self,
        *,
        name: str,
        poc_type: str,
        definition: str = "",
        template_path: str = "",
        cve_id: str = "",
        severity: str = "",
        scope_ports: list[int] | None = None,
        tags: list[str] | None = None,
    ) -> Any:
        """登记一条 POC。类型与"必须有内容"由**核心**单点校验。

        ⚠️ **没有 `sha256` 参数**：哈希由核心算（见 `commands.install_poc`）。
        """
        # 局部导入：服务层与命令层互相引用，顶部导入会成环（与 `vuln.py` 同一做法）。
        from ..infrastructure import commands as command_layer

        return command_layer.current().install_poc(
            name=name,
            poc_type=poc_type,
            definition=definition,
            template_path=template_path,
            cve_id=cve_id,
            severity=severity,
            scope_ports=scope_ports,
            tags=tags,
        )

    def import_presets(self) -> Any:
        """导入**随程序发布**的预置规则（漏洞中心 → POC 库的入口）。

        幂等：已存在的算「跳过」。**没有参数**是有意的 ——
        导入的就是"程序自带的这一套"，没有可选项；将来要支持"选一部分"
        时再加参数（现在加等于提前设计）。
        """
        from ..infrastructure import commands as command_layer

        return command_layer.current().import_preset_pocs()

    def delete_poc(self, *, poc_id: str) -> Any:
        """删除一条 POC（**不可逆**）。

        ⚠️ 预置与自建**一视同仁**（需求 F4：不做任何保护性锁定）——
        所以这个方法没有"是不是预置"的分支；界面只负责**删之前问一句**。
        """
        from ..infrastructure import commands as command_layer

        return command_layer.current().delete_poc(poc_id=poc_id)
