"""界面偏好（`app/core/prefs.py`）边界行为的单测（★ 2026-10-26 补）。

此前这一层只有 `audit_ui` 的界面级断言守着，没有直接单测 —— 而它的边界
全是"悄悄错"型：坏值回落默认、空名拒绝、通知坏值宁可多提示。
本文件把每条边界钉成用例；跑法与本目录其它用例相同：

    .venv/bin/python -m unittest discover -s tests/unit -t .

⚠️ 全程**不碰真实偏好文件**：`config.CONFIG_DIR` / `config.PREFS_FILE` 被
换到临时目录（`prefs` 在调用点读模块属性，monkeypatch 可达）。
每次文件手术（绕过 `save()` 手写文件）后必须 `prefs.refresh()` ——
那是热路径缓存的既定契约（外部直接改文件必须手动失效缓存）。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.core import config
from app.core import prefs


class PrefsTestCase(unittest.TestCase):
    """公共夹具：临时偏好文件 + 缓存复位。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self._orig_dir, self._orig_file = config.CONFIG_DIR, config.PREFS_FILE
        config.CONFIG_DIR = root / ".config"
        config.PREFS_FILE = config.CONFIG_DIR / "preferences.json"
        self.addCleanup(self._restore)
        prefs.refresh()
        self.addCleanup(prefs.refresh)

    def _restore(self) -> None:
        config.CONFIG_DIR, config.PREFS_FILE = self._orig_dir, self._orig_file

    # ---- 手段 -------------------------------------------------------
    def write_raw(self, data: dict) -> None:
        """绕过 `save()` 直接写文件（模拟"手改坏了"与旧版本残留）。"""
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        config.PREFS_FILE.write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8")
        prefs.refresh()


class TestLoadAndSave(PrefsTestCase):
    def test_load_missing_file_returns_empty(self) -> None:
        self.assertEqual(prefs.load(), {})

    def test_load_corrupt_file_returns_empty(self) -> None:
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        config.PREFS_FILE.write_text("{not json", encoding="utf-8")
        prefs.refresh()
        self.assertEqual(prefs.load(), {})

    def test_load_non_dict_returns_empty(self) -> None:
        self.write_raw(["not", "a", "dict"])
        self.assertEqual(prefs.load(), {})

    def test_save_then_load_roundtrip(self) -> None:
        self.assertTrue(prefs.save(prefs.UI_DENSITY, "compact"))
        self.assertEqual(prefs.load()[prefs.UI_DENSITY], "compact")
        # 热路径读取也要立刻看到新值（save 内部必须失效缓存）
        self.assertEqual(prefs.ui_density(), "compact")

    def test_clear_table_column_widths_only_removes_target_table(self) -> None:
        self.assertTrue(prefs.set_table_column_widths("任务记录", {"project": 200}))
        self.assertTrue(prefs.set_table_column_widths("资产台账", {"name": 300}))
        self.assertTrue(prefs.clear_table_column_widths("任务记录"))
        self.assertEqual(prefs.table_column_widths("任务记录"), {})
        self.assertEqual(prefs.table_column_widths("资产台账"), {"name": 300})

    def test_save_failure_returns_false_and_keeps_old_value(self) -> None:
        self.assertTrue(prefs.save(prefs.UI_DENSITY, "compact"))
        # 把配置目录换成一个**已存在的文件** → mkdir 失败 → OSError → False
        blocked = Path(self._tmp.name) / "blocked"
        blocked.write_text("x", encoding="utf-8")
        config.CONFIG_DIR = blocked
        self.assertFalse(prefs.save(prefs.UI_DENSITY, "comfortable"))
        config.CONFIG_DIR = Path(self._tmp.name) / ".config"
        prefs.refresh()
        self.assertEqual(prefs.ui_density(), "compact", "失败的写入不许改动旧值")


class TestChoiceFallback(PrefsTestCase):
    """代号型偏好：文件里的值认不出 → 回默认（宁可回默认也不崩 / 不漂）。"""

    def test_density_bad_value_falls_back(self) -> None:
        self.write_raw({prefs.UI_DENSITY: "gigantic"})
        self.assertEqual(prefs.ui_density(), prefs.DEFAULT_DENSITY)

    def test_density_factor_standard_is_exactly_one(self) -> None:
        self.assertEqual(prefs.density_factor(), 1.0)

    def test_page_size_bad_value_falls_back(self) -> None:
        self.write_raw({prefs.LIST_PAGE_SIZE: 999})
        self.assertEqual(prefs.list_page_size(), prefs.DEFAULT_PAGE_SIZE)

    def test_time_display_utc_option_is_real(self) -> None:
        self.assertTrue(prefs.time_display_is_local())
        self.assertTrue(prefs.save(prefs.TIME_DISPLAY, "utc"))
        self.assertFalse(prefs.time_display_is_local())

    def test_log_level_bad_value_falls_back_to_default(self) -> None:
        from app.core.core_settings import LOG_LEVEL_DEFAULT
        self.write_raw({prefs.LOG_LEVEL: "LOUD"})
        self.assertEqual(prefs.log_level(), LOG_LEVEL_DEFAULT)

    def test_startup_last_without_record_falls_back(self) -> None:
        """「上次停留的页面」档：没记过停留页 → 回默认落地页。"""
        self.assertTrue(prefs.save(prefs.STARTUP_PAGE, "last"))
        self.assertEqual(prefs.startup_choice(), "last")
        self.assertEqual(prefs.startup_page(), prefs.DEFAULT_STARTUP_PAGE)

    def test_remember_page_feeds_startup_last(self) -> None:
        prefs.remember_page("vulns")
        self.assertTrue(prefs.save(prefs.STARTUP_PAGE, "last"))
        self.assertEqual(prefs.startup_page(), "vulns")


class TestPlatformName(PrefsTestCase):
    def test_unset_returns_factory_name(self) -> None:
        self.assertEqual(prefs.platform_name(), config.APP_NAME)

    def test_empty_and_whitespace_rejected(self) -> None:
        self.assertFalse(prefs.set_platform_name(""))
        self.assertFalse(prefs.set_platform_name("   "))
        self.assertEqual(prefs.platform_name(), config.APP_NAME)

    def test_too_long_rejected(self) -> None:
        self.assertFalse(prefs.set_platform_name("x" * (prefs.PLATFORM_NAME_MAX + 1)))

    def test_hand_written_overlong_is_truncated_on_read(self) -> None:
        """手改文件塞超长值：读取端截断兜底（不许撑爆标题栏）。"""
        self.write_raw({prefs.PLATFORM_NAME: "长" * (prefs.PLATFORM_NAME_MAX + 5)})
        self.assertEqual(
            len(prefs.platform_name()), prefs.PLATFORM_NAME_MAX)

    def test_valid_name_roundtrip(self) -> None:
        self.assertTrue(prefs.set_platform_name("某单位安全平台"))
        self.assertEqual(prefs.platform_name(), "某单位安全平台")

    def test_same_value_returns_true_without_rewrite(self) -> None:
        self.assertTrue(prefs.set_platform_name("某单位安全平台"))
        before = config.PREFS_FILE.read_text(encoding="utf-8")
        self.assertTrue(prefs.set_platform_name("某单位安全平台"))
        self.assertEqual(
            config.PREFS_FILE.read_text(encoding="utf-8"), before,
            "值没变不该重写文件")


class TestNotify(PrefsTestCase):
    def test_unknown_key_reads_enabled(self) -> None:
        """认不出的键**按开启**处理：坏配置不许把提醒静默关掉。"""
        self.assertTrue(prefs.notify_enabled("no_such_key"))

    def test_unknown_key_write_rejected(self) -> None:
        self.assertFalse(prefs.set_notify("no_such_key", False))
        self.assertEqual(prefs.load(), {}, "野键不许落盘")

    def test_switch_roundtrip(self) -> None:
        self.assertTrue(prefs.set_notify(prefs.NOTIFY_TASK_DONE, False))
        self.assertFalse(prefs.notify_enabled(prefs.NOTIFY_TASK_DONE))
        self.assertTrue(prefs.set_notify(prefs.NOTIFY_TASK_DONE, True))
        self.assertTrue(prefs.notify_enabled(prefs.NOTIFY_TASK_DONE))

    def test_bad_stored_value_reads_enabled(self) -> None:
        self.write_raw({prefs.NOTIFY_TASK_FAILED: "no"})
        self.assertTrue(prefs.notify_enabled(prefs.NOTIFY_TASK_FAILED))


class TestResetSettings(PrefsTestCase):
    """「恢复默认」的客户端半边：删键回落，**只删设置键**。"""

    def test_reset_removes_setting_keys_and_keeps_others(self) -> None:
        # 设置键全部写上非默认值；再放三个**不在设置页上**的键
        keys = {k: "x" for k in prefs.SETTING_KEYS}
        self.write_raw({
            **keys,
            prefs.LAST_PAGE: "vulns",
            prefs.RECON_DISABLED_CAPABILITIES: ["port_scan"],
            "theme": "dark",
        })
        self.assertTrue(prefs.reset_settings())
        data = prefs.load()
        for key in prefs.SETTING_KEYS:
            self.assertNotIn(key, data, f"设置键 {key} 应被删掉")
        self.assertEqual(data[prefs.LAST_PAGE], "vulns",
                         "停留页是运行痕迹，不是设置，不许清")
        self.assertEqual(data[prefs.RECON_DISABLED_CAPABILITIES], ["port_scan"],
                         "能力开关归信息探测页管，系统设置不许越权清")
        self.assertEqual(data["theme"], "dark",
                         "主题由 ThemeManager 独占，prefs.reset 不碰它")

    def test_reset_on_missing_file_succeeds(self) -> None:
        self.assertTrue(prefs.reset_settings())

    def test_reset_failure_keeps_everything(self) -> None:
        self.write_raw({prefs.UI_DENSITY: "compact"})
        blocked = Path(self._tmp.name) / "blocked"
        blocked.write_text("x", encoding="utf-8")
        config.CONFIG_DIR = blocked
        self.assertFalse(prefs.reset_settings())
        config.CONFIG_DIR = Path(self._tmp.name) / ".config"
        prefs.refresh()
        self.assertEqual(prefs.ui_density(), "compact", "失败的恢复不许改动旧值")

    def test_reset_then_read_returns_defaults(self) -> None:
        self.write_raw({k: "x" for k in prefs.SETTING_KEYS})
        self.assertTrue(prefs.reset_settings())
        self.assertEqual(prefs.ui_density(), prefs.DEFAULT_DENSITY)
        self.assertEqual(prefs.platform_name(), config.APP_NAME)
        self.assertEqual(prefs.list_page_size(), prefs.DEFAULT_PAGE_SIZE)


if __name__ == "__main__":
    unittest.main()
