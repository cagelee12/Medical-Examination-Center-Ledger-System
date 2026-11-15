# main_window.py 拆分清单（部分作废，见顶部更正）

> ⚠️ **2026-11-15 更正：本文档的"大拆分"部分作废，不要再执行 3.4 / 3.6 / 3.8 节，以及"五步走"里拆页面的步骤。**
> 项目 `docs/SOP.md` 铁律第 5 条明确写着「不顺手重构：改哪修哪，main_window.py 3800 行，动一处崩三处」。
> 11-13 已新建 `ledger/entry_draft.py`（EntryDraft，204 行）接管"一单状态"；
> 11-15 又改过 `main_window.py` / `database.py` / `exporter.py`，本文档里的行号已经失效。
>
> **仍然有效的只剩两条：**
> 1. 金额口径全项目只有一处实现（`database.resolve_charge_cents` / `charge_from_lines`），任何页面不许自己再算一遍；
> 2. 一次只改一个逻辑点，改完立刻跑受影响模块 + 核对四处出口（查询页 / 统计页 / 导出 / 登记页合计条）。
>
> 以下原文保留作历史参考，行号请以当前代码为准重新扫描。

> 生成时间：2026-11-13
> 依据：对 `ledger/` 现有源码的实际扫描（类/函数名 + 行号）+ `CHANGELOG.md` 1.13.4～1.13.6 的修复记录
> 用途：直接拿去和 AI 对话，一轮只做一块，做完跑测试再继续

---

## 一、先看清现状（扫描数据）

| 文件 | 行数 | 说明 |
|---|---|---|
| `ledger/main_window.py` | 约 3700 行 | 1 个 `MainWindow` 类 + 7 个对话框/控件类 + 13 个工具函数 |
| `ledger/database.py` | 约 1770 行 | 1 个 `Database` 类（75 个方法）+ 5 个金额纯函数 |
| `ledger/importer.py` | 691 行 | Excel 导入 |
| 其余模块 | 87～346 行 | accounts / backup / books / pricing / units / money_guard / exporter / diagnostics |
| `tests/` | 29 个测试文件 | 已覆盖金额、权限、追加、导入、界面布局 |

**判断：这是一个结构不错的项目，唯一的病灶就是 `MainWindow` 一个类装了 160 个方法。**

---

## 二、根因（有据可查）

翻 `CHANGELOG.md`：

- **1.13.4**：实收口径改成三分支（无打包价 / 有打包价+套餐行 / 历史数据）
- **1.13.5**：把"实收"收敛成唯一实现，修掉三个漏口子，其中一条是
  「**登记页『更新选中行』把套餐行踢出打包价 → 合计 80 变成 174**，界面 174、导出 80」
- **1.13.6**：单实例锁建不起来时误报"程序已在运行"

结论：**1.13.5 那句话就是你的病根——"实收"的判断以前散落在登记页、查询页、统计页、导出、账目自检五处，各算一遍。** 改一处忘四处，于是"软件里的数"和"导出的数"对不上。

所以拆分的第一目标不是"代码好看"，是**让钱只有一处算法**，界面只负责取值和显示。

---

## 三、分类清单（按危险程度排序）

### 3.1 金额口径区（最高优先级，必须最先抽走）

| 方法 | 行号 | 现状问题 |
|---|---|---|
| `entry_total_cents` | 2255 | 折后合计，自己算 |
| `entry_gross_cents` | 2259 | 收费合计，自己算（单价×数量） |
| `entry_charge_total_cents` | 2266 | 调 `charge_from_lines`（这个是对的） |
| `update_line_preview` | 1892 | 预览行金额 |
| `_set_line_hint` | 1902 | 金额提示文案 |
| `on_final_amount_edited` | 1914 | 手改金额后的联动 |
| `on_entry_item_changed` | 1882 | 换项目后重算单价 |
| `update_entry_line` | 2144 | **重建行时丢 `from_package` 标记 → 就是那个 80→174** |
| `apply_package` | 2047 | 套套餐生成明细行，带 `from_package` |
| `_refresh_entry_item_prices` | 1861 | 单价刷新 |
| `money` / `money_item` / `cents` | 57 / 91 / 110 | 金额格式化（分↔元） |

配套的"纯函数"已经在 `database.py` 里躺着，位置是对的：
`calculate_line_cents`(167)、`calculate_refund_cents`(173)、`line_final_cents`(181)、`resolve_charge_cents`(194)、`charge_from_lines`(218)；另有 `money_guard.py` 做金额校验。

**去向**：新建 `ledger/core/money.py`，把这 5 个纯函数搬过去（database 里保留 import 兼容），再把上表 8 个"算钱"方法里的判断逻辑搬过去，`MainWindow` 只留"读控件 → 调函数 → 写控件"。

### 3.2 权限与行归属区（第二危险）

| 方法 | 行号 |
|---|---|
| `_line_owner` | 1933 |
| `_same_line` | 1937 |
| `_line_editable` | 1951 |
| `_entry_permission` | 2380 |
| `_set_entry_locked` | 2307 |
| `_sync_line_buttons` | 2357 |
| `_select_default_entry_line` | 2344 |
| `can_edit_record` / `foreign_appended_counts`（在 database） | 1112 / 1082 |

规则是"按行判归属，不按记录判"：别人的行能看不能改，自己追加的行能改删，管理员不受限。
**去向** `ledger/core/permissions.py`，纯函数：`line_editable(line, user, is_admin)`、`can_append(record, user)`。

### 3.3 保存/落库区

| 方法 | 行号 | 备注 |
|---|---|---|
| `_save_record_now` | 2525 | 最长的一段，组装 + 校验 + 写库混在一起 |
| `_save_appended_lines` | 2670 | 追加模式保存 |
| `_sync_entry_line_ids` | 2596 | 行 id 回填 |
| `manual_save_record` | 2505 | |
| `_autosave_timeout` | 2499 | |
| `mark_entry_dirty` | 2292 | |
| `_schedule_autosave_if_ready` | 2286 | |
| `_reload_current_record` / `_open_record` | 2709 / 2716 | |
| `_handle_duplicate_customer` | 2630 | |

**去向**：`ledger/core/records.py`（组装与校验）+ 保留 `_autosave_timeout` 这类纯 Qt 定时器在 UI 层。注意：1.13.5 修过的"只改标记也要持久化（COALESCE）"必须原样保留，别在重构时又写回"内容未变就跳过"。

### 3.4 六个页面的界面构建（纯搬移，零风险）

| 页面 | 构建方法 | 行号 |
|---|---|---|
| 顶栏 | `_build_header` | 1020 |
| 登记页 | `_build_entry_tab` | 1090 |
| 查询页 | `_build_query_tab` | 1314 |
| 统计页 | `_build_stats_tab` | 1409 |
| 价格页 | `_build_price_tab` | 1585 |
| 套餐页 | `_build_package_tab` | 1700 |
| 数据页 | `_build_data_tab` | 1768 |

**去向** `ledger/ui/pages/`，一页一个文件，每个页面类持有 `db` + 回调，不互相引用。

### 3.5 查询与统计

`_query_filters`(2823)、`refresh_records`(2836)、`apply_stats_range`(2892)、`_stats_range`(2913)、`refresh_stats`(2923)、`refresh_stats_details`(2977)、`verify_books`(3006)、`reset_query`(3040)、`selected_record_id`(3047)、`edit_selected_record`(3054)、`delete_selected_record`(3063)。

**去向**：跟页面类一起走（3.4）。注意 `verify_books` 调 `books.check_books`，是"账目自检"，属于只读校验，别混进保存流程。

### 3.6 价格 / 套餐 / 渠道管理（CRUD，最容易整体搬）

- 价格：`_load_price_settings`(3381)、`add_item_dialog`(3427)、`edit_item_dialog`(3491)、`delete_item`(3551)、`toggle_item`(3582)、`save_prices`(3604)、`reset_prices`(3624)、`_item_action_widget`(3466)
- 套餐：`_load_package_settings`(3192)、`add_package_dialog`(3253)、`edit_package_dialog`(3258)、`_save_package_result`(3269)、`toggle_package`(3283)、`delete_package`(3309)
- 渠道：`_load_channel_settings`(3176)、`add_channel_dialog`(3333)、`toggle_channel`(3357)、`_reload_channel_combos`(3096)、`_first_enabled_channel`(3093)
- 表格过滤：`_filter_name_table`(3127)、`_filter_package_table`(3136)

**去向**：进 3.4 对应的页面类。

### 3.7 导入导出 / 备份 / 待核对

`choose_export_path`(3635)、`_do_export`(3641)、`export_query_records`(3654)、`export_data_tab_records`(3661)、`export_stats`(3022)、`backup_database`(3686)、`_refresh_backup_hint`(3671)、`open_pending_records`(3016)。

**去向**：导出/备份各自薄封装在页面类；真正逻辑在 `exporter.py` / `backup.py`（已经分好了，不要动）。

### 3.8 可独立搬走的对话框与控件类

| 类 | 行号 | 去向 |
|---|---|---|
| `TodayJumpDateEdit` | 125 | `ui/widgets/date_edit.py` |
| `NavStack` | 234 | `ui/widgets/nav.py` |
| `FullScreenTableDialog` | 299 | `ui/widgets/table_dialog.py` |
| `UnitListModel` | 430 | `ui/widgets/unit_model.py` |
| `DuplicateCustomerDialog` | 475 | `ui/dialogs/duplicate.py` |
| `PendingRecordsDialog` | 538 | `ui/dialogs/pending.py` |
| `PackageDialog` | 634 | `ui/dialogs/package.py`（注意它自带 `_parse_money`(798)，金额解析要改成调 `core/money`） |
| `AuditByOperatorDialog` | 834 | `ui/dialogs/audit.py` |
| `_real_cents` | 918 | 与 `resolve_charge_cents` 重复 → 删掉，改调 core 的 |
| `make_card`/`make_scroll_page`/`primary_button`/`info`/`fullscreen_button`/`asset_path` | 167～232 | `ui/common.py` |

---

## 四、目标结构

```
ledger/
├── core/                 # 不 import Qt，全部可用纯 pytest 测
│   ├── money.py          # 分↔元、行金额、实收口径（唯一实现）
│   ├── permissions.py    # 行归属、可编辑、可追加
│   └── records.py        # 一单的组装与校验
├── ui/
│   ├── common.py         # money()/money_item()/卡片/按钮
│   ├── widgets/          # date_edit, nav, table_dialog, unit_model
│   ├── dialogs/          # duplicate, pending, package, audit
│   ├── pages/            # entry, query, stats, price, package, data
│   └── main_window.py    # 只剩：建导航、切账号、连信号、启动时自检
├── database.py           # 只留 SQL，不留"界面用"的算法
├── importer.py / exporter.py / backup.py / books.py / money_guard.py  # 不动
```

目标：`main_window.py` 从 3700 行压到 **300 行以内**。

---

## 五、五步走（每步独立验收，别合并做）

**跑测试的命令（在项目根目录）：**
```
.\.venv\Scripts\python.exe -m pytest -q
```

| 步骤 | 动什么 | 不动什么 | 验收 |
|---|---|---|---|
| ① 搬工具 | `money/money_item/cents/asset_path/make_card/make_scroll_page/primary_button/info/fullscreen_button` → `ui/common.py` | 算法一行不改 | 全量 pytest 绿 |
| ② 搬对话框 | 3.8 表里 8 个类 → `ui/widgets`、`ui/dialogs` | 不改界面布局、不改文案 | `test_login_ui` `test_layout_nav` `test_ui_polish` 绿 |
| ③ **搬金额** | 3.1 全部 → `core/money.py` | **不改任何口径判断**，只搬家 | `test_amount_consistency` `test_money_processing` `test_charge_and_final` 绿 |
| ④ 搬权限 | 3.2 → `core/permissions.py` | 不改"按行判归属"规则 | `test_permissions` `test_append` 绿 |
| ⑤ 拆页面 | 一次只搬一页，顺序：价格 → 套餐 → 数据 → 查询 → 统计 → **登记页最后** | 不顺手改功能 | 每搬一页跑全量 pytest |

**为什么登记页最后**：登记页缠着 3.1/3.2/3.3 三块，前面的都搬干净了，它才拆得动。反过来先拆它，必炸。

---

## 六、给 AI 的对话模板（可直接复制）

### 模板 A：搬金额（第 ③ 步用）

```
你在帮我重构一个 Python + PyQt 桌面记账软件，路径 E:\workbody data\记账软件开发。

硬性约束：
1. 只改我点名的文件，其余文件不许动。
2. 任何金额口径判断都不许改、不许"顺手优化"、不许重命名函数、不许合并函数。
3. 不改数据库表结构，不改 SQL。
4. 改完后 tests 目录下现有测试必须全绿，不许改测试来迁就代码。

本次任务（只做这一件事）：
把 ledger/main_window.py 中与金额计算有关的方法——
entry_total_cents(2255)、entry_gross_cents(2259)、entry_charge_total_cents(2266)、
update_line_preview(1892)、_set_line_hint(1902)、on_final_amount_edited(1914)、
on_entry_item_changed(1882)、update_entry_line(2144)、apply_package(2047)、
_refresh_entry_item_prices(1861)——里"算钱"的部分原样搬到新建的 ledger/core/money.py。
MainWindow 里只保留：读控件值 → 调 core.money 的函数 → 写控件值。

注意这是历史踩坑点：update_entry_line 重建行时必须保住 from_package 标记，
否则套餐行会被重复计入（80 变 174）。

输出要求：
(1) ledger/core/money.py 全文；
(2) main_window.py 需要替换的精确代码片段（给出原片段和新片段）；
(3) 需要新增/修改的 import 行；
(4) 说明你搬了哪些判断、有没有判断留在界面层（如果有，列出并说明原因）。
```

### 模板 B：拆一个页面（第 ⑤ 步用，以价格页为例）

```
同一个项目。本次只拆「价格页」，不许碰其他页面。

从 ledger/main_window.py 抽出这些方法到一个新类 PricePage(QWidget)：
_load_price_settings(3381)、add_item_dialog(3427)、edit_item_dialog(3491)、
delete_item(3551)、toggle_item(3582)、save_prices(3604)、reset_prices(3624)、
_item_action_widget(3466)、_filter_name_table 中与价格表相关的部分。

要求：
1. 界面布局、控件名、按钮文案、提示语一个字都不改。
2. 页面类通过构造参数拿 database 和 current_user，不许 import MainWindow。
3. MainWindow 只保留一行：self.price_page = PricePage(self.db, self.current_user)。
4. 原来 MainWindow 里被别处调用的方法，列出来告诉我怎么改。
5. 输出完整新文件 + 精确替换片段 + 需要同步改的调用点清单。
```

### 模板 C：只做诊断，不改代码

```
同一个项目。不要改任何文件。
请只读 ledger/main_window.py 与 ledger/core/money.py，
列出所有"自己重算了一遍金额"的位置（行号 + 函数名 + 它算的是哪个口径），
以及这些位置与 core/money.py 的口径是否一致。
输出成表格，最后指出最可能造成"界面数与导出数不一致"的三处。
```

---

## 七、禁忌（踩了就会重来一整天）

1. **不要一次让 AI 重构整个 `main_window.py`**。3700 行塞给它，它必然"顺手优化"，口径就这么丢的。
2. **不要在同一轮同时改结构和改算法**。结构和算法必须分两次。
3. **不要让 AI 改测试来让测试通过**。测试是你的防线，1.13.5 正是靠 `test_amount_consistency` 才抓住 80→174。
4. **不要再新增"实收"的计算实现**。全项目只允许 `core/money.py` 里有一份。
5. **搬完就提交一次**（git），别攒着。你有 `.git`，出问题能回退。
6. 重构期间不要同时发新版本给别人用，等 ①～④ 全绿再打包。

---

## 八、和"用哪个中转站"的关系

- 拆分这件事，**不依赖模型强弱**，依赖"一次只给它一个文件、并且明确禁止它乱动"。任何国产模型（DeepSeek / Qwen / GLM）都能干。
- 真正需要花 token 的地方是第 ③ 步（读 `main_window.py` 3400 行 + `database.py` 的 5 个纯函数 + 3 个测试文件），一次上下文大概 1～2 万 token，几轮下来几毛到几块钱。
- 所以：**硅基流动**这类国内按量平台足够，别为这个任务去买境外中转。数据是医院的账，不出境这条比省钱重要。
