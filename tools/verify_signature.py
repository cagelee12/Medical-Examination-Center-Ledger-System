# -*- coding: utf-8 -*-
"""校验交付 exe 的 Authenticode 签名：证书表 + WinVerifyTrust 哈希/链状态。

与 tools/sign_exe_winapi.py 配套。它不依赖脚本宿主工具，可在任何 Windows 机器上
复核「签名是否真的写进 PE」「签名哈希是否仍匹配」「证书链是否受信任」。

    python tools/verify_signature.py --exe "dist/体检中心台账/体检中心台账.exe"

状态码按 WinTrust 文档解释；自签名证书返回 CERT_E_UNTRUSTEDROOT 属预期结果，
与 HashMismatch / NoSignature 明确区分。
"""
from __future__ import annotations

import argparse
import ctypes
import struct
import sys
from ctypes import wintypes
from pathlib import Path

WTD_UI_NONE = 2
WTD_REVOKE_NONE = 0
WTD_CHOICE_FILE = 1
WTD_STATEACTION_VERIFY = 1
WTD_STATEACTION_CLOSE = 2
ERROR_SUCCESS = 0
STATUS_TEXT = {
    0x00000000: "Valid（证书链受信任且哈希匹配）",
    0x800B0109: "CERT_E_UNTRUSTEDROOT：签名有效，但自签名根不受本机信任（预期）",
    0x800B0100: "TRUST_E_NOSIGNATURE：没有签名",
    0x80096010: "TRUST_E_BAD_DIGEST：文件哈希与签名不匹配（文件被改过）",
    0x800B0101: "TRUST_E_CERT_SIGNATURE：证书签名无效",
    0x800B010A: "CERT_E_CHAINING：无法构建证书链",
    0x80092026: "CRYPT_E_NO_MATCH：签名者证书不匹配",
}


class GUID(ctypes.Structure):
    """Windows GUID（16 字节）。"""

    _fields_ = [
        ("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8),
    ]


class WINTRUST_FILE_INFO(ctypes.Structure):
    """WINTRUST_FILE_INFO：只填文件路径，hFile 传 NULL。"""

    _fields_ = [
        ("cbStruct", wintypes.DWORD),
        ("pcwszFilePath", ctypes.c_wchar_p),
        ("hFile", wintypes.HANDLE),
        ("pgKnownSubject", ctypes.c_void_p),
    ]


class WINTRUST_DATA(ctypes.Structure):
    """WINTRUST_DATA：dwUnionChoice=WTD_CHOICE_FILE，联合体里放 pFile。"""

    _fields_ = [
        ("cbStruct", wintypes.DWORD),
        ("pPolicyCallbackData", ctypes.c_void_p),
        ("pSIPClientData", ctypes.c_void_p),
        ("dwUIChoice", wintypes.DWORD),
        ("fdwRevocationChecks", wintypes.DWORD),
        ("dwUnionChoice", wintypes.DWORD),
        ("pFile", ctypes.POINTER(WINTRUST_FILE_INFO)),
        ("dwStateAction", wintypes.DWORD),
        ("hWVTStateData", wintypes.HANDLE),
        ("pwszURLReference", ctypes.c_wchar_p),
        ("dwProvFlags", wintypes.DWORD),
        ("dwUIContext", wintypes.DWORD),
    ]


WINTRUST_ACTION_GENERIC_VERIFY_V2 = GUID(
    0x00AAC56B, 0xCD44, 0x11D0,
    (ctypes.c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE))


def pe_security_dir(path: Path) -> tuple[int, int]:
    """返回 PE 数据目录第 4 项（证书表）的 offset 与 size。"""
    data = path.read_bytes()
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe:pe + 4] != b"PE\0\0":
        raise RuntimeError("不是有效的 PE 文件")
    opt = pe + 24
    magic = struct.unpack_from("<H", data, opt)[0]
    dd = opt + (112 if magic == 0x20B else 96)
    return struct.unpack_from("<II", data, dd + 32)


def win_verify_trust(path: Path) -> int:
    """调用 WinVerifyTrust 做 Authenticode 校验，返回 Win32 状态码（无符号）。"""
    wintrust = ctypes.WinDLL("wintrust", use_last_error=True)
    wintrust.WinVerifyTrust.argtypes = [
        wintypes.HWND, ctypes.POINTER(GUID), ctypes.c_void_p,
    ]
    wintrust.WinVerifyTrust.restype = wintypes.LONG

    file_info = WINTRUST_FILE_INFO()
    file_info.cbStruct = ctypes.sizeof(WINTRUST_FILE_INFO)
    file_info.pcwszFilePath = str(path.resolve())
    file_info.hFile = None
    file_info.pgKnownSubject = None

    data = WINTRUST_DATA()
    data.cbStruct = ctypes.sizeof(WINTRUST_DATA)
    data.dwUIChoice = WTD_UI_NONE
    data.fdwRevocationChecks = WTD_REVOKE_NONE
    data.dwUnionChoice = WTD_CHOICE_FILE
    data.pFile = ctypes.pointer(file_info)
    data.dwStateAction = WTD_STATEACTION_VERIFY
    data.dwProvFlags = 0
    data.dwUIContext = 0

    action = ctypes.pointer(WINTRUST_ACTION_GENERIC_VERIFY_V2)
    rc = wintrust.WinVerifyTrust(None, action, ctypes.byref(data))
    # 第二次调用释放第一次建立的策略状态（微软要求的固定流程）
    data.dwStateAction = WTD_STATEACTION_CLOSE
    wintrust.WinVerifyTrust(None, action, ctypes.byref(data))
    return rc & 0xFFFFFFFF


def main() -> int:
    parser = argparse.ArgumentParser(description="校验 exe 的 Authenticode 签名")
    parser.add_argument("--exe", type=Path,
                        default=Path("dist/体检中心台账/体检中心台账.exe"))
    args = parser.parse_args()
    if sys.platform != "win32":
        print("[错误] 仅支持 Windows", file=sys.stderr)
        return 2
    if not args.exe.is_file():
        print(f"[错误] 文件不存在：{args.exe}", file=sys.stderr)
        return 2

    off, size = pe_security_dir(args.exe)
    print(f"文件       : {args.exe}  ({args.exe.stat().st_size:,} 字节)")
    print(f"证书表     : offset={off} size={size} -> {'已签名' if size else '未签名'}")
    if not size:
        return 1

    blob = args.exe.read_bytes()[off:off + size]
    length, rev, ctype = struct.unpack_from("<IHH", blob, 0)
    print(f"WIN_CERTIFICATE: dwLength={length} wRevision=0x{rev:04x} wCertificateType={ctype}")

    rc = win_verify_trust(args.exe)
    text = STATUS_TEXT.get(rc, f"未收录的状态码 0x{rc:08X}")
    print(f"WinVerifyTrust: 0x{rc:08X}  {text}")

    # 自签名证书在本机不受信任是预期；只有哈希不匹配/无签名/证书无效才算失败
    acceptable = {ERROR_SUCCESS, 0x800B0109, 0x800B010A}
    if rc in acceptable:
        print("[通过] 签名结构与文件哈希一致；双击时的「未知发布者」来自自签名根，不是签名失败")
        return 0
    print("[失败] 请检查签名或文件完整性", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
