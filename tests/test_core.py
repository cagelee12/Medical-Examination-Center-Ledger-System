import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

from ledger.constants import CHANNELS, EXPORT_LAYOUT, ITEM_SPECS, TEMPLATE_HEADERS
from ledger.database import Database, calculate_line_cents, calculate_refund_cents
from ledger.exporter import export_excel, export_stats_excel


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "test.db"
        self.db = Database(self.db_path)

    def tearDown(self):
        self.temp.cleanup()

    def test_defaults_and_price_persistence(self):
        items = self.db.get_items()
        self.assertEqual(len(items), 26)
        # 新库的初始价格必须与常量表一致；这里不写死数字，调价时改常量即可
        doppler = next(x for x in items if x["code"] == "doppler")
        spec = next(x for x in ITEM_SPECS if x.code == "doppler")
        self.assertEqual(doppler["price_cents"], spec.default_price_cents)
        self.assertEqual(doppler["refund_cents"], spec.default_refund_cents)
        self.db.update_prices([{"code": "eye", "price_cents": 12345, "refund_cents": 8500, "default_quantity": 2}])
        reopened = Database(self.db_path)
        eye = next(x for x in reopened.get_items() if x["code"] == "eye")
        self.assertEqual(eye["price_cents"], 12345)
        self.assertEqual(eye["refund_cents"], 8500)
        self.assertEqual(eye["default_quantity"], 2)

    def test_record_crud_and_historical_prices(self):
        lines = [
            {"code": "doppler", "quantity": 1, "unit_price_cents": 10000, "refund_cents": 3000},
            {"code": "eye", "quantity": 2, "unit_price_cents": 5000, "refund_cents": 4000},
        ]
        record_id = self.db.create_record("2026-11-01", "单位刷卡", "测试单位", "张三", lines)
        record = self.db.get_record(record_id)
        self.assertEqual(record["total_cents"], 11000)
        self.assertEqual(record["item_count"] if "item_count" in record else len(record["items"]), 2)

        self.db.update_prices([{"code": "eye", "price_cents": 99900, "refund_cents": 9990}])
        unchanged = self.db.get_record(record_id)
        eye = next(x for x in unchanged["items"] if x["item_code"] == "eye")
        self.assertEqual(eye["unit_price_cents"], 5000)
        self.assertEqual(unchanged["total_cents"], 11000)

        self.db.update_record(
            record_id, "2026-11-02", "钱条", "新单位", "李四",
            [{"code": "eye", "quantity": 1, "unit_price_cents": 6000, "refund_cents": 3000}],
        )
        updated = self.db.get_record(record_id)
        self.assertEqual(updated["total_cents"], 3000)
        self.assertEqual(updated["channel"], "钱条")
        self.assertEqual(len(self.db.list_records(keyword="李四")), 1)
        self.assertEqual(len(self.db.list_records(channel="单位刷卡")), 0)
        self.db.delete_record(record_id)
        self.assertEqual(self.db.list_records(), [])

    def test_user_accounts_and_operator_tracking(self):
        # 首个账户自动成为管理员
        admin_id = self.db.create_user("张会计", "1234")
        users = self.db.get_users()
        self.assertEqual(len(users), 1)
        self.assertEqual(users[0]["is_admin"], 1)
        self.db.create_user("李前台", "8888")
        self.assertEqual(self.db.get_users()[1]["is_admin"], 0)
        # 登录验证
        self.assertIsNotNone(self.db.verify_user("张会计", "1234"))
        self.assertIsNone(self.db.verify_user("张会计", "0000"))
        # 校验规则：账户名必须纯汉字，密码必须纯数字
        with self.assertRaises(ValueError):
            self.db.create_user("zhang3", "1234")
        with self.assertRaises(ValueError):
            self.db.create_user("王五", "12ab")
        with self.assertRaises(ValueError):
            self.db.create_user("张会计", "5678")  # 重名
        # 管理员可以调整（升/降），最后一个管理员不可降级
        li = next(u for u in self.db.get_users() if u["name"] == "李前台")
        self.db.set_user_admin(li["id"], True)
        admins = [u["name"] for u in self.db.get_users() if u["is_admin"]]
        self.assertEqual(sorted(admins), ["张会计", "李前台"])
        self.db.set_user_admin(li["id"], False)
        admins = [u["name"] for u in self.db.get_users() if u["is_admin"]]
        self.assertEqual(admins, ["张会计"])
        with self.assertRaises(ValueError):
            self.db.set_user_admin(admin_id, False)
        # 改密 / 删除保护：最后一个管理员不可删
        self.db.set_user_password(admin_id, "9999")
        self.assertIsNotNone(self.db.verify_user("张会计", "9999"))
        with self.assertRaises(ValueError):
            self.db.delete_user(admin_id)
        li = next(u for u in self.db.get_users() if u["name"] == "李前台")
        self.db.delete_user(li["id"])
        self.assertEqual(len(self.db.get_users()), 1)
        # 台账记录操作人
        rid = self.db.create_record("2026-11-01", "单位刷卡", "单位", "客户", [
            {"code": "doppler", "quantity": 1, "unit_price_cents": 10000, "refund_cents": 3000},
        ], operator="张会计")
        record = self.db.get_record(rid)
        self.assertEqual(record["created_by"], "张会计")
        self.db.update_record(rid, "2026-11-01", "单位刷卡", "单位", "客户改", [
            {"code": "doppler", "quantity": 1, "unit_price_cents": 10000, "refund_cents": 3000},
        ], operator="李前台")
        record = self.db.get_record(rid)
        self.assertEqual(record["created_by"], "张会计")
        self.assertEqual(record["updated_by"], "李前台")
        self.assertEqual(self.db.list_records()[0]["created_by"], "张会计")

    def test_custom_item_and_channel_management(self):
        self.assertEqual(len(self.db.get_channels()), 5)
        item_code = self.db.add_item("心脏彩超", 12345, 3000, 1)
        channel_code = self.db.add_channel("周末团检")
        self.assertEqual(len(self.db.get_items()), 27)
        self.assertEqual(len(self.db.get_channels()), 6)
        self.assertEqual(self.db.get_items()[-1]["code"], item_code)
        self.assertEqual(self.db.get_channels()[-1]["code"], channel_code)
        custom = next(x for x in self.db.get_items() if x["code"] == item_code)
        self.assertFalse(custom["is_fixed"])
        self.assertTrue(custom["enabled"])
        with self.assertRaises(ValueError):
            self.db.add_item("心脏彩超", 100, 100)
        with self.assertRaises(ValueError):
            self.db.add_channel("周末团检")

        record_id = self.db.create_record(
            "2026-11-01", "周末团检", "自定义单位", "赵六",
            [{"code": item_code, "quantity": 1, "unit_price_cents": 12345, "refund_cents": 9876}],
        )
        self.assertEqual(self.db.get_record(record_id)["total_cents"], 9876)
        self.db.set_item_enabled(item_code, False)
        self.db.set_channel_enabled(channel_code, False)
        disabled_item = next(x for x in self.db.get_items() if x["code"] == item_code)
        disabled_channel = next(x for x in self.db.get_channels() if x["code"] == channel_code)
        self.assertFalse(disabled_item["enabled"])
        self.assertFalse(disabled_channel["enabled"])
        unchanged = self.db.get_record(record_id)
        self.assertEqual(unchanged["total_cents"], 9876)
        self.assertEqual(unchanged["items"][0]["item_name"], "心脏彩超")

    def test_calculation_rounding(self):
        self.assertEqual(calculate_line_cents(1001, 3, 33.3), 1000)
        self.assertEqual(calculate_line_cents(10000, 1, 30), 3000)
        # 折后价（返款合计）= 每份返款 × 数量
        self.assertEqual(calculate_refund_cents(300, 2), 600)
        self.assertEqual(calculate_refund_cents(0, 5), 0)

    def test_stats_by_item_month_and_range(self):
        # 彩超：单价 50 元，每份返款 3 元；两次/两个部位共返 6 元
        self.db.create_record(
            "2026-10-15", "单位刷卡", "甲公司", "张三",
            [{"code": "ultrasound", "quantity": 2, "unit_price_cents": 5000, "refund_cents": 300}],
        )
        self.db.create_record(
            "2026-10-20", "钱条", "乙公司", "李四",
            [{"code": "ultrasound", "quantity": 1, "unit_price_cents": 5000, "refund_cents": 300}],
        )
        self.db.create_record(
            "2026-11-02", "单位刷卡", "丙公司", "王五",
            [{"code": "ultrasound", "quantity": 3, "unit_price_cents": 5000, "refund_cents": 300}],
        )

        items = self.db.stats_by_item("2026-10-01", "2026-10-31")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["item_name"], "彩超")
        self.assertEqual(items[0]["record_count"], 2)
        self.assertEqual(items[0]["total_quantity"], 3)
        self.assertEqual(items[0]["total_price_cents"], 15000)
        self.assertEqual(items[0]["total_refund_cents"], 900)

        months = self.db.stats_by_month()
        self.assertEqual([m["month"] for m in months], ["2026-10", "2026-11"])
        self.assertEqual(months[0]["total_refund_cents"], 900)
        self.assertEqual(months[1]["total_refund_cents"], 900)

        totals = self.db.stats_totals()
        self.assertEqual(totals["record_count"], 3)
        self.assertEqual(totals["total_refund_cents"], 1800)
        self.assertEqual(totals["total_price_cents"], 30000)

        # 按类型筛选 + 项目明细
        filtered = self.db.stats_by_item(channel="钱条")
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["total_refund_cents"], 300)
        details = self.db.stats_item_details("ultrasound", "2026-10-01", "2026-10-31")
        self.assertEqual(len(details), 2)
        self.assertEqual(details[0]["person_name"], "李四")  # 按日期倒序
        self.assertEqual(details[0]["final_amount_cents"], 300)
        self.assertEqual(self.db.stats_item_details("ultrasound", "2026-12-01", "2026-12-31"), [])

    def test_stats_export(self):
        self.db.create_record(
            "2026-11-01", "单位刷卡", "甲公司", "张三",
            [{"code": "ultrasound", "quantity": 2, "unit_price_cents": 5000, "refund_cents": 300}],
        )
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "stats.xlsx"
            count = export_stats_excel(self.db, path, "2026-11-01", "2026-11-30")
            self.assertEqual(count, 1)
            wb = load_workbook(path)
            # 2026-11-15 起只有两张表：项目层不摊实收，明细表不再导出
            self.assertEqual(wb.sheetnames, ["各项目汇总", "按月汇总"])
            self.assertEqual(wb["各项目汇总"]["A2"].value, "彩超")
            self.assertEqual(wb["各项目汇总"]["D2"].value, 6, "项目层第 4 列是折后")
            self.assertEqual(wb["按月汇总"]["A2"].value, "2026-11")
            self.assertEqual(wb["按月汇总"]["C2"].value, 100, "按月实收 = 单价 50 × 2")


class ExportTests(unittest.TestCase):
    def test_excel_matches_template_layout(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "export.db")
            record_id = db.create_record(
                "2026-11-01", "单位刷卡", "导出单位", "王五",
                [
                    {"code": "doppler", "quantity": 1, "unit_price_cents": 10000, "refund_cents": 3000},
                    {"code": "eye", "quantity": 2, "unit_price_cents": 5000, "refund_cents": 4000},
                    {"code": "blood", "quantity": 1, "unit_price_cents": 20000, "refund_cents": 10000},
                ],
            )
            self.assertEqual(db.get_record(record_id)["total_cents"], 21000)
            path = Path(temp) / "result.xlsx"
            count = export_excel(db, path)
            self.assertEqual(count, 1)
            wb = load_workbook(path, data_only=False)
            self.assertEqual(wb.sheetnames, list(CHANNELS))
            ws = wb["单位刷卡"]
            self.assertEqual([ws.cell(1, c).value for c in range(1, 56)], list(TEMPLATE_HEADERS))
            # 「金额」= 收费合计（这个人交了多少钱）= 10000 + 2×5000 + 20000 = 40000 分
            # 返款合计 210 元只出现在各项目「折后」列，不再写进「金额」列
            self.assertEqual(ws["D2"].value, 400)
            self.assertEqual(ws["F2"].value, 100)
            self.assertEqual(ws["G2"].value, 80)
            self.assertEqual(ws["V2"].value, 200)
            self.assertEqual(ws["W2"].value, 100)
            self.assertEqual(ws["AX2"].value, 100)
            self.assertEqual(ws["AY2"].value, 30)
            self.assertEqual(ws.max_column, 55)
            self.assertEqual(ws["W2"].number_format, "#,##0.00")

    def test_every_item_exports_to_its_template_columns(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "all-items.db")
            lines = [
                {"code": item.code, "quantity": 1, "unit_price_cents": 10000, "refund_cents": 3330}
                for item in ITEM_SPECS
            ]
            db.create_record("2026-11-01", "禾连", "全部项目", "测试", lines)
            path = Path(temp) / "all-items.xlsx"
            export_excel(db, path)
            wb = load_workbook(path)
            ws = wb["禾连"]
            # 26 个项目各 1 份、单价 100 元：金额列 = 2600 元收费合计，
            # 返款合计 865.8 元只在各「折后」列
            self.assertEqual(ws["D2"].value, 2600)
            for item in ITEM_SPECS:
                original_col, second_col, mode = EXPORT_LAYOUT[item.code]
                if second_col is None:
                    # 无第二列的项目（普检）：模板列记录数量（人数/次数）
                    self.assertEqual(ws.cell(2, original_col).value, 1, item.name)
                    continue
                self.assertEqual(ws.cell(2, original_col).value, 100, item.name)
                # 数量 1 时「每份返款」与「返款合计」同值，两种模式结果一致
                self.assertAlmostEqual(ws.cell(2, second_col).value, 33.3, msg=item.name)

    def test_custom_item_and_channel_export(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "custom.db")
            item_code = db.add_item("心脏彩超", 12345, 9876, 1)
            db.add_channel("周末团检")
            db.add_channel("空类型")
            db.set_channel_enabled(next(x["code"] for x in db.get_channels() if x["name"] == "空类型"), False)
            db.create_record(
                "2026-11-01", "周末团检", "自定义单位", "钱七",
                [{"code": item_code, "quantity": 1, "unit_price_cents": 12345, "refund_cents": 9876}],
            )
            path = Path(temp) / "custom.xlsx"
            export_excel(db, path)
            wb = load_workbook(path)
            self.assertEqual(wb.sheetnames, list(CHANNELS) + ["周末团检"])
            ws = wb["周末团检"]
            self.assertEqual(ws.cell(1, 56).value, "心脏彩超原价")
            self.assertEqual(ws.cell(1, 57).value, "折后")
            self.assertEqual(ws.cell(2, 56).value, 123.45)
            self.assertEqual(ws.cell(2, 57).value, 98.76)
            fixed_ws = wb["单位刷卡"]
            self.assertEqual(fixed_ws.max_column, 57)
            self.assertEqual(fixed_ws.cell(1, 56).value, "心脏彩超原价")

            db.set_item_enabled(item_code, False)
            export_excel(db, path)
            wb2 = load_workbook(path)
            self.assertIn("心脏彩超原价", [wb2["单位刷卡"].cell(1, c).value for c in range(1, 60)])
            self.assertIn("周末团检", wb2.sheetnames)


class LegacyMigrationTests(unittest.TestCase):
    """v1.2 折扣模型的旧库升级到返款模型后，必须能正常保存新台账。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.temp.cleanup()

    def test_legacy_discount_schema_can_save_after_migration(self):
        import sqlite3
        path = Path(self.temp.name) / "legacy.db"
        conn = sqlite3.connect(path)
        conn.executescript(
            """
            CREATE TABLE items (
                code TEXT PRIMARY KEY, name TEXT NOT NULL,
                price_cents INTEGER NOT NULL DEFAULT 0,
                discount_percent REAL NOT NULL DEFAULT 100,
                sort_order INTEGER NOT NULL
            );
            CREATE TABLE channels (
                code TEXT PRIMARY KEY, name TEXT NOT NULL, sort_order INTEGER NOT NULL
            );
            CREATE TABLE records (
                id INTEGER PRIMARY KEY AUTOINCREMENT, record_date TEXT NOT NULL,
                channel TEXT NOT NULL, unit TEXT NOT NULL DEFAULT '', name TEXT NOT NULL,
                total_cents INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE record_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                record_id INTEGER NOT NULL REFERENCES records(id) ON DELETE CASCADE,
                item_code TEXT NOT NULL, item_name TEXT NOT NULL,
                quantity INTEGER NOT NULL, unit_price_cents INTEGER NOT NULL,
                discount_percent REAL NOT NULL, final_amount_cents INTEGER NOT NULL
            );
            INSERT INTO records(record_date, channel, unit, name, total_cents, created_at, updated_at)
                VALUES ('2026-10-01', '单位刷卡', '旧单位', '旧姓名', 3000, '2026-10-01', '2026-10-01');
            INSERT INTO record_items(record_id, item_code, item_name, quantity, unit_price_cents,
                discount_percent, final_amount_cents)
                VALUES (1, 'doppler', '多普勒', 1, 10000, 30, 3000);
            """
        )
        conn.commit()
        conn.close()

        db = Database(path)  # 触发迁移
        check = sqlite3.connect(path)
        cols = {row[1] for row in check.execute("PRAGMA table_info(record_items)")}
        check.close()
        self.assertNotIn("discount_percent", cols)
        # 历史明细保留
        legacy = db.get_record(1)
        self.assertEqual(legacy["items"][0]["item_name"], "多普勒")
        self.assertEqual(legacy["items"][0]["refund_cents"], 3000)  # 10000*30% 回填
        # 迁移后能正常新建（这就是截图中失败的场景）
        rid = db.create_record(
            "2026-11-02", "单位刷卡", "22", "22",
            [{"code": "mri", "quantity": 1, "unit_price_cents": 0, "refund_cents": 0}],
            operator="李刻勤",
        )
        self.assertGreater(rid, 1)


if __name__ == "__main__":
    unittest.main()
