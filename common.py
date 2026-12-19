"""Shared config, theme colors and debug logging."""
from __future__ import annotations
import os, time
import pygame
import library

import synth
import voschart
from voschart import is_hold as _is_hold
from voschart import load_chart

# ------------------------------------------------------------ config
LANE_KEYS = [pygame.K_w, pygame.K_e, pygame.K_r, pygame.K_SPACE,
             pygame.K_u, pygame.K_i, pygame.K_o]
LANE_LABELS = ["W", "E", "R", "SPC", "U", "I", "O"]
# O2Jam-style beam colors, three only: blue, white, gold (center)
BUILD = "2026-12-19 10:22"
# Debug logging (first-note hitch diagnosis, 2026-12-18; kept, default off).
# NOT for repo release: enabled only via BUBLCAN_DEBUG_LOG=1 env or
# --debug-log flag; default off with a single flag check overhead.
DEBUG_LOG = os.environ.get("BUBLCAN_DEBUG_LOG") == "1"
_debug_log_fh = None
_debug_t0 = time.perf_counter()
_debug_seen = set()

def dlog(msg):
    global _debug_log_fh
    if not DEBUG_LOG:
        return
    try:
        if _debug_log_fh is None:
            path = os.path.join(library.data_dir(), "debug.log")
            _debug_log_fh = open(path, "a", buffering=1)
            _debug_log_fh.write(
                f"\n=== debug log start build {BUILD} "
                f"{time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
        _debug_log_fh.write(
            f"{time.perf_counter() - _debug_t0:9.3f} {msg}\n")
    except Exception:
        pass

def dlog_once(key, msg):
    if DEBUG_LOG and key not in _debug_seen:
        _debug_seen.add(key)
        dlog(msg)

if DEBUG_LOG:
    import gc as _gc_dbg
    _gc_dbg.callbacks.append(
        lambda phase, info: dlog(
            f"gc {phase} gen={info.get('generation')} "
            f"collected={info.get('collected')} "
            f"uncollectable={info.get('uncollectable')}"))

BEAM_COLORS = [(240, 244, 255), (70, 150, 255), (240, 244, 255),
               (255, 205, 70), (240, 244, 255), (70, 150, 255),
               (240, 244, 255)]
# O2Jam square-key colors (top, bottom), same three-color scheme
KEY_COLORS = [((255, 255, 255), (198, 212, 232)),
              ((155, 218, 255), (72, 142, 242)),
              ((255, 255, 255), (198, 212, 232)),
              ((255, 244, 172), (246, 192, 72)),
              ((255, 255, 255), (198, 212, 232)),
              ((155, 218, 255), (72, 142, 242)),
              ((255, 255, 255), (198, 212, 232))]


def set_lane_keys(spec: str):
    """Set lane bindings from a 7-character string, e.g. "wer uio"
    (space character = spacebar) or "sdf jkl"."""
    if len(spec) != 7:
        raise ValueError(f"--keys needs exactly 7 characters, got {spec!r}")
    keys, labels = [], []
    for ch in spec:
        if ch == " ":
            keys.append(pygame.K_SPACE)
            labels.append("SPACE")
        else:
            keys.append(pygame.key.key_code(ch.lower()))
            labels.append(ch.upper())
    LANE_KEYS[:] = keys
    LANE_LABELS[:] = labels
JUDGE_WINDOWS = [(0.040, "PERFECT"), (0.080, "GREAT"), (0.140, "GOOD")]
MISS_WINDOW = 0.140
SPEED_MIN, SPEED_MAX, SPEED_STEP = 0.30, 1.50, 0.05
SCROLL_MIN, SCROLL_MAX, SCROLL_STEP = 0.4, 3.0, 0.25
def fmt_scroll(v):
    """x1.25 / x1.5 / x2 -- trim trailing zeros for 0.25 steps."""
    return f"{v:.2f}".rstrip("0").rstrip(".")


BASE_PX_PER_SEC = 620.0     # at scroll 1.0, 800px window height

LANE_COLORS = [(240, 244, 255), (80, 165, 255), (240, 244, 255),
               (255, 205, 70), (240, 244, 255), (80, 165, 255),
               (240, 244, 255)]   # white blue white gold white blue white
# Bright neutral pastel theme: cream/off-white base, sky/mint/
# lavender accents, slate text; pink only as a small accent
# (favorite star, density peak). The gameplay field stays soft
# dark plum so white/blue/gold notes keep high contrast.
BG = (250, 248, 242)            # cream off-white
LANE_BG = (62, 40, 70)          # soft dark plum field
LANE_BG_ALT = (52, 33, 60)
TEXT = (56, 62, 80)             # slate, readable on pastel
DIM = (102, 110, 128)           # muted slate, still >4.5:1 on cream
ACCENT = (26, 112, 164)         # sky blue, dark enough for text
WEAK = (214, 48, 72)
LIGHT_TEXT = (248, 250, 255)    # text on the dark field / status bar
LIGHT_DIM = (210, 216, 232)
PANEL = (255, 255, 255)
PANEL_PINK = (238, 248, 244)    # mint tint (name kept)
PANEL_SEL = (220, 240, 249)     # sky tint selection
PANEL_BORDER = (194, 216, 228)
PANEL_SHADOW = (212, 226, 233)
CANDY_PINK = (244, 114, 164)    # small accent only
CANDY_CYAN = (64, 164, 214)
CANDY_GOLD = (238, 168, 44)
CANDY_MINT = (64, 196, 140)
ARTIST_COLOR = (84, 102, 168)
GRADE_COLORS = {"S": (255, 170, 0), "A": (0, 210, 90),
                "B": (0, 140, 255), "C": (165, 70, 255),
                "D": (255, 70, 40)}  # vivid S/A/B/C/D, white outline
# App background style: "current" (pale wedge) or richer
# procedural variants for a more visible frosted-glass effect:
# "a" gradient + color blobs, "b" diagonal ribbons + notes,
# "c" deep blue-violet + glowing bubbles. One constant to flip;
# all are cached static layers, zero per-frame cost.
BG_STYLE = "bigcan"
