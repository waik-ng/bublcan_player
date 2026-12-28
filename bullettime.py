"""Bullet-time practice: silent, position-judged finger sequence.

Prototype (2026-12-27). No backing render, no keysound: a virtual
clock advances the chart position toward the next note group at
normal speed until the group enters the GREAT judgment window,
then bullet time: speed v = dist/TAU (time dilation ~ 1/dist),
so the note creeps asymptotically toward the judgment line and
never crosses it -- no hard stop. A correct press inside the
GREAT window clears the note (chord = all lanes); wrong presses
flash red, break combo and count as errors. Holds advance only
while held: releasing early freezes the scroll, re-pressing
resumes, and releasing inside the GREAT window of the (possibly
trim-clipped) tail clears it. Judgment is by position only --
every clear is PERFECT, there are no timing grades.

Entry: learning page Shift+Enter / Bullet time button (trim
segment only, Esc back to learning edit). Everything lives here; existing code
only gains small hooks. Rendering reuses the normal gameplay
draw: the virtual position is fed through Game._judge_pos (which
Game.pos already prefers over the audio clock) and the engine is
paused, so lanes/notes/HUD/panel draw unchanged. A trim segment
sets game.loop_section like practice, so only trim notes draw,
hold tails clip at the trim end, and the learning panel shows.
"""
from __future__ import annotations
import time
import pygame
import library
import practice
from common import *
from game import NoteState, is_hold_note

EPS = 1e-6
# Movement: while the next stop point (group head / hold tail) is
# farther than the GREAT window, the virtual clock runs at normal
# speed (base_speed musical sec per real sec). Inside the GREAT
# window, v = dist / TAU: exponential approach, dist decays as
# exp(-t/TAU), so the note never reaches or crosses the line.
# TAU=0.30s: at GREAT entry (dist=80ms at 100%) v is ~0.27x
# normal, after 0.3s dist is ~29ms, after 1s ~3ms. MIN_DIST
# floors the creep 0.5ms short of the line so float rounding can
# never land on/past it during a long wait.
TAU = 0.30
MIN_DIST = 0.0005
# pressing a next-group lane before the GREAT window but within
# BUFFER_SEC musical seconds is buffered (clears on GREAT entry
# if still held) instead of counted wrong: fingers anticipate
BUFFER_SEC = 0.30


class BulletTime:
    """State machine for one bullet-time run over a loaded chart.

    Pure logic over Game's render state (note_states / counts /
    combo / events); press/release arrive via press_lane() and
    held-set polling in update(), so it is headless-testable
    without the App or a display.
    """

    def __init__(self, game):
        self.game = game
        self.chart = None
        self.path = None
        self.scroll = 1.0
        self.base_speed = 1.0   # normal virtual-clock rate
        self.section = None     # trim Section or None (full song)
        self.return_to = "detail"
        self.pos = 0.0
        self.groups = []        # [(t, [NoteState, ...]), ...]
        self.group_idx = 0      # next group not fully pressed
        self.remaining = []     # unpressed NoteStates of that group
        self.active_holds = []  # NoteStates holding toward tail
        self.buffered = set()   # lanes pressed just before arrival
        self.cleared = 0        # judged clears (hold head+tail = 2)
        self.total = 0
        self.wrong = 0
        self.finished = False
        self.wrong_flash = {}   # lane -> wall time flash ends
        self._play_mode = "normal"   # mapping of this session
        self._play_seed = None       # reused on restart
        self._prev_held = set()
        self._last_wall = None

    # ---------------------------------------------------------- setup
    def start(self, chart, path=None, scroll=1.0, speed=1.0,
              section=None, return_to="detail"):
        game = self.game
        self.chart = chart
        self.path = path
        self.scroll = scroll
        self.base_speed = speed
        self.section = section
        self.return_to = return_to
        game.chart = chart
        game.chart_path = path
        game.speed = speed
        game.scroll = scroll
        game.loop_section = section
        game.replay_mode = False
        game._replay_playback = None
        game.result = None
        game._finish_recorded = False
        game.engine.pause()
        game.engine.clear_voices()
        game.held.clear()
        if getattr(game, "_learn_seed_active", False):
            # inside the learning page: the page session's
            # fixed seed, same as practice and the preview
            game._apply_learn_play_mode()
        else:
            game._apply_play_mode()
        self._play_mode = game.session_play_mode
        self._play_seed = game.play_seed
        self._reset()
        game.mode = "bullettime"
        game._say("Bullet time — silent, press the sequence "
                  "(Esc: back, F2: restart)", 4.0)
        return self

    def _reset(self):
        game = self.game
        game._reset_run()
        game.note_states = [NoteState(n)
                            for n in self.chart.user_notes]
        if self.section is not None:
            for ns in game.note_states:
                if not (self.section.t0 <= ns.note.t
                        < self.section.t1):
                    ns.state = "skipped"
        game._user_times = [n.t for n in self.chart.user_notes]
        game._all_times = [n.t for n in self.chart.notes]
        game._max_note_dur = max(
            (n.dur for n in self.chart.user_notes), default=0.0)
        # group playable notes by tick: a chord is one group and
        # clears only when every lane in it has been pressed.
        # Covered notes are excluded as usual (state "covered").
        groups = []
        for ns in game.note_states:
            if ns.state in ("covered", "skipped") \
                    or not 0 <= ns.note.lane <= 6:
                continue
            if groups and groups[-1][0] == ns.note.tt:
                groups[-1][1].append(ns)
            else:
                groups.append((ns.note.tt, [ns]))
        self.groups = [(members[0].note.t, members)
                       for _tt, members in groups]
        self.total = sum(2 if is_hold_note(ns.note) else 1
                         for _t, members in self.groups
                         for ns in members)
        if self.section is not None:
            # 1-bar count-in lead like practice: empty field,
            # clock runs at normal speed to the first group
            lead_tt = max(0, self.section.tt0 - practice.BAR_TT)
            self.pos = self.chart.tempo_map.tt_to_sec(lead_tt)
        else:
            self.pos = 0.0
        self.group_idx = 0
        self.remaining = list(self.groups[0][1]) if self.groups \
            else []
        self.active_holds = []
        self.buffered = set()
        self.cleared = 0
        self.wrong = 0
        self.finished = not self.groups
        self.wrong_flash = {}
        self._prev_held = set()
        self._last_wall = None
        self._sync()

    def restart(self):
        if self.chart is not None:
            self.game.held.clear()
            # restart inside the page/session reuses the seed;
            # only re-entering the learning page picks a new one
            self.game._apply_play_mode(self._play_mode,
                                       self._play_seed)
            self._reset()
            self.game.mode = "bullettime"

    def exit(self):
        """Hand the Game back: virtual clock off, no mode claim.
        The chart stays loaded; detail preload / next play
        re-prepares audio as usual."""
        self.game._judge_pos = None
        self.game._holding = []
        self.game.loop_section = None
        self.game.held.clear()
        if self.game.mode == "bullettime":
            self.game.mode = "ready"

    def _sync(self):
        # Game.pos prefers _judge_pos over the audio clock, so
        # the stock gameplay renderer draws at the virtual pos
        self.game._judge_pos = self.pos
        self.game._holding = list(self.active_holds)

    # ------------------------------------------------------- queries
    @property
    def next_group_t(self):
        if self.group_idx < len(self.groups):
            return self.groups[self.group_idx][0]
        return None

    @property
    def great_musical(self):
        """GREAT window in musical seconds (judge windows are
        real seconds at the entry BPM speed)."""
        wins = getattr(self.game, "judge_windows", None) or []
        great = wins[1][0] if len(wins) > 1 else 0.08
        return great * self.base_speed

    def _waiting_for_press(self):
        """Next group inside the GREAT window: a correct press
        clears now (the clock only creeps from here)."""
        t = self.next_group_t
        return t is not None and self.remaining \
            and t - self.pos <= self.great_musical + EPS

    def _waiting_for_release(self):
        return any(self._tail(ns) - self.pos
                   <= self.great_musical + EPS
                   for ns in self.active_holds)

    def _tail(self, ns):
        tail = ns.note.t + ns.note.dur
        if self.section is not None:
            tail = min(tail, self.section.t1)
        return tail

    def _blocked(self):
        if self.finished:
            return True
        # an active hold whose lane is not held freezes scroll
        # (waiting for a press/release only creeps, never blocks)
        return any(ns.note.lane not in self.game.held
                   for ns in self.active_holds)

    def _stop_point(self):
        """Next position the clock must not pass."""
        stops = []
        t = self.next_group_t
        if t is not None and self.remaining:
            stops.append(t)
        stops.extend(self._tail(ns) for ns in self.active_holds)
        future = [s for s in stops if s > self.pos + EPS]
        return min(future) if future else None

    # -------------------------------------------------------- input
    def press_lane(self, lane):
        game = self.game
        if self.finished or self.chart is None:
            return
        # re-pressing an active hold's lane resumes the scroll;
        # it is never an error and never double-counts
        if any(ns.note.lane == lane for ns in self.active_holds):
            return
        # correct lane of the next group: clears inside the
        # GREAT window, buffers shortly before it, wrong if
        # pressed earlier than that or on any other lane
        t = self.next_group_t
        if t is not None:
            for ns in list(self.remaining):
                if ns.note.lane == lane:
                    dist = t - self.pos
                    if dist <= self.great_musical + EPS:
                        self._press_note(ns)
                    elif dist <= BUFFER_SEC:
                        self.buffered.add(lane)
                    else:
                        self._wrong(lane)
                    return
        self._wrong(lane)

    def _press_note(self, ns):
        game = self.game
        self.remaining.remove(ns)
        self.buffered.discard(ns.note.lane)
        if is_hold_note(ns.note):
            ns.state = "holding"
            self.active_holds.append(ns)
        else:
            ns.state = "hit"
        self._clear(ns.note.lane, ns.note)
        if not self.remaining:
            self.group_idx += 1
            self.remaining = list(self.groups[self.group_idx][1]) \
                if self.group_idx < len(self.groups) else []
            self.buffered.clear()
        self._check_finished()
        self._sync()

    def _clear(self, lane, note=None):
        game = self.game
        self.cleared += 1
        game.counts["PERFECT"] += 1
        game.combo += 1
        game.max_combo = max(game.max_combo, game.combo)
        game.last_judgment = ("PERFECT", 0.0, time.perf_counter())
        game.events.append(("hit", lane, "PERFECT", note))

    def _wrong(self, lane):
        game = self.game
        self.wrong += 1
        game.counts["BAD"] += 1
        game.combo = 0
        game.last_judgment = ("BAD", 0.0, time.perf_counter())
        game.events.append(("miss", lane, "MISS"))
        self.wrong_flash[lane] = time.perf_counter() + 0.35

    def _release_lane(self, lane):
        self.buffered.discard(lane)
        for ns in list(self.active_holds):
            if ns.note.lane != lane:
                continue
            if self._tail(ns) - self.pos \
                    <= self.great_musical + EPS:
                # release inside the tail's GREAT window clears
                self.active_holds.remove(ns)
                ns.state = "hit"
                self._clear(lane, ns.note)
            # early release: scroll freezes in _blocked() until
            # the lane is pressed again; no penalty, no clear
        self._check_finished()
        self._sync()

    def _check_finished(self):
        if self.group_idx >= len(self.groups) \
                and not self.active_holds:
            self.finished = True

    def _advance(self, stop, dt):
        """Move toward `stop`: normal speed until the GREAT
        window, then exponential creep v = dist/TAU. Analytic
        in both phases, so frame rate cannot change the path
        and the position never reaches the stop point."""
        import math
        dist = stop - self.pos
        great = self.great_musical
        if dist > great:
            run = min(dt, (dist - great) / self.base_speed)
            self.pos += self.base_speed * run
            dt -= run
            dist = stop - self.pos
        if dt > 0 and dist > MIN_DIST:
            dist = max(MIN_DIST, dist * math.exp(-dt / TAU))
            self.pos = stop - dist
        if self.section is not None:
            # learning panel playhead tracks the segment
            self.game.learn_playhead_tt = int(
                self.chart.tempo_map.sec_to_tt(self.pos))

    # -------------------------------------------------------- update
    def update(self, dt=None):
        """Advance the virtual clock by dt real seconds (wall
        clock when dt is None, clamped so a hitch cannot jump)."""
        if self.chart is None:
            return
        now = time.perf_counter()
        if dt is None:
            dt = 0.0 if self._last_wall is None else \
                min(0.1, now - self._last_wall)
        self._last_wall = now
        # releases arrive via held-set polling (the main loop's
        # game.key_up is a no-op outside play mode)
        released = self._prev_held - self.game.held
        self._prev_held = set(self.game.held)
        for lane in released:
            self._release_lane(lane)
        if self.finished or dt <= 0:
            self._sync()
            return
        if not self._blocked():
            stop = self._stop_point()
            if stop is not None:
                self._advance(stop, dt)
        # GREAT entry: buffered correct presses clear
        if self._waiting_for_press() and self.buffered:
            for ns in list(self.remaining):
                if ns.note.lane in self.buffered \
                        and ns.note.lane in self.game.held:
                    self._press_note(ns)
        self._sync()


class BulletTimeDraw:
    """Renderer mixin: stock gameplay draw + bullet-time overlay."""

    def _draw_bullettime(self, surf, app, fps, refresh_hz):
        game = app.game
        bt = app.bullettime
        self.draw(surf, game, fps, refresh_hz, app)
        w, h = surf.get_size()
        x0, lane_w, judge_y = self._lane_geometry(w, h)
        now = time.perf_counter()
        # wrong-press feedback: red wash over the lane + key cap
        for lane, until in list(bt.wrong_flash.items()):
            if now >= until:
                del bt.wrong_flash[lane]
                continue
            a = int(150 * (until - now) / 0.35)
            overlay = pygame.Surface((lane_w, judge_y + 72),
                                     pygame.SRCALPHA)
            overlay.fill((230, 40, 60, a))
            surf.blit(overlay, (x0 + lane * lane_w, 0))
        # banner + live stats (the side panel shows counts too,
        # but cleared/total + wrong are the practice numbers)
        label = "BULLET TIME · silent"
        img = self.font(19, True).render(label, True, ACCENT)
        pill = pygame.Rect(x0, 10, img.get_width() + 24, 34)
        self._draw_text_pill(surf, pill, (255, 255, 255, 205),
                             19, label, 19, ACCENT, True, 12, 6)
        stats = (f"cleared {bt.cleared}/{bt.total} · "
                 f"wrong {bt.wrong} · max combo {game.max_combo}")
        self._text(surf, stats, x0 + 8, 54, 16, LIGHT_TEXT, True)
        if bt.finished:
            rect = pygame.Rect(w // 2 - 240, h // 2 - 120, 480, 240)
            self._card(surf, rect, alpha=235)
            self._text(surf, "Bullet time complete",
                       w // 2, rect.y + 34, 30, TEXT, True,
                       align="center")
            self._text(surf,
                       f"cleared {bt.cleared}/{bt.total} · "
                       f"wrong presses {bt.wrong}",
                       w // 2, rect.y + 92, 21, DIM, align="center")
            self._text(surf, f"max combo {game.max_combo}",
                       w // 2, rect.y + 128, 21, DIM, align="center")
            self._text(surf, "Enter/F2 restart · Esc back",
                       w // 2, rect.y + 178, 18, ACCENT, True,
                       align="center")


class BulletTimeKeys:
    """App mixin: entry from learning, keys while in the mode."""

    def start_bullettime_trim(self):
        """Bullet time over the learning trim segment only;
        Esc returns to the learning edit page."""
        game = self.game
        if game.chart is None or game.mode != "learning":
            return False
        game.stop_learn_preview()
        game._persist_trim()
        tt0, tt1 = game.learn_trim_tt()
        t0, t1 = game.learn_trim_times()
        start_bar, end_bar = game.learn_trim
        section = practice.Section(
            idx=-1, tt0=tt0, tt1=tt1, t0=t0, t1=t1,
            user_count=sum(1 for n in game.chart.notes
                           if n.is_user and not n.covered
                           and tt0 <= n.tt < tt1))
        section.label_override = (
            f"Trim bar {start_bar + 1}-{end_bar}  "
            f"{practice.fmt_time(t0)}-{practice.fmt_time(t1)}")
        if not any(n.is_user and not n.covered
                   and 0 <= n.lane <= 6 and t0 <= n.t < t1
                   for n in game.chart.user_notes):
            self.say("Bullet time: no playable notes in trim", 4)
            return False
        self.bullettime.start(game.chart, path=game.chart_path,
                              scroll=game.scroll, speed=game.speed,
                              section=section,
                              return_to="learning")
        self.screen = "game"
        return True

    def _key_bullettime(self, event):
        key, game, bt = event.key, self.game, self.bullettime
        if key in LANE_KEYS:
            lane = LANE_KEYS.index(key)
            game.held.add(lane)
            bt.press_lane(lane)
            return ("lane", lane)
        if key == pygame.K_ESCAPE or key == self.binding("end_song"):
            return_to = bt.return_to
            bt.exit()
            if return_to == "learning":
                # back to trim edit, playhead parked at trim start
                game.mode = "learning"
                game.learn_playhead_tt = game.learn_trim_tt()[0]
                game.learn_plays = practice.recorded_plays(
                    game.stats, game.chart.song_key)
                game.learn_buckets = practice.histogram(
                    game.chart, game.learn_plays)
                game._clamp_playhead()
            else:
                self._to_detail_guarded()
                self._refresh_detail_scroll()
        elif key == self.binding("restart") or \
                (key == pygame.K_RETURN and bt.finished):
            bt.restart()
        elif key == self.binding("scroll_up") or \
                key == pygame.K_RIGHTBRACKET:
            bt.scroll = library.step_scroll(
                bt.scroll, 1, step=self.scroll_step())
            game.set_scroll(bt.scroll)
        elif key == self.binding("scroll_down") or \
                key == pygame.K_LEFTBRACKET:
            bt.scroll = library.step_scroll(
                bt.scroll, -1, step=self.scroll_step())
            game.set_scroll(bt.scroll)
        elif key == self.binding("quit"):
            return False
        return True
