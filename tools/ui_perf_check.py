# -*- coding: utf-8 -*-
"""离屏 UI 性能验证：2175 条真实记录下查询页/统计页的加载耗时。"""
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication

from ledger.database import Database
from ledger.main_window import MainWindow

DB = Path(__file__).resolve().parents[1] / "artifacts" / "import-test.db"


def main():
    assert DB.exists(), "先运行 tools/import_excel.py 生成测试库"
    app = QApplication.instance() or QApplication([])

    t0 = time.perf_counter()
    window = MainWindow(Database(DB))
    t_open = time.perf_counter() - t0
    print(f"MainWindow 构造：{t_open:.3f}s")

    t0 = time.perf_counter()
    window.refresh_records()
    t_query = time.perf_counter() - t0
    print(f"refresh_records()（查询页表格）：{window.query_table.rowCount()} 行，{t_query:.3f}s")

    t0 = time.perf_counter()
    window.refresh_records()
    t_query2 = time.perf_counter() - t0
    print(f"refresh_records() 第二次：{t_query2:.3f}s")

    # 统计页
    window.stats_start.setDate(window.stats_start.date().fromString("2026-08-01", "yyyy-MM-dd"))
    window.stats_end.setDate(window.stats_end.date().fromString("2026-08-31", "yyyy-MM-dd"))
    t0 = time.perf_counter()
    window.refresh_stats()
    t_stats = time.perf_counter() - t0
    print(f"refresh_stats()（8月区间）：{t_stats:.3f}s，"
          f"项目行 {window.stats_item_table.rowCount()}")

    # 模拟刷新消息队列（表格填充事件）
    t0 = time.perf_counter()
    app.processEvents()
    t_events = time.perf_counter() - t0
    print(f"processEvents()：{t_events:.3f}s")

    window.close()
    print("UI 冒烟通过：窗口正常打开、查询/统计正常刷新、正常关闭。")


if __name__ == "__main__":
    main()
