"""一处改版本号：`ledger/constants.py` 与 `packaging/version_info.txt` 必须同步。

为什么要这个脚本：`version_info.txt` 里版本号出现**两次**，写法不同——

    ffi=FixedFileInfo(filevers=(1, 14, 1, 0), prodvers=(1, 14, 1, 0), ...)   ← 元组
    StringStruct("FileVersion", "1.14.1.0")                                  ← 字符串

Windows「属性 → 详细信息 → 文件版本」读的是**元组**那一份。只替换字符串的后果是：
界面里的版本号（APP_VERSION）变了，exe 属性里仍是旧号。1.13.7 到 1.14.0 三个版本
就这样一路带着 1.13.6.0 发出去过。

用法：
    python tools/bump_version.py 1.14.1        # 改成新版本
    python tools/bump_version.py --check       # 只校验三处是否一致（打包前跑）
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONSTANTS = ROOT / "ledger" / "constants.py"
VERSION_INFO = ROOT / "packaging" / "version_info.txt"


def _read(path):
    return path.read_text(encoding="utf-8")


def _current():
    """返回 (APP_VERSION, 元组版本, 字符串版本, 产品版本)。"""
    app_version = re.search(r'APP_VERSION\s*=\s*"([\d.]+)"', _read(CONSTANTS)).group(1)
    info = _read(VERSION_INFO)
    tup = re.search(r"filevers=\(([\d, ]+)\)", info).group(1).replace(" ", "")
    prod_tup = re.search(r"prodvers=\(([\d, ]+)\)", info).group(1).replace(" ", "")
    file_str = re.search(r'StringStruct\("FileVersion",\s*"([\d.]+)"\)', info).group(1)
    prod_str = re.search(r'StringStruct\("ProductVersion",\s*"([\d.]+)"\)', info).group(1)
    return app_version, tup, prod_tup, file_str, prod_str


def check():
    app_version, tup, prod_tup, file_str, prod_str = _current()
    expect_tup = ",".join(app_version.split(".") + ["0"]) if app_version.count(".") == 2 else app_version
    expect_str = f"{app_version}.0" if app_version.count(".") == 2 else app_version
    problems = []
    if tup != expect_tup:
        problems.append(f"filevers=({tup}) 应为 ({expect_tup})")
    if prod_tup != expect_tup:
        problems.append(f"prodvers=({prod_tup}) 应为 ({expect_tup})")
    if file_str != expect_str:
        problems.append(f'FileVersion="{file_str}" 应为 "{expect_str}"')
    if prod_str != expect_str:
        problems.append(f'ProductVersion="{prod_str}" 应为 "{expect_str}"')
    if problems:
        print(f"版本号不一致（APP_VERSION={app_version}）：")
        for item in problems:
            print("  -", item)
        return False
    print(f"版本号一致：{app_version} / {expect_tup} / {expect_str}")
    return True


def bump(version):
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise SystemExit(f"版本号要写成 1.14.1 这样：{version!r}")
    tup = tuple(version.split(".")) + ("0",)
    tup_text = "(" + ", ".join(tup) + ")"
    str_text = version + ".0"

    constants = _read(CONSTANTS)
    constants = re.sub(r'(APP_VERSION\s*=\s*")[\d.]+(")', rf"\g<1>{version}\g<2>", constants)
    CONSTANTS.write_text(constants, encoding="utf-8")

    info = _read(VERSION_INFO)
    info = re.sub(r"filevers=\([\d, ]+\)", f"filevers={tup_text}", info)
    info = re.sub(r"prodvers=\([\d, ]+\)", f"prodvers={tup_text}", info)
    info = re.sub(r'(StringStruct\("FileVersion",\s*")[\d.]+(")', rf"\g<1>{str_text}\g<2>", info)
    info = re.sub(r'(StringStruct\("ProductVersion",\s*")[\d.]+(")', rf"\g<1>{str_text}\g<2>", info)
    VERSION_INFO.write_text(info, encoding="utf-8")

    print(f"已改为 {version}（元组 {tup_text}，字符串 {str_text}）")
    check()


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "--check":
        sys.exit(0 if check() else 1)
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    bump(sys.argv[1])
