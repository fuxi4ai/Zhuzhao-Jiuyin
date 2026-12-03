"""config.connect_write 写库护栏（ERR-20261111-001 · 2026-12-03）。

只按 /mnt/ 段判挂载盘；云端 VM home 在 /sessions/ 下，$HOME/dbroot 副本必须放行。
sqlite3.connect 被替换成桩，不打开、不创建任何数据库文件。
"""
import os, sys, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import config  # noqa: E402

SENTINEL = object()


class ConnectWriteGuard(unittest.TestCase):
    def setUp(self):
        self._env = mock.patch.dict(os.environ, {}, clear=False)
        self._env.start()
        os.environ.pop("ZZJY_ALLOW_MOUNT_WRITE", None)
        self._conn = mock.patch.object(config.sqlite3, "connect", return_value=SENTINEL)
        self.connect = self._conn.start()

    def tearDown(self):
        self._conn.stop()
        self._env.stop()

    def test_mnt_under_sessions_rejected(self):
        with self.assertRaises(RuntimeError):
            config.connect_write("/sessions/x/mnt/y/recap.db")
        self.connect.assert_not_called()

    def test_plain_mnt_rejected(self):
        with self.assertRaises(RuntimeError):
            config.connect_write("/mnt/data/recap.db")
        self.connect.assert_not_called()

    def test_sessions_home_dbroot_allowed(self):
        self.assertIs(config.connect_write("/sessions/x/dbroot/烛照九阴/recap.db"), SENTINEL)
        self.connect.assert_called_once()

    def test_tmp_allowed(self):
        self.assertIs(config.connect_write("/tmp/x"), SENTINEL)
        self.connect.assert_called_once()

    def test_mnt_allowed_with_explicit_env(self):
        os.environ["ZZJY_ALLOW_MOUNT_WRITE"] = "1"
        self.assertIs(config.connect_write("/sessions/x/mnt/y/recap.db"), SENTINEL)


if __name__ == "__main__":
    unittest.main()
