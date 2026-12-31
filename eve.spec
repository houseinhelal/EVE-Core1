# PyInstaller spec: build EVE.exe free (pip install pyinstaller)
# pyinstaller eve.spec
a = Analysis(["eve/main.py"], pathex=["."], datas=[("docs", "docs")])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, name="EVE", console=False)
