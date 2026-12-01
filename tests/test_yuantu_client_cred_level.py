"""渊图可信度 P→C 读入翻译（2026-12-01 · 渊图 rules/confidence_levels.md：P0–P3 改 C0–C3，只换字母）。

本侧 source_plevel、recap.db 历史与日报「机制×信源」矩阵用 P 词汇（P1/P2/—），
yuantu_client._best_source 读到渊图 C 级须译回同数字 P 级；旧 P 级数据照旧可读。
"""
import os, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import yuantu_client as yc  # noqa: E402


class YuantuCredLevelTest(unittest.TestCase):
    def test_c_level_translated_to_p(self):
        n = {"data_sources": [{"confidence_level": "C2", "data_vintage": "2026-11-01"},
                              {"confidence_level": "C1", "data_vintage": "2026-10-01"}]}
        self.assertEqual(yc._best_source(n), ("P1", "2026-11-01"))

    def test_c3_and_legacy_p_still_ranked(self):
        self.assertEqual(yc._best_source({"data_sources": [{"confidence_level": "C3"}]})[0], "P3")
        self.assertEqual(yc._best_source({"data_sources": [{"confidence_level": "P0"}, {"confidence_level": "C2"}]})[0], "P0")

    def test_unknown_levels_ignored(self):
        # 不认识的档（如已废的 C4/P4、带注释的「C2（转述）」）不进最佳档，与迁移前对未知值的处理一致
        self.assertEqual(yc._best_source({"data_sources": [{"confidence_level": "C4"}]})[0], None)
        self.assertEqual(yc._best_source({"data_sources": [{"confidence_level": "C2（转述）"}]})[0], None)


if __name__ == "__main__":
    unittest.main()
