# 项目记忆：体检中心台账软件

> 详细历史见 `.workbuddy/memory/YYYY-MM-DD.md` 与 `artifacts/` 各专题文档；本文件只留长期有效结论。

## 一、项目与业务模型

- 模板：`E:\体检中心\台账模板（不可修改项目版）.xls`（**只读，不改原件**）。5 类台账：单位刷卡、钱条、禾连、采越健康、下午前台；55 列表头；26 个固定项目（普检…动态心电图）；无公式。
- 技术栈：PySide6-Essentials + SQLite + openpyxl + PyInstaller（**目录模式**，非 onefile）。
- 固定与可扩展：模板 26 项目、5 类台账保持固定；自定义项目/台账类型可新增、可停用（**固定项目也允许停用**，但禁止物理删除——已被引用的改用停用）。
- 历史不追溯：明细保存当时的单价/每份返款/返款合计，改价不影响旧账。
- **金额口径（最容易误解）**：「折后价」实为给检查科室的返款。`final = 每份返款 × 数量`；改 final 反算每份返款；数量除不尽时按「每份返款×数量」写回并以琥珀色提示差额，**界面显示=入库值，绝不静默暗改**。收费单价与每份返款是两个独立字段。金额一律按「分」整数存储。
- 账户：账户名 2-10 纯汉字，密码 4-12 纯数字。生产库预建 25 名员工账户（默认密码 1234，**用户自行改密**）。**管理员三人：李刻勤、王梦、贺天福**。
- 权限（方案A，v1.9.1 后为按行追加）：普通账户只能编辑/删除自己 `created_by` 的行，他人记录进入「追加模式」（可加自己的行，不能改他人行）；管理员不受限；`created_by` 为空的历史/导入数据不锁。
- 数据清洗原则（用户长期口径）：明显错误条目跳过、不纳入结论；歧义记录单独标注原因、不直接忽略；结论基于清洗后有效数据。
- **旧账只是流程样本，不是正确性基准**：软件逻辑为准，差异只记原因不改规则。

## 二、路径与命令

- 源码：`app.py`（123 行，含 STYLE QSS）、`ledger/{constants,database,exporter,importer,main_window,money_guard,pricing,units,books,accounts}.py`，合计约 7100 行。
- venv：`E:\workbody data\记账软件开发\.venv`
- 测试：`PYTHONPATH="E:/workbody data/记账软件开发" .venv/Scripts/python.exe -m unittest discover -s tests`（全量约 500-570s）
- 打包：`PYTHONPATH=... .venv/Scripts/python.exe -m PyInstaller --noconfirm --distpath dist_vXXX --workpath build 体检中心台账.spec`（spec 已含图标、version_info、`_internal` 目录模式）
- 运行库默认 `%LOCALAPPDATA%\体检中心台账\ledger.db`，`LEDGER_DB_PATH` 可覆盖（测试/演练用）。
- 打包注意：用户可能正运行旧 exe → 先打临时目录 `dist_vXXX`，再替换 `dist/`，否则 WinError 5。

## 三、版本演进（摘要）

v1.0 登记/查询/导出/备份 → v1.1 自动保存+自定义项目/类型 → v1.2 账户登录 → v1.3 返款模型+统计页 → v1.3.1 真实台账导入往返一致+性能（导出 28→12s，导入 25→1s）→ v1.4.1 修旧库迁移 NOT NULL 崩溃（重建表迁移）→ v1.5 追加权+查重 → v1.6 `money_guard` 三态金额闸门 + `books.py` 五口径自检 → v1.7 单位名补全（含拼音首字母）→ v1.8 左侧纵向菜单 + 全屏查看 → v1.9 复审修复（增量更新、待查闭环、保存三态）→ v1.9.1 套餐模板 + 按行权限 → v1.9.2 价格页三修 → v1.9.3 价格表按 10 月台账导入 → v1.9.5 交付收口（版本资源、使用说明、月表 minHeight 92）→ **v1.9.6 方案B 藏蓝主题 + 登录页重做（当前交付版）**。

## 四、可复用技术坑（踩过的，别再踩）

- **QSS `min-width` 会把 QLabel 的 sizeHint 压成该值**：设 145px 使 308px 文案被硬裁且不报警。折后提示已改为公式进卡片说明 + label 只显示数值，min-width 240。
- **QCompleter 同一 role 兼做过滤与插入**：`UnitListModel` DisplayRole=名称、EditRole=检索串，`activated[str]` 必须查 `_lookup` 还原；真实单位名含空格，**不能按空格切分**。
- **`layout().indexOf()` 只查直接子项**：全屏表格复位需递归 `_find_owning_layout()`。
- **`✓`(U+2713) 在微软雅黑退化成方框**：行首用 `•`。
- **普通 `QDialog` 无 QSS 背景规则**会落到 Fusion 灰 `#efefef`；`QDialogButtonBox` 的 Ok 按钮无 objectName 吃不到 `primaryButton`。
- **`QApplication.setStyleSheet()` 在每类 `setUpClass` 重复调用会 repolish 全部存活控件**：全量测试 253s→78s 的根因，改为整进程只设一次。
- **`tests/test_theme_navy.py` 确实断言颜色**（15 个旧紫罗兰色号必须清零）：说「没有测试断言颜色」之前先 grep tests/。
- `record_items` 行 id 必须由 `_sync_entry_line_ids()` 回填，否则自动保存重复插入、合计翻倍。
- 中文 `QTest.keyClicks` 会崩进程，中文输入走 `setText` + 补发 `textChanged/textEdited`。

## 五、交付决策（用户拍板，长期有效）

- **账本随行：A 文档方案** —— 不入包、不做便携模式/导入导出包，靠 `使用说明.txt` 第三/四节 5 步手工搬库（固定一台机器 + U 盘备份）。
- **1234 改密：用户自行处理**，软件不加 `password_must_change`、不改登录流程。
- **已知边界挂起**：单实例锁 / 独立审计 / 管理员专用界面 / 代码签名 —— v1.9.6 时仍未做。
- UI：**方案B 藏蓝已实现**（`#26578B`/`#1B4368`/`#16283F` + 铜金 `#B98E4E`）。A 青墨、D 暖砂仅存档于 `artifacts/UI方案/`。

## 六、产物与文档

- 交付：`dist/体检中心台账/`（exe + `_internal` 约 132MB + `使用说明.txt`），v1.9.6，FileVersion 1.9.6.0。
- 关键文档：`artifacts/UI方案/方案B-藏蓝/落地规格.md`（含第十节实施记录）、`artifacts/交付收尾方案.md`、`artifacts/记账正确性验收说明.md`、`packaging/使用说明.txt`。
- 验证脚本：`artifacts/UI方案/preview_qt_style.py`（真实 Qt 渲染 + 颜色取样自检）、`shoot_resolutions.py`（三档分辨率）、`tools/scenario_test.py`（77 步场景）、`tools/audit_independent.py`（独立复核 20 项）、`tools/verify_books.py`。
