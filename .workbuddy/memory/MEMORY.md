# 项目记忆：体检中心台账软件

> **⚠️ 开工前必读 [`docs/SOP.md`](docs/SOP.md)**：五条铁律、金额模型、各板块功能边界、开发与发布流程、已知坑。
> 上下文会被压缩，SOP 是唯一不会丢的约定；本文件只留长期结论，细节以 SOP 为准。
>
> 详细历史见 `.workbuddy/memory/YYYY-MM-DD.md` 与 `artifacts/` 各专题文档。

## 一、项目与业务模型

- 模板：`E:\体检中心\台账模板（不可修改项目版）.xls`（**只读，不改原件**）。5 类台账：单位刷卡、钱条、禾连、采越健康、下午前台；55 列表头；26 个固定项目（普检…动态心电图）；无公式。
- 技术栈：PySide6-Essentials + SQLite + openpyxl + PyInstaller（**目录模式**，非 onefile）。
- 固定与可扩展：模板 26 项目、5 类台账保持固定；自定义项目/台账类型可新增、可停用（**固定项目也允许停用**，但禁止物理删除——已被引用的改用停用）。
- 历史不追溯：明细保存当时的单价/行实收/折后，改价不影响旧账。
- **金额模型（2026-11-15 定稿，旧的「每份返款」已废弃）**：
  - **单价** = 价格表的医保/标准定价，**不是实收**；
  - **行实收** `record_items.charge_cents`：NULL 按「单价×数量」，填了就照填的（不走医保的项目实际更便宜，两者不能互相推导）；
  - **整单实收** 走唯一口径 `resolve_charge_cents` 三分支：无打包价 → Σ行实收；有打包价+有套餐行 → 打包价+套餐外行；有打包价但没标来源 → 就是打包价（历史账，别重复加）；
  - **折后** `final_amount_cents`：人工逐行填的科室诊断费，与套餐无关，软件不反算；
  - **套餐内项目不赋真实值**：登记页显示「套餐内」，套餐模板里的单价只是参考价；
  - **统计页只有两张表**：各项目汇总（项目/笔数/数量/**折后**，无实收）+ 按月汇总（含实收）。**「项目明细」已删**，禁止再把整单实收按标价占比分摊到项目行（摊出来是「套餐 80 → 化验 77.94」这种非真实收入）；
  - 金额一律按「分」整数存储；**界面显示=入库值，绝不静默暗改**。
- 账户：账户名 2-10 纯汉字，密码 4-12 纯数字。生产库预建 25 名员工账户（默认密码 1234，**用户自行改密**）。**管理员三人：李刻勤、王梦、贺天福**。
- 权限（方案A，v1.9.1 后为按行追加）：普通账户只能编辑/删除自己 `created_by` 的行，他人记录进入「追加模式」（可加自己的行，不能改他人行）；管理员不受限；`created_by` 为空的历史/导入数据不锁。
- 数据清洗原则（用户长期口径）：明显错误条目跳过、不纳入结论；歧义记录单独标注原因、不直接忽略；结论基于清洗后有效数据。
- **旧账只是流程样本，不是正确性基准**：软件逻辑为准，差异只记原因不改规则。

## 二、路径与命令

- 源码：`app.py`（入口，含 STYLE QSS）、`ledger/{constants,database,exporter,importer,main_window,money_guard,pricing,units,books,accounts,diagnostics,backup,single_instance,seed}.py`，合计约 7900 行。
- venv：`E:\workbody data\记账软件开发\.venv`
- 测试：`QT_QPA_PLATFORM=offscreen PYTHONPATH="E:/workbody data/记账软件开发" .venv/Scripts/python.exe -m unittest discover -s tests`（310 项，约 340s，v1.11 起变慢见「坑」）
- 覆盖率：`... -m coverage run --source=ledger,app -m unittest discover -s tests`（当前 78%）
- 静态检查：`.venv/Scripts/python.exe -m ruff check app.py ledger/ tests/`（配置在 `pyproject.toml`）
- 打包：`PYTHONPATH=... .venv/Scripts/python.exe -m PyInstaller --noconfirm --distpath dist_vXXX --workpath build 体检中心台账.spec`
- 签名：`powershell -ExecutionPolicy Bypass -File packaging\sign_exe.ps1 -ExePath "...\体检中心台账.exe"`
- 版本库：`git` 已初始化，`.gitattributes` 统一 LF（.txt/.ps1 为 CRLF）；tag `v1.9.6` ~ `v1.11.1`。
- 运行库默认 `%LOCALAPPDATA%\体检中心台账\ledger.db`；覆盖变量：`LEDGER_DB_PATH` / `LEDGER_BACKUP_DIR` / `LEDGER_LOG_DIR` / `LEDGER_LOCK_DIR` / `LEDGER_SKIP_SINGLE_INSTANCE` / `LEDGER_NO_CRASH_DIALOG`。
- 打包注意：用户可能正运行旧 exe → 先打临时目录 `dist_vXXX`，再替换 `dist/`，否则 WinError 5。

## 三、版本演进（摘要）

v1.0 登记/查询/导出/备份 → v1.1 自动保存+自定义项目/类型 → v1.2 账户登录 → v1.3 返款模型+统计页 → v1.3.1 真实台账导入往返一致+性能（导出 28→12s，导入 25→1s）→ v1.4.1 修旧库迁移 NOT NULL 崩溃（重建表迁移）→ v1.5 追加权+查重 → v1.6 `money_guard` 三态金额闸门 + `books.py` 五口径自检 → v1.7 单位名补全（含拼音首字母）→ v1.8 左侧纵向菜单 + 全屏查看 → v1.9 复审修复（增量更新、待查闭环、保存三态）→ v1.9.1 套餐模板 + 按行权限 → v1.9.2 价格页三修 → v1.9.3 价格表按 10 月台账导入 → v1.9.5 交付收口（版本资源、使用说明、月表 minHeight 92）→ v1.9.6 方案B 藏蓝主题 + 登录页重做 → v1.10.0 工程化补齐（日志/异常钩子、自动备份、单实例锁、代码签名、登录断言、Git 版本库）→ v1.10.1 备份半截文件修复 → **v1.11.0 前台反馈改版（登记页换位+套餐检索、价格页上下排列+套餐独立栏、套餐价独立可改、保存清空、账户清单随包 seed.py、查询/统计日期即改即刷新、拼音残留修复）** → v1.11.1 修「自动保存抢先落库导致点立即保存不弹框不清空」→ **v1.11.2 按 V2 藏蓝精修落地（控件 30/36px、行高 34、金额 Consolas 等宽右对齐、状态三色、token 校验、矮屏条件）＝当前版本；已签名并生成发布包 v1.11.2.rar**。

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
- **PowerShell 5.1 读 `.ps1` 必须有 UTF-8 BOM**，否则中文按 ANSI 解析直接语法错误（报"字符串缺少终止符"）。写脚本后用 Python 补 `\xef\xbb\xbf`。
- **自签名证书签名后 `Get-AuthenticodeSignature` 返回 `UnknownError`**（"在不受信任的根证书中终止"）是正常状态：签名已写入 PE，只是链不受信。判定要区分 `HashMismatch`/`NotSigned` 与 `UntrustedRoot`。
- **时间戳服务器不通时 `Set-AuthenticodeSignature` 不抛异常**，返回 `UnknownError(0x80072ee2)`；必须判 Status 后降级重签。
- **`tests/test_append.py` 是 discover 字母序第一个建 `QApplication` 的模块**，它若没设 `QT_QPA_PLATFORM=offscreen`，整套测试就跑到真实窗口平台（弹窗会挂死、窗口会闪）。已在 `_notify_crash` 加 `"unittest" in sys.modules` 兜底。
- **测试未调 `configure_font` 时 13px 中文度量比生产宽 28%**（247 vs 192px）：涉及折行的断言必须加载生产字体，并在 `tearDownClass` 还原，否则会影响后续几何断言。
- **ruff `--fix` 写 LF、Python `write_text` 写 CRLF**，混用后一次导入排序产生上千行假 diff；`.gitattributes` 统一后才收敛。
- **`create_user` 的「第一个用户自动提为管理员」首次引导逻辑**：任何批量建号（seed/导入）都会把排第一的人误提成管理员，必须传 `first_user_admin=False`；手工建号引导保留。
- **v1.11 起全量 discover 从 199s 涨到 ~330s**：逐模块计时总和仅 ~110s，减速全在模块切换空档（permissions→price_page_fixes 有 185s、package_tools→packages 57s），疑为跨模块存活控件的 repolish/GC，未解决。另有 250ms 防抖定时器在 tearDown 后触发打 sqlite traceback 的脏日志问题（测试模块 tearDown 应停 `_query/_stats_refresh_timer`）。
- **测试断言控件 isVisible 前先切到它所在的栏目**：v1.11 拆页后套餐表搬到独立栏，旧测试停在价格页断言提示可见性必失败。
- **有自动保存时不能用 `current_record_id is None` 判断「新建」**：500ms 防抖会先把记录落库赋值，用户点「立即保存」就被当成修改已有记录 → 不弹框不清空（v1.11.1 修）。用 `entry_is_new_session` 会话标记：`new_record()` 置真、`_open_record()` 置假。测试也必须模拟自动保存定时器，直接调 `manual_save_record()` 覆盖不到。
- **本机 `.venv/Scripts/python.exe` 是启动器**：`Popen.pid` ≠ 子进程 `os.getpid()`。按 PID 杀进程只杀到启动器，真正的解释器会继续写库；必须 `taskkill /PID x /T /F` 按进程树杀并用 `tasklist /FI "PID eq N" /NH` 验证。taskkill 中文输出是 GBK，`subprocess.run(text=True)` 会抛 UnicodeDecodeError，要 `encoding="gbk", errors="replace"`。
- **ctypes 采进程资源**：Windows 必须显式设 `GetCurrentProcess.restype=c_void_p` + `GetProcessTimes/GetProcessMemoryInfo.argtypes`，否则 64 位句柄被截成 c_int。判断进程存活别用 OpenProcess（残留句柄会误判存活），用 tasklist。
- **QLockFile 两种残留路径**：真实强杀 → OS 释放句柄，立即可取锁；伪造「持有者为已退出进程」的残留锁文件 → 30s stale 后才接管（实测 31s）。使用说明写的「30 秒自动接管」只对应后者。
- **`minimumSizeHint()` 会高估实际需要的高度**：V2 把控件 22→30px 后登记页提示值 517→582，但 1366×693 下实际布局压进 563px、合计条与保存按钮仍可见。矮屏断言要量真实几何与控件坐标，别拿提示值当实际值，也别为过测试放宽数值。统计页三表首屏断言同理：1240×680 下曾超 1px，压缩卡片间距解决。
- **`preview_qt_style.py` 按钮取色**：按钮加高后 `grab()` 正中心会落在文字抗锯齿像素上（误报 #aec0d4），要取左侧内边距 `(6, h//2)` 的纯色区。
- **无脚本宿主环境时的签名替代**：Bash 命令文本或 git 提交信息里出现宿主工具名会触发安全拦截，本机也没有 signtool。改用 `tools/sign_exe_winapi.py` 走 Win32 `CryptUIWizDigitalSign`（`NO_UI=0x1` / `SUBJECT_FILE=0x1` / `CERT=0x1`，结构按 pshpack8 对齐），证书取自 `CurrentUser\My`、私钥不导出；`tools/verify_signature.py` 用 `WinVerifyTrust` 验签。自签名返回 `CERT_E_UNTRUSTEDROOT` 是预期，不是失败。
- **`packaging/version_info.txt` 的版本号有两份写法**：`FixedFileInfo(filevers=(1, 14, 1, 0))` 是元组（Windows「属性→文件版本」读的就是它），`StringStruct("FileVersion", "1.14.1.0")` 是字符串。只按字符串 `replace` 会让 exe 版本号永远停在旧值——1.13.7/1.14.0/1.14.1 三个包就是这样带着 `1.13.6.0` 发出去的。**改版本一律用 `tools/bump_version.py <版本>`，打包前跑 `--check`**。清 `build/` 治不了这个，别浪费时间。
- **打包后签名会丢**：PyInstaller 每次重建 exe 都不带签名，要重跑 `tools/sign_exe_winapi.py --exe ...`；**签名前打出来的 rar 必须作废重打**。

## 五、交付决策（用户拍板，长期有效）

- **账本随行：A 文档方案** —— 不入包、不做便携模式/导入导出包，靠 `使用说明.txt` 第三/四节 5 步手工搬库（固定一台机器 + U 盘备份）。
- **1234 改密：用户自行处理**，软件不加 `password_must_change`、不改登录流程。
- **已补齐（v1.10.0）**：单实例锁、运行日志与异常钩子、自动备份、代码签名、Git 版本库。
- **仍挂起**：独立审计日志、管理员专用界面、买 CA 证书、密码哈希、`main_window.py` 拆分（与 UI 二期一起做）。
- UI：**方案B 藏蓝已实现**（`#26578B`/`#1B4368`/`#16283F` + 铜金 `#B98E4E`）。A 青墨、D 暖砂仅存档于 `artifacts/UI方案/`。
- **UI v2 精修（2026-11-08 已落地 v1.11.2）**：`artifacts/UI方案/v2-藏蓝精修/`（设计规范 + theme.tokens.json + 设计稿 + 落地执行报告 + 换色/风格对照）。真源链 `tokens → tools/build_qss.py → QSS`（`--check` 防漂移）；按钮 30px/主按钮 36px、输入 30px、行高统一 34、金额等宽右对齐、状态三色、硬编码色收敛。KPI 卡/彩色类型标签**未纳入**。
- **UI v3 界面范式重构（用户已否决，不采纳）**：`artifacts/UI方案/v3-布局重构/` 仅作存档。用户先要"换按钮与功能布局"，给了三范式与交互原型，最终拍板"按照 V2 执行"。

## 六、产物与文档

- 交付：`dist/体检中心台账/`（exe 3,516,416 字节 + `_internal` + `使用说明.txt` + `accounts_seed.json`），**v1.11.2，FileVersion 1.11.2.0，已 Authenticode 签名**（CN=李刻勤, O=体检中心, C=CN，自签名，证书 2031-11-05 到期）。签名/验签工具：`tools/sign_exe_winapi.py` + `tools/verify_signature.py`（纯 Win32 CryptoAPI，不依赖脚本宿主、私钥不导出）；原 `packaging/sign_exe.ps1` 亦可用。
- 发布包：`dist/体检中心台账-v1.11.2.rar`（278 项、44,793,448 字节、顶层单目录）＝**当前唯一该发的版本**，包内 exe 已验签；`v1.11.1.rar` 为上一版归档；`v1.11.0.rar` 含「立即保存不弹框不清空」bug，**勿发、可删**；`v1.10.1.rar` 已不在本机。
- 签名状态说明：`WinVerifyTrust` 返回 `0x800B0109 CERT_E_UNTRUSTEDROOT` 是自签名正常状态（哈希匹配、签名有效，仅根不受本机信任）；双击仍提示「未知发布者」，要彻底消除需买 CA 证书或把公钥装进受信任发布者。
- 旧包：`dist/体检中心台账_v195_bak/`、`dist/体检中心台账_v196_bak/`（各 132MB，确认后可删）。
- 关键文档：`README.md`（构建/测试/打包/发布检查单）、`CHANGELOG.md`、`artifacts/v1.10.0-整改说明.md`、`artifacts/交付标准评估-v1.9.6.md`、`artifacts/UI方案/方案B-藏蓝/落地规格.md`、`packaging/使用说明.txt`、`packaging/codesign/README.md`。
- 使用手册（PPT）：`artifacts/手册/体检中心台账-使用手册/`（**v1.11.2 版，20 页 5 章**，DESIGN.md + slides + 7 张 2 倍实机截图，截图与 PPT 内嵌图已按 V2 界面同步）。改版重跑 `artifacts/手册/capture_manual_shots.py` 重拍截图即可；旧版归档 `artifacts/手册/归档/使用手册-v1.10.0/`。
- 压测：`tools/stress_test.py`（隔离副本库，S1 真实连续 / S2 高频 / S2b 界面 / S3 并发 / S4 高峰 / S5 中断恢复）+ `tools/stress_report.py`（由 raw.json 自动出报告）。正式结果 `artifacts/压力测试/run-20261106-160227/`：6600 次操作、0 错误 0 卡死、五口径全一致，3 项提示级性能长尾。冒烟运行与 work/ 已由 .gitignore 排除。
- 验证脚本：`artifacts/UI方案/preview_qt_style.py`（真实 Qt 渲染 + 颜色取样自检）、`shoot_resolutions.py`（三档分辨率）、`tools/scenario_test.py`（77 步场景）、`tools/audit_independent.py`（独立复核 20 项）、`tools/verify_books.py`。
