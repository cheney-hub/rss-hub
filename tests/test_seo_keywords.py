#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SEO 关键词契约：锁住「组合词 + 独立词各自出现」与一页一主词的分工。

由来：2026-12-07 用户要求覆盖「RSS 新闻 / RSS / 新闻 / AI / AI 新闻」及同类词，
且组合词与单词都要各自出现。静态页只有 HTML、AI 页是 Pi 上的 % 格式化模板，
改文案时很容易把精确短语改丢、或漏改 reader 的 JS 动态 H1；这里把落点做成机器检查。
零依赖、不联网、不写真实产物。
"""
import json
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "Pi"))

import ai_digest as AD       # noqa: E402
import ai_summary as AS      # noqa: E402
import version               # noqa: E402

PAGES = ("index.html", "reader.html", "hot-topics.html", "board.html",
         "screen.html", "subscribe.html")
# 首页指引里指向的两张 AI 页是 Pi 运行时产物，不在 docs/ 里；由对应脚本的
# 输出路径证明它们真的会被发布，而不是把幻觉地址写进指引。
GENERATED_PAGES = {"ai-brief.html": "ai_brief.py", "ai-digest.html": "ai_digest.py"}
KINDLE_URL = "https://" + "moreaix.com/kindle/"
PRIMARY = {
    "index.html": "RSS 新闻聚合",
    "reader.html": "RSS 新闻",
    "hot-topics.html": "新闻热点榜",
    "board.html": "RSS 看板",
    "screen.html": "墨水屏新闻",
    "subscribe.html": "RSS 订阅",
}
# 组合词与独立词都要出现；带空格与不空格的写法并存
TERMS = ("RSS 新闻", "RSS新闻", "AI 新闻", "AI新闻", "RSS", "新闻", "AI")


def _read(name):
    with open(os.path.join(ROOT, "docs", name), encoding="utf-8") as f:
        return f.read()


def _title(text):
    m = re.search(r"<title>(.*?)</title>", text, re.S)
    return m.group(1).strip() if m else ""


def _meta(text, attr, value):
    m = re.search(r'<meta\s+%s="%s"\s+content="([^"]*)"' %
                  (attr, re.escape(value)), text)
    return m.group(1) if m else ""


def _h1(text):
    m = re.search(r"<h1[^>]*>(.*?)</h1>", text, re.S)
    return m.group(1).strip() if m else ""


def _ld_blocks(text):
    blocks = re.findall(r'<script type="application/ld\+json">\s*(.*?)\s*</script>',
                        text, re.S)
    return [json.loads(b) for b in blocks]


def _slots(tpl):
    """抽出 % 格式化占位符序列；%% 是字面百分号，裸 % 视为错误。"""
    out, i = [], 0
    while i < len(tpl):
        if tpl[i] != "%":
            i += 1
            continue
        n = tpl[i + 1]
        if n == "%":
            i += 2
            continue
        if n in "sd":
            out.append(n)
            i += 2
            continue
        raise AssertionError("裸 %% 出现在模板第 %d 字符" % i)
    return "".join(out)


def _index_guide():
    """首页那张浏览指引卡：从卡片起点切到紧随其后的 gaze 卡，避免嵌套 div 截断。

    旧切片一直切到 pros 卡，把 gaze 卡连同它的链接行也吞进来；v1.33.3 起 gaze 卡
    链接行恢复「AI 目光」（ai-digest.html），于是「指引位不含旧页」的断言会误报。
    这里按真实卡片边界切，断言才只检查指引卡（2026-12-18）。
    """
    text = _read("index.html")
    return text.split('<div class="card guide">', 1)[1].split('<div class="card gaze"', 1)[0]


class TestStaticPages(unittest.TestCase):
    def test_index_guide_links_all_browsing_entries(self):
        """指引卡必须覆盖「读头条 / 看 AI / 看可视化 / 手机订阅」四条路。"""
        guide = _index_guide()
        self.assertIn("网页浏览指引", guide)
        self.assertEqual(len(re.findall(r"<li>", guide)), 4)
        for target in ("./reader.html", "./ai-brief.html",
                       "./hot-topics.html", "./board.html", "./screen.html",
                       "./subscribe.html"):
            self.assertIn('href="%s"' % target, guide, target)
        # 指引卡仍只列摘要/热点榜；AI 目光自 v1.33.3 起在 gaze 卡链接行露出，不占指引位
        self.assertNotIn("ai-digest.html", guide)
        self.assertIn('href="%s"' % KINDLE_URL, guide)
        # 链接加粗 + 强调色突出，但沿用既有 token 与下划线，不引入新样式（1.32.3）
        style = re.search(r"<style>(.*?)</style>", _read("index.html"), re.S)
        self.assertIsNotNone(style)
        css = style.group(1)
        link_rule = re.search(r"^\s*\.guide\s+a\s*\{([^}]*)\}", css, re.M)
        self.assertIsNotNone(link_rule, "缺少独立的 .guide a 规则")
        for decl in ("font-weight:700", "color:var(--accent)",
                     "border-bottom:1px solid var(--accent)"):
            self.assertIn(decl, link_rule.group(1), decl)
        self.assertIsNotNone(
            re.search(r"^\s*\.guide\s+b\{color:var\(--text\)\}\s*$", css, re.M),
            "指引标签应仍是深色，避免与链接一起变蓝")

    def test_index_guide_targets_are_real_pages(self):
        """指引里写出去的相对链接必须真有页面，不能是 SEO 文案里的幻觉地址。"""
        guide = _index_guide()
        targets = re.findall(r'href="\./([\w.-]+\.html)"', guide)
        self.assertTrue(targets)
        for name in targets:
            if name in GENERATED_PAGES:
                path = os.path.join(ROOT, "Pi", GENERATED_PAGES[name])
                with open(path, encoding="utf-8") as f:
                    self.assertIn("/dev/shm/rss-hub/" + name, f.read(), name)
            else:
                self.assertTrue(os.path.exists(os.path.join(ROOT, "docs", name)), name)

    def test_index_guide_comes_before_copy_links(self):
        """指引要在复制链接之前先告诉人「网页上能看什么」，且所指头条区有标题。"""
        text = _read("index.html")
        self.assertLess(text.index('<div class="card guide">'),
                        text.index("复制订阅地址"))
        self.assertIn("<b>最新头条</b>", text)

    def test_reader_static_and_dynamic_h1_carry_phrase(self):
        """静态 H1 与两处 JS 覆写必须同批含「RSS 新闻」，切视图后不回退旧词。"""
        text = _read("reader.html")
        self.assertIn("RSS 新闻", _h1(text))
        dynamic = re.findall(r"h1\.textContent\s*=\s*'([^']*)'", text)
        self.assertEqual(len(dynamic), 2)
        for value in dynamic:
            self.assertIn("RSS 新闻", value)

    def test_each_page_has_unique_primary_keyword_in_title(self):
        """一页一主词：title 必须含本页独占主词，八页不得全塞同一个词。"""
        seen = set()
        for name in PAGES:
            title = _title(_read(name))
            self.assertIn(PRIMARY[name], title, name)
            seen.add(PRIMARY[name])
        self.assertEqual(len(seen), len(PAGES))

    def test_all_pages_cover_combination_and_single_terms(self):
        """组合词与独立词各自出现：meta keywords 是唯一全站统一覆盖的清单。"""
        for name in PAGES:
            words = _meta(_read(name), "name", "keywords")
            for term in TERMS:
                self.assertIn(term, words, "%s 缺少词 %s" % (name, term))

    def test_description_and_og_carry_primary_keyword(self):
        """描述与社交卡片要接住主词，不能只有 title 命中。"""
        for name in PAGES:
            text = _read(name)
            desc = _meta(text, "name", "description")
            og_title = _meta(text, "property", "og:title")
            og_desc = _meta(text, "property", "og:description")
            self.assertTrue(PRIMARY[name] in og_title, name)
            self.assertTrue("RSS 新闻" in desc or PRIMARY[name] in desc, name)
            self.assertTrue("RSS 新闻" in og_desc or "AI 新闻" in og_desc, name)

    def test_json_ld_blocks_are_valid_and_keywords_present(self):
        """结构化数据必须可解析，且同时带组合词。"""
        for name in PAGES:
            blocks = _ld_blocks(_read(name))
            self.assertTrue(blocks, name)
            joined = " ".join(json.dumps(b, ensure_ascii=False) for b in blocks)
            self.assertIn("RSS 新闻", joined, name)
            self.assertIn("AI 新闻", joined, name)

    def test_reader_faq_json_matches_visible_copy(self):
        """FAQPage 的问题与答案要和可见 details 逐字一致，否则富摘要会被忽略。"""
        text = _read("reader.html")
        visible = [(s.strip(), p.strip()) for s, p in re.findall(
            r"<details>\s*<summary>(.*?)</summary>\s*<p>(.*?)</p>", text, re.S)]
        structured = []
        for block in _ld_blocks(text):
            if block.get("@type") != "FAQPage":
                continue
            for item in block.get("mainEntity", []):
                structured.append((item["name"].strip(),
                                   item["acceptedAnswer"]["text"].strip()))
        self.assertTrue(visible)
        self.assertEqual(visible, structured)

    def test_haspart_names_match_target_pages(self):
        """入口名称要跟目标页自身的新名称一致，不能留「AI 摘要 / 近期热点」。"""
        expected = {"AI 新闻摘要", "新闻热点榜"}
        for name in ("reader.html", "index.html"):
            for block in _ld_blocks(_read(name)):
                for part in block.get("hasPart", []):
                    self.assertIn(part["name"], expected)
        self.assertIn("AI 新闻摘要", AS.PAGE_TITLE)
        self.assertIn("新闻热点榜", _title(_read("hot-topics.html")))


class TestTemplatesAndAnchors(unittest.TestCase):
    def test_ai_templates_keep_placeholder_slots(self):
        """改文案不能动 %s/%d 顺序；%% 必须保持为字面百分号。"""
        # 新增 body 上的 data-gen-ts / data-gen-label 两个槽，供过期横幅判断
        self.assertEqual(_slots(AS._SUMMARY_HTML_TEMPLATE),
                         "sdsssdsssdsssss")
        self.assertEqual(_slots(AD._HTML_TEMPLATE),
                         "sdssssdsss")

    def test_ai_templates_render_keyword_coverage(self):
        """真渲染一次：组合词与独立词都要进最终 HTML。"""
        pages = (AS.render_summary_html("摘要正文", "model", "route", "窗口", 3),
                 AD.render_html([], "model", 0))
        for page in pages:
            self.assertIn("RSS 新闻", page)
            self.assertIn("AI 新闻", page)
            self.assertIn("RSS", page)
            self.assertIn("新闻", page)
            self.assertIn("AI", page)

    def test_hidden_version_anchor_sync(self):
        """AI 摘要页脚常量门禁查不到（Pi 不拷 version.py），在此守住发版一致性。

        1.32.0 起 hot_render.PAGE_VERSION 已退休：热点页版本由 docs/hot-topics.html
        页脚承担并纳入 gate_contracts.VERSION_DOCS，radar payload 不写产品版本（架构 D9）。
        """
        self.assertEqual(version.__version__, AS.AI_PAGE_VERSION)
        with open(os.path.join(ROOT, "Pi", "hot_render.py"), encoding="utf-8") as handle:
            src = handle.read()
        self.assertNotIn("PAGE_VERSION", src)   # 防死锚点复活

    def test_kindle_news_stays_on_device_pages(self):
        """Kindle 新闻只归屏幕效果页与 Kindle 看板页，不进 reader 关键词。"""
        self.assertNotIn("Kindle 新闻", _meta(_read("reader.html"),
                                              "name", "keywords"))
        self.assertIn("Kindle 新闻", _meta(_read("screen.html"),
                                           "name", "keywords"))
        with open(os.path.join(ROOT, "kindle", "kindle_page.py"),
                  encoding="utf-8") as f:
            kindle_source = f.read()
        self.assertIn("Kindle 新闻 · RSS 头条看板", kindle_source)


if __name__ == "__main__":
    unittest.main()
