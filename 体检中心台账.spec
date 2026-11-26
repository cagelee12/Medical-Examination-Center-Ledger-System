# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=[],
    datas=[('assets/icon.png', 'assets'),
           ('assets/ui_zh_CN.qm', 'assets'),   # 弹窗按钮中文化（Yes/No → 确认/取消）
           ('accounts_seed.json', '.')],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
# 只保留简体中文的 Qt 翻译文件。
# PySide6 自带 100 多个语言的 .qm（阿拉伯语、日语、韩语…），约 36MB，
# 而这个软件只有中文界面，全打进去纯属浪费体积。英文是 Qt 内置的，不需要 .qm。
# 注意：assets/ui_zh_CN.qm 是我们自己的按钮翻译，在 assets/ 下，不受这里影响。
def _keep(entry):
    """非 PySide6 翻译目录的资源一律保留；翻译目录里只留简体中文。

    注意：Windows 上 TOC 里的路径用反斜杠分隔（PySide6 加 translations 加文件名），
    按正斜杠写判断永远不匹配——这里先把反斜杠统一换成正斜杠再比。
    """
    dest = str(entry[0]).replace("\\", "/")
    if "PySide6/translations/" not in dest:
        return True
    return dest.endswith("_zh_CN.qm")


# 这些 .qm 由 PySide6 的 hook 挂进来，落在 binaries 和 datas 两处，都要过滤
a.binaries = [d for d in a.binaries if _keep(d)]
a.datas = [d for d in a.datas if _keep(d)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='体检中心台账',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version='packaging/version_info.txt',
    icon=['assets/icon.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='体检中心台账',
)
