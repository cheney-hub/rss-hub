"""QA 独立边界回归（v1.34.2）：Kilo 同池备用域名 + BlockRun 匿名备路。

全程离线打桩，不联网、不打印 key、不碰 Pi 的 CF 门闩与注册表。
覆盖双域切换、匿名头、402 后 BlockRun 命中、判废口径、零 sleep 与 provider 统计隔离。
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
import ai_blockrun as BR  # noqa: E402
import ai_kilo as KILO  # noqa: E402
import ai_model_registry as MR  # noqa: E402
import ai_summary as AS  # noqa: E402

_DUMMY = "https://" + "example.invalid/openai"


def _payload(text="中文正文", finish="stop", *, model=None, reasoning=0):
    data = {"choices": [{"message": {"content": text},
                         "finish_reason": finish}]}
    if model is not None:
        data["model"] = model
    if reasoning:
        data["usage"] = {"completion_tokens_details":
                         {"reasoning_tokens": reasoning}}
    return data


class _Resp(object):
    def __init__(self, payload):
        self._payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.headers = {}

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _error(code, body=""):
    return AS.urllib.error.HTTPError(
        _DUMMY, code, "error", {}, io.BytesIO(body.encode("utf-8")))


class TestKiloAltDomain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.gate = os.path.join(self.tmp, "gate")

    def _env(self, **extra):
        env = {"AI_MODEL_REGISTRY": os.path.join(self.tmp, "ai-models.json"),
               "AI_BRIEF_CF_GATE": self.gate}
        env.update(extra)
        return env

    def test_primary_401_switches_to_alt_domain_without_sleep(self):
        urls = []

        def fake_urlopen(req, timeout=0):
            urls.append(req.full_url)
            if req.full_url.startswith(KILO.KILO_ENDPOINT):
                raise _error(401, "unauthorized")
            return _Resp(_payload("备域正文"))

        with mock.patch.dict(os.environ, self._env(), clear=True), \
                mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen), \
                mock.patch.object(AS.time, "sleep") as sleep:
            result = AS.generate_summary("提示词")
        self.assertEqual(result, ("备域正文", MR.KILO_MODEL, "Kilo"))
        self.assertEqual([u.startswith(KILO.KILO_ALT_ENDPOINT) for u in urls],
                         [False, True])
        sleep.assert_not_called()
        self.assertFalse(os.path.exists(self.gate))

    def test_both_domains_fail_degrades_to_pollinations(self):
        urls = []

        def fake_urlopen(req, timeout=0):
            urls.append(req.full_url)
            if req.full_url.startswith(KILO.KILO_ENDPOINT) or \
                    req.full_url.startswith(KILO.KILO_ALT_ENDPOINT):
                raise _error(429, "rate limited")
            return _Resp(_payload("Pollinations 正文"))

        with mock.patch.dict(os.environ, self._env(), clear=True), \
                mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen), \
                mock.patch.object(AS.time, "sleep") as sleep:
            result = AS.generate_summary("提示词")
        self.assertEqual(result, ("Pollinations 正文", AS.POLLINATIONS_MODEL,
                                  "Pollinations"))
        self.assertEqual(len(urls), 3)
        self.assertTrue(urls[2].startswith(AS.POLLINATIONS_ENDPOINT))
        sleep.assert_not_called()

    def test_kilo_json_alt_keeps_anonymous_and_json_mode(self):
        seen = []

        def fake_urlopen(req, timeout=0):
            seen.append((req.full_url, dict(req.header_items()),
                         json.loads(req.data.decode("utf-8"))))
            if req.full_url.startswith(KILO.KILO_ENDPOINT):
                raise _error(401, "unauthorized")
            return _Resp(_payload('{"groups":[]}'))

        with mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen):
            text, model = KILO.call_kilo_json("提示词", "系统")
        self.assertEqual(text, '{"groups":[]}')
        self.assertEqual(model, MR.KILO_MODEL)
        self.assertEqual(len(seen), 2)
        self.assertTrue(seen[1][0].startswith(KILO.KILO_ALT_ENDPOINT))
        self.assertNotIn("Authorization", seen[1][1])
        self.assertEqual(seen[1][2]["response_format"],
                         {"type": "json_object"})


class TestBlockRunFallback(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.gate = os.path.join(self.tmp, "gate")

    def _env(self, **extra):
        env = {"AI_MODEL_REGISTRY": os.path.join(self.tmp, "ai-models.json"),
               "AI_BRIEF_CF_GATE": self.gate}
        env.update(extra)
        return env

    def test_402_then_blockrun_success_no_sleep_no_cf(self):
        urls = []

        def fake_urlopen(req, timeout=0):
            urls.append(req.full_url)
            if req.full_url.startswith(KILO.KILO_ENDPOINT) or \
                    req.full_url.startswith(KILO.KILO_ALT_ENDPOINT):
                raise _error(401, "unauthorized")
            if req.full_url.startswith(AS.POLLINATIONS_ENDPOINT):
                raise _error(402, "FREE_LIMIT")
            return _Resp(_payload("BlockRun 中文简报", model=BR.BLOCKRUN_MODEL,
                                  reasoning=249))

        with mock.patch.dict(os.environ, self._env(ZHIPU_API_KEY="dummy"),
                             clear=True), \
                mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen), \
                mock.patch.object(AS.time, "sleep") as sleep:
            result = AS.generate_summary("提示词")
        self.assertEqual(result, ("BlockRun 中文简报", BR.BLOCKRUN_MODEL,
                                  "BlockRun"))
        self.assertEqual([u.startswith(BR.BLOCKRUN_ENDPOINT) for u in urls],
                         [False, False, False, True])
        sleep.assert_not_called()
        self.assertFalse(os.path.exists(self.gate))

    def test_reasoning_tokens_with_valid_content_is_accepted(self):
        raw, meta = "正常中文简报", {"finish_reason": "stop",
                                    "usage": {"completion_tokens_details":
                                              {"reasoning_tokens": 249}},
                                    "model": BR.BLOCKRUN_MODEL}
        with mock.patch.object(AS, "call_text_openai_detailed",
                               return_value=(raw, meta)) as detailed, \
                mock.patch.object(AS, "record_model_result") as record, \
                mock.patch.dict(os.environ, self._env(), clear=True):
            result = BR.call_blockrun_summary("提示词")
        self.assertEqual(result, ("正常中文简报", BR.BLOCKRUN_MODEL, "BlockRun"))
        self.assertEqual(detailed.call_args.kwargs["anonymous"], True)
        record.assert_called_once_with("blockrun", BR.BLOCKRUN_MODEL, True,
                                       latency_ms=mock.ANY)

    def test_finish_length_or_empty_content_is_rejected(self):
        for text, finish, reason in (("", "length", "finish_reason=length"),
                                     ("   ", "stop", "空正文")):
            with self.subTest(finish=finish):
                meta = {"finish_reason": finish, "model": BR.BLOCKRUN_MODEL,
                        "usage": {"completion_tokens_details":
                                  {"reasoning_tokens": 800}}}
                with mock.patch.object(AS, "call_text_openai_detailed",
                                       return_value=(text, meta)), \
                        mock.patch.object(AS, "record_model_result") as record, \
                        mock.patch.dict(os.environ, self._env(), clear=True):
                    self.assertIsNone(BR.call_blockrun_summary("提示词"))
                self.assertFalse(record.call_args.args[2])
                self.assertIn(reason, record.call_args.kwargs["reason"])

    def test_response_model_field_used_for_stats(self):
        meta = {"finish_reason": "stop",
                "model": "actual/free-substitute", "usage": {}}
        with mock.patch.object(AS, "call_text_openai_detailed",
                               return_value=("正文", meta)), \
                mock.patch.object(AS, "record_model_result") as record, \
                mock.patch.dict(os.environ, self._env(), clear=True):
            result = BR.call_blockrun_summary("提示词")
        self.assertEqual(result, ("正文", "actual/free-substitute", "BlockRun"))
        self.assertEqual(record.call_args.args[:3],
                         ("blockrun", "actual/free-substitute", True))

    def test_anonymous_headers_and_body_contract(self):
        captured = {}

        def fake_urlopen(req, timeout=0):
            captured["headers"] = dict(req.header_items())
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _Resp(_payload("正文"))

        with mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen), \
                mock.patch.dict(os.environ, self._env(), clear=True):
            self.assertIsNotNone(BR.call_blockrun_summary("提示词"))
        self.assertEqual(captured["headers"], {"Content-type": "application/json"})
        self.assertEqual(captured["body"]["model"], BR.BLOCKRUN_MODEL)
        self.assertEqual(captured["body"]["max_tokens"], 3200)

    def test_zero_switch_is_silent_and_402_goes_to_zhipu(self):
        seen = []

        def fake_urlopen(req, timeout=0):
            seen.append(req.full_url)
            if req.full_url.startswith(AS.POLLINATIONS_ENDPOINT):
                raise _error(402, "FREE_LIMIT")
            return _Resp(_payload("智谱正文"))

        env = self._env(AI_BRIEF_KILO="0", AI_BRIEF_BLOCKRUN="0",
                        ZHIPU_API_KEY="dummy")
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen), \
                mock.patch.object(AS.time, "sleep") as sleep:
            result = AS.generate_summary("提示词")
        self.assertEqual(result, ("智谱正文", AS.ZHIPU_MODEL, "Zhipu"))
        self.assertEqual([u.startswith(BR.BLOCKRUN_ENDPOINT) for u in seen],
                         [False, False])
        sleep.assert_not_called()
        self.assertFalse(os.path.exists(self.gate))

    def test_kilo_hit_never_reaches_pollinations_or_blockrun(self):
        with mock.patch.object(KILO, "call_kilo_summary",
                               return_value=("Kilo正文", MR.KILO_MODEL, "Kilo")), \
                mock.patch.object(BR, "call_blockrun_summary") as blockrun, \
                mock.patch.object(AS, "_call_pollinations") as pol, \
                mock.patch.dict(os.environ, self._env(), clear=True):
            result = AS.generate_summary("提示词")
        self.assertEqual(result[2], "Kilo")
        pol.assert_not_called()
        blockrun.assert_not_called()

    def test_reasoning_tokens_bad_values_tolerant(self):
        for meta in ({}, {"usage": None},
                     {"usage": {"completion_tokens_details":
                                {"reasoning_tokens": "bad"}}}):
            with self.subTest(meta=meta):
                self.assertEqual(BR._reasoning_tokens(meta), 0)

    def test_endpoints_and_version_anchor(self):
        self.assertNotEqual(KILO.KILO_ENDPOINT, KILO.KILO_ALT_ENDPOINT)
        self.assertEqual(len(KILO.kilo_endpoints()), 2)
        self.assertTrue(BR.BLOCKRUN_ENDPOINT.endswith("blockrun.ai/api/v1"))
        self.assertEqual(AS.AI_PAGE_VERSION, "1.34.2")


if __name__ == "__main__":
    unittest.main()
