"""dedup_kejian 遇 Raw-Recap 目录缺失须报错退出、库零写入（ERR-20261203-001 · 2026-12-04）。

在临时根下建一个只含 recap.db 副本（processed_kejian 3 行）的目录，用子进程跑真实脚本；不碰生产库。
"""
import hashlib, os, sqlite3, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "dedup_kejian.py"


def _sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


class RawDirMissing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "dbroot"
        (self.root / "烛照九阴").mkdir(parents=True)
        self.db = self.root / "烛照九阴" / "recap.db"
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE processed_kejian(filename TEXT PRIMARY KEY, file_hash TEXT, kejian_date TEXT, processed_at TEXT)")
        con.executemany("INSERT INTO processed_kejian VALUES (?,?,?,?)",
                        [(f"26120{i}a.pdf", f"h{i}", None, "x") for i in range(1, 4)])
        con.commit(); con.close()
        self.before = _sha(self.db)
        self.env = {**os.environ, "ZZJY_DATABASE_ROOT": str(self.root)}
        self.env.pop("ZZJY_RAW_RECAP_DIR", None)
        self.env.pop("ZZJY_ALLOW_MOUNT_WRITE", None)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args, env=None):
        return subprocess.run([sys.executable, str(SCRIPT), *args], env=env or self.env,
                              capture_output=True, text=True)

    def assert_failed_no_write(self, r):
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Raw-Recap", r.stderr)
        self.assertEqual(_sha(self.db), self.before)

    def test_scan_fails(self):
        self.assert_failed_no_write(self.run_cli("scan"))

    def test_record_all_new_fails(self):
        self.assert_failed_no_write(self.run_cli("record", "--all-new"))

    def test_prune_apply_fails(self):
        self.assert_failed_no_write(self.run_cli("prune", "--apply"))

    def test_prune_apply_refuses_when_all_stale(self):
        raw = Path(self.tmp.name) / "raw"; raw.mkdir()   # 目录在但一个课件都没有 → 待删＝全部
        r = self.run_cli("prune", "--apply", env={**self.env, "ZZJY_RAW_RECAP_DIR": str(raw)})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(_sha(self.db), self.before)

    def test_empty_existing_dir_scan_ok(self):
        raw = Path(self.tmp.name) / "raw"; raw.mkdir()   # 目录存在且为空：正常报 0、exit 0
        r = self.run_cli("scan", env={**self.env, "ZZJY_RAW_RECAP_DIR": str(raw)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("共 0 个课件", r.stdout)


if __name__ == "__main__":
    unittest.main()
