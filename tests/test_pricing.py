# -*- coding: utf-8 -*-
"""价格导入（ledger/pricing.py）的统计口径测试。

这些断言的意义：价格一旦算错，每一笔新账的金额都是错的，而且错得很隐蔽。
所以把三条口径（排除 0 价、成对取众数、数量列不设价）逐条钉死。
"""
import sqlite3
import tempfile
import unittest
from collections import Counter
from pathlib import Path

import openpyxl

from ledger.pricing import (normalize_label, scan_workbook, suggest_all)

REAL_OCTOBER = Path(__file__).resolve().parents[1] / "artifacts" / "10月.xlsx"


def build_workbook(path, headers, rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "单位刷卡"
    ws.append(headers)
    for row in rows:
        ws.append(row)
    wb.save(path)
    return path


class PairModeTests(unittest.TestCase):
    """单价与返款必须成对取众数，不能分别取。"""

    def test_does_not_mix_price_and_refund_from_different_rows(self):
        # 台账里真实存在：486 配 145.8 和 486 配 48.6 各 2 条，351 配 35.1 有 3 条。
        # 分别取众数会得到"486 收 35.1 返款"这种根本不存在的组合；
        # 成对取众数才是 351 / 35.1。
        counter = Counter({
            (48600, 14580): 2,
            (48600, 4860): 2,
            (35100, 3510): 3,
        })
        suggestion = suggest_all({"ultrasound": counter})["ultrasound"]
        self.assertEqual(suggestion.price_cents, 35100)
        self.assertEqual(suggestion.refund_cents, 3510)

    def test_alternatives_keep_runner_ups(self):
        counter = Counter({(48600, 14580): 2, (35100, 3510): 3})
        suggestion = suggest_all({"x": counter})["x"]
        self.assertEqual(suggestion.alternatives[0][:2], (35100, 3510))
        self.assertIn((48600, 14580), [pair[:2] for pair in suggestion.alternatives])


class ZeroPriceTests(unittest.TestCase):
    """单价 0 表示这次没收钱，不是"最常见的价是 0"。"""

    def test_zero_price_rows_are_excluded(self):
        counter = Counter({(0, 0): 50, (2500, 200): 3})
        suggestion = suggest_all({"ecg": counter})["ecg"]
        self.assertEqual(suggestion.price_cents, 2500)
        self.assertEqual(suggestion.refund_cents, 200)

    def test_all_zero_means_no_suggestion(self):
        counter = Counter({(0, 0): 8})
        self.assertNotIn("pathology", suggest_all({"pathology": counter}))


class QuantityColumnTests(unittest.TestCase):
    """台账「普检」列填的是人数，不是钱。"""

    def test_quantity_only_column_gets_no_price(self):
        counter = Counter({(300, None): 1151, (100, None): 645})
        suggestion = suggest_all({"general": counter}, quantity_only={"general"})["general"]
        self.assertEqual(suggestion.price_cents, 0)
        self.assertEqual(suggestion.refund_cents, 0)
        self.assertTrue(suggestion.quantity_only)

    def test_general_is_always_quantity_only(self):
        # 即使调用方忘了传 quantity_only，普检也不能被定价
        suggestion = suggest_all({"general": Counter({(300, None): 5})})["general"]
        self.assertEqual(suggestion.price_cents, 0)


class LowSampleTests(unittest.TestCase):
    def test_low_sample_is_flagged_but_still_suggested(self):
        suggestion = suggest_all({"dr": Counter({(9900, 990): 2})}, min_samples=10)["dr"]
        self.assertTrue(suggestion.low_samples)
        self.assertEqual(suggestion.price_cents, 9900)

    def test_enough_samples_is_not_flagged(self):
        counter = Counter({(9900, 990): 12})
        self.assertFalse(suggest_all({"bone": counter}, min_samples=10)["bone"].low_samples)


class LabelTests(unittest.TestCase):
    def test_normalize_handles_fullwidth_and_spaces(self):
        self.assertEqual(normalize_label("无痛肠镜＋胃镜"), normalize_label("无痛肠镜+胃镜"))
        self.assertEqual(normalize_label("CT 4楼"), normalize_label("CT4楼"))

    def test_unknown_label_is_reported_not_written(self):
        with tempfile.TemporaryDirectory() as temp:
            path = build_workbook(
                Path(temp) / "x.xlsx",
                ["日期", "单位", "姓名", "金额", "火星检查原价", "折后"],
                [["10.1", "某单位", "张三", 0, 100, 10]],
            )
            scan = scan_workbook(path)
        self.assertIn("label:火星检查原价", scan.counters)

    def test_name_match_rescues_fullwidth_label(self):
        with tempfile.TemporaryDirectory() as temp:
            path = build_workbook(
                Path(temp) / "x.xlsx",
                ["日期", "单位", "姓名", "金额", "无痛肠镜＋胃镜", "折后"],
                [["10.1", "某单位", "张三", 0, 933.5, 560.1]],
            )
            scan = scan_workbook(path, known_names={"无痛肠镜+胃镜": "combined"})
        self.assertIn("combined", scan.counters)


class DiscountRatioTests(unittest.TestCase):
    """血库/病理的"折扣"列可能写成 0.3 这样的比例，要按比例算金额。"""

    def test_ratio_is_converted_to_amount(self):
        with tempfile.TemporaryDirectory() as temp:
            path = build_workbook(
                Path(temp) / "x.xlsx",
                ["日期", "单位", "姓名", "金额", "血库原价", "折扣"],
                [["10.1", "某单位", "张三", 0, 135, 0.3]],
            )
            scan = scan_workbook(path)
        suggestion = suggest_all(scan.counters)["blood"]
        self.assertEqual(suggestion.price_cents, 13500)
        self.assertEqual(suggestion.refund_cents, 4050)


class ScanLayoutTests(unittest.TestCase):
    def test_scans_columns_and_quantity_flag(self):
        with tempfile.TemporaryDirectory() as temp:
            path = build_workbook(
                Path(temp) / "x.xlsx",
                ["日期", "单位", "姓名", "金额", "普检", "彩超原价", "折后", "心电图", "折后"],
                [
                    ["10.1", "某单位", "张三", 0, 3, 351, 35.1, 25, 2],
                    ["10.1", "某单位", "李四", 0, 1, 486, 145.8, 25, 2],
                    ["10.2", "某单位", "王五", 0, 2, 351, 35.1, None, None],
                    ["10.2", "某单位", "赵六", 0, 1, 0, 0, None, None],
                ],
            )
            scan = scan_workbook(path)

        self.assertIn("general", scan.quantity_only)
        self.assertEqual(scan.counters["ultrasound"][(35100, 3510)], 2)
        self.assertEqual(scan.counters["ultrasound"][(48600, 14580)], 1)
        suggestion = suggest_all(scan.counters, quantity_only=scan.quantity_only)["ultrasound"]
        self.assertEqual((suggestion.price_cents, suggestion.refund_cents), (35100, 3510))
        ecg = suggest_all(scan.counters, quantity_only=scan.quantity_only)["ecg"]
        self.assertEqual((ecg.price_cents, ecg.refund_cents), (2500, 200))


@unittest.skipUnless(REAL_OCTOBER.exists(), "缺少 10 月台账样本")
class RealOctoberTests(unittest.TestCase):
    """拿真实 10 月台账跑一遍，确认主流价与人工核对结果一致。"""

    @classmethod
    def setUpClass(cls):
        cls.scan = scan_workbook(REAL_OCTOBER)
        cls.suggestions = suggest_all(cls.scan.counters,
                                      quantity_only=cls.scan.quantity_only,
                                      total_rows=cls.scan.total_rows)

    def test_common_projects(self):
        expect = {
            "ecg": (2500, 200),
            "bone": (9900, 990),
            "artery": (10900, 1090),
            "chest": (4700, 500),
            "hearing": (2680, 804),
            "ct4": (21300, 2200),
            "ultrasound": (35100, 3510),
            "lab": (11300, 3390),
            "c13": (12672, 3801),
        }
        for code, pair in expect.items():
            with self.subTest(code=code):
                sug = self.suggestions[code]
                self.assertEqual((sug.price_cents, sug.refund_cents), pair)

    def test_general_never_priced(self):
        self.assertTrue(self.suggestions["general"].quantity_only)
        self.assertEqual(self.suggestions["general"].price_cents, 0)

    def test_high_confidence_share(self):
        # 心电图 99.5%、骨密度 98.5%，主流值必须占绝对多数
        self.assertGreater(self.suggestions["ecg"].share, 95)
        self.assertGreater(self.suggestions["bone"].share, 95)


class ApplyTests(unittest.TestCase):
    """写库口径：只动价格两列，不碰数量、名称与历史记录。"""

    def test_apply_only_touches_price_columns(self):
        from tools.import_prices import apply_prices

        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "p.db"
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE items (code TEXT PRIMARY KEY, name TEXT, price_cents INT, "
                        "refund_cents INT, default_quantity INT, sort_order INT)")
            con.execute("INSERT INTO items VALUES ('ecg','心电图',0,0,2,0)")
            con.commit()
            con.close()

            apply_prices(db, [("ecg", 2500, 200)])
            con = sqlite3.connect(db)
            row = con.execute("SELECT price_cents, refund_cents, default_quantity FROM items").fetchone()
            con.close()
        self.assertEqual(row, (2500, 200, 2))

    def test_apply_is_idempotent(self):
        from tools.import_prices import apply_prices

        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "p2.db"
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE items (code TEXT PRIMARY KEY, name TEXT, price_cents INT, "
                        "refund_cents INT, default_quantity INT, sort_order INT)")
            con.execute("INSERT INTO items VALUES ('lab','化验',0,0,1,0)")
            con.commit()
            con.close()
            apply_prices(db, [("lab", 11300, 3390)])
            apply_prices(db, [("lab", 11300, 3390)])
            con = sqlite3.connect(db)
            row = con.execute("SELECT price_cents, refund_cents FROM items").fetchone()
            con.close()
        self.assertEqual(row, (11300, 3390))


if __name__ == "__main__":
    unittest.main()
