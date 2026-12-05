#!/usr/bin/env python3
"""自复盘 · 与课件信号的逐日对照（PRD「烛照九阴自复盘取代课件」R4 · 2026-11-17）

并行期内每个交易日一行：课件当天点到了哪些主线，自复盘覆盖了哪些，各自独有哪些。
结果写 data/self_recap/compare.csv；同一交易日重跑会替换该日那一行。

这是对照，不是取数：本脚本只读课件派生的 industry_signals 用来比对，
它的结果不回流进自复盘记录，也不进日报。

「方向相反」这一栏脚本不算。课件信号表没有方向列，方向要靠读文字判断，
由审核的人填 opposite 与 opposite_note 两栏。人工结论跟着两侧内容的版本走：
每行记下自复盘记录与课件当日信号各自的校验值；重跑时两侧有一侧变过，已填的内容照留，
但 opposite_review 标「待复核」，由审核的人重读后清掉这一栏。
非盲写的交易日在 blind 与 note 两栏写明，这一行只验证流程。

两组校验值各有来源，不混用（V.V. 2026-11-18 返修清单）：
  self_sha256、kejian_sha256            本次计算时两侧的版本（读现在的文件和库算出来的）；
  opposite_self_sha256、opposite_kejian_sha256   人工结论所对的版本。只在有依据时才填：
      这一行原先记着两侧版本、审核的人填了结论又没有挂「待复核」，就取那一行当时记着的版本；
      原先没有记版本的旧行，这两栏留空，结论标「待复核」，不拿现在的版本冒充。

历史记录（记录格式 1、2）只认 LEGACY_SHA256 里登记的那几份原件：字节校验值对得上，才按写入时的格式读取、
不过现行校验，note 里写明。别的文件——含改过的历史原件、今天补写的旧日期——一律走现行校验。旧表头的 compare.csv 用 --migrate 显式迁移。
"""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import argparse, csv, datetime, hashlib, json, sqlite3
from pathlib import Path
import config
from tools.self_recap_validate import validate, LEGACY_SCHEMAS

OUT_ROOT = config.PROJECT_ROOT / "data" / "self_recap"
FIELDS = ["trade_date", "kejian_rows", "kejian_rows_no_theme", "kejian_themes", "self_records",
          "self_records_no_theme", "self_themes", "overlap", "only_kejian", "only_self",
          "overlap_list", "only_kejian_list", "only_self_list", "opposite", "opposite_note",
          "opposite_review", "opposite_self_sha256", "opposite_kejian_sha256",
          "blind", "note", "self_sha256", "kejian_sha256", "computed_at"]
# 现行校验（记录格式 3）2026-12-04 起用。此前写成的各期是历史记录，原件不改；这里登记它们的字节校验值，
# 只有校验值对得上的原件才走历史读取。首期 20261116 已订正为记录格式 3，不在此列
LEGACY_SHA256 = {
    "20261117": "ee218df4c627954c91ce87f7b3e60cc8aecf6660c70cbaff6a43ec6beb36d913",
    "20261119": "d8347af7c9a83b8ce5d7326fa968f4aa4adb640c2bdfdc9dae5a82c9e2f4d35c",
    "20261120": "73a6f0d1824b990f0708360a7766d9fc9d458f18469a41f031b36232e398dc6f",
    "20261123": "fedd52eded1c369e70317080a9546d1cd9ff6762477b83f733fdf3a0c69190ce",
    "20261124": "2503b408689f0d0d897ab92466580fdd6a59d3eec00e30dd70506cecce8d897f",
    "20261125": "17fb9f1253f4cd9ab8e669a43df3bec767866467a5258a21d798435fbe4d45a5",
    "20261127": "dccf598ddfd87123b888ef658800e6a181a56eeb2059a9a922e961a45dd2c283",
    "20261130": "b48565f7e85a869cf6e1d7065fe094143cacb82c45552346d2b9a436c2623adc",
    "20261201": "eb532c2511f12fa21d7c94b9a62a5e7a377f6c7c37935488c6fbeae15494ee6a",
    "20261202": "2e1d04e9304b15cbc61568cc9f2fe80b734d88edecf4911f559038912326b492",
    "20261203": "74f8da08a3d99bd37f1ff89a6b336ca383c966c30f7d37c9b461e4bbdbb30735",
}
UNBOUND = "待复核：填写时没有记下两侧版本"


class RecordsError(RuntimeError):
    def __init__(self, reason, errors=()):
        super().__init__(reason)
        self.reason, self.errors = reason, list(errors)


def load_records(rec_path, date, legacy=None):
    """读某个交易日的记录。返回 (doc, 说明)；说明非空表示按历史格式读取、没有过现行校验。
    现行格式走严格校验。历史读取要三样都对：记录格式是 1 或 2、交易日在登记表里、文件的字节校验值与登记的相同；
    读进来只核能否对照：是对象、交易日相符、records 是对象列表、theme 是文字或空。
    legacy 为 {交易日: 校验值}，缺省用 LEGACY_SHA256。"""
    rec_path = Path(rec_path)
    legacy = LEGACY_SHA256 if legacy is None else legacy
    try:
        raw = rec_path.read_bytes()
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, OSError, RecursionError) as e:
        raise RecordsError("RECORDS_UNREADABLE", [f"{type(e).__name__}: {str(e)[:200]}"])
    if not isinstance(doc, dict):
        raise RecordsError("RECORDS_INVALID", ["doc: 须为对象"])
    v = doc.get("schema_version")
    if type(v) is int and v in LEGACY_SCHEMAS:
        if legacy.get(str(date)) != hashlib.sha256(raw).hexdigest():
            raise RecordsError("RECORDS_INVALID", [
                f"doc.schema_version: 记录格式 {v} 是历史格式，只认登记过校验值的历史原件；"
                "这份文件不是登记的那一份（改过，或是新写的），要按现行格式 3 写并过校验"])
        if str(doc.get("trade_date")) != str(date):
            raise RecordsError("DATE_MISMATCH")
        recs = doc.get("records")
        if not isinstance(recs, list) or not all(isinstance(r, dict) for r in recs):
            raise RecordsError("RECORDS_INVALID", ["doc.records: 须为对象列表"])
        if not all(r.get("theme") is None or isinstance(r.get("theme"), str) for r in recs):
            raise RecordsError("RECORDS_INVALID", ["doc.records[].theme: 须为文字或空"])
        return doc, f"历史记录（记录格式 {v}）：按写入时的格式读取，未过现行校验"
    errs = validate(doc, None, rec_path.parent / "inputs.json")
    if errs:
        raise RecordsError("RECORDS_INVALID", errs)
    if doc["trade_date"] != date:
        raise RecordsError("DATE_MISMATCH")
    return doc, ""


def kejian_side(recap_db, date):
    """课件当日入库的信号。date 为 YYYYMMDD。"""
    iso = f"{date[:4]}-{date[4:6]}-{date[6:]}"
    conn = sqlite3.connect(Path(recap_db).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        rows = conn.execute("SELECT COALESCE(etf_anchor,''), COALESCE(keyword,''), COALESCE(signal_content,'') "
                            "FROM industry_signals WHERE date=? AND COALESCE(status,'') != 'retired'",
                            (iso,)).fetchall()
    finally:
        conn.close()
    themes = sorted({r[0] for r in rows if r[0]})
    # 课件一侧的版本：当日每条信号的主线、关键词、正文。人工判方向读的就是这些
    digest = hashlib.sha256(json.dumps(sorted(map(list, rows)), ensure_ascii=False).encode("utf-8")).hexdigest()
    return len(rows), sum(1 for r in rows if not r[0]), themes, digest


def compare(doc, recap_db, records_sha=None, legacy_note=""):
    """records_sha 为 records.json 的字节校验值；不给则按文档内容算。legacy_note 来自 load_records。"""
    date = doc["trade_date"]
    n_rows, n_blank, k_themes, k_digest = kejian_side(recap_db, date)
    if records_sha is None:
        records_sha = hashlib.sha256(json.dumps(doc, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    notes = []
    if n_rows == 0:
        notes.append("当日无课件入库")
    if doc.get("blind") is False:
        notes.append("非盲写：这一行只验证流程，不作证据")
    elif doc.get("blind") is not True:
        notes.append("盲写状态记录里没有写明")
    if legacy_note:
        notes.append(legacy_note)
    recs = doc["records"]
    s_themes = sorted({r["theme"] for r in recs if r.get("theme")})
    ks, ss = set(k_themes), set(s_themes)
    return {
        "trade_date": date,
        "kejian_rows": n_rows, "kejian_rows_no_theme": n_blank, "kejian_themes": len(ks),
        "self_records": len(recs), "self_records_no_theme": sum(1 for r in recs if not r.get("theme")),
        "self_themes": len(ss),
        "overlap": len(ks & ss), "only_kejian": len(ks - ss), "only_self": len(ss - ks),
        "overlap_list": "；".join(sorted(ks & ss)),
        "only_kejian_list": "；".join(sorted(ks - ss)),
        "only_self_list": "；".join(sorted(ss - ks)),
        "opposite": "", "opposite_note": "", "opposite_review": "",
        "opposite_self_sha256": "", "opposite_kejian_sha256": "",
        "blind": {True: "是", False: "否"}.get(doc.get("blind"), ""),   # 记录没写明就留空，不猜
        "note": "；".join(notes),
        "self_sha256": records_sha, "kejian_sha256": k_digest,
        "computed_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
    }


def _read(csv_path):
    """读对照表，新旧表头都认。返回 (行列表, 原表头)。表里有本版不认识的列就停下，不悄悄丢掉。"""
    if not csv_path.exists():
        return [], list(FIELDS)
    with csv_path.open(encoding="utf-8", newline="") as f:
        rd = csv.DictReader(f)
        rows = list(rd)
        header = list(rd.fieldnames or [])
    extra = [h for h in header if h not in FIELDS]
    if extra or "trade_date" not in header:
        raise RecordsError("CSV_UNKNOWN_COLUMNS", extra or ["缺 trade_date 列"])
    return [{k: (r.get(k) or "") for k in FIELDS} for r in rows], header


def _write(csv_path, rows):
    rows = sorted(rows, key=lambda r: r["trade_date"])
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = csv_path.with_suffix(".csv.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        # csv 模块默认行尾是 \r\n，git diff --check 会当成行尾空白拦下（GOTCHAS ERR-20261117-002）
        w = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    tmp.replace(csv_path)


def _bind(old):
    """由旧行得出人工结论所对的版本与待复核标记。返回 (opposite_self, opposite_kejian, review)。
    没有人工内容：三项皆空。已经记着所对版本的：照留。没记的：这一行记着两侧版本、且没挂待复核时，
    结论对的就是那两个版本；否则没有依据，留空并标待复核。"""
    if not ((old.get("opposite") or "") + (old.get("opposite_note") or "")).strip():
        return "", "", ""
    review = old.get("opposite_review") or ""
    bs, bk = old.get("opposite_self_sha256") or "", old.get("opposite_kejian_sha256") or ""
    if not review and old.get("self_sha256") and old.get("kejian_sha256"):
        bs, bk = old["self_sha256"], old["kejian_sha256"]     # 审核的人清掉了待复核：结论改对着这一行现记的版本
    if not bs or not bk:
        return "", "", review if review.startswith("待复核") else UNBOUND
    return bs, bk, review


def merge_manual(rows, row):
    """把表里同一交易日已有的人工栏并进新算出的 row：内容照留，所对版本与两侧现版本不同就标待复核。"""
    for old in rows:
        if old["trade_date"] == row["trade_date"]:
            row["opposite"], row["opposite_note"] = old["opposite"], old["opposite_note"]
            bs, bk, review = _bind(old)
            row["opposite_self_sha256"], row["opposite_kejian_sha256"] = bs, bk
            if bs and bk:
                changed = [name for name, bound, k in (("自复盘记录", bs, "self_sha256"), ("课件信号", bk, "kejian_sha256"))
                           if bound != row[k]]
                if changed:
                    review = "待复核：填写后" + "、".join(changed) + "变过"
            row["opposite_review"] = review
    return row


def upsert(csv_path, row):
    rows, _ = _read(csv_path)
    merge_manual(rows, row)
    rows = [r for r in rows if r["trade_date"] != row["trade_date"]] + [{k: row.get(k, "") for k in FIELDS}]
    _write(csv_path, rows)
    return len(rows)


def migrate(csv_path, records_root=None, dry_run=False):
    """旧表显式迁移。只做三件事，不重算计数，也不填「本次计算时的版本」（那是重跑对照的事）：
      1. 表头补齐到现行列；
      2. 有人工结论而没有所对版本的行：按 _bind 的规则绑定或标待复核，原结论与备注逐字保留；
      3. blind 为空的行：该日 records.json 自己写明了 true/false 才填，否则留空。
    重复执行结果不变。返回改动列表 [{trade_date, 列, 原值, 新值}]。"""
    rows, header = _read(csv_path)
    records_root = Path(records_root) if records_root else csv_path.parent
    changes = [{"trade_date": "*", "column": c, "from": "（无此列）", "to": "（新增列）"} for c in FIELDS if c not in header]
    for r in rows:
        new = dict(r)
        new["opposite_self_sha256"], new["opposite_kejian_sha256"], new["opposite_review"] = _bind(r)
        if not new["blind"]:
            try:
                doc = json.loads((records_root / r["trade_date"] / "records.json").read_text(encoding="utf-8"))
                new["blind"] = {True: "是", False: "否"}.get(doc.get("blind") if isinstance(doc, dict) else None, "")
            except (ValueError, OSError):
                pass
        for k in FIELDS:
            if new[k] != r[k]:
                changes.append({"trade_date": r["trade_date"], "column": k, "from": r[k], "to": new[k]})
        r.update(new)
    if not dry_run and (changes or header != FIELDS):
        _write(csv_path, rows)
    return changes


def main():
    ap = argparse.ArgumentParser(description="自复盘与课件信号逐日对照")
    ap.add_argument("--date", help="A 股交易日 YYYYMMDD")
    ap.add_argument("--out-root", type=Path, default=OUT_ROOT)
    ap.add_argument("--dry-run", action="store_true", help="只打印，不写 compare.csv")
    ap.add_argument("--migrate", action="store_true",
                    help="把旧表头的 compare.csv 迁到现行表头：人工结论逐字保留，没有绑定版本的标待复核")
    a = ap.parse_args()
    try:
        _sys.stdout.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError):
        pass

    def fail(reason, errors=()):
        out = {"status": "failed", "reason": reason}
        if errors:
            out["errors"] = list(errors)[:5]
        print(json.dumps(out, ensure_ascii=False))
        raise SystemExit(2)

    csv_path = a.out_root / "compare.csv"
    if a.migrate:
        if a.date:
            fail("MIGRATE_TAKES_NO_DATE")
        if not csv_path.is_file():
            fail(f"NO_CSV: {csv_path}")
        try:
            changes = migrate(csv_path, a.out_root, a.dry_run)
        except RecordsError as e:
            fail(e.reason, e.errors)
        print(json.dumps({"status": "ok", "dry_run": a.dry_run, "csv": str(csv_path), "changes": changes},
                         ensure_ascii=False, indent=1))
        return
    if not a.date:
        fail("NO_DATE: 给 --date，或用 --migrate")
    rec = a.out_root / a.date / "records.json"
    if not rec.is_file():
        fail(f"NO_RECORDS: {rec}")
    try:
        doc, legacy_note = load_records(rec, a.date)
        row = compare(doc, config.RECAP_DB, hashlib.sha256(rec.read_bytes()).hexdigest(), legacy_note)
        if not a.dry_run:
            row["_rows_in_csv"] = upsert(csv_path, row)
        else:                      # 只打印时也把表里已有的人工栏带出来，看得到重跑后会是什么样
            merge_manual(_read(csv_path)[0], row)
    except RecordsError as e:
        fail(e.reason, e.errors)
    print(json.dumps(row, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
