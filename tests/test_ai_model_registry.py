"""AI 模型注册表回归（v1.33.0）。

覆盖周更注册表的核心承诺：过期自动回退静态链、按评分/冷却挑模型、
生产调用结果能写回且不改 generated_at、读写异常绝不拖垮主流程。
全部使用临时目录，不联网、不碰 Pi 上的真实注册表。
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "Pi"))
import ai_model_registry as MR  # noqa: E402

SGT = timezone(timedelta(hours=8))


def _registry(path, generated_at=None, rows=None):
    data = MR.empty_registry()
    if generated_at is not None:
        data["generated_at"] = generated_at
    if rows is not None:
        data["providers"]["zhipu"] = {"models": rows, "active": []}
    MR.save(data, path)
    return data


def _row(name, status="ok", score=70, cooldown=None):
    row = {"name": name, "status": status, "score": score,
           "successes": 1, "failures": 0}
    if cooldown:
        row["cooldown_until"] = cooldown
    return row


class TestRegistryBasics(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "ai-models.json")

    def test_missing_and_corrupt_file_return_empty_registry(self):
        self.assertFalse(MR.is_fresh(MR.load(self.path)))
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        data = MR.load(self.path)
        self.assertEqual(data["schema"], MR.SCHEMA)
        self.assertEqual(data["generated_at"], "")

    def test_save_and_load_roundtrip(self):
        data = MR.empty_registry()
        data["generated_at"] = MR.now_iso()
        self.assertTrue(MR.save(data, self.path))
        loaded = MR.load(self.path)
        self.assertEqual(loaded["generated_at"], data["generated_at"])
        self.assertEqual(loaded["providers"]["zhipu"]["active"],
                         MR.DEFAULT_MODELS["zhipu"])

    def test_schema_mismatch_is_treated_as_missing(self):
        data = MR.empty_registry()
        data["generated_at"] = MR.now_iso()
        data["schema"] = 999
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        self.assertFalse(MR.is_fresh(MR.load(self.path)))

    def test_stale_registry_falls_back_to_static_chain(self):
        old = (datetime.now(SGT) - timedelta(hours=24 * 11)).isoformat()
        _registry(self.path, old, [_row("new-flash", score=99)])
        self.assertEqual(MR.ordered_models("zhipu", ["fallback"], self.path),
                         ["fallback"])


class TestModelSelection(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "ai-models.json")

    def test_models_ranked_by_score_not_file_order(self):
        rows = [_row("slow", score=50), _row("fast", score=95),
                _row("broken", status="error", score=90)]
        _registry(self.path, MR.now_iso(), rows)
        self.assertEqual(MR.ordered_models("zhipu", ["static"], self.path),
                         ["fast", "slow", "static"])

    def test_rate_limited_model_is_skipped_until_cooldown(self):
        future = (datetime.now(SGT) + timedelta(hours=1)).isoformat()
        rows = [_row("cooling", status="rate_limited", cooldown=future),
                _row("ready", score=60)]
        _registry(self.path, MR.now_iso(), rows)
        self.assertEqual(MR.ordered_models("zhipu", ["static"], self.path),
                         ["ready", "static"])

    def test_expired_cooldown_model_comes_back(self):
        past = (datetime.now(SGT) - timedelta(minutes=5)).isoformat()
        rows = [_row("back", status="rate_limited", cooldown=past)]
        _registry(self.path, MR.now_iso(), rows)
        self.assertEqual(MR.ordered_models("zhipu", ["static"], self.path),
                         ["back", "static"])

    def test_empty_active_section_falls_back(self):
        _registry(self.path, MR.now_iso(), [])
        self.assertEqual(MR.ordered_models("openrouter", ["or-fallback"], self.path),
                         ["or-fallback"])


class TestResultWriteback(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "ai-models.json")

    def test_success_updates_score_without_touching_generated_at(self):
        data = _registry(self.path, MR.now_iso(), [_row("glm-x", score=60)])
        before = data["generated_at"]
        self.assertTrue(MR.note_result("zhipu", "glm-x", True,
                                       latency_ms=800, path=self.path))
        loaded = MR.load(self.path)
        row = loaded["providers"]["zhipu"]["models"][0]
        self.assertEqual(loaded["generated_at"], before)
        self.assertEqual(row["successes"], 2)
        self.assertEqual(row["status"], "ok")
        self.assertGreater(row["score"], 60)

    def test_429_failure_sets_cooldown_and_drops_from_active(self):
        _registry(self.path, MR.now_iso(), [_row("glm-x", score=90)])
        self.assertTrue(MR.note_result(
            "zhipu", "glm-x", False, reason="HTTP Error 429", path=self.path))
        loaded = MR.load(self.path)
        row = loaded["providers"]["zhipu"]["models"][0]
        self.assertEqual(row["status"], "rate_limited")
        self.assertIn("cooldown_until", row)
        self.assertEqual(row["score"], 0.0)
        self.assertEqual(MR.ordered_models("zhipu", ["static"], self.path),
                         ["static"])

    def test_new_model_created_by_note_result(self):
        _registry(self.path, MR.now_iso(), [])
        self.assertTrue(MR.note_result("openrouter", "new:free", True,
                                       path=self.path))
        loaded = MR.load(self.path)
        self.assertEqual(loaded["providers"]["openrouter"]["active"], ["new:free"])

    def test_write_to_missing_directory_is_safe_noop(self):
        bad = os.path.join(self.tmp, "missing", "ai-models.json")
        self.assertFalse(MR.note_result("zhipu", "x", True, path=bad))


if __name__ == "__main__":
    unittest.main()
