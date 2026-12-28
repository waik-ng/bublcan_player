"""App state machine, main loop and entry point."""
from __future__ import annotations
import argparse, bisect, copy, math, os, queue, random, sys
import threading, time, warnings, webbrowser
warnings.filterwarnings("ignore", category=DeprecationWarning)
import numpy as np
import pygame
import library, practice, synth, voschart
from voschart import is_hold as _is_hold, load_chart
from common import *
import common
from engine import ClockEngine, SoundDeviceEngine, VoiceMixer, make_engine
from game import Game, LoadCancelled, NoteState, is_hold_note
from ui import (RendererBase, _disable_ime, _key_code, _key_label,
                _mouse_content_pos, _physical_mouse_pos,
                content_transform, hold_max_rate, hold_repeat_rate,
                next_select_focus, page_jump, present_content,
                spring_step)
from pages.menu import MenuDraw, MenuKeys
from pages.select import SelectDraw, SelectKeys
from pages.detail import DetailDraw, DetailKeys
from pages.settings import SettingsDraw, SettingsKeys
from pages.gameplay import GameplayDraw, GameplayKeys
from pages.learning import LearningDraw
from pages.results import ResultsDraw
from bullettime import BulletTime, BulletTimeDraw, BulletTimeKeys


class Renderer(RendererBase, MenuDraw, SelectDraw, DetailDraw,
               SettingsDraw, GameplayDraw, LearningDraw, ResultsDraw,
               BulletTimeDraw):
    """Full renderer: shared base + per-page draw mixins."""


class App(MenuKeys, SelectKeys, DetailKeys, SettingsKeys, GameplayKeys,
          BulletTimeKeys):
    """Screen state machine: menu / select / detail / settings / game.

    Gameplay itself stays in Game; App owns library browsing,
    per-(song, speed) settings, leaderboards and persistence.
    """

    UI_TICK_INTERVAL = 0.05     # max ~20 ticks/sec while scrolling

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
        self.bullettime = BulletTime(self.game)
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
        self.settings["folder_cursors"] = \
            library.normalize_folder_cursors(
                self.settings.get("folder_cursors"))
        self.entries = []
        self.cursor = 0
        # previous session's cursor song, applied once the index
        # has it (cache hit now, or after the startup scan)
        self._restore_pending = \
            self.settings.get("last_selected_path") or None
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
            self._try_restore_selection(
                final=not (self._scan_thread
                           and self._scan_thread.is_alive()))
        else:
            self._restore_pending = None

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
        synth.set_sample_cache_mb(
            library.normalize_sample_cache_mb(
                s.get("sample_cache_mb", 1024)))
        self.game.ui_sounds = bool(s.get("ui_sounds", True))
        self.game.play_mode = library.normalize_play_mode(
            s.get("play_mode"))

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
        # memory wins over disk: during runtime the file is
        # stale by design (written only on exit), so never let
        # a disk re-read clobber a fresher in-memory replay
        if self.game.last_replay_data is not None:
            self.last_replay = self.game.last_replay_data
        elif not self.last_replay:
            self.last_replay = library.load_last_replay()

    def start_replay(self):
        replay = (self.game.last_replay_data or self.last_replay
                  or library.load_last_replay())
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
        if self.game.last_replay_data or self.last_replay:
            # belt and braces: a replay in memory must reach
            # disk on exit even if its dirty flag was lost
            dirty.add("replay")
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
            self.dirty_stores.add("replay")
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
        # back at select/menu: release the last song's rendered
        # audio (backing + clips can be hundreds of MB) instead
        # of pinning it until the next song's render overlaps it
        if self.screen in ("select", "menu") \
                and self.loading is None:
            if self._prepared is not None:
                self._prepared = None
            if self.game.chart is not None:
                self.game.release_song()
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
            self._try_restore_selection(final=True)
        elif self.scan_state and now >= self._scan_refresh_at:
            # show songs progressively while the scan runs
            self._scan_refresh_at = now + 0.5
            self.refresh_entries(keep_cursor=True)
            self._try_restore_selection()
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
                self._remember_selection()
                if self.selected:
                    self.open_detail(self.selected)
        self._maybe_preview()
        if self.screen == "game":
            if self.game.mode == "bullettime":
                self.bullettime.update()
            else:
                self.game.update()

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
        # Same latch for Space: it is a toggle/confirm almost
        # everywhere (learning preview play/pause, menu/select/
        # detail confirm, settings toggle), so key repeat or
        # queued KEYDOWNs from one physical press must act once
        # -- otherwise preview starts then immediately stops, or
        # confirm cascades menu -> select -> detail -> play.
        # Track the physical down state even where repeats are
        # legitimate (search typing, rebinding capture) so a
        # press that started there cannot fire on leaving it.
        # During play Space is a lane key; swallowing repeats is
        # correct there too (the lane is already held).
        if key == pygame.K_SPACE:
            already_down = getattr(self, "_space_latched", False)
            self._space_latched = True
            typing = (self.screen == "select"
                      and self.focus == "search")
            if already_down and not typing \
                    and self.rebinding is None:
                return True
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
            if self.game.mode == "bullettime":
                return self._key_bullettime(event)
            return self._key_game(event)
        return True

    def _key_loading(self, key):
        if key == pygame.K_ESCAPE or key == self.binding("end_song"):
            self.cancel_loading()
        elif key == self.binding("quit"):
            return False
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
        if action == "version_link":
            webbrowser.open(
                "https://github.com/waik-ng/bublcan_player")
        elif action == "menu":
            self.menu_cursor = data
            return self._key_menu(pygame.K_RETURN)
        if action == "folder":
            self._restore_pending = None
            if data != self.folder_cursor:
                self.play_ui_tick()
            self.folder_cursor = data
            self.set_focus("folders")
            self.switch_folder(self.folder_items()[data][0])
        elif action == "song":
            if data == self.cursor and self.selected:
                self.open_detail(self.selected)
            else:
                self._restore_pending = None
                self.cursor = data
                self.play_ui_tick()
                self.set_focus("list")
                self._sel_changed_at = time.perf_counter()
                self._stop_preview()
                self._remember_selection()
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
        elif action == "learn_bullet":
            self.start_bullettime_trim()
        elif action == "learn_preview":
            self.game.toggle_learn_preview()
        return True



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
        common.DEBUG_LOG = True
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
            elif event.type == pygame.WINDOWFOCUSLOST:
                # KEYUP may never arrive; don't leave Esc/Space
                # latched (dead) when focus returns
                app._esc_latched = False
                app._space_latched = False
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
            app.game.mode in ("play", "countdown", "ready", "bullettime")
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
        if common.DEBUG_LOG:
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
