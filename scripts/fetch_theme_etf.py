#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""主线代表 ETF 行情拉取 → 公共 market_data.db.theme_etf_daily
（research-CC 2026-06-09；**默认且仅在 Doctor 终端跑**——按硬约束 CC 不在沙箱跑下载/取数。历史「白名单沙箱可连 tushare」一说已弃、勿据此在沙箱抓数；G018 后试用接口亦部分失权。）

分工：本脚本在 Doctor 终端用 tushare fund_daily 拉场内 ETF 日线，写入公共行情库
      market_data.db 的新表 theme_etf_daily（附加表，不动句芒既有表）。
      理想由句芒日更管线接管；过渡期 Doctor 手动跑。

用法：
  python3 scripts/fetch_theme_etf.py --from 20250101            # 全量回填
  python3 scripts/fetch_theme_etf.py --from 20260507            # 增量
  python3 scripts/fetch_theme_etf.py --dry-run                  # 只列要拉的ETF不写库

token：从 macOS Keychain(tushare_pro) 或 ~/.tushare/token 或 env TUSHARE_TOKEN 读取，不进对话/git。
"""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
from lib.logger import get_logger
logger = get_logger(__name__)
import sqlite3, argparse, time
import config

MARKET_DB = config.MARKET_DB

# ── 主线 → 代表 ETF（单一可信源，Doctor 核实后改这里）─────────────────
# 复合主线用 list（篮子，超额等权平均）；单主线用单元素 list。
THEME_ETF = {
    "光模块/CPO/光通信/光纤": ["515880.SH"],   # 通信ETF国泰(190亿)；备515050
    "半导体/芯片/半导体材料":  ["159995.SZ"],   # 芯片ETF(254亿)
    "机器人":                 ["562500.SH"],   # 机器人ETF华夏
    "光伏":                   ["515790.SH"],   # 华泰柏瑞中证光伏产业(132亿,最大)
    "新能源电池/锂电/储能/固态": ["159566.SZ"],  # 新能源电池ETF易方达
    "电力/电网/算电协同/燃气轮机": ["159611.SZ"], # 电力ETF广发；电网备159326
    "创新药/医药/CRO":         ["159992.SZ"],   # 创新药ETF
    "军工":                   ["512660.SH"],   # 军工ETF
    "商业航天/卫星":           ["563230.SH"],   # 卫星ETF(近似,Doctor确认OK)
    "消费电子/华为/鸿蒙":       ["561600.SH"],   # 消费电子ETF
    "AI软件/应用":            ["515230.SH"],    # 软件ETF
    "白酒/消费":              ["512690.SH"],    # 酒ETF
    "券商/金融":              ["512880.SH"],    # 证券ETF
    # 大宗/金属（Doctor 2026-06-10 补锚，原覆盖洞）
    "黄金/贵金属":            ["518880.SH"],    # 黄金ETF·现货金价锚；矿业股β备159321/517520
    "稀土":                   ["516780.SH"],    # 稀土ETF·中证稀土产业；备159713
    "钨/小金属":              ["159608.SZ"],    # 稀有金属ETF(钨钼锗锂稀土)·无纯钨ETF代理
    "有色金属":               ["512400.SH"],    # 有色金属ETF·铝/铜/泛金属代理
    # 复合主线（篮子）
    "AI算力/AI硬件/科技硬件":  ["515880.SH", "159995.SZ"],  # 通信+芯片篮子
}
BENCHMARK = "510300.SH"   # 沪深300ETF（超额基准）

# ── 主线 → 个股篮子（无合适 ETF 的主线；行情取 stock_daily，等权，按当日可用只数降级）──
# 与 THEME_ETF 分开放：all_codes() 只拉 ETF，个股行情由行情库编排器负责，本脚本不取。
# 半导体设备（Doctor 2026-12-03 裁）：前道、后道、封装及晶圆制造的设备厂商，不含材料商。
#   市面无纯设备 ETF（「半导体设备 ETF」跟踪的指数含约三成材料与电子化学品），故自建篮子。
#   成份与口径见 brain/烛照九阴/architecture/决策记录.md 2026-12-03 条；芯碁微装为 Doctor 点名例外。
THEME_STOCK = {
    "半导体设备": ["002371.SZ", "688012.SH", "688072.SH", "688120.SH", "688082.SH",   # 北方华创 中微公司 拓荆科技 华海清科 盛美上海
                  "688037.SH", "688361.SH", "300604.SZ", "301629.SZ", "688630.SH"],  # 芯源微 中科飞测 长川科技 矽电股份 芯碁微装
}
# 全部「一等」主线（ETF 锚 + 个股篮子锚），展示与取数用；键不得重名
assert not (set(THEME_ETF) & set(THEME_STOCK)), "THEME_ETF 与 THEME_STOCK 键重名"
THEMES_ALL = {**THEME_ETF, **THEME_STOCK}


def load_stock_px(md, scale=1.0, date_cap=None):
    """读 THEME_STOCK 全部成份的日收益 → {ts_code: {trade_date: pct_chg*scale}}。
    scale=0.01 得小数口径（与各消费方把 theme_etf_daily.pct_chg 除以 100 的做法一致）。
    读不到（表缺、库不可读）返回空 dict，由调用方按缺数处理，不填 0。"""
    codes = sorted({c for cs in THEME_STOCK.values() for c in cs})
    out = {}
    if not codes:
        return out
    q = ("SELECT trade_date, ts_code, pct_chg FROM stock_daily WHERE ts_code IN (%s) "
         "AND pct_chg IS NOT NULL" % ",".join("?" * len(codes)))
    args = list(codes)
    if date_cap:
        q += " AND trade_date<=?"
        args.append(date_cap)
    try:
        for d, c, p in md.execute(q + " ORDER BY trade_date", args):
            out.setdefault(c, {})[d] = p * scale
    except Exception:
        return {}
    return out

def all_codes():
    s = set([BENCHMARK])
    for v in THEME_ETF.values():
        s.update(v)
    return sorted(s)

def get_pro():
    import tushare as ts
    tok = _os.environ.get("TUSHARE_TOKEN")
    if not tok:
        # Keychain
        try:
            import subprocess
            tok = subprocess.check_output(
                ["security", "find-generic-password", "-s", "tushare_pro", "-w"],
                text=True).strip()
        except Exception:
            pass
    if not tok:
        p = _os.path.expanduser("~/.tushare/token")
        if _os.path.exists(p):
            tok = open(p).read().strip()
    if not tok:
        logger.error("❌ 未找到 TUSHARE_TOKEN（env / Keychain tushare_pro / ~/.tushare/token）")
        _sys.exit(1)
    ts.set_token(tok)
    return ts.pro_api()

def ensure_table(conn):
    # ⚠️ close 为 fund_daily 未复权价：份额折算/分红日 close 环比失真
    #   （实测 516780@20260525 close −49.8% 而真实 +0.31%；510300@20260119 亦有污点）。
    #   日收益一律用 pct_chg（接口已对折算校正），禁止任何 close 环比。close 仅留展示/校验。
    conn.execute("""
        CREATE TABLE IF NOT EXISTS theme_etf_daily (
            trade_date TEXT,
            etf_code   TEXT,
            close      REAL,
            pct_chg    REAL,
            is_benchmark INTEGER DEFAULT 0,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (trade_date, etf_code)
        )
    """)
    conn.commit()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="from_date", default="20250101", help="起始 YYYYMMDD")
    ap.add_argument("--to", dest="to_date", default=None, help="结束 YYYYMMDD(默认今天)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    to_date = args.to_date or time.strftime("%Y%m%d")

    codes = all_codes()
    logger.info(f"待拉 ETF {len(codes)} 只 [{args.from_date}→{to_date}]: {codes}")
    if args.dry_run:
        try:
            from fetch_index_daily import INDICES
            logger.info(f"  附带指数真身 {list(INDICES)}")
        except Exception:
            pass
        logger.info("dry-run，仅列出，不写库"); return

    pro = get_pro()
    conn = sqlite3.connect(MARKET_DB)
    ensure_table(conn)
    total = 0
    for c in codes:
        try:
            df = pro.fund_daily(ts_code=c, start_date=args.from_date, end_date=to_date)
        except Exception as e:
            logger.error(f"  ✗ {c}: {e}"); continue
        if df is None or df.empty:
            logger.info(f"  - {c}: 无数据"); continue
        isb = 1 if c == BENCHMARK else 0
        rows = [(r.trade_date, c, float(r.close), float(r.pct_chg), isb)
                for r in df.itertuples()]
        conn.executemany(
            "INSERT OR REPLACE INTO theme_etf_daily(trade_date,etf_code,close,pct_chg,is_benchmark) "
            "VALUES (?,?,?,?,?)", rows)
        conn.commit()
        total += len(rows)
        logger.info(f"  ✓ {c}: {len(rows)} 行")
        time.sleep(0.3)   # 限频友好
    # ── 大盘基准指数真身（2026-09-01 Doctor 裁「换指数真身」· ERR-20260901-002）──
    # 与 ETF 同批同连接拉取（原子性·班 prompt 零改动）；失败不阻断 ETF 已写部分。
    try:
        from fetch_index_daily import pull_indices, INDICES
        logger.info(f"  附带指数真身 {list(INDICES)} ...")
        total += pull_indices(conn, pro, args.from_date, to_date)
    except Exception as e:
        logger.error(f"  ✗ 指数真身拉取失败（ETF 部分已写）: {e}")
    logger.info(f"\n✅ 完成，写入 {total} 行 → market_data.db（theme_etf_daily + cn_index_daily）")
    conn.close()

if __name__ == "__main__":
    main()
