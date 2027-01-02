# PyInstaller spec: build the real EVE.exe (free).
#   pip install pyinstaller pywebview
#   pyinstaller eve.spec
# Output: dist/EVE.exe (one file, no console, no Python needed by user).
#
# Fixes vs the old spec (2027-01-02 packaging verification):
# - Entry point is eve_app.py (native window). The old spec built
#   eve/main.py, the CLI, with console=False: double-clicking it would
#   run one silent colony cycle and exit with no window at all.
# - collect_submodules("eve") bundles modules only reached dynamically
#   (orchestrator importlib, guardian, simulation, companion, demo,
#   evaluation...). Static analysis alone drops them from the exe.
# - webview (pywebview) is a hidden import inside eve_app.main(); list
#   it explicitly so the native window ships instead of the fallback.
# - a.datas is passed to EXE so bundled docs actually land in the exe.
import os
from PyInstaller.utils.hooks import collect_submodules

# Build SHA stamped by CI (eve/build_sha.txt, written by the Windows
# workflow from the checked-out commit); bundled so the exe can show
# version+build instead of "build unknown". Paths are relative to
# this spec file (SPECPATH), NOT the caller's cwd: invoking
# `pyinstaller path/to/eve.spec` from elsewhere used to silently skip
# the stamp (and docs) and ship an exe reporting build unknown.
# The stamp is bundled at both _MEIPASS/eve/ and _MEIPASS/ root;
# eve/build_info.py searches both. Absent locally = honest
# "build unknown", but say so loudly at build time.
_base = globals().get("SPECPATH")
if not _base:
    _base = (os.path.dirname(os.path.abspath(__file__))
             if "__file__" in globals() else ".")
_datas = [(os.path.join(_base, "docs"), "docs")]
_stamp = os.path.join(_base, "eve", "build_sha.txt")
if os.path.exists(_stamp):
    _datas.append((_stamp, "eve"))
    _datas.append((_stamp, "."))
else:
    print("WARNING: eve/build_sha.txt missing - this exe will report "
          "'build unknown'. CI stamps it before running pyinstaller.")

hiddenimports = collect_submodules("eve") + ["webview"]

a = Analysis(
    [os.path.join(_base, "eve_app.py")],
    pathex=[_base],
    binaries=[],
    datas=_datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="EVE",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
)
