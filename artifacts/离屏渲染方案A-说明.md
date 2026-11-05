# 离屏渲染方案 A —— 完整说明（待评估版）

> 生成时间：2026-11-02 ｜ 状态：**仅说明，未落地任何代码**（主程序 `app.py` 全局 QSS 未改动）
> 性能数据均为本机实测（测试库 `artifacts/import-test.db`，2175 条真实记录）

## 0. 口径确认（先对齐，避免我理解偏）

我把「离屏渲染方案 A」理解为：

> **不改主程序样式，用一个独立的一次性脚本，在 Qt 离屏（offscreen）模式下加载现有界面，叠加「风格方案 A：Linear 式冷静极简」的 QSS 变体，渲染出登记 / 查询 / 统计等页面的预览图，供你在真改样式之前横向比较、拍板。**

如果你指的是「离屏渲染技术本身的备选方案 A（对比直接在屏截图）」，请告诉我，我按同一结构重写。下文按上面的口径展开。

---

## 1. 整体实现思路

三条硬原则：

1. **零侵入主程序**：不在 `app.py` 的 `STYLE` 上直接改；方案 A 的样式以「补丁串」形式在运行时追加（`STYLE + PLAN_A_PATCH`），脚本结束即失效。
2. **只用测试库**：数据库连接指向 `artifacts/import-test.db`（或其副本），绝不指向生产库 `%LOCALAPPDATA%\体检中心台账\ledger.db`。
3. **脚本独立、可弃**：放在 `tools/` 下，不进打包清单、不影响 exe 体积与运行时行为。

管线（一条直线，7 个环节）：

```
环境注入 → 应用级样式注入 → 构造主窗口 → 定位页面并填充样例数据
        → 设定画布尺寸与缩放 → 栅格化（grab）→ 落盘 PNG
```

关键设计点：

- 复用现成入口 `MainWindow(database, current_user)`，直接传一个假的 `{"id":1,"name":"李刻勤","is_admin":True}` **跳过登录弹窗**，不需要改 `LoginDialog`。
- 页面定位直接用已有的 `MainWindow.tabs` 索引：`0 台账登记 / 1 记录查询 / 2 统计 / 3 价格与项目设置 / 4 数据管理`。
- 截「当前页」而不是整个窗口：`win.tabs.currentWidget().grab()`，图面聚焦、无窗口边框干扰，便于逐页对比。
- 不出动效、不开事件循环（`app.exec()` 会阻塞），仅用 `processEvents()` 让布局与绘制落定后就截图。

---

## 2. 关键流程（每步标注核心接口）

| # | 步骤 | 核心接口 / 配置项 | 说明 |
|---|---|---|---|
| 0 | 准备数据 | `Database(path)` + `artifacts/import-test.db` | 2175 条真实数据，保证表格不是空的，能看出信息密度 |
| 1 | 注入离屏环境 | 环境变量 `QT_QPA_PLATFORM=offscreen` | **必须在 `QApplication` 构造之前设置** |
| 2 | 建应用 | `QApplication([])`、`app.setStyle("Fusion")`、`QFontDatabase.addApplicationFont` | 与主程序一致的 Fusion 风格 + 微软雅黑，否则预览失真 |
| 3 | 注入样式 | `app.setStyleSheet(STYLE + PLAN_A_PATCH)` | 从 `app.py` 导入现有 `STYLE` 常量，后追加方案 A 补丁 |
| 4 | 建窗口 | `MainWindow(db, fake_admin_user)` | 跳过 `LoginDialog.exec()` |
| 5 | 定位页面 | `win.tabs.setCurrentIndex(i)` + `app.processEvents()` | 逐页切换，切完先刷事件再截 |
| 6 | 填样例数据 | 复用 `tools/e2e_append_check.py` 已验证过的写法（`win.unit_edit.setText(...)`、`win.item_combo.setCurrentIndex(...)`、`win.refresh_records()` 等） | 让登记页/统计页有真实内容，而非空表格 |
| 7 | 定画布 | `win.resize(1440, 900)`；可选 `QT_SCALE_FACTOR` 模拟 125%/150% | 多方案对比时尺寸必须统一，否则不公平 |
| 8 | 栅格化 | `widget.grab()` → `QPixmap.save("artifacts/planA-*.png", "PNG")` | 每次截完即释放，不保留引用 |
| 9 | 收尾 | `win.close()`，**不调用** `app.exec()` | 防止阻塞；注意关闭前强制保存逻辑会写库（所以必须用测试库） |

---

## 3. 核心接口与配置项清单

**环境变量**

| 变量 | 作用 | 备注 |
|---|---|---|
| `QT_QPA_PLATFORM=offscreen` | 切换到 Qt 离屏平台插件，无真实窗口句柄 | 项目已在 `tests/` 与 `tools/` 中多次使用，成熟 |
| `QT_SCALE_FACTOR` | 模拟 1.25 / 1.5 缩放 | 离屏默认 DPR=1，不设就看不到真实缩放观感 |
| `QT_FONT_DPI` | 单独调字体 DPI | 可选，用于复现高分屏字号 |
| `LEDGER_DB_PATH` | 覆盖数据库路径 | 双保险，确保不碰生产库 |

**Qt API（PySide6）**

`QApplication.setStyle("Fusion")`、`QFontDatabase.addApplicationFont` / `applicationFontFamilies`、`QApplication.setStyleSheet`、`QApplication.processEvents`、`QTabWidget.setCurrentIndex` / `currentWidget` / `tabText`、`QWidget.resize`、`QWidget.grab()` → `QPixmap.toImage()` / `save()`、`QScreen.devicePixelRatio`（核对实际 DPR）。

**项目内钩子（已存在，无需新增）**

`app.STYLE`（全局样式常量）、`ledger.main_window.MainWindow(db, current_user)`、`MainWindow.tabs`（5 个页）、控件属性 `unit_edit` / `name_edit` / `item_combo` / `entry_lines` / `query_table` / `stats_item_table` / `refresh_records()` / `refresh_stats()`——这些在 `tools/e2e_append_check.py`、`tools/ui_perf_check.py` 里都已验证可用。

**补充事实**：PyInstaller 打包产物里已包含离屏插件 `PySide6/plugins/platforms/qoffscreen.dll`（见 `build/体检中心台账/EXE-00.toc`），所以测试/预览不需要额外安装任何依赖。

---

## 4. 性能与内存开销（本机实测 + 与在屏对比）

**实测数据（2026-11-02，本机，2175 条记录，DPR=1）**

| 环节 | 耗时 |
|---|---|
| `MainWindow` 构造（开库 + 建全部 UI） | **0.722 s** |
| `refresh_records()` 填充 2175 行 | **0.454 s**（第二次 0.453 s，稳定） |
| `refresh_stats()`（8 月区间，30 个项目行） | **0.033 s** |
| `processEvents()` | **0.004 s** |
| `show()` + 首帧 | **0.048 s** |
| `grab()` 单页全量栅格化 | 登记 0.010 s ／ 查询 0.019 s ／ 统计 0.006 s ／ 价格设置 0.015 s ／ 数据管理 0.003 s |

**内存**：单页位图 1392×764 @32bpp ≈ **4.06 MB**（DPR=1）。若 `QT_SCALE_FACTOR=1.5`（面积 ×2.25）≈ 9.1 MB，DPR=2 ≈ 16.2 MB；Qt 的 backing store 会再占一份，峰值按 2 帧估算。位图截完即释放，非累积。

**与直接在屏渲染的差异**

| 维度 | 离屏（offscreen） | 在屏（真实窗口） |
|---|---|---|
| 绘制路径 | 无窗口句柄、无 DWM 合成，CPU 软件光栅直接落到内存位图 | 窗口系统 + 合成器，通常走 GPU/桌面合成 |
| 首帧成本 | 一次性全量绘制，实测 show+首帧 0.048 s | 受窗口创建、合成器往返影响，**本次未实测**（不以估计充当事实） |
| 单帧刷新 | 每次 `grab()` 都是全量重绘 3–19 ms | 正常交互只重绘脏矩形，多数帧快于全量；但两者口径不同，不可直接等同 |
| 内存账 | 进程内可见：位图 + backing store（约 4 MB/帧 @100%） | 后台缓冲由窗口系统/GPU 持有，不计入本进程 QImage，但系统侧有对应开销 |
| 数据层瓶颈 | **不会掩盖**：2175 行填充 0.454 s 与渲染后端无关，离屏反而给出干净的「取数+建项」纯耗时 | 同量级 |

结论：离屏的额外成本极低（单页毫秒级、内存个位数 MB），**瓶颈从来不在渲染，而在数据库取数与表格项构造**——这部分两种模式一致。

---

## 5. 适用场景

- 风格方案 A/B 横向对比、给非技术决策人看图拍板（正是当前用途）。
- UI 改动的回归留证（间距修复已用此方式出图验证：标签→输入框统一 8px）。
- 无显示器 / 远程 / CI 环境下的自动化冒烟与截图。
- 需要「同一批数据、同一尺寸、同一 DPI」的严格对比——离屏能保证变量唯一。
- 想量化数据层耗时而不被合成器噪声干扰时。

---

## 6. 不适用场景（保真度边界，别拿它下定论）

- **系统窗口装饰**：标题栏、窗口边框、任务栏图标、系统文件对话框不在截图内。
- **真实字体渲染**：离屏下亚像素抗锯齿（ClearType）与真机不同，字重观感会偏细，字重/清晰度需真机确认。
- **交互态**：`grab()` 不触发真实鼠标 hover / focus / pressed，预览图只有默认态；表格 `selection-background-color` 没选中就看不出来。
- **动效与过渡**：QSS 本就无过渡动画，静态帧无法评估。
- **DPI 与缩放**：离屏默认 100%，若前台实际 125%/150%，行高、换行、字号都会不同——必须用 `QT_SCALE_FACTOR` 复现，否则结论偏。
- **高对比度 / 系统主题 / 无障碍**：离屏不受系统主题影响，评估不了。

---

## 7. 主要风险与注意事项

1. **QSS 覆盖优先级（最容易踩）**：现有 `STYLE` 里大量使用 `#objectName` 选择器（`appTitle` / `subtitle` / `badge` / `sectionTitle` / `amountPreview` / `totalAmount` / `summaryLabel` / `autosaveLabel` / `card` / `primaryButton` / `dangerButton`）。对象选择器的特异性高于类型选择器，**只改全局类型选择器改不动这些元素**。方案 A 的补丁必须显式覆盖这些 ID，否则预览图会出现「一半变了、一半没变」的假象。
2. **数据库写污染（最高风险）**：`MainWindow` 有 500ms 防抖自动保存 + 关闭前强制保存，脚本里 `win.close()` 会触发写库。**必须**用测试库副本，并可用 `LEDGER_DB_PATH` 双保险。
3. **弹窗阻塞**：离屏下 `QMessageBox` 依然模态阻塞。需按 `tools/e2e_append_check.py` 的做法打桩（`information/warning` 返回 `Ok`、`question` 返回 `Yes`）。
4. **空表误导**：不填样例数据的话，登记页/统计页是空表格，信息密度、行高、对齐全都看不出来。
5. **对比公平性**：多方案对比必须锁死画布尺寸、DPI、数据集、页面范围；任何一项变了，结论就失真。
6. **空的 QSS 未覆盖控件**：第三方/自绘部件（如 `QScrollBar` 已在 STYLE 内定义）需逐项确认；补丁漏掉的控件会保留旧观感。
7. **字体加载依赖本机**：`configure_font` 读 `C:/Windows/Fonts/msyh.ttc`；换机器若缺字体会回退，观感不同。
8. **结论保真度**：离屏预览与真实运行**接近但不完全等同**（主观估计 90–95%，此为估计非实测）。拍板后仍需打包 exe 真机确认一轮，尤其字号、控件高度、字重。
9. **产物管理**：PNG 建议统一命名 `artifacts/planA-entry.png` 等，保留可追溯；位图 4 MB/张，PNG 压缩后通常几百 KB。
10. **范围控制**：若后续要把主题做成可切换（把 `STYLE` 抽成 `styles.py` / 主题注册），那是结构性改动，**需要你点头我再动**——当前方案是零侵入的补丁叠加，不做此改动。

---

## 8. 等你确认的决策点

1. 是否认可「补丁叠加、零侵入主程序」这一做法？
2. 预览范围：只出 3 页（登记/统计/价格设置），还是 5 页全出？
3. 画布与缩放：1440×900 @100% 作为基线是否够？要不要再加 125% / 150% 各一组？
4. 是否**同时**渲染方案 A 与方案 B 两版做横向对比（脚本可循环 QSS 变体，成本几乎不增加，推荐）？
5. 是否需要 hover / 选中态的补充截图（需要额外手动置状态）？
6. 拍板后的确认方式：打包 exe 后你在真机看，还是我出离屏图你再看一轮？

在你回复之前，主程序样式不会有任何改动。
