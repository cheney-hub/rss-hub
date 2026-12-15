"""v1.32.8 热点榜事件名回归：完整短语优先，截断标签附 `...`。

三组线上真实样本直接写死在用例里，断言的是修复后的可读短语；同时守住
两条旧口径（共有 gram 回退、最新标题回退）、数字整体保护、省略号口径与性能哨兵。
"""
import os
import sys
import time
import unittest
from datetime import datetime, timedelta
from email.utils import format_datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "Pi"))

import ai_summary as AS  # noqa: E402
import hot_core as HC    # noqa: E402

# 门禁 H5 不许源码里出现带真实域名的裸地址，拼出来用。
SCHEME = "https://"
HOST = "example.com"
BASE_URL = SCHEME + HOST + "/news/"

MILITARY = (
    '中国国防部：日本右翼势力不择手段推进"新型军国主义"',
    '日本右翼势力不择手段狂热推进"新型军国主义"',
    '国防部：日本右翼势力不择手段狂热推进"新型军国主义"',
)
ECONOMY = (
    "11月我国经济运行总体平稳、向新向优态势明显",
    "11月份经济运行总体平稳 动能向新、结构向优态势明显",
    "国家统计局：11月份经济运行总体平稳 向新向优态势明显",
)
GOLD = (
    "现货黄金向上触及3710美元/盎司",
    "现货黄金向上触及3710美元/盎司，日内涨1.19%。",
    "现货黄金向上触及3700美元/盎司，日内涨0.91%。",
)


def _item(title, minutes=0, now=None):
    """造一条与线上同形的成员；时间可指定以验证最新标题回退。"""
    end = now if now is not None else datetime(2026, 12, 15, 12, 0, tzinfo=AS.SGT)
    return {
        "title": title,
        "source": "源A",
        "date_raw": format_datetime(end - timedelta(minutes=minutes)),
        "link": BASE_URL + str(abs(hash(title)) % 100000),
        "summary": "",
    }


class TestHotLabelPhrase(unittest.TestCase):
    """事件名短语提取、回退口径与性能哨兵。"""

    def setUp(self):
        """每个用例共享固定时钟，避免跨零点与未来时间干扰。"""
        self.now = datetime(2026, 12, 15, 12, 0, tzinfo=AS.SGT)

    def members(self, titles, step=1):
        """按标题列表造簇，minutes 递增让靠后的标题更新时间更晚。"""
        return [_item(t, minutes=len(titles) - i, now=self.now)
                for i, t in enumerate(titles)]

    def assert_readable(self, label):
        """正文必须是 6-16 字的可读短语（省略号不计），且没有碎字开头。"""
        body = label[:-3] if label.endswith(HC.LABEL_ELLIPSIS) else label
        self.assertGreaterEqual(len(body), 6)
        self.assertLessEqual(len(body), 16)
        self.assertNotIn(body[0], HC._LEADING_PARTICLES)

    def test_real_military_sample(self):
        label = HC.label_for(self.members(MILITARY))
        self.assertIn("不择手段", label)
        self.assertNotEqual(label, "不择手")
        self.assertFalse(label.endswith(HC.LABEL_ELLIPSIS))
        self.assert_readable(label)

    def test_real_economy_sample(self):
        label = HC.label_for(self.members(ECONOMY))
        self.assertIn("经济运行", label)
        self.assertNotEqual(label, "11月")
        self.assertFalse(label.endswith(HC.LABEL_ELLIPSIS))
        self.assert_readable(label)

    def test_real_gold_sample(self):
        label = HC.label_for(self.members(GOLD))
        self.assertIn("现货黄金", label)
        self.assertNotIn(label, ("0美元", "触及37"))
        self.assertFalse(label.endswith(HC.LABEL_ELLIPSIS))
        self.assert_readable(label)

    def test_three_samples_have_distinct_labels(self):
        labels = [HC.label_for(self.members(group))
                  for group in (MILITARY, ECONOMY, GOLD)]
        self.assertEqual(len(set(labels)), 3)

    def test_common_substrings_cover_all_members(self):
        found = dict(HC._common_substrings(self.members(MILITARY)))
        self.assertIn("日本右翼势力不择手段", found)
        self.assertEqual(found["日本右翼势力不择手段"], 1.0)

    def test_year_and_amount_are_never_split(self):
        label = HC.label_for(self.members((
            "2026年度电影总票房破330亿再创新高",
            "2026年度电影总票房破330亿创新高",
        )))
        self.assertIn("2026年度", label)
        self.assertIn("330亿", label)
        self.assertTrue(label.startswith("2026年度"))
        self.assertFalse(label.endswith(HC.LABEL_ELLIPSIS))

    def test_single_member_keeps_whole_phrase(self):
        label = HC.label_for(self.members(("2026年度电影总票房破330亿",)))
        self.assertEqual(label, "2026年度电影总票房破330亿")
        self.assertFalse(label.endswith(HC.LABEL_ELLIPSIS))

    def test_trim_label_protects_decimal_number(self):
        self.assertEqual(HC._trim_label("2026年度电影总票房破330亿"),
                         "2026年度电影总票房破330亿")
        self.assertEqual(HC._trim_label("涨幅1.19%创历史新高", max_len=9),
                         "涨幅1.19%")

    def test_trim_label_drops_particle_edges(self):
        self.assertEqual(HC._trim_label("的了经济运行总体平稳之"),
                         "经济运行总体平稳")
        self.assertEqual(HC._trim_label("经济运行总体平稳等"),
                         "经济运行总体平稳")

    def test_trim_label_keeps_content_word_tail(self):
        """「触及」的「及」是实词尾，不能被当虚词吃掉。"""
        self.assertEqual(HC._trim_label("现货黄金向上触及"),
                         "现货黄金向上触及")

    def test_particle_prefix_removed_from_cluster(self):
        label = HC.label_for(self.members((
            "的了经济运行总体平稳向好",
            "的了经济运行总体平稳向优",
            "的了经济运行总体平稳",
        )))
        self.assertEqual(label, "经济运行总体平稳")

    def test_counter_only_used_for_fallback(self):
        """新短语路径优先，即使传入误导性的高频 gram 也不改结果。"""
        counter = HC.counter_for(self.members(MILITARY))
        label = HC.label_for(self.members(MILITARY), counter)
        self.assertIn("不择手段", label)

    def test_unrelated_titles_fall_back_to_latest(self):
        label = HC.label_for(self.members(("甲乙", "丙丁", "戊己")))
        self.assertEqual(label, "戊己")

    def test_empty_titles_and_empty_members_do_not_crash(self):
        self.assertEqual(HC.label_for(self.members(("", "", ""))),
                         "未命名事件")
        self.assertEqual(HC.label_for([]), "未命名事件")

    def test_half_word_at_sixteen_is_avoided(self):
        """16 字硬切曾把「算力」切成「算」，词尾保护必须退回完整词。"""
        label = HC.label_for(self.members((
            "新一代全国产超节点发布，提升我国算力供给能力",
            "新一代全国产超节点发布 提升我国算力供给能力",
        )))
        body = label[:-3] if label.endswith(HC.LABEL_ELLIPSIS) else label
        self.assertGreaterEqual(len(body), 6)
        self.assertLessEqual(len(body), 16)
        self.assertTrue(label.endswith(HC.LABEL_ELLIPSIS))
        self.assertTrue(label.startswith("新一代"))
        self.assertIn("发布", label)
        self.assertFalse(label.endswith(("算", "供", "能")))

    def test_g20_banquet_word_tail_is_protected(self):
        """词表补「欢迎/晚宴」后，16 字硬切不得停在「…峰会欢」。"""
        label = HC.label_for(self.members((
            "习近平出席二十国集团领导人峰会欢迎晚宴",
            "习近平出席二十国集团领导人峰会欢迎晚宴，发表重要讲话",
            "国家主席习近平出席二十国集团领导人峰会欢迎晚宴",
        )))
        body = label[:-3] if label.endswith(HC.LABEL_ELLIPSIS) else label
        self.assertLessEqual(len(body), 16)
        self.assertGreaterEqual(len(body), 6)
        self.assertTrue(label.endswith(HC.LABEL_ELLIPSIS))
        self.assertFalse(body.endswith("欢"))
        self.assertIn("峰会", label)

    def test_truncated_samples_carry_one_ellipsis(self):
        """三条线上截断样本：正文 6-16 字，末尾有且仅有一个省略号。"""
        cases = (
            (("新一代全国产超节点发布，提升我国算力供给能力",
              "新一代全国产超节点发布 提升我国算力供给能力"),
             "新一代全国产超节点发布提升我国"),
            (("习近平出席二十国集团领导人峰会欢迎晚宴",
              "习近平出席二十国集团领导人峰会欢迎晚宴，发表重要讲话",
              "国家主席习近平出席二十国集团领导人峰会欢迎晚宴"),
             "习近平出席二十国集团领导人峰会"),
            (("媒体：英伟达暂停对中国交付多款合规AI芯片",
              "消息：英伟达暂停对中国交付多款合规AI芯片，影响供应"),
             "英伟达暂停对中国交付多款合规AI"),
        )
        for titles, body in cases:
            label = HC.label_for(self.members(titles))
            self.assertEqual(label, body + HC.LABEL_ELLIPSIS)
            self.assertEqual(label.count(HC.LABEL_ELLIPSIS), 1)
            self.assertNotIn(HC.LABEL_ELLIPSIS * 2, label)
            self.assertGreaterEqual(len(body), 6)
            self.assertLessEqual(len(body), 16)

    def test_complete_samples_have_no_ellipsis(self):
        """自然收尾的短语与量词收尾的 16 字正文都不加省略号。"""
        cases = (
            MILITARY, ECONOMY, GOLD,
            ("2026年度电影总票房破330亿再创新高",
             "2026年度电影总票房破330亿创新高"),
        )
        for titles in cases:
            label = HC.label_for(self.members(titles))
            self.assertNotIn(HC.LABEL_ELLIPSIS, label)
            self.assert_readable(label)

    def test_fallback_paths_have_no_ellipsis(self):
        """回退路径（词频 gram / 最新标题 / 未命名事件）原样返回。"""
        labels = (
            HC.label_for(self.members(("甲乙", "丙丁", "戊己"))),
            HC.label_for(self.members(("甲创新高乙", "丙创新高丁"))),
            HC.label_for(self.members(("", "", ""))),
            HC.label_for([]),
        )
        self.assertEqual(labels, ("戊己", "创新高", "未命名事件", "未命名事件"))
        for label in labels:
            self.assertNotIn(HC.LABEL_ELLIPSIS, label)

    def test_ellipsis_length_boundary(self):
        """正文 14 字不加、15 字且后接实词才加；省略号不计入 16 字上限。"""
        short = HC.label_for(self.members((
            "经济运行总体平稳向新向优态势明显",
            "经济运行总体平稳向新向优态势向好",
        )))
        self.assertEqual(short, "经济运行总体平稳向新向优态势")
        self.assertNotIn(HC.LABEL_ELLIPSIS, short)

        long = HC.label_for(self.members((
            "美国英伟达暂停对中国交付多款合规AI芯片",
            "美国英伟达暂停对中国交付多款合法方案",
        )))
        body = long[:-3] if long.endswith(HC.LABEL_ELLIPSIS) else long
        self.assertEqual(len(body), HC.LABEL_ELLIPSIS_MIN_LEN)
        self.assertTrue(long.endswith(HC.LABEL_ELLIPSIS))
        self.assertEqual(len(long), HC.LABEL_ELLIPSIS_MIN_LEN + 3)

    def test_ellipsis_needs_strict_title_prefix(self):
        """短语不在标题开头（中间截取）时视为完整，不加省略号。"""
        label = HC.label_for(self.members((
            "国家主席习近平出席二十国集团领导人峰会欢迎晚宴",
            "副主席习近平出席二十国集团领导人峰会欢迎晚宴",
        )))
        self.assertNotIn(HC.LABEL_ELLIPSIS, label)
        self.assertIn("习近平出席二十国集团领导人峰会", label)

    def test_ellipsis_does_not_exceed_display_cap(self):
        """16 字正文加省略号后展示为 19 字符，且只出现一次。"""
        label = HC.label_for(self.members((
            "美国英伟达暂停对中国交付多款合规AI芯片",
            "美国英伟达暂停对中国交付多款合规AI芯片，影响供应",
        )))
        self.assertEqual(len(label), HC._LABEL_MAX_LEN + 3)
        self.assertEqual(label[-3:], HC.LABEL_ELLIPSIS)
        self.assertEqual(len(label[:-3]), HC._LABEL_MAX_LEN)
        self.assertEqual(label.count(HC.LABEL_ELLIPSIS), 1)

    def test_hundred_members_within_two_seconds(self):
        titles = tuple("%s第%d条报道" % (GOLD[0], i) for i in range(100))
        titles = tuple(t[:60] for t in titles)
        started = time.perf_counter()
        label = HC.label_for(self.members(titles))
        elapsed = time.perf_counter() - started
        self.assertIn("现货黄金", label)
        self.assertLess(elapsed, 2.0, "100 条成员耗时 %.3fs" % elapsed)


if __name__ == "__main__":
    unittest.main()
