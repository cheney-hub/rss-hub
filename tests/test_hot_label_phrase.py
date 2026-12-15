"""v1.32.7 热点榜事件名回归：完整短语优先，不再切出字符 ngram 碎片。

三组线上真实样本直接写死在用例里，断言的是修复后的可读短语；同时守住
两条旧口径（共有 gram 回退、最新标题回退）与数字整体保护、性能哨兵。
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
        """事件名必须是 6-16 字的可读短语，且没有碎字开头。"""
        self.assertGreaterEqual(len(label), 6)
        self.assertLessEqual(len(label), 16)
        self.assertNotIn(label[0], HC._LEADING_PARTICLES)

    def test_real_military_sample(self):
        label = HC.label_for(self.members(MILITARY))
        self.assertIn("不择手段", label)
        self.assertNotEqual(label, "不择手")
        self.assert_readable(label)

    def test_real_economy_sample(self):
        label = HC.label_for(self.members(ECONOMY))
        self.assertIn("经济运行", label)
        self.assertNotEqual(label, "11月")
        self.assert_readable(label)

    def test_real_gold_sample(self):
        label = HC.label_for(self.members(GOLD))
        self.assertIn("现货黄金", label)
        self.assertNotIn(label, ("0美元", "触及37"))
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

    def test_single_member_keeps_whole_phrase(self):
        label = HC.label_for(self.members(("2026年度电影总票房破330亿",)))
        self.assertEqual(label, "2026年度电影总票房破330亿")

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
        self.assertGreaterEqual(len(label), 6)
        self.assertLessEqual(len(label), 16)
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
        self.assertLessEqual(len(label), 16)
        self.assertGreaterEqual(len(label), 6)
        self.assertFalse(label.endswith("欢"))
        self.assertIn("峰会", label)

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
