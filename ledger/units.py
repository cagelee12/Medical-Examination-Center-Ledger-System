# -*- coding: utf-8 -*-
"""单位名称候选的清洗。

历史台账的「单位」列混入了大量非单位内容：套餐名、卡号、人群、
日期、体检项目名。实测 476 个不同值里只有约一半是真单位。
补全框若把这些直接当候选，等于把脏数据变成"系统推荐"，录入人
点选一次就把错误固化一次。

这里的规则只做**排除**，不做任何改写或补全：看不准的一律不进候选。
宁可少给建议，也不能让人选错。
"""
import re

# pypinyin 的导入要 0.6~0.7 秒（它带一张大词典），而它只用于补全框的拼音首字母。
# 软件启动时并不需要：登录框、账本、价格表都与拼音无关。所以改成第一次真要
# 算首字母时才加载，把这 0.7 秒挪到用户已经在打字的时候。
lazy_pinyin = None
Style = None
_pinyin_state = "unloaded"      # unloaded / ready / missing


def _load_pinyin():
    """按需加载 pypinyin；装不上也不报错，只是退化为纯汉字匹配。"""
    global lazy_pinyin, Style, _pinyin_state
    if _pinyin_state != "unloaded":
        return _pinyin_state == "ready"
    try:
        from pypinyin import Style as _Style
        from pypinyin import lazy_pinyin as _lazy
    except ImportError:
        _pinyin_state = "missing"
        return False
    lazy_pinyin, Style = _lazy, _Style
    _pinyin_state = "ready"
    return True

# 命中任一即判定不是单位名。顺序即优先级，先命中先返回。
RULES = (
    ("纯数字/日期", re.compile(r"^[\d.\-/年月日\s]+$")),
    ("套餐/方案", re.compile(r"(套餐|方案|专项|自选|特惠)")),
    ("卡类", re.compile(r"(卡-|卡$|-[甲乙丙]?卡$|[A-D]卡$)")),
    ("星号拼接", re.compile(r"[*×]")),
    ("含卡号/长数字", re.compile(r"\d{3,}")),
    ("体检项目名", re.compile(
        r"(TCT|HPV|13[碳C]|碳1[34]|彩超|心电图|化验|肝功|肾功|血常规|尿常规|胸透|"
        r"糖化|MRA|CT4|肺功能|电测听|甲功|骨密度|幽门)",
        re.I)),
    ("编号碎片", re.compile(r"^[A-Za-z]{1,2}\d{1,2}$")),
    ("人数", re.compile(r"^\d+\s*人$")),
)

# 两字但明显不是单位的词
NOT_UNIT_WORDS = frozenset({"个人", "乙肝", "自费", "其他", "未知"})

MIN_LEN = 2
MAX_LEN = 20


def reject_reason(name):
    """返回不宜作为候选的原因；返回空字符串表示通过。"""
    name = (name or "").strip()
    if not name:
        return "空"
    if len(name) < MIN_LEN or len(name) > MAX_LEN:
        return "长度不符"
    if name in NOT_UNIT_WORDS:
        return "非单位词"
    for reason, pattern in RULES:
        if pattern.search(name):
            return reason
    return ""


def initials(name):
    """返回名称的拼音首字母串，用于字母索引。

    "自来水公司" → "zlsgs"，"顺丰72" → "sf72"。
    pypinyin 未安装时返回空串：此时只是退回到纯汉字匹配，不影响其余功能。
    """
    name = (name or "").strip()
    if not name:
        return ""
    if not _load_pinyin():
        return ""
    try:
        return "".join(lazy_pinyin(name, style=Style.FIRST_LETTER))
    except Exception:
        return ""


def search_text(name):
    """补全匹配用的检索串：名称 + 空格 + 拼音首字母，全小写。

    两串拼在一起交给 QCompleter 做 contains 匹配，于是汉字和字母
    可以共用同一套过滤逻辑，不需要自己接管弹窗。
    """
    name = (name or "").strip()
    letters = initials(name)
    return f"{name} {letters}".lower() if letters else name.lower()


def clean_candidates(pairs, limit=0):
    """把 (名称, 出现次数) 清洗成去重、按次数降序的名称列表。

    同名值出现多次时次数累加。次数用于排序：常用单位排在前面，
    这样输入一个字以后，最可能的那条已经在第一行。
    """
    counted = {}
    for name, times in pairs:
        name = (name or "").strip()
        if reject_reason(name):
            continue
        counted[name] = counted.get(name, 0) + (times or 0)
    ordered = sorted(counted.items(), key=lambda kv: (-kv[1], kv[0]))
    names = [name for name, _ in ordered]
    return names[:limit] if limit else names
