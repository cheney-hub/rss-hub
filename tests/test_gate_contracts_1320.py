#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1.32.0 新增的三条跨文件契约的反例测试（从 test_gate.py 拆出）。

拆分原因：test_gate.py 加到 security.txt 到期、冷启动 Wants、AI 页错峰三组后
超过 1000 行硬上限（review_check MAX_FILE_LINES）。契约实现仍在 gate_contracts.py，
这里只放反例用例，沿用 test_gate.py 的约定：临时仓库、只断严重级 + 是否命中。

跑法：
    python -m unittest tests.test_gate_contracts_1320 -v
"""
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import review_check as RC      # noqa: E402
import gate_contracts as GC    # noqa: E402


class Sandbox(unittest.TestCase):
    """把 RC.ROOT 指到临时目录，造最小仓库给检查函数看。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gate1320-")
        self._root = RC.ROOT
        RC.ROOT = self.tmp

    def tearDown(self):
        RC.ROOT = self._root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel, text):
        p = os.path.join(self.tmp, *rel.split("/"))
        d = os.path.dirname(p)
        if d and not os.path.isdir(d):
            os.makedirs(d)
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        return p


class TestSiteWantsVolatilePages(Sandbox):
    """1.32.0：tmpfs 产物 + 不补跑的 AI 页必须挂 moreaix-site Wants。"""

    UNITS = ("ai-digest.service", "ai-brief.service", "hot-topics.service")

    def _setup(self, wants=None, shm=True, persistent=False):
        if wants is None:
            wants = ["network-online.target", "rss-build.service"] + list(self.UNITS)
        self.write("Pi/services/moreaix-site.service",
                   "[Unit]\nWants=%s\n" % " ".join(wants))
        for name in self.UNITS:
            shm_line = "Environment=OUT=/dev/shm/rss-hub/x.json\n" if shm else \
                       "Environment=OUT=/var/lib/x.json\n"
            self.write("Pi/services/" + name, "[Service]\n" + shm_line)
            self.write("Pi/services/" + name.replace(".service", ".timer"),
                       "[Timer]\nPersistent=%s\n" % ("true" if persistent else "false"))

    def _run(self):
        rep = RC.Report()
        GC.check_site_wants_volatile_pages(rep)
        return rep

    def test_all_wants_passes(self):
        self._setup()
        self.assertEqual(self._run().rows, [])

    def test_missing_hot_topics_is_required(self):
        self._setup(wants=["network-online.target", "rss-build.service",
                           "ai-digest.service", "ai-brief.service"])
        rep = self._run()
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])
        self.assertIn("hot-topics.service", rep.rows[0][3])

    def test_persistent_page_is_exempt(self):
        """Persistent=true 会自行补跑，不需要 Wants —— 谓词不是恒红。"""
        self._setup(wants=["network-online.target"], persistent=True)
        self.assertEqual(self._run().rows, [])

    def test_durable_output_is_exempt(self):
        """产物迁出 /dev/shm 后契约不适用 —— 同样防恒红。"""
        self._setup(wants=["network-online.target"], shm=False)
        self.assertEqual(self._run().rows, [])

    def test_missing_wants_line_is_required(self):
        self.write("Pi/services/moreaix-site.service", "[Unit]\nDescription=x\n")
        self.assertEqual([r[0] for r in self._run().rows], [RC.REQUIRED])


class TestAiDigestTimerSync(Sandbox):
    """1.32.0：AI 重点页 07–21 每小时、错峰 :03、AccuracySec≤1min、不补跑。"""

    GOOD = ("[Timer]\nOnCalendar=*-*-* 07..21:03:00\n"
            "AccuracySec=1min\nPersistent=false\n")

    def _run(self, text=None):
        self.write("Pi/services/ai-digest.timer", text if text is not None else self.GOOD)
        rep = RC.Report()
        GC.check_ai_digest_timer(rep)
        return rep

    def test_offset_03_passes(self):
        self.assertEqual(self._run().rows, [])

    def test_back_to_00_is_required(self):
        rep = self._run("[Timer]\nOnCalendar=*-*-* 07..21:00:00\n"
                        "AccuracySec=1min\nPersistent=false\n")
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])

    def test_collide_with_hot_topics_is_required(self):
        rep = self._run("[Timer]\nOnCalendar=*-*-* 07..21:02:00\n"
                        "AccuracySec=1min\nPersistent=false\n")
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])

    def test_loose_accuracy_is_required(self):
        rep = self._run("[Timer]\nOnCalendar=*-*-* 07..21:03:00\n"
                        "AccuracySec=10min\nPersistent=false\n")
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])

    def test_persistent_true_is_required(self):
        rep = self._run("[Timer]\nOnCalendar=*-*-* 07..21:03:00\n"
                        "AccuracySec=1min\nPersistent=true\n")
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])

    def test_missing_timer_is_required(self):
        rep = RC.Report()
        GC.check_ai_digest_timer(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])


class TestSecurityTxtExpiry(Sandbox):
    """1.32.0：security.txt 到期提醒，距到期 <90 天报必改。"""

    def _serve(self, date):
        self.write("Pi/serve.py",
                   'SECURITY_TXT = (\n    "Contact: mailto:x@y.z\\n"\n'
                   '    "Expires: %sT00:00:00.000Z\\n"\n)\n' % date)

    def test_far_expiry_passes(self):
        """到期日在一年后 → 不报。用相对今天算，避免测试随年份漂移。"""
        from datetime import datetime, timedelta, timezone
        far = (datetime.now(timezone.utc) + timedelta(days=200)).strftime("%Y-%m-%d")
        self._serve(far)
        rep = RC.Report()
        GC.check_security_txt_expiry(rep)
        self.assertEqual(rep.rows, [])

    def test_near_expiry_is_required(self):
        """只剩 30 天 → 必改，提醒续期。"""
        from datetime import datetime, timedelta, timezone
        soon = (datetime.now(timezone.utc) + timedelta(days=30)).strftime("%Y-%m-%d")
        self._serve(soon)
        rep = RC.Report()
        GC.check_security_txt_expiry(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])
        self.assertIn("续期", rep.rows[0][3])

    def test_expired_is_required(self):
        """已过期 → 必改。"""
        from datetime import datetime, timedelta, timezone
        past = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
        self._serve(past)
        rep = RC.Report()
        GC.check_security_txt_expiry(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])

    def test_missing_expiry_is_required(self):
        """Expires 写法变了 / 缺失 → 必改，不许静默通过。"""
        self.write("Pi/serve.py", 'SECURITY_TXT = (\n    "Contact: mailto:x@y.z\\n"\n)\n')
        rep = RC.Report()
        GC.check_security_txt_expiry(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])

    def test_missing_serve_py_is_required(self):
        rep = RC.Report()
        GC.check_security_txt_expiry(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])


if __name__ == "__main__":
    unittest.main()
