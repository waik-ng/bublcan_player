"""Song library, settings, scores and search for the .vos player.

Format-agnostic on purpose: a library entry is just metadata
(title/artist/level/bpm/notes/duration/density) plus a path, so a
future osu!mania loader only has to produce the same entry shape.
Lane count is carried per entry (``lanes``) rather than assumed 7.

User data lives next to the player as JSON files (settings.json,
scores.json, index_cache.json); all are excluded from release zips.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
import time

import sys

import playmode
import voschart

APP_DIR = os.path.dirname(os.path.abspath(__file__))


def resource_path(name):
    """Bundled read-only asset (icon.png, can_bg.png): inside the
    PyInstaller bundle when frozen, next to the source in dev."""
    base = getattr(sys, "_MEIPASS", APP_DIR)
    cand = os.path.join(base, name)
    if os.path.exists(cand):
        return cand
    # macOS .app: PyInstaller puts datas in Contents/Resources,
    # while _MEIPASS points at Contents/Frameworks
    alt = os.path.join(os.path.dirname(base), "Resources", name)
    if os.path.exists(alt):
        return alt
    return cand


def data_dir():
    """Writable user-data folder. Dev: next to the source (as
    always). Frozen release: per-user app data, since the install
    folder may be read-only (Program Files / .app bundle)."""
    if not getattr(sys, "frozen", False):
        return APP_DIR
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or \
            os.path.expanduser("~/.local/share")
    path = os.path.join(base, "BublCanPlayer")
    os.makedirs(path, exist_ok=True)
    return path

# Function keys live on the F-key row: letter keys sit next to the
# lane keys (W E R SPC U I O) and are too easy to mispress mid-song.
# Shift combos (not rebindable): Shift+F3/F4 offset -/+,
# Shift+F5 rescan (select) / scroll-auto reset (detail),
# Shift+F8 hitsound toggle, Shift+F12 open file.
DEFAULT_KEYS = {
    "lane0": "w", "lane1": "e", "lane2": "r", "lane3": "space",
    "lane4": "u", "lane5": "i", "lane6": "o",
    "pause": "f1", "restart": "f2",
    "scroll_down": "f3", "scroll_up": "f4",
    "favorite": "f5", "random": "f6", "learning": "f7",
    "keysound_toggle": "f8", "debug": "f9", "ghost": "f10",
    "fullscreen": "f11", "end_song": "escape", "quit": "f12",
}

# Pre-F-key defaults: a saved binding still equal to the old default
# migrates to the new F-key; a customized binding is kept as-is.
OLD_DEFAULT_KEYS = {
    "scroll_up": "up", "scroll_down": "down",
    "pause": "p", "quit": "q",
}

DEFAULT_SETTINGS = {
    "library_root": "",
    "default_speed_pct": 100,
    "preset_bpm": 200.0,
    "preset_scroll": 1.0,
    "scroll_auto_mode": "constant",  # constant/proportional/inverse
    "scroll_step": 0.25,
    "fps": 120,
    "keysound": True,
    "offset_ms": 0.0,
    "countdown": True,
    "judge_perfect_ms": 40,
    "judge_great_ms": 80,
    "judge_good_ms": 140,
    "recent_filters": [],       # recent search queries, newest first
    "last_filter": "",          # active search filter, restored
    "folder_filters": {},       # folder -> its own search filter
    "folder_recent_filters": {},  # folder -> recent-filter chips
    "folder_cursors": {},       # folder -> last cursor song path
    "last_selected_path": "",   # cursor song at exit (restore)
    "last_selected_folder": "",  # folder context of that song
    "content_scale": 1.0,       # UI content scale inside fixed window
    "frosted_opacity_pct": 50,  # glass tint strength 0-100%
                                 # (100 = original look)
    "bg_animation": True,       # slow bubble-sky background motion
    "ui_sounds": True,          # select tick + countdown beeps
    "bubble_size_pct": 120,     # hit/rising bubble size, 50-200%
    "sample_cache_mb": 1024,    # decoded .ojm sample LRU cap
    "play_mode": "normal",      # normal/mirror/random lane map
    "keys": dict(DEFAULT_KEYS),
}

RECENT_FILTERS_MAX = 20


def normalize_recent_filters(value):
    """Sanitize a saved recent-filter list: stripped non-empty
    strings, deduped case-insensitively (newest wins), capped."""
    out, seen = [], set()
    if isinstance(value, list):
        for item in value:
            if not isinstance(item, str):
                continue
            query = item.strip()
            if not query or query.casefold() in seen:
                continue
            seen.add(query.casefold())
            out.append(query)
            if len(out) >= RECENT_FILTERS_MAX:
                break
    return out


def normalize_last_filter(value):
    """Sanitize a saved active filter: stripped string or empty."""
    return value.strip() if isinstance(value, str) else ""


def set_last_filter(settings, query):
    """Remember the active search filter (empty clears it).
    Returns True if the stored value changed."""
    query = normalize_last_filter(query)
    if settings.get("last_filter") == query:
        return False
    settings["last_filter"] = query
    return True


def normalize_folder_filters(value):
    """Sanitize {folder: filter}: string keys, stripped values,
    empty filters dropped (absent = no filter)."""
    out = {}
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(k, str) and isinstance(v, str) and v.strip():
                out[k] = v.strip()
    return out


def get_folder_filter(settings, folder):
    return normalize_folder_filters(
        settings.get("folder_filters")).get(folder, "")


def set_folder_filter(settings, folder, query):
    """Remember folder's own filter; also mirrors last_filter.
    Returns True if changed."""
    query = normalize_last_filter(query)
    filters = normalize_folder_filters(settings.get("folder_filters"))
    old = filters.get(folder, "")
    if query:
        filters[folder] = query
    else:
        filters.pop(folder, None)
    settings["folder_filters"] = filters
    changed = set_last_filter(settings, query)
    return changed or old != query


def normalize_folder_cursors(value):
    """Sanitize {folder: cursor song path}: string keys/values,
    empty paths dropped (absent = no remembered cursor)."""
    out = {}
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(k, str) and isinstance(v, str) and v:
                out[k] = v
    return out


def get_folder_cursor(settings, folder):
    return normalize_folder_cursors(
        settings.get("folder_cursors")).get(folder)


def set_folder_cursor(settings, folder, path):
    """Remember folder's cursor song. Returns True if changed."""
    cursors = normalize_folder_cursors(
        settings.get("folder_cursors"))
    if cursors.get(folder) == path:
        settings["folder_cursors"] = cursors
        return False
    if path:
        cursors[folder] = path
    else:
        cursors.pop(folder, None)
    settings["folder_cursors"] = cursors
    return True


def normalize_folder_recent_filters(value):
    """Sanitize {folder: [recent queries]}: string keys, each
    list normalized, empty lists dropped (absent = no chips)."""
    out = {}
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(k, str):
                recents = normalize_recent_filters(v)
                if recents:
                    out[k] = recents
    return out


def get_folder_recent_filters(settings, folder):
    """Recent-filter chips for one folder (newest first)."""
    return normalize_folder_recent_filters(
        settings.get("folder_recent_filters")).get(folder, [])


def _set_folder_recent_filters(settings, folder, recents):
    all_recents = normalize_folder_recent_filters(
        settings.get("folder_recent_filters"))
    if recents:
        all_recents[folder] = recents
    else:
        all_recents.pop(folder, None)
    settings["folder_recent_filters"] = all_recents
    # legacy mirror: global list = Recent folder's chips
    settings["recent_filters"] = all_recents.get("@recent", [])


def push_recent_filter(settings, query, folder="@recent"):
    """Remember a confirmed search query in folder's chips
    (move-to-front, capped). Empty queries are ignored.
    Returns True if that folder's list changed."""
    query = (query or "").strip()
    if not query:
        return False
    old = get_folder_recent_filters(settings, folder)
    recents = [q for q in old if q.casefold() != query.casefold()]
    recents.insert(0, query)
    recents = recents[:RECENT_FILTERS_MAX]
    if recents == old:
        return False
    _set_folder_recent_filters(settings, folder, recents)
    return True


def remove_recent_filter(settings, query, folder="@recent"):
    """Drop one recent filter from folder's chips.
    Returns True if it was present."""
    recents = get_folder_recent_filters(settings, folder)
    kept = [q for q in recents if q != query]
    if kept == recents:
        return False
    _set_folder_recent_filters(settings, folder, kept)
    return True


SCROLL_MIN, SCROLL_MAX, SCROLL_STEP = 0.4, 3.0, 0.25
SCROLL_AUTO_MODES = ("constant", "proportional", "inverse")
SCROLL_AUTO_MODE_LABELS = {"constant": "Constant",
                           "proportional": "Proportional",
                           "inverse": "Inverse"}


def normalize_scroll_auto_mode(value):
    """Saved scroll auto mode, junk/missing -> constant."""
    return value if value in SCROLL_AUTO_MODES else "constant"


PLAY_MODES = playmode.MODES
PLAY_MODE_LABELS = playmode.LABELS
normalize_play_mode = playmode.normalize

SAMPLE_CACHE_MB_CHOICES = (256, 512, 1024, 2048)


def normalize_sample_cache_mb(value):
    """Saved sample-cache cap (MB), junk/missing -> 1024."""
    try:
        v = int(float(value))
    except Exception:
        return 1024
    return v if v in SAMPLE_CACHE_MB_CHOICES else 1024
# judgment windows (ms): sane ranges, 5 ms steps, strictly ordered
JUDGE_RANGES = {"judge_perfect_ms": (5, 100),
                "judge_great_ms": (10, 200),
                "judge_good_ms": (20, 300)}


def clamp_judge_windows(perfect, great, good):
    """Snap to 5 ms, clamp to ranges, enforce perfect<great<good."""
    vals = []
    for value, key in ((perfect, "judge_perfect_ms"),
                       (great, "judge_great_ms"),
                       (good, "judge_good_ms")):
        lo, hi = JUDGE_RANGES[key]
        try:
            v = int(round(float(value) / 5) * 5)
        except Exception:
            v = DEFAULT_SETTINGS[key]
        vals.append(max(lo, min(hi, v)))
    vals[1] = max(vals[1], vals[0] + 5)
    vals[2] = max(vals[2], vals[1] + 5)
    if vals[2] > JUDGE_RANGES["judge_good_ms"][1]:
        vals[2] = JUDGE_RANGES["judge_good_ms"][1]
        vals[1] = min(vals[1], vals[2] - 5)
        vals[0] = min(vals[0], vals[1] - 5)
    return tuple(vals)
# content scale: window stays 1080x720 (OS window resizing
# black-screens on the user's Windows); the whole 1080x720 UI is
# rendered offscreen and blitted scaled-down, centered, inside it.
CONTENT_BASE_W, CONTENT_BASE_H = 1080, 720
CONTENT_SCALE_MIN, CONTENT_SCALE_MAX = 0.5, 1.0


def clamp_content_scale(value):
    try:
        v = float(value)
    except Exception:
        v = 1.0
    return max(CONTENT_SCALE_MIN, min(CONTENT_SCALE_MAX, round(v, 4)))


BUBBLE_SIZE_MIN_PCT, BUBBLE_SIZE_MAX_PCT = 50, 200


def clamp_bubble_size_pct(value):
    """Bubble size percent: snap to 10% steps, clamp 50-200,
    junk -> 120 (the default size)."""
    try:
        v = int(round(float(value) / 10) * 10)
    except Exception:
        v = 120
    return max(BUBBLE_SIZE_MIN_PCT, min(BUBBLE_SIZE_MAX_PCT, v))


def step_content_scale(scale, steps):
    """+/-10% per step (multiplicative, so - then + returns)."""
    return clamp_content_scale(
        clamp_content_scale(scale) * (1.1 ** int(steps)))


def content_rect(scale):
    """(x, y, w, h) of the scaled content centered in the fixed
    1080x720 window."""
    scale = clamp_content_scale(scale)
    w = round(CONTENT_BASE_W * scale)
    h = round(CONTENT_BASE_H * scale)
    return ((CONTENT_BASE_W - w) // 2, (CONTENT_BASE_H - h) // 2, w, h)


def letterbox_transform(window_size):
    """(scale, offset_x, offset_y) mapping logical 1080x720
    coords to actual window pixels under pygame SCALED: the
    logical picture is scaled proportionally and centered
    (letterboxed) in the real window, whose size may differ
    from 1080x720 after a manual resize / fullscreen."""
    try:
        win_w, win_h = float(window_size[0]), float(window_size[1])
    except Exception:
        return (1.0, 0.0, 0.0)
    if win_w <= 0 or win_h <= 0:
        return (1.0, 0.0, 0.0)
    s = min(win_w / CONTENT_BASE_W, win_h / CONTENT_BASE_H)
    return (s, (win_w - CONTENT_BASE_W * s) / 2,
            (win_h - CONTENT_BASE_H * s) / 2)


def window_to_logical(pos, window_size):
    """Actual window pixels -> logical 1080x720 coords."""
    s, ox, oy = letterbox_transform(window_size)
    return ((pos[0] - ox) / s, (pos[1] - oy) / s)


def resolve_mouse_logical(pos, window_size=None, physical_pos=None,
                          mouse_pos=None):
    """Mouse pos -> logical 1080x720 coords, whichever space
    `pos` arrived in.

    pygame SCALED is documented to deliver event.pos already in
    logical coords, but in practice (manual resize / fullscreen
    toggle on Windows) clicks landed below the cursor -- i.e.
    pos arrived in actual window pixels, larger than logical
    when the window is bigger than 1080x720, so small targets
    near the top (search box, recent-filter chips) needed
    aiming above them. `physical_pos` (global mouse minus
    window position, both in SDL window coords) is ground
    truth for where the cursor is in the window: if pos matches
    it, pos is window pixels and gets letterbox-converted; if
    pos matches the converted physical pos, pos is already
    logical and is used as-is (exact click point); if it
    matches neither (stale transform), trust the physical pos.
    Without physical_pos, pos is assumed logical (old behavior).
    """
    if not window_size:
        return (pos[0], pos[1])
    win_w, win_h = window_size
    if (win_w, win_h) == (CONTENT_BASE_W, CONTENT_BASE_H):
        return (pos[0], pos[1])
    if physical_pos is None or not (
            -64 <= physical_pos[0] <= win_w + 64
            and -64 <= physical_pos[1] <= win_h + 64):
        return (pos[0], pos[1])
    logical = window_to_logical(physical_pos, window_size)

    def _close(a, b):
        return abs(a[0] - b[0]) <= 8 and abs(a[1] - b[1]) <= 8

    # pygame.mouse.get_pos() is logical under SCALED; if the
    # event pos matches it, the event is logical -- this also
    # covers DPI mismatch (window_size in device pixels while
    # physical_pos arrives in logical points, which otherwise
    # halves every click toward the top-left)
    if mouse_pos is not None and _close(pos, mouse_pos):
        return (pos[0], pos[1])

    if _close(pos, logical):
        return (pos[0], pos[1])          # already logical: exact
    if _close(pos, physical_pos):
        return window_to_logical(pos, window_size)
    return logical                       # stale transform: trust cursor


def map_content_mouse(pos, scale, window_size=None, physical_pos=None,
                      mouse_pos=None):
    """Mouse pos -> content (1080x720 UI) coords: first resolve
    window-vs-logical space (see resolve_mouse_logical), then
    undo the content_scale shrink inside the logical picture.
    Points in the margin map outside the content, so clicks
    there hit nothing."""
    pos = resolve_mouse_logical(pos, window_size, physical_pos,
                                mouse_pos=mouse_pos)
    scale = clamp_content_scale(scale)
    if scale >= 1.0:
        return (pos[0], pos[1])
    x, y, _w, _h = content_rect(scale)
    return ((pos[0] - x) / scale, (pos[1] - y) / scale)


SPEED_MIN_PCT, SPEED_MAX_PCT = 5, 150
GRADE_WEIGHTS = {"PERFECT": 1.0, "GREAT": 0.9, "GOOD": 0.8,
                 "MISS": 0.0, "BAD": 0.0}  # BAD = early hold release
DENSITY_BUCKETS = 48


def _path(name, path=None):
    return path or os.path.join(data_dir(), name)


def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, type(default)) else default
    except Exception:
        return default


def _save_json(path, data, compact=False):
    tmp = path + ".tmp"
    if compact:
        # machine-only files (scores/replay): indent=1 made
        # song-end saves cost tens of ms; dumps() is C-encoded
        text = json.dumps(data, ensure_ascii=False,
                          separators=(",", ":"))
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
    else:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)




# ------------------------------------------------------------- settings
def load_settings(path=None):
    settings = dict(DEFAULT_SETTINGS)
    settings["keys"] = dict(DEFAULT_KEYS)
    saved = _load_json(_path("settings.json", path), {})
    for key, value in saved.items():
        if key == "keys" and isinstance(value, dict):
            settings["keys"].update(value)
        elif key in settings:
            settings[key] = value
    # migrate untouched old letter/arrow defaults to the F-key row
    saved_keys = saved.get("keys") if isinstance(saved, dict) else None
    if isinstance(saved_keys, dict):
        for action, old in OLD_DEFAULT_KEYS.items():
            if saved_keys.get(action) == old:
                settings["keys"][action] = DEFAULT_KEYS[action]
    # a customized binding wins over a new action's default on the
    # same key: clear the new default instead of double-binding
    seen = {}
    order = list(saved_keys or {}) + [a for a in settings["keys"]
                                     if a not in (saved_keys or {})]
    for action in order:
        name = settings["keys"].get(action, "")
        if not name:
            continue
        if name in seen:
            settings["keys"][action] = ""
        else:
            seen[name] = action
    try:
        pct = int(round(float(settings["default_speed_pct"]) / 5) * 5)
    except Exception:
        pct = DEFAULT_SETTINGS["default_speed_pct"]
    settings["default_speed_pct"] = max(
        SPEED_MIN_PCT, min(SPEED_MAX_PCT, pct))
    try:
        step = round(float(settings["scroll_step"]) / 0.05) * 0.05
    except Exception:
        step = DEFAULT_SETTINGS["scroll_step"]
    settings["scroll_step"] = max(0.05, min(0.5, round(step, 2)))
    settings["scroll_auto_mode"] = normalize_scroll_auto_mode(
        settings.get("scroll_auto_mode"))
    settings["play_mode"] = normalize_play_mode(
        settings.get("play_mode"))
    (settings["judge_perfect_ms"], settings["judge_great_ms"],
     settings["judge_good_ms"]) = clamp_judge_windows(
        settings["judge_perfect_ms"], settings["judge_great_ms"],
        settings["judge_good_ms"])
    settings["folder_recent_filters"] = \
        normalize_folder_recent_filters(
            settings.get("folder_recent_filters"))
    if not settings["folder_recent_filters"]:
        # migrate legacy global chips to the Recent folder
        legacy = normalize_recent_filters(
            settings.get("recent_filters"))
        if legacy:
            settings["folder_recent_filters"] = {"@recent": legacy}
    settings["recent_filters"] = \
        settings["folder_recent_filters"].get("@recent", [])
    settings["last_filter"] = normalize_last_filter(
        settings.get("last_filter"))
    settings["folder_filters"] = normalize_folder_filters(
        settings.get("folder_filters"))
    settings["folder_cursors"] = normalize_folder_cursors(
        settings.get("folder_cursors"))
    for _k in ("last_selected_path", "last_selected_folder"):
        if not isinstance(settings.get(_k), str):
            settings[_k] = ""
    # migrate window_scale (OS window resize, removed: it
    # black-screened) to content_scale, capped at 100%
    if "content_scale" not in saved and "window_scale" in saved:
        settings["content_scale"] = saved["window_scale"]
    settings["content_scale"] = clamp_content_scale(
        settings.get("content_scale", 1.0))
    # migrate frosted_glass bool -> opacity percent
    if "frosted_opacity_pct" not in saved and "frosted_glass" in saved:
        settings["frosted_opacity_pct"] = \
            100 if saved["frosted_glass"] else 0
    settings.pop("frosted_glass", None)
    try:
        _fo = int(round(float(settings.get(
            "frosted_opacity_pct", 50)) / 10.0)) * 10
    except (TypeError, ValueError):
        _fo = 50
    settings["frosted_opacity_pct"] = max(0, min(100, _fo))
    settings["bg_animation"] = bool(settings.get("bg_animation", True))
    settings["ui_sounds"] = bool(settings.get("ui_sounds", True))
    settings["bubble_size_pct"] = clamp_bubble_size_pct(
        settings.get("bubble_size_pct", 120))
    settings["sample_cache_mb"] = normalize_sample_cache_mb(
        settings.get("sample_cache_mb", 1024))
    # quit must never be Esc: Esc is back / end-song only
    if settings["keys"].get("quit") in ("escape", "", None):
        settings["keys"]["quit"] = DEFAULT_KEYS["quit"]
    return settings


def save_settings(settings, path=None):
    _save_json(_path("settings.json", path), settings)


# --------------------------------------------------------------- scores
def load_scores(path=None):
    data = _load_json(_path("scores.json", path), {})
    data.setdefault("songs", {})
    data.setdefault("favorites", [])
    data.setdefault("recent", [])
    return data


def save_scores(scores, path=None):
    _save_json(_path("scores.json", path), scores, compact=True)



# ------------------------------------------------------------ replay
def last_replay_path(path=None):
    return path or os.environ.get("VOS_LAST_REPLAY") or \
        os.path.join(data_dir(), "last_replay.json")


def load_last_replay(path=None):
    data = _load_json(last_replay_path(path), {})
    if not isinstance(data, dict) or not data.get("path") or \
            not isinstance(data.get("inputs"), list):
        return None
    return data


def save_last_replay(replay, path=None):
    _save_json(last_replay_path(path), replay, compact=True)



def song_record(scores, song_key):
    # copy-on-write: earlier references keep the old dict
    songs = scores.setdefault("songs", {})
    song = dict(songs.get(song_key, {"speeds": {}}))
    songs[song_key] = song
    return song


def speed_record(scores, song_key, speed_pct, create=False):
    speeds = song_record(scores, song_key)["speeds"] if create \
        else scores["songs"].get(song_key, {}).get("speeds", {})
    if create:
        return speeds.setdefault(str(int(speed_pct)),
                                 {"scroll": None, "scores": []})
    return speeds.get(str(int(speed_pct)), {"scroll": None, "scores": []})


def step_scroll(value, steps, step=SCROLL_STEP):
    """Move scroll by whole steps (default 0.25), landing on the
    step grid. Saved off-grid values snap to the next grid point
    in the step direction; the x0.4 floor is kept as clamp bound.
    """
    import math
    value = float(value)
    for _ in range(abs(int(steps))):
        if steps > 0:
            value = (math.floor(value / step + 1e-9) + 1) \
                * step
        else:
            value = (math.ceil(value / step - 1e-9) - 1) \
                * step
        value = max(SCROLL_MIN, min(SCROLL_MAX, round(value, 2)))
    return value


def default_scroll(preset_bpm, preset_scroll, song_bpm, speed=1.0,
                   step=SCROLL_STEP, mode="constant"):
    """Auto scroll anchored to the preset, per scroll_auto_mode.

    Effective BPM = song_bpm * speed.
    - constant: preset_scroll (fixed fall speed / approach time)
    - proportional: preset_scroll * eff_bpm / preset_bpm
      (constant measure length on screen)
    - inverse: preset_scroll * preset_bpm / eff_bpm
      (higher BPM -> slower scroll)
    Rounded DOWN to the scroll step (rather slow than fast) and
    clamped to the scroll range.
    """
    mode = normalize_scroll_auto_mode(mode)
    if mode == "constant":
        value = preset_scroll
    elif not song_bpm or not preset_bpm or not speed:
        return preset_scroll
    elif mode == "inverse":
        value = preset_scroll * preset_bpm / (song_bpm * speed)
    else:
        value = preset_scroll * (song_bpm * speed) / preset_bpm
    value = math.floor(value / step + 1e-9) * step
    return max(SCROLL_MIN, min(SCROLL_MAX, round(value, 2)))


def effective_scroll(scores, song_key, speed_pct, settings, song_bpm):
    """Remembered manual scroll for (song, speed), else auto.

    Auto values are computed on the fly and never stored; only
    manual overrides land in scores (rec["scroll"] is None = auto).
    """
    rec = speed_record(scores, song_key, speed_pct)
    if rec.get("scroll") is not None:
        return rec["scroll"], False
    return default_scroll(settings["preset_bpm"],
                          settings["preset_scroll"],
                          song_bpm,
                          speed=speed_pct / 100.0,
                          step=settings.get("scroll_step",
                                            SCROLL_STEP),
                          mode=settings.get("scroll_auto_mode")), True


def _cow_speed_rec(scores, song_key, speed_pct):
    """Copy-on-write speed record: copies song/speeds/rec/board
    along the edited path and republishes."""
    songs = scores.setdefault("songs", {})
    song = dict(songs.get(song_key, {}))
    speeds = dict(song.get("speeds", {}))
    rec = dict(speeds.get(str(int(speed_pct)),
                          {"scroll": None, "scores": []}))
    rec["scores"] = list(rec.get("scores", []))
    speeds[str(int(speed_pct))] = rec
    song["speeds"] = speeds
    songs[song_key] = song
    return rec


def set_scroll_override(scores, song_key, speed_pct, scroll):
    """scroll=None resets to auto (settings scroll_auto_mode)."""
    rec = _cow_speed_rec(scores, song_key, speed_pct)
    rec["scroll"] = None if scroll is None else \
        max(SCROLL_MIN, min(SCROLL_MAX, round(scroll, 2)))


def grade_for_accuracy(acc):
    if acc is None:
        return "-"
    pct = acc * 100
    for limit, grade in ((95, "S"), (90, "A"), (80, "B"), (70, "C")):
        if pct >= limit:
            return grade
    return "D"


def normalize_counts(counts):
    """Counts dict with all five labels; legacy "BREAK" (the old
    name for an early hold release, now BAD) folds into BAD."""
    counts = counts or {}
    out = {g: int(counts.get(g, 0) or 0) for g in GRADE_WEIGHTS}
    out["BAD"] += int(counts.get("BREAK", 0) or 0)
    return out


def score_result(counts, total_notes):
    """1,000,000-scale score; unjudged notes (early end) score 0."""
    if total_notes <= 0:
        return 0, 0.0, "D"
    weighted = sum(counts.get(g, 0) * w for g, w in GRADE_WEIGHTS.items())
    acc = min(1.0, weighted / total_notes)
    return int(round(acc * 1_000_000)), acc, grade_for_accuracy(acc)


def add_score(scores, song_key, speed_pct, entry):
    """Insert into the per-speed top 10; return 1-based rank or None."""
    rec = _cow_speed_rec(scores, song_key, speed_pct)
    board = rec["scores"]
    board.append(entry)
    board.sort(key=lambda e: (-e["score"], e.get("date", "")))
    del board[10:]
    for i, e in enumerate(board):
        if e is entry:
            return i + 1
    return None


def clear_leaderboard(scores, song_key, speed_pct=None):
    song = scores["songs"].get(song_key)
    if not song:
        return 0
    removed = 0
    speeds = song.get("speeds", {})
    keys = list(speeds) if speed_pct is None else [str(speed_pct)]
    for k in keys:
        rec = speeds.get(k)
        if rec and rec.get("scores"):
            removed += len(rec["scores"])
            _cow_speed_rec(scores, song_key, int(k))["scores"] = []
    return removed


def leaderboard(scores, song_key, speed_pct):
    return list(speed_record(scores, song_key, speed_pct).get("scores", []))


def is_all_combo(entry):
    if not entry:
        return False
    counts = normalize_counts(entry.get("counts"))
    return (counts.get("MISS", 0) == 0 and counts.get("BAD", 0) == 0
            and entry.get("completion", 1) >= 0.999)


def best_overall(scores, song_key):
    best = None
    for rec in scores["songs"].get(song_key, {}).get("speeds", {}).values():
        for e in rec.get("scores", []):
            if best is None or e["score"] > best["score"]:
                best = e
    return best


def toggle_favorite(scores, song_key):
    favs = list(scores.get("favorites", []))   # copy-on-write
    if song_key in favs:
        favs.remove(song_key)
        scores["favorites"] = favs
        return False
    favs.append(song_key)
    scores["favorites"] = favs
    return True


def touch_recent(scores, song_key, limit=50):
    recent = list(scores.get("recent", []))    # copy-on-write
    if song_key in recent:
        recent.remove(song_key)
    recent.insert(0, song_key)
    del recent[limit:]
    scores["recent"] = recent


# ---------------------------------------------------------------- index
def chart_metadata(chart, path):
    """Metadata entry for one parsed chart (format-agnostic shape)."""
    user = [n for n in chart.user_notes if not n.covered]
    lanes = max((n.lane for n in chart.user_notes), default=-1) + 1
    # dominant BPM: tempo segment covering the most musical time
    segs = chart.tempo_map.segments
    bpms, main_bpm, best_span = [], chart.tempo_map.bpm, -1
    for i, (_tt, sec, sec_per_tt) in enumerate(segs):
        bpm = 60.0 / (sec_per_tt * voschart.TT_PER_QUARTER)
        bpms.append(bpm)
        end = segs[i + 1][1] if i + 1 < len(segs) else chart.duration
        if end - sec > best_span:
            best_span, main_bpm = end - sec, bpm
    density = [0] * DENSITY_BUCKETS
    if chart.duration > 0:
        for n in user:
            idx = min(DENSITY_BUCKETS - 1,
                      int(n.t / chart.duration * DENSITY_BUCKETS))
            density[idx] += 1
        bucket_sec = chart.duration / DENSITY_BUCKETS
        density = [round(c / bucket_sec, 2) for c in density]
    return {
        "path": os.path.abspath(path),
        "file_name": os.path.basename(path),
        "title": chart.title, "artist": chart.artist,
        "level": chart.level, "lanes": max(lanes, 1), "bg_path": getattr(chart, "bg_path", ""),
        "bpm_min": round(min(bpms), 1) if bpms else 0,
        "bpm_max": round(max(bpms), 1) if bpms else 0,
        "bpm_main": round(main_bpm, 1),
        "notes": len(user), "duration": round(chart.duration, 2),
        "density": density,
        "peak_nps": max(density) if density else 0,
        "detail": True,
    }


DETAIL_FIELDS = ("lanes", "bpm_min", "bpm_max", "bpm_main", "notes",
                 "duration", "density", "peak_nps")


def has_detail(entry):
    """True when detailed metadata (BPM/duration/notes/density) is
    filled. Old caches have the fields but no flag: infer from them."""
    if entry.get("detail") is not None:
        return bool(entry["detail"])
    return entry.get("bpm_main") is not None


def quick_entry(path):
    """Browse/filter metadata only (title/artist/level); detail
    fields are None/empty until fill_detail() runs on selection."""
    q = voschart.quick_metadata(path)
    return {
        "path": os.path.abspath(path),
        "file_name": os.path.basename(path),
        "title": q["title"], "artist": q["artist"],
        "level": q["level"], "source_type": q.get("source_type"), "difficulty": q.get("difficulty", ""),
        "lanes": None, "bg_path": (os.path.join(os.path.dirname(os.path.abspath(path)), q["bg"]) if q.get("bg") else ""),
        "bpm_min": None, "bpm_max": None, "bpm_main": None,
        "notes": None, "duration": None, "density": [],
        "peak_nps": None, "detail": False,
    }


def fill_detail(entry):
    """Return a NEW entry dict with detailed metadata filled by a
    full parse (input untouched, so UI threads holding the old dict
    never see a half-filled one). Caller swaps it into the index."""
    if has_detail(entry):
        return entry
    full = chart_metadata(voschart.load_chart(entry["path"]),
                          entry["path"])
    merged = dict(entry)
    merged.update(full)
    for key in ("rel", "mtime", "size", "difficulty"):
        if key in entry:
            merged[key] = entry[key]
    return merged


def densest_start(entry, window=8.0):
    """Start second of the densest ~window-second segment (preview)."""
    density = entry.get("density") or []
    duration = entry.get("duration") or 0
    if not density or duration <= window:
        return 0.0
    bucket = duration / len(density)
    span = max(1, int(window / bucket))
    best_i, best_sum = 0, -1
    running = sum(density[:span])
    for i in range(len(density) - span + 1):
        if i:
            running += density[i + span - 1] - density[i - 1]
        if running > best_sum:
            best_i, best_sum = i, running
    return max(0.0, min(best_i * bucket, duration - window))


def _effective_folder(rel):
    """Folder an entry lists under. osu mapsets live one folder
    per song; listing those as directories buries the songs, so
    .osu entries list in the mapset folder's parent instead."""
    parent = rel.rpartition(os.sep)[0]
    if rel.lower().endswith(".osu") and parent:
        parent = parent.rpartition(os.sep)[0]
    return parent


class LibraryIndex:
    """Incremental metadata index over a library root folder.

    Entries are keyed by path relative to the root and reused when
    mtime+size are unchanged, so rescanning 7k+ files only parses
    new/changed charts. ``scan`` accepts a progress callback and a
    cancel predicate so the UI can run it in a background thread.

    Performance notes (7.7k-song library): folders()/in_folder()
    are called per frame / per refresh by the select screen, so
    both are cached and only rebuilt when entries actually change
    (``_version``). The cache file is compact (no indent, derived
    fields stripped: ~3.7MB/180ms -> ~1.2MB/25ms to write) and is
    only rewritten when something changed; lazy detail fills
    debounce their save instead of rewriting the whole cache on
    every song selection.
    """

    def __init__(self, cache_path=None):
        self.cache_path = _path("index_cache.json", cache_path)
        self.root = ""
        self.entries = {}       # relpath -> metadata entry
        self.errors = {}        # relpath -> {error, mtime, size}
        # Scan/detail threads mutate entries while the UI thread
        # iterates (folders/in_folder/by_path): every mutation and
        # every snapshot happens under this lock. Entry dicts are
        # never mutated in place -- fill_detail swaps in a new dict.
        self._lock = threading.RLock()
        self._version = 0       # bumped on every entries mutation
        self._folders_cache = None      # (version, [dirs])
        self._grouped_cache = None      # (version, {folder: [entries]})
        self._by_path_cache = None      # (version, {path: entry})
        self._dirty = False     # cache file needs rewriting
        self._save_timer = None

    # v2: level is display level (stored raw + 1)
    # v3: lenient legacy-title decoding; drop cached mojibake titles
    CACHE_VERSION = 8

    @property
    def version(self):
        return self._version

    def _mutated(self):
        """Entries changed: invalidate derived caches, mark dirty.
        Caller holds the lock."""
        self._version += 1
        self._dirty = True

    def load_cache(self):
        data = _load_json(self.cache_path, {})
        with self._lock:
            self.root = data.get("root", "")
            # Older caches cannot be reused: pre-v2 stored type-2
            # raw (0-based) levels mixed with type-3 display levels,
            # and pre-v3 may store mojibake titles from strict-only
            # legacy decoding. Drop entries once -- the quick header
            # scan rebuilds in ~1s and detail refills lazily.
            self.entries = data.get("entries", {}) \
                if data.get("version") == self.CACHE_VERSION else {}
            self.errors = data.get("errors", {})
            for rel, entry in self.entries.items():
                # normalize old full-detail caches / quick entries;
                # path/file_name/rel are derived, stripped on save
                entry.setdefault("rel", rel)
                entry.setdefault("file_name", os.path.basename(rel))
                entry.setdefault("path", os.path.join(self.root, rel))
                entry["detail"] = has_detail(entry)
                for field in DETAIL_FIELDS:
                    entry.setdefault(field, [] if field == "density"
                                     else None)
            self._mutated()
            self._dirty = False
        return self

    def save_cache(self):
        with self._lock:
            # strip derived/empty fields: path, file_name and rel
            # are rebuilt from the dict key + root on load; None
            # detail fields and empty density are defaults there
            entries = {
                rel: {k: v for k, v in e.items()
                      if v is not None and v != []
                      and not k.startswith("_")
                      and k not in ("path", "file_name", "rel")}
                for rel, e in self.entries.items()}
            snapshot = {"version": self.CACHE_VERSION,
                        "root": self.root,
                        "entries": entries,
                        "errors": dict(self.errors)}
            self._dirty = False
        tmp = self.cache_path + ".tmp"
        # dumps() uses the C encoder; dump() to a file falls back
        # to the Python encoder here and costs ~5x on 7.7k entries
        text = json.dumps(snapshot, ensure_ascii=False,
                          separators=(",", ":"))
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, self.cache_path)

    def _schedule_save(self, delay=3.0):
        """State lives in memory during runtime; the cache file
        is written only on exit (flush_cache). Detail fills just
        leave the dirty flag set by _mutated()."""
        pass

    def flush_cache(self):
        """Exit-time write (only caller that touches the file)."""
        with self._lock:
            dirty = self._dirty
        if dirty:
            self.save_cache()

    def scan(self, root, progress=None, cancelled=None):
        root = os.path.abspath(root)
        with self._lock:
            if root != self.root:
                self.entries = {}
                self.root = root
                self._mutated()
            # snapshot for lock-free cache-hit checks below; the
            # scan thread is the only writer of new entries, and
            # fill_detail swaps are checked against live state
            known = dict(self.entries)
            known_errors = dict(self.errors)
        # scandir walk: rel paths built from the directory prefix
        # (no per-file relpath), stat via DirEntry
        found = []              # (rel, path, mtime, size)
        stack = [("", root)]
        while stack:
            rel_dir, dir_path = stack.pop()
            try:
                with os.scandir(dir_path) as it:
                    children = list(it)
            except OSError:
                continue
            for child in children:
                try:
                    if child.is_dir():
                        if not child.name.startswith("."):
                            stack.append((
                                os.path.join(rel_dir, child.name)
                                if rel_dir else child.name,
                                child.path))
                    elif child.name.lower().endswith((".vos", ".osu", ".ojn")):
                        st = child.stat()
                        rel = os.path.join(rel_dir, child.name) \
                            if rel_dir else child.name
                        if child.name.lower().endswith(".ojn"):
                            import ojnchart
                            for d in ojnchart.available_diffs(
                                    child.path):
                                found.append((rel + "#" + d,
                                              child.path + "#" + d,
                                              st.st_mtime, st.st_size))
                        else:
                            found.append((rel, child.path,
                                          st.st_mtime, st.st_size))
                except OSError:
                    continue
        found.sort(key=lambda item: item[0])
        seen, parsed, changed = set(), 0, False
        for i, (rel, path, mtime, size) in enumerate(found):
            if cancelled and cancelled():
                break
            seen.add(rel)
            old = known.get(rel)
            if old and old.get("mtime") == mtime \
                    and old.get("size") == size:
                continue
            bad = known_errors.get(rel)
            if bad and bad.get("mtime") == mtime \
                    and bad.get("size") == size:
                continue        # unchanged broken file: don't reparse
            try:
                # quick scan: header only (title/artist/level);
                # BPM/duration/notes/density fill lazily on select
                entry = quick_entry(path)
                entry.update(rel=rel, mtime=mtime, size=size)
                with self._lock:
                    self.entries[rel] = entry
                    self.errors.pop(rel, None)
                    # throttle version bumps: each bump makes the
                    # UI rebuild folder/group caches O(n), which
                    # made clicks lag during a big scan
                    if parsed % 200 == 0:
                        self._mutated()
            except Exception as e:      # truncated etc: skip, remember
                with self._lock:
                    self.entries.pop(rel, None)
                    self.errors[rel] = {"error": str(e),
                                        "mtime": mtime, "size": size}
                    if parsed % 200 == 0:
                        self._mutated()
            parsed += 1
            changed = True
            if progress and (i % 25 == 0 or i == len(found) - 1):
                progress(i + 1, len(found))
        with self._lock:
            stale = [rel for rel in self.entries if rel not in seen]
            for rel in stale:
                del self.entries[rel]
            if stale:
                changed = True
            if changed:
                self._mutated()
            stats = {"total": len(found), "parsed": parsed,
                     "indexed": len(self.entries),
                     "errors": len(self.errors)}
        # in-memory only during runtime; written on exit
        return stats

    def fill_detail(self, entry, save=True):
        """Lazily fill detailed metadata; swap the new dict into the
        index under lock. Returns the filled entry (the passed-in
        dict is not mutated). Persistence is debounced (see
        _schedule_save); flush_cache() writes immediately."""
        if has_detail(entry):
            return entry
        filled = fill_detail(entry)     # full parse, no lock held
        with self._lock:
            rel = filled.get("rel")
            if rel is not None and rel in self.entries and \
                    self.entries[rel].get("path") == filled.get("path"):
                self.entries[rel] = filled
                self._mutated()
        if save:
            self._schedule_save()
        return filled

    def folders(self):
        """Relative directory names under root that contain songs.
        Cached: called every frame by the select screen, and the
        naive version walks all 7.7k relpaths (~8ms) each time."""
        with self._lock:
            cache = self._folders_cache
            if cache is not None and cache[0] == self._version:
                return cache[1]
            rels = list(self.entries)
            version = self._version
        # only folders with direct songs (Favorites/Recent are
        # added by the UI regardless)
        dirs = {_effective_folder(rel) for rel in rels}
        out = sorted(dirs, key=lambda d: (d.count(os.sep), d.lower()))
        with self._lock:
            if self._version == version:
                self._folders_cache = (version, out)
        return out

    def _grouped(self):
        """{folder: [entries sorted by file number]}, cached per
        version: one O(n) grouping pass serves every folder."""
        with self._lock:
            cache = self._grouped_cache
            if cache is not None and cache[0] == self._version:
                return cache[1]
            items = list(self.entries.items())
            version = self._version
        grouped = {}
        for rel, entry in items:
            grouped.setdefault(_effective_folder(rel),
                               []).append(entry)
        for entries in grouped.values():
            entries.sort(key=number_sort_key)
        with self._lock:
            if self._version == version:
                self._grouped_cache = (version, grouped)
        return grouped

    def in_folder(self, folder):
        """Entries directly in folder ('' = library root), sorted
        by file number. Returns a copy of the cached list."""
        return list(self._grouped().get(folder, []))

    def by_path(self, path):
        path = os.path.abspath(path)
        with self._lock:
            cache = self._by_path_cache
            if cache is None or cache[0] != self._version:
                cache = (self._version,
                         {e["path"]: e for e in self.entries.values()})
                self._by_path_cache = cache
            return cache[1].get(path)


def entry_for_file(path):
    """Quick metadata for a single file outside the index (CLI /
    drag-drop); detail fills lazily like indexed entries."""
    entry = quick_entry(path)
    entry["rel"] = os.path.basename(path)
    return entry


def file_stem(entry):
    """Original song file number/name: 6033.vos -> '6033'."""
    name = entry.get("file_name") or os.path.basename(
        entry.get("path", ""))
    stem = os.path.splitext(name)[0]
    # O2Jam files are o2ma218.ojn: keep only the number
    if stem.lower().startswith("o2ma") and stem[4:].isdigit():
        return stem[4:]
    return stem


def number_sort_key(entry):
    """Numeric file numbers ascending (999 < 6033 < 10000);
    non-numeric names after, alphabetical."""
    stem = file_stem(entry)
    if stem.isdigit():
        return (0, int(stem), {"EX": 0, "NX": 1, "HX": 2}.get(entry.get("difficulty", ""), 0), stem)
    return (1, 0, {"EX": 0, "NX": 1, "HX": 2}.get(entry.get("difficulty", ""), 0), stem.lower())


# --------------------------------------------------------------- search
_TOKEN_RE = re.compile(r'(\w+)(:|=|>=|<=|>|<)(.+)$')


def _num_match(value, op, arg):
    """arg may be '5', '5-9' (range, with : or =) or a comparison."""
    try:
        if op in (":", "=") and "-" in arg[1:]:
            lo, hi = arg.split("-", 1)
            return float(lo) <= value <= float(hi)
        target = float(arg)
    except ValueError:
        return False
    return {":": value == target, "=": value == target,
            ">": value > target, ">=": value >= target,
            "<": value < target, "<=": value <= target}[op]


def match_entry(entry, query):
    """Search syntax: lv:5-9 author:zun name:dream bpm>140 id>5000 + keywords.

    Plain keywords match title/artist/file name (case-insensitive
    substring). All terms must match (AND).
    """
    for token in (query or "").split():
        m = _TOKEN_RE.match(token)
        if m:
            field, op, arg = m.group(1).lower(), m.group(2), m.group(3)
            if field in ("lv", "level"):
                if not _num_match(entry["level"], op, arg):
                    return False
                continue
            if field == "bpm":
                # detail-only field: entries not yet filled (never
                # selected) do not match bpm filters
                if entry.get("bpm_main") is None or \
                        not _num_match(entry["bpm_main"], op, arg):
                    return False
                continue
            if field in ("author", "artist"):
                if arg.lower() not in entry["artist"].lower():
                    return False
                continue
            if field in ("name", "title"):
                if arg.lower() not in entry["title"].lower():
                    return False
                continue
            if field in ("id", "no", "num"):
                stem = file_stem(entry)
                if not stem.isdigit() or \
                        not _num_match(int(stem), op, arg):
                    return False
                continue
            if field in ("diff", "difficulty"):
                if entry.get("difficulty", "").lower() != arg.lower():
                    return False
                continue
            if field in ("notes",):
                if entry.get("notes") is None or \
                        not _num_match(entry["notes"], op, arg):
                    return False
                continue
        hay = f"{entry['title']} {entry['artist']} {entry['file_name']}"
        if token.lower() not in hay.lower():
            return False
    return True


def filter_entries(entries, query):
    return [e for e in entries if match_entry(e, query)]


def lv_color(level):
    """Difficulty color bar: green -> yellow -> red -> purple."""
    stops = [(1, (90, 220, 130)), (5, (150, 230, 90)),
             (7, (255, 210, 80)), (9, (255, 130, 70)),
             (11, (255, 80, 90)), (14, (190, 120, 255))]
    if level <= stops[0][0]:
        return stops[0][1]
    for (l0, c0), (l1, c1) in zip(stops, stops[1:]):
        if level <= l1:
            f = (level - l0) / (l1 - l0)
            return tuple(int(c0[i] + (c1[i] - c0[i]) * f) for i in range(3))
    return stops[-1][1]


def make_score_entry(counts, total_notes, max_combo, scroll,
                     completion, date=None):
    score, acc, grade = score_result(counts, total_notes)
    return {
        "score": score, "accuracy": round(acc, 4), "grade": grade,
        "max_combo": max_combo, "scroll": round(scroll, 2),
        "counts": normalize_counts(counts),
        "completion": round(max(0.0, min(1.0, completion)), 3),
        "date": date or time.strftime("%Y-%m-%d %H:%M"),
    }
