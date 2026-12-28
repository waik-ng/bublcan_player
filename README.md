# BublCan Player

A cross-platform rhythm-game player with native high-refresh-rate
support. It plays the MyCanMusic (`.vos`) and O2Jam (`.ojn`/`.ojm`)
song libraries essentially in full, plus osu!mania (`.osu`) charts.

The headline features are built-in practice tools:

- **Adjustable BPM** — slow any song down (or speed it up) from 5%
  to 150% with pitch preserved, set per song on the detail page.
- **Section replay practice** — a learning mode that charts your
  BAD/MISS density over the song, lets you trim any section with a
  dual-anchor slider, preview it, and replay just that section.

Timing is driven by the audio sample clock: note positions are
computed from the audio position every frame, so gameplay stays
smooth and in sync at 60/120/144/240 Hz. The window renders at
native resolution at any size or aspect ratio (including 4K and
portrait); the background fills the whole window while the UI keeps
its proportions, redrawn scaled with antialiased text.

## Demos

https://github.com/user-attachments/assets/c1f799d4-04da-4504-9405-174aff1b3baa

https://github.com/user-attachments/assets/01466913-9050-480b-aba7-8d3bf7265d1b

## Screenshots

<p>
  <img src="screenshots/menu.png" width="49%" alt="Main menu">
  <img src="screenshots/settings.png" width="49%" alt="Settings">
</p>
<p>
  <img src="screenshots/select.png" width="49%" alt="Song select">
  <img src="screenshots/detail.png" width="49%" alt="Song detail">
</p>
<p>
  <img src="screenshots/gameplay.png" width="49%" alt="Gameplay">
  <img src="screenshots/learning.png" width="49%" alt="Learning mode">
</p>
<p>
  <img src="screenshots/vos_6033.png" width="49%" alt="MyCanMusic 6033">
  <img src="screenshots/o2jam_v3.png" width="49%" alt="O2Jam V3">
</p>

## Supported libraries

- **MyCanMusic `.vos`** — both CAN type-2 and type-3 charts,
  including the community charts in the o2mania pack. Title/artist
  text is decoded with scored EUC-KR/GBK/Big5/Shift-JIS detection.
- **O2Jam `.ojn` + `.ojm`** — original charts with their original
  keysound samples (M30 and the older OJM/OMC sample formats),
  tempo changes, fractional measures, embedded cover art, and
  EX/NX/HX as separate library entries. Chinese-server (GBK) and
  Taiwan (Big5) titles are decoded correctly alongside Korean ones.
- **osu!mania `.osu`** — each difficulty is a library entry sharing
  the mapset audio; BPM% uses pitch-preserved time stretching.

Covered notes (same-lane heads under a hold) are filtered from
play but remain audible in the backing track.

## Song management

- Browse by folder (Favorites/Recent virtual folders; Recent is
  the default on startup), with incremental indexing and lazy
  detail loading, so libraries of thousands of songs stay fast.
- Search syntax: `lv:5-9`, `author:zun`, `bpm>140`, `id>5000`,
  `diff:hx`, plus plain keywords, combinable. Each folder remembers
  its own filter and recent-filter chips; the filter is restored
  on launch.
- F6 random within the current folder+filter (roulette animation),
  F5 favorite, audio preview of the densest 8 seconds on selection.
- Per-song, per-speed leaderboard (top 10) with S–D grades and a
  red AC badge for all-combo runs. Runs under 60% accuracy are not
  recorded. Delete clears the current speed's leaderboard,
  Shift+Delete clears all speeds.
- Scroll speed auto-defaults by mode (Settings -> Scroll auto
  mode): Constant (default, fixed fall speed), Proportional to effective
  BPM (constant measure length on screen), or Inverse (higher BPM
  scrolls slower), anchored to the scroll preset and floored to
  the scroll step — slower rather than faster;
  tempo-varying songs use their fastest BPM. Manual override wins,
  Shift+F5 on detail resets to auto.

## Gameplay

- 7 lanes (W E R Space U I O by default, rebindable); all function
  keys on the F-row (F1 pause, F2 restart, F3/F4 scroll, F5
  favorite, F6 random, F7 learning, F8 keysound, F9 debug,
  F10 ghost, F11 fullscreen, F12 quit). Esc goes back / ends the
  song, never quits.
- Keysounds on press (original samples for O2Jam, synthesized
  voices for `.vos`); empty presses play a borrowed-pitch keysound
  with no judgment or penalty.
- Judgment windows PERFECT/GREAT/GOOD default to 40/80/140 ms and
  are configurable. Score is on a 1,000,000 scale
  (PERFECT/GREAT/GOOD = 100/90/80). Early hold release and
  overholding past the tail both judge BAD.
- Play mode (Settings -> GAMEPLAY): Normal, Mirror (lanes flipped), or Random (lanes reshuffled every formal run; the learning page fixes one shuffle on entry, shared by its preview, practice and bullet time until you leave and re-enter). Keysounds follow the note; scores and learning stats record as usual, and the last-play replay reproduces the same mapping.
- Fixed 3-second countdown; first-hit/hold render paths, audio
  voices, and GC are prewarmed during it so the first notes don't
  hitch. The static gameplay layer is cached; only notes, effects,
  combo, and progress redraw per frame.

## Learning mode

- Density + BAD/MISS histogram from your last 5 formal plays
  (BPM%-independent; practice data excluded).
- Dual-anchor trim slider aligned to the chart; drag to scrub a
  preview, then practice the trimmed section in a single pass —
  Enter repeats. Trim persists per song.
- **Bullet time** (Shift+Enter or the Bullet time button): silent,
  finger-sequence-only practice of the trimmed section. Notes scroll
  normally until the GREAT window, then time dilates as they approach
  the judgment line — press the right lanes to clear each group, a
  wrong press does not advance. Holds pause when released early and
  resume when re-pressed. No scores are recorded.

## Settings

Grouped categories (lane keys, function keys, gameplay, judgment,
audio, display, library) with Tab category jumps, hold-to-move,
PageUp/PageDown, and mouse wheel. Includes default BPM speed,
scroll auto mode/preset, judgment windows, audio offset, FPS cap (120 by
default), content scale, frosted-glass opacity, background
animation, bubble size, UI sounds, and the decoded-sample cache
cap (Sample cache: 256 MB / 512 MB / 1 GB default / 2 GB; bounds
memory when playing many O2Jam songs).

A bundled demo song (`songs/demo/demo.vos`) is the default library
for new users. `--demo` runs a self-playing demonstration in a
sandbox that writes nothing to disk.

## Last-play replay

Your last formal play is recorded automatically (settings and input
timestamps). The main-menu **Replay** entry replays it with the same
judgments — handy for keeping a good run. Replay playback writes no
leaderboard or learning stats.

## Running

```bash
pip install -r requirements.txt
python player.py                 # main menu
python player.py song.vos        # open a chart's detail page
python player.py --library D:/songs
python player.py --demo
python player.py --debug-log     # optional hitch diagnostics
```

Running notes:

- Windows: `BublCanPlayer.exe`. SmartScreen may warn (unsigned):
  More info -> Run anyway.
- macOS (Apple Silicon): `BublCanPlayer-macos.zip`. Gatekeeper may
  block the unsigned app: right-click -> Open, or run
  `xattr -cr "BublCan Player.app"`.
- MacBook built-in keyboards may drop a key when all 7 default
  lane keys are pressed together (keyboard-matrix limit); rebind
  the lanes in Settings or use an external keyboard.
- A demo song is bundled in the app and is the default library
  on first launch; set Settings -> Library folder to your charts.
- User data (settings/scores/index/practice/last replay) is kept in
  memory during play and written on clean exit:
  Windows `%APPDATA%\BublCanPlayer`,
  macOS `~/Library/Application Support/BublCanPlayer/`.

## Packaging

`bublcan.spec` + `RELEASE.md` cover PyInstaller builds
(Windows `.exe`, macOS `.app`). Build on the target OS;
PyInstaller does not cross-compile.

## Song pack resources

Places to find charts to play:

- **MyCanMusic**: http://vsrg.pbworks.com/w/page/123390204/CanMusic
- **O2Mania**: https://archive.org/download/o-2mania-1.4.2/

Disclaimer: these are third-party links found online, still valid
as of December 2026, and appear to contain the main song catalogs.
We are not affiliated with them and take no responsibility for
their contents, including whether any executables in those packs
are free of malware — download and run them at your own risk.

## Acknowledgements

Format research referenced these open-source projects:

- [felixonmars/pmgmusic](https://github.com/felixonmars/pmgmusic) — `.vos` format
- [ReVanTis/VosDroid](https://github.com/ReVanTis/VosDroid) — `.vos` format
- [open2jamorg/open2jam](https://github.com/open2jamorg/open2jam) — `.ojn`/`.ojm` format and sample mapping

This player is a clean-room implementation based on our own format
notes; no code was copied from those projects.
