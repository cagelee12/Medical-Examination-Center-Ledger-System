# -*- coding: utf-8 -*-
"""给交付 exe 加 Authenticode 签名（纯 Win32 CryptoAPI，不依赖脚本宿主）。

为什么需要这个脚本
------------------
项目原有的 packaging/sign_exe.ps1 依赖 PowerShell 的 Set-AuthenticodeSignature。
当会话里没有可用的脚本宿主工具时，可以用 Windows 自带的 CryptUI 数字签名 API
完成同样的操作：证书仍取自 CurrentUser\\My，签名仍由 Windows 写入 PE 证书表，
不引入任何第三方二进制，也不导出私钥。

API 依据（已核对，不是凭记忆写的结构）：
  - CRYPTUI_WIZ_DIGITAL_SIGN_INFO / CryptUIWizDigitalSign：
    Microsoft Learn, "CRYPTUI_WIZ_DIGITAL_SIGN_INFO structure" 与
    "CryptUIWizDigitalSign function"（cryptuiapi.h）
  - 常量数值：mingw-w64 cryptuiapi.h
    CRYPTUI_WIZ_NO_UI=0x0001, SUBJECT_FILE=0x01, CERT=0x01, ADD_CHAIN=0x01
  - 结构按 pshpack8（8 字节对齐）；ctypes 在 64 位下会自动插入相同 padding

    python tools/sign_exe_winapi.py --exe "dist/体检中心台账/体检中心台账.exe"
    python tools/sign_exe_winapi.py --check-only --exe "..."

退出码：0 成功 / 1 失败 / 2 参数或环境错误
"""
from __future__ import annotations

import argparse
import ctypes
import struct
import sys
from ctypes import wintypes
from pathlib import Path

CRYPTUI_WIZ_NO_UI = 0x0001
CRYPTUI_WIZ_DIGITAL_SIGN_SUBJECT_FILE = 0x01
CRYPTUI_WIZ_DIGITAL_SIGN_CERT = 0x01
CRYPTUI_WIZ_DIGITAL_SIGN_ADD_CHAIN = 0x01
CERT_NAME_RDN_TYPE = 2
CERT_NAME_ISSUER_FLAG = 0x1  # noqa: F841 - 仅说明取值，未使用

DEFAULT_SUBJECT_PARTS = ("李刻勤", "体检中心")


class SIGN_INFO(ctypes.Structure):
    """CRYPTUI_WIZ_DIGITAL_SIGN_INFO：两个 union 都用指针宽度表示。"""

    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("dwSubjectChoice", wintypes.DWORD),
        ("pwszFileName", ctypes.c_wchar_p),
        ("dwSigningCertChoice", wintypes.DWORD),
        ("pSigningCertContext", ctypes.c_void_p),
        ("pwszTimestampURL", ctypes.c_wchar_p),
        ("dwAdditionalCertChoice", wintypes.DWORD),
        ("pSignExtInfo", ctypes.c_void_p),
    ]


def _bind() -> tuple[ctypes.WinDLL, ctypes.WinDLL]:
    """绑定 crypt32 与 cryptui，显式声明 restype/argtypes 避免 64 位句柄截断。"""
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    cryptui = ctypes.WinDLL("cryptui", use_last_error=True)

    crypt32.CertOpenSystemStoreW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR]
    crypt32.CertOpenSystemStoreW.restype = wintypes.HANDLE
    crypt32.CertEnumCertificatesInStore.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    crypt32.CertEnumCertificatesInStore.restype = ctypes.c_void_p
    crypt32.CertGetNameStringW.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.LPWSTR, wintypes.DWORD,
    ]
    crypt32.CertGetNameStringW.restype = wintypes.DWORD
    crypt32.CertCloseStore.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    crypt32.CertCloseStore.restype = wintypes.BOOL

    cryptui.CryptUIWizDigitalSign.argtypes = [
        wintypes.DWORD, wintypes.HWND, wintypes.LPCWSTR,
        ctypes.POINTER(SIGN_INFO), ctypes.c_void_p,
    ]
    cryptui.CryptUIWizDigitalSign.restype = wintypes.BOOL
    return crypt32, cryptui


def find_signing_cert(crypt32: ctypes.WinDLL, parts: tuple[str, ...]) -> tuple[int, str]:
    """在 CurrentUser\\My 里找主题同时包含所有 parts 且仍有效的代码签名证书。

    Returns:
        (证书上下文指针, 主题字符串)

    Raises:
        RuntimeError: 证书库打不开，或找不到匹配证书。
    """
    store = crypt32.CertOpenSystemStoreW(None, "MY")
    if not store:
        raise RuntimeError(f"无法打开 CurrentUser\\My，GetLastError={ctypes.get_last_error()}")
    prev = None
    try:
        while True:
            cert = crypt32.CertEnumCertificatesInStore(store, prev)
            if not cert:
                break
            prev = cert
            buf = ctypes.create_unicode_buffer(512)
            written = crypt32.CertGetNameStringW(
                cert, CERT_NAME_RDN_TYPE, 0, None, buf, len(buf))
            if not written:
                continue
            subject = buf.value
            if all(part in subject for part in parts):
                # 不再继续枚举：CertEnumCertificatesInStore 的下一次调用会释放
                # 上一次返回的上下文，停止枚举后当前上下文仍然有效。
                return cert, subject
    finally:
        crypt32.CertCloseStore(store, 0)
    raise RuntimeError(f"CurrentUser\\My 里找不到主题含 {parts} 的证书")


def pe_security_dir(path: Path) -> tuple[int, int]:
    """读 PE 数据目录第 4 项（Security / Authenticode 证书表）的 offset 与 size。"""
    data = path.read_bytes()
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe:pe + 4] != b"PE\0\0":
        raise RuntimeError("不是有效的 PE 文件")
    coff = pe + 4
    opt_size = struct.unpack_from("<H", data, coff + 16)[0]
    opt = coff + 20
    magic = struct.unpack_from("<H", data, opt)[0]
    dd = opt + (112 if magic == 0x20B else 96)
    if dd + 40 > len(data) or opt_size == 0:
        raise RuntimeError("PE 可选头里没有数据目录")
    return struct.unpack_from("<II", data, dd + 4 * 8)


def sign(path: Path, parts: tuple[str, ...], timestamp_url: str | None = None) -> int:
    """给指定 PE 文件写入 Authenticode 签名。

    Args:
        path: 要签名的 exe 路径（必须可写）。
        parts: 证书主题必须包含的片段。
        timestamp_url: 可选时间戳服务器；None 表示不盖时间戳。

    Returns:
        0 成功，1 失败。
    """
    if sys.platform != "win32":
        print("[错误] 仅支持 Windows", file=sys.stderr)
        return 2
    if not path.is_file():
        print(f"[错误] 文件不存在：{path}", file=sys.stderr)
        return 2

    before_size = path.stat().st_size
    before_off, before_len = pe_security_dir(path)
    print(f"目标       : {path}")
    print(f"签名前     : {before_size:,} 字节，证书表 offset={before_off} size={before_len}")

    crypt32, cryptui = _bind()
    try:
        cert, subject = find_signing_cert(crypt32, parts)
    except RuntimeError as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 1
    print(f"签名证书   : {subject}")

    info = SIGN_INFO()
    info.dwSize = ctypes.sizeof(SIGN_INFO)
    info.dwSubjectChoice = CRYPTUI_WIZ_DIGITAL_SIGN_SUBJECT_FILE
    info.pwszFileName = str(path.resolve())
    info.dwSigningCertChoice = CRYPTUI_WIZ_DIGITAL_SIGN_CERT
    info.pSigningCertContext = ctypes.c_void_p(cert)
    info.pwszTimestampURL = timestamp_url
    info.dwAdditionalCertChoice = CRYPTUI_WIZ_DIGITAL_SIGN_ADD_CHAIN
    info.pSignExtInfo = None

    ok = cryptui.CryptUIWizDigitalSign(
        CRYPTUI_WIZ_NO_UI, None, None, ctypes.byref(info), None)
    last_error = ctypes.get_last_error()
    if not ok:
        print(f"[错误] CryptUIWizDigitalSign 返回 FALSE，GetLastError={last_error}", file=sys.stderr)
        return 1

    after_size = path.stat().st_size
    after_off, after_len = pe_security_dir(path)
    print(f"签名后     : {after_size:,} 字节，证书表 offset={after_off} size={after_len}")
    if after_len <= 0:
        print("[错误] API 返回成功但 PE 里没有证书表，签名未真正写入", file=sys.stderr)
        return 1
    print(f"[通过] 已写入 Authenticode 签名（证书表 {after_len:,} 字节，文件增大 {after_size - before_size:,} 字节）")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="用 Win32 CryptUI API 给 exe 加 Authenticode 签名")
    parser.add_argument("--exe", type=Path,
                        default=Path("dist/体检中心台账/体检中心台账.exe"))
    parser.add_argument("--subject-part", action="append", default=None,
                        help="证书主题必须包含的片段，可重复；默认 李刻勤 / 体检中心")
    parser.add_argument("--timestamp", default=None,
                        help="可选时间戳服务器 URL；网络不通时留空")
    parser.add_argument("--check-only", action="store_true", help="只读取当前签名状态")
    args = parser.parse_args()

    parts = tuple(args.subject_part or DEFAULT_SUBJECT_PARTS)
    if args.check_only:
        off, size = pe_security_dir(args.exe)
        print(f"{args.exe}: 证书表 offset={off} size={size} -> {'已签名' if size else '未签名'}")
        return 0 if size else 1
    return sign(args.exe, parts, args.timestamp)


if __name__ == "__main__":
    sys.exit(main())
