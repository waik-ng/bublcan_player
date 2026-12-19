"""BublCan Player -- rhythm game chart player (Python prototype).

Cross-platform, native high-refresh rendering: the audio sample
clock is the single source of truth for song position, and note
positions are computed from it every frame, so playback stays smooth
and in sync at 60/120/144/240 Hz alike.

Features:
  * scroll speed adjustable live ([ ])
  * BPM adjustable live (, .) -- audio is re-rendered at the new
    tempo, pitch unchanged; no need to convert files for practice
  * learning mode (F7): gameplay-layout screen -- chart frozen
    at the preview playhead on the left, density + miss/bad
    histogram / dual-anchor trim slider panel on the right;
    single-shot practice from the trim start (no pad notes
    outside the trim; preview scrub shows the full chart)

Run:  python player.py [song.vos] [--speed 80] [--scroll 1.2]
      (or start without arguments for the main menu)
"""

from __future__ import annotations

import argparse
import copy
import bisect
import math
import queue
import random
import os
import sys
import threading
import time
import warnings
warnings.filterwarnings("ignore", category=DeprecationWarning)

import numpy as np
import pygame

import library
import practice
import synth
import voschart
from voschart import is_hold as _is_hold
from voschart import load_chart

# ------------------------------------------------------------ config
LANE_KEYS = [pygame.K_w, pygame.K_e, pygame.K_r, pygame.K_SPACE,
             pygame.K_u, pygame.K_i, pygame.K_o]
LANE_LABELS = ["W", "E", "R", "SPC", "U", "I", "O"]
# O2Jam-style beam colors, three only: blue, white, gold (center)
BUILD = "2026-12-19 09:42"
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


# -------------------------------------------------------- audio engine
class ClockEngine:
    """Silent fallback: position from a monotonic clock.

    Used when sounddevice/PortAudio is unavailable (and in tests).
    Same interface as SoundDeviceEngine.
    """

    def __init__(self):
        self.buf = None
        self.sr = synth.SAMPLE_RATE
        self.playing = False
        self.loop = None            # (start_sec, end_sec)
        self.loop_count = 0
        self._anchor = 0.0          # perf_counter at position _pos0
        self._pos0 = 0.0

    def set_buffer(self, buf, sr):
        self.buf = buf
        self.sr = sr
        self._pos0 = 0.0
        self.playing = False
        self.loop_count = 0

    @property
    def duration(self):
        return len(self.buf) / self.sr if self.buf is not None else 0.0

    def play(self, from_sec=0.0):
        self._pos0 = from_sec
        self._anchor = time.perf_counter()
        self.playing = True

    def pause(self):
        self._pos0 = self.position()
        self.playing = False

    def resume(self):
        self._anchor = time.perf_counter()
        self.playing = True

    def seek(self, sec):
        self._pos0 = sec
        self._anchor = time.perf_counter()

    def set_loop(self, start_sec, end_sec):
        self.loop = (start_sec, end_sec)
        self.loop_count = 0

    def clear_loop(self):
        self.loop = None

    def position(self):
        if not self.playing:
            return self._pos0
        pos = self._pos0 + (time.perf_counter() - self._anchor)
        if self.loop:
            start, end = self.loop
            if pos >= end:
                span = end - start
                wraps = int((pos - start) // span)
                self.loop_count += wraps
                pos = start + (pos - start) % span
                self._pos0 = pos
                self._anchor = time.perf_counter()
        return min(pos, self.duration)

    def play_sfx(self, buf):
        pass

    def play_voice(self, buf, voice_id):
        pass

    def stop_voice(self, voice_id):
        pass

    def clear_voices(self):
        pass

    def fade_voices(self):
        pass

    @property
    def ended(self):
        return (self.buf is not None and not self.loop
                and self.position() >= self.duration - 0.05)


class VoiceMixer:
    """Keysound/hitsound voices, shared between threads.

    The main thread adds/stops/clears voices on key events while the
    PortAudio callback mixes them. All dict/voice-field access goes
    through a lock; mixing itself runs outside the lock on a snapshot
    so the callback never blocks key handling (or vice versa) for
    more than a dict operation. The commit step re-checks identity:
    a voice replaced or cleared mid-block is not resurrected or
    deleted by the callback finishing that block, and a fade-out
    requested mid-block is preserved instead of being overwritten
    by the callback's stale copy.
    """

    MAX_VOICES = 32
    FADE_SEC = 0.03

    def __init__(self):
        self._voices = {}           # id -> [buffer, offset, fade_left]
        self._lock = threading.Lock()

    def __len__(self):
        with self._lock:
            return len(self._voices)

    def play(self, buf, voice_id):
        with self._lock:
            if voice_id not in self._voices:
                while len(self._voices) >= self.MAX_VOICES:
                    self._voices.pop(next(iter(self._voices)), None)
            self._voices[voice_id] = [buf, 0, None]

    def stop(self, voice_id, sr):
        """Fade a voice out over FADE_SEC (hold release / break)."""
        with self._lock:
            voice = self._voices.get(voice_id)
            if voice is not None and voice[2] is None:
                voice[2] = int(self.FADE_SEC * sr)

    def clear(self):
        with self._lock:
            self._voices.clear()

    def fade_all(self, sr):
        """Fade every voice out over FADE_SEC (song end)."""
        with self._lock:
            for voice in self._voices.values():
                if voice[2] is None:
                    voice[2] = int(self.FADE_SEC * sr)

    def mix(self, outdata, frames, sr):
        """Mix active voices into outdata[:frames]; soft-limit."""
        with self._lock:
            snapshot = [(vid, voice, voice[0], voice[1], voice[2])
                        for vid, voice in self._voices.items()]
        if not snapshot:
            return
        fade_total = int(self.FADE_SEC * sr)
        results = []
        for vid, voice, buf, offset, fade_left in snapshot:
            orig_fade = fade_left
            take = min(frames, len(buf) - offset)
            if fade_left is not None:
                take = min(take, fade_left)
            if take > 0:
                seg = buf[offset:offset + take]
                if fade_left is not None:
                    ramp = np.linspace(fade_left, fade_left - take,
                                       take, dtype=np.float32)
                    seg = seg * (ramp / fade_total)[:, None]
                outdata[:take] += seg
                offset += take
                if fade_left is not None:
                    fade_left -= take
            results.append((vid, voice, orig_fade, offset, fade_left))
        with self._lock:
            for vid, voice, orig_fade, offset, fade_left in results:
                if self._voices.get(vid) is not voice:
                    continue        # replaced/cleared mid-block
                if offset >= len(voice[0]) or fade_left == 0:
                    self._voices.pop(vid, None)
                elif orig_fade is None and voice[2] is not None:
                    voice[1] = offset   # keep the fade just requested
                else:
                    voice[1], voice[2] = offset, fade_left
        np.tanh(outdata, out=outdata)   # soft limit the mix


class SoundDeviceEngine:
    """Sample-counted playback via PortAudio (sounddevice).

    The frame counter advanced in the audio callback IS the song
    position, so visuals locked to it cannot drift from the audio.
    """

    def __init__(self):
        import sounddevice as sd
        self.sd = sd
        self.buf = None
        self.sr = synth.SAMPLE_RATE
        self.playing = False
        self.loop = None            # (start_frame, end_frame)
        self.loop_count = 0
        self._frame = 0
        self._stream = None
        self._mixer = VoiceMixer()
        self._sfx_counter = 0
        # Guards transport state (_frame/playing/loop/loop_count)
        # shared with the callback: without it a seek landing
        # mid-callback could be overwritten by the callback's
        # read-modify-write of _frame. Never hold it across
        # stream.stop(), which waits for the callback.
        self._lock = threading.Lock()

    def start_idle(self):
        """Open the output stream with no song buffer (preview)."""
        if self._stream is None:
            self._stream = self.sd.OutputStream(
                samplerate=self.sr, channels=2, dtype="float32",
                callback=self._callback, blocksize=512, latency="low")
            self._stream.start()

    def set_buffer(self, buf, sr):
        self.close()
        self._mixer.clear()         # no old-speed voices in new buffer
        with self._lock:
            self.buf = buf
            self.sr = sr
            self._frame = 0
            self.playing = False
            self.loop_count = 0
        self._stream = self.sd.OutputStream(
            samplerate=sr, channels=2, dtype="float32",
            callback=self._callback, blocksize=512, latency="low")
        self._stream.start()

    def close(self):
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    @property
    def duration(self):
        with self._lock:
            buf, sr = self.buf, self.sr
        return len(buf) / sr if buf is not None else 0.0

    def play_sfx(self, buf):
        self._sfx_counter -= 1
        self.play_voice(buf, self._sfx_counter)

    def play_voice(self, buf, voice_id):
        dlog_once("first_voice", f"first keysound voice {voice_id}")
        self._mixer.play(buf, voice_id)

    def stop_voice(self, voice_id):
        self._mixer.stop(voice_id, self.sr)

    def clear_voices(self):
        self._mixer.clear()

    def fade_voices(self):
        self._mixer.fade_all(self.sr)

    def _callback(self, outdata, frames, _time, _status):
        outdata[:] = 0
        with self._lock:
            sr = self.sr
            if self.playing and self.buf is not None:
                pos = 0
                while pos < frames:
                    if self.loop:
                        start, end = self.loop
                        if self._frame >= end:
                            self._frame = start
                            self.loop_count += 1
                        avail = end - self._frame
                    else:
                        avail = len(self.buf) - self._frame
                    if avail <= 0:
                        self.playing = False
                        break
                    take = min(avail, frames - pos)
                    outdata[pos:pos + take] = \
                        self.buf[self._frame:self._frame + take]
                    self._frame += take
                    pos += take
        # mix keysound voices / hitsounds on top
        self._mixer.mix(outdata, frames, sr)

    def play(self, from_sec=0.0):
        with self._lock:
            self._frame = int(from_sec * self.sr)
            self.playing = True

    def pause(self):
        with self._lock:
            self.playing = False

    def resume(self):
        with self._lock:
            self.playing = True

    def seek(self, sec):
        with self._lock:
            self._frame = int(sec * self.sr)

    def set_loop(self, start_sec, end_sec):
        with self._lock:
            self.loop = (int(start_sec * self.sr),
                         int(end_sec * self.sr))
            self.loop_count = 0

    def clear_loop(self):
        with self._lock:
            self.loop = None

    def position(self):
        with self._lock:
            return self._frame / self.sr

    @property
    def ended(self):
        return (self.buf is not None and not self.loop
                and self._frame >= len(self.buf) - self.sr // 20)


def make_engine():
    try:
        return SoundDeviceEngine(), True
    except Exception as e:
        print(f"[audio] sounddevice unavailable ({e}); "
              f"running silent clock mode. Install with: pip install sounddevice",
              file=sys.stderr)
        return ClockEngine(), False


# ---------------------------------------------------------------- game
class NoteState:
    __slots__ = ("note", "state", "grade", "voice_id")

    def __init__(self, note):
        self.note = note
        # pending | holding | hit | missed | broken | skipped | covered
        self.state = "covered" if note.covered else "pending"
        self.grade = None
        self.voice_id = None


def is_hold_note(note) -> bool:
    return _is_hold(note)


class LoadCancelled(Exception):
    """Background song load aborted (cancel / superseded)."""


class Game:
    def __init__(self, engine=None, has_audio=True):
        self.engine = engine or ClockEngine()
        self.has_audio = has_audio
        self.chart = None
        self.sections = []
        self.stats = practice.load_stats()
        self.speed = 1.0
        self.scroll = 1.0
        self.offset_ms = 0.0
        self.ghost = False
        self.mode = "empty"         # empty | play | learning | results
        self.loop_section = None
        self._render_cache = {}
        self._reset_run()
        self.events = []            # ("hit"|"miss", lane, grade) for visuals
        self.last_press = None      # (lane, nearest_dt_ms|None, wall_time)
        self.held = set()           # lanes physically held down
        self.keysound = True        # user notes sound only when hit
        self.hitsound = False       # extra click layer (H), off by
                                    # default now that keysound exists
        self._clips = {}
        self._clips_speed = None
        self._empty_clips = {}   # empty-press keysound cache (bounded)
        self._empty_voice_seq = 0
        self._uh_oh = synth.make_miss_sound()
        self.debug = False          # empty-press diagnostic overlay
        self._clicks = {g: synth.make_hitsound(g)
                        for g in ("PERFECT", "GREAT", "GOOD", "miss")}
        self.ui_sounds = True       # countdown beeps (settings)
        self._ui_beep = synth.make_ui_sound("beep")
        self._ui_go = synth.make_ui_sound("go")
        self._countdown_beeped = None  # last number beeped
        self._last_thud = 0.0
        self.learn_cursor = 0
        # redesigned learning screen state (trim in bars)
        self.learn_trim = (0, 1)    # (start_bar, end_bar)
        self.demo_auto = False      # --demo simulated play
        self.demo_sigma_ms = 60.0   # Gaussian timing noise
        self.demo_clean = False     # practice: never miss/break
        self.demo_sandbox = False
        self._demo_pressed = set()
        self.learn_anchor = 0       # active anchor: 0 start, 1 end
        self.learn_playhead_tt = 0  # preview playhead, tt units
        self.learn_plays = []       # recorded plays for histogram
        self.learn_buckets = []     # histogram columns
        self.learn_total_bars = 1
        self.learn_previewing = False
        self._learn_preview_from_tt = 0
        self._learn_preview_started = 0.0
        self._learn_preview_cache = {}
        self.learn_geom = None      # renderer-published hit geometry
        self.learn_drag = None      # "start" | "end" | "playhead"
        self._was_playing = False
        self.bpm_locked = False     # detail flow: BPM fixed in-game
        self.judge_windows = list(JUDGE_WINDOWS)  # [(sec, grade)]
        self.miss_window = MISS_WINDOW            # = GOOD window
        self.countdown_until = 0.0  # wall time when countdown ends
        self.countdown_total = 3.0
        self.chart_path = None      # path of loaded chart (replay)
        self.replay_mode = False    # playing back last_replay
        self.last_replay_data = None  # freshest formal-play replay
        # JSON state lives in memory during runtime; dirty stores
        # are written only on clean exit (App.flush_all)
        self.dirty_stores = set()
        self._replay_inputs = []    # recorded [t, lane, 1/0]
        self._replay_playback = None  # (inputs, next_index)
        self._judge_pos = None      # replay: exact recorded time
        self.on_finish = None       # callback(result_dict)
        self.on_scroll_change = None
        self.result = None          # last finished run summary
        self._finish_recorded = False
        self.message = ""
        self.message_until = 0.0

    # ---------------------------------------------------------- setup
    def _reset_run(self):
        self.note_states = []
        self.combo = 0
        self.max_combo = 0
        self.counts = {"PERFECT": 0, "GREAT": 0, "GOOD": 0,
                       "MISS": 0, "BAD": 0}
        self.last_judgment = None   # (text, dt_ms, wall_time)
        self.section_results = {}   # section idx -> [hits, misses]
        self._run_events = []       # [tt, practice.EV_*] this run
        self._miss_ptr = 0
        self._holding = []
        self._seen_loop_count = 0
        self._results_recorded = False
        self._replay_inputs = []

    @staticmethod
    def prepare(path, speed, keysound, progress=None, cancelled=None):
        """Parse + render everything a run needs. Pure: touches no
        engine/UI state, so it can run on a background thread.
        progress(stage, frac) reports; cancelled() -> raise
        LoadCancelled at the next progress tick."""
        def report(stage, frac):
            if cancelled is not None and cancelled():
                raise LoadCancelled()
            if progress is not None:
                progress(stage, frac)
        report("Parsing chart", 0.02)
        chart = load_chart(path)
        sections = practice.make_sections(chart)
        cache = {}          # template cache shared backing+clips
        report("Rendering backing", 0.08)
        buf = synth.render(
            chart, speed, include_user=not keysound, cache=cache,
            progress=lambda f: report("Rendering backing",
                                      0.08 + 0.57 * f))
        clips = {}
        if keysound:
            report("Rendering keysounds", 0.68)
            clips = synth.render_keysound_clips(
                chart, speed, cache=cache,
                progress=lambda f: report("Rendering keysounds",
                                          0.68 + 0.30 * f))
        report("Ready", 1.0)
        return {"path": path, "speed": speed, "keysound": keysound,
                "chart": chart, "sections": sections, "buf": buf,
                "clips": clips, "template_cache": cache}

    def apply_prepared(self, prep, scroll=None, autoplay=True):
        """UI thread: install a prepare() result and arm playback."""
        self.speed = prep["speed"]
        self.keysound = prep["keysound"]
        if scroll:
            self.scroll = scroll
        self.chart_path = prep["path"]
        self.replay_mode = False
        self._replay_playback = None
        self.chart = prep["chart"]
        self.sections = prep["sections"]
        self.loop_section = None
        self._render_cache = {(round(self.speed, 2), self.keysound):
                              prep["buf"]}
        self._clips = prep["clips"]
        self._clips_speed = round(self.speed, 2) if self.keysound \
            else None
        self._template_cache = prep["template_cache"]
        self._template_speed = round(self.speed, 2)
        self._reset_run()
        self.note_states = [NoteState(n) for n in self.chart.user_notes]
        self._user_times = [n.t for n in self.chart.user_notes]
        self._all_times = [n.t for n in self.chart.notes]
        # longest user note: the draw window must reach back this
        # far or a hold longer than the window vanishes mid-hold
        self._max_note_dur = max(
            (n.dur for n in self.chart.user_notes), default=0.0)
        self.engine.clear_voices()
        self.engine.set_buffer(prep["buf"], synth.SAMPLE_RATE)
        self.engine.clear_loop()
        self.result = None
        self._finish_recorded = False
        if autoplay:
            self.mode = "play"
            self.engine.play(0.0)
        else:
            self.mode = "ready"     # loaded, waiting for countdown
            self.engine.seek(0.0)
            self.engine.pause()
        covered = sum(1 for n in self.chart.user_notes if n.covered)
        msg = (f"Lv{self.chart.level} · user notes "
               f"{len(self.note_states) - covered}")
        if covered:
            msg += f"  ({covered} covered notes filtered)"
        self._say(msg)

    def load(self, path, speed=None, scroll=None, autoplay=True):
        """Synchronous load (direct/CLI use); App loads async."""
        if speed:
            self.speed = speed
        prep = self.prepare(path, self.speed, self.keysound)
        self.apply_prepared(prep, scroll=scroll, autoplay=autoplay)

    def _render(self, speed):
        key = (round(speed, 2), self.keysound)
        if getattr(self, "_template_speed", None) != round(speed, 2):
            self._template_cache = {}
            self._template_speed = round(speed, 2)
        if key not in self._render_cache:
            self._render_cache[key] = synth.render(
                self.chart, speed, include_user=not self.keysound,
                cache=self._template_cache)
        if self.keysound and self._clips_speed != round(speed, 2):
            self._clips = synth.render_keysound_clips(
                self.chart, speed, cache=self._template_cache)
            self._clips_speed = round(speed, 2)
        return self._render_cache[key]

    def toggle_keysound(self):
        if not self.chart:
            self.keysound = not self.keysound
            return
        musical = self.pos
        was_playing = self.engine.playing
        self.keysound = not self.keysound
        self.engine.clear_voices()
        buf = self._render(self.speed)
        self.engine.set_buffer(buf, synth.SAMPLE_RATE)
        self.engine.clear_loop()
        self.engine.play(musical / self.speed)
        if not was_playing:
            self.engine.pause()
        self._say("keysound ON (sound on press)" if self.keysound
                  else "keysound OFF (notes in backing)")

    def _say(self, text, seconds=3.0):
        self.message = text
        self.message_until = time.perf_counter() + seconds

    # ------------------------------------------------------- position
    @property
    def pos(self):
        """Current position in musical seconds (100% timeline).
        During replay input firing, the recorded timestamp wins so
        judgment reproduces the original run exactly instead of
        depending on frame granularity."""
        if self._judge_pos is not None:
            return self._judge_pos
        return self.engine.position() * self.speed + self.offset_ms / 1000.0

    @property
    def playing(self):
        return self.engine.playing

    # ------------------------------------------------------- controls
    def toggle_pause(self):
        if self.mode != "play":
            return
        if self.engine.playing:
            self.engine.pause()
        else:
            self.engine.resume()

    def restart(self):
        if not self.chart:
            return
        self.engine.clear_voices()
        if self.loop_section is not None:
            self.start_section_loop(self.loop_section)
            return
        self._reset_run()
        self.note_states = [NoteState(n) for n in self.chart.user_notes]
        self.result = None
        self._finish_recorded = False
        self.engine.clear_loop()
        self.mode = "play"
        self.engine.play(0.0)

    def seek(self, delta_musical):
        if not self.chart or self.loop_section is not None:
            return
        self.engine.clear_voices()
        target = max(0.0, min(self.pos + delta_musical, self.chart.duration))
        self._reset_run()
        self.note_states = [NoteState(n) for n in self.chart.user_notes]
        for ns in self.note_states:
            if ns.note.t < target - self.miss_window:
                ns.state = "skipped"
        self.mode = "play"
        self.engine.seek(target / self.speed)
        if not self.engine.playing:
            self.engine.resume()

    def set_speed(self, speed):
        if self.bpm_locked and self.mode in ("play", "countdown"):
            self._say("BPM locked in-game (set it on the song page)")
            return
        speed = max(SPEED_MIN, min(SPEED_MAX, round(speed, 2)))
        if not self.chart or speed == self.speed:
            self.speed = speed
            return
        musical = self.pos
        was_playing = self.engine.playing
        self.speed = speed
        buf = self._render(speed)
        self.engine.set_buffer(buf, synth.SAMPLE_RATE)
        self.engine.clear_loop()
        self.engine.play(musical / speed)
        if not was_playing:
            self.engine.pause()
        self._say(f"BPM {int(round(speed * 100))}%")

    def set_scroll(self, scroll):
        self.scroll = max(SCROLL_MIN, min(SCROLL_MAX, round(scroll, 2)))
        self._say(f"scroll speed x{fmt_scroll(self.scroll)}")
        if self.on_scroll_change:
            self.on_scroll_change(self.scroll)

    # ------------------------------------------------- section practice
    def _practice_bounds_musical(self, section):
        """(start, end) musical seconds for one practice pass:
        1-bar count-in lead, stop just past the trim end.
        No auto-loop: reaching the end returns to learning."""
        if section.idx < 0 and self.chart is not None:
            lead_tt = max(0, section.tt0 - practice.BAR_TT)
            start = self.chart.tempo_map.tt_to_sec(lead_tt)
            return start, section.t1 + 0.3
        lead = min(2.0, section.t0) if section.t0 > 0 else 0.0
        return section.t0 - lead, section.t1 + 0.3

    # back-compat alias (older name)
    _loop_bounds_musical = _practice_bounds_musical

    def start_section_loop(self, section):
        self.engine.clear_voices()
        self.loop_section = section
        self._reset_run()
        self.note_states = [NoteState(n) for n in self.chart.user_notes]
        for ns in self.note_states:
            if not (section.t0 <= ns.note.t < section.t1):
                ns.state = "skipped"
        self.mode = "play"
        start, _end = self._practice_bounds_musical(section)
        self.engine.clear_loop()   # single pass, never wraps
        self.engine.play(start / self.speed)
        self._say(f"Practice {section.label}  (Esc: learning mode)")

    def exit_section_loop(self):
        was_trim = (self.loop_section is not None
                    and self.loop_section.idx < 0)
        self.loop_section = None
        self.engine.clear_loop()
        self.engine.fade_voices()
        self.engine.pause()
        self.mode = "learning"
        if was_trim:
            # clear start/end: playhead parks back at trim start
            self.learn_playhead_tt = self.learn_trim_tt()[0]
        if self.chart:
            # refresh error data; trim/playhead stay where they were
            self.learn_plays = practice.recorded_plays(
                self.stats, self.chart.song_key)
            self.learn_buckets = practice.histogram(
                self.chart, self.learn_plays)
            self._clamp_playhead()

    # ------------------------------------------------ countdown/finish
    def start_countdown(self, seconds=3.0):
        """Fixed-length 3-2-1 before the song starts."""
        if not self.chart:
            return
        self._reset_run()
        self.note_states = [NoteState(n) for n in self.chart.user_notes]
        self.result = None
        self._finish_recorded = False
        self.engine.clear_loop()
        self.engine.clear_voices()
        self.engine.seek(0.0)
        self.engine.pause()
        if seconds and seconds > 0:
            self.mode = "countdown"
            self.countdown_total = float(seconds)
            self.countdown_until = time.perf_counter() + seconds
            self._countdown_beeped = math.ceil(seconds)
            self._play_ui(self._ui_beep)
        else:
            self.mode = "play"
            self.engine.play(0.0)

    def _play_ui(self, buf):
        # through the voice mixer: works keysound on or off;
        # ClockEngine (silent fallback) play_sfx is a no-op
        if self.ui_sounds:
            self.engine.play_sfx(buf)

    def countdown_left(self):
        return max(0.0, self.countdown_until - time.perf_counter())

    def cancel_countdown(self):
        self._countdown_beeped = None
        self.mode = "ready"
        self.engine.pause()
        self.engine.seek(0.0)

    @property
    def total_notes(self):
        """Max judged count: a hold is judged twice (head + tail),
        so it contributes 2; taps contribute 1. Covered notes are
        never judged. This keeps results accuracy (weighted/total)
        on the same denominator as in-play accuracy
        (weighted/judged) once every note is resolved."""
        return sum(2 if is_hold_note(ns.note) else 1
                   for ns in self.note_states
                   if ns.state != "covered" and self._active(ns.note))

    def _flush_unresolved(self):
        """Natural finish: resolve everything still open so judged
        == total_notes and results accuracy does not jump from the
        final in-play accuracy. Holding holds get their tail
        judgment; pending/skipped notes become MISS (a hold counts
        head+tail = 2 misses, matching a missed hold head)."""
        for ns in list(self._holding):
            tail = self.note_tail_time(ns.note)
            dt = (self.pos - tail) / self.speed
            if ns.note.lane in self.held or dt >= -self.miss_window:
                # held to the end (tail may run past the audio) or
                # released within the window: tail grade, GOOD if
                # held through
                self._finish_hold(ns, self._tail_grade(dt), dt * 1000)
            else:
                self._finish_hold(ns, None, dt * 1000)
        self._holding = []
        for ns in self.note_states:
            if ns.state in ("pending", "skipped"):
                ns.state = "missed"
                n_miss = 2 if is_hold_note(ns.note) else 1
                self.counts["MISS"] += n_miss
                self.combo = 0
                self._record(ns.note, False, n_miss)

    def finish_run(self, early=False):
        """End the run -> results; record once (early ends count)."""
        if not self.chart or self._finish_recorded:
            self.mode = "results"
            return self.result
        self._finish_recorded = True
        if not early:
            self._flush_unresolved()
        self.engine.pause()
        # cut leftover keysound/uh-oh tail with a 30ms fade so
        # results don't ring over the previous song (user report)
        self.engine.fade_voices()
        _stats_dirty = False
        if not self.replay_mode:
            _stats_dirty = self._flush_section_results(save=False)
        _acc_entry = library.make_score_entry(
            self.counts, self.total_notes, self.max_combo,
            self.scroll, 1.0)
        _record = _acc_entry["accuracy"] >= 0.60
        if _record and self.loop_section is None and self._run_events \
                and not self.replay_mode:
            practice.record_play(
                self.stats, self.chart.song_key, self._run_events,
                speed_pct=int(round(self.speed * 100)))
            _stats_dirty = True
        if _stats_dirty and not self.demo_sandbox:
            self.dirty_stores.add("stats")
        # completion is judged/total judgments, not pos/duration:
        # Esc-ending in the tail after the last note (common habit)
        # still counts as complete (and AC-eligible), while a
        # mid-song Esc leaves unjudged notes -> completion < 1.
        _total = self.total_notes
        completion = (min(1.0, sum(self.counts.values()) / _total)
                      if _total else 1.0)
        entry = library.make_score_entry(
            self.counts, self.total_notes, self.max_combo,
            self.scroll, completion)
        self.result = dict(entry, early=early,
                           speed_pct=int(round(self.speed * 100)),
                           total_notes=self.total_notes, rank=None,
                           replay=self.replay_mode)
        # last-play replay: formal runs only (early Esc end keeps
        # whatever was played); replay playback never overwrites
        self.last_replay_data = None
        if (not self.replay_mode and not self.demo_auto
                and not self.demo_sandbox
                and self.loop_section is None and self.chart_path):
            self.last_replay_data = self.replay_data()
            self.dirty_stores.add("replay")
        self.mode = "results"
        if self.on_finish:
            self.on_finish(self.result)
        return self.result

    # ------------------------------------------------------- learning
    def enter_learning(self):
        if not self.chart:
            return
        self._was_playing = self.engine.playing
        self.engine.pause()
        self.stop_learn_preview()
        self.mode = "learning"
        self.learn_total_bars = practice.chart_total_bars(self.chart)
        self.learn_plays = practice.recorded_plays(
            self.stats, self.chart.song_key)
        self.learn_buckets = practice.histogram(
            self.chart, self.learn_plays)
        trim = practice.saved_trim(self.stats, self.chart.song_key,
                                   self.learn_total_bars)
        if trim is None:
            trim = practice.default_trim(self.chart, self.learn_plays)
        self.learn_trim = trim
        self.learn_anchor = 0
        self.learn_playhead_tt = trim[0] * practice.BAR_TT
        self.learn_drag = None
        # keep the old weak-section cursor meaningful for compat
        weak = practice.weak_sections(self.stats, self.chart.song_key,
                                      self.sections)
        playable = [s for s in self.sections if s.user_count > 0]
        if weak and playable:
            self.learn_cursor = playable.index(weak[0])

    def exit_learning(self):
        self.stop_learn_preview()
        self._persist_trim()
        self.mode = "play"
        if self._was_playing:
            self.engine.resume()

    def playable_sections(self):
        return [s for s in self.sections if s.user_count > 0]

    def _persist_trim(self):
        if not self.chart:
            return
        practice.save_trim(self.stats, self.chart.song_key,
                           *self.learn_trim)
        if not self.demo_sandbox:
            self.dirty_stores.add("stats")

    @property
    def learn_preview_pos(self):
        """Preview playhead position, musical seconds. The left
        field renders the chart frozen here while scrubbing, and
        scrolling from here while preview audio plays."""
        if not self.chart:
            return 0.0
        return self.chart.tempo_map.tt_to_sec(self.learn_playhead_tt)

    def learn_trim_tt(self):
        start, end = self.learn_trim
        return start * practice.BAR_TT, end * practice.BAR_TT

    def learn_trim_times(self):
        tt0, tt1 = self.learn_trim_tt()
        tm = self.chart.tempo_map
        return tm.tt_to_sec(tt0), tm.tt_to_sec(tt1)

    def learn_stats(self):
        return practice.trim_stats(self.chart, self.learn_plays,
                                   *self.learn_trim)

    def _clamp_playhead(self):
        tt0, tt1 = self.learn_trim_tt()
        self.learn_playhead_tt = max(tt0, min(self.learn_playhead_tt,
                                              tt1))

    def move_learn_anchor(self, delta_bars, anchor=None):
        """Keyboard anchor adjust: whole bars, min range 1 bar."""
        self.stop_learn_preview()
        if anchor is None:
            anchor = self.learn_anchor
        self.learn_trim = practice.move_trim_anchor(
            *self.learn_trim, anchor, delta_bars,
            self.learn_total_bars)
        self._clamp_playhead()
        self._persist_trim()

    def set_learn_anchor_bar(self, anchor, bar):
        """Mouse anchor drag: snap to the nearest bar line."""
        self.stop_learn_preview()
        self.learn_anchor = anchor
        self.learn_trim = practice.set_trim_anchor(
            *self.learn_trim, anchor, int(round(bar)),
            self.learn_total_bars)
        self._clamp_playhead()

    def set_learn_playhead_tt(self, tt):
        self.stop_learn_preview()
        self.learn_playhead_tt = int(tt)
        self._clamp_playhead()

    # preview: scrub-locate only; practice starts at trim start
    def toggle_learn_preview(self):
        if self.learn_previewing:
            self.stop_learn_preview()
        else:
            self.start_learn_preview()

    def start_learn_preview(self):
        if not self.chart or self.mode != "learning":
            return
        _tt0, tt1 = self.learn_trim_tt()
        if self.learn_playhead_tt >= tt1:
            self.learn_playhead_tt = self.learn_trim_tt()[0]
        tm = self.chart.tempo_map
        start_sec = tm.tt_to_sec(self.learn_playhead_tt)
        end_sec = tm.tt_to_sec(tt1)
        key = (self.learn_playhead_tt, tt1, round(self.speed, 2))
        buf = self._learn_preview_cache.get(key)
        if buf is None:
            buf = synth.render(
                self.chart, self.speed, include_user=True,
                start_sec=start_sec, end_sec=end_sec,
                cache=getattr(self, "_template_cache", None))
            if len(self._learn_preview_cache) > 8:
                self._learn_preview_cache.clear()
            self._learn_preview_cache[key] = buf
        self.engine.play_voice(buf, "learn_preview")
        self.learn_previewing = True
        self._learn_preview_from_tt = self.learn_playhead_tt
        self._learn_preview_started = time.perf_counter()

    def stop_learn_preview(self):
        if getattr(self, "learn_previewing", False):
            self.learn_previewing = False
            try:
                self.engine.stop_voice("learn_preview")
            except Exception:
                pass

    def _update_learning(self):
        """Advance the preview playhead; stop at the trim end."""
        if not self.learn_previewing:
            return
        tm = self.chart.tempo_map
        from_sec = tm.tt_to_sec(self._learn_preview_from_tt)
        elapsed = (time.perf_counter()
                   - self._learn_preview_started) * self.speed
        _tt0, tt1 = self.learn_trim_tt()
        if from_sec + elapsed >= tm.tt_to_sec(tt1):
            self.learn_playhead_tt = tt1
            self.stop_learn_preview()
            return
        # invert tempo map approximately via tt/sec ratio locally:
        # binary search on tt (tempo maps are monotonic)
        target = from_sec + elapsed
        lo, hi = self._learn_preview_from_tt, tt1
        for _ in range(24):
            mid = (lo + hi) // 2
            if tm.tt_to_sec(mid) < target:
                lo = mid
            else:
                hi = mid
        self.learn_playhead_tt = lo

    def start_trim_loop(self):
        """Single-shot practice over the trim window, from the
        trim start to the trim end, then back to learning edit
        (preview playhead is only for locating the window)."""
        if not self.chart:
            return
        self.stop_learn_preview()
        self._persist_trim()
        self.learn_playhead_tt = self.learn_trim_tt()[0]
        start_bar, end_bar = self.learn_trim
        tt0, tt1 = self.learn_trim_tt()
        t0, t1 = self.learn_trim_times()
        section = practice.Section(
            idx=-1, tt0=tt0, tt1=tt1, t0=t0, t1=t1,
            user_count=sum(1 for n in self.chart.notes
                           if n.is_user and not n.covered
                           and tt0 <= n.tt < tt1))
        section.label_override = (f"Trim bar {start_bar + 1}-{end_bar}  "
                         f"{practice.fmt_time(t0)}-"
                         f"{practice.fmt_time(t1)}")
        self.start_section_loop(section)

    # ------------------------------------------------------- judgment
    def _active(self, note):
        """Judged in the current run: during practice only notes
        whose head is inside [trim_start, trim_end).  A hold that
        started before the trim is not judged (or drawn); pad
        notes before/after the window do not exist in practice."""
        if self.loop_section is None:
            return True
        return self.loop_section.t0 <= note.t < self.loop_section.t1

    def note_tail_time(self, note):
        """Effective hold tail: a hold starting inside the trim
        but extending past its end is clipped at the trim end --
        drawn to there and tail-judged there."""
        tail = note.t + note.dur
        if self.loop_section is not None and self._active(note):
            tail = min(tail, self.loop_section.t1)
        return tail

    def set_judge_windows_ms(self, perfect, great, good):
        p, g, gd = library.clamp_judge_windows(perfect, great, good)
        self.judge_windows = [(p / 1000, "PERFECT"),
                              (g / 1000, "GREAT"),
                              (gd / 1000, "GOOD")]
        self.miss_window = gd / 1000
        return p, g, gd

    def _tail_grade(self, dt):
        """Grade a long-note release dt seconds from the tail.

        Releasing after tail + window means the player held through:
        BAD (None), same as releasing too early.
        """
        for w, g in self.judge_windows:
            if abs(dt) <= w:
                return g
        return None

    def key_up(self, lane):
        self.held.discard(lane)
        if self.mode != "play" or not self.chart:
            return
        self._record_input(lane, False)
        pos = self.pos
        for ns in list(self._holding):
            if ns.note.lane != lane:
                continue
            self._holding.remove(ns)
            tail = self.note_tail_time(ns.note)
            dt = (pos - tail) / self.speed
            if dt >= -self.miss_window:
                self._finish_hold(ns, self._tail_grade(dt), dt * 1000)
            else:
                self._finish_hold(ns, None, dt * 1000)

    def _play_miss_sound(self, combo_before=0):
        """MISS/BAD feedback, shared throttle for both paths.

        The uh-oh wav is 0.53 s, so it plays on one fixed voice id:
        a new miss retriggers it from the start instead of stacking
        up to ~6 overlapping copies (90 ms throttle) that mush
        together and can clip over the backing. With keysound off
        but the extra hitsound on, fall back to the miss click --
        BAD used to be silent in that combination.
        """
        if not (self.keysound or self.hitsound):
            return
        now = time.perf_counter()
        if now - self._last_thud <= 0.09:
            return
        self._last_thud = now
        if self.keysound and combo_before >= 50:
            # uh oh only when a 50+ combo breaks
            self.engine.play_voice(self._uh_oh, "uh_oh")
        elif self.hitsound:
            self.engine.play_sfx(self._clicks["miss"])

    def _finish_hold(self, ns, grade, dt_ms):
        """grade None = released too early (BAD)."""
        if ns.voice_id is not None:
            self.engine.stop_voice(ns.voice_id)
            ns.voice_id = None
        if grade is None:
            ns.state = "broken"
            self.counts["BAD"] += 1
            combo_before, self.combo = self.combo, 0
            self.last_judgment = ("BAD", 0, time.perf_counter())
            self.events.append(("miss", ns.note.lane, "MISS"))
            self._play_miss_sound(combo_before)
            self._record(ns.note, False, grade="BAD")
        else:
            ns.state = "hit"
            self.counts[grade] += 1
            self.combo += 1
            self.max_combo = max(self.max_combo, self.combo)
            self.last_judgment = (grade, dt_ms, time.perf_counter())
            self.events.append(("hit", ns.note.lane, grade, None))
            if self.hitsound:
                self.engine.play_sfx(self._clicks[grade])
            self._record(ns.note, True, grade=grade)

    _EV_BY_GRADE = {"PERFECT": practice.EV_PERFECT,
                    "GREAT": practice.EV_GREAT,
                    "GOOD": practice.EV_GOOD,
                    "BAD": practice.EV_BAD, "MISS": practice.EV_MISS}

    def _record(self, note, hit, count=1, grade=None):
        # count=2 for a missed hold head: head+tail both missed,
        # matching score counts / total judged denominator
        idx = practice.section_index_for(self.sections, note.t)
        entry = self.section_results.setdefault(idx, [0, 0])
        entry[0 if hit else 1] += count
        # judgment events for the learning histogram (tt = speed-
        # agnostic); practice passes don't pollute the last-5
        if self.loop_section is None:
            code = self._EV_BY_GRADE.get(
                grade, practice.EV_GOOD if hit else practice.EV_MISS)
            for _ in range(count):
                self._run_events.append([note.tt, code])

    # C major scale degrees for lanes with no chart note to borrow
    _EMPTY_SCALE = (60, 62, 64, 65, 67, 69, 71)

    def _empty_press_sound(self, lane, pos):
        """Empty press: no judgment (original VOS doesn't judge),
        but the key still sounds. Borrow pitch/instrument from the
        nearest user note in this lane within 4 musical seconds,
        else the most recent past note in the lane, else a default
        piano scale pitch. Clip truncated to 0.6 s with fade and
        played at 70% of hit keysound volume."""
        if not self.keysound:
            return
        nearest = None      # (abs_dt, note) within window
        recent = None       # latest note at/before pos
        for ns in self.note_states:
            note = ns.note
            if note.lane != lane or note.covered \
                    or not self._active(note):
                continue
            dt = note.t - pos
            if abs(dt) <= 4.0 and (nearest is None
                                   or abs(dt) < nearest[0]):
                nearest = (abs(dt), note)
            if dt <= 0 and (recent is None or note.t > recent.t):
                recent = note
        src = nearest[1] if nearest else recent
        if src is not None:
            key = id(src)
            clip = self._empty_clips.get(key)
            if clip is None:
                base = self._clips.get(id(src))
                if base is None:
                    base = synth.make_note_clip(src.pitch, src.program,
                                                src.vol)
                clip = self._shorten_clip(base)
                self._cache_empty_clip(key, clip)
        else:
            key = ("scale", lane)
            clip = self._empty_clips.get(key)
            if clip is None:
                pitch = self._EMPTY_SCALE[lane % len(self._EMPTY_SCALE)]
                clip = self._shorten_clip(
                    synth.make_note_clip(pitch, 0, 100))
                self._cache_empty_clip(key, clip)
        self._empty_voice_seq += 1
        self.engine.play_voice(
            clip, ("empty", lane, self._empty_voice_seq))

    @staticmethod
    def _shorten_clip(base, max_sec=0.6):
        """70% volume, max 0.6 s, 30 ms fade-out (no click)."""
        n = min(len(base), int(max_sec * synth.SAMPLE_RATE))
        clip = (base[:n] * np.float32(0.7)).copy()
        fade = min(n, int(0.03 * synth.SAMPLE_RATE))
        if fade:
            clip[-fade:] *= np.linspace(
                1.0, 0.0, fade, dtype=np.float32)[:, None]
        return clip

    def _cache_empty_clip(self, key, clip):
        self._empty_clips[key] = clip
        while len(self._empty_clips) > 64:
            self._empty_clips.pop(next(iter(self._empty_clips)))

    # -------------------------------------------------------- replay
    def _recording_replay(self):
        """Formal play only: not practice/preview/demo/replay."""
        return (self.mode == "play" and self.chart is not None
                and self.loop_section is None
                and not self.demo_auto and not self.demo_sandbox
                and not self.replay_mode and self.engine.playing)

    def _record_input(self, lane, pressed):
        if self._recording_replay():
            self._replay_inputs.append(
                [round(self.pos, 4), int(lane), 1 if pressed else 0])

    def replay_data(self):
        return {
            "version": 1,
            "path": self.chart_path,
            "title": self.chart.title if self.chart else "",
            "speed_pct": int(round(self.speed * 100)),
            "scroll": self.scroll,
            "keysound": bool(self.keysound),
            "offset_ms": self.offset_ms,
            "judge_ms": [round(w * 1000) for w, _g
                         in self.judge_windows],
            "inputs": list(self._replay_inputs),
        }

    def start_replay_playback(self, replay):
        """Arm recorded inputs; update() feeds them through the
        normal press/release path at their musical times."""
        inputs = sorted(
            ([float(t), int(lane), int(down)]
             for t, lane, down in replay.get("inputs", [])),
            key=lambda e: e[0])
        self.replay_mode = True
        self._replay_playback = [inputs, 0]
        self._say(f"Replay: {replay.get('title', '')}  "
                  f"(Esc: back to menu)")

    def stop_replay_playback(self):
        self.replay_mode = False
        self._replay_playback = None
        self.held.clear()

    def _replay_autoplay(self, pos):
        inputs, idx = self._replay_playback
        while idx < len(inputs) and inputs[idx][0] <= pos:
            t, lane, down = inputs[idx]
            idx += 1
            # judge at the recorded musical time, not frame pos:
            # frame-granular firing shifted PERFECT/GREAT counts
            self._judge_pos = t
            try:
                if down:
                    self.held.add(lane)
                    self.press_lane(lane)
                else:
                    self.key_up(lane)
            finally:
                self._judge_pos = None
        self._replay_playback[1] = idx

    def press_lane(self, lane):
        if self.mode != "play" or not self.chart:
            return
        dlog_once("first_press",
                  f"first press lane={lane} pos={self.pos:.3f}")
        self._record_input(lane, True)
        pos = self.pos
        best, best_dt = None, None
        # search pending notes near pos in this lane
        i = bisect.bisect_left(self._user_times, pos - self.miss_window * self.speed - 0.05)
        while i < len(self.note_states):
            ns = self.note_states[i]
            if ns.note.t > pos + self.miss_window * self.speed + 0.05:
                break
            if (ns.state == "pending" and ns.note.lane == lane
                    and self._active(ns.note)):
                dt = (ns.note.t - pos) / self.speed
                if best_dt is None or abs(dt) < abs(best_dt):
                    best, best_dt = ns, dt
            i += 1
        if best is None or abs(best_dt) > self.miss_window:
            nearest = None
            i = bisect.bisect_left(self._user_times, pos - 1.0 * self.speed)
            while i < len(self.note_states):
                ns = self.note_states[i]
                if ns.note.t > pos + 1.0 * self.speed:
                    break
                if (ns.state == "pending" and ns.note.lane == lane
                        and self._active(ns.note)):
                    dt_ms = (ns.note.t - pos) / self.speed * 1000
                    if nearest is None or abs(dt_ms) < abs(nearest):
                        nearest = dt_ms
                i += 1
            self.last_press = (lane, nearest, time.perf_counter())
            self._empty_press_sound(lane, pos)
            return
        self.last_press = None
        grade = next(g for w, g in self.judge_windows
                     if abs(best_dt) <= w)
        best.grade = grade
        if is_hold_note(best.note):
            best.state = "holding"
            self._holding.append(best)
        else:
            best.state = "hit"
        if self.keysound:
            clip = self._clips.get(id(best.note))
            if clip is not None:
                best.voice_id = id(best)
                self.engine.play_voice(clip, best.voice_id)
        if self.hitsound:
            self.engine.play_sfx(self._clicks[grade])
        self.counts[grade] += 1
        self.combo += 1
        self.max_combo = max(self.max_combo, self.combo)
        self.last_judgment = (grade, best_dt * 1000, time.perf_counter())
        self.events.append(("hit", lane, grade, best.note))
        self._record(best.note, True, grade=grade)

    def _demo_autoplay(self, pos):
        """Simulated play for --demo: each press/release offset
        is Gaussian noise (sigma demo_sigma_ms, seeded per note
        so runs are reproducible). Big offsets miss naturally."""
        import random
        # pos/note times are musical seconds, but judgment dt is
        # real seconds (musical / speed): scale the noise by
        # speed so sigma stays in judged ms at any BPM speed
        # (at 50%, unscaled sigma=25ms acted like 50ms and the
        # learning practice missed a note)
        sigma = self.demo_sigma_ms / 1000.0 * self.speed
        for i, ns in enumerate(self.note_states):
            if ns.state != "pending":
                continue
            offset = random.Random(i * 7919).gauss(0, sigma)
            if self.demo_clean:
                limit = (self.miss_window - 0.010) * self.speed
                offset = max(-limit, min(limit, offset))
            if ns.note.t + offset > pos:
                continue
            self.held.add(ns.note.lane)   # key_down normally does
            self.press_lane(ns.note.lane)
            self._demo_pressed.add(i)
        for i in list(self._demo_pressed):
            ns = self.note_states[i]
            tail = self.note_tail_time(ns.note)
            offset = random.Random(i * 104729).gauss(0, sigma)
            head_offset = random.Random(i * 7919).gauss(0, sigma)
            if self.demo_clean or \
                    abs(head_offset) <= 0.080 * self.speed:
                # a hold started PERFECT/GREAT never breaks:
                # clamp release inside the GOOD window
                limit = (self.miss_window - 0.010) * self.speed
                offset = max(-limit, min(limit, offset))
            if not is_hold_note(ns.note) or pos >= tail + offset:
                self._demo_pressed.discard(i)
                # don't lift the lane while another demo hold in
                # the same lane is still being held (a tap during
                # a hold used to break the hold)
                still_holding = any(
                    is_hold_note(self.note_states[j].note)
                    and self.note_states[j].note.lane == ns.note.lane
                    for j in self._demo_pressed)
                if not still_holding:
                    self.key_up(ns.note.lane)

    def update(self):
        if self.mode == "countdown":
            left = self.countdown_left()
            if left <= 0:
                self.mode = "play"
                self._countdown_beeped = None
                self.engine.play(0.0)
                self._play_ui(self._ui_go)
            else:
                n = math.ceil(left)
                if n != self._countdown_beeped and n >= 1:
                    self._countdown_beeped = n
                    self._play_ui(self._ui_beep)
            return
        if self.mode == "learning" and self.chart:
            self._update_learning()
            return
        if self.mode != "play" or not self.chart:
            return
        pos = self.pos
        if self.replay_mode and self._replay_playback is not None:
            self._replay_autoplay(pos)
        if self.demo_auto:
            self._demo_autoplay(pos)
        if self.loop_section is not None \
                and self.loop_section.idx < 0:
            # learning panel stays up during practice; its
            # playhead tracks position (clamped to trim, so the
            # 1-bar count-in parks it at the trim start)
            tt = self.chart.tempo_map.sec_to_tt(max(0.0, pos))
            tt0, tt1 = self.learn_trim_tt()
            self.learn_playhead_tt = int(max(tt0, min(tt, tt1)))
        # long-note holds: tail is judged on release timing; holding
        # through tail + window is BAD (overhold, user decision)
        if self._holding:
            still = []
            for ns in self._holding:
                tail = self.note_tail_time(ns.note)
                if pos >= tail + self.miss_window * self.speed:
                    self._finish_hold(ns, None, self.miss_window * 1000)
                elif ns.note.lane not in self.held:
                    # released without key_up resolving (e.g. focus loss)
                    dt = (pos - tail) / self.speed
                    if dt >= -self.miss_window:
                        self._finish_hold(ns, self._tail_grade(dt),
                                          dt * 1000)
                    else:
                        self._finish_hold(ns, None, dt * 1000)
                else:
                    still.append(ns)
            self._holding = still
        # miss sweep (notes are time-sorted)
        while self._miss_ptr < len(self.note_states):
            ns = self.note_states[self._miss_ptr]
            if ns.note.t + self.miss_window * self.speed >= pos:
                break
            if ns.state == "pending" and self._active(ns.note):
                ns.state = "missed"
                # hold head missed = head+tail both missed
                n_miss = 2 if is_hold_note(ns.note) else 1
                self.counts["MISS"] += n_miss
                combo_before, self.combo = self.combo, 0
                self.last_judgment = ("MISS", 0, time.perf_counter())
                self.events.append(("miss", ns.note.lane, "MISS"))
                self._play_miss_sound(combo_before)
                self._record(ns.note, False, n_miss)
            self._miss_ptr += 1
        # practice pass finished: stop at the trim end and return
        # to the learning edit screen (no auto-loop / wrap)
        if self.loop_section is not None:
            _pstart, pend = self._practice_bounds_musical(
                self.loop_section)
            if pos >= pend or self.engine.ended:
                for ns in self.note_states:
                    if ns.state == "pending" and self._active(ns.note):
                        ns.state = "missed"
                        n_miss = 2 if is_hold_note(ns.note) else 1
                        self.counts["MISS"] += n_miss
                        self.combo = 0
                        self._record(ns.note, False, n_miss)
                for ns in list(self._holding):
                    # held to the (possibly trim-clipped) tail
                    self._finish_hold(ns, "GOOD",
                                      self.miss_window * 1000)
                self._holding = []
                self._flush_section_results()
                self.exit_section_loop()
                self._say("Practice done — back to trim")
                return
        # natural end (don't wait out the whole render tail)
        if self.loop_section is None and (
                self.engine.ended
                or (self.engine.playing and pos > self.chart.duration + 0.8)):
            self.finish_run(early=False)

    def _flush_section_results(self, save=True):
        """Fold section results into stats; returns True if any.
        finish_run passes save=False and writes stats once."""
        if not self.chart:
            return False
        had = bool(self.section_results)
        for idx, (hits, misses) in self.section_results.items():
            if idx < 0:
                continue    # trim practice: no legacy section entry
            practice.record_section_result(
                self.stats, self.chart.song_key, idx, hits, misses)
        if had and save and not self.demo_sandbox:
            self.dirty_stores.add("stats")
        self.section_results = {}
        return had

    def accuracy(self):
        judged = sum(self.counts.values())
        if judged == 0:
            return None
        weighted = sum(self.counts[g] * w for g, w in
                       library.GRADE_WEIGHTS.items())
        return weighted / judged


# ------------------------------------------------------------- drawing
_FONT_PATHS = {}
_FONT_STACKS = {}

_FONT_CANDIDATES = ["malgungothic", "malgun gothic", "notosanscjkkr",
                    "notosanscjk", "noto sans cjk", "notoserifcjk",
                    "microsoftyahei", "microsoft yahei",
                    "microsoftjhenghei", "yugothic", "meiryo",
                    "nanumgothic", "gulim", "pingfangsc",
                    "arialunicode", "arial unicode ms", "dejavusans"]


def _font_stack_paths(bold=False):
    """All installed candidate fonts, Hangul-capable first.

    No single stock Windows font covers both Hangul and simplified
    Chinese (Malgun Gothic lacks 进/选/载..., YaHei lacks Hangul),
    so text rendering falls back per character through this stack.
    """
    if bold not in _FONT_STACKS:
        paths, seen = [], set()
        for name in _FONT_CANDIDATES:
            path = pygame.font.match_font(name, bold=bold)
            if path and path not in seen:
                seen.add(path)
                paths.append(path)
        _FONT_STACKS[bold] = paths
    return _FONT_STACKS[bold]


class _FallbackFont:
    """pygame Font lookalike: render() with per-character fallback."""

    def __init__(self, size, bold=False):
        self._fonts = []
        self._paths = []
        for path in _font_stack_paths(bold):
            try:
                self._fonts.append(pygame.font.Font(path, size))
                self._paths.append(path.lower())
            except Exception:
                continue
        if not self._fonts:
            self._fonts = [pygame.font.Font(None, size)]
            self._paths = [""]
        self._choice = {}
        self._render_cache = {}
        # SDL_ttf reports .notdef metrics for missing glyphs, so
        # coverage is tested by comparing the rendered pixels with
        # the font's .notdef (U+FFFE) rendering.
        self._notdef = [self._signature(f, "\ufffe") for f in self._fonts]

    @staticmethod
    def _signature(font, ch):
        try:
            img = font.render(ch, True, (255, 255, 255))
            return (img.get_size(),
                    pygame.image.tostring(img, "RGBA"))
        except Exception:
            return None

    _KOREAN_FONT_HINTS = ("malgun", "gulim", "batang", "dotum",
                          "nanum", "notosanscjkkr")

    def _font_for(self, ch):
        idx = self._choice.get(ch)
        if idx is None:
            idx = len(self._fonts) - 1
            # Korean fonts render ASCII backslash as the won sign
            # (paths looked garbled), so ASCII prefers other fonts
            order = range(len(self._fonts))
            if ord(ch) < 128:
                order = sorted(order, key=lambda i: any(
                    h in self._paths[i]
                    for h in self._KOREAN_FONT_HINTS))
            for i in order:
                if self._signature(self._fonts[i], ch) != \
                        self._notdef[i]:
                    idx = i
                    break
            self._choice[ch] = idx
        return self._fonts[idx]

    def render(self, text, antialias, color, background=None):
        # HUD/panel text is re-rendered every frame; at 240 Hz that
        # alone can eat the frame budget. Surfaces are only blitted,
        # never mutated, so caching them is safe.
        key = (text, color, background)
        img = self._render_cache.get(key)
        if img is not None:
            return img
        img = self._render_uncached(text, antialias, color, background)
        if len(self._render_cache) > 384:
            self._render_cache.clear()
        self._render_cache[key] = img
        return img

    def _render_uncached(self, text, antialias, color, background=None):
        if not text:
            return self._fonts[0].render(" ", antialias, color)
        runs = []          # (font, substring)
        for ch in text:
            f = self._font_for(ch)
            if runs and runs[-1][0] is f:
                runs[-1][1] += ch
            else:
                runs.append([f, ch])
        if len(runs) == 1:
            return runs[0][0].render(text, antialias, color)
        parts = [f.render(part, antialias, color) for f, part in runs]
        width = sum(p.get_width() for p in parts)
        height = max(p.get_height() for p in parts)
        surf = pygame.Surface((width, height), pygame.SRCALPHA)
        x = 0
        for p in parts:
            surf.blit(p, (x, height - p.get_height()))
            x += p.get_width()
        return surf


def _font_path(bold=False):
    """Pick a system font that actually covers Hangul + Han + kana.

    Chart titles/artists are Korean/Chinese/Japanese Unicode; a font
    without Hangul (e.g. Microsoft YaHei) renders tofu boxes, so probe
    glyph coverage instead of trusting the first installed name.
    Windows ships Malgun Gothic (Hangul) -- it wins there; Noto CJK
    wins on Linux/macOS.
    """
    if bold in _FONT_PATHS:
        return _FONT_PATHS[bold]
    names = ["malgungothic", "malgun gothic", "notosanscjkkr",
             "notosanscjk", "noto sans cjk", "notoserifcjk",
             "microsoftyahei", "microsoftjhenghei", "yugothic",
             "meiryo", "nanumgothic", "gulim", "pingfangsc",
             "arialunicode", "arial unicode ms", "dejavusans"]
    probe = "한中あ"
    best, best_score = None, -1
    for name in names:
        path = pygame.font.match_font(name, bold=bold)
        if not path:
            continue
        try:
            test = pygame.font.Font(path, 16)
            score = sum(1 for ch in probe
                        if test.metrics(ch)[0] is not None)
        except Exception:
            continue
        if score > best_score:
            best, best_score = path, score
            if score == len(probe):
                break
    _FONT_PATHS[bold] = best
    return best


def _font(size, bold=False):
    path = _font_path(bold)
    if path:
        try:
            return pygame.font.Font(path, size)
        except Exception:
            pass
    return pygame.font.Font(None, size)


_scaled_blit_cache = {}


class ScaledImg:
    """Image rendered at ui_scale; reports logical size."""
    def __init__(self, surf, scale):
        self.surf, self.scale = surf, scale
    def get_width(self):
        return round(self.surf.get_width() / self.scale)
    def get_height(self):
        return round(self.surf.get_height() / self.scale)
    def get_size(self):
        return (self.get_width(), self.get_height())


class ScaledSurf:
    """1080x720 logical drawing surface backed by a native-size
    canvas: coordinates, clips and blits scale by k, text images
    (ScaledImg) blit 1:1, other sprites smoothscale. Background
    is drawn separately filling the whole window."""
    def __init__(self, canvas, k):
        self.canvas, self.k = canvas, k
        self._clip = None
    def get_size(self):
        return (1080, 720)
    def get_width(self):
        return 1080
    def get_height(self):
        return 720
    def fill(self, color):
        self.canvas.fill(color)
    def set_clip(self, rect):
        self._clip = rect
        if rect is None:
            self.canvas.set_clip(None)
        else:
            r = pygame.Rect(rect)
            self.canvas.set_clip(pygame.Rect(
                round(r.x * self.k), round(r.y * self.k),
                round(r.w * self.k), round(r.h * self.k)))
    def get_clip(self):
        return self._clip or pygame.Rect(0, 0, 1080, 720)
    def blit(self, img, pos, area=None, special_flags=0):
        x, y = round(pos[0] * self.k), round(pos[1] * self.k)
        if isinstance(img, ScaledImg):
            self.canvas.blit(img.surf, (x, y), area, special_flags)
            return
        if area is not None:
            a = pygame.Rect(area)
            img = img.subsurface(a)
        if self.k != 1.0:
            key = (id(img), round(self.k, 3))
            hit = _scaled_blit_cache.get(key)
            if hit is not None and hit[0] is img:
                img = hit[1]
            else:
                scaled = pygame.transform.smoothscale(
                    img, (max(1, round(img.get_width() * self.k)),
                          max(1, round(img.get_height() * self.k))))
                if img.get_flags() & pygame.SRCALPHA:
                    # macOS display format has alpha; smoothscale
                    # output can lose per-pixel alpha and blit as
                    # black squares (bubble effects, 2026-12-17)
                    scaled = scaled.convert_alpha()
                if len(_scaled_blit_cache) > 512:
                    _scaled_blit_cache.clear()
                _scaled_blit_cache[key] = (img, scaled)
                img = scaled
        self.canvas.blit(img, (x, y), None, special_flags)


def _scaled_draw(k):
    """Context: pygame.draw.* on ScaledSurf scales coords."""
    import contextlib
    orig = {n: getattr(pygame.draw, n) for n in
            ("rect", "circle", "ellipse", "line", "polygon", "arc",
             "lines", "aaline", "aalines")}
    def pt(p):
        return (p[0] * k, p[1] * k)
    def rc(r):
        r = pygame.Rect(r)
        return pygame.Rect(round(r.x * k), round(r.y * k),
                           max(1, round(r.w * k)),
                           max(1, round(r.h * k)))
    def wrap(name):
        fn = orig[name]
        def f(surf, color, *a, **kw):
            if not isinstance(surf, ScaledSurf):
                return fn(surf, color, *a, **kw)
            a = list(a)
            if name in ("rect", "ellipse", "arc"):
                a[0] = rc(a[0])
                if name == "rect" and "border_radius" in kw:
                    kw["border_radius"] = round(
                        kw["border_radius"] * k)
            elif name == "circle":
                a[0] = pt(a[0]); a[1] = max(1, round(a[1] * k))
            elif name in ("line", "aaline"):
                a[0] = pt(a[0]); a[1] = pt(a[1])
            elif name in ("polygon", "lines", "aalines"):
                idx = 0 if name == "polygon" else 1
                a[idx] = [pt(p) for p in a[idx]]
            if a and isinstance(a[-1], (int, float)) and \
                    name not in ("arc",):
                a[-1] = max(1, round(a[-1] * k)) if a[-1] else 0
            return fn(surf.canvas, color, *a, **kw)
        return f
    @contextlib.contextmanager
    def ctx():
        for n in orig:
            setattr(pygame.draw, n, wrap(n))
        try:
            yield
        finally:
            for n, fn in orig.items():
                setattr(pygame.draw, n, fn)
    return ctx()



class Renderer:
    def __init__(self):
        self.fonts = {}
        self._pressed_until = [0.0] * 7
        self._effects = []          # dicts: lane, grade, t0, particles
        self._lane_flash = {}       # lane -> (wall_time, grade)
        self._last_combo = 0
        self._combo_pop_t = 0.0
        self._ghosts = []           # (lane, grade, wall_time)
        self._frame = 0
        # Static-layer caches: these surfaces used to be rebuilt from
        # scratch every frame (background gradient, beat halo, key
        # beams/caps, judgment glow). At 240 Hz the frame budget is
        # ~4.2 ms, so anything that only depends on window size /
        # lane / held state is rendered once and blitted.
        self._bg_cache = {}
        self._app_bg_cache = {}
        # frosted glass: blurred copy of the static app background
        # (built once per bg), tinted variants, rounded masks and
        # one reused scratch surface; panels only crop+mask per
        # frame, never blur per frame
        self.frosted = True
        self.frosted_scale = 1.0
        self.bubble_size_pct = 100  # settings, live-synced
        self.bg_style = BG_STYLE
        self._glass_blur = None     # (bg_key, blurred surface)
        # per-accent blur cache: results (default accent) ->
        # detail (cyan) used to rebuild the 1080x720 blur and
        # drop every tinted variant on each switch, which was
        # most of the first detail frame's extra cost
        self._glass_blurs = {}      # bg_key -> blurred surface
        self._glass_variants = {}   # (bg_key, fill, alpha) -> surf
        self._glass_mask_cache = {}
        self._glass_shadow_cache = {}
        self._glass_scratch = None
        # native-window glass: blurred window background per
        # (w, h, accent, style), so panels crop what is actually
        # behind them at any window size/ratio (the logical
        # 1080x720 blur put a blurred can inside portrait tiles
        # where the window background has none)
        self._native_glass = {}
        self._native_mask_cache = {}
        self._glass_scratch_native = None
        self._frame_transform = None  # (k, x, y, win_size)
        self._glass_accent = (96, 176, 224)
        self._skew_panel_cache = {}
        self._skew_frame_cache = {}
        self._beam_cache = {}
        self._cap_cache = {}
        self._cap_glow_cache = {}
        self._halo_cache = {}
        self._judge_glow_cache = {}
        self._note_img_cache = {}
        self._hold_img_cache = {}
        self._hold_colors = [
            [tuple(int(c * 0.96) for c in LANE_COLORS[lane])]
            * 40 for lane in range(7)]   # flat fill, no gradient

    @staticmethod
    def _pastel_gradient(w, h, top=(252, 250, 244),
                         bottom=(230, 240, 249)):
        ys = np.arange(h, dtype=np.float32)
        f = (ys / max(1, h - 1))[:, None]
        arr = np.empty((h, w, 3), dtype=np.float32)
        for i in range(3):
            arr[:, :, i] = top[i] + (bottom[i] - top[i]) * f
        return arr

    @staticmethod
    def _convert(img, alpha=False):
        """Convert a frombuffer surface to display format:
        blitting raw RGB/RGBA byte-order surfaces takes SDL's
        slow per-pixel path (~40x slower measured).

        Opaque images must end up alpha=255 everywhere: on macOS
        the display format has an alpha channel and convert()
        of an RGB surface leaves alpha=0, so the (procedural)
        background blitted as fully transparent and the window
        showed black (CI mac build, 2026-12-17)."""
        try:
            out = img.convert_alpha()
            if not alpha:
                out.fill((0, 0, 0, 255),
                         special_flags=pygame.BLEND_RGBA_MAX)
            return out
        except Exception:
            return img

    @staticmethod
    def _cute_decor(surf, seed=7, count=26, alpha_mul=1.0,
                    r_max=15, glow=False, cols=None):
        """Soft bubbles/stars sprinkled on a cached static layer."""
        rng = random.Random(seed)
        w, h = surf.get_size()
        overlay = pygame.Surface((w, h), pygame.SRCALPHA)
        cols = cols or [(130, 205, 240), (150, 225, 195),
                        (255, 214, 130), (190, 185, 245),
                        (248, 190, 214)]
        for _ in range(count):
            x, y = rng.uniform(0, w), rng.uniform(0, h)
            r = rng.uniform(4, r_max)
            col = cols[rng.randrange(len(cols))]
            if rng.random() < 0.65:
                if glow:    # soft halo behind the bubble ring
                    pygame.draw.circle(
                        overlay,
                        (*col, int(36 * alpha_mul)),
                        (int(x), int(y)), int(r * 1.9))
                pygame.draw.circle(
                    overlay,
                    (*col, min(255, int(52 * alpha_mul))),
                    (int(x), int(y)), int(r), 2)
                pygame.draw.circle(
                    overlay,
                    (255, 255, 255, min(255, int(70 * alpha_mul))),
                    (int(x - r * 0.35), int(y - r * 0.35)),
                    max(1, int(r * 0.22)))
            else:
                pts = []
                for k in range(10):
                    ang = -math.pi / 2 + k * math.pi / 5
                    rr = r if k % 2 == 0 else r * 0.45
                    pts.append((x + rr * math.cos(ang),
                                y + rr * math.sin(ang)))
                pygame.draw.polygon(
                    overlay,
                    (*col, min(255, int(72 * alpha_mul))), pts)
        surf.blit(overlay, (0, 0))

    @staticmethod
    def _note_decor(surf, seed=23, count=14, cols=None,
                    outline=False):
        """Floating eighth notes on a cached static layer."""
        rng = random.Random(seed)
        w, h = surf.get_size()
        overlay = pygame.Surface((w, h), pygame.SRCALPHA)
        cols = cols or [(64, 150, 215), (90, 190, 155),
                        (150, 125, 230), (235, 170, 60),
                        (240, 130, 175)]
        for _ in range(count):
            x, y = rng.uniform(0.03, 0.97) * w, \
                rng.uniform(0.05, 0.95) * h
            s = rng.uniform(13, 30)          # note-head width
            col = cols[rng.randrange(len(cols))]
            a = rng.randint(70, 130)
            # head + stem + flag (simple eighth-note glyph)
            sx = x + s - 3
            if outline:
                pygame.draw.ellipse(overlay, (*col, a),
                                    (x, y, s, s * 0.72), 2)
                pygame.draw.line(overlay, (*col, a),
                                 (sx, y - s * 1.7), (sx, y + s * 0.15), 2)
                pygame.draw.polygon(overlay, (*col, a), [
                    (sx + 2, y - s * 1.7), (sx + s * 0.62, y - s * 1.32),
                    (sx + 2, y - s * 0.95)], 2)
            else:
                pygame.draw.ellipse(overlay, (*col, a),
                                    (x, y, s, s * 0.72))
                pygame.draw.rect(overlay, (*col, a),
                                 (sx, y - s * 1.7, 3, s * 1.85))
                pygame.draw.polygon(overlay, (*col, a), [
                    (sx + 3, y - s * 1.7), (sx + s * 0.62, y - s * 1.32),
                    (sx + 3, y - s * 0.95)])
        surf.blit(overlay, (0, 0))

    def _background(self, w, h):
        surf = self._bg_cache.get((w, h))
        if surf is None:
            arr = self._pastel_gradient(w, h)
            surf = self._convert(pygame.image.frombuffer(
                np.clip(arr, 0, 255).astype(np.uint8).tobytes(),
                (w, h), "RGB"))
            self._cute_decor(surf, seed=11)
            self._bg_cache = {(w, h): surf}
        return surf

    def _beam(self, lane, lane_w, beam_h):
        key = (lane, lane_w, beam_h)
        beam = self._beam_cache.get(key)
        if beam is None:
            beam = pygame.Surface((lane_w, beam_h), pygame.SRCALPHA)
            strips = 36
            for i in range(strips):
                f = i / strips          # 0 top .. 1 bottom
                a = int(190 * f ** 1.7)
                pygame.draw.rect(
                    beam, (*BEAM_COLORS[lane], a),
                    (3, beam_h * i // strips, lane_w - 6,
                     beam_h // strips + 1))
            if len(self._beam_cache) > 64:
                self._beam_cache.clear()
            self._beam_cache[key] = beam
        return beam

    def _halo(self, field_w, judge_y, strength):
        # quantize strength: 25 levels is visually identical and
        # turns a per-frame full-field surface into a cache hit
        level = int(strength * 24)
        key = (field_w, judge_y, level)
        halo = self._halo_cache.get(key)
        if halo is None:
            s = level / 24
            halo = pygame.Surface((field_w, judge_y), pygame.SRCALPHA)
            cx, cy = field_w // 2, judge_y // 2
            max_r = int(judge_y * 0.72)
            for r in range(max_r, 40, -28):
                a = 78 * s * (1 - r / max_r)
                pygame.draw.circle(
                    halo,
                    (int(255 * a / 255), int(120 * a / 255),
                     int(200 * a / 255), 0), (cx, cy), r)
            if len(self._halo_cache) > 64:
                self._halo_cache.clear()
            self._halo_cache[key] = halo
        return halo

    def _key_cap(self, lane, held, lane_w, cap_h):
        # render at ui_scale so the label stays lossless text at
        # any window size (was: scaled label downscaled into a
        # logical cap, then the cap smoothscaled back up)
        k = getattr(self, "ui_scale", 1.0)
        key = (lane, held, lane_w, cap_h, k)
        cap = self._cap_cache.get(key)
        if cap is not None:
            return cap
        cap_w = lane_w - 6
        W, H = round(cap_w * k), round(cap_h * k)
        if held:
            top, bottom = (255, 250, 200), (190, 230, 80)
        else:
            top, bottom = KEY_COLORS[lane]
        cap = pygame.Surface((W, H), pygame.SRCALPHA)
        strips = 16
        for i in range(strips):
            f = i / strips
            # highlight band in the top quarter only; the key's own
            # color fills the rest
            g = min(1.0, f * 2.2)
            c = tuple(int(top[j] + (bottom[j] - top[j]) * g)
                      for j in range(3))
            pygame.draw.rect(cap, c, (0, H * i // strips,
                                      W, H // strips + 1))
        mask = pygame.Surface((W, H), pygame.SRCALPHA)
        pygame.draw.rect(mask, (255, 255, 255, 255),
                         (0, 0, W, H),
                         border_radius=max(1, round(7 * k)))
        cap.blit(mask, (0, 0), special_flags=pygame.BLEND_RGBA_MULT)
        pygame.draw.rect(cap, (255, 255, 255) if held
                         else (200, 220, 255),
                         (0, 0, W, H),
                         max(1, round((3 if held else 2) * k)),
                         border_radius=max(1, round(7 * k)))
        size = 19
        label_color = (20, 30, 20) if held or lane in (0, 2, 3, 4, 6) \
            else TEXT
        label = self.font(size, True).render(LANE_LABELS[lane], True,
                                             label_color)
        while label.get_width() > cap_w - 10 and size > 10:
            size -= 2
            label = self.font(size, True).render(LANE_LABELS[lane], True,
                                                 label_color)
        lab = label.surf if isinstance(label, ScaledImg) else label
        cap.blit(lab, ((W - lab.get_width()) // 2,
                       (H - lab.get_height()) // 2))
        if k != 1.0:
            cap = ScaledImg(cap, k)
        if len(self._cap_cache) > 64:
            self._cap_cache.clear()
        self._cap_cache[key] = cap
        return cap

    def _cap_glow(self, lane_w, cap_h):
        key = (lane_w, cap_h)
        glow = self._cap_glow_cache.get(key)
        if glow is None:
            glow = pygame.Surface((lane_w + 26, cap_h + 26),
                                  pygame.SRCALPHA)
            pygame.draw.rect(glow, (255, 240, 150, 90),
                             (0, 0, lane_w + 26, cap_h + 26),
                             border_radius=14)
            self._cap_glow_cache = {key: glow}
        return glow

    def _judge_glow(self, width):
        glow = self._judge_glow_cache.get(width)
        if glow is None:
            glow = pygame.Surface((width, 18), pygame.SRCALPHA)
            for i in range(9):
                a = int(70 * (1 - abs(i - 4) / 5))
                pygame.draw.line(glow, (255, 200, 90, a), (0, i * 2),
                                 (width, i * 2), 2)
            self._judge_glow_cache = {width: glow}
        return glow

    def _note_img(self, lane, kind, nw):
        # kind: 'live' | 'faint' | 'skipped'; capsule drawn once
        key = (lane, kind, nw)
        img = self._note_img_cache.get(key)
        if img is not None:
            return img
        nh = max(14, int(nw * 0.34))
        if kind == "faint":
            head_color = (50, 43, 50)
        elif kind == "skipped":
            head_color = (70, 74, 88)
        else:
            head_color = LANE_COLORS[lane]
        img = pygame.Surface((nw, nh), pygame.SRCALPHA)
        pygame.draw.rect(img, head_color, (0, 0, nw, nh),
                         border_radius=nh // 2)
        if kind != "faint":
            edge = tuple(int(c * 0.55) for c in head_color)
            pygame.draw.rect(img, edge, (0, 0, nw, nh), 2,
                             border_radius=nh // 2)
            hi = tuple(min(255, c + 90) for c in head_color)
            pygame.draw.rect(img, hi, (4, 3, nw - 8, nh // 3),
                             border_radius=nh // 4)
            pygame.draw.rect(img, (255, 255, 255),
                             (6, nh // 2 - 2, nw - 12, 4), border_radius=2)
        if len(self._note_img_cache) > 128:
            self._note_img_cache.clear()
        self._note_img_cache[key] = img
        return img

    def _hold_img(self, lane, bw, height):
        # gradient column for a not-yet-held long note: its height is
        # constant while it falls, so render the 40 strips once
        height = max(1, int(height))
        key = (lane, bw, height)
        img = self._hold_img_cache.get(key)
        if img is not None:
            return img
        img = pygame.Surface((bw, height))
        colors = self._hold_colors[lane]
        strips = 40
        strip_h = height // strips + 1
        for i in range(strips):
            pygame.draw.rect(img, colors[i],
                             (0, height * i // strips, bw, strip_h))
        edge = tuple(int(c * 0.55 + 70) for c in LANE_COLORS[lane])
        pygame.draw.rect(img, edge, (0, 0, bw, height), 2)
        if len(self._hold_img_cache) > 256:
            self._hold_img_cache.clear()
        self._hold_img_cache[key] = img
        return img

    def _combo_img(self, text, size, candy=False):
        """Gradient number, cached. Silver-white on the dark field;
        sky->mint->lavender on light panels/screens."""
        cache = getattr(self, "_combo_cache", None)
        if cache is None:
            cache = self._combo_cache = {}
        key = (text, size, candy, getattr(self,'ui_scale',1.0))
        img = cache.get(key)
        if img is not None:
            return img
        mask = self.font(size, True).render(text, True, (255, 255, 255))
        raw = mask.surf if isinstance(mask, ScaledImg) else mask
        img = pygame.Surface(raw.get_size(), pygame.SRCALPHA)
        if candy:
            top, mid, bot = (90, 190, 235), (70, 200, 175), (150, 140, 220)
        else:
            top, mid, bot = (255, 255, 255), (205, 225, 245), (130, 160, 200)
        height = raw.get_height()
        for y in range(height):
            f = y / max(1, height - 1)
            if f < 0.5:
                c = tuple(int(top[i] + (mid[i] - top[i]) * f * 2)
                          for i in range(3))
            else:
                c = tuple(int(mid[i] + (bot[i] - mid[i]) * (f - 0.5) * 2)
                          for i in range(3))
            pygame.draw.line(img, c, (0, y), (raw.get_width(), y))
        img.blit(raw, (0, 0), special_flags=pygame.BLEND_RGBA_MULT)
        if len(cache) > 64:
            cache.clear()
        out = ScaledImg(img, mask.scale) if isinstance(
            mask, ScaledImg) else img
        cache[key] = out
        return out

    def spawn_ghost(self, lane, grade):
        self._ghosts.append((lane, grade, time.perf_counter()))

    def spawn(self, kind, lane, grade):
        dlog_once("first_spawn", f"first effect spawn {kind} {grade}")
        count = 0
        speed = 0
        if grade != "MISS":
            self._lane_flash[lane] = (time.perf_counter(), grade)
        particles = []
        for _ in range(count):
            angle = random.uniform(-2.6, -0.5)   # mostly upward fan
            v = speed * random.uniform(0.45, 1.0)
            particles.append((v * math.cos(angle),
                              v * math.sin(angle),
                              random.uniform(3.0, 7.5)))
        self._effects.append({"lane": lane, "grade": grade,
                              "t0": time.perf_counter(),
                              "particles": particles})
        if grade in ("PERFECT", "GREAT", "GOOD"):
            bubbles = getattr(self, "_hold_bubbles", None)
            if bubbles is None:
                bubbles = self._hold_bubbles = []
            now_b = time.perf_counter()
            for _ in range(6):
                bubbles.append((lane, now_b,
                                random.uniform(-0.30, 0.30),
                                random.uniform(6, 15),
                                random.uniform(130, 220),
                                random.uniform(0, 6.28)))
        if len(self._effects) > 96:
            self._effects = self._effects[-96:]

    def _bubble_scale(self):
        return library.clamp_bubble_size_pct(
            getattr(self, "bubble_size_pct", 100)) / 100.0

    def _draw_hold_bubbles(self, surf, x0, lane_w, judge_y):
        bubbles = getattr(self, "_hold_bubbles", None)
        if not bubbles:
            return
        now = time.perf_counter()
        alive = []
        for lane, t0, xoff, r, speed, phase in bubbles:
            age = now - t0
            if age > 0.95:
                continue
            alive.append((lane, t0, xoff, r, speed, phase))
            cx = x0 + lane * lane_w + lane_w // 2 \
                + int(xoff * lane_w + 7 * math.sin(age * 7 + phase))
            cy = judge_y - int(speed * age
                               * getattr(self, "_bubble_speed", 1.0))
            rr = max(1, int(r * (0.7 + 0.5 * age)
                            * self._bubble_scale()))
            alpha = int(215 * (1 - age / 0.95))
            layer = pygame.Surface((rr * 2 + 6, rr * 2 + 6),
                                   pygame.SRCALPHA)
            c = rr + 3
            pygame.draw.circle(layer, (170, 235, 255, alpha // 3),
                               (c, c), rr)
            pygame.draw.circle(layer, (200, 245, 255, alpha),
                               (c, c), rr, 2)
            pygame.draw.circle(layer, (255, 255, 255, alpha),
                               (c - rr // 3, c - rr // 3),
                               max(1, rr // 4))
            surf.blit(layer, (cx - c, cy - c))
        self._hold_bubbles = alive[-160:]

    def _draw_effects(self, surf, x0, lane_w, judge_y):
        self._draw_hold_bubbles(surf, x0, lane_w, judge_y)
        now = time.perf_counter()
        grade_colors = {"PERFECT": (140, 235, 255), "GREAT": (140, 255, 170),
                        "GOOD": (255, 220, 130), "MISS": (200, 90, 90),
                        "HOLD": (255, 240, 200)}
        alive = []
        for eff in self._effects:
            age = now - eff["t0"]
            life = 0.5 if eff["grade"] not in ("MISS", "HOLD") else 0.32
            if age > life:
                continue
            alive.append(eff)
            frac = age / life
            fade = 1.0 - frac
            base = grade_colors[eff["grade"]]
            color = tuple(int(BG[i] + (base[i] - BG[i]) * fade)
                          for i in range(3))
            cx = x0 + eff["lane"] * lane_w + lane_w // 2
            cy = judge_y
            # osu!mania-style white flash at the key on hit
            if eff["grade"] in ("PERFECT", "GREAT", "GOOD") and age < 0.14:
                fa = int(105 * (1 - age / 0.14))
                flash = pygame.Surface((lane_w + 44, 92), pygame.SRCALPHA)
                pygame.draw.ellipse(flash, (255, 255, 255, fa),
                                    (0, 0, lane_w + 44, 92))
                surf.blit(flash, (cx - (lane_w + 44) // 2, cy - 46))
            # round bubble that swells and bursts (original-game feel)
            if eff["grade"] in ("PERFECT", "GREAT", "GOOD"):
                scale = {"PERFECT": 1.15, "GREAT": 1.0, "GOOD": 0.85}[eff["grade"]]
                rim_colors = {"PERFECT": (120, 230, 255),
                              "GREAT": (140, 255, 170),
                              "GOOD": (255, 220, 130)}
                rim = rim_colors[eff["grade"]]
                burst_at = 0.12
                if age < burst_at:
                    # swelling glossy bubble
                    f = age / burst_at
                    ease = 1.0 - (1.0 - f) ** 2
                    r = lane_w * scale * (0.10 + 0.60 * ease) \
                        * self._bubble_scale()
                    layer = pygame.Surface((int(r * 2) + 56, int(r * 2) + 56),
                                           pygame.SRCALPHA)
                    c = layer.get_width() // 2
                    pygame.draw.circle(layer, (*rim, 70), (c, c), int(r))
                    pygame.draw.circle(layer, (*rim, 235), (c, c), int(r),
                                       max(2, int(3 + 3 * f)))
                    # glossy highlight, upper-left
                    hr = max(2, int(r * 0.22))
                    pygame.draw.circle(
                        layer, (255, 255, 255, 200),
                        (c - int(r * 0.38), c - int(r * 0.42)), hr)
                    pygame.draw.circle(
                        layer, (255, 255, 255, 120),
                        (c + int(r * 0.30), c + int(r * 0.45)),
                        max(1, int(r * 0.10)))
                    surf.blit(layer, (cx - c, cy - c))
                else:
                    # fade out in place: no ring, no droplets
                    bf = (age - burst_at) / (life - burst_at)
                    r = lane_w * scale * 0.70 * (1.0 + 0.12 * bf) \
                        * self._bubble_scale()
                    alpha = int(235 * (1.0 - bf))
                    layer = pygame.Surface((int(r * 2) + 12, int(r * 2) + 12),
                                           pygame.SRCALPHA)
                    c = layer.get_width() // 2
                    pygame.draw.circle(layer, (*rim, int(70 * (1 - bf))),
                                       (c, c), int(r))
                    pygame.draw.circle(layer, (*rim, alpha), (c, c), int(r),
                                       max(1, int(6 * (1.0 - bf))))
                    hr = max(2, int(r * 0.22))
                    pygame.draw.circle(
                        layer, (255, 255, 255, int(200 * (1 - bf))),
                        (c - int(r * 0.38), c - int(r * 0.42)), hr)
                    surf.blit(layer, (cx - c, cy - c))
            # particles with slight gravity
            for vx, vy, size in eff["particles"]:
                px = cx + vx * age
                py = cy + vy * age + 520 * age * age
                pygame.draw.circle(surf, color, (int(px), int(py)),
                                   max(1, int(size * fade)))
        self._effects = alive

    def font(self, size, bold=False):
        k = getattr(self, "ui_scale", 1.0)
        scaled = max(6, round(size * k))
        key = (scaled, bold)
        if key not in self.fonts:
            dlog(f"font cache miss size={scaled} bold={bold}")
            if len(self.fonts) > 64:
                self.fonts.clear()
            self.fonts[key] = _FallbackFont(scaled, bold)
        base = self.fonts[key]
        if k == 1.0:
            return base
        class _F:
            def render(self, *a, **kw):
                return ScaledImg(base.render(*a, **kw), k)
        return _F()

    def _fit(self, text, size, bold, max_w):
        """Truncate text with an ellipsis so it fits max_w pixels."""
        font = self.font(size, bold)
        if font.render(text, True, TEXT).get_width() <= max_w:
            return text
        while text and font.render(text + "…", True, TEXT).get_width() > max_w:
            text = text[:-1]
        return text + "…" if text else "…"

    def press_flash(self, lane):
        self._pressed_until[lane] = time.perf_counter() + 0.12

    def draw(self, surf, game: Game, fps: float, refresh_hz,
             app=None):
        w, h = surf.get_size()
        if game.mode == "learning" and game.chart is not None:
            self._draw_learning(surf, game, app)
            return
        self.present_bg = ("game", None)
        if not getattr(self, "skip_bg", False):
            surf.blit(self._background(w, h), (0, 0))
        if game.mode == "empty" or game.chart is None:
            self._draw_empty(surf)
            return
        self._frame += 1
        # transient layers (hold bubbles, ghosts, hit effects,
        # key caps) must never bake into the cached static
        # frame: a rebuild triggered mid-hold (scroll change,
        # resize, fullscreen) would leave them on screen for
        # good. The dynamic pass right after redraws them.
        static_build = getattr(self, "_static_build", False)
        if game._holding and not static_build:
            now_b = time.perf_counter()
            if now_b - getattr(self, "_last_bubble_t", 0) > 0.055:
                self._last_bubble_t = now_b
                bubbles = getattr(self, "_hold_bubbles", None)
                if bubbles is None:
                    bubbles = self._hold_bubbles = []
                for ns in game._holding:
                    bubbles.append((
                        ns.note.lane, now_b,
                        random.uniform(-0.28, 0.28),
                        random.uniform(7, 17),
                        random.uniform(120, 210),
                        random.uniform(0, 6.28)))
        x0, lane_w, judge_y = self._lane_geometry(w, h)
        surf.set_clip(self._field_rect(w, h))
        self._draw_lanes(surf, game, draw_keys=False)
        surf.set_clip(None)
        x0, lane_w, judge_y = self._lane_geometry(w, h)
        if not static_build:
            self._draw_ghosts(surf, x0, lane_w, judge_y)
            self._bubble_speed = game.speed
            self._draw_effects(surf, x0, lane_w, judge_y)
            # key squares are the topmost field layer: notes,
            # ghosts and hit effects all pass underneath them.
            # Combo / judgment text (in _draw_hud) stays above
            # the keys.
            self._draw_keys(surf, game, x0, lane_w, judge_y)
        self._draw_hud(surf, game, fps, refresh_hz, app)
        if game.mode == "results" and not getattr(
                game, "suppress_results_overlay", False):
            self._draw_results(surf, game)

    # ---------------------------------------------------------- parts

    # ---------------------------------------------------- app screens
    def _text(self, surf, text, x, y, size=20, color=TEXT, bold=False,
              max_w=None, align="left", outline=None):
        if max_w:
            text = self._fit(text, size, bold, max_w)
        img = self.font(size, bold).render(text, True, color)
        if align == "center":
            x -= img.get_width() // 2
        elif align == "right":
            x -= img.get_width()
        if outline is not None:
            oimg = self.font(size, bold).render(text, True, outline)
            r = max(1, round(size / 54))
            for dx in range(-r, r + 1):
                for dy in range(-r, r + 1):
                    if dx or dy:
                        surf.blit(oimg, (x + dx, y + dy))
        surf.blit(img, (x, y))
        return img.get_width()

    # ------------------------------------------------ frosted glass
    def _glass_variant(self, fill, alpha):
        """Blurred app background pre-tinted with a translucent
        fill (cached); panels crop from this, so the per-frame
        cost is one masked blit, no blur."""
        if self._glass_blur is None:
            return None
        bg_key, blurred = self._glass_blur
        key = (bg_key, fill, alpha)
        img = self._glass_variants.get(key)
        if img is None:
            img = blurred.copy()
            tint = pygame.Surface(img.get_size(), pygame.SRCALPHA)
            tint.fill((*fill, alpha))
            img.blit(tint, (0, 0))
            if len(self._glass_variants) > 12:
                self._glass_variants.clear()
            self._glass_variants[key] = img
        return img

    def _rounded_mask(self, w, h, radius):
        key = (w, h, radius)
        img = self._glass_mask_cache.get(key)
        if img is None:
            img = pygame.Surface((w, h), pygame.SRCALPHA)
            pygame.draw.rect(img, (255, 255, 255, 255), (0, 0, w, h),
                             border_radius=radius)
            if len(self._glass_mask_cache) > 64:
                self._glass_mask_cache.clear()
            self._glass_mask_cache[key] = img
        return img

    def _glass_shadow(self, w, h, radius):
        key = (w, h, radius)
        img = self._glass_shadow_cache.get(key)
        if img is None:
            img = pygame.Surface((w, h), pygame.SRCALPHA)
            pygame.draw.rect(img, (110, 140, 165, 64), (0, 0, w, h),
                             border_radius=radius)
            if len(self._glass_shadow_cache) > 64:
                self._glass_shadow_cache.clear()
            self._glass_shadow_cache[key] = img
        return img

    def _blit_glass(self, surf, rect, fill, alpha, mask,
                    mask_offset=(0, 0)):
        """Crop the tinted blurred background at rect, cut it to
        mask shape, blit. Reuses one scratch surface. In a
        scaled frame, crop the blurred *window* background at
        the panel's actual window position; the logical blur
        is the fallback (first frame, direct draw_app calls)."""
        if isinstance(surf, ScaledSurf) and \
                self._frame_transform is not None:
            k, ox, oy, win = self._frame_transform
            src = self._native_glass.get(
                (win[0], win[1], self._glass_accent,
                 self.bg_style))
            if src is not None:
                nw = max(1, round(rect.width * k))
                nh = max(1, round(rect.height * k))
                scratch = self._glass_scratch_native
                if scratch is None or \
                        scratch.get_width() < nw or \
                        scratch.get_height() < nh:
                    scratch = pygame.Surface(
                        (max(nw, scratch.get_width()
                             if scratch else 0),
                         max(nh, scratch.get_height()
                             if scratch else 0)),
                        pygame.SRCALPHA)
                    self._glass_scratch_native = scratch
                scratch.fill((0, 0, 0, 0), (0, 0, nw, nh))
                crop = pygame.Rect(round(ox + rect.x * k),
                                   round(oy + rect.y * k),
                                   nw, nh)
                inter = crop.clip(src.get_rect())
                if inter.width > 0 and inter.height > 0:
                    scratch.blit(
                        src, (inter.x - crop.x,
                              inter.y - crop.y), area=inter)
                tint = pygame.Surface((nw, nh), pygame.SRCALPHA)
                tint.fill((*fill, alpha))
                scratch.blit(tint, (0, 0))
                mkey = (id(mask), k)
                nmask = self._native_mask_cache.get(mkey)
                if nmask is None:
                    if len(self._native_mask_cache) > 64:
                        self._native_mask_cache.clear()
                    nmask = pygame.transform.smoothscale(
                        mask, (max(1, round(mask.get_width() * k)),
                               max(1, round(
                                   mask.get_height() * k))))
                    self._native_mask_cache[mkey] = nmask
                mx = round(mask_offset[0] * k)
                my = round(mask_offset[1] * k)
                scratch.blit(nmask, (-mx, -my),
                             area=pygame.Rect(mx, my, nw, nh),
                             special_flags=pygame.BLEND_RGBA_MULT)
                surf.canvas.blit(
                    scratch, (round(rect.x * k),
                              round(rect.y * k)),
                    area=pygame.Rect(0, 0, nw, nh))
                return True
        src = self._glass_variant(fill, alpha)
        if src is None:
            return False
        w, h = rect.width, rect.height
        scratch = self._glass_scratch
        if scratch is None or scratch.get_width() < w \
                or scratch.get_height() < h:
            scratch = pygame.Surface(
                (max(w, scratch.get_width() if scratch else 0),
                 max(h, scratch.get_height() if scratch else 0)),
                pygame.SRCALPHA)
            self._glass_scratch = scratch
        scratch.fill((0, 0, 0, 0), (0, 0, w, h))
        # crop area may stick out of the background (animated
        # tiles); intersect so blit areas stay valid
        inter = rect.clip(src.get_rect())
        if inter.width > 0 and inter.height > 0:
            scratch.blit(src, (inter.x - rect.x, inter.y - rect.y),
                         area=inter)
        scratch.blit(mask, (-mask_offset[0], -mask_offset[1]),
                     area=pygame.Rect(mask_offset[0], mask_offset[1],
                                      w, h),
                     special_flags=pygame.BLEND_RGBA_MULT)
        surf.blit(scratch, rect.topleft, area=pygame.Rect(0, 0, w, h))
        return True

    def _card(self, surf, rect, fill=PANEL, border=PANEL_BORDER,
              radius=14, alpha=None):
        if self.frosted and self._glass_blur is not None:
            if alpha is None:
                alpha = 138 if fill == PANEL else 158
            alpha = int(round(alpha * self.frosted_scale))
            surf.blit(self._glass_shadow(rect.width, rect.height,
                                         radius),
                      (rect.x + 3, rect.y + 5))
            if self._blit_glass(surf, rect, fill, alpha,
                                self._rounded_mask(rect.width,
                                                   rect.height,
                                                   radius)):
                # pale border + top highlight for the glass edge
                edge = tuple(int(c + (255 - c) * 0.45) for c in border)
                pygame.draw.rect(surf, edge, rect, 1,
                                 border_radius=radius)
                pygame.draw.line(
                    surf, (255, 255, 255),
                    (rect.x + radius, rect.y + 1),
                    (rect.right - radius - 1, rect.y + 1), 1)
                return
        shadow = rect.move(3, 4)
        pygame.draw.rect(surf, PANEL_SHADOW, shadow,
                         border_radius=radius)
        pygame.draw.rect(surf, fill, rect, border_radius=radius)
        pygame.draw.rect(surf, border, rect, 1, border_radius=radius)

    def _lv_chip(self, surf, level, x, y, size=20):
        """Cute rounded Lv chip; returns chip width."""
        label = f"Lv {level}"
        img = self.font(size, True).render(label, True, (62, 42, 72))
        rect = pygame.Rect(x, y, img.get_width() + 22, size + 12)
        pygame.draw.rect(surf, PANEL_SHADOW, rect.move(2, 3),
                         border_radius=rect.height // 2)
        pygame.draw.rect(surf, library.lv_color(level), rect,
                         border_radius=rect.height // 2)
        pygame.draw.rect(surf, (255, 255, 255), rect, 2,
                         border_radius=rect.height // 2)
        surf.blit(img, (x + 11, y + 5))
        return rect.width

    @staticmethod
    def _edge_coverage(xs, edge_x, slope):
        """Fraction of each pixel left of a diagonal edge, quantized
        to 16 substeps (analytic 16x supersampling of the edge only:
        a full 16x layer at 1080x720 would be 17280x11520)."""
        # perpendicular distance from pixel center to the edge line
        d = (xs + 0.5 - edge_x) / math.sqrt(1.0 + slope * slope)
        cov = np.clip(0.5 - d, 0.0, 1.0)
        return np.round(cov * 16) / 16.0

    @staticmethod
    def _gradient_stops(t, stops):
        """Piecewise-linear RGB gradient; t is an (h, w) float
        array in [0, 1], stops = [(pos, (r, g, b)), ...]."""
        arr = np.empty(t.shape + (3,), dtype=np.float32)
        for (p0, c0), (p1, c1) in zip(stops, stops[1:]):
            f = np.clip((t - p0) / max(1e-6, p1 - p0), 0.0, 1.0)
            seg = np.empty(t.shape + (3,), dtype=np.float32)
            for i in range(3):
                seg[:, :, i] = c0[i] + (c1[i] - c0[i]) * f
            arr = seg if p0 == stops[0][0] else np.where(
                (t >= p0)[:, :, None], seg, arr)
        return arr

    @staticmethod
    def _blend_blob(arr, cx, cy, radius, color, strength):
        """Soft radial color blob blended into an (h, w, 3)
        float array; cx/cy/radius in pixels."""
        h, w = arr.shape[:2]
        ys = np.arange(h, dtype=np.float32)[:, None]
        xs = np.arange(w, dtype=np.float32)[None, :]
        d2 = ((xs - cx) ** 2 + (ys - cy) ** 2) / (radius ** 2)
        a = (strength * np.exp(-d2 * 2.2))[:, :, None]
        arr[:] = arr * (1 - a) + \
            np.array(color, dtype=np.float32) * a

    def _arr_surf(self, arr):
        h, w = arr.shape[:2]
        return self._convert(pygame.image.frombuffer(
            np.clip(arr, 0, 255).astype(np.uint8).tobytes(),
            (w, h), "RGB"))

    def _make_app_bg(self, w, h, accent, style):
        """Procedural static app background (cached by caller).
        Richer variants give the frosted panels colored light to
        blur; the left/top text zone stays light in all of them."""
        ys = np.arange(h, dtype=np.float32)
        if style == "a":
            # sky -> mint -> lavender diagonal + big soft blobs
            t = (np.arange(w, dtype=np.float32)[None, :] / w * 0.55
                 + ys[:, None] / h * 0.45)
            arr = self._gradient_stops(t, [
                (0.0, (216, 240, 252)), (0.5, (206, 246, 230)),
                (1.0, (228, 221, 252))])
            for fx, fy, fr, col, s in (
                    (0.80, 0.16, 0.36, (86, 178, 242), 0.60),
                    (0.97, 0.74, 0.40, (148, 128, 242), 0.55),
                    (0.56, 0.98, 0.38, (74, 214, 172), 0.55),
                    (0.10, 0.88, 0.30, (255, 204, 118), 0.48),
                    (0.36, 0.04, 0.27, (250, 168, 204), 0.42),
                    (0.63, 0.46, 0.29, (116, 208, 250), 0.48),
                    (0.06, 0.10, 0.34, (255, 255, 255), 0.38)):
                self._blend_blob(arr, fx * w, fy * h, fr * w, col, s)
            img = self._arr_surf(arr)
            self._cute_decor(img, seed=31, count=44, alpha_mul=1.7,
                             r_max=22)
            return img
        if style == "b":
            # pastel base + diagonal sine ribbons + floating notes
            arr = self._pastel_gradient(w, h, top=(250, 248, 240),
                                        bottom=(224, 238, 250))
            xs = np.arange(w, dtype=np.float32)[None, :]
            yy = ys[:, None]
            for y0, slope, amp, freq, phase, col, s, wid in (
                    (0.16, 0.22, 42, 1.1, 0.0, (96, 190, 245), 0.55, 74),
                    (0.40, 0.20, 54, 0.9, 1.7, (110, 222, 185), 0.50, 88),
                    (0.64, 0.24, 46, 1.2, 3.4, (168, 152, 248), 0.50, 82),
                    (0.88, 0.18, 58, 0.8, 5.1, (252, 196, 110), 0.46, 78),
                    (0.04, 0.26, 36, 1.4, 2.6, (248, 168, 208), 0.42, 58)):
                center = y0 * h + slope * (xs - w / 2) + \
                    amp * np.sin(xs / w * freq * 2 * np.pi + phase)
                a = (s * np.exp(-(((yy - center) / wid) ** 2))) \
                    [:, :, None]
                arr = arr * (1 - a) + \
                    np.array(col, dtype=np.float32) * a
            self._blend_blob(arr, 0.08 * w, 0.10 * h, 0.34 * w,
                             (255, 255, 255), 0.36)
            img = self._arr_surf(arr)
            self._note_decor(img, seed=23, count=16)
            self._cute_decor(img, seed=41, count=36, alpha_mul=1.5,
                             r_max=19)
            return img
        if style == "bigcan":
            # Light Bubble Sky (variant B) + big B2 can hero on the right
            # (mock bg_bigcan_a). Light left/top for slate text,
            # saturated azure right, cyan->cream horizon bottom.
            t = np.clip(np.arange(w, dtype=np.float32)[None, :] / w
                        * 0.78 + ys[:, None] / h * 0.34 - 0.08,
                        0.0, 1.0)
            arr = self._gradient_stops(t, [
                (0.0, (224, 244, 254)), (0.38, (158, 218, 252)),
                (0.72, (96, 186, 248)), (1.0, (70, 160, 238))])
            # cyan glow lower-left, warm horizon at very bottom
            self._blend_blob(arr, 0.30 * w, 0.82 * h, 0.42 * w,
                             (110, 224, 232), 0.50)
            self._blend_blob(arr, 0.08 * w, 0.06 * h, 0.36 * w,
                             (255, 255, 255), 0.42)
            dock = np.clip((ys / h - 0.90) / 0.10, 0.0, 1.0)
            a = (dock * 0.72)[:, None, None]
            arr = arr * (1 - a) + np.array(
                (252, 246, 224), dtype=np.float32) * a
            img = self._arr_surf(arr)
            # soft clouds along the bottom
            cloud = pygame.Surface((w, h), pygame.SRCALPHA)
            rng = random.Random(7)
            for i in range(26):
                cx = rng.uniform(-0.05, 1.05) * w
                cy = h * rng.uniform(0.86, 1.02)
                rw = rng.uniform(90, 240)
                rh = rw * rng.uniform(0.22, 0.34)
                pygame.draw.ellipse(
                    cloud, (255, 255, 255, rng.randint(36, 92)),
                    (cx - rw / 2, cy - rh / 2, rw, rh))
            img.blit(cloud, (0, 0))
            # big can, right side, partially cropped
            can_h = int(h * 1.08)
            sprite = self._bublcan_sprite(can_h)
            img.blit(sprite, (int(w * 0.595), int(h * 0.045)))
            # static sparkles
            sp = pygame.Surface((w, h), pygame.SRCALPHA)
            for i in range(46):
                x = rng.uniform(0, w); y = rng.uniform(0, h * 0.9)
                r = rng.uniform(2, 6); al = rng.randint(70, 190)
                pygame.draw.line(sp, (255, 255, 255, al),
                                 (x - r, y), (x + r, y), 2)
                pygame.draw.line(sp, (255, 255, 255, al),
                                 (x, y - r), (x, y + r), 2)
            img.blit(sp, (0, 0))
            return img
        if style in ("b2", "b3"):
            # B composition, neutral palette: slate/teal/steel/gold,
            # no pink/lavender; b3 = minimal 3 ribbons, clean base
            minimal = style == "b3"
            arr = self._pastel_gradient(
                w, h,
                top=(246, 248, 250) if minimal else (240, 245, 249),
                bottom=(224, 235, 243) if minimal else (208, 226, 238))
            xs = np.arange(w, dtype=np.float32)[None, :]
            yy = ys[:, None]
            ribbons = (
                (0.30, 0.20, 48, 1.0, 1.2, (70, 152, 146), 0.46, 72),
                (0.62, 0.23, 44, 1.15, 3.6, (82, 122, 166), 0.50, 80),
                (0.90, 0.17, 52, 0.85, 5.0, (192, 154, 82), 0.40, 66),
            ) if minimal else (
                (0.16, 0.22, 42, 1.1, 0.0, (84, 124, 168), 0.52, 74),
                (0.40, 0.20, 54, 0.9, 1.7, (62, 158, 150), 0.50, 88),
                (0.64, 0.24, 46, 1.2, 3.4, (104, 138, 172), 0.50, 82),
                (0.88, 0.18, 58, 0.8, 5.1, (196, 158, 84), 0.44, 78),
                (0.04, 0.26, 36, 1.4, 2.6, (72, 98, 132), 0.46, 58),
            )
            for y0, slope, amp, freq, phase, col, s_, wid in ribbons:
                center = y0 * h + slope * (xs - w / 2) + \
                    amp * np.sin(xs / w * freq * 2 * np.pi + phase)
                a = (s_ * np.exp(-(((yy - center) / wid) ** 2))) \
                    [:, :, None]
                arr = arr * (1 - a) + \
                    np.array(col, dtype=np.float32) * a
            self._blend_blob(arr, 0.08 * w, 0.10 * h, 0.34 * w,
                             (255, 255, 255), 0.34)
            img = self._arr_surf(arr)
            self._note_decor(
                img, seed=23, count=8 if minimal else 14,
                cols=[(70, 110, 152), (56, 140, 134),
                      (176, 140, 74), (96, 124, 152)],
                outline=True)
            self._cute_decor(
                img, seed=41, count=14 if minimal else 30,
                alpha_mul=1.2, r_max=17,
                cols=[(120, 160, 196), (110, 184, 176),
                      (206, 178, 116), (150, 172, 198)])
            return img
        if style == "c":
            # pale sky top-left -> deep blue-violet bottom-right;
            # glass panels over the deep side pop hardest, direct
            # text stays on the light side
            t = np.clip(np.arange(w, dtype=np.float32)[None, :] / w
                        * 0.74 + ys[:, None] / h * 0.50 - 0.10,
                        0.0, 1.0)
            arr = self._gradient_stops(t, [
                (0.0, (228, 243, 253)), (0.45, (122, 162, 238)),
                (1.0, (60, 56, 152))])
            for fx, fy, fr, col, s in (
                    (0.84, 0.14, 0.34, (64, 200, 250), 0.55),
                    (0.98, 0.78, 0.40, (150, 92, 246), 0.55),
                    (0.60, 0.96, 0.34, (70, 220, 200), 0.42),
                    (0.70, 0.44, 0.26, (244, 140, 200), 0.36)):
                self._blend_blob(arr, fx * w, fy * h, fr * w, col, s)
            # pale dock strip along the bottom for the hint line
            dock = np.clip((ys / h - 0.925) / 0.075, 0.0, 1.0)
            a = (dock * 0.55)[:, None, None]
            arr = arr * (1 - a) + 255.0 * a
            img = self._arr_surf(arr)
            # subtle lane lines + judgment line on the deep side
            overlay = pygame.Surface((w, h), pygame.SRCALPHA)
            for i in range(7):
                lx = int(w * (0.53 + i * 0.068))
                pygame.draw.line(overlay, (255, 255, 255, 42),
                                 (lx + 26, 0), (lx, h), 2)
            pygame.draw.line(overlay, (255, 255, 255, 64),
                             (int(w * 0.50), int(h * 0.90)),
                             (w, int(h * 0.90)), 3)
            img.blit(overlay, (0, 0))
            self._cute_decor(img, seed=53, count=48, alpha_mul=2.0,
                             r_max=24, glow=True)
            return img
        # "current": diagonal wedge, 16-substep analytic edge AA
        arr = self._pastel_gradient(w, h)
        stripe = tuple(int(c + (255 - c) * 0.38) for c in accent)
        for (top, bottom, color) in (
                (0.52, 0.36, stripe), (0.50, 0.34, (237, 246, 250))):
            edge = (top + (bottom - top) * ys / h) * w
            x0 = max(0, int(edge.min()) - 2)
            x1 = min(w, int(edge.max()) + 3)
            arr[:, :x0] = color
            xs = np.arange(x0, x1, dtype=np.float32)[None, :]
            cov = self._edge_coverage(
                xs, edge[:, None], (bottom - top) * w / h)
            strip = arr[:, x0:x1]
            arr[:, x0:x1] = strip * (1 - cov[:, :, None]) + \
                np.array(color, dtype=np.float32) * cov[:, :, None]
        img = self._arr_surf(arr)
        self._cute_decor(img, seed=hash(accent) & 0xFFFF)
        return img


    def _draw_bg_animation(self, surf):
        """Slow bubble drift + sparkle breathing over static bg.
        Phase accumulates with motion factor so switching to
        gameplay slows smoothly instead of jumping."""
        if not getattr(self, "bg_animation", True):
            return
        if self.bg_style != "bigcan":
            return
        w, h = surf.get_size()
        now = time.perf_counter()
        last = getattr(self, "_bg_anim_last", now)
        self._bg_anim_last = now
        phase = getattr(self, "_bg_anim_phase", 0.0) + \
            min(0.1, max(0.0, now - last)) * \
            getattr(self, "_bg_motion", 1.0)
        self._bg_anim_phase = phase
        rng = random.Random(99)
        cols = [(90, 205, 220), (120, 170, 250),
                (160, 130, 240), (245, 190, 80)]
        for i in range(26):
            bx0 = rng.uniform(0.02, 0.98) * w
            by0 = rng.uniform(0, 1.15) * h
            r = rng.uniform(9, 52)
            speed = rng.uniform(4, 10) * (0.6 + r / 60.0)
            sway = rng.uniform(6, 20)
            ph = rng.uniform(0, 6.28)
            y = (by0 - phase * speed) % (h + 140) - 70
            x = bx0 + math.sin(phase * 0.55 + ph) * sway
            alpha = int(120 + 70 * math.sin(phase * 0.8 + ph))
            layer = pygame.Surface((int(r * 2) + 8, int(r * 2) + 8),
                                   pygame.SRCALPHA)
            c = layer.get_width() // 2
            for k, col in enumerate(cols):
                pygame.draw.arc(layer, (*col, alpha),
                                (c - r, c - r, r * 2, r * 2),
                                k * 1.57 + ph, k * 1.57 + ph + 1.15,
                                max(2, int(r / 9)))
            pygame.draw.ellipse(
                layer, (255, 255, 255, min(220, alpha + 60)),
                (c - r * 0.55, c - r * 0.62, r * 0.42, r * 0.26))
            surf.blit(layer, (int(x) - c, int(y) - c))
        # breathing sparkles
        for i in range(18):
            x = rng.uniform(0.02, 0.98) * w
            y = rng.uniform(0.03, 0.88) * h
            ph = rng.uniform(0, 6.28)
            a = int(70 + 130 * (0.5 + 0.5 *
                                math.sin(phase * 1.6 + ph)))
            r = 3 + 3 * (0.5 + 0.5 * math.sin(phase * 1.6 + ph))
            pygame.draw.line(surf, (255, 255, 255), (x - r, y),
                             (x + r, y), 2)
            pygame.draw.line(surf, (255, 255, 255), (x, y - r),
                             (x, y + r), 2)

    @staticmethod
    def _blur_bg(img, w, h):
        # frosted-glass backdrop: downscale+upscale twice for a
        # soft blur, built once per background
        small = pygame.transform.smoothscale(
            img, (max(8, w // 16), max(8, h // 16)))
        blurred = pygame.transform.smoothscale(small, (w, h))
        small = pygame.transform.smoothscale(
            blurred, (max(8, w // 12), max(8, h // 12)))
        return pygame.transform.smoothscale(small, (w, h))

    def _app_bg(self, surf, accent=(96, 176, 224), glass=True):
        """Static app background (cached per size/accent/style)
        plus its blurred frosted-glass backdrop. glass=False for
        the native-size window background: panels crop the blur
        in logical 1080x720 coords, and rebuilding the single-
        slot blur at window size every frame (then back) was
        the menu fps killer at any window size != 1080x720."""
        w, h = surf.get_size()
        key = (w, h, accent, self.bg_style)
        img = self._app_bg_cache.get(key)
        if img is None:
            img = self._make_app_bg(w, h, accent, self.bg_style)
            if len(self._app_bg_cache) > 8:
                self._app_bg_cache.clear()
            self._app_bg_cache[key] = img
        if glass:
            self._glass_accent = accent
            blurred = self._glass_blurs.get(key)
            if blurred is None:
                if len(self._glass_blurs) > 8:
                    self._glass_blurs.clear()
                    self._glass_variants.clear()
                blurred = self._blur_bg(img, w, h)
                self._glass_blurs[key] = blurred
            self._glass_blur = (key, blurred)
        elif key not in self._native_glass:
            if len(self._native_glass) > 4:
                self._native_glass.clear()
            self._native_glass[key] = self._blur_bg(img, w, h)
        self.present_bg = ("app", accent)
        if not getattr(self, "skip_bg", False):
            surf.blit(img, (0, 0))
            self._draw_bg_animation(surf)

    def _skew_panel(self, w, h, skew, fill, bar, fill_alpha=255):
        """Anti-aliased skewed panel sprite (cached): parallelogram
        + left color bar with 16-substep analytic edge coverage.
        fill_alpha < 255 makes the body translucent (frosted
        glass: body comes from the blurred crop, bar stays solid;
        fill_alpha=0 draws only the bar)."""
        key = (w, h, skew, fill, bar, fill_alpha)
        img = self._skew_panel_cache.get(key)
        if img is None:
            ys = np.arange(h, dtype=np.float64)
            xs = np.arange(w, dtype=np.float64)[None, :]
            t = ys / h
            slope = skew / h
            # inside = right of left edge AND left of right edge
            cov_in = (1 - self._edge_coverage(
                xs, (skew * (1 - t))[:, None], -slope)) * \
                self._edge_coverage(xs, (w - skew * t)[:, None], -slope)
            cov_bar = (1 - self._edge_coverage(
                xs, (skew * (1 - t))[:, None], -slope)) * \
                self._edge_coverage(
                    xs, (10 + skew * (1 - t))[:, None], -slope)
            rgb = np.empty((h, w, 3), dtype=np.float64)
            rgb[:] = fill
            rgb = rgb * (1 - cov_bar[:, :, None]) + \
                np.array(bar, dtype=np.float64) * cov_bar[:, :, None]
            alpha = cov_in * (fill_alpha
                              + cov_bar * (255 - fill_alpha))
            rgba = np.dstack([np.clip(rgb, 0, 255),
                              alpha]).astype(np.uint8)
            img = self._convert(pygame.image.frombuffer(
                rgba.tobytes(), (w, h), "RGBA"), alpha=True)
            if len(self._skew_panel_cache) > 64:
                self._skew_panel_cache.clear()
            self._skew_panel_cache[key] = img
        return img

    def _draw_skew_tile(self, surf, x, y, rw, rh, skew, fill, bar,
                        top=0, bottom=None):
        """Skewed tile with soft shadow; frosted mode crops the
        blurred background through the tile mask (animated tiles
        just crop at their current position) and draws only the
        solid color bar on top. top/bottom slice the tile to the
        visible band so off-screen alpha work is skipped."""
        if bottom is None:
            bottom = rh
        if bottom <= top:
            return
        pygame.draw.polygon(surf, PANEL_SHADOW, [
            (x + skew + 4, y + 5), (x + rw + 4, y + 5),
            (x + rw - skew + 4, y + rh + 5), (x + 4, y + rh + 5)])
        area = pygame.Rect(0, top, rw, bottom - top)
        if self.frosted and self._glass_blur is not None:
            mask = self._skew_panel(rw, rh, skew, (255, 255, 255),
                                    (255, 255, 255))
            alpha = int(round((138 if fill == PANEL else 158)
                              * self.frosted_scale))
            if self._blit_glass(
                    surf, pygame.Rect(x, y + top, rw, bottom - top),
                    fill, alpha, mask, mask_offset=(0, top)):
                panel = self._skew_panel(rw, rh, skew, fill, bar,
                                         fill_alpha=0)
                surf.blit(panel, (x, y + top), area=area)
                # pale glass edge following the tile outline
                clip = surf.get_clip()
                surf.set_clip(clip.clip(
                    pygame.Rect(x - 4, y + top, rw + 8, bottom - top)))
                self._skew_focus_frame(
                    surf, pygame.Rect(x, y, rw, rh), skew,
                    color=(232, 243, 249))
                surf.set_clip(clip)
                return
        panel = self._skew_panel(rw, rh, skew, fill, bar)
        surf.blit(panel, (x, y + top), area=area)

    def _app_message(self, surf, app):
        if app.message and time.perf_counter() < app.message_until:
            w, h = surf.get_size()
            self._text(surf, app.message, w // 2, h - 38, 18, ACCENT,
                       True, w - 60, "center")

    def draw_frame(self, dst, app, fps, refresh_hz, scale):
        """Background fills the whole window (no boundary);
        components draw proportionally scaled at native
        resolution (text re-rendered at scaled size, AA)."""
        k, x, y, w, h = content_transform(dst.get_size(), scale)
        state = (app.screen, app.game.mode)
        if app.screen == "game" and app.game.mode == "countdown" \
                and getattr(self, "_prewarmed_for", None) is not \
                app.game.chart:
            self._prewarmed_for = app.game.chart
            dlog("countdown prewarm start")
            self.ui_scale = k
            for n in range(2, 20):
                self._combo_img(str(n), 96)
                self._combo_img(str(n), 115)
            for grade in ("PERFECT", "GREAT", "GOOD", "MISS", "BAD"):
                for size in (34, 42, 50):
                    self.font(size, True).render(grade, True, TEXT)
            for lane in range(7):
                self._key_cap(lane, True, 53, 46)
                self._key_cap(lane, False, 53, 46)
            # results screen fonts (grade 150 / score 56 / ...)
            # so the first results frame has no font-cache miss
            for size, bold in ((150, True), (56, True), (40, True),
                               (24, True), (24, False), (21, False),
                               (19, False)):
                self.font(size, bold).render("S 0123456789", True,
                                             TEXT)
            # first-hit path: effects, judgment, combo, panel
            scratch = pygame.Surface(
                (max(2, round(1080 * k)), max(2, round(720 * k))),
                pygame.SRCALPHA)
            surf = ScaledSurf(scratch, k)
            game = app.game
            saved = (game.combo, game.last_judgment,
                     list(self._effects))
            with _scaled_draw(k):
                for grade in ("PERFECT", "GREAT", "GOOD", "MISS"):
                    self.spawn("hit", 3, grade)
                self._draw_effects(surf, 108, 53, 552)
                game.combo, game.last_judgment = 10, (
                    "PERFECT", 0.0, time.perf_counter())
                self._draw_hud(surf, game, 120, 240, app)
                # first-hold path: beams + hold bubbles
                for lane in range(7):
                    surf.blit(self._beam(lane, 53, 184),
                              (108 + lane * 53, 552 - 184))
                self._hold_bubbles = [
                    (lane, time.perf_counter(), 0.0, 12.0, 160.0,
                     0.0) for lane in range(7)]
                self._draw_hold_bubbles(surf, 108, 53, 552)
                self._hold_bubbles = []
            game.combo, game.last_judgment = saved[0], saved[1]
            self._effects = saved[2]
            # first keysound/hitsound voice + GC, in countdown
            try:
                import numpy as _np
                game.engine.play_voice(
                    _np.zeros((64, 2), dtype=_np.float32),
                    "prewarm")
                game.engine.play_sfx(
                    _np.zeros((64, 2), dtype=_np.float32))
            except Exception:
                pass
            import gc as _gc
            _gc.collect()
            _gc.disable()   # no GC pauses during play
        if app.screen == "game" and app.game.mode == "results":
            # GC was disabled for the whole song; collect the
            # accumulated garbage here, once the summary is
            # already on screen (second results frame), instead
            # of leaving it for the first detail frame after Esc
            # (full collect over the stats/scores graph measured
            # ~100ms with 300 recorded songs)
            import gc as _gc
            rid = id(app.game.result)
            if getattr(self, "_results_gc_for", None) != rid:
                if getattr(self, "_results_gc_seen", None) == rid:
                    self._results_gc_for = rid
                    if not _gc.isenabled():
                        _gc.collect()
                else:
                    self._results_gc_seen = rid
        if app.screen != "game":
            import gc as _gc
            if not _gc.isenabled():
                _gc.enable()
        if state != getattr(self, "_prev_state", None):
            if app.screen == "game" and app.game.mode in (
                    "countdown", "ready", "play"):
                # fresh run: no leftover bubbles/effects/ghosts
                self._effects = []
                self._hold_bubbles = []
                self._ghosts = []
                self._lane_flash = {}
            self._prev_state = state
        self.ui_scale = k
        self._frame_transform = (k, x, y, dst.get_size())
        self.skip_bg = True
        if getattr(self, "_frame_canvas", None) is None or \
                self._frame_canvas.get_size() != (w, h):
            # opaque canvas: an SRCALPHA canvas keeps alpha<255
            # where text/effects blit, and macOS compositing
            # showed those areas as black/color blocks
            self._frame_canvas = pygame.Surface((w, h))
        canvas = self._frame_canvas
        game = app.game
        use_static = app.screen == "game" and game.chart is not None \
            and game.mode in ("play", "countdown", "ready",
                              "practice")
        # The canvas is prefilled with the opaque background crop
        # instead of starting transparent: text blitted onto a
        # transparent canvas keeps RGB with alpha=0 outside the
        # glyphs, and macOS SDL compositing showed those pixels
        # as solid color blocks over a black window (CI mac
        # build, 2026-12-17; Windows was fine). Everything the
        # window finally receives is opaque.
        if use_static:
            key = (dst.get_size(), round(k, 3), id(game.chart),
                   game.scroll, game.speed, game.keysound,
                   game.offset_ms, game.ghost, game.debug,
                   app.settings.get("bubble_size_pct"),
                   app.settings.get("frosted_opacity_pct"))
            if getattr(self, "_static_key", None) != key:
                self._static_build = True
                dlog("static layer rebuild")
                canvas.blit(self._background(*dst.get_size()),
                            (-x, -y))
                with _scaled_draw(k):
                    self.draw_app(ScaledSurf(canvas, k), app, fps,
                                  refresh_hz)
                self._static_build = False
                static = pygame.Surface(dst.get_size())
                static.blit(self._background(*dst.get_size()), (0, 0))
                static.blit(canvas, (x, y))
                self._static_frame, self._static_key = static, key
            dst.blit(self._static_frame, (0, 0))
            canvas.blit(self._static_frame, (-x, -y))
            self._dynamic_only = True
            with _scaled_draw(k):
                self.draw_app(ScaledSurf(canvas, k), app, fps,
                              refresh_hz)
            self._dynamic_only = False
            dst.blit(canvas, (x, y))
            self.ui_scale = 1.0
            return
        # background first (accent must match the screen's own
        # _app_bg call in draw_app), then components over its crop
        if app.screen == "game" and game.mode != "results":
            dst.blit(self._background(*dst.get_size()), (0, 0))
        else:
            accent = {"detail": CANDY_CYAN,
                      "loading": CANDY_CYAN,
                      "settings": CANDY_MINT}.get(
                          app.screen, (96, 176, 224))
            self.skip_bg = False
            self._app_bg(dst, accent=accent, glass=False)
            self.skip_bg = True
        canvas.blit(dst, (-x, -y))
        with _scaled_draw(k):
            self.draw_app(ScaledSurf(canvas, k), app, fps,
                          refresh_hz)
        dst.blit(canvas, (x, y))
        self.ui_scale = 1.0

    def draw_app(self, surf, app, fps, refresh_hz):
        self.frosted = True
        self.frosted_scale = max(0, min(100, app.settings.get(
            "frosted_opacity_pct", 100))) / 100.0
        self.bg_animation = bool(app.settings.get("bg_animation", True))
        # background motion: full in menus, subtle during play
        if app.screen == "game" and app.game.mode in (
                "play", "practice", "countdown"):
            self._bg_motion = 0.12
        elif app.screen == "game":
            self._bg_motion = 0.35
        else:
            self._bg_motion = 1.0
        self.bubble_size_pct = library.clamp_bubble_size_pct(
            app.settings.get("bubble_size_pct", 100))
        app.click_regions = []
        if app.screen == "game":
            self.draw(surf, app.game, fps, refresh_hz, app)
            if app.game.mode == "countdown" and not getattr(
                    self, "_static_build", False):
                self._draw_countdown(surf, app)
            elif app.game.mode == "results":
                self._draw_app_results(surf, app)
            return
        if app.screen == "menu":
            self._draw_menu(surf, app)
        elif app.screen == "select":
            self._draw_select(surf, app)
        elif app.screen == "detail":
            self._draw_detail(surf, app)
        elif app.screen == "settings":
            self._draw_settings(surf, app)
        elif app.screen == "loading":
            self._draw_loading(surf, app)
        self._app_message(surf, app)

    def _bublcan_sprite(self, height):
        """Cached background can sprite (can_bg.png, no bubbles;
        the small app icon keeps its bubbles)."""
        cache = getattr(self, "_bublcan_cache", None)
        if cache is not None and cache[0] == height:
            return cache[1]
        path = library.resource_path("can_bg.png")
        try:
            img = pygame.image.load(path).convert_alpha()
            img = pygame.transform.smoothscale(img, (height, height))
            # source art is 512px; at 4K/portrait it upscales ~4x
            # and edges alias -- soften alpha with a down/up pass
            if height > 700:
                small = pygame.transform.smoothscale(
                    img, (height // 2, height // 2))
                img = pygame.transform.smoothscale(
                    small, (height, height))
        except Exception:
            img = pygame.Surface((height, height), pygame.SRCALPHA)
        self._bublcan_cache = (height, img)
        return img

    def _draw_menu(self, surf, app):
        w, h = surf.get_size()
        self._app_bg(surf)
        # BublCan in the four bubble colors, Player in slate
        _bubble = [(0, 140, 255), (165, 70, 255),
                   (0, 205, 140), (255, 150, 0)]
        _x = 62
        for _i, _ch in enumerate("BublCan"):
            _x += self._text(surf, _ch, _x, 118, 60,
                             _bubble[_i % 4], True)
        _x += self._text(surf, " Player", _x, 118, 60, TEXT, True)
        self._text(surf, "v1.1.0", _x + 14, 152, 20, DIM, True)
        root = (app.settings.get("library_root") or "(not set)").replace("\\", "/")
        self._text(surf, f"Library: {root}", 62, 286, 18, DIM, max_w=440)
        _n = len(app.index.entries)
        self._text(surf, f"{_n} song{'s' if _n != 1 else ''} indexed",
                   62, 314, 18, DIM)
        replay = getattr(app, "last_replay", None)
        items = [("Play", "browse the library"),
                 ("Replay", (f"last play: {replay.get('title') or ''}"
                             if replay else "no replay yet")),
                 ("Settings", "keys, scroll preset, library"),
                 ("Quit", "")]
        y = 312
        for i, (label, sub) in enumerate(items):
            sel = i == app.menu_cursor
            rect = pygame.Rect(560, y, 440, 70)
            self._draw_skew_tile(
                surf, rect.x, y, 440, 70, 26,
                PANEL_SEL if sel else PANEL,
                CANDY_CYAN if sel else (196, 216, 228))
            self._text(surf, label, rect.x + 40, y + 8, 30,
                       (28, 52, 86) if sel else (90, 110, 140), sel)
            if sub:
                self._text(surf, sub, rect.x + 40, y + 42, 16, DIM,
                           max_w=360)
            app.click_regions.append((rect, "menu", i))
            y += 84
        self._text(surf, "Up/Down select · Enter confirm", 60, h - 44, 17, DIM)

    def _draw_density(self, surf, entry, x, y, w, hgt):
        density = entry.get("density") or []
        if not density:
            return
        # reveal animation: sweep left->right once (ease-in-out,
        # so it starts and lands gently), then stay full.
        # Restarts when the song changes.
        reveal = 1.0
        if getattr(self, "bg_animation", True):
            key = entry.get("path") or entry.get("title")
            now = time.perf_counter()
            if getattr(self, "_density_key", None) != key:
                self._density_key = key
                self._density_t0 = now
            cycle = now - self._density_t0
            if cycle < 1.0:
                t = cycle / 1.0
                reveal = t * t * (3 - 2 * t)   # smoothstep
        peak = max(density) or 1
        bw = max(2, w // len(density))
        clip = surf.get_clip()
        surf.set_clip(clip.clip(
            pygame.Rect(x, y - 2, int(w * reveal), hgt + 4)))
        for i, v in enumerate(density):
            bh = max(2, int(hgt * v / peak))
            color = CANDY_PINK if v > peak * 0.8 else CANDY_CYAN
            pygame.draw.rect(surf, color,
                             (x + i * bw, y + hgt - bh, bw - 1, bh),
                             border_radius=1)
        surf.set_clip(clip)
        pygame.draw.line(surf, PANEL_BORDER, (x, y + hgt),
                         (x + w, y + hgt), 1)

    @staticmethod
    def _focus_frame(surf, rect, focused):
        """Search box frame: clear red when focused, else subtle."""
        if focused:
            pygame.draw.rect(surf, FOCUS_FRAME, rect, 3,
                             border_radius=14)
        else:
            pygame.draw.rect(surf, PANEL_BORDER, rect, 1,
                             border_radius=14)

    @staticmethod
    def _row_focus_frame(surf, rect):
        """Red frame around the specific selected folder/song row,
        following its animated position during scroll."""
        pygame.draw.rect(surf, FOCUS_FRAME, rect.inflate(4, 4), 3,
                         border_radius=12)

    def _skew_focus_frame(self, surf, rect, skew=24, color=None):
        """Outline following the skewed song-tile polygon (same
        parallelogram as _skew_panel), AA edges via the 16-substep
        analytic coverage; sprite cached per size so it tracks
        the animated tile position at no per-frame cost. Band
        ~4px centered on the tile edge. Default color is the
        sky-blue focus frame; frosted tiles pass a pale edge."""
        if color is None:
            color = FOCUS_FRAME
        w, h = rect.width, rect.height
        key = (w, h, skew, color)
        img = self._skew_frame_cache.get(key)
        if img is None:
            pad = 4
            W, H = w + 2 * pad, h + 2 * pad
            ys = np.arange(H, dtype=np.float64)
            xs = np.arange(W, dtype=np.float64)[None, :]

            def inside(top, bottom, left_top, right_top,
                       left_bot, right_bot):
                t = np.clip((ys - top) / max(1.0, bottom - top),
                            0.0, 1.0)
                lx = (left_top + (left_bot - left_top) * t)[:, None]
                rx = (right_top + (right_bot - right_top) * t)[:, None]
                slope = (left_bot - left_top) / max(1.0, bottom - top)
                cov = (1 - self._edge_coverage(xs, lx, slope)) * \
                    self._edge_coverage(xs, rx, slope)
                # vertical AA at top/bottom edges
                vy = np.clip(np.minimum(ys + 0.5 - top,
                                        bottom - ys - 0.5) + 0.5,
                             0.0, 1.0)[:, None]
                return cov * vy

            # outer polygon: tile expanded ~2px; inner: shrunk ~2px
            outer = inside(pad - 2, pad + h + 2,
                           pad + skew - 2, pad + w + 2,
                           pad - 2, pad + w - skew + 2)
            inner = inside(pad + 2, pad + h - 2,
                           pad + skew + 2, pad + w - 2,
                           pad + 2, pad + w - skew - 2)
            cov = np.clip(outer - inner, 0.0, 1.0)
            rgba = np.empty((H, W, 4), dtype=np.uint8)
            rgba[:, :, :3] = color
            rgba[:, :, 3] = (cov * 255).astype(np.uint8)
            img = self._convert(pygame.image.frombuffer(
                rgba.tobytes(), (W, H), "RGBA"), alpha=True)
            if len(self._skew_frame_cache) > 32:
                self._skew_frame_cache.clear()
            self._skew_frame_cache[key] = img
        surf.blit(img, (rect.x - 4, rect.y - 4))

    def _search_caret_x(self, text_x, app):
        """Caret x for the search box: exactly where the next
        typed character will appear (placeholder starts at the
        same text_x). An empty prefix measures 0 -- the fallback
        font renders "" as a space, which used to push the
        initial caret one space right of the placeholder."""
        prefix = app.search[:app.search_caret]
        if not prefix:
            return text_x
        return text_x + self.font(19).render(
            prefix, True, TEXT).get_width()

    def _draw_bg_panel(self, surf, bg_path, rect):
        """Song background image behind the title panel, cover-
        cropped, with a light overlay so text stays readable."""
        cache = getattr(self, "_bg_cache", None)
        if cache is None:
            cache = self._bg_cache = {}
        key = (bg_path if isinstance(bg_path, str) else id(bg_path), rect.width, rect.height)
        img = cache.get(key)
        if img is None:
            try:
                import io
                src = io.BytesIO(bg_path) if isinstance(
                    bg_path, (bytes, bytearray)) else bg_path
                raw = self._convert(pygame.image.load(src))
            except Exception:
                raw = False
            if raw:
                scale = min(rect.width / raw.get_width(),
                            rect.height / raw.get_height())
                scaled = pygame.transform.smoothscale(
                    raw, (int(raw.get_width() * scale) + 1,
                          int(raw.get_height() * scale) + 1))
                img = scaled
            else:
                img = False
            if len(cache) > 24:
                cache.clear()
            cache[key] = img
        if img:
            # equal white margin on top/bottom/right: rect is
            # already inset by the margin, so shift left by the
            # extra vertical centering space
            extra = (rect.height - img.get_height()) // 2
            surf.blit(img, (rect.right - img.get_width() - extra,
                            rect.y + extra))

    def _draw_select(self, surf, app):
        w, h = surf.get_size()
        self._app_bg(surf)
        entry = app.selected
        # ---- left info wedge
        if entry:
            chip_w = self._lv_chip(surf, entry["level"], 36, 26, 20)
            self._text(surf, f"#{library.file_stem(entry)}",
                       48 + chip_w, 32, 20, DIM, True)
            fav = app.song_key(entry) in app.scores.get("favorites", [])
            if fav:
                self._text(surf, "★ Favorite", 300, 34, 18, CANDY_PINK, True)
            self._text(surf, entry["title"], 36, 64, 38, TEXT, True,
                       max_w=430)
            self._text(surf, entry["artist"] or "-", 36, 116, 22,
                       ARTIST_COLOR, max_w=430)
            if library.has_detail(entry):
                bpm = (f"{entry['bpm_min']:.0f}" if entry["bpm_min"]
                       == entry["bpm_max"] else
                       f"{entry['bpm_min']:.0f}-{entry['bpm_max']:.0f}")
                info = (f"{practice.fmt_time(entry['duration'])} · "
                        f"BPM {bpm} · {entry['notes']} notes")
            else:
                info = "loading details…"
            self._text(surf, info, 36, 152, 18, DIM, max_w=430)
            self._text(surf, "DENSITY", 36, 196, 15, ACCENT, True)
            self._draw_density(surf, entry, 36, 220, 400, 110)
            best = library.best_overall(app.scores, app.song_key(entry))
            if best:
                self._text(surf, f"BEST {best['score']:,}  "
                                 f"{best['accuracy'] * 100:.1f}%  "
                                 f"grade {best['grade']}",
                           36, 352, 20, (22, 150, 84), True, max_w=430)
            else:
                self._text(surf, "No score yet", 36, 352, 19, DIM)
            if app.has_audio:
                self._text(surf, "♪ preview (densest part)", 36, 386,
                           16, DIM)
        else:
            self._text(surf, "No songs", 36, 64, 36, TEXT, True)
            hint = ("Set the library folder in Settings"
                    if not app.settings.get("library_root")
                    else "Nothing matches this folder / filter")
            self._text(surf, hint, 36, 116, 19, DIM, max_w=430)
        # folder list (bottom-left, under the wedge)
        items = app.folder_items()
        folder_frame = pygame.Rect(20, 406, 416, 262)
        self._text(surf, "FOLDERS", 36, 414, 15, ACCENT, True)
        visible = 6
        f_start = max(0.0, min(app.folder_visual - visible // 2,
                               max(0, len(items) - visible)))
        clip = surf.get_clip()
        folder_sel_rect = None
        surf.set_clip(folder_frame.inflate(-4, -4))
        for i in range(max(0, int(f_start) - 1),
                       min(len(items), int(f_start) + visible + 2)):
            _key, label = items[i]
            sel = i == app.folder_cursor
            fy = 442 + (i - f_start) * 36
            rect = pygame.Rect(28, int(fy), 400, 32)
            if sel:
                folder_sel_rect = rect
                self._card(surf, rect, PANEL_SEL, CANDY_CYAN,
                           radius=10)
            elif self.frosted:
                self._card(surf, rect, PANEL, PANEL_BORDER,
                           radius=10, alpha=96)
            self._text(surf, label, 44, int(fy) + 5, 18,
                       TEXT if sel else DIM, sel, max_w=370)
            # click area = visible part only: rows sliding in/out
            # are clipped to the frame when drawn, and an
            # unclipped rect would steal clicks from whatever
            # sits above/below the frame
            hit = rect.clip(folder_frame.inflate(-4, -4))
            if hit.width > 0 and hit.height > 0:
                app.click_regions.append((hit, "folder", i))
        surf.set_clip(clip)
        # ---- right: search + carousel
        sx = 500
        rect = pygame.Rect(sx, 24, w - sx - 28, 44)
        self._card(surf, rect, PANEL, PANEL_BORDER)
        label = app.search or "Search: e.g. lv:5-9 author:zun bpm>140"
        text_x = sx + 16
        sel = app._search_sel() if app.focus == "search" else None
        if sel and app.search:
            x1 = text_x + (self.font(19).render(app.search[:sel[0]], True, TEXT).get_width() if sel[0] else 0)
            x2 = text_x + self.font(19).render(app.search[:sel[1]], True, TEXT).get_width()
            hl = pygame.Surface((max(2, x2 - x1), 26),
                                pygame.SRCALPHA)
            hl.fill((40, 150, 255, 90))
            surf.blit(hl, (x1, 31))
        self._text(surf, label, text_x, 34, 19,
                   TEXT if app.search else DIM, max_w=rect.width - 32)
        if app.focus == "search" and int(time.perf_counter() * 2) % 2 == 0:
            cx = self._search_caret_x(text_x, app)
            pygame.draw.line(surf, FOCUS_FRAME, (cx, 32), (cx, 58), 2)
        app.click_regions.append((rect, "search", None))
        search_frame = rect
        status = (f"{len(app.entries)} "
                  f"song{'s' if len(app.entries) != 1 else ''}")
        if app.scan_state:
            done, total = app.scan_state
            status += f" · scanning {done}/{total}..."
        status_w = self.font(16).render(status, True, DIM).get_width()
        self._text(surf, status, w - 28, 74, 16, DIM, align="right")
        # recent-filter chips under the search box: click applies,
        # x (or right-click) removes, active filter highlighted
        chip_x = sx
        chip_limit = w - 28 - status_w - 10
        for query in app.recent_filters:
            # Measure with the BOLD font (the active state) so the
            # label never widens into the x when highlighted, and
            # chip width stays put between active/inactive.
            label = self._fit(query, 14, True, 118)
            label_w = self.font(14, True).render(
                label, True, TEXT).get_width()
            x_w = self.font(15).render("×", True, DIM).get_width()
            # left pad 10 + label + gap 8 + x + right pad 10
            chip_w = 10 + label_w + 8 + x_w + 10
            if chip_x + chip_w > chip_limit:
                break                   # rest via Up/Down history
            chip = pygame.Rect(chip_x, 70, chip_w, 24)
            active = query.casefold() == app.search.strip().casefold() \
                and bool(app.search.strip())
            self._card(surf, chip, PANEL_SEL if active else PANEL,
                       FOCUS_FRAME if active else PANEL_BORDER,
                       radius=12, alpha=170 if active else 128)
            if active:
                pygame.draw.rect(surf, FOCUS_FRAME, chip, 2,
                                 border_radius=12)
            self._text(surf, label, chip_x + 10, 74, 14,
                       TEXT if active else DIM, active)
            self._text(surf, "×", chip_x + chip_w - 10 - x_w, 73,
                       15, DIM)
            app.click_regions.append((chip, "recent_filter", query))
            app.click_regions.append(
                (pygame.Rect(chip_x + 10 + label_w + 4, 70,
                             chip_w - 14 - label_w, 24),
                 "recent_filter_remove", query))
            chip_x += chip_w + 6
        # carousel rows: fractional visual cursor -> rows slide and
        # the incoming selection grows/shifts into place (spring in
        # App._animate_select; panel sprites stay cached, fill is
        # quantized to 5 steps so the cache stays small)
        list_frame = pygame.Rect(464, 112, w - 492, 544)
        row_h, gap = 74, 12
        pitch = row_h + gap
        visible = 5
        n = len(app.entries)
        start_f = max(0.0, min(app.list_visual - visible // 2,
                               max(0, n - visible))) \
            if not app.roulette else app.list_visual - visible // 2
        surf.set_clip(list_frame.inflate(12, -4))
        song_sel_rect = None
        i0 = int(math.floor(start_f)) - 1
        for i in range(i0, i0 + visible + 3):
            if n == 0:
                break
            idx = i % n if app.roulette else i
            if not app.roulette and not (0 <= idx < n):
                continue
            e = app.entries[idx]
            f = max(0.0, 1.0 - abs(i - app.list_visual))
            # quantize geometry too: panel sprites stay cache hits
            # during the slide instead of minting a size per frame
            fq = round(f * 4) / 4
            x = int(sx - 40 * fq)
            rw = w - x - 28
            rh = int(row_h + 22 * fq)
            y = int(126 + (i - start_f) * pitch - 11 * fq)
            color = library.lv_color(e["level"])
            fill = tuple(int(a + (b - a) * fq) for a, b in
                         zip(PANEL, PANEL_SEL))
            # blit only the slice inside the list frame: alpha
            # blending whole off-screen panels is the frame cost
            top = max(0, list_frame.top - y)
            bottom = min(rh, list_frame.bottom - y)
            self._draw_skew_tile(surf, x, y, rw, rh, 24, fill,
                                 color, top=top, bottom=bottom)
            sel = idx == app.cursor
            if sel:
                song_sel_rect = pygame.Rect(x, y, rw, rh)
            self._text(surf, e["title"], x + 34, y + 8,
                       20 + round(5 * fq), TEXT, sel, max_w=rw - 150)
            dur = practice.fmt_time(e["duration"]) \
                if e.get("duration") is not None else "…"
            self._text(surf, f"#{library.file_stem(e)} · "
                             f"{e['artist'] or '-'} · Lv{e['level']} · "
                             f"{dur}",
                       x + 34, y + int(40 + 2 * fq), 16, DIM,
                       max_w=rw - 150)
            best = library.best_overall(app.scores, app.song_key(e))
            if best:
                gcol = GRADE_COLORS.get(best["grade"], DIM)
                gsize = 48 + round(6 * fq)
                self._text(surf, best["grade"], x + rw - 84,
                           y + 8,
                           gsize, gcol, True,
                           outline=(255, 255, 255))
                if library.is_all_combo(best):
                    self._ac_badge(surf, x + rw - 84 + gsize * 0.3,
                                   y + 8, gsize)
            if app.song_key(e) in app.scores.get("favorites", []):
                self._text(surf, "★", x + rw - 122, y + 16, 22, CANDY_PINK)
            # click area = visible part only: the row above the
            # carousel is drawn clipped to the list frame, but
            # its full rect reaches up over the search box and
            # recent-filter chips and (checked first, being
            # appended last) stole their clicks -- only the top
            # strip of the search box worked once the cursor
            # was a few songs down the list
            hit = pygame.Rect(x, y, rw, rh).clip(
                list_frame.inflate(12, -4))
            if hit.width > 0 and hit.height > 0:
                app.click_regions.append((hit, "song", idx))
        surf.set_clip(clip)
        # no outer container frames around the folder/song panels;
        # red frame on the specific selected folder/song row
        # (search keeps the whole-box frame)
        self._focus_frame(surf, search_frame, app.focus == "search")
        if app.focus == "folders" and folder_sel_rect is not None:
            self._row_focus_frame(surf, folder_sel_rect)
        if app.focus == "list" and song_sel_rect is not None:
            surf.set_clip(list_frame.inflate(12, -4))
            self._skew_focus_frame(surf, song_sel_rect, 24)
            surf.set_clip(clip)
        hint = ("Enter confirm · Up/Down recent filters · "
                "click a chip to apply · Esc back (filter kept)"
                if app.focus == "search" else
                "Tab / Left / Right focus · Up/Down select "
                "(hold = faster) · Enter open · F6 random · "
                "F5 favorite · Esc menu")
        self._text(surf, hint, 36, h - 40, 16, DIM, max_w=w - 72)

    def _ac_badge(self, surf, grade_cx, grade_top, rank_size):
        # iPhone-notification style red badge; one proportion
        # everywhere: diameter 0.30x rank size, center offset
        # (+0.27, +0.39) x rank size from grade center/top,
        # overlapping the grade's top-right corner.
        r = max(3, round(rank_size * 0.15))
        cx = round(grade_cx + rank_size * 0.27)
        cy = round(grade_top + rank_size * 0.39)
        pygame.draw.circle(surf, (255, 255, 255), (cx, cy), r + 2)
        pygame.draw.circle(surf, (255, 59, 48), (cx, cy), r)
        if r >= 8:
            self._text(surf, "AC", cx, cy - r * 0.68,
                       max(9, int(r * 0.9)),
                       (255, 255, 255), True, align="center")

    def _draw_detail(self, surf, app):
        w, h = surf.get_size()
        self._app_bg(surf, accent=CANDY_CYAN)
        e = app.detail
        if e is None:
            return
        chip_w = self._lv_chip(surf, e["level"], 40, 30, 20)
        self._text(surf, f"#{library.file_stem(e)}",
                   52 + chip_w, 36, 20, DIM, True)
        self._text(surf, e["title"], 40, 66, 40, TEXT, True, max_w=620)
        self._text(surf, e["artist"] or "-", 40, 118, 23,
                   ARTIST_COLOR, max_w=620)
        if library.has_detail(e):
            info = (f"{practice.fmt_time(e['duration'])} · "
                    f"BPM {e['bpm_main']:.0f} · {e['notes']} notes")
        else:
            info = "loading details…"
        self._text(surf, info, 40, 152, 19, DIM)
        self._draw_density(surf, e, 40, 190, 430, 90)
        # play settings card
        rect = pygame.Rect(40, 310, 470, 250)
        self._card(surf, rect, alpha=128)
        self._text(surf, "PLAY SETTINGS", 64, 328, 18, ACCENT, True)
        rows = [
            (f"BPM speed      <  {app.detail_speed}%  >",
             "locked once the song starts"),
            (f"Scroll         <  x{fmt_scroll(app.detail_scroll)}  >",
             "auto: inverse effective BPM (Shift+F5 resets)" if
             app.detail_scroll_auto else "remembered for this speed · Shift+F5 resets to auto"),
            ("▶  Start",
             "Enter · audio ready" if app.preload_ready()
             else "Enter · preparing audio in background"),
        ]
        y = 366
        for i, (label, sub) in enumerate(rows):
            sel = i == app.detail_focus
            r = pygame.Rect(56, y - 6, 438, 58)
            if sel:
                self._card(surf, r, PANEL_SEL, CANDY_CYAN, radius=12)
            self._text(surf, label, 72, y, 24 if i < 2 else 26,
                       TEXT if sel else DIM, sel, max_w=410)
            self._text(surf, sub, 72, y + 32, 15, DIM, max_w=410)
            app.click_regions.append(
                (r, "play" if i == 2 else "detail_row", i))
            y += 66
        # leaderboard card
        rect = pygame.Rect(545, 310, w - 545 - 36, 330)
        self._card(surf, rect, alpha=128)
        self._text(surf, f"LEADERBOARD — {app.detail_speed}% BPM",
                   569, 328, 18, ACCENT, True)
        board = library.leaderboard(app.scores, app.song_key(e),
                                    app.detail_speed)
        if not board:
            self._text(surf, "No scores at this speed yet", 569, 366,
                       18, DIM)
        y = 362
        for i, s in enumerate(board[:10]):
            self._text(surf, str(i + 1), 569, y, 18, ACCENT, True)
            self._text(surf, f"{s['score']:,}", 606, y, 18, TEXT)
            self._text(surf, f"{s['accuracy'] * 100:.1f}%", 726, y, 18,
                       (18, 132, 178))
            self._text(surf, s["grade"], 816, y, 18,
                       GRADE_COLORS.get(s["grade"], DIM), True,
                       outline=(255, 255, 255))
            if library.is_all_combo(s):
                self._ac_badge(surf, 816 + 6, y, 18)
            self._text(surf, f"x{fmt_scroll(s['scroll'])}", 850, y, 16, DIM)
            self._text(surf, s.get("date", "")[:10], 910, y, 15, DIM)
            y += 27
        self._text(surf, "Up/Down choose · Left/Right adjust · Enter start · "
                         "F6 random · F7 learning · F5 favorite · Del clear scores · Esc back",
                   40, h - 40, 16, DIM, max_w=w - 80)

    def _draw_settings(self, surf, app):
        w, h = surf.get_size()
        self._app_bg(surf, accent=CANDY_MINT)
        self._text(surf, "SETTINGS", 40, 28, 36, TEXT, True)
        rows = app.settings_rows()
        row_h = 30
        visible = max(1, (h - 170) // row_h)
        if self.frosted:
            self._card(surf, pygame.Rect(36, 82, 800,
                                         visible * row_h + 16),
                       PANEL, PANEL_BORDER, alpha=104)
        start = max(0, min(app.settings_cursor - visible // 2,
                           max(0, len(rows) - visible)))
        y = 92
        for i, (kind, label, target) in enumerate(
                rows[start:start + visible], start=start):
            if kind == "header":
                self._text(surf, label, 60, y + 5, 16, ACCENT, True)
                lw = self.font(16, True).render(
                    label, True, ACCENT).get_width()
                pygame.draw.line(surf, (150, 200, 228),
                                 (72 + lw, y + 15), (800, y + 15), 2)
            else:
                sel = i == app.settings_cursor
                rect = pygame.Rect(52, y - 2, 760, row_h)
                if sel:
                    self._card(surf, rect, (226, 248, 238), CANDY_MINT,
                               radius=10)
                self._text(surf, label, 72, y + 2, 19,
                           TEXT if sel else DIM, sel)
                if kind == "bind":
                    name = app.settings["keys"].get(target, "")
                    value = ("press a key..." if app.rebinding == target
                             else _key_label(name) if name else "-")
                elif kind == "folder":
                    value = (app.settings.get("library_root") or "(not set)").replace("\\", "/")
                elif target == "default_speed_pct":
                    value = f"{app.settings[target]}%"
                elif target == "preset_bpm":
                    value = f"{app.settings[target]:.0f} BPM"
                elif target in ("preset_scroll", "scroll_step"):
                    value = f"x{fmt_scroll(app.settings[target])}"
                elif target == "fps":
                    value = ("uncapped" if app.settings[target] == 0
                             else str(app.settings[target]))
                elif target == "offset_ms":
                    value = f"{app.settings[target]:+.0f} ms"
                elif target in library.JUDGE_RANGES:
                    value = f"{app.settings[target]:.0f} ms"
                elif target == "content_scale":
                    value = f"{round(app.settings[target] * 100)}%"
                elif target in ("bubble_size_pct",
                                "frosted_opacity_pct"):
                    value = f"{app.settings[target]}%"
                else:
                    value = "ON" if app.settings[target] else "OFF"
                self._text(surf, value, 790, y + 2, 19, (10, 112, 70),
                           sel, max_w=250, align="right")
                app.click_regions.append((rect, "settings_row", i))
            y += row_h
        if len(rows) > visible:
            track = pygame.Rect(820, 90, 6, visible * row_h)
            pygame.draw.rect(surf, (190, 214, 230), track,
                             border_radius=3)
            th = max(28, track.height * visible // len(rows))
            ty = track.y + (track.height - th) * start // \
                max(1, len(rows) - visible)
            pygame.draw.rect(surf, ACCENT,
                             (track.x, ty, track.width, th),
                             border_radius=3)
        self._text(surf, "Up/Down select (hold = continuous) · "
                         "Tab category · Left/Right adjust · "
                         "Enter rebind / "
                         "choose folder · Esc back (auto-saved)",
                   40, h - 40, 16, DIM, max_w=w - 80)

    def _draw_loading(self, surf, app):
        w, h = surf.get_size()
        self._app_bg(surf, accent=CANDY_CYAN)
        title = app.detail["title"] if app.detail else ""
        self._text(surf, title, w // 2, 150, 34, TEXT, True,
                   w - 80, "center")
        stage, frac = app.load_status()
        # countdown starts only once the gameplay screen is up;
        # while loading, just show Loading + progress
        dots = "." * (1 + int(time.perf_counter() * 3) % 3)
        self._text(surf, f"Loading{dots}", w // 2, 280, 44,
                   TEXT, True, align="center")
        # progress bar with animated sheen (never looks frozen)
        bx, bw, by = w // 2 - 260, 520, 470
        pygame.draw.rect(surf, (224, 233, 238), (bx, by, bw, 18),
                         border_radius=9)
        fill = int(bw * max(0.02, min(1.0, frac)))
        pygame.draw.rect(surf, CANDY_CYAN, (bx, by, fill, 18),
                         border_radius=9)
        if fill > 40:
            sheen = bx + int((time.perf_counter() * 240)
                             % fill)
            pygame.draw.rect(surf, (255, 255, 255),
                             (sheen, by + 3,
                              min(36, bx + fill - sheen), 5),
                             border_radius=3)
        self._text(surf, f"{stage} · {int(frac * 100)}%",
                   w // 2, by + 30, 18, DIM, align="center")
        self._text(surf, "Esc cancels", w // 2, by + 62, 16, DIM,
                   align="center")

    def _draw_countdown(self, surf, app):
        """Countdown over the 7-lane field, not the whole screen."""
        w, h = surf.get_size()
        x0, lane_w, judge_y = self._lane_geometry(w, h)
        field_w = lane_w * 7
        cx = x0 + field_w // 2
        okey = (field_w, judge_y)
        overlay = getattr(self, "_countdown_overlay", None)
        if overlay is None or overlay[0] != okey:
            ov = pygame.Surface((field_w, judge_y), pygame.SRCALPHA)
            ov.fill((58, 36, 66, 150))
            overlay = self._countdown_overlay = (okey, ov)
        surf.blit(overlay[1], (x0, 0))
        left = app.game.countdown_left()
        n = max(1, math.ceil(left))
        frac = left - math.floor(left)
        # render digit once at max size, scale image for the
        # shrink animation (per-frame font sizes caused a font
        # cache miss + gradient rebuild every frame, ~14ms)
        base = self._combo_img(str(n), 210)
        raw = base.surf if isinstance(base, ScaledImg) else base
        scale = (150 + 60 * frac) / 210.0
        img = pygame.transform.smoothscale(
            raw, (max(1, int(raw.get_width() * scale)),
                  max(1, int(raw.get_height() * scale))))
        cy = judge_y // 2
        surf.blit(img, (cx - img.get_width() // 2,
                        cy - img.get_height() // 2 - 40))
        self._text(surf, "Esc cancels", cx, cy + 110, 18,
                   LIGHT_DIM, align="center")

    def _draw_app_results(self, surf, app):
        w, h = surf.get_size()
        game = app.game
        self._app_bg(surf)
        card = pygame.Rect(w // 2 - 380, 44, 760, h - 110)
        self._card(surf, card, PANEL, PANEL_BORDER, alpha=124)
        r = game.result or {}
        self._text(surf, "RESULTS" + (" (ended early)"
                                      if r.get("early")
                                      and r.get("completion", 1) < 0.999
                                      else ""), w // 2, 70, 40, TEXT,
                   True, align="center")
        if app.detail:
            self._text(surf, app.detail["title"], w // 2, 124, 24,
                       ARTIST_COLOR, True, w - 80, "center")
        grade = r.get("grade", "-")
        gcol = GRADE_COLORS.get(grade, TEXT)
        self._text(surf, grade, w // 2 - 190, 180, 150, gcol, True,
                   align="center", outline=(255, 255, 255))
        if library.is_all_combo(r):
            self._ac_badge(surf, w // 2 - 190, 180, 150)
        self._text(surf, f"{r.get('score', 0):,}", w // 2 + 130, 215,
                   56, TEXT, True, align="center")
        self._text(surf, f"accuracy {r.get('accuracy', 0) * 100:.1f}%   "
                         f"max combo {r.get('max_combo', 0)}",
                   w // 2 + 130, 292, 24, ACCENT, align="center")
        counts = library.normalize_counts(r.get("counts", game.counts))
        if self.frosted:
            # glass stats strip behind the judgment counts
            self._card(surf, pygame.Rect(w // 2 - 330, 368, 660, 48),
                       PANEL, PANEL_BORDER, radius=12, alpha=168)
        self._text(surf, f"PERFECT {counts['PERFECT']}   "
                         f"GREAT {counts['GREAT']}   "
                         f"GOOD {counts['GOOD']}   MISS {counts['MISS']}   "
                         f"BAD {counts['BAD']}",
                   w // 2, 380, 24, TEXT, align="center")
        lines = []
        if r.get("rank"):
            lines.append(f"Leaderboard rank #{r['rank']} at "
                         f"{r.get('speed_pct')}% BPM")
        lines.append(f"completion {r.get('completion', 1) * 100:.0f}% · "
                     f"scroll x{fmt_scroll(r.get('scroll', game.scroll))}")
        y = 430
        if self.frosted and lines:
            self._card(surf, pygame.Rect(w // 2 - 330, y - 8, 660,
                                         len(lines) * 34 + 14),
                       PANEL_SEL, PANEL_BORDER, radius=12, alpha=150)
        for line in lines:
            self._text(surf, line, w // 2, y, 21, (22, 150, 84),
                       align="center")
            y += 34
        self._text(surf, "Enter / Esc song page · F2 retry",
                   w // 2, h - 70, 19, DIM, align="center")

    def _draw_empty(self, surf):
        w, h = surf.get_size()
        lines = [
            ("BublCan Player", 40, True, TEXT),
            ("Run from the command line: python player.py song.vos", 20, False, DIM),
        ]
        y = h // 2 - 90
        for text, size, bold, color in lines:
            text = self._fit(text, size, bold, w - 48)
            img = self.font(size, bold).render(text, True, color)
            surf.blit(img, ((w - img.get_width()) // 2, y))
            y += size + 26

    def _lane_geometry(self, w, h):
        # keep the field frame clear of the bottom status bar
        judge_y = min(int(h * 0.82), h - 168)
        if w >= 900:
            # original proportions: tall narrow field on the left,
            # information panel on the right
            lane_w = int(min(w * 0.44, h * 0.52)) // 7
            x0 = int(w * 0.10)
        else:
            lane_w = min(88, int(w * 0.72) // 7)
            x0 = (w - lane_w * 7) // 2
        return x0, lane_w, judge_y

    def _in_trim_loop(self, game):
        return (game.loop_section is not None
                and game.loop_section.idx < 0
                and bool(game.learn_buckets))

    def _field_rect(self, w, h):
        """Gameplay field clip: single source of truth shared by
        normal play, learning preview and trim practice."""
        x0, lane_w, judge_y = self._lane_geometry(w, h)
        return pygame.Rect(x0 - 8, 0, lane_w * 7 + 16,
                           judge_y + 120)

    def _side_panel_rect(self, w, h):
        """Right side-panel area of the normal gameplay screen
        (the NOW PLAYING..SETTINGS card column, design y 36..698
        scaled to fit above the status bar). The learning panel
        occupies this exact rect."""
        if w < 900:
            return pygame.Rect(28, 84, w - 56, h - 140)
        x0, lane_w, _jy = self._lane_geometry(w, h)
        px = x0 + lane_w * 7 + 44
        s = max(0.55, min(1.0, (h - 56 - 36) / 662.0))
        return pygame.Rect(px, 36, w - px - 28, int(662 * s))

    def _learning_panel_rect(self, w, h):
        """Learning panel = normal gameplay side panel rect, in
        both preview (edit) and practice."""
        return self._side_panel_rect(w, h)

    def _learning_field_rect(self, w, h):
        """Learning field = normal gameplay field rect."""
        return self._field_rect(w, h)

    def _field_center(self, w, h):
        x0, lane_w, _ = self._lane_geometry(w, h)
        return x0 + lane_w * 7 // 2

    def _lane_bg(self, lane_w, h):
        key = (lane_w, h)
        img = getattr(self, "_lane_bg_cache", None)
        if img is not None and img[0] == key:
            return img[1]
        surf = pygame.Surface((lane_w * 7, h))
        for lane in range(7):
            color = LANE_BG if lane % 2 == 0 else LANE_BG_ALT
            if lane == 3:
                color = (72, 50, 96)   # center lane, lighter plum
            pygame.draw.rect(surf, color, (lane * lane_w, 0, lane_w, h))
            pygame.draw.line(surf, (92, 70, 104),
                             (lane * lane_w, 0), (lane * lane_w, h))
        pygame.draw.line(surf, (92, 70, 104),
                         (lane_w * 7 - 1, 0), (lane_w * 7 - 1, h))
        self._lane_bg_cache = (key, surf)
        return surf

    def _visible_note_states(self, game, pos, look_ahead,
                             preview=False):
        """Notes to draw in the field.  Practice (loop_section
        set, not preview) shows ONLY notes whose head is inside
        the trim window: no pad notes before/after, count-in is
        an empty field.  Preview scrub shows the full chart."""
        lo = bisect.bisect_left(
            game._user_times,
            pos - 4.0 - getattr(game, "_max_note_dur", 0.0))
        hi = bisect.bisect_right(game._user_times, pos + look_ahead)
        return [ns for ns in game.note_states[lo:hi]
                if ns.note.lane >= 0 and ns.state != "covered"
                and game.note_tail_time(ns.note) >= pos - 4.0
                and (preview or game._active(ns.note))]

    def _draw_keys(self, surf, game, x0, lane_w, judge_y):
        """Square key caps under the judgment line. Drawn last
        (topmost field layer) so notes/effects never cover
        them; held = lit and pressed down."""
        now = time.perf_counter()
        for lane in range(7):
            x = x0 + lane * lane_w
            held = lane in game.held or now < self._pressed_until[lane]
            cap_y, cap_h = judge_y + 16 + (5 if held else 0), 46
            surf.blit(self._key_cap(lane, held, lane_w, cap_h),
                      (x + 3, cap_y))

    def _draw_lanes(self, surf, game, pos_override=None,
                    preview=False, draw_keys=True):
        w, h = surf.get_size()
        x0, lane_w, judge_y = self._lane_geometry(w, h)
        px_per_sec = BASE_PX_PER_SEC * game.scroll * (h / 800.0)
        pos = game.pos if pos_override is None else pos_override
        now = time.perf_counter()
        # ---- lane backgrounds (cached), hit flash, key beams
        if not getattr(self, "_dynamic_only", False):
            surf.blit(self._lane_bg(lane_w, h), (x0, 0))
        if getattr(self, "_static_build", False):
            return
        for lane in range(7):
            x = x0 + lane * lane_w
            flash = self._lane_flash.get(lane)
            if flash and now - flash[0] < 0.22:
                f = 1.0 - (now - flash[0]) / 0.22
                tint = {"PERFECT": (70, 130, 160), "GREAT": (60, 140, 95),
                        "GOOD": (140, 120, 60), "HOLD": (90, 85, 60)
                        }.get(flash[1], (60, 60, 80))
                overlay = pygame.Surface((lane_w, h), pygame.SRCALPHA)
                overlay.fill((*tint, int(90 * f)))
                surf.blit(overlay, (x, 0))
            if lane in game.held or now < self._pressed_until[lane]:
                # beam rising from the key to 1/3 of the field,
                # strongest at the judgment line, fading upward
                beam_h = int(judge_y / 3)
                surf.blit(self._beam(lane, lane_w, beam_h),
                          (x, judge_y - beam_h))

        # ---- beat / bar lines scrolling with the chart
        tm = game.chart.tempo_map
        look_ahead = (judge_y + 60) / px_per_sec * game.speed
        tt_lo = tm.sec_to_tt(max(pos - 0.4, 0))
        tt_hi = tm.sec_to_tt(pos + look_ahead)
        beat = int(tt_lo // 768) * 768
        while beat <= tt_hi:
            t_beat = tm.tt_to_sec(beat)
            y = judge_y - (t_beat - pos) / game.speed * px_per_sec
            if 0 <= y <= judge_y:
                is_bar = (beat % 3072 == 0)
                pygame.draw.line(surf, (150, 120, 165) if is_bar else (96, 74, 110),
                                 (x0, y), (x0 + 7 * lane_w, y),
                                 2 if is_bar else 1)
            beat += 768
        # ---- beat pulse halo inside the field (above lane bg,
        # below notes, so it is not hidden by the lane columns)
        tt = tm.sec_to_tt(max(pos, 0))
        beat_phase = (tt % 768) / 768
        bar_phase = (tt % 3072) / 3072
        strength = max(0.0, 1.0 - beat_phase * 3) * 0.5 \
            + max(0.0, 1.0 - bar_phase * 6) * 0.5
        if strength > 0.02:
            # additive so the halo actually brightens the lanes
            surf.blit(self._halo(7 * lane_w, judge_y, strength), (x0, 0),
                      special_flags=pygame.BLEND_RGBA_ADD)
        # ---- notes, layered: missed/broken/skipped faint in
        # background first. In practice, notes outside the trim
        # are not drawn at all (no pad notes; see
        # _visible_note_states). Skipped notes (seeked past in
        # normal play) must not look playable: they used to
        # draw as full-width lane-colored columns on top of the
        # square keys, indistinguishable from live holds.
        # reach back past the longest note in the chart: a fixed
        # 4 s window made holds longer than 4 s (2226 has 12 s
        # holds) vanish at head+4 s while still being held.
        # Filter by tail so the wider slice stays cheap.
        visible = self._visible_note_states(game, pos, look_ahead,
                                            preview=preview)
        past_cutoff = pos - 130 * game.speed / px_per_sec
        for ns in visible:
            if preview:
                continue    # frozen chart: everything live, below
            if ns.state in ("missed", "broken") \
                    and game.note_tail_time(ns.note) >= past_cutoff:
                self._draw_note(surf, game, ns, x0, lane_w, judge_y,
                                px_per_sec, pos, faint=True)
            elif ns.state == "skipped" \
                    and ns.note.t >= pos - game.miss_window * game.speed:
                # only upcoming skipped notes show, thin and
                # gray (normal play seek); one whose
                # head is already behind us -- a seek landing inside
                # a hold -- is gone, not a column over the keys
                self._draw_note(surf, game, ns, x0, lane_w, judge_y,
                                px_per_sec, pos, faint=True)
        # ---- live notes above faint misses
        for ns in visible:
            if preview:
                # scrub/preview: draw the chart as authored at the
                # playhead, whatever state a previous run left the
                # notes in (covered already filtered from visible)
                if ns.note.t + ns.note.dur >= past_cutoff:
                    self._draw_note(surf, game, ns, x0, lane_w,
                                    judge_y, px_per_sec, pos,
                                    faint=False, preview=True)
            elif ns.state not in ("missed", "broken", "skipped", "hit") \
                    and (ns.state == "holding"
                         or game.note_tail_time(ns.note)
                         >= past_cutoff):
                self._draw_note(surf, game, ns, x0, lane_w, judge_y,
                                px_per_sec, pos, faint=False)
        if game.ghost and not preview:
            lo = bisect.bisect_left(game._all_times, pos - 0.1)
            hi = bisect.bisect_right(game._all_times, pos + look_ahead)
            for note in game.chart.notes[lo:hi]:
                if note.is_user or not game._active(note):
                    continue
                dt = (note.t - pos) / game.speed
                y = judge_y - dt * px_per_sec
                frac = max(0.0, min(1.0, (note.pitch - 36) / 60))
                x = x0 + frac * 7 * lane_w
                pygame.draw.circle(surf, (80, 86, 104), (int(x), int(y)), 3)
        # ---- judgment line above notes, keys topmost (unless
        # the caller draws effects first and keys after them)
        surf.blit(self._judge_glow(7 * lane_w), (x0, judge_y - 9))
        pygame.draw.line(surf, (255, 220, 140), (x0, judge_y),
                         (x0 + 7 * lane_w, judge_y), 3)
        if draw_keys:
            self._draw_keys(surf, game, x0, lane_w, judge_y)

    def _draw_note(self, surf, game, ns, x0, lane_w, judge_y,
                   px_per_sec, pos, faint, preview=False):
        note = ns.note
        dt = (note.t - pos) / game.speed
        y = judge_y - dt * px_per_sec
        # cull: the visible window reaches 4 s into the past (for
        # active holds), but notes already below the keys or above
        # the field must not be drawn -- at dense sections that was
        # dozens of clipped gradient columns per frame
        tail_t = (note.t + note.dur if preview
                  else game.note_tail_time(note))
        if is_hold_note(note):
            y_tail_c = judge_y - (tail_t - pos) \
                / game.speed * px_per_sec
            if y_tail_c > judge_y + 110 or y < -40:
                return
        elif y > judge_y + 110 or y < -40:
            return
        # nearly full lane width: simultaneous adjacent notes
        # leave only a 1px seam between them
        x = x0 + note.lane * lane_w
        nw = lane_w - 1
        if faint:
            # missed/broken: barely above background gray, thinner;
            # skipped: a step lighter so it reads as "not counted"
            # rather than missed, but still thin and behind the keys
            if ns.state == "skipped":
                color = (58, 62, 74)
                head_color = (70, 74, 88)
            else:
                color = (43, 37, 43)
                head_color = (50, 43, 50)
        else:
            color = LANE_COLORS[note.lane]
            if ns.state == "holding":
                color = tuple(min(255, c + 70) for c in color)
            head_color = color
        if is_hold_note(note):
            tail_dt = (tail_t - pos) / game.speed
            y_tail = judge_y - tail_dt * px_per_sec
            # holding/pending/preview hold bodies never cross the
            # judgment line: the held portion is consumed at the
            # line. Broken/missed holds are the exception below.
            bottom = judge_y if ns.state == "holding" \
                else min(y, judge_y)
            if faint and ns.state in ("broken", "missed"):
                # broken/missed hold does NOT vanish or stop at
                # the line: like a missed tap it keeps falling
                # through the judgment line, slightly faded, and
                # slides UNDER the key squares (keys draw last).
                # Re-pressing cannot revive it (press_lane only
                # judges pending notes) and spawns no bubbles (not
                # in _holding). Missed taps stay faint (below).
                rem_bottom = y
                if rem_bottom > y_tail:
                    # cap the top at the field edge: a 12 s hold's
                    # tail can be thousands of px above the screen
                    top = max(y_tail, -4)
                    dim = tuple(int(c * 0.55 + 18)
                                for c in LANE_COLORS[note.lane])
                    pygame.draw.rect(surf, dim,
                                     (x, top, nw, rem_bottom - top))
                    edge = tuple(int(c * 0.7) for c in dim)
                    pygame.draw.rect(surf, edge,
                                     (x, top, nw, rem_bottom - top), 2)
            elif bottom > y_tail:
                if faint:
                    pygame.draw.rect(surf, color,
                                     (x + nw // 3, y_tail, nw // 3,
                                      bottom - y_tail), border_radius=4)
                else:
                    # gradient column in the lane's own color,
                    # bright at the judgment end
                    bw = nw
                    bx = x + (nw - bw) // 2
                    height = bottom - y_tail
                    min_h = max(14, int(nw * 0.34))
                    if height < min_h:
                        y_tail = bottom - min_h
                        height = min_h
                    # cap at field height: while holding, height
                    # shrinks every frame, so an uncapped 12 s
                    # hold (thousands of px at high scroll) would
                    # allocate a huge gradient surface per frame.
                    # The tail end is off-screen in that case, so
                    # truncating the top changes nothing visible
                    # except gradient spread.
                    max_h = judge_y + 120
                    if height > max_h:
                        y_tail = bottom - max_h
                        height = max_h
                    # head extends half a tap-note height past
                    # its center; the tail end insets half a
                    # tap-note height before its center, so the
                    # column spans exactly head-center to
                    # tail-center (flat ends, no capsule cap).
                    # While holding, the head is consumed at the
                    # line, so only the tail inset applies.
                    half = max(14, int(nw * 0.34)) // 2
                    ext_top = y_tail + half
                    ext_h = height - half + (0 if ns.state == "holding"
                                             else half)
                    surf.blit(self._hold_img(note.lane, bw, ext_h),
                              (bx, ext_top))
                    edge = tuple(int(c * 0.55 + 70)
                                 for c in LANE_COLORS[note.lane])
                    pygame.draw.rect(surf, edge,
                                     (bx, ext_top, bw, ext_h), 3)
        if is_hold_note(note):
            pass    # column only: no separate head or tail drawn
        else:
            kind = "skipped" if ns.state == "skipped" else \
                "faint" if faint else "live"
            img = self._note_img(note.lane, kind, nw)
            surf.blit(img, (x, y - img.get_height() // 2))

    def _draw_ghosts(self, surf, x0, lane_w, judge_y):
        """Hit note briefly expands and fades instead of vanishing."""
        now = time.perf_counter()
        alive = []
        for lane, grade, t0 in self._ghosts:
            age = now - t0
            if age > 0.16:
                continue
            alive.append((lane, grade, t0))
            frac = age / 0.16
            base = LANE_COLORS[lane]
            color = tuple(int(BG[i] + (255 - BG[i]) * (1 - frac) * 0.85
                              + (base[i] - BG[i]) * frac * 0.4)
                          for i in range(3))
            nw = int((lane_w - 2) * (1 + frac * 0.45))
            nh = int(16 * (1 + frac * 1.6))
            cx = x0 + lane * lane_w + lane_w // 2
            pygame.draw.rect(surf, color,
                             (cx - nw // 2, judge_y - nh // 2, nw, nh),
                             border_radius=6)
        self._ghosts = alive

    def _draw_hud(self, surf, game, fps, refresh_hz, app=None):
        w, h = surf.get_size()
        if getattr(self, "_static_build", False):
            if w >= 900 and not self._in_trim_loop(game):
                self._draw_panel(surf, game)
            return
        chart = game.chart
        hz = f" / {refresh_hz}Hz" if refresh_hz else ""
        right = f"{fps:.0f} fps{hz}"
        img = self.font(16).render(right, True, DIM)
        surf.blit(img, (w - img.get_width() - 18, 7))
        if w < 900:      # wide windows show the title in the panel
            title = f"{chart.title} — {chart.artist}  Lv{chart.level}"
            title = self._fit(title, 20, True,
                              w - img.get_width() - 54)
            surf.blit(self.font(20, True).render(title, True, TEXT), (18, 3))

        # combo + judgment (combo bounces on every increment)
        if game.combo != self._last_combo:
            if game.combo > self._last_combo:
                self._combo_pop_t = time.perf_counter()
            self._last_combo = game.combo
        if game.combo >= 2:
            text = str(game.combo)
            age = time.perf_counter() - self._combo_pop_t
            pop = 1.0 + 0.20 * max(0.0, 1.0 - age / 0.16) ** 1.5
            size = int(96 * pop) // 4 * 4
            img = self._combo_img(text, size)
            outline = self.font(size, True).render(text, True, (18, 22, 34))
            tx = self._field_center(w, h) - img.get_width() // 2
            ty = int(h * 0.09)
            for dx, dy in ((-4, 0), (4, 0), (0, -4), (0, 4)):
                surf.blit(outline, (tx + dx, ty + dy))
            surf.blit(img, (tx, ty))
        if game.last_judgment:
            grade, dt_ms, when = game.last_judgment
            age = time.perf_counter() - when
            if age < 0.6:
                color = {"PERFECT": (120, 230, 255), "GREAT": (140, 255, 170),
                         "GOOD": (255, 220, 130), "MISS": (255, 120, 140),
                         "BAD": (255, 120, 140)}[grade]
                text = grade if grade in ("MISS", "BAD") or \
                    not game.debug else f"{grade} {dt_ms:+.0f}ms"
                pop = int(34 + 16 * max(0.0, 1.0 - age / 0.18)) // 2 * 2
                img = self.font(pop, True).render(text, True, color)
                outline = self.font(pop, True).render(text, True, (10, 10, 16))
                tx = self._field_center(w, h) - img.get_width() // 2
                ty = int(h * 0.09) + 128   # just under the combo
                for dx, dy in ((-2, 0), (2, 0), (0, -2), (0, 2)):
                    surf.blit(outline, (tx + dx, ty + dy))
                surf.blit(img, (tx, ty))

        if self._in_trim_loop(game):
            # trim loop: learning panel replaces the normal side
            # cards at the exact preview position/size, playhead
            # tracking the loop position
            self._draw_learning_panel(
                surf, game, None, self._learning_panel_rect(w, h),
                looping=True)
        elif w >= 900:
            if getattr(self, "_dynamic_only", False):
                self._draw_panel_dynamic(surf, game)
            else:
                self._draw_panel(surf, game)
        # progress bar under the play field, with time
        pos = max(0.0, min(game.pos, chart.duration))
        frac = max(0.0, min(1.0, pos / chart.duration)) \
            if chart.duration else 0
        x0, lane_w, _jy = self._lane_geometry(w, h)
        fw = lane_w * 7
        bar_y = h - 58
        pygame.draw.rect(surf, (210, 226, 238),
                         (x0, bar_y, fw, 11), border_radius=5)
        pygame.draw.rect(surf, ACCENT,
                         (x0, bar_y, int(fw * frac), 11),
                         border_radius=5)
        tlabel = (f"{practice.fmt_time(pos)} / "
                  f"{practice.fmt_time(chart.duration)}")
        if game.loop_section is not None:
            tlabel += f"   loop: {game.loop_section.label}"
        elif not game.playing and game.mode == "play":
            tlabel += "   paused (F1 to resume)"
        if not game.has_audio:
            tlabel += "   silent mode"
        self._text(surf, tlabel, x0 + fw // 2, bar_y + 15, 19,
                   TEXT, True, align="center")
        msg_active = game.message and \
            time.perf_counter() < game.message_until
        if msg_active:
            msg = self._fit(game.message, 17, True, int(w * 0.42))
            img = self.font(17, True).render(msg, True, ACCENT)
            pill = pygame.Rect(w - img.get_width() - 42, h - 52,
                               img.get_width() + 24, 34)
            overlay = pygame.Surface(pill.size, pygame.SRCALPHA)
            pygame.draw.rect(overlay, (255, 255, 255, 190),
                             overlay.get_rect(), border_radius=17)
            surf.blit(overlay, pill.topleft)
            surf.blit(img, (pill.x + 12, pill.y + 6))
        # empty-press diagnostic: did the key register, how far off?
        if game.debug and game.last_press:
            lane, nearest_ms, when = game.last_press
            if time.perf_counter() - when < 0.9:
                if nearest_ms is None:
                    text = f"{LANE_LABELS[lane]} empty press - no note nearby"
                elif nearest_ms > 0:
                    text = f"{LANE_LABELS[lane]} empty press - {nearest_ms:.0f}ms early"
                else:
                    text = f"{LANE_LABELS[lane]} empty press - {-nearest_ms:.0f}ms late"
                img = self.font(20, True).render(text, True, WEAK)
                surf.blit(img, ((w - img.get_width()) // 2, int(h * 0.62)))

    def _draw_panel_dynamic(self, surf, game):
        """Per-frame panel update over the static panel: only
        counts, accuracy, max combo, settings lines."""
        w, h = surf.get_size()
        panel = self._side_panel_rect(w, h)
        px, pw = panel.x, panel.w
        if pw < 240:
            return
        s = panel.h / 662.0
        def Y(dy):
            return int(36 + (dy - 36) * s)
        def F(size):
            return max(11, int(round(size * s)))
        def erase(y, height):
            pygame.draw.rect(surf, PANEL,
                             (px + 8, Y(y), pw - 16, int(height * s)))
        rows = [("PERFECT", (18, 132, 178)), ("GREAT", (22, 150, 84)),
                ("GOOD", (196, 132, 10)), ("MISS", WEAK),
                ("BAD", (220, 70, 110))]
        total = max(1, sum(game.counts.values()))
        for i, (name, color) in enumerate(rows):
            y = Y(202 + i * 42)
            n = game.counts[name]
            erase(202 + i * 42, 40)
            surf.blit(self.font(F(19), True).render(name, True, color),
                      (px + 20, y))
            img = self.font(F(19), True).render(str(n), True, TEXT)
            surf.blit(img, (px + pw - 20 - img.get_width(), y))
            bar_y = y + int(24 * s)
            pygame.draw.rect(surf, (224, 233, 238),
                             (px + 20, bar_y, pw - 40, max(3, int(7 * s))),
                             border_radius=4)
            pygame.draw.rect(surf, color,
                             (px + 20, bar_y, int((pw - 40) * n / total),
                              max(3, int(7 * s))),
                             border_radius=4)
        erase(456, 96)
        acc = game.accuracy()
        text = f"{acc * 100:.1f}%" if acc is not None else "--.-%"
        surf.blit(self._combo_img(text, F(50), candy=True), (px + 20, Y(456)))
        surf.blit(self.font(F(18)).render(f"max combo {game.max_combo}",
                                          True, DIM), (px + 20, Y(524)))
        erase(614, 72)
        line1 = self._fit(f"BPM {int(round(game.speed * 100))}%   "
                          f"scroll x{fmt_scroll(game.scroll)}", F(20), False, pw - 40)
        surf.blit(self.font(F(20)).render(line1, True, TEXT),
                  (px + 20, Y(614)))
        line2 = self._fit(f"keysound {'ON' if game.keysound else 'OFF'} (F8) · "
                          f"offset {game.offset_ms:+.0f}ms",
                          F(18), False, pw - 40)
        surf.blit(self.font(F(18)).render(line2, True, DIM),
                  (px + 20, Y(648)))

    def _draw_panel(self, surf, game):
        w, h = surf.get_size()
        panel = self._side_panel_rect(w, h)
        px, pw = panel.x, panel.w
        if pw < 240:
            return
        chart = game.chart
        # The panel is designed for a 36..698 column; scale it down
        # (cards, offsets and fonts together) so it always ends above
        # the status bar instead of sliding under it on short windows.
        s = panel.h / 662.0

        def Y(design_y):
            return int(36 + (design_y - 36) * s)

        def F(size):
            return max(11, int(round(size * s)))

        def card(y, ch, title):
            r = pygame.Rect(px, Y(y), pw, int(ch * s))
            pygame.draw.rect(surf, PANEL_SHADOW, r.move(3, 4),
                             border_radius=16)
            pygame.draw.rect(surf, PANEL, r, border_radius=16)
            pygame.draw.rect(surf, PANEL_BORDER, r, 1, border_radius=16)
            surf.blit(self.font(F(15), True).render(title, True, DIM),
                      (px + 20, Y(y) + int(12 * s)))
            return r

        card(36, 118, "NOW PLAYING")
        tx = px + 20
        text_w = pw - 40
        if getattr(chart, "bg_path", "") or getattr(chart, "bg_bytes", b""):
            m = int(10 * s)
            bw = int(118 * s)
            self._draw_bg_panel(
                surf, chart.bg_path or chart.bg_bytes,
                pygame.Rect(px + pw - m - bw, Y(36) + m,
                            bw, int(118 * s) - 2 * m))
            text_w = pw - 40 - bw - 14
        title = self._fit(chart.title, F(22), True, text_w)
        surf.blit(self.font(F(22), True).render(title, True, TEXT),
                  (tx, Y(64)))
        artist = self._fit(f"{chart.artist} · Lv{chart.level}",
                           F(18), False, text_w)
        surf.blit(self.font(F(18)).render(artist, True, DIM),
                  (tx, Y(100)))
        surf.blit(self.font(F(16)).render(
            f"{practice.fmt_time(chart.duration)} · "
            f"BPM {chart.tempo_map.bpm:.0f}", True, DIM),
            (tx, Y(128)))

        card(170, 238, "JUDGMENT")
        rows = [("PERFECT", (18, 132, 178)), ("GREAT", (22, 150, 84)),
                ("GOOD", (196, 132, 10)), ("MISS", WEAK),
                ("BAD", (220, 70, 110))]
        total = max(1, sum(game.counts.values()))
        for i, (name, color) in enumerate(rows):
            y = Y(202 + i * 42)
            n = game.counts[name]
            surf.blit(self.font(F(19), True).render(name, True, color),
                      (px + 20, y))
            img = self.font(F(19), True).render(str(n), True, TEXT)
            surf.blit(img, (px + pw - 20 - img.get_width(), y))
            bar_y = y + int(24 * s)
            pygame.draw.rect(surf, (224, 233, 238),
                             (px + 20, bar_y, pw - 40, max(3, int(7 * s))),
                             border_radius=4)
            pygame.draw.rect(surf, color,
                             (px + 20, bar_y, int((pw - 40) * n / total),
                              max(3, int(7 * s))),
                             border_radius=4)

        card(424, 140, "ACCURACY")
        acc = game.accuracy()
        text = f"{acc * 100:.1f}%" if acc is not None else "--.-%"
        # same silver gradient as the combo number (the old
        # yellow-green read as dated next to it)
        surf.blit(self._combo_img(text, F(50), candy=True), (px + 20, Y(456)))
        surf.blit(self.font(F(18)).render(f"max combo {game.max_combo}",
                                          True, DIM), (px + 20, Y(524)))

        card(580, 118, "SETTINGS")
        line1 = self._fit(f"BPM {int(round(game.speed * 100))}%   "
                          f"scroll x{fmt_scroll(game.scroll)}", F(20), False, pw - 40)
        surf.blit(self.font(F(20)).render(line1, True, TEXT),
                  (px + 20, Y(614)))
        line2 = self._fit(f"keysound {'ON' if game.keysound else 'OFF'} (F8) · "
                          f"offset {game.offset_ms:+.0f}ms",
                          F(18), False, pw - 40)
        surf.blit(self.font(F(18)).render(line2, True, DIM),
                  (px + 20, Y(648)))

    def _ensure_learning_data(self, game):
        chart = game.chart
        if chart is None or game.learn_buckets:
            return
        game.learn_total_bars = practice.chart_total_bars(chart)
        game.learn_plays = practice.recorded_plays(
            game.stats, chart.song_key)
        game.learn_buckets = practice.histogram(
            chart, game.learn_plays)
        if game.learn_trim == (0, 1):
            game.learn_trim = practice.saved_trim(
                game.stats, chart.song_key,
                game.learn_total_bars) or practice.default_trim(
                chart, game.learn_plays)
            game.learn_playhead_tt = \
                game.learn_trim[0] * practice.BAR_TT

    def _draw_learning(self, surf, game, app=None):
        """Integrated learning screen (mockup v4): gameplay layout
        with the chart frozen at the preview playhead on the left
        (scrubbing updates it in real time, Space preview scrolls
        it), and the histogram + trim slider panel replacing the
        normal side cards on the right."""
        w, h = surf.get_size()
        # same background as gameplay (pastel), not the app sky
        self.present_bg = ("game", None)
        if not getattr(self, "skip_bg", False):
            surf.blit(self._background(w, h), (0, 0))
        chart = game.chart
        if chart is None:
            return
        self._ensure_learning_data(game)
        if w < 900:
            # narrow window: panel only, full width
            self._draw_learning_panel(
                surf, game, app, self._learning_panel_rect(w, h))
            return
        # left: 7-lane field frozen at the preview playhead.
        # Same lane geometry and field rect as normal gameplay.
        x0, lane_w, judge_y = self._lane_geometry(w, h)
        surf.set_clip(self._learning_field_rect(w, h))
        self._draw_lanes(surf, game,
                         pos_override=game.learn_preview_pos,
                         preview=True)
        surf.set_clip(None)
        # playhead position chip on the field
        tm = chart.tempo_map
        ph_t = tm.tt_to_sec(game.learn_playhead_tt)
        ph_bar = game.learn_playhead_tt // practice.BAR_TT + 1
        icon = "❚❚" if game.learn_previewing else "▶"
        label = f"{icon}  {practice.fmt_time(ph_t)} · bar {ph_bar}"
        lw = self.font(18, True).render(label, True, TEXT) \
            .get_width() + 36
        pill = pygame.Rect(x0 + 10, 112, lw, 36)
        overlay = pygame.Surface(pill.size, pygame.SRCALPHA)
        pygame.draw.rect(overlay, (24, 18, 36, 205), overlay
                         .get_rect(), border_radius=18)
        surf.blit(overlay, pill.topleft)
        self._text(surf, label, pill.centerx, pill.y + 7, 18,
                   (255, 255, 255), True, align="center")
        # right: learning panel instead of the normal side cards
        # (same rect the practice panel uses)
        self._draw_learning_panel(
            surf, game, app, self._learning_panel_rect(w, h))

    def _draw_learning_panel(self, surf, game, app, panel,
                             looping=False):
        """Histogram + dual-anchor trim slider + preview playhead
        + stats + practice button, inside `panel`. With
        looping=True it is display-only (playhead tracks the
        practice pass, no click
        regions) and replaces the gameplay side cards."""
        chart = game.chart
        if chart is None:
            return
        self._ensure_learning_data(game)
        total_bars = game.learn_total_bars
        start_bar, end_bar = game.learn_trim
        plays_n = len(game.learn_plays)
        # opaque panel like the gameplay side cards (the glass
        # backdrop is the app sky, which no longer matches)
        _frosted, self.frosted = self.frosted, False
        self._card(surf, panel)
        self.frosted = _frosted
        cx0, cx1 = panel.x + 48, panel.right - 28
        cy0 = panel.y + 120
        cy1 = panel.y + panel.h - 272   # chart bottom
        self._text(surf, "Learning Mode", panel.x + 24,
                   panel.y + 14, 26, TEXT, True)
        stem = os.path.splitext(chart.file_name)[0]
        sub = (f"#{stem} · Lv {chart.level} · "
               f"{int(round(game.speed * 100))}% BPM · "
               f"scroll x{fmt_scroll(game.scroll)} · "
               + (f"last {plays_n} play{'s' if plays_n != 1 else ''}"
                  if plays_n else "no plays recorded yet"))
        self._text(surf, sub, panel.x + 24, panel.y + 46, 15, DIM,
                   max_w=panel.w - 48)
        state = "Practicing" if looping else (
            "Preview playing" if game.learn_previewing
            else "Preview paused")
        self._text(surf, state, panel.right - 24, panel.y + 18,
                   15, (10, 140, 130), True, align="right")
        self._text(surf, "Density + errors", panel.x + 24,
                   panel.y + 72, 19, TEXT, True)
        per = practice.bucket_bars(total_bars)
        self._text(surf, f"notes / {per} bar"
                   f"{'s' if per != 1 else ''}",
                   panel.x + 24, panel.y + 94, 13, DIM)
        # legend
        lx = panel.right - 24
        for label, color in (("MISS", (232, 64, 72)),
                             ("BAD", (245, 158, 44)),
                             ("Notes", (86, 156, 232))):
            tw = self.font(15, True).render(label, True, TEXT) \
                .get_width()
            lx -= tw
            self._text(surf, label, lx, panel.y + 74, 15, TEXT,
                       True)
            lx -= 26
            pygame.draw.rect(surf, color, (lx, panel.y + 76, 18, 14),
                             border_radius=4)
            lx -= 16
        buckets = game.learn_buckets
        # error segments show the per-play average, so their share
        # of the column reads as error rate (not 5 plays stacked)
        err_div = max(1, plays_n)
        max_notes = max((b["notes"] + (b["bad"] + b["miss"]) / err_div
                         for b in buckets), default=1) or 1
        step = max(10, int(round(max_notes / 3 / 10.0)) * 10)
        for val in range(0, int(max_notes) + step, step):
            y = cy1 - (cy1 - cy0) * val / max_notes
            if y < cy0 - 4:
                break
            pygame.draw.line(surf, (214, 226, 234), (cx0, y),
                             (cx1, y), 1)
            self._text(surf, str(val), cx0 - 10, y - 9, 14, DIM,
                       align="right")

        def bar_x(bar):
            return cx0 + (cx1 - cx0) * bar / total_bars

        # columns: blue density, orange BAD, red MISS stacked;
        # outside the trim window dimmed
        col_w = (cx1 - cx0) / max(1, len(buckets))
        for i, b in enumerate(buckets):
            x = cx0 + i * col_w
            bw = max(2, int(col_w - 2))
            inside = b["bar1"] > start_bar and b["bar0"] < end_bar
            scale = (cy1 - cy0) / max_notes
            y = cy1
            for count, color, dim in (
                    (b["notes"], (86, 156, 232), (178, 208, 240)),
                    (b["bad"] / err_div, (245, 158, 44),
                     (248, 205, 150)),
                    (b["miss"] / err_div, (232, 64, 72),
                     (244, 170, 172))):
                if not count:
                    continue
                bh = max(2, int(count * scale))
                pygame.draw.rect(
                    surf, color if inside else dim,
                    (int(x + 1), y - bh, bw, bh), border_radius=2)
                y -= bh
        # selected-range frame + playhead line through the chart
        sel = pygame.Rect(bar_x(start_bar), cy0 - 14,
                          max(4, bar_x(end_bar) - bar_x(start_bar)),
                          cy1 - cy0 + 26)
        pygame.draw.rect(surf, (10, 150, 140), sel, 2,
                         border_radius=10)
        ph_x = bar_x(game.learn_playhead_tt / practice.BAR_TT)
        pygame.draw.line(surf, (90, 100, 115), (ph_x, cy0 - 14),
                         (ph_x, cy1 + 12), 2)
        pygame.draw.circle(surf, (255, 255, 255), (int(ph_x),
                                                    cy0 - 14), 6)
        pygame.draw.circle(surf, (10, 150, 140), (int(ph_x),
                                                   cy0 - 14), 6, 2)
        # time + bar axis (about 6 ticks in the narrower panel)
        tm = chart.tempo_map
        tick_bars = max(1, int(round(total_bars / 6)))
        ticks = list(range(0, total_bars + 1, tick_bars))
        if ticks[-1] != total_bars:
            ticks.append(total_bars)
        for bar in ticks:
            x = bar_x(bar)
            t = tm.tt_to_sec(bar * practice.BAR_TT)
            align = "left" if bar == 0 else \
                "right" if bar == total_bars else "center"
            self._text(surf, practice.fmt_time(t), x, cy1 + 12, 14,
                       DIM, align=align)
            self._text(surf, f"bar {bar + 1}", x, cy1 + 30, 14,
                       DIM, align=align)
        # dual-anchor slider aligned with the chart axis
        sy = panel.bottom - 182
        pygame.draw.line(surf, (196, 210, 220), (cx0, sy), (cx1, sy),
                         6)
        pygame.draw.line(surf, (10, 160, 150),
                         (bar_x(start_bar), sy), (bar_x(end_bar), sy),
                         7)
        game.learn_geom = {"x0": cx0, "x1": cx1, "slider_y": sy,
                           "chart": (cx0, cy0 - 14, cx1, cy1 + 12),
                           "panel": tuple(panel)}
        regions = app.click_regions if (app is not None
                                        and not looping) else []
        regions.append((pygame.Rect(cx0, sy - 16, cx1 - cx0, 32),
                        "learn_drag", "playhead"))
        regions.append((pygame.Rect(cx0, cy0 - 14, cx1 - cx0,
                                    cy1 - cy0 + 26),
                        "learn_drag", "playhead"))
        t0, t1 = game.learn_trim_times()
        anchor_regions = []
        for anchor, bar, t, align in (
                (0, start_bar, t0, "right"), (1, end_bar, t1, "left")):
            x = bar_x(bar)
            active = game.learn_anchor == anchor and not looping
            handle = pygame.Rect(int(x) - 11, sy - 15, 22, 30)
            pygame.draw.rect(surf, (255, 255, 255), handle,
                             border_radius=9)
            pygame.draw.rect(
                surf, (10, 150, 140) if active else (120, 170, 165),
                handle, 3 if active else 2, border_radius=9)
            for dx in (-4, 0, 4):
                pygame.draw.line(surf, (10, 150, 140),
                                 (x + dx, sy - 7), (x + dx, sy + 7), 2)
            label = f"{practice.fmt_time(t)} · bar {bar + 1}" \
                if anchor == 0 else \
                f"{practice.fmt_time(t)} · bar {bar}"
            lx = x - 18 if align == "right" else x + 18
            self._text(surf, label, lx, sy + 20, 15,
                       (10, 140, 130), True, align=align)
            anchor_regions.append((handle.inflate(14, 14),
                                   "learn_drag",
                                   "start" if anchor == 0 else "end"))
        # preview playhead handle between the anchors
        ph_handle = pygame.Rect(int(ph_x) - 10, sy - 16, 20, 32)
        pygame.draw.rect(surf, (255, 255, 255), ph_handle,
                         border_radius=8)
        pygame.draw.rect(surf, (90, 100, 115), ph_handle, 2,
                         border_radius=8)
        for dx in (-3, 3):
            pygame.draw.line(surf, (90, 100, 115),
                             (ph_x + dx, sy - 8), (ph_x + dx, sy + 8),
                             2)
        regions.append((ph_handle.inflate(12, 12), "learn_drag",
                        "playhead"))
        # anchors on top: playhead parked at the trim start must
        # not steal the start handle's grab area
        regions.extend(anchor_regions)
        # preview play/pause + position, under the playhead
        ph_t = tm.tt_to_sec(game.learn_playhead_tt)
        ph_bar = game.learn_playhead_tt // practice.BAR_TT + 1
        btn_cx = max(panel.x + 70, min(panel.right - 70, int(ph_x)))
        btn = pygame.Rect(btn_cx - 62, sy + 44, 124, 24)
        pygame.draw.rect(surf, (10, 160, 150), btn, border_radius=12)
        icon = "❚❚" if (game.learn_previewing or looping) else "▶"
        self._text(surf, f"{icon} {practice.fmt_time(ph_t)} · "
                   f"bar {ph_bar}", btn.centerx,
                   btn.y + 2, 15,
                   (255, 255, 255), True, align="center")
        if not looping:
            regions.append((btn, "learn_preview", None))
        # stats line
        st = game.learn_stats()
        acc = (f"{st['accuracy'] * 100:.1f}%"
               if st["accuracy"] is not None else "—")
        stats = (f"{st['bars']} bars  ·  {st['notes']} notes  ·  "
                 f"MISS {st['miss']}  ·  BAD {st['bad']}  ·  "
                 f"acc {acc}")
        self._text(surf, stats, panel.centerx, sy + 78, 17, TEXT,
                   align="center", max_w=panel.w - 32)
        # practice button
        loop_btn = pygame.Rect(panel.centerx - 170, sy + 104, 340, 46)
        pygame.draw.rect(surf, (10, 160, 150), loop_btn,
                         border_radius=23)
        self._text(surf, "Practicing…  Esc to edit trim" if looping
                   else "▶  Practice", loop_btn.centerx,
                   loop_btn.y + 9, 22,
                   (255, 255, 255), True, align="center")
        if not looping:
            regions.append((loop_btn, "learn_loop", None))
        self._text(surf, "Esc back to learning · F3/F4 scroll" if looping
                   else "Drag anchors/playhead · Space preview · "
                        "Enter start · Esc back",
                   panel.centerx, panel.bottom - 24, 14, DIM,
                   align="center", max_w=panel.w - 24)

    def _draw_results(self, surf, game):
        w, h = surf.get_size()
        overlay = pygame.Surface((w, h), pygame.SRCALPHA)
        overlay.fill((255, 244, 248, 235))
        surf.blit(overlay, (0, 0))
        acc = game.accuracy()
        lines = [
            ("Finished", 36, True, TEXT),
            (f"PERFECT {game.counts['PERFECT']}   GREAT {game.counts['GREAT']}"
             f"   GOOD {game.counts['GOOD']}   MISS {game.counts['MISS']}"
             f"   BAD {game.counts['BAD']}",
             24, False, TEXT),
            (f"accuracy {acc * 100:.1f}%   max combo {game.max_combo}"
             if acc is not None else "", 24, False, ACCENT),
            ("section stats saved - F7 weak sections - F2 restart - Esc quit",
             20, False, DIM),
        ]
        y = h // 2 - 110
        for text, size, bold, color in lines:
            text = self._fit(text, size, bold, w - 48)
            img = self.font(size, bold).render(text, True, color)
            surf.blit(img, ((w - img.get_width()) // 2, y))
            y += size + 24


# ---------------------------------------------------------------- main
_scaled_cache = {}


def content_transform(win_size, scale):
    """(k, x, y, w, h): 1080x720 content fitted proportionally
    into any window size/ratio, times content_scale, centered."""
    scale = library.clamp_content_scale(scale)
    k = min(win_size[0] / 1080, win_size[1] / 720) * scale
    w, h = round(1080 * k), round(720 * k)
    return k, (win_size[0] - w) // 2, (win_size[1] - h) // 2, w, h


def present_content(dst, src, scale, renderer=None):
    """Background fills the whole window at native resolution;
    the 1080x720 UI components scale proportionally (any ratio,
    4K included) and center, shrunk further by content_scale."""
    k, x, y, w, h = content_transform(dst.get_size(), scale)
    if renderer is not None:
        kind, accent = getattr(renderer, "present_bg",
                               ("app", (96, 176, 224)))
        if kind == "game":
            dst.blit(renderer._background(*dst.get_size()), (0, 0))
        else:
            renderer._app_bg(dst, accent=accent, glass=False)
            renderer._draw_bg_animation(dst)
    else:
        dst.fill(BG)
    if (w, h) == src.get_size():
        dst.blit(src, (x, y))
    else:
        dest = _scaled_cache.get((w, h))
        if dest is None:
            _scaled_cache.clear()
            dest = pygame.Surface((w, h))
            _scaled_cache[(w, h)] = dest
        pygame.transform.smoothscale(src, (w, h), dest)
        dst.blit(dest, (x, y))
    return (x, y, w, h)


def _physical_mouse_pos():
    """Cursor position in actual window pixels (global mouse
    minus window position), or None if unavailable. Ground
    truth for resolve_mouse_logical: SCALED event.pos is
    supposed to be logical already, but after manual resize /
    fullscreen on Windows it can arrive in window pixels,
    which shifted clicks below the cursor."""
    try:
        gx, gy = pygame.mouse.get_pos(desktop=True)
        wx, wy = pygame.display.get_window_position()
        return (gx - wx, gy - wy)
    except Exception:
        return None


def _mouse_content_pos(pos, scale):
    """Event/get_pos mouse coords -> UI content coords,
    accounting actual window size vs logical canvas vs
    content_scale (see library.resolve_mouse_logical)."""
    try:
        # surface size (what draw_frame uses), not window size:
        # on Windows DPI scaling they can differ, which shifted
        # clicks vertically
        surf = pygame.display.get_surface()
        window_size = surf.get_size() if surf else None
    except Exception:
        window_size = None
    try:
        mouse_pos = pygame.mouse.get_pos()
    except Exception:
        mouse_pos = None
    if window_size:
        k, x, y, _w, _h = content_transform(window_size, scale)
        return ((pos[0] - x) / k, (pos[1] - y) / k)
    return pos


def _disable_ime():
    """Detach the IME from the game window (Windows).

    IME state is per-window on Windows: the console being in English
    mode does not carry over, and a fresh GUI window defaults back to
    the Chinese IME, which then swallows letter keys.  Associating a
    NULL IME context makes the window receive raw key events.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        hwnd = pygame.display.get_wm_info().get("window")
        if hwnd:
            ctypes.windll.imm32.ImmAssociateContext(hwnd, None)
    except Exception:
        pass




# ------------------------------------------------------------ app shell
def _key_code(name):
    try:
        return pygame.key.key_code(name)
    except Exception:
        return None


def _key_label(name):
    return {"space": "SPC", "escape": "Esc", "up": "Up", "down": "Down",
            "left": "Left", "right": "Right"}.get(name, name.upper())



# ------------------------------------------------- select-screen UX
# Three focus areas on the select screen, Tab cycles in this order.
SELECT_FOCUS_ORDER = ("folders", "search", "list")
FOCUS_FRAME = (40, 150, 255)     # sky-blue focus frame


def next_select_focus(current, step=1):
    """Next focus area in Tab order (wraps; unknown -> song list)."""
    if current not in SELECT_FOCUS_ORDER:
        return "list"
    i = SELECT_FOCUS_ORDER.index(current)
    return SELECT_FOCUS_ORDER[(i + step) % len(SELECT_FOCUS_ORDER)]


def hold_max_rate(count):
    """Top hold-scroll rate (items/sec) for a list of `count` items.

    Scales with list size so huge libraries stay traversable:
    clamp(count / 8, 42, 900) -- 7000 songs -> 875/sec (full
    traversal ~8 s at top speed), small lists keep 42/sec.
    """
    return max(42.0, min(900.0, (count or 0) / 8.0))


def hold_repeat_rate(elapsed, count=0):
    """Items/sec while holding Up/Down, as a function of hold time.

    Pure function (unit-tested): no repeat during the initial
    0.35 s (a tap is exactly one step), then a smoothstep ramp
    from 6 to hold_max_rate(count). Ramp takes 1.4 s for small
    lists, stretching to ~2.5 s for huge ones so the fast end
    stays controllable.
    """
    if elapsed < 0.35:
        return 0.0
    top = hold_max_rate(count)
    ramp = 1.4 + 1.1 * (top - 42.0) / (900.0 - 42.0)
    t = min(1.0, (elapsed - 0.35) / ramp)
    smooth = t * t * (3.0 - 2.0 * t)
    return 6.0 + (top - 6.0) * smooth


def page_jump(count):
    """PageUp/PageDown step: 10% of the list, clamped 10..100."""
    return max(10, min(100, (count or 0) // 10))


def spring_step(pos, vel, target, dt, stiffness=170.0, damping=24.0):
    """One semi-implicit spring step for list scroll animation.

    Slightly under-damped for a soft settle; snaps when close.
    Pure function (unit-tested for convergence).
    """
    if dt <= 0:
        return pos, vel
    dt = min(dt, 0.05)
    accel = stiffness * (target - pos) - damping * vel
    vel += accel * dt
    pos += vel * dt
    if abs(target - pos) < 0.0015 and abs(vel) < 0.02:
        return float(target), 0.0
    return pos, vel


class App:
    """Screen state machine: menu / select / detail / settings / game.

    Gameplay itself stays in Game; App owns library browsing,
    per-(song, speed) settings, leaderboards and persistence.
    """

    def __init__(self, engine, has_audio, settings=None, scores=None,
                 index=None):
        self.engine = engine
        self.has_audio = has_audio
        self.settings = settings if settings is not None \
            else library.load_settings()
        self.scores = scores if scores is not None \
            else library.load_scores()
        self.index = index or library.LibraryIndex().load_cache()
        self.game = Game(engine, has_audio)
        self.game.suppress_results_overlay = True
        self.game.on_finish = self._record_finish
        self.game.on_scroll_change = self._scroll_writeback
        self.screen = "menu"
        self.demo_phase = None      # --demo script phase
        self.demo_sandbox = False   # demo writes nothing to disk
        self.demo_at = 0.0
        self.demo_queue = []        # (time, callable) UI steps
        self.menu_cursor = 0
        self.dirty_stores = set()   # written on exit only
        self.last_replay = library.load_last_replay()
        self.message = ""
        self.message_until = 0.0
        # select state
        self.folder = "@recent"
        self.folder_cursor = 1      # Recent (after Favorites)
        self.focus = "list"          # folders | search | list
        # each folder remembers its own filter; restore the
        # default folder's (legacy last_filter migrates to it)
        self.settings["folder_filters"] = \
            library.normalize_folder_filters(
                self.settings.get("folder_filters"))
        self.search = library.get_folder_filter(
            self.settings, self.folder)
        if not self.search:
            self.search = library.normalize_last_filter(
                self.settings.get("last_filter"))
        library.set_folder_filter(self.settings, self.folder,
                                  self.search)
        self.search_caret = len(self.search)
        self.search_anchor = None   # selection anchor (None = none)
        self._search_click_at = 0.0
        # Up/Down shell-style history over recent filters:
        # index into recent_filters (None = editing own draft)
        self._search_history_index = None
        self._search_history_draft = ""
        self.settings["folder_recent_filters"] = \
            library.normalize_folder_recent_filters(
                self.settings.get("folder_recent_filters"))
        if not self.settings["folder_recent_filters"]:
            legacy = library.normalize_recent_filters(
                self.settings.get("recent_filters"))
            if legacy:
                self.settings["folder_recent_filters"] = \
                    {"@recent": legacy}
        self.settings["recent_filters"] = \
            self.settings["folder_recent_filters"].get(
                "@recent", [])
        self.entries = []
        self.cursor = 0
        # animated (fractional) cursor positions for smooth list
        # scrolling; springs chase the integer cursors in update()
        self.list_visual = 0.0
        self.list_visual_vel = 0.0
        self.folder_visual = float(self.folder_cursor)
        self.folder_visual_vel = 0.0
        # hold-to-accelerate navigation: {key, dir, focus, since,
        # last, accum} or None; driven by key state, not OS repeat
        self._nav_hold = None
        self._last_update_at = time.perf_counter()
        self.scan_state = None       # (done, total) while scanning
        self._scan_thread = None
        self._scan_cancel = False
        self.roulette = None         # {until, target, next_tick}
        self._ui_tick = synth.make_ui_sound("tick")
        self._last_ui_tick = 0.0     # throttle: no machine-gun
        self._sel_changed_at = time.perf_counter()
        self._preview_gen = 0
        self._preview_for = None
        self._preview_cache = {}
        # background threads never touch UI state directly: they
        # post results here, update() (UI thread) applies them
        self._pending_lock = threading.Lock()
        self._pending_filled = []    # detail-filled entry dicts
        self._scan_done = False
        self._scan_error = None
        self._scan_refresh_at = 0.0
        self._fill_inflight = set()  # paths being detail-filled
        # detail state
        self.detail = None           # metadata entry
        self.detail_speed = 100
        self.detail_scroll = 1.0
        self.detail_scroll_auto = True
        self.detail_focus = 0        # 0 speed, 1 scroll, 2 play
        # async song load: ONE worker thread (parallel renders fight
        # over the GIL and end up slower), jobs queued, stale
        # preloads cancelled at the next progress tick. Results land
        # via _pending_loads on the UI thread in update().
        self._load_queue = queue.Queue()
        self._load_worker = None
        self._load_job = None        # in-flight job dict or None
        self._prepared = None        # (key, prep) single-entry cache
        self._pending_loads = []     # finished job dicts
        self._preload_at = 0.0       # debounce deadline
        self.loading = None          # {key, purpose, countdown}
        self._load_lock = threading.Lock()
        # settings state
        self.settings_cursor = 1    # first selectable row
        self.rebinding = None
        self.click_regions = []
        self.apply_settings()
        if not self.settings.get("library_root"):
            # default library: bundled songs/ folder (demo chart)
            bundled = library.resource_path("songs")
            if os.path.isdir(bundled):
                self.settings["library_root"] = bundled
        if self.settings.get("library_root"):
            self.start_scan()

    # ------------------------------------------------------ settings
    def apply_settings(self):
        s = self.settings
        keys, labels = [], []
        for i in range(7):
            name = s["keys"].get(f"lane{i}", library.DEFAULT_KEYS[f"lane{i}"])
            code = _key_code(name)
            keys.append(code if code is not None else LANE_KEYS[i])
            labels.append(_key_label(name))
        LANE_KEYS[:] = keys
        LANE_LABELS[:] = labels
        self.game.offset_ms = float(s.get("offset_ms", 0.0))
        self.game.set_judge_windows_ms(
            s.get("judge_perfect_ms", 40), s.get("judge_great_ms", 80),
            s.get("judge_good_ms", 140))
        self.game.keysound = bool(s.get("keysound", True))
        self.game.ui_sounds = bool(s.get("ui_sounds", True))

    def scroll_step(self):
        return float(self.settings.get("scroll_step",
                                       library.SCROLL_STEP))

    def binding(self, action):
        return _key_code(self.settings["keys"].get(action, ""))

    def say(self, text, seconds=3.0):
        self.message = text
        self.message_until = time.perf_counter() + seconds

    def _to_detail_guarded(self):
        """Return to detail: flush queued Esc presses. The Esc
        latch (one physical press = one level back, release to
        re-arm) prevents cascading, so no timed guard is needed
        and the next Esc works immediately."""
        try:
            queued = pygame.event.get(pygame.KEYDOWN)
            for ev in queued:
                if ev.key not in (pygame.K_ESCAPE,
                                  self.binding("end_song")):
                    pygame.event.post(ev)
        except Exception:
            pass
        self.screen = "detail"
        # same dwell debounce as open_detail: if the load key
        # changed during play (keysound toggled), the background
        # re-render otherwise starts on the very first detail
        # frame and fights it for the GIL
        self._preload_at = time.perf_counter() + 0.25

    def refresh_last_replay(self):
        self.last_replay = library.load_last_replay()

    def start_replay(self):
        replay = self.last_replay or library.load_last_replay()
        self.last_replay = replay
        if not replay:
            self.say("No replay yet - play a song first")
            return False
        path = replay.get("path") or ""
        probe = path.split("#")[0] if "#" in path else path
        if not os.path.isfile(probe):
            self.say("Replay chart file not found", 5)
            return False
        self._stop_preview()
        speed_pct = int(max(library.SPEED_MIN_PCT, min(
            library.SPEED_MAX_PCT, replay.get("speed_pct", 100))))
        self.loading = {
            "key": (path, speed_pct, bool(replay.get("keysound", True))),
            "purpose": "replay", "countdown": 3.0, "replay": replay}
        self.screen = "loading"
        self._ensure_load_worker()
        self._request_load(self.loading["key"])
        return True

    def save_all(self):
        """Mark state dirty; nothing touches disk during runtime.
        All JSON stores are written once on clean exit."""
        if self.demo_sandbox:
            return
        self._remember_filter()
        self.dirty_stores.update(("settings", "scores", "index"))

    def flush_all(self):
        """Clean-exit write of every dirty store (F12 / window
        close / menu Quit all funnel through main's exit)."""
        if self.demo_sandbox:
            return
        self._remember_filter()
        self.dirty_stores.update(("settings", "scores", "index"))
        jobs = [
            ("settings",
             lambda: library.save_settings(self.settings)),
            ("scores", lambda: library.save_scores(self.scores)),
            ("index", self.index.flush_cache),
            ("stats", lambda: practice.save_stats(self.game.stats)),
            ("replay", lambda: library.save_last_replay(
                self.game.last_replay_data or self.last_replay)),
        ]
        dirty = self.dirty_stores | self.game.dirty_stores
        for name, write in jobs:
            if name not in dirty:
                continue
            if name == "replay" and not (
                    self.game.last_replay_data or self.last_replay):
                continue
            try:
                write()
            except Exception as e:
                dlog(f"exit save failed {name}: {e!r}")
        self.dirty_stores.clear()
        self.game.dirty_stores.clear()

    # --------------------------------------------------------- scan
    def start_scan(self):
        root = self.settings.get("library_root", "")
        if not root or not os.path.isdir(root):
            return
        if self._scan_thread and self._scan_thread.is_alive():
            return
        self._scan_cancel = False
        self.scan_state = (0, 0)

        def work():
            try:
                self.index.scan(
                    root,
                    progress=lambda d, t: setattr(self, "scan_state", (d, t)),
                    cancelled=lambda: self._scan_cancel)
            except Exception as e:
                self._scan_error = str(e)
            self.scan_state = None
            self._scan_done = True   # update() refreshes on UI thread

        self._scan_thread = threading.Thread(target=work, daemon=True)
        self._scan_thread.start()
        self.refresh_entries(keep_cursor=True)

    def folder_items(self):
        # called every frame by the select screen: cache against
        # the index version (folders only change when entries do)
        version = self.index.version
        cache = getattr(self, "_folder_items_cache", None)
        if cache is not None and cache[0] == version:
            return cache[1]
        items = [("@fav", "Favorites"), ("@recent", "Recent")]
        for d in self.index.folders():
            items.append((d, "Library root" if not d else
                          d.replace(os.sep, " / ")))
        self._folder_items_cache = (version, items)
        return items

    def folder_entries(self):
        if self.folder == "@fav":
            out = []
            for key in self.scores.get("favorites", []):
                e = self.index.by_path(key)
                if e:
                    out.append(e)
            return sorted(out, key=library.number_sort_key)
        if self.folder == "@recent":
            out = []
            for key in self.scores.get("recent", []):
                e = self.index.by_path(key)
                if e:
                    out.append(e)
            return out
        return self.index.in_folder(self.folder)

    def refresh_entries(self, keep_cursor=False, keep_path=None):
        # Selection is restored by PATH, not index: the list can
        # rebuild under a fixed index while on the detail screen
        # (progressive scan refresh, detail-fill making bpm>/notes>
        # filters match more songs, Recent reordering after play),
        # which silently moved the cursor to a different song.
        if keep_cursor and keep_path is None and self.selected:
            keep_path = self.selected["path"]
        old_cursor = self.cursor
        self.entries = library.filter_entries(self.folder_entries(),
                                              self.search)
        if not keep_cursor:
            self.cursor = 0
            # new list (folder/search change): snap, don't slide
            # across unrelated songs
            self.list_visual = 0.0
            self.list_visual_vel = 0.0
        elif keep_path is not None:
            for i, e in enumerate(self.entries):
                if e["path"] == keep_path:
                    self.cursor = i
                    # shift the visual cursor by the same delta so
                    # the same song stays centered (and a roulette
                    # unwrap offset survives a mid-spin refresh)
                    self.list_visual += i - old_cursor
                    break
            # not in the rebuilt list (filter/favorite changed):
            # fall through to clamping the old index = nearest
        self.cursor = max(0, min(self.cursor, max(0, len(self.entries) - 1)))
        self.list_visual = max(
            0.0, min(self.list_visual, max(0, len(self.entries) - 1)))
        self._sel_changed_at = time.perf_counter()

    def _settle_select_visual(self):
        """Snap animated cursors exactly onto the integer cursors.

        The roulette unwraps list_visual modulo the list length so
        the carousel keeps sliding forward, so when it lands the
        visual cursor can sit far outside [0, n-1] with spring
        velocity still on it. Opening detail freezes animation
        (_animate_select only runs on the select screen), so
        without settling here, Esc back to the list would clamp +
        spring the visual cursor home -- the list visibly scrolls
        again. Settling on detail entry and on return to select
        restores the exact scroll position instantly.
        """
        self.list_visual = float(self.cursor)
        self.list_visual_vel = 0.0
        self.folder_visual = float(self.folder_cursor)
        self.folder_visual_vel = 0.0
        self._nav_hold = None

    @property
    def selected(self):
        if 0 <= self.cursor < len(self.entries):
            return self.entries[self.cursor]
        return None

    def song_key(self, entry):
        return entry["path"]

    # -------------------------------------------------- lazy detail
    def _request_fill(self, entry):
        """Background-fill detailed metadata for a selected entry."""
        if entry is None or library.has_detail(entry):
            return
        path = entry["path"]
        with self._pending_lock:
            if path in self._fill_inflight:
                return
            self._fill_inflight.add(path)

        def work():
            try:
                filled = self.index.fill_detail(entry)
            except Exception:
                filled = None        # broken detail: keep quick entry
            with self._pending_lock:
                self._fill_inflight.discard(path)
                if filled is not None:
                    self._pending_filled.append(filled)

        threading.Thread(target=work, daemon=True).start()

    def _apply_filled(self, filled):
        """UI thread: swap quick entry references for filled ones."""
        for i, e in enumerate(self.entries):
            if e["path"] == filled["path"]:
                self.entries[i] = filled
        if self.detail is not None and \
                self.detail["path"] == filled["path"]:
            self.detail = filled
            if self.detail_scroll_auto:
                self._refresh_detail_scroll()

    def _maybe_fill_selected(self):
        if self.screen == "select" and not self.roulette:
            if time.perf_counter() - self._sel_changed_at >= 0.2:
                self._request_fill(self.selected)
        elif self.screen == "detail":
            self._request_fill(self.detail)

    # ------------------------------------------------------- preview
    def _stop_preview(self):
        self._preview_gen += 1
        self._preview_for = None
        try:
            self.engine.stop_voice("preview")
        except Exception:
            pass

    def _maybe_preview(self):
        if not self.has_audio or self.screen != "select" or self.roulette:
            return
        entry = self.selected
        if entry is None or self._preview_for == entry["path"]:
            return
        if time.perf_counter() - self._sel_changed_at < 0.35:
            return                      # debounce fast scrolling
        self._preview_for = entry["path"]
        self._preview_gen += 1
        gen = self._preview_gen
        with self._pending_lock:
            cached = self._preview_cache.get(entry["path"])
        if cached is not None:
            self.engine.play_voice(cached, "preview")
            return

        def work():
            try:
                if not library.has_detail(entry):
                    filled = self.index.fill_detail(entry)
                    with self._pending_lock:
                        self._pending_filled.append(filled)
                    entry = filled
                chart = load_chart(entry["path"])
                start = library.densest_start(entry, 8.0)
                buf = synth.render(chart, 1.0, include_user=True,
                                   start_sec=start, end_sec=start + 8.0)
                # fade in/out envelope
                n = len(buf)
                fade = min(int(0.4 * synth.SAMPLE_RATE), n // 2)
                if fade:
                    ramp = np.linspace(0, 1, fade, dtype=np.float32)
                    buf[:fade] *= ramp[:, None]
                    buf[-fade:] *= ramp[::-1][:, None]
                buf *= 0.8
            except Exception:
                return
            if gen != self._preview_gen or self.screen != "select":
                return
            with self._pending_lock:
                if len(self._preview_cache) > 24:
                    self._preview_cache.clear()
                self._preview_cache[entry["path"]] = buf
            try:
                self.engine.play_voice(buf, "preview")
            except Exception:
                pass

        threading.Thread(target=work, daemon=True).start()

    # -------------------------------------------------------- detail
    def open_detail(self, entry, speed_pct=None, scroll=None):
        self._stop_preview()
        # sync the list cursor onto this song (by path) so Esc
        # back lands on it however detail was reached
        for i, e in enumerate(self.entries):
            if e["path"] == entry["path"]:
                self.cursor = i
                break
        self._settle_select_visual()
        self.detail = entry
        key = self.song_key(entry)
        if speed_pct is None:
            # per-song last-used speed wins; songs never opened
            # start at the settings default BPM speed
            speed_pct = self.scores["songs"].get(key, {}).get(
                "last_speed",
                self.settings.get("default_speed_pct", 100))
        self.detail_speed = int(max(library.SPEED_MIN_PCT,
                                    min(library.SPEED_MAX_PCT, speed_pct)))
        if scroll is not None:
            self.detail_scroll, self.detail_scroll_auto = scroll, False
        else:
            self._refresh_detail_scroll()
        self.detail_focus = 0
        self.screen = "detail"
        self._request_fill(entry)
        self._schedule_preload()

    def _refresh_detail_scroll(self):
        entry = self.detail
        self.detail_scroll, self.detail_scroll_auto = \
            library.effective_scroll(self.scores, self.song_key(entry),
                                     self.detail_speed, self.settings,
                                     entry.get("bpm_max") or entry.get("bpm_main"))

    def detail_adjust_speed(self, delta_pct):
        self.detail_speed = int(max(
            library.SPEED_MIN_PCT,
            min(library.SPEED_MAX_PCT, self.detail_speed + delta_pct)))
        self._refresh_detail_scroll()
        self._schedule_preload()

    def detail_adjust_scroll(self, steps):
        self.detail_scroll = library.step_scroll(
            self.detail_scroll, steps, step=self.scroll_step())
        self.detail_scroll_auto = False
        library.set_scroll_override(self.scores, self.song_key(self.detail),
                                    self.detail_speed, self.detail_scroll)
        self.save_all()

    def detail_reset_scroll_auto(self):
        library.set_scroll_override(self.scores, self.song_key(self.detail),
                                    self.detail_speed, None)
        self._refresh_detail_scroll()
        self.save_all()
        self.say("scroll: auto (inverse effective BPM)")

    # -------------------------------------------------- async load
    def _load_key(self):
        if self.detail is None:
            return None
        return (self.detail["path"], self.detail_speed,
                bool(self.game.keysound))

    def _schedule_preload(self):
        """Detail page dwell time renders the song in background,
        so Enter can start (nearly) instantly."""
        self._preload_at = time.perf_counter() + 0.25

    def _ensure_load_worker(self):
        if self._load_worker is None:
            self._load_worker = threading.Thread(
                target=self._load_worker_loop, daemon=True)
            self._load_worker.start()

    def _load_worker_loop(self):
        while True:
            job = self._load_queue.get()
            with self._load_lock:
                self._load_job = job
            try:
                prep = Game.prepare(
                    job["key"][0], job["key"][1] / 100, job["key"][2],
                    progress=lambda stage, frac: job.update(
                        stage=stage, frac=frac),
                    cancelled=lambda: job["cancelled"])
                job["prep"] = prep
            except LoadCancelled:
                job["prep"] = None
            except Exception as e:
                job["error"] = str(e)
            with self._load_lock:
                if self._load_job is job:
                    self._load_job = None
                self._pending_loads.append(job)

    def _request_load(self, key):
        """Queue (or adopt in-flight) render for key; returns job."""
        with self._load_lock:
            if self._load_job is not None and \
                    self._load_job["key"] == key and \
                    not self._load_job["cancelled"]:
                return self._load_job
            # supersede any other in-flight/queued render: parallel
            # renders are slower (GIL), so cancel the stale one
            if self._load_job is not None:
                self._load_job["cancelled"] = True
            while not self._load_queue.empty():
                try:
                    self._load_queue.get_nowait()["cancelled"] = True
                except queue.Empty:
                    break
            job = {"key": key, "stage": "Queued", "frac": 0.0,
                   "cancelled": False, "prep": None, "error": None}
            self._load_queue.put(job)
            return job

    def _maybe_preload(self):
        if self.screen != "detail" or self.loading is not None:
            return
        if time.perf_counter() < self._preload_at:
            return
        key = self._load_key()
        if key is None:
            return
        if self._prepared is not None and self._prepared[0] == key:
            return
        with self._load_lock:
            job = self._load_job
        if job is not None and job["key"] == key and \
                not job["cancelled"]:
            return
        self._ensure_load_worker()
        self._request_load(key)

    def load_status(self):
        """(stage, frac) of the in-flight load, for the UI."""
        with self._load_lock:
            job = self._load_job
        if job is None:
            return ("Ready", 1.0)
        return (job["stage"], job["frac"])

    def preload_ready(self):
        key = self._load_key()
        return key is not None and self._prepared is not None and \
            self._prepared[0] == key

    def _apply_pending_loads(self):
        with self._load_lock:
            done, self._pending_loads = self._pending_loads, []
        for job in done:
            if job.get("prep") is not None:
                # cache only if still wanted (current detail/loading)
                wanted = self._load_key()
                if self.loading is not None:
                    wanted = self.loading["key"]
                if job["key"] == wanted:
                    self._prepared = (job["key"], job["prep"])
            if self.loading is None or \
                    job["key"] != self.loading["key"]:
                continue
            if job.get("error"):
                purpose = (self.loading or {}).get("purpose")
                self.loading = None
                if purpose == "replay":
                    self.screen = "menu"
                else:
                    self._to_detail_guarded()
                self.say(f"Load failed: {job['error']}", 6)
            elif job.get("prep") is not None:
                self._begin_loaded(job["prep"])
        # begin as soon as the load is ready; countdown after
        if self.loading is not None and self.preload_ready() and \
                self._prepared[0] == self.loading["key"]:
            self._begin_loaded(self._prepared[1])

    def _begin_loaded(self, prep):
        """UI thread: install prepared song, start countdown tail."""
        loading, self.loading = self.loading, None
        replay = loading.get("replay") if \
            loading["purpose"] == "replay" else None
        self.game.apply_prepared(
            prep,
            scroll=(replay.get("scroll") if replay
                    else self.detail_scroll),
            autoplay=False)
        self.screen = "game"
        if replay is not None:
            self.game.offset_ms = float(replay.get("offset_ms", 0.0))
            judge = replay.get("judge_ms") or []
            if len(judge) == 3:
                self.game.set_judge_windows_ms(*judge)
            self.game.bpm_locked = True
            self.game.start_replay_playback(replay)
            self.game.start_countdown(loading["countdown"])
            return
        if loading["purpose"] == "learning":
            self.game.mode = "play"
            self.game.engine.pause()
            self.game.enter_learning()
            return
        # full countdown now, on the gameplay screen (it does not
        # run during loading, preload hit or not)
        self.game.start_countdown(loading["countdown"])

    def cancel_loading(self):
        """Esc on loading screen: back to detail. The render keeps
        going as a preload (re-Enter adopts it), nothing starts."""
        purpose = (self.loading or {}).get("purpose")
        self.loading = None
        if purpose == "replay":
            self.screen = "menu"
            return
        self._to_detail_guarded()
        self._schedule_preload()

    def start_play(self, learning=False):
        # renderer effects are cleared in draw_frame on mode
        # entry via _effects_cleared_for below
        entry = self.detail
        if entry is None:
            return False
        self._stop_preview()
        key = self.song_key(entry)
        library.touch_recent(self.scores, key)
        rec = library.song_record(self.scores, key)
        rec["last_speed"] = self.detail_speed
        if not self.detail_scroll_auto:
            library.set_scroll_override(self.scores, key,
                                        self.detail_speed,
                                        self.detail_scroll)
        self.save_all()
        self.game.bpm_locked = True
        load_key = self._load_key()
        countdown = 3.0 if (self.settings.get("countdown", True)
                            and not learning) else 0.0
        self.loading = {"key": load_key,
                        "purpose": "learning" if learning else "play",
                        "countdown": countdown}
        if self.preload_ready():
            self._begin_loaded(self._prepared[1])
        else:
            self.screen = "loading"
            self._ensure_load_worker()
            self._request_load(load_key)
        return True

    def _scroll_writeback(self, scroll):
        if self.detail is not None and self.screen == "game":
            self.detail_scroll = scroll
            self.detail_scroll_auto = False
            library.set_scroll_override(
                self.scores, self.song_key(self.detail),
                self.detail_speed, scroll)
            self.save_all()

    def _record_finish(self, result):
        # replay lives in memory until exit: take the fresh dict
        # from the game instead of re-reading the stale file
        if self.game.last_replay_data is not None:
            self.last_replay = self.game.last_replay_data
        else:
            self.refresh_last_replay()
        if result.get("replay"):
            return          # replay never writes the leaderboard
        if self.detail is None or result.get("accuracy", 0) < 0.60:
            return
        key = self.song_key(self.detail)
        entry = {k: result[k] for k in
                 ("score", "accuracy", "grade", "max_combo", "scroll",
                  "counts", "completion", "date")}
        rank = library.add_score(self.scores, key, result["speed_pct"],
                                 entry)
        result["rank"] = rank
        library.touch_recent(self.scores, key)
        self.save_all()

    # -------------------------------------------------------- update
    UI_TICK_INTERVAL = 0.05     # max ~20 ticks/sec while scrolling

    def play_ui_tick(self, now=None):
        """Soft select-navigation tick, throttled so hold-scroll /
        wheel / roulette do not machine-gun. Returns True if a
        tick actually sounded."""
        if not self.settings.get("ui_sounds", True):
            return False
        now = time.perf_counter() if now is None else now
        if now - self._last_ui_tick < self.UI_TICK_INTERVAL:
            return False
        self._last_ui_tick = now
        self.engine.play_sfx(self._ui_tick)
        return True

    def _demo_step(self, now):
        while self.demo_queue and now >= self.demo_queue[0][0]:
            _t, fn = self.demo_queue.pop(0)
            fn()
        if self.demo_phase is None or now < self.demo_at:
            return
        phase = self.demo_phase
        if phase == "menu":
            # simulate Up/Down on the main menu, then enter select
            for i, delta in enumerate([1, 1, -1, -1]):
                self.demo_queue.append((now + 0.5 * (i + 1),
                    lambda d=delta: setattr(
                        self, "menu_cursor",
                        max(0, min(3, self.menu_cursor + d)))
                    or self.play_ui_tick()))
            self.demo_phase, self.demo_at = "select", now + 2.7
        elif phase == "select":
            self.folder = "demo"
            self.focus = "list"
            self.screen = "select"
            self.refresh_entries()
            for i, e in enumerate(self.entries):
                if e["file_name"] == "demo.vos":
                    self.cursor = i
                    break
            # simulate Up/Down in the song list
            for i, delta in enumerate([1, -1]):
                self.demo_queue.append((now + 0.5 * (i + 1),
                    lambda d=delta: setattr(
                        self, "cursor",
                        max(0, min(max(0, len(self.entries) - 1),
                                   self.cursor + d)))
                    or self.play_ui_tick()))
            self.demo_phase, self.demo_at = "detail", now + 1.8
        elif phase == "detail" and self.selected:
            self.open_detail(self.selected, speed_pct=100)
            # simulate Left/Right BPM speed adjustment, back to 100
            for i, delta in enumerate([5, 5, -5, -5]):
                self.demo_queue.append((now + 0.45 * (i + 1),
                    lambda d=delta: self.detail_adjust_speed(d)))
            self.demo_phase, self.demo_at = "play", now + 2.6
        elif phase == "play":
            self.game.demo_auto = True
            self.start_play()
            self.demo_phase = "wait_results"
        elif phase == "wait_results":
            if self.game.mode == "results":
                self.demo_phase, self.demo_at = "detail50", now + 3.0
        elif phase == "detail50":
            self.screen = "detail"
            # simulate Left x10: 100 -> 50% BPM speed
            for i in range(10):
                self.demo_queue.append((now + 0.45 * (i + 1),
                    lambda: self.detail_adjust_speed(-5)))
            self.demo_phase, self.demo_at = "learning", now + 5.3
        elif phase == "learning":
            self.start_play(learning=True)
            self.demo_phase = "wait_learning"
        elif phase == "wait_learning":
            if self.game.mode == "learning":
                self.game.learn_trim = (4, 8)
                self.game.learn_playhead_tt = \
                    self.game.learn_trim_tt()[0]
                self.demo_phase, self.demo_at = "practice", now + 2.0
        elif phase == "practice":
            self.game.demo_auto = True
            self.game.demo_clean = True   # never miss/break
            self.game.demo_sigma_ms = 30.0   # learning sigma
            self.game.start_trim_loop()
            self.demo_phase = "wait_practice"
        elif phase == "wait_practice":
            if self.game.mode == "learning":
                self.demo_phase = None
                self.game.demo_auto = False
                self.say("Demo finished", 5)

    def update(self, pressed=None):
        now = time.perf_counter()
        self._demo_step(now)
        self._animate_select(now, pressed)
        with self._pending_lock:
            filled, self._pending_filled = self._pending_filled, []
        for entry in filled:
            self._apply_filled(entry)
        if self._scan_error:
            self.say(f"Library scan failed: {self._scan_error}", 5)
            self._scan_error = None
        if self._scan_done:
            self._scan_done = False
            self.refresh_entries(keep_cursor=True)
        elif self.scan_state and now >= self._scan_refresh_at:
            # show songs progressively while the scan runs
            self._scan_refresh_at = now + 0.5
            self.refresh_entries(keep_cursor=True)
        self._apply_pending_loads()
        self._maybe_preload()
        self._maybe_fill_selected()
        if self.roulette:
            r = self.roulette
            if now >= r["next_tick"]:
                step = max(1, int((r["until"] - now) * 14))
                self.cursor = (self.cursor + step) % max(1, len(self.entries))
                self.play_ui_tick(now)
                r["next_tick"] = now + 0.045 + 0.16 * max(
                    0.0, 1.0 - (r["until"] - now) / r["span"])
                self._sel_changed_at = now
            if now >= r["until"]:
                # resolve by path: a scan refresh mid-spin may
                # have shifted indices under the target
                self.cursor = r["target"]
                for i, e in enumerate(self.entries):
                    if e["path"] == r.get("target_path"):
                        self.cursor = i
                        break
                self.roulette = None
                self.play_ui_tick(now)
                if self.selected:
                    self.open_detail(self.selected)
        self._maybe_preview()
        if self.screen == "game":
            self.game.update()


    # ------------------------------------------- select focus / hold
    @property
    def recent_filters(self):
        # chips belong to the current folder
        return library.get_folder_recent_filters(
            self.settings, self.folder)

    def _remember_filter(self):
        if library.set_folder_filter(self.settings, self.folder,
                                     self.search):
            self.dirty_stores.add("settings")

    def switch_folder(self, folder):
        """Switch folder, restoring its own remembered filter."""
        if folder == self.folder:
            return
        self._remember_filter()
        self.folder = folder
        self.search = library.get_folder_filter(
            self.settings, folder)
        self.search_caret = len(self.search)
        self.search_anchor = None
        self._search_history_index = None
        library.set_last_filter(self.settings, self.search)
        self._stop_preview()
        self.refresh_entries()

    def _remember_search(self, query=None):
        """Save a confirmed filter to recents (persisted).

        Trigger: leaving the search box with a non-empty query
        (Enter / Esc / Tab / arrows / click elsewhere) -- the
        filter stays applied in all those paths, so it counts as
        confirmed. Empty queries are never saved.
        """
        query = self.search if query is None else query
        changed = library.push_recent_filter(
            self.settings, query, self.folder)
        changed = library.set_folder_filter(
            self.settings, self.folder, query) or changed
        if changed:
            self.dirty_stores.add("settings")

    def apply_recent_filter(self, query):
        """Chip click: apply a recent filter, focus the song list."""
        self.search = query
        self.search_caret = len(query)
        self._search_history_index = None
        self._remember_search(query)     # move to front
        self.refresh_entries()
        self.set_focus("list")

    def remove_recent_filter(self, query):
        if library.remove_recent_filter(
                self.settings, query, self.folder):
            self.dirty_stores.add("settings")
        self._search_history_index = None

    def cycle_search_history(self, step):
        """Up (step=+1, older) / Down (step=-1, newer)
        in the search box, shell-history style: fills the box
        (filter applies live), Enter/leaving confirms + saves.
        Cycling past the newest entry restores the typed draft."""
        recents = self.recent_filters
        if not recents:
            return
        if self._search_history_index is None:
            if step < 0:
                return                  # already at the draft
            self._search_history_draft = self.search
            index = 0
            # the just-confirmed query sits at the front and is
            # already in the box: first Up goes one older
            if recents[0].casefold() == self.search.strip().casefold() \
                    and len(recents) > 1:
                index = 1
        else:
            index = self._search_history_index + step
        if index < 0:
            self._search_history_index = None
            self.search = self._search_history_draft
        else:
            index = min(index, len(recents) - 1)
            self._search_history_index = index
            self.search = recents[index]
        self.search_caret = len(self.search)
        self._remember_filter()
        self.refresh_entries()

    def set_focus(self, focus):
        if focus in SELECT_FOCUS_ORDER:
            if self.focus == "search" and focus != "search" \
                    and self.screen == "select":
                self._remember_search()
                self._search_history_index = None
            self.focus = focus
            if focus == "search":
                self.search_caret = len(self.search)
                self.search_anchor = 0 if self.search else None
            if self._nav_hold and self._nav_hold["focus"] != focus:
                self._nav_hold = None

    def cycle_focus(self, step=1):
        self.set_focus(next_select_focus(self.focus, step))

    def _begin_nav_hold(self, key, direction, now=None):
        now = time.perf_counter() if now is None else now
        if self._nav_hold and self._nav_hold["key"] == key:
            return                      # OS key repeat: ignore
        self._nav_hold = {"key": key, "dir": direction,
                          "focus": self.focus, "since": now,
                          "last": now, "accum": 0.0}

    def handle_key_up(self, event):
        if event.key == pygame.K_ESCAPE or \
                event.key == self.binding("end_song"):
            self._esc_latched = False
        if self._nav_hold and event.key == self._nav_hold["key"]:
            self._nav_hold = None

    def _move_settings(self, steps):
        selectable = self._settings_selectable()
        if not selectable:
            return
        i = selectable.index(self.settings_cursor) \
            if self.settings_cursor in selectable else 0
        i = max(0, min(len(selectable) - 1, i + steps))
        self.settings_cursor = selectable[i]

    def _update_nav_hold(self, now, pressed=None):
        hold = self._nav_hold
        if not hold:
            return
        if self.screen == "settings":
            if pressed is not None and not pressed[hold["key"]]:
                self._nav_hold = None
                return
            # constant rate after a short delay, no acceleration
            rate = 12.0 if now - hold["since"] >= 0.35 else 0.0
            if rate:
                hold["accum"] += rate * max(0.0, now - hold["last"])
                steps = int(hold["accum"])
                if steps:
                    hold["accum"] -= steps
                    self._move_settings(hold["dir"] * steps)
            hold["last"] = now
            return
        if self.screen != "select" or hold["focus"] != self.focus \
                or hold["focus"] not in ("folders", "list"):
            self._nav_hold = None
            return
        if pressed is not None and not pressed[hold["key"]]:
            self._nav_hold = None       # keyup was missed
            return
        # song list scales with library size; folder tree stays
        # at the modest 42/sec cap
        count = len(self.entries) if hold["focus"] == "list" else 0
        rate = hold_repeat_rate(now - hold["since"], count)
        if rate > 0:
            hold["accum"] += rate * max(0.0, now - hold["last"])
            steps = int(hold["accum"])
            if steps:
                hold["accum"] -= steps
                if hold["focus"] == "folders":
                    self._move_folder(hold["dir"] * steps)
                else:
                    self._move_cursor(hold["dir"] * steps)
        hold["last"] = now

    def _animate_select(self, now, pressed=None):
        dt = now - self._last_update_at
        self._last_update_at = now
        if self.screen == "settings":
            self._update_nav_hold(now, pressed)
            return
        if self.screen != "select":
            self._nav_hold = None
            return
        self._update_nav_hold(now, pressed)
        target = float(self.cursor)
        if self.roulette and self.entries:
            # unwrap the modulo wrap so the carousel keeps sliding
            # forward instead of rewinding across the whole list
            n = len(self.entries)
            target = self.list_visual + \
                ((self.cursor - self.list_visual + n / 2) % n - n / 2)
        self.list_visual, self.list_visual_vel = spring_step(
            self.list_visual, self.list_visual_vel, target, dt,
            stiffness=260.0 if self.roulette else 170.0)
        if not self.roulette:
            self.list_visual = max(
                0.0, min(self.list_visual,
                         max(0, len(self.entries) - 1)))
        self.folder_visual, self.folder_visual_vel = spring_step(
            self.folder_visual, self.folder_visual_vel,
            float(self.folder_cursor), dt)

    def handle_wheel(self, y, pos=None):
        """Mouse wheel (y>0 = wheel up): select lists, settings."""
        if not y:
            return
        if self.screen == "settings":
            self._move_settings(-int(y) * 3)
            return
        if self.screen != "select":
            return
        steps = -int(y)
        if pos is not None and pos[0] < 470 and pos[1] > 400:
            self.set_focus("folders")
            self._move_folder(steps)
        else:
            self.set_focus("list")
            self._move_cursor(steps)

    def random_from_detail(self):
        """F6 on the detail page: back to the list for a ~1s
        roulette spin (same animation/ticks as list random),
        landing auto-enters the new song's detail. Esc during
        the spin cancels onto the list at the target song."""
        self.refresh_entries(
            keep_cursor=True,
            keep_path=self.detail["path"] if self.detail else None)
        if not self.entries:
            self.say("No songs match the current filter")
            return
        cur = self.detail["path"] if self.detail else None
        self.screen = "select"
        self.focus = "list"
        self._settle_select_visual()
        self.start_random(span=1.0, exclude_path=cur)

    def start_random(self, span=1.25, exclude_path=None):
        if not self.entries:
            self.say("No songs match the current filter")
            return
        self._stop_preview()
        pool = [i for i, e in enumerate(self.entries)
                if e["path"] != exclude_path] \
            or list(range(len(self.entries)))
        target = random.choice(pool)
        self.roulette = {"until": time.perf_counter() + span,
                         "target": target,
                         "target_path": self.entries[target]["path"],
                         "span": span,
                         "next_tick": 0.0}

    def cancel_roulette(self):
        """Esc mid-spin: stop on the list at the target song."""
        r, self.roulette = self.roulette, None
        if r is None:
            return
        self.cursor = r["target"]
        for i, e in enumerate(self.entries):
            if e["path"] == r.get("target_path"):
                self.cursor = i
                break
        self.cursor = max(0, min(self.cursor,
                                 max(0, len(self.entries) - 1)))
        self._settle_select_visual()
        self._sel_changed_at = time.perf_counter()

    # --------------------------------------------------------- input
    def _toggle_fullscreen(self):
        # toggle_fullscreen no longer works without SCALED.
        # Only request it here: the main loop switches modes
        # outside the event loop (set_mode inside an event
        # segfaulted on Windows) and owns the screen surface;
        # switching here left main drawing to a stale surface
        # and the VIDEORESIZE from entering fullscreen made
        # main set_mode(RESIZABLE) straight back out of it.
        self.fullscreen_request = True

    def set_content_scale(self, steps):
        """Shrink/grow the displayed content by 10% per step
        (- / = keys). Window size never changes; content is
        scaled inside it. Persists as settings content_scale."""
        scale = library.step_content_scale(
            self.settings.get("content_scale", 1.0), steps)
        self.settings["content_scale"] = scale
        self.save_all()
        self.say(f"Content {round(scale * 100)}%")
        return True

    def handle_key(self, event):
        """Return False when the program should quit."""
        key = event.key
        # key repeat (enabled for search editing) must not cascade
        # through screens: holding Esc would otherwise end the
        # song, skip results, leave detail, and land on the menu
        if getattr(event, "repeat", 0) and key not in (
                pygame.K_LEFT, pygame.K_RIGHT, pygame.K_BACKSPACE,
                pygame.K_DELETE, pygame.K_UP, pygame.K_DOWN):
            return True
        # One physical Esc press = exactly one level back. Latch
        # on the first Esc KEYDOWN and ignore further Esc KEYDOWNs
        # (key repeat, queued events) until the key is released
        # (handle_key_up). Without this, how far Esc cascaded
        # (results -> detail -> select -> menu) depended on how
        # long the key happened to be held.
        if key == pygame.K_ESCAPE or key == self.binding("end_song"):
            if getattr(self, "_esc_latched", False):
                return True
            self._esc_latched = True
        if self.rebinding is not None:
            return self._handle_rebind(event)
        # Shift+quit-key does nothing (open-file shortcut removed);
        # plain quit key still quits.
        if key == self.binding("quit") and \
                pygame.K_F1 <= key <= pygame.K_F15 and \
                getattr(event, "mod", 0) & pygame.KMOD_SHIFT:
            return True
        # fullscreen is global: every screen (menu included).
        # Guard: if the user rebound it to a printable key, don't
        # steal that character while typing in the search box.
        if key == self.binding("fullscreen") and not (
                self.screen == "select" and self.focus == "search"
                and getattr(event, "unicode", "")
                and event.unicode.isprintable()
                and not (pygame.K_F1 <= key <= pygame.K_F15)):
            self._toggle_fullscreen()
            return True
        # content scale -/+10%: global, but never steal the keys
        # while typing in search or if rebound as a lane key
        if key in (pygame.K_MINUS, pygame.K_KP_MINUS,
                   pygame.K_EQUALS, pygame.K_KP_PLUS) \
                and key not in LANE_KEYS \
                and not (self.screen == "select"
                         and self.focus == "search"):
            return self.set_content_scale(
                -1 if key in (pygame.K_MINUS, pygame.K_KP_MINUS) else 1)
        if self.screen == "menu":
            return self._key_menu(key)
        if self.screen == "select":
            return self._key_select(event)
        if self.screen == "detail":
            return self._key_detail(event)
        if self.screen == "settings":
            return self._key_settings(key)
        if self.screen == "loading":
            return self._key_loading(key)
        if self.screen == "game":
            return self._key_game(event)
        return True

    def _key_loading(self, key):
        if key == pygame.K_ESCAPE or key == self.binding("end_song"):
            self.cancel_loading()
        elif key == self.binding("quit"):
            return False
        return True

    def _key_menu(self, key):
        items = ["play", "replay", "settings", "quit"]
        if key == pygame.K_UP:
            self.menu_cursor = (self.menu_cursor - 1) % len(items)
            self.play_ui_tick()
        elif key == pygame.K_DOWN:
            self.menu_cursor = (self.menu_cursor + 1) % len(items)
            self.play_ui_tick()
        elif key in (pygame.K_RETURN, pygame.K_SPACE):
            choice = items[self.menu_cursor]
            if choice == "play":
                self.screen = "select"
                self.refresh_entries(keep_cursor=True)
                self._settle_select_visual()
            elif choice == "replay":
                self.start_replay()
            elif choice == "settings":
                self.screen = "settings"
            else:
                return False
        elif key == self.binding("quit"):
            return False
        return True

    def _search_sel(self):
        if self.search_anchor is None:
            return None
        a, b = sorted((self.search_anchor, self.search_caret))
        return (a, b) if a != b else None

    def _search_delete_sel(self):
        sel = self._search_sel()
        if not sel:
            return False
        a, b = sel
        self.search = self.search[:a] + self.search[b:]
        self.search_caret = a
        self.search_anchor = None
        self._search_history_index = None
        self._remember_filter()
        self.refresh_entries()
        return True

    def _key_select(self, event):
        """Select-screen keys. Focus areas: folders / search / list.

        Tab cycles folders -> search -> list (Shift+Tab reverse).
        Left/Right move to previous/next focus area, except inside
        search where they move the text caret (switching focus only
        at the caret boundaries). Up/Down act in the focused area;
        in search Up/Down cycle recent filters instead of
        switching focus (shell-history style). Enter: folders
        -> song list, search -> confirm filter to song list, list
        -> open song. Esc: search -> song list (filter kept),
        folders/list -> menu. Leaving search with a non-empty
        query saves it to recent filters (chips under the box).
        Holding Up/Down accelerates (see
        hold_repeat_rate); OS key repeat is ignored.
        """
        key = event.key
        mod = getattr(event, "mod", 0) or 0
        if key == pygame.K_ESCAPE and self.roulette:
            self.cancel_roulette()   # stop spin, stay on list
            return True
        if key == pygame.K_TAB:
            self.cycle_focus(-1 if mod & pygame.KMOD_SHIFT else 1)
            return True
        if self.focus == "search":
            if key == pygame.K_ESCAPE:
                self.set_focus("list")
            elif key == pygame.K_RETURN:
                self.set_focus("list")   # confirm (+ remember)
            elif key == pygame.K_UP:
                # plain Up/Down cycle recent filters (Ctrl = alias);
                # focus leaves via Tab / Left/Right boundary /
                # Enter / Esc, not Up/Down
                self.cycle_search_history(1)    # older recent
            elif key == pygame.K_DOWN:
                self.cycle_search_history(-1)   # newer / draft
            elif key == pygame.K_a and mod & (pygame.KMOD_CTRL
                                              | pygame.KMOD_META):
                self.search_anchor = 0
                self.search_caret = len(self.search)
            elif key in (pygame.K_LEFT, pygame.K_RIGHT):
                step = -1 if key == pygame.K_LEFT else 1
                if mod & pygame.KMOD_SHIFT:
                    if self.search_anchor is None:
                        self.search_anchor = self.search_caret
                    self.search_caret = max(
                        0, min(len(self.search),
                               self.search_caret + step))
                elif self._search_sel():
                    a, b = self._search_sel()
                    self.search_caret = a if step < 0 else b
                    self.search_anchor = None
                elif 0 <= self.search_caret + step <= len(self.search):
                    self.search_caret += step
                    self.search_anchor = None
                else:
                    self.cycle_focus(step)
            elif key == pygame.K_HOME:
                if mod & pygame.KMOD_SHIFT:
                    if self.search_anchor is None:
                        self.search_anchor = self.search_caret
                else:
                    self.search_anchor = None
                self.search_caret = 0
            elif key == pygame.K_END:
                if mod & pygame.KMOD_SHIFT:
                    if self.search_anchor is None:
                        self.search_anchor = self.search_caret
                else:
                    self.search_anchor = None
                self.search_caret = len(self.search)
            elif key == pygame.K_BACKSPACE:
                if self._search_delete_sel():
                    pass
                elif self.search_caret > 0:
                    c = self.search_caret
                    self.search = self.search[:c - 1] + self.search[c:]
                    self.search_caret -= 1
                    self._search_history_index = None
                    self._remember_filter()
                    self.refresh_entries()
            elif key == pygame.K_DELETE:
                c = self.search_caret
                if self._search_delete_sel():
                    pass
                elif c < len(self.search):
                    self.search = self.search[:c] + self.search[c + 1:]
                    self._search_history_index = None
                    self._remember_filter()
                    self.refresh_entries()
            elif event.unicode and event.unicode.isprintable() \
                    and not mod & (pygame.KMOD_CTRL | pygame.KMOD_ALT):
                self._search_delete_sel()
                c = self.search_caret
                self.search = self.search[:c] + event.unicode + \
                    self.search[c:]
                self.search_caret += len(event.unicode)
                self.search_anchor = None
                self._search_history_index = None
                self._remember_filter()
                self.refresh_entries()
            return True
        if key == pygame.K_ESCAPE:
            self._stop_preview()
            self._nav_hold = None
            self.screen = "menu"
        elif key == self.binding("quit"):
            return False
        elif key == pygame.K_LEFT:
            self.cycle_focus(-1)
        elif key == pygame.K_RIGHT:
            self.cycle_focus(1)
        elif key in (pygame.K_UP, pygame.K_DOWN):
            direction = -1 if key == pygame.K_UP else 1
            if self._nav_hold and self._nav_hold["key"] == key:
                return True             # OS repeat; hold logic drives
            if self.focus == "folders":
                self._move_folder(direction)
            else:
                self._move_cursor(direction)
            self._begin_nav_hold(key, direction)
        elif key in (pygame.K_PAGEUP, pygame.K_PAGEDOWN):
            direction = -1 if key == pygame.K_PAGEUP else 1
            if self.focus == "folders":
                self._move_folder(direction * 10)
            else:
                self._move_cursor(
                    direction * page_jump(len(self.entries)))
        elif key in (pygame.K_RETURN, pygame.K_SPACE):
            if self.focus == "folders":
                self.set_focus("list")
            elif self.selected:
                self.open_detail(self.selected)
        elif key == self.binding("random"):
            self.start_random()
        elif key == self.binding("favorite") and \
                mod & pygame.KMOD_SHIFT:
            self.start_scan()
            self.say("Rescanning library...")
        elif key == self.binding("favorite"):
            if self.selected:
                fav = library.toggle_favorite(
                    self.scores, self.song_key(self.selected))
                self.save_all()
                self.say("Added to Favorites" if fav
                         else "Removed from Favorites")
                if self.folder == "@fav":
                    self.refresh_entries(keep_cursor=True)
        return True

    def _move_cursor(self, delta):
        if self.entries:
            new = max(0, min(len(self.entries) - 1,
                             self.cursor + delta))
            if new != self.cursor:
                self.cursor = new
                self.play_ui_tick()
                self._sel_changed_at = time.perf_counter()
                self._stop_preview()

    def _move_folder(self, delta):
        items = self.folder_items()
        old = self.folder_cursor
        self.folder_cursor = max(0, min(len(items) - 1,
                                        self.folder_cursor + delta))
        if self.folder_cursor != old:
            self.play_ui_tick()
        self.switch_folder(items[self.folder_cursor][0])

    def _key_detail(self, event):
        key = event.key
        mod = getattr(event, "mod", 0) or 0
        if key == pygame.K_ESCAPE:
            self.screen = "select"
            self.refresh_entries(
                keep_cursor=True,
                keep_path=self.detail["path"] if self.detail else None)
            self._settle_select_visual()
        elif key == self.binding("quit"):
            return False
        elif key == pygame.K_UP:
            if self.detail_focus > 0:
                self.detail_focus -= 1
                self.play_ui_tick()
        elif key == pygame.K_DOWN:
            if self.detail_focus < 2:
                self.detail_focus += 1
                self.play_ui_tick()
        elif key == pygame.K_LEFT:
            if self.detail_focus == 0:
                self.detail_adjust_speed(-5)
            elif self.detail_focus == 1:
                self.detail_adjust_scroll(-1)
        elif key == pygame.K_RIGHT:
            if self.detail_focus == 0:
                self.detail_adjust_speed(5)
            elif self.detail_focus == 1:
                self.detail_adjust_scroll(1)
        elif key == self.binding("favorite") and \
                mod & pygame.KMOD_SHIFT:
            self.detail_reset_scroll_auto()
        elif key == self.binding("favorite"):
            if self.detail:
                fav = library.toggle_favorite(
                    self.scores, self.song_key(self.detail))
                self.save_all()
                self.say("Added to Favorites" if fav
                         else "Removed from Favorites")
        elif key == pygame.K_DELETE and self.detail:
            all_speeds = bool(mod & pygame.KMOD_SHIFT)
            removed = library.clear_leaderboard(
                self.scores, self.song_key(self.detail),
                None if all_speeds else self.detail_speed)
            self.save_all()
            self.say(f"Cleared {removed} score(s)"
                     + (" (all speeds)" if all_speeds
                        else f" at {self.detail_speed}% BPM"))
        elif key == self.binding("random"):
            self.random_from_detail()
        elif key == self.binding("learning"):
            # learning mode for this song at the chosen speed
            self.start_play(learning=True)
        elif key in (pygame.K_RETURN, pygame.K_SPACE):
            self.start_play()
        return True

    # settings rows: (kind, label, action-or-setting)
    def settings_rows(self):
        rows = [("header", "LANE KEYS", None)]
        labels = {"lane0": "Lane 1", "lane1": "Lane 2", "lane2": "Lane 3",
                  "lane3": "Lane 4 (center)", "lane4": "Lane 5",
                  "lane5": "Lane 6", "lane6": "Lane 7",
                  "pause": "Pause", "restart": "Restart / retry",
                  "scroll_down": "Scroll down", "scroll_up": "Scroll up",
                  "favorite": "Favorite (+Shift: rescan / scroll auto)",
                  "random": "Random song", "learning": "Learning mode",
                  "keysound_toggle": "Keysound (+Shift: hitsound)",
                  "debug": "Debug hints", "ghost": "Ghost notes",
                  "fullscreen": "Fullscreen",
                  "end_song": "End song / back",
                  "quit": "Quit program"}
        for action in library.DEFAULT_KEYS:
            if action == "pause":
                rows.append(("header", "FUNCTION KEYS", None))
            rows.append(("bind", labels[action], action))
        rows += [("header", "GAMEPLAY", None),
                 ("value", "Default BPM speed", "default_speed_pct"),
                 ("value", "Scroll preset BPM", "preset_bpm"),
                 ("value", "Scroll preset scroll", "preset_scroll"),
                 ("value", "Scroll step", "scroll_step"),
                 ("value", "Countdown (3s)", "countdown"),
                 ("header", "JUDGMENT", None),
                 ("value", "Judge PERFECT window", "judge_perfect_ms"),
                 ("value", "Judge GREAT window", "judge_great_ms"),
                 ("value", "Judge GOOD window", "judge_good_ms"),
                 ("header", "AUDIO", None),
                 ("value", "Keysound", "keysound"),
                 ("value", "Audio offset", "offset_ms"),
                 ("value", "UI sounds", "ui_sounds"),
                 ("header", "DISPLAY", None),
                 ("value", "FPS cap (0 = uncapped)", "fps"),
                 ("value", "Content scale (- / = keys)", "content_scale"),
                 ("value", "Frosted glass opacity", "frosted_opacity_pct"),
                 ("value", "Background animation", "bg_animation"),
                 ("value", "Bubble size", "bubble_size_pct"),
                 ("header", "LIBRARY", None),
                 ("folder", "Library folder", "library_root")]
        return rows

    def _settings_selectable(self):
        return [i for i, r in enumerate(self.settings_rows())
                if r[0] != "header"]

    def _key_settings(self, key):
        rows = self.settings_rows()
        selectable = self._settings_selectable()
        if key == pygame.K_ESCAPE:
            self.save_all()
            self.screen = "menu"
            return True
        if key in (pygame.K_PAGEUP, pygame.K_PAGEDOWN):
            page = 17
            self._move_settings(
                -page if key == pygame.K_PAGEUP else page)
        elif key == pygame.K_TAB:
            headers = [i for i, r in enumerate(rows)
                       if r[0] == "header"]
            shift = pygame.key.get_mods() & pygame.KMOD_SHIFT
            if shift:
                prev = [i for i in headers
                        if i < self.settings_cursor - 1]
                target = prev[-1] if prev else headers[-1]
            else:
                nxt = [i for i in headers
                       if i > self.settings_cursor]
                target = nxt[0] if nxt else headers[0]
            after = [i for i in selectable if i > target]
            if after:
                self.settings_cursor = after[0]
        elif key in (pygame.K_UP, pygame.K_DOWN):
            if self._nav_hold and self._nav_hold["key"] == key:
                return True             # OS repeat; hold logic drives
            direction = -1 if key == pygame.K_UP else 1
            self._move_settings(direction)
            self._begin_nav_hold(key, direction)
        elif key in (pygame.K_LEFT, pygame.K_RIGHT, pygame.K_RETURN,
                     pygame.K_SPACE):
            kind, _label, target = rows[self.settings_cursor]
            delta = -1 if key == pygame.K_LEFT else 1
            if kind == "bind" and key in (pygame.K_RETURN, pygame.K_SPACE):
                self.rebinding = target
                self.say(f"Press a key for {_label} (Esc cancels)")
            elif kind == "value":
                self._adjust_setting(target, delta)
            elif kind == "folder" and key in (pygame.K_RETURN,
                                               pygame.K_SPACE):
                path = _open_folder_dialog()
                if path:
                    self.settings["library_root"] = path
                    self.save_all()
                    self.start_scan()
                    self.say("Library folder set; scanning...")
        return True

    def _adjust_setting(self, target, delta):
        s = self.settings
        if target == "default_speed_pct":
            s[target] = max(library.SPEED_MIN_PCT,
                            min(library.SPEED_MAX_PCT,
                                s[target] + 5 * delta))
        elif target == "preset_bpm":
            s[target] = max(60.0, min(300.0, s[target] + 5 * delta))
        elif target == "preset_scroll":
            s[target] = library.step_scroll(s[target], delta,
                                            step=self.scroll_step())
        elif target == "scroll_step":
            s[target] = max(0.05, min(0.5,
                                      round(s[target] + 0.05 * delta, 2)))
        elif target == "fps":
            choices = [0, 60, 90, 120, 144, 240]
            cur = s[target] if s[target] in choices else 120
            i = max(0, min(len(choices) - 1, choices.index(cur) + delta))
            s[target] = choices[i]
        elif target == "frosted_opacity_pct":
            s[target] = max(0, min(100, s.get(target, 100)
                                   + 10 * delta))
        elif target in ("keysound", "countdown", "bg_animation",
                        "ui_sounds"):
            s[target] = not s[target]
            if target == "keysound":
                self.game.keysound = s[target]
            elif target == "ui_sounds":
                self.game.ui_sounds = s[target]
        elif target in library.JUDGE_RANGES:
            lo, hi = library.JUDGE_RANGES[target]
            order = ["judge_perfect_ms", "judge_great_ms",
                     "judge_good_ms"]
            i = order.index(target)
            if i > 0:
                lo = max(lo, s[order[i - 1]] + 5)
            if i < 2:
                hi = min(hi, s[order[i + 1]] - 5)
            s[target] = max(lo, min(hi, s[target] + 5 * delta))
            self.game.set_judge_windows_ms(
                s["judge_perfect_ms"], s["judge_great_ms"],
                s["judge_good_ms"])
        elif target == "bubble_size_pct":
            s[target] = library.clamp_bubble_size_pct(
                s.get(target, 100) + 10 * delta)
        elif target == "content_scale":
            self.set_content_scale(delta)
            return          # set_content_scale saves + reports itself
        elif target == "offset_ms":
            s[target] = max(-200.0, min(200.0, s[target] + 5 * delta))
            self.game.offset_ms = s[target]
        self.save_all()

    def _handle_rebind(self, event):
        action = self.rebinding
        self.rebinding = None
        if event.key == pygame.K_ESCAPE:
            self.say("Rebind cancelled")
            return True
        name = pygame.key.name(event.key)
        if action == "quit" and name == "escape":
            self.say("Quit cannot be Esc (Esc = back / end song)")
            return True
        # steal the key from any other binding
        for other, bound in self.settings["keys"].items():
            if bound == name and other != action:
                self.settings["keys"][other] = ""
        self.settings["keys"][action] = name
        self.apply_settings()
        self.save_all()
        self.say(f"{action} -> {_key_label(name)}")
        return True

    def _key_game(self, event):
        key, game = event.key, self.game
        if game.mode == "results":
            if key in (pygame.K_RETURN, pygame.K_ESCAPE):
                if game.replay_mode:
                    game.stop_replay_playback()
                    self.apply_settings()
                    self.screen = "menu"
                else:
                    self._to_detail_guarded()
                    self._refresh_detail_scroll()
            elif key == self.binding("restart"):
                if game.replay_mode:
                    self.start_replay()
                else:
                    self.start_play()
            elif key == self.binding("quit"):
                return False
            return True
        if game.mode == "countdown":
            if key == pygame.K_ESCAPE or key == self.binding("end_song"):
                game.cancel_countdown()
                if game.replay_mode:
                    game.stop_replay_playback()
                    self.apply_settings()
                    self.screen = "menu"
                else:
                    self._to_detail_guarded()
            return True
        if game.mode == "learning":
            mod = getattr(event, "mod", 0) or 0
            step = 4 if mod & pygame.KMOD_SHIFT else 1
            if key == pygame.K_TAB:
                game.learn_anchor = 1 - game.learn_anchor
            elif key == pygame.K_LEFT:
                game.move_learn_anchor(-step)
            elif key == pygame.K_RIGHT:
                game.move_learn_anchor(step)
            elif key == pygame.K_UP:
                game.learn_anchor = 0
            elif key == pygame.K_DOWN:
                game.learn_anchor = 1
            elif key == pygame.K_SPACE:
                game.toggle_learn_preview()
            elif key == pygame.K_RETURN:
                game.start_trim_loop()
            elif key == pygame.K_ESCAPE:
                game.exit_learning()
                if self.detail is not None and not game.playing:
                    self._to_detail_guarded()
            return True
        # playing
        if game.replay_mode and key in LANE_KEYS:
            return True     # replay drives the lanes itself
        if key in LANE_KEYS:
            lane = LANE_KEYS.index(key)
            game.held.add(lane)
            game.press_lane(lane)
            return ("lane", lane)
        if key == pygame.K_ESCAPE or key == self.binding("end_song"):
            if game.replay_mode:
                game.stop_replay_playback()
                game.engine.pause()
                game.engine.clear_voices()
                self.apply_settings()
                self.screen = "menu"
            elif game.loop_section is not None:
                game.exit_section_loop()
            else:
                game.finish_run(early=True)   # early end still ranks
            return True
        if key == self.binding("quit"):
            return False
        mod = getattr(event, "mod", 0) or 0
        if key == self.binding("pause"):
            game.toggle_pause()
        elif key == self.binding("restart"):
            if game.replay_mode:
                self.start_replay()
            else:
                self.start_play()
        elif key == self.binding("scroll_down") and \
                mod & pygame.KMOD_SHIFT:
            game.offset_ms -= 5
            game._say(f"offset {game.offset_ms:+.0f}ms")
        elif key == self.binding("scroll_up") and \
                mod & pygame.KMOD_SHIFT:
            game.offset_ms += 5
            game._say(f"offset {game.offset_ms:+.0f}ms")
        elif key == self.binding("scroll_up") or key == pygame.K_UP \
                or key == pygame.K_RIGHTBRACKET:
            game.set_scroll(library.step_scroll(game.scroll, 1, step=self.scroll_step()))
        elif key == self.binding("scroll_down") or key == pygame.K_DOWN \
                or key == pygame.K_LEFTBRACKET:
            game.set_scroll(library.step_scroll(game.scroll, -1, step=self.scroll_step()))
        elif key in (pygame.K_LEFT, pygame.K_RIGHT) and \
                event.mod & pygame.KMOD_SHIFT:
            game.seek(-5 if key == pygame.K_LEFT else 5)
        # no in-game BPM hotkeys: BPM speed is set on the song page
        elif key == self.binding("learning"):
            if game.chart:
                game.enter_learning()
        elif key == self.binding("keysound_toggle") and \
                mod & pygame.KMOD_SHIFT:
            game.hitsound = not game.hitsound
            game._say(f"hitsound {'ON' if game.hitsound else 'OFF'}")
        elif key == self.binding("keysound_toggle"):
            game.toggle_keysound()
            self.settings["keysound"] = game.keysound
            self.save_all()
        elif key == self.binding("ghost"):
            game.ghost = not game.ghost
        elif key == self.binding("debug"):
            game.debug = not game.debug
            game._say(f"debug hints {'ON' if game.debug else 'OFF'}")
        return True

    def handle_mouse_motion(self, pos):
        game = self.game
        if (self.screen != "game" or game.mode != "learning"
                or not game.learn_drag or not game.learn_geom):
            return True
        geom = game.learn_geom
        frac = ((pos[0] - geom["x0"])
                / max(1.0, geom["x1"] - geom["x0"]))
        frac = max(0.0, min(1.0, frac))
        if game.learn_drag == "playhead":
            game.set_learn_playhead_tt(
                frac * game.learn_total_bars * practice.BAR_TT)
        else:
            anchor = 0 if game.learn_drag == "start" else 1
            game.set_learn_anchor_bar(
                anchor, frac * game.learn_total_bars)
        return True

    def handle_mouse_up(self, pos=None):
        game = self.game
        if game.learn_drag:
            game.learn_drag = None
            game._persist_trim()
        return True

    def handle_click(self, pos, button=1):
        self._learn_click_x, self._learn_click_y = pos
        for rect, action, data in reversed(self.click_regions):
            if rect.collidepoint(pos):
                if button == 3:         # right-click: chip removes
                    if action in ("recent_filter",
                                  "recent_filter_remove"):
                        self.remove_recent_filter(data)
                    return True
                return self._click(action, data)
        return True

    def _click(self, action, data):
        if action == "menu":
            self.menu_cursor = data
            return self._key_menu(pygame.K_RETURN)
        if action == "folder":
            if data != self.folder_cursor:
                self.play_ui_tick()
            self.folder_cursor = data
            self.set_focus("folders")
            self.switch_folder(self.folder_items()[data][0])
        elif action == "song":
            if data == self.cursor and self.selected:
                self.open_detail(self.selected)
            else:
                self.cursor = data
                self.play_ui_tick()
                self.set_focus("list")
                self._sel_changed_at = time.perf_counter()
                self._stop_preview()
        elif action == "search":
            now = time.perf_counter()
            if self.focus == "search" and \
                    now - self._search_click_at < 0.4:
                self.search_anchor = 0
                self.search_caret = len(self.search)
            else:
                self.set_focus("search")   # focus selects all
            self._search_click_at = now
        elif action == "recent_filter":
            self.apply_recent_filter(data)
        elif action == "recent_filter_remove":
            self.remove_recent_filter(data)
        elif action == "detail_row":
            self.detail_focus = data
        elif action == "play":
            self.start_play()
        elif action == "settings_row":
            self.settings_cursor = data
            return self._key_settings(pygame.K_RETURN)
        elif action == "learn_drag":
            self.game.learn_drag = data
            if data in ("start", "end"):
                self.game.learn_anchor = 0 if data == "start" else 1
            self.handle_mouse_motion(
                (self._learn_click_x, self._learn_click_y)
                if hasattr(self, "_learn_click_x") else (0, 0))
        elif action == "learn_loop":
            self.game.start_trim_loop()
        elif action == "learn_preview":
            self.game.toggle_learn_preview()
        return True


def _open_folder_dialog():
    if sys.platform == "darwin":
        # tkinter in the bundled Python crashes on macOS; use the
        # native folder chooser via osascript instead
        try:
            import subprocess
            out = subprocess.run(
                ["osascript", "-e",
                 'POSIX path of (choose folder with prompt '
                 '"Choose library folder")'],
                capture_output=True, text=True, timeout=300)
            path = out.stdout.strip()
            return path or None
        except Exception:
            return None
    try:
        import tkinter
        from tkinter import filedialog
        root = tkinter.Tk()
        root.withdraw()
        path = filedialog.askdirectory(title="Choose library folder")
        root.destroy()
        return path or None
    except Exception:
        return None


def main(argv=None):
    parser = argparse.ArgumentParser(description="BublCan Player")
    parser.add_argument("file", nargs="?",
                        help=".vos chart file (opens its song page)")
    parser.add_argument("--speed", type=float, default=None,
                        help="BPM percent (default: remembered / 100)")
    parser.add_argument("--fps", type=int, default=None,
                        help="frame rate cap (default: settings, 120; "
                             "0 = uncapped)")
    parser.add_argument("--scroll", type=float, default=None,
                        help="scroll speed multiplier (default: "
                             "remembered / scroll preset)")
    parser.add_argument("--offset-ms", type=float, default=None,
                        help="audio/visual sync offset in ms")
    parser.add_argument("--library", default=None,
                        help="library root folder to browse")
    parser.add_argument("--fullscreen", action="store_true")
    parser.add_argument("--demo", action="store_true",
                        help="scripted demo: play demo.vos at 100%%, "
                             "then learning practice at 50%%")
    parser.add_argument("--ghost", action="store_true",
                        help="show accompaniment notes faintly")
    parser.add_argument("--debug-log", action="store_true",
                        help="write debug.log for hitch "
                             "diagnosis (not for release)")
    parser.add_argument("--debug", action="store_true",
                        help="show empty-press timing diagnostic (F9 toggles)")
    parser.add_argument("--encoding", default=None,
                        help="force title encoding, e.g. gbk / euc_kr / big5 "
                             "(default: auto-detect, Korean-first)")
    parser.add_argument("--keys", default=None,
                        help='lane keys as 7 characters, space = spacebar '
                             '(default "wer uio"; e.g. --keys "sdf jkl")')
    args = parser.parse_args(argv)
    if getattr(args, "debug_log", False):
        globals()["DEBUG_LOG"] = True
        dlog("debug log enabled via --debug-log")

    pygame.init()
    # Critical on Windows with a CJK IME active: text input makes the
    # IME swallow letter keys (W/E/R/U/I/O never arrive, space does).
    # Text input is only enabled while the search box is focused.
    pygame.key.stop_text_input()
    pygame.key.set_repeat(400, 40)   # held Left/Right/Backspace
    if args.encoding:
        voschart.set_text_encoding(args.encoding)
    pygame.display.set_caption("BublCan Player  [build " + BUILD + "]")
    try:
        _icon_path = library.resource_path("icon.png")
        pygame.display.set_icon(pygame.image.load(_icon_path))
    except Exception:
        pass
    settings = library.load_settings()
    flags = pygame.RESIZABLE | \
        (pygame.FULLSCREEN if args.fullscreen else 0)
    # Window opens directly at 1080x720 and is never resized by
    # the app: OS window resizing black-screens on Windows. The
    # -/= keys scale the rendered content inside the fixed window
    # instead (content_scale, see present_content).
    # vsync caps at the display refresh (60 on many Macs) even when
    # the fps cap is 120; the loop already paces frames in software,
    # so skip vsync on macOS
    screen = pygame.display.set_mode(
        (1080, 720), flags, vsync=0 if sys.platform == "darwin" else 1)
    _disable_ime()
    refresh_hz = None
    try:
        refresh_hz = pygame.display.get_current_refresh_rate()
    except Exception:
        pass

    engine, has_audio = make_engine()
    if has_audio:
        try:
            engine.start_idle()     # so select-screen preview sounds
        except Exception:
            pass
    if args.library:
        settings["library_root"] = args.library
    if args.fps is not None:
        settings["fps"] = args.fps
    if args.offset_ms is not None:
        settings["offset_ms"] = args.offset_ms
    if args.keys:
        spec = args.keys
        if len(spec) != 7:
            parser.error('--keys needs exactly 7 characters')
        for i, ch in enumerate(spec):
            settings["keys"][f"lane{i}"] = "space" if ch == " " else ch.lower()
    app = App(engine, has_audio, settings=settings)
    app._fullscreen = bool(args.fullscreen)
    app._windowed_size = (1080, 720)
    app.fullscreen_request = False
    app.game.ghost = args.ghost
    if args.demo:
        # sandbox: demo scores/stats/settings never touch disk
        app.demo_sandbox = True
        app.game.demo_sandbox = True
        app.scores = copy.deepcopy(app.scores)
        app.game.stats = copy.deepcopy(app.game.stats)
        app.demo_phase = "menu"
        app.demo_at = time.perf_counter() + 1.0
    app.game.debug = args.debug
    renderer = Renderer()
    # pygame.SCALED: GPU scales the 1080x720 logical picture
    # proportionally (letterboxed) when the user drags/fullscreens.
    # UI renders to an offscreen 1080x720 canvas; present_content
    # blits it into the window at content_scale (plain blit at
    # 100%, smoothscale below that).
    canvas = pygame.Surface((1080, 720))
    renderer.skip_bg = True

    def open_file(path):
        try:
            entry = app.index.by_path(path) or library.entry_for_file(path)
        except Exception as e:
            app.say(f"Load failed: {e}", 6)
            return
        app.open_detail(entry,
                        speed_pct=int(args.speed) if args.speed else None,
                        scroll=args.scroll)

    if args.file:
        open_file(args.file)

    clock = pygame.time.Clock()
    fps = 0.0
    running = True
    frame_deadline = time.perf_counter()
    search_was_focused = False
    pending_resize = None
    while running:
        cap = app.settings.get("fps", 120)
        if cap and cap > 0:
            frame_deadline += 1.0 / cap
            now_p = time.perf_counter()
            if frame_deadline < now_p - 0.05:
                frame_deadline = now_p
            wait = frame_deadline - now_p
            if wait > 0.0015:
                time.sleep(wait - 0.001)
            while time.perf_counter() < frame_deadline:
                pass
        dt = clock.tick(0) / 1000.0
        if dt > 0:
            fps = fps * 0.92 + (1.0 / dt) * 0.08 if fps else 1.0 / dt
        # text input only while searching (IME would eat game keys)
        search_focused = app.screen == "select" and app.focus == "search"
        if search_focused != search_was_focused:
            search_was_focused = search_focused
            if search_focused:
                pygame.key.start_text_input()
            else:
                pygame.key.stop_text_input()
                _disable_ime()
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                running = False
            elif event.type == pygame.VIDEORESIZE:
                pending_resize = event.size
            elif event.type == pygame.WINDOWFOCUSGAINED:
                if not search_focused:
                    _disable_ime()
            elif event.type == pygame.KEYUP:
                app.handle_key_up(event)
                if event.key in LANE_KEYS:
                    app.game.key_up(LANE_KEYS.index(event.key))
            elif event.type == pygame.MOUSEWHEEL:
                if app.screen == "game" and app.game.mode == "play":
                    app.game.set_scroll(library.step_scroll(
                        app.game.scroll, event.y,
                        step=app.scroll_step()))
                elif app.screen in ("select", "settings"):
                    app.handle_wheel(event.y, _mouse_content_pos(
                        pygame.mouse.get_pos(),
                        app.settings.get("content_scale", 1.0)))
            elif event.type == pygame.MOUSEMOTION:
                if event.buttons[0]:
                    app.handle_mouse_motion(_mouse_content_pos(
                        event.pos,
                        app.settings.get("content_scale", 1.0)))
            elif event.type == pygame.MOUSEBUTTONUP and \
                    event.button == 1:
                app.handle_mouse_up()
            elif event.type == pygame.MOUSEBUTTONDOWN and \
                    event.button in (1, 3):
                if app.handle_click(_mouse_content_pos(
                        event.pos,
                        app.settings.get("content_scale", 1.0)),
                        event.button) is False:
                    running = False
            elif event.type == pygame.KEYDOWN:
                result = app.handle_key(event)
                if result is False:
                    running = False
                elif isinstance(result, tuple) and result[0] == "lane":
                    renderer.press_flash(result[1])
        _hide_mouse = app.screen == "game" and (
            app.game.mode in ("play", "countdown", "ready")
            or (app.game.mode == "learning" and (
                app.game.learn_previewing
                or app.game.loop_section is not None)))
        pygame.mouse.set_visible(not _hide_mouse)
        _dbg_t = time.perf_counter() if DEBUG_LOG else 0
        app.update(pressed=pygame.key.get_pressed())
        _dbg_update = time.perf_counter() - _dbg_t if DEBUG_LOG else 0
        game = app.game
        for ev in game.events:
            kind, lane, grade = ev[0], ev[1], ev[2]
            if 0 <= lane <= 6:
                renderer.spawn(kind, lane, grade)
                if kind == "hit" and len(ev) > 3 and ev[3] is not None:
                    renderer.spawn_ghost(lane, grade)
        game.events.clear()
        if getattr(app, "fullscreen_request", False):
            app.fullscreen_request = False
            if getattr(app, "_fullscreen", False):
                screen = pygame.display.set_mode(
                    getattr(app, "_windowed_size", (1080, 720)),
                    pygame.RESIZABLE)
                app._fullscreen = False
            else:
                app._windowed_size = screen.get_size()
                screen = pygame.display.set_mode(
                    (0, 0), pygame.FULLSCREEN | pygame.RESIZABLE)
                app._fullscreen = True
            _disable_ime()
            pending_resize = None
        elif pending_resize:
            if pending_resize == screen.get_size() or \
                    getattr(app, "_fullscreen", False):
                # mode-switch echo, not a user drag
                pending_resize = None
            elif pending_resize[0] > 0 and pending_resize[1] > 0:
                # recreate outside the event loop, no vsync arg:
                # set_mode inside VIDEORESIZE segfaulted on Windows
                screen = pygame.display.set_mode(pending_resize,
                                                 flags)
                pending_resize = None
        _dbg_t = time.perf_counter() if DEBUG_LOG else 0
        renderer.draw_frame(
            screen, app, fps, refresh_hz,
            app.settings.get("content_scale", 1.0))
        pygame.display.flip()
        if DEBUG_LOG:
            _dbg_draw = time.perf_counter() - _dbg_t
            _in_window = app.screen == "game" and app.game.mode in (
                "countdown", "ready", "play") and (
                app.game.mode != "play" or app.game.pos < 10.0)
            if _in_window and (dt * 1000 > 12 or _dbg_draw * 1000 > 12):
                dlog(f"slow frame mode={app.game.mode} "
                     f"pos={app.game.pos:.3f} dt={dt*1000:.1f}ms "
                     f"update={_dbg_update*1000:.1f}ms "
                     f"draw+flip={_dbg_draw*1000:.1f}ms fps={fps:.0f}")
    app._scan_cancel = True
    app.flush_all()   # clean exit: write every dirty JSON store
    if isinstance(engine, SoundDeviceEngine):
        engine.close()
    pygame.quit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
