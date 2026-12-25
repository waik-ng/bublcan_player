# BublCan Player — Design

Current state of the player. It plays the MyCanMusic (`.vos`) and
O2Jam (`.ojn`/`.ojm`) libraries essentially in full, plus
osu!mania (`.osu`) charts, with built-in practice tools as the
headline features: adjustable BPM (5–150%, pitch preserved) and
section replay practice (learning mode with a BAD/MISS density
histogram and a dual-anchor trim slider).

## Architecture

- **Audio clock is the source of truth.** Note positions are
  computed from the audio sample position every frame; nothing
  accumulates frame-time error. Smooth at 60–240 Hz.
- **Pre-rendered audio.** Each chart's backing track is rendered to
  PCM up front (synthesized voices for `.vos`, original samples
  for O2Jam, decoded mapset audio for osu). BPM% re-renders with
  scaled times; osu/O2Jam audio is time-stretched (WSOLA) with
  pitch preserved. Keysound clips are pre-rendered per note and
  played through a voice mixer on press.
- **Format-agnostic chart model.** `.vos` (type-2 and type-3),
  `.ojn`, and `.osu` parsers all produce the same Chart/Note
  model; lane count and audio source are abstracted.
- **Native-resolution rendering.** No letterbox scaling: the
  background fills the whole window at any size/aspect ratio
  (4K, portrait), UI components keep 1080×720 proportions and are
  redrawn scaled (fonts re-rendered at scaled size, antialiased).
  Content scale shrinks components to 50–100% while the background
  stays full-window. Window resize/fullscreen mode switches happen
  in the main loop, never in event handling.
- **Gameplay static-layer cache.** Background, lanes, and the side
  panel render once; per frame only notes, effects, combo, and
  progress redraw. Transient layers (countdown digit, held key
  caps, ghosts, hit effects, hold bubbles) never bake into the
  cache. Countdown prewarms first-hit/hold render paths, audio
  voices, and GC; GC is disabled during play.
- **Sample cache cap.** Decoded .ojm sample banks (40–180 MB per
  song) sit in an LRU capped by the Sample cache setting
  (256 MB / 512 MB / 1 GB default / 2 GB), so playing many O2Jam
  songs keeps peak memory bounded (~2 GB at the default); lowering
  the cap evicts immediately, always keeping the current song.

## Gameplay semantics

- 7 lanes = scale degrees; notes are taps or holds
  (`is_long` or duration ≥ 0.5 musical seconds).
- Covered-note filter: a same-lane head before a hold tail, or
  within 96 tt after it, is not playable but stays audible in the
  backing track. Same-lane simultaneous notes keep only the
  longest playable one.
- Judgment PERFECT/GREAT/GOOD default 40/80/140 ms, configurable.
  BAD = early hold release or overholding past the tail.
  Accuracy denominator is total judgments (hold head+tail = 2).
  Score 1,000,000 scale, weights 100/90/80, grades S–D, red AC
  badge for all-combo (MISS=0, BAD=0, completed).
- Empty press: no judgment/penalty, borrowed-pitch keysound.
  A synthesized "uh oh" plays only when a MISS/BAD ends a
  combo ≥ 50.
- Scroll is time-based (px/sec), identical across formats: same
  BPM + same scroll = same measure length on screen. Auto scroll
  mode (Settings, default constant): constant (preset scroll,
  fixed fall speed),
  proportional to effective BPM (constant measure length), or
  inverse (preset_scroll * preset_bpm / eff_bpm); floored to the
  scroll step, clamped, manual override wins.
- Displayed times are 100%-speed musical time regardless of BPM%.

## Library

- Folder browsing with Favorites/Recent virtual folders (Recent
  default on startup; empty folders hidden). Same song in two
  folders stays separate entries with separate records.
- Two-stage incremental scan (header-only quick pass, lazy detail
  fill, mtime+size cache). Search filters: level, author, BPM,
  file number (`id>`), O2Jam difficulty (`diff:`), keywords.
- O2Jam EX/NX/HX are independent entries; song numbers display
  and sort numerically. osu mapset folders are flattened into the
  parent folder.
- Legacy text decoding is scored across EUC-KR/GBK/Big5/Shift-JIS
  for `.vos`; `.ojn` titles additionally use GBK/Big5 preference
  with common-hanzi and common-Hangul checks so Chinese-server,
  Taiwan, and Korean titles all read correctly.

## Learning mode

Density + BAD/MISS histogram from the last 5 formal plays
(BPM%-independent, practice excluded, runs under 60% accuracy not
recorded). Dual-anchor trim slider with preview scrub; practice
is a single pass over the trim with no pad notes outside it,
Enter repeats. Trim persists per song.

## Packaging

PyInstaller spec (`bublcan.spec`) for Windows `.exe` / macOS
`.app`; bundled read-only assets (icon, background, demo song)
ship in the bundle, user data goes to the per-user app-data
directory. Build on the target OS. See `RELEASE.md`.
