"""独立复核工具的测试。

这个工具的价值在于"它是错的就会说错"——所以测试重点不是它能通过干净库，
而是**库被动过手脚时它必须抓出来**。每条篡改都对应一条 FAIL。
"""

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT))

import audit_independent as audit  # noqa: E402

from ledger.database import Database  # noqa: E402


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "audit.db"
        db = Database(self.db_path)
        db.create_record("2026-10-08", "单位刷卡", "蓝本单位", "王建国", [
            {"code": "ultrasound", "quantity": 1, "unit_price_cents": 35100, "refund_cents": 3510},
            {"code": "lab", "quantity": 1, "unit_price_cents": 11300, "refund_cents": 3390},
        ])
        db.create_record("2026-10-09", "钱条", "顺丰72", "孙立", [
            {"code": "ecg", "quantity": 2, "unit_price_cents": 2500, "refund_cents": 200},
        ])
        self.db = db

    def tearDown(self):
        self.temp.cleanup()

    # -- 辅助 --

    def _exec(self, sql, *params):
        con = sqlite3.connect(str(self.db_path))
        con.execute(sql, params)
        con.commit()
        con.close()

    def _titles(self, level):
        a = audit.run(self.db_path)
        return [r["title"] for r in a.rows if r["level"] == level]

    # -- 干净库 --

    def test_clean_database_has_no_failures(self):
        a = audit.run(self.db_path)
        self.assertEqual(a.fails, [], "干净库不应出现不一致项")
        # v1.12 起折后是人工填的，自检只看金额是否合法（非负整数分）
        self.assertIn("① 明细行折后金额合法（非负整数分）",
                      [r["title"] for r in a.rows if r["level"] == "PASS"])

    def test_global_total_check_is_exact(self):
        a = audit.run(self.db_path)
        row = next(r for r in a.rows if r["title"].startswith("③ 全局总额"))
        self.assertEqual(row["level"], "PASS")
        # 3510 + 3390 + 200*2 = 7300 分
        self.assertEqual(row["actual"], "¥73.00")

    # -- 人为破坏，必须被抓到 --

    def test_detects_record_total_mismatch(self):
        self._exec("UPDATE records SET total_cents = total_cents + 100 WHERE id = 1")
        fails = self._titles("FAIL")
        self.assertIn("② 记录合计 = 明细合计", fails)
        self.assertIn("③ 全局总额两条路径一致（表头汇总 vs 明细汇总）", fails)

    def test_detects_negative_line_amount(self):
        """折后改成负数必须被抓到（派生关系已取消，只校验金额本身合法）。"""
        self._exec("UPDATE record_items SET final_amount_cents = -1 WHERE id = 1")
        self.assertIn("① 明细行折后金额合法（非负整数分）", self._titles("FAIL"))

    def test_detects_orphan_lines(self):
        self._exec("UPDATE record_items SET record_id = 999 WHERE id = 1")
        fails = self._titles("FAIL")
        self.assertIn("④ 无孤儿明细", fails)
        self.assertIn("② 记录合计 = 明细合计", fails)

    def test_detects_negative_quantity(self):
        self._exec("UPDATE record_items SET quantity = -1 WHERE id = 1")
        self.assertIn("⑦ 明细数值边界：数量 ≥ 1", self._titles("FAIL"))

    def test_detects_bad_date_format(self):
        self._exec("UPDATE records SET record_date = '2026/10/08' WHERE id = 1")
        self.assertIn("⑫ 记录日期均为 YYYY-MM-DD", self._titles("FAIL"))

    # -- 提示级：不当成 BUG，但要报出来 --

    def test_final_over_price_is_warning_not_failure(self):
        # 同步改表头合计，只留下"折后 > 单价×数量"这一个问题，避免连带触发②
        self._exec("UPDATE record_items SET final_amount_cents = 99999 WHERE id = 1")
        self._exec("UPDATE records SET total_cents = "
                   "(SELECT SUM(final_amount_cents) FROM record_items WHERE record_id = 1) "
                   "WHERE id = 1")
        a = audit.run(self.db_path)
        self.assertEqual(a.fails, [])
        warns = [r["title"] for r in a.rows if r["level"] == "WARN"]
        self.assertIn("⑧ 折后大于该项收费", warns)

    def test_exit_codes(self):
        # 新库的记录没有记账人，会有一条 WARN，退出码 3；关键是不能报 2
        self.assertNotEqual(audit.main(["--db", str(self.db_path)]), 2)
        self._exec("UPDATE records SET total_cents = 1 WHERE id = 1")
        self.assertEqual(audit.main(["--db", str(self.db_path)]), 2)


if __name__ == "__main__":
    unittest.main()
