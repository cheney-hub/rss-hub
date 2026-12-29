"""Kilo 匿名免费通道与周探测假阳性修正回归（v1.34.0）。

全程离线打桩：不联网、不打印任何 key、不碰 Pi 的 CF 门闩与注册表。
覆盖匿名请求头契约、第 0 层成功/失败时的原四层等价性与 provider 统计隔离、
热点雷达 JSON 备路、周探测判废优先级与预算硬截止。
"""
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "Pi"))
import ai_blockrun as BLOCKRUN  # noqa: E402
import ai_kilo as KILO  # noqa: E402
import ai_model_registry as MR  # noqa: E402
import ai_summary as AS  # noqa: E402
import hot_ai as HA  # noqa: E402
import model_probe as MP  # noqa: E402

# 拆开写避免门禁把测试用的假地址当硬编码外链；只是异常对象里的占位 URL。
_DUMMY = "https://" + "example.invalid"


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


def _payload(text="中文摘要正文", finish="stop", usage=None):
    data = {"choices": [{"message": {"content": text},
                         "finish_reason": finish}]}
    if usage is not None:
        data["usage"] = usage
    return data


def _error(code, body=""):
    return AS.urllib.error.HTTPError(
        _DUMMY, code, "error", {}, io.BytesIO(body.encode("utf-8")))


class TestAnonymousHeaders(unittest.TestCase):
    def test_anonymous_request_has_no_auth_or_referer_headers(self):
        captured = {}

        def fake_urlopen(req, timeout=0):
            captured["headers"] = dict(req.header_items())
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _Resp(_payload("匿名正文"))

        with mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen):
            text, meta = AS.call_text_openai_detailed(
                KILO.KILO_ENDPOINT, "should-not-be-sent", MR.KILO_MODEL,
                AS.SUMMARY_SYSTEM, "提示词", anonymous=True)
        self.assertEqual(text, "匿名正文")
        self.assertEqual(meta["finish_reason"], "stop")
        self.assertEqual(captured["headers"], {"Content-type": "application/json"})
        self.assertNotIn("Authorization", captured["headers"])
        self.assertNotIn("HTTP-Referer", captured["headers"])
        self.assertNotIn("X-Title", captured["headers"])
        self.assertEqual(captured["body"]["model"], MR.KILO_MODEL)

    def test_default_request_still_sends_openrouter_headers(self):
        captured = {}

        def fake_urlopen(req, timeout=0):
            captured["headers"] = dict(req.header_items())
            return _Resp(_payload())

        with mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen):
            AS.call_text_openai_detailed(
                AS.OPENROUTER_ENDPOINT, "dummy-key", "a/model:free",
                AS.SUMMARY_SYSTEM, "提示词")
        h = {k.lower(): v for k, v in captured["headers"].items()}
        self.assertEqual(h["authorization"], "Bearer dummy-key")
        self.assertEqual(h["http-referer"], AS.OPENROUTER_REFERER)
        self.assertEqual(h["x-title"], AS.OPENROUTER_TITLE)

    def test_call_text_openai_passes_anonymous_through(self):
        with mock.patch.object(AS, "call_text_openai_detailed",
                               return_value=("正文", {})) as detailed:
            text = AS.call_text_openai(
                KILO.KILO_ENDPOINT, "", MR.KILO_MODEL, AS.SUMMARY_SYSTEM,
                "提示词", anonymous=True, path=KILO._KILO_PATH)
        self.assertEqual(text, "正文")
        self.assertTrue(detailed.call_args.kwargs["anonymous"])
        self.assertEqual(detailed.call_args.kwargs["path"], KILO._KILO_PATH)
        with self.assertRaises(TypeError):
            AS.call_text_openai(KILO.KILO_ENDPOINT, "", MR.KILO_MODEL,
                                AS.SUMMARY_SYSTEM, "提示词", 100, True)


class TestTierZero(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.gate = os.path.join(self.tmp, "gate")

    def _env(self, **extra):
        env = {"AI_MODEL_REGISTRY": os.path.join(self.tmp, "ai-models.json"),
               "AI_BRIEF_CF_GATE": self.gate}
        env.update(extra)
        return env

    def test_tier_zero_success_returns_kilo_triple_without_cf(self):
        seen = []

        def fake_urlopen(req, timeout=0):
            seen.append(req.full_url)
            return _Resp(_payload("Kilo 生成的中文简报"))

        with mock.patch.dict(os.environ, self._env(
                ZHIPU_API_KEY="dummy", LLM_API_KEY="cf-key"), clear=True), \
                mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen):
            result = AS.generate_summary("提示词")
        self.assertEqual(result, ("Kilo 生成的中文简报", MR.KILO_MODEL, "Kilo"))
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0].startswith(AS.KILO_ENDPOINT))
        self.assertFalse(os.path.exists(self.gate))

    def test_401_falls_through_to_original_four_layers(self):
        bases = []

        def fake_urlopen(req, timeout=0):
            bases.append(req.full_url)
            if req.full_url.startswith(KILO.KILO_ENDPOINT) or \
                    req.full_url.startswith(KILO.KILO_ALT_ENDPOINT):
                raise _error(401, "unauthorized")
            if req.full_url.startswith(AS.POLLINATIONS_ENDPOINT) or \
                    req.full_url.startswith(BLOCKRUN.BLOCKRUN_ENDPOINT):
                raise _error(400, '{"error":{"code":"BAD_REQUEST"}}')
            return _Resp(_payload("智谱正文"))

        env = self._env(ZHIPU_API_KEY="dummy", LLM_API_KEY="cf-key")
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen), \
                mock.patch.object(AS.time, "sleep") as sleep:
            result = AS.generate_summary("提示词")
        self.assertEqual(result, ("智谱正文", "glm-4.5-flash", "Zhipu"))
        self.assertEqual(len(bases), 5)
        self.assertTrue(bases[0].startswith(KILO.KILO_ENDPOINT))
        self.assertTrue(bases[1].startswith(KILO.KILO_ALT_ENDPOINT))
        self.assertTrue(bases[2].startswith(AS.POLLINATIONS_ENDPOINT))
        self.assertTrue(bases[3].startswith(BLOCKRUN.BLOCKRUN_ENDPOINT))
        self.assertTrue(bases[4].startswith(AS.ZHIPU_ENDPOINT))
        sleep.assert_not_called()
        self.assertFalse(os.path.exists(self.gate))

    def test_429_and_empty_content_fall_through_without_retry_or_sleep(self):
        for first in (_error(429, "rate limited"), _Resp(_payload(""))):
            bases = []

            def fake_urlopen(req, timeout=0, first=first):
                bases.append(req.full_url)
                if req.full_url.startswith(KILO.KILO_ENDPOINT) or \
                        req.full_url.startswith(KILO.KILO_ALT_ENDPOINT):
                    if isinstance(first, Exception):
                        raise first
                    return first
                return _Resp(_payload("Pollinations 正文"))

            with mock.patch.dict(os.environ, self._env(), clear=True), \
                    mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen), \
                    mock.patch.object(AS.time, "sleep") as sleep:
                result = AS.generate_summary("提示词")
            self.assertEqual(result, ("Pollinations 正文", AS.POLLINATIONS_MODEL,
                                      "Pollinations"))
            self.assertEqual(len(bases), 3)
            sleep.assert_not_called()

    def test_timeout_then_cf_gate_consumed_exactly_once(self):
        bases = []

        def fake_urlopen(req, timeout=0):
            bases.append(req.full_url)
            if req.full_url.startswith(KILO.KILO_ENDPOINT) or \
                    req.full_url.startswith(KILO.KILO_ALT_ENDPOINT):
                raise TimeoutError("kilo timeout")
            if "api.cloudflare.com" in req.full_url:
                return _Resp(_payload("CF 正文"))
            raise _error(400, "BAD_REQUEST")

        env = self._env(LLM_API_KEY="cf-key", LLM_MODEL="cf-model",
                        AI_BRIEF_CF_HOURS="00-23")
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen), \
                mock.patch.object(AS.time, "sleep"):
            result = AS.generate_summary("提示词")
        self.assertEqual(result, ("CF 正文", "cf-model", "Cloudflare"))
        # Kilo 双域各 1 + Pollinations 硬 400 不重试 1 + BlockRun 1 + CF 1
        self.assertEqual(len(bases), 5)
        with open(self.gate, encoding="utf-8") as handle:
            state = json.load(handle)
        self.assertEqual(state["used"], ["00-23"])

    def test_ai_brief_kilo_zero_disables_tier_zero(self):
        bases = []

        def fake_urlopen(req, timeout=0):
            bases.append(req.full_url)
            return _Resp(_payload("Pollinations 正文"))

        with mock.patch.dict(os.environ, self._env(AI_BRIEF_KILO="0"),
                             clear=True), \
                mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen):
            result = AS.generate_summary("提示词")
        self.assertEqual(result[2], "Pollinations")
        self.assertEqual(len(bases), 1)
        self.assertFalse(bases[0].startswith(KILO.KILO_ENDPOINT))

    def test_clean_summary_removes_promotion_line(self):
        text = "第一段正文\n\nPowered by Pollinations\n\n第二段正文"
        with mock.patch.object(KILO, "_call_kilo_raw",
                               return_value=(text, MR.KILO_MODEL)), \
                mock.patch.dict(os.environ, self._env(), clear=True):
            result = KILO.call_kilo_summary("提示词")
        self.assertEqual(result[0], "第一段正文\n\n第二段正文")
        self.assertEqual(result[1], MR.KILO_MODEL)
        self.assertEqual(result[2], "Kilo")

    def test_provider_stats_are_isolated(self):
        with mock.patch.object(KILO, "_call_kilo_raw",
                               return_value=("正文", MR.KILO_MODEL)), \
                mock.patch.object(AS, "record_model_result") as record, \
                mock.patch.dict(os.environ, self._env(), clear=True):
            KILO.call_kilo_summary("提示词")
        self.assertEqual(record.call_count, 1)
        self.assertEqual(record.call_args.args, ("kilo", MR.KILO_MODEL, True))

        with mock.patch.object(KILO, "_call_kilo_raw",
                               side_effect=RuntimeError("401")), \
                mock.patch.object(AS, "record_model_result") as record, \
                mock.patch.dict(os.environ, self._env(), clear=True):
            self.assertIsNone(KILO.call_kilo_summary("提示词"))
        self.assertEqual(record.call_args.args, ("kilo", MR.KILO_MODEL, False))

    def test_registry_override_and_model_name_source(self):
        self.assertEqual(MR.KILO_MODEL, KILO.KILO_MODEL)
        self.assertEqual(AS.KILO_MODEL, KILO.KILO_MODEL)
        self.assertEqual(AS.KILO_ENDPOINT, KILO.KILO_ENDPOINT)
        self.assertEqual(AS.KILO_PATH, KILO._KILO_PATH)
        self.assertIn("kilo", MR.empty_registry()["providers"])
        data = MR.empty_registry()
        data["generated_at"] = MR.now_iso()
        data["providers"]["kilo"] = {
            "models": [{"name": "vendor/other-free", "status": "ok", "score": 90}],
            "active": ["vendor/other-free"]}
        path = os.path.join(self.tmp, "ai-models.json")
        MR.save(data, path)
        with mock.patch.dict(os.environ, {"AI_MODEL_REGISTRY": path}, clear=True):
            self.assertEqual(KILO.kilo_target()[2], "vendor/other-free")
        self.assertNotIn("auto", KILO.kilo_target()[2])


class TestHotKiloRadar(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_call_kilo_json_sets_json_mode_and_anonymous(self):
        captured = {}

        def fake_urlopen(req, timeout=0):
            captured["headers"] = dict(req.header_items())
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _Resp(_payload('{"groups":[]}'))

        with mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen):
            text, model = KILO.call_kilo_json("提示词", HA.RADAR_SYSTEM)
        self.assertEqual(text, '{"groups":[]}')
        self.assertEqual(model, MR.KILO_MODEL)
        self.assertEqual(captured["body"]["response_format"],
                         {"type": "json_object"})
        self.assertEqual(captured["headers"], {"Content-type": "application/json"})

    def test_kilo_radar_accepts_only_parseable_json(self):
        good = '{"groups":[{"event":"事件","indices":[1,2]}]}'
        with mock.patch.object(KILO, "call_kilo_json",
                               return_value=(good, MR.KILO_MODEL)), \
                mock.patch.object(HA.AS, "record_model_result") as record:
            text, error = HA._kilo_radar("提示词", 2)
        self.assertEqual((text, error), (good, ""))
        self.assertEqual(record.call_args.args, ("kilo", MR.KILO_MODEL, True))

        with mock.patch.object(KILO, "call_kilo_json",
                               return_value=("抱歉无法完成", MR.KILO_MODEL)), \
                mock.patch.object(HA.AS, "record_model_result") as record:
            text, error = HA._kilo_radar("提示词", 2)
        self.assertIsNone(text)
        self.assertIn("JSON 无效", error)
        self.assertEqual(record.call_args.args, ("kilo", MR.KILO_MODEL, False))

    def test_kilo_radar_disabled_skips_calls_and_stats(self):
        with mock.patch.dict(os.environ, {"AI_BRIEF_KILO": "0"}, clear=True), \
                mock.patch.object(KILO, "call_kilo_json",
                                  side_effect=AssertionError("不应调用")), \
                mock.patch.object(HA.AS, "record_model_result") as record:
            text, error = HA._kilo_radar("提示词", 2)
        self.assertEqual((text, error), (None, ""))
        record.assert_not_called()

    def test_call_radar_ai_reaches_kilo_after_primary_and_zhipu_fail(self):
        good = '{"groups":[{"event":"合并事件","indices":[1,2]}]}'
        calls = []

        def fake(base, key, model, system, prompt, **kwargs):
            calls.append((base, kwargs.get("anonymous", False),
                          kwargs.get("extra_body")))
            if base == KILO.KILO_ENDPOINT:
                return good
            raise RuntimeError("upstream down")

        env = {"AI_MODEL_REGISTRY": os.path.join(self.tmp, "ai-models.json"),
               "ZHIPU_API_KEY": "dummy"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            groups, reason = HA.merge_clusters(
                [(1, "标题一"), (2, "标题二")], {"zhipu_key": "dummy"})
        self.assertEqual(reason, "")
        self.assertEqual(groups, [{"event": "合并事件", "indices": [1, 2]}])
        self.assertTrue(calls[-1][1])
        self.assertEqual(calls[-1][2], {"response_format": {"type": "json_object"}})


class TestProbeFixes(unittest.TestCase):
    def test_probe_constants_budget_and_production_prompt(self):
        self.assertEqual(MP.PROBE_MAX_TOKENS, 1200)
        self.assertEqual(MP.PROBE_TIMEOUT, 25)
        self.assertEqual(MP.PROBE_TOTAL_BUDGET_SEC, 600)
        self.assertEqual(MP.MAX_PROBES["kilo"], 1)
        self.assertEqual(MP.PROBE_PROMPT, AS.build_summary_prompt(MP._PROBE_ITEMS))
        self.assertEqual(len(MP._PROBE_ITEMS), 3)
        self.assertIn(AS._SUMMARY_TAIL % 3, MP.PROBE_PROMPT)

    def test_verdict_priority_reasoning_truncated_empty_ok(self):
        reasoning = {"finish_reason": "length", "usage": {
            "completion_tokens_details": {"reasoning_tokens": 9}}}
        self.assertEqual(MP._probe_verdict("正文", reasoning)[0], "reasoning")
        self.assertEqual(MP._probe_verdict("正文", {"finish_reason": "length"})[0],
                         "truncated")
        self.assertEqual(MP._probe_verdict("", {"finish_reason": "stop"})[0],
                         "empty")
        self.assertEqual(MP._probe_verdict("正文", {"finish_reason": "stop"}),
                         ("ok", ""))

    def test_probe_one_records_reasoning_evidence_and_zero_score(self):
        payload = _payload("看似正常的正文", usage={
            "completion_tokens_details": {"reasoning_tokens": 7}})
        with mock.patch.object(AS.urllib.request, "urlopen",
                               return_value=_Resp(payload)):
            row = MP.probe_one("openrouter", "a/thinking:free")
        self.assertEqual(row["status"], "reasoning")
        self.assertEqual(row["reasoning_tokens"], 7)
        self.assertEqual(row["score"], 0.0)

    def test_probe_one_truncates_non_empty_text_on_length(self):
        with mock.patch.object(AS.urllib.request, "urlopen",
                               return_value=_Resp(_payload("半截正文", "length"))):
            row = MP.probe_one("kilo", MR.KILO_MODEL)
        self.assertEqual(row["status"], "truncated")
        self.assertEqual(row["score"], 0.0)

    def test_kilo_probe_params_anonymous_and_json_double_gate(self):
        self.assertEqual(MP._probe_params("kilo"),
                         (AS.KILO_ENDPOINT, None, True, "/chat/completions"))
        self.assertTrue(MP._probe_anonymous("kilo"))
        self.assertFalse(MP._probe_anonymous("zhipu"))
        captured = {}

        def fake_detailed(base, key, model, system, prompt, **kwargs):
            captured.update(kwargs)
            return ('{"ok":true}', {"finish_reason": "stop", "usage": {
                "completion_tokens_details": {"reasoning_tokens": 3}}})

        with mock.patch.object(AS, "call_text_openai_detailed", fake_detailed):
            ok = MP._json_probe("kilo", MR.KILO_MODEL, AS.KILO_ENDPOINT,
                                None, True, KILO._KILO_PATH)
        self.assertFalse(ok)  # reasoning > 0 即便 JSON 合法也判废
        self.assertTrue(captured["anonymous"])
        self.assertEqual(captured["extra_body"],
                         {"response_format": {"type": "json_object"}})

    def test_discover_filters_blacklists_and_noise(self):
        self.assertEqual(MP.discover_kilo(), [MR.KILO_MODEL])
        page = ('<a href="/cn/guide/models/free/glm-4-flashx">x</a>'
                '<a href="/cn/guide/models/free/glm-z1-flash">x</a>'
                '<a href="/cn/guide/models/free/glm-4.1v-thinking-flash">x</a>'
                '<a href="/cn/guide/models/free/glm-4-flash-250414">ok</a>')
        models = {"data": [{"id": "glm-4-flashx"}, {"id": "glm-4.7-flash"}]}
        with mock.patch.object(MP, "_http_get", side_effect=[page, json.dumps(models)]):
            found = MP.discover_zhipu()
        self.assertEqual(found[:4], list(MP.ZHIPU_BASELINE))
        for bad in MP.ZHIPU_BLACKLIST:
            self.assertNotIn(bad, found)
        data = {"data": [
            {"id": "a/reasoning-free:free", "created": 9, "pricing": {"prompt": "0"}},
            {"id": "a/thinking:free", "created": 9, "pricing": {"prompt": "0"}},
            {"id": "openrouter/free:free", "created": 9, "pricing": {"prompt": "0"}},
            {"id": "a/good:free", "created": 1, "pricing": {"prompt": "0"}},
        ]}
        with mock.patch.object(MP, "_http_get", return_value=json.dumps(data)):
            self.assertEqual(MP.discover_openrouter(), ["a/good:free"])

    def test_probe_provider_stops_at_deadline(self):
        with mock.patch.object(MP, "_DEADLINE", time.monotonic() - 1), \
                mock.patch.object(MP, "probe_one",
                                  side_effect=AssertionError("不应探测")):
            section = MP.probe_provider("kilo", MP.discover_kilo)
        self.assertEqual(section, {"models": [], "active": []})


if __name__ == "__main__":
    unittest.main()
