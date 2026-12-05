#!/usr/bin/env python3
"""自复盘 · 记录校验器（PRD「烛照九阴自复盘取代课件」R3、N1、N2、X1 · 2026-11-17）

校验 data/self_recap/<交易日>/records.json。任何一条不过，退出码 1，不落任何东西。

管四件事：
  1. 每条记录字段齐全，取值在词表内；
  2. 日期、时刻、数值是真的：交易日是真实日期，写记录的时刻带时区且不早于当日 A 股收盘，
     每条证据按来源的时区与收盘时刻算出最早可得时点，不晚于写记录的时刻；A 股收盘后才可得的证据
     要标「盘后跟踪」，不作当日方向依据；数值不是 NaN 或无穷大；记录绑定的输入包是同一交易日的那一份，
     且生成时刻不晚于写记录的时刻；
  2b. 上一期的每条记录有且只有一个去向；
  3. 证据只来自独立来源：行情库的行情表、同目录输入包、网址，不指向课件、课件派生表、复盘库；
  4. 已裁定舍弃的东西（均线闸门、成数与仓位百分比、成交额阈值、固定天数止损、课件周期与涨停类依据）
     不出现在记录的任何文字里——包括证据的备注、local_only、no_change_note。

方向词只有四个：可加、宜减、不动、观察。没有幅度。

边界：第 4 项按字面拦常见写法，拦不住所有改写。校验通过只说明格式与来源合规，
不说明证据足以支撑判断；那一步要人读。（V.V. 2026-11-17 复核 · EAL 工作日志）

2026-12-04 按 V.V.《差额复核返修清单》（2026-11-18）改：去掉「只有日期的证据放宽一天」，
改为按来源时区与实际可得时点比较；输入包生成时刻进绑定；承接逐项查冲突。记录格式升为 3。
"""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import argparse, datetime, hashlib, json, math, re, unicodedata
from pathlib import Path
from zoneinfo import ZoneInfo

SCHEMA_VERSION = 3          # 3：证据按来源可得时点核、盘后跟踪证据要标明、承接一对一（2026-12-04）
LEGACY_SCHEMAS = {1, 2}     # 1 是 2026-11-17 复核前的写法，2 是 2026-11-17 至 12-03 的写法；本版都不校验
INPUT_SCHEMAS = {1, 2, 3}
SESSIONS = {"盘后"}
CARDS = {"卡一", "卡二", "卡三", "卡四", "卡五", "卡六", "卡七"}
# 锚相对对象的关系。「本地确认」是流程里的一步（local_confirmation 字段），不是锚的角色
ROLES = {"同向印证", "温度计", "反向或替代", "事件或预期"}
DIRECTIONS = {"可加", "宜减", "不动", "观察"}
CONFIRM = {"已确认", "未确认", "待确认"}
EVIDENCE_KINDS = {"market_data", "eal", "yuantu", "url", "inputs"}
BODY_READ = {"已读正文", "仅标题"}
UNKNOWN = "未核"
# 传导链与商业暴露核到什么程度。「不适用」只给温度计：它与对象没有直接商业关系
TRANSMISSION = {"已核", "部分已核", "未核", "不适用"}
# 完备度。锚跟随技能还有第三档「具备执行条件」，要入场价格、仓位依据与账户约束，
# Doctor 裁定自复盘只提示方向，所以这里没有那一档
STAGES = {"观察", "条件草案"}
CARRY_OUTCOMES = {"已结", "搁置"}
# 证据相对 A 股当日收盘的位置。不写等于「收盘前可得」；收盘后才可得的必须写「盘后跟踪」
PHASES = {"收盘前可得", "盘后跟踪"}

# ── 证据来源登记表 ──────────────────────────────────────────────────────────
# 「最早可得时点」是从证据的来源推出来的，所以来源只认登记在册的写法：表、代码、路径逐段按白名单核，
# 认不出的一律报错，不猜。2026-12-04 三轮独立复验表明，先放行再拦「常见的错写法」拦不住。
_SH, _NY, _SEOUL = ZoneInfo("Asia/Shanghai"), ZoneInfo("America/New_York"), ZoneInfo("Asia/Seoul")
_A_CLOSE = datetime.time(15, 0)
_US_CLOSE = datetime.time(16, 0)
_A_CODE = r"[0-9]{6}\.(?:SH|SZ|BJ)"
_US_CODE = r"[A-Z]{1,6}(?:[.\-][A-Z]{1,2})?"
# 表 → (代码写法；None 表示不带代码, 时区, 时点规则)
#   "close"  当日收盘即可得（收盘语义的行情）
#   "after"  当日的数要到当地当日结束之后才有，具体几点说不准（两融、流动性、宏观、北向、国债收益率）
#   "known"  事先就公布的（交易日历）
_TABLES = {
    "daily_market":           (None, _SH, "close"),
    "market_amount_daily":    (None, _SH, "close"),
    "theme_etf_daily":        (_A_CODE + r"(?:\+" + _A_CODE + r")*", _SH, "close"),
    "cn_index_daily":         (_A_CODE, _SH, "close"),
    "stock_daily":            (_A_CODE + r"|ALL", _SH, "close"),
    "us_anchor_daily":        (_US_CODE, _NY, "close"),
    "intl_index_daily":       (r"[A-Z0-9_]+", None, None),          # 逐个代码另查 _INTL
    "north_flow":             (None, _SH, "after"),
    "margin_daily":           (None, _SH, "after"),
    "margin_guarantee_ratio": (None, _SH, "after"),
    # 下面三张表的代码是序列名，逐个登记（与库里实有的序列对齐，有测试守着）：只按字符集核的话，
    # 序列名里可以藏别的东西（第四轮独立复验）
    "cn_liquidity_daily":     ("|".join(("cgb_1y", "dr001", "dr007", "etf_count", "etf_net_creation", "fdr001", "fdr007",
                                         "govbond_fetch_ok", "govbond_settle_local", "govbond_settle_treasury",
                                         "margin_buy", "ncd_aaa_1y", "omo_rr_14d", "omo_rr_7d", "omo_rr_on", "rr_rate_7d",
                                         "rr_rate_on", "tax_deadline", "usdcnh_spot", "usdcny_mid", "usdcny_swap_1y")),
                               _SH, "after"),
    "cn_macro_monthly":       ("cpi_yoy|m1_yoy|m2_yoy|ppi_yoy|sf_inc_month|sf_stock_yoy", _SH, "after"),   # 日期写发布日
    "fred_ust_daily":         ("DFII10|THREEFYTP10", _NY, "after"),
    "trade_cal":              (None, _SH, "known"),
}
# intl_index_daily 的代码逐个登记（与 scripts/fetch_intl_index.py 的 INDICES、fetch_kr_stocks.py 对齐，有测试守着）。
# "snapshot"：期货、收益率是取数时点快照，日期说明不了几点取的；标的日期按纽约算，最早也要等到纽约那一天开始
_INTL = {c: (_NY, "close") for c in ("NASDAQ", "NVDA", "AVGO", "LITE", "SPCX", "SOX", "GOOG", "MU", "COHR", "CRWV", "ANT",
                                    "KR_PROXY")}                    # KR_PROXY 是在美国上市的韩国 ETF
_INTL.update({c: (_SEOUL, "close") for c in ("KR_HYNIX", "KR_SAMSUNG")})
_INTL.update({c: (_NY, "snapshot") for c in ("JP_FUT", "BRENT")})
# 收益率指数只在纽约白天有读数：当日行最早也要等纽约开盘，必在 A 股当日收盘之后
_INTL.update({c: (_NY, "snapshot_day") for c in ("US10Y", "US30Y")})
_CLOSE_TIME = {_SH: _A_CLOSE, _NY: _US_CLOSE, _SEOUL: datetime.time(15, 30)}
_MD_REF = re.compile(r"market_data\.db:([a-z_]+)(?::([^:\s]+))?:(\d{8})")
_INPUTS_LOCAL = re.compile(r"inputs\.json:local\.(?:market|windows|themes\[([^\[\]\s]+)\])")
_INPUTS_EXTERNAL = re.compile(r"inputs\.json:external(?:[.\[]\S*)?")
_OTHER_REF = {"eal": re.compile(r"eal:\S.*"), "yuantu": re.compile(r"yuantu:\S.*")}

# 行情库里可以当证据引用的表。涨停名单、新股表不在内
MARKET_TABLES = {"daily_market", "theme_etf_daily", "us_anchor_daily", "intl_index_daily", "cn_index_daily",
                 "market_amount_daily", "stock_daily", "fred_ust_daily", "cn_liquidity_daily",
                 "cn_macro_monthly", "margin_daily", "margin_guarantee_ratio", "north_flow", "trade_cal"}

# 任何文字都不得指向课件、课件派生表或复盘库（复盘库里的表都在课件线上，见 docs/2026-11-17-课件依赖清单.md）
LESSON_REFS = re.compile(
    r"recap\.db|industry_signals|dim[1234]p?_|recap_daily|recap_guide|recap_summary|processed_kejian|"
    r"hot_sectors|information_gap|cycle_comparison|cycle_quant|bt_xiaobao|xiaobao_echo|stock_tracking|"
    r"raw-recap|课件|小鲍|xiaobao|xb-[0-9a-f]{6}")

_N = r"(?:\d+(?:\.\d+)?|[一二两三四五六七八九十半]+)"
_SEP = r"[^，。；,;]"
_CMP = r"(?:低于|高于|不足|超过|跌破|突破|站上|站稳|小于|大于|达到|回到|降到|升到|[<>≤≥])"
_EXIT = r"(?:止损|止盈|退出|离场|清仓|出局|则撤|就撤|则退|就退|即撤|即退)"
# 已舍弃的写法。匹配前先把全角转半角、转小写、去掉空白
_BANNED_COMMON = [
    r"ma-?60|60日|六十日|60天线|均线|年线|半年线|季线",                                  # 均线闸门
    _N + r"成(?!交|本|为|立|熟|功|长|果|员|分|品|都)|半仓|满仓|空仓|重仓|轻仓",          # 成数
    r"仓位" + _SEP + r"{0,10}\d+(?:\.\d+)?%|\d+(?:\.\d+)?%" + _SEP + r"{0,6}仓位|[加减]仓(?:到|至)?" + _N,   # 仓位百分比
    # 固定天数止损。「下一交易日」「当日」「11月16日」这类不是天数；「20日超额」「5日涨幅」是读数窗口
    r"(?<![\d.一二两三四五六七八九十半下前上同当次每第月])" + _N + r"个?(?:交易)?[日天](?!超额|涨|跌|累计|窗口|收益|均|线|前|新高|新低|的)"
    r"(?:内|之内|以内)?" + _SEP + r"{0,10}" + _EXIT,
    r"(?<![\d.一二两三四五六七八九十半下前上同当次每第月])" + _N + r"个?(?:交易)?[日天](?:内|之内|以内)?(?:不涨|不跌|未涨|没涨|不反弹|不修复|不收回|收不回|不创新高)",
    r"三日|三天|五天",
    r"连板|涨停|跌停|封板|封单|打板|炸板|情绪周期|掉期",
]
# 成交额阈值：判断文字里不得出现；证据里可以如实记成交额的数字与前后比较
_BANNED_AMOUNT = [
    r"(?:成交额|成交量|量能|两市成交)" + _SEP + r"{0,16}" + _CMP,
    _CMP + _SEP + r"{0,8}\d[\d.]*万?亿",
    r"万亿",
]
BANNED = re.compile("|".join(_BANNED_COMMON + _BANNED_AMOUNT))
BANNED_IN_EVIDENCE = re.compile("|".join(_BANNED_COMMON))

TOP_FIELDS = ("schema_version", "trade_date", "observed_at", "session", "inputs_sha256", "blind", "records")
RECORD_FIELDS = ("id", "object", "main_issue", "anchor", "evidence", "transmission", "change", "direction",
                 "stage", "local_confirmation", "priced_in", "invalidation", "next_check", "prior")
# 这些键的值是引用或时间，不查舍弃词（课件引用照查）
_REF_KEYS = {"ref", "asof", "first_public_at", "inputs_sha256", "observed_at", "trade_date"}
# 盲写说明里要提到课件（「在看课件之前写成」），这一处不查课件引用
_LESSON_EXEMPT_KEYS = {"blind_note"}


def _norm(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s)).lower()


def _walk(x, path="doc", key=None):
    """逐个给出 (路径, 所在键, 值)，值为字符串或数值。"""
    if isinstance(x, dict):
        for k, v in x.items():
            yield from _walk(v, f"{path}.{k}", k)
    elif isinstance(x, list):
        for i, v in enumerate(x):
            yield from _walk(v, f"{path}[{i}]", key)
    else:
        yield path, key, x


def _parse_when(s):
    """日期或时刻 → (date, datetime 或 None)。认 YYYYMMDD、YYYY-MM-DD、带时区的 ISO 时刻。认不出返回 None。"""
    if not isinstance(s, str):
        return None
    s = s.strip()
    try:
        if re.fullmatch(r"\d{8}", s):
            return datetime.datetime.strptime(s, "%Y%m%d").date(), None
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            return datetime.date.fromisoformat(s), None
        t = datetime.datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s)
    except ValueError:
        return None
    if t.tzinfo is None:
        return None
    return t.astimezone(datetime.timezone.utc).date(), t


def a_close(trade_date):
    """A 股 trade_date（date）当日收盘的时刻。"""
    return datetime.datetime.combine(trade_date, _A_CLOSE, _SH)


def _fmt(t):
    return t.astimezone(_SH).strftime("%Y-%m-%d %H:%M 北京时间")


def _plain(s):
    """去掉全角、大小写、空白与不可见字符之后的文字，用来认「换了写法的同一个词」。"""
    s = unicodedata.normalize("NFKC", s)
    return "".join(ch for ch in s if unicodedata.category(ch) not in ("Cf", "Cc", "Zs", "Zl", "Zp")).lower()


def source_of(e, td=None, pack=None, pack_obs=None):
    """认出一条证据的来源。返回 (错误列表, 下限时刻或 None, 时点是否确知, 说明)。
    下限：这条证据不可能早于它被看到的时刻。确知＝来源有明确的收盘时刻，下限就是可得时点；
    不确知＝只知道不早于下限，具体要写作者用 available_at 写明，否则按最保守的算。
    td 为交易日（date），pack 为已解析的输入包，pack_obs 为它的生成时刻。"""
    kind, ref = e.get("kind"), e.get("ref")
    when = _parse_when(e.get("asof"))
    if not isinstance(ref, str) or when is None:
        return [], None, False, ""
    d, t = when
    if kind == "market_data":
        m = _MD_REF.fullmatch(ref)
        rule = _TABLES.get(m.group(1)) if m else None
        rd = _parse_when(m.group(3)) if m else None
        if not m or rule is None or rd is None:
            return [".ref: kind=market_data 时须写成 market_data.db:<行情表>:<代码>:<YYYYMMDD>，末段是真实日期、"
                    f"后面不再跟别的，表须在登记表内（{sorted(_TABLES)}）"], None, False, ""
        table, code = m.group(1), m.group(2)
        pat, tz, mode = rule
        errs = []
        if pat is None and code is not None:
            errs.append(f".ref: {table} 一天只有一行，不带代码，写成 market_data.db:{table}:<YYYYMMDD>")
        elif pat is not None and (code is None or not re.fullmatch(pat, code)):
            errs.append(f".ref: {table} 的代码写法不对（{code}）——照库里的写法抄，区分大小写")
        elif table == "intl_index_daily":
            if code not in _INTL:
                errs.append(f".ref: 不认识的代码 {code}——intl_index_daily 的代码逐个登记在校验器的 _INTL 里，"
                            "新加的先登记它的时区与是否收盘语义")
            else:
                tz, mode = _INTL[code]
        if t is not None:
            errs.append(".asof: 行情证据的 asof 只写日期，与 ref 末段一致；实际读到它的时刻写在 available_at")
        elif rd[0] != d:
            errs.append(f".asof: 与 ref 里写的日期 {rd[0]:%Y%m%d} 不一致")
        if errs:
            return errs, None, False, ""
        day = rd[0]
        if mode == "close":
            return [], datetime.datetime.combine(day, _CLOSE_TIME[tz], tz), True, "来源收盘时刻"
        if mode in ("snapshot", "snapshot_day"):
            start = datetime.time(9, 30) if mode == "snapshot_day" else datetime.time(0)
            return [], datetime.datetime.combine(day, start, tz), False, "取数时点快照，几点取的说不准"
        if mode == "after":
            return [], datetime.datetime.combine(day + datetime.timedelta(days=1), datetime.time(0), tz), False, \
                "这张表当日的数要到当日结束之后才有，几点说不准"
        return [], None, True, "事先公布"
    if kind == "inputs":
        m = _INPUTS_LOCAL.fullmatch(ref)
        if m:
            errs = []
            if t is not None or (td is not None and d != td):
                errs.append(".asof: local 块是交易日当天收盘的口径，asof 只写交易日那一天的日期")
            if m.group(1) is not None and isinstance(pack, dict):
                names = {x.get("theme") for x in (pack.get("local") or {}).get("themes") or [] if isinstance(x, dict)}
                if m.group(1) not in names:
                    errs.append(f".ref: 输入包的 local.themes 里没有「{m.group(1)}」")
            return errs, datetime.datetime.combine(d, _A_CLOSE, _SH), True, "local 块是 A 股当日收盘口径"
        if _INPUTS_EXTERNAL.fullmatch(ref):
            errs = []
            if pack_obs is not None and t is None and \
                    datetime.datetime.combine(d, datetime.time(0), datetime.timezone.utc) - datetime.timedelta(hours=14) > pack_obs:
                errs.append(".asof: 晚于输入包的生成时刻，输入包里不可能有这一天的数")
            if pack_obs is not None:      # 至少晚于收盘一秒：external 一律是盘后
                floor = pack_obs if td is None else max(pack_obs, a_close(td) + datetime.timedelta(seconds=1))
                return errs, floor, True, "external 块是输入包生成时刻的最新行"
            return errs, None, False, "external 块（没有输入包可核，按最保守的算）"
        return [".ref: kind=inputs 时只认 inputs.json:local.market、inputs.json:local.windows、"
                "inputs.json:local.themes[<主线名>]、inputs.json:external…"], None, False, ""
    # 网址、EAL、渊图：来源时点本来就说不准，写作者用 asof 的时刻或 available_at 写明。
    # 但它们不能拿来装行情库或输入包的读数——那两类的时点是登记表管的
    errs = []
    if kind in _OTHER_REF and not _OTHER_REF[kind].fullmatch(ref):
        errs.append(f".ref: kind={kind} 时须写成 {kind}:<能找回原件的路径或编号>")
    plain = _plain(ref)
    if any(w in plain for w in ("market_data", "marketdata", "inputs.json", "inputsjson", "行情库", "输入包")) \
            or any(tname in plain for tname in _TABLES):
        errs.append(".kind: ref 指向行情库或输入包（或提到了行情表名）时，kind 要写 market_data 或 inputs，不能换成别的 kind")
    return errs, None, False, "来源可得时点不明"


def evidence_available(e, td=None, pack=None, pack_obs=None):
    """这条证据最早什么时候可能被看到。返回 (时刻, 是否确知, 说明)；来源认不出或 asof 认不出返回 None。
    时点确知的来源：就是下限，asof 或 available_at 写得再早也盖不掉。
    不确知的来源：用 asof 的时刻或 available_at（不得早于下限）；都没有，就按「该日在地球上最后结束的
    地方也已结束」计，即次日 12:00 协调世界时。"""
    when = _parse_when(e.get("asof"))
    errs, floor, sure, why = source_of(e, td, pack, pack_obs)
    if when is None or errs:
        return None
    d, t = when
    if sure:
        if floor is None:                               # 事先公布的
            return datetime.datetime.combine(d, datetime.time(0), datetime.timezone.utc) - datetime.timedelta(days=366), True, why
        return floor, True, why
    av = _parse_when(e.get("available_at")) if e.get("available_at") is not None else None
    stated, how = (t, "asof 带时刻") if t is not None else \
                  ((av[1], "available_at") if av is not None and av[1] is not None else (None, ""))
    if stated is not None:
        return (stated, True, how) if floor is None or stated >= floor else (floor, True, why)
    end = datetime.datetime.combine(d + datetime.timedelta(days=1), datetime.time(12, 0), datetime.timezone.utc)
    if floor is not None and floor > end:
        end = floor
    return end, False, f"只有日期，{why or '来源可得时点不明'}，按该日结束计"


def _load_json_strict(text):
    def bad(c):
        raise ValueError(f"数值 {c} 不是有限数")
    return json.loads(text, parse_constant=bad)


def previous_period(root, trade_date):
    """root 下早于 trade_date、离它最近、且有 records.json 的那一期。返回 (日期, 该期记录 id 的集合)；没有则 (None, set())。
    只读 id，不管那一期是哪个版本的格式。"""
    root = Path(root)
    days = sorted((d.name for d in root.iterdir() if d.is_dir() and re.fullmatch(r"\d{8}", d.name)
                   and d.name < str(trade_date) and (d / "records.json").is_file()), reverse=True) if root.is_dir() else []
    for day in days:
        try:
            doc = json.loads((root / day / "records.json").read_text(encoding="utf-8"))
            return day, {str(r["id"]) for r in doc.get("records", []) if isinstance(r, dict) and r.get("id")}
        except (ValueError, OSError, TypeError):
            return day, None          # 上一期读不出来：交给调用方报错，不往更早找
    return None, set()


def _check_carry_conflicts(doc, recs, errs):
    """一个上一期 id 只能有一个去向。逐项查，不先聚合成集合：
    聚合以后，同一个 id 列两次（同状态或互斥状态）、被两条记录重复承接，都看不出来。"""
    uses = {}
    for i, r in enumerate(recs):
        if isinstance(r, dict) and isinstance(r.get("prior"), dict) and r["prior"].get("ref"):
            uses.setdefault(str(r["prior"]["ref"]), []).append((f"records[{i}]({r.get('id')}).prior.ref", "接续"))
    co = doc.get("carried_over")
    for j, c in enumerate(co if isinstance(co, list) else []):
        if isinstance(c, dict) and c.get("ref"):
            uses.setdefault(str(c["ref"]), []).append((f"doc.carried_over[{j}]", str(c.get("outcome"))))
    for ref, u in sorted(uses.items()):
        if len(u) < 2:
            continue
        outs = [o for _, o in u]
        n_link = outs.count("接续")
        closed = [o for o in outs if o != "接续"]
        why = []
        if n_link > 1:
            why.append(f"被 {n_link} 条记录重复承接")
        if n_link and closed:
            why.append("已被本期记录接上，不要再列为已结或搁置")
        if len(closed) > 1:
            why.append("在 carried_over 里" + ("重复列出同一去向" if len(set(closed)) == 1 else "列了互斥的去向"))
        errs.append(f"doc.carried_over: 上一期记录 {ref} 的去向冲突（{'；'.join(why)}）——"
                    + "，".join(f"{p}＝{o}" for p, o in u) + "；一条上一期记录只能有一个去向")


def _check_carry(doc, recs, root, errs):
    """上一期的每条记录都要有去向：被本期某条记录的 prior.ref 接上，或写进顶层 carried_over。"""
    day, prev_ids = previous_period(root, doc["trade_date"])
    refs = {str(r["prior"]["ref"]) for r in recs
            if isinstance(r, dict) and isinstance(r.get("prior"), dict) and r["prior"].get("ref")}
    carried = {str(c["ref"]) for c in doc.get("carried_over") or [] if isinstance(c, dict) and c.get("ref")}
    if prev_ids is None:
        errs.append(f"doc: 上一期 {day} 的记录读不出来，无法核对承接")
        return
    for x in sorted((refs | carried) - prev_ids):
        errs.append(f"doc: 引用的上一期记录 {x} 不存在" + (f"（上一期是 {day}）" if day else "（没有上一期）"))
    for x in sorted(prev_ids - refs - carried):
        errs.append(f"doc: 上一期 {day} 的记录 {x} 没有去向——用某条记录的 prior.ref 接上，或写进 carried_over")


def validate(doc, themes=None, inputs_path=None):
    """返回错误列表；空列表即通过。themes 为允许的主线名集合（None 则不查）。
    给了 inputs_path 时，还会到它上一级目录里找上一期记录，核对承接。"""
    try:
        return _validate(doc, themes, inputs_path)
    except (TypeError, AttributeError, KeyError, OverflowError, ValueError, RecursionError) as e:
        # 应为文字或对象的字段写成了别的类型，或日期超出历法范围：算校验不过，不让程序崩掉
        return [f"doc: 有字段的类型或取值不对，校验无法继续（{type(e).__name__}: {e}）——"
                "对照 docs/自复盘-记录写法.md 的字段表检查"]


def _validate(doc, themes, inputs_path):
    errs = []
    if not isinstance(doc, dict):
        return ["doc: 须为对象"]
    for k in TOP_FIELDS:
        if k not in doc:
            errs.append(f"doc: 缺字段 {k}")
    if errs:
        return errs
    if type(doc["schema_version"]) is not int or doc["schema_version"] != SCHEMA_VERSION:
        old = ("；1、2 是历史格式，原件不改、不按本版校验"
               if not isinstance(doc["schema_version"], bool) and doc["schema_version"] in LEGACY_SCHEMAS else "")
        return [f"doc.schema_version: 本校验器只认 {SCHEMA_VERSION}（见 docs/自复盘-记录写法.md）{old}"]
    if doc["session"] not in SESSIONS:
        errs.append(f"doc.session: 须为 {sorted(SESSIONS)} 之一")
    if not isinstance(doc["blind"], bool):
        errs.append("doc.blind: 须为 true 或 false（是否在看课件之前写成）")
    elif doc["blind"] is False and not str(doc.get("blind_note", "")).strip():
        errs.append("doc.blind_note: 非盲写时必须说明原因")
    td = _parse_when(doc["trade_date"]) if re.fullmatch(r"\d{8}", str(doc["trade_date"])) else None
    if td is None:
        errs.append("doc.trade_date: 须为真实日期，写成 YYYYMMDD")
    obs = _parse_when(doc["observed_at"])
    if obs is None or obs[1] is None:
        errs.append("doc.observed_at: 须为带时区的时刻，如 2026-11-17T08:00:00+00:00")
        obs = None
    elif td is not None and obs[1] < a_close(td[0]):
        errs.append("doc.observed_at: 早于交易日 A 股收盘（15:00 北京时间），盘后记录不可能在收盘之前写成")
    cut = a_close(td[0]) if td is not None else None
    pack_obs = pack = None
    for path, key, v in _walk(doc):
        if isinstance(v, float) and not math.isfinite(v):
            errs.append(f"{path}: 数值不是有限数")
    if inputs_path is not None:
        p = Path(inputs_path)
        if not p.is_file():
            errs.append(f"doc.inputs_sha256: 找不到输入包 {p}")
        else:
            raw = p.read_bytes()
            if hashlib.sha256(raw).hexdigest() != doc["inputs_sha256"]:
                errs.append("doc.inputs_sha256: 与同目录输入包的校验值不符")
            else:
                try:
                    pack = _load_json_strict(raw.decode("utf-8"))
                    if not isinstance(pack, dict):
                        errs.append("doc.inputs_sha256: 绑定的文件不是自复盘输入包")
                        pack = None
                except (ValueError, UnicodeDecodeError) as e:
                    errs.append(f"doc.inputs_sha256: 输入包读不出来（{e}）")
                if pack is not None:
                    if not isinstance(pack, dict) or pack.get("kind") != "self_recap_inputs":
                        errs.append("doc.inputs_sha256: 绑定的文件不是自复盘输入包")
                    elif pack.get("schema_version") not in INPUT_SCHEMAS:
                        errs.append(f"doc.inputs_sha256: 输入包的 schema_version 不在 {sorted(INPUT_SCHEMAS)} 内")
                    elif str(pack.get("trade_date")) != str(doc["trade_date"]):
                        errs.append(f"doc.trade_date: 与输入包的交易日 {pack.get('trade_date')} 不一致")
                    else:
                        # 交易日和校验值都对得上，还要核生成时刻：记录不可能写在它所绑定的输入包生成之前
                        po = _parse_when(pack.get("observed_at_utc"))
                        if po is None or po[1] is None:
                            errs.append("doc.inputs_sha256: 输入包没有带时区的 observed_at_utc，无从核对它的生成时刻")
                        else:
                            pack_obs = po[1]
                            if cut is not None and pack_obs < cut:
                                errs.append("doc.inputs_sha256: 输入包生成于交易日 A 股收盘之前，不是这一期盘后的输入包")
                            if obs is not None and pack_obs > obs[1]:
                                errs.append(f"doc.observed_at: 早于所绑定输入包的生成时刻（inputs.json:observed_at_utc="
                                            f"{pack.get('observed_at_utc')}），记录不可能在输入包生成之前写成")
    recs = doc["records"]
    if not isinstance(recs, list):
        return errs + ["doc.records: 须为列表"]
    co = doc.get("carried_over", [])
    if not isinstance(co, list):
        errs.append("doc.carried_over: 须为列表")
    else:
        for i, c in enumerate(co):
            if (not isinstance(c, dict) or not c.get("ref") or c.get("outcome") not in CARRY_OUTCOMES
                    or not str(c.get("note", "")).strip()):
                errs.append(f"doc.carried_over[{i}]: 须含 ref、outcome（{sorted(CARRY_OUTCOMES)}）与 note")
    _check_carry_conflicts(doc, recs, errs)
    if inputs_path is not None and td is not None:
        _check_carry(doc, recs, Path(inputs_path).parent.parent, errs)
    if not recs and not str(doc.get("no_change_note", "")).strip():
        errs.append("doc: 没有记录时必须写 no_change_note，说明当日为何无变化")

    # 课件引用与舍弃词：整份文件的每一段文字都查，不留旁路
    for path, key, v in _walk(doc):
        if not isinstance(v, str) or not v:
            continue
        n = _norm(v)
        if key not in _LESSON_EXEMPT_KEYS and LESSON_REFS.search(n):
            errs.append(f"{path}: 指向了课件、课件派生表或复盘库")
        if key in _REF_KEYS:
            continue
        m = (BANNED_IN_EVIDENCE if ".evidence[" in path else BANNED).search(n)
        if m:
            errs.append(f"{path}: 出现已舍弃的写法「{m.group(0)}」")

    seen = set()
    for i, r in enumerate(recs):
        tag = f"records[{i}]"
        if not isinstance(r, dict):
            errs.append(f"{tag}: 须为对象")
            continue
        missing = [k for k in RECORD_FIELDS if k not in r or r[k] in (None, "", [], {})]
        if missing:
            errs.extend(f"{tag}: 缺字段或为空 {k}" for k in missing)
            continue
        tag = f"records[{i}]({r['id']})"
        if r["id"] in seen:
            errs.append(f"{tag}: id 重复")
        seen.add(r["id"])
        a = r["anchor"]
        if not isinstance(a, dict) or not a.get("name"):
            errs.append(f"{tag}.anchor: 须含 name")
        else:
            if a.get("card") not in CARDS:
                errs.append(f"{tag}.anchor.card: 须为 {sorted(CARDS)} 之一")
            if a.get("role") not in ROLES:
                errs.append(f"{tag}.anchor.role: 须为 {sorted(ROLES)} 之一（本地确认写在 local_confirmation，不是锚的角色）")
        if r["direction"] not in DIRECTIONS:
            errs.append(f"{tag}.direction: 须为 {sorted(DIRECTIONS)} 之一（没有幅度）")
        tr = r["transmission"]
        if (not isinstance(tr, dict) or not str(tr.get("chain", "")).strip() or not str(tr.get("exposure", "")).strip()
                or tr.get("status") not in TRANSMISSION):
            errs.append(f"{tag}.transmission: 须含 chain（传导链）、exposure（商业暴露）与 status（{sorted(TRANSMISSION)}）")
            tr = None
        elif tr["status"] == "不适用" and isinstance(a, dict) and a.get("role") != "温度计":
            errs.append(f"{tag}.transmission.status: 「不适用」只用于温度计；其余角色没核到就写「未核」")
        elif tr["status"] == "未核" and r["direction"] == "可加":
            errs.append(f"{tag}: 传导与商业暴露未核时方向不得为「可加」")
        if r["stage"] not in STAGES:
            errs.append(f"{tag}.stage: 须为 {sorted(STAGES)} 之一")
        elif r["stage"] == "观察" and r["direction"] in ("可加", "宜减"):
            errs.append(f"{tag}: 给了「{r['direction']}」就不是观察，stage 写「条件草案」并在 stage_basis 里写明条件")
        elif r["stage"] == "条件草案" and not str(r.get("stage_basis", "")).strip():
            errs.append(f"{tag}.stage_basis: 条件草案须写明方向依赖哪些可观察的条件、还差什么")
        elif r["stage"] == "条件草案" and r["direction"] == "观察":
            errs.append(f"{tag}: 方向为「观察」时 stage 写「观察」")
        pr = r["prior"]
        if not isinstance(pr, dict) or "ref" not in pr or not str(pr.get("carry", "")).strip():
            errs.append(f"{tag}.prior: 须含 ref（上一期记录的 id，没有写 null）与 carry（上一期留下的事项这一期怎样了）")
        lc = r["local_confirmation"]
        if not isinstance(lc, dict) or lc.get("status") not in CONFIRM or not lc.get("basis"):
            errs.append(f"{tag}.local_confirmation: 须含 status（{sorted(CONFIRM)}）与 basis")
        elif r["direction"] == "可加" and lc["status"] != "已确认":
            errs.append(f"{tag}: 本地未确认时方向不得为「可加」")
        ch = r["change"]
        if not isinstance(ch, dict) or not ch.get("baseline") or not ch.get("delta"):
            errs.append(f"{tag}.change: 须含 baseline 与 delta；基线未核写「基线未核」")
        th = r.get("theme")
        if th is not None and not isinstance(th, str):
            errs.append(f"{tag}.theme: 须为主线名（文字）或 null")
        elif th is not None and themes is not None and th not in themes:
            errs.append(f"{tag}.theme: 不是已登记的主线名；没有对应主线写 null")
        ev = r["evidence"]
        if not isinstance(ev, list):
            errs.append(f"{tag}.evidence: 须为列表")
            ev = []
        n_before = 0           # A 股收盘前可得、没有标盘后跟踪的证据条数
        for j, e in enumerate(ev):
            et = f"{tag}.evidence[{j}]"
            if (not isinstance(e, dict) or not isinstance(e.get("kind"), str) or e["kind"] not in EVIDENCE_KINDS
                    or not isinstance(e.get("ref"), str) or not e["ref"]):
                errs.append(f"{et}: 须含 kind（{sorted(EVIDENCE_KINDS)}）与 ref（文字）")
                continue
            ref = str(e["ref"])
            when = _parse_when(e.get("asof"))
            phase = e.get("phase")
            if phase is not None and not (isinstance(phase, str) and phase in PHASES):
                errs.append(f"{et}.phase: 须为 {sorted(PHASES)} 之一")
            if "available_at" in e:
                av = _parse_when(e["available_at"])
                if av is None or av[1] is None:
                    errs.append(f"{et}.available_at: 须为带时区的时刻（这条证据实际可得的时点）")
                elif when is not None and av[1] < datetime.datetime.combine(when[0], datetime.time(0), datetime.timezone.utc) \
                        - datetime.timedelta(hours=14):
                    errs.append(f"{et}.available_at: 早于 asof 那一天的开始")
                elif obs is not None and av[1] > obs[1]:
                    # V.V. 2026-12-04 差额复核：可得时点晚于写记录的时刻，写记录时不可能读到这条证据（逐条单独核，不依赖来源能否认出）
                    errs.append(f"{et}.available_at: 晚于写记录的时刻（doc.observed_at={_fmt(obs[1])}），写记录时还不可能读到它")
            if not e.get("asof"):
                errs.append(f"{et}: 缺 asof（证据的日期或时刻）")
            elif when is None:
                errs.append(f"{et}.asof: 须为 YYYYMMDD、YYYY-MM-DD 或带时区的时刻")
            else:
                src_errs, floor, src_sure, src_why = source_of(e, td[0] if td is not None else None, pack, pack_obs)
                errs.extend(et + x for x in src_errs)
                if not src_errs and floor is not None and "available_at" in e:
                    av = _parse_when(e["available_at"])
                    if av is not None and av[1] is not None and av[1] < floor:
                        errs.append(f"{et}.available_at: 早于这个来源可能有数的最早时刻（{_fmt(floor)}，{src_why}）；"
                                    "写你实际读到它的时刻，不要往前写")
                got = evidence_available(e, td[0] if td is not None else None, pack, pack_obs)
                # asof 自己就晚于写记录的时刻（只有日期的，按那一天在地球上最早开始的地方算）：不管来源认不认得出都报
                start = when[1] or (datetime.datetime.combine(when[0], datetime.time(0), datetime.timezone.utc)
                                    - datetime.timedelta(hours=14))
                if obs is not None and start > obs[1] and not (got is not None and got[2] == "事先公布"):
                    errs.append(f"{et}.asof: 晚于写记录的时刻，写记录时还不可能知道")
                    got = None
                if got is not None:
                    avail, sure, how = got
                    hint = "" if sure else "；要按更早的时点算就写 available_at（带时区，你实际读到它的时刻）"
                    if obs is not None and avail > obs[1]:
                        errs.append(f"{et}.asof: 晚于写记录的时刻，写记录时还不可能知道（最早可得 {_fmt(avail)}，{how}{hint}）")
                    elif cut is not None and avail > cut and phase != "盘后跟踪":
                        errs.append(f"{et}.phase: 这条证据在 A 股当日收盘后才可得（最早可得 {_fmt(avail)}，{how}），"
                                    f"须写 phase「盘后跟踪」，不作当日方向依据{hint}")
                    elif phase != "盘后跟踪":
                        n_before += 1
            if e["kind"] == "url":
                if not re.match(r"https?://[^/\s]+/\S+", ref):
                    errs.append(f"{et}.ref: kind=url 时须为带路径的完整网址（只有站点首页不算）")
                if e.get("body_read") not in BODY_READ:
                    errs.append(f"{et}.body_read: 须为 {sorted(BODY_READ)} 之一")
                fp = e.get("first_public_at")
                if fp != UNKNOWN:
                    w = _parse_when(fp)
                    if w is None or w[1] is None:
                        errs.append(f"{et}.first_public_at: 须为带时区的时刻；不知道就写「{UNKNOWN}」，不要假设已公开")
                    elif obs is not None and w[1] > obs[1]:
                        errs.append(f"{et}.first_public_at: 晚于写记录的时刻")
                    elif cut is not None and w[1] > cut and phase != "盘后跟踪":
                        errs.append(f"{et}.phase: 这件事在 A 股当日收盘后才首次公开，须写 phase「盘后跟踪」")
        if r["direction"] in ("可加", "宜减") and ev and cut is not None and not n_before:
            errs.append(f"{tag}.evidence: 方向为「{r['direction']}」时至少要有一条 A 股当日收盘前可得的证据；"
                        "盘后跟踪证据不作当日方向依据")
    return errs


def main():
    ap = argparse.ArgumentParser(description="校验自复盘记录")
    ap.add_argument("records", type=Path, help="records.json 路径")
    a = ap.parse_args()
    try:
        _sys.stdout.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError):
        pass
    try:
        doc = _load_json_strict(a.records.read_text(encoding="utf-8"))
    except (ValueError, OSError, RecursionError) as e:
        print(f"未通过：文件读不出来（{type(e).__name__}: {str(e)[:200]}）")
        raise SystemExit(1)
    themes = None
    try:
        import config
        _sys.path.insert(0, str(config.PROJECT_ROOT / "scripts"))
        from fetch_theme_etf import THEMES_ALL
        themes = set(THEMES_ALL)   # ETF 主线 + 个股篮子主线（半导体设备等）
    except Exception as e:  # 主线词表取不到就不查这一项，但要说出来
        print(f"提示：主线词表未加载（{e}），theme 字段未校验")
    errs = validate(doc, themes, a.records.parent / "inputs.json")
    if errs:
        print(f"未通过：{len(errs)} 处")
        for e in errs:
            print("  -", e)
        raise SystemExit(1)
    print(f"通过：{len(doc['records'])} 条记录，交易日 {doc['trade_date']}（格式与来源合规；证据是否足以支撑判断要人读）")


if __name__ == "__main__":
    main()
