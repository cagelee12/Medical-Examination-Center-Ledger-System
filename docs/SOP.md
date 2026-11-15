# 项目 SOP · 体检中心台账软件

> **每次开工先读这份，再读任务。** 上下文会被压缩，这份文件是唯一不会丢的约定。
> 版本：v1.15.0 起生效 · 最后更新 2026-11-15

---

## 0. 五条铁律（违反任何一条都算改坏）

| # | 铁律 | 为什么 |
|---|---|---|
| 1 | **不改模板原件** `E:\体检中心\台账模板（不可修改项目版）.xls` | 那是业务基线，只读 |
| 2 | **不静默改钱**：界面显示 = 入库值，绝不后台重算 | 前台按屏幕报数，改一次就是错账 |
| 3 | **金额口径只有一处实现** `database.resolve_charge_cents` / `charge_from_lines` | 口径分叉 = 导出与软件对不上 |
| 4 | **不改测试迁就代码** | 测试红了先问"是需求变了还是代码错了" |
| 5 | **不顺手重构** | 改哪修哪，`main_window.py` 3800 行，动一处崩三处 |

补充：

- 不许删数据库、不许删记录做"清理"，除非用户明确点名。
- 不许把 `check_books` / `check_final_consistency` 接回计算链路（见 §6 死代码）。
- 每次交付必须能回答："改了哪个文件、哪一行、原来是什么、现在是什么"。

---

## 1. 金额模型（最容易搞错，先看这张表）

| 概念 | 字段 | 谁定 | 说明 |
|---|---|---|---|
| **单价** | `record_items.unit_price_cents` | 价格页 | 医保/标准定价，**不是实收** |
| **实收（行）** | `record_items.charge_cents` | 录入时手填 | NULL = 按 `单价×数量`；填了就按填的 |
| **实收（整单）** | 由 `resolve_charge_cents` 算 | 系统 | 见下方三分支 |
| **折后** | `record_items.final_amount_cents` | 人工逐行填 | 给科室的诊断费，与套餐无关 |
| **套餐打包价** | `records.charge_cents` | 套用套餐带入 | 整单一个数，不属于任何单项 |

### 整单实收三分支（唯一口径）

```
没有打包价                    → Σ(行实收)
有打包价 + 有套餐内行(from_package=1) → 打包价 + Σ(套餐外行实收)
有打包价 + 一行都没标来源      → 就是打包价（历史账/导入，不能把明细再加一遍）
```

### 套餐内项目「不赋真实值」

- 登记页明细表：套餐内的行**显示「套餐内」**，不显示金额。
- 统计页：**项目层不出现实收**（见 §3.5）。
- 套餐模板编辑：单价只是参考价，不是售价。

> 2026-11-15 定稿：禁止把整单实收按标价占比分摊到项目行。
> 摊出来是「套餐 80 元 → 化验 77.94」这种不是任何真实收入的数字，前台看不懂。

---

## 2. 数据模型约定

```
records          一笔记账（日期/类型/单位/姓名/打包价/套餐名/折后合计/记账人）
record_items     明细行（项目/数量/单价/行实收/折后/from_package/录入人）
items            项目字典（编码/名称/默认单价/默认数量/启用状态）
packages         套餐模板（名称/打包价/包含项目）
users            账户（2-10 汉字名，4-12 位数字密码）
```

- **历史不追溯**：明细保存当时的单价/折后，改价不影响旧账。
- **金额一律按「分」整数存储**，不用 float。
- `records.id` 带 `AUTOINCREMENT`，删掉的号不再复用。
- 库位置：`%LOCALAPPDATA%\体检中心台账\ledger.db`（**不在程序目录**）。
- 迁移：`Database.__init__` 里用 `PRAGMA table_info` 判断加列，只加不删、不回填（除非有明确理由）。

---

## 3. 各板块功能边界

### 3.1 登记页

| 能做 | 不能做 |
|---|---|
| 新建 / 编辑自己的账 / 追加到他人账 | 改他人录入的明细行 |
| 套用套餐、检索套餐、取消套餐 | 让套餐价残留在"套餐行已删光"的单上 |
| 每行单独填实收 | 用实收覆盖单价 |

关键规则：

- **一单状态全部走 `EntryDraft`**（`ledger/entry_draft.py`）。任何地方都不许直接
  `self.entry_lines.append/ del / =`，必须用 `draft.add/replace/remove/mark_saved/load/reset`。
- 保存后必须 `mark_saved()` 回填行 id，否则连点保存会重复插行。
- 补录只带 `id is None` 的新行；`extend_pending` 内部清 id 与 `from_package`。
- 套餐价三层兜底：显式按钮 / 删光套餐行自动清 / 保存前再查一次。
- 自动保存（500ms 防抖）**不弹窗**；遇到同日同客户只提示，等用户点「立即保存」。

### 3.2 记录查询页

- 编号是**本次筛选结果里的序号**（按日期从早到晚），不是数据库 id。
- 「单位 / 套餐」显示规则：单位为 + 套餐 → `单位 · 套餐`（**用间隔号，不用括号嵌套**）。
- 实收列与导出「金额」列同口径。
- 删除 = 连明细一起删（`delete_record` 显式删子表，不依赖 PRAGMA）。

### 3.3 价格与项目设置

- 项目可新增、可停用（**固定项目也允许停用**），禁止物理删除已被引用的项目。
- 台账类型同理：可停用，不可删。
- 改价只影响以后的新账。

### 3.4 套餐模板

- 套餐 = 名称 + 打包价 + 项目清单。
- 打包价可空（= 按明细算）。
- 套用后明细行标 `from_package=1`。

### 3.5 统计页（2026-11-15 定稿）

**只有两张表**：

| 表 | 列 | 口径 |
|---|---|---|
| 各项目汇总 | 项目 / 笔数 / 数量合计 / 折后合计 | **不出现实收** |
| 按月汇总 | 月份 / 笔数 / 实收合计 / 折后合计 | 整单实收按月累加 |

- 顶部合计：`共 N 笔 · 实收合计 ¥x · 折后合计 ¥y`（实收是真实整单收入）。
- 项目表标题行：`合计 N 笔 ｜ 折后 ¥x`。
- **没有「项目明细」表**——项目层的分摊实收不是实际收入，统计没价值，已移除。
- 恒等式（仍要守住）：
  ```
  Σ 按月实收 == 总计实收 == Σ 查询页 real_cents
  Σ 项目折后 == Σ 按月折后 == 总计折后
  ```
- 快捷档：今日 / 近 7 天 / 近 30 天 / 上月 / 全部。
- 改日期即刷新（250ms 防抖），不用点「统计」。

### 3.6 账目自检

- 按**记账人**核对区间内的账，只列实收。
- 不再显示"返款合计/账面合计"这类口径结论。

### 3.7 数据管理 / 导出

- 导出明细 Excel：`单位刷卡/钱条/禾连/采越健康/下午前台` 五张工作表，「金额」列 = 整单实收。
- 导出统计 Excel：**两张工作表**（各项目汇总 / 按月汇总），与页面同一套数。
- 备份：启动/退出自动备份到 `backups\`，保留最近 30 份。

---

## 4. 开发流程 SOP

### 改之前

1. 读本文件 §0–§3。
2. `git status` 确认工作区干净；不干净先问清楚哪些是要提交的。
3. 复现问题（临时库 + 脚本），不要靠读代码猜。
4. 判断改哪一层：**数据层 → 界面层 → 导出层 → 测试**，四层要同步。

### 改的时候

- 一次只改一个逻辑点，改完立刻跑受影响模块。
- 改金额相关，必须同步检查四处出口：查询页 / 统计页 / 导出 / 登记页合计条。
- 改数据模型，必须写迁移（`PRAGMA table_info` 判断 + 老数据语义不变）。
- 新增字段要在 `SELECT` 里显式列出并检查别名（`records.charge_cents` 与
  `record_items.charge_cents` **同名会取错**，行级要 `AS line_charge_cents`）。

### 改完必做

```bash
# 1) 静态检查
.venv/Scripts/python.exe -m ruff check app.py ledger/ tests/

# 2) 受影响模块
QT_QPA_PLATFORM=offscreen PYTHONPATH="$PWD" \
  .venv/Scripts/python.exe -m unittest tests.test_xxx

# 3) 全量（约 15 分钟，放后台）
QT_QPA_PLATFORM=offscreen PYTHONPATH="$PWD" \
  .venv/Scripts/python.exe -m unittest discover -s tests

# 4) 人工看界面（截图 + 读图），测试通过不等于界面对
```

### 发布

```bash
.venv/Scripts/python.exe tools/bump_version.py 1.15.0    # 版本号三处一起改
.venv/Scripts/python.exe tools/bump_version.py --check    # 打包前校验
rm -rf build && PYTHONPATH="$PWD" .venv/Scripts/python.exe -m PyInstaller \
  --noconfirm --distpath dist_v1150 --workpath build 体检中心台账.spec
"C:/Users/admin/.workbuddy/binaries/python/envs/default/Scripts/python.exe" \
  tools/sign_exe_winapi.py --exe "dist_v1150/体检中心台账/体检中心台账.exe"
# 签名后必须重打 rar（签名前的包作废）
"/c/Program Files/WinRAR/Rar.exe" a -r -m3 -ep1 -idq \
  "dist/体检中心台账-v1.15.0.rar" "dist_v1150/体检中心台账"
git add -A && git commit && git tag v1.15.0
```

---

## 5. 测试 SOP

- **断言要落在出错的那一行**。只断言外围数据会漏掉真实异常：
  曾经 416 项全绿，同时统计页每次点选都在抛 `TypeError`。
- 界面测试必须设 `QT_QPA_PLATFORM=offscreen`，且 `QApplication` 只建一次。
- `tearDown` 要停 `_query_refresh_timer` / `_stats_refresh_timer`，否则测试结束后
  定时器仍触发、打出 sqlite traceback 脏日志。
- 涉及几何/折行的断言要加载生产字体（`appmod.configure_font`）。
- 改了功能导致断言对象消失时，**改测试是合法的**，但要在测试 docstring 里写明
  "因为哪个功能被去掉"，不能只把断言删掉。

---

## 6. 已知坑（都踩过，别再踩）

| 坑 | 事实 |
|---|---|
| QSS `min-width` | 会把 QLabel 的 sizeHint 压成该值，长文案被硬裁且不报警 |
| `✓`(U+2713) | 微软雅黑下退化成方框，行首用 `•` |
| 普通 `QDialog` | 没有 QSS 背景规则会落到 Fusion 灰 `#efefef` |
| 中文 `QTest.keyClicks` | 会崩进程，中文输入走 `setText` |
| PowerShell 5.1 读 `.ps1` | 必须 UTF-8 BOM，否则中文按 ANSI 解析报语法错误 |
| 版本号 | `version_info.txt` 里 `filevers=(1,14,1,0)` 是元组（Windows 属性读它），`StringStruct("FileVersion","1.14.1.0")` 是字符串。**只改字符串会让 exe 版本号永远停在旧值** → 一律用 `tools/bump_version.py` |
| 签名 | PyInstaller 每次重建都丢签名，必须重签；**签名前的 rar 作废重打** |
| 自签名验签 | `WinVerifyTrust` 返回 `0xCERT_E_UNTRUSTEDROOT` 是预期，不是失败 |
| 全量测试耗时 | 约 15 分钟（跨模块空档慢），跑的时候放后台 |
| 单实例锁 | 伪造的残留锁要 30s 才接管；真实强杀后 OS 立即释放 |
| 死代码 | `check_final_consistency` / `FINAL_MISMATCH` / `REFUND_GT_PRICE` / `check_books` 都是 v1.12 后的遗留，**已标【已废弃】，不许接回计算链路** |

---

## 7. 交付物清单

| 产物 | 位置 |
|---|---|
| 发布包 | `dist/体检中心台账-vX.Y.Z.rar`（顶层单目录、无 bat、exe 已签名） |
| 源码 | `app.py` + `ledger/*.py` + `tests/` |
| 变更记录 | `CHANGELOG.md`（每版新增一节，写清"为什么"） |
| 改动/回滚说明 | `artifacts/回滚说明-vX.Y.Z.md` |
| 使用手册 | `artifacts/手册/体检中心台账-使用手册/`（界面改动后重拍截图） |
| 发布检查单 | 本文 §4「发布」 |

---

## 8. 待定事项（用户未拍板，别自己决定）

- 补录模式是否恢复自动保存（当前停用，防部分保存）。
- 单位为空时，同日同名是否仍要查重（当前会互相命中）。
- 查重是否纳入套餐（当前只看 日期+单位+姓名）。
