#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""渲染层：一条资讯 → 屏上能显示的一段文字 → 一份合法 RSS。

这里全是纯函数：不联网、不写文件。外部状态只有三个显示尺寸参数
（`SCREEN_LINE_WIDTH` = 标题行宽，`SCREEN_BODY_MAX` = 设备版正文上限，
`FEED_BODY_MAX` = 完整版正文上限），所以 tests/test_core.py 能把它们直接拉进
内存里跑，不用打桩。
`tests/test_golden.py` 另外拿固定输入跟 tests/golden.txt 逐字节比对，
任何「顺手改了排版」的动作都会在那里现形。

和 build_feed.py 的分工：
  * render.py     显示规则 —— 纯文本化、宽度折算、标题切分、正文合成、去重键、RSS 生成
  * build_feed.py 抓取编排 —— 拉源、解析、失败回退、写文件、主循环
轮播游标不在 build_feed：选条与状态落盘都在 rotate.py（本文件也不碰它）。

为什么拆：原先 776 行的单文件里，排版规则和 urllib 重试挤在一起，
改一个「13 全角」的常量要在一堆网络代码里翻。分开后两边都能独立读、独立测。

版本：见 version.py（唯一真源）。本文件只消费，不定义。
"""

import os
import re
import html
import hashlib
import unicodedata
import email.utils
from datetime import datetime, timezone

from version import __version__

def _num_env(name, default, lo=None):
    """读一个数值环境变量；不存在 / 空串 / 非数字一律回落 default。

    与 build_feed._int_env 同一口径（本模块不能 import 它：build_feed 单向依赖这里）。
    为什么不能写成 `float(os.environ.get(name, str(default)))` 见那边的注释 ——
    下面这几个都是**模块级**取值，异常发生在 import 期，进程连一行日志都打不出来。
    """
    try:
        v = float(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        v = float(default)
    return v if lo is None else max(lo, v)


# 屏幕参数走环境变量，其余显示规则都是常量。
LINE_WIDTH = _num_env("SCREEN_LINE_WIDTH", 13)
BODY_MAX = _num_env("SCREEN_BODY_MAX", 90, lo=0.0)
# 完整版（给电脑 / 手机阅读器）的正文上限，和屏宽无关。
# 0 = 不限（完整版全文照发，用户要能在阅读器里读到全文；1.3.0 起默认 0）；
# 正数才是「防止单条摘要把整份文件撑大」的保险丝。
FEED_BODY_MAX = _num_env("FEED_BODY_MAX", 0, lo=0.0)

# channel 一级的版权声明。条目里的 <source> 只标「这条来自哪家」，说明不了整份聚合的归属；
# 聚合别人标题与摘要时这句是必须的，也顺带把「看全文点 link」讲清楚。
COPYRIGHT = "内容版权归各来源媒体，本站仅聚合标题与摘要，原文以各条 link 为准"

# ---------------- 文本清洗 ----------------
# RSS 里的 description 常带 HTML 标签、命名实体、连续空白。这里统一洗成
# 「纯文本 + 单空格」，后面所有宽度计算和截断才有意义。
ENTITY_FIX = {
    "&nbsp;": " ", "&mdash;": "—", "&ndash;": "–", "&hellip;": "…",
    "&ldquo;": "“", "&rdquo;": "”", "&lsquo;": "‘", "&rsquo;": "’",
    "&middot;": "·", "&copy;": "©", "&reg;": "®", "&trade;": "™",
    "&bull;": "•", "&deg;": "°", "&permil;": "‰", "&times;": "×",
}

# 段落 / 换行边界。这些标签本身不带文字，但删掉之后两侧的文字会贴在一起：
# `<p>Hello world</p><p>Second</p>` 会变成 `worldSecond`，英文整句读不出词界。
# 中文没有这个问题（汉字本来就挨着排），所以只在**两侧都是半角词字符**时才补空格，
# 其余边界照旧直接删 —— 口径与历史输出完全一致，不会给汉字中间塞进空格。
_BLOCK_TAG = re.compile(r"</?(?:p|div|li|td|tr|br|h[1-6]|section|article|blockquote)\b[^>]*>",
                        re.I)
_GAP = "\x00"          # 占位符：先标出边界，等两侧字符都确定了再决定删还是换成空格


def clean_text(s):
    """把 RSS 里的一小段 HTML 洗成「纯文本 + 单空格」。

    顺序不能换：CDATA 先去壳 → 段落边界打标记 → 剥标签 → 解实体 → 收敛空白 →
    决定标记处留不留空格。先解实体会让 `&lt;p&gt;` 这类转义标签也被当成标签剥掉。
    """
    if not s:
        return ""
    s = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", s, flags=re.S)
    s = _BLOCK_TAG.sub(_GAP, s)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    s = re.sub(r"\s+", " ", s)
    # 夹在两个半角词字符之间的边界换成空格（`worldSecond` → `world Second`），
    # 其余一律删掉：`段落。</p><p>下段` 保持「段落下段」，与旧行为逐字节相同。
    # 一个段落边界常常留下两个标记（`</p>` 和 `<p>` 各一个），中间可能还夹着换行空白，
    # 所以要把「标记 + 空白 + 标记」整段认成一个边界，否则 lookahead 撞上的是下一个标记、
    # 匹配失败，英文照样粘在一起。
    s = re.sub(r"([A-Za-z0-9])[ \t]*%s(?:[ \t]*%s)*[ \t]*(?=[A-Za-z0-9])" % (_GAP, _GAP),
               r"\1 ", s)
    return re.sub(r"\s+", " ", s.replace(_GAP, "")).strip()


# ---------------- 去重 ----------------
# 标题归一化后**至少几个字**才参与「同题去重」。低于这个长度的标题一律放行：
# 快讯里「港股收盘」「涨停」「新股上市」这类极短标题本就是不同事件的正常收尾语，
# 拿去重键去比会把它们互相误杀。
#
# 为什么不往下调（试过 6，实测零收益）：修「国际油价30日上涨」三源同稿那个 bug
# 只需要 `norm_title()` 保留数字 —— 那标题归一化后是 **9 字**，8 字门槛照样拦得住。
# 在 Pi 线上真实 120 条上量过：门槛取 6 / 7 / 8 丢的条数**都是 4**，降到 6 一条都没多丢；
# 但 6 会新增一类误杀：栏目型短标题（主力资金流向、融资融券余额、北向资金播报、
# 今日重要公告、新股上市提示、盘中热点追踪、隔夜外盘综述，归一化后 6~7 字）不同事件
# 撞名就被并成一条。而 `dedupe()` 作用在**整份 items** 上（先去重再截 ITEM_LIMIT），
# 误并 = 完整版 feed.xml 直接少一条，比多显示一次重复更贵。
DEDUP_TITLE_MIN = 8
# 标题归一化键最多取前几个字。放宽这个数只会让「两条不同新闻撞成同一个键」更难，
# 是纯收紧方向：长标题的分歧常常落在后半句（「…升至5.2%」/「…降至4.2%」），
# 只比前 20 字会把它们当同一条丢掉一条。理由写在 `norm_title()` 的 docstring 里。
NORM_TITLE_MAX = 40
# 快讯电头：「财联社10月29日电，」「金十数据10月29日讯，」这类前缀白占屏宽，
# 来源已经由 <source> 显示，屏上只留真正的新闻内容。
_TAG = r"(?:【[^】]{1,6}】\s*)?"
_RE_DATELINE = re.compile(
    "^" + _TAG +
    r"(?:财联社|金十数据|格隆汇|智通财经|华尔街见闻|新浪财经|新华财经|第一财经|"
    r"每日经济新闻|界面新闻|澎湃新闻|证券时报|中国证券报)\s*"
    r"(?:\d{1,2}月\d{1,2}日)?\s*(?:电|讯|消息|报道)?\s*[，,:：]\s*")
_RE_DATELINE2 = re.compile(
    "^" + _TAG + r"[\u4e00-\u9fa5]{0,10}\d{1,2}月\d{1,2}日\s*(?:电|讯)\s*[，,:：]?\s*")


def strip_dateline(t):
    """去掉标题开头的电头，留下一句真正的新闻。"""
    if not t:
        return t
    for _ in range(2):                       # 「【独家】财联社10月29日电，」要剥两层
        t2 = _RE_DATELINE.sub("", t) or t
        t2 = _RE_DATELINE2.sub("", t2) or t2
        if t2 == t:
            break
        t = t2
    return t


def norm_title(t):
    """同题去重的标题键：去电头、去标点空白，取前 `NORM_TITLE_MAX` 字。**数字与字母保留**。

    删数字是 2026-10-31 修掉的那个缺陷的根源：Pi 线上 120 条里有 12 条「屏上前 13 字」
    撞车，其中「国际油价30日上涨」被雪球 / 财联社 / 金十三源同时转发 —— 归一化后
    「30」被删成「国际油价日上涨」，只剩 7 字，够不着当时的 8 字门槛，于是三条全放。
    数字是标题身份的一部分：「30 日上涨」和「31 日上涨」是两条不同的新闻，
    删掉它们只会在同一天里**批量误并**（当天所有稿子被揉成一个键）。
    说到岔子别忘另一头：保留数字后的短标题混淆风险很低 —— 两个不同事件的标题要正好
    归一化成同一串本就罕见，而「邻近日期的同一栏目稿」本来就该分成两条，删除数字反而
    把它们揉成一个键、只留最新那条。

    取多少字：只截前 20 字时，长标题会**在前 20 字内完全相同、分歧落在第 21 字之后**
    （「…增仓…升至5.2%」vs「…降至4.2%」同属这类），于是被当成同一条丢掉一条。
    放宽到 40 字是**纯收紧**：键变长只会让「撞键」更难，不会新增误并。
    """
    t = strip_dateline(t or "")
    # 标点 / 空白 / 排版符号一律删掉，连 `-` `—` `…` `~` 也不留：同一个标题在不同源
    # 写法不同（「A—B」「A - B」「A…B」），这些差异不该让同一条新闻躲过去重。
    t = re.sub(r"[「」【】\[\]（）()“”\"'‘’：:，,。.！!？?、\s|·\-—–…~]", "", t)
    return t[:NORM_TITLE_MAX]


# 链接里真正无意义的只有追踪参数；有些站的 id 就写在查询串里（RTI 的 ?uid=3&pid=240741），
# 以前把整个 query 一刀砍掉，会把整站条目折叠成同一个键、只剩最新 1 条。
_TRACKING = re.compile(
    r"^(utm_[a-z]+|from|fromid|spm|share|sharesource|ref|refer|referrer|channel"
    r"|src|source|isappinstalled|scene|subscene|clicktime|wxshare|tt_from|tt_medium|fr)$",
    re.I)


def _link_key(link):
    """链接身份：去掉 # 锚点与追踪参数，保留有意义的查询参数；参数顺序不影响身份。"""
    if not link:
        return ""
    link = link.split("#", 1)[0]
    base, _, q = link.partition("?")
    if not q:
        return base
    keep = [p for p in q.split("&") if p and not _TRACKING.match(p.split("=", 1)[0])]
    return base + ("?" + "&".join(sorted(keep)) if keep else "")


def dedupe(items):
    """两级去重：先看链接身份，再看归一化标题。

    链接身份（`_link_key`，去掉锚点与追踪参数）命中即丢；标题归一化后
    **至少 DEDUP_TITLE_MIN 字**才参与比较（短标题门槛的理由见该常量上方）。
    两条都以「先到者胜」为准：调用方已按发布时间倒序，所以留下的是更新的那条。

    返回 (保留的条目列表, 丢弃条数)；丢弃条数只统计这里，ITEM_LIMIT 的裁剪另算。
    """
    seen_link, seen_title, out = set(), set(), []
    dropped = 0
    for it in items:
        lk = _link_key(it.get("link"))
        tt = norm_title(it.get("title"))
        if lk and lk in seen_link:
            dropped += 1
            continue
        # 短标题不参与「同题去重」：门槛见 DEDUP_TITLE_MIN（现 8 字）
        if len(tt) >= DEDUP_TITLE_MIN and tt in seen_title:
            dropped += 1
            continue
        if lk:
            seen_link.add(lk)
        if len(tt) >= DEDUP_TITLE_MIN:
            seen_title.add(tt)
        out.append(it)
    return out, dropped


# ---------------- 设备版（Dot Quote/0） ----------------
# 显示链路：App 把 RSS 地址加进「循环内容」→ Dot 云端抓取解析 → 云端模板渲染成位图 →
# 设备按刷新间隔拉图显示。设备端（ESP32-C3，400KB 内存）不解析 XML，显示几条、字号多大
# 都由云端模板决定，订阅方控制不了。
#
# 实测（2026-10-29，296×152 屏，用户真机截图）：
#   * RSS 卡片标题 = 一行大字号，13 个全角字就满宽（「卡特彼勒第三季度电力与能源」正好顶格），
#     之后的文字被云端直接切掉；
#   * 标题里塞换行符（&#10; / <br> / U+2028）云端一律不认，折行方案在真机上只显示第一行。
# 所以宽度抢不回来，改往下要空间：标题只放屏上显示得下的那 13 个字，
# 余下的原文接进 <description>，让云端的正文区域接着排版。
#
# 这份设备版只做云端渲染照顾不到的五件事：
#   1. 纯文本 —— 摘掉 emoji、箭头、几何图形、零宽字符（黑白墨水屏上它们是豆腐块或占位）；
#   2. 标题截到屏宽 —— 不让云端从字中间硬切，切点由我们定；
#   3. 余文入正文 —— 标题装不下的原文写进 description，字不丢；
#   4. 译文前置 —— 英文标题有可靠译文时，description 开头放「译：中文标题」；
#   5. 字段极简 —— guid 用短哈希、去掉 atom:link/generator/ttl，云端解析更轻。
# 全程只走 RSS 只读通路，不调用任何需要密钥的 API。
#
# 标题行收尾用这些标点更自然（只在需要回退时参考）。
BREAK_CHARS = "，,、；;｜|—）)！!？?·】」』 "
# 正文开头要剥掉的连接标点（正文另起一段，行首标点是中文排版大忌）。
# 只放中文分隔符和句末标点：半角「.」「:」可能属于 20.15 / 12:30 这类数字，剥掉就把数字弄残了。
HEAD_STRIP = "，,、；;。！!？?"

# 黑白墨水屏上这些字符要么显示成方块要么是透明占位，还白占宽度，直接摘掉。
_RE_INVISIBLE = re.compile(
    "[\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff"          # 零宽 / 方向控制 / BOM
    "\ufe0e\ufe0f\u20e3"                                      # 变体选择符、键帽
    "\U0001f000-\U0001faff"                                   # emoji、符号、交通、旗帜
    "\U000e0020-\U000e007f"                                   # 标签字符
    "\u2190-\u21ff\u2600-\u27bf\u2b00-\u2bff\u25a0-\u25ff"     # 箭头、杂项符号、几何图形
    "]+")


def plain_text(s):
    """把小屏用不到的字符摘干净，只留能真正印在墨水屏上的文字。"""
    s = _RE_INVISIBLE.sub("", s or "")
    s = s.replace("\u3000", " ")                      # 全角空格 → 半角
    s = re.sub(r"[ \t]+", " ", s)
    return s.strip(" 　·|、,，")


def char_width(ch):
    """全角算 1、半角算 0.5。CJK 环境里 “…” “—” 这类歧义宽度按全角算。"""
    return 1.0 if unicodedata.east_asian_width(ch) in ("W", "F", "A") else 0.5


def text_width(s):
    """整串的全角宽度合计（半角算 0.5）。所有截断判定都走这个口径，别用 len()。"""
    return sum(char_width(c) for c in s or "")


def _word_char(ch):
    """词内字符：半角字母 / 数字 / 小数点和词内连符号。这些拼成的片段不能从中间切开。"""
    return ch.isascii() and (ch.isalnum() or ch in "._-")


# 数字后面紧跟这些字时，数字属于「数量」，不能留在上一行末尾
# （「…超3」+「亿条」、「…亏损2.59亿」+「元」在屏上都读起来像断了）。
# 只列单位 / 量词，不含普通名词字。
_UNIT_AFTER_NUMBER = "亿万千百元%％个条人年月日号吨台辆架艘份项家只张片次倍成点分秒克斤升米里度"
_NUMBER_CHARS = set("0123456789.．")


def _avoid_orphan_number(t, cut, line_w):
    """切点落在「数量」中间时，退到这个数量前面。

    「…外泄信息超3|亿条」「…亏损2.59亿|元」这类切法，屏上第一行断在半个数量上，
    正文从「亿条」「元」开始，读起来是残句。退到数量之前，宁可少显示三四个字，
    换整句通顺；退得太狠（不足行宽一半）或数量正好在行首，就保持硬切。

    数量的判定：切点左侧连续的【数字 / 小数点 / 单位】里必须含数字，
    且切点右侧仍是单位或数字 —— 只是「…亿元」结尾（前面没有数字）不算。
    """
    if cut <= 0 or cut >= len(t):
        return cut
    right = t[cut] in _UNIT_AFTER_NUMBER or t[cut] in _NUMBER_CHARS
    if not right:
        return cut
    i = cut
    while i > 0 and (t[i - 1] in _UNIT_AFTER_NUMBER or t[i - 1] in _NUMBER_CHARS):
        i -= 1
    if i == cut or not any(c in _NUMBER_CHARS for c in t[i:cut]):
        return cut
    while i > 0 and t[i - 1] in "+-−":        # 减号跟数字一起走，别留在行尾
        i -= 1
    return i if text_width(t[:i]) >= line_w * 0.5 else cut


def _cut_index(s, max_w):
    """返回不超过 max_w 全角宽度的最大字符下标。"""
    acc = 0.0
    for i, ch in enumerate(s):
        w = char_width(ch)
        if acc + w > max_w:
            return i
        acc += w
    return len(s)


def split_title(title, line_w=None, body_max=None):
    """把标题切成「屏上标题行」+「续到正文的余下文字」。

    设备实测（296×152 屏）：一行大字号只放得下 line_w 个全角字，超出部分云端直接从
    右边切掉（「卡特彼勒第三季度电力与能源」正好顶格）；标题里的换行符它也不认，
    折行方案到真机上只会显示第一行。所以标题只管放得下的那一段，
    装不下的原文整段返回，由调用方写进 <description>，字一个不丢。

    返回 (head, tail)；标题本来就不超宽时 tail 为空串。
    """
    line_w = LINE_WIDTH if line_w is None else line_w
    body_max = BODY_MAX if body_max is None else body_max
    t = strip_dateline(plain_text(title))          # 先去掉「财联社10月29日电，」占的位置
    # 去掉 “标题 - 来源名” 这类尾巴（来源单独用 <source> 显示，重复占位）。
    # `{1,8}` 是「来源名一般不超过 8 字」——但不能照单全收：尾巴里含数字的一律
    # 不剥，否则「苹果发布会-2024」「财报速递 | 2024」会把年份当来源名吃掉
    # （2026-10-31 修：这条正则原先只排除分隔符，数字年份被静默截掉）。
    t = re.sub(r"\s*[-_|｜]\s*[^-_|｜0-9]{1,8}$", "", t) or t
    if text_width(t) <= line_w:
        return t, ""

    cut = _cut_index(t, line_w)
    if cut <= 0:
        return t, ""
    # 切点落在半个词里就往左退到词首：「净亏损20|15亿元」退成「净亏损|2015亿元」，
    # 「signal patie|nce」退成「signal|patience」。代价是标题少显示几个字，
    # 换来正文从完整的词/数字开头；退得太狠（不足行宽 60%）就不退，硬切更好。
    if 0 < cut < len(t) and _word_char(t[cut - 1]) and _word_char(t[cut]):
        i = cut
        while i > 0 and _word_char(t[i - 1]):
            i -= 1
        if text_width(t[:i]) >= line_w * 0.6:
            cut = i
    cut = _avoid_orphan_number(t, cut, line_w)
    # 切点落在连接标点上（「万事达盘前上涨1.8%，」）时，标题别拖着逗号收尾，
    # 那是被切断的痕迹；余文本来就从下一句开始。
    head = t[:cut].rstrip(" 　").rstrip("，,、；;") or t[:cut].rstrip(" 　")
    # 正文不能以标点开头（「，停建124个猪场」）：那是被切断处的连接符，
    # 正文本来就另起一段，读起来不需要它。
    tail = t[cut:].lstrip(" 　" + HEAD_STRIP)
    if body_max and text_width(tail) > body_max:
        tc = _cut_index(tail, body_max - 1)         # 留 1 个位给省略号
        tail = tail[:tc].rstrip(BREAK_CHARS + "-—…") + "…"
    return head, tail


def compose_body(tail, summary, title="", body_max=None, lead=""):
    """正文 = 可选的前置行 + 标题余文 + 原 feed 摘要，装不下从末尾截断。

    原 feed 的 <description> / <content:encoded> 里常有一段导语（财经快讯尤其多），
    以前全丢掉了；墨水屏正文区还能排四行，白扔可惜，接着标题往下排。
    `lead` 给设备版放英文标题的机器译文：必须排在最前、且不能被末尾截断挤掉，
    所以拼在 parts 第一位；完整版不传，输出逐字节不变。
    """
    body_max = BODY_MAX if body_max is None else body_max
    parts = []
    lead_text = plain_text(lead)
    if lead_text:
        parts.append(lead_text)
    head_text = plain_text(tail)
    if head_text:
        parts.append(head_text)

    s = plain_text(clean_text(summary or ""))
    s = re.sub(r"[ \t]+", " ", s).strip()
    if s:
        tt = plain_text(title)
        # 「【标题】正文」这种格式（金十、财联社常见）：方括号里是标题的复述，整段去掉。
        # 括号内 2~80 字是「像标题复述」的长度区间：低于 2 字（【A】）不可能是复述，
        # 高于 80 字的多半是真正的栏目正文，不能当重复删掉。
        m = re.match(r"^[【\[〔](.{2,80}?)[】\]〕]\s*", s)
        if m and tt and (m.group(1) == tt or m.group(1) in tt or tt.startswith(m.group(1))):
            s = s[m.end():]
        # 摘要把标题原样重复一遍（「标题 — 导语」），开头这段重复去掉
        if tt and s.startswith(tt):
            s = s[len(tt):].lstrip(" 　:：,，。、-—|｜")
        if s and s not in parts:
            parts.append(s)

    body = " ".join(parts)
    # body_max=0 = 不限（完整版默认，全文照发）；`if body_max` 恰好把 0 当假值跳过截断。
    if body_max and text_width(body) > body_max:
        bc = _cut_index(body, body_max - 1)         # 留 1 个位给省略号
        body = body[:bc].rstrip(BREAK_CHARS + "-—…") + "…"
    return body


def device_description(n_src):
    """设备版 channel 的 <description>：一句话说清轮播方式、标题宽度与源数。

    文案里的分钟数与宽度取自运行时常量（而不是写死 5 / 13），否则调参之后
    这行说明会开始说谎。build_feed 与 Pi 的 rotate_screen 共用这一份，避免两处文案漂移
    （以前各写一份，「源 N 个」的取数口径还不同：一个是清单条数、一个是池里实际源数）。

    `ROTATE_SECONDS` 住在 rotate.py，而 rotate 依赖本模块（要用 split_title），
    顶层 import 会形成循环，所以这里在函数内取——调用点都在两个模块都导入之后。
    """
    from rotate import ROTATE_SECONDS
    return ("多源头条，纯文本；每 %g 分钟轮换一条，走完全部再从头开始。"
            "标题只放屏上显示得下的 %g 全角字，余下原文接在正文里，源 %d 个"
            % (ROTATE_SECONDS / 60.0, LINE_WIDTH, n_src))


# 条目的稳定身份：轮播的 shown / current 与设备版 <guid> 都用它（完整版不是，见 _item_lines）。
def item_guid(it):
    """条目的稳定身份：链接 + 源地址的 12 位 md5 短哈希。

    只用于**设备版**：轮播的「已播标记」与 `feed-wrap.xml` 的 `<guid>`。
    完整版的 `<guid>` 是 `link|src` 原文（同一篇文章被两个源收录时 guid 不同，
    阅读器不会吞条目），两者不是同一个值，别互相套用。
    """
    seed = (it.get("link") or it.get("title") or "") + "|" + str(it.get("src") or "")
    return hashlib.md5(seed.encode("utf-8")).hexdigest()[:12]


# ---------------- 生成 RSS ----------------
def esc(s):
    """XML 文本 / 属性转义（含引号）。

    只做转义，**不负责剔除非法字符**：控制字符（U+0000–U+0008 等）会让整份 XML
    非法，这件事由 build_feed 的解析入口负责（`_sanitize`），因为只有那里能同时
    覆盖 ElementTree 与正则兜底两条通路。
    """
    return html.escape(s or "", quote=True)


def _channel_lines(feed_url, channel_title, description, screen):
    """<channel> 头部：设备版砍掉 atom:link / generator / ttl 三项省体积。"""
    now = email.utils.format_datetime(datetime.now(timezone.utc))
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">',
        "<channel>",
        "<title>%s</title>" % esc(channel_title),
        "<link>%s</link>" % esc(feed_url),
    ]
    if not screen:
        lines.append('<atom:link href="%s" rel="self" type="application/rss+xml"/>'
                     % esc(feed_url))
    lines += [
        "<description>%s</description>" % esc(description),
        "<language>zh-CN</language>",
        # 版权声明放在 channel 一级：条目本身已经有 <source>（源名 + 源地址）和指向原文的
        # <link>，但「整份聚合的版权归谁」原来一句没写。聚合别人的标题与摘要，这句话是必须的，
        # 也说明白了「要看全文点 link」。设备版同样带 —— 一版只发一条，这几十字节无所谓。
        "<copyright>%s</copyright>" % esc(COPYRIGHT),
        "<lastBuildDate>%s</lastBuildDate>" % now,
    ]
    if not screen:
        # 版本号写进 generator：从订阅端就能看出线上跑的是哪一版，排障不用去翻提交历史。
        # ttl=5 是给阅读器的轮询间隔（分钟），与抓取的 5 分钟节拍对齐；改节拍要一起改这里。
        lines += ["<generator>rss-hub %s</generator>" % esc(__version__), "<ttl>5</ttl>"]
    return lines


def _translation_lines(it, screen):
    """机器译文字段：完整版才发，原文 <title> 一个字不动（guid / 去重 / 轮播靠它）。"""
    if screen or not it.get("title_zh"):
        return []
    lines = ["<title_zh>%s</title_zh>" % esc(it["title_zh"])]
    # 通道名让前端标注显示实际翻译来源（Google译文 / MyMemory译文）；旧产物没有就不发。
    if it.get("title_by"):
        lines.append("<title_by>%s</title_by>" % esc(it["title_by"]))
    return lines


def _device_translation(it):
    """设备版正文首行：英文标题的机器译文，没译文就返回空串。

    Dot 云端只认 <title> 与 <description>，独立的 <title_zh> 字段在墨水屏上看不见；
    原文 <title> 又不能动（guid / 去重 / 已播标记都靠它），所以译文放进正文最前面。
    墨水屏只有 90 全角正文位，标注只用一个「译」字省屏宽、不写通道名（网页版仍带
    Google/MyMemory）；通道名留在 feed.xml 的 <title_by> 里，需要时仍可查。
    """
    zh = plain_text(it.get("title_zh") or "")
    return ("译：%s" % zh) if zh else ""


def _item_lines(it, screen):
    """一个 <item> 的字段。两种版本的差别集中在这里，一眼能对照。

    所有字段都用 .get 取：条目可能来自抓取路径、也可能来自上一份 feed 的回退路径，
    字段集不保证齐全，缺一个键不该让整份 feed 生成失败（`<source>` 的 url 同理，
    缺 src 时退化成空地址而不是 KeyError）。
    """
    title = it.get("title") or ""
    link = it.get("link") or ""
    if screen:
        head, tail = split_title(title)
        body = compose_body(tail, it.get("summary"), title,
                            lead=_device_translation(it))
    else:
        # 完整版不丢摘要：以前这里正文恒为空，阅读器里只剩标题，原 feed 的导语一段都读不到。
        # 标题保持原样（不截断），摘要单独截到 FEED_BODY_MAX。
        head = title
        body = compose_body("", it.get("summary"), title, body_max=FEED_BODY_MAX)

    # 译文独立字段只发完整版：设备版不发射 <title_zh>，译文由正文首行的「译：」承载；
    # Pi 的 rotate_screen 是从完整版 feed.xml 里读 title_zh 再渲染进设备版正文的。
    lines = ["<item>", "<title>%s</title>" % esc(head)] + _translation_lines(it, screen)
    # 设备版：标题装不下的余文 + 原 feed 摘要；完整版：原 feed 摘要
    if body:
        lines.append("<description>%s</description>" % esc(body))
    # 没有链接就不发 <link>：空的 <link></link> 会被阅读器当成一条死链，
    # 而 RSS 2.0 里 <link> 本来就是可选的，缺字段比给个空值干净。
    if link:
        lines.append("<link>%s</link>" % esc(link))
    if it.get("date_raw"):
        lines.append("<pubDate>%s</pubDate>" % esc(it["date_raw"]))
    elif (it.get("ts") or 0) > 0:
        # 负时间戳一律不发 <pubDate>，而不是交给 fromtimestamp 去碰运气：
        # 它在 Linux 上认负时间戳（返回 0001-01-01 这种假日期，产物看起来正常、
        # 实则写了个错误时间），在 Windows 上却抛 OSError —— 同一份代码在两个平台上
        # 一边静默出错、一边崩溃。统一按「没有可信时间」处理，与「没有链接就不发
        # <link>」同一口径（RSS 2.0 里 pubDate 本来就是可选的）。
        #
        # try 是第二层，留给超大值（OverflowError）：这一行在拼整份 XML 时跑，
        # 抛出去就是「这一轮一份文件都写不出来」，不能为一个坏时间赔上整份产物。
        try:
            lines.append("<pubDate>%s</pubDate>" % email.utils.format_datetime(
                datetime.fromtimestamp(it["ts"], timezone.utc)))
        except (OSError, OverflowError, ValueError):
            pass
    if screen:
        # 原来是把「链接|源地址」整串当 guid，动辄上百字节，小屏完全用不上。
        # 换成短哈希，稳定、唯一，体积降到十几字节；也是轮播判断「是否已展示」的键。
        lines.append('<guid isPermaLink="false">%s</guid>' % item_guid(it))
    else:
        # 完整版仍用「链接|源地址」：同一篇文章被两个源收录时 guid 不同，阅读器不会吞条目
        lines.append('<guid isPermaLink="false">%s</guid>'
                     % esc((link or title) + "|" + str(it.get("src") or "")))
    if it.get("src_name"):
        lines.append('<source url="%s">%s</source>'
                     % (esc(it.get("src") or ""), esc(plain_text(it["src_name"]))))
    lines.append("</item>")
    return lines


def build_rss(items, feed_url, stats, channel_title="RSS 聚合头条",
              description=None, screen=False):
    """出一份 RSS 2.0。

    screen=False 完整版：标题原样（可含 emoji），正文放清洗后的原 feed 摘要，
                 字段齐全（含 atom:link / generator / ttl），给标准阅读器用。
    screen=True  设备版：标题截到屏宽 + 余文进 description + 字段极简，
                 省略 atom:link / generator / ttl，guid 改成 12 位短哈希。
                 单条体积与完整版**基本持平**（实测 343 B vs 388 B，约 88%）：
                 省下的是 guid 长度与 channel 级三项，而 item 本身多带了标题余文，
                 所以「设备版更小」只对整份文件成立（一版只发一条），不是对单条成立。
                 对解析端来说仍是合法 RSS 2.0。

    stats 用 .get 取：调用方可能只传部分键（CI 烟测就只传六项），
    这里不该因为少一个统计字段把整份 feed 搞崩。
    """
    total = stats.get("total", 0)
    if description is None:
        description = "多源 RSS 头条聚合，按发布时间倒序（源 %d 个）" % total
    lines = _channel_lines(feed_url, channel_title, description, screen)
    for it in items:
        lines.extend(_item_lines(it, screen))
    lines.append("</channel></rss>")
    return "\n".join(lines)

