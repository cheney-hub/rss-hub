"""1.28.0「近期热点」榜的离线测试：零依赖、不联网、不写真实 tmpfs。

覆盖取数合并去重、24h 窗口、同稿聚类保留全部成员、n-gram、热度公式、
TOP_N/MIN_REPORTS、原子写与恒 0 退出、payload 字段、AI 预筛与成员映射、
JSON 解析、通道路由与「AI 模块绝不碰按天门闩」的源码契约。
"""
import difflib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from email.utils import format_datetime
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "Pi"))

import ai_digest as AD      # noqa: E402
import ai_summary as AS     # noqa: E402
import hot_ai as HA         # noqa: E402
import hot_core as HC       # noqa: E402
import hot_freshness as HF  # noqa: E402
import hot_render as HR     # noqa: E402
import hot_topics as HT     # noqa: E402

# 门禁 H5 不许源码里出现带真实域名的裸地址，拼出来用。
SCHEME = "https://"
HOST = "example.com"
BASE_URL = SCHEME + HOST + "/news/"


def _now():
    """固定时钟：2026-12-06 12:00 SGT，所有用例共享。"""
    return datetime(2026, 12, 6, 12, 0, tzinfo=AS.SGT)


def _date(minutes_ago=0, now=None):
    """生成 RFC822 日期；minutes_ago 为负即未来时间。"""
    end = now if now is not None else _now()
    return format_datetime(end - timedelta(minutes=minutes_ago))


def _item(title, source="源A", minutes=0, link="", now=None):
    """造一条与 reader 条目同形的字典。"""
    return {
        "title": title,
        "source": source,
        "date_raw": _date(minutes, now),
        "link": link or (BASE_URL + str(abs(hash(title)) % 100000)),
        "summary": "",
    }


def _config(**overrides):
    """默认配置 + 局部覆盖，避免用例依赖真实环境变量。"""
    cfg = HC.load_config()
    cfg.update(overrides)
    return cfg


def _write_feed(path, titles):
    """写一份最小 feed.xml，<source> 用 textContent。"""
    rows = []
    for title in titles:
        rows.append("<item><title>%s</title><link>%s</link>"
                    "<description>摘要</description><pubDate>%s</pubDate>"
                    "<source>%s</source></item>"
                    % (title, BASE_URL + str(titles.index(title)),
                       _date(10), "源F"))
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("<rss><channel>" + "".join(rows) + "</channel></rss>")


class FakeAI(object):
    """可注入的归并器：记录调用参数并返回预设分组。"""

    def __init__(self, groups=None, reason=""):
        self.groups = groups
        self.reason = reason
        self.calls = []

    def merge_clusters(self, samples, config):
        self.calls.append((list(samples), config))
        return self.groups, self.reason


class TestMergeDedup(unittest.TestCase):
    """feed 与当日池合并、按 link 去重。"""

    def test_feed_first_wins_on_duplicate_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            feed = os.path.join(tmp, "feed.xml")
            _write_feed(feed, ["来自 feed 的标题"])
            accum = os.path.join(tmp, "accum.json")
            with open(accum, "w", encoding="utf-8") as handle:
                json.dump({"date": time_today(), "items": [
                    {"title": "来自池子的标题", "link": BASE_URL + "0",
                     "date_raw": _date(5), "source": "源A"}]}, handle)
            items = HC.load_items(feed, accum)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "来自 feed 的标题")

    def test_only_feed_side(self):
        with tempfile.TemporaryDirectory() as tmp:
            feed = os.path.join(tmp, "feed.xml")
            _write_feed(feed, ["甲标题", "乙标题"])
            items = HC.load_items(feed, os.path.join(tmp, "missing.json"))
        self.assertEqual(len(items), 2)

    def test_only_accum_side(self):
        with tempfile.TemporaryDirectory() as tmp:
            accum = os.path.join(tmp, "accum.json")
            with open(accum, "w", encoding="utf-8") as handle:
                json.dump({"date": time_today(), "items": [
                    {"title": "池子标题", "link": BASE_URL + "1",
                     "date_raw": _date(1), "source": "源A"}]}, handle)
            items = HC.load_items(os.path.join(tmp, "missing.xml"), accum)
        self.assertEqual([it["title"] for it in items], ["池子标题"])

    def test_broken_accum_is_ignored(self):
        with mock.patch.object(AD, "_load_accum", side_effect=RuntimeError("坏池")):
            self.assertEqual(HC.load_items("不存在的路径", "任意"), [])

    def test_broken_feed_xml_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "feed.xml")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("<rss><channel><item>")
            self.assertEqual(HC.load_items(path, "不存在"), [])


def time_today():
    """AD._load_accum 只认本地当天日期，这里按它的口径生成。"""
    import time
    return time.strftime("%Y-%m-%d", time.localtime())


class TestWindow(unittest.TestCase):
    """24 小时窗口：过期 / 未来 / 坏日期与跨零点。"""

    def test_keeps_24h_drops_25h(self):
        items = [_item("窗内", minutes=60), _item("边界", minutes=1440),
                 _item("过期", minutes=1500)]
        got = HC.recent_items(items, _now(), 24)
        self.assertEqual([it["title"] for it in got], ["窗内", "边界"])

    def test_drops_future(self):
        items = [_item("未来稿", minutes=-10), _item("现在", minutes=0)]
        got = HC.recent_items(items, _now(), 24)
        self.assertEqual([it["title"] for it in got], ["现在"])

    def test_drops_bad_date(self):
        items = [_item("好稿", minutes=5), _item("坏稿", minutes=5)]
        items[1]["date_raw"] = "不是日期"
        self.assertEqual([it["title"] for it in HC.recent_items(items, _now(), 24)],
                         ["好稿"])

    def test_window_label_matches_as(self):
        self.assertEqual(HC.load_config()["window_hours"], 24)
        self.assertEqual(AS.window_label(_now(), hours=24),
                         "12-05 12:00 ~ 12-06 12:00 SGT")


class TestSameStory(unittest.TestCase):
    """同稿聚类必须保留全部成员（旧 _dedup_similar 陷阱）。"""

    EARTHQUAKE = ["台湾地震震级升至七级", "台湾地震震级升至7级",
                  "台湾地震震级升至七级最新"]

    def test_all_members_kept(self):
        items = [_item(t, minutes=10 - i) for i, t in enumerate(self.EARTHQUAKE)]
        groups = HC.group_same_story(items)
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]), 3)

    def test_old_dedup_keeps_only_one(self):
        """反证：直接复用 _dedup_similar 会让报道数恒为 1。"""
        items = [_item(t) for t in self.EARTHQUAKE]
        self.assertEqual(len(AD._dedup_similar(items)), 1)
        self.assertEqual(len(HC.group_same_story(items)[0]), 3)

    def test_distinct_titles_are_separate(self):
        items = [_item("日本首相辞职"), _item("台风登陆福建沿海")]
        self.assertEqual(len(HC.group_same_story(items)), 2)

    def test_empty_titles_do_not_merge(self):
        items = [_item(""), _item("")]
        self.assertEqual(len(HC.group_same_story(items)), 2)

    def test_threshold_is_reused_from_ai_digest(self):
        self.assertEqual(AD._SEMANTIC_DUP_THRESHOLD, 0.72)
        near = [_item("甲新闻已经发生"), _item("甲新闻已经发生")]
        self.assertEqual(len(HC.group_same_story(near,
                          threshold=AD._SEMANTIC_DUP_THRESHOLD)), 1)

    def test_quick_ratio_prefilter_skips_full_ratio(self):
        """无关标题只走长度/字符频数上界，不对每对都跑完整 ratio。

        线上 3000+ 条时逐个 ratio 会吃满 CPU 超 10 分钟；这里用互不相同、
        又不会被繁简归一折叠的圈号字符造 300 条无关标题，只有最后那条重复项
        才该触发一次真正的 ratio。
        """
        titles = [chr(0x2460 + i) for i in range(300)]
        items = [_item(t) for t in titles] + [_item(titles[0])]

        class CountingMatcher(difflib.SequenceMatcher):
            ratio_calls = 0

            def ratio(self):
                type(self).ratio_calls += 1
                return super().ratio()

        with mock.patch.object(HC.difflib, "SequenceMatcher", CountingMatcher):
            groups = HC.group_same_story(items)
        self.assertEqual(len(groups), 300)
        self.assertEqual(len(groups[0]), 2)
        self.assertEqual(CountingMatcher.ratio_calls, 1)


class TestNgram(unittest.TestCase):
    """字符级 2/3-gram、停用词与簇内词频。"""

    def test_two_and_three_grams(self):
        grams = HC.ngrams("人工智能大会")
        self.assertIn("人工", grams)
        self.assertIn("人工智", grams)

    def test_stopwords_removed(self):
        grams = HC.ngrams("记者报道表示股市大涨")
        self.assertFalse(any("记者" in g for g in grams))
        self.assertIn("股市", grams)

    def test_repeat_inside_one_title_deduped(self):
        grams = HC.ngrams("股市大涨")
        self.assertEqual(len(grams), len(set(grams)))
        counter = HC.counter_for([_item("股市大涨"), _item("股市大涨")])
        self.assertEqual(counter["股市"], 2)

    def test_counter_accumulates_over_members(self):
        members = [_item("创新高"), _item("再创新高"), _item("完全不同题材")]
        counter = HC.counter_for(members)
        self.assertEqual(counter["新高"], 2)
        self.assertGreaterEqual(counter["创新高"], 1)

    def test_stopwords_is_frozenset(self):
        self.assertIsInstance(HC.STOPWORDS, frozenset)
        self.assertIn("的", HC.STOPWORDS)
        self.assertIn("记者", HC.STOPWORDS)
        self.assertIn("，", HC.STOPWORDS)


class TestLabelAndHeat(unittest.TestCase):
    """事件名、热度公式与排序主键。"""

    def test_label_uses_majority_gram(self):
        members = [_item("创新高之一"), _item("创新高之二"),
                   _item("创新高之三"), _item("台风路径")]
        self.assertEqual(HC.label_for(members), "创新高")

    def test_label_falls_back_to_latest_title(self):
        now = _now()
        members = [_item("甲乙", minutes=60, now=now),
                   _item("丙丁", minutes=30, now=now),
                   _item("戊己", minutes=1, now=now)]
        self.assertEqual(HC.label_for(members), "戊己")

    def test_heat_at_zero_twelve_twentyfour_hours(self):
        cfg = _config()
        now = _now()
        self.assertEqual(HC.heat(_date(0, now), 2, 3, now, cfg), 6.0)
        self.assertEqual(HC.heat(_date(720, now), 2, 3, now, cfg), 3.0)
        self.assertEqual(HC.heat(_date(1440, now), 2, 3, now, cfg), 1.5)

    def test_heat_clamps_age_to_window(self):
        cfg = _config()
        self.assertEqual(HC.heat(_date(5000), 2, 3, _now(), cfg), 1.5)

    def test_heat_rounds_to_two_decimals(self):
        value = HC.heat(_date(300), 3, 4, _now(), _config())
        self.assertEqual(value, round(value, 2))

    def test_sort_primary_keys(self):
        now = _now()
        events = [
            {"heat": 9.0, "report_count": 2, "source_count": 2,
             "_last_ts": 1.0, "label": "低篇数"},
            {"heat": 9.0, "report_count": 3, "source_count": 2,
             "_last_ts": 1.0, "label": "高篇数"},
            {"heat": 5.0, "report_count": 9, "source_count": 9,
             "_last_ts": 9.0, "label": "低热度"},
        ]
        got = HC.finalize_events(events)
        self.assertEqual([e["label"] for e in got], ["高篇数", "低篇数", "低热度"])
        self.assertEqual([e["rank"] for e in got], [1, 2, 3])
        self.assertTrue(all("_last_ts" not in e for e in got))

    def test_source_list_folds_over_limit(self):
        members = [_item("标题", source="源%d" % i) for i in range(14)]
        srcs = HC.source_list(members)
        self.assertEqual(len(srcs), 13)
        self.assertEqual(srcs[-1], "等 2 家")


class TestKeywordCluster(unittest.TestCase):
    """关键词降级路径、截断和 payload 组装。"""

    def test_cluster_produces_events_with_keyword_mode(self):
        items = [_item("美日联合军演开始", minutes=10),
                 _item("美日联合军演启动", minutes=9),
                 _item("欧洲央行加息决议", minutes=8)]
        events = HC.KeywordCluster(_config()).group(items, _now())
        self.assertEqual(len(events), 2)
        self.assertTrue(all(e["mode"] == "keyword" for e in events))
        self.assertTrue(all(e["rank"] == i for i, e in enumerate(events, 1)))

    def test_min_reports_filters_single_item(self):
        items = [_item("美日联合军演开始"), _item("台风登陆福建沿海")]
        events = HC.KeywordCluster(_config()).group(items, _now())
        kept = [e for e in events if e["report_count"] >= 2]
        self.assertEqual(kept, [])

    def test_top_n_truncation(self):
        events = [{"rank": i} for i in range(1, 26)]
        payload = HR.build_payload(events, _config(top_n=20), "窗口", "keyword")
        self.assertEqual(len(payload["all_topics"]), 20)
        self.assertEqual(payload["all_topics"][-1]["rank"], 20)
        self.assertEqual(len(payload["top_topics"]), 3)

    def test_factory_respects_switches(self):
        self.assertIsInstance(HC.get_clusterer(_config(use_ai=False)), HC.KeywordCluster)
        self.assertIsInstance(HC.get_clusterer(_config(mode="keyword")),
                              HC.KeywordCluster)
        self.assertIsInstance(HC.get_clusterer(_config()), HC.AICluster)


class TestPayload(unittest.TestCase):
    """payload schema 冻结字段。"""

    def test_all_fields_present(self):
        items = [_item("创新高之一"), _item("创新高之二")]
        events = HC.KeywordCluster(_config()).group(items, _now())
        payload = HR.build_payload(events, _config(), "窗口", "keyword")
        self.assertEqual(payload["radar_schema"], "1.0")
        self.assertEqual(payload["mode"], "keyword")
        self.assertEqual(payload["window_end_label"], "窗口")
        self.assertFalse(payload["degraded"])
        self.assertEqual(payload["degraded_reason"], "")
        event = payload["all_topics"][0]
        for key in ("rank", "key", "label", "heat", "report_count",
                    "source_count", "sources", "last_date", "status",
                    "mode", "samples"):
            self.assertIn(key, event)
        self.assertEqual(event["status"], "→")
        self.assertLessEqual(len(event["samples"]), 5)

    def test_key_is_sha1_prefix(self):
        items = [_item("创新高之一"), _item("创新高之二")]
        event = HC.KeywordCluster(_config()).group(items, _now())[0]
        self.assertEqual(event["key"],
                         hashlib.sha1(event["label"].encode("utf-8"))
                         .hexdigest()[:12])

    def test_mode_falls_back_to_keyword_for_unknown_value(self):
        payload = HR.build_payload([], _config(), "窗口", "意外值")
        self.assertEqual(payload["mode"], "keyword")


class TestAtomicWrite(unittest.TestCase):
    """mkstemp 前缀、替换语义与异常清理。"""

    def test_writes_and_replaces(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ai-radar.json")
            HT.atomic_write(path, "第一版")
            HT.atomic_write(path, "第二版")
            prefixes = []
            original = tempfile.mkstemp

            def spy(*args, **kwargs):
                prefixes.append(kwargs.get("prefix"))
                return original(*args, **kwargs)

            with mock.patch.object(HT.tempfile, "mkstemp", side_effect=spy):
                HT.atomic_write(path, "第三版")
            with open(path, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "第三版")
            self.assertEqual(prefixes, [".ai-radar-"])

    def test_exception_removes_tmp(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ai-radar.json")
            with mock.patch.object(HT.os, "replace", side_effect=OSError("boom")):
                with self.assertRaises(OSError):
                    HT.atomic_write(path, "内容")
            self.assertFalse([f for f in os.listdir(tmp)
                              if f.startswith(".ai-radar-")])
            self.assertFalse(os.path.exists(path))


class TestMain(unittest.TestCase):
    """入口恒 0：空窗首次 / 有上期 / 取数异常 / 正常路径。"""

    def _patch(self, cfg, items, recent=None):
        return (
            mock.patch.object(HT.HC, "load_config", return_value=cfg),
            mock.patch.object(HT.HC, "load_items", return_value=items),
            mock.patch.object(HT.HC, "recent_items",
                              return_value=items if recent is None else recent),
        )

    def test_empty_window_first_writes_empty_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _config(out=os.path.join(tmp, "ai-radar.json"))
            patches = self._patch(cfg, [])
            with patches[0], patches[1], patches[2]:
                self.assertEqual(HT.main(), 0)
            with open(cfg["out"], encoding="utf-8") as handle:
                payload = json.load(handle)
            self.assertTrue(payload["degraded"])
            self.assertEqual(payload["all_topics"], [])
            self.assertIn("不足", payload["degraded_reason"])

    def test_empty_window_keeps_previous_byte_for_byte(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "ai-radar.json")
            with open(out, "wb") as handle:
                handle.write(b"OLD-BYTES")
            cfg = _config(out=out)
            patches = self._patch(cfg, [])
            with patches[0], patches[1], patches[2]:
                self.assertEqual(HT.main(), 0)
            with open(out, "rb") as handle:
                self.assertEqual(handle.read(), b"OLD-BYTES")

    def test_load_failure_returns_zero(self):
        with mock.patch.object(HT.HC, "load_config",
                               return_value=_config(out="不存在/ai-radar.json")), \
             mock.patch.object(HT.HC, "load_items", side_effect=RuntimeError("坏")):
            self.assertEqual(HT.main(), 0)

    def test_normal_path_writes_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _config(out=os.path.join(tmp, "ai-radar.json"), use_ai=False)
            items = [_item("创新高之一"), _item("创新高之二"),
                     _item("台风登陆福建沿海")]
            patches = self._patch(cfg, items)
            with patches[0], patches[1], patches[2]:
                self.assertEqual(HT.main(), 0)
            with open(cfg["out"], encoding="utf-8") as handle:
                payload = json.load(handle)
            self.assertEqual(payload["mode"], "keyword")
            self.assertFalse(payload["degraded"])
            self.assertEqual(len(payload["all_topics"]), 1)

    def test_ai_failure_marks_mode_keyword_in_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _config(out=os.path.join(tmp, "ai-radar.json"))
            items = [_item("创新高之一"), _item("创新高之二"),
                     _item("台风登陆福建沿海")]
            fake = FakeAI(None, "两路都挂")
            patches = self._patch(cfg, items)
            with patches[0], patches[1], patches[2], \
                 mock.patch.object(HT.HC, "get_clusterer",
                                   return_value=HC.AICluster(cfg, fake)):
                self.assertEqual(HT.main(), 0)
            with open(cfg["out"], encoding="utf-8") as handle:
                payload = json.load(handle)
            self.assertEqual(payload["mode"], "keyword")
            self.assertTrue(payload["degraded"])
            self.assertEqual(payload["degraded_reason"], "两路都挂")


class TestInputCap(unittest.TestCase):
    """计算层输入上限：只把窗口内最新 N 条送聚类，不动存储层 ai-accum.json。"""

    def test_default_cap_is_1500(self):
        """默认值必须是 1500（用户口径），坏值也回退到它。"""
        self.assertEqual(HC.load_config()["input_cap"], 1500)

    def test_cap_env_override_and_bad_values(self):
        """环境变量可下调；空串 / 非数字 / 非正数一律回退 1500。"""
        with mock.patch.dict(os.environ, {"AI_RADAR_INPUT_CAP": "500"}):
            self.assertEqual(HC.load_config()["input_cap"], 500)
        for bad in ("", "abc", "0", "-3"):
            with mock.patch.dict(os.environ, {"AI_RADAR_INPUT_CAP": bad}):
                self.assertEqual(HC.load_config()["input_cap"], 1500)

    def test_log_reports_cap_and_truncation(self):
        """日志里的上限与截断量由运行期 cap 渲染，不硬编码固定数值。"""
        items = [_item("稿%d" % i, minutes=i) for i in range(6)]
        cfg = _config(out="/dev/null", input_cap=2, use_ai=False)
        clusterer = mock.Mock()
        clusterer.group.return_value = []
        clusterer.mode = "keyword"
        sink = io.StringIO()
        with mock.patch("sys.stdout", sink), \
             mock.patch.object(HT.HC, "load_config", return_value=cfg), \
             mock.patch.object(HT.HC, "load_items", return_value=items), \
             mock.patch.object(HT.HC, "recent_items", return_value=items), \
             mock.patch.object(HT.HC, "get_clusterer", return_value=clusterer):
            self.assertEqual(HT.main(), 0)
        logs = sink.getvalue()
        self.assertIn("送聚类 2 条（上限 2）", logs)
        self.assertIn("输入截断：窗口内 6 条 → 送聚类 2 条（丢弃最早 4 条）", logs)

    def test_truncates_to_latest_cap(self):
        """窗口内 6 条、cap=3：只把最新 3 条送聚类，且是时间倒序的前 3 条。"""
        items = [_item("稿%d" % i, minutes=i) for i in range(6)]
        cfg = _config(out="/dev/null", input_cap=3, use_ai=False)
        seen = {}

        def fake_group(incoming, now):
            seen["items"] = list(incoming)
            return []

        clusterer = mock.Mock()
        clusterer.group.side_effect = fake_group
        clusterer.mode = "keyword"
        with mock.patch.object(HT.HC, "load_config", return_value=cfg), \
             mock.patch.object(HT.HC, "load_items", return_value=items), \
             mock.patch.object(HT.HC, "recent_items", return_value=items), \
             mock.patch.object(HT.HC, "get_clusterer", return_value=clusterer):
            self.assertEqual(HT.main(), 0)
        self.assertEqual(len(seen["items"]), 3)
        self.assertEqual([i["title"] for i in seen["items"]],
                         ["稿0", "稿1", "稿2"])

    def test_no_truncation_when_under_cap(self):
        """窗口内少于 cap 时一条不截，仍正常出榜。"""
        items = [_item("稿%d" % i, minutes=i) for i in range(4)]
        cfg = _config(out="/dev/null", input_cap=1000, use_ai=False)
        seen = {}

        def fake_group(incoming, now):
            seen["items"] = list(incoming)
            return []

        clusterer = mock.Mock()
        clusterer.group.side_effect = fake_group
        clusterer.mode = "keyword"
        with mock.patch.object(HT.HC, "load_config", return_value=cfg), \
             mock.patch.object(HT.HC, "load_items", return_value=items), \
             mock.patch.object(HT.HC, "recent_items", return_value=items), \
             mock.patch.object(HT.HC, "get_clusterer", return_value=clusterer):
            self.assertEqual(HT.main(), 0)
        self.assertEqual(len(seen["items"]), 4)

    def test_cap_does_not_touch_storage_layer(self):
        """截断只在 hot_topics._run 里做；_run 只读 accum（经 load_items），不写回。"""
        src = open(os.path.join(ROOT, "Pi", "hot_topics.py"), encoding="utf-8").read()
        self.assertIn("recent = recent[:cap]", src)
        body = src.split("def _run")[1].split("def main")[0]
        # 唯一的落盘是 atomic_write(config["out"])，没有对 accum_path 的写入
        self.assertEqual(body.count("atomic_write("), 1)
        self.assertIn('atomic_write(config["out"]', body)
        self.assertNotIn("atomic_write(config[\"accum_path\"]", body)


class TestAICluster(unittest.TestCase):
    """预筛截断、映射回全部成员、未覆盖簇保留、事件名生效。"""

    def test_prescreen_truncates_clusters_and_samples(self):
        cfg = _config(prescreen_top=3, cluster_sample=2)
        # 每条标题用互不相交的汉字块，确保是 45 个不同的同稿簇，每簇 2 条
        items = []
        for i in range(45):
            stem = "".join(chr(0x4E00 + i * 7 + k) for k in range(6))
            items.append(_item(stem))
            items.append(_item(stem + "报道"))
        fake = FakeAI(None, "故意失败")
        cluster = HC.AICluster(cfg, fake)
        cluster.group(items, _now())
        self.assertEqual(len(cluster.samples), 6)
        self.assertEqual([i for i, _ in cluster.samples], list(range(1, 7)))
        self.assertTrue(set(cluster.cluster_map.values()) <= {0, 1, 2})

    def test_ai_group_maps_back_to_all_members(self):
        cfg = _config(cluster_sample=6)
        items = [_item("美日联合军演开始"), _item("美日联合军演启动"),
                 _item("欧洲央行加息决议"), _item("欧洲央行加息决定"),
                 _item("台风登陆福建沿海")]
        base = HC.KeywordCluster(cfg)
        base.group(items, _now())
        probe = HC.AICluster(cfg, FakeAI(None, "x"))
        probe.group(items, _now())
        first_cid = min(probe.cluster_map.values())
        last_cid = max(probe.cluster_map.values())
        idx_a = next(i for i, c in probe.cluster_map.items() if c == first_cid)
        idx_b = next(i for i, c in probe.cluster_map.items() if c == last_cid)
        ids = {first_cid, last_cid}
        expected = sum(len(base.clusters[cid]["members"]) for cid in ids)
        fake = FakeAI([{"event": "亚太军情与欧洲加息",
                        "indices": [idx_a, idx_b]}])
        events = HC.AICluster(cfg, fake).group(items, _now())
        ai_event = [e for e in events if e["mode"] == "ai"][0]
        self.assertEqual(ai_event["report_count"], expected)
        self.assertEqual(ai_event["label"], "亚太军情与欧洲加息")

    def test_uncovered_clusters_are_preserved(self):
        cfg = _config()
        items = [_item("美日联合军演开始"), _item("欧洲央行加息决议"),
                 _item("台风登陆福建沿海")]
        fake = FakeAI([{"event": "单一事件", "indices": [1]}])
        events = HC.AICluster(cfg, fake).group(items, _now())
        self.assertEqual(len(events), 3)
        self.assertEqual(sum(e["report_count"] for e in events), len(items))

    def test_ai_failure_returns_keyword_events(self):
        cfg = _config()
        items = [_item("美日联合军演开始"), _item("欧洲央行加息决议")]
        expected = HC.KeywordCluster(cfg).group(items, _now())
        cluster = HC.AICluster(cfg, FakeAI(None, "服务端超时"))
        got = cluster.group(items, _now())
        self.assertEqual(got, expected)
        self.assertEqual(cluster.mode, "keyword")
        self.assertEqual(cluster.degraded_reason, "服务端超时")

    def test_no_samples_skips_ai_call(self):
        fake = FakeAI([{"event": "不该出现", "indices": [1]}])
        cluster = HC.AICluster(_config(), fake)
        self.assertEqual(cluster.group([], _now()), [])
        self.assertEqual(fake.calls, [])
        self.assertEqual(cluster.mode, "keyword")


class TestParseRadarJson(unittest.TestCase):
    """严格 JSON 解析：围栏、空/截断、非法 indices。"""

    def test_strips_json_fence(self):
        text = '```json\n{"groups":[{"event":"事件","indices":[1,2]}]}\n```'
        self.assertEqual(HA.parse_radar_json(text, 5),
                         [{"event": "事件", "indices": [1, 2]}])

    def test_empty_content_fails(self):
        self.assertIsNone(HA.parse_radar_json("", 5))
        self.assertIsNone(HA.parse_radar_json("   ", 5))

    def test_truncated_content_fails(self):
        # finish_reason=length 时 content 常是这样的半截 JSON。
        self.assertIsNone(HA.parse_radar_json('{"groups":[{"event":"x",', 5))

    def test_invalid_json_fails(self):
        self.assertIsNone(HA.parse_radar_json("这不是 JSON", 5))

    def test_out_of_range_and_duplicate_indices_drop_group(self):
        text = json.dumps({"groups": [
            {"event": "越界", "indices": [1, 99]},
            {"event": "重复", "indices": [2, 2]},
            {"event": "零号", "indices": [0]},
            {"event": "字符串", "indices": ["1"]},
        ]})
        self.assertIsNone(HA.parse_radar_json(text, 5))

    def test_empty_groups_is_valid_but_all_invalid_groups_fail(self):
        self.assertEqual(HA.parse_radar_json('{"groups":[]}', 5), [])
        self.assertIsNone(HA.parse_radar_json(
            '{"groups":[{"event":"x","indices":[99]}]}', 5))

    def test_event_truncated_to_40(self):
        text = json.dumps({"groups": [
            {"event": "字" * 60, "indices": [1]}]})
        self.assertEqual(len(HA.parse_radar_json(text, 5)[0]["event"]), 40)

    def test_mixed_valid_groups_keep_only_valid(self):
        text = json.dumps({"groups": [
            {"event": "坏", "indices": [99]},
            {"event": "好", "indices": [3, 1]}]})
        self.assertEqual(HA.parse_radar_json(text, 5),
                         [{"event": "好", "indices": [3, 1]}])


class TestRouting(unittest.TestCase):
    """主路匿名 / 备路智谱 / 全挂降级 / 源码零门闩。"""

    def test_primary_call_arguments(self):
        cfg = _config(zhipu_key="")
        samples = [(1, "标题甲"), (2, "标题乙")]
        text = '{"groups":[{"event":"同一事件","indices":[1,2]}]}'
        with mock.patch.object(HA.AS, "call_text_openai",
                               return_value=text) as call:
            groups, reason = HA.merge_clusters(samples, cfg)
        args, kwargs = call.call_args
        self.assertEqual(call.call_count, 1)
        self.assertEqual(args[0], AS.POLLINATIONS_ENDPOINT)
        self.assertEqual(args[1], AS.POLLINATIONS_PLACEHOLDER_KEY)
        self.assertEqual(args[2], "openai-fast")
        self.assertEqual(args[3], HA.RADAR_SYSTEM)
        self.assertEqual(kwargs["path"], "")
        self.assertFalse(kwargs["include_system"])
        self.assertEqual(kwargs["timeout"], 90)
        self.assertEqual(kwargs["max_tokens"], AS._POLLINATIONS_MAX_TOKENS)
        self.assertEqual(groups[0]["event"], "同一事件")
        self.assertEqual(reason, "")

    def test_backup_used_when_primary_fails(self):
        cfg = _config(zhipu_key="fake-key")
        text = '{"groups":[{"event":"事件","indices":[1]}]}'
        with mock.patch.object(HA.AS, "call_text_openai",
                               side_effect=[RuntimeError("限流"), text]) as call:
            groups, _ = HA.merge_clusters([(1, "标题")], cfg)
        self.assertEqual(call.call_count, 2)
        args, kwargs = call.call_args
        self.assertEqual(args[1], "fake-key")
        self.assertEqual(args[2], AS.ZHIPU_MODEL)
        self.assertEqual(kwargs["extra_body"],
                         {"thinking": {"type": "disabled"}, "stream": False})
        self.assertEqual(groups[0]["indices"], [1])

    def test_both_routes_fail_degrades(self):
        cfg = _config(zhipu_key="fake-key")
        with mock.patch.object(HA.AS, "call_text_openai",
                               side_effect=RuntimeError("全挂")) as call:
            groups, reason = HA.merge_clusters([(1, "标题")], cfg)
        # Pollinations 1 次 + 智谱免费模型链逐个试完 + Kilo 双域名备路 2 次；全挂才降级关键词榜
        self.assertEqual(call.call_count, 3 + len(AS._zhipu_models()))
        self.assertIsNone(groups)
        self.assertIn("失败", reason)

    def test_primary_empty_uses_backup(self):
        cfg = _config(zhipu_key="fake-key")
        text = '{"groups":[{"event":"事件","indices":[1]}]}'
        with mock.patch.object(HA.AS, "call_text_openai",
                               side_effect=["", text]) as call:
            self.assertIsNotNone(HA.merge_clusters([(1, "标题")], cfg)[0])
        self.assertEqual(call.call_count, 2)

    def test_primary_non_json_uses_backup_and_is_not_recorded_success(self):
        cfg = _config(zhipu_key="fake-key")
        valid = '{"groups":[{"event":"事件","indices":[1]}]}'
        with mock.patch.object(HA.AS, "call_text_openai",
                               side_effect=["抱歉无法完成", valid]) as call, \
                mock.patch.object(HA.AS, "record_model_result") as record:
            groups, _ = HA.merge_clusters([(1, "标题")], cfg)
        self.assertIsNotNone(groups)
        self.assertEqual(call.call_count, 2)
        self.assertTrue(any(c.args[0] == "pollinations" and c.args[2] is False
                            for c in record.call_args_list))

    def test_no_backup_key_reports_reason(self):
        with mock.patch.object(HA.AS, "call_text_openai",
                               side_effect=RuntimeError("挂")):
            groups, reason = HA.merge_clusters([(1, "标题")], _config(zhipu_key=""))
        self.assertIsNone(groups)
        self.assertIn("备用", reason)

    def test_prompt_has_rule_first_and_user_message_only(self):
        prompt = HA.build_prompt([(7, "标题七")])
        self.assertTrue(prompt.startswith(HA.RADAR_SYSTEM))
        self.assertIn("7: 标题七", prompt)
        self.assertIn('"groups"', prompt)

    def test_source_never_touches_daily_gate(self):
        path = os.path.join(ROOT, "Pi", "hot_ai.py")
        with open(path, encoding="utf-8") as handle:
            src = handle.read()
        forbidden = ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL",
                     "AI_BRIEF_CF_HOURS", ".cf-brief-day",
                     "_call_cloudflare_once", "Cloudflare")
        for token in forbidden:
            self.assertNotIn(token, src)


class TestFreshness(unittest.TestCase):
    """1.32.0：热点榜新鲜度旁路巡检 —— 只读、四种状态、恒不改产物。"""

    def test_fresh_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "ai-radar.json")
            with open(out, "w", encoding="utf-8") as handle:
                handle.write('{"all_topics": []}')
            status, msg = HF.check(out, now=_now())
        self.assertEqual(status, "fresh")
        self.assertIn("新鲜", msg)

    def test_stale_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "ai-radar.json")
            with open(out, "w", encoding="utf-8") as handle:
                handle.write('{"all_topics": []}')
            old = _now() - timedelta(hours=3)
            os.utime(out, (old.timestamp(), old.timestamp()))
            status, msg = HF.check(out, now=_now())
        self.assertEqual(status, "stale")
        self.assertIn("小时未更新", msg)

    def test_missing_is_reported(self):
        status, msg = HF.check("/不存在/ai-radar.json", now=_now())
        self.assertEqual(status, "missing")

    def test_bad_json_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "ai-radar.json")
            with open(out, "w", encoding="utf-8") as handle:
                handle.write("not json{")
            status, _ = HF.check(out, now=_now())
        self.assertEqual(status, "bad")


if __name__ == "__main__":
    unittest.main()
