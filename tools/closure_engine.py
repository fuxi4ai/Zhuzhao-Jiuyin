#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""兑现检测引擎（closure engine）——「发现产业逻辑：买入 → 市场兑现」自动判定
（CC 2026-06-10；方案见 docs/兑现检测引擎-dryrun方案-20260610.md，Doctor 已批口径）

状态机（ETF 级，主线锚定）：
  open    → closing : 发现日后，主线代表 ETF 对 510300 累计超额 ≥ CUM_GATE=2pp
                      （达标当日 = date_realized）
                      【2026-08-13 回测裁定：原 Y=3「连续为正 streak」弃用——
                        回测证其几乎不筛（97% 触发）且误启动 32%；累计 ≥2pp 精度 84%、
                        召回 100%、中位触发 2 天全面占优。回测见 2026-08-13 会话。】
  closing → closed  : 累计超额峰值 peak ≥ X=5% 且 绝对回撤 peak−cum ≥ 5pp
                      （Doctor 2026-06-10 拍板：绝对回撤，防小峰值相对回撤误触）

双轨铁律：ETF 级只回答「市场是否兑现该主线」；标的级 verify_return 独立字段，
          两轨不互相覆盖，背离样本（板块兑现但标的没赚）标 divergent。

用法：
  python3 tools/closure_engine.py --dry-run            # 全量判定 → 审核 TSV，不写库
  python3 tools/closure_engine.py --apply              # 先 .bak 再加列+回填（需先过 dry-run）
  python3 tools/closure_engine.py --dry-run --table yuantu   # 只跑 yuantu_buy_signals
"""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import sqlite3, argparse, shutil, datetime, csv
from collections import defaultdict
import config
from lib.logger import get_logger
logger = get_logger(__name__)

# 主线→ETF 单一可信源：复用 fetch_theme_etf 的字典，绝不二抄
_sys.path.insert(0, str(config.PROJECT_ROOT / "scripts"))
from fetch_theme_etf import THEME_ETF, BENCHMARK, THEME_STOCK

# ── 口径常量（Doctor 2026-06-10 拍板）─────────────────────────────
Y_STREAK = 3        # 【2026-08-13 弃用】曾为 open→closing 连续超额为正天数；回测裁定换累计幅度 CUM_GATE
CUM_GATE = 0.02     # open→closing：累计超额 ≥ 2pp（2026-08-13 回测裁定：精度84%/召回100%/中位2天）
X_PEAK = 0.05       # 【弃用 2026-06-29】曾为 closing→dormant 的峰值下限门槛，回测后去除（低幅信号被困死）；常量留作历史/勿引用
DD_ABS = 0.05       # closing→closed：绝对回撤 5pp
# 案2（2026-06-24 Doctor 批 · Phase1 价格层）：closed 不终止 → dormant（暗态），价格再起则点亮回 closing（二段）。
# 值由回测扫参定（docs/兑现回测_案二点亮扫参_20260624.md，Y′=4 拐点压伪点亮、Z 影响小取中性 5pp）。
RELIGHT_STREAK = 4      # 点亮 Y′：暗态期连续超额为正天数
RELIGHT_REBOUND = 0.05  # 点亮 Z：自暗态低点累计回升 ≥ 5pp
WINDOW = 120        # 信号后观察窗口（交易日）；走完后状态与数值停在窗口末日，文字标「观察期满」

# ── 个股篮子锚（2026-06-30 Doctor 批）──────────────────────────────
# 光芯片无纯 ETF（最近的光模块 ETF 由模组厂主导、对芯片厂逻辑甚至反号），故锚到 A 股纯标的。
# 篮子从 stock_daily 读、与 ETF 主线同口径（篮内个股 pct_chg 均值 − 基准 510300）；
# 等权、缺则按当日可用只数降级。⚠️ 长光华芯 688048 stock_daily 仅 20260603 起
# （口径断裂遗留）→ 该日前篮子实为源杰单只。
STOCK_BASKET = {"光芯片": ["688498.SH", "688048.SH"],   # 源杰科技 + 长光华芯（等权）
                "光纤光缆": ["601869.SH", "600487.SH", "600522.SH", "600498.SH"],  # 长飞+亨通+中天+烽火（等权）
                **THEME_STOCK}   # 半导体设备等「一等」个股篮子主线：成份单一真源在 fetch_theme_etf.THEME_STOCK（2026-12-03）
# 光纤光缆无纯 ETF：通信ETF(515880)由中兴/光模块主导、光模块 ETF 对光纤厂逻辑反号
# （光纤涨价是光模块成本项）——与光芯片同构，锚 A 股纯标的（Doctor 裁 2026-08-20）。
# 口径注记：亨通/中天 stock_daily 自 2025-01 起（长飞/烽火 2020 起），
# 篮子按当日可用只数降级，2025 年前退化长飞+烽火两只。
# 按 signal_node 精确改锚（不靠模糊词，避免误伤模组级光模块信号）
SIGNAL_THEME_OVERRIDE = {"concept_LaserShortage2026": "光芯片",
                         "concept_OpticalFiberSupplyShortage2026": "光纤光缆",
                         "concept_FiberSeasonalDemandPeak": "光纤光缆",
                         "concept_OpticalFiberUpstreamRawMaterial": "光纤光缆",
                         "concept_FiberPricingUpside": "光纤光缆",
                         # 2026-08-21 56 条逾期抽审改锚批（Doctor 裁「改锚7+退役28+留观察21」）：
                         # 半导体硅片×4/四氯化硅/SOFC/长鑫半导体修复，原锚错挂光伏/钨/光模块。
                         # key 取 kw 唯一子串（已对库验证每 key 仅命中目标行，SOFC 因多行命中改用「算力能源」）
                         "12英寸硅片": "半导体/芯片/半导体材料",
                         "硅片供需缺口": "半导体/芯片/半导体材料",
                         "供需剪刀差": "半导体/芯片/半导体材料",
                         "靶材供不应求": "半导体/芯片/半导体材料",
                         "高纯四氯化硅": "光模块/CPO/光通信/光纤",
                         "算力能源": "电力/电网/算电协同/燃气轮机",
                         "半导体/光模块": "半导体/芯片/半导体材料"}

# ── sector_alias canonical → THEME_ETF 键 ────────────────────────
CANON2THEME = {
    "光模块": "光模块/CPO/光通信/光纤", "CPO": "光模块/CPO/光通信/光纤",
    "光纤": "光模块/CPO/光通信/光纤", "光模块/CPO": "光模块/CPO/光通信/光纤",
    "半导体": "半导体/芯片/半导体材料",
    "半导体设备": "半导体设备",     # 2026-12-03 Doctor 裁：设备厂商单列，锚个股篮子；原主线留给芯片与材料
    "机器人": "机器人", "光伏": "光伏",
    "新能源电池": "新能源电池/锂电/储能/固态", "固态电池": "新能源电池/锂电/储能/固态",
    "电力": "电力/电网/算电协同/燃气轮机",
    "医药": "创新药/医药/CRO", "军工": "军工", "商业航天": "商业航天/卫星",
    "消费电子": "消费电子/华为/鸿蒙", "AI软件/应用": "AI软件/应用",
    "白酒": "白酒/消费", "金融": "券商/金融",
    "AI算力": "AI算力/AI硬件/科技硬件", "AI硬件": "AI算力/AI硬件/科技硬件",
    # 无 ETF 锚（覆盖洞）→ None = no_anchor 降级
    "中东/能源": None, "煤化工": None,
}
# 引擎补充词典（sector_alias 覆盖不到的渊图链路术语；命中标 tier=hint，待九儿审入 alias 表）
ENGINE_HINTS = {
    "光模块/CPO/光通信/光纤": ["激光器", "磷化铟", "InP", "FAU", "铌酸锂", "光器件",
                              "光通信", "DSP", "DCI", "光纤", "硅光", "光检测", "光学"],
    "AI算力/AI硬件/科技硬件": ["PCB", "铜箔", "服务器", "CPU", "GPU", "HBM", "存储",
                              "英伟达", "Rubin", "TPU", "算力", "MLCC", "基板", "钽粉",
                              "铜缆", "液冷", "数据中心", "晶圆", "封测"],
    "半导体/芯片/半导体材料": ["芯片", "海光", "昇腾", "出口管制", "光刻", "代工"],
    # 只收指向「设备」的词；裸「刻蚀」「去胶」会连带刻蚀液、刻蚀气体、去胶液等材料信号，故带「设备／机」后缀
    # 独立复核（2026-12-03）指出的误归已收紧：裸「量测」会命中「销量测算」「流量测试」，裸「测试机」会命中
    # 「测试机构」，裸「清洗设备」「分选机」会带进光伏、矿山等行业的设备 → 改成带限定的写法。
    # 2026-12-05 二审 D1/D2 再修：「CVD设备／ALD设备」是「光伏PECVD设备」等的子串且长于「光伏」，改为带「半导体」限定；
    # 存量 industry_signals 2143 条（2026-12-05 只读实扫）无一条含 CVD设备／ALD设备／PECVD，新旧引擎对拍映射差异 0。
    # 仍有残余（未修，归烛照专场 NOTE-20261203-002 D3/⑤）：热处理设备、封装设备、外延设备、划片机、固晶机、键合机、
    # 量测设备、测试机台、离子注入、薄膜沉积、探针台只带「设备／机」后缀、无行业限定，「光伏／锂电／LED…」前缀的同名设备
    # 仍会归半导体设备；「薄膜沉积」「半导体设备」后面跟「材料／前驱体／零部件」时照样命中。
    "半导体设备": ["半导体设备", "刻蚀设备", "刻蚀机", "薄膜沉积", "光刻机", "光刻设备", "涂胶显影",
                  "半导体清洗设备", "晶圆清洗", "CMP设备", "量测设备", "半导体检测设备", "离子注入",
                  "半导体测试机", "测试机国产", "测试机台", "SoC测试机", "存储测试机", "测试分选机",
                  "探针台", "划片机", "减薄机", "键合机", "键合设备", "固晶机",
                  "半导体CVD设备", "半导体ALD设备", "外延设备", "去胶设备", "热处理设备",
                  "前道设备", "后道设备", "封装设备", "封测设备", "晶圆制造设备"],
    "电力/电网/算电协同/燃气轮机": ["电气设备", "电网", "变压器", "燃气轮机", "HVDC"],
    # 大宗/金属（Doctor 2026-06-10 补锚）
    "黄金/贵金属": ["黄金", "白银", "贵金属", "金价", "黄金白银"],
    "稀土": ["稀土", "永磁", "钕铁硼"],
    "钨/小金属": ["钨", "钼", "锗", "锑", "铼", "小金属", "稀有金属"],
    "有色金属": ["有色", "铝", "铜", "锌", "金属"],
    "光伏": ["晶科", "隆基", "组件", "硅片"],
}

# ── 映射契约守卫（防 THEME_ETF 键漂移致本表静默降级 no_data/__UNKNOWN__）──
# CANON2THEME 值 / ENGINE_HINTS 键 与 fetch_theme_etf.THEME_ETF 键靠字符串硬耦合，
# 改任一 THEME_ETF 键而不同步这里 → map_theme 静默返回 __UNKNOWN__ / no_data，不报错。
# 今日全匹配→静默通过；日后漂移→启动即 fail-fast 定位。(2026-07-14 自查补 · G-map-guard)
_valid_themes = set(THEME_ETF) | set(STOCK_BASKET)
_bad_canon = {c: t for c, t in CANON2THEME.items() if t is not None and t not in _valid_themes}
_bad_hint = [t for t in ENGINE_HINTS if t not in _valid_themes]
if _bad_canon or _bad_hint:
    raise SystemExit(
        "❌ 映射契约破裂：CANON2THEME/ENGINE_HINTS 指向的主线键不在 THEME_ETF∪STOCK_BASKET\n"
        f"  CANON2THEME 越界: {_bad_canon}\n  ENGINE_HINTS 越界: {_bad_hint}\n"
        "  → 同步 fetch_theme_etf.THEME_ETF 的键，或修正此处映射。")


# ── 别名平手规则（v3 · 2026-12-04 · NOTE-20261203-001；Doctor 问答板 2A 定、v2 复核后裁「收窄」）──────
# 引擎 map_theme 与日报三栏卡 _incr_pick 共用 pick_alias：
#   ① 不同别名之间：仍是原规则——更长者优先；同长度按 alias_pairs 里的先后（load_alias 产出＝先读表行序、后补充词，
#      与改前完全一致）。
#   ② 只有「同一别名字符串」登记在多个板块下时才启用平手规则，在这几个板块之间取：
#      板块名（主线键）含该别名者优先 → 别名表词（alias）先于补充词（hint） → 主线键字符串升序（None 记为空串）。
#      胜出的板块占该别名首次出现的位置（别名字符串在序列里的位置不变，只定它归哪个板块）。
# v2 曾把 ② 用到所有同长度命中上，波及「数据中心/燃气轮机」「PCB/半导体」等 14 条与算力无关的信号，故收窄。
#   ③ 钉住（v4）：PINNED_ALIASES 里的别名在同长度命中里排最前，且归到指定板块；更长的别名照样优先。
_TIER_RANK = {"alias": 0, "hint": 1}

# 钉住的别名 → sector_alias 的 canonical_name（经 CANON2THEME 换成主线键）。
# Doctor 2026-12-03 裁定①：「算力」「AI算力」归 AI算力，从 `光模块/CPO` 行删掉这两个别名（GOTCHAS NOTE-20261203-001）。
# 删掉后它们不再重复登记、② 不生效，在同长度里会按读表行序输给「芯片」「光伏」等（原来靠挂在第 1 行取胜），
# 故在此显式钉住（2026-12-04 Doctor 选方案 b）。要加词须同时在别名表目标行登记，load_alias 会核对并提示。
PINNED_ALIASES = {"算力": "AI算力", "AI算力": "AI算力"}
_bad_pin = {a: c for a, c in PINNED_ALIASES.items() if CANON2THEME.get(c) is None}
if _bad_pin:
    raise SystemExit(f"❌ PINNED_ALIASES 的目标不在 CANON2THEME（或无锚）：{_bad_pin} → 修正为别名表里有锚的 canonical_name")
PINNED_THEME = {a: CANON2THEME[c] for a, c in PINNED_ALIASES.items()}


def dup_rank(pair):
    """同一别名挂多个板块时的取舍键（只在别名字符串相同的候选之间比）；钉住的别名先看是否钉住的板块。"""
    a, theme, tier = pair
    t = theme or ""
    return (0 if PINNED_THEME.get(a, t) == t else 1, 0 if (a and a in t) else 1, _TIER_RANK.get(tier, 9), t)


def pick_alias(text, alias_pairs, skip=()):
    """在 text 里取一个命中的 (alias, theme, tier)；无命中返回 None。skip＝要跳过的主线。
    alias_pairs 的先后有意义（同长度不同别名按先后取，见上 ①）。"""
    hits = [p for p in alias_pairs if p[0] and p[1] not in skip and p[0] in text]
    if not hits:
        return None
    top = max(len(p[0]) for p in hits)
    tops = [p for p in hits if len(p[0]) == top]
    first = next((p[0] for p in tops if p[0] in PINNED_THEME), tops[0][0])   # 钉住的先取，否则按先后
    return min((p for p in hits if p[0] == first), key=dup_rank)   # 同一字符串挂多板块时才有多个候选


def alias_conflicts(alias_pairs):
    """同一别名挂到两个及以上不同主线（含降级 None）→ {alias: [(theme, tier), ...]}"""
    seen = defaultdict(set)
    for a, theme, tier in alias_pairs:
        seen[a].add((theme, tier))
    out = {}
    for a, s in seen.items():
        if len({t for t, _ in s}) > 1:
            out[a] = sorted(s, key=lambda x: (x[0] or "", x[1]))
    return out


def load_alias(rc, report=True):
    """sector_alias + ENGINE_HINTS → [(alias, theme, tier)]，按 alias 长度降序（稳定排序：同长度保持先读表行序、后补充词）。
    同一行内按表里写的顺序（不经集合，结果不随进程变）。
    钉住的别名（PINNED_ALIASES）在同长度里排最前。
    自检：同一别名挂多个主线时打印清单到 stderr；钉住的别名没在别名表目标行登记时也打印提示（都不拒绝运行）。"""
    pairs = []
    for canon, aliases in rc.execute("SELECT canonical_name, aliases FROM sector_alias"):
        theme = CANON2THEME.get(canon, "__UNKNOWN__")
        if theme == "__UNKNOWN__":
            continue
        for a in dict.fromkeys([canon, *(x.strip() for x in (aliases or "").split(",") if x.strip())]):
            pairs.append((a, theme, "alias"))
    for theme, words in ENGINE_HINTS.items():
        pairs.extend((w, theme, "hint") for w in words)
    pairs = sorted(dict.fromkeys(pairs), key=lambda p: (-len(p[0]), 0 if p[0] in PINNED_THEME else 1))
    if report:
        for a, th in PINNED_THEME.items():
            if (a, th, "alias") not in pairs:
                where = "仅剩引擎补充词" if (a, th, "hint") in pairs else "别名表与补充词都没有"
                print(f"⚠️ 钉住别名「{a}」的目标「{PINNED_ALIASES[a]}」行在 sector_alias 里没有登记它（{where}）"
                      f"——钉住可能失效，请在别名表目标行补登", file=_sys.stderr)
        conf = alias_conflicts(pairs)
        if conf:
            lines = [f"⚠️ 别名自检：{len(conf)} 个别名挂在多个主线下（按平手规则取一个）："]
            for a in sorted(conf):
                win = min(((a, t, tier) for t, tier in conf[a]), key=dup_rank)
                opts = "；".join(f"{t or '降级(None)'}[{tier}]" for t, tier in conf[a])
                lines.append(f"  「{a}」→ {opts}  ⇒ 取 {win[1] or '降级(None)'}")
            print("\n".join(lines), file=_sys.stderr)
    return pairs


# 金融主线只认 keyword 命中——正文里的「券商/银行」几乎都是信源描述
# （"【信息差】券商研报""券商渠道反馈""传导到银行"），不是板块（2026-06-10 假阳性修正）
KEYWORD_ONLY_THEMES = {"券商/金融"}
# 半导体设备只认关键词命中（2026-12-03 独立复核）：正文里出现设备词常是顺带一提甚至否定句
# （「关税范围不含半导体设备」）。正文层命中设备词时改落原半导体主线——接入前「半导体设备」是原主线的别名，
# 这样正文层的归属与接入前一致，不会因为摘掉别名而漂到别的主线。
CONTENT_FALLBACK = {"半导体设备": "半导体/芯片/半导体材料"}


def map_theme(kw_text, content_text, alias_pairs):
    """匹配优先级（2026-06-10 修正「晶科能源」被降级词「能源」子串劫持）：
    ① keyword×有锚词 → ② keyword×降级词(None,如中东/能源) → ③ 正文×有锚词(金融除外) → ④ 未命中
    每一层内多词命中时由 pick_alias 取一个（最长优先、同长度按先后；同一别名挂多板块时按平手规则）。"""
    anchored = [p for p in alias_pairs if p[1] is not None]
    downgrade = [p for p in alias_pairs if p[1] is None]
    hit = pick_alias(kw_text, anchored)
    if hit:
        return hit[1], hit[2]
    if pick_alias(kw_text, downgrade):
        return None, "downgrade"          # 故意无锚（覆盖洞主线）
    hit = pick_alias(content_text, anchored, skip=KEYWORD_ONLY_THEMES)
    if hit:
        return CONTENT_FALLBACK.get(hit[1], hit[1]), hit[2]
    return None, "unmatched"


# ── 行情：theme → 日超额序列 ─────────────────────────────────────
# ⚠️ GOTCHA：fund_daily 为**未复权价**，份额折算/分红会污染 close 环比
# （实例：516780 于 20260525 折算 close −49.8% 而真实 +0.3%；基准 510300 亦有
#   250618/260119 两处污点）。日收益一律用 pct_chg，禁止 close 环比。
def load_excess(md):
    px = defaultdict(dict)
    for d, code, pc in md.execute(
            "SELECT trade_date, etf_code, pct_chg FROM theme_etf_daily "
            "WHERE pct_chg IS NOT NULL ORDER BY trade_date"):
        px[code][d] = pc / 100.0
    dates = sorted(px[BENCHMARK].keys())

    def rets(code):
        return px[code]

    bench = rets(BENCHMARK)
    excess = {}
    for theme, codes in THEME_ETF.items():
        rs = [rets(c) for c in codes]
        ex = {}
        for d in dates:
            if d not in bench:
                continue
            vals = [r[d] for r in rs if d in r]
            if vals:
                ex[d] = sum(vals) / len(vals) - bench[d]
        excess[theme] = ex

    # 个股篮子锚（与 ETF 同口径：篮内个股 pct 均值 − 基准；按当日可用只数降级）
    if STOCK_BASKET:
        need = {c for codes in STOCK_BASKET.values() for c in codes}
        sd = defaultdict(dict)
        qm = ",".join("?" * len(need))
        for d, code, pc in md.execute(
                f"SELECT trade_date, ts_code, pct_chg FROM stock_daily "
                f"WHERE ts_code IN ({qm}) AND pct_chg IS NOT NULL", tuple(need)):
            sd[code][d] = pc / 100.0
        for theme, codes in STOCK_BASKET.items():
            rs = [sd[c] for c in codes]
            ex = {}
            for d in dates:
                if d not in bench:
                    continue
                vals = [r[d] for r in rs if d in r]
                if vals:
                    ex[d] = sum(vals) / len(vals) - bench[d]
            excess[theme] = ex
    return dates, excess


def run_machine(ex, dates, disc):
    """状态机 v2（案2 · 2026-06-24）：close 不再终止 → 转 dormant（暗态）；暗态期价格再起
    （连续超额为正 ≥ RELIGHT_STREAK 日 且 自暗态低点累计回升 ≥ RELIGHT_REBOUND）→ 点亮回
    closing（二段），可多轮。（2026-06-29 起 closing→dormant 去掉 leg_peak>=X_PEAK 幅度门槛，
    仅凭绝对回撤 5pp 转 dormant：低幅信号不再被困死在 closing；回测证其点亮质量≈高幅，无需特殊处置。）
    返回 gap_status ∈ {open, closing, dormant}；dormant 取代旧 closed 终态（暗态候二段，含低幅）。"""
    avail = [d for d in dates if d > disc and d in ex]
    ds = avail[:WINDOW]
    window_full = len(avail) >= WINDOW    # 观察窗口已走完：此后每天重算结果都相同
    cum = peak = 0.0          # cum=全程累计超额；peak=全程峰值（headline excess_peak）
    streak = 0
    streak_start = None
    realized = None           # 首次启动日（open→closing）
    state = "open"            # open / closing / dormant
    leg_peak = 0.0            # 当前 closing 腿局部峰值（本腿 close 判定用；首腿==全程峰值）
    closed_date = None        # 最近一次 close 日
    dormant_since = None      # 首次进入暗态日
    dormant_low = None        # 暗态期 cum 低点
    pos_run = 0               # 暗态期连续超额为正天数（点亮用）
    relit_date = None         # 最近一次点亮日
    relit_count = 0
    seen = 0
    for d in ds:
        seen += 1
        x = ex[d]
        cum += x
        peak = max(peak, cum)
        if x > 0:
            if streak == 0:
                streak_start = d
            streak += 1
        else:
            streak = 0
        if state == "open":
            leg_peak = max(leg_peak, cum)
            # 2026-08-13 回测裁定：闸门由「连续为正 ≥Y=3 日」换为「累计超额 ≥CUM_GATE」
            if realized is None and cum >= CUM_GATE:
                realized = d
                state = "closing"
        elif state == "closing":
            leg_peak = max(leg_peak, cum)
            # 2026-06-29：去掉 leg_peak>=X_PEAK 幅度门槛（回测背书·见 docs/兑现回测_去门槛_20260629）。
            # 低幅信号(峰值<5%)曾因此门槛永困 closing 流血；去后仅凭 5pp 绝对回撤即转 dormant。
            if (leg_peak - cum) >= DD_ABS:
                closed_date = d
                state = "dormant"
                if dormant_since is None:
                    dormant_since = d
                dormant_low = cum
                pos_run = 0
        else:  # dormant
            dormant_low = min(dormant_low, cum)
            pos_run = pos_run + 1 if x > 0 else 0
            if pos_run >= RELIGHT_STREAK and (cum - dormant_low) >= RELIGHT_REBOUND:
                relit_date = d
                relit_count += 1
                state = "closing"
                leg_peak = cum    # 新腿峰值从点亮点起，避免瞬间再 close
    status = state
    days_run = sum(1 for d in ds[:seen] if realized and d >= realized)
    desc = describe(status, len(ds), seen, days_run, cum, peak, relit_count)
    window_end = ds[-1] if window_full else None
    if window_full:
        desc = mark_window_full(desc, window_end)
    return dict(gap_status=status, date_realized=realized,
                excess_cum=round(cum, 4), excess_peak=round(peak, 4),
                closed_date=closed_date, dormant_since=dormant_since,
                relit_date=relit_date, relit_count=relit_count, n_days=len(ds),
                gap_desc=desc, window_full=window_full, window_end=window_end)


WINDOW_FULL_TAG = "观察期满"   # 日报生成器按这个开头识别（gen_daily_report.WINDOW_FULL_TAG，两处要一致）


def mark_window_full(desc, last_day):
    """观察窗口（WINDOW 个交易日）已走完的信号：状态与数值停在窗口末日，不再随行情更新。
    文字前面标明「观察期满」和截止日，把「现」改成「期末」。原有的阶段用词（逾期、兑现初期、暗态等）
    原样保留——日报生成器按这些字眼做的判断不变（2026-11-17 · GOTCHAS ERR-20261117-006）。"""
    d = str(last_day)
    iso = f"{d[:4]}-{d[4:6]}-{d[6:8]}"
    return f"{WINDOW_FULL_TAG}（截至 {iso}）·" + desc.replace("→现", "→期末")


def window_full_counts(rows):
    """各状态下带「观察期满」标记的条数，按每行最终的 gap_desc 数（与写进库的文字一致）。
    返回 {gap_status: 条数}；没有则为空字典。"""
    wf = defaultdict(int)
    for r in rows:
        if str(r.get("gap_desc") or "").startswith(WINDOW_FULL_TAG):
            wf[r.get("gap_status")] += 1
    return dict(wf)


def describe(status, n_days, seen, days_run, cum, peak, relit_count=0):
    """缺口定性（人话一列，Doctor 2026-06-10 要求；2026-06-24 加 dormant/二段）"""
    pc = lambda v: f"{v*100:+.1f}%"
    seg = "二段" if relit_count else ""
    if status == "open":
        if n_days == 0:
            return "刚发现·行情待走"
        if n_days <= 10:
            return f"潜伏期（发现{n_days}日未启动）"
        if n_days > 30:
            return f"⚠️逾期未启动（{n_days}日，累计{pc(cum)}）——逻辑存疑或锚不对"
        return f"未启动（{n_days}日，累计{pc(cum)}）"
    if status == "closing":
        if days_run <= 5:
            return f"{seg}兑现初期（启动{days_run}日，累计{pc(cum)}）"
        if cum >= 0.10:
            return f"{seg}主升兑现中（{days_run}日，累计{pc(cum)}，峰值{pc(peak)}）"
        if peak - cum >= 0.03:
            return f"{seg}兑现中·回撤近警戒（峰值{pc(peak)}→现{pc(cum)}）"
        return f"{seg}兑现进行（{days_run}日，累计{pc(cum)}）"
    if status == "dormant":
        tag = f"·已点亮{relit_count}次" if relit_count else ""
        if cum < peak * 0.3:
            return f"暗态·深回吐候二段（峰值{pc(peak)}→现{pc(cum)}）{tag}"
        return f"暗态·已兑现候二段（峰值{pc(peak)}→现{pc(cum)}）{tag}"
    # 兜底（理论不达）
    return f"{status}（峰值{pc(peak)}，{seen}日）"


# ── 信号装载 ─────────────────────────────────────────────────────
def norm_date(s):
    """'2026-05-26'→'20260526'；'2026-01'(仅月)→'20260115'+precision=month"""
    s = (s or "").strip()
    p = s.replace("-", "")
    if len(p) == 8:
        return p, "day"
    if len(p) == 6:
        return p + "15", "month"
    return None, "bad"


def load_signals(rc, which):
    sigs = []
    if which in ("all", "industry"):
        # status='retired' 为锚存疑退役态（2026-08-21 立）：引擎跳过不重算、gap_* 字段保留历史账
        # status 为 NULL 的行也要算（2026-11-04 · GOTCHAS ERR-20261104-002：裸 `!=` 在 SQL 三值逻辑下漏 NULL）
        for sid, dt, kw, content in rc.execute(
                "SELECT id, date, keyword, signal_content FROM industry_signals "
                "WHERE COALESCE(status, '') != 'retired'"):
            d, prec = norm_date(dt)
            sigs.append(dict(table="industry_signals", id=sid, disc=d, prec=prec,
                             kw_text=kw or "", content_text=content or "",
                             label=(kw or "")[:40]))
    if which in ("all", "yuantu"):
        for sid, node, dt, chain in rc.execute(
                "SELECT id, signal_node, date, industry_chain FROM yuantu_buy_signals"):
            d, prec = norm_date(dt)
            sigs.append(dict(table="yuantu_buy_signals", id=sid, disc=d, prec=prec,
                             kw_text=f"{node or ''} {chain or ''}", content_text="",
                             label=node[:40]))
    return sigs


# ── apply：加列 + 回填 ───────────────────────────────────────────
APPLY_COLS = [("gap_status", "TEXT"), ("date_realized", "TEXT"),
              ("etf_anchor", "TEXT"), ("excess_cum", "REAL"),
              ("excess_peak", "REAL"), ("closed_date", "TEXT"),
              ("gap_desc", "TEXT"),
              # 案2 Phase1（2026-06-24）：暗态/点亮承载列
              ("dormant_since", "TEXT"), ("relit_date", "TEXT"),
              ("relit_count", "INTEGER"),
              # 方向场（2026-06-25）：买入转卖出翻向日（direction 本身由 backfill_direction 写）
              ("direction_flip_date", "TEXT")]


def ensure_cols(rc, table):
    have = {r[1] for r in rc.execute(f"PRAGMA table_info({table})")}
    for col, typ in APPLY_COLS:
        if col not in have:
            rc.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
            logger.info(f"  + {table}.{col} {typ}")


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--apply", action="store_true")
    ap.add_argument("--table", choices=["all", "industry", "yuantu"], default="all")
    args = ap.parse_args()

    md = sqlite3.connect(f"file:{config.MARKET_DB}?mode=ro", uri=True)
    rc = sqlite3.connect(config.RECAP_DB if args.apply
                         else f"file:{config.RECAP_DB}?mode=ro",
                         uri=not args.apply)

    if args.apply:  # 铁律：动库先备份
        bak = config.RECAP_DB + f".bak_{datetime.date.today():%Y%m%d}_closure"
        shutil.copy2(config.RECAP_DB, bak)
        logger.info(f"📦 备份 → {bak}")

    dates, excess = load_excess(md)
    alias_pairs = load_alias(rc)
    sigs = load_signals(rc, args.table)
    logger.info(f"信号 {len(sigs)} 条 · 行情 {dates[0]}→{dates[-1]} · 主线 {len(THEME_ETF)}")

    out, stats = [], defaultdict(int)
    for s in sigs:
        if not s["disc"]:
            stats["bad_date"] += 1
            continue
        ov = next((th for sn, th in SIGNAL_THEME_OVERRIDE.items() if sn in s["kw_text"]), None)
        theme, tier = (ov, "override") if ov else map_theme(s["kw_text"], s["content_text"], alias_pairs)
        if theme is None:
            stats["no_anchor"] += 1
            out.append({**s, "theme": "", "tier": tier, "gap_status": "no_anchor",
                        "date_realized": "", "excess_cum": "", "excess_peak": "",
                        "closed_date": "", "gap_desc": "无锚未跟踪（情绪周期类或覆盖洞）",
                        "dormant_since": "", "relit_date": "", "relit_count": ""})
            continue
        if not excess.get(theme):   # 锚已定义但行情未回填（如新补的大宗ETF）
            stats["no_data"] += 1
            out.append({**s, "theme": theme, "tier": tier, "gap_status": "no_data",
                        "date_realized": "", "excess_cum": "", "excess_peak": "",
                        "closed_date": "", "gap_desc": "锚行情未回填",
                        "dormant_since": "", "relit_date": "", "relit_count": ""})
            continue
        r = run_machine(excess[theme], dates, s["disc"])
        stats[r["gap_status"]] += 1
        stats[f"tier_{tier}"] += 1
        out.append({**s, "theme": theme, "tier": tier, **r})

    rpt = config.PROJECT_ROOT / "docs" / \
        f"兑现检测_审核表_{datetime.date.today():%Y%m%d}.tsv"
    cols = ["table", "id", "label", "disc", "prec", "theme", "tier",
            "gap_status", "gap_desc", "date_realized", "excess_cum",
            "excess_peak", "closed_date", "dormant_since", "relit_date",
            "relit_count"]
    with open(rpt, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, delimiter="\t", extrasaction="ignore")
        w.writeheader()
        w.writerows(out)
    logger.info(f"📄 审核表 → {rpt}")
    logger.info("📊 " + " | ".join(f"{k}={v}" for k, v in sorted(stats.items())))

    # ── 方向感知后处理（2026-06-25 · 仅 direction 已回填的库生效，否则降级为全多无操作）──
    # 空头(direction=空)不正向追踪：纯卖出清进入趋势；买入转卖出记 flip_date + peak−cum≥5pp 标停跟。
    # 多头(direction=多)完全不动（生产长头逻辑零回归）。
    TODAY = f"{datetime.date.today():%Y%m%d}"
    dir_map = {}
    for tbl in ("yuantu_buy_signals", "industry_signals"):
        try:
            for rid, d, db_dr, db_fd in rc.execute(
                    f"SELECT id, direction, date_realized, direction_flip_date FROM {tbl}"):
                dir_map[(tbl, rid)] = (d, db_dr, db_fd)
        except Exception:
            pass  # 该库未回填 direction → 跳过，相关信号按多头默认
    n_short_flip = n_short_pure = 0
    for r in out:
        d, db_dr, db_fd = dir_map.get((r["table"], r["id"]), (None, None, None))
        r["direction_flip_date"] = db_fd or ""
        if d != "空":
            continue
        if db_dr:                       # 曾被多头追踪过 → 买入转卖出
            r["direction_flip_date"] = db_fd or TODAY
            peak = r.get("excess_peak") or 0.0
            cum = r.get("excess_cum") or 0.0
            stopped = (peak - cum) >= DD_ABS
            r["gap_desc"] = "买入转卖出·空头风险" + (
                "·已停跟(绝对回撤≥5pp)" if stopped else "·观察中")
            n_short_flip += 1
        else:                           # 纯卖出 → 不写进入趋势、不正向追踪
            r["date_realized"] = ""
            r["direction_flip_date"] = ""
            r["gap_desc"] = "空头风险信号·不正向追踪"
            n_short_pure += 1
    if dir_map:
        logger.info(f"🧭 方向感知：买入转卖出={n_short_flip}（记flip+判停跟） 纯卖出={n_short_pure}（清进入趋势）")

    # 观察期满的条数单列（ERR-20261117-006）。放在方向后处理之后、按最终文字数：
    # 空头信号的文字已被上面改写，不带期满标记，不计入
    wf = window_full_counts(out)
    wf_line = (f"观察期满 {sum(wf.values())} 条（" + " / ".join(f"{k}={v}" for k, v in sorted(wf.items()))
               + f"）——窗口 {WINDOW} 个交易日已走完，数值停在窗口末日；已含在上面各状态的条数里") if wf else ""
    if wf_line:
        logger.info("⏳ " + wf_line)

    if args.apply:
        for table in {"industry_signals", "yuantu_buy_signals"}:
            ensure_cols(rc, table)
        old_gap = {}
        for _t in {"industry_signals", "yuantu_buy_signals"}:
            try:
                for _row in rc.execute(f"SELECT id, gap_status FROM {_t}"):
                    old_gap[(_t, _row[0])] = _row[1]
            except Exception:
                pass
        changed = []
        firsts = []      # NULL → 首评单列（ERR-20261008-002：旧判据排除首评致留痕盲区）
        n = 0
        for r in out:
            # no_anchor 也回写——否则映射纠错后旧锚残留库中（2026-06-10 教训）
            rc.execute(
                f"UPDATE {r['table']} SET gap_status=?, date_realized=?, etf_anchor=?,"
                f" excess_cum=?, excess_peak=?, closed_date=?, gap_desc=?,"
                f" dormant_since=?, relit_date=?, relit_count=?, direction_flip_date=? WHERE id=?",
                (r["gap_status"], r["date_realized"], r["theme"],
                 r["excess_cum"] or None, r["excess_peak"] or None,
                 r["closed_date"], r["gap_desc"],
                 r.get("dormant_since") or None, r.get("relit_date") or None,
                 r.get("relit_count") if r.get("relit_count") not in ("", None) else None,
                 r.get("direction_flip_date") or None,
                 r["id"]))
            _old = old_gap.get((r['table'], r['id']))
            if _old is None:
                # NULL → 首评：单列并计入变更总数（ERR-20261008-002 修复）
                if r['gap_status']:
                    firsts.append((r['id'], r['gap_status']))
            elif _old != r['gap_status']:
                changed.append((r['id'], _old, r['gap_status']))
            n += 1
        rc.commit()
        logger.info(f"✅ 回填 {n} 条（no_anchor/坏日期未写）")
        # 留痕按次命名（ERR-20261008-002 修复：原固定名 兑现变更_{今日}.md 同日二次触发同名覆盖）
        _t = datetime.datetime.now()
        _stamp = _t.strftime("%H%M")
        _rpt = config.PROJECT_ROOT / "docs" / f"兑现变更_{datetime.date.today():%Y%m%d}_{_stamp}.md"
        if _rpt.exists():          # 同分钟罕见碰撞兜底：降秒级；仍撞则加序号，同日永不覆盖
            _stamp = _t.strftime("%H%M%S")
            _rpt = config.PROJECT_ROOT / "docs" / f"兑现变更_{datetime.date.today():%Y%m%d}_{_stamp}.md"
            _k = 2
            while _rpt.exists():
                _rpt = config.PROJECT_ROOT / "docs" / \
                    f"兑现变更_{datetime.date.today():%Y%m%d}_{_stamp}_{_k}.md"
                _k += 1
        _total = len(changed) + len(firsts)
        _L = [f"# 兑现变更 {datetime.date.today():%Y-%m-%d} {_stamp}（closure_engine --apply 留痕审计）", "",
              f"- 信号总数：{n}（predaily 锚 {n}）",
              f"- gap_status 变更 **{_total}** 条（状态变更 {len(changed)} 条 + 首评 {len(firsts)} 条）"]
        if wf_line:
            _L.append(f"- {wf_line}")
        if changed:
            _L += ["", "| signal | 旧状态 | 新状态 |", "|---|---|---|"]
            for _id, _o, _n2 in changed:
                _L.append(f"| {_id} | {_o} | {_n2} |")
        if firsts:
            _L += ["", "## 首评（NULL → 首评）", "", "| signal | 新状态 |", "|---|---|"]
            for _id, _s in firsts:
                _L.append(f"| {_id} | {_s} |")
        _L += ["", "## 回滚命令", "", "```bash", f"cp {bak} {config.RECAP_DB}", "```", ""]
        _rpt.write_text("\n".join(_L), encoding="utf-8")
        logger.info(f"📄 兑现变更留痕 → {_rpt}")
    else:
        logger.info("🔍 dry-run 完成，未写库。过目审核表后 --apply。")


if __name__ == "__main__":
    main()
