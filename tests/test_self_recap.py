"""自复盘三件套的测试（PRD「烛照九阴自复盘取代课件」R3、R4、N1、N2、X1 · 2026-11-17）。

覆盖：记录校验器的正例与负例；输入包的超额算法、美股时钟、缺数不补值、外部工具失败即报错；
逐日对照的计数、退役行排除、NULL 状态保留、人工栏随两侧版本走；
以及静态约束——输入与校验两个脚本不读任何课件派生表。

2026-11-17 V.V. 复核后补的负例（EAL 工作日志同日条）：缺基准日或缺篮子成员时不得悄悄改窗口或权重；
舍弃词在任何文字字段里都要拦（含小写、全角、证据备注、local_only、no_change_note）；
课件派生表与复盘库的引用在任何位置都要拦；日期、时刻、数值、输入包身份要是真的；
对照里人工填的方向结论，两侧内容变过就标待复核。

2026-12-04 按 V.V.《差额复核返修清单》（2026-11-18）补的反例：证据日期不再放宽一天、输入包生成时刻进绑定
（TimingTest）；美股整日缺数时窗口由交易所日历固定（UsCalendarTest）；承接一对一（CarryConflictTest）；
旧表头对照表与历史格式记录的兼容读取和显式迁移（LegacyCompareTest）；三个脚本的退出码（CliTest）。
"""
import copy, csv, hashlib, json, os, re, shutil, sqlite3, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tools import self_recap_inputs as inp
from tools import self_recap_validate as val
from tools import self_recap_compare as cmp_


def good_doc():
    return {
        "schema_version": 3, "trade_date": "20261116", "observed_at": "2026-11-17T08:00:00+00:00",
        "session": "盘后", "inputs_sha256": "0" * 64, "blind": True,
        "records": [{
            "id": "r1", "theme": None,
            "object": "光通信链条", "main_issue": "海外同业连续走弱，本地是否跟随",
            "anchor": {"name": "LITE", "card": "卡一", "role": "同向印证"},
            "evidence": [{"kind": "market_data", "ref": "market_data.db:us_anchor_daily:LITE:20261113",
                          "asof": "20261113", "value": -4.49}],
            "transmission": {"chain": "海外光器件需求 → 订单 → 本地光通信链的收入",
                             "exposure": "本地这条链对海外客户的收入占比未核", "status": "未核"},
            "change": {"baseline": "上一交易日的 20 日超额", "delta": "继续走低"},
            "direction": "宜减",
            "stage": "条件草案", "stage_basis": "锚的 20 日超额为负且本地确认；传导与商业暴露还没核",
            "prior": {"ref": None, "carry": "上一期没有这个对象的记录"},
            "local_confirmation": {"status": "已确认", "basis": "本地主线 5 日与 20 日超额同为负"},
            "priced_in": "本地已连续回落，部分已反映",
            "invalidation": "海外同业 20 日超额转正且本地 5 日超额转正",
            "next_check": "下一交易日盘前看海外同业收盘",
        }],
    }


URL_EV = {"kind": "url", "ref": "https://example.com/markets/2026/11/16/some-story", "asof": "2026-11-16T20:58Z",
          "body_read": "仅标题", "first_public_at": "未核", "phase": "盘后跟踪"}     # 列出时间在 A 股收盘之后
PACK = {"kind": "self_recap_inputs", "schema_version": 3, "trade_date": "20261116",
        "observed_at_utc": "2026-11-17T07:55:00+00:00", "local": {"themes": [{"theme": "机器人"}]}}


class ValidateTest(unittest.TestCase):
    def errs(self, mutate):
        d = good_doc()
        mutate(d)
        return val.validate(d, {"机器人"})

    def set_rec(self, key, value):
        return self.errs(lambda d: d["records"][0].__setitem__(key, value))

    def test_good_passes(self):
        self.assertEqual(val.validate(good_doc(), {"机器人"}), [])

    def test_banned_wording_rejected(self):
        for bad in ("跌破 MA60 则撤", "降到三成", "站回 60 日均线", "成交额低于 1.5 万亿", "三天不涨则退", "出现涨停再看"):
            self.assertTrue(any("已舍弃" in x for x in self.set_rec("invalidation", bad)), bad)

    def test_banned_wording_variants_rejected(self):
        # V.V. 复核给出的漏口：小写、全角、固定天数、亿元阈值、仓位百分比
        for bad in ("跌破 ma60 则退出", "跌破ＭＡ６０即撤", "两日不涨则止损", "成交额低于15000亿元则退出",
                    "10 个交易日内不收回则离场", "半仓观察"):
            self.assertTrue(any("已舍弃" in x for x in self.set_rec("invalidation", bad)), bad)
        self.assertTrue(any("已舍弃" in x for x in self.set_rec("next_check", "仓位增加10%")))

    def test_banned_wording_rejected_in_every_text_field(self):
        cases = [
            lambda d: d.update(records=[], no_change_note="MA60线上维持三成"),
            lambda d: d.__setitem__("local_only", [{"theme": "机器人", "note": "站上均线再看"}]),
            lambda d: d["records"][0]["evidence"][0].__setitem__("note", "跌破MA60即止损"),
            lambda d: d.__setitem__("data_notes", ["三天不涨则退"]),
            lambda d: d["records"][0]["change"].__setitem__("delta", "加仓两成"),
        ]
        for m in cases:
            self.assertTrue(any("已舍弃" in x for x in self.errs(m)))

    def test_evidence_may_state_turnover_as_fact(self):
        def m(d):
            d["records"][0]["evidence"][0]["note"] = "两市成交额 1.9 万亿，高于前一日的 1.8 万亿"
        self.assertEqual(self.errs(m), [])
        # 同一句话放进判断文字就是阈值，照拦
        self.assertTrue(any("已舍弃" in x for x in self.set_rec("priced_in", "两市成交额 1.9 万亿，高于前一日")))

    def test_ordinary_words_not_misfired(self):
        for ok in ("订单完成交付后重判", "板块形成共识", "两成交量相近的标的不比较",
                   "海外同业 20 日超额转正且本地 5 日超额转正则撤回判断", "下一交易日若继续走弱则撤",
                   "11月16日收盘后再看是否退出观察", "近 20 日涨幅回吐则撤", "仓储物流板块跌 3%"):
            self.assertFalse(any("已舍弃" in x for x in self.set_rec("invalidation", ok)), ok)

    def test_lesson_reference_rejected(self):
        e = self.errs(lambda d: d["records"][0]["evidence"][0].__setitem__("ref", "recap.db:industry_signals:123"))
        self.assertTrue(any("课件" in x for x in e))
        self.assertTrue(any("课件" in x for x in self.set_rec("main_issue", "小鲍提到的光通信")))

    def test_lesson_derived_tables_and_recap_db_rejected_anywhere(self):
        for ref in ("recap.db:information_gap:1", "recap.db:cycle_comparison:1", "recap.db:emotion_cycle:20261116",
                    "market_data.db:hot_sectors:1"):
            e = self.errs(lambda d: d["records"][0]["evidence"][0].__setitem__("ref", ref))
            self.assertTrue(e, ref)
        e = self.errs(lambda d: d.__setitem__("local_only", [{"theme": "机器人", "ref": "recap.db:industry_signals:123"}]))
        self.assertTrue(any("课件" in x for x in e))
        # 盲写说明里要提到课件，这一处不算引用
        d = good_doc(); d["blind"] = False; d["blind_note"] = "写之前已经看过当日课件，本期只验证流程"
        self.assertEqual(val.validate(d, None), [])

    def test_market_data_ref_must_name_an_allowed_table(self):
        for ref in ("market_data.db:limit_list_daily:20261116", "某个库:us_anchor_daily:LITE", "us_anchor_daily:LITE"):
            e = self.errs(lambda d: d["records"][0]["evidence"][0].__setitem__("ref", ref))
            self.assertTrue(any("行情表" in x for x in e), ref)
        e = self.errs(lambda d: d["records"][0]["evidence"][0].update(kind="inputs", ref="local.themes[机器人]"))
        self.assertTrue(any("inputs.json" in x for x in e))

    def test_direction_vocabulary(self):
        self.assertTrue(any("direction" in x for x in self.set_rec("direction", "加到六成")))

    def test_role_vocabulary(self):
        ok = self.errs(lambda d: d["records"][0]["anchor"].__setitem__("role", "事件或预期"))
        self.assertEqual(ok, [])
        bad = self.errs(lambda d: d["records"][0]["anchor"].__setitem__("role", "本地确认的测试"))
        self.assertTrue(any("role" in x for x in bad))

    def test_add_requires_local_confirmation(self):
        def m(d):
            d["records"][0]["direction"] = "可加"
            d["records"][0]["local_confirmation"]["status"] = "待确认"
        self.assertTrue(any("本地未确认" in x for x in self.errs(m)))

    def test_evidence_needs_asof_and_valid_kind(self):
        e = self.errs(lambda d: d["records"][0]["evidence"][0].pop("asof"))
        self.assertTrue(any("asof" in x for x in e))
        e = self.errs(lambda d: d["records"][0]["evidence"][0].__setitem__("kind", "memory"))
        self.assertTrue(any("kind" in x for x in e))
        e = self.errs(lambda d: d["records"][0]["evidence"][0].update(kind="url", ref="某篇文章"))
        self.assertTrue(any("网址" in x for x in e))

    def test_url_evidence_declares_body_read_and_first_public_time(self):
        def with_url(**kw):
            def m(d):
                d["records"][0]["evidence"].append(dict(URL_EV, **kw))
            return self.errs(m)
        self.assertEqual(with_url(), [])
        self.assertEqual(with_url(body_read="已读正文", first_public_at="2026-11-16T20:58:00+00:00"), [])
        self.assertTrue(any("body_read" in x for x in with_url(body_read="看过")))
        self.assertTrue(any("first_public_at" in x for x in with_url(first_public_at="周末")))
        self.assertTrue(any("first_public_at" in x for x in with_url(first_public_at="2026-11-16")))     # 没有时区的日期不算时刻
        self.assertTrue(any("first_public_at" in x for x in with_url(first_public_at="2026-11-18T00:00:00+00:00")))
        # 只有站点首页、文章路径被截掉的网址不算
        self.assertTrue(any("网址" in x for x in with_url(ref="https://www.reuters.com/")))
        self.assertTrue(any("网址" in x for x in with_url(ref="https://www.reuters.com")))

    def test_dates_times_and_numbers_must_be_real(self):
        self.assertTrue(self.errs(lambda d: d.__setitem__("schema_version", 999)))
        self.assertTrue(self.errs(lambda d: d.__setitem__("schema_version", 1)))
        self.assertTrue(any("历史格式" in x for x in self.errs(lambda d: d.__setitem__("schema_version", 2))))
        self.assertTrue(any("observed_at" in x for x in self.errs(lambda d: d.__setitem__("observed_at", "unknown"))))
        self.assertTrue(any("observed_at" in x for x in self.errs(lambda d: d.__setitem__("observed_at", "2026-11-17T08:00:00"))))
        self.assertTrue(any("session" in x for x in self.errs(lambda d: d.__setitem__("session", "盘前"))))
        self.assertTrue(any("trade_date" in x for x in self.errs(lambda d: d.__setitem__("trade_date", "20261399"))))
        self.assertTrue(any("observed_at" in x for x in self.errs(lambda d: d.__setitem__("observed_at", "2026-11-10T08:00:00+00:00"))))
        e = self.errs(lambda d: d["records"][0]["evidence"][0].__setitem__("asof", "20991231"))
        self.assertTrue(any("晚于写记录的时刻" in x for x in e))
        e = self.errs(lambda d: d["records"][0]["evidence"][0].__setitem__("asof", "上周"))
        self.assertTrue(any("asof" in x for x in e))
        e = self.errs(lambda d: d["records"][0]["evidence"][0].__setitem__("value", float("nan")))
        self.assertTrue(any("有限数" in x for x in e))
        e = self.errs(lambda d: d["records"][0]["evidence"][0].__setitem__("value", float("inf")))
        self.assertTrue(any("有限数" in x for x in e))
        self.assertTrue(any("blind" in x for x in self.errs(lambda d: d.pop("blind"))))
        self.assertTrue(any("blind" in x for x in self.errs(lambda d: d.__setitem__("blind", "是"))))
        self.assertTrue(any("blind_note" in x for x in self.errs(lambda d: d.__setitem__("blind", False))))

    def test_transmission_required_and_consistent(self):
        self.assertTrue(any("transmission" in x for x in self.errs(lambda d: d["records"][0].pop("transmission"))))
        for bad in ({"chain": "", "exposure": "x", "status": "未核"}, {"chain": "x", "exposure": "x", "status": "大概"},
                    {"chain": "x", "status": "已核"}, "锚涨所以它涨"):
            self.assertTrue(any("transmission" in x for x in self.set_rec("transmission", bad)), bad)
        # 「不适用」只给温度计
        e = self.errs(lambda d: d["records"][0]["transmission"].__setitem__("status", "不适用"))
        self.assertTrue(any("不适用" in x for x in e))

        def thermo(d):
            d["records"][0]["anchor"]["role"] = "温度计"
            d["records"][0]["transmission"] = {"chain": "无直接商业关系，只读环境", "exposure": "不适用", "status": "不适用"}
        self.assertEqual(self.errs(thermo), [])

        # 传导没核，不得给「可加」
        def add(d, status):
            r = d["records"][0]
            r["direction"] = "可加"; r["transmission"]["status"] = status
        self.assertTrue(any("传导" in x and "可加" in x for x in self.errs(lambda d: add(d, "未核"))))
        self.assertEqual(self.errs(lambda d: add(d, "部分已核")), [])

    def test_stage_matches_direction(self):
        self.assertTrue(any("stage" in x for x in self.errs(lambda d: d["records"][0].pop("stage"))))
        self.assertTrue(any("stage" in x for x in self.set_rec("stage", "具备执行条件")))     # 自复盘没有这一档
        self.assertTrue(any("不是观察" in x for x in self.set_rec("stage", "观察")))            # 宜减却写观察
        self.assertTrue(any("stage_basis" in x for x in self.errs(lambda d: d["records"][0].pop("stage_basis"))))

        def watch(d, stage):
            d["records"][0]["direction"] = "观察"; d["records"][0]["stage"] = stage
        self.assertEqual(self.errs(lambda d: watch(d, "观察")), [])
        self.assertTrue(any("stage" in x for x in self.errs(lambda d: watch(d, "条件草案"))))

        def hold(d, stage):
            d["records"][0]["direction"] = "不动"; d["records"][0]["stage"] = stage
        self.assertEqual(self.errs(lambda d: hold(d, "观察")), [])
        self.assertEqual(self.errs(lambda d: hold(d, "条件草案")), [])

    def test_prior_shape(self):
        self.assertTrue(any("prior" in x for x in self.errs(lambda d: d["records"][0].pop("prior"))))
        self.assertTrue(any("prior" in x for x in self.set_rec("prior", {"ref": None})))
        self.assertTrue(any("prior" in x for x in self.set_rec("prior", {"carry": "接着看"})))
        self.assertTrue(any("carried_over" in x for x in self.errs(
            lambda d: d.__setitem__("carried_over", [{"ref": "20261113-01", "outcome": "不管了", "note": "x"}]))))
        self.assertTrue(any("carried_over" in x for x in self.errs(
            lambda d: d.__setitem__("carried_over", [{"ref": "20261113-01", "outcome": "已结"}]))))

    def test_empty_records_need_note(self):
        e = self.errs(lambda d: d.__setitem__("records", []))
        self.assertTrue(any("no_change_note" in x for x in e))
        d = good_doc(); d["records"] = []; d["no_change_note"] = "当日外部读数与本地主线都没有新变化"
        self.assertEqual(val.validate(d, set()), [])

    def test_unknown_theme_rejected(self):
        self.assertTrue(any("theme" in x for x in self.set_rec("theme", "不存在的主线")))

    def test_inputs_binding(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "inputs.json"

            def bind(pack):
                p.write_text(json.dumps(pack, ensure_ascii=False), encoding="utf-8")
                d = good_doc()
                d["inputs_sha256"] = hashlib.sha256(p.read_bytes()).hexdigest()
                return val.validate(d, None, p)

            ok = dict(PACK)
            self.assertEqual(bind(ok), [])
            self.assertEqual(bind(dict(ok, schema_version=1)), [])                      # 复核前生成的输入包照认
            self.assertEqual(bind(dict(ok, schema_version=2)), [])
            self.assertTrue(any("校验值" in x for x in val.validate(good_doc(), None, p)))  # 校验值不符
            self.assertTrue(any("不一致" in x for x in bind(dict(ok, trade_date="20261117"))))   # 别的交易日的输入包
            self.assertTrue(any("不是自复盘输入包" in x for x in bind({})))
            self.assertTrue(any("schema_version" in x for x in bind(dict(ok, schema_version=9))))
            self.assertTrue(any("找不到" in x for x in val.validate(good_doc(), None, Path(td) / "没有.json")))


class CarryTest(unittest.TestCase):
    """上一期的每条记录都要有去向（V.V. 复核第 11 条；Doctor 2026-11-17 裁定补这一项）。"""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)

    def tearDown(self):
        self.td.cleanup()

    def put(self, day, ids, raw=None):
        d = self.root / day
        d.mkdir()
        (d / "records.json").write_text(
            raw if raw is not None else json.dumps({"schema_version": 1, "records": [{"id": i} for i in ids]}),
            encoding="utf-8")

    def run_doc(self, mutate=None):
        d = good_doc()
        if mutate:
            mutate(d)
        cur = self.root / d["trade_date"]
        cur.mkdir(exist_ok=True)
        p = cur / "inputs.json"
        p.write_text(json.dumps(dict(PACK, trade_date=d["trade_date"])), encoding="utf-8")
        d["inputs_sha256"] = hashlib.sha256(p.read_bytes()).hexdigest()
        return val.validate(d, None, p)

    def test_first_period_needs_no_reference(self):
        self.assertEqual(self.run_doc(), [])

    def test_reference_to_nonexistent_record_rejected(self):
        e = self.run_doc(lambda d: d["records"][0]["prior"].__setitem__("ref", "20261113-01"))
        self.assertTrue(any("不存在" in x for x in e))

    def test_every_previous_record_needs_a_destination(self):
        self.put("20261113", ["20261113-01", "20261113-02"])
        self.put("20261112", ["20261112-01"])                      # 更早的一期不用管，只接上一期
        e = self.run_doc()
        self.assertEqual(sum("没有去向" in x for x in e), 2)

        def link(d):
            d["records"][0]["prior"] = {"ref": "20261113-01", "carry": "上一期说看锚的收盘：锚继续走弱"}
        e = self.run_doc(link)
        self.assertEqual([x for x in e if "没有去向" in x], ["doc: 上一期 20261113 的记录 20261113-02 没有去向——用某条记录的 prior.ref 接上，或写进 carried_over"])

        def link_and_close(d):
            link(d)
            d["carried_over"] = [{"ref": "20261113-02", "outcome": "搁置", "note": "当日没有新读数，下一期再看"}]
        self.assertEqual(self.run_doc(link_and_close), [])

    def test_cannot_both_continue_and_close(self):
        self.put("20261113", ["20261113-01"])

        def m(d):
            d["records"][0]["prior"] = {"ref": "20261113-01", "carry": "接着看"}
            d["carried_over"] = [{"ref": "20261113-01", "outcome": "已结", "note": "条件已失效"}]
        self.assertTrue(any("不要再列" in x for x in self.run_doc(m)))

    def test_reference_must_be_from_the_previous_period(self):
        self.put("20261113", ["20261113-01"])
        self.put("20261112", ["20261112-01"])

        def m(d):
            d["records"][0]["prior"] = {"ref": "20261112-01", "carry": "接两期前的"}
            d["carried_over"] = [{"ref": "20261113-01", "outcome": "已结", "note": "已失效"}]
        self.assertTrue(any("20261112-01 不存在" in x for x in self.run_doc(m)))

    def test_later_or_same_day_periods_ignored(self):
        self.put("20261117", ["20261117-01"])                      # 晚于本期，不算上一期
        self.assertEqual(self.run_doc(), [])

    def test_unreadable_previous_period_is_an_error(self):
        self.put("20261113", [], raw="{坏的")
        self.assertTrue(any("读不出来" in x for x in self.run_doc()))


def make_market_db(path, a_dates, us_dates, theme_code, us_ticker, drop_etf_day=None, drop=(), extra_etf=None,
                   closed=()):
    """a_dates：交易日历上的开市日，也是各 ETF 有行情的日子。drop：{(表, 代码, 日期)} 这些行不写。
    extra_etf：{代码: 日涨幅}，另加的篮子成员。closed：日历上标为休市的日子（没有行情）。"""
    drop = set(drop)
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE daily_market(trade_date TEXT, sh_close REAL, sh_pct_chg REAL, sz_pct_chg REAL, "
              "cyb_pct_chg REAL, volume_trillion REAL)")
    c.execute("CREATE TABLE theme_etf_daily(trade_date TEXT, etf_code TEXT, close REAL, pct_chg REAL, is_benchmark INT)")
    c.execute("CREATE TABLE us_anchor_daily(trade_date TEXT, ticker TEXT, close_adj REAL, pct_chg REAL, is_benchmark INT)")
    c.execute("CREATE TABLE trade_cal(cal_date TEXT, is_open INT)")
    for d in closed:
        c.execute("INSERT INTO trade_cal VALUES(?,0)", (d,))
    for d in a_dates:
        c.execute("INSERT INTO trade_cal VALUES(?,1)", (d,))
        c.execute("INSERT INTO daily_market VALUES(?,?,?,?,?,?)", (d, 3000.0, 0.1, 0.1, 0.1, 1.0))
        if ("etf", inp.BENCHMARK, d) not in drop:
            c.execute("INSERT INTO theme_etf_daily VALUES(?,?,?,?,1)", (d, inp.BENCHMARK, 1.0, 0.5))
        if d != drop_etf_day and ("etf", theme_code, d) not in drop:
            c.execute("INSERT INTO theme_etf_daily VALUES(?,?,?,?,0)", (d, theme_code, 1.0, 1.5))
        for code, pct in (extra_etf or {}).items():
            if ("etf", code, d) not in drop:
                c.execute("INSERT INTO theme_etf_daily VALUES(?,?,?,?,0)", (d, code, 1.0, pct))
    for d in us_dates:
        if ("us", inp.BENCHMARK_US, d) not in drop:
            c.execute("INSERT INTO us_anchor_daily VALUES(?,?,?,?,1)", (d, inp.BENCHMARK_US, 1.0, 0.2))
        if ("us", us_ticker, d) not in drop:
            c.execute("INSERT INTO us_anchor_daily VALUES(?,?,?,?,0)", (d, us_ticker, 1.0, 1.2))
    c.commit(); c.close()


class InputsTest(unittest.TestCase):
    def setUp(self):
        self.theme = next(t for t in inp.THEME_ETF if t in inp.THEME_US and len(inp.THEME_ETF[t]) == 1)
        self.code = inp.THEME_ETF[self.theme][0]
        self.ticker = inp.THEME_US[self.theme][0]
        self.a_dates = [f"202611{d:02d}" for d in range(1, 26)]          # 25 个「交易日」（算法夹具，不是真日历）
        self.td = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.td.name, "m.db")
        # 夹具日历：与报价无关的一张固定表（每天都算会话日）。真日历的行为在 UsCalendarTest 里测
        fixed = self.a_dates + ["20261126"]
        self.cal = lambda first, last: [d for d in fixed if first <= d <= last]

    def tearDown(self):
        self.td.cleanup()

    def block(self, date=None):
        return inp.local_block(self.db, date, us_calendar=self.cal)

    def theme_row(self, block, theme=None):
        return next(t for t in block["themes"] if t["theme"] == (theme or self.theme))

    def test_excess_math_and_units(self):
        make_market_db(self.db, self.a_dates, self.a_dates, self.code, self.ticker)
        date, block, gaps = self.block()
        self.assertEqual(date, "20261125")
        t = self.theme_row(block)
        self.assertEqual(t["e5"], 5.0)      # 每日超额 1.0 个百分点 × 5
        self.assertEqual(t["e20"], 20.0)
        self.assertEqual(t["pct_chg"], 1.5)
        self.assertEqual(t["us_anchor"]["ex20"], 20.0)
        self.assertEqual(block["market"]["amount_trillion"], 1.0)
        self.assertEqual(block["windows"], {"a5": ["20261121", "20261125"], "a20": ["20261106", "20261125"],
                                            "us20": ["20261105", "20261124"]})
        self.assertFalse([g for g in gaps if self.theme in g or self.ticker in g or inp.BENCHMARK in g])

    def test_us_rows_on_or_after_trade_date_excluded(self):
        make_market_db(self.db, self.a_dates, self.a_dates + ["20261126"], self.code, self.ticker)
        _, block, _ = self.block("20261125")
        a = self.theme_row(block)["us_anchor"]
        self.assertEqual((a["last_date"], a["window_end"]), ("20261124", "20261124"))

    def test_missing_day_gives_gap_not_zero(self):
        make_market_db(self.db, self.a_dates, self.a_dates, self.code, self.ticker, drop_etf_day="20261120")
        _, block, gaps = self.block("20261125")
        t = self.theme_row(block)
        self.assertIsNone(t["e20"])
        self.assertEqual(t["e5"], 5.0)                 # 5 日窗口（21 至 25 日）是齐的，照出
        self.assertTrue(any(self.theme in g and "excess_unavailable:e20" in g and "20261120" in g for g in gaps))

    def test_missing_benchmark_day_does_not_shrink_window(self):
        # V.V. 复核：删掉基准 20261120 一行，原实现仍输出 e20=20.0 且没有缺口
        make_market_db(self.db, self.a_dates, self.a_dates, self.code, self.ticker,
                       drop={("etf", inp.BENCHMARK, "20261120")})
        _, block, gaps = self.block("20261125")
        t = self.theme_row(block)
        self.assertIsNone(t["e20"])
        self.assertEqual(t["e5"], 5.0)
        self.assertIn(f"theme_etf_daily:{inp.BENCHMARK}:20261120:missing", gaps)
        self.assertEqual(block["windows"]["a20"], ["20261106", "20261125"])     # 窗口没有往前挪

    def test_missing_us_benchmark_day_does_not_shift_window(self):
        # V.V. 复核：删掉美股基准最新一日，原实现用截至前一日的窗口，却仍挂最新日期
        make_market_db(self.db, self.a_dates, self.a_dates, self.code, self.ticker,
                       drop={("us", inp.BENCHMARK_US, "20261124")})
        _, block, gaps = self.block("20261125")
        a = self.theme_row(block)["us_anchor"]
        self.assertIsNone(a["ex20"])
        self.assertEqual(a["window_end"], "20261124")
        self.assertIn(f"us_anchor_daily:{inp.BENCHMARK_US}:20261124:missing", gaps)
        self.assertTrue(any(g.startswith(f"us_anchor_daily:{self.ticker}:ex20_unavailable") and "20261124" in g
                            for g in gaps))

    def test_missing_us_anchor_day_is_a_gap(self):
        make_market_db(self.db, self.a_dates, self.a_dates, self.code, self.ticker,
                       drop={("us", self.ticker, "20261118")})
        _, block, gaps = self.block("20261125")
        self.assertIsNone(self.theme_row(block)["us_anchor"]["ex20"])
        self.assertTrue(any(self.ticker in g and "20261118" in g for g in gaps))

    def test_basket_member_missing_does_not_change_weights(self):
        # V.V. 复核：两只 ETF 日超额 1 与 2，完整篮子 e5/e20=7.5/30.0；只删第二只 20261120，
        # 原实现变成 5.0/20.0 且没有缺口
        theme = next(t for t in inp.THEME_ETF if len(inp.THEME_ETF[t]) == 2)
        c1, c2 = inp.THEME_ETF[theme]
        make_market_db(self.db, self.a_dates, self.a_dates, c1, self.ticker, extra_etf={c2: 2.5})
        _, block, gaps = self.block("20261125")
        t = self.theme_row(block, theme)
        self.assertEqual((t["e5"], t["e20"], t["pct_chg"]), (7.5, 30.0, 2.0))
        self.assertEqual(t["pct_chg_members"], {c1: 1.5, c2: 2.5})
        os.remove(self.db)
        make_market_db(self.db, self.a_dates, self.a_dates, c1, self.ticker, extra_etf={c2: 2.5},
                       drop={("etf", c2, "20261120")})
        _, block, gaps = self.block("20261125")
        t = self.theme_row(block, theme)
        self.assertIsNone(t["e20"])                    # 不拿剩下的一只冒充原篮子
        self.assertEqual(t["e5"], 7.5)                 # 5 日窗口两只都齐，权重不变
        self.assertTrue(any(theme in g and "excess_unavailable:e20" in g and c2 in g and "20261120" in g for g in gaps))
        os.remove(self.db)
        make_market_db(self.db, self.a_dates, self.a_dates, c1, self.ticker, extra_etf={c2: 2.5},
                       drop={("etf", c2, "20261125")})
        _, block, gaps = self.block("20261125")
        t = self.theme_row(block, theme)
        self.assertIsNone(t["pct_chg"])                # 当日缺一只，单日涨跌也不出
        self.assertEqual(t["pct_chg_members"], {c1: 1.5, c2: None})
        self.assertTrue(any(theme in g and "pct_chg_unavailable" in g and c2 in g for g in gaps))

    def test_window_follows_calendar_not_rows(self):
        # 日历上 20261110 是开市日，行情表却整天没有：不能当成「那天不存在」
        make_market_db(self.db, self.a_dates, self.a_dates, self.code, self.ticker,
                       drop={("etf", inp.BENCHMARK, "20261110"), ("etf", self.code, "20261110")})
        _, block, gaps = self.block("20261125")
        self.assertIsNone(self.theme_row(block)["e20"])
        self.assertIn(f"theme_etf_daily:{inp.BENCHMARK}:20261110:missing", gaps)

    def test_no_calendar_means_no_window(self):
        make_market_db(self.db, self.a_dates, self.a_dates, self.code, self.ticker)
        c = sqlite3.connect(self.db); c.execute("DROP TABLE trade_cal"); c.commit(); c.close()
        _, block, gaps = self.block("20261125")
        t = self.theme_row(block)
        self.assertEqual((t["e5"], t["e20"]), (None, None))
        self.assertIn("trade_cal:20261125:window_unavailable", gaps)
        self.assertIsNone(block["windows"]["a20"])

    def test_closed_days_are_not_counted(self):
        make_market_db(self.db, self.a_dates, self.a_dates, self.code, self.ticker, closed=["20261126", "20261031"])
        _, block, _ = self.block("20261125")
        self.assertEqual(self.theme_row(block)["e20"], 20.0)

    def test_no_market_row_fails(self):
        make_market_db(self.db, self.a_dates, self.a_dates, self.code, self.ticker)
        with self.assertRaises(inp.InputError):
            self.block("20270101")

    def test_external_tool_failure_is_error(self):
        with self.assertRaises(inp.InputError):
            inp.run_vv_tool(Path(self.td.name) / "不存在.py")
        bad = Path(self.td.name) / "bad.py"
        bad.write_text("import sys; print('{\"status\":\"failed\"}'); sys.exit(2)\n", encoding="utf-8")
        with self.assertRaises(inp.InputError):
            inp.run_vv_tool(bad)
        dep = Path(self.td.name) / "dep.py"
        dep.write_text("print('{\"lesson_dependency\": true}')\n", encoding="utf-8")
        with self.assertRaises(inp.InputError):
            inp.run_vv_tool(dep)
        ok = Path(self.td.name) / "ok.py"
        ok.write_text("print('{\"lesson_dependency\": false, \"gaps\": []}')\n", encoding="utf-8")
        self.assertEqual(inp.run_vv_tool(ok)["lesson_dependency"], False)


class CompareTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.td.name, "r.db")
        c = sqlite3.connect(self.db)
        c.execute("CREATE TABLE industry_signals(date TEXT, etf_anchor TEXT, status TEXT, keyword TEXT, signal_content TEXT)")
        c.executemany("INSERT INTO industry_signals VALUES(?,?,?,?,?)", [
            ("2026-11-16", "机器人", "new", "机器人", "订单"), ("2026-11-16", "机器人", None, "机器人", "量产"),
            ("2026-11-16", "光伏", "new", "光伏", "排产"), ("2026-11-16", "", "new", "情绪", "无主线"),
            ("2026-11-16", "军工", "retired", "军工", "旧"), ("2026-11-15", "有色金属", "new", "铜", "涨价")])
        c.commit(); c.close()

    def tearDown(self):
        self.td.cleanup()

    def doc(self, themes):
        d = good_doc()
        base = d["records"][0]
        d["records"] = [dict(copy.deepcopy(base), id=f"r{i}", theme=t) for i, t in enumerate(themes)]
        return d

    def read(self, p):
        with p.open(encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def write(self, p, rows, fields=None):
        with p.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields or cmp_.FIELDS, lineterminator="\n", extrasaction="ignore")
            w.writeheader(); w.writerows(rows)

    def test_counts(self):
        row = cmp_.compare(self.doc(["机器人", "白酒/消费", None]), self.db)
        self.assertEqual((row["kejian_rows"], row["kejian_rows_no_theme"], row["kejian_themes"]), (4, 1, 2))
        self.assertEqual((row["self_records"], row["self_records_no_theme"], row["self_themes"]), (3, 1, 2))
        self.assertEqual((row["overlap"], row["only_kejian"], row["only_self"]), (1, 1, 1))
        self.assertEqual(row["only_kejian_list"], "光伏")
        self.assertNotIn("军工", row["only_kejian_list"])      # 退役行不算

    def test_no_lesson_day(self):
        d = self.doc(["机器人"]); d["trade_date"] = "20261117"
        row = cmp_.compare(d, self.db)
        self.assertEqual(row["kejian_rows"], 0)
        self.assertEqual(row["note"], "当日无课件入库")

    def test_blind_status_travels_with_the_row(self):
        d = self.doc(["机器人"])
        self.assertEqual((cmp_.compare(d, self.db)["blind"], cmp_.compare(d, self.db)["note"]), ("是", ""))
        d["blind"] = False; d["blind_note"] = "写之前看过"
        row = cmp_.compare(d, self.db)
        self.assertEqual(row["blind"], "否")
        self.assertIn("非盲写", row["note"])

    def test_upsert_keeps_manual_columns_when_nothing_changed(self):
        p = Path(self.td.name) / "compare.csv"
        row = cmp_.compare(self.doc(["机器人"]), self.db)
        self.assertEqual(cmp_.upsert(p, dict(row)), 1)
        self.assertNotIn(b"\r", p.read_bytes())               # 行尾只用 \n，否则过不了 git diff --check
        rows = self.read(p)
        rows[0]["opposite"] = "1"; rows[0]["opposite_note"] = "机器人：两边方向相反"
        self.write(p, rows)
        self.assertEqual(cmp_.upsert(p, dict(row)), 1)           # 同日重跑不增行
        again = self.read(p)[0]
        self.assertEqual((again["opposite"], again["opposite_note"], again["opposite_review"]),
                         ("1", "机器人：两边方向相反", ""))

    def test_manual_columns_flagged_when_self_side_changes(self):
        # V.V. 复核：先填「机器人：方向相反」，再把同日自复盘改成只含光伏，原实现照样保留旧结论
        p = Path(self.td.name) / "compare.csv"
        cmp_.upsert(p, cmp_.compare(self.doc(["机器人"]), self.db))
        rows = self.read(p)
        rows[0]["opposite"] = "1"; rows[0]["opposite_note"] = "机器人：方向相反"
        self.write(p, rows)
        cmp_.upsert(p, cmp_.compare(self.doc(["光伏"]), self.db))
        again = self.read(p)[0]
        self.assertEqual(again["opposite_note"], "机器人：方向相反")          # 内容照留，供重读
        self.assertEqual(again["opposite_review"], "待复核：填写后自复盘记录变过")
        cmp_.upsert(p, cmp_.compare(self.doc(["光伏"]), self.db))           # 再跑一次，标记不会自己消失
        self.assertEqual(self.read(p)[0]["opposite_review"], "待复核：填写后自复盘记录变过")

    def test_manual_columns_flagged_when_lesson_side_changes(self):
        p = Path(self.td.name) / "compare.csv"
        cmp_.upsert(p, cmp_.compare(self.doc(["机器人"]), self.db))
        rows = self.read(p)
        rows[0]["opposite"] = "0"; rows[0]["opposite_note"] = "没有相反的"
        self.write(p, rows)
        c = sqlite3.connect(self.db)
        c.execute("UPDATE industry_signals SET signal_content='改过的正文' WHERE date='2026-11-16' AND etf_anchor='光伏'")
        c.commit(); c.close()
        cmp_.upsert(p, cmp_.compare(self.doc(["机器人"]), self.db))
        self.assertEqual(self.read(p)[0]["opposite_review"], "待复核：填写后课件信号变过")

    def test_rows_written_before_version_binding(self):
        # 旧表没有版本列：已填的人工结论标待复核，没填的不标；别的交易日的行原样留着
        p = Path(self.td.name) / "compare.csv"
        old_fields = [f for f in cmp_.FIELDS if f not in ("opposite_review", "blind", "self_sha256", "kejian_sha256",
                                                          "opposite_self_sha256", "opposite_kejian_sha256")]
        row = cmp_.compare(self.doc(["机器人"]), self.db)
        self.write(p, [dict(row, trade_date="20261113", opposite="", opposite_note=""),
                       dict(row, opposite="0", opposite_note="同向不同强度")], old_fields)
        cmp_.upsert(p, dict(row))
        rows = {r["trade_date"]: r for r in self.read(p)}
        self.assertEqual(rows["20261116"]["opposite_review"], "待复核：填写时没有记下两侧版本")
        self.assertEqual(rows["20261116"]["opposite_note"], "同向不同强度")
        self.assertEqual((rows["20261113"]["opposite_review"], rows["20261113"]["self_sha256"]), ("", ""))


FIRST = ROOT / "data" / "self_recap" / "20261116"          # 首期真实记录与冻结输入包


def run_cli(script, *args):
    r = subprocess.run([sys.executable, *(["-O"] if not __debug__ else []), str(ROOT / "tools" / script), *map(str, args)],
                       capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


class TimingTest(unittest.TestCase):
    """证据按来源时区与实际可得时点比，不再对只有日期的证据放宽一天；输入包的生成时刻进绑定。"""

    def errs(self, mutate, observed="2026-11-17T08:00:00+00:00"):
        d = good_doc()
        d["observed_at"] = observed
        mutate(d)
        return val.validate(d, None)

    def ev(self, observed="2026-11-17T08:00:00+00:00", **kw):
        def m(d):       # 方向用「观察」：这里只看单条证据的时点，不牵扯「方向要有收盘前证据」那一条
            d["records"][0].update(evidence=[dict({"kind": "market_data", "value": 1.0}, **kw)],
                                   direction="观察", stage="观察")
        return self.errs(m, observed)

    def test_first_period_real_record_passes(self):
        doc = json.loads((FIRST / "records.json").read_text(encoding="utf-8"))
        self.assertEqual(val.validate(doc, None, FIRST / "inputs.json"), [])
        by_id = {r["id"]: r for r in doc["records"]}
        for rid in ("20261116-01", "20261116-02"):           # V.V. 返修清单第 1 节：两条回到观察
            self.assertEqual((by_id[rid]["direction"], by_id[rid]["stage"]), ("观察", "观察"))
        self.assertEqual((doc["observed_at"], doc["blind"]), ("2026-11-17T09:18:37+00:00", False))

    def test_counterexample_a_future_date_only_asof(self):
        # 反例 A：首期副本保留 observed_at=2026-11-17T09:18:37+00:00，把一项行情证据的 asof 改成 20261118。
        # 旧校验对只有日期的证据放宽一天，放行；写成北京时间零点的时刻却被拒
        with tempfile.TemporaryDirectory() as td:
            day = Path(td) / "20261116"
            shutil.copytree(FIRST, day, ignore=shutil.ignore_patterns("_bak"))
            doc = json.loads((day / "records.json").read_text(encoding="utf-8"))
            self.assertEqual(doc["observed_at"], "2026-11-17T09:18:37+00:00")
            e = doc["records"][0]["evidence"][1]
            self.assertEqual(e["kind"], "market_data")
            for asof in ("20261118", "2026-11-18T00:00:00+08:00"):
                e["asof"] = asof
                errs = val.validate(doc, None, day / "inputs.json")
                self.assertTrue(any("evidence[1].asof: 晚于写记录的时刻" in x for x in errs), (asof, errs))
            e["asof"] = "20261118"
            (day / "records.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            rc, out = run_cli("self_recap_validate.py", day / "records.json")
            self.assertEqual(rc, 1, out)
            self.assertIn("evidence[1].asof", out)

    def test_counterexample_b_pack_generated_after_record(self):
        # 反例 B：冻结包顶层 observed_at_utc 改成 2026-11-19，重算 SHA-256 回填记录。交易日与校验值都对得上，旧校验放行
        with tempfile.TemporaryDirectory() as td:
            day = Path(td) / "20261116"
            shutil.copytree(FIRST, day, ignore=shutil.ignore_patterns("_bak"))
            pack = json.loads((day / "inputs.json").read_text(encoding="utf-8"))
            pack["observed_at_utc"] = "2026-11-19T00:00:00+00:00"
            (day / "inputs.json").write_text(json.dumps(pack, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            doc = json.loads((day / "records.json").read_text(encoding="utf-8"))
            doc["inputs_sha256"] = hashlib.sha256((day / "inputs.json").read_bytes()).hexdigest()
            errs = val.validate(doc, None, day / "inputs.json")
            self.assertTrue(any(x.startswith("doc.observed_at: 早于所绑定输入包的生成时刻") for x in errs), errs)
            self.assertFalse(any("校验值" in x or "不一致" in x for x in errs))      # 交易日和哈希确实都匹配
            (day / "records.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            rc, out = run_cli("self_recap_validate.py", day / "records.json")
            self.assertEqual(rc, 1, out)
            self.assertIn("doc.observed_at: 早于所绑定输入包的生成时刻", out)

    def test_pack_without_generation_time_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "inputs.json"
            for bad in (None, "2026-11-17", "昨天"):
                pack = dict(PACK)
                if bad is None:
                    pack.pop("observed_at_utc")
                else:
                    pack["observed_at_utc"] = bad
                p.write_text(json.dumps(pack, ensure_ascii=False), encoding="utf-8")
                d = good_doc(); d["inputs_sha256"] = hashlib.sha256(p.read_bytes()).hexdigest()
                self.assertTrue(any("observed_at_utc" in x for x in val.validate(d, None, p)), bad)

    def test_record_cannot_be_written_before_the_close(self):
        ok = lambda d: None
        self.assertEqual(self.errs(ok, "2026-11-16T15:00:00+08:00"), [])                    # 收盘那一刻
        self.assertTrue(any("observed_at" in x for x in self.errs(ok, "2026-11-16T14:59:00+08:00")))
        self.assertTrue(any("observed_at" in x for x in self.errs(ok, "2026-11-16T06:59:00+00:00")))   # 同一时刻的协调世界时写法

    def test_same_day_a_share_evidence_before_and_after_close(self):
        a = dict(ref="market_data.db:theme_etf_daily:515880.SH:20261116", asof="20261116")
        self.assertEqual(self.ev("2026-11-16T15:30:00+08:00", **a), [])                     # 同日收盘后写：可用
        b = dict(ref="market_data.db:theme_etf_daily:515880.SH:20261117", asof="20261117")
        e = self.ev("2026-11-17T14:00:00+08:00", **b)                                       # 次日收盘前写：次日的行还不存在
        self.assertTrue(any("asof: 晚于写记录的时刻" in x for x in e), e)
        e = self.ev("2026-11-17T15:30:00+08:00", **b)                                       # 次日收盘后写：存在，但属盘后范围
        self.assertTrue(any(".phase" in x and "盘后跟踪" in x for x in e), e)
        self.assertEqual(self.ev("2026-11-17T15:30:00+08:00", phase="盘后跟踪", **b), [])
        self.assertTrue(any("phase" in x for x in self.ev(phase="随便写", **a)))

    def test_cross_utc_date_boundaries(self):
        b = dict(ref="market_data.db:theme_etf_daily:515880.SH:20261117", asof="20261117")
        # 北京时间 11 月 17 日 00:30 写，协调世界时还是 11 月 16 日。旧规则按协调世界时日期再放宽一天，放行 11 月 17 日的行
        e = self.ev("2026-11-17T00:30:00+08:00", **b)
        self.assertTrue(any("asof: 晚于写记录的时刻" in x for x in e), e)
        # 美股 11 月 16 日那一行：纽约 16:00 收盘＝北京时间 11 月 17 日 05:00
        us = dict(ref="market_data.db:us_anchor_daily:LITE:20261116", asof="20261116")
        e = self.ev("2026-11-17T04:30:00+08:00", **us)
        self.assertTrue(any("asof: 晚于写记录的时刻" in x for x in e), e)
        self.assertEqual(self.ev("2026-11-17T05:30:00+08:00", phase="盘后跟踪", **us), [])
        self.assertEqual(self.ev("2026-11-16T21:30:00+00:00", phase="盘后跟踪", **us), [])   # 同一时刻，协调世界时还在 11 月 16 日
        e = self.ev("2026-11-17T05:30:00+08:00", **us)
        self.assertTrue(any(".phase" in x for x in e), e)                                   # 没标盘后跟踪
        # 前一个美国交易日的行在 A 股收盘前就有，不用标
        self.assertEqual(self.ev(ref="market_data.db:us_anchor_daily:LITE:20261113", asof="20261113"), [])
        # 韩国同日 15:30 收盘＝北京时间 14:30，早于 A 股收盘
        self.assertEqual(self.ev(ref="market_data.db:intl_index_daily:KR_HYNIX:20261116", asof="20261116"), [])
        # 夏令时：纽约 16:00＝协调世界时 20:00
        d = good_doc(); d["trade_date"] = "20260706"; d["observed_at"] = "2026-07-06T19:30:00+00:00"
        d["records"][0].update(direction="观察", stage="观察")
        d["records"][0]["evidence"] = [{"kind": "market_data", "ref": "market_data.db:us_anchor_daily:LITE:20260706",
                                        "asof": "20260706", "value": 1.0, "phase": "盘后跟踪"}]
        self.assertTrue(any("asof: 晚于写记录的时刻" in x for x in val.validate(d, None)))
        d["observed_at"] = "2026-07-06T20:30:00+00:00"
        self.assertEqual(val.validate(d, None), [])

    def test_date_only_evidence_without_known_availability_needs_it(self):
        # 取数时点快照、网址这类：日期说明不了几点可得。处在截点边界上的，没有可得时点就不能当收盘前的证据
        snap = dict(ref="market_data.db:intl_index_daily:BRENT:20261116", asof="20261116")
        e = self.ev("2026-11-17T09:18:37+00:00", **snap)
        self.assertTrue(any("asof: 晚于写记录的时刻" in x and "available_at" in x for x in e), e)
        e = self.ev("2026-11-17T12:30:00+00:00", **snap)            # 该日在哪儿都结束了：可知，但只能算盘后
        self.assertTrue(any(".phase" in x and "available_at" in x for x in e), e)
        self.assertEqual(self.ev("2026-11-17T09:18:37+00:00", available_at="2026-11-17T09:16:50+00:00",
                                 phase="盘后跟踪", **snap), [])
        self.assertEqual(self.ev(available_at="2026-11-16T06:00:00+00:00", **snap), [])     # 给出收盘前的可得时点：进入收盘前范围
        e = self.ev(available_at="2026-11-18T00:00:00+00:00", **snap)
        self.assertTrue(any("asof: 晚于写记录的时刻" in x for x in e), e)
        self.assertTrue(any("available_at" in x for x in self.ev(available_at="2026-11-16", **snap)))
        self.assertTrue(any("早于 asof" in x for x in self.ev(available_at="2026-11-14T00:00:00+00:00", **snap)))
        # 隔了周末的更早日期：该日在哪儿都早已结束，照常可用（只隔一天的前一交易日仍会落进盘后范围）
        self.assertEqual(self.ev(ref="market_data.db:intl_index_daily:BRENT:20261113", asof="20261113"), [])
        url = dict(kind="url", ref="https://example.com/a/b", body_read="仅标题", first_public_at="未核")
        self.assertTrue(any("asof: 晚于写记录的时刻" in x for x in self.ev(asof="2026-11-17", **url)))
        self.assertEqual(self.ev(asof="2026-11-13", **url), [])

    def test_available_at_later_than_observed_rejected(self):
        # V.V. 2026-12-04 差额复核回执的两个反例：首期真实记录里给证据补一个晚于 doc.observed_at 的 available_at，须拒、且定位到该字段
        doc = json.loads((FIRST / "records.json").read_text(encoding="utf-8"))

        def cli(d, opt):
            with tempfile.TemporaryDirectory() as td:
                dst = Path(td) / FIRST.name
                shutil.copytree(FIRST, dst)
                (dst / "records.json").write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
                return subprocess.run([sys.executable, *opt, str(ROOT / "tools" / "self_recap_validate.py"),
                                       str(dst / "records.json")], capture_output=True, text=True)
        for opt in ([], ["-O"]):        # 对照：原样复制须通过，证明下面的退出 1 来自补的 available_at
            r = cli(doc, opt)
            self.assertEqual(r.returncode, 0, (opt, r.stdout[-400:], r.stderr[-400:]))
        for j in (1, 3):
            d = json.loads(json.dumps(doc))
            target = None
            for r in d["records"]:
                if len(r.get("evidence", [])) > j:
                    target = r; break
            self.assertIsNotNone(target)
            target["evidence"][j]["available_at"] = "2026-11-19T00:00:00+00:00"
            e = val.validate(d, None, FIRST / "inputs.json")
            self.assertTrue(any(f".evidence[{j}].available_at: 晚于写记录的时刻" in x for x in e), (j, e))
            for opt in ([], ["-O"]):
                r = cli(d, opt)
                self.assertEqual(r.returncode, 1, (j, opt, r.stdout[-400:], r.stderr[-400:]))
                self.assertIn(f".evidence[{j}].available_at", r.stdout + r.stderr)

    def test_known_source_close_cannot_be_overridden(self):
        # 独立复验（2026-12-04）查出的绕过：来源收盘时刻已知时，写个更早的 available_at 或带时刻的 asof 就能盖掉它
        us = "market_data.db:us_anchor_daily:NVDA:20261116"
        for kw in (dict(ref=us, asof="20261116", available_at="2026-11-15T10:00:00+00:00"),
                   dict(ref="market_data.db:intl_index_daily:NVDA:20261116", asof="20261116",
                        available_at="2026-11-16T14:00:00+08:00"),
                   dict(ref="market_data.db:intl_index_daily:KR_PROXY:20261116", asof="20261116")):   # 在美国上市，不按首尔
            e = self.ev(**kw)
            self.assertTrue(any(".phase" in x and "来源收盘时刻" in x for x in e), (kw, e))
            if "available_at" in kw:        # 往前写的可得时点本身也报
                self.assertTrue(any(".available_at: 早于这个来源可能有数的最早时刻" in x for x in e), (kw, e))
                kw = {k: v for k, v in kw.items() if k != "available_at"}
            self.assertEqual(self.ev(phase="盘后跟踪", **kw), [])
        # 行情证据的 asof 只写日期，且与 ref 一致：带时刻的写法、日期对不上的写法都不认
        e = self.ev(ref=us, asof="2026-11-16T00:00:00+08:00")
        self.assertTrue(any(".asof: 行情证据的 asof 只写日期" in x for x in e), e)
        e = self.ev(ref="market_data.db:us_anchor_daily:NVDA:20261118", asof="20261113")
        self.assertTrue(any("与 ref 里写的日期 20261118 不一致" in x for x in e), e)
        # 写得比来源收盘更晚的 available_at 不会让证据更早可得；晚于写记录时刻的行照拒
        e = self.ev("2026-11-17T04:00:00+08:00", ref=us, asof="20261116", phase="盘后跟踪")
        self.assertTrue(any("asof: 晚于写记录的时刻" in x for x in e), e)

    def bad(self, needle, observed="2026-11-17T08:00:00+00:00", **kw):
        e = self.ev(observed, **kw)
        self.assertTrue(any(needle in x for x in e), (kw, e))

    def test_sources_are_a_whitelist(self):
        # 第二、三轮独立复验（2026-12-04）：可得时点是从来源推出来的，来源只认登记在册的写法
        early = dict(asof="20261116", available_at="2026-11-16T10:00:00+08:00")
        for ref in ("market_data.db:us_anchor_daily:NVDA:20261116:close",      # 日期后面还跟东西
                    "market_data.db:us_anchor_daily:NVDA:2026-11-16",          # 日期不是 8 位
                    "market_data.db:us_anchor_daily:NVDA",                     # 没有日期
                    "market_data.db:us_anchor_daily:NVDA:20261399",            # 不是真实日期
                    " market_data.db:us_anchor_daily:NVDA:20261116",
                    "market_data.db:limit_list_daily:20261116",                # 不在登记表里的表
                    "data/market_data.db:us_anchor_daily:NVDA:20261116"):
            self.bad(".ref: kind=market_data 时须写成", ref=ref, **early)
        for ref in ("market_data.db:theme_etf_daily:20261116",                 # 该带代码的表省了代码
                    "market_data.db:theme_etf_daily:NVDA:20261116",            # 表与代码错配
                    "market_data.db:stock_daily:NVDA.O:20261116",
                    "market_data.db:us_anchor_daily:NVDA.20261116:20261113",   # 代码段里藏日期
                    "market_data.db:us_anchor_daily:NVDA@20261116收盘:20261113",
                    "market_data.db:us_anchor_daily:nvda:20261116"):
            self.bad("的代码写法不对", ref=ref, **early)
        for ref in ("market_data.db:daily_market:NVDA:20261116", "market_data.db:trade_cal:NVDA:20261116",
                    "market_data.db:margin_daily:x:20261116"):
            self.bad("一天只有一行，不带代码", ref=ref, **early)
        for code in ("kr_proxy", "NVDA_US", "nvda", "KR_NVDA", "KR_PROXY2", "TSLA"):   # 没登记的代码一律不认，含假的 KR_
            self.bad("不认识的代码" if code.isupper() or "_" in code and code.upper() == code else "的代码写法不对",
                     ref=f"market_data.db:intl_index_daily:{code}:20261116", **early)
        # 快照代码：asof 也只写日期，ref 日期管着它；标的日期按纽约算，available_at 不能早于纽约那一天开始
        self.bad(".asof: 行情证据的 asof 只写日期", ref="market_data.db:intl_index_daily:US10Y:20261130",
                 asof="2026-11-16T10:00:00+08:00")
        self.bad(".available_at: 早于这个来源可能有数的最早时刻", ref="market_data.db:intl_index_daily:US10Y:20261116",
                 asof="20261116", available_at="2026-11-16T10:00:00+08:00")    # 北京 10:00 时纽约还是 11 月 15 日
        # 收益率指数只在纽约白天有读数：当日行必在 A 股收盘之后；期货夜盘的当日行可以在收盘前读到
        self.bad(".available_at: 早于这个来源可能有数的最早时刻", ref="market_data.db:intl_index_daily:US10Y:20261116",
                 asof="20261116", available_at="2026-11-16T14:00:00+08:00")
        self.assertEqual(self.ev(ref="market_data.db:intl_index_daily:BRENT:20261116", asof="20261116",
                                 available_at="2026-11-16T14:00:00+08:00"), [])
        # 序列名逐个登记：名字里藏日期、末段写早日期的写法不认（第四轮独立复验）
        for ref in ("market_data.db:cn_liquidity_daily:us_nvda_close_20261116:20261113",
                    "market_data.db:fred_ust_daily:NVDA_close_20261116:20261113",
                    "market_data.db:cn_macro_monthly:nvda_close_20261116:20261101",
                    "market_data.db:cn_liquidity_daily:etf_net_creation_x:20261113",
                    "market_data.db:theme_etf_daily:５１５８８０.SH:20261116"):
            self.bad("的代码写法不对", ref=ref, asof=ref[-8:])
        self.bad("asof: 晚于写记录的时刻", "2026-11-17T09:18:37+00:00",
                 ref="market_data.db:cn_liquidity_daily:etf_net_creation:20261117", asof="20261117", phase="盘后跟踪")
        self.assertEqual(self.ev(ref="market_data.db:trade_cal:20261118", asof="20261118"), [])    # 日历事先公布
        # 单条 T+1 表的当日行撑不起方向
        d = good_doc(); d["observed_at"] = "2026-11-18T08:00:00+00:00"
        d["records"][0]["evidence"] = [{"kind": "market_data", "ref": "market_data.db:margin_daily:20261116",
                                        "asof": "20261116", "value": 1.0, "phase": "盘后跟踪"}]
        self.assertTrue(any("至少要有一条 A 股当日收盘前可得的证据" in x for x in val.validate(d, None)))
        # 当日的数要到当日结束之后才有的表（两融、流动性、北向、宏观、国债收益率）：当日行不算收盘前可得
        for ref in ("market_data.db:margin_daily:20261116", "market_data.db:margin_guarantee_ratio:20261116",
                    "market_data.db:cn_liquidity_daily:dr007:20261116", "market_data.db:north_flow:20261116",
                    "market_data.db:cn_macro_monthly:cpi_yoy:20261116", "market_data.db:fred_ust_daily:DFII10:20261116"):
            late = "2026-11-18T08:00:00+00:00"
            self.bad(".phase", late, ref=ref, asof="20261116")
            self.bad(".available_at: 早于这个来源可能有数的最早时刻", late, ref=ref, **early)   # 写个更早的 available_at 也不行
            self.bad("asof: 晚于写记录的时刻", "2026-11-16T12:00:00+00:00", ref=ref, asof="20261116", phase="盘后跟踪")   # 当晚还没有
            self.assertEqual(self.ev(late, ref=ref, asof="20261116", phase="盘后跟踪"), [], ref)
            self.assertEqual(self.ev(ref=ref.replace("20261116", "20261113"), asof="20261113"), [], ref)
        self.bad("asof: 晚于写记录的时刻", "2026-11-17T09:18:37+00:00", ref="market_data.db:margin_daily:20261117",
                 asof="20261117", phase="盘后跟踪")                            # 写记录那天的两融，当晚还没有
        # 一天一行的表省代码；日历是事先公布的
        self.assertEqual(self.ev(ref="market_data.db:daily_market:20261116", asof="20261116"), [])
        self.assertEqual(self.ev(ref="market_data.db:trade_cal:20261116", asof="20261116"), [])
        self.assertEqual(self.ev(ref="market_data.db:theme_etf_daily:515880.SH+159995.SZ:20261116", asof="20261116"), [])
        self.assertEqual(self.ev(ref="market_data.db:stock_daily:ALL:20261116", asof="20261116"), [])
        # 换个 kind 装成行情库或输入包
        for kind, ref in (("eal", "market_data.db:us_anchor_daily:NVDA:20261116"),
                          ("eal", "eal:data/market_data.db:us_anchor_daily:NVDA:20261116"),
                          ("eal", "eal:\u200bｍarket_data．db:us_anchor_daily:NVDA"),
                          ("eal", "eal:us_anchor_daily:NVDA:20261116"),
                          ("eal", "eal:market-data us_anchor_daily NVDA"),
                          ("yuantu", "yuantu:./inputs.json:external.us_anchor"),
                          ("yuantu", "yuantu:输入包 external.us_anchor"),
                          ("url", "https://example.com/market_data.db:us_anchor_daily:NVDA:20261116")):
            self.bad(".kind: ref 指向行情库或输入包", kind=kind, ref=ref, body_read="仅标题", first_public_at="未核", **early)
        self.bad(".ref: kind=eal 时须写成", kind="eal", ref="EAL/attribution.db:1", asof="20261113")
        self.assertEqual(self.ev(kind="eal", ref="eal:attribution.db/macro_event_releases/123", asof="20261113"), [])
        self.assertEqual(self.ev(kind="yuantu", ref="yuantu:node/光模块", asof="20261113"), [])

    def test_inputs_refs_are_checked_against_the_pack(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "inputs.json"
            p.write_text(json.dumps(PACK, ensure_ascii=False), encoding="utf-8")

            def run(**kw):
                d = good_doc()
                d["inputs_sha256"] = hashlib.sha256(p.read_bytes()).hexdigest()
                d["records"][0].update(evidence=[dict({"kind": "inputs", "value": 1.0}, **kw)], direction="观察", stage="观察")
                return val.validate(d, None, p)

            def bad(needle, **kw):
                e = run(**kw)
                self.assertTrue(any(needle in x for x in e), (kw, e))
            self.assertEqual(run(ref="inputs.json:local.themes[机器人]", asof="20261116"), [])
            self.assertEqual(run(ref="inputs.json:local.market", asof="20261116"), [])
            for ref in ("inputs.json:External.us_anchor", "inputs.json: external.us_anchor", "inputs.json:locality",
                        "inputs.json:x", "inputs.json:local/../external.market.us_anchor[NVDA]", "inputs.json:local,external.a",
                        "inputs.json:local external.a", "inputs.json:local＋external.a", "inputs.json:local\nexternal.a",
                        "inputs.json:local.us_anchor[NVDA].close_20261116", "inputs.json:local"):
                bad(".ref: kind=inputs 时只认", ref=ref, asof="20261116")
            bad("local.themes 里没有「不存在的主线」", ref="inputs.json:local.themes[不存在的主线]", asof="20261116")
            # local 块只有交易日当天收盘的口径
            for asof in ("20261117", "20261113", "2026-11-17T10:00:00+08:00", "2026-11-16T10:00:00+08:00"):
                bad(".asof: local 块是交易日当天收盘的口径", ref="inputs.json:local.themes[机器人]", asof=asof, phase="盘后跟踪")
            # external 块是输入包生成时刻的最新行：一律盘后，日期不得晚于包的生成时刻
            bad("asof: 晚于输入包的生成时刻", ref="inputs.json:external.us_anchor", asof="20261118", phase="盘后跟踪")
            bad(".phase", ref="inputs.json:external.us_anchor", asof="20261116")
            bad(".phase", ref="inputs.json:external.us_anchor", asof="20261116", available_at="2026-11-16T10:00:00+08:00")
            self.assertEqual(run(ref="inputs.json:external.news.items[id=abc]", asof="20261116", phase="盘后跟踪"), [])
            # 输入包生成于收盘之前：不是这一期盘后的包
            p.write_text(json.dumps(dict(PACK, observed_at_utc="2026-11-16T06:00:00+00:00")), encoding="utf-8")
            bad("收盘之前", ref="inputs.json:local.market", asof="20261116")

    def test_series_registry_matches_the_database(self):
        # 三张序列表登记的序列名要与行情库里实有的一致（库不在时跳过）
        try:
            import config
            conn = sqlite3.connect(Path(config.MARKET_DB).resolve().as_uri() + "?mode=ro", uri=True)
        except Exception as e:
            self.skipTest(f"行情库不可用：{e}")
        try:
            for table, col in (("cn_liquidity_daily", "series"), ("cn_macro_monthly", "series"), ("fred_ust_daily", "series_id")):
                have = {r[0] for r in conn.execute(f"SELECT DISTINCT {col} FROM {table}")}
                self.assertEqual(have, set(val._TABLES[table][0].split("|")), table)
            have = {r[0] for r in conn.execute("SELECT DISTINCT code FROM intl_index_daily")}
            self.assertEqual(have - set(val._INTL), set())
        finally:
            conn.close()

    def test_out_of_range_dates_are_errors_not_crashes(self):
        for k, v in (("observed_at", "0001-01-01T00:00:00+14:00"), ("observed_at", "9999-12-31T23:59:59-12:00")):
            d = good_doc(); d[k] = v
            self.assertTrue(val.validate(d, None), v)
        for k in ("asof", "available_at"):
            for v in ("99991231", "00010101", "0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-12:00"):
                d = good_doc(); d["records"][0]["evidence"][0][k] = v
                self.assertTrue(val.validate(d, None), (k, v))
        e = self.errs(lambda d: d.__setitem__("schema_version", 3.0))
        self.assertTrue(any("schema_version" in x for x in e))

    def test_external_is_always_after_the_close(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "inputs.json"
            p.write_text(json.dumps(dict(PACK, observed_at_utc="2026-11-16T07:00:00+00:00")), encoding="utf-8")   # 恰在收盘那一刻生成
            d = good_doc(); d["observed_at"] = "2026-11-16T08:00:00+00:00"
            d["inputs_sha256"] = hashlib.sha256(p.read_bytes()).hexdigest()
            d["records"][0].update(evidence=[{"kind": "inputs", "ref": "inputs.json:external.us_anchor", "asof": "20261116",
                                              "value": 1.0}], direction="观察", stage="观察")
            self.assertTrue(any(".phase" in x for x in val.validate(d, None, p)))

    def test_intl_registry_matches_the_fetch_lists(self):
        # 登记表要跟取数脚本的清单对齐：收盘语义（overnight、us_stock）按纽约收盘，其余是快照
        src = (ROOT / "scripts" / "fetch_intl_index.py").read_text(encoding="utf-8")
        rows = re.findall(r'^\s*\("([A-Z0-9_]+)",\s*"[^"]+",\s*"[^"]+",\s*"([a-z_]+)"', src, re.M)
        self.assertGreaterEqual(len(rows), 15)
        for code, kind in rows:
            self.assertIn(code, val._INTL, code)
            self.assertEqual(val._INTL[code][1].split("_")[0], "close" if kind in ("overnight", "us_stock") else "snapshot", code)
        for code in ("KR_HYNIX", "KR_SAMSUNG"):
            self.assertEqual(val._INTL[code], (val._SEOUL, "close"))
        self.assertEqual(val._INTL["KR_PROXY"], (val._NY, "close"))

    def test_wrong_types_are_errors_not_crashes(self):
        # 第三轮独立复验：应为文字的字段写成列表或对象时，集合查找会抛 TypeError
        top = ("schema_version", "session")
        rec = ("id", "direction", "stage", "theme")
        for k in top:
            d = good_doc(); d[k] = ["x"]
            self.assertTrue(val.validate(d, None), k)
        for k in rec:
            for bad in (["x"], {"a": 1}):
                d = good_doc(); d["records"][0][k] = bad
                self.assertTrue(val.validate(d, {"机器人"}), (k, bad))
        for path in (("anchor", "card"), ("anchor", "role"), ("transmission", "status"), ("local_confirmation", "status")):
            d = good_doc(); d["records"][0][path[0]][path[1]] = ["x"]
            self.assertTrue(val.validate(d, None), path)
        for k in ("kind", "phase", "ref", "asof", "available_at"):
            d = good_doc(); d["records"][0]["evidence"][0][k] = ["x"]
            self.assertTrue(val.validate(d, None), k)
        d = good_doc(); d["carried_over"] = [{"ref": "a", "outcome": ["已结"], "note": "x"}]
        self.assertTrue(val.validate(d, None))
        with tempfile.TemporaryDirectory() as td:      # 两个命令行都是正常报文，不是 traceback
            day = Path(td) / "20261116"
            shutil.copytree(FIRST, day, ignore=shutil.ignore_patterns("_bak"))
            doc = json.loads((day / "records.json").read_text(encoding="utf-8"))
            doc["records"][0]["direction"] = ["宜减"]
            (day / "records.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            rc, out = run_cli("self_recap_validate.py", day / "records.json")
            self.assertEqual(rc, 1, out)
            self.assertTrue("未通过" in out and "Traceback" not in out, out)
            rc, out = run_cli("self_recap_compare.py", "--date", "20261116", "--out-root", td, "--dry-run")
            self.assertEqual(rc, 2, out)
            self.assertTrue("RECORDS_INVALID" in out and "Traceback" not in out, out)

    def test_non_text_theme_is_an_error_not_a_crash(self):
        for bad in (["机器人"], {"a": 1}, 3):
            d = good_doc(); d["records"][0]["theme"] = bad
            self.assertTrue(any(".theme: 须为主线名" in x for x in val.validate(d, {"机器人"})), bad)
            self.assertTrue(any(".theme: 须为主线名" in x for x in val.validate(d, None)), bad)

    def test_bool_schema_version_message(self):
        e = self.errs(lambda d: d.__setitem__("schema_version", True))
        self.assertTrue(e and "历史格式" not in e[0], e)

    def test_news_first_public_time(self):
        url = dict(kind="url", ref="https://example.com/a/b", body_read="仅标题", asof="2026-11-16T06:30:00Z")
        self.assertEqual(self.ev(first_public_at="未核", **url), [])                          # 不知道就保留未核
        self.assertEqual(self.ev(first_public_at="2026-11-16T06:00:00+00:00", **url), [])
        e = self.ev(first_public_at="2026-11-16T08:00:00+00:00", **url)                      # 收盘后才首次公开
        self.assertTrue(any(".phase" in x for x in e), e)

    def test_direction_needs_evidence_available_by_the_close(self):
        us = {"kind": "market_data", "ref": "market_data.db:us_anchor_daily:LITE:20261116", "asof": "20261116",
              "value": -8.48, "phase": "盘后跟踪"}
        e = self.errs(lambda d: d["records"][0].__setitem__("evidence", [us]))               # good_doc 的方向是宜减
        self.assertTrue(any("至少要有一条 A 股当日收盘前可得的证据" in x for x in e), e)

        def watch(d):
            d["records"][0].update(evidence=[us], direction="观察", stage="观察")
        self.assertEqual(self.errs(watch), [])


class UsCalendarTest(unittest.TestCase):
    """美股窗口由交易所日历固定，不由「哪些天有报价」决定。"""

    def setUp(self):
        self.theme = next(t for t in inp.THEME_ETF if t in inp.THEME_US and len(inp.THEME_ETF[t]) == 1)
        self.code = inp.THEME_ETF[self.theme][0]
        self.ticker = inp.THEME_US[self.theme][0]
        self.td = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.td.name, "m.db")
        self.a_dates = [f"202610{d:02d}" for d in range(12, 32)] + [f"202611{d:02d}" for d in range(1, 17)]
        self.us = inp.us_sessions("20261001", "20261115")

    def tearDown(self):
        self.td.cleanup()

    def us_gaps(self, gaps):
        """只看被测的锚、基准、会话日与日历的缺口（夹具里别的美股锚本来就没有行）。"""
        return [g for g in gaps if g.startswith("us_") and
                (f":{self.ticker}:" in g or f":{inp.BENCHMARK_US}:" in g or "session_missing" in g or "us_calendar" in g)]

    def anchor(self, drop=(), date="20261116", us=None):
        make_market_db(self.db, self.a_dates, us or self.us, self.code, self.ticker, drop=drop)
        _, block, gaps = inp.local_block(self.db, date)
        return next(t for t in block["themes"] if t["theme"] == self.theme)["us_anchor"], block, gaps

    def test_rules_match_known_2026_calendar(self):
        s = inp.us_sessions("20260101", "20261231")
        closed = {"20260101", "20260119", "20260216", "20260403", "20260525", "20260619", "20260703", "20260907",
                  "20261126", "20261225"}                       # 2026 年纽交所休市日
        self.assertEqual(closed & set(s), set())
        self.assertEqual(len(s), 251)
        self.assertNotIn("20261114", s)                         # 周六
        self.assertIn("20261127", s)                            # 感恩节次日半日市，仍是会话日
        self.assertNotIn("20250109", inp.us_sessions("20250101", "20250131"))    # 临时休市
        self.assertNotIn("20221226", inp.us_sessions("20220101", "20221231"))    # 2022 圣诞在周日，顺延到周一
        self.assertIn("20220103", inp.us_sessions("20220101", "20220110"))       # 2022 元旦在周六，不补休
        self.assertNotIn("20220620", inp.us_sessions("20220601", "20220630"))    # 六月节在周日，顺延
        self.assertEqual([len(inp.us_sessions(f"{y}0101", f"{y}1231")) for y in range(2022, 2028)],
                         [251, 250, 252, 250, 251, 251])
        self.assertIn("20221231"[:4] + "1230", inp.us_sessions("20220101", "20221231"))   # 2023 元旦在周日，顺延到周一，周五照开
        self.assertNotIn("20230102", inp.us_sessions("20230101", "20230110"))
        self.assertIsNone(inp.us_sessions("20190101", "20190201"))   # 规则不覆盖的年份：不推

    def test_normal_window_values_kept(self):
        a, block, gaps = self.anchor()
        self.assertGreaterEqual(len(self.us), 20)
        self.assertEqual((a["ex20"], a["window_end"]), (20.0, "20261113"))
        self.assertEqual(block["windows"]["us20"], ["20261019", "20261113"])
        self.assertFalse(self.us_gaps(gaps))

    def test_whole_session_missing_is_reported_not_skipped(self):
        # V.V. 反例：删掉 11 月 13 日所有 us_anchor_daily 行（基准和全部锚）。
        # 旧算法从剩下的报价日期反取 20 天，窗口尾退到 11 月 12 日，仍输出 ex20=20.0，缺口里没有 11 月 13 日
        a, block, gaps = self.anchor(us=[d for d in self.us if d != "20261113"])
        self.assertIsNone(a["ex20"])
        self.assertEqual(a["window_end"], "20261113")                       # 窗口没有往前挪
        self.assertEqual(block["windows"]["us20"], ["20261019", "20261113"])
        self.assertIn("us_anchor_daily:*:20261113:session_missing", gaps)
        self.assertIn(f"us_anchor_daily:{inp.BENCHMARK_US}:20261113:missing", gaps)
        self.assertIn(f"us_anchor_daily:{self.ticker}:ex20_unavailable:20261113", gaps)

    def test_single_anchor_or_benchmark_row_missing_still_a_gap(self):
        a, _, gaps = self.anchor(drop={("us", self.ticker, "20261105")})
        self.assertIsNone(a["ex20"])
        self.assertIn(f"us_anchor_daily:{self.ticker}:ex20_unavailable:20261105", gaps)
        self.assertFalse([g for g in gaps if "session_missing" in g])
        os.remove(self.db)
        a, _, gaps = self.anchor(drop={("us", inp.BENCHMARK_US, "20261105")})
        self.assertIsNone(a["ex20"])
        self.assertIn(f"us_anchor_daily:{inp.BENCHMARK_US}:20261105:missing", gaps)

    def test_holiday_is_skipped_not_reported(self):
        # 感恩节 11 月 26 日休市：窗口跳过它，不算缺数
        a_dates = [f"202611{d:02d}" for d in range(1, 31)] + ["20261201"]
        us = inp.us_sessions("20261015", "20261130")
        make_market_db(self.db, a_dates, us, self.code, self.ticker)
        _, block, gaps = inp.local_block(self.db, "20261201")
        a = next(t for t in block["themes"] if t["theme"] == self.theme)["us_anchor"]
        self.assertEqual((a["ex20"], block["windows"]["us20"]), (20.0, ["20261102", "20261130"]))
        self.assertFalse(self.us_gaps(gaps))

    def test_no_reliable_calendar_means_window_unavailable(self):
        make_market_db(self.db, self.a_dates, self.us, self.code, self.ticker)
        _, block, gaps = inp.local_block(self.db, "20261116", us_calendar=lambda a, b: None)
        a = next(t for t in block["themes"] if t["theme"] == self.theme)["us_anchor"]
        self.assertIsNone(a["ex20"])
        self.assertIsNone(block["windows"]["us20"])
        self.assertIn("us_calendar:20261116:window_unavailable", gaps)
        self.assertIn(f"us_anchor_daily:{self.ticker}:ex20_unavailable:no_window", gaps)

    def test_calendar_does_not_read_quotes(self):
        src = (ROOT / "tools" / "self_recap_inputs.py").read_text(encoding="utf-8")
        body = src[src.index("def us_sessions"):src.index("def _us_window")]
        self.assertNotIn("conn", body)
        self.assertNotIn("SELECT", body)


class CarryConflictTest(CarryTest):
    """一个上一期记录只有一个去向。聚合成集合再查，会把重复与互斥吞掉（V.V. 2026-11-18 返修清单）。"""

    def conflict(self, mutate):
        self.put("20261113", ["20261113-01"])
        return [x for x in self.run_doc(mutate) if "去向冲突" in x]

    def test_same_ref_closed_and_shelved(self):
        # V.V. 反例：prior.ref=null，carried_over 里同一个 ref 两项，分别「已结」「搁置」，note 都合法
        def m(d):
            d["carried_over"] = [{"ref": "20261113-01", "outcome": "已结", "note": "条件已失效"},
                                 {"ref": "20261113-01", "outcome": "搁置", "note": "当日没有新读数"}]
        e = self.conflict(m)
        self.assertEqual(len(e), 1, e)
        for part in ("20261113-01", "互斥", "doc.carried_over[0]＝已结", "doc.carried_over[1]＝搁置"):
            self.assertIn(part, e[0])

    def test_same_ref_same_outcome_twice(self):
        def m(d):
            d["carried_over"] = [{"ref": "20261113-01", "outcome": "搁置", "note": "没有新读数"},
                                 {"ref": "20261113-01", "outcome": "搁置", "note": "没有新读数"}]
        e = self.conflict(m)
        self.assertTrue(len(e) == 1 and "重复列出同一去向" in e[0] and "carried_over[1]" in e[0], e)

    def test_two_records_continue_the_same_one(self):
        def m(d):
            r2 = copy.deepcopy(d["records"][0]); r2["id"] = "r2"
            d["records"].append(r2)
            for r in d["records"]:
                r["prior"] = {"ref": "20261113-01", "carry": "接着看"}
        e = self.conflict(m)
        self.assertTrue(len(e) == 1 and "被 2 条记录重复承接" in e[0], e)
        self.assertIn("records[0](r1).prior.ref", e[0])
        self.assertIn("records[1](r2).prior.ref", e[0])

    def test_continued_and_also_listed(self):
        def m(d):
            d["records"][0]["prior"] = {"ref": "20261113-01", "carry": "接着看"}
            d["carried_over"] = [{"ref": "20261113-01", "outcome": "已结", "note": "条件已失效"}]
        e = self.conflict(m)
        self.assertTrue(len(e) == 1 and "不要再列" in e[0] and "records[0](r1).prior.ref" in e[0]
                        and "doc.carried_over[0]" in e[0], e)

    def test_single_destination_passes_and_old_checks_still_work(self):
        self.put("20261113", ["20261113-01", "20261113-02"])

        def ok(d):
            d["records"][0]["prior"] = {"ref": "20261113-01", "carry": "接着看"}
            d["carried_over"] = [{"ref": "20261113-02", "outcome": "搁置", "note": "没有新读数"}]
        self.assertEqual(self.run_doc(ok), [])
        e = self.run_doc(lambda d: d.__setitem__("carried_over", [{"ref": "20261113-09", "outcome": "已结", "note": "x"}]))
        self.assertTrue(any("20261113-09 不存在" in x for x in e))
        self.assertEqual(sum("没有去向" in x for x in e), 2)

    def test_conflict_found_without_inputs_path_too(self):
        d = good_doc()
        d["carried_over"] = [{"ref": "x-01", "outcome": "已结", "note": "a"}, {"ref": "x-01", "outcome": "搁置", "note": "b"}]
        self.assertTrue(any("去向冲突" in x for x in val.validate(d, None)))

    def test_cli_exits_nonzero(self):
        self.put("20261113", ["20261113-01"])
        d = good_doc()
        d["carried_over"] = [{"ref": "20261113-01", "outcome": "已结", "note": "条件已失效"},
                             {"ref": "20261113-01", "outcome": "搁置", "note": "当日没有新读数"}]
        cur = self.root / "20261116"; cur.mkdir()
        (cur / "inputs.json").write_text(json.dumps(PACK), encoding="utf-8")
        d["inputs_sha256"] = hashlib.sha256((cur / "inputs.json").read_bytes()).hexdigest()
        (cur / "records.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        rc, out = run_cli("self_recap_validate.py", cur / "records.json")
        self.assertEqual(rc, 1, out)
        self.assertIn("20261113-01 的去向冲突", out)
        d["carried_over"].pop()
        (cur / "records.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        rc, out = run_cli("self_recap_validate.py", cur / "records.json")
        self.assertEqual(rc, 0, out)


# V.V. 审的那份旧表头对照表（SHA-256 前缀 3beba9bf3ee4）：表头没有 blind、两侧校验值、opposite_review，
# 11 月 17 日一行有人工填的 opposite=0 与备注
OLD_HEADER = ("trade_date,kejian_rows,kejian_rows_no_theme,kejian_themes,self_records,self_records_no_theme,self_themes,"
              "overlap,only_kejian,only_self,overlap_list,only_kejian_list,only_self_list,opposite,opposite_note,note,computed_at")
OLD_NOTE_1117 = ("重合仅芯片一条：课件判芯片今日最强、资金偏国内制造（偏多），自复盘记观察（本地仅一天逆势、待确认），同向不同强度，不算相反；"
                 "课件独有的机器人（退潮观察）与 AI 算力（运营商集采）自复盘未出记录，无从比较方向")
OLD_TABLE = (OLD_HEADER + "\n"
             "20261116,11,5,5,7,1,6,4,1,2,AI算力/AI硬件/科技硬件；光模块/CPO/光通信/光纤；商业航天/卫星；机器人,券商/金融,"
             "半导体/芯片/半导体材料；电力/电网/算电协同/燃气轮机,,,,2026-11-17T09:25:41+00:00\n"
             "20261117,8,4,3,5,1,4,1,2,3,半导体/芯片/半导体材料,AI算力/AI硬件/科技硬件；机器人,"
             "光模块/CPO/光通信/光纤；商业航天/卫星；电力/电网/算电协同/燃气轮机,0," + OLD_NOTE_1117 + ",,2026-11-17T17:40:46+00:00\n")


class LegacyCompareTest(CompareTest):
    """旧表头的对照表与历史格式的记录：读得进来，人工结论逐字保留，没有绑定版本的显式标待复核。"""

    def setUp(self):
        super().setUp()
        self.root = Path(self.td.name) / "self_recap"
        self.root.mkdir()
        self.csv = self.root / "compare.csv"
        self.csv.write_text(OLD_TABLE, encoding="utf-8")
        for day, doc in (("20261116", dict(self.doc(["机器人"]), blind=False, blind_note="写之前看过")),
                         ("20261117", {"schema_version": 1, "trade_date": "20261117", "blind": True,   # 旧格式：没有 stage、prior 等
                                       "records": [{"id": "20261117-01", "theme": "机器人", "direction": "观察"},
                                                   {"id": "20261117-02", "theme": None, "direction": "观察"}]})):
            (self.root / day).mkdir()
            (self.root / day / "inputs.json").write_text(json.dumps(dict(PACK, trade_date=day)), encoding="utf-8")
            doc["inputs_sha256"] = hashlib.sha256((self.root / day / "inputs.json").read_bytes()).hexdigest()
            (self.root / day / "records.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        # 历史读取只认登记过校验值的原件
        self.legacy = {"20261117": hashlib.sha256((self.root / "20261117" / "records.json").read_bytes()).hexdigest()}

    def load(self, day):
        return cmp_.load_records(self.root / day / "records.json", day, self.legacy)

    def rows(self):
        return {r["trade_date"]: r for r in self.read(self.csv)}

    def test_old_table_fixture_is_the_one_reviewed(self):
        self.assertTrue(hashlib.sha256(OLD_TABLE.encode("utf-8")).hexdigest().startswith("3beba9bf3ee4"))

    def test_migrate_keeps_manual_text_and_flags_unbound(self):
        changes = cmp_.migrate(self.csv, self.root)
        r = self.rows()
        self.assertEqual(list(r["20261117"].keys()), cmp_.FIELDS)
        self.assertEqual((r["20261117"]["opposite"], r["20261117"]["opposite_note"]), ("0", OLD_NOTE_1117))   # 逐字
        self.assertEqual(r["20261117"]["opposite_review"], "待复核：填写时没有记下两侧版本")
        # 版本绑定没有依据：两组校验值都不填，不拿现在的版本冒充
        for k in ("opposite_self_sha256", "opposite_kejian_sha256", "self_sha256", "kejian_sha256"):
            self.assertEqual(r["20261117"][k], "", k)
        self.assertEqual((r["20261117"]["blind"], r["20261116"]["blind"]), ("是", "否"))   # 记录自己写明了才填
        self.assertEqual((r["20261116"]["opposite_review"], r["20261116"]["opposite"]), ("", ""))   # 没填过的不标
        self.assertEqual(r["20261117"]["computed_at"], "2026-11-17T17:40:46+00:00")       # 迁移不重算
        self.assertTrue(any(c["trade_date"] == "20261117" and c["column"] == "opposite_review" for c in changes))
        before = self.csv.read_bytes()
        self.assertEqual(cmp_.migrate(self.csv, self.root), [])                             # 再跑一遍不变
        self.assertEqual(self.csv.read_bytes(), before)

    def test_migrate_dry_run_and_blind_unknown(self):
        (self.root / "20261117" / "records.json").unlink()
        before = self.csv.read_bytes()
        self.assertTrue(cmp_.migrate(self.csv, self.root, dry_run=True))
        self.assertEqual(self.csv.read_bytes(), before)
        cmp_.migrate(self.csv, self.root)
        self.assertEqual(self.rows()["20261117"]["blind"], "")                              # 没有依据就留空

    def test_migrate_refuses_unknown_columns(self):
        self.csv.write_text(OLD_TABLE.replace("note,computed_at", "note,自定义列,computed_at", 1), encoding="utf-8")
        with self.assertRaises(cmp_.RecordsError):
            cmp_.migrate(self.csv, self.root)

    def test_legacy_record_reads_without_current_validation(self):
        doc, how = self.load("20261117")
        self.assertIn("历史记录（记录格式 1）", how)
        self.assertTrue(val.validate(doc, None))                                            # 现行校验确实不认它
        row = cmp_.compare(doc, self.db, "a" * 64, how)
        self.assertEqual((row["self_records"], row["self_themes"], row["blind"]), (2, 1, "是"))
        self.assertIn("未过现行校验", row["note"])
        with self.assertRaises(cmp_.RecordsError) as c:                                     # 交易日对不上照样拒
            cmp_.load_records(self.root / "20261117" / "records.json", "20261116", {"20261116": self.legacy["20261117"]})
        self.assertEqual(c.exception.reason, "DATE_MISMATCH")

    def test_legacy_path_only_for_registered_originals(self):
        # 独立复验（2026-12-04）：历史通道原先只看格式号与交易日，改过的原件、今天补写的旧日期都能进
        rec = self.root / "20261117" / "records.json"
        doc = json.loads(rec.read_text(encoding="utf-8"))
        doc["records"][0]["direction"] = "随便写"
        rec.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")                # 改过的历史原件
        with self.assertRaises(cmp_.RecordsError) as c:
            self.load("20261117")
        self.assertEqual(c.exception.reason, "RECORDS_INVALID")
        self.assertIn("不是登记的那一份", c.exception.errors[0])
        day = self.root / "20261118"; day.mkdir()                                            # 历史上没有的一期，今天补写
        (day / "records.json").write_text(json.dumps({"schema_version": 2, "trade_date": "20261118", "records": []}),
                                          encoding="utf-8")
        with self.assertRaises(cmp_.RecordsError):
            self.load("20261118")
        with self.assertRaises(cmp_.RecordsError):                                           # 缺省登记表里没有夹具
            cmp_.load_records(rec, "20261117")

    def test_registered_originals_match_the_files_on_disk(self):
        root = ROOT / "data" / "self_recap"
        self.assertEqual(len(cmp_.LEGACY_SHA256), 11)
        for day, sha in cmp_.LEGACY_SHA256.items():
            self.assertEqual(hashlib.sha256((root / day / "records.json").read_bytes()).hexdigest(), sha, day)
            doc, how = cmp_.load_records(root / day / "records.json", day)
            self.assertTrue(how and doc["schema_version"] in (1, 2))
        self.assertNotIn("20261116", cmp_.LEGACY_SHA256)                                     # 首期已是现行格式，走严格校验
        self.assertEqual(cmp_.load_records(root / "20261116" / "records.json", "20261116")[1], "")

    def test_legacy_record_with_bad_theme_is_invalid_not_a_crash(self):
        rec = self.root / "20261117" / "records.json"
        doc = json.loads(rec.read_text(encoding="utf-8"))
        doc["records"][0]["theme"] = ["机器人"]
        rec.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(cmp_.RecordsError) as c:
            cmp_.load_records(rec, "20261117", {"20261117": hashlib.sha256(rec.read_bytes()).hexdigest()})
        self.assertEqual(c.exception.reason, "RECORDS_INVALID")

    def test_migrate_binds_rows_that_already_carry_versions(self):
        # 生产表实际走的分支：行里已记着两侧版本、人工结论没挂待复核 → 结论所对的版本取这一行记着的
        row = dict({k: "" for k in cmp_.FIELDS}, trade_date="20261119", opposite="0", opposite_note="没有相反的",
                   self_sha256="d" * 64, kejian_sha256="e" * 64, blind="是")
        fields = [f for f in cmp_.FIELDS if not f.startswith("opposite_") or f in ("opposite_note", "opposite_review")]
        self.write(self.csv, [row], fields)
        cmp_.migrate(self.csv, self.root)
        r = self.rows()["20261119"]
        self.assertEqual((r["opposite_self_sha256"], r["opposite_kejian_sha256"], r["opposite_review"]),
                         ("d" * 64, "e" * 64, ""))
        self.assertEqual((r["opposite"], r["opposite_note"]), ("0", "没有相反的"))

    def test_new_dates_cannot_use_the_legacy_path(self):
        day = self.root / "20261204"; day.mkdir()
        doc = dict(good_doc(), schema_version=2, trade_date="20261204", observed_at="2026-12-04T08:00:00+00:00")
        (day / "records.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(cmp_.RecordsError) as c:
            cmp_.load_records(day / "records.json", "20261204", self.legacy)
        self.assertEqual(c.exception.reason, "RECORDS_INVALID")
        self.assertTrue(any("schema_version" in x for x in c.exception.errors))

    def rerun(self, day, sha):
        doc, how = self.load(day)
        return cmp_.upsert(self.csv, cmp_.compare(doc, self.db, sha, how))

    def test_rerun_on_old_table_without_migrating_first(self):
        # 不先迁移、直接对旧表重跑 11 月 17 日：一行，人工内容逐字保留，待复核
        self.assertEqual(self.rerun("20261117", "a" * 64), 2)
        r = self.rows()["20261117"]
        self.assertEqual((r["opposite"], r["opposite_note"], r["opposite_review"]),
                         ("0", OLD_NOTE_1117, "待复核：填写时没有记下两侧版本"))
        self.assertEqual((r["self_sha256"], r["opposite_self_sha256"]), ("a" * 64, ""))     # 现版本与所对版本各归各

    def test_rerun_is_stable_and_one_row_per_day(self):
        cmp_.migrate(self.csv, self.root)
        for _ in range(3):
            self.assertEqual(self.rerun("20261117", "a" * 64), 2)
            self.rerun("20261116", "b" * 64)
        r = self.rows()
        self.assertEqual(sorted(r), ["20261116", "20261117"])
        self.assertEqual((r["20261117"]["opposite"], r["20261117"]["opposite_note"], r["20261117"]["opposite_review"],
                          r["20261117"]["opposite_self_sha256"]),
                         ("0", OLD_NOTE_1117, "待复核：填写时没有记下两侧版本", ""))

    def test_one_side_changes_after_review(self):
        cmp_.migrate(self.csv, self.root)
        self.rerun("20261117", "a" * 64)
        # 审核的人重读后清掉待复核：结论从此对着这一行现记的两侧版本
        rows = self.read(self.csv)
        for x in rows:
            if x["trade_date"] == "20261117":
                x["opposite_review"] = ""
        self.write(self.csv, rows)
        self.rerun("20261117", "a" * 64)
        r = self.rows()["20261117"]
        self.assertEqual((r["opposite_review"], r["opposite_self_sha256"]), ("", "a" * 64))
        self.assertEqual(r["opposite_kejian_sha256"], r["kejian_sha256"])
        # 只有自复盘一侧变了
        self.rerun("20261117", "c" * 64)
        r = self.rows()["20261117"]
        self.assertEqual((r["opposite"], r["opposite_note"]), ("0", OLD_NOTE_1117))
        self.assertEqual(r["opposite_review"], "待复核：填写后自复盘记录变过")
        self.assertEqual((r["self_sha256"], r["opposite_self_sha256"]), ("c" * 64, "a" * 64))
        self.rerun("20261117", "c" * 64)                                                   # 再跑，标记与所对版本都不动
        r = self.rows()["20261117"]
        self.assertEqual((r["opposite_review"], r["opposite_self_sha256"]), ("待复核：填写后自复盘记录变过", "a" * 64))
        # 只有课件一侧变了
        self.rerun("20261116", "b" * 64)
        rows = self.read(self.csv)
        for x in rows:
            if x["trade_date"] == "20261116":
                x["opposite"], x["opposite_note"] = "1", "机器人：方向相反"
        self.write(self.csv, rows)
        self.rerun("20261116", "b" * 64)
        self.assertEqual(self.rows()["20261116"]["opposite_review"], "")
        c = sqlite3.connect(self.db)
        c.execute("UPDATE industry_signals SET signal_content='改过的正文' WHERE date='2026-11-16' AND etf_anchor='光伏'")
        c.commit(); c.close()
        self.rerun("20261116", "b" * 64)
        r = self.rows()["20261116"]
        self.assertEqual((r["opposite"], r["opposite_note"], r["opposite_review"]),
                         ("1", "机器人：方向相反", "待复核：填写后课件信号变过"))

    def test_cli_migrate_on_copy(self):
        rc, out = run_cli("self_recap_compare.py", "--migrate", "--out-root", self.root)
        self.assertEqual(rc, 0, out)
        self.assertEqual(json.loads(out)["status"], "ok")
        self.assertEqual(self.rows()["20261117"]["opposite_review"], "待复核：填写时没有记下两侧版本")
        rc, out = run_cli("self_recap_compare.py", "--out-root", self.root)
        self.assertEqual(rc, 2, out)


class StaticTest(unittest.TestCase):
    LESSON_TABLES = re.compile(r"industry_signals|dim[1234]p?_|recap_daily|recap_guide|recap_summary|processed_kejian|"
                               r"hot_sectors|information_gap|cycle_comparison|recap\.db|RECAP_DB")

    def test_inputs_and_validator_never_query_lesson_tables(self):
        src = (ROOT / "tools" / "self_recap_inputs.py").read_text(encoding="utf-8")
        sqls = re.findall(r'"(SELECT[^"]*)"', src)
        self.assertTrue(sqls)
        for s in sqls:
            self.assertIsNone(self.LESSON_TABLES.search(s), s)
        self.assertNotIn("RECAP_DB", src)                        # 输入包脚本不碰复盘库
        vsrc = (ROOT / "tools" / "self_recap_validate.py").read_text(encoding="utf-8")
        self.assertNotIn("sqlite3", vsrc)                        # 校验器不连任何库

    def test_compare_reads_only_industry_signals(self):
        src = (ROOT / "tools" / "self_recap_compare.py").read_text(encoding="utf-8")
        froms = set(re.findall(r"FROM (\w+)", src))
        self.assertEqual(froms, {"industry_signals"})


if __name__ == "__main__":
    unittest.main(verbosity=1)
