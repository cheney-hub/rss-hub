#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""热点趋势快照（tmpfs 易失，不写 SD）的离线测试。"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "Pi"))
import hot_topics as HT  # noqa: E402


def _payload(count):
    """一条最小榜单：趋势快照只取 label / 报道数 / 来源数 / 热度。"""
    return {"window_end_label": "窗口", "all_topics": [{
        "label": "事件甲", "report_count": count,
        "source_count": 3, "heat": 12.3}]}


class TestTrendSnapshot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.out = os.path.join(self.tmp, "ai-radar.json")

    def test_writes_slot_and_caps_last_four(self):
        now = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
        for count in range(1, 7):
            HT._write_trend(self.out, _payload(count), now)
        path = HT._trend_path(self.out)
        self.assertEqual(os.path.dirname(path), self.tmp)
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertEqual(data["schema"], "trend-1")
        self.assertEqual(len(data["slots"]), HT.TREND_SLOTS)
        self.assertEqual(data["slots"][-1]["topics"][0]["report_count"], 6)
        self.assertEqual(data["slots"][-1]["topics"][0]["source_count"], 3)

    def test_write_failure_does_not_break_radar(self):
        with mock.patch.object(HT, "atomic_write", side_effect=OSError("no space")):
            HT._write_trend(self.out, _payload(1), datetime.now(timezone.utc))
        self.assertFalse(os.path.exists(HT._trend_path(self.out)))


if __name__ == "__main__":
    unittest.main()
