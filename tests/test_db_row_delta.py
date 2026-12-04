import sqlite3, subprocess, sys, json
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1] / "tools" / "db_row_delta.py"


def _db(p, spec):
    con = sqlite3.connect(p)
    for t, n in spec.items():
        con.execute(f'CREATE TABLE "{t}"(x)')
        con.executemany(f'INSERT INTO "{t}" VALUES(?)', [(i,) for i in range(n)])
    con.commit(); con.close()


def _run(*args):
    return subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True)


def test_total_is_sum_of_table_deltas(tmp_path):
    # 复现 ERR-20261117-005 的形状：逐表 1+1+1+1+1+8+2=15（另 processed_kejian +1 计入）
    before = {"recap_daily": 5, "dim1": 5, "dim2": 5, "dim3": 5, "dim4_trade_plan": 5,
              "industry_signals": 5, "dim4_stock_analysis": 5, "processed_kejian": 5, "untouched": 9}
    after = dict(before, recap_daily=6, dim1=6, dim2=6, dim3=6, dim4_trade_plan=6,
                 industry_signals=13, dim4_stock_analysis=7, processed_kejian=6)
    _db(tmp_path / "b.db", before); _db(tmp_path / "a.db", after)
    r = _run("--before", str(tmp_path / "b.db"), "--after", str(tmp_path / "a.db"), "--json")
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["total_added"] == 16
    assert "untouched" not in [x["table"] for x in out["changed"]]


def test_shrink_exits_2(tmp_path):
    _db(tmp_path / "b.db", {"t": 3}); _db(tmp_path / "a.db", {"t": 2})
    r = _run("--before", str(tmp_path / "b.db"), "--after", str(tmp_path / "a.db"))
    assert r.returncode == 2 and "SHRUNK=t" in r.stdout


def test_missing_db_exits_1(tmp_path):
    r = _run("--before", str(tmp_path / "nope.db"), "--after", str(tmp_path / "nope2.db"))
    assert r.returncode == 1


def test_readonly_does_not_modify(tmp_path):
    _db(tmp_path / "b.db", {"t": 1}); _db(tmp_path / "a.db", {"t": 2})
    m0 = (tmp_path / "a.db").read_bytes()
    _run("--before", str(tmp_path / "b.db"), "--after", str(tmp_path / "a.db"))
    assert (tmp_path / "a.db").read_bytes() == m0
