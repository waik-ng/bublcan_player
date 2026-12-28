"""gameplay page: draw + event handling mixins."""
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

class GameplayDraw:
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
        # label in key: rebinding in Settings must not serve the
        # cached cap with the old key name
        key = (lane, held, lane_w, cap_h, k, LANE_LABELS[lane])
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
            for _ in range(4):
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
            alpha = int(215 * (1 - age / 0.95)) // 16 * 16
            # dense sections keep ~100+ bubbles alive; allocating
            # + drawing a surface per bubble per frame was the
            # top frame cost. Quantized (r, alpha) sprite cache.
            cache = getattr(self, "_bubble_cache", None)
            if cache is None:
                cache = self._bubble_cache = {}
            layer = cache.get((rr, alpha))
            if layer is None:
                layer = pygame.Surface((rr * 2 + 6, rr * 2 + 6),
                                       pygame.SRCALPHA)
                c0 = rr + 3
                pygame.draw.circle(layer, (170, 235, 255, alpha // 3),
                                   (c0, c0), rr)
                pygame.draw.circle(layer, (200, 245, 255, alpha),
                                   (c0, c0), rr, 2)
                pygame.draw.circle(layer, (255, 255, 255, alpha),
                                   (c0 - rr // 3, c0 - rr // 3),
                                   max(1, rr // 4))
                if len(cache) > 256:
                    cache.clear()
                cache[(rr, alpha)] = layer
            c = rr + 3
            surf.blit(layer, (cx - c, cy - c))
        self._hold_bubbles = alive[-80:]

    def _hit_bubble_img(self, rim, r, alpha, fill_a, hi_a, width):
        """Cached hit bubble sprite (quantized r/alpha): dense
        sections spawn several per frame, each used to allocate
        and draw a fresh surface."""
        cache = getattr(self, "_hitbubble_cache", None)
        if cache is None:
            cache = self._hitbubble_cache = {}
        key = (rim, r, alpha, fill_a, hi_a, width)
        layer = cache.get(key)
        if layer is None:
            pad = 28
            layer = pygame.Surface((r * 2 + pad * 2, r * 2 + pad * 2),
                                   pygame.SRCALPHA)
            c = layer.get_width() // 2
            pygame.draw.circle(layer, (*rim, fill_a), (c, c), r)
            pygame.draw.circle(layer, (*rim, alpha), (c, c), r, width)
            hr = max(2, int(r * 0.22))
            pygame.draw.circle(layer, (255, 255, 255, hi_a),
                               (c - int(r * 0.38), c - int(r * 0.42)), hr)
            pygame.draw.circle(layer, (255, 255, 255, hi_a * 3 // 5),
                               (c + int(r * 0.30), c + int(r * 0.45)),
                               max(1, int(r * 0.10)))
            if len(cache) > 256:
                cache.clear()
            cache[key] = layer
        return layer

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
                fa = int(105 * (1 - age / 0.14)) // 15 * 15
                cache = getattr(self, "_hitflash_cache", None)
                if cache is None:
                    cache = self._hitflash_cache = {}
                flash = cache.get((lane_w, fa))
                if flash is None:
                    flash = pygame.Surface((lane_w + 44, 92),
                                           pygame.SRCALPHA)
                    pygame.draw.ellipse(flash, (255, 255, 255, fa),
                                        (0, 0, lane_w + 44, 92))
                    if len(cache) > 64:
                        cache.clear()
                    cache[(lane_w, fa)] = flash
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
                    f = age / burst_at
                    ease = 1.0 - (1.0 - f) ** 2
                    r = lane_w * scale * (0.10 + 0.60 * ease) \
                        * self._bubble_scale()
                    layer = self._hit_bubble_img(
                        rim, int(r) // 2 * 2, 235, 70, 200,
                        max(2, int(3 + 3 * f)))
                else:
                    bf = (age - burst_at) / (life - burst_at)
                    r = lane_w * scale * 0.70 * (1.0 + 0.12 * bf) \
                        * self._bubble_scale()
                    layer = self._hit_bubble_img(
                        rim, int(r) // 2 * 2,
                        int(235 * (1.0 - bf)) // 20 * 20,
                        int(70 * (1 - bf)) // 10 * 10,
                        int(200 * (1 - bf)) // 20 * 20,
                        max(1, int(6 * (1.0 - bf))))
                c = layer.get_width() // 2
                surf.blit(layer, (cx - c, cy - c))
            # particles with slight gravity
            for vx, vy, size in eff["particles"]:
                px = cx + vx * age
                py = cy + vy * age + 520 * age * age
                pygame.draw.circle(surf, color, (int(px), int(py)),
                                   max(1, int(size * fade)))
        self._effects = alive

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
                a = int(90 * f) // 10 * 10
                cache = getattr(self, "_flash_cache", None)
                if cache is None:
                    cache = self._flash_cache = {}
                overlay = cache.get((lane_w, h, tint, a))
                if overlay is None:
                    overlay = pygame.Surface((lane_w, h),
                                             pygame.SRCALPHA)
                    overlay.fill((*tint, a))
                    if len(cache) > 128:
                        cache.clear()
                    cache[(lane_w, h, tint, a)] = overlay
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

    def _outlined_combo(self, text, size):
        cache = getattr(self, "_outlined_cache", None)
        if cache is None:
            cache = self._outlined_cache = {}
        key = ("combo", text, size, getattr(self, "ui_scale", 1.0))
        img = cache.get(key)
        if img is None:
            base = self._combo_img(text, size)
            raw = base.surf if isinstance(base, ScaledImg) else base
            outline = self.font(size, True).render(
                text, True, (18, 22, 34))
            oraw = outline.surf if isinstance(
                outline, ScaledImg) else outline
            pad = round(4 * getattr(self, "ui_scale", 1.0)) + 1
            comp = pygame.Surface(
                (raw.get_width() + pad * 2,
                 raw.get_height() + pad * 2), pygame.SRCALPHA)
            for dx, dy in ((-pad, 0), (pad, 0), (0, -pad), (0, pad)):
                comp.blit(oraw, (pad + dx, pad + dy))
            comp.blit(raw, (pad, pad))
            img = ScaledImg(comp, base.scale) if isinstance(
                base, ScaledImg) else comp
            if len(cache) > 128:
                cache.clear()
            cache[key] = img
        return img

    def _outlined_text(self, text, size, color, outline_color, off):
        cache = getattr(self, "_outlined_cache", None)
        if cache is None:
            cache = self._outlined_cache = {}
        key = ("text", text, size, color,
               getattr(self, "ui_scale", 1.0))
        img = cache.get(key)
        if img is None:
            base = self.font(size, True).render(text, True, color)
            raw = base.surf if isinstance(base, ScaledImg) else base
            outline = self.font(size, True).render(
                text, True, outline_color)
            oraw = outline.surf if isinstance(
                outline, ScaledImg) else outline
            pad = round(off * getattr(self, "ui_scale", 1.0)) + 1
            comp = pygame.Surface(
                (raw.get_width() + pad * 2,
                 raw.get_height() + pad * 2), pygame.SRCALPHA)
            for dx, dy in ((-pad, 0), (pad, 0), (0, -pad), (0, pad)):
                comp.blit(oraw, (pad + dx, pad + dy))
            comp.blit(raw, (pad, pad))
            img = ScaledImg(comp, base.scale) if isinstance(
                base, ScaledImg) else comp
            if len(cache) > 128:
                cache.clear()
            cache[key] = img
        return img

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
            img = self._outlined_combo(text, size)
            tx = self._field_center(w, h) - img.get_width() // 2
            ty = int(h * 0.09)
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
                img = self._outlined_text(text, pop, color,
                                          (10, 10, 16), 2)
                tx = self._field_center(w, h) - img.get_width() // 2
                ty = int(h * 0.09) + 128   # just under the combo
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
            self._draw_text_pill(surf, pill, (255, 255, 255, 190),
                                 17, msg, 17, ACCENT, True, 12, 6)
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
        _pm = getattr(game, "session_play_mode", "normal")
        line1 = self._fit(f"BPM {int(round(game.speed * 100))}%   "
                          f"scroll x{fmt_scroll(game.scroll)}"
                          + ("" if _pm == "normal" else
                             f"   {_pm.capitalize()}"),
                          F(20), False, pw - 40)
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
        _pm = getattr(game, "session_play_mode", "normal")
        line1 = self._fit(f"BPM {int(round(game.speed * 100))}%   "
                          f"scroll x{fmt_scroll(game.scroll)}"
                          + ("" if _pm == "normal" else
                             f"   {_pm.capitalize()}"),
                          F(20), False, pw - 40)
        surf.blit(self.font(F(20)).render(line1, True, TEXT),
                  (px + 20, Y(614)))
        line2 = self._fit(f"keysound {'ON' if game.keysound else 'OFF'} (F8) · "
                          f"offset {game.offset_ms:+.0f}ms",
                          F(18), False, pw - 40)
        surf.blit(self.font(F(18)).render(line2, True, DIM),
                  (px + 20, Y(648)))


class GameplayKeys:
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
            elif key == pygame.K_RETURN and \
                    mod & pygame.KMOD_SHIFT:
                # bullet time over the trim segment (silent)
                self.start_bullettime_trim()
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

