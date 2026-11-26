# -*- coding: utf-8 -*-
"""账户清单：让"换一台电脑"不再等于"所有人都没了"。

为什么需要这个模块
------------------
账户和密码存在 SQLite 的 ``users`` 表里，而这个库在
``%LOCALAPPDATA%\\体检中心台账\\ledger.db``——属于"数据"，不属于"程序"。
把程序压缩包拷到另一台电脑解压，那边的用户目录是空的，软件会当成首次使用，
只能建一个管理员，其余 24 个人全都登不进来。

做法：程序目录放一份 ``accounts_seed.json``，首次运行时（users 表为空）
按它批量建号。密码统一是初始密码，各人登录后自己改；这份文件里不写
任何人的真实密码。

安全边界
--------
- 只在"一个人都还没有"时执行，不会覆盖或追加到已有账户；
- 严格校验账户名（2-10 个汉字）与密码（4-12 位数字），非法条目跳过并记日志；
- 文件缺失、损坏、无权限一律静默跳过，绝不因此阻断启动。
"""
from __future__ import annotations

import json
from pathlib import Path

from . import diagnostics
from .database import validate_password, validate_username

SEED_FILENAME = "accounts_seed.json"
DEFAULT_PASSWORD = "1234"


def seed_path() -> Path:
    """账户清单的位置：优先 exe 同级，其次打包内置的那份。

    刻意优先 exe 旁边而不是 ``_internal``：现场加人、调整管理员都方便，
    改完直接重开软件就生效，不用重新打包。内置那份只作为兜底。
    """
    import sys

    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / SEED_FILENAME)
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / SEED_FILENAME)
    candidates.append(Path(__file__).resolve().parent.parent / SEED_FILENAME)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


def load_seed(path: Path | None = None) -> list[dict]:
    """读出清单里的账户条目，跳过不合规的。任何异常都返回空列表。"""
    target = Path(path) if path else seed_path()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entries = raw.get("accounts") if isinstance(raw, dict) else raw
    if not isinstance(entries, list):
        return []

    password = DEFAULT_PASSWORD
    if isinstance(raw, dict) and isinstance(raw.get("default_password"), str):
        try:
            password = validate_password(raw["default_password"])
        except ValueError:
            password = DEFAULT_PASSWORD

    cleaned: list[dict] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        try:
            name = validate_username(str(entry.get("name", "")))
        except ValueError:
            diagnostics.log_event("账户清单跳过非法姓名：%r", entry.get("name"))
            continue
        if name in seen:
            continue
        seen.add(name)
        cleaned.append({"name": name, "is_admin": bool(entry.get("is_admin"))})
    return [{"name": item["name"], "is_admin": item["is_admin"],
             "password": password} for item in cleaned]


def has_any_user(db) -> bool:
    with db.session() as conn:
        return conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


def apply_account_seed(db, path: Path | None = None) -> int:
    """users 表为空时按清单批量建号，返回新建数量。

    已有账户时直接返回 0：绝不在别人已经用起来的库上乱加人。
    """
    try:
        if has_any_user(db):
            return 0
    except Exception as exc:                      # noqa: BLE001 - 读不到表就不导入
        diagnostics.log_event("账户清单未导入：无法读取用户表（%s）", exc)
        return 0

    accounts = load_seed(path)
    if not accounts:
        diagnostics.log_event("账户清单为空或不存在：%s", path or seed_path())
        return 0

    created = 0
    for account in accounts:
        try:
            # first_user_admin=False：不能让"清单里排第一个的人"凭空变成管理员
            # （create_user 有「第一个用户自动提为管理员」的首次引导逻辑，
            # 那是给手工建号用的；管理员是谁由清单里的 is_admin 说了算）。
            db.create_user(account["name"], account["password"],
                           is_admin=account["is_admin"], first_user_admin=False)
            created += 1
        except Exception as exc:     # noqa: BLE001 - 单条失败（重名等）不影响其余人
            diagnostics.log_event("账户清单跳过 %s：%s", account["name"], exc)
    if created:
        diagnostics.log_event("已按账户清单建号 %d 个（初始密码 %s，请各自修改）",
                              created, accounts[0]["password"])
    return created
