from dataclasses import dataclass

APP_NAME = "体检中心台账"
# 版本号同时被三处用到：exe 的文件属性（packaging/version_info.txt 里手工同步一份）、
# 主窗口标题、以及交付说明。改版本时三处一起改，否则现场对不上号。
APP_VERSION = "1.16.15"
CHANNELS = ("单位刷卡", "钱条", "禾连", "采越健康", "下午前台")


@dataclass(frozen=True)
class ItemSpec:
    """默认单价为收费金额（元转分）；默认返款为每份/每次给检查科室的钱（元转分）。

    下列默认价格取自 2026 年 10 月真实台账（5000 条 / 18339 行明细）统计出的
    「单价与返款成对出现次数最多」的那一档，单价为 0 的空收费行不计入。
    少数项目当月样本很少，值照填但需按实际收费复核，详见
    artifacts/价格表导入说明-2026年10月.md。
    """
    code: str
    name: str
    default_price_cents: int = 0
    default_refund_cents: int = 0


ITEM_SPECS = (
    # 普检列在台账里填的是人数，不是金额，因此不设单价
    ItemSpec("general", "普检"),
    ItemSpec("eye", "眼底检查", 2600, 0),
    ItemSpec("c14", "14C", 10800, 1080),
    ItemSpec("lab", "化验", 11300, 3390),
    ItemSpec("ultrasound", "彩超", 35100, 3510),
    ItemSpec("ecg", "心电图", 2500, 200),
    ItemSpec("chest", "胸片", 4700, 500),
    ItemSpec("mri", "核磁", 45400, 4540),
    ItemSpec("ct4", "CT 4楼", 21300, 2200),
    ItemSpec("blood", "血库", 13500, 4050),
    ItemSpec("pathology", "病理"),
    ItemSpec("artery", "动脉", 10900, 1090),
    ItemSpec("bone", "骨密度", 9900, 990),
    ItemSpec("diabetes", "糖尿病"),
    ItemSpec("hearing", "电测听", 2680, 804),
    ItemSpec("tct", "TCT", 19575, 5873),
    ItemSpec("hpv", "HPV", 21600, 6480),
    ItemSpec("colonoscopy", "无痛肠镜"),
    ItemSpec("gastroscopy", "无痛胃镜"),
    ItemSpec("mammography", "数字钼靶", 24800, 4960),
    ItemSpec("combined", "无痛肠镜+胃镜", 93350, 56010),
    ItemSpec("ct1", "CT1楼", 12672, 1267),
    ItemSpec("c13", "13碳（消1）", 12672, 3801),
    ItemSpec("doppler", "多普勒", 10000, 4000),
    ItemSpec("dr", "DR"),
    ItemSpec("holter", "动态心电图", 11200, 7840),
)

ITEM_BY_CODE = {item.code: item for item in ITEM_SPECS}

TEMPLATE_HEADERS = (
    "日期", "单位", "姓名", "金额", "普检", "眼底检查", "折后",
    "14C原价", "折后", "化验原价", "折后", "彩超原价", "折后",
    "心电图", "折后", "胸片", "折后", "核磁", "折后", "CT 4楼", "折后",
    "血库原价", "折扣", "病理原价", "折扣", "动脉", "折后", "骨密度",
    "折后", "糖尿病", "折后", "电测听", "折后", "TCT", "折后", "HPV",
    "折后", "无痛肠镜", "折后", "无痛胃镜", "折后", "数字钼靶", "折后",
    "无痛肠镜+胃镜", "折后", "CT1楼", "折后", "13碳（消1）", "折后",
    "多普勒", "折后", "DR", "折后", "动态心电图", "折后",
)

# 项目代码: (原价列, 第二列, 第二列导出方式)  refund=每份返款金额，final=折后（返款）合计
EXPORT_LAYOUT = {
    "general": (5, None, "final"),
    "eye": (6, 7, "final"),
    "c14": (8, 9, "final"),
    "lab": (10, 11, "final"),
    "ultrasound": (12, 13, "final"),
    "ecg": (14, 15, "final"),
    "chest": (16, 17, "final"),
    "mri": (18, 19, "final"),
    "ct4": (20, 21, "final"),
    "blood": (22, 23, "refund"),
    "pathology": (24, 25, "refund"),
    "artery": (26, 27, "final"),
    "bone": (28, 29, "final"),
    "diabetes": (30, 31, "final"),
    "hearing": (32, 33, "final"),
    "tct": (34, 35, "final"),
    "hpv": (36, 37, "final"),
    "colonoscopy": (38, 39, "final"),
    "gastroscopy": (40, 41, "final"),
    "mammography": (42, 43, "final"),
    "combined": (44, 45, "final"),
    "ct1": (46, 47, "final"),
    "c13": (48, 49, "final"),
    "doppler": (50, 51, "final"),
    "dr": (52, 53, "final"),
    "holter": (54, 55, "final"),
}
