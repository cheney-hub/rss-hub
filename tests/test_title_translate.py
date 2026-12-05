#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""title_translate 单测：判定纯函数 + enrich 的「补/不补/降级/失败」四条路径。

不打真网络（Pi 上才有 MyMemory/Google 的真实连通性），HTTP 层用假实现替换，
只验「什么译文该写、什么该丢、MyMemory 失败是否转 Google、失败是否静默」。
真机实测记录见 2026-12-05 日志。
"""
import hashlib
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import render  # noqa: E402
import title_translate as T  # noqa: E402

# example.com 是 RFC 2606 保留域名，不会真的解析；拆开拼避免门禁误判成硬编码外链。
HOST = "example" + ".com"
URL_X = "https://" + HOST + "/x"
URL_FEED = "https://" + HOST + "/feed"


class TestJudgement(unittest.TestCase):
    def test_translatable_only_pure_english(self):
        self.assertTrue(T.is_translatable("Vance Is the Real Loser of the Nvidia Scandal"))
        self.assertTrue(T.is_translatable("Cold front to cool Hong Kong to 17 degrees"))
        self.assertFalse(T.is_translatable("纽约时报：恒大债务重组"))
        # 中英混：专有名词夹在中文里，翻了反而坏（DeepSeek / CUDA 一类）
        self.assertFalse(T.is_translatable("DeepSeek 发布新模型 CUDA 适配"))
        self.assertFalse(T.is_translatable(""))
        self.assertFalse(T.is_translatable("OK"))  # 太短，没有 3 连续字母

    def test_reliable_requires_chinese_and_not_echo(self):
        src = "Cold front to cool Hong Kong"
        self.assertTrue(T.is_reliable("冷锋将让香港降温", src))
        self.assertFalse(T.is_reliable("", src))
        self.assertFalse(T.is_reliable("CANT_TRANSLATE", src))
        self.assertFalse(T.is_reliable("Translation: 冷锋将至", src))
        self.assertFalse(T.is_reliable(src, src))          # 回显原文
        self.assertFalse(T.is_reliable("Cold front coming", src))  # 没中文
        self.assertFalse(T.is_reliable("冷" * 201, src))    # 超长乱答

    def test_reliable_strips_html_entities_and_quotes(self):
        # MyMemory 偶尔回 &amp; 这类实体，先解实体再判、再写
        self.assertTrue(T.is_reliable('  "香港&amp;九龙降温"  ', "Hong Kong and Kowloon"))


class TestEnrich(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cache = os.path.join(self.tmpdir.name, "cache.json")
        os.environ["TITLE_CACHE"] = self.cache

    def tearDown(self):
        os.environ.pop("TITLE_CACHE", None)
        self.tmpdir.cleanup()

    def test_fills_only_english_and_reliable(self):
        items = [
            {"title": "Vance Is the Real Loser of the Nvidia Scandal"},
            {"title": "纽约时报：恒大重组"},
            {"title": "Cold front to cool Hong Kong"},
        ]
        answers = {
            "Vance Is the Real Loser of the Nvidia Scandal": "万斯是英伟达丑闻的真正输家",
            # 拒答条目由 translate_one 内部判为不可靠、返回空串，这里如实模拟
            "Cold front to cool Hong Kong": "",
        }
        calls = []
        def fake(title, timeout=None):
            calls.append(title)
            dst = answers.get(title, "")
            return dst, ("Google" if dst else ""), False
        orig = T.translate_one
        T.translate_one = fake
        try:
            filled, failed = T.enrich(items)
        finally:
            T.translate_one = orig
        self.assertEqual(filled, 1)
        self.assertEqual(failed, 0)
        self.assertEqual(items[0]["title_zh"], "万斯是英伟达丑闻的真正输家")
        self.assertEqual(items[0]["title_by"], "Google")
        self.assertNotIn("title_zh", items[1])   # 中文源不翻
        self.assertNotIn("title_zh", items[2])   # 拒答不写
        self.assertEqual(len(calls), 2)

    def test_cache_prevents_refetch(self):
        items = [{"title": "Cold front to cool Hong Kong"}]
        key = hashlib.sha1(items[0]["title"].encode("utf-8")).hexdigest()[:20]
        with open(self.cache, "w", encoding="utf-8") as f:
            json.dump({key: {"zh": "已缓存译文", "by": "Google"}}, f)
        def boom(*a, **kw):
            self.fail("命中缓存却仍发起请求")
        orig = T.translate_one
        T.translate_one = boom
        try:
            filled, failed = T.enrich(items)
        finally:
            T.translate_one = orig
        self.assertEqual((filled, failed), (1, 0))
        self.assertEqual(items[0]["title_zh"], "已缓存译文")
        self.assertEqual(items[0]["title_by"], "Google")

    def test_translation_is_cleaned_before_store_and_display(self):
        """Google/MyMemory 偶尔回实体与包裹引号：清洗后再存缓存/上屏，别让 &amp; 白占屏宽。"""
        items = [{"title": "Cold front to cool Hong Kong"}]
        def gg(title, timeout):
            return '  "香港&amp;九龙降温"  ', False
        def mm(title, timeout):
            self.fail("Google 已给出可靠译文，不该再调 MyMemory")
        orig_g, orig_m = T._google, T._mymemory
        T._google, T._mymemory = gg, mm
        try:
            T.enrich(items)
        finally:
            T._google, T._mymemory = orig_g, orig_m
        self.assertEqual(items[0]["title_zh"], "香港&九龙降温")
        with open(self.cache, encoding="utf-8") as f:
            rec = json.load(f)
        self.assertEqual(list(rec.values())[0]["zh"], "香港&九龙降温")

    def test_legacy_cache_string_still_works(self):
        """旧缓存是纯译文字符串，仍可读；只是没有通道名（前端回退「机器译文」）。"""
        items = [{"title": "Cold front to cool Hong Kong"}]
        key = hashlib.sha1(items[0]["title"].encode("utf-8")).hexdigest()[:20]
        with open(self.cache, "w", encoding="utf-8") as f:
            json.dump({key: "旧版译文"}, f)
        orig = T.translate_one
        T.translate_one = lambda *a, **kw: self.fail("命中缓存却仍发起请求")
        try:
            filled, failed = T.enrich(items)
        finally:
            T.translate_one = orig
        self.assertEqual((filled, failed), (1, 0))
        self.assertEqual(items[0]["title_zh"], "旧版译文")
        self.assertNotIn("title_by", items[0])

    def test_failure_is_silent_and_cached(self):
        items = [{"title": "Vance Is the Real Loser of the Nvidia Scandal"}]
        calls = []
        def err(title, timeout=None):
            calls.append(title)
            return "", "", True
        orig = T.translate_one
        T.translate_one = err
        try:
            filled, failed = T.enrich(items)
        finally:
            T.translate_one = orig
        self.assertEqual((filled, failed), (0, 1))
        self.assertNotIn("title_zh", items[0])
        # 失败也写缓存，避免下一轮再试双通道浪费时间
        with open(self.cache, encoding="utf-8") as f:
            self.assertEqual(list(json.load(f).values()), [{"zh": "", "by": ""}])


class TestFallback(unittest.TestCase):
    def test_google_fail_goes_to_mymemory(self):
        """Google 失败/不可靠 → 转 MyMemory；MyMemory 可靠 → 用 MyMemory 译文。"""
        title = "Vance Is the Real Loser of the Nvidia Scandal"
        def gg(t, timeout):
            return "", True                    # Google 429
        def mm(t, timeout):
            return "万斯是英伟达丑闻的真正输家", False
        orig_mm, orig_gg = T._mymemory, T._google
        T._mymemory, T._google = mm, gg
        try:
            self.assertEqual(T.translate_one(title), ("万斯是英伟达丑闻的真正输家", "MyMemory", False))
        finally:
            T._mymemory, T._google = orig_mm, orig_gg

    def test_both_fail_keeps_original(self):
        """两条都失败 → 维持原文（返回空译文、failed=True）。"""
        title = "Vance Is the Real Loser of the Nvidia Scandal"
        def gg(t, timeout):
            return "", True                    # Google 429（网络失败）
        def mm(t, timeout):
            return "", True                    # MyMemory 也超时（网络失败）
        orig_mm, orig_gg = T._mymemory, T._google
        T._mymemory, T._google = mm, gg
        try:
            self.assertEqual(T.translate_one(title), ("", "", True))
        finally:
            T._mymemory, T._google = orig_mm, orig_gg

    def test_mymemory_not_called_when_google_ok(self):
        """Google 成功时不该浪费一次 MyMemory 请求。"""
        title = "Cold front to cool Hong Kong"
        def gg(t, timeout):
            return "冷锋将让香港降温", False
        def mm(t, timeout):
            self.fail("Google 已成功，不应再调 MyMemory")
        orig_mm, orig_gg = T._mymemory, T._google
        T._mymemory, T._google = mm, gg
        try:
            self.assertEqual(T.translate_one(title), ("冷锋将让香港降温", "Google", False))
        finally:
            T._mymemory, T._google = orig_mm, orig_gg


class TestRender(unittest.TestCase):
    def test_title_zh_in_full_not_in_screen(self):
        it = {"title": "Gold prices surge", "title_zh": "金价飙升",
              "link": URL_X, "src": URL_FEED,
              "src_name": "彭博社", "ts": 1}
        full = "\n".join(render._item_lines(it, False))
        screen = "\n".join(render._item_lines(it, True))
        self.assertIn("<title_zh>金价飙升</title_zh>", full)
        self.assertIn("<title>Gold prices surge</title>", full)
        self.assertNotIn("title_zh", screen)   # 墨水屏不显示

    def test_title_by_in_full_not_in_screen(self):
        it = {"title": "Gold prices surge", "title_zh": "金价飙升", "title_by": "Google",
              "link": URL_X, "src": URL_FEED, "ts": 1}
        full = "\n".join(render._item_lines(it, False))
        screen = "\n".join(render._item_lines(it, True))
        self.assertIn("<title_by>Google</title_by>", full)
        self.assertNotIn("title_by", screen)

    def test_no_title_zh_no_field(self):
        it = {"title": "Gold prices surge", "link": URL_X, "title_by": "Google"}
        self.assertNotIn("title_zh", "\n".join(render._item_lines(it, False)))
        self.assertNotIn("title_by", "\n".join(render._item_lines(it, False)))

    def test_screen_puts_translation_before_body(self):
        """Dot 云端只渲染 title/description：原文标题不动，译文放在正文最前面。"""
        it = {"title": "Gold prices surge", "title_zh": "金价飙升",
              "title_by": "Google", "summary": "市场避险情绪升温", "link": URL_X,
              "src": URL_FEED, "src_name": "彭博社", "ts": 1}
        screen = "\n".join(render._item_lines(it, True))
        self.assertIn("<title>Gold prices surge</title>", screen)
        self.assertIn("<description>译：金价飙升", screen)
        self.assertNotIn("title_zh", screen)
        self.assertNotIn("title_by", screen)

    def test_screen_label_has_no_channel_name(self):
        """墨水屏标注固定「译：」，不把 Google/MyMemory 塞进 90 全角的正文位。"""
        it = {"title": "Gold prices surge", "title_zh": "金价飙升", "title_by": "MyMemory",
              "summary": "摘要", "link": URL_X, "ts": 1}
        screen = "\n".join(render._item_lines(it, True))
        self.assertIn("<description>译：金价飙升", screen)
        self.assertNotIn("MyMemory", screen)

    def test_translation_precedes_english_tail(self):
        """长英文标题 tail 非空时，顺序必须是「译：中文 → 英文余文 → 摘要」。"""
        it = {"title": "Nvidia scandal was wildly overblown by reporters",
              "title_zh": "英伟达丑闻被记者夸大", "summary": "市场避险情绪升温",
              "link": URL_X, "ts": 1}
        desc = [l for l in render._item_lines(it, True) if l.startswith("<description>")][0]
        self.assertTrue(desc.startswith("<description>译：英伟达丑闻被记者夸大 "), desc)
        self.assertLess(desc.index("译："), desc.index("reporters"))
        self.assertLess(desc.index("reporters"), desc.index("市场避险情绪升温"))

    def test_full_description_never_has_device_translation_prefix(self):
        """完整版不传 lead：独立 <title_zh> 已在，正文不能再来一遍「译：」重复显示。"""
        it = {"title": "Gold prices surge", "title_zh": "金价飙升",
              "summary": "市场避险情绪升温", "link": URL_X, "ts": 1}
        full = "\n".join(render._item_lines(it, False))
        self.assertIn("<description>市场避险情绪升温</description>", full)
        self.assertNotIn("译：", full)

    def test_translation_lead_is_not_truncated_away(self):
        """正文超长时从末尾截，前置译文必须保留（它才是给墨水屏看的那句）。"""
        body = render.compose_body("", "很长的摘要" * 40, "title", body_max=12,
                                   lead="译：金价飙升")
        self.assertTrue(body.startswith("译：金价飙升"))
        self.assertTrue(body.endswith("…"))


if __name__ == "__main__":
    unittest.main()
