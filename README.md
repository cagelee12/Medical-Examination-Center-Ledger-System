# 体检中心台账

体检中心前台使用的收费台账桌面软件：登记、查询、对账、导出、备份，全部在本机完成，不联网。

- 当前版本：**v1.15.0**
- 技术栈：Python 3.13 + PySide6（Qt 6）+ SQLite + openpyxl + PyInstaller（目录模式）
- 运行平台：Windows 10/11（单机单用户，无并发设计）

> **开工前必读 [`docs/SOP.md`](docs/SOP.md)**：五条铁律、金额模型、各板块功能边界、
> 开发与发布流程、已知坑。改代码之前先看它。

---

## 1. 交付物在哪

| 内容 | 路径 |
|---|---|
| 可直接使用的程序 | `dist/体检中心台账/`（exe + `_internal` + `使用说明.txt`） |
| 给前台看的说明 | `packaging/使用说明.txt`（随包发行，与 exe 同目录） |
| 版本变更记录 | `CHANGELOG.md` |
| 开发规程（**必读**） | `docs/SOP.md` |
| 专题说明与验收报告 | `artifacts/`（价格导入口径、场景测试、独立复核、UI 规格等） |
| 签名证书与脚本 | `packaging/codesign/`、`packaging/sign_exe.ps1` |

**`_internal` 必须与 exe 同行**，只拷 exe 无法启动（目录模式，非单文件）。

---

## 2. 目录结构

```
记账软件开发/
├── app.py                 入口：QApplication、主题 QSS、日志/锁/备份接线
├── ledger/
│   ├── constants.py       5 类台账、26 个项目、默认价格、版本号
│   ├── database.py        表结构、迁移、权限校验、金额落库（唯一数据层）
│   ├── money_guard.py     金额规则唯一来源（三态校验：ok/pending/拒收）
│   ├── books.py           只读五口径自检（不对账、不写库）
│   ├── importer.py        Excel 导入（判重、合计行剔除、日期纠偏、待查单）
│   ├── exporter.py        按原模板导出（5 工作表 + 55 列）
│   ├── pricing.py         从历史台账统计建议价（众数口径）
│   ├── units.py           单位名清洗 + 拼音首字母检索
│   ├── accounts.py        登录、账户管理
│   ├── diagnostics.py     日志、异常钩子、Qt 消息、faulthandler
│   ├── backup.py          自动备份与保留策略
│   ├── single_instance.py 单实例锁
│   └── main_window.py     主窗口与五个页面（体量最大，约 3200 行）
├── tests/                 377 项 unittest（UI 走 offscreen）
├── tools/                 场景演练、独立复核、导入导出等一次性脚本
├── packaging/             版本资源、使用说明、签名脚本与证书
├── artifacts/             各版本专题文档、设计稿、验收数据
└── 体检中心台账.spec      PyInstaller 打包配置
```

---

## 3. 环境准备

```bash
# Python 3.13，项目已带虚拟环境
E:/workbody\ data/记账软件开发/.venv/Scripts/python.exe -m pip install -r requirements.txt
```

运行时依赖只有三个：`PySide6-Essentials`、`openpyxl`、`pypinyin`。
开发/演练额外需要：`pip install -r requirements-dev.txt`（coverage、ruff、xlrd、pillow）。

---

## 4. 运行

```bash
# 源码运行（开发）
PYTHONPATH="E:/workbody data/记账软件开发" .venv/Scripts/python.exe app.py

# 用独立的库文件运行（不碰真实账本）
LEDGER_DB_PATH=/tmp/demo.db PYTHONPATH=... .venv/Scripts/python.exe app.py
```

数据库默认在 `%LOCALAPPDATA%\体检中心台账\ledger.db`，可用 `LEDGER_DB_PATH` 覆盖。

---

## 5. 测试

```bash
# 全量（377 项，约 9 分钟）
PYTHONPATH="E:/workbody data/记账软件开发" .venv/Scripts/python.exe -m unittest discover -s tests

# 单个模块
PYTHONPATH=... .venv/Scripts/python.exe -m unittest tests.test_books -v

# 覆盖率
PYTHONPATH=... .venv/Scripts/python.exe -m coverage run --source=ledger,app -m unittest discover -s tests
.venv/Scripts/python.exe -m coverage report --skip-covered
```

约定：

- UI 测试统一 `QT_QPA_PLATFORM=offscreen`，**不要**在测试里再次调用 `QApplication.setStyleSheet()`（会 repolish 全部存活控件，全量跑从 78 秒劣化到 253 秒）；
- 涉及界面的测试需要 `appmod.configure_font(app)`，否则 13px 中文度量比生产宽 28%，折行断言会误报（`tests/test_login_ui.py` 已按此处理）；
- 凡是"同一天"逻辑（查重、统计）的测试，种子日期要取表单当前日期，不要写死（v1.10 修过两处）。

---

## 6. 打包

```bash
# 打到临时目录，避免覆盖正在运行的旧包（Windows 会报 WinError 5）
PYTHONPATH="E:/workbody data/记账软件开发" .venv/Scripts/python.exe -m PyInstaller \
  --noconfirm --distpath dist_v110 --workpath build 体检中心台账.spec

# 校验版本资源 → 签入 → 替换
powershell -ExecutionPolicy Bypass -File packaging\sign_exe.ps1 -ExePath "dist_v110\体检中心台账\体检中心台账.exe"
cp packaging/使用说明.txt "dist_v110/体检中心台账/"
cp accounts_seed.json "dist_v110/体检中心台账/"
mv dist/体检中心台账 dist/体检中心台账_旧版备份 && mv dist_v110/体检中心台账 dist/

# 无脚本宿主环境时的等价路径（纯 Win32 CryptoAPI，私钥不导出）
.venv/Scripts/python.exe tools/sign_exe_winapi.py --exe "dist/体检中心台账/体检中心台账.exe"
.venv/Scripts/python.exe tools/verify_signature.py --exe "dist/体检中心台账/体检中心台账.exe"
```

打包后必查：

1. `Get-Item exe).VersionInfo.FileVersion` 是否为当前版本；
2. 签名 `Get-AuthenticodeSignature` 是否为 `Valid`；
3. 用**库副本**冒烟启动：`LEDGER_DB_PATH=/tmp/x.db QT_QPA_PLATFORM=offscreen timeout 6 exe`，退出码 124 = 稳定运行；
4. 真实账本一个字节都不能动（打包与冒烟都不应指向生产库）。

---

## 7. 运行期文件都在哪

| 用途 | 位置 | 说明 |
|---|---|---|
| 账本 | `%LOCALAPPDATA%\体检中心台账\ledger.db` | 唯一数据源 |
| 自动备份 | `...\体检中心台账\backups\ledger-YYYYMMDD-HHMMSS.db` | 启动与退出各一次，保留最近 30 份 |
| 迁移前备份 | 同目录 `ledger.bak-*` | 改表结构前自动生成 |
| 运行日志 | `...\体检中心台账\logs\app-YYYYMMDD.log` | 2MB 轮转、留 3 份、清 30 天前 |
| 崩溃栈 | `...\体检中心台账\logs\fatal.log` | 段错误等硬崩溃 |
| 单实例锁 | `...\体检中心台账\app.lock` | 进程异常退出后 30 秒自动接管 |

排查现场问题的第一步永远是：**要最新的 `logs\app-*.log`**。

---

## 8. 发布检查单

- [ ] 版本号：`ledger/constants.py` 的 `APP_VERSION` 与 `packaging/version_info.txt` 一致
- [ ] `CHANGELOG.md` 补上本次变更
- [ ] 全量 377 项测试通过
- [ ] `dist/` 内 exe 版本资源正确、签名 `Valid`、`使用说明.txt` 已同步
- [ ] 生产库只读核对（记录数 / 明细行 / 账户数 / 返款合计）与发版前一致
- [ ] 打 tag：`git tag -a v1.10.0 -m "..."`

---

## 9. 维护约定（重要，别踩）

1. **金额一律按"分"存整数**，禁止用 float 参与计算；元→分走 `cents()`（Decimal）。
2. **金额规则只有 `money_guard.validate_line()` 一处**，不要在 UI 或 SQL 里另写一套。
3. **"折后金额"是给检查科室的诊断费/返款，由人直接填**（v1.12 起）。因为每个人
   的折扣比例不同，软件不推导它、也不按数量反推；"每份返款"字段已取消。
   `final_amount_cents` 是唯一权威值，导入导出一律照抄。
4. **实收（导出「金额」列）只有一处实现**：`database.resolve_charge_cents` /
   `charge_from_lines`，三个分支——没打包价按 `Σ单价×数量`；有打包价且有套餐行按
   「打包价 + 套餐外项目（`from_package=0`）」；有打包价但一行都没标来源（历史账）就是
   打包价。**查询页、统计页、账目自检、导出、登记页合计条都必须走它**，
   任何一处另写一遍判断，导出就会和软件对不上、财务直接错账。
   `records.charge_cents` 存的是打包价基数，不是最终实收，别直接拿来当金额用。
   谁在打包价里：套用带打包价的套餐带出来的行是 `from_package=1`，事后手工加的是 0。
5. 改价格不影响历史记录：明细保存当时的单价与折后金额。
6. `record_items` 行 id 必须由 `_sync_entry_line_ids()` 回填（新建和**编辑**保存后都要调），
   否则自动保存会把同一行反复插入、合计翻倍；回填按「项目+数量+单价+折后」匹配，不按位置。
7. QSS 的 `min-width` 会把 QLabel 的 sizeHint 压成该值（`amountPreview` 就踩过，文字被硬裁且不报警）。
8. QSS 的 `rgba()` alpha 必须写 0–255 整数，写 `0.2` 会被静默忽略。
9. `✓`（U+2713）在微软雅黑上会渲染成方框，行首用 `•`。
10. 普通 `QDialog` 没有背景规则时会落到 Fusion 灰 `#efefef`，新对话框记得给 `QDialog` 或 objectName 加底色。
11. 普通账户只能改自己录入的行（`created_by`），改权限前先看 `Database.update_record` 的 `actor` 校验。

---

## 10. 已知边界

- 单机单用户，不做多端并发；账本随行靠手工搬库（见 `使用说明.txt` 第三、四节）。
- 密码以明文存于本地 SQLite（4–12 位纯数字），定位是"内网单机、防误操作"而非防攻击。
- 未做代码签名以外的加固（无审计日志、无管理员专用界面）。
- 统计页的 KPI 卡片、台账类型彩色标签等属于设计稿剩余结构，尚未实现。
