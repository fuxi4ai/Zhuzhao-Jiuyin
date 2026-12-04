"""级别读数子进程的 SQLITE_TMPDIR 兜底（2026-12-04 · brain 烛照九阴 ERR-20261203-002 · Doctor 问答板 5A）。

TMPDIR 所在盘剩余 < 512MiB 且未设 SQLITE_TMPDIR、/tmp 可写 → 子进程 env 加 SQLITE_TMPDIR=/tmp，stderr 一行；
空间够时子进程 env 与改前一致。剩余空间、/tmp 可写性、环境变量与子进程全部打桩，不生成日报、不碰行情库。
GDR_PATH 环境变量可指向旧版本做回归对照。
"""
import importlib, importlib.machinery, importlib.util, io, os, sys, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "tools"), os.path.join(ROOT, "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)
if os.environ.get("GDR_PATH"):
    _ld = importlib.machinery.SourceFileLoader("gen_daily_report_under_test", os.environ["GDR_PATH"])
    _sp = importlib.util.spec_from_loader(_ld.name, _ld)
    G = importlib.util.module_from_spec(_sp); _ld.exec_module(G)
else:
    G = importlib.import_module("gen_daily_report")

MB = 1024 * 1024


class _Usage:
    def __init__(self, free):
        self.total, self.used, self.free = 10 * 1024 * MB, 0, free


class SqliteTmpdirFallbackTest(unittest.TestCase):
    def _run(self, free, env_extra=None, drop=("SQLITE_TMPDIR",), tmp_writable=True, flag=False):
        seen = []

        def fake_run(cmd, **kw):
            seen.append(kw.get("env"))
            return mock.Mock(returncode=1, stdout="", stderr="stub")

        real_access = os.access

        def fake_access(path, mode, *a, **k):
            if path == "/tmp":
                return tmp_writable
            return real_access(path, mode, *a, **k)

        env = {k: v for k, v in os.environ.items() if k not in drop}
        env["TMPDIR"] = "/fake/sessions/tmp"
        env.update(env_extra or {})
        err = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(G, "NO_SIDE_EFFECTS", flag), \
                mock.patch("subprocess.run", side_effect=fake_run), \
                mock.patch("shutil.disk_usage", return_value=_Usage(free)), \
                mock.patch("os.access", side_effect=fake_access), \
                mock.patch("sys.stderr", err):
            G.grade_section({})
        return seen, err.getvalue()

    def test_low_space_sets_sqlite_tmpdir(self):
        seen, err = self._run(25 * MB)
        self.assertTrue(seen)
        for e in seen:
            self.assertIsNotNone(e)
            self.assertEqual(e.get("SQLITE_TMPDIR"), "/tmp")
            self.assertEqual(e.get("TMPDIR"), "/fake/sessions/tmp")   # 其余环境不动
        self.assertEqual(sum("SQLITE_TMPDIR=/tmp" in l for l in err.splitlines()), 1)

    def test_low_space_with_no_side_effects_keeps_other_env(self):
        seen, _ = self._run(25 * MB, flag=True)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].get("SQLITE_TMPDIR"), "/tmp")
        self.assertEqual(seen[0].get("PYTHONDONTWRITEBYTECODE"), "1")

    def test_enough_space_unchanged(self):
        seen, err = self._run(4096 * MB)
        self.assertTrue(all(e is None for e in seen))     # 默认路径与改前一样不传 env
        self.assertNotIn("SQLITE_TMPDIR=/tmp", err)
        seen, _ = self._run(4096 * MB, flag=True)
        self.assertNotIn("SQLITE_TMPDIR", seen[0])

    def test_existing_sqlite_tmpdir_respected(self):
        seen, err = self._run(25 * MB, env_extra={"SQLITE_TMPDIR": "/custom"})
        self.assertTrue(all(e is None for e in seen))
        self.assertNotIn("SQLITE_TMPDIR=/tmp", err)

    def test_tmp_not_writable_no_fallback(self):
        seen, err = self._run(25 * MB, tmp_writable=False)
        self.assertTrue(all(e is None for e in seen))
        self.assertNotIn("SQLITE_TMPDIR=/tmp", err)


if __name__ == "__main__":
    unittest.main()
