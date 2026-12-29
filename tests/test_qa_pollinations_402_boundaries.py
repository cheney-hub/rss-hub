"""QA 独立边界回归（v1.34.1）：只补打桩证据，不改工程师既有断言。

覆盖 402 各类变体、数字边界（1402 / 4020ms / 40200）、429/502/503 的 code 守卫、
HTTPError.read() 未被耗尽、失败分支的日志与统计、Kilo 第 0 层与实验链隔离、
以及退避参数零改动。全程离线打桩，不联网、不打印 key、不碰 Pi 真实文件。
"""
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "Pi"))
import ai_blockrun as BLOCKRUN  # noqa: E402
import ai_summary as AS  # noqa: E402

_DUMMY = "https://" + "example.invalid/openai"


def _http_error(code, reason, body=b"", headers=None):
    return AS.urllib.error.HTTPError(
        _DUMMY, code, reason, headers or {}, io.BytesIO(body))


class TestPollinations402Boundaries(unittest.TestCase):
    """v1.34.1 402 直接降级的独立边界证据。"""

    def test_numeric_boundaries_are_not_mistaken_for_402(self):
        """(?<!\\d)402(?!\\d) 不误伤 1402 / 4020ms / 40200 等包含 402 的数字。"""
        for text in ("upstream request id 1402 failed",
                     "read timeout after 4020ms",
                     "server status code=40200"):
            with self.subTest(text=text):
                self.assertTrue(AS._pollinations_retryable(RuntimeError(text)))

    def test_http_error_402_variants_not_retryable(self):
        """HTTPError 402 的 reason / Retry-After / body 变体一律不重试。"""
        cases = [
            ("FREE_LIMIT", {"Retry-After": "45"}, b'{"error":"FREE_LIMIT"}'),
            ("Payment Required", {"Retry-After": "45"}, b'{"hint":"402"}'),
            ("free_limit", {}, b""),
            ("Weird", {}, b""),
        ]
        for reason, headers, body in cases:
            with self.subTest(reason=reason):
                self.assertFalse(AS._pollinations_retryable(
                    _http_error(402, reason, body, headers)))

    def test_runtime_error_402_variants_not_retryable(self):
        """RuntimeError 文本中的 402 / FREE_LIMIT / PAYMENT_REQUIRED 不重试。"""
        for text in ("402 FREE_LIMIT", "free_limit", "402",
                     "FREE_LIMIT", "Payment Required", "PAYMENT_REQUIRED"):
            with self.subTest(text=text):
                self.assertFalse(AS._pollinations_retryable(RuntimeError(text)))

    def test_429_502_503_code_guard_overrides_402_in_body(self):
        """429/502/503 即使响应体含 402 FREE_LIMIT 也仍可重试。"""
        for code, reason in ((429, "TOO_MANY_REQUESTS"),
                             (502, "BAD_GATEWAY"),
                             (503, "SERVICE_UNAVAILABLE")):
            with self.subTest(code=code):
                exc = _http_error(code, reason, b'{"hint":"402 FREE_LIMIT"}')
                self.assertTrue(AS._pollinations_retryable(exc))

    def test_402_failure_branch_keeps_body_unread_and_records_failure_once(self):
        """402 不调用 _error_detail，HTTPError.read() 不被耗尽，失败统计只写一次。"""
        body = b'{"error":"FREE_LIMIT","Retry-After":"45"}'
        exc = _http_error(402, "Payment Required", body, {"Retry-After": "45"})
        with mock.patch.object(AS, "call_text_openai", side_effect=exc), \
                mock.patch.object(AS, "_error_detail") as detail, \
                mock.patch.object(AS.time, "sleep") as sleeper, \
                mock.patch.object(AS, "record_model_result") as record, \
                mock.patch.object(AS, "_log") as log:
            result = AS._call_pollinations("提示词")
        self.assertIsNone(result)
        self.assertEqual(exc.read(), body)
        detail.assert_not_called()
        sleeper.assert_not_called()
        record.assert_called_once()
        self.assertEqual(record.call_args[0][:3],
                         ("pollinations", AS.POLLINATIONS_MODEL, False))
        self.assertEqual(len(log.call_args_list), 1)
        self.assertIn("不可重试错误", log.call_args[0][0])

    def test_402_variants_never_sleep_in_call_pollinations(self):
        """各 402 变体走完 _call_pollinations 均为 1 次调用、零 sleep、返回 None。"""
        errors = [
            RuntimeError("402 FREE_LIMIT"),
            RuntimeError("free_limit"),
            RuntimeError("402"),
            RuntimeError("Payment Required: free tier exhausted"),
            _http_error(402, "FREE_LIMIT", b'{"error":"FREE_LIMIT"}',
                        {"Retry-After": "45"}),
            _http_error(402, "Payment Required", b'{}'),
        ]
        for exc in errors:
            with self.subTest(exc=str(exc)):
                fake = mock.MagicMock(side_effect=exc)
                with mock.patch.object(AS, "call_text_openai", fake), \
                        mock.patch.object(AS.time, "sleep") as sleeper:
                    self.assertIsNone(AS._call_pollinations("提示词"))
                self.assertEqual(fake.call_count, 1)
                sleeper.assert_not_called()

    def test_402_direct_degrade_does_not_touch_cf_gate(self):
        """Kilo 关停 + Pollinations 402 时降级到智谱，CF 门闩零消耗。"""
        gate = os.path.join(tempfile.mkdtemp(), "gate")
        seen = []

        def fake(base, key, model, system, prompt, **kwargs):
            seen.append(base)
            if base == AS.POLLINATIONS_ENDPOINT:
                raise _http_error(402, "FREE_LIMIT", b'{"error":"FREE_LIMIT"}',
                                  {"Retry-After": "45"})
            return "智谱正文"

        env = {"AI_BRIEF_KILO": "0", "ZHIPU_API_KEY": "dummy",
               "AI_BRIEF_CF_GATE": gate, "LLM_API_KEY": "cf-key"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake), \
                mock.patch.object(BLOCKRUN, "call_blockrun_summary",
                                  return_value=None) as blockrun, \
                mock.patch.object(AS.time, "sleep") as sleeper:
            result = AS.generate_summary("提示词")
        self.assertEqual(result, ("智谱正文", AS.ZHIPU_MODEL, "Zhipu"))
        self.assertEqual(seen, [AS.POLLINATIONS_ENDPOINT, AS.ZHIPU_ENDPOINT])
        blockrun.assert_called_once()
        sleeper.assert_not_called()
        self.assertFalse(os.path.exists(gate))

    def test_kilo_success_never_reaches_pollinations(self):
        """Kilo 第 0 层命中时完全不触达 Pollinations 与 CF 门闩。"""
        gate = os.path.join(tempfile.mkdtemp(), "gate")
        with mock.patch.object(AS.KILO, "call_kilo_summary",
                               return_value=("Kilo正文", "kilo-model", "Kilo")), \
                mock.patch.object(AS, "call_text_openai") as cto, \
                mock.patch.dict(os.environ, {"AI_BRIEF_KILO": "1",
                                             "AI_BRIEF_CF_GATE": gate},
                                clear=True):
            result = AS.generate_summary("提示词")
        self.assertEqual(result, ("Kilo正文", "kilo-model", "Kilo"))
        cto.assert_not_called()
        self.assertFalse(os.path.exists(gate))

    def test_experimental_openrouter_chain_unaffected(self):
        """AI_BRIEF_USE_OPENROUTER=1 实验链不插 Kilo / Pollinations。"""
        with mock.patch.object(AS, "_generate_openrouter_experimental",
                               return_value=("实验正文", "m", "OpenRouter")) as exp, \
                mock.patch.object(AS.KILO, "call_kilo_summary") as kilo, \
                mock.patch.object(AS, "_call_pollinations") as pol, \
                mock.patch.dict(os.environ, {"AI_BRIEF_USE_OPENROUTER": "1"},
                                clear=True):
            result = AS.generate_summary("提示词")
        self.assertEqual(result, ("实验正文", "m", "OpenRouter"))
        exp.assert_called_once()
        kilo.assert_not_called()
        pol.assert_not_called()

    def test_wait_and_max_retries_constants_unchanged(self):
        """_pollinations_wait 退避与 _POLLINATIONS_MAX_RETRIES 逐字节语义零改动。"""
        self.assertEqual(AS._POLLINATIONS_MAX_RETRIES, 4)
        with mock.patch.object(AS.random, "uniform", return_value=12.5):
            self.assertEqual(AS._pollinations_wait(
                RuntimeError("429 Retry-After: 3"), 1), 6.0)
            self.assertEqual(AS._pollinations_wait(
                _http_error(503, "SERVICE_UNAVAILABLE"), 1), 12.5)
        self.assertEqual(AS._pollinations_wait(
            RuntimeError("connection reset"), 2), 4.0)


if __name__ == "__main__":
    unittest.main()
