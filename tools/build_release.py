"""一条命令完成发布：打包 → 补随包文件 → 签名 → 校验 → 打 rar。

为什么要有这个脚本
------------------
以前是手工敲 PyInstaller、再手动复制 `使用说明.txt`、再单独签名、再打 rar。
结果 1.14.1 到 1.15.1 四个版本的发布包里**都没有 `使用说明.txt`**，
`accounts_seed.json` 也只在 `_internal` 下（但说明里写的是"程序文件夹里"，
用户按说明根本找不到）。手工步骤一多必漏，所以固化成脚本。

用法：
    python tools/build_release.py            # 用 ledger/constants.py 里的版本
    python tools/build_release.py --skip-rar # 只打包签名，不压缩

产物：
    dist_v{版本号去点}/体检中心台账/       exe + _internal + 使用说明.txt + accounts_seed.json
    dist/体检中心台账-v{版本}.rar

前置：WinRAR 的 Rar.exe 固定在默认安装路径（可用 --rar 指定）。
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
SIGNER = ROOT / "tools" / "sign_exe_winapi.py"
BUNDLE_FILES = (
    (ROOT / "packaging" / "使用说明.txt", "使用说明.txt"),
    (ROOT / "accounts_seed.json", "accounts_seed.json"),
)
DEFAULT_RAR = Path(r"C:\Program Files\WinRAR\Rar.exe")


def app_version() -> str:
    text = (ROOT / "ledger" / "constants.py").read_text(encoding="utf-8")
    match = re.search(r'APP_VERSION\s*=\s*"([\d.]+)"', text)
    if not match:
        raise SystemExit("读不到 APP_VERSION")
    return match.group(1)


def run(cmd: list[str], desc: str) -> None:
    print(f"[{desc}] {' '.join(str(x) for x in cmd[:3])} …")
    result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    if result.returncode != 0:
        print(result.stdout[-3000:])
        print(result.stderr[-3000:])
        raise SystemExit(f"{desc} 失败（退出码 {result.returncode}）")


def run_quality_gate() -> None:
    """打包前强制门禁：ruff + 全量测试，失败立即退出，不留任何新产物。"""
    print("[门禁] ruff check ledger tools tests …", flush=True)
    result = subprocess.run(
        [str(PYTHON), "-m", "ruff", "check", "ledger", "tools", "tests"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        output = (result.stdout or "") + (result.stderr or "")
        found = re.search(r"Found (\d+) errors?", output)
        count = found.group(1) if found else "未知数量"
        print(f"[门禁] 失败：ruff check 未通过（{count} 项问题，"
              f"退出码 {result.returncode}）")
        print(output[-4000:])
        raise SystemExit(1)
    print("[门禁] ruff check 通过", flush=True)

    print("[门禁] unittest discover（全量测试）…", flush=True)
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT), str(ROOT / "tools")])
    started = time.perf_counter()
    result = subprocess.run(
        [str(PYTHON), "-m", "unittest", "discover"],
        cwd=ROOT / "tests", env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace")
    elapsed = time.perf_counter() - started
    output = (result.stdout or "") + (result.stderr or "")
    ran = re.search(r"Ran (\d+) tests? in ([\d.]+)s", output)
    total = ran.group(1) if ran else "未知"
    summary = re.search(r"^(OK|FAILED.*)$", output, re.M)
    summary_text = summary.group(1) if summary else ""
    if result.returncode != 0:
        failures = re.search(r"failures=(\d+)", summary_text)
        errors = re.search(r"errors=(\d+)", summary_text)
        fail_count = failures.group(1) if failures else "0"
        error_count = errors.group(1) if errors else "0"
        print(f"[门禁] 失败：unittest 未通过（失败 {fail_count} 项、"
              f"错误 {error_count} 项，共 {total} 项，耗时 {elapsed:.1f}s，"
              f"退出码 {result.returncode}）")
        print(output[-5000:])
        raise SystemExit(1)
    print(f"[门禁] unittest 通过：{total} 项，{elapsed:.1f}s", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-rar", action="store_true", help="只打包签名，不压 rar")
    parser.add_argument("--rar", default=str(DEFAULT_RAR), help="Rar.exe 路径")
    args = parser.parse_args()

    version = app_version()
    print(f"版本：{version}")

    # 1) 版本号三处一致（元组 / 字符串 / APP_VERSION）
    run([str(PYTHON), "tools/bump_version.py", "--check"], "校验版本号")

    # 1.5) 门禁：ruff + 全量测试；必须在清理旧目录和 PyInstaller 之前，
    #      失败直接退出，不产生新的 dist_v* 目录
    run_quality_gate()

    dist_name = "dist_v" + version.replace(".", "")
    target = ROOT / dist_name
    if target.exists():
        print(f"[清理] 删除旧目录 {target.name}")
        shutil.rmtree(target)

    # 2) PyInstaller（目录模式）
    run([str(PYTHON), "-m", "PyInstaller", "--noconfirm",
         "--distpath", dist_name, "--workpath", "build", "体检中心台账.spec"],
        "打包")

    app_dir = target / "体检中心台账"
    exe = app_dir / "体检中心台账.exe"
    if not exe.is_file():
        raise SystemExit(f"没找到 {exe}")

    # 3) 补随包文件到 exe 同级：说明放这里用户才看得见，
    #    accounts_seed.json 放这里才能被 seed_path() 优先读到（改名单不用重打包）
    for source, name in BUNDLE_FILES:
        if not source.is_file():
            raise SystemExit(f"缺少源文件：{source}")
        shutil.copy2(source, app_dir / name)
        print(f"[随包] {name}")

    # 4) 签名（必须在打完包之后；签名会让 exe 变大，之后不能再改 exe）
    run([str(PYTHON), str(SIGNER.relative_to(ROOT)), "--exe",
         str(exe.relative_to(ROOT))], "签名")

    # 5) 校验
    files = [p for p in app_dir.rglob("*") if p.is_file()]
    bats = [p.name for p in files if p.suffix.lower() in (".bat", ".cmd")]
    if bats:
        raise SystemExit(f"包里不该有批处理脚本：{bats}")
    print(f"[校验] 文件 {len(files)} 个，无批处理脚本")
    for _, name in BUNDLE_FILES:
        if not (app_dir / name).is_file():
            raise SystemExit(f"随包文件缺失：{name}")

    # 6) rar（签名之后再压，否则包里的 exe 是未签名版）
    if args.skip_rar:
        print("已跳过 rar。")
        return
    rar = Path(args.rar)
    if not rar.is_file():
        raise SystemExit(f"找不到 Rar.exe：{rar}")
    archive = ROOT / "dist" / f"体检中心台账-v{version}.rar"
    archive.unlink(missing_ok=True)
    run([str(rar), "a", "-r", "-m3", "-ep1", "-idq", str(archive), str(app_dir)], "压缩")
    size_mb = archive.stat().st_size / 1024 / 1024
    print(f"\n完成：{archive.relative_to(ROOT)}  {size_mb:.1f} MB")
    print(f"      {app_dir.relative_to(ROOT)}  {len(files)} 个文件")


if __name__ == "__main__":
    main()
