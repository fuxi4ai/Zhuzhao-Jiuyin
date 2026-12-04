#!/usr/bin/env python3
"""别名平手规则、钉住与自检的守卫测试 · 2026-12-04 v4b（烛照九阴 NOTE-20261203-001）。
v4b＝只上引擎版：Doctor 裁日报 gen_daily_report.py 保持原版（不共用 pick_alias；独立复验发现共用会改动渊图 54 个节点的映射），
故本文件不再断言日报与引擎同一函数，只断言日报原版 _incr_pick 配新表时「算力」「AI算力」落 AI算力。
Doctor 裁「算力」「AI算力」归 AI算力；问答板 2A 定平手规则；v2 复核后裁「收窄」：
  不同别名之间仍按原规则（更长优先，同长度按先后＝先读表行序、后补充词）；
  只有同一别名字符串挂在多个板块下时，才在这几个板块间按「板块名含该词 → 别名表词先于补充词 → 板块名升序」取；
  v4（Doctor 选方案 b）：PINNED_ALIASES（「算力」「AI算力」→ AI算力）在同长度命中里排最前。
合成用例不读生产库。「真实别名表」一组默认只读打开 config.RECAP_DB；只有调用方在命令前显式设了
ZZJY_ALIAS_TEST_DB（上线前验暂存副本用）才改读它。本文件不写 os.environ，跑完不留任何设置。"""
import contextlib, io, itertools, os, sqlite3, subprocess, sys, unittest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in ("scripts", "tools", ""):
    sys.path.insert(0, os.path.join(ROOT, p))
import config
import closure_engine as ce
import gen_daily_report as g

AI = "AI算力/AI硬件/科技硬件"
OPT = "光模块/CPO/光通信/光纤"
SEMI = "半导体/芯片/半导体材料"
POWER = "电力/电网/算电协同/燃气轮机"


def _perms(pairs):
    return [list(x) for x in itertools.permutations(pairs)]


class TestDuplicateAliasTieBreak(unittest.TestCase):
    """同一别名字符串挂多个板块：平手规则生效，且与这几条的先后无关。"""
    def test_same_alias_goes_to_theme_named_by_alias(self):
        for ps in _perms([("算力", OPT, "alias"), ("算力", AI, "alias")]):
            self.assertEqual(ce.map_theme("算力需求爆发", "", ps), (AI, "alias"))

    def test_named_theme_beats_name_sort_order(self):
        # AI 主线键按码点序最靠前；「芯片」只出现在半导体主线名里 → 归半导体（板块名含该词先于板块名排序）
        for ps in _perms([("芯片", AI, "alias"), ("芯片", SEMI, "alias")]):
            self.assertEqual(ce.map_theme("国产芯片", "", ps)[0], SEMI)

    def test_alias_tier_before_hint_when_neither_named(self):
        for ps in _perms([("封测", AI, "hint"), ("封测", SEMI, "alias")]):
            self.assertEqual(ce.map_theme("封测涨价", "", ps), (SEMI, "alias"))

    def test_fixed_order_by_theme_name_when_all_else_ties(self):
        for ps in _perms([("甲乙", SEMI, "alias"), ("甲乙", AI, "alias"), ("甲乙", OPT, "alias")]):
            self.assertEqual(ce.map_theme("甲乙", "", ps)[0], min([AI, SEMI, OPT]))

    def test_winner_keeps_first_occurrence_position(self):
        # 「算力」首次出现排在「芯片」前 → 取「算力」，归属按平手规则定为 AI
        self.assertEqual(ce.map_theme("芯片算力", "", [("算力", OPT, "alias"), ("芯片", SEMI, "alias"),
                                                     ("算力", AI, "alias")])[0], AI)
        self.assertEqual(ce.map_theme("芯片封测", "", [("封测", AI, "hint"), ("芯片", SEMI, "alias"),
                                                     ("封测", SEMI, "alias")])[0], SEMI)
        self.assertEqual(ce.map_theme("芯片存储", "", [("芯片", SEMI, "alias"), ("存储", OPT, "alias"),
                                                     ("存储", AI, "alias")])[0], SEMI)

    def test_content_layer_and_keyword_only_skip(self):
        for ps in _perms([("券商", "券商/金融", "alias"), ("算力", OPT, "alias"), ("算力", AI, "alias")]):
            self.assertEqual(ce.map_theme("无关", "券商称算力紧缺", ps)[0], AI)


class TestDifferentAliasesKeepOriginalRule(unittest.TestCase):
    """收窄：不同别名之间不用板块名规则，仍是更长优先、同长度按先后（v2 的 14 条副作用即由此产生）。"""
    def test_longer_alias_wins(self):
        for ps in _perms([("光模块算力", OPT, "alias"), ("算力", AI, "alias")]):
            self.assertEqual(ce.map_theme("光模块算力订单", "", ps)[0], OPT)

    def test_same_length_different_aliases_follow_order_not_theme_name(self):
        pairs = [("数据中心", AI, "hint"), ("燃气轮机", POWER, "hint")]   # 只有电力主线名含命中词
        self.assertEqual(ce.map_theme("数据中心/燃气轮机", "", pairs)[0], AI)
        self.assertEqual(ce.map_theme("数据中心/燃气轮机", "", pairs[::-1])[0], POWER)
        pairs = [("芯片", OPT, "alias"), ("硬件", AI, "alias")]           # 只有 AI 主线名含命中词
        self.assertEqual(ce.map_theme("芯片硬件", "", pairs)[0], OPT)

    def test_same_length_different_aliases_not_sorted_by_theme_name(self):
        pairs = [("甲乙", SEMI, "alias"), ("丙丁", AI, "alias")]
        self.assertEqual(ce.map_theme("甲乙丙丁", "", pairs)[0], SEMI)


class TestPinned(unittest.TestCase):
    """v4 钉住：Doctor 2026-12-03 裁定①删掉光模块行的「算力」「AI算力」后，仍要在同长度里压过「芯片」「光伏」等。"""
    def test_pinned_constant(self):
        self.assertEqual(ce.PINNED_ALIASES, {"算力": "AI算力", "AI算力": "AI算力"})
        self.assertEqual(set(ce.PINNED_THEME.values()), {AI})

    def test_pinned_beats_earlier_same_length_alias(self):
        for other, th in (("芯片", SEMI), ("光伏", "光伏"), ("券商", "券商/金融"), ("鸿蒙", "消费电子/华为/鸿蒙")):
            for ps in _perms([(other, th, "alias"), ("算力", AI, "alias")]):
                self.assertEqual(ce.map_theme(other + "算力", "", ps)[0], AI, (other, ps))

    def test_pinned_alias_goes_to_pinned_theme_when_duplicated(self):
        for ps in _perms([("算力", OPT, "alias"), ("算力", AI, "hint"), ("芯片", SEMI, "alias")]):
            self.assertEqual(ce.map_theme("芯片算力", "", ps)[0], AI)

    def test_pinned_theme_wins_duplicate_even_if_name_rule_disagrees(self):
        # 钉住的板块先于「板块名含该词」：临时钉「芯片」→ AI（AI 主线名不含芯片），重复登记时仍归 AI
        from unittest import mock
        with mock.patch.dict(ce.PINNED_THEME, {"芯片": AI}):
            for ps in _perms([("芯片", SEMI, "alias"), ("芯片", AI, "hint")]):
                self.assertEqual(ce.map_theme("国产芯片", "", ps)[0], AI)
        self.assertNotIn("芯片", ce.PINNED_THEME)

    def test_longer_alias_still_beats_pinned(self):
        for ps in _perms([("半导体", SEMI, "alias"), ("算力", AI, "alias")]):
            self.assertEqual(ce.map_theme("半导体算力", "", ps)[0], SEMI)

    def _err(self, rows):
        rc = sqlite3.connect(":memory:")
        rc.execute("CREATE TABLE sector_alias (canonical_name TEXT, aliases TEXT)")
        rc.executemany("INSERT INTO sector_alias VALUES (?,?)", rows)
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            ce.load_alias(rc)
        return buf.getvalue()

    def test_warns_when_pinned_target_row_missing(self):
        err = self._err([("半导体", "芯片")])                         # 别名表里没有 AI算力 行
        self.assertIn("钉住别名「算力」", err); self.assertIn("钉住别名「AI算力」", err)
        self.assertIn("钉住可能失效", err)

    def test_warns_when_pinned_alias_not_listed_under_target(self):
        err = self._err([("AI算力", "数据中心")])                      # 有行但没登记「算力」（AI算力 是 canonical，算登记）
        self.assertIn("钉住别名「算力」", err); self.assertNotIn("钉住别名「AI算力」", err)

    def test_no_warning_when_registered(self):
        self.assertNotIn("钉住别名", self._err([("AI算力", "AI算力,算力")]))

    def test_bad_pin_target_fails_fast_at_import(self):
        code = ("import sys;sys.path[:0]=[%r,%r,%r];import ast,pathlib;"
                "src=pathlib.Path(%r).read_text(encoding='utf-8')"
                ".replace('PINNED_ALIASES = {\"算力\": \"AI算力\", \"AI算力\": \"AI算力\"}',"
                "'PINNED_ALIASES = {\"算力\": \"不存在的板块\"}');"
                "assert '不存在的板块' in src;exec(compile(src,'ce_mut','exec'),{'__name__':'ce_mut','__file__':%r})") % (
            os.path.join(ROOT, "scripts"), os.path.join(ROOT, "tools"), ROOT,
            os.path.join(ROOT, "tools", "closure_engine.py"), os.path.join(ROOT, "tools", "closure_engine.py"))
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("PINNED_ALIASES 的目标不在 CANON2THEME", r.stderr + r.stdout)


class TestSelfCheck(unittest.TestCase):
    def _rc(self, rows):
        rc = sqlite3.connect(":memory:")
        rc.execute("CREATE TABLE sector_alias (canonical_name TEXT, aliases TEXT)")
        rc.executemany("INSERT INTO sector_alias VALUES (?,?)", rows)
        return rc

    def _load(self, rows, **kw):
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            pairs = ce.load_alias(self._rc(rows), **kw)
        return pairs, buf.getvalue()

    def test_conflict_is_listed_not_fatal(self):
        pairs, err = self._load([("光模块/CPO", "光模块,算力"), ("AI算力", "AI算力,算力")])
        self.assertIn("别名自检", err); self.assertIn("「算力」", err)
        self.assertIn(OPT, err); self.assertIn(AI, err)
        self.assertIn("算力", ce.alias_conflicts(pairs))
        self.assertEqual(ce.map_theme("算力", "", pairs)[0], AI)   # 照常运行且落 AI

    def test_quiet_flag(self):
        _, err = self._load([("光模块/CPO", "光模块,算力"), ("AI算力", "AI算力,算力")], report=False)
        self.assertEqual(err, "")

    def test_same_theme_duplicates_are_not_conflicts(self):
        self.assertEqual(ce.alias_conflicts([("服务器", AI, "alias"), ("服务器", AI, "hint"), ("光通信", OPT, "alias")]), {})

    def test_load_alias_keeps_table_row_order_for_same_length(self):
        pairs, _ = self._load([("半导体", "芯片"), ("AI硬件", "铜缆")], report=False)
        self.assertEqual(ce.map_theme("芯片铜缆", "", pairs)[0], SEMI)
        pairs, _ = self._load([("AI硬件", "铜缆"), ("半导体", "芯片")], report=False)
        self.assertEqual(ce.map_theme("芯片铜缆", "", pairs)[0], AI)

    def test_load_alias_independent_of_hash_seed(self):
        code = ("import sys,sqlite3,contextlib,io;sys.path[:0]=[%r,%r,%r];import closure_engine as ce;"
                "rc=sqlite3.connect(':memory:');rc.execute('CREATE TABLE sector_alias(canonical_name TEXT, aliases TEXT)');"
                "rc.execute(\"INSERT INTO sector_alias VALUES('AI硬件','存储,液冷,散热,PCB,HBM,数据中心,服务器,AI服务器')\");"
                "print(ce.load_alias(rc,report=False))") % (os.path.join(ROOT, "scripts"), os.path.join(ROOT, "tools"), ROOT)
        outs = {subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                               env={**os.environ, "PYTHONHASHSEED": s}).stdout for s in ("0", "1", "7")}
        self.assertEqual(len(outs), 1, outs)
        self.assertTrue(next(iter(outs)).startswith("[("))


_REAL = os.environ.get("ZZJY_ALIAS_TEST_DB") or config.RECAP_DB


@unittest.skipUnless(os.path.exists(_REAL), "别名库不在")
class TestRealAliasTable(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rc = sqlite3.connect(f"file:{_REAL}?mode=ro", uri=True)
        with contextlib.redirect_stderr(io.StringIO()):
            cls.pairs = ce.load_alias(rc)
        rc.close()

    def test_suanli_not_under_optical_row(self):
        opt = {a for a, t, tier in self.pairs if t == OPT and tier == "alias"}
        self.assertNotIn("算力", opt); self.assertNotIn("AI算力", opt)
        self.assertNotIn("算力", ce.alias_conflicts(self.pairs))
        self.assertNotIn("AI算力", ce.alias_conflicts(self.pairs))

    def test_no_pin_warning_on_real_table(self):
        rc = sqlite3.connect(f"file:{_REAL}?mode=ro", uri=True)
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            ce.load_alias(rc)
        rc.close()
        self.assertNotIn("钉住别名", buf.getvalue())

    def test_suanli_signals_land_on_ai(self):
        for kw in ("算力", "AI算力", "xAI 2026年算力部署规模", "算力需求爆发", "芯片算力", "光伏算力租赁",
                   "国产算力、芯片延续轮动", "星舰回收成功→外溢太空光伏（太空算力电力核心方案）"):
            self.assertEqual(ce.map_theme(kw, "", self.pairs)[0], AI, kw)

    def test_report_original_incr_pick_puts_suanli_on_ai(self):
        # 日报保持原版（自带平手规则：同长度取板块名含该词者），配新表 + 新 load_alias 时两个词都落 AI算力
        for kw in ("算力", "AI算力"):
            self.assertEqual(g._incr_pick(kw, self.pairs), (AI, len(kw)), kw)
            self.assertEqual(g._incr_theme(kw, "", "", self.pairs)[0], AI, kw)

    def test_optical_signals_stay_optical(self):
        for kw in ("光模块景气", "CPO放量", "光通信"):
            self.assertEqual(ce.map_theme(kw, "", self.pairs)[0], OPT, kw)

    def test_fengce_conflict_resolves_as_before(self):
        self.assertEqual(ce.map_theme("封测涨价", "", self.pairs), (SEMI, "alias"))


if __name__ == "__main__":
    unittest.main()
