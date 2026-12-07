"""近 4 小时 AI 中文简报页（Pi/ai_brief.py）离线测试：打桩代替真实 LLM，
覆盖窗口过滤、三层降级链（Pollinations→智谱→CF）、CF 日门闩、清洗转义、
页面元信息与「条目不足 / 全挂保留上一期」兜底；不碰旧 ai-digest 页断言（在 test_ai_digest.py）。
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

# 生产默认只在夜间放行 CF；历史用例不依赖真实时钟，统一放开。
# 夜间档行为由 TestThreeTierChain 的专门用例（显式 env）覆盖。
_CF_HOURS_PRODUCTION_DEFAULT = AS.CF_HOURS_DEFAULT


def setUpModule():
    AS.CF_HOURS_DEFAULT = "00-23"


def _fixed_datetime(hour):
    """返回可 patch 到 AS.datetime 的定点时钟（SGT 指定小时）。"""
    fixed = datetime(2026, 12, 6, hour, 0, tzinfo=AS.SGT)

    class FixedDatetime(object):
        @classmethod
        def now(cls, tz=None):
            return fixed

    return FixedDatetime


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


class _FakeResp(io.BytesIO):
    """urlopen 上下文管理器打桩：body 由构造时给定。"""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _payload(text="正文"):
    return json.dumps({"choices": [{"message": {"content": text}}]}).encode("utf-8")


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

    def test_pollinations_promotion_tail_removed(self):
        raw = "第一段。\n\n第二段。\n\nPowered by pollinations.ai"
        self.assertEqual(AS.clean_summary(raw), "第一段。\n\n第二段。")
        # 正文里正常出现平台名不能被误删
        self.assertIn("pollinations", AS.clean_summary("pollinations 推出新功能。"))


class TestRenderSummaryHtml(unittest.TestCase):
    def test_summary_text_is_html_escaped(self):
        page = AS.render_summary_html(
            "<script>alert(1)</script> & 甲", "m", "OpenRouter", "窗口", 3)
        # 恶意串原文绝不能进正文；页面里唯一的 <script> 是配色脚本（见下一条用例）
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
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
        self.assertIn("7 条 RSS 新闻", page)
        self.assertIn("gemma-x", page)
        self.assertIn("Cloudflare", page)

    def test_paragraphs_become_separate_cards(self):
        page = AS.render_summary_html("甲。\n\n乙。", "m", "OpenRouter", "窗口", 3)
        self.assertIn('<p class="summary">甲。</p>', page)
        self.assertIn('<p class="summary">乙。</p>', page)

    def test_theme_variables_and_inline_script_are_self_contained(self):
        """配色走 CSS 变量 + head 内联脚本：零外部请求、确定性无重复。"""
        page = AS.render_summary_html("摘要", "m", "Cloudflare", "窗口", 3)
        for var in ("--bg", "--card", "--ink", "--ac", "--muted", "--bd"):  # 底色/卡片/正文/强调等
            self.assertIn("var(" + var + ",", page)
            self.assertIn("set('" + var.lstrip("-") + "'", page)
        head = page.split("</head>", 1)[0]     # 脚本须在 head 同步执行，绘制首屏前设好变量
        self.assertIn("<script>", head)
        self.assertIn("setProperty", head)
        # 100 天不重复：localStorage 计数器 + LCG 满周期 + 相邻色相规避（不再靠随机）
        for anchor in ("localStorage", "M=12960", "A=6121", "aiSum.theme.v1", "lastBand"):
            self.assertIn(anchor, head)
        self.assertNotIn("Math.random", head)
        for ext in ("<link rel=\"stylesheet\"", "@import"):  # 零外部请求；beacon 由 serve 层注入
            self.assertNotIn(ext, page)
        for bad in ("eval(", "document.write", "innerHTML"):  # 正文仍是服务端转义后的纯文本
            self.assertNotIn(bad, page)

    def test_footer_has_back_link_to_reader(self):
        """页脚要有返回阅读页的同目录相对链接（产物在 /rss 下，reader 也在 /rss 下）。"""
        page = AS.render_summary_html("摘要", "m", "Cloudflare", "窗口", 3)
        self.assertIn('<a href="./reader.html">返回 RSS 新闻阅读页</a>', page)

    def test_server_output_is_deterministic(self):
        """同一入参两次渲染逐字节相同：随机只在客户端，服务端产物可缓存、可比指纹。"""
        with mock.patch.object(AS.time, "strftime", return_value="2026-12-06 20:00"):
            a = AS.render_summary_html("摘要", "m", "Cloudflare", "窗口", 3)
            b = AS.render_summary_html("摘要", "m", "Cloudflare", "窗口", 3)
        self.assertEqual(a, b)


class TestCallTextOpenaiRequest(unittest.TestCase):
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

    def test_empty_or_non_text_content_raises(self):
        for content in (123, None, "", "   "):
            payload = json.dumps(
                {"choices": [{"message": {"content": content}}]}).encode("utf-8")
            with mock.patch.object(AS.urllib.request, "urlopen",
                                   lambda *a, **k: _FakeResp(payload)):
                with self.assertRaises(ValueError):
                    AS.call_text_openai(AS.OPENROUTER_ENDPOINT, "or-key",
                                        AS.OPENROUTER_MODEL, AS.SUMMARY_SYSTEM, "提示词")

    def test_default_max_tokens_is_at_least_1500(self):
        self.assertGreaterEqual(AS._SUMMARY_MAX_TOKENS, 1500)

    def test_temperature_only_sent_when_explicitly_requested(self):
        captured = {}

        def fake_urlopen(req, timeout=0):
            captured["data"] = json.loads(req.data.decode("utf-8"))
            return _FakeResp(_payload())

        with mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen):
            AS.call_text_openai(AS.OPENROUTER_ENDPOINT, "or-key", AS.OPENROUTER_MODEL,
                                AS.SUMMARY_SYSTEM, "提示词")
        self.assertNotIn("temperature", captured["data"])

        with mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen):
            AS.call_text_openai(AS.OPENROUTER_ENDPOINT, "or-key", AS.OPENROUTER_MODEL,
                                AS.SUMMARY_SYSTEM, "提示词", temperature=0.3)
        self.assertEqual(captured["data"]["temperature"], 0.3)

    def test_extra_body_merged_into_request(self):
        captured = {}

        def fake_urlopen(req, timeout=0):
            captured["data"] = json.loads(req.data.decode("utf-8"))
            return _FakeResp(_payload())

        extra = {"thinking": {"type": "disabled"}, "stream": False}
        with mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen):
            AS.call_text_openai(AS.ZHIPU_ENDPOINT, "dummy", AS.ZHIPU_MODEL,
                                AS.SUMMARY_SYSTEM, "提示词", extra_body=extra)
        self.assertEqual(captured["data"]["thinking"], {"type": "disabled"})
        self.assertIs(captured["data"]["stream"], False)
        self.assertNotIn("response_format", captured["data"])

    def test_include_system_false_sends_only_user_message(self):
        captured = {}

        def fake_urlopen(req, timeout=0):
            captured["data"] = json.loads(req.data.decode("utf-8"))
            return _FakeResp(_payload())

        with mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen):
            AS.call_text_openai(AS.POLLINATIONS_ENDPOINT,
                                AS.POLLINATIONS_PLACEHOLDER_KEY,
                                AS.POLLINATIONS_MODEL, AS.SUMMARY_SYSTEM, "提示词",
                                include_system=False, timeout=90)
        messages = captured["data"]["messages"]
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["role"], "user")
        self.assertEqual(messages[0]["content"], "提示词")

    def test_cloudflare_keeps_temperature_while_openrouter_does_not(self):
        seen = []

        def fake(base, key, model, system, prompt, temperature=None):
            seen.append((base, temperature))
            return "正文"

        env = {"AI_BRIEF_USE_OPENROUTER": "1", "OPENROUTER_API_KEY": "or-key",
               "LLM_API_KEY": "cf-key"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            AS.generate_summary("提示词", retries=1)
        self.assertEqual(seen[0][0], AS.OPENROUTER_ENDPOINT)
        self.assertIsNone(seen[0][1])  # OpenRouter 实验链不传 temperature

        seen.clear()
        gate = os.path.join(tempfile.mkdtemp(), "gate")
        env = {"AI_BRIEF_CF_GATE": gate, "LLM_API_KEY": "cf-key"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            AS._call_cloudflare_once("提示词")
        self.assertNotEqual(seen[0][0], AS.OPENROUTER_ENDPOINT)
        self.assertEqual(seen[0][1], AS._SUMMARY_TEMPERATURE)  # CF 维持原行为


class TestGenerateSummaryRoutes(unittest.TestCase):
    def test_default_uses_pollinations_first(self):
        fake = mock.MagicMock(return_value="生产摘要")
        env = {"OPENROUTER_API_KEY": "or-key", "LLM_API_KEY": "cf-key",
               "LLM_MODEL": "cf-model", "ZHIPU_API_KEY": "dummy"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            text, model, route = AS.generate_summary("提示词", retries=3)
        self.assertEqual((text, model, route),
                         ("生产摘要", AS.POLLINATIONS_MODEL, "Pollinations"))
        self.assertEqual(fake.call_count, 1)  # 第一层成功就不再往下走
        args = fake.call_args[0]
        self.assertEqual(args[0], AS.POLLINATIONS_ENDPOINT)
        self.assertEqual(args[1], AS.POLLINATIONS_PLACEHOLDER_KEY)
        self.assertEqual(args[2], AS.POLLINATIONS_MODEL)
        self.assertEqual(fake.call_args.kwargs["temperature"],
                         AS._POLLINATIONS_TEMPERATURE)
        self.assertIs(fake.call_args.kwargs["include_system"], False)
        self.assertEqual(fake.call_args.kwargs["timeout"], AS._POLLINATIONS_TIMEOUT)

    def test_all_three_routes_fail_returns_none(self):
        fake = mock.MagicMock(side_effect=RuntimeError("down"))
        env = {"ZHIPU_API_KEY": "dummy", "LLM_API_KEY": "cf-key"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS.time, "sleep"), \
                mock.patch.object(AS, "call_text_openai", fake):
            self.assertEqual(AS.generate_summary("提示词", retries=3),
                             (None, "", ""))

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

    def test_both_routes_fail_returns_none(self):
        fake = mock.MagicMock(side_effect=RuntimeError("down"))
        env = {"AI_BRIEF_USE_OPENROUTER": "1", "OPENROUTER_API_KEY": "or-key",
               "LLM_API_KEY": "cf-key"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            self.assertEqual(AS.generate_summary("提示词", retries=1),
                             (None, "", ""))


class TestThreeTierChain(unittest.TestCase):
    """三层默认链：Pollinations → 智谱 → CF（日门闩）。"""

    def test_pollinations_success_skips_other_layers(self):
        fake = mock.MagicMock(return_value="第一层正文")
        env = {"ZHIPU_API_KEY": "dummy", "LLM_API_KEY": "cf-key"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            result = AS.generate_summary("提示词")
        self.assertEqual(result, ("第一层正文", AS.POLLINATIONS_MODEL, "Pollinations"))
        self.assertEqual(fake.call_count, 1)

    def test_pollinations_failure_goes_to_zhipu(self):
        gate = os.path.join(tempfile.mkdtemp(), "gate")
        seen = []

        def fake(base, key, model, system, prompt, temperature=None, **kwargs):
            seen.append(base)
            if base == AS.POLLINATIONS_ENDPOINT:
                raise RuntimeError("402 FREE_LIMIT")
            return "智谱正文"

        env = {"ZHIPU_API_KEY": "dummy", "AI_BRIEF_CF_GATE": gate,
               "LLM_API_KEY": "cf-key"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS.time, "sleep"), \
                mock.patch.object(AS, "call_text_openai", fake):
            result = AS.generate_summary("提示词")
        self.assertEqual(result, ("智谱正文", AS.ZHIPU_MODEL, "Zhipu"))
        self.assertEqual(seen[0], AS.POLLINATIONS_ENDPOINT)
        self.assertEqual(seen[-1], AS.ZHIPU_ENDPOINT)  # 重试耗尽才进第二层
        self.assertLessEqual(len(seen), 1 + AS._POLLINATIONS_MAX_RETRIES + 1)

    def test_zhipu_without_key_skips_to_cloudflare(self):
        gate = os.path.join(tempfile.mkdtemp(), "gate")
        seen = []

        def fake(base, key, model, system, prompt, temperature=None, **kwargs):
            seen.append(base)
            if base == AS.POLLINATIONS_ENDPOINT:
                raise RuntimeError("503")
            return "兜底正文"

        env = {"AI_BRIEF_CF_GATE": gate, "LLM_API_KEY": "cf-key",
               "LLM_MODEL": "cf-model"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS.time, "sleep"), \
                mock.patch.object(AS, "call_text_openai", fake):
            result = AS.generate_summary("提示词")
        self.assertEqual(result, ("兜底正文", "cf-model", "Cloudflare"))
        self.assertEqual(seen[0], AS.POLLINATIONS_ENDPOINT)
        # 末层确实被调用：最后一次不是前两层端点
        self.assertNotIn(seen[-1], (AS.POLLINATIONS_ENDPOINT, AS.ZHIPU_ENDPOINT))
        self.assertNotIn(AS.ZHIPU_ENDPOINT, seen)  # 无 key 整层跳过

    def test_three_tiers_all_fail_returns_none(self):
        gate = os.path.join(tempfile.mkdtemp(), "gate")
        fake = mock.MagicMock(side_effect=RuntimeError("down"))
        env = {"ZHIPU_API_KEY": "dummy", "AI_BRIEF_CF_GATE": gate,
               "LLM_API_KEY": "cf-key"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS.time, "sleep"), \
                mock.patch.object(AS, "call_text_openai", fake):
            self.assertEqual(AS.generate_summary("提示词"), (None, "", ""))

    def test_cf_gate_same_day_skips(self):
        gate = os.path.join(tempfile.mkdtemp(), "gate")
        with open(gate, "w", encoding="utf-8") as f:
            f.write(datetime.now(AS.SGT).strftime("%Y-%m-%d"))
        fake = mock.MagicMock(return_value="不该被调用")
        env = {"AI_BRIEF_CF_GATE": gate, "LLM_API_KEY": "cf-key"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            self.assertIsNone(AS._call_cloudflare_once("提示词"))
        fake.assert_not_called()

    def test_cf_gate_next_day_resets(self):
        gate = os.path.join(tempfile.mkdtemp(), "gate")
        yesterday = (datetime.now(AS.SGT) - timedelta(days=1)).strftime("%Y-%m-%d")
        with open(gate, "w", encoding="utf-8") as f:
            f.write(yesterday)
        fake = mock.MagicMock(return_value="跨日正文")
        env = {"AI_BRIEF_CF_GATE": gate, "LLM_API_KEY": "cf-key"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            result = AS._call_cloudflare_once("提示词")
        self.assertEqual(result[0], "跨日正文")
        self.assertEqual(fake.call_count, 1)
        self.assertEqual(open(gate, encoding="utf-8").read().strip(),
                         datetime.now(AS.SGT).strftime("%Y-%m-%d"))

    def test_cf_gate_written_even_when_call_fails(self):
        gate = os.path.join(tempfile.mkdtemp(), "gate")
        fake = mock.MagicMock(side_effect=RuntimeError("CF down"))
        env = {"AI_BRIEF_CF_GATE": gate, "LLM_API_KEY": "cf-key"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            self.assertIsNone(AS._call_cloudflare_once("提示词"))
        self.assertEqual(open(gate, encoding="utf-8").read().strip(),
                         datetime.now(AS.SGT).strftime("%Y-%m-%d"))
        # 同一天再调一次直接跳过，不会重试风暴
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            self.assertIsNone(AS._call_cloudflare_once("提示词"))
        self.assertEqual(fake.call_count, 1)

    def test_cf_hours_production_default_is_night_only(self):
        self.assertEqual(_CF_HOURS_PRODUCTION_DEFAULT, "20-23")

    def test_daytime_skips_cloudflare_without_consuming_day_gate(self):
        gate = os.path.join(tempfile.mkdtemp(), "gate")
        seen = []

        def fake(base, key, model, system, prompt, temperature=None, **kwargs):
            seen.append(base)
            if base in (AS.POLLINATIONS_ENDPOINT, AS.ZHIPU_ENDPOINT):
                raise RuntimeError("upstream down")
            return "不该被调用的 CF 正文"

        env = {"AI_BRIEF_CF_HOURS": "20-23", "ZHIPU_API_KEY": "dummy",
               "AI_BRIEF_CF_GATE": gate, "LLM_API_KEY": "cf-key"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "datetime", _fixed_datetime(12)), \
                mock.patch.object(AS.time, "sleep"), \
                mock.patch.object(AS, "call_text_openai", fake):
            result = AS.generate_summary("提示词")
        self.assertEqual(result, (None, "", ""))
        self.assertTrue(all(b in (AS.POLLINATIONS_ENDPOINT, AS.ZHIPU_ENDPOINT)
                            for b in seen))
        self.assertFalse(os.path.exists(gate))  # 白天不消耗当天额度

    def test_night_hours_calls_cloudflare_once(self):
        gate = os.path.join(tempfile.mkdtemp(), "gate")
        seen = []

        def fake(base, key, model, system, prompt, temperature=None, **kwargs):
            seen.append(base)
            if base in (AS.POLLINATIONS_ENDPOINT, AS.ZHIPU_ENDPOINT):
                raise RuntimeError("upstream down")
            return "夜间兜底正文"

        env = {"AI_BRIEF_CF_HOURS": "20-23", "ZHIPU_API_KEY": "dummy",
               "AI_BRIEF_CF_GATE": gate, "LLM_API_KEY": "cf-key",
               "LLM_MODEL": "cf-model"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "datetime", _fixed_datetime(20)), \
                mock.patch.object(AS.time, "sleep"), \
                mock.patch.object(AS, "call_text_openai", fake):
            result = AS.generate_summary("提示词")
        self.assertEqual(result, ("夜间兜底正文", "cf-model", "Cloudflare"))
        self.assertNotIn(seen[-1], (AS.POLLINATIONS_ENDPOINT, AS.ZHIPU_ENDPOINT))
        self.assertEqual(open(gate, encoding="utf-8").read().strip(), "2026-12-06")

    def test_night_hours_skips_when_day_gate_already_taken(self):
        gate = os.path.join(tempfile.mkdtemp(), "gate")
        with open(gate, "w", encoding="utf-8") as f:
            f.write("2026-12-06")
        fake = mock.MagicMock(return_value="不该被调用")
        env = {"AI_BRIEF_CF_HOURS": "20-23", "AI_BRIEF_CF_GATE": gate,
               "LLM_API_KEY": "cf-key"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "datetime", _fixed_datetime(20)), \
                mock.patch.object(AS, "call_text_openai", fake):
            self.assertIsNone(AS._call_cloudflare_once("提示词"))
        fake.assert_not_called()

    def test_classic_endpoint_is_complete_url_without_subpath(self):
        captured = {}

        def fake_urlopen(req, timeout=0):
            captured["url"] = req.full_url
            return _FakeResp(_payload("正文"))

        with mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen):
            AS._call_pollinations("提示词")
        self.assertEqual(captured["url"], AS.POLLINATIONS_ENDPOINT)
        self.assertTrue(captured["url"].endswith("/openai"))

    def test_new_platform_model_uses_publisher_format(self):
        self.assertEqual(AS.POLLINATIONS_KEY_MODEL,
                         "z-ai/glm-5.3-flash,qwen/qwen3.8-flash")

    def test_zhipu_body_has_thinking_disabled_and_no_response_format(self):
        captured = {}

        def fake_urlopen(req, timeout=0):
            captured["data"] = json.loads(req.data.decode("utf-8"))
            captured["url"] = req.full_url
            return _FakeResp(_payload("智谱正文"))

        env = {"ZHIPU_API_KEY": "dummy"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen):
            result = AS._call_zhipu("提示词")
        self.assertEqual(result[0], "智谱正文")
        self.assertEqual(captured["data"]["thinking"], {"type": "disabled"})
        self.assertIs(captured["data"]["stream"], False)
        self.assertNotIn("response_format", captured["data"])
        self.assertTrue(captured["url"].endswith("/v4/chat/completions"))

    def test_zhipu_accepts_bigmodel_key_alias(self):
        fake = mock.MagicMock(return_value="别名 key 正文")
        env = {"BIGMODEL_API_KEY": "dummy"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            self.assertEqual(AS._call_zhipu("提示词")[0], "别名 key 正文")
        self.assertEqual(fake.call_args[0][1], "dummy")

    def test_zhipu_ignores_reasoning_content(self):
        payload = json.dumps({"choices": [{"message": {
            "content": None, "reasoning_content": "不能当正文"}}]}).encode("utf-8")
        with mock.patch.dict(os.environ, {"ZHIPU_API_KEY": "dummy"}, clear=True), \
                mock.patch.object(AS.urllib.request, "urlopen",
                                  lambda *a, **k: _FakeResp(payload)):
            self.assertIsNone(AS._call_zhipu("提示词"))

    def test_pollinations_402_retries_then_success(self):
        seen = []

        def fake_urlopen(req, timeout=0):
            seen.append(1)
            if len(seen) == 1:
                raise AS.urllib.error.HTTPError(
                    req.full_url, 402, "FREE_LIMIT", {},
                    io.BytesIO(b'{"message":"Retry after 2s"}'))
            return _FakeResp(_payload("重试后正文"))

        with mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen), \
                mock.patch.object(AS.time, "sleep") as sleeper:
            result = AS._call_pollinations("提示词")
        self.assertEqual(result[0], "重试后正文")
        self.assertEqual(len(seen), 2)
        self.assertGreaterEqual(sleeper.call_args[0][0], 5.0)

    def test_pollinations_503_retries_then_success(self):
        seen = []

        def fake_urlopen(req, timeout=0):
            seen.append(1)
            if len(seen) == 1:
                raise AS.urllib.error.HTTPError(
                    req.full_url, 503, "SERVICE_UNAVAILABLE", {}, io.BytesIO(b""))
            return _FakeResp(_payload("恢复后正文"))

        with mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen), \
                mock.patch.object(AS.time, "sleep") as sleeper:
            result = AS._call_pollinations("提示词")
        self.assertEqual(result[0], "恢复后正文")
        self.assertEqual(len(seen), 2)
        self.assertGreaterEqual(sleeper.call_args[0][0], 10.0)
        self.assertLessEqual(sleeper.call_args[0][0], 15.0)

    def test_pollinations_429_retries_with_retry_after_header(self):
        seen = []

        def fake_urlopen(req, timeout=0):
            seen.append(1)
            if len(seen) == 1:
                raise AS.urllib.error.HTTPError(
                    req.full_url, 429, "TOO_MANY_REQUESTS",
                    {"Retry-After": "7"}, io.BytesIO(b""))
            return _FakeResp(_payload("429 后正文"))

        with mock.patch.object(AS.urllib.request, "urlopen", fake_urlopen), \
                mock.patch.object(AS.time, "sleep") as sleeper:
            result = AS._call_pollinations("提示词")
        self.assertEqual(result[0], "429 后正文")
        self.assertEqual(len(seen), 2)
        self.assertGreaterEqual(sleeper.call_args[0][0], 10.0)

    def test_pollinations_key_platform_when_switch_on(self):
        fake = mock.MagicMock(return_value="新平台正文")
        env = {"POLLINATIONS_USE_KEY": "1", "POLLINATIONS_API_KEY": "dummy"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            result = AS._call_pollinations("提示词")
        self.assertEqual(result[:2], ("新平台正文", AS.POLLINATIONS_KEY_MODEL))
        self.assertEqual(fake.call_args[0][0], AS.POLLINATIONS_KEY_ENDPOINT)
        self.assertEqual(fake.call_args[0][1], "dummy")

    def test_pollinations_key_switch_without_key_uses_anonymous(self):
        fake = mock.MagicMock(return_value="匿名正文")
        env = {"POLLINATIONS_USE_KEY": "1"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AS, "call_text_openai", fake):
            result = AS._call_pollinations("提示词")
        self.assertEqual(result[1], AS.POLLINATIONS_MODEL)
        self.assertEqual(fake.call_args[0][1], AS.POLLINATIONS_PLACEHOLDER_KEY)


class TestBriefMain(unittest.TestCase):
    """ai_brief.main() 的端到端（网络打桩），产物只写 ai-brief.html。"""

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

    def test_main_uses_pollinations_by_default(self):
        tmp = tempfile.mkdtemp()
        out, env, _ = self._setup(tmp)
        fake = mock.MagicMock(return_value="第一段摘要。\n\n第二段摘要。")
        self.assertEqual(self._run(env, fake), 0)
        args = fake.call_args[0]
        self.assertEqual(args[0], AS.POLLINATIONS_ENDPOINT)  # 生产第一层
        self.assertEqual(args[2], AS.POLLINATIONS_MODEL)
        self.assertEqual(fake.call_count, 1)
        page = open(out, encoding="utf-8").read()
        self.assertIn("第一段摘要。", page)
        self.assertIn("Pollinations", page)

    def test_page_reports_window_count_model_version_and_new_canonical(self):
        tmp = tempfile.mkdtemp()
        out, env, _ = self._setup(tmp, n=5)
        fake = mock.MagicMock(return_value="页面元信息摘要")
        self.assertEqual(self._run(env, fake), 0)
        page = open(out, encoding="utf-8").read()
        self.assertIn("5 条 RSS 新闻", page)
        self.assertIn("窗口", page)
        self.assertIn(AS.POLLINATIONS_MODEL, page)
        self.assertIn("v" + AS.AI_PAGE_VERSION, page)
        self.assertIn(AS.CANONICAL, page)

    def test_main_ignores_openrouter_key_by_default(self):
        # 生产默认根本不看 OpenRouter key：即使配了也只走三层链第一层
        tmp = tempfile.mkdtemp()
        out, env, _ = self._setup(tmp, or_key="or-key")
        fake = mock.MagicMock(return_value="生产摘要")
        self.assertEqual(self._run(env, fake), 0)
        self.assertEqual(fake.call_count, 1)
        self.assertEqual(fake.call_args[0][0], AS.POLLINATIONS_ENDPOINT)
        page = open(out, encoding="utf-8").read()
        self.assertIn("生产摘要", page)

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
        # 写入日期也要固定：否则真实日期一过 12-06，accum 被当隔日陈旧数据跳过。
        with mock.patch.object(AD, "_today_local", lambda: "2026-12-06"): _write_accum(tmp, items)
        fake = mock.MagicMock(return_value="跨零点摘要")
        logs = mock.MagicMock()
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(AB, "datetime", FixedDatetime), \
                mock.patch.object(AD, "_today_local", lambda: "2026-12-06"), \
                mock.patch.object(AD, "_LLM_RETRIES", 1), \
                mock.patch.object(AB, "_log", logs), \
                mock.patch.object(AS.time, "sleep"), \
                mock.patch.object(AS, "call_text_openai", fake):
            self.assertEqual(AB.main(), 0)
        self.assertTrue(any("跨零点" in str(c) for c in logs.call_args_list))
        self.assertIn("跨零点条目0", fake.call_args[0][4])


if __name__ == "__main__":
    unittest.main()
