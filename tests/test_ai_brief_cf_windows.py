"""AI 简报 Cloudflare 双窗口兜底（v1.32.6）离线测试。

中午 11-14 / 晚上 20-23 各一次、一天最多两次；门闩 JSON 化并兼容旧纯日期格式。
自带 setUpModule，不继承 test_ai_brief.TestBriefMain，单跑本文件不依赖真实时钟。
"""
import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# discover -s tests 与 python -m unittest tests.xxx 两种入口都能导入同目录
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "Pi"))
import ai_summary as AS  # noqa: E402

# 必须在任何 setUpModule 改写之前捕获源码里的真实生产默认值
_CF_HOURS_PRODUCTION_DEFAULT = AS.CF_HOURS_DEFAULT
_NOON = "11-14"
_EVENING = "20-23"
_TODAY = "2026-12-15"


def setUpModule():
    # 其它测试模块会把默认值临时放开成 00-23，这里恢复成生产双窗口。
    AS.CF_HOURS_DEFAULT = "11-14,20-23"


def _fixed_datetime(hour, day=15):
    """返回可 patch 到 AS.datetime 的定点时钟（SGT 2026-12-15 指定小时）。"""
    fixed = datetime(2026, 12, day, hour, 0, tzinfo=AS.SGT)

    class FixedDatetime(object):
        @classmethod
        def now(cls, tz=None):
            return fixed

    return FixedDatetime


def _gate_path():
    return os.path.join(tempfile.mkdtemp(), "cf-gate")


def _env(gate, hours=None, with_key=True):
    env = {"AI_BRIEF_CF_GATE": gate, "LLM_MODEL": "cf-model"}
    if hours is not None:
        env["AI_BRIEF_CF_HOURS"] = hours
    if with_key:
        env["LLM_API_KEY"] = "cf-key"
    return env


def _call_at(hour, gate, hours=None, fake=None, with_key=True):
    """在固定 SGT 小时打桩调用一次 _call_cloudflare_once。"""
    fake = fake if fake is not None else mock.MagicMock(return_value="窗口兜底正文")
    with mock.patch.dict(os.environ, _env(gate, hours, with_key), clear=True), \
            mock.patch.object(AS, "datetime", _fixed_datetime(hour)), \
            mock.patch.object(AS, "call_text_openai", fake):
        result = AS._call_cloudflare_once("提示词")
    return result, fake


def _read_gate(gate):
    with open(gate, encoding="utf-8") as f:
        return json.loads(f.read())


class TestCFWindowParsing(unittest.TestCase):
    """窗口解析：生产双窗口、逐小时命中、兼容包装与跨零点。"""

    def test_production_default_is_noon_and_evening(self):
        self.assertEqual(_CF_HOURS_PRODUCTION_DEFAULT, "11-14,20-23")
        self.assertEqual(AS.CF_HOURS_DEFAULT, "11-14,20-23")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(AS._cf_windows(), [_NOON, _EVENING])

    def test_window_keys_hit_each_hour_and_miss_outside(self):
        env = {"AI_BRIEF_CF_HOURS": "11-14,20-23"}
        for hour in (11, 12, 13, 14):
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(AS, "datetime", _fixed_datetime(hour)):
                self.assertEqual(AS._cf_window_key(), _NOON, "hour=%d" % hour)
        for hour in (20, 21, 22, 23):
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(AS, "datetime", _fixed_datetime(hour)):
                self.assertEqual(AS._cf_window_key(), _EVENING, "hour=%d" % hour)
        for hour in (3, 15, 19):
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(AS, "datetime", _fixed_datetime(hour)):
                self.assertIsNone(AS._cf_window_key(), "hour=%d" % hour)

    def test_hours_allowed_keeps_legacy_bool_contract(self):
        env = {"AI_BRIEF_CF_HOURS": "11-14,20-23"}
        for hour in (12, 21):
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(AS, "datetime", _fixed_datetime(hour)):
                self.assertTrue(AS._cf_hours_allowed())
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "datetime", _fixed_datetime(15)):
            self.assertFalse(AS._cf_hours_allowed())

    def test_windows_are_normalized_and_deduplicated(self):
        env = {"AI_BRIEF_CF_HOURS": " 11 - 14 , 20-23 , 11-14 , , "}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(AS._cf_windows(), [_NOON, _EVENING])
            self.assertEqual(AS._cf_window_key(12), _NOON)

    def test_cross_midnight_window_still_supported(self):
        env = {"AI_BRIEF_CF_HOURS": "22-02"}
        with mock.patch.dict(os.environ, env, clear=True):
            for hour in (22, 23, 0, 1, 2):
                self.assertEqual(AS._cf_window_key(hour), "22-02", "hour=%d" % hour)
            self.assertIsNone(AS._cf_window_key(12))


class TestCFWindowGate(unittest.TestCase):
    """门闩 JSON、双窗口额度与旧格式迁移。"""

    def test_noon_call_success_writes_json_gate(self):
        gate = _gate_path()
        result, fake = _call_at(12, gate)
        self.assertEqual(result, ("窗口兜底正文", "cf-model", "Cloudflare"))
        self.assertEqual(fake.call_count, 1)
        state = _read_gate(gate)
        self.assertEqual(state, {"date": _TODAY, "used": [_NOON]})

    def test_same_noon_window_second_call_is_blocked(self):
        gate = _gate_path()
        fake = mock.MagicMock(return_value="中午正文")
        first, _ = _call_at(12, gate, fake=fake)
        second, _ = _call_at(13, gate, fake=fake)
        self.assertEqual(first[2], "Cloudflare")
        self.assertIsNone(second)
        self.assertEqual(fake.call_count, 1)
        self.assertEqual(_read_gate(gate)["used"], [_NOON])

    def test_evening_window_still_available_after_noon(self):
        gate = _gate_path()
        fake = mock.MagicMock(return_value="双窗口正文")
        noon, _ = _call_at(12, gate, fake=fake)
        evening, _ = _call_at(21, gate, fake=fake)
        self.assertEqual(noon[2], "Cloudflare")
        self.assertEqual(evening[2], "Cloudflare")
        self.assertEqual(fake.call_count, 2)
        self.assertEqual(_read_gate(gate),
                         {"date": _TODAY, "used": [_NOON, _EVENING]})

    def test_third_call_same_day_is_blocked(self):
        gate = _gate_path()
        fake = mock.MagicMock(return_value="双窗口正文")
        _call_at(12, gate, fake=fake)
        _call_at(21, gate, fake=fake)
        third, _ = _call_at(20, gate, fake=fake)
        self.assertIsNone(third)
        self.assertEqual(fake.call_count, 2)
        self.assertEqual(_read_gate(gate)["used"], [_NOON, _EVENING])

    def test_claim_window_is_atomic_under_threads(self):
        if AS.fcntl is None:
            self.skipTest("flock unavailable on this platform")
        gate = _gate_path()
        results = []

        def worker():
            with mock.patch.dict(os.environ, _env(gate), clear=True), \
                    mock.patch.object(AS, "datetime", _fixed_datetime(12)):
                results.append(AS._cf_claim_window(_NOON))

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        self.assertEqual(len(results), 4)
        self.assertEqual(sum(1 for ok in results if ok), 1)
        self.assertEqual(_read_gate(gate)["used"], [_NOON])

    def test_claim_gives_up_when_gate_cannot_be_written(self):
        gate = _gate_path()
        with mock.patch.dict(os.environ, _env(gate), clear=True), \
                mock.patch.object(AS, "datetime", _fixed_datetime(12)), \
                mock.patch.object(AS, "_cf_write_gate", return_value=False):
            self.assertFalse(AS._cf_claim_window(_NOON))
        self.assertFalse(os.path.exists(gate))

    def test_legacy_gate_today_keeps_evening_available(self):
        gate = _gate_path()
        with open(gate, "w", encoding="utf-8") as f:
            f.write(_TODAY)  # 线上 16:29 写下的旧格式门闩
        result, fake = _call_at(20, gate)
        self.assertEqual(result[2], "Cloudflare")
        self.assertEqual(fake.call_count, 1)
        self.assertEqual(_read_gate(gate),
                         {"date": _TODAY, "used": [_NOON, _EVENING]})

    def test_legacy_gate_today_still_blocks_noon(self):
        gate = _gate_path()
        with open(gate, "w", encoding="utf-8") as f:
            f.write(_TODAY)
        result, fake = _call_at(12, gate)
        self.assertIsNone(result)
        fake.assert_not_called()
        with open(gate, encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), _TODAY)  # 未消耗就不写回

    def test_legacy_gate_yesterday_resets_used_windows(self):
        gate = _gate_path()
        with open(gate, "w", encoding="utf-8") as f:
            f.write("2026-12-14")
        result, fake = _call_at(20, gate)
        self.assertEqual(result[2], "Cloudflare")
        self.assertEqual(fake.call_count, 1)
        self.assertEqual(_read_gate(gate),
                         {"date": _TODAY, "used": [_EVENING]})

    def test_corrupt_gate_is_ignored(self):
        gate = _gate_path()
        with open(gate, "w", encoding="utf-8") as f:
            f.write("不是日期也不是 JSON")
        with mock.patch.dict(os.environ, _env(gate), clear=True):
            self.assertEqual(AS._cf_gate_state(), ("", []))
        result, fake = _call_at(12, gate)
        self.assertEqual(result[2], "Cloudflare")
        self.assertEqual(_read_gate(gate)["used"], [_NOON])

    def test_outside_window_creates_no_gate_and_consumes_nothing(self):
        gate = _gate_path()
        result, fake = _call_at(15, gate)
        self.assertIsNone(result)
        fake.assert_not_called()
        self.assertFalse(os.path.exists(gate))

    def test_missing_key_consumes_nothing(self):
        gate = _gate_path()
        result, fake = _call_at(12, gate, with_key=False)
        self.assertIsNone(result)
        fake.assert_not_called()
        self.assertFalse(os.path.exists(gate))
        retry, _ = _call_at(12, gate, fake=fake)  # 补上 key 后同一窗口仍可用
        self.assertEqual(retry[2], "Cloudflare")

    def test_failed_call_still_consumes_window(self):
        gate = _gate_path()
        fake = mock.MagicMock(side_effect=RuntimeError("CF down"))
        failed, _ = _call_at(12, gate, fake=fake)
        self.assertIsNone(failed)
        self.assertEqual(_read_gate(gate)["used"], [_NOON])
        blocked, _ = _call_at(12, gate, fake=fake)
        self.assertIsNone(blocked)
        self.assertEqual(fake.call_count, 1)  # 同窗口不重试


class TestCFLegacyWrappers(unittest.TestCase):
    """历史公开包装 _cf_day_locked / _cf_mark_day 的语义保持。"""

    def test_day_locked_and_mark_day_follow_current_window(self):
        gate = _gate_path()
        env = _env(gate, hours=_NOON)
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "datetime", _fixed_datetime(12)):
            self.assertFalse(AS._cf_day_locked())
            AS._cf_mark_day()
            self.assertTrue(AS._cf_day_locked())
        self.assertEqual(_read_gate(gate)["used"], [_NOON])

    def test_day_locked_is_false_outside_windows(self):
        gate = _gate_path()
        env = _env(gate, hours="11-14,20-23")
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "datetime", _fixed_datetime(15)):
            self.assertFalse(AS._cf_day_locked())
            AS._cf_mark_day()
        self.assertFalse(os.path.exists(gate))


if __name__ == "__main__":
    unittest.main()
