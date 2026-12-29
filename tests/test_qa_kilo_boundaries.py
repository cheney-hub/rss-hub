"""QA 独立边界回归（v1.34.0）：只补打桩证据，不改工程师既有断言。

覆盖签名契约、AI_BRIEF_KILO=0 的完全静默、实验链不插 Kilo、
第 0 层各类失败与原四层的逐项等价、热点雷达无 key / 脏 JSON 路径、
response_format 通道隔离，以及周探测 _DEADLINE 多次 build_registry 不残留。
全程离线打桩，不联网、不打印 key、不碰 Pi 真实文件。
"""
import ast
import inspect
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

_DUMMY = "https://" + "example.invalid"
_CF_BASE = "https://" + "cf.example.invalid/v1"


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


def _payload(text="中文正文", finish="stop", usage=None):
    data = {"choices": [{"message": {"content": text},
                         "finish_reason": finish}]}
    if usage is not None:
        data["usage"] = usage
    return data


def _error(code, body=""):
    return AS.urllib.error.HTTPError(
        _DUMMY, code, "error", {}, io.BytesIO(body.encode("utf-8")))


def _radar_json(groups=None):
    return json.dumps({"groups": groups or []}, ensure_ascii=False)


class TestQAStaticContracts(unittest.TestCase):
    def test_first_six_positional_args_and_keyword_only_anonymous(self):
        for fn in (AS.call_text_openai_detailed, AS.call_text_openai):
            params = list(inspect.signature(fn).parameters.values())
            self.assertEqual([p.name for p in params[:6]],
                             ["base_url", "api_key", "model", "system",
                              "prompt", "max_tokens"])
            anon = next(p for p in params if p.name == "anonymous")
            self.assertEqual(anon.kind, inspect.Parameter.KEYWORD_ONLY)
            self.assertIs(anon.default, False)

    def test_ai_summary_under_h3_line_limit(self):
        path = os.path.join(ROOT, "Pi", "ai_summary.py")
        with open(path, encoding="utf-8") as handle:
            lines = handle.readlines()
        self.assertLess(len(lines), 1000)

    def test_ai_kilo_has_no_circular_import_retry_sleep_or_cf_gate(self):
        path = os.path.join(ROOT, "Pi", "ai_kilo.py")
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read(), filename=path)
        imported = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        self.assertNotIn("ai_summary", imported)  # 只在函数内惰性导入
        self.assertIn("ai_model_registry", imported)
        # 注释/文档字符串里会写「不重试、不 sleep」，只查真实代码节点。
        attrs = {node.attr for node in ast.walk(tree)
                 if isinstance(node, ast.Attribute)}
        self.assertNotIn("sleep", attrs)
        # v1.34.2 允许且只允许一个「主域 → 同池备域」的两次遍历，禁止任何循环重试。
        self.assertFalse(any(isinstance(node, ast.While)
                             for node in ast.walk(tree)))
        self.assertEqual(sum(1 for node in ast.walk(tree)
                             if isinstance(node, ast.For)), 1)
        self.assertEqual(KILO.kilo_endpoints(),
                         (KILO.KILO_ENDPOINT, KILO.KILO_ALT_ENDPOINT))
        with open(path, encoding="utf-8") as handle:
            code_lines = [line for line in handle
                          if not line.lstrip().startswith(("#", "*"))]
        code = "".join(code_lines)
        for forbidden in (".cf-brief-day", "CF_DAY_GATE", "AI_BRIEF_CF_HOURS"):
            self.assertNotIn(forbidden, code)

    def test_kilo_default_enabled_and_zero_switch_is_silent(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertTrue(KILO.kilo_enabled())
        env = {"AI_BRIEF_KILO": "0", "AI_MODEL_REGISTRY":
               os.path.join(tempfile.mkdtemp(), "none.json")}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "record_model_result") as record, \
                mock.patch.object(AS.urllib.request, "urlopen",
                                  side_effect=AssertionError("不应发请求")):
            self.assertIsNone(KILO.call_kilo_summary("提示词"))
        record.assert_not_called()


class TestQAGenerateSummaryEquivalence(unittest.TestCase):
    def _env(self, **extra):
        tmp = tempfile.mkdtemp()
        env = {
            "AI_MODEL_REGISTRY": os.path.join(tmp, "no-registry.json"),
            "AI_BRIEF_CF_GATE": os.path.join(tmp, "gate"),
            "AI_BRIEF_CF_HOURS": "00-23",
            "LLM_API_KEY": "cf-key",
            "LLM_MODEL": "cf-model",
            "LLM_BASE_URL": _CF_BASE,
            "ZHIPU_API_KEY": "dummy",
            "OPENROUTER_API_KEY": "or-key",
        }
        env.update(extra)
        return env

    def test_experimental_chain_never_touches_kilo(self):
        seen = []

        def fake_urlopen(req, timeout=0):
            seen.append(req.full_url)
            return _Resp(_payload("实验链正文"))

        env = self._env(AI_BRIEF_USE_OPENROUTER="1")
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(KILO, "call_kilo_summary",
                                  side_effect=AssertionError("实验链不插 Kilo")), \
                mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen):
            result = AS.generate_summary("提示词", retries=1)
        self.assertEqual(result[2], "OpenRouter")
        self.assertEqual(seen[0], AS.OPENROUTER_ENDPOINT + "/chat/completions")
        self.assertFalse(any(u.startswith(KILO.KILO_ENDPOINT) for u in seen))

    def test_tier_zero_failures_keep_original_four_layer_sequence(self):
        failures = [
            ("401", _error(401, "unauthorized")),
            ("429", _error(429, "rate limited")),
            ("timeout", TimeoutError("kilo timeout")),
            ("empty", _Resp(_payload(""))),
            ("exception", ValueError("malformed response")),
        ]
        for label, first in failures:
            with self.subTest(mode=label):
                enabled_urls, disabled_urls = [], []
                enabled_gate = self._run_chain(first, enabled_urls, "1")
                disabled_gate = self._run_chain(first, disabled_urls, "0")
                self.assertEqual(enabled_urls[:2],
                                 [KILO.KILO_ENDPOINT + KILO._KILO_PATH,
                                  KILO.KILO_ALT_ENDPOINT + KILO._KILO_PATH])
                self.assertEqual(enabled_urls[2:], disabled_urls)
                self.assertEqual(enabled_gate, disabled_gate)
                self.assertEqual(enabled_gate["used"], ["00-23"])
                self.assertTrue(disabled_urls[0].startswith(
                    AS.POLLINATIONS_ENDPOINT))
                self.assertTrue(disabled_urls[1].startswith(
                    BLOCKRUN.BLOCKRUN_ENDPOINT))

    def _run_chain(self, first, seen, kilo_flag):
        tmp = tempfile.mkdtemp()
        reg = os.path.join(tmp, "ai-models.json")
        # 让动态 OpenRouter 免费层也真实进入调用序列，验证四层顺序逐项一致。
        data = MR.empty_registry()
        data["generated_at"] = MR.now_iso()
        data["providers"]["openrouter"] = {
            "models": [{"name": "qa/or-free:free", "status": "ok",
                        "score": 90}],
            "active": ["qa/or-free:free"]}
        MR.save(data, reg)
        gate = os.path.join(tmp, "gate")
        env = self._env(AI_BRIEF_KILO=kilo_flag, AI_MODEL_REGISTRY=reg,
                        AI_BRIEF_CF_GATE=gate)

        def fake_urlopen(req, timeout=0):
            url = req.full_url
            seen.append(url)
            if url.startswith(KILO.KILO_ENDPOINT) or \
                    url.startswith(KILO.KILO_ALT_ENDPOINT):
                if isinstance(first, Exception):
                    raise first
                return first
            if url.startswith(AS.POLLINATIONS_ENDPOINT) or \
                    url.startswith(BLOCKRUN.BLOCKRUN_ENDPOINT):
                raise _error(400, '{"error":{"code":"BAD_REQUEST"}}')
            if url.startswith(AS.OPENROUTER_ENDPOINT):
                raise _error(429, "rate limited")
            if url.startswith(AS.ZHIPU_ENDPOINT):
                raise _error(429, "rate limited")
            if url.startswith(_CF_BASE):
                return _Resp(_payload("CF 正文"))
            raise AssertionError("意外端点：" + url)

        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen), \
                mock.patch.object(AS.time, "sleep") as sleep:
            result = AS.generate_summary("提示词")
        self.assertEqual(result, ("CF 正文", "cf-model", "Cloudflare"))
        sleep.assert_not_called()
        with open(gate, encoding="utf-8") as handle:
            return json.load(handle)


class TestQARadarBoundaries(unittest.TestCase):
    def _env(self, **extra):
        env = {"AI_MODEL_REGISTRY":
               os.path.join(tempfile.mkdtemp(), "no-registry.json")}
        env.update(extra)
        return env

    def test_no_zhipu_key_reaches_kilo_with_json_only_on_kilo(self):
        seen = []

        def fake_urlopen(req, timeout=0):
            seen.append((req.full_url, dict(req.header_items()),
                         json.loads(req.data.decode("utf-8"))))
            if req.full_url.startswith(AS.POLLINATIONS_ENDPOINT):
                raise _error(400, "BAD_REQUEST")
            return _Resp(_payload(_radar_json([{"event": "A", "indices": [1]}])))

        with mock.patch.dict(os.environ, self._env(), clear=True), \
                mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen), \
                mock.patch.object(AS, "record_model_result") as record:
            text, reason = HA.call_radar_ai([(1, "标题一")], {"zhipu_key": ""})
        self.assertEqual(reason, "")
        self.assertIn('"event": "A"', text)
        self.assertEqual(len(seen), 2)
        self.assertTrue(seen[1][0].startswith(KILO.KILO_ENDPOINT))
        self.assertNotIn("response_format", seen[0][2])
        self.assertEqual(seen[1][2]["response_format"],
                         {"type": "json_object"})
        self.assertNotIn("Authorization", seen[1][1])
        self.assertEqual(record.call_args.args, ("kilo", MR.KILO_MODEL, True))

    def test_kilo_dirty_json_fails_over_cleanly_with_stats(self):
        seen = []

        def fake_urlopen(req, timeout=0):
            seen.append(req.full_url)
            if req.full_url.startswith(AS.POLLINATIONS_ENDPOINT):
                raise _error(400, "BAD_REQUEST")
            return _Resp(_payload("抱歉，无法输出 JSON"))

        with mock.patch.dict(os.environ, self._env(), clear=True), \
                mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen), \
                mock.patch.object(AS, "record_model_result") as record:
            text, reason = HA.call_radar_ai([(1, "标题一")], {"zhipu_key": ""})
        self.assertIsNone(text)
        self.assertIn("备用通道也失败", reason)
        self.assertIn("Kilo: JSON 无效", reason)
        self.assertEqual(record.call_args.args, ("kilo", MR.KILO_MODEL, False))
        self.assertEqual(record.call_args.kwargs["reason"], "JSON 无效")

    def test_primary_and_zhipu_paths_never_send_response_format(self):
        bodies = []

        def fake_urlopen(req, timeout=0):
            bodies.append(json.loads(req.data.decode("utf-8")))
            return _Resp(_payload(_radar_json()))

        env = self._env(ZHIPU_API_KEY="dummy")
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen):
            text, reason = HA.call_radar_ai([(1, "标题一")],
                                            {"zhipu_key": "dummy"})
        self.assertEqual(reason, "")
        self.assertEqual(len(bodies), 1)
        self.assertNotIn("response_format", bodies[0])

    def test_kilo_disabled_radar_is_silent_without_stats(self):
        seen = []

        def fake_urlopen(req, timeout=0):
            seen.append(req.full_url)
            raise _error(400, "BAD_REQUEST")

        with mock.patch.dict(os.environ, self._env(AI_BRIEF_KILO="0"),
                             clear=True), \
                mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen), \
                mock.patch.object(AS, "record_model_result") as record:
            text, reason = HA.call_radar_ai([(1, "标题一")], {"zhipu_key": ""})
        self.assertIsNone(text)
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0].startswith(AS.POLLINATIONS_ENDPOINT))
        self.assertFalse(any(c.args[0] == "kilo" for c in record.call_args_list))


class TestQAProbeDeadlineIsolation(unittest.TestCase):
    def test_repeated_build_registry_resets_stale_deadline(self):
        with mock.patch.object(MP, "_DEADLINE", None):
            with mock.patch.object(MP, "PROBE_TOTAL_BUDGET_SEC", -1), \
                    mock.patch.object(MP, "probe_provider", return_value={}):
                MP.build_registry()
                stale = MP._DEADLINE
            self.assertLess(stale, time.monotonic())
            with mock.patch.object(MP, "PROBE_TOTAL_BUDGET_SEC", 600), \
                    mock.patch.object(MP, "probe_provider",
                                      return_value={"models": [], "active": []}) \
                    as probe:
                data = MP.build_registry()
            self.assertGreater(MP._DEADLINE, time.monotonic())
            self.assertEqual(probe.call_count, 4)
            self.assertEqual(sorted(data["providers"]),
                             ["kilo", "openrouter", "pollinations", "zhipu"])


if __name__ == "__main__":
    unittest.main()
