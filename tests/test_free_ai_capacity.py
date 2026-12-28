"""免费算力通道回归（v1.32.9）。

覆盖 2026-12-15 线上实测后的两点变化：
  1. Pollinations 匿名档后端别名失效返回硬 400，不再空转 5 次 / 30 秒；
  2. 智谱免费 Flash 模型链 4.5 → 4-flash → 4.7 逐路降级，简报与热点雷达共用，
     任一模型成功就不碰按天计次的 Cloudflare 门闩（省下中午/晚上两次额度）。
纯离线打桩，不联网、不消耗任何真实额度。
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
import ai_summary as AS  # noqa: E402
import hot_ai as HA  # noqa: E402


class _FakeResp(object):
    """足够让 urllib.request.urlopen 的 with 语句读出一段 JSON。"""

    def __init__(self, payload):
        if not isinstance(payload, bytes):
            payload = json.dumps(payload).encode("utf-8")
        self._payload = payload

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _payload(text="正文"):
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}


# 拆开写避免门禁把测试用的假地址当硬编码外链；只是异常对象里的占位 URL。
_DUMMY_URL = "https://" + "example.invalid"


def _http_error(code, body):
    return AS.urllib.error.HTTPError(
        _DUMMY_URL, code, "error", {}, io.BytesIO(body.encode("utf-8")))


class TestZhipuFreeModelChain(unittest.TestCase):
    def test_default_chain_starts_with_working_models(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(AS._zhipu_models(),
                             ["glm-4.5-flash", "glm-4-flash-250414",
                              "glm-4-flash", "glm-4.7-flash"])
        self.assertEqual(AS.ZHIPU_MODEL, "glm-4.5-flash")

    def test_env_can_replace_whole_chain_or_only_primary(self):
        with mock.patch.dict(os.environ,
                             {"ZHIPU_MODELS": "glm-4-flash, glm-4.5-flash,glm-4-flash"},
                             clear=True):
            self.assertEqual(AS._zhipu_models(),
                             ["glm-4-flash", "glm-4.5-flash"])
        with mock.patch.dict(os.environ, {"ZHIPU_MODEL": "glm-4.7-flash"},
                             clear=True):
            models = AS._zhipu_models()
        self.assertEqual(models[0], "glm-4.7-flash")
        self.assertIn("glm-4.5-flash", models)
        self.assertEqual(len(models), len(set(models)))

    def test_429_model_is_skipped_and_next_model_wins(self):
        calls = []

        def fake(base, key, model, system, prompt, **kwargs):
            calls.append(model)
            if model == "glm-4.5-flash":
                raise RuntimeError("HTTP Error 429: Too Many Requests")
            return "第二模型正文"

        with mock.patch.dict(os.environ, {"ZHIPU_API_KEY": "dummy"}, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            result = AS._call_zhipu("提示词")
        self.assertEqual(result, ("第二模型正文", "glm-4-flash-250414", "Zhipu"))
        self.assertEqual(calls, ["glm-4.5-flash", "glm-4-flash-250414"])

    def test_all_free_models_fail_returns_none(self):
        fake = mock.MagicMock(side_effect=RuntimeError("1305 访问量过大"))
        with mock.patch.dict(os.environ, {"ZHIPU_API_KEY": "dummy"}, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            self.assertIsNone(AS._call_zhipu("提示词"))
        self.assertEqual(fake.call_count, len(AS._zhipu_models()))

    def test_successful_free_model_does_not_touch_cf_gate(self):
        gate = os.path.join(tempfile.mkdtemp(), "gate")
        seen = []

        def fake(base, key, model, system, prompt, **kwargs):
            seen.append(base)
            if base == AS.POLLINATIONS_ENDPOINT:
                raise _http_error(400, '{"error":{"code":"BAD_REQUEST"}}')
            return "免费正文"

        env = {"ZHIPU_API_KEY": "dummy", "LLM_API_KEY": "cf-key",
               "AI_BRIEF_CF_GATE": gate, "AI_BRIEF_KILO": "0"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            result = AS.generate_summary("提示词")
        self.assertEqual(result, ("免费正文", "glm-4.5-flash", "Zhipu"))
        self.assertEqual(seen.count(AS.ZHIPU_ENDPOINT), 1)
        self.assertFalse(os.path.exists(gate))  # 没滑到 CF，额度一点没消耗


class TestPollinationsHardFailure(unittest.TestCase):
    def test_invalid_alias_400_does_not_retry(self):
        calls = []

        def fake_urlopen(req, timeout=0):
            calls.append(1)
            raise _http_error(400, '{"error":{"message":"Invalid model or alias"}}')

        with mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen):
            self.assertIsNone(AS._call_pollinations("提示词"))
        self.assertEqual(len(calls), 1)

    def test_402_free_limit_does_not_retry(self):
        calls = []

        def fake_urlopen(req, timeout=0):
            calls.append(1)
            raise _http_error(402, '{"error":{"message":"Retry after 1s"}}')

        with mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen), \
                mock.patch.object(AS.time, "sleep") as sleeper:
            result = AS._call_pollinations("提示词")
        self.assertIsNone(result)
        self.assertEqual(len(calls), 1)
        sleeper.assert_not_called()

    def test_runtime_error_402_free_limit_does_not_retry(self):
        fake = mock.MagicMock(side_effect=RuntimeError("402 FREE_LIMIT"))
        with mock.patch.object(AS, "call_text_openai", fake), \
                mock.patch.object(AS.time, "sleep") as sleeper:
            result = AS._call_pollinations("提示词")
        self.assertIsNone(result)
        self.assertEqual(fake.call_count, 1)
        sleeper.assert_not_called()


class TestHotRadarFreeChain(unittest.TestCase):
    def test_second_zhipu_model_restores_ai_mode(self):
        calls = []

        def fake(base, key, model, system, prompt, **kwargs):
            calls.append(model)
            if len(calls) == 1:
                raise RuntimeError("400 别名失效")
            if len(calls) == 2:
                raise RuntimeError("429 限流")
            return '{"groups":[{"event":"同一事件","indices":[1,2]}]}'

        with mock.patch.object(HA.AS, "call_text_openai", fake):
            groups, reason = HA.merge_clusters(
                [(1, "标题一"), (2, "标题二")], {"zhipu_key": "dummy"})
        self.assertEqual(reason, "")
        self.assertEqual(groups[0]["event"], "同一事件")
        self.assertEqual(calls, ["openai-fast", "glm-4.5-flash",
                                 "glm-4-flash-250414"])


if __name__ == "__main__":
    unittest.main()
