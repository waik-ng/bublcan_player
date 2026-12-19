"""detail page: draw + event handling mixins."""
from __future__ import annotations
import argparse, bisect, copy, math, os, queue, random, sys
import threading, time, warnings
warnings.filterwarnings("ignore", category=DeprecationWarning)
import numpy as np
import pygame
import library, practice, synth, voschart
from voschart import is_hold as _is_hold, load_chart
from common import *
import common
from game import Game, LoadCancelled, NoteState, is_hold_note
from ui import (_font, ScaledImg, ScaledSurf, _scaled_draw, RendererBase,
                content_transform, present_content, _physical_mouse_pos,
                _mouse_content_pos, _disable_ime, _key_code, _key_label,
                next_select_focus, hold_max_rate, hold_repeat_rate,
                page_jump, spring_step, SELECT_FOCUS_ORDER, FOCUS_FRAME)

class DetailDraw:
    def _draw_detail(self, surf, app):
        w, h = surf.get_size()
        self._app_bg(surf, accent=CANDY_CYAN)
        e = app.detail
        if e is None:
            return
        chip_w = self._lv_chip(surf, e["level"], 40, 30, 20)
        self._text(surf, f"#{library.file_stem(e)}",
                   52 + chip_w, 36, 20, DIM, True)
        if app.song_key(e) in app.scores.get("favorites", []):
            self._text(surf, "★ Favorite", 300, 34, 18, CANDY_PINK, True)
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
             ("auto: " + {
                 "constant": "constant scroll",
                 "proportional": "proportional to effective BPM",
                 "inverse": "inverse to effective BPM",
             }[library.normalize_scroll_auto_mode(
                 app.settings.get("scroll_auto_mode"))]
              + " (Shift+F5 resets)") if
             app.detail_scroll_auto else "remembered for this speed · Shift+F5 resets to auto"),
            ("Start",
             "Enter · audio ready" if app.preload_ready()
             else "Enter · preparing audio in background"),
        ]
        y = 366
        for i, (label, sub) in enumerate(rows):
            sel = i == app.detail_focus
            r = pygame.Rect(56, y - 6, 438, 58)
            if sel:
                self._card(surf, r, PANEL_SEL, CANDY_CYAN, radius=12)
            if i == 2:
                self._icon_text(surf, "play", label, 72, y, 26,
                                TEXT if sel else DIM, sel,
                                align="left")
            else:
                self._text(surf, label, 72, y, 24,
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


class DetailKeys:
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
        self.say("scroll: auto (%s)" % {
            "constant": "constant scroll",
            "proportional": "proportional to effective BPM",
            "inverse": "inverse to effective BPM",
        }[library.normalize_scroll_auto_mode(
            self.settings.get("scroll_auto_mode"))])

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

