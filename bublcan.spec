# PyInstaller spec: build on the target OS (Windows -> .exe,
# macOS -> .app).  pip install pyinstaller, then:
#   pyinstaller bublcan.spec
import sys

a = Analysis(
    ["player.py"],
    pathex=[],
    binaries=[],
    datas=[("icon.png", "."), ("can_bg.png", "."), ("songs", "songs")],
    hiddenimports=["osuchart", "ojnchart", "miniaudio", "common",
                   "engine", "game", "ui", "app", "pages",
                   "pages.menu", "pages.select", "pages.detail",
                   "pages.settings", "pages.gameplay",
                   "pages.learning", "pages.results", "bullettime", "playmode"],
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter.test"],
    noarchive=False,
)
pyz = PYZ(a.pure)

if sys.platform == "darwin":
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True,
              name="BublCanPlayer", console=False,
              icon="icon.png")
    coll = COLLECT(exe, a.binaries, a.datas, name="BublCanPlayer")
    app = BUNDLE(coll, name="BublCan Player.app",
                 icon="icon.png",
                 bundle_identifier="com.bublcan.player")
else:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [],
              name="BublCanPlayer", console=False,
              icon="icon.ico")
