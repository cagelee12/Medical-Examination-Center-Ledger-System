import json
import os
import re
import shutil
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from .constants import CHANNELS, ITEM_SPECS
from .money_guard import suspect_issues, validate_line
from .units import clean_candidates

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    price_cents INTEGER NOT NULL DEFAULT 0,
    refund_cents INTEGER NOT NULL DEFAULT 0,
    default_quantity INTEGER NOT NULL DEFAULT 1,
    sort_order INTEGER NOT NULL,
    is_fixed INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS channels (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    sort_order INTEGER NOT NULL,
    is_fixed INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    record_date TEXT NOT NULL,
    channel TEXT NOT NULL,
    unit TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    -- total_cents：返款合计（每份返款 × 数量），五口径自检以它为准。
    -- charge_cents：实收金额，病人这一单实际交了多少钱。为空表示按明细
    -- （单价 × 数量）计算；套餐是打包价时两者可以不等，这是业务常态。
    total_cents INTEGER NOT NULL,
    charge_cents INTEGER DEFAULT NULL,
    -- 登记时套用的套餐名（没套套餐为空）。查询页的「单位」列在单位为空时显示它，
    -- 前台常把套餐当单位用（散客只有"健康证""入职体检"这种说法）。
    package_name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_by TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    password TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS record_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id INTEGER NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    item_code TEXT NOT NULL,
    item_name TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    unit_price_cents INTEGER NOT NULL,
    refund_cents INTEGER NOT NULL DEFAULT 0,
    final_amount_cents INTEGER NOT NULL,
    -- 这一行是不是"套用套餐时带出来的"。带出来的算在套餐打包价里，
    -- 之后前台手工加的项目不计入套餐、要按单价另收：实收 = 套餐价 + Σ(非套餐行)。
    from_package INTEGER NOT NULL DEFAULT 0,
    -- 这一行实际收多少钱。NULL = 按「单价 × 数量」，有值就以它为准。
    -- 为什么不直接用单价：不参与医保的检查，实际收费比医保定价低，
    -- 单价是价格表（医保/标准价），实收是当场谈定的钱，两者不能绑定。
    charge_cents INTEGER DEFAULT NULL
);

-- 一次导入 = 一个批次，用于来源追溯、差额核对与整批回滚
CREATE TABLE IF NOT EXISTS import_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_file TEXT NOT NULL DEFAULT '',
    sheet TEXT NOT NULL DEFAULT '',
    year INTEGER,
    operator TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    rows_total INTEGER NOT NULL DEFAULT 0,
    rows_accepted INTEGER NOT NULL DEFAULT 0,
    rows_pending INTEGER NOT NULL DEFAULT 0,
    rows_rejected INTEGER NOT NULL DEFAULT 0,
    accepted_cents INTEGER NOT NULL DEFAULT 0,
    pending_cents INTEGER NOT NULL DEFAULT 0,
    rejected_cents INTEGER NOT NULL DEFAULT 0,
    control_cents INTEGER,
    diff_cents INTEGER,
    status TEXT NOT NULL DEFAULT 'OPEN'
);

-- 逐行问题台账：金额类问题的唯一可信清单，可关闭、可追溯、可重导
-- record_id 指向这条问题最终落到哪条记录上；没有 record_id 的是"没入账"的行。
CREATE TABLE IF NOT EXISTS import_issues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL,
    record_id INTEGER DEFAULT NULL,
    sheet TEXT NOT NULL DEFAULT '',
    row_no INTEGER NOT NULL DEFAULT 0,
    severity TEXT NOT NULL DEFAULT 'REVIEW',
    code TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    amount_cents INTEGER NOT NULL DEFAULT 0,
    raw_json TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL DEFAULT '',
    resolved_at TEXT NOT NULL DEFAULT '',
    resolved_by TEXT NOT NULL DEFAULT '',
    resolution TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_records_date ON records(record_date);
CREATE INDEX IF NOT EXISTS idx_records_channel ON records(channel);
CREATE INDEX IF NOT EXISTS idx_record_items_record ON record_items(record_id);
CREATE INDEX IF NOT EXISTS idx_issues_batch ON import_issues(batch_id);
CREATE INDEX IF NOT EXISTS idx_issues_status ON import_issues(status);

-- 套餐模板：一组固定项目的组合（例如"健康证"= 胸片 + 普检 + 化验）。
-- 只在登记时展开成明细行，历史台账不引用套餐，所以改套餐不追溯旧账。
CREATE TABLE IF NOT EXISTS packages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    note TEXT NOT NULL DEFAULT '',
    -- 实收金额：这个套餐打包卖多少钱（例如健康证 80 元）。为空表示不设打包价。
    charge_cents INTEGER DEFAULT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

-- 套餐明细：同一个项目允许出现多行（彩超按部位、化验按组套，价格各不相同）。
-- unit_price_cents 为 NULL 表示"跟随当前价格表"，非空表示该套餐专用价。
-- final_amount_cents：这个套餐里该项目的折后金额（给科室的诊断费），NULL 表示套用时留空待填。
-- refund_cents：v1.12 起不再使用（每份返款概念取消），保留列只为兼容旧库。
CREATE TABLE IF NOT EXISTS package_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    package_id INTEGER NOT NULL REFERENCES packages(id) ON DELETE CASCADE,
    item_code TEXT NOT NULL,
    item_name TEXT NOT NULL DEFAULT '',
    quantity INTEGER NOT NULL DEFAULT 1,
    unit_price_cents INTEGER DEFAULT NULL,
    refund_cents INTEGER DEFAULT NULL,
    final_amount_cents INTEGER DEFAULT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_package_items_pkg ON package_items(package_id);
"""


def default_database_path() -> Path:
    override = os.environ.get("LEDGER_DB_PATH")
    if override:
        return Path(override)
    root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    return root / "体检中心台账" / "ledger.db"


def calculate_line_cents(unit_price_cents: int, quantity: int, discount_percent: float) -> int:
    """旧版按折扣计算，仅用于兼容历史数据与测试。"""
    amount = Decimal(unit_price_cents) * Decimal(quantity) * Decimal(str(discount_percent)) / Decimal(100)
    return int(amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def calculate_refund_cents(refund_cents: int, quantity: int) -> int:
    """旧的派生口径：折后合计 = 每份返款 × 数量。

    v1.12 起「折后」改为人工填写，这个函数只保留给历史数据换算与旧调用兼容。
    """
    return int(refund_cents) * int(quantity)


def line_final_cents(line) -> int:
    """取一条明细的折后金额（给科室的诊断费/返款）。

    v1.12 起由人直接填 `final_amount_cents`——每个人的折扣比例不同，软件算不出来。
    为兼容旧调用（只给 refund_cents 的脚本与导入数据），缺 final 时仍按
    「每份返款 × 数量」换算一次，结果与改动前一致。
    """
    final = line.get("final_amount_cents")
    if final is not None:
        return int(final)
    return calculate_refund_cents(line.get("refund_cents", 0), line.get("quantity", 0))


def line_charge_cents(line):
    """一行的实收：填了就用填的，没填按「单价 × 数量」。

    单价是价格表里的定价（医保/标准价），实收是实际收的钱。不参与医保的检查
    实际收费更低，所以两者不能互相推导，必须分开存。
    """
    value = line.get("charge_cents")
    if value is None:
        return int(line.get("unit_price_cents") or 0) * int(line.get("quantity") or 0)
    return int(value)


def resolve_charge_cents(charge_cents, price_sum, outside_sum, has_package_line):
    """一条账的实收（病人实际交的钱）——**全库唯一口径**。

    参数都是数，不依赖行对象，所以查询页的 SQL、导出、统计、登记页可以共用同一套
    判断，不会各算各的（口径一旦分叉，导出跟软件对不上，财务就会错账）：

        charge_cents      记录上的打包价（NULL = 没套打包价）
        price_sum         Σ 单价 × 数量（全部明细）
        outside_sum       Σ 套餐外明细（from_package = 0）的单价 × 数量
        has_package_line  是否存在 from_package = 1 的明细

    三分支：
      · 没有打包价            → 全部明细合计；
      · 有打包价 + 有套餐行   → 打包价 + 套餐外项目（后来手工加的，该另收）；
      · 有打包价、一行都没标   → 就是打包价（1.13.4 之前的历史账、直接写库的导入行），
                                不能把明细再加一遍，否则老账凭空多钱。
    """
    if charge_cents is None:
        return int(price_sum)
    if not has_package_line:
        return int(charge_cents)
    return int(charge_cents) + int(outside_sum)


# 参数"未提供"的哨兵。
# 为什么不用 None：`charge_cents=None` 本身是有意义的（= 取消套餐价、按明细合计），
# 而"调用方根本没传这个参数"是另一回事。两者混用会让"脚本只改姓名"把套餐价冲成 NULL。
_MISSING = object()


class LossError(ValueError):
    """返款（折后合计）大于实收 —— 这一单是赔钱的。

    继承 ValueError，老的 except ValueError 仍能兜住；界面另外精确捕获它，
    弹一次"仍要保存吗"让人确认（历史脏数据、或真的亏本做活动）。
    """


def normalize_channel(value):
    """类型名归一化：去掉首尾空白，含全角空格（U+3000）与 Tab。

    为什么不用 SQL 的 TRIM：SQLite 的 `TRIM()` 只认 ASCII 空格，
    从 Excel 粘过来的全角空格、制表符它剥不掉，query 端兜底会漏。
    Python 的 `str.strip()` 这几种都认，所以脏值在**入库时**就挡掉。

    Args:
        value: 原始类型名（可能带空白，也可能是 None）
    Returns:
        str: 去空白后的类型名；None 视作空串
    """
    return (value or "").strip()


def like_pattern(term):
    """把用户输入转成 LIKE 模式，转义通配符。

    不转义的话，搜 `%` 会变成"匹配一切"、搜 `_` 会匹配任意单字，
    前台粘进一个带百分号的文本就得到全库，看起来像"搜索根本没生效"。

    Args:
        term: 用户输入的关键字（已 strip）
    Returns:
        str: 可直接绑定给 `LIKE ? ESCAPE '\\'` 的模式串
    """
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def line_charge_key(line):
    """行实收的归一值，用于"两行是否完全一样"的比较。

    `None`（按单价×数量）与"显式填成单价×数量"在业务上是同一个意思，
    比较时必须归一，否则同一笔钱会因为写法不同被判成两行。

    Args:
        line: 含 unit_price_cents / quantity / charge_cents 的明细行
    Returns:
        int: 以分为单位的归一实收
    """
    value = line.get("charge_cents")
    if value is None:
        return int(line.get("unit_price_cents") or 0) * int(line.get("quantity") or 0)
    return int(value)


def record_loss_cents(charge_cents, lines):
    """这一单亏多少钱（分）。`折后合计 - 整单实收`，<= 0 表示不亏。

    用**整单**口径而不是逐行：有的项目折后偏高、有的偏低，只要合计不超
    就不算赔钱；逐行拦会把正常的"某项目给多一点"当成错误。

    Args:
        charge_cents: 记录级打包价（None 表示按明细单价合计）
        lines: 明细行，需含 quantity / unit_price_cents / final_amount_cents /
               from_package / charge_cents（界面行与库行都满足）
    Returns:
        int: 亏损额（分）。正数才是亏。
    """
    total_final = sum(line_final_cents(line) for line in lines)
    return total_final - charge_from_lines(charge_cents, lines)


def charge_from_lines(charge_cents, lines):
    """同 resolve_charge_cents，直接吃明细行对象。

    行里只需要 `unit_price_cents` / `quantity` / `from_package` 三个键，
    所以数据库查出来的行、登记页的 entry_lines 都能直接传进来。
    """
    price_sum = 0
    outside_sum = 0
    has_package_line = False
    for line in lines:
        amount = line_charge_cents(line)
        price_sum += amount
        if line.get("from_package"):
            has_package_line = True
        else:
            outside_sum += amount
    return resolve_charge_cents(charge_cents, price_sum, outside_sum, has_package_line)


USERNAME_PATTERN = re.compile(r"^[\u4e00-\u9fff]{2,10}$")
PASSWORD_PATTERN = re.compile(r"^\d{4,12}$")


def validate_username(name):
    name = (name or "").strip()
    if not USERNAME_PATTERN.fullmatch(name):
        raise ValueError("账户名必须是 2-10 个汉字，不能包含字母、数字或符号。")
    return name


def validate_password(password):
    password = (password or "").strip()
    if not PASSWORD_PATTERN.fullmatch(password):
        raise ValueError("密码必须是 4-12 位纯数字。")
    return password


class Database:
    def __init__(self, path=None):
        self.path = Path(path) if path else default_database_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def connect(self):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @contextmanager
    def session(self):
        conn = self.connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _backup_before_migration(self):
        """只读检查结构是否需要迁移；需要则先复制一份旧库（最多保留 5 份）。"""
        if not self.path.exists() or self.path.stat().st_size == 0:
            return
        conn = sqlite3.connect(self.path)
        try:
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if "items" not in tables:
                return
            item_cols = {row[1] for row in conn.execute("PRAGMA table_info(items)")}
            line_cols = ({row[1] for row in conn.execute("PRAGMA table_info(record_items)")}
                         if "record_items" in tables else set())
            record_cols = ({row[1] for row in conn.execute("PRAGMA table_info(records)")}
                           if "records" in tables else set())
            issue_cols = ({row[1] for row in conn.execute("PRAGMA table_info(import_issues)")}
                          if "import_issues" in tables else set())
            channel_cols = ({row[1] for row in conn.execute("PRAGMA table_info(channels)")}
                            if "channels" in tables else set())
            package_cols = ({row[1] for row in conn.execute("PRAGMA table_info(packages)")}
                            if "packages" in tables else set())
            package_item_cols = (
                {row[1] for row in conn.execute("PRAGMA table_info(package_items)")}
                if "package_items" in tables else set())
        finally:
            conn.close()
        # 任何会改结构的迁移都必须先备份。漏判一项就等于"改坏了没得退"，
        # 所以这里按"目标结构里新增的列"逐项对照，而不是只盯最早那几列。
        # 必须覆盖 initialize() 里每一个会 ALTER / UPDATE 的列：1.12 之后加的
        # charge_cents / package_name / from_package / packages.charge_cents /
        # package_items.final_amount_cents / channels.is_fixed/enabled 缺任一项，
        # 都会变成"不备份却改写历史数据"。
        needs_migration = bool(
            {"is_fixed", "enabled", "refund_cents", "default_quantity"} - item_cols
            or "discount_percent" in line_cols
            or "refund_cents" not in line_cols
            or "created_by" not in line_cols
            or "charge_cents" not in line_cols
            or "from_package" not in line_cols
            or {"created_by", "updated_by", "import_batch_id", "check_status"} - record_cols
            or "charge_cents" not in record_cols
            or "package_name" not in record_cols
            or {"is_fixed", "enabled"} - channel_cols
            or "charge_cents" not in package_cols
            or "final_amount_cents" not in package_item_cols
            or ("import_issues" in tables and "record_id" not in issue_cols)
            or {"packages", "package_items"} - tables
        )
        if not needs_migration:
            return
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = self.path.with_name(f"{self.path.stem}.bak-migrate-{stamp}{self.path.suffix}")
        if not target.exists():
            shutil.copy2(self.path, target)
        olds = sorted(self.path.parent.glob(f"{self.path.stem}.bak-migrate-*{self.path.suffix}"))
        for old in olds[:-5]:
            old.unlink(missing_ok=True)

    def _clean_channel_whitespace(self):
        """把历史数据里类型名首尾的空白洗掉（幂等，没有脏值就不写库）。

        只去空白、不改名字：`'下午前台 '` → `'下午前台'`。这样查询、导入判重、
        导出建表名三处都不必各写一套兜底，脏值只存在过一次。
        """
        with self.session() as conn:
            rows = conn.execute("SELECT id, channel FROM records").fetchall()
            fixes = [(normalize_channel(row["channel"]), row["id"])
                     for row in rows if row["channel"] != normalize_channel(row["channel"])]
            if not fixes:
                return 0
            conn.executemany("UPDATE records SET channel=? WHERE id=?", fixes)
        return len(fixes)

    def initialize(self):
        """建表与结构迁移。检测到需要迁移时先备份旧库，升级失败可回退。"""
        self._backup_before_migration()
        with self.session() as conn:
            conn.executescript(SCHEMA)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(items)")}
            if "is_fixed" not in columns:
                conn.execute("ALTER TABLE items ADD COLUMN is_fixed INTEGER NOT NULL DEFAULT 1")
            if "enabled" not in columns:
                conn.execute("ALTER TABLE items ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
            # 折扣百分比 -> 每份返款金额 + 默认数量（倍数）
            # 注意：旧库有两种形态——带 discount_percent 的（v1.2 及更早）和
            # 连 discount_percent 都没有的（更早的原型库）。缺列时不能直接 UPDATE，
            # 否则整库启动就抛 "no such column: discount_percent"。
            if "refund_cents" not in columns:
                conn.execute("ALTER TABLE items ADD COLUMN refund_cents INTEGER NOT NULL DEFAULT 0")
                if "discount_percent" in columns:
                    conn.execute(
                        "UPDATE items SET refund_cents = "
                        "CAST(ROUND(price_cents * discount_percent / 100) AS INTEGER)"
                    )
            if "default_quantity" not in columns:
                conn.execute("ALTER TABLE items ADD COLUMN default_quantity INTEGER NOT NULL DEFAULT 1")
            line_columns = {row["name"] for row in conn.execute("PRAGMA table_info(record_items)")}
            if "refund_cents" not in line_columns:
                conn.execute("ALTER TABLE record_items ADD COLUMN refund_cents INTEGER NOT NULL DEFAULT 0")
                if "discount_percent" in line_columns:
                    conn.execute(
                        "UPDATE record_items SET refund_cents = CAST("
                        "ROUND(unit_price_cents * discount_percent / 100) AS INTEGER)"
                    )
            # SQLite 无法直接删列：旧库里的 discount_percent 仍是 NOT NULL，
            # 新结构的 INSERT 不再写它会导致 NOT NULL 约束失败、台账保存不了。
            # 这里把表重建为新结构（数据原样搬迁）。
            line_columns = {row["name"] for row in conn.execute("PRAGMA table_info(record_items)")}
            if "discount_percent" in line_columns:
                conn.execute(
                    "CREATE TABLE record_items_new ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "record_id INTEGER NOT NULL REFERENCES records(id) ON DELETE CASCADE, "
                    "item_code TEXT NOT NULL, item_name TEXT NOT NULL, "
                    "quantity INTEGER NOT NULL, unit_price_cents INTEGER NOT NULL, "
                    "refund_cents INTEGER NOT NULL DEFAULT 0, "
                    "final_amount_cents INTEGER NOT NULL)"
                )
                conn.execute(
                    "INSERT INTO record_items_new(id, record_id, item_code, item_name, quantity, "
                    "unit_price_cents, refund_cents, final_amount_cents) "
                    "SELECT id, record_id, item_code, item_name, quantity, "
                    "unit_price_cents, refund_cents, final_amount_cents FROM record_items"
                )
                conn.execute("DROP TABLE record_items")
                conn.execute("ALTER TABLE record_items_new RENAME TO record_items")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_record_items_record ON record_items(record_id)")
            item_columns = {row["name"] for row in conn.execute("PRAGMA table_info(items)")}
            if "discount_percent" in item_columns:
                conn.execute(
                    "CREATE TABLE items_new ("
                    "code TEXT PRIMARY KEY, name TEXT NOT NULL, "
                    "price_cents INTEGER NOT NULL DEFAULT 0, "
                    "refund_cents INTEGER NOT NULL DEFAULT 0, "
                    "default_quantity INTEGER NOT NULL DEFAULT 1, "
                    "sort_order INTEGER NOT NULL, "
                    "is_fixed INTEGER NOT NULL DEFAULT 1, enabled INTEGER NOT NULL DEFAULT 1)"
                )
                conn.execute(
                    "INSERT INTO items_new(code, name, price_cents, refund_cents, default_quantity, "
                    "sort_order, is_fixed, enabled) "
                    "SELECT code, name, price_cents, refund_cents, default_quantity, "
                    "sort_order, is_fixed, enabled FROM items"
                )
                conn.execute("DROP TABLE items")
                conn.execute("ALTER TABLE items_new RENAME TO items")
            # 明细行级录入人：支持"他人记录只能追加、不能改已有行"
            line_columns = {row["name"] for row in conn.execute("PRAGMA table_info(record_items)")}
            if "created_by" not in line_columns:
                conn.execute("ALTER TABLE record_items ADD COLUMN created_by TEXT NOT NULL DEFAULT ''")
                conn.execute(
                    "UPDATE record_items SET created_by = COALESCE("
                    "(SELECT created_by FROM records WHERE records.id = record_items.record_id), '')"
                )
            channel_columns = {row["name"] for row in conn.execute("PRAGMA table_info(channels)")}
            if "is_fixed" not in channel_columns:
                conn.execute("ALTER TABLE channels ADD COLUMN is_fixed INTEGER NOT NULL DEFAULT 1")
            if "enabled" not in channel_columns:
                conn.execute("ALTER TABLE channels ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
            record_columns = {row["name"] for row in conn.execute("PRAGMA table_info(records)")}
            if "created_by" not in record_columns:
                conn.execute("ALTER TABLE records ADD COLUMN created_by TEXT NOT NULL DEFAULT ''")
            if "updated_by" not in record_columns:
                conn.execute("ALTER TABLE records ADD COLUMN updated_by TEXT NOT NULL DEFAULT ''")
            # 来源追溯：记录属于哪一次导入批次；金额可疑时单独标记，不阻断入账
            if "import_batch_id" not in record_columns:
                conn.execute("ALTER TABLE records ADD COLUMN import_batch_id INTEGER DEFAULT NULL")
            if "check_status" not in record_columns:
                conn.execute("ALTER TABLE records ADD COLUMN check_status TEXT NOT NULL DEFAULT 'ok'")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_records_check ON records(check_status)")
            # 实收金额：病人实际交的钱。老库补列后留空，导出口径退回"按明细分价合计"，
            # 不猜测历史值（旧账本来就只记了返款）。
            if "charge_cents" not in record_columns:
                conn.execute("ALTER TABLE records ADD COLUMN charge_cents INTEGER DEFAULT NULL")
            item_columns = {row[1] for row in conn.execute("PRAGMA table_info(record_items)")}
            if "charge_cents" not in item_columns:
                # 老数据的行实收就是「单价 × 数量」，留 NULL 即可，不用回填。
                conn.execute("ALTER TABLE record_items ADD COLUMN charge_cents INTEGER DEFAULT NULL")
            if "from_package" not in item_columns:
                conn.execute(
                    "ALTER TABLE record_items ADD COLUMN from_package INTEGER NOT NULL DEFAULT 0")
                # 历史数据的明细全算"套餐内"：否则老账的实收会被算成
                # 「套餐价 + 明细合计」，凭空多出一笔。只在加列这一次执行。
                conn.execute(
                    "UPDATE record_items SET from_package = 1 WHERE record_id IN "
                    "(SELECT id FROM records WHERE charge_cents IS NOT NULL)")
            if "package_name" not in record_columns:
                conn.execute(
                    "ALTER TABLE records ADD COLUMN package_name TEXT NOT NULL DEFAULT ''")
            package_columns = {row["name"] for row in conn.execute("PRAGMA table_info(packages)")}
            if "charge_cents" not in package_columns:
                conn.execute("ALTER TABLE packages ADD COLUMN charge_cents INTEGER DEFAULT NULL")
            # 套餐明细的「折后」：v1.12 起由人填，老库补列后留 NULL（套用时留空待填）。
            pkg_line_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(package_items)")}
            if "final_amount_cents" not in pkg_line_columns:
                conn.execute(
                    "ALTER TABLE package_items ADD COLUMN final_amount_cents INTEGER DEFAULT NULL")
                # 旧套餐的折后是按「每份返款 × 数量」算的，搬到新列，套用效果不变。
                conn.execute(
                    "UPDATE package_items SET final_amount_cents = refund_cents * quantity "
                    "WHERE final_amount_cents IS NULL AND refund_cents IS NOT NULL")
            # 问题台账关联到具体记录：关完这条记录上的所有问题，记录才能转回 ok。
            # 老库没有这列，补列后留空——历史问题无法可靠反推记录，不做猜测性回填，
            # 由「待查核对」按记录维度人工确认（见 get_pending_records）。
            issue_columns = {row["name"] for row in conn.execute("PRAGMA table_info(import_issues)")}
            if "record_id" not in issue_columns:
                conn.execute("ALTER TABLE import_issues ADD COLUMN record_id INTEGER DEFAULT NULL")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_issues_record ON import_issues(record_id)")
            for index, channel in enumerate(CHANNELS):
                conn.execute(
                    "INSERT OR IGNORE INTO channels(code, name, sort_order, is_fixed, enabled) "
                    "VALUES (?, ?, ?, 1, 1)",
                    (f"fixed{index + 1:02d}", channel, index),
                )
            for index, item in enumerate(ITEM_SPECS):
                conn.execute(
                    "INSERT OR IGNORE INTO items(code, name, price_cents, refund_cents, default_quantity, "
                    "sort_order, is_fixed, enabled) VALUES (?, ?, ?, ?, 1, ?, 1, 1)",
                    (item.code, item.name, item.default_price_cents, item.default_refund_cents, index),
                )
        # 结构迁移完再洗历史类型名的空白：只去空白不改名，幂等，没脏值就不写库
        self._clean_channel_whitespace()

    # ---------- 用户账户 ----------

    def user_count(self):
        with self.session() as conn:
            return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    def get_users(self):
        with self.session() as conn:
            rows = conn.execute("SELECT id, name, is_admin, created_at FROM users ORDER BY id").fetchall()
        return [dict(row) for row in rows]

    def create_user(self, name, password, is_admin=False, first_user_admin=True):
        name = validate_username(name)
        password = validate_password(password)
        with self.session() as conn:
            first = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
            admin = 1 if (is_admin or (first and first_user_admin)) else 0
            try:
                cur = conn.execute(
                    "INSERT INTO users(name, password, is_admin, created_at) VALUES (?, ?, ?, ?)",
                    (name, password, admin, datetime.now().isoformat(timespec="seconds")),
                )
            except sqlite3.IntegrityError:
                # from None：这是给用户看的业务提示，不必暴露底层数据库异常链
                raise ValueError(f"账户“{name}”已存在。") from None
            return cur.lastrowid

    def verify_user(self, name, password):
        name = (name or "").strip()
        password = (password or "").strip()
        with self.session() as conn:
            row = conn.execute(
                "SELECT id, name, is_admin FROM users WHERE name=? AND password=?", (name, password)
            ).fetchone()
        return dict(row) if row else None

    def set_user_password(self, user_id, new_password):
        new_password = validate_password(new_password)
        with self.session() as conn:
            if not conn.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
                raise ValueError("该账户不存在。")
            conn.execute("UPDATE users SET password=? WHERE id=?", (new_password, user_id))

    def set_user_admin(self, user_id, is_admin):
        with self.session() as conn:
            if not conn.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
                raise ValueError("该账户不存在。")
            if not is_admin:
                admins = conn.execute("SELECT COUNT(*) FROM users WHERE is_admin=1").fetchone()[0]
                current = conn.execute("SELECT is_admin FROM users WHERE id=?", (user_id,)).fetchone()[0]
                if current and admins <= 1:
                    raise ValueError("至少需要保留一个管理员账户。")
            conn.execute("UPDATE users SET is_admin=? WHERE id=?", (1 if is_admin else 0, user_id))

    def delete_user(self, user_id):
        with self.session() as conn:
            row = conn.execute("SELECT is_admin FROM users WHERE id=?", (user_id,)).fetchone()
            if row is None:
                raise ValueError("该账户不存在。")
            if row["is_admin"]:
                admins = conn.execute("SELECT COUNT(*) FROM users WHERE is_admin=1").fetchone()[0]
                if admins <= 1:
                    raise ValueError("至少需要保留一个管理员账户。")
            conn.execute("DELETE FROM users WHERE id=?", (user_id,))

    @staticmethod
    def _item_dict(row):
        return {
            "code": row["code"],
            "name": row["name"],
            "price_cents": row["price_cents"],
            "refund_cents": row["refund_cents"] if "refund_cents" in row.keys() else 0,
            "default_quantity": row["default_quantity"] if "default_quantity" in row.keys() else 1,
            "is_fixed": bool(row["is_fixed"]),
            "enabled": bool(row["enabled"]),
        }

    def get_items(self):
        with self.session() as conn:
            rows = conn.execute("SELECT * FROM items ORDER BY sort_order, code").fetchall()
        return [self._item_dict(row) for row in rows]

    def add_item(self, name, price_cents, refund_cents, default_quantity=1):
        name = name.strip()
        if not name:
            raise ValueError("项目名称不能为空。")
        if len(name) > 40:
            raise ValueError("项目名称不能超过 40 个字。")
        price_cents = int(price_cents)
        refund_cents = int(refund_cents)
        default_quantity = int(default_quantity)
        if price_cents < 0 or refund_cents < 0:
            raise ValueError("价格和返款金额不能为负数。")
        if default_quantity < 1 or default_quantity > 999:
            raise ValueError("默认数量必须是 1 到 999 之间的整数。")
        with self.session() as conn:
            if conn.execute("SELECT 1 FROM items WHERE name=?", (name,)).fetchone():
                raise ValueError(f"项目“{name}”已存在。")
            row = conn.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 FROM items").fetchone()
            next_order = row[0]
            serial = conn.execute("SELECT COUNT(*) FROM items WHERE is_fixed=0").fetchone()[0] + 1
            code = f"custom{serial:03d}"
            while conn.execute("SELECT 1 FROM items WHERE code=?", (code,)).fetchone():
                serial += 1
                code = f"custom{serial:03d}"
            conn.execute(
                "INSERT INTO items(code, name, price_cents, refund_cents, default_quantity, sort_order, "
                "is_fixed, enabled) VALUES (?, ?, ?, ?, ?, ?, 0, 1)",
                (code, name, price_cents, refund_cents, default_quantity, next_order),
            )
        return code

    def set_item_enabled(self, code, enabled):
        """启用 / 停用体检项目。

        模板固定项目也允许停用：停用只是不再出现在登记下拉里，导出仍按固定列
        输出（列结构不变）、历史记录也不受影响。固定项目禁的是"删除"，不是"停用"——
        之前两样都禁，导致界面上"停用"点了没反应、"删除"又提示"请改用停用"，
        成了走不通的死路。
        """
        with self.session() as conn:
            row = conn.execute("SELECT is_fixed FROM items WHERE code=?", (code,)).fetchone()
            if row is None:
                raise ValueError("项目不存在。")
            conn.execute("UPDATE items SET enabled=? WHERE code=?", (1 if enabled else 0, code))

    def rename_item(self, code, name):
        name = name.strip()
        if not name:
            raise ValueError("项目名称不能为空。")
        with self.session() as conn:
            row = conn.execute("SELECT is_fixed FROM items WHERE code=?", (code,)).fetchone()
            if row is None:
                raise ValueError("项目不存在。")
            if row["is_fixed"]:
                raise ValueError("模板固定项目名称不能修改。")
            if conn.execute("SELECT 1 FROM items WHERE name=? AND code<>?", (name, code)).fetchone():
                raise ValueError(f"项目“{name}”已存在。")
            conn.execute("UPDATE items SET name=? WHERE code=?", (name, code))

    def update_item(self, code, name=None, price_cents=None, refund_cents=None, default_quantity=None):
        """编辑项目：名称仅自定义项目可改（模板固定项目名称受保护），价格字段一律可改。"""
        fields, params = [], []
        if name is not None:
            name = name.strip()
            if not name:
                raise ValueError("项目名称不能为空。")
            if len(name) > 40:
                raise ValueError("项目名称不能超过 40 个字。")
        if price_cents is not None or refund_cents is not None or default_quantity is not None:
            if price_cents is not None and int(price_cents) < 0:
                raise ValueError("默认单价不能为负数。")
            if refund_cents is not None and int(refund_cents) < 0:
                raise ValueError("每份返款不能为负数。")
            if default_quantity is not None and not 1 <= int(default_quantity) <= 999:
                raise ValueError("默认数量必须是 1 到 999 之间的整数。")
        with self.session() as conn:
            row = conn.execute("SELECT is_fixed FROM items WHERE code=?", (code,)).fetchone()
            if row is None:
                raise ValueError("项目不存在。")
            if name is not None:
                if row["is_fixed"]:
                    raise ValueError("模板固定项目的名称不能修改，只能调整价格。")
                if conn.execute("SELECT 1 FROM items WHERE name=? AND code<>?", (name, code)).fetchone():
                    raise ValueError(f'项目“{name}”已存在。')
                fields.append("name=?")
                params.append(name)
            if price_cents is not None:
                fields.append("price_cents=?")
                params.append(int(price_cents))
            if refund_cents is not None:
                fields.append("refund_cents=?")
                params.append(int(refund_cents))
            if default_quantity is not None:
                fields.append("default_quantity=?")
                params.append(int(default_quantity))
            if not fields:
                return
            params.append(code)
            conn.execute(f"UPDATE items SET {', '.join(fields)} WHERE code=?", params)

    def item_usage(self, code):
        """项目被历史台账引用的情况，用于判断能否物理删除。"""
        with self.session() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS lines, COUNT(DISTINCT record_id) AS records "
                "FROM record_items WHERE item_code=?", (code,),
            ).fetchone()
        return {"lines": row["lines"], "records": row["records"]}

    def delete_item(self, code):
        """物理删除自定义项目；已被历史台账引用或模板固定项目不允许删除。"""
        with self.session() as conn:
            row = conn.execute("SELECT is_fixed, name FROM items WHERE code=?", (code,)).fetchone()
            if row is None:
                raise ValueError("项目不存在。")
            if row["is_fixed"]:
                raise ValueError("模板固定项目不能删除，如不再使用请改用“停用”。")
            used = conn.execute(
                "SELECT COUNT(DISTINCT record_id) FROM record_items WHERE item_code=?", (code,),
            ).fetchone()[0]
            if used:
                raise ValueError(
                    f'该项目已被 {used} 条历史台账引用，不能删除（删除会导致历史数据异常）。'
                    f'如不再使用，请改用“停用”。'
                )
            pkg_used = conn.execute(
                "SELECT COUNT(DISTINCT package_id) FROM package_items WHERE item_code=?", (code,),
            ).fetchone()[0]
            if pkg_used:
                raise ValueError(
                    f'该项目被 {pkg_used} 个套餐模板引用，不能删除（删除后套餐套用会缺项，'
                    f'打包价却照收）。请先在套餐模板里移除它，或改用“停用”。'
                )
            conn.execute("DELETE FROM items WHERE code=?", (code,))

    # ---------- 套餐模板 ----------
    # 套餐只描述"做哪些项目、各几份、什么价"，登记时展开成明细行；
    # 历史台账不引用套餐，所以改套餐、停用、删除都不会动到旧账。

    def get_packages(self, include_disabled=True):
        """套餐列表（含明细）。套餐数量很少，一次取全，界面按需过滤。"""
        with self.session() as conn:
            sql = "SELECT * FROM packages"
            if not include_disabled:
                sql += " WHERE enabled=1"
            sql += " ORDER BY sort_order, id"
            rows = conn.execute(sql).fetchall()
            lines = conn.execute(
                "SELECT pi.*, i.name AS current_name FROM package_items pi "
                "LEFT JOIN items i ON i.code = pi.item_code "
                "ORDER BY pi.package_id, pi.sort_order, pi.id").fetchall()
        grouped = {}
        for line in lines:
            grouped.setdefault(line["package_id"], []).append({
                "id": line["id"],
                "code": line["item_code"],
                # 项目改名后套餐跟着显示新名，快照名只作兜底
                "name": line["current_name"] or line["item_name"] or line["item_code"],
                "quantity": line["quantity"],
                "unit_price_cents": line["unit_price_cents"],
                "final_amount_cents": line["final_amount_cents"],
            })
        return [{
            "id": row["id"],
            "name": row["name"],
            "note": row["note"],
            "charge_cents": row["charge_cents"],
            "enabled": bool(row["enabled"]),
            "created_by": row["created_by"],
            "items": grouped.get(row["id"], []),
        } for row in rows]

    def get_package(self, package_id):
        for package in self.get_packages():
            if package["id"] == package_id:
                return package
        raise ValueError("套餐不存在，可能已被删除。")

    def save_package(self, name, items, note="", operator="", package_id=None, charge_cents=None):
        """新建或整包更新。items: [{code, quantity, unit_price_cents, final_amount_cents}]

        单价传 None 表示跟随当前价格表；折后（给科室的诊断费）传 None 表示套用时留空待填。
        允许同一个项目出现多行（不同部位不同价）。
        charge_cents 是这个套餐的打包实收金额（例如健康证 80 元），None 表示不设打包价，
        套用到台账后按明细单价合计。它与明细单价合计不相等是允许的——手工台账里
        收费总额和分项价格本来就常常对不上。
        """
        name = (name or "").strip()
        if not name:
            raise ValueError("套餐名称不能为空。")
        if len(name) > 40:
            raise ValueError("套餐名称不能超过 40 个字。")
        if charge_cents is not None and int(charge_cents) < 0:
            raise ValueError("实收金额不能为负数。")
        charge = None if charge_cents is None else int(charge_cents)
        if not items:
            raise ValueError("套餐至少要包含一个项目。")
        now = datetime.now().isoformat(timespec="seconds")
        with self.session() as conn:
            duplicate = conn.execute(
                "SELECT id FROM packages WHERE name=? AND id<>?",
                (name, package_id if package_id is not None else -1)).fetchone()
            if duplicate:
                raise ValueError(f"套餐“{name}”已存在。")
            cleaned = []
            for index, line in enumerate(items, start=1):
                code = line.get("code")
                item = conn.execute("SELECT name FROM items WHERE code=?", (code,)).fetchone()
                if item is None:
                    raise ValueError(f"套餐里有未知项目：{code}")
                quantity = int(line.get("quantity") or 1)
                if not 1 <= quantity <= 999:
                    raise ValueError(f"「{item['name']}」的数量必须是 1 到 999 之间的整数。")
                price = line.get("unit_price_cents")
                final = line.get("final_amount_cents")
                if price is not None and int(price) < 0:
                    raise ValueError(f"「{item['name']}」的单价不能为负数。")
                if final is not None and int(final) < 0:
                    raise ValueError(f"「{item['name']}」的折后金额不能为负数。")
                cleaned.append((
                    code, item["name"], quantity,
                    None if price is None else int(price),
                    None if final is None else int(final),
                    index,
                ))
            if package_id is not None:
                if not conn.execute("SELECT 1 FROM packages WHERE id=?", (package_id,)).fetchone():
                    raise ValueError("套餐不存在，可能已被删除。")
                conn.execute(
                    "UPDATE packages SET name=?, note=?, charge_cents=?, updated_at=? WHERE id=?",
                    (name, note or "", charge, now, package_id))
                conn.execute("DELETE FROM package_items WHERE package_id=?", (package_id,))
            else:
                cur = conn.execute(
                    "INSERT INTO packages(name, note, charge_cents, enabled, sort_order, created_at, "
                    "created_by, updated_at) "
                    "VALUES (?, ?, ?, 1, 0, ?, ?, ?)", (name, note or "", charge, now, operator, now))
                package_id = cur.lastrowid
                conn.execute("UPDATE packages SET sort_order=? WHERE id=?", (package_id, package_id))
            conn.executemany(
                "INSERT INTO package_items(package_id, item_code, item_name, quantity, "
                "unit_price_cents, refund_cents, final_amount_cents, sort_order) "
                "VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
                [(package_id, code, item_name, quantity, price, final, order)
                 for code, item_name, quantity, price, final, order in cleaned])
        return package_id

    def set_package_enabled(self, package_id, enabled):
        with self.session() as conn:
            if not conn.execute("SELECT 1 FROM packages WHERE id=?", (package_id,)).fetchone():
                raise ValueError("套餐不存在，可能已被删除。")
            conn.execute(
                "UPDATE packages SET enabled=?, updated_at=? WHERE id=?",
                (1 if enabled else 0, datetime.now().isoformat(timespec="seconds"), package_id))

    def delete_package(self, package_id):
        """物理删除套餐。历史台账不引用套餐，删除不会影响任何已记录的账。"""
        with self.session() as conn:
            if not conn.execute("SELECT 1 FROM packages WHERE id=?", (package_id,)).fetchone():
                raise ValueError("套餐不存在，可能已被删除。")
            conn.execute("DELETE FROM package_items WHERE package_id=?", (package_id,))
            conn.execute("DELETE FROM packages WHERE id=?", (package_id,))

    def get_channels(self):
        with self.session() as conn:
            rows = conn.execute(
                "SELECT code, name, is_fixed, enabled FROM channels ORDER BY sort_order, code"
            ).fetchall()
        return [
            {
                "code": row["code"], "name": row["name"],
                "is_fixed": bool(row["is_fixed"]), "enabled": bool(row["enabled"]),
            }
            for row in rows
        ]

    def add_channel(self, name):
        name = name.strip()
        if not name:
            raise ValueError("台账类型名称不能为空。")
        if len(name) > 20:
            raise ValueError("台账类型名称不能超过 20 个字。")
        if any(ch in name for ch in "[]:*?/\\"):
            raise ValueError("台账类型名称不能包含 [ ] : * ? / \\ 等字符。")
        with self.session() as conn:
            if conn.execute("SELECT 1 FROM channels WHERE name=?", (name,)).fetchone():
                raise ValueError(f"台账类型“{name}”已存在。")
            row = conn.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 FROM channels").fetchone()
            next_order = row[0]
            serial = conn.execute("SELECT COUNT(*) FROM channels WHERE is_fixed=0").fetchone()[0] + 1
            code = f"channel{serial:03d}"
            while conn.execute("SELECT 1 FROM channels WHERE code=?", (code,)).fetchone():
                serial += 1
                code = f"channel{serial:03d}"
            conn.execute(
                "INSERT INTO channels(code, name, sort_order, is_fixed, enabled) VALUES (?, ?, ?, 0, 1)",
                (code, name, next_order),
            )
        return code

    def set_channel_enabled(self, code, enabled):
        with self.session() as conn:
            if not conn.execute("SELECT 1 FROM channels WHERE code=?", (code,)).fetchone():
                raise ValueError("台账类型不存在。")
            conn.execute("UPDATE channels SET enabled=? WHERE code=?", (1 if enabled else 0, code))

    def update_prices(self, items):
        with self.session() as conn:
            for item in items:
                price = int(item["price_cents"])
                refund = int(item["refund_cents"])
                quantity = int(item.get("default_quantity", 1))
                if price < 0 or refund < 0:
                    raise ValueError("价格和返款金额不能为负数。")
                if quantity < 1 or quantity > 999:
                    raise ValueError("默认数量必须是 1 到 999 之间的整数。")
                conn.execute(
                    "UPDATE items SET price_cents=?, refund_cents=?, default_quantity=? WHERE code=?",
                    (price, refund, quantity, item["code"]),
                )

    def reset_prices(self):
        self.update_prices(
            [
                {
                    "code": item.code,
                    "price_cents": item.default_price_cents,
                    "refund_cents": item.default_refund_cents,
                    "default_quantity": 1,
                }
                for item in ITEM_SPECS
            ]
        )

    @staticmethod
    def _validate_record(record_date, channel, name, items):
        date.fromisoformat(record_date)
        if not channel:
            raise ValueError("请选择有效的台账类型。")
        if not name.strip():
            raise ValueError("姓名不能为空。")
        if not items:
            raise ValueError("请至少添加一个体检项目。")

    @staticmethod
    def _check_line_charge(line, item_name="", original=None):
        """行实收不能为负数；但**库里本来就是负数的行允许原样保留**。

        为什么留这个口子：导入器会把红冲/退款的负数账导进来（标记待查），
        这类账在库里就是负的。如果一律拦死，前台连改个姓名都存不上，
        报错还指向"金额为负"——只能去改库，反而更危险。

        所以规则是：**只拦新产生的负数**。`original` 传库里这一行的原值，
        值与原值相同就放过；新增行（original=None）一律拦。

        Args:
            line: 明细行（读 charge_cents，None 表示按单价×数量，合法）
            item_name: 报错时显示的项目名
            original: 库里同一行的原值；新增行传 None
        Raises:
            ValueError: 产生了新的负数
        """
        value = line.get("charge_cents")
        if value is None or int(value) >= 0:
            return
        if original is not None:
            old_value = original.get("charge_cents")
            if old_value is not None and int(value) == int(old_value):
                return          # 原样保留已有的冲销金额
        label = f"「{item_name}」" if item_name else "明细行"
        raise ValueError(f"{label}的实收金额不能是负数。")

    @staticmethod
    def _check_line(code, quantity, price, final, index, item_name="", original=None):
        """写库前的金额闸门，规则来自 money_guard.validate_line（与导入共用一套）。

        交互录入有人在场，不成立的金额一律当场拒绝、给出可执行的原因，而不是静默
        存成"待查"——前台看见"不能保存：折后金额为负"才知道要改哪个数。
        批量导入走 importer 自己的路径，那边是"入库 + pending"。

        v1.12 起第 4 个参数是**折后金额**（人工填的诊断费/返款），不再是每份返款。

        `original` 传库里这一行的原值：导入的冲销账折后本来就是负的，原样保存时
        不该被"折后为负"再拦一次（否则改个姓名都存不上）。
        """
        # 库里原值就是负数的（历史冲销账）原样保存要放过；新产生的负数照拦。
        # 逐项按原值判断（以前只按“折后金额为负”文案过滤，漏了同属 NEG_AMOUNT
        # 的“收费单价为负”，负单价冲销账打开后改任何字段都存不上）。
        if original is not None:
            unchanged_price = (price < 0
                               and price == int(original.get("unit_price_cents") or 0))
            unchanged_final = (final < 0
                               and final == int(original.get("final_amount_cents") or 0))
            price_for_check = 0 if unchanged_price else price
            final_for_check = 0 if unchanged_final else final
        else:
            price_for_check, final_for_check = price, final
        issues, blocked = validate_line(quantity, price_for_check, final_for_check,
                                        row_no=index, label=item_name or code)
        if blocked:
            raise ValueError(issues[0].message)
        review = suspect_issues(issues)
        if review:
            raise ValueError("金额异常，未保存：" + "；".join(i.message for i in review))

    def _assert_no_loss(self, conn, record_id, charge_cents=None):
        """返款合计不能大于实收，否则这一单在赔钱。

        在**写库之后、同一个事务里**按库里的实际明细重算：增量更新的最终状态
        只有数据库知道（哪些行被删、哪些被改），靠参数推容易推错。
        超了就抛 LossError，`with conn` 会把整个事务回滚，不会留下半条账。

        Args:
            conn: 当前事务连接
            record_id: 记录 id
            charge_cents: 记录级打包价；None 时从库里读
        Raises:
            LossError: 折后合计大于整单实收
        """
        rows = [dict(r) for r in conn.execute(
            "SELECT quantity, unit_price_cents, final_amount_cents, from_package, charge_cents "
            "FROM record_items WHERE record_id=?", (record_id,))]
        if not rows:
            return
        if charge_cents is None:
            row = conn.execute("SELECT charge_cents FROM records WHERE id=?",
                               (record_id,)).fetchone()
            charge_cents = row[0] if row else None
        gap = record_loss_cents(charge_cents, rows)
        if gap > 0:
            total_final = sum(line_final_cents(x) for x in rows)
            charge = charge_from_lines(charge_cents, rows)
            raise LossError(
                f"返款合计 {total_final / 100:,.2f} 元 大于 实收 {charge / 100:,.2f} 元，"
                f"这一单会亏 {gap / 100:,.2f} 元。")

    @staticmethod
    def _insert_items(conn, record_id, items, created_by="", charge_cents=None):
        total = 0
        signatures = set()
        for index, line in enumerate(items, start=1):
            code = line["code"]
            item_row = conn.execute("SELECT name FROM items WHERE code=?", (code,)).fetchone()
            if item_row is None:
                raise ValueError(f"未知项目：{code}")
            item_name = item_row["name"]
            quantity = int(line["quantity"])
            price = int(line.get("unit_price_cents", 0))
            refund = int(line.get("refund_cents") or 0)
            final = line_final_cents(line)
            Database._check_line_charge(line, item_name)
            # 同一项目允许出现多行（彩超按部位、化验按组套，单价各不相同），
            # 只拦"代码+数量+单价+折后+实收"完全一样的重复行，那才是误点两次。
            # 实收必须进签名：单价相同但一个人医保价、一个人自费价，是两笔真实的钱。
            signature = (code, quantity, price, final, line_charge_key(line))
            if signature in signatures:
                raise ValueError(f"「{item_name}」已按相同数量和价格添加过，请直接修改数量。")
            signatures.add(signature)
            Database._check_line(code, quantity, price, final, index, item_name)
            total += final
            conn.execute(
                "INSERT INTO record_items(record_id, item_code, item_name, quantity, unit_price_cents, "
                "refund_cents, final_amount_cents, created_by, from_package, charge_cents) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (record_id, code, item_name, quantity, price, refund, final,
                 line.get("created_by") or created_by,
                 Database._line_from_package(line, charge_cents),
                 None if line.get("charge_cents") is None else int(line["charge_cents"])),
            )
        return total

    @staticmethod
    def _line_from_package(line, charge_cents):
        """这一行算不算在打包价里。

        调用方显式给了 `from_package` 就照它；没给而这一单带打包价时，按
        "这批明细就是打包价覆盖的那些"处理（导入、脚本、旧调用都走这条）。
        不这么兜底，打包价记录里未标来源的明细会在以后追加项目时把钱加丢：
        实收一直停在打包价，新加的项目一分不收。
        """
        if "from_package" in line:
            return 1 if line.get("from_package") else 0
        return 1 if charge_cents is not None else 0

    @staticmethod
    def _ensure_channel_exists(conn, channel):
        # 类型字典里若残留首尾空白（历史手工改库、老版本加的类型），精确匹配会让
        # "录这种类型"报「请选择有效的台账类型」——用户明明选了。
        # 用 Python 侧归一化比较：SQLite 的 TRIM() 只认半角空格，
        # 全角空格（U+3000）、Tab 剥不掉，那种脏名在这里仍会误报。
        names = {normalize_channel(row["name"])
                 for row in conn.execute("SELECT name FROM channels")}
        if channel not in names:
            raise ValueError("请选择有效的台账类型。")

    def create_record(self, record_date, channel, unit, name, items, operator="",
                      charge_cents=None, package_name="", allow_loss=False):
        channel = normalize_channel(channel)
        self._validate_record(record_date, channel, name, items)
        now = datetime.now().isoformat(timespec="seconds")
        charge = None if charge_cents is None else int(charge_cents)
        if charge is not None and charge < 0:
            # 显式拦住，不靠"亏钱守卫"顺带挡：allow_loss=True 时那个守卫会放行，
            # 负数就会入库（实测能存成 -50 元）。
            raise ValueError("实收金额不能是负数。")
        with self.session() as conn:
            self._ensure_channel_exists(conn, channel)
            cur = conn.execute(
                "INSERT INTO records(record_date, channel, unit, name, total_cents, charge_cents, "
                "package_name, created_at, updated_at, "
                "created_by, updated_by) VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?)",
                (record_date, channel, unit.strip(), name.strip(), charge,
                 (package_name or "").strip(), now, now, operator, operator),
            )
            record_id = cur.lastrowid
            total = self._insert_items(conn, record_id, items, created_by=operator,
                                       charge_cents=charge)
            conn.execute("UPDATE records SET total_cents=? WHERE id=?", (total, record_id))
            if not allow_loss:
                # 返款不能大于实收：写库后按实际明细重算，超了抛 LossError 整个事务回滚
                self._assert_no_loss(conn, record_id, charge)
        return record_id

    def find_similar_records(self, record_date, unit, name, exclude_id=None):
        """同一天 + 同单位 + 同姓名的已有台账（用于录入时提示补录还是另开一条）。"""
        unit = (unit or "").strip()
        name = (name or "").strip()
        if not name:
            return []
        with self.session() as conn:
            rows = conn.execute(
                "SELECT id, record_date, channel, unit, name, total_cents, created_by, updated_by, updated_at "
                "FROM records WHERE record_date=? AND TRIM(name)=? AND TRIM(unit)=? ORDER BY id",
                (record_date, name, unit),
            ).fetchall()
            result = []
            for row in rows:
                if exclude_id and row["id"] == exclude_id:
                    continue
                lines = conn.execute(
                    "SELECT item_name, quantity, created_by FROM record_items "
                    "WHERE record_id=? ORDER BY id", (row["id"],),
                ).fetchall()
                summary = "、".join(
                    f'{line["item_name"]}×{line["quantity"]}' if line["quantity"] != 1 else line["item_name"]
                    for line in lines
                )
                data = dict(row)
                data["item_count"] = len(lines)
                data["item_summary"] = summary or "（无项目）"
                result.append(data)
        return result

    def append_record_items(self, record_id, new_items=(), updated_items=(), deleted_ids=(),
                            actor=None, allow_loss=False):
        """追加模式下保存：任何登录用户都可以往他人台账里**新增**项目行，
        但只能改动/删除**自己录入**的明细行；他人录入的行原样保留。

        new_items: [{code, quantity, unit_price_cents, refund_cents}]
        updated_items: [{id, code, quantity, unit_price_cents, refund_cents}]
        deleted_ids: 待删除的明细行 id（必须是本人录入的）
        actor: 当前用户 dict；None 表示不做权限校验（导入等场景）
        """
        actor_name = ((actor or {}).get("name") or "").strip() if actor is not None else None
        is_admin = bool((actor or {}).get("is_admin")) if actor is not None else False
        if not new_items and not updated_items and not deleted_ids:
            raise ValueError("没有需要保存的改动。")
        now = datetime.now().isoformat(timespec="seconds")
        with self.session() as conn:
            if not conn.execute("SELECT 1 FROM records WHERE id=?", (record_id,)).fetchone():
                raise ValueError("该记录不存在，可能已被删除。")
            existing = {
                row["id"]: dict(row) for row in conn.execute(
                    "SELECT id, item_code, item_name, quantity, unit_price_cents, "
                    "refund_cents, final_amount_cents, created_by, charge_cents "
                    "FROM record_items WHERE record_id=?",
                    (record_id,),
                )
            }
            # 1. 删除本人录入的行
            for line_id in deleted_ids:
                row = existing.get(line_id)
                if row is None:
                    continue
                if not is_admin and actor_name is not None and (row["created_by"] or "") != actor_name:
                    owner = row["created_by"] or "他人"
                    raise PermissionError(f"「{row['item_name']}」由 {owner} 录入，你只能删除自己追加的项目。")
                conn.execute("DELETE FROM record_items WHERE id=?", (line_id,))
                existing.pop(line_id, None)
            # 2. 修改本人录入的行
            for line in updated_items:
                row = existing.get(line["id"])
                if row is None:
                    continue
                if not is_admin and actor_name is not None and (row["created_by"] or "") != actor_name:
                    owner = row["created_by"] or "他人"
                    raise PermissionError(f"「{row['item_name']}」由 {owner} 录入，你只能修改自己追加的项目。")
                item_row = conn.execute(
                    "SELECT name FROM items WHERE code=?", (line["code"],)).fetchone()
                if item_row is None:
                    raise ValueError(f"未知项目：{line['code']}")
                quantity = int(line["quantity"])
                price = int(line.get("unit_price_cents", 0))
                refund = int(line.get("refund_cents") or 0)
                final = line_final_cents(line)
                Database._check_line(line["code"], quantity, price, final,
                                     line.get("id", 0), item_row["name"], row)
                Database._check_line_charge(line, item_row["name"], row)
                # 哨兵语义（不要用 COALESCE，它会把"明确清空"也当成"没传"）：
                #   键不存在        → 保持库里的值
                #   键存在且为 None → 明确清空（改回"按单价 × 数量"走这条）
                #   键存在且有值    → 改成该值
                charge_raw = line.get("charge_cents", _MISSING)
                if charge_raw is _MISSING:
                    charge_value = row.get("charge_cents")
                else:
                    charge_value = None if charge_raw is None else int(charge_raw)
                flag_raw = line.get("from_package", _MISSING)
                if flag_raw is _MISSING:
                    flag_value = 1 if row.get("from_package") else 0
                else:
                    flag_value = 1 if flag_raw else 0
                conn.execute(
                    "UPDATE record_items SET item_code=?, item_name=?, quantity=?, unit_price_cents=?, "
                    "refund_cents=?, final_amount_cents=?, charge_cents=?, "
                    "from_package=? WHERE id=?",
                    (line["code"], item_row["name"], quantity, price, refund, final,
                     charge_value, flag_value, line["id"]),
                )
                # 快照必须整行回写：后面「新行判重」拿这份 existing 比，
                # 只回写 item_code 会让"同一次保存里改了某行、又追加一行与改后
                # 完全相同的行"漏判（实测能造出两条一模一样的明细）。
                existing[line["id"]].update({
                    "item_code": line["code"],
                    "item_name": item_row["name"],
                    "quantity": quantity,
                    "unit_price_cents": price,
                    "final_amount_cents": final,
                    "charge_cents": charge_value,
                    "from_package": flag_value,
                })
            # 3. 追加新行：同一项目允许不同价多行，只拦"数量和价格都一模一样"的重复追加
            for line in new_items:
                signature = (line["code"], int(line["quantity"]),
                             int(line.get("unit_price_cents", 0)),
                             line_final_cents(line), line_charge_key(line))
                for row in existing.values():
                    key = (row["item_code"], row["quantity"], row["unit_price_cents"],
                           row["final_amount_cents"], line_charge_key(row))
                    if key == signature:
                        owner = (row["created_by"] or "原记账人").strip() or "原记账人"
                        raise ValueError(
                            f'「{row["item_name"]}」已由 {owner} 按相同的数量和价格录入，'
                            f"请直接联系 {owner} 或管理员修改数量，不要重复追加。"
                        )
            if new_items:
                self._insert_items(conn, record_id, new_items, created_by=actor_name or "")
            # 增删都做完再查：删到一行不剩就拦下，不要留下一条 0 元的"空账"。
            # 空账在查询页显示 0.00、自检报 EMPTY_RECORD，再走"导出→导入"会被
            # 导入器补一条「未分类」，折后从 0 变成实收金额，往返就不是无损的。
            remaining = conn.execute(
                "SELECT COUNT(*) FROM record_items WHERE record_id=?", (record_id,)).fetchone()[0]
            if remaining == 0:
                raise ValueError(
                    "这条台账至少要保留一个项目。整条再也不要了的话，"
                    "请到「记录查询」里删除整条记录。")
            total = conn.execute(
                "SELECT COALESCE(SUM(final_amount_cents), 0) FROM record_items WHERE record_id=?",
                (record_id,),
            ).fetchone()[0]
            conn.execute(
                "UPDATE records SET total_cents=?, updated_at=?, updated_by=? WHERE id=?",
                (total, now, actor_name or "", record_id),
            )
            if not allow_loss:
                # 补录同样要守"返款 ≤ 实收"：别人往这单加项目、加折后，一样可能亏
                self._assert_no_loss(conn, record_id)
        return total

    def foreign_appended_counts(self):
        """{记录 id: 他人追加的项目行数}，用于查询页提示"这条账被别人补过"。"""
        with self.session() as conn:
            rows = conn.execute(
                "SELECT ri.record_id AS rid, COUNT(*) AS n FROM record_items ri "
                "JOIN records r ON r.id = ri.record_id "
                "WHERE ri.created_by <> '' AND ri.created_by <> r.created_by "
                "GROUP BY ri.record_id"
            ).fetchall()
        return {row["rid"]: row["n"] for row in rows}

    @staticmethod
    def _assert_editable(conn, record_id, actor):
        """在写事务内校验操作人是否有权改动该记录。

        actor=None 表示不做权限校验（导入、迁移、单元测试等场景）。
        规则：管理员可改全部；普通账户只能改自己创建（created_by）的记录；
        created_by 为空的历史/导入数据不锁定，谁都可以改。
        """
        if actor is None:
            return
        row = conn.execute("SELECT created_by FROM records WHERE id=?", (record_id,)).fetchone()
        if row is None:
            raise ValueError("该记录不存在，可能已被删除。")
        if actor.get("is_admin"):
            return
        owner = (row["created_by"] or "").strip()
        if owner and owner != (actor.get("name") or "").strip():
            raise PermissionError(f"该台账由 {owner} 录入，只有本人或管理员可以修改。")

    def can_edit_record(self, record_id, actor):
        """返回 (是否可编辑, 不可编辑时的原因)。供界面提前判断，不替代写入时的校验。"""
        if actor is None:
            return True, ""
        with self.session() as conn:
            row = conn.execute("SELECT created_by FROM records WHERE id=?", (record_id,)).fetchone()
        return self._explain(row, actor)

    @staticmethod
    def _explain(row, actor):
        if row is None:
            return False, "该记录不存在，可能已被删除。"
        if actor.get("is_admin"):
            return True, ""
        owner = (row["created_by"] or "").strip()
        if not owner:
            return True, ""
        if owner != (actor.get("name") or "").strip():
            return False, f"该台账由 {owner} 录入，只有本人或管理员可以修改。"
        return True, ""

    def update_record(self, record_id, record_date, channel, unit, name, items,
                      operator="", actor=None, deleted_ids=None, charge_cents=_MISSING,
                      package_name=_MISSING, allow_loss=False):
        """修改一条台账。默认按明细行 id 增量写入。

        为什么不再「先 DELETE 全表再重插」：所有者重存一次会把别人刚追加的行
        一起删掉（v1.5 的追加权当场失效），而且行 id 全变、created_by 只能靠
        界面回传，任何一条路径漏传就把录入归属清空了。

        增量语义：
          · items 里带 id 且该 id 属于本记录 → 按 id UPDATE（保留 created_by）
          · items 里不带 id → 新增一行
          · deleted_ids 里点名的行 → 删除（他人录入的行需管理员）
          · 库里存在但既没被更新也没被点名删除的行 → 原样保留（那是别人追加的）

        兼容：deleted_ids is None 且 items 完全没有 id 时，按旧的「整条替换」处理，
        供导入脚本与早期调用方使用。
        """
        channel = normalize_channel(channel)
        self._validate_record(record_date, channel, name, items)
        now = datetime.now().isoformat(timespec="seconds")
        incremental = deleted_ids is not None or any(line.get("id") for line in items)
        with self.session() as conn:
            self._ensure_channel_exists(conn, channel)
            self._assert_editable(conn, record_id, actor)
            # 没传就沿用库里的值，绝不覆盖。
            # 以前的默认值是 None / ""，与"明确要求清空"长得一模一样：脚本只改姓名、
            # 漏传这两个参数，一单 80 元的套餐账就被改回按明细合计 154 元，且不报错。
            # 现在：不传 = 保持；传 None / "" = 用户明确清空（取消套餐走这条）。
            if charge_cents is not _MISSING and charge_cents is not None \
                    and int(charge_cents) < 0:
                raise ValueError("实收金额不能是负数。")
            if charge_cents is _MISSING or package_name is _MISSING:
                current = conn.execute(
                    "SELECT charge_cents, package_name FROM records WHERE id=?",
                    (record_id,)).fetchone()
                if current is None:
                    raise ValueError("该记录不存在，可能已被删除。")
                if charge_cents is _MISSING:
                    charge_cents = current["charge_cents"]
                if package_name is _MISSING:
                    package_name = current["package_name"] or ""
            if not incremental:
                conn.execute("DELETE FROM record_items WHERE record_id=?", (record_id,))
                total = self._insert_items(conn, record_id, items, created_by=operator,
                                           charge_cents=charge_cents)
            else:
                total = self._update_items_incremental(
                    conn, record_id, items, deleted_ids or [], operator, actor)
            conn.execute(
                "UPDATE records SET record_date=?, channel=?, unit=?, name=?, total_cents=?, "
                "charge_cents=?, package_name=?, updated_at=?, "
                "updated_by=? WHERE id=?",
                (record_date, channel, unit.strip(), name.strip(), total,
                 None if charge_cents is None else int(charge_cents),
                 (package_name or "").strip(), now, operator, record_id),
            )
            if not allow_loss:
                self._assert_no_loss(conn, record_id, charge_cents)
            self._refresh_check_status(conn, record_id)

    def _update_items_incremental(self, conn, record_id, items, deleted_ids, operator, actor):
        existing = {
            row["id"]: dict(row) for row in conn.execute(
                "SELECT id, item_code, item_name, quantity, unit_price_cents, refund_cents, "
                "final_amount_cents, created_by, from_package, charge_cents "
                "FROM record_items WHERE record_id=?", (record_id,))
        }
        # 查重口径：只拦本次保存新产生的同签名重复行，不拦库里本来就有的。
        # 导入器直接 INSERT、不查重，老数据可能同一单里有两行完全同签名；
        # 若拿提交的全量行直接比签名，这种账改任何字段都保存失败（被锁死）。
        # 对每个签名，提交数不得超过 max(库内原行数, 1)，超出才算新增重复。
        existing_counts = {}
        for old in existing.values():
            old_key = (old["item_code"], int(old["quantity"]),
                       int(old["unit_price_cents"]), int(old["final_amount_cents"]),
                       line_charge_key(old))
            existing_counts[old_key] = existing_counts.get(old_key, 0) + 1
        signatures = {}
        for index, line in enumerate(items, start=1):
            code = line["code"]
            item_row = conn.execute("SELECT name FROM items WHERE code=?", (code,)).fetchone()
            if item_row is None:
                raise ValueError(f"未知项目：{code}")
            quantity = int(line["quantity"])
            price = int(line.get("unit_price_cents", 0))
            refund = int(line.get("refund_cents") or 0)
            final = line_final_cents(line)
            signature = (code, quantity, price, final, line_charge_key(line))
            signatures[signature] = signatures.get(signature, 0) + 1
            if signatures[signature] > max(existing_counts.get(signature, 0), 1):
                raise ValueError(f"「{item_row['name']}」已按相同数量和价格添加过，请直接修改数量。")
            line_id = line.get("id")
            row = existing.get(line_id) if line_id else None
            # 两道校验都要在拿到 row 之后：冲销账（库里本来就是负数）原样保存要放过，
            # 新增行（row=None）一律拦。放前面就拿不到原值，只能一律拦死。
            Database._check_line(code, quantity, price, final, index, item_row["name"], row)
            Database._check_line_charge(line, item_row["name"], row)
            if row is None:
                if line_id:
                    # 这一行说自己来自某条明细，但那条明细不在本记录里——
                    # 典型来源：界面残留了已删除记录（或其它记录）的明细行。
                    # 以前这里会当成新行插进去，于是"重新登记的人带出了旧项目"。
                    # 宁可报错让用户重加，也不要把别的账悄悄搬进来。
                    raise ValueError(
                        f"「{item_row['name']}」这一行的来源对不上（可能来自已删除或其它台账），"
                        "已拒绝保存。请点「移除选中行」删掉它，再重新添加。")
                cur = conn.execute(
                    "INSERT INTO record_items(record_id, item_code, item_name, quantity, "
                    "unit_price_cents, refund_cents, final_amount_cents, created_by, from_package, "
                    "charge_cents) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (record_id, code, item_row["name"], quantity, price, refund, final,
                     line.get("created_by") or operator,
                     # 编辑已有台账时新加的行一律算"套餐外"（按单价另收）：
                     # 套餐行是套用套餐时带进来的，事后手工加的不该被打包价吞掉。
                     1 if line.get("from_package") else 0,
                     None if line.get("charge_cents") is None else int(line["charge_cents"])),
                )
                existing[cur.lastrowid] = {
                    "id": cur.lastrowid, "item_code": code, "item_name": item_row["name"],
                    "quantity": quantity, "unit_price_cents": price,
                    "refund_cents": refund, "final_amount_cents": final,
                    "created_by": line.get("created_by") or operator,
                    "from_package": 1 if line.get("from_package") else 0,
                    "charge_cents": None if line.get("charge_cents") is None
                    else int(line["charge_cents"]),
                }
                continue
            # 来源标记与行实收都用哨兵区分"没传"和"明确清空"：
            #   键不存在        → 保持库里的值
            #   键存在且为 None → 明确清空（行实收回到"单价 × 数量"）
            #   键存在且有值    → 改成该值
            # 以前 from_package 用 None 当哨兵、charge_cents 用 COALESCE，
            # 两者都没法表达"清零"，想把手填的实收改回按单价算做不到。
            charge_raw = line.get("charge_cents", _MISSING)
            if charge_raw is _MISSING:
                charge_value = row.get("charge_cents")
                charge_same = True
            else:
                charge_value = None if charge_raw is None else int(charge_raw)
                charge_same = charge_value == row.get("charge_cents")

            flag_raw = line.get("from_package", _MISSING)
            if flag_raw is _MISSING:
                flag_value = 1 if row.get("from_package") else 0
                flag_same = True
            else:
                flag_value = 1 if flag_raw else 0
                flag_same = bool(flag_value) == bool(row.get("from_package"))

            # 内容一字未改就不写库：普通用户打开他人台账时，界面会把别人的行原样
            # 一起提交，没必要产生无意义的 UPDATE。
            if (row["item_code"] == code and row["quantity"] == quantity
                    and row["unit_price_cents"] == price
                    and row["final_amount_cents"] == final
                    and charge_same and flag_same):
                continue
            # 行级归属按原值保留：记录所有者整理自己这单账时，可以调整他人追加的
            # 数量，但那行仍算他名下——改内容不等于抢归属（沿用 v1.5 的口径）。
            # 谁能进这条路径已由 _assert_editable 在记录级卡过（本人或管理员）。
            conn.execute(
                "UPDATE record_items SET item_code=?, item_name=?, quantity=?, unit_price_cents=?, "
                "refund_cents=?, final_amount_cents=?, from_package=?, charge_cents=? "
                "WHERE id=?",
                (code, item_row["name"], quantity, price, refund, final, flag_value,
                 charge_value, line_id),
            )
        for line_id in deleted_ids:
            if existing.get(line_id) is None:
                continue
            conn.execute("DELETE FROM record_items WHERE id=?", (line_id,))
        # 删到一行不剩就拦下：留下一条 0 元的"空账"在查询页显示 0.00，
        # 自检报 EMPTY_RECORD；再走"导出→导入"时导入器会给它补一条「未分类」，
        # 折后从 0 变成实收金额，往返就不无损了。
        remaining = conn.execute(
            "SELECT COUNT(*) FROM record_items WHERE record_id=?", (record_id,)).fetchone()[0]
        if remaining == 0:
            raise ValueError(
                "这条台账至少要保留一个项目。整条不要再要了的话，"
                "请到「记录查询」里删除整条记录。")
        return conn.execute(
            "SELECT COALESCE(SUM(final_amount_cents), 0) FROM record_items WHERE record_id=?",
            (record_id,)).fetchone()[0]

    @staticmethod
    def _refresh_check_status(conn, record_id):
        """按"是否还有未关闭的问题"重算记录的待查状态。

        导入时挂上的 pending 不会因为记录被重新保存就自动消失——只有关联的
        问题全部关闭，才说明人已经核过这笔钱。没有关联问题（历史数据或人工
        新建）则维持 ok。
        """
        row = conn.execute("SELECT check_status FROM records WHERE id=?", (record_id,)).fetchone()
        if row is None:
            return
        open_count = conn.execute(
            "SELECT COUNT(*) FROM import_issues WHERE record_id=? AND status='open'",
            (record_id,)).fetchone()[0]
        target = "pending" if open_count else "ok"
        if row["check_status"] != target:
            conn.execute("UPDATE records SET check_status=? WHERE id=?", (target, record_id))

    def delete_record(self, record_id, actor=None):
        with self.session() as conn:
            self._assert_editable(conn, record_id, actor)
            # 先显式删明细再删主表：外键 ON 时 CASCADE 也会做这件事，
            # 但 PRAGMA foreign_keys 是**连接级**开关，任何没走 connect() 的连接
            # （外部工具、旧代码）删主表都会留下孤儿明细。多写一句，不靠运气。
            conn.execute("DELETE FROM record_items WHERE record_id=?", (record_id,))
            # 关联到本记录的问题单一并清掉：记录已不存在，留着就是孤儿问题行
            conn.execute("DELETE FROM import_issues WHERE record_id=?", (record_id,))
            conn.execute("DELETE FROM records WHERE id=?", (record_id,))

    # ---------- 导入批次与问题台账 ----------

    def create_import_batch(self, source_file, sheet, year, operator=""):
        now = datetime.now().isoformat(timespec="seconds")
        with self.session() as conn:
            cur = conn.execute(
                "INSERT INTO import_batches(source_file, sheet, year, operator, created_at, status) "
                "VALUES (?, ?, ?, ?, ?, 'OPEN')",
                (str(source_file), sheet, year, operator, now),
            )
            return cur.lastrowid

    def finish_import_batch(self, batch_id, **stats):
        allowed = ("rows_total", "rows_accepted", "rows_pending", "rows_rejected",
                   "accepted_cents", "pending_cents", "rejected_cents",
                   "control_cents", "diff_cents", "status")
        sets, params = [], []
        for key in allowed:
            if key in stats:
                sets.append(f"{key}=?")
                params.append(stats[key])
        if not sets:
            return
        params.append(batch_id)
        with self.session() as conn:
            conn.execute(f"UPDATE import_batches SET {', '.join(sets)} WHERE id=?", params)

    def add_import_issues(self, batch_id, issues):
        """issues: [{row_no, severity, code, title, message, amount_cents, raw, record_id?}]

        record_id 有值时表示"这条问题已经入账到某条记录"，关掉它是把记录转回 ok
        的唯一凭据；为空表示该行根本没进库（合计行、空行等）。
        """
        if not issues:
            return 0
        now = datetime.now().isoformat(timespec="seconds")
        with self.session() as conn:
            conn.executemany(
                "INSERT INTO import_issues(batch_id, record_id, sheet, row_no, severity, code, title, "
                "message, amount_cents, raw_json, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)",
                [(batch_id, it.get("record_id"), it.get("sheet", ""), it.get("row_no", 0),
                  it.get("severity", "REVIEW"), it.get("code", ""), it.get("title", ""),
                  it.get("message", ""), int(it.get("amount_cents", 0)),
                  json.dumps(it.get("raw", {}), ensure_ascii=False), now) for it in issues],
            )
        return len(issues)

    def get_import_batches(self, limit=50):
        with self.session() as conn:
            rows = conn.execute(
                "SELECT * FROM import_batches ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(row) for row in rows]

    def get_import_issues(self, batch_id=None, status="open", sheet=""):
        sql = ["SELECT * FROM import_issues WHERE 1=1"]
        params = []
        if batch_id is not None:
            sql.append("AND batch_id=?")
            params.append(batch_id)
        if status:
            sql.append("AND status=?")
            params.append(status)
        if sheet:
            sql.append("AND sheet=?")
            params.append(sheet)
        sql.append("ORDER BY sheet, row_no, id")
        with self.session() as conn:
            rows = conn.execute(" ".join(sql), params).fetchall()
        return [dict(row) for row in rows]

    def resolve_import_issue(self, issue_id, resolution, operator=""):
        """关闭一条问题；若它是该记录最后一条未关闭的问题，记录转回 ok。"""
        now = datetime.now().isoformat(timespec="seconds")
        with self.session() as conn:
            row = conn.execute(
                "SELECT record_id FROM import_issues WHERE id=?", (issue_id,)).fetchone()
            if row is None:
                raise ValueError("该问题不存在，可能已被删除。")
            conn.execute(
                "UPDATE import_issues SET status='resolved', resolution=?, resolved_at=?, "
                "resolved_by=? WHERE id=?",
                (resolution, now, operator, issue_id))
            if row["record_id"]:
                self._refresh_check_status(conn, row["record_id"])

    def get_pending_records(self, start_date="", end_date="", channel=""):
        """待查记录清单：钱已经入账，但金额可疑、还没人核对过。

        这是 check_status='pending' 的唯一出口：界面把它列出来，人确认后调用
        confirm_records_checked 转 ok，否则自检会一直提示"有 N 笔待查"。
        """
        clause, params = self._range_conditions(start_date, end_date, channel)
        clause = (f"{clause} AND r.check_status='pending'" if clause
                  else "WHERE r.check_status='pending'")
        sql = (
            "SELECT r.id, r.record_date, r.channel, r.unit, r.name, r.total_cents, "
            "r.import_batch_id, r.created_by, "
            "(SELECT COUNT(*) FROM import_issues i WHERE i.record_id=r.id AND i.status='open') "
            "AS open_issues, "
            "(SELECT GROUP_CONCAT(i.title, '、') FROM import_issues i "
            " WHERE i.record_id=r.id AND i.status='open') AS issue_titles "
            f"FROM records r {clause} ORDER BY r.record_date, r.id"
        )
        with self.session() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def confirm_records_checked(self, record_ids, operator="", note="人工核对确认"):
        """把若干条待查记录标记为已核对：关闭其关联问题，记录转 ok。

        没有关联问题的历史 pending 记录（升级前导入、无法反推行号）也能通过
        这里直接转正——否则它们会永远挂在待查里。
        """
        ids = [int(i) for i in record_ids if i]
        if not ids:
            return 0
        now = datetime.now().isoformat(timespec="seconds")
        placeholders = ",".join("?" * len(ids))
        with self.session() as conn:
            conn.execute(
                f"UPDATE import_issues SET status='resolved', resolution=?, resolved_at=?, "
                f"resolved_by=? WHERE status='open' AND record_id IN ({placeholders})",
                [note, now, operator, *ids])
            conn.execute(
                f"UPDATE records SET check_status='ok' WHERE id IN ({placeholders})", ids)
        return len(ids)

    def batch_summary(self, batch_id):
        """批次的三个金额池：已采纳 / 待查 / 剔除，以及库内实存。"""
        with self.session() as conn:
            batch = conn.execute("SELECT * FROM import_batches WHERE id=?", (batch_id,)).fetchone()
            stored, pending = conn.execute(
                "SELECT COALESCE(SUM(total_cents), 0), "
                "COALESCE(SUM(CASE WHEN check_status='pending' THEN total_cents ELSE 0 END), 0) "
                "FROM records WHERE import_batch_id=?", (batch_id,)).fetchone()
            open_issues = conn.execute(
                "SELECT COUNT(*) FROM import_issues WHERE batch_id=? AND status='open'",
                (batch_id,)).fetchone()[0]
        return {"batch": dict(batch) if batch else {},
                "stored_cents": stored, "pending_cents": pending,
                "open_issues": open_issues}

    def get_record(self, record_id):
        with self.session() as conn:
            row = conn.execute("SELECT * FROM records WHERE id=?", (record_id,)).fetchone()
            if row is None:
                raise ValueError("该记录不存在。")
            lines = conn.execute(
                "SELECT * FROM record_items WHERE record_id=? ORDER BY id", (record_id,)
            ).fetchall()
        result = dict(row)
        result["items"] = [dict(line) for line in lines]
        return result

    def get_records_with_items(self, keyword="", channel="", start_date="", end_date=""):
        """一次性取回过滤后的记录及其全部明细（单连接单查询）。

        导出大数据量时用这个代替逐条 get_record，避免每条记录各开一次连接。
        """
        sql = [
            "SELECT r.id AS rid, r.record_date, r.channel, r.unit, r.name, r.total_cents,",
            "r.charge_cents, r.package_name, r.check_status,",
            "ri.id AS line_id, ri.item_code, ri.item_name, ri.quantity, ri.unit_price_cents,",
            # 必须起别名：records 表也有 charge_cents（打包价），列名撞了会取到记录级的数
            "ri.refund_cents, ri.final_amount_cents, ri.from_package,",
            "ri.charge_cents AS line_charge_cents",
            # LEFT JOIN：没有明细的记录也要出现在导出里。用内连接会把整条记录丢掉，
            # 结果是"查询页看得见、导出和统计当没有"，一少就是几十块，财务对不上。
            "FROM records r LEFT JOIN record_items ri ON ri.record_id = r.id",
        ]
        conditions, params = [], []
        if keyword.strip():
            clause, keyword_params = self._keyword_condition(keyword.strip())
            conditions.append(clause)
            params.extend(keyword_params)
        if channel:
            # 归一化后再比：历史/导入数据里类型名可能带首尾空格，或者整条为空。
            # 用 `r.channel=?` 精确匹配，这类账在按类型筛选时会"凭空消失"——
            # 用户看到的是"明明有这条，选了类型就查不到"。
            conditions.append("TRIM(COALESCE(r.channel, ''))=?")
            params.append(channel.strip())
        if start_date:
            conditions.append("r.record_date>=?")
            params.append(start_date)
        if end_date:
            conditions.append("r.record_date<=?")
            params.append(end_date)
        if conditions:
            sql.append("WHERE " + " AND ".join(conditions))
        sql.append("ORDER BY r.record_date, r.id, ri.id")
        grouped = {}
        order = []
        with self.session() as conn:
            for row in conn.execute(" ".join(sql), params):
                rid = row["rid"]
                if rid not in grouped:
                    grouped[rid] = {
                        "id": rid,
                        "record_date": row["record_date"],
                        "channel": row["channel"],
                        "unit": row["unit"],
                        "name": row["name"],
                        "total_cents": row["total_cents"],
                        "charge_cents": row["charge_cents"],   # 记录级打包价，不是行实收
                        # 导出「单位」列在单位为空时要拿套餐名顶上
                        "package_name": row["package_name"] or "",
                        # 导出给待查记录的金额格加批注，出软件也能看见待核
                        "check_status": row["check_status"],
                        "items": [],
                    }
                    order.append(rid)
                if row["line_id"] is None:
                    # 这条账没有明细（历史手工改库 / 外部写入）：记录已建好，跳过明细
                    continue
                grouped[rid]["items"].append({
                    "id": row["line_id"],
                    "record_id": rid,
                    "item_code": row["item_code"],
                    "item_name": row["item_name"],
                    "quantity": row["quantity"],
                    "unit_price_cents": row["unit_price_cents"],
                    "refund_cents": row["refund_cents"],
                    "final_amount_cents": row["final_amount_cents"],
                    # 导出「金额」列要区分套餐内/套餐外，漏了这个字段会把套餐价重复加一遍
                    "from_package": row["from_package"],
                    # 行实收：不填按单价 × 数量，填了照它（不走医保的项目会更低）
                    "charge_cents": row["line_charge_cents"],
                })
        records = [grouped[rid] for rid in order]
        # 实收在这里一次算准，导出直接照抄，不再自己写一遍判断
        for record in records:
            record["real_cents"] = charge_from_lines(record["charge_cents"], record["items"])
        return records

    def list_records(self, keyword="", channel="", start_date="", end_date=""):
        """记录列表。

        排序固定为「日期从远到近、同日按 id 升序」：前台要按时间顺序对账，
        查询页的编号就是按这个顺序 1、2、3 编下去的；改倒序编号会跟着乱。

        `real_cents` 是这一单的实收，由 `resolve_charge_cents` 统一算，
        查询页、账目自检、统计页、导出用的都是它（或同一个函数）。
        """
        sql = [
            "SELECT r.*, COUNT(ri.id) AS item_count,",
            # 三个原料：明细总额、套餐外金额、有没有套餐行。
            # 真正的实收判断在 resolve_charge_cents 里，SQL 只负责把数取出来，
            # 这样"界面/导出/统计各写一遍 CASE、慢慢长出分歧"的坑被堵死。
            # 行金额取「行实收」优先：不参与医保的项目实际收费低于定价，
            # 所以不能拿单价 × 数量代替。
            "COALESCE((SELECT SUM(COALESCE(ri3.charge_cents,"
            "                          ri3.unit_price_cents * ri3.quantity))",
            "          FROM record_items ri3 WHERE ri3.record_id = r.id), 0) AS price_sum,",
            "COALESCE((SELECT SUM(COALESCE(ri2.charge_cents,"
            "                          ri2.unit_price_cents * ri2.quantity))",
            "          FROM record_items ri2 WHERE ri2.record_id = r.id",
            "          AND ri2.from_package = 0), 0) AS outside_sum,",
            "EXISTS(SELECT 1 FROM record_items ri4 WHERE ri4.record_id = r.id",
            "       AND ri4.from_package = 1) AS has_package_line",
            "FROM records r",
            "LEFT JOIN record_items ri ON ri.record_id=r.id",
        ]
        conditions, params = [], []
        if keyword.strip():
            clause, keyword_params = self._keyword_condition(keyword.strip())
            conditions.append(clause)
            params.extend(keyword_params)
        if channel:
            # 同 get_records_with_items / 统计页：类型名先归一化再比。
            # 历史与导入数据里可能带首尾空格（甚至为空），精确匹配会让这些账
            # 在"按类型筛选"时凭空消失——用户看到的是"选了类型就查不到这条"。
            conditions.append("TRIM(COALESCE(r.channel, ''))=?")
            params.append(channel.strip())
        if start_date:
            conditions.append("r.record_date>=?")
            params.append(start_date)
        if end_date:
            conditions.append("r.record_date<=?")
            params.append(end_date)
        if conditions:
            sql.append("WHERE " + " AND ".join(conditions))
        sql.append("GROUP BY r.id ORDER BY r.record_date ASC, r.id ASC")
        with self.session() as conn:
            rows = [dict(row) for row in conn.execute(" ".join(sql), params)]
        for record in rows:
            record["real_cents"] = resolve_charge_cents(
                record["charge_cents"], record["price_sum"],
                record["outside_sum"], bool(record["has_package_line"]))
        return rows

    def get_unit_candidates(self, limit=500):
        """历史录入过的单位名，按出现次数降序，供输入框自动补全。

        结果会直接喂给补全框，所以先剔除非单位内容（套餐名、卡号、
        日期、体检项目名）——否则等于把脏数据推荐给录入人。
        清洗规则见 units.reject_reason，只排除不改写。
        """
        with self.session() as conn:
            rows = conn.execute(
                "SELECT TRIM(unit) AS unit, COUNT(*) AS times FROM records "
                "WHERE unit IS NOT NULL AND TRIM(unit) <> '' "
                "GROUP BY TRIM(unit)"
            ).fetchall()
        return clean_candidates([(row["unit"], row["times"]) for row in rows],
                                limit=limit)

    # ---------- 统计 ----------

    @staticmethod
    def _keyword_condition(term):
        """关键字搜索条件：单位 / 姓名 / 套餐名 / 明细项目名，四处一套。

        查询页、导出、统计刷新都必须调它——以前两处各写一遍，
        查询页能搜套餐名、导出搜不到，用户"筛完导出"就少了记录。

        Args:
            term: 已 strip 的关键字
        Returns:
            tuple[str, list[str]]: (SQL 条件片段, 绑定参数)
        """
        pattern = like_pattern(term)
        clause = (
            "(r.unit LIKE ? ESCAPE '\\' OR r.name LIKE ? ESCAPE '\\' "
            "OR r.package_name LIKE ? ESCAPE '\\' "
            "OR EXISTS(SELECT 1 FROM record_items x WHERE x.record_id = r.id "
            "AND x.item_name LIKE ? ESCAPE '\\'))"
        )
        return clause, [pattern] * 4

    @staticmethod
    def _range_conditions(start_date, end_date, channel):
        conditions, params = [], []
        if start_date:
            conditions.append("r.record_date >= ?")
            params.append(start_date)
        if end_date:
            conditions.append("r.record_date <= ?")
            params.append(end_date)
        if channel:
            # 与查询页同口径：TRIM + COALESCE，避免带空格的历史类型漏统计
            conditions.append("TRIM(COALESCE(r.channel, '')) = ?")
            params.append(channel.strip())
        clause = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        return clause, params

    def stats_by_item(self, start_date="", end_date="", channel=""):
        """按项目汇总：笔数、数量合计、收费合计、返款（折后）合计。"""
        clause, params = self._range_conditions(start_date, end_date, channel)
        sql = (
            # 与 stats_totals / stats_by_month / 统计页同一套：
            # LEFT JOIN 让没有明细的账也出现，归到一行「未分类（无明细）」，
            # 否则"按项目汇总之和"会比账面少这笔，自检报 ITEM_SUM_MISMATCH。
            "SELECT COALESCE(ri.item_code, '__no_item__') AS item_code, "
            "COALESCE(ri.item_name, '未分类（无明细）') AS item_name, "
            # 笔数按**记录数**算，与统计页 items 同口径（同一单同项目多行只算 1 笔）
            "COUNT(DISTINCT r.id) AS record_count, "
            "COALESCE(SUM(CASE WHEN ri.id IS NULL THEN 0 ELSE ri.quantity END), 0) "
            "  AS total_quantity, "
            "COALESCE(SUM(CASE WHEN ri.id IS NULL THEN 0 "
            "  ELSE ri.unit_price_cents * ri.quantity END), 0) AS total_price_cents, "
            "COALESCE(SUM(CASE WHEN ri.id IS NULL THEN r.total_cents "
            "  ELSE ri.final_amount_cents END), 0) AS total_refund_cents "
            "FROM records r LEFT JOIN record_items ri ON ri.record_id = r.id "
            f"{clause} "
            "GROUP BY COALESCE(ri.item_code, '__no_item__'), "
            "         COALESCE(ri.item_name, '未分类（无明细）') "
            "ORDER BY total_refund_cents DESC, item_name"
        )
        with self.session() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def stats_by_month(self, start_date="", end_date="", channel=""):
        """按月份汇总：笔数、收费合计、返款合计。"""
        clause, params = self._range_conditions(start_date, end_date, channel)
        sql = (
            "SELECT strftime('%Y-%m', r.record_date) AS month, COUNT(DISTINCT r.id) AS record_count, "
            "COALESCE(SUM(ri.quantity), 0) AS total_quantity, "
            "COALESCE(SUM(ri.unit_price_cents * ri.quantity), 0) AS total_price_cents, "
            # 折后：与 stats_totals / stats_charge_overview 同一个算法——
            # 没有明细的记录用记录自己的 total_cents，不能按明细累加成 0，
            # 否则「按月汇总之和」会比账面少这一笔（自检报 MONTH_SUM_MISMATCH）。
            "COALESCE(SUM(CASE WHEN ri.id IS NULL THEN r.total_cents "
            "     ELSE ri.final_amount_cents END), 0) AS total_refund_cents "
            # LEFT JOIN：没有明细的记录也要算进笔数，否则五口径自检会比查询页少一笔
            "FROM records r LEFT JOIN record_items ri ON ri.record_id = r.id "
            f"{clause} GROUP BY month ORDER BY month"
        )
        with self.session() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def stats_item_details(self, item_code, start_date="", end_date="", channel=""):
        """某个项目在指定时间范围内的明细记录。"""
        clause, params = self._range_conditions(start_date, end_date, channel)
        if clause:
            clause += " AND ri.item_code = ?"
        else:
            clause = "WHERE ri.item_code = ?"
        params.append(item_code)
        sql = (
            "SELECT r.id AS record_id, r.record_date, r.channel, r.unit, r.name AS person_name, "
            "ri.quantity, ri.unit_price_cents, ri.refund_cents, ri.final_amount_cents "
            "FROM record_items ri JOIN records r ON r.id = ri.record_id "
            f"{clause} ORDER BY r.record_date DESC, r.id DESC"
        )
        with self.session() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def stats_totals(self, start_date="", end_date="", channel=""):
        clause, params = self._range_conditions(start_date, end_date, channel)
        sql = (
            # 与 stats_by_month / stats_charge_overview 同口径：LEFT JOIN，
            # 没有明细的记录也算一笔（否则自检笔数比界面少，提示"账面对不上"）
            "SELECT COUNT(DISTINCT r.id) AS record_count, "
            "COALESCE(SUM(CASE WHEN ri.id IS NULL THEN 0 ELSE ri.quantity END), 0) AS total_quantity, "
            "COALESCE(SUM(CASE WHEN ri.id IS NULL THEN 0 "
            "     ELSE ri.unit_price_cents * ri.quantity END), 0) AS total_price_cents, "
            # 折后：没有明细的用记录自身的 total_cents，与查询页「折后」同一个数
            "COALESCE(SUM(CASE WHEN ri.id IS NULL THEN r.total_cents "
            "     ELSE ri.final_amount_cents END), 0) AS total_refund_cents "
            "FROM records r LEFT JOIN record_items ri ON ri.record_id = r.id " + clause
        )
        with self.session() as conn:
            row = conn.execute(sql, params).fetchone()
        return dict(row) if row else {"record_count": 0, "total_quantity": 0,
                                      "total_price_cents": 0, "total_refund_cents": 0}

    def stats_charge_overview(self, start_date="", end_date="", channel=""):
        """统计页两张表 + 顶部合计的数据。

        金额口径（2026-11-15 定稿）：

          · **实收只到「整单」和「按月」两层**。它是记录级的钱——套餐账就是一个
            打包价（健康证 80），不属于任何单个项目。
          · **项目层只统计 笔数 / 数量 / 折后**。以前为了让三张表加总相等，
            把整单实收按标价占比分摊到项目行（套餐 80 元摊出"化验 77.94"），
            那个数不是任何一笔真实收入，前台看不懂、也对不了账，已取消分摊。

        返回：
            {
              "items":  [{item_code, item_name, record_count, total_quantity, final_cents}],
              "months": [{month, record_count, total_quantity, charge_cents, final_cents}],
              "totals": {record_count, total_quantity, charge_cents, final_cents},
            }
        """
        clause, params = self._range_conditions(start_date, end_date, channel)
        with self.session() as conn:
            records = [dict(r) for r in conn.execute(
                # total_cents 要选出来：没有明细的记录只能靠它算折后（见下面 final）
                "SELECT r.id, r.record_date, r.charge_cents, r.total_cents FROM records r "
                f"{clause} ORDER BY r.record_date, r.id", params)]
            lines = [dict(r) for r in conn.execute(
                # unit_price_cents 必须选出来：line_charge_cents 靠它算"没填实收"的行，
                # 漏了会让整条账的实收变成 0（测试当场抓到过）。
                "SELECT ri.record_id, ri.item_code, ri.item_name, ri.quantity, "
                "ri.unit_price_cents, ri.final_amount_cents, ri.from_package, "
                "ri.charge_cents, r.record_date "
                "FROM record_items ri JOIN records r ON r.id = ri.record_id "
                f"{clause} ORDER BY r.record_date, r.id, ri.id", params)]

        by_record = {}
        for line in lines:
            by_record.setdefault(line["record_id"], []).append(line)

        items, months = {}, {}
        totals = {"record_count": 0, "total_quantity": 0, "charge_cents": 0, "final_cents": 0}
        for record in records:
            group = by_record.get(record["id"], [])
            # 整单实收走唯一口径（套餐价 + 套餐外项目），与查询页、导出一致
            charge = resolve_charge_cents(
                record["charge_cents"],
                sum(line_charge_cents(x) for x in group),
                sum(line_charge_cents(x) for x in group if not x.get("from_package")),
                any(x.get("from_package") for x in group))
            # 折后：有明细就按明细累加（明细才是真实分项）；
            # 没有明细的记录（历史手工改库 / 外部写入）用它自己的 total_cents，
            # 否则统计页的折后会比查询页少这一笔，两页并排放着就对不上账。
            final = (sum(x["final_amount_cents"] for x in group) if group
                     else int(record["total_cents"] or 0))
            quantity = sum(x["quantity"] for x in group)

            totals["record_count"] += 1
            totals["total_quantity"] += quantity
            totals["charge_cents"] += charge
            totals["final_cents"] += final

            month = record["record_date"][:7]
            bucket = months.setdefault(month, {
                "month": month, "record_count": 0, "total_quantity": 0,
                "charge_cents": 0, "final_cents": 0})
            bucket["record_count"] += 1
            bucket["total_quantity"] += quantity
            bucket["charge_cents"] += charge
            bucket["final_cents"] += final

            for line in group:
                key = line["item_code"]
                item = items.setdefault(key, {
                    "item_code": key, "item_name": line["item_name"],
                    "_records": set(), "total_quantity": 0, "final_cents": 0})
                # 「笔数」按**台账条数**算，不是明细行数：
                # 彩超按部位、化验按组套会让同一项目在一单里出现多行，
                # 按行累加会出现"项目表合计 10 笔、顶部合计 5 笔"的自相矛盾。
                item["_records"].add(record["id"])
                item["total_quantity"] += line["quantity"]
                item["final_cents"] += line["final_amount_cents"]

            if not group:
                # 没有明细的账（历史手工改库 / 外部写入）：项目维度没有项目可归。
                # 单独记一行「未分类（无明细）」，否则"各项目折后之和"比总额少这一笔——
                # 表格行与卡片合计对不上，自检也会报 ITEM_SUM_MISMATCH。
                item = items.setdefault("__no_item__", {
                    "item_code": "__no_item__", "item_name": "未分类（无明细）",
                    "_records": set(), "total_quantity": 0, "final_cents": 0})
                item["_records"].add(record["id"])
                item["final_cents"] += final

        for item in items.values():
            item["record_count"] = len(item.pop("_records"))

        return {
            "items": sorted(items.values(), key=lambda x: (-x["final_cents"], x["item_name"])),
            "months": [months[k] for k in sorted(months)],
            "totals": totals,
        }

    def backup(self, destination):
        destination = Path(destination)
        if destination.resolve() == self.path.resolve():
            raise ValueError("备份文件不能与当前数据库是同一个文件，请换个名字或位置。")
        destination.parent.mkdir(parents=True, exist_ok=True)
        source = self.connect()
        try:
            target = sqlite3.connect(destination)
            try:
                source.backup(target)
            finally:
                target.close()
        finally:
            source.close()
