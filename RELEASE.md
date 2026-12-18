# Release packaging

Build on the target OS (PyInstaller does not cross-compile):

    pip install -r requirements.txt pyinstaller
    pyinstaller bublcan.spec

- Windows: `dist/BublCanPlayer.exe` (single file, icon embedded).
  Unsigned builds trigger SmartScreen ("More info -> Run anyway");
  code signing removes that.
- macOS: `dist/BublCan Player.app`. Unsigned/un-notarized builds
  need right-click -> Open on first launch; signing + notarization
  (Apple Developer account) removes that.

User data (settings/scores/index/practice stats) goes to
%APPDATA%/BublCanPlayer on Windows and
~/Library/Application Support/BublCanPlayer on macOS when frozen;
in dev it stays next to the source as before.
