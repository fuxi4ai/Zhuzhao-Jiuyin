#!/usr/bin/env python3
"""两份 SQLite 库逐表行数差额（只读）——课件入库日志「入库 M 条」的唯一来源。

用法：python3 tools/db_row_delta.py --before <入库前库> --after <入库后库> [--json]
输出：Markdown 表（只列有变化的表）+ 合计行 `TOTAL_ADDED=<n>`；--json 输出机器可读结果。
退出码：0＝正常；2＝有表行数减少（违反「只增不减」）；1＝参数/读库错误。
来由：ERR-20261117-005（11-17 入库日志手填合计 22，库里实增 15）——合计一律由本脚本算出后贴入，不手填。
"""
import argparse, json, sqlite3, sys
from pathlib import Path


def table_counts(db: Path) -> dict:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        names = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        return {n: con.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in names}
    finally:
        con.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--before", required=True, type=Path)
    ap.add_argument("--after", required=True, type=Path)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    for p in (a.before, a.after):
        if not p.is_file():
            print(f"ERROR: 库不存在：{p}", file=sys.stderr)
            return 1
    try:
        b, c = table_counts(a.before), table_counts(a.after)
    except sqlite3.Error as e:
        print(f"ERROR: 读库失败：{e}", file=sys.stderr)
        return 1
    rows = []
    for t in sorted(set(b) | set(c)):
        d = c.get(t, 0) - b.get(t, 0)
        if d or (t in b) != (t in c):
            rows.append({"table": t, "before": b.get(t), "after": c.get(t), "delta": d})
    added = sum(r["delta"] for r in rows if r["delta"] > 0)
    shrunk = [r for r in rows if r["delta"] < 0]
    if a.json:
        print(json.dumps({"tables_total": len(set(b) | set(c)), "changed": rows,
                          "total_added": added, "shrunk": [r["table"] for r in shrunk]}, ensure_ascii=False))
    else:
        print("| 表 | 入库前 | 入库后 | 差额 |\n|---|---|---|---|")
        for r in rows:
            print(f"| {r['table']} | {r['before']} | {r['after']} | {r['delta']:+d} |")
        print(f"\n共 {len(set(b) | set(c))} 张表，{len(rows)} 张有变化。")
        print(f"TOTAL_ADDED={added}")
        if shrunk:
            print("SHRUNK=" + ",".join(r["table"] for r in shrunk))
    return 2 if shrunk else 0


if __name__ == "__main__":
    sys.exit(main())
