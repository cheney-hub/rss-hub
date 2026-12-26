"""每周模型探测器回归（v1.33.0）。

断言候选发现只收官方免费/真实 :free 模型、探测能区分空正文与 429、
额度提示按响应头记录，且注册表汇总可被自动化直接读取。全程离线打桩。
"""
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "Pi"))
import ai_model_registry as MR  # noqa: E402
import ai_summary as AS  # noqa: E402
import model_probe as MP  # noqa: E402

DUMMY = "https://" + "example.invalid"


class _Resp(object):
    def __init__(self, payload, headers=None):
        if not isinstance(payload, bytes):
            payload = json.dumps(payload).encode("utf-8")
        self._payload = payload
        self.headers = headers or {}

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _http_error(code, body=""):
    return AS.urllib.error.HTTPError(
        DUMMY, code, "error", {}, io.BytesIO(body.encode("utf-8")))


class TestDiscovery(unittest.TestCase):
    def test_zhipu_discovery_prefers_official_free_docs(self):
        page = ('<a href="/cn/guide/models/free/glm-4.7-flash">免费文本模型</a>'
                '<a href="/cn/guide/models/free/glm-4-flash-250414">免费文本模型</a>'
                '<a href="/cn/guide/models/free/cogview-3-flash">免费图像</a>')
        models = {"data": [{"id": "glm-4.6"}, {"id": "glm-5.3-flash"}]}
        with mock.patch.object(MP, "_http_get", side_effect=[page, json.dumps(models)]):
            found = MP.discover_zhipu()
        self.assertIn("glm-4.7-flash", found)
        self.assertIn("glm-4-flash", found)
        self.assertIn("glm-5.3-flash", found)
        self.assertNotIn("cogview-3-flash", found)
        self.assertNotIn("glm-4.6", found)  # 官方不是免费档，不靠模型列表混进来

    def test_openrouter_discovery_filters_nonfree_and_aliases(self):
        data = {"data": [
            {"id": "a/new:free", "created": 2, "pricing": {"prompt": "0"}},
            {"id": "b/old:free", "created": 1, "pricing": {"prompt": "0"}},
            {"id": "~a/alias:free", "created": 9, "pricing": {"prompt": "0"}},
            {"id": "paid/model", "created": 9, "pricing": {"prompt": "0.001"}},
            {"id": "c/bad:free", "created": 9, "pricing": {"prompt": "0.5"}},
        ]}
        with mock.patch.object(MP, "_http_get", return_value=json.dumps(data)):
            found = MP.discover_openrouter()
        self.assertEqual(found, ["a/new:free", "b/old:free"])

    def test_pollinations_discovery_includes_aliases(self):
        data = [{"name": "openai-fast", "aliases": ["openai", "gpt-oss"]}]
        with mock.patch.object(MP, "_http_get", return_value=json.dumps(data)):
            found = MP.discover_pollinations()
        self.assertEqual(found[:3], ["openai-fast", "openai", "gpt-oss"])


class TestProbing(unittest.TestCase):
    def test_ok_result_records_quota_header_and_latency(self):
        payload = {"choices": [{"message": {"content": "你好"},
                                "finish_reason": "stop"}]}
        with mock.patch.object(AS.urllib.request, "urlopen",
                               return_value=_Resp(payload, {
                                   "X-RateLimit-Remaining": "42"})):
            row = MP.probe_one("openrouter", "a/new:free")
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["quota"]["source"], "header")
        self.assertEqual(row["quota"]["remaining"], 42)
        self.assertGreater(row["score"], 70)

    def test_zhipu_must_pass_strict_json_probe(self):
        prose = {"choices": [{"message": {"content": "你好"},
                              "finish_reason": "stop"}]}
        strict = {"choices": [{"message": {"content": '{\"ok\":true}'},
                               "finish_reason": "stop"}]}
        with mock.patch.object(AS.urllib.request, "urlopen",
                               side_effect=[_Resp(prose), _Resp(strict)]):
            row = MP.probe_one("zhipu", "glm-4-flash")
        self.assertEqual(row["status"], "ok")
        self.assertTrue(row["json_ok"])

        bad = {"choices": [{"message": {"content": "当然，{"},
                           "finish_reason": "stop"}]}
        with mock.patch.object(AS.urllib.request, "urlopen",
                               side_effect=[_Resp(prose), _Resp(bad)]):
            row = MP.probe_one("zhipu", "glm-4.1v-thinking-flash")
        self.assertEqual(row["status"], "json_invalid")
        self.assertEqual(row["score"], 0.0)
        self.assertFalse(row["json_ok"])

    def test_json_ok_accepts_fenced_object_only(self):
        self.assertTrue(MP._json_ok('```json\n{"ok": true}\n```'))
        self.assertFalse(MP._json_ok('解释：{"ok":true}'))
        self.assertFalse(MP._json_ok('[{"ok":true}]'))

    def test_truncated_content_is_not_counted_as_available(self):
        payload = {"choices": [{"message": {"content": None},
                                "finish_reason": "length"}]}
        with mock.patch.object(AS.urllib.request, "urlopen",
                               return_value=_Resp(payload)):
            row = MP.probe_one("openrouter", "reasoning:free")
        self.assertEqual(row["status"], "truncated")
        self.assertEqual(row["finish_reason"], "length")
        self.assertEqual(row["score"], 0.0)

    def test_reasoning_tokens_override_non_empty_content(self):
        payload = {"choices": [{"message": {"content": "看似正常的中文正文"},
                                "finish_reason": "stop"}],
                   "usage": {"completion_tokens_details": {"reasoning_tokens": 512}}}
        with mock.patch.object(AS.urllib.request, "urlopen",
                               return_value=_Resp(payload)):
            row = MP.probe_one("openrouter", "a/thinking:free")
        self.assertEqual(row["status"], "reasoning")
        self.assertEqual(row["reasoning_tokens"], 512)
        self.assertEqual(row["score"], 0.0)

    def test_429_is_rate_limited_not_generic_error(self):
        with mock.patch.object(AS.urllib.request, "urlopen",
                               side_effect=_http_error(429, "too many")):
            row = MP.probe_one("zhipu", "glm-4.7-flash")
        self.assertEqual(row["status"], "rate_limited")
        self.assertEqual(row["http_code"], 429)

    def test_provider_params_keep_existing_request_contracts(self):
        base, extra, include_system, path = MP._probe_params("zhipu")
        self.assertEqual(base, AS.ZHIPU_ENDPOINT)
        self.assertEqual(extra["thinking"], {"type": "disabled"})
        self.assertTrue(include_system)
        base, extra, include_system, path = MP._probe_params("pollinations")
        self.assertEqual(base, AS.POLLINATIONS_ENDPOINT)
        self.assertEqual(path, "")
        self.assertFalse(include_system)


class TestRegistryBuild(unittest.TestCase):
    def test_build_and_summarize(self):
        rows = {
            "zhipu": {"models": [{"name": "z-ok", "status": "ok"}],
                      "active": ["z-ok"]},
            "openrouter": {"models": [{"name": "or-bad", "status": "error"}],
                           "active": []},
            "pollinations": {"models": [], "active": []},
            "kilo": {"models": [], "active": []},
        }
        with mock.patch.object(MP, "probe_provider", side_effect=lambda p, d: rows[p]):
            data = MP.build_registry()
        self.assertEqual(data["schema"], MR.SCHEMA)
        self.assertTrue(MR.is_fresh(data))
        summary = MP.summarize(data)
        self.assertEqual(summary["providers"]["zhipu"]["ok"], ["z-ok"])
        self.assertEqual(summary["providers"]["openrouter"]["failed"], ["or-bad"])

    def test_dry_run_does_not_write_registry(self):
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "ai-models.json")
        data = MR.empty_registry()
        data["generated_at"] = MR.now_iso()
        MR.save(data, path)
        before = open(path, encoding="utf-8").read()
        with mock.patch.object(MP, "build_registry", return_value=data), \
                mock.patch.object(sys, "argv", ["model_probe.py", "--dry-run"]), \
                mock.patch.dict(os.environ, {"AI_MODEL_REGISTRY": path}):
            self.assertEqual(MP.main(), 0)
        self.assertEqual(open(path, encoding="utf-8").read(), before)


class TestCodeHealthCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.reg = os.path.join(self.tmp, "ai-models.json")
        self.report = os.path.join(self.tmp, "weekly-check.json")
        for name in MP.WATCHED_SERVICES:
            with open(os.path.join(self.tmp, name), "w", encoding="utf-8") as handle:
                handle.write("Environment=AI_MODEL_REGISTRY=" + MR.DEFAULT_PATH + "\n")
        with open(os.path.join(self.tmp, "brief.html"), "w", encoding="utf-8") as handle:
            handle.write("rss-hub v" + AS.AI_PAGE_VERSION)
        with open(os.path.join(self.tmp, "radar.json"), "w", encoding="utf-8") as handle:
            json.dump({"mode": "keyword"}, handle)
        with open(os.path.join(self.tmp, "gate"), "w", encoding="utf-8") as handle:
            handle.write("{}")
        data = MR.empty_registry()
        data["generated_at"] = MR.now_iso()
        MR.save(data, self.reg)

    def _patch_paths(self):
        return (
            mock.patch.dict(os.environ, {"AI_MODEL_REGISTRY": self.reg}),
            mock.patch.object(MP, "SERVICE_DIR", self.tmp + os.sep),
            mock.patch.object(MP, "BRIEF_OUT", os.path.join(self.tmp, "brief.html")),
            mock.patch.object(MP, "RADAR_OUT", os.path.join(self.tmp, "radar.json")),
            mock.patch.object(MP, "CF_GATE", os.path.join(self.tmp, "gate")),
            mock.patch.object(MP, "CHECK_REPORT", self.report),
        )

    def test_check_health_writes_report_when_all_aligned(self):
        patches = self._patch_paths()
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            result = MP.check_health()
        self.assertTrue(result["ok"])
        self.assertEqual(result["issues"], [])
        self.assertTrue(result["report_written"])
        self.assertTrue(os.path.exists(self.report))

    def test_check_health_flags_non_dict_radar_without_crash(self):
        with open(os.path.join(self.tmp, "radar.json"), "w", encoding="utf-8") as h:
            json.dump([], h)
        patches = self._patch_paths()
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            result = MP.check_health()
        self.assertFalse(result["ok"])
        self.assertTrue(any("ai-radar.json" in issue for issue in result["issues"]))

    def test_check_health_flags_service_not_reading_registry(self):
        path = os.path.join(self.tmp, "m-landing.service")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("# no registry env\n")
        patches = self._patch_paths()
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            result = MP.check_health()
        self.assertFalse(result["ok"])
        self.assertTrue(any("m-landing.service" in issue for issue in result["issues"]))


if __name__ == "__main__":
    unittest.main()
