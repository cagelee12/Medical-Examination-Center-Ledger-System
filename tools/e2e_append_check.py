"""离屏端到端验证：上午张三录入 → 下午李四命中查重 → 追加项目。"""
import tempfile
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox

# 离屏环境下自动应答各类弹窗，避免阻塞
QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.Ok)
QMessageBox.warning = staticmethod(lambda *a, **k: QMessageBox.Ok)
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)

app = QApplication([])

from ledger.database import Database
from ledger.main_window import MainWindow, DuplicateCustomerDialog

db = Database(Path(tempfile.mkdtemp()) / "e2e.db")
zhangsan = {"id": 1, "name": "张三", "is_admin": False}
lisi = {"id": 2, "name": "李四", "is_admin": False}

win = MainWindow(db, zhangsan)
win.unit_edit.setText("示例公司")
win.name_edit.setText("客户甲")
win.item_combo.setCurrentIndex(win.item_combo.findData("general"))
win.add_entry_line()
win.item_combo.setCurrentIndex(win.item_combo.findData("doppler"))
win.add_entry_line()
print("上午张三保存:", win._save_record_now(), "记录", win.current_record_id)
rid = win.current_record_id

win2 = MainWindow(db, lisi)
win2.unit_edit.setText("示例公司")
win2.name_edit.setText("客户甲")
win2.item_combo.setCurrentIndex(win2.item_combo.findData("mri"))
win2.add_entry_line()
matches = db.find_similar_records("2026-11-02", "示例公司", "客户甲")
print("查重命中:", [(m["id"], m["item_count"], m["created_by"], m["item_summary"]) for m in matches])

dlg = DuplicateCustomerDialog(matches, win2)
app.processEvents()
dlg.grab().save("artifacts/ui-duplicate-dialog.png")
dlg.choice = "append"
dlg.target_id = rid
dlg.accept()

win2._open_record(rid, pending_lines=[dict(line) for line in win2.entry_lines])
app.processEvents()
print("追加模式: locked=", win2.entry_locked, "can_append=", win2.entry_can_append,
      "| 标题:", win2.entry_title.text())
win2.grab().save("artifacts/ui-append-mode.png")
print("李四追加保存:", win2._save_record_now())
rec = db.get_record(rid)
print("明细:", [(i["item_name"], i["quantity"], i["unit_price_cents"], i["created_by"]) for i in rec["items"]])
print("合计(分):", rec["total_cents"], "| created_by:", rec["created_by"], "| updated_by:", rec["updated_by"])
print("他人追加计数:", db.foreign_appended_counts())
tot = db.stats_totals("2026-01-01", "2026-12-31", "")
print("统计: 笔数", tot["record_count"], "收费", tot["total_price_cents"] / 100,
      "返款", tot["total_refund_cents"] / 100)

win3 = MainWindow(db, lisi)
win3._open_record(rid)
win3.item_combo.setCurrentIndex(win3.item_combo.findData("doppler"))
win3.add_entry_line()
print("重复项目被拦截后行数(应仍为3):", len(win3.entry_lines))

win4 = MainWindow(db, zhangsan)
win4._open_record(rid)
print("张三本人打开: locked=", win4.entry_locked, "| 标题:", win4.entry_title.text())
print("张三可改自己那行:", win4._line_editable(0), "| 可改李四追加的行:", win4._line_editable(2))
