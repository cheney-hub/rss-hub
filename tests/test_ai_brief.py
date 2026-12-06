"""独立新增的近 4 小时 AI 中文简报页（Pi/ai_brief.py）离线测试。

用打桩代替真实 LLM 调用；**不触碰旧 ai-digest 页的任何断言**（那些仍在
tests/test_ai_digest.py 里）。覆盖窗口过滤、双通道降级、清洗转义、页面元信息
与「条目不足/两路失败保留上一期」的兜底。
"""
import io
import json
import os
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from email.utils import format_datetime
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "Pi"))
import ai_brief as AB  # noqa: E402
import ai_digest as AD  # noqa: E402
import ai_summary as AS  # noqa: E402

_OTHER_PAGES = ("index.html", "screen.html", "board.html", "subscribe.html",
                "ai-digest.html")


def _recent_date(minutes_ago=0):
    """当前时刻的 RFC822 日期（带本机偏移，窗口按绝对时刻比较）。"""
    return format_datetime(datetime.now().astimezone() - timedelta(minutes=minutes_ago))


def _item(title, minutes_ago=1):
    return {"title": title, "link": "http://x/" + title,
            "summary": "摘要" + title, "source": "来源X",
            "date_raw": _recent_date(minutes_ago)}


def _write_accum(tmp, items):
    p = os.path.join(tmp, "ai-accum.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump({"date": AD._today_local(), "items": items}, f, ensure_ascii=False)
    return p


class TestFilterRecentItems(unittest.TestCase):
    """近 4 小时窗口：date_raw 过滤、未来守卫、上限、跨零点。"""

    NOW = datetime(2026, 12, 6, 12, 0, tzinfo=AS.SGT)

    def _at(self, minutes_ago):
        dt = self.NOW - timedelta(minutes=minutes_ago)
        return {"title": "条目%d" % minutes_ago,
                "date_raw": format_datetime(dt)}

    def test_keeps_items_inside_window(self):
        got = AS.filter_recent_items([self._at(1), self._at(239)], now=self.NOW)
        self.assertEqual(len(got), 2)

    def test_drops_items_outside_window(self):
        got = AS.filter_recent_items([self._at(241), self._at(1440)], now=self.NOW)
        self.assertEqual(got, [])

    def test_drops_future_items(self):
        # 未来 pubDate 是脏数据（源站时钟跑快），不能混进当日简报
        got = AS.filter_recent_items([self._at(1), self._at(-60)], now=self.NOW)
        self.assertEqual([it["title"] for it in got], ["条目1"])

    def test_drops_unparseable_and_missing_dates(self):
        got = AS.filter_recent_items(
            [{"title": "无日期", "date_raw": ""},
             {"title": "坏日期", "date_raw": "不是日期"}, self._at(2)],
            now=self.NOW)
        self.assertEqual([it["title"] for it in got], ["条目2"])

    def test_caps_to_max_items(self):
        items = [self._at(i + 1) for i in range(AS.MAX_SUMMARY_ITEMS + 20)]
        got = AS.filter_recent_items(items, now=self.NOW)
        self.assertEqual(len(got), AS.MAX_SUMMARY_ITEMS)

    def test_cross_midnight_keeps_only_available_hours(self):
        # 00:00–02:00 的缓存只有 2 小时可用，不拿昨日 23:00 的稿子补窗口
        now = datetime(2026, 12, 6, 2, 0, tzinfo=AS.SGT)
        items = [{"title": "凌晨", "date_raw": format_datetime(
            now - timedelta(minutes=10))},
            {"title": "昨夜", "date_raw": format_datetime(
                now - timedelta(hours=5))}]
        self.assertEqual([it["title"] for it in AS.filter_recent_items(items, now=now)],
                         ["凌晨"])

    def test_window_label_is_sgt(self):
        self.assertEqual(AS.window_label(self.NOW),
                         "12-06 08:00 ~ 12-06 12:00 SGT")


class TestBuildSummaryPrompt(unittest.TestCase):
    def test_contains_numbered_items_source_and_snippet(self):
        items = [{"title": "甲新闻", "source": "甲源", "summary": "甲摘要",
                  "date_raw": ""}]
        prompt = AS.build_summary_prompt(items)
        self.assertIn("1. [甲源] 甲新闻", prompt)
        self.assertIn("甲摘要", prompt)
        self.assertIn("中文简报", prompt)

    def test_asks_for_prose_not_json(self):
        prompt = AS.build_summary_prompt([])
        self.assertIn("中文简报", prompt)
        self.assertNotIn("response_format", prompt)
        self.assertNotIn("JSON 对象", prompt)

    def test_snippet_truncated_to_80_chars(self):
        items = [{"title": "长摘要", "source": "S", "summary": "字" * 200,
                  "date_raw": ""}]
        prompt = AS.build_summary_prompt(items)
        self.assertIn("字" * 80 + "…", prompt)
        self.assertNotIn("字" * 81, prompt)


class TestCleanSummary(unittest.TestCase):
    def test_plain_text_kept(self):
        self.assertEqual(AS.clean_summary("  今天有三条要闻。  "), "今天有三条要闻。")

    def test_fenced_markdown_removed(self):
        raw = "```markdown\n第一段。\n\n第二段。\n```"
        self.assertEqual(AS.clean_summary(raw), "第一段。\n\n第二段。")

    def test_heading_list_and_bold_removed(self):
        raw = "## 今日简报\n- **重点一**：甲。\n* 重点二：乙。"
        self.assertEqual(AS.clean_summary(raw), "今日简报\n重点一：甲。\n重点二：乙。")

    def test_blank_lines_collapsed(self):
        self.assertEqual(AS.clean_summary("甲。\n\n\n\n乙。"), "甲。\n\n乙。")

    def test_non_string_and_blank_return_empty(self):
        self.assertEqual(AS.clean_summary(None), "")
        self.assertEqual(AS.clean_summary(["甲"]), "")
        self.assertEqual(AS.clean_summary("   "), "")


class TestRenderSummaryHtml(unittest.TestCase):
    def test_summary_text_is_html_escaped(self):
        page = AS.render_summary_html(
            "<script>alert(1)</script> & 甲", "m", "OpenRouter", "窗口", 3)
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertIn("&amp; 甲", page)

    def test_self_canonical_is_new_page_and_no_cross_links(self):
        page = AS.render_summary_html("摘要", "m", "Cloudflare", "窗口", 3)
        self.assertIn('<link rel="canonical" href="%s">' % AS.CANONICAL, page)
        self.assertIn("ai-brief.html", AS.CANONICAL)
        for other in _OTHER_PAGES:
            self.assertNotIn(other, page)

    def test_meta_reports_window_count_model_route(self):
        page = AS.render_summary_html(
            "摘要", "gemma-x", "Cloudflare", "12-06 08:00 ~ 12-06 12:00 SGT", 7)
        self.assertIn("12-06 08:00 ~ 12-06 12:00 SGT", page)
        self.assertIn("7 条 RSS 条目", page)
        self.assertIn("gemma-x", page)
        self.assertIn("Cloudflare", page)

    def test_paragraphs_become_separate_cards(self):
        page = AS.render_summary_html("甲。\n\n乙。", "m", "OpenRouter", "窗口", 3)
        self.assertIn('<p class="summary">甲。</p>', page)
        self.assertIn('<p class="summary">乙。</p>', page)


class TestCallTextOpenaiRequest(unittest.TestCase):
    def test_openrouter_body_has_model_and_no_json_mode(self):
        captured = {}

        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=0):
            captured["url"] = req.full_url
            captured["data"] = json.loads(req.data.decode("utf-8"))
            captured["headers"] = req.headers
            return FakeResp(json.dumps(
                {"choices": [{"message": {"content": "正文"}}]}).encode("utf-8"))

        with mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen):
            text = AS.call_text_openai(AS.OPENROUTER_ENDPOINT, "or-key",
                                       AS.OPENROUTER_MODEL, AS.SUMMARY_SYSTEM, "提示词")
        self.assertEqual(text, "正文")
        self.assertTrue(captured["url"].endswith("/api/v1/chat/completions"))
        self.assertEqual(captured["data"]["model"], AS.OPENROUTER_MODEL)
        self.assertNotIn("response_format", captured["data"])
        # 1.27.0 BugFix：OpenRouter 免费模型带 temperature 会 content=None，必须不传
        self.assertNotIn("temperature", captured["data"])
        self.assertGreaterEqual(captured["data"]["max_tokens"], 1500)
        self.assertIn("Bearer or-key", str(captured["headers"]))
        # urllib 会把 header 名规范化成 Http-referer / X-title，大小写不敏感地断言
        header_text = str(captured["headers"]).lower()
        self.assertIn("http-referer", header_text)
        self.assertIn("x-title", header_text)

    def test_empty_or_non_text_content_raises(self):
        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        # 推理模型 token 耗尽时 content 常是 None / "" —— 都不能当作成功
        for content in (123, None, "", "   "):
            payload = json.dumps(
                {"choices": [{"message": {"content": content}}]}).encode("utf-8")
            with mock.patch.object(AS.urllib.request, "urlopen",
                                   lambda *a, **k: FakeResp(payload)):
                with self.assertRaises(ValueError):
                    AS.call_text_openai(AS.OPENROUTER_ENDPOINT, "or-key",
                                        AS.OPENROUTER_MODEL, AS.SUMMARY_SYSTEM, "提示词")

    def test_default_max_tokens_is_at_least_1500(self):
        self.assertGreaterEqual(AS._SUMMARY_MAX_TOKENS, 1500)

    def test_temperature_only_sent_when_explicitly_requested(self):
        captured = {}

        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        payload = json.dumps(
            {"choices": [{"message": {"content": "正文"}}]}).encode("utf-8")

        def fake_urlopen(req, timeout=0):
            captured["data"] = json.loads(req.data.decode("utf-8"))
            return FakeResp(payload)

        with mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen):
            AS.call_text_openai(AS.OPENROUTER_ENDPOINT, "or-key", AS.OPENROUTER_MODEL,
                                AS.SUMMARY_SYSTEM, "提示词")
        self.assertNotIn("temperature", captured["data"])

        with mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen):
            AS.call_text_openai(AS.OPENROUTER_ENDPOINT, "or-key", AS.OPENROUTER_MODEL,
                                AS.SUMMARY_SYSTEM, "提示词", temperature=0.3)
        self.assertEqual(captured["data"]["temperature"], 0.3)

    def test_cloudflare_keeps_temperature_while_openrouter_does_not(self):
        seen = []

        def fake(base, key, model, system, prompt, temperature=None):
            seen.append((base, temperature))
            return "正文"

        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "or-key",
                                          "LLM_API_KEY": "cf-key"}, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            AS.generate_summary("提示词", retries=1)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][0], AS.OPENROUTER_ENDPOINT)
        self.assertIsNone(seen[0][1])  # OpenRouter 主通道不传 temperature

        seen.clear()
        with mock.patch.dict(os.environ, {"LLM_API_KEY": "cf-key"}, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            AS.generate_summary("提示词", retries=1)
        self.assertEqual(len(seen), 1)
        self.assertNotEqual(seen[0][0], AS.OPENROUTER_ENDPOINT)
        self.assertEqual(seen[0][1], AS._SUMMARY_TEMPERATURE)  # CF 维持原行为


class TestGenerateSummaryRoutes(unittest.TestCase):
    def test_primary_route_wins(self):
        fake = mock.MagicMock(return_value="主通道摘要")
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "or-key",
                                          "LLM_API_KEY": "cf-key"}, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            text, model, route = AS.generate_summary("提示词", retries=1)
        self.assertEqual((text, model, route),
                         ("主通道摘要", AS.OPENROUTER_MODEL, "OpenRouter"))
        self.assertEqual(fake.call_count, 1)

    def test_optional_model_override_is_used(self):
        fake = mock.MagicMock(return_value="定制模型摘要")
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "or-key"}, clear=True), \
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

        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "or-key",
                                          "LLM_API_KEY": "cf-key"}, clear=True), \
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

        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "or-key",
                                          "LLM_API_KEY": "cf-key"}, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            text, model, route = AS.generate_summary("提示词", retries=1)
        self.assertEqual((text, model, route), ("换模型后的正文", seen[-1], "OpenRouter"))
        self.assertEqual(len(seen), 2)

    def test_all_openrouter_models_fail_then_cloudflare(self):
        seen = []

        def fake(base, key, model, system, prompt, temperature=None):
            seen.append(model)
            if base == AS.OPENROUTER_ENDPOINT:
                raise RuntimeError("HTTP 429")
            return "CF 兜底摘要"

        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "or-key",
                                          "LLM_API_KEY": "cf-key",
                                          "LLM_MODEL": "cf-model"}, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            text, model, route = AS.generate_summary("提示词", retries=1)
        self.assertEqual((text, model, route), ("CF 兜底摘要", "cf-model", "Cloudflare"))
        self.assertEqual(len(seen), 4)  # 主 + 两个备模型 + CF

    def test_missing_primary_key_uses_fallback(self):
        fake = mock.MagicMock(return_value="兜底摘要")
        with mock.patch.dict(os.environ, {"LLM_API_KEY": "cf-key",
                                          "LLM_MODEL": "cf-model"}, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            text, model, route = AS.generate_summary("提示词", retries=1)
        self.assertEqual((text, model, route), ("兜底摘要", "cf-model", "Cloudflare"))

    def test_primary_error_uses_fallback(self):
        seen = []

        def fake(base, key, model, system, prompt, temperature=None):
            seen.append(model)
            if model == AS.OPENROUTER_MODEL:
                raise RuntimeError("429")
            return "兜底摘要"

        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "or-key",
                                          "OPENROUTER_FALLBACK_MODELS": "",
                                          "LLM_API_KEY": "cf-key",
                                          "LLM_MODEL": "cf-model"}, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            text, model, route = AS.generate_summary("提示词", retries=1)
        self.assertEqual((text, model, route), ("兜底摘要", "cf-model", "Cloudflare"))
        self.assertEqual(len(seen), 2)

    def test_both_routes_fail_returns_none(self):
        fake = mock.MagicMock(side_effect=RuntimeError("down"))
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "or-key",
                                          "LLM_API_KEY": "cf-key"}, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            self.assertEqual(AS.generate_summary("提示词", retries=1),
                             (None, "", ""))


class TestBriefMain(unittest.TestCase):
    """ai_brief.main() 的端到端（网络打桩），产物只写 ai-brief.html。"""

    def _setup(self, tmp, n=4, or_key="or-key", cf_key="cf-key"):
        out = os.path.join(tmp, "ai-brief.html")
        items = [_item("近讯%d" % i, i + 1) for i in range(n)]
        accum = _write_accum(tmp, items)
        env = {"OUT_HTML": out, "AI_ACCUM_PATH": accum,
               "OPENROUTER_MODEL": AS.OPENROUTER_MODEL}
        if or_key is not None:
            env["OPENROUTER_API_KEY"] = or_key
        if cf_key is not None:
            env["LLM_API_KEY"] = cf_key
            env["LLM_MODEL"] = "cf-model"
        return out, env, items

    def _run(self, env, fake):
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AD, "_LLM_RETRIES", 1), \
                mock.patch.object(AS, "call_text_openai", fake):
            return AB.main()

    def test_main_uses_openrouter_as_primary(self):
        tmp = tempfile.mkdtemp()
        out, env, _ = self._setup(tmp)
        fake = mock.MagicMock(return_value="第一段摘要。\n\n第二段摘要。")
        self.assertEqual(self._run(env, fake), 0)
        args = fake.call_args[0]
        self.assertTrue(args[0].startswith("https://" + "openrouter.ai/api/v1"))
        self.assertEqual(args[2], AS.OPENROUTER_MODEL)
        page = open(out, encoding="utf-8").read()
        self.assertIn("第一段摘要。", page)
        self.assertIn("OpenRouter", page)

    def test_page_reports_window_count_model_version_and_new_canonical(self):
        tmp = tempfile.mkdtemp()
        out, env, _ = self._setup(tmp, n=5)
        fake = mock.MagicMock(return_value="页面元信息摘要")
        self.assertEqual(self._run(env, fake), 0)
        page = open(out, encoding="utf-8").read()
        self.assertIn("5 条 RSS 条目", page)
        self.assertIn("窗口", page)
        self.assertIn(AS.OPENROUTER_MODEL, page)
        self.assertIn("v" + AS.AI_PAGE_VERSION, page)
        self.assertIn(AS.CANONICAL, page)

    def test_main_falls_back_to_cf_when_openrouter_key_missing(self):
        tmp = tempfile.mkdtemp()
        out, env, _ = self._setup(tmp, or_key=None)
        fake = mock.MagicMock(return_value="缺 key 后的兜底摘要")
        self.assertEqual(self._run(env, fake), 0)
        self.assertEqual(fake.call_count, 1)
        self.assertEqual(fake.call_args[0][2], "cf-model")
        page = open(out, encoding="utf-8").read()
        self.assertIn("缺 key 后的兜底摘要", page)
        self.assertIn("Cloudflare", page)

    def test_main_falls_back_on_openrouter_error(self):
        tmp = tempfile.mkdtemp()
        out, env, _ = self._setup(tmp)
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

    def test_main_honors_openrouter_model_env(self):
        tmp = tempfile.mkdtemp()
        out, env, _ = self._setup(tmp)
        env["OPENROUTER_MODEL"] = "google/custom:free"
        fake = mock.MagicMock(return_value="定制模型摘要")
        self.assertEqual(self._run(env, fake), 0)
        self.assertEqual(fake.call_args[0][2], "google/custom:free")

    def test_main_keeps_previous_when_both_routes_fail(self):
        tmp = tempfile.mkdtemp()
        out, env, _ = self._setup(tmp)
        with open(out, "w", encoding="utf-8") as f:
            f.write("<html>PREV</html>")
        fake = mock.MagicMock(side_effect=RuntimeError("network down"))
        self.assertEqual(self._run(env, fake), 0)
        self.assertEqual(open(out, encoding="utf-8").read(), "<html>PREV</html>")

    def test_main_keeps_previous_on_empty_summary(self):
        tmp = tempfile.mkdtemp()
        out, env, _ = self._setup(tmp)
        with open(out, "w", encoding="utf-8") as f:
            f.write("<html>PREV</html>")
        fake = mock.MagicMock(return_value="```markdown\n```")
        self.assertEqual(self._run(env, fake), 0)
        self.assertEqual(open(out, encoding="utf-8").read(), "<html>PREV</html>")

    def test_main_keeps_previous_when_window_too_small(self):
        tmp = tempfile.mkdtemp()
        out, env, _ = self._setup(tmp, n=2)
        with open(out, "w", encoding="utf-8") as f:
            f.write("<html>PREV</html>")
        fake = mock.MagicMock(return_value="不该生成的摘要")
        self.assertEqual(self._run(env, fake), 0)
        fake.assert_not_called()
        self.assertEqual(open(out, encoding="utf-8").read(), "<html>PREV</html>")

    def test_main_excludes_future_and_older_items(self):
        tmp = tempfile.mkdtemp()
        out, env, items = self._setup(tmp, n=4)
        extra = [_item("旧闻条目%d" % i, 300) for i in range(2)]
        extra += [_item("未来条目%d" % i, -60) for i in range(2)]
        _write_accum(tmp, items + extra)
        fake = mock.MagicMock(return_value="窗口摘要")
        self.assertEqual(self._run(env, fake), 0)
        prompt = fake.call_args[0][4]
        self.assertIn("近讯0", prompt)
        self.assertNotIn("旧闻条目", prompt)
        self.assertNotIn("未来条目", prompt)

    def test_main_caps_items_sent_to_model(self):
        tmp = tempfile.mkdtemp()
        out, env, items = self._setup(tmp, n=1)
        extra = [_item("窗口条目%03d" % i, 2 + (i % 180)) for i in range(110)]
        _write_accum(tmp, items + extra)
        fake = mock.MagicMock(return_value="限量摘要")
        self.assertEqual(self._run(env, fake), 0)
        prompt = fake.call_args[0][4]
        numbered = re.findall(r"^\d+\. \[", prompt, re.M)
        self.assertEqual(len(numbered), AS.MAX_SUMMARY_ITEMS)

    def test_main_skips_llm_when_window_signature_unchanged(self):
        tmp = tempfile.mkdtemp()
        out, env, items = self._setup(tmp)
        with open(out, "w", encoding="utf-8") as f:
            f.write("<html>PREV</html>")
        with open(out + ".sig", "w", encoding="utf-8") as f:
            f.write(AD._pool_signature(items))
        fake = mock.MagicMock(return_value="不会被用到")
        self.assertEqual(self._run(env, fake), 0)
        fake.assert_not_called()
        self.assertEqual(open(out, encoding="utf-8").read(), "<html>PREV</html>")

    def test_main_regenerates_when_signature_stale(self):
        tmp = tempfile.mkdtemp()
        out, env, _ = self._setup(tmp)
        with open(out, "w", encoding="utf-8") as f:
            f.write("<html>PREV</html>")
        with open(out + ".sig", "w", encoding="utf-8") as f:
            f.write("stale-signature")
        fake = mock.MagicMock(return_value="重算后的摘要")
        self.assertEqual(self._run(env, fake), 0)
        fake.assert_called_once()
        self.assertIn("重算后的摘要", open(out, encoding="utf-8").read())
        self.assertNotEqual(open(out + ".sig", encoding="utf-8").read(),
                            "stale-signature")

    def test_main_writes_placeholder_when_no_previous_and_both_fail(self):
        tmp = tempfile.mkdtemp()
        out, env, _ = self._setup(tmp)
        fake = mock.MagicMock(side_effect=RuntimeError("no route"))
        self.assertEqual(self._run(env, fake), 0)
        page = open(out, encoding="utf-8").read()
        self.assertIn(AS.CANONICAL, page)
        self.assertIn("无法生成", page)

    def test_main_logs_cross_midnight_available_window(self):
        fixed = datetime(2026, 12, 6, 2, 0, tzinfo=AS.SGT)

        class FixedDatetime(object):
            @classmethod
            def now(cls, tz=None):
                return fixed

        tmp = tempfile.mkdtemp()
        out, env, _ = self._setup(tmp, n=1)
        items = [{"title": "跨零点条目%d" % i, "link": "http://x/%d" % i,
                  "summary": "摘要", "source": "来源X",
                  "date_raw": format_datetime(fixed - timedelta(minutes=i + 5))}
                 for i in range(4)]
        _write_accum(tmp, items)
        fake = mock.MagicMock(return_value="跨零点摘要")
        logs = mock.MagicMock()
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AB, "datetime", FixedDatetime), \
                mock.patch.object(AD, "_today_local", lambda: "2026-12-06"), \
                mock.patch.object(AD, "_LLM_RETRIES", 1), \
                mock.patch.object(AB, "_log", logs), \
                mock.patch.object(AS, "call_text_openai", fake):
            self.assertEqual(AB.main(), 0)
        self.assertTrue(any("跨零点" in str(c) for c in logs.call_args_list))
        self.assertIn("跨零点条目0", fake.call_args[0][4])


if __name__ == "__main__":
    unittest.main()
