"""OpenRouter 实验链测试：从 test_ai_brief.py 拆出的 11 个用例。

原文件承载生产免费多级链与通用 call_text_openai 契约，行数逼近单文件硬上限；
本文件只收 AI_BRIEF_USE_OPENROUTER: "1" 的实验路径，断言逐字保留。
自带 setUpModule 放开 CF 日门闩，保证单独运行本文件时不依赖真实时钟。
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# discover -s tests 与 python -m unittest tests.xxx 两种入口都能导入同目录 helper
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "Pi"))
import ai_brief as AB  # noqa: E402
import ai_digest as AD  # noqa: E402
import ai_summary as AS  # noqa: E402
from test_ai_brief import _FakeResp, _item, _payload, _write_accum  # noqa: E402


def setUpModule():
    # 生产默认全天放行 CF；实验链的 CF 兜底用例不依赖真实时钟，显式放开保持一致。
    AS.CF_HOURS_DEFAULT = "00-23"


class TestOpenRouterRequest(unittest.TestCase):
    """实验链请求体：模型、headers 与生产参数互不串味。"""

    def test_openrouter_body_has_model_and_no_json_mode(self):
        captured = {}

        def fake_urlopen(req, timeout=0):
            captured["url"] = req.full_url
            captured["data"] = json.loads(req.data.decode("utf-8"))
            captured["headers"] = req.headers
            return _FakeResp(_payload())

        with mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen):
            text = AS.call_text_openai(AS.OPENROUTER_ENDPOINT, "or-key",
                                       AS.OPENROUTER_MODEL, AS.SUMMARY_SYSTEM, "提示词")
        self.assertEqual(text, "正文")
        self.assertTrue(captured["url"].endswith("/api/v1/chat/completions"))
        self.assertEqual(captured["data"]["model"], AS.OPENROUTER_MODEL)
        self.assertNotIn("response_format", captured["data"])
        self.assertNotIn("temperature", captured["data"])
        self.assertGreaterEqual(captured["data"]["max_tokens"], 1500)
        self.assertIn("Bearer or-key", str(captured["headers"]))
        header_text = str(captured["headers"]).lower()
        self.assertIn("http-referer", header_text)
        self.assertIn("x-title", header_text)


class TestOpenRouterRoutes(unittest.TestCase):
    """AI_BRIEF_USE_OPENROUTER 开关下的主备模型切换与 CF 兜底。"""

    def test_primary_route_wins(self):
        fake = mock.MagicMock(return_value="主通道摘要")
        env = {"AI_BRIEF_USE_OPENROUTER": "1", "OPENROUTER_API_KEY": "or-key",
               "LLM_API_KEY": "cf-key"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            text, model, route = AS.generate_summary("提示词", retries=1)
        self.assertEqual((text, model, route),
                         ("主通道摘要", AS.OPENROUTER_MODEL, "OpenRouter"))
        self.assertEqual(fake.call_count, 1)

    def test_optional_model_override_is_used(self):
        # 可选覆盖参数只在实验链生效；生产默认根本不走 OpenRouter
        fake = mock.MagicMock(return_value="定制模型摘要")
        env = {"AI_BRIEF_USE_OPENROUTER": "1", "OPENROUTER_API_KEY": "or-key"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            text, model, route = AS.generate_summary(
                "提示词", retries=1, openrouter_model="google/custom:free")
        self.assertEqual((text, model, route),
                         ("定制模型摘要", "google/custom:free", "OpenRouter"))

    def test_default_primary_and_fallback_models(self):
        self.assertEqual(AS.OPENROUTER_MODEL, "recursive/flint-v1.1:free")
        names = AS._openrouter_models(AS.OPENROUTER_MODEL)
        self.assertEqual(names[0], AS.OPENROUTER_MODEL)
        self.assertIn("baidu/ernie-5.5-flash-preview:free", names)
        self.assertIn("nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free", names)
        with mock.patch.dict(os.environ,
                             {"OPENROUTER_FALLBACK_MODELS": "x/free, x/free"}, clear=True):
            self.assertEqual(AS._openrouter_models("main/free"),
                             ["main/free", "x/free"])

    def test_429_on_primary_switches_to_backup_model(self):
        seen = []

        def fake(base, key, model, system, prompt, temperature=None):
            seen.append(model)
            if model == AS.OPENROUTER_MODEL:
                raise RuntimeError("HTTP 429 temporarily rate-limited upstream")
            return "备模型摘要"

        env = {"AI_BRIEF_USE_OPENROUTER": "1", "OPENROUTER_API_KEY": "or-key",
               "LLM_API_KEY": "cf-key"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            text, model, route = AS.generate_summary("提示词", retries=1)
        self.assertEqual((text, model, route), ("备模型摘要", seen[-1], "OpenRouter"))
        self.assertEqual(seen[0], AS.OPENROUTER_MODEL)
        self.assertNotEqual(seen[-1], AS.OPENROUTER_MODEL)

    def test_empty_content_switches_to_backup_model(self):
        seen = []

        def fake(base, key, model, system, prompt, temperature=None):
            seen.append(model)
            if model == AS.OPENROUTER_MODEL:
                raise ValueError("模型返回的 content 为空或不是文本")
            return "换模型后的正文"

        env = {"AI_BRIEF_USE_OPENROUTER": "1", "OPENROUTER_API_KEY": "or-key",
               "LLM_API_KEY": "cf-key"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            text, model, route = AS.generate_summary("提示词", retries=1)
        self.assertEqual((text, model, route), ("换模型后的正文", seen[-1], "OpenRouter"))
        self.assertEqual(len(seen), 2)

    def test_all_openrouter_models_fail_then_cloudflare(self):
        gate = os.path.join(tempfile.mkdtemp(), "gate")
        seen = []

        def fake(base, key, model, system, prompt, temperature=None):
            seen.append(model)
            if base == AS.OPENROUTER_ENDPOINT:
                raise RuntimeError("HTTP 429")
            return "CF 兜底摘要"

        env = {"AI_BRIEF_USE_OPENROUTER": "1", "OPENROUTER_API_KEY": "or-key",
               "AI_BRIEF_CF_GATE": gate, "LLM_API_KEY": "cf-key",
               "LLM_MODEL": "cf-model"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            text, model, route = AS.generate_summary("提示词", retries=1)
        self.assertEqual((text, model, route), ("CF 兜底摘要", "cf-model", "Cloudflare"))
        self.assertEqual(len(seen), 4)  # 主 + 两个备模型 + CF

    def test_missing_primary_key_uses_fallback(self):
        gate = os.path.join(tempfile.mkdtemp(), "gate")
        fake = mock.MagicMock(return_value="兜底摘要")
        env = {"AI_BRIEF_USE_OPENROUTER": "1", "AI_BRIEF_CF_GATE": gate,
               "LLM_API_KEY": "cf-key", "LLM_MODEL": "cf-model"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            text, model, route = AS.generate_summary("提示词", retries=1)
        self.assertEqual((text, model, route), ("兜底摘要", "cf-model", "Cloudflare"))

    def test_primary_error_uses_fallback(self):
        gate = os.path.join(tempfile.mkdtemp(), "gate")
        seen = []

        def fake(base, key, model, system, prompt, temperature=None):
            seen.append(model)
            if model == AS.OPENROUTER_MODEL:
                raise RuntimeError("429")
            return "兜底摘要"

        env = {"AI_BRIEF_USE_OPENROUTER": "1", "OPENROUTER_API_KEY": "or-key",
               "OPENROUTER_FALLBACK_MODELS": "", "AI_BRIEF_CF_GATE": gate,
               "LLM_API_KEY": "cf-key", "LLM_MODEL": "cf-model"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            text, model, route = AS.generate_summary("提示词", retries=1)
        self.assertEqual((text, model, route), ("兜底摘要", "cf-model", "Cloudflare"))
        self.assertEqual(len(seen), 2)


class TestOpenRouterMain(unittest.TestCase):
    """main() 的实验链端到端；_setup/_run 逐字复制，不继承原类以免重复计数。"""

    def _setup(self, tmp, n=4, or_key="or-key", cf_key="cf-key"):
        out = os.path.join(tmp, "ai-brief.html")
        items = [_item("近讯%d" % i, i + 1) for i in range(n)]
        accum = _write_accum(tmp, items)
        env = {"OUT_HTML": out, "AI_ACCUM_PATH": accum,
               "OPENROUTER_MODEL": AS.OPENROUTER_MODEL,
               "AI_BRIEF_CF_GATE": os.path.join(tmp, "cf-day-gate")}
        if or_key is not None:
            env["OPENROUTER_API_KEY"] = or_key
        if cf_key is not None:
            env["LLM_API_KEY"] = cf_key
            env["LLM_MODEL"] = "cf-model"
        return out, env, items

    def _run(self, env, fake):
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AD, "_LLM_RETRIES", 1), \
                mock.patch.object(AS.time, "sleep"), \
                mock.patch.object(AS, "call_text_openai", fake):
            return AB.main()

    def test_experimental_chain_falls_back_on_openrouter_error(self):
        tmp = tempfile.mkdtemp()
        out, env, _ = self._setup(tmp)
        env["AI_BRIEF_USE_OPENROUTER"] = "1"  # 实验开关才走这条链
        env["OPENROUTER_FALLBACK_MODELS"] = ""  # 单独验证「主模型挂 → CF 兜底」
        seen = []

        def fake(base, key, model, system, prompt, temperature=None):
            seen.append(model)
            if model == AS.OPENROUTER_MODEL:
                raise RuntimeError("429 rate limit")
            return "降级后的摘要"

        self.assertEqual(self._run(env, fake), 0)
        self.assertEqual(seen, [AS.OPENROUTER_MODEL, "cf-model"])
        page = open(out, encoding="utf-8").read()
        self.assertIn("降级后的摘要", page)
        self.assertIn("Cloudflare", page)

    def test_experimental_chain_honors_openrouter_model_env(self):
        tmp = tempfile.mkdtemp()
        out, env, _ = self._setup(tmp)
        env["AI_BRIEF_USE_OPENROUTER"] = "1"
        env["OPENROUTER_MODEL"] = "google/custom:free"
        fake = mock.MagicMock(return_value="定制模型摘要")
        self.assertEqual(self._run(env, fake), 0)
        self.assertEqual(fake.call_args[0][2], "google/custom:free")
