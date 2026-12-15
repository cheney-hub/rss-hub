#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""热点榜的纯函数与聚类策略（v1.28.0）。

只依赖标准库。复用 ai_digest / ai_summary 里已冻结的纯工具，不改它们的行为：
  AD._norm_title / AD._SEMANTIC_DUP_THRESHOLD / AD._load_accum
  AS.parse_pubdate / AS.filter_recent_items / AS.window_label

同稿聚类必须保留簇内**全部**成员：AD._dedup_similar 每簇只留一条，直接拿它
会让报道数恒为 1、热度公式失去意义，所以这里只借它的归一化与阈值、自己聚类。
"""
import difflib
import hashlib
import math
import os
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

import ai_digest as AD
import ai_summary as AS

# 中文虚词 + 新闻套话 + 标点空白。多字词按词剔除（避免把「创新高」的「新」
# 也吃掉），虚词与标点按单字剔除；剩下的连续串再切 2/3-gram。
_STOP_WORDS = (
    "的 了 和 在 是 有 与 为 对 中 等 及 将 被 从 这 其 并 更 最 "
    "记者 报道 表示 指出 消息 获悉 上午 下午 今天 昨日 最新 独家 视频 图 快讯"
).split()
_PUNCT = "，。、；：？！“”‘’（）《》〈〉【】…—·「」『』｜/\\|+-*#~`@$%^&=" \
         " \t\r\n"
STOPWORDS = frozenset(_STOP_WORDS) | frozenset(_PUNCT)
_STOP_ORDERED = sorted(STOPWORDS, key=len, reverse=True)

# 事件名短语：只去首尾虚词残字，中间实词与数字/字母整体保留。
_LABEL_PREFIXES = (
    "记者报道", "记者", "报道称", "报道", "表示", "指出", "消息", "获悉",
    "最新", "独家", "快讯", "视频", "上午", "下午", "今天", "昨日",
)
_LEADING_PARTICLES = frozenset("的了之乎者也矣焉哉而且则即亦又并等这其该於于")
_TRAILING_PARTICLES = frozenset(
    "的了之乎者也矣焉哉而且则即亦又并等这其该於于及将被从为对在与更最")
_PROTECTED_TAILS = frozenset((
    "触及", "涉及", "波及", "针对", "面对", "应对", "现在", "存在",
    "成为", "作为", "认为", "称为", "参与", "给予", "总和", "缓和",
    "关于", "对于", "在于", "鉴于", "趋于", "易于", "难以", "处于",
    "位于", "属于", "等于", "基于", "由于", "见于", "利于", "助于",
))
_WORD_CHARS = frozenset(
    "0123456789.%％abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_")
# 常见双字词/内部搭配：只用于识别半截词边界（首/尾），不做完整分词。
_CN_WORD_PAIRS = frozenset((
    "算力", "供给", "能力", "发布", "提升", "我国", "节点", "超节", "国产",
    "全国", "一代", "新型", "军国", "主义", "势力", "不择", "手段", "右翼",
    "日本", "国防", "经济", "运行", "总体", "平稳", "态势", "明显", "月份",
    "黄金", "现货", "向上", "触及", "美元", "盎司", "日内", "涨幅", "历史",
    "年度", "电影", "票房", "总票", "创新", "新高", "消费", "新一",
    # 政务/时政与常见新闻收尾词：只拦截断处的半截词，不参与完整分词。
    "欢迎", "晚宴", "集团", "领导", "峰会", "出席", "二十", "国集", "团领",
    "增长", "产量", "同比", "宣布", "外交", "关系", "断绝", "古巴", "加拉",
    "拉瓜", "招标", "部署", "芯片", "交付",
))
_WORD_START_CHARS = frozenset(pair[0] for pair in _CN_WORD_PAIRS)
_LABEL_MIN_LEN = 6
_LABEL_MAX_LEN = 16
# 截断标签的省略标记（三个半角点），只加在语义未完结的短语后；
# 它不计入正文的 16 字上限，完整短语与回退标签一律不加。
LABEL_ELLIPSIS = "..."
# 语义未完结判定的最短正文：更短的是核心短语选取，不是长度截断。
LABEL_ELLIPSIS_MIN_LEN = 15


def load_config() -> Dict[str, Any]:
    """读取全部可调参数；坏数值回退字面量默认值，绝不在 import 时崩。"""
    return {
        "feed_xml": os.environ.get("FEED_XML", "/dev/shm/rss-hub/feed.xml"),
        "accum_path": os.environ.get("AI_ACCUM_PATH", "/dev/shm/rss-hub/ai-accum.json"),
        "out": os.environ.get("AI_RADAR_OUT", "/dev/shm/rss-hub/ai-radar.json"),
        "window_hours": _as_int(os.environ.get("AI_RADAR_WINDOW_HOURS", "24"), 24),
        # 计算层输入上限：聚类前只取窗口内最新 N 条，与存储层 AI_ACCUM_CAP 无关。
        # 默认 1500：group_same_story 量级仍是 O(n²)，CPU ≈ 15.24e-6 × n²，
        # 1500 条约 34s，仍远低于 TimeoutStartSec=300，深夜不会再因数据累积超时。
        # reader 的「全天缓存」读的是完整 ai-accum.json，一条不丢。
        "input_cap": _as_int(os.environ.get("AI_RADAR_INPUT_CAP", "1500"), 1500),
        "top_n": _as_int(os.environ.get("AI_RADAR_TOP_N", "20"), 20),
        "min_reports": _as_int(os.environ.get("AI_RADAR_MIN_REPORTS", "2"), 2),
        "min_items": _as_int(os.environ.get("AI_RADAR_MIN_ITEMS", "3"), 3),
        "use_ai": os.environ.get("AI_RADAR_USE_AI", "1").strip() == "1",
        "mode": os.environ.get("AI_RADAR_MODE", "ai").strip(),
        "prescreen_top": _as_int(os.environ.get("AI_RADAR_PRESCREEN_TOP", "40"), 40),
        "cluster_sample": _as_int(os.environ.get("AI_RADAR_CLUSTER_SAMPLE", "6"), 6),
        "half_life": _as_float(
            os.environ.get("AI_RADAR_HEAT_HALF_LIFE_HOURS", "12"), 12.0),
        "zhipu_key": os.environ.get("ZHIPU_API_KEY", "").strip(),
    }


def _as_int(raw: str, default: int) -> int:
    """整数环境变量解析：空串 / 非数字 / 非正数一律回退默认值。"""
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _as_float(raw: str, default: float) -> float:
    """半衰期解析：必须为正有限数，否则回退默认值。"""
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return value if value > 0 and value == value and value != float("inf") else default


def ngrams(title: str) -> Set[str]:
    """标题归一 → 去停用词 → 字符级 2-gram / 3-gram，单条标题内先去重。"""
    clean = AD._norm_title(title)
    for word in _STOP_ORDERED:
        if word:
            clean = clean.replace(word, "")
    out: Set[str] = set()
    for size in (2, 3):
        for i in range(len(clean) - size + 1):
            out.add(clean[i:i + size])
    return out


def counter_for(members: List[Dict[str, Any]]) -> Counter:
    """簇内每条标题各贡献一次自己的 gram 集合，累计成 Counter。"""
    counter: Counter = Counter()
    for item in members:
        counter.update(ngrams(item.get("title", "")))
    return counter


def _normalize_for_label(title: str) -> str:
    """事件名归一：去空白标点与套话前缀，保留实词、数字、字母的连续串。"""
    text = AD._norm_title(title if isinstance(title, str) else "")
    text = "".join(ch for ch in text if ch not in _PUNCT)
    changed = True
    while changed and text:
        changed = False
        for prefix in _LABEL_PREFIXES:
            if text.startswith(prefix) and len(text) > len(prefix):
                text = text[len(prefix):]
                changed = True
                break
    return text


def _is_word_char(ch: str) -> bool:
    """数字/小数点/百分号/字母认作整体，切分时不能从中间断开。"""
    return ch.isdigit() or ch in _WORD_CHARS


def _common_substrings(members: List[Dict[str, Any]],
                       min_cover_ratio: float = 0.5) -> List[Tuple[str, float]]:
    """至少覆盖 min_cover_ratio 成员的连续子串及其覆盖度（出现顺序稳定）。"""
    titles = [_normalize_for_label(it.get("title", "")) for it in members]
    titles = [t for t in titles if t]
    total = len(members)
    if not titles or total == 0:
        return []
    need = min(total, max(1, int(math.ceil(total * min_cover_ratio))))
    shortest = min(titles, key=len)
    others = list(titles)
    others.remove(shortest)
    out: Dict[str, float] = {}
    size = len(shortest)
    # 以最短标题为种子：只在词/数字边界起止，避免「026」这类半截数字候选。
    for start in range(size):
        if start and (
                (_is_word_char(shortest[start - 1])
                 and _is_word_char(shortest[start]))
                or shortest[start - 1] + shortest[start] in _CN_WORD_PAIRS):
            continue
        for end in range(start + 2, size + 1):
            if end < size and _is_word_char(shortest[end - 1]) \
                    and _is_word_char(shortest[end]):
                continue
            cand = shortest[start:end]
            hits = 1 + sum(1 for other in others if cand in other)
            if hits >= need and cand not in out:
                out[cand] = hits / float(total)
    return [(text, ratio) for text, ratio in out.items()]


def _trim_edges(text: str) -> str:
    """去掉首尾虚词残字；「触及」「成为」这类实词结尾不拆。"""
    while text and text[0] in _LEADING_PARTICLES:
        text = text[1:]
    while text:
        if text[-1] not in _TRAILING_PARTICLES:
            break
        if len(text) >= 2 and text[-2:] in _PROTECTED_TAILS:
            break
        text = text[:-1]
    return text


def _semantic_cut(text: str, limit: int) -> int:
    """取不切断数字/字母串的截点，优先虚词或词性切换处。"""
    cut = limit
    for i in range(2, limit + 1):
        if (text[i] in _LEADING_PARTICLES
                or text[i - 1] in _TRAILING_PARTICLES
                or _is_word_char(text[i]) != _is_word_char(text[i - 1])):
            cut = i
    if cut < len(text) and cut > 0 and _is_word_char(text[cut - 1]) \
            and _is_word_char(text[cut]):
        while cut > 0 and _is_word_char(text[cut - 1]):
            cut -= 1
    # 中文词尾保护：切口把「算力 / 发布」这类词劈成两半时，退到词首再截。
    while cut > 0 and cut < len(text) \
            and text[cut - 1] + text[cut] in _CN_WORD_PAIRS:
        cut -= 1
    return max(0, cut)


def _backoff_half_word(text: str) -> str:
    """末尾单字若是常见词首且前两字不成词，退回完整词尾（如「…我国算」）。"""
    while len(text) >= 3 and text[-1] in _WORD_START_CHARS:
        if text[-2:] in _CN_WORD_PAIRS:
            break
        text = text[:-1]
    return text


def _trim_label(text: str, max_len: int = 16) -> str:
    """修剪成完整短语：去虚词残字、数字整体保护、中文词尾保护、语义截断。"""
    out = _trim_edges(text)
    if len(out) > max_len:
        out = _trim_edges(out[:_semantic_cut(out, max_len)])
    out = _backoff_half_word(out)
    return out if len(out) >= 2 else ""


def _child_text(node: ET.Element, tag: str) -> str:
    """取 <item> 子元素的 textContent；缺节点或 None 都归空串。"""
    child = node.find(tag)
    return (child.text or "").strip() if child is not None else ""


def _parse_feed(path: str) -> List[Dict[str, str]]:
    """解析完整版 feed.xml；文件缺失 / XML 坏掉一律视作空列表。"""
    items: List[Dict[str, str]] = []
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError, ValueError):
        return items
    for node in root.iter("item"):
        items.append({
            "title": _child_text(node, "title"),
            "link": _child_text(node, "link"),
            "summary": _child_text(node, "description"),
            "date_raw": _child_text(node, "pubDate"),
            "source": _child_text(node, "source"),
        })
    return items


def load_items(feed_xml: str, accum_path: str) -> List[Dict[str, str]]:
    """feed 在前、当日池在后，按 link 去重（照 reader.html 的 Set 范式）。"""
    feed = _parse_feed(feed_xml)
    try:
        accum = AD._load_accum(accum_path)
    except Exception:
        accum = []
    if not isinstance(accum, list):
        accum = []
    out: List[Dict[str, str]] = []
    seen: Set[str] = set()
    for raw in feed + accum:
        if not isinstance(raw, dict):
            continue
        item = {
            "title": str(raw.get("title") or "").strip(),
            "link": str(raw.get("link") or "").strip(),
            "summary": str(raw.get("summary") or "").strip(),
            "date_raw": str(raw.get("date_raw") or "").strip(),
            "source": str(raw.get("source") or "").strip(),
        }
        link = item["link"]
        if link:
            if link in seen:
                continue
            seen.add(link)
        out.append(item)
    return out


def item_dt(item: Dict[str, Any]) -> Optional[datetime]:
    """条目时间的 SGT aware datetime；未来 / 坏日期由 filter_recent_items 处理。"""
    return AS.parse_pubdate(str(item.get("date_raw") or ""))


def recent_items(items: List[Dict[str, Any]], now: datetime,
                 hours: int) -> List[Dict[str, Any]]:
    """时间窗（max_items=0 即不截断），未来与坏日期由 AS 统一丢弃。"""
    return AS.filter_recent_items(items, now=now, hours=hours, max_items=0)


def group_same_story(items: List[Dict[str, Any]],
                     threshold: Optional[float] = None) -> List[List[Dict[str, Any]]]:
    """同稿聚类：标题归一后 ratio ≥ 阈值即入簇，**保留全部成员**。

    只与簇首比，但先用 SequenceMatcher 的两个**上界**（real_quick_ratio 按长度、
    quick_ratio 按字符频数）筛掉不可能达标的对，最后才算 ratio。上界只会高估，
    因此结果与原逐个 ratio 完全一致。每个簇首的匹配器只建一次（seq2 固定），
    避免 3000 条时重复构造数百万次 b2j 索引；空标题自成一簇，免得两个空标题
    被 difflib 判成 1.0 而误并。
    """
    floor = AD._SEMANTIC_DUP_THRESHOLD if threshold is None else threshold
    groups: List[List[Dict[str, Any]]] = []
    reps: List[str] = []
    matchers: List[Optional[difflib.SequenceMatcher]] = []
    for item in items:
        norm = AD._norm_title(item.get("title", ""))
        hit: Optional[int] = None
        if norm:
            for idx, matcher in enumerate(matchers):
                if matcher is None:
                    continue
                matcher.set_seq1(norm)
                if matcher.real_quick_ratio() < floor:
                    continue
                if matcher.quick_ratio() < floor:
                    continue
                if matcher.ratio() >= floor:
                    hit = idx
                    break
        if hit is None:
            groups.append([item])
            reps.append(norm)
            matchers.append(difflib.SequenceMatcher(None, "", norm) if norm else None)
        else:
            groups[hit].append(item)
    return groups


def latest_of(members: List[Dict[str, Any]]) -> Dict[str, Any]:
    """取簇内时间最新的一条；全是坏日期时退回第一条。"""
    best: Dict[str, Any] = members[0] if members else {}
    best_dt: Optional[datetime] = None
    for item in members:
        dt = item_dt(item)
        if dt is not None and (best_dt is None or dt > best_dt):
            best, best_dt = item, dt
    return best


def _label_needs_ellipsis(phrase: str,
                          members: List[Dict[str, Any]]) -> bool:
    """判断选中短语是否语义未完结、需要末尾附省略号。

    四条确定性判据（全部满足才加）：正文至少 15 字；不以数量/完结单位收尾；
    是某条归一化标题的严格前缀且后面还有内容；紧接字符不全是虚词/副连词。
    短短语是核心短语选取而非长度截断；数量单位与虚词分句属于自然收尾。
    """
    if len(phrase) < LABEL_ELLIPSIS_MIN_LEN:
        return False
    if phrase[-1].isdigit() or phrase[-1] in "亿万元倍个人次条项年月日时分":
        return False
    norms = [_normalize_for_label(it.get("title", "")) for it in members]
    follows = [n[len(phrase)] for n in norms
               if n.startswith(phrase) and len(n) > len(phrase)]
    if not follows:
        return False
    tail = set(_PUNCT) | _LEADING_PARTICLES | _TRAILING_PARTICLES | \
        set("再又就才便将已经正")
    if all(c in tail for c in follows):
        return False
    return True


def label_for(members: List[Dict[str, Any]],
              counter: Optional[Counter] = None) -> str:
    """事件名：优先共有连续短语（6-16 字），无合规候选时回退词频 gram。

    选中短语若满足 ``_label_needs_ellipsis``（语义未完结），末尾附
    ``LABEL_ELLIPSIS``；完整短语与所有回退路径不加。省略号不计入正文长度
    上限，正文仍守 6-16 字，只有展示串最多到 19 字符。
    """
    phrases: List[Tuple[float, bool, bool, int, int, str]] = []
    titles = [_normalize_for_label(it.get("title", "")) for it in members]
    for index, (text, cover) in enumerate(_common_substrings(members)):
        phrase = _trim_label(text)
        if _LABEL_MIN_LEN <= len(phrase) <= _LABEL_MAX_LEN:
            # 未硬截优先、标题前缀优先，其次才比长度与原序。
            is_prefix = any(t.startswith(text) for t in titles if t)
            phrases.append((-cover, len(text) > len(phrase),
                            not is_prefix, -len(phrase), index, phrase))
    if phrases:
        phrases.sort()
        best = phrases[0]
        return best[5] + (LABEL_ELLIPSIS
                          if _label_needs_ellipsis(best[5], members) else "")
    # 回退保持旧口径：counter 只在无合规短语时启用，兼容调用方与既有测试。
    freq = counter if counter is not None else counter_for(members)
    floor = len(members) / 2.0
    ranked = sorted(freq.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0]))
    for gram, count in ranked:
        if count > 0 and count >= floor:
            return gram
    fallback = AD._norm_title(latest_of(members).get("title", ""))[:24]
    return fallback or "未命名事件"


def unique_sources(members: List[Dict[str, Any]]) -> List[str]:
    """簇内来源去重，保持首次出现顺序；缺来源记「未知来源」。"""
    out: List[str] = []
    seen: Set[str] = set()
    for item in members:
        src = str(item.get("source") or "").strip() or "未知来源"
        if src not in seen:
            seen.add(src)
            out.append(src)
    return out


def source_list(members: List[Dict[str, Any]], limit: int = 12) -> List[str]:
    """payload 里的来源上限 12 家，超出折叠成「等 N 家」。"""
    srcs = unique_sources(members)
    if len(srcs) <= limit:
        return srcs
    return srcs[:limit] + ["等 %d 家" % (len(srcs) - limit)]


def heat(last_date: str, report_count: int, source_count: int,
         now: datetime, config: Dict[str, Any]) -> float:
    """报道热度：篇数 × 来源数 × 时间半衰期，本地确定性计算。"""
    dt = AS.parse_pubdate(last_date)
    age = 0.0 if dt is None else (now - dt).total_seconds() / 3600.0
    age = min(max(age, 0.0), float(config["window_hours"]))
    decay = 0.5 ** (age / float(config["half_life"]))
    return round(report_count * source_count * decay, 2)


def make_event(members: List[Dict[str, Any]], label: str, mode: str,
               now: datetime, config: Dict[str, Any]) -> Dict[str, Any]:
    """把一个成员簇组装成 payload 事件（_last_ts 仅供排序，出 payload 前剥掉）。"""
    last = latest_of(members)
    last_date = str(last.get("date_raw") or "")
    dt = item_dt(last)
    samples = [{
        "title": str(it.get("title") or ""),
        "source": str(it.get("source") or ""),
        "date_raw": str(it.get("date_raw") or ""),
        "link": str(it.get("link") or ""),
    } for it in members[:5]]
    return {
        "key": hashlib.sha1(label.encode("utf-8")).hexdigest()[:12],
        "label": label,
        "heat": heat(last_date, len(members), len(unique_sources(members)),
                     now, config),
        "report_count": len(members),
        "source_count": len(unique_sources(members)),
        "sources": source_list(members),
        "last_date": last_date,
        "status": "→",
        "mode": mode,
        "samples": samples,
        "_last_ts": dt.timestamp() if dt is not None else 0.0,
    }


def sort_events(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """排序主键：热度 → 篇数 → 来源数 → 最新时间。"""
    return sorted(events, key=lambda e: (-e["heat"], -e["report_count"],
                                         -e["source_count"],
                                         -e.get("_last_ts", 0.0)))


def finalize_events(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """排序、写 rank、剥掉内部排序字段，得到可直接进 payload 的事件列表。"""
    out: List[Dict[str, Any]] = []
    for rank, event in enumerate(sort_events(events), 1):
        row: Dict[str, Any] = {"rank": rank}
        row.update({k: v for k, v in event.items() if k != "_last_ts"})
        out.append(row)
    return out


class KeywordCluster(object):
    """降级路径与回测基准：n-gram 词频命名 + 本地热度排序。"""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        """保存配置与最近一次聚类的中间结果（AICluster 复用）。"""
        self.config = config if config is not None else load_config()
        self.clusters: List[Dict[str, Any]] = []
        self.mode = "keyword"
        self.degraded_reason = ""

    def group(self, items: List[Dict[str, Any]],
              now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """同稿聚类 → Counter 命名 → 逐簇算热度 → 排序返回事件。"""
        end = now if now is not None else datetime.now(AS.SGT)
        self.clusters = []
        for members in group_same_story(items):
            counter = counter_for(members)
            label = label_for(members, counter)
            event = make_event(members, label, "keyword", end, self.config)
            self.clusters.append({"members": members, "counter": counter,
                                  "event": event, "label": label})
        self.clusters.sort(key=lambda c: (-c["event"]["heat"],
                                          -c["event"]["report_count"],
                                          -c["event"]["source_count"],
                                          -c["event"].get("_last_ts", 0.0)))
        return finalize_events([c["event"] for c in self.clusters])


class AICluster(object):
    """AI 整理路径：词频簇预筛取样 → AI 判同事件 → 映射回全部成员。"""

    def __init__(self, config: Optional[Dict[str, Any]] = None, ai_module=None):
        """ai_module 可注入以便离线测试；默认使用 hot_ai 模块。"""
        if ai_module is None:
            import hot_ai as ai_module
        self.ai = ai_module
        self.config = config if config is not None else load_config()
        self.mode = "keyword"
        self.degraded_reason = ""
        self.samples: List[tuple] = []
        self.cluster_map: Dict[int, int] = {}

    def _prescreen(self, clusters: List[Dict[str, Any]]) -> None:
        """按热度取前 N 簇、每簇最多 M 条标题，编号全局 1-based。"""
        samples: List[tuple] = []
        mapping: Dict[int, int] = {}
        index = 0
        top = clusters[:self.config["prescreen_top"]]
        for cid, cluster in enumerate(top):
            for member in cluster["members"][:self.config["cluster_sample"]]:
                index += 1
                samples.append((index, str(member.get("title") or "")))
                mapping[index] = cid
        self.samples, self.cluster_map = samples, mapping

    def _apply_groups(self, clusters: List[Dict[str, Any]],
                      groups: List[Dict[str, Any]],
                      now: datetime) -> List[Dict[str, Any]]:
        """AI 的 indices 查映射取回全部成员；未覆盖的候选簇原样保留。"""
        covered: Set[int] = set()
        events: List[Dict[str, Any]] = []
        for group in groups:
            ids: Set[int] = set()
            for idx in group["indices"]:
                cid = self.cluster_map.get(idx)
                if cid is not None:
                    ids.add(cid)
            if not ids:
                continue
            covered |= ids
            members: List[Dict[str, Any]] = []
            for cid in sorted(ids):
                members.extend(clusters[cid]["members"])
            events.append(make_event(members, group["event"], "ai", now,
                                     self.config))
        for cid, cluster in enumerate(clusters):
            if cid not in covered:
                events.append(cluster["event"])
        return events

    def group(self, items: List[Dict[str, Any]],
              now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """先跑关键词基准，再尝试 AI 整理；任何失败都留下关键词榜。"""
        end = now if now is not None else datetime.now(AS.SGT)
        base = KeywordCluster(self.config)
        keyword_events = base.group(items, end)
        self._prescreen(base.clusters)
        if not self.samples:
            self.mode = "keyword"
            self.degraded_reason = "时间窗内没有可用标题"
            return keyword_events
        groups, reason = self.ai.merge_clusters(self.samples, self.config)
        if not groups:
            self.mode = "keyword"
            self.degraded_reason = reason or "AI 整理未产出有效分组"
            return keyword_events
        self.mode = "ai"
        self.degraded_reason = ""
        return finalize_events(self._apply_groups(base.clusters, groups, end))


def get_clusterer(config: Optional[Dict[str, Any]] = None):
    """工厂：显式关闭或不是 ai 模式时用关键词路径，否则走 AI 整理。"""
    cfg = config if config is not None else load_config()
    if cfg["use_ai"] and cfg["mode"] == "ai":
        return AICluster(cfg)
    return KeywordCluster(cfg)
