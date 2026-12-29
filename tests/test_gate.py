#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""门禁自己的测试：锁住「每条检查在该红的时候真的会红」。

为什么单独一个文件：`tools/` 下的脚本过去没有任何用例，于是 review_check 出了
七类「静默通过」——生成物被删了说全部通过、生成器崩了降级成提示、版本号子串
v1.7.20 能顶替 v1.7.2……门禁是质量门禁的门禁，它自己不能靠肉眼验证。

写法约定：
  * 全部在临时目录里造最小仓库，绝不读写真实仓库（`RC.ROOT` 指向 tmp）；
  * 不联网、不跑真生成器、不依赖当前版本号/用例数这些会漂移的数字；
  * 每条用例只断言「严重级 + 是否命中」，不断言整段文案（文案会改）；
  * 跨文件契约那十项（版本 / workflow / timer 节拍 / 用例数 / 快照目录 / AI 简报节拍 /
    热点榜节拍 / security.txt 到期 / 冷启动 Wants / AI 重点页错峰）住在
    tools/gate_contracts.py，用 `GC` 引用；`RC` 是门禁本体。

跑法：
    python -m unittest tests.test_gate -v
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import review_check as RC      # noqa: E402  ← 被测：门禁本体
import gate_contracts as GC    # noqa: E402  ← 被测：跨文件契约检查（现七项）
import check_secrets as CS     # noqa: E402  ← 被测：凭据规则
import gen_minute_workflow as GW   # noqa: E402  ← 被测：工作流生成器
import golden_snapshot as GS   # noqa: E402  ← 被测：行为基线
import sim_rotate as SR        # noqa: E402  ← 被测：轮播仿真

# 夹具里的地址拼出来而不是写字面量：本文件也要过 H5（硬编码外链），
# 整串写在源码里会被自己的规则命中。
SCHEME = "https://"
HOST = "example.com"


class Sandbox(unittest.TestCase):
    """基类：把 RC.ROOT 指到临时目录，造一个「最小仓库」给检查函数看。

    检查函数都从 RC.ROOT 出发找文件，所以改这一个全局就够了——不需要 mock 文件系统。
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gate-")
        self._root = RC.ROOT
        self._generated = dict(RC.GENERATED)
        RC.ROOT = self.tmp

    def tearDown(self):
        RC.ROOT = self._root
        RC.GENERATED.clear()
        RC.GENERATED.update(self._generated)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel, text):
        """在临时仓库里写一个文件，自动建父目录。"""
        p = os.path.join(self.tmp, *rel.split("/"))
        d = os.path.dirname(p)
        if d and not os.path.isdir(d):
            os.makedirs(d)
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        return p


class TestGeneratedCheck(Sandbox):
    """H2：生成物与脚本的一致性检查，三种失败都必须红。"""

    GEN = "open(%r, 'w', encoding='utf-8').write('内容\\n')\n"

    def _setup(self, gen_body, target_text=None):
        self.write("tools/fake_gen.py", gen_body)
        RC.GENERATED.clear()
        RC.GENERATED["out.txt"] = "tools/fake_gen.py"
        if target_text is not None:
            self.write("out.txt", target_text)

    def test_missing_target_is_required(self):
        """生成物被删掉必须报必改 —— 以前这里静默 continue，删了反而全绿。"""
        self._setup(self.GEN % "out.txt")
        rep = RC.Report()
        RC.check_generated(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])
        self.assertIn("缺失", rep.rows[0][3])

    def test_matching_output_passes(self):
        """脚本产出与仓库里一致 → 不报。这条防「检查永远红」的假阳性。"""
        self._setup(self.GEN % "out.txt", "内容\n")
        rep = RC.Report()
        RC.check_generated(rep)
        self.assertEqual(rep.rows, [])

    def test_hand_edit_is_required(self):
        """手改生成物（内容不一致）必须报必改。"""
        self._setup(self.GEN % "out.txt", "被手改过\n")
        rep = RC.Report()
        RC.check_generated(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])
        self.assertIn("不一致", rep.rows[0][3])

    def test_missing_generator_is_required(self):
        """连生成脚本都没了，也要红 —— 否则「删脚本 + 删产物」就双免检。"""
        RC.GENERATED.clear()
        RC.GENERATED["out.txt"] = "tools/fake_gen.py"
        self.write("out.txt", "内容\n")
        rep = RC.Report()
        RC.check_generated(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])

    def test_generator_nonzero_exit_is_required(self):
        """生成器非零退出：报必改，并把 stderr 尾行带进来（否则只看到「不一致」）。"""
        self.write("tools/fake_gen.py",
                   "import sys\n"
                   "open('out.txt', 'w', encoding='utf-8').write('内容\\n')\n"
                   "sys.stderr.write('boom: 上游字段变了\\n')\n"
                   "sys.exit(3)\n")
        RC.GENERATED.clear()
        RC.GENERATED["out.txt"] = "tools/fake_gen.py"
        self.write("out.txt", "内容\n")          # 内容其实一致，但脚本失败也要红
        rep = RC.Report()
        RC.check_generated(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])
        self.assertIn("exit 3", rep.rows[0][3])

    def test_generator_exception_is_required(self):
        """超时 / OSError 这类环境异常不能降级成提示 —— 以前降成 Info 等于这条规则消失。"""
        self._setup("pass\n", "内容\n")
        real = RC.subprocess.run

        def boom(*a, **kw):
            raise subprocess.TimeoutExpired("cmd", 120)

        RC.subprocess.run = boom
        try:
            rep = RC.Report()
            RC.check_generated(rep)
        finally:
            RC.subprocess.run = real
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])
        self.assertIn("TimeoutExpired", rep.rows[0][3])


class TestVersionSync(Sandbox):
    """H9：版本号必须是「出现且精确匹配」。"""

    DOCS = ("README.md", "OPERATIONS.md", "docs/index.html", "docs/screen.html",
            "docs/reader.html", "docs/hot-topics.html")

    def _setup(self, page_text="rss-hub v1.7.2"):
        self.write("version.py", '#!/usr/bin/env python3\n__version__ = "1.7.2"\n')
        for d in self.DOCS:
            self.write(d, page_text if d.startswith("docs/") else "当前版本 **v1.7.2**")
        # 发版四件套另两件：存在才查，这里造一致的两份，让旧用例保持通过
        self.write("CHANGELOG.md", "## [1.7.2] - 2026-01-01\n\n变更内容\n")
        self.write("docs/feed.xml",
                   "<rss><channel><generator>rss-hub 1.7.2</generator></channel></rss>")

    def test_exact_version_passes(self):
        self._setup()
        rep = RC.Report()
        GC.check_version_sync(rep)
        self.assertEqual(rep.rows, [])

    def test_longer_version_does_not_count(self):
        """页脚写 v1.7.20 不能顶替 v1.7.2 —— 子串匹配会把错的那一位放过去。"""
        self._setup("rss-hub v1.7.20")
        rep = RC.Report()
        GC.check_version_sync(rep)
        self.assertEqual([r[1] for r in rep.rows],
                         ["docs/index.html", "docs/screen.html",
                          "docs/reader.html", "docs/hot-topics.html"])
        self.assertTrue(all(r[0] == RC.REQUIRED for r in rep.rows))

    def test_reader_and_hot_topics_footers_are_checked(self):
        """reader / hot-topics 页脚漏改也必须红 —— 以前只查 index/screen 时的真实盲区。"""
        self._setup()
        for page in ("docs/reader.html", "docs/hot-topics.html"):
            self.write(page, "rss-hub v1.7.1")   # 旧号，与 version.py 的 1.7.2 不一致
        rep = RC.Report()
        GC.check_version_sync(rep)
        self.assertEqual([r[1] for r in rep.rows],
                         ["docs/reader.html", "docs/hot-topics.html"])
        self.assertTrue(all(r[0] == RC.REQUIRED for r in rep.rows))

    def test_missing_version_file_is_required(self):
        rep = RC.Report()
        GC.check_version_sync(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])
        self.assertIn("version.py", rep.rows[0][1])

    def test_drifted_feed_generator_is_required(self):
        """磁盘 feed.xml 的 generator 落后于 version.py → 必改（2026-11-21 真实漂移）。

        这是「存在但漂移」，不是缺文件：错误信息要写出两个版本号和修复动作，
        让运维一眼知道该重跑构建，而不是只看到一句「版本不一致」。
        """
        self._setup()
        self.write("docs/feed.xml",
                   "<rss><channel><generator>rss-hub 1.7.1</generator></channel></rss>")
        rep = RC.Report()
        GC.check_version_sync(rep)
        self.assertEqual([r[1] for r in rep.rows], ["docs/feed.xml"])
        self.assertEqual(rep.rows[0][0], RC.REQUIRED)
        self.assertIn("1.7.1", rep.rows[0][3])
        self.assertIn("1.7.2", rep.rows[0][3])
        self.assertIn("重跑构建", rep.rows[0][3])

    def test_changelog_missing_current_version_is_required(self):
        """CHANGELOG 没提到当前版本号 → 必改，发版四件套漏了一件。"""
        self._setup()
        self.write("CHANGELOG.md", "## [1.7.1] - 2026-01-01\n\n只有旧版本\n")
        rep = RC.Report()
        GC.check_version_sync(rep)
        self.assertEqual([r[1] for r in rep.rows], ["CHANGELOG.md"])
        self.assertEqual(rep.rows[0][0], RC.REQUIRED)

    def test_drifted_ai_page_version_is_required(self):
        """AI 摘要页脚常量与 version.py 漂移 → 必改（Pi 上没拷 version.py，只能靠这行）。"""
        self._setup()
        self.write("Pi/ai_summary.py", 'AI_PAGE_VERSION = "1.7.1"\n')
        rep = RC.Report()
        GC.check_version_sync(rep)
        self.assertEqual([r[1] for r in rep.rows], ["Pi/ai_summary.py"])
        self.assertEqual(rep.rows[0][0], RC.REQUIRED)

    def test_absent_artifacts_are_not_reported(self):
        """两件产物缺席时不报必改（兼容不发布 feed.xml 的仓库形态与最小沙箱）。"""
        self._setup()
        os.remove(os.path.join(self.tmp, "docs/feed.xml"))
        os.remove(os.path.join(self.tmp, "CHANGELOG.md"))
        rep = RC.Report()
        GC.check_version_sync(rep)
        self.assertEqual(rep.rows, [])

    def test_doc_header_version_drift_is_required(self):
        """正文有当前号但头部仍是旧号 → 必改（v1.34.2 发版真实漏改）。"""
        self._setup()
        self.write("README.md", "> 当前版本 **v1.7.1**\n正文提到 1.7.2\n")
        self.write("OPERATIONS.md", "当前版本 **v1.7.1**\n正文提到 1.7.2\n")
        rep = RC.Report()
        GC.check_version_sync(rep)
        self.assertEqual([r[1] for r in rep.rows], ["README.md", "OPERATIONS.md"])
        self.assertTrue(all(r[0] == RC.REQUIRED for r in rep.rows))

    def test_doc_header_version_missing_is_required(self):
        """头部「当前版本」声明缺失或写法变了 → 必改，不能静默跳过。"""
        self._setup()
        self.write("README.md", "正文提到 1.7.2，但顶部没有版本声明\n")
        rep = RC.Report()
        GC.check_version_sync(rep)
        self.assertEqual([r[1] for r in rep.rows], ["README.md"])
        self.assertEqual(rep.rows[0][0], RC.REQUIRED)


class TestDocValues(Sandbox):
    """H8：参数表里的值必须等于代码默认值（不只是名字出现过）。"""

    def _setup(self, doc_value="90", env_default="90"):
        self.write("cfg.py",
                   'BODY = max(0.0, float(os.environ.get("SCREEN_BODY_MAX", "%s")))\n'
                   % env_default)
        self.write("OPERATIONS.md",
                   "| 变量 | 现值 | 说明 |\n|---|---|---|\n"
                   "| `SCREEN_BODY_MAX` | `%s` | 正文上限 |\n" % doc_value)

    def test_value_mismatch_is_required(self):
        self._setup(doc_value="60")
        rep = RC.Report()
        RC.check_doc_sync(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])
        self.assertIn("SCREEN_BODY_MAX", rep.rows[0][3])

    def test_value_match_passes(self):
        self._setup()
        rep = RC.Report()
        RC.check_doc_sync(rep)
        self.assertEqual(rep.rows, [])

    def test_annotation_value_is_skipped(self):
        """`自动`、`与 OUT_FILE 同目录` 这类说明性取值没法比，跳过而不是硬猜报红。"""
        self._setup(doc_value="自动")
        rep = RC.Report()
        RC.check_doc_sync(rep)
        self.assertEqual(rep.rows, [])

    def test_zero_with_note_is_understood(self):
        """`0（不限）` 按 0 处理 —— 同义写法不该制造假红。"""
        self._setup(doc_value="0（不限）", env_default="0")
        rep = RC.Report()
        RC.check_doc_sync(rep)
        self.assertEqual(rep.rows, [])

    def test_missing_name_is_still_required(self):
        """值比对不能替代「名字至少出现过一次」这条老规则。"""
        self.write("cfg.py",
                   'X = int(os.environ.get("TOTALLY_NEW_KNOB", "3"))\n')
        self.write("OPERATIONS.md", "| 变量 | 现值 |\n|---|---|\n")
        rep = RC.Report()
        RC.check_doc_sync(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])
        self.assertIn("TOTALLY_NEW_KNOB", rep.rows[0][3])


class TestModuleHasTests(Sandbox):
    """H4：模块必须被测试 import —— 看 AST，不看注释。"""

    def test_comment_mention_does_not_count(self):
        """测试文件里写一句 `# import helper` 不能给模块免检（子串匹配时代的漏洞）。"""
        self.write("helper.py", "def add(a, b):\n    return a + b\n")
        self.write("tests/test_x.py",
                   "import unittest\n\n"
                   "class T(unittest.TestCase):\n"
                   "    def test_ok(self):\n"
                   "        self.assertTrue(True)\n"
                   "# 记得 import helper 之后补用例\n")
        rep = RC.Report()
        RC.check_tests(rep)
        self.assertEqual([(r[0], r[1]) for r in rep.rows], [(RC.REQUIRED, "helper.py")])

    def test_real_import_counts(self):
        self.write("helper.py", "def add(a, b):\n    return a + b\n")
        self.write("tests/test_x.py",
                   "import helper\n\ndef test_add():\n    assert helper.add(1, 2) == 3\n")
        rep = RC.Report()
        RC.check_tests(rep)
        self.assertEqual(rep.rows, [])

    def test_tools_module_is_required(self):
        """tools/ 是必改级 —— 门禁自己也得被测，不给它开后门。"""
        self.write("tools/some_tool.py", "X = 1\n")
        rep = RC.Report()
        RC.check_tests(rep)
        self.assertEqual([(r[0], r[1]) for r in rep.rows], [(RC.REQUIRED, "tools/some_tool.py")])

    def test_pi_script_is_info_only(self):
        """Pi/*.py 是拷到设备上跑的独立脚本，缺用例只提示、不挡合入。"""
        self.write("Pi/board.py", "X = 1\n")
        rep = RC.Report()
        RC.check_tests(rep)
        self.assertEqual([(r[0], r[1]) for r in rep.rows], [(RC.INFO, "Pi/board.py")])


class TestCountSync(Sandbox):
    """README 目录树里的用例数：五态五套文案，每态一个反例。

    为什么逐态断言文案、而不只断言「有没有输出」：这条检查栽过一次**文案说谎**——
    行尾写成 `# core 逻辑 68 例` 时它报「目录树里没有 test_core.py（实际 68 例）」，
    文件明明在树里，照着改就会变成两行重复、数字各说各的。只断言「红了」看不出
    它又在说谎，所以每态都断言「本态关键词在、别态关键词不在」。
    """

    def _tests(self, **cases):
        """在临时 tests/ 下造含 n 个用例的文件。

        各态用不同的文件名：`unittest discover` 按模块名导入，同名模块会被
        sys.modules 缓存串味，前一个用例的用例数会跑到后一个用例里。
        """
        shutil.rmtree(os.path.join(self.tmp, "tests"), ignore_errors=True)
        for name, n in sorted(cases.items()):
            body = ["import unittest", "", "", "class T(unittest.TestCase):"]
            for i in range(n):
                body += ["    def test_%d(self):" % i, "        self.assertTrue(True)"]
            if not n:
                body += ["    pass"]
            self.write("tests/" + name, "\n".join(body) + "\n")

    def _readme(self, rows, total):
        """造一份带 tests/ 子树的 README；rows 是各文件行的行尾原文。"""
        lines = ["```", "├── tests/                   # %d 个用例" % total]
        lines += ["│   ├── " + r for r in rows]
        lines += ["└── CHANGELOG.md", "```"]
        self.write("README.md", "\n".join(lines) + "\n")

    def _run(self, cases, rows, total=None):
        """布置好仓库跑一遍检查，返回 (文案列表, 严重级列表)。"""
        self._tests(**cases)
        self._readme(rows, sum(cases.values()) if total is None else total)
        rep = RC.Report()
        GC.check_test_count_sync(rep)
        return [r[3] for r in rep.rows], [r[0] for r in rep.rows]

    def test_state1_matching_counts_passes(self):
        """状态 1：提到了且数字一致 → 一条都不报（防「永远红」的假阳性）。"""
        msgs, _ = self._run({"test_sync_ok.py": 3}, ["test_sync_ok.py  # 3 例"])
        self.assertEqual(msgs, [])

    def test_state2_prose_tail_is_a_format_problem(self):
        """状态 2：行尾写成散文 → 必须点名是格式问题，不许说成「目录树里没有」。"""
        msgs, sevs = self._run({"test_sync_prose.py": 3},
                               ["test_sync_prose.py  # 核心行为 3 例"])
        self.assertEqual(sevs, [RC.REQUIRED])
        self.assertIn("不是「# N 例」计数格式", msgs[0])
        self.assertIn("实际 3 例", msgs[0])
        self.assertNotIn("目录树里没有", msgs[0])

    def test_state3_not_mentioned_at_all(self):
        """状态 3：目录树里压根没这一行 → 请同步新增文件。"""
        msgs, sevs = self._run({"test_sync_absent.py": 3}, [])
        self.assertEqual(sevs, [RC.REQUIRED])
        self.assertIn("目录树里没有 test_sync_absent.py", msgs[0])
        self.assertIn("新增测试文件请同步", msgs[0])

    def test_state4_declared_but_missing_on_disk(self):
        """状态 4：树里写了但 tests/ 下没有 → 删那行或补文件。"""
        msgs, sevs = self._run({"test_sync_here.py": 3},
                               ["test_sync_here.py  # 3 例", "test_sync_gone.py  # 2 例"])
        self.assertEqual(sevs, [RC.REQUIRED])
        self.assertIn("test_sync_gone.py 不存在", msgs[0])

    def test_state5_count_mismatch(self):
        """状态 5：都提到了但数字不符 → 两个数都报出来。"""
        msgs, sevs = self._run({"test_sync_wrong.py": 3}, ["test_sync_wrong.py  # 5 例"])
        self.assertEqual(sevs, [RC.REQUIRED])
        self.assertIn("写的 5 例，实际 3 例", msgs[0])

    def test_total_mismatch_is_required(self):
        """目录树 `tests/  # N 个用例` 那个总数也要对得上。"""
        msgs, sevs = self._run({"test_sync_total.py": 3},
                               ["test_sync_total.py  # 3 例"], total=99)
        self.assertEqual(sevs, [RC.REQUIRED])
        self.assertIn("目录树写的 99 个用例，实际 3 个", msgs[0])

    def test_duplicate_count_lines_are_required(self):
        """同一文件写了两处计数：留着就等于没有唯一答案，必须报。"""
        msgs, sevs = self._run({"test_sync_dup.py": 3},
                               ["test_sync_dup.py  # 3 例", "test_sync_dup.py  # 3 例"])
        self.assertEqual(sevs, [RC.REQUIRED])
        self.assertIn("2 处计数", msgs[0])

    def test_messages_change_with_state(self):
        """只改 README 那一行、磁盘上的文件不动：四态必须给出四条**互不相同**的文案。

        这条是上面那些用例的总闸门：它们各断言本态的关键词，这条断言文案不重复，
        防止有人把某一态又合并回「目录树里没有」那句老话。
        """
        cases = {
            "格式错": ({"test_st_fmt.py": 3}, ["test_st_fmt.py  # 说明文字 3 例"]),
            "没提到": ({"test_st_miss.py": 3}, []),
            "文件不在": ({"test_st_disk.py": 3},
                        ["test_st_disk.py  # 3 例", "test_st_ghost.py  # 2 例"]),
            "数字错": ({"test_st_num.py": 3}, ["test_st_num.py  # 9 例"]),
        }
        got = {}
        for label, (files, rows) in cases.items():
            msgs, sevs = self._run(files, rows)
            self.assertEqual(sevs, [RC.REQUIRED], "状态「%s」必须报必改" % label)
            got[label] = msgs[0]
        self.assertEqual(len(set(got.values())), len(got),
                         "四态文案必须互不相同：%s" % got)


class TestCountSyncOnRealRepo(unittest.TestCase):
    """把**真实** README 喂进检查：仓库此刻必须全绿。

    上面那些用例证明「检查会红」，这条证明「真实仓库没红」——
    两者缺一就又回到「没人能证明参数变了」的老路。
    """

    def test_real_readme_counts_match(self):
        rep = RC.Report()
        GC.check_test_count_sync(rep)
        self.assertEqual([r[3] for r in rep.rows], [],
                         "README 目录树里的用例数与真实用例数不一致")


class TestContractModule(Sandbox):
    """契约模块本身：搬过去的检查确实住在那边，引用方向也只有一条。

    这几条守的是「搬家」这件事本身：函数挪走但 review_check 里还留一份旧实现的话，
    门禁会跑两份（或者干脆跑的是没人测的那份），而 gate_contracts 里那份永远绿。
    这里列出九项；快照目录检查由 TestJournalSnapshotDir 单独覆盖，
    security.txt / 冷启动 Wants / AI 页错峰三项的反例在
    test_gate_contracts_1320.py（本文件拆出以守 1000 行硬上限）。
    """

    CHECKS = ("check_test_count_sync", "check_version_sync",
              "check_workflow_sync", "check_rotate_timer_sync",
              "check_ai_brief_timer", "check_hot_topics_timer",
              "check_security_txt_expiry", "check_site_wants_volatile_pages",
              "check_ai_digest_timer")

    def test_checks_live_in_gate_contracts(self):
        for name in self.CHECKS:
            self.assertTrue(callable(getattr(GC, name, None)),
                            "%s 不在 gate_contracts 里" % name)
            self.assertFalse(hasattr(RC, name),
                             "%s 还留在 review_check 里，会跑两份" % name)

    def test_contracts_follow_rc_root(self):
        """沙箱把 RC.ROOT 指到临时目录后，契约检查必须跟着走。

        若 gate_contracts 里写成 `from review_check import ROOT`（绑成局部常量），
        ROOT 就永远是真实仓库——本文件里所有契约用例都会假绿，这才是真正的坑。
        所以这里故意**不**写 version.py，看它是不是在临时目录里找不到。
        """
        rep = RC.Report()
        GC.check_version_sync(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])
        self.assertIn("version.py", rep.rows[0][1])

    def test_no_module_level_circular_import(self):
        """review_check 只能在 main() 里延迟 import gate_contracts，模块级 import 会成环。"""
        with open(os.path.join(ROOT, "tools", "review_check.py"), encoding="utf-8") as f:
            head = f.read().split("def main(")[0]
        bad = [ln for ln in head.splitlines()
               if re.search(r"^\s*(from\s+gate_contracts|import\s+gate_contracts)\b", ln)]
        self.assertEqual(bad, [], "模块级 import gate_contracts 会与它 import 本模块成环")


class TestWorkflowSync(Sandbox):
    """H8 的另一半：workflow 里写的数字调参必须等于代码默认值。"""

    def _setup(self, wf_value="12"):
        self.write("cfg.py", 'N = max(1, int(os.environ.get("CONCURRENCY", "12")))\n')
        self.write(".github/workflows/a.yml",
                   "jobs:\n  x:\n    steps:\n      - env:\n"
                   '          CONCURRENCY: "%s"\n' % wf_value)

    def test_workflow_value_drift_is_required(self):
        self._setup("24")
        rep = RC.Report()
        GC.check_workflow_sync(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])
        self.assertIn("CONCURRENCY", rep.rows[0][3])

    def test_matching_workflow_passes(self):
        self._setup("12")
        rep = RC.Report()
        GC.check_workflow_sync(rep)
        self.assertEqual(rep.rows, [])

    def test_pi_service_is_not_compared(self):
        """Pi 的 service 有意调低并发，不参与比对（拿它比只会假红）。"""
        self._setup("12")
        self.write("Pi/services/rss-build.service",
                   "[Service]\nEnvironment=CONCURRENCY=10\n")
        rep = RC.Report()
        GC.check_workflow_sync(rep)
        self.assertEqual(rep.rows, [])


class TestSiteHtml(Sandbox):
    """docs/ 下的发布页面也要查 eval / document.write（它们不在 source_files 里）。"""

    def test_eval_in_published_page_is_required(self):
        self.write("docs/index.html", "<html><body><script>eval('x')</script></body></html>\n")
        rep = RC.Report()
        RC.check_site_html(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])
        self.assertIn("docs/index.html", rep.rows[0][1])

    def test_normal_page_passes(self):
        page = '<html><body><a href="%s%s">x</a></body></html>\n' % (SCHEME, HOST)
        self.write("docs/index.html", page)
        rep = RC.Report()
        RC.check_site_html(rep)
        self.assertEqual(rep.rows, [])


class TestPythonRules(Sandbox):
    """check_python 的三条主规则：语法、裸 except、硬编码外链。"""

    def _run(self, body):
        p = self.write("m.py", body)
        rep = RC.Report()
        RC.check_python(p, body, rep)
        return rep

    def test_bare_except_is_critical(self):
        rep = self._run("def f():\n    try:\n        pass\n    except:\n        pass\n")
        self.assertEqual([r[0] for r in rep.rows], [RC.CRITICAL])
        self.assertIn("裸 except", rep.rows[0][3])

    def test_syntax_error_is_critical(self):
        rep = self._run("def f(:\n    pass\n")
        self.assertEqual([r[0] for r in rep.rows], [RC.CRITICAL])

    def test_bare_url_is_required(self):
        rep = self._run('URL = "%s%s/pixel"\n' % (SCHEME, "tracker." + HOST))
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])

    def test_env_default_url_is_exempt(self):
        """`os.environ.get(..., "https://…")` 的默认值正是可配置写法，不该报。"""
        rep = self._run('URL = os.environ.get("FEED_URL", "https://a.example.com/f.xml")\n')
        self.assertEqual(rep.rows, [])

    def test_url_in_docstring_is_exempt(self):
        rep = self._run('"""样例：%s%s/x"""\nX = 1\n' % (SCHEME, "docs." + HOST))
        self.assertEqual(rep.rows, [])


class TestRotateTimerSync(Sandbox):
    """`ROTATE_SECONDS` 与 `rss-rotate.timer` 的节拍必须一致（第三个「假旋钮」的守卫）。

    这条检查是 2026-10-31 加的：只改代码里的 `ROTATE_SECONDS`、不改 timer，
    屏幕推进节奏仍是旧的，而且没有任何现有用例会红。
    """

    TIMER = "[Timer]\nOnCalendar=*:0/%d\n\n[Install]\nWantedBy=timers.target\n"
    ROTATE_PY = ('ROTATE_SECONDS = max(60, int(os.environ.get("ROTATE_SECONDS", "300")))\n')

    def _setup(self, timer_min, seconds):
        self.write("Pi/services/rss-rotate.timer", self.TIMER % timer_min)
        self.write("Pi/services/rss-rotate.service",
                   "[Service]\nEnvironment=ROTATE_SECONDS=%d\n" % seconds)
        self.write("rotate.py", self.ROTATE_PY)

    def test_mismatch_is_required(self):
        """timer 5 分钟 + 代码 300 秒 → 通过；改成 10 分钟 → 必须报必改。"""
        self._setup(5, 300)
        rep = RC.Report()
        GC.check_rotate_timer_sync(rep)
        self.assertEqual(rep.rows, [], "5 分钟 = 300 秒，不该报")

        self._setup(10, 300)
        rep = RC.Report()
        GC.check_rotate_timer_sync(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])
        self.assertIn("节拍不一致", rep.rows[0][3])

    def test_service_env_wins_over_code_default(self):
        """单元里显式写的 ROTATE_SECONDS 优先于 rotate.py 默认值（Pi 就是这么部署的）。"""
        self._setup(10, 600)
        rep = RC.Report()
        GC.check_rotate_timer_sync(rep)
        self.assertEqual(rep.rows, [], "10 分钟与单元里的 600 秒一致，不该报")

    def test_unparsable_timer_is_info_not_failure(self):
        """解析不出节拍时只提示，不许拦提交 —— 否则换个 OnCalendar 写法就把人卡死。"""
        self.write("Pi/services/rss-rotate.timer", "[Timer]\nOnCalendar=Mon *-*-* 08:00:00\n")
        self.write("rotate.py", self.ROTATE_PY)
        rep = RC.Report()
        GC.check_rotate_timer_sync(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.INFO])


class TestAiBriefTimerSync(Sandbox):
    """1.27.0 的节拍契约：独立新增的 AI 简报 timer 每 4 小时整点、不补跑。"""

    GOOD = "[Timer]\nOnCalendar=*-*-* 00,04,08,12,16,20:00:00\nPersistent=false\n"

    def test_four_hour_cadence_passes(self):
        self.write("Pi/services/ai-brief.timer", self.GOOD)
        rep = RC.Report()
        GC.check_ai_brief_timer(rep)
        self.assertEqual(rep.rows, [])

    def test_hourly_cadence_is_required(self):
        # 退回旧的每小时写法必须与新的 4 小时窗口契约报红
        self.write("Pi/services/ai-brief.timer",
                   "[Timer]\nOnCalendar=*-*-* 07..21:00:00\nPersistent=false\n")
        rep = RC.Report()
        GC.check_ai_brief_timer(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])

    def test_wrong_hour_list_is_required(self):
        self.write("Pi/services/ai-brief.timer",
                   "[Timer]\nOnCalendar=*-*-* 00,03,06,09,12,15,18,21:00:00\n"
                   "Persistent=false\n")
        rep = RC.Report()
        GC.check_ai_brief_timer(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])

    def test_persistent_true_is_required(self):
        self.write("Pi/services/ai-brief.timer",
                   "[Timer]\nOnCalendar=*-*-* 00,04,08,12,16,20:00:00\nPersistent=true\n")
        rep = RC.Report()
        GC.check_ai_brief_timer(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])

    def test_missing_timer_is_required(self):
        rep = RC.Report()
        GC.check_ai_brief_timer(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])


class TestHotTopicsTimerSync(Sandbox):
    """1.28.0 的节拍契约：热点榜每小时 02 分触发、不补跑。"""

    GOOD = "[Timer]\nOnCalendar=*-*-* *:02:00\nAccuracySec=1min\nPersistent=false\n"

    def test_hourly_minute_02_passes(self):
        self.write("Pi/services/hot-topics.timer", self.GOOD)
        rep = RC.Report()
        GC.check_hot_topics_timer(rep)
        self.assertEqual(rep.rows, [])

    def test_on_the_hour_is_required(self):
        # 整点和 rss-build 抢同一时刻的 feed，必须报红
        self.write("Pi/services/hot-topics.timer",
                   "[Timer]\nOnCalendar=*-*-* *:00:00\nPersistent=false\n")
        rep = RC.Report()
        GC.check_hot_topics_timer(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])

    def test_four_hour_hour_list_is_required(self):
        # 只挑 00/04/…/20 会让 24 小时窗口出现空档
        self.write("Pi/services/hot-topics.timer",
                   "[Timer]\nOnCalendar=*-*-* 00,04,08,12,16,20:02:00\n"
                   "Persistent=false\n")
        rep = RC.Report()
        GC.check_hot_topics_timer(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])

    def test_persistent_true_is_required(self):
        self.write("Pi/services/hot-topics.timer",
                   "[Timer]\nOnCalendar=*-*-* *:02:00\nPersistent=true\n")
        rep = RC.Report()
        GC.check_hot_topics_timer(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])

    def test_missing_timer_is_required(self):
        rep = RC.Report()
        GC.check_hot_topics_timer(rep)
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])


class TestJournalSnapshotDir(Sandbox):
    """1.19.0 的落盘契约：两处取值相等且都是持久路径，每种缺陷都要能报必改。

    在临时仓库里造最小脚本 + systemd 单元，逐种退化写法跑同一条检查；正常写法
    必须不报（防「检查永远红」）。这同时证明检查跟着 RC.ROOT 走，不读真实仓库。
    """

    PY = 'SNAPSHOT_DIR = os.environ.get("JOURNAL_SNAPSHOT_DIR", "%s")\n'
    UNIT = "[Service]\nEnvironment=JOURNAL_SNAPSHOT_DIR=%s\n"

    def _setup(self, default, unit_value, unit_line=True, env_style=True):
        py_text = (self.PY % default if env_style
                   else "SNAPSHOT_DIR = %r\n" % default)
        self.write("Pi/journal_snapshot.py", py_text)
        unit_text = (self.UNIT % unit_value if unit_line
                     else "[Service]\nType=oneshot\n")
        self.write("Pi/services/journal-snapshot.service", unit_text)

    def _run(self):
        rep = RC.Report()
        GC.check_journal_snapshot_dir(rep)
        return rep

    def test_matching_persistent_dir_passes(self):
        self._setup("/var/log/journal-archive", "/var/log/journal-archive")
        self.assertEqual(self._run().rows, [])

    def test_tmpfs_default_is_required(self):
        self._setup("/dev/shm/journal-archive", "/dev/shm/journal-archive")
        rep = self._run()
        self.assertTrue(any(r[0] == RC.REQUIRED and "JOURNAL_SNAPSHOT_DIR" in r[3]
                            for r in rep.rows))
        self.assertIn("Pi/journal_snapshot.py", [r[1] for r in rep.rows])

    def test_tmpfs_unit_value_is_required(self):
        self._setup("/var/log/journal-archive", "/run/log/journal-archive")
        rep = self._run()
        self.assertTrue(any(r[0] == RC.REQUIRED and "JOURNAL_SNAPSHOT_DIR" in r[3]
                            for r in rep.rows))

    def test_mismatch_is_required(self):
        self._setup("/var/log/journal-archive", "/var/log/journal-archive-2")
        rep = self._run()
        self.assertTrue(any(r[0] == RC.REQUIRED and "不一致" in r[3]
                            for r in rep.rows))

    def test_missing_unit_env_is_required(self):
        self._setup("/var/log/journal-archive", "", unit_line=False)
        self.assertEqual([r[0] for r in self._run().rows], [RC.REQUIRED])

    def test_changed_env_style_is_required(self):
        self._setup("/var/log/journal-archive", "/var/log/journal-archive",
                    env_style=False)
        rep = self._run()
        self.assertEqual([r[0] for r in rep.rows], [RC.REQUIRED])
        self.assertIn("JOURNAL_SNAPSHOT_DIR", rep.rows[0][3])


class TestSecretsRules(unittest.TestCase):
    """凭据规则：真凭据要命中，`os.environ` 写法不能误报。"""

    @staticmethod
    def _tmp(body):
        d = tempfile.mkdtemp(prefix="sec-")
        p = os.path.join(d, "m.py")
        with open(p, "w", encoding="utf-8") as f:
            f.write(body)
        return d, p

    def test_token_shape_is_detected(self):
        # 拼出来而不是写字面量：避免测试文件自己被凭据扫描命中
        token = "AKIA" + "Q" * 16
        d, p = self._tmp('KEY = "%s"\n' % token)
        try:
            labels = [h[2] for h in CS.scan([p])]
        finally:
            shutil.rmtree(d, ignore_errors=True)
        self.assertIn("AWS access key", labels)

    def test_pollinations_key_is_detected(self):
        # 拼出来而不是写字面量：否则本测试文件自己会被新规则命中
        token = "sk" + "_" + "A" * 32
        d, p = self._tmp('KEY = "%s"\n' % token)
        try:
            self.assertIn("Pollinations / OpenRouter key",
                          [h[2] for h in CS.scan([p])])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_openrouter_key_shape_is_detected(self):
        token = "sk-or-v1-" + "b" * 32
        d, p = self._tmp('KEY = "%s"\n' % token)
        try:
            self.assertIn("Pollinations / OpenRouter key",
                          [h[2] for h in CS.scan([p])])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_bigmodel_key_is_detected(self):
        token = "a" * 32 + "." + "C" * 24
        d, p = self._tmp('KEY = "%s"\n' % token)
        try:
            self.assertIn("智谱 BigModel key", [h[2] for h in CS.scan([p])])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_key_placeholders_are_not_detected(self):
        """文档里的 `sk-or-v1-...` 占位不是凭据，省略号不满足字母数字段。"""
        body = 'PLACEHOLDER = "sk-or-v1-..."\nCOMMENT = "sk_ 后跟 32 位"\n'
        d, p = self._tmp(body)
        try:
            self.assertEqual(CS.scan([p]), [])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_env_pattern_is_not_a_secret(self):
        """照 H5 写成 os.environ 取值，不该被 H6 当成明文口令。"""
        body = ('SECRET = os.environ.get("API_SECRET", "")\n'
                'PASSWORD = os.environ["PW"]\n')
        d, p = self._tmp(body)
        try:
            self.assertEqual(CS.scan([p]), [])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_plain_password_is_detected(self):
        body = "%s = %s\n" % ("pass" + "word", '"%s"' % ("s3cret-value"))
        d, p = self._tmp(body)
        try:
            self.assertIn("明文口令", [h[2] for h in CS.scan([p])])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_self_and_binary_are_skipped(self):
        d, p = self._tmp("X = 1\n")
        try:
            self.assertEqual(CS.scan([p.replace("m.py", "tools/check_secrets.py")]), [])
            self.assertEqual(CS.scan([p.replace("m.py", "logo.png")]), [])
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestWorkflowGenerator(unittest.TestCase):
    """生成器模板：轮数与注释必须同源，参数全集必须留在模板里。"""

    def test_cycle_count_matches_comment(self):
        """HEAD 里写的轮数必须来自 CYCLES，不能是手抄的数字。"""
        head = GW.HEAD.format(cycles=GW.CYCLES)
        self.assertIn("连续跑 %d 轮" % GW.CYCLES, head)
        self.assertIn("%d × 5 分钟" % GW.CYCLES, head)

    def test_timer_is_documented_as_disabled(self):
        """产物的 on: 只有 workflow_dispatch，注释必须说清定时已停用。"""
        head = GW.HEAD.format(cycles=GW.CYCLES)
        self.assertIn("workflow_dispatch:", head)
        self.assertIn("定时已停用", head)

    def test_template_carries_all_knobs(self):
        block = GW.CYCLE_TPL.format(n=1, period=GW.PERIOD)
        for key in ("PER_SOURCE", "ITEM_LIMIT", "SCREEN_LINE_WIDTH", "SCREEN_BODY_MAX",
                    "FEED_BODY_MAX", "ROTATE_SECONDS", "ROTATE_POOL_MAX", "CONCURRENCY",
                    "FETCH_TIMEOUT", "REFRESH_SECONDS"):
            self.assertIn(key, block, "模板里少了调参 %s" % key)


class TestGoldenTool(unittest.TestCase):
    """基线工具：归一化规则与快照稳定性。"""

    def test_norm_masks_date_and_version(self):
        self.assertEqual(GS.norm("Thu, 29 Oct 2026 12:00:00 +0800"), "<DATE>")
        self.assertIn("<VER>", GS.norm("rss-hub " + GS.__version__))

    def test_snapshot_is_stable(self):
        """同一进程内两次快照必须完全相同，否则基线比对会随机假红。"""
        a, b = GS.snapshot(), GS.snapshot()
        self.assertEqual(a, b)
        self.assertIn("== rotate_pick 序列 ==", a)

    def test_pubdate_sample_is_not_normalized(self):
        """基线里要留一条**原样**的 pubDate 样本：否则「改用 ts 现算」这类
        语义变化会被 <DATE> 一起吞掉（2026-10 实际踩过：基线一行都没变）。"""
        snap = GS.snapshot()
        self.assertIn("== pubDate 来源 ==", snap)
        self.assertIn("Thu, 29 Oct 2026 12:00:00 +0800", snap)


class TestSimRotate(unittest.TestCase):
    """仿真：种子确定性、夜间边界、指标形状。"""

    def test_night_boundary_matches_pi_timer(self):
        """夜间到 06:59（Pi timer 是 00..06），07:00 起算白天。"""
        self.assertTrue(SR.night(0))
        self.assertTrue(SR.night(6))
        self.assertFalse(SR.night(7))
        self.assertFalse(SR.night(23))

    def test_poisson_is_deterministic(self):
        import random
        a = [SR._poisson(random.Random(5), 2.35) for _ in range(1)]
        b = [SR._poisson(random.Random(5), 2.35) for _ in range(1)]
        self.assertEqual(a, b)
        self.assertGreaterEqual(SR._poisson(random.Random(1), 0.0), 0)

    def test_simulate_shape_and_seed(self):
        r1 = SR.simulate(hours=6, seed=3)
        r2 = SR.simulate(hours=6, seed=3)
        self.assertEqual(r1, r2, "同一个种子必须给出同一份结果（--seed 生效的前提）")
        for k in ("minted", "aired", "cover", "delay_med", "lag_max"):
            self.assertIn(k, r1)
        self.assertGreater(r1["minted"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
