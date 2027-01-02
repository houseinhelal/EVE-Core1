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

# Build SHA stamped by CI (eve/build_sha.txt from GITHUB_SHA); bundled
# so the exe can show version+build. Absent locally = build unknown.
_datas = [("docs", "docs")]
if os.path.exists("eve/build_sha.txt"):
    _datas.append(("eve/build_sha.txt", "eve"))

hiddenimports = collect_submodules("eve") + ["webview"]

a = Analysis(
    ["eve_app.py"],
    pathex=["."],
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
