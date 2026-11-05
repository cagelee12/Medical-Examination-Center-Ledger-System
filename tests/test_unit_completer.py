# -*- coding: utf-8 -*-
"""单位名补全：候选清洗规则 + 输入框匹配行为。

清洗规则的立场是「宁可少给建议，不能给错建议」：历史单位列混了大量
套餐名、卡号、日期和体检项目名，这些一旦进候选就等于把脏数据合法化。
"""
import os
import tempfile
import unittest
from pathlib import Path

from ledger.database import Database
from ledger.units import clean_candidates, initials, reject_reason, search_text

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def line(code, quantity, price_cents, refund_cents):
    return {"code": code, "quantity": quantity,
            "unit_price_cents": price_cents, "refund_cents": refund_cents}


def model_names(completer):
    """取模型里显示的单位名（DisplayRole，不含检索串）。"""
    model = completer.model()
    return [model.data(model.index(row, 0)) for row in range(model.rowCount())]


def first_shown(completer):
    """当前匹配里的第一条、按显示角色取。

    注意不能用 completer.currentCompletion()——它返回的是 completionRole
    的内容，也就是带拼音的检索串，而不是弹窗里看到的名称。
    """
    view = completer.completionModel()
    return view.index(0, 0).data() if view.rowCount() else None


class RejectRuleTests(unittest.TestCase):
    """哪些值不能作为候选。每条都来自真实台账里的脏数据。"""

    def test_rejects_total_rows_and_dates(self):
        for value in ("10.28", "9.2", "2026.10.1"):
            self.assertEqual(reject_reason(value), "纯数字/日期", value)

    def test_rejects_card_and_package(self):
        for value in ("598体检-女A-B卡", "598C女", "598体检-已婚女士-C卡", "暑期特惠*成人女"):
            self.assertTrue(reject_reason(value), value)

    def test_rejects_star_joined_customer_rows(self):
        # 长值可能先被长度规则拦下，这里只要求"不进候选"，不限定具体原因
        for value in ("健康证*食品*80", "鑫宇*80", "25监狱*男士", "2025年联通*400已婚女士*D09281"):
            self.assertTrue(reject_reason(value), value)

    def test_rejects_card_numbers(self):
        for value in ("A100", "A100贺主任60元", "13碳8折"):
            self.assertTrue(reject_reason(value), value)

    def test_rejects_item_names(self):
        for value in ("心电图", "普+心电图", "甲功五项", "电测听+肺功能", "13碳、TCT、hpv"):
            self.assertEqual(reject_reason(value), "体检项目名", value)

    def test_rejects_short_fragments(self):
        for value in ("B", "C1", "c1", "5人", "个人", "乙肝"):
            self.assertTrue(reject_reason(value), value)

    def test_keeps_real_units(self):
        for value in ("自来水公司", "市政工程处", "第一人民医院", "郑州工业技师学院",
                      "卷烟厂", "两院一中心", "龙澄", "顺丰72"):
            self.assertEqual(reject_reason(value), "", value)


class PinyinInitialTests(unittest.TestCase):
    """拼音首字母索引。pypinyin 缺失时降级为空串，不能让软件起不来。"""

    def test_initial_letters(self):
        self.assertEqual(initials("自来水公司"), "zlsgs")
        self.assertEqual(initials("卷烟厂"), "jyc")
        self.assertEqual(initials("郑州工业技师学院"), "zzgyjsxy")

    def test_keeps_non_chinese_characters(self):
        self.assertEqual(initials("顺丰72"), "sf72")

    def test_polyphone_uses_common_reading(self):
        self.assertEqual(initials("重庆"), "cq")
        self.assertEqual(initials("厦门银行"), "xmyh")

    def test_search_text_has_both_name_and_initials(self):
        text = search_text("自来水公司")
        self.assertIn("自来水公司", text)
        self.assertIn("zlsgs", text)
        self.assertEqual(text, text.lower())

    def test_empty_input_is_safe(self):
        self.assertEqual(initials(""), "")

    def test_degrades_without_pypinyin(self):
        """pypinyin 装不上时只是丢掉字母索引，汉字匹配必须照常能用。"""
        import ledger.units as units
        saved = (units.lazy_pinyin, units.Style, units._pinyin_state)
        try:
            # pypinyin 现在是按需加载的，模拟"加载失败"要同时把状态固定住，
            # 否则 initials() 会重新尝试导入，测不到降级分支
            units.lazy_pinyin = None
            units.Style = None
            units._pinyin_state = "missing"
            self.assertEqual(initials("自来水公司"), "")
            self.assertEqual(search_text("自来水公司"), "自来水公司")
        finally:
            units.lazy_pinyin, units.Style, units._pinyin_state = saved


class CleanCandidateTests(unittest.TestCase):
    def test_orders_by_frequency_then_name(self):
        names = clean_candidates([("甲单位", 3), ("乙单位", 9), ("丙单位", 3)])
        self.assertEqual(names[0], "乙单位")          # 高频在前
        self.assertEqual(set(names[1:]), {"甲单位", "丙单位"})

    def test_sums_duplicate_spellings(self):
        names = clean_candidates([("龙澄", 2), ("龙澄", 5)])
        self.assertEqual(names, ["龙澄"])

    def test_drops_rejected_values(self):
        names = clean_candidates([("自来水公司", 2), ("10.28", 9), ("心电图", 9)])
        self.assertEqual(names, ["自来水公司"])

    def test_limit_keeps_most_frequent(self):
        pairs = [(f"单位{i}", i) for i in range(1, 11)]
        self.assertEqual(clean_candidates(pairs, limit=3), ["单位10", "单位9", "单位8"])


class DatabaseCandidateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "units.db")

    def tearDown(self):
        self.temp.cleanup()

    def test_reads_units_from_records(self):
        for unit in ("自来水公司", "自来水公司", "卷烟厂"):
            self.db.create_record("2026-10-08", "钱条", unit, "张三",
                                  [line("general", 1, 10000, 3000)])
        self.assertEqual(self.db.get_unit_candidates(), ["自来水公司", "卷烟厂"])

    def test_filters_dirty_values_from_database(self):
        self.db.create_record("2026-10-08", "钱条", "10.28", "张三",
                              [line("general", 1, 10000, 3000)])
        self.db.create_record("2026-10-08", "钱条", "卷烟厂", "李四",
                              [line("general", 1, 10000, 3000)])
        self.assertEqual(self.db.get_unit_candidates(), ["卷烟厂"])

    def test_ignores_blank_units(self):
        self.db.create_record("2026-10-08", "钱条", "", "张三",
                              [line("general", 1, 10000, 3000)])
        self.assertEqual(self.db.get_unit_candidates(), [])


class UnitCompleterUiTests(unittest.TestCase):
    """补全框接到登记页之后的行为。"""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "ui.db")
        for unit in ("自来水公司", "卷烟厂", "继丰座椅开封有限公司"):
            self.db.create_record("2026-10-08", "钱条", unit, "张三",
                                  [line("general", 1, 10000, 3000)])
        from ledger.main_window import MainWindow
        self.window = MainWindow(self.db)

    def tearDown(self):
        self.window.close()
        self.temp.cleanup()

    def test_completer_is_attached_with_history(self):
        completer = self.window.unit_edit.completer()
        self.assertIsNotNone(completer)
        self.assertIn("自来水公司", model_names(completer))

    def test_matches_from_second_character(self):
        from PySide6.QtCore import Qt
        completer = self.window.unit_edit.completer()
        self.assertEqual(completer.filterMode(), Qt.MatchContains)
        completer.setCompletionPrefix("来水")     # "自来水公司"的第 2、3 个字
        self.assertEqual(completer.completionCount(), 1)
        self.assertEqual(first_shown(completer), "自来水公司")

    def test_matches_by_pinyin_initials(self):
        """字母索引：输入 zlsgs 要能命中"自来水公司"。"""
        completer = self.window.unit_edit.completer()
        completer.setCompletionPrefix("zlsgs")
        self.assertEqual(completer.completionCount(), 1)
        self.assertEqual(first_shown(completer), "自来水公司")

    def test_matches_by_partial_initials(self):
        completer = self.window.unit_edit.completer()
        completer.setCompletionPrefix("zls")     # 只打前三个首字母
        self.assertEqual(first_shown(completer), "自来水公司")

    def test_display_shows_name_not_search_text(self):
        """弹窗里看到的必须是单位名，不能把检索串也显示出来。"""
        completer = self.window.unit_edit.completer()
        completer.setCompletionPrefix("zlsgs")
        shown = completer.completionModel().index(0, 0).data()
        self.assertEqual(shown, "自来水公司")

    def test_selected_candidate_inserts_plain_name(self):
        """选中候选后输入框里要是纯单位名，不能带上拼音检索串。"""
        completer = self.window.unit_edit.completer()
        completer.setCompletionPrefix("zlsgs")
        self.window._apply_unit_completion(completer.currentCompletion())
        self.assertEqual(self.window.unit_edit.text(), "自来水公司")

    def test_name_with_spaces_is_restored_whole(self):
        """名称自身带空格时（如"10.27  保安公司"）不能被截成半截。"""
        self.db.create_record("2026-10-08", "钱条", "10.27  保安公司", "赵六",
                              [line("general", 1, 10000, 3000)])
        self.window._refresh_unit_candidates()
        completer = self.window.unit_edit.completer()
        completer.setCompletionPrefix("bags")
        text = completer.currentCompletion()
        self.window._apply_unit_completion(text)
        self.assertEqual(self.window.unit_edit.text(), "10.27  保安公司")

    def test_limits_popup_height(self):
        self.assertEqual(self.window.unit_edit.completer().maxVisibleItems(), 8)

    def test_candidates_refresh_after_saving_new_unit(self):
        self.window.unit_edit.setText("新单位")   # 只填单位不会触发自动保存
        self.window.name_edit.setText("王五")
        self.window.entry_lines = [{"code": "general", "quantity": 1,
                                    "unit_price_cents": 10000, "refund_cents": 3000,
                                    "item_name": "普检"}]
        self.assertTrue(self.window._save_record_now())
        self.assertIn("新单位", model_names(self.window.unit_edit.completer()))


if __name__ == "__main__":
    unittest.main()
