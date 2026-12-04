#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
按代码回填 stock_daily 的历史区间（个股篮子主线用）· 2026-12-03
-----------------------------------------------------------------
背景：stock_daily 全市场口径自 20260603 起；此前只有少数代码有历史。个股篮子主线
（scripts/fetch_theme_etf.py 的 THEME_STOCK）需要成份在更早区间的 pct_chg。
本脚本按代码取 Tushare daily（与 ingest_stock_daily.py 同接口、同字段），INSERT OR IGNORE，
已有的行一律不动。

用法：
  python3 ops/backfill_stock_daily_codes.py --theme 半导体设备 --from 20250102 --to 20260602            # 默认只比对不写库
  python3 ops/backfill_stock_daily_codes.py --theme 半导体设备 --from 20250102 --to 20260602 --apply    # 写库（Doctor 终端执行）

默认（不带 --apply）：只读打开库，报告每只「接口行数 / 库内已有 / 待写入」，并对库内已有的行
逐日比对 pct_chg（口径核对）；任何一只取数失败或比对有差 → 退出码 1。
--apply：先核无 -wal/-journal 残留，再写；写后回读行数，对不上 → 退出码 1。
"""
import os, sys, json, time, sqlite3, argparse, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, ROOT)
DB = os.path.expanduser("~/Documents/Database/Market-Data/market_data.db")
ENVFILE = os.path.expanduser("~/Documents/Database/.env")
API = "http://api.tushare.pro"
FIELDS = "ts_code,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount"


def read_token():
    for line in open(ENVFILE, encoding="utf-8"):
        line = line.strip()
        if line.startswith("TUSHARE_TOKEN="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit("❌ 没在 ~/Documents/Database/.env 读到 TUSHARE_TOKEN")


def api_daily(token, code, d0, d1, retries=3):
    body = json.dumps({"api_name": "daily", "token": token,
                       "params": {"ts_code": code, "start_date": d0, "end_date": d1},
                       "fields": FIELDS}).encode()
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(API, data=body, headers={"Content-Type": "application/json"})
            r = json.loads(urllib.request.urlopen(req, timeout=30).read().decode())
            if r.get("code") != 0:
                raise RuntimeError(f"tushare code={r.get('code')} msg={r.get('msg')}")
            return r["data"]["fields"], r["data"]["items"]
        except Exception as e:
            last = e
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"{code} 取数失败：{last}")


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--theme", help="THEME_STOCK 里的主线名，如 半导体设备")
    g.add_argument("--codes", help="逗号分隔的 ts_code")
    ap.add_argument("--from", dest="d0", required=True)
    ap.add_argument("--to", dest="d1", required=True)
    ap.add_argument("--apply", action="store_true", help="写库；缺省只比对")
    a = ap.parse_args()
    if a.theme:
        from fetch_theme_etf import THEME_STOCK
        if a.theme not in THEME_STOCK:
            raise SystemExit(f"❌ THEME_STOCK 里没有「{a.theme}」")
        codes = list(THEME_STOCK[a.theme])
    else:
        codes = [c.strip() for c in a.codes.split(",") if c.strip()]
    token = read_token()

    if a.apply:
        for suf in ("-wal", "-journal"):
            if os.path.exists(DB + suf):
                raise SystemExit(f"❌ 发现 {DB}{suf}：库正被写或上次写未收尾，先查清再回填")
        con = sqlite3.connect(DB, timeout=30)
    else:
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)

    if not (a.d0.isdigit() and a.d1.isdigit() and len(a.d0) == 8 and len(a.d1) == 8 and a.d0 <= a.d1):
        raise SystemExit("❌ --from/--to 须为 YYYYMMDD 且 from ≤ to")
    bad = 0
    tot_new = 0
    wrote = []
    for code in codes:
        try:
            fields, items = api_daily(token, code, a.d0, a.d1)
        except Exception as e:
            print(f"❌ {e}")
            bad += 1
            continue
        if not items:      # 接口返回 0 行：代码写错、权限不足或区间无交易，一律按异常报，不当成功
            print(f"❌ {code}  接口返回 0 行")
            bad += 1
            continue
        if list(fields) != FIELDS.split(","):
            print(f"❌ {code}  接口返回列与预期不符：{fields}")
            bad += 1
            continue
        ip, idt = fields.index("pct_chg"), fields.index("trade_date")
        have = dict(con.execute("SELECT trade_date, pct_chg FROM stock_daily WHERE ts_code=? AND trade_date BETWEEN ? AND ?",
                                (code, a.d0, a.d1)).fetchall())
        diff = [(it[idt], have[it[idt]], it[ip]) for it in items
                if it[idt] in have and (have[it[idt]] is None or it[ip] is None or abs(have[it[idt]] - it[ip]) > 1e-6)]
        new = [it for it in items if it[idt] not in have]
        if not diff:
            tot_new += len(new)
        flag = "✅" if not diff else "❌"
        print(f"{flag} {code}  接口 {len(items)} 行 · 库内已有 {len(have)} · 待写入 {len(new)} · 已有行 pct_chg 不一致 {len(diff)}"
              + (f"  例 {diff[:2]}" if diff else ""))
        if diff:
            bad += 1
        if a.apply and new and not diff:
            ph = ",".join("?" * len(fields))
            con.executemany(f"INSERT OR IGNORE INTO stock_daily ({','.join(fields)}) VALUES ({ph})", new)
            con.commit()
            wrote.extend((code, it[idt]) for it in new)
            after = con.execute("SELECT COUNT(*) FROM stock_daily WHERE ts_code=? AND trade_date BETWEEN ? AND ?",
                                (code, a.d0, a.d1)).fetchone()[0]
            if after != len(have) + len(new):
                print(f"❌ {code} 写后回读 {after} 行 ≠ 预期 {len(have) + len(new)}")
                bad += 1
        time.sleep(0.4)
    if a.apply and wrote:   # 落一份本次新写入行的清单，回滚时按它删（INSERT OR IGNORE 不动既有行）
        os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
        lst = os.path.join(ROOT, "logs", f"backfill_stock_daily_{time.strftime('%Y-%m-%d_%H%M%S')}.tsv")
        with open(lst, "w", encoding="utf-8") as fh:
            fh.write("ts_code\ttrade_date\n" + "\n".join(f"{c}\t{d}" for c, d in wrote) + "\n")
        print(f"📄 本次新写入行清单 → {lst}")
    print(f"—— {'已写入' if a.apply else '待写入（未写库）'}合计 {len(wrote) if a.apply else tot_new} 行 · 异常 {bad} 只（有异常的代码未写入）")
    con.close()
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
