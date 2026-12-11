"""核心配置项的跨语言契约（★ 2026-10-13「默认 User-Agent」第一批）。

⚠️ **为什么必须有这组断言**：键名与出厂默认值在**两种语言里各写一次** ——
Go 侧 `core/internal/executor/executor.go`、Python 侧 `app/core/core_settings.py`。
两边漂了**不会报任何错**，症状只是：

- 键名不一致 → 界面写的键核心不认 → **改了不生效**（且没有任何提示）；
- 默认值不一致 → 界面显示"出厂默认"与核心实际在用的对不上（**看着是默认其实不是**）。

这类"静默不一致"只有断言挡得住 —— 所以这里**直接读 Go 源码比对字面量**，
不做任何间接推导（间接推导会随注释、格式变动而悄悄失效）。
"""

from __future__ import annotations

import pathlib
import unittest

from app.core import core_settings

_CORE_GO = (
    pathlib.Path(__file__).resolve().parents[2]
    / "core"
    / "internal"
    / "executor"
    / "executor.go"
)


class CoreSettingsContractTest(unittest.TestCase):
    def setUp(self) -> None:
        self.src = _CORE_GO.read_text(encoding="utf-8")

    def test_user_agent_key_matches_core_contract(self) -> None:
        self.assertIn(
            f'const SettingKeyUserAgent = "{core_settings.KEY_USER_AGENT}"',
            self.src,
            "Python 的 KEY_USER_AGENT 与核心 SettingKeyUserAgent 不一致 —— "
            "界面写的键核心读不到，症状是「改了不生效」且不报错",
        )

    def test_user_agent_default_matches_core_contract(self) -> None:
        self.assertIn(
            f'const HttpUserAgent = "{core_settings.DEFAULT_USER_AGENT}"',
            self.src,
            "Python 的 DEFAULT_USER_AGENT 与核心 HttpUserAgent 不一致 —— "
            "界面显示的出厂默认值会与核心实际在用的对不上",
        )

    def test_defaults_table_covers_every_declared_key(self) -> None:
        """每个声明的键都要有出厂默认值 —— 否则界面在"没设过"时会摆出一个空框。"""
        declared = [
            name
            for name, value in vars(core_settings).items()
            if name.startswith("KEY_") and isinstance(value, str)
        ]
        self.assertTrue(declared, "至少要声明一个 KEY_* 常量")
        for name in sorted(declared):
            key = getattr(core_settings, name)
            self.assertIn(key, core_settings.DEFAULTS, f"{name}（{key}）没有出厂默认值")

    # ------------------------------------------------------------------
    # 「默认协议」（★ 2026-10-13 第二批）
    #
    # ⚠️ 这一项比 User-Agent 多一层契约：**可选值的代号**也要两端一致 ——
    #    界面把代号写进核心，核心拿代号决定协议顺序。漂了同样**不报错**，
    #    只是"选了 HTTP 优先"却仍按 HTTPS 优先跑 —— 只有真机扫描才看得出来。
    # ------------------------------------------------------------------
    def test_protocol_key_matches_core_contract(self) -> None:
        self.assertRegex(
            self.src,
            rf"SettingKeyProtocol\s*=\s*\"{core_settings.KEY_PROTOCOL}\"",
            "Python 的 KEY_PROTOCOL 与核心 SettingKeyProtocol 不一致 —— "
            "界面写的键核心读不到，症状是「改了不生效」且不报错",
        )

    def test_protocol_default_matches_core_contract(self) -> None:
        """出厂默认必须**逐字等于核心的写死顺序**（改造前的行为）。"""
        self.assertRegex(
            self.src,
            rf"ProtocolHttpsFirst\s*=\s*\"{core_settings.DEFAULT_PROTOCOL}\"",
            "Python 的 DEFAULT_PROTOCOL 与核心 ProtocolHttpsFirst 不一致 —— "
            "界面显示的出厂默认会与核心实际在用的对不上",
        )

    def test_every_protocol_choice_code_exists_in_core(self) -> None:
        """下拉里每个代号都必须在核心里有对应常量 —— 否则选了它等于选了出厂默认。"""
        for code, label in core_settings.PROTOCOL_CHOICES:
            self.assertRegex(
                self.src,
                rf"Protocol\w+\s*=\s*\"{code}\"",
                f"核心没有与代号 {code!r}（界面标签「{label}」）对应的常量 —— "
                "选了这一档会被核心当成不认识的值、静默回落到出厂默认",
            )

    def test_choices_only_reference_declared_keys(self) -> None:
        for key in core_settings.CHOICES:
            self.assertIn(key, core_settings.DEFAULTS, f"{key} 声明了可选值但不是已知的键")

    # ------------------------------------------------------------------
    # 「定时维护」开关（★ 2026-10-25）：Go 侧常量在 server/maintenance.go
    # （不在 executor.go），扫描范围单独指过去 —— 两端键名漂了同样
    # 「改了不生效」且不报错。
    # ------------------------------------------------------------------
    _MAINT_GO = (
        pathlib.Path(__file__).resolve().parents[2]
        / "core"
        / "internal"
        / "server"
        / "maintenance.go"
    )

    def test_maintenance_keys_match_core_contract(self) -> None:
        src = self._MAINT_GO.read_text(encoding="utf-8")
        for const, key in (
            ("SettingKeyBackupAutoEnabled", core_settings.KEY_BACKUP_AUTO_ENABLED),
            ("SettingKeyBackupAutoLastRun", core_settings.RUN_KEY_BACKUP_AUTO_LAST_RUN),
            ("SettingKeyCleanupRuntimeEnabled", core_settings.KEY_CLEANUP_RUNTIME_ENABLED),
        ):
            self.assertIn(
                f'{const} = "{key}"',
                src,
                f"Python 的 {key} 与核心 {const} 不一致 —— "
                "定时维护读不到界面写的值，症状是「改了不生效」且不报错",
            )

    def test_last_run_is_bookkeeping_not_config(self) -> None:
        """运行账目（last_run）不许进出厂默认表 —— 它不是可配置项，
        进了就会出现在恢复默认的白名单里（账目被重置 = 节流失效）。"""
        self.assertNotIn(core_settings.RUN_KEY_BACKUP_AUTO_LAST_RUN, core_settings.DEFAULTS)

    def test_each_keys_default_is_one_of_its_choices(self) -> None:
        """有下拉的键，出厂默认**必须在选项里** —— 否则"没设过"时下拉摆不上那一档。"""
        for key, choices in core_settings.CHOICES.items():
            codes = [code for code, _label in choices]
            self.assertIn(
                core_settings.default_of(key),
                codes,
                f"{key} 的出厂默认不在它的选项里 —— 下拉会摆不上（界面露馅）",
            )

    def test_protocol_choices_have_no_duplicate_codes(self) -> None:
        codes = [code for code, _label in core_settings.PROTOCOL_CHOICES]
        self.assertEqual(len(codes), len(set(codes)), "可选值的代号重复了")

    def test_restart_notice_says_restart(self) -> None:
        """如实性：生效说明必须写明"重启" —— 不许含糊成"改完生效"。"""
        self.assertIn("重启", core_settings.RESTART_NOTICE)

    # ------------------------------------------------------------------
    # 「全平台速率上限」（★ 2026-10-13 第四批：限速接真）
    #
    # ⚠️ 这一项比前两项多一层**语义契约**：界面上的 `0` 表示**关闭限速**，
    #    而限速器内部 `rate <= 0` 表示**全禁**（一张包都发不出去）—— 正好相反。
    #    这层转换写在 `executor.RateLimitGate` 一处；漂了的症状是
    #    "使用者关掉了限速，结果全平台发不出包"，且**只有真机扫描才看得出来**。
    # ------------------------------------------------------------------
    def test_rate_global_key_matches_core_contract(self) -> None:
        self.assertRegex(
            self.src,
            rf"SettingKeyRateGlobal\s*=\s*\"{core_settings.KEY_RATE_GLOBAL}\"",
            "Python 的 KEY_RATE_GLOBAL 与核心 SettingKeyRateGlobal 不一致 —— "
            "界面写的键核心读不到，症状是「改了不生效」且不报错",
        )

    def test_rate_global_default_matches_core_contract(self) -> None:
        """出厂默认必须**同值**（界面显示 500、核心也按 500 装配）。"""
        self.assertRegex(
            self.src,
            rf"RateGlobalDefault\s*=\s*{core_settings.DEFAULT_RATE_GLOBAL}\b",
            "Python 的 DEFAULT_RATE_GLOBAL 与核心 RateGlobalDefault 不一致 —— "
            "界面显示的出厂默认会与核心实际在用的对不上",
        )

    def test_rate_off_value_is_zero_and_is_not_the_default(self) -> None:
        """`0` = 关闭限速，且**不许等于出厂默认** —— 否则"没设过"就成了"关掉了限速"。"""
        self.assertEqual(core_settings.RATE_OFF, "0")
        self.assertNotEqual(
            core_settings.RATE_OFF, core_settings.DEFAULT_RATE_GLOBAL,
            "关闭值不能等于出厂默认值 —— 那会让'没设过'被当成'关掉了限速'",
        )

    def test_rate_validation_rejects_what_core_cannot_parse(self) -> None:
        """校验必须挡得住"界面收下、核心不认"的值（否则静默漂移成出厂默认）。

        ⚠️ 尤其要挡住**全角数字**：Python 的 `isdigit()` 对它们返回 True，
        而 Go 的 `strconv.Atoi` 会失败 —— 正好落进"界面显示 A、核心实际用 B"那一族。
        """
        key = core_settings.KEY_RATE_GLOBAL
        for bad in ["", " ", "abc", "-1", "1.5", "１２３", "5e2", "500/s",
                    str(core_settings.RATE_MAX + 1)]:
            self.assertIsNotNone(core_settings.validate(key, bad),
                                 f"{bad!r} 应被拒绝（核心不认 / 会静默漂移）")
        for good in [core_settings.RATE_OFF, "1", core_settings.DEFAULT_RATE_GLOBAL,
                     str(core_settings.RATE_MAX), " 500 "]:
            self.assertIsNone(core_settings.validate(key, good),
                              f"{good!r} 应通过校验")

    def test_validation_is_no_op_for_other_keys(self) -> None:
        """没写校验规则的键**不许**被别的键的规则误伤（自由文本项照旧）。"""
        self.assertIsNone(
            core_settings.validate(core_settings.KEY_USER_AGENT, "任意一段自由文本 / 带空格"))

    # ------------------------------------------------------------------
    # 「扫描参数批」（★ 2026-10-25）：并发档位 / 拨号超时 / 默认端口范围。
    #
    # 三项与 User-Agent 同族（键名+出厂默认两端逐字一致），其中并发与拨号超时
    # 还多一层**档位契约**：界面下拉的每一档都必须在核心白名单里有对应值 ——
    # 少一档的症状是"选了它被核心当成认不出、静默回落出厂默认"，不报错。
    # 端口范围另有一层**语法契约**（一份语法、两个实现），钉在 Go/Python
    # 各自的单测里；这里钉键名与出厂默认的字符串表示。
    # ------------------------------------------------------------------
    def test_scan_settings_keys_match_core_contract(self) -> None:
        for const, key in (
            ("SettingKeyConcurrency", core_settings.KEY_CONCURRENCY),
            ("SettingKeyDialTimeout", core_settings.KEY_DIAL_TIMEOUT),
            ("SettingKeyPortsDefault", core_settings.KEY_PORTS_DEFAULT),
        ):
            self.assertRegex(
                self.src,
                rf'{const}\s*=\s*"{key}"',
                f"Python 的 {key} 与核心 {const} 不一致 —— "
                "界面写的键核心读不到，症状是「改了不生效」且不报错",
            )

    def test_scan_settings_defaults_match_core_contract(self) -> None:
        self.assertRegex(
            self.src,
            rf"defaultWorkers\s*=\s*{core_settings.DEFAULT_CONCURRENCY}\b",
            "Python 的 DEFAULT_CONCURRENCY 与核心 defaultWorkers 不一致",
        )
        self.assertRegex(
            self.src,
            rf"defaultDialTimeout\s*=\s*{core_settings.DEFAULT_DIAL_TIMEOUT} \* time\.Second",
            "Python 的 DEFAULT_DIAL_TIMEOUT 与核心 defaultDialTimeout 不一致",
        )
        self.assertRegex(
            self.src,
            rf'DefaultPortsSpec\s*=\s*"{core_settings.DEFAULT_PORTS_DEFAULT}"',
            "Python 的 DEFAULT_PORTS_DEFAULT 与核心 DefaultPortsSpec 不一致 —— "
            "界面显示的出厂默认端口集会与核心实际在用的对不上",
        )

    def test_every_concurrency_choice_exists_in_core_whitelist(self) -> None:
        for code, label in core_settings.CONCURRENCY_CHOICES:
            self.assertRegex(
                self.src,
                rf"\b{code}:\s*true",
                f"核心并发白名单（concurrencyTiers）没有档位 {code}（界面标签「{label}」）—— "
                "选了这一档会被核心当成认不出、静默回落出厂默认",
            )

    def test_every_dial_timeout_choice_exists_in_core_whitelist(self) -> None:
        for code, label in core_settings.DIAL_TIMEOUT_CHOICES:
            self.assertRegex(
                self.src,
                rf"\b{code}:\s*true",
                f"核心拨号超时白名单（dialTimeoutTiers）没有档位 {code}（界面标签「{label}」）",
            )

    # ------------------------------------------------------------------
    # 「默认端口范围」的写入校验（★ 2026-10-25）：端口清单是自由文本，
    # 必须在**唯一的写入入口**上挡住核心解析器不认的写法 —— 否则写坏静默
    # 回落出厂默认，与"写对生效"无法区分。
    # ------------------------------------------------------------------
    def test_ports_default_validation_mirrors_core_parser(self) -> None:
        key = core_settings.KEY_PORTS_DEFAULT
        for bad in ["0", "65536", "abc", "８０", "80-", "-80", "80,,443",
                    "9000-8000", "80;443", "8000-9000-10000"]:
            self.assertIsNotNone(core_settings.validate(key, bad),
                                 f"{bad!r} 应被拒绝（核心解析器不认）")
        for good in [core_settings.DEFAULT_PORTS_DEFAULT, "80", "443,80",
                     "8000-8100", " 80 , 443 ", "80，443", "1-65535", ""]:
            self.assertIsNone(core_settings.validate(key, good),
                              f"{good!r} 应通过校验（空串 = 跟随出厂默认）")

    def test_ports_spec_parser_dedupes_and_sorts(self) -> None:
        ports, reason = core_settings.parse_ports_spec("443,80,443,8000-8002")
        self.assertEqual(reason, "")
        self.assertEqual(ports, [80, 443, 8000, 8001, 8002])
        empty, reason = core_settings.parse_ports_spec("")
        self.assertEqual((empty, reason), ([], ""), "空串 = 没设过，不是 0 个端口")


if __name__ == "__main__":
    unittest.main()
