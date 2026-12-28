"""Game: chart loading, judgment, learning/replay state."""
from __future__ import annotations
import argparse, bisect, copy, math, os, queue, random, sys
import threading, time, warnings
warnings.filterwarnings("ignore", category=DeprecationWarning)
import numpy as np
import pygame
import library, playmode, practice, synth, voschart
from voschart import is_hold as _is_hold, load_chart
from common import *
import common
from engine import ClockEngine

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
        self._learn_stats_cache = None  # (key, trim_stats dict)
        self.learn_drag = None      # "start" | "end" | "playhead"
        self._was_playing = False
        self.bpm_locked = False     # detail flow: BPM fixed in-game
        self.judge_windows = list(JUDGE_WINDOWS)  # [(sec, grade)]
        self.miss_window = MISS_WINDOW            # = GOOD window
        self.countdown_until = 0.0  # wall time when countdown ends
        self.countdown_total = 3.0
        self.chart_path = None      # path of loaded chart (replay)
        self.replay_mode = False    # playing back last_replay
        self.play_mode = "normal"   # setting: normal/mirror/random
        self.session_play_mode = "normal"  # this run (replay too)
        self.lane_map = list(range(7))     # orig lane -> played
        self.play_seed = None       # Random seed of this run
        # learning page session: one fixed Random seed from entry
        # until exit; practice/bullet-time restarts reuse it
        self.learn_play_mode = "normal"
        self.learn_play_seed = None
        self._learn_seed_active = False
        self._pre_learn_play_mode = "normal"
        self._pre_learn_play_seed = None
        self._replay_play_mode = "normal"
        self._replay_play_seed = None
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

    def _apply_play_mode(self, mode=None, seed=None):
        """(Re)map lanes for a new session; Random reshuffles
        unless a seed is given (replay / learning page)."""
        mode = playmode.normalize(
            self.play_mode if mode is None else mode)
        self.lane_map, self.play_seed = playmode.lane_map(mode, seed)
        self.session_play_mode = mode
        playmode.apply(self.chart, self.lane_map)
        return self.lane_map

    def _fix_learn_play_mode(self):
        """Entering the learning page fixes one Random seed for
        the whole page session and applies it immediately, so
        the edit-page preview matches practice/bullet time.
        The pre-entry mapping is remembered: leaving the page
        restores it (F7 mid-song must not remap a resumed run)."""
        if self._learn_seed_active:
            return
        self._pre_learn_play_mode = self.session_play_mode
        self._pre_learn_play_seed = self.play_seed
        self.learn_play_mode = playmode.normalize(self.play_mode)
        self._apply_play_mode(self.learn_play_mode)
        self.learn_play_seed = self.play_seed
        self._learn_seed_active = True

    def _apply_learn_play_mode(self):
        """Practice/bullet time inside the learning page reuse
        the page session's fixed seed (no reshuffle on restart)."""
        if not self._learn_seed_active:
            self._fix_learn_play_mode()
            return self.lane_map
        return self._apply_play_mode(self.learn_play_mode,
                                     self.learn_play_seed)

    def _clear_learn_play_mode(self, restore=False):
        if restore and self._learn_seed_active and self.chart:
            self._apply_play_mode(self._pre_learn_play_mode,
                                  self._pre_learn_play_seed)
        self._learn_seed_active = False
        self.learn_play_seed = None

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
        playmode.capture(self.chart)
        # fresh chart lanes are unmapped; any learning page
        # session belonged to the previous chart
        self._clear_learn_play_mode()
        self.session_play_mode = "normal"
        self.lane_map = list(range(7))
        self.play_seed = None
        playmode.apply(self.chart, self.lane_map)
        self.sections = prep["sections"]
        self.loop_section = None
        self._render_cache = {(round(self.speed, 2), self.keysound):
                              prep["buf"]}
        self._clips = prep["clips"]
        self._clips_speed = round(self.speed, 2) if self.keysound \
            else None
        # template cache only speeds up the initial render;
        # retaining it pins 60-80 MB of mono waves per .vos
        # song for a possible keysound toggle (which simply
        # regenerates templates on demand via _render)
        self._template_cache = {}
        self._template_speed = round(self.speed, 2)
        if isinstance(prep.get("template_cache"), dict):
            prep["template_cache"].clear()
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
        # keep only the current buffer: every speed/keysound
        # variant retained was another ~60 MB pinned per song
        buf = self._render_cache[key]
        self._render_cache = {key: buf}
        self._template_cache = {}
        return buf

    def release_song(self):
        """Drop the loaded chart + rendered audio (back at
        select/menu). Without this the last song's backing +
        clips (hundreds of MB) stay pinned and overlap the
        next song's render, ratcheting RSS up per song."""
        self.chart = None
        self.sections = []
        self.note_states = []
        self._render_cache = {}
        self._clips = {}
        self._clips_speed = None
        self._empty_clips = {}
        self._learn_preview_cache = {}
        self._learn_stats_cache = None
        self._template_cache = {}
        self.loop_section = None
        self._clear_learn_play_mode()
        self.mode = "empty"
        try:
            self.engine.clear_voices()
            self.engine.drop_buffer()
        except Exception:
            pass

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
        self._clear_learn_play_mode()
        self._apply_play_mode()   # formal play reshuffles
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
        if self._learn_seed_active:
            # practice inside the learning page: fixed page seed,
            # Enter repeat / restart does not reshuffle
            self._apply_learn_play_mode()
        elif self.loop_section is section and self.mode == "play":
            # restart of the same practice pass reuses its seed
            self._apply_play_mode(self.session_play_mode,
                                  self.play_seed)
        else:
            self._apply_play_mode()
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
        self._clear_learn_play_mode()
        if self.replay_mode:
            self._apply_play_mode(self._replay_play_mode,
                                  self._replay_play_seed)
        else:
            self._apply_play_mode()   # formal play reshuffles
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
                           play_mode=self.session_play_mode,
                           speed_pct=int(round(self.speed * 100)),
                           total_notes=self.total_notes, rank=None,
                           replay=self.replay_mode)
        # last-play replay: formal runs only (early Esc end keeps
        # whatever was played); replay playback never overwrites.
        # Same accuracy >= 60% gate as leaderboard/learning: a
        # poor run is not worth keeping as the replay (user rule
        # 2026-12-19), so the previous replay stays.
        # Do NOT clear last_replay_data on a non-formal finish:
        # it holds the freshest formal run in memory until the
        # exit flush, and clearing it here (then re-reading the
        # stale file) lost the replay if the user watched the
        # replay before quitting.
        if (_record and not self.replay_mode and not self.demo_auto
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
        # one fixed Random seed for this page session; applied
        # now so the edit preview matches practice/bullet time
        self._fix_learn_play_mode()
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
        # page session over: next entry picks a new seed;
        # restore the mapping from before entry (resumed run)
        self._clear_learn_play_mode(restore=True)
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
        # trim_stats scans every chart note + every recorded
        # event; the panel asks for it every frame, which was
        # the biggest single cost in practice (~half the panel
        # draw). Inputs only change on trim/plays/chart change.
        key = (id(self.chart), id(self.learn_plays),
               len(self.learn_plays), self.learn_trim)
        cache = self._learn_stats_cache
        if cache is not None and cache[0] == key:
            return cache[1]
        stats = practice.trim_stats(self.chart, self.learn_plays,
                                    *self.learn_trim)
        self._learn_stats_cache = (key, stats)
        return stats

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
            "play_mode": self.session_play_mode,
            "play_seed": self.play_seed,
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
        # old replay JSONs have no play mode: normal mapping
        self._replay_play_mode = playmode.normalize(
            replay.get("play_mode"))
        self._replay_play_seed = replay.get("play_seed")
        self._apply_play_mode(self._replay_play_mode,
                              self._replay_play_seed)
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
