# -*- coding: utf-8 -*-
"""生成一个月的手录风格台账数据（默认 2026-10，5000 条），写入指定数据库。

用途：压测导出/统计、核对导出表格样式。**只写测试库，不要指向生产库**。
内容的字段与取值分布参照桌面手录台账（2026.8.1-8.31、2026.10.1-10.14）：
- 5 类台账每日混排，单位刷卡占大头、采越健康最少；
- 单位刷卡带「体检方案」单位名，普检列填人数（1/3/5/7/10）；
- 钱条/禾连多为个人，普检 1-3 份，另加化验/彩超/CT 等项目；
- 下午前台有「驾驶证*3」「健康证*2人」这类按人头计的写法；
- 单价与每份返款取真实台账中出现次数最多的那一组。

    python tools/seed_october.py --db artifacts/oct-5000.db --count 5000 --month 2026-10
"""
import argparse
import random
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ledger.database import Database

# 真实台账里各项目出现最多的（收费单价, 每份返款），单位：分
PRICES = {
    "general": (0, 0),
    "eye": (2600, 800),
    "c14": (10800, 1080),
    "lab": (11300, 3390),
    "ultrasound": (35100, 3510),
    "ecg": (2500, 200),
    "chest": (4700, 500),
    "mri": (45400, 4540),
    "ct4": (21300, 2200),
    "blood": (13500, 4050),
    "pathology": (22500, 15800),
    "artery": (10900, 1090),
    "bone": (9900, 990),
    "diabetes": (20400, 2000),
    "hearing": (2680, 804),
    "tct": (19575, 5873),
    "hpv": (21600, 6480),
    "colonoscopy": (56000, 16800),
    "gastroscopy": (56000, 16800),
    "mammography": (9900, 990),
    "combined": (93400, 56000),
    "ct1": (12672, 1267),
    "c13": (12672, 3801),
    "doppler": (10000, 3000),
    "dr": (9900, 990),
    "holter": (30600, 3100),
}

# 手录表里已在用、模板 26 项之外的常见项目（导出时会追加在原 55 列之后）
CUSTOM_ITEMS = (
    ("13碳", 12672, 3801),
    ("脑电图", 7700, 5390),
    ("肺功能", 8500, 2550),
    ("脑血管", 8500, 2550),
    ("核磁MRA", 48600, 4860),
)

SURNAMES = ("王李张刘陈杨黄赵吴周徐孙马朱胡郭何高林罗郑梁谢宋唐许韩冯邓曹彭曾肖田董袁潘"
            "于蒋蔡余杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范金石廖贾夏韦付方白邹孟熊秦邱江")
GIVEN = ("伟芳娜秀英敏静丽强磊军洋勇艳杰娟涛明超秀霞平刚桂英建国志强晓东晓明"
         "海燕玉兰春梅冬梅艳红桂兰凤英秀兰金凤玉梅")

UNIT_PACKAGES = (
    "598专项体检方案-男A-B卡", "598专项体检方案-女A-B卡", "598卡-男A-A卡", "398专项体检方案-男A",
    "398专项体检方案-女A", "880套餐-男", "880套餐-女", "入职体检套餐A", "入职体检套餐B",
    "职业健康体检-粉尘", "职业健康体检-噪声", "驾驶员体检套餐", "教师体检套餐", "公务员体检套餐",
)
UNIT_COMPANIES = (
    "市供电公司", "第一人民医院", "师范学院", "市公交集团", "中原银行", "卷烟厂", "自来水公司",
    "市政工程处", "第二中学", "烟草公司", "建设集团", "纺织厂",
)

# 渠道占比按 2026-10 真实台账（半月的 2631 条）：钱条 65%、单位刷卡 24%、
# 下午前台 9%、禾连 1.2%、采越健康 0.8%
CHANNEL_WEIGHTS = (("单位刷卡", 0.24), ("钱条", 0.65), ("禾连", 0.012),
                   ("采越健康", 0.008), ("下午前台", 0.09))

# 每个渠道的项目组合：(项目, 出现概率)
CHANNEL_ITEMS = {
    "单位刷卡": (("lab", 0.55), ("ecg", 0.45), ("ultrasound", 0.20),
                 ("chest", 0.20), ("blood", 0.10), ("c14", 0.10)),
    "钱条": (("lab", 0.85), ("ultrasound", 0.55), ("ct4", 0.45), ("c13", 0.30),
             ("ecg", 0.30), ("c14", 0.20), ("artery", 0.20), ("bone", 0.18),
             ("doppler", 0.10), ("mri", 0.08), ("13碳", 0.10), ("tct", 0.05),
             ("hpv", 0.05), ("hearing", 0.05)),
    "禾连": (("lab", 0.70), ("ultrasound", 0.40), ("ct4", 0.20), ("ecg", 0.20),
             ("bone", 0.12), ("c13", 0.10)),
    "采越健康": (("lab", 0.50), ("ultrasound", 0.30), ("ecg", 0.15)),
    "下午前台": (("lab", 0.30), ("ecg", 0.20), ("ultrasound", 0.10)),
}

# 单位刷卡的普检=团体人数
GROUP_SIZES = ((1, 0.42), (3, 0.22), (5, 0.13), (7, 0.10), (10, 0.08), (12, 0.05))

FRONT_SPECIALS = (("驾驶证*3", 3), ("驾驶证*2", 2), ("健康证*2人", 2), ("健康证*5人", 5),
                  ("驾驶员体检", 1), ("医养公寓健康证", 1), ("健康证*3", 3))


def pick(rng, weights):
    point = rng.random()
    upto = 0.0
    for value, weight in weights:
        upto += weight
        if point <= upto:
            return value
    return weights[-1][0]


def person_name(rng):
    return rng.choice(SURNAMES) + "".join(rng.choice(GIVEN) for _ in range(rng.choice((1, 2, 2))))


def day_weights(year, month, days):
    """工作日正常、周末约六成、国庆前七天再打折（体检中心照常开，但人少）。"""
    weights = []
    for day in range(1, days + 1):
        current = datetime(year, month, day)
        weight = 1.0 if current.weekday() < 5 else 0.55
        if day <= 7:
            weight *= 0.5
        weights.append(weight)
    return weights


def build_records(db, count, year, month, rng):
    import calendar
    days = calendar.monthrange(year, month)[1]
    weights = day_weights(year, month, days)
    channels = [name for name, _w in CHANNEL_WEIGHTS]
    channel_weights = [(name, weight) for name, weight in CHANNEL_WEIGHTS]
    users = [row["name"] for row in db.get_users()] or [""]

    records = []
    for _ in range(count):
        day = rng.choices(range(1, days + 1), weights=weights, k=1)[0]
        record_date = f"{year:04d}-{month:02d}-{day:02d}"
        channel = pick(rng, channel_weights)

        unit = ""
        if channel == "单位刷卡":
            unit = rng.choice(UNIT_PACKAGES) if rng.random() < 0.45 else rng.choice(UNIT_COMPANIES)
            name = person_name(rng)
            general_qty = pick(rng, GROUP_SIZES)
        elif channel == "下午前台":
            name = rng.choice(FRONT_SPECIALS)[0] if rng.random() < 0.35 else person_name(rng)
            general_qty = 1
        else:
            name = person_name(rng)
            general_qty = rng.choice((1, 1, 1, 2, 3))

        lines = []
        if channel == "单位刷卡" or rng.random() < 0.92:
            lines.append(("general", general_qty))

        for code, probability in CHANNEL_ITEMS[channel]:
            if code == "general" or rng.random() > probability:
                continue
            if any(code == existing for existing, _q in lines):
                continue
            if channel == "单位刷卡":
                # 团体单：各项目按人数开，偶尔只做几个人
                quantity = general_qty if rng.random() < 0.7 else rng.randint(1, max(1, general_qty))
            else:
                quantity = 1 if rng.random() < 0.88 else rng.choice((2, 3))
            lines.append((code, quantity))

        if not lines:
            lines.append(("general", 1))

        hour = rng.randint(8, 16)
        minute = rng.randint(0, 59)
        records.append({
            "record_date": record_date,
            "channel": channel,
            "unit": unit,
            "name": name,
            "items": lines,
            "created_by": rng.choice(users),
            "created_at": f"{record_date}T{hour:02d}:{minute:02d}:00",
        })
    return records


def ensure_prices(db):
    """把 26 个固定项目的价格设成真实台账里的常见值。"""
    payload = []
    for item in db.get_items():
        price, refund = PRICES.get(item["code"], (0, 0))
        payload.append({"code": item["code"], "price_cents": price,
                        "refund_cents": refund, "default_quantity": 1})
    db.update_prices(payload)

    existing = {item["name"] for item in db.get_items()}
    for name, price, refund in CUSTOM_ITEMS:
        if name not in existing:
            db.add_item(name, price, refund)


def insert_records(db, records):
    code_name = {item["code"]: item["name"] for item in db.get_items()}
    code_by_name = {item["name"]: item["code"] for item in db.get_items()}
    code_price = {}
    for item in db.get_items():
        code_price[item["code"]] = (item["price_cents"], item["refund_cents"])

    total_cents = 0
    with db.session() as conn:
        for record in records:
            now = datetime.now().isoformat(timespec="seconds")
            cur = conn.execute(
                "INSERT INTO records(record_date, channel, unit, name, total_cents, "
                "created_at, updated_at, created_by, updated_by, check_status) "
                "VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, 'ok')",
                (record["record_date"], record["channel"], record["unit"], record["name"],
                 record["created_at"], record["created_at"],
                 record["created_by"], record["created_by"]))
            record_id = cur.lastrowid
            record_total = 0
            for code, quantity in record["items"]:
                code = code_by_name.get(code, code)
                price, refund = code_price[code]
                final = refund * quantity
                record_total += final
                conn.execute(
                    "INSERT INTO record_items(record_id, item_code, item_name, quantity, "
                    "unit_price_cents, refund_cents, final_amount_cents, created_by) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (record_id, code, code_name.get(code, code), quantity, price, refund,
                     final, record["created_by"]))
            conn.execute("UPDATE records SET total_cents=? WHERE id=?", (record_total, record_id))
            total_cents += record_total
    return total_cents


def main():
    parser = argparse.ArgumentParser(description="生成一个月的手录风格台账数据")
    parser.add_argument("--db", required=True, help="目标数据库（测试库）")
    parser.add_argument("--count", type=int, default=5000)
    parser.add_argument("--month", default="2026-10")
    parser.add_argument("--seed", type=int, default=20261001)
    parser.add_argument("--force", action="store_true", help="库里已有记录时仍继续写入")
    args = parser.parse_args()

    path = Path(args.db)
    db = Database(path)
    with db.session() as conn:
        existing = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
    if existing and not args.force:
        print(f"{path} 已有 {existing} 条记录，未写入。需要追加请加 --force。")
        return 2

    year, month = (int(x) for x in args.month.split("-")[:2])
    rng = random.Random(args.seed)
    ensure_prices(db)
    records = build_records(db, args.count, year, month, rng)
    total = insert_records(db, records)

    with db.session() as conn:
        lines = conn.execute("SELECT COUNT(*) FROM record_items").fetchone()[0]
        days = conn.execute(
            "SELECT COUNT(DISTINCT record_date) FROM records").fetchone()[0]
    print(f"已写入 {path}")
    print(f"  {args.month}：{len(records)} 条记录，{lines} 行明细，覆盖 {days} 天，"
          f"返款合计 ¥{total / 100:,.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
