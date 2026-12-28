"""learning page: draw + event handling mixins."""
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

class LearningDraw:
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
        icon = "pause" if game.learn_previewing else "play"
        label = f"{practice.fmt_time(ph_t)} · bar {ph_bar}"
        lw = self._icon_text_width(icon, label, 18, True) + 36
        pill = pygame.Rect(x0 + 10, 112, lw, 36)
        # pill + label as one sprite: pads varied as the
        # label width changed (see _icon_pill_sprite)
        self._draw_icon_pill(surf, pill, (24, 18, 36, 205), 18,
                             icon, label, 18, (255, 255, 255),
                             True, 7)
        # right: learning panel instead of the normal side cards
        # (same rect the practice panel uses)
        self._draw_learning_panel(
            surf, game, app, self._learning_panel_rect(w, h))

    def _draw_learning_panel(self, surf, game, app, panel,
                             looping=False):
        """Histogram + dual-anchor trim slider + preview playhead
        + stats + practice button, inside `panel`. With
        looping=True it is display-only (playhead tracks the
        practice pass, no click regions) and replaces the
        gameplay side cards.

        The panel body (card, histogram, axis, slider track,
        anchors, stats, buttons) is static during practice, so
        it is rendered once into a cached surface and blitted;
        only the playhead line/handle and the preview button
        (position + time label follow the playhead) redraw per
        frame. Full redraw every frame cost ~half the practice
        frame on top of normal gameplay (user: practice ~90fps
        while play holds 120, 2026-12-19)."""
        chart = game.chart
        if chart is None:
            return
        self._ensure_learning_data(game)
        total_bars = game.learn_total_bars
        start_bar, end_bar = game.learn_trim
        cx0, cx1 = panel.x + 48, panel.right - 28
        cy0 = panel.y + 120
        cy1 = panel.y + panel.h - 272   # chart bottom
        sy = panel.bottom - 182

        def bar_x(bar):
            return cx0 + (cx1 - cx0) * bar / total_bars

        game.learn_geom = {"x0": cx0, "x1": cx1, "slider_y": sy,
                           "chart": (cx0, cy0 - 14, cx1, cy1 + 12),
                           "panel": tuple(panel)}
        ph_x = round(bar_x(game.learn_playhead_tt
                           / practice.BAR_TT))  # snap to px
        # click regions every frame (static cache holds pixels
        # only); anchor handles outrank the playhead handle
        regions = app.click_regions if (app is not None
                                        and not looping) else []
        regions.append((pygame.Rect(cx0, sy - 16, cx1 - cx0, 32),
                        "learn_drag", "playhead"))
        regions.append((pygame.Rect(cx0, cy0 - 14, cx1 - cx0,
                                    cy1 - cy0 + 26),
                        "learn_drag", "playhead"))
        anchor_regions = []
        for anchor, bar in ((0, start_bar), (1, end_bar)):
            x = round(bar_x(bar))
            handle = pygame.Rect(int(x) - 11, sy - 15, 22, 30)
            anchor_regions.append((handle.inflate(14, 14),
                                   "learn_drag",
                                   "start" if anchor == 0 else "end"))
        ph_handle = pygame.Rect(ph_x - 10, sy - 16, 20, 32)
        regions.append((ph_handle.inflate(12, 12), "learn_drag",
                        "playhead"))
        regions.extend(anchor_regions)
        btn_cx = max(panel.x + 70, min(panel.right - 70, int(ph_x)))
        btn = pygame.Rect(btn_cx - 62, sy + 44, 124, 24)
        if not looping:
            regions.append((btn, "learn_preview", None))
            loop_btn = pygame.Rect(panel.centerx - 170, sy + 104,
                                   166, 46)
            regions.append((loop_btn, "learn_loop", None))
            bullet_btn = pygame.Rect(panel.centerx + 4, sy + 104,
                                     166, 46)
            regions.append((bullet_btn, "learn_bullet", None))

        # static body, cached; key covers everything it draws
        k = surf.k if isinstance(surf, ScaledSurf) \
            else getattr(self, "ui_scale", 1.0)
        key = (tuple(panel), id(chart), game.learn_trim,
               None if looping else game.learn_anchor,
               looping, game.learn_previewing,
               id(game.learn_buckets), id(game.learn_plays),
               len(game.learn_plays), total_bars,
               round(game.speed, 3), game.scroll, round(k, 3))
        cache = getattr(self, "_learn_panel_cache", None)
        if cache is None or cache[0] != key:
            pad = 8   # card shadow spills past the panel rect
            cw = max(2, round((panel.right + pad) * k))
            ch = max(2, round((panel.bottom + pad) * k))
            canvas = pygame.Surface((cw, ch), pygame.SRCALPHA)
            saved_scale = getattr(self, "ui_scale", 1.0)
            self.ui_scale = k
            try:
                with _scaled_draw(k):
                    self._render_learning_panel_static(
                        ScaledSurf(canvas, k), game, panel, looping,
                        cx0, cx1, cy0, cy1, sy)
            finally:
                self.ui_scale = saved_scale
            # clamp to the canvas: separately-rounded origin +
            # size can overshoot the separately-rounded canvas
            # by a pixel at many scales (subsurface crash,
            # 2026-12-19); blit offset shifts by the clamped
            # amount so the panel stays pixel-aligned
            want = pygame.Rect(
                round((panel.x - pad) * k),
                round((panel.y - pad) * k),
                round((panel.w + pad * 2) * k),
                round((panel.h + pad * 2) * k))
            got = want.clip(canvas.get_rect())
            crop = canvas.subsurface(got).copy() \
                if got.w > 0 and got.h > 0 \
                else pygame.Surface((1, 1), pygame.SRCALPHA)
            origin = (panel.x - pad + (got.x - want.x) / k,
                      panel.y - pad + (got.y - want.y) / k)
            cache = self._learn_panel_cache = (key, crop, origin)
        _key, crop, origin = cache
        if isinstance(surf, ScaledSurf):
            surf.blit(ScaledImg(crop, k), origin)
        else:
            surf.blit(crop, origin)

        # dynamic: playhead line + knob through the chart
        pygame.draw.line(surf, (90, 100, 115), (ph_x, cy0 - 14),
                         (ph_x, cy1 + 12), 2)
        pygame.draw.circle(surf, (255, 255, 255), (ph_x,
                                                    cy0 - 14), 6)
        pygame.draw.circle(surf, (10, 150, 140), (ph_x,
                                                   cy0 - 14), 6, 2)
        # dynamic: preview playhead handle between the anchors
        self._draw_slider_handle(surf, "playhead", ph_x, sy)
        # dynamic: preview play/pause + position, under playhead
        tm = chart.tempo_map
        ph_t = tm.tt_to_sec(game.learn_playhead_tt)
        ph_bar = game.learn_playhead_tt // practice.BAR_TT + 1
        icon = "pause" if (game.learn_previewing or looping) \
            else "play"
        # pill + label as one sprite: pads varied by 1-2
        # device px as the button tracked the playhead
        self._draw_icon_pill(
            surf, btn, (10, 160, 150), 12, icon,
            f"{practice.fmt_time(ph_t)} · bar {ph_bar}",
            15, (255, 255, 255), True, 2)

    def _render_learning_panel_static(self, surf, game, panel,
                                      looping, cx0, cx1, cy0, cy1,
                                      sy):
        """Static panel body (no playhead / preview button);
        rendered into the cache surface by _draw_learning_panel."""
        chart = game.chart
        total_bars = game.learn_total_bars
        start_bar, end_bar = game.learn_trim
        plays_n = len(game.learn_plays)
        # opaque panel like the gameplay side cards (the glass
        # backdrop is the app sky, which no longer matches)
        _frosted, self.frosted = self.frosted, False
        self._card(surf, panel)
        self.frosted = _frosted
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
        # selected-range frame (playhead line is dynamic)
        sel_x0, sel_x1 = round(bar_x(start_bar)), round(bar_x(end_bar))
        sel = pygame.Rect(sel_x0, cy0 - 14,
                          max(4, sel_x1 - sel_x0),
                          cy1 - cy0 + 26)
        pygame.draw.rect(surf, (10, 150, 140), sel, 2,
                         border_radius=10)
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
        pygame.draw.line(surf, (196, 210, 220), (cx0, sy), (cx1, sy),
                         6)
        pygame.draw.line(surf, (10, 160, 150),
                         (round(bar_x(start_bar)), sy),
                         (round(bar_x(end_bar)), sy), 7)
        t0, t1 = game.learn_trim_times()
        for anchor, bar, t, align in (
                (0, start_bar, t0, "right"), (1, end_bar, t1, "left")):
            x = round(bar_x(bar))
            active = game.learn_anchor == anchor and not looping
            self._draw_slider_handle(surf, "anchor", x, sy, active)
            label = f"{practice.fmt_time(t)} · bar {bar + 1}" \
                if anchor == 0 else \
                f"{practice.fmt_time(t)} · bar {bar}"
            lx, ly = self._anchor_pos(
                surf, x, sy, -18 if align == "right" else 18, 20)
            self._text(surf, label, lx, ly, 15,
                       (10, 140, 130), True, align=align)
        # stats line
        st = game.learn_stats()
        acc = (f"{st['accuracy'] * 100:.1f}%"
               if st["accuracy"] is not None else "—")
        stats = (f"{st['bars']} bars  ·  {st['notes']} notes  ·  "
                 f"MISS {st['miss']}  ·  BAD {st['bad']}  ·  "
                 f"acc {acc}")
        self._text(surf, stats, panel.centerx, sy + 78, 17, TEXT,
                   align="center", max_w=panel.w - 32)
        # practice + bullet-time buttons (trim segment)
        if looping:
            loop_btn = pygame.Rect(panel.centerx - 170, sy + 104,
                                   340, 46)
            pygame.draw.rect(surf, (10, 160, 150), loop_btn,
                             border_radius=23)
            self._text(surf, "Practicing…  Esc to edit trim",
                       loop_btn.centerx, loop_btn.y + 9, 22,
                       (255, 255, 255), True, align="center")
        else:
            loop_btn = pygame.Rect(panel.centerx - 170, sy + 104,
                                   166, 46)
            pygame.draw.rect(surf, (10, 160, 150), loop_btn,
                             border_radius=23)
            self._icon_text(surf, "play", "Practice",
                            loop_btn.centerx, loop_btn.y + 9, 22,
                            (255, 255, 255), True)
            bullet_btn = pygame.Rect(panel.centerx + 4, sy + 104,
                                     166, 46)
            pygame.draw.rect(surf, (96, 84, 196), bullet_btn,
                             border_radius=23)
            self._text(surf, "Bullet time", bullet_btn.centerx,
                       bullet_btn.y + 9, 22, (255, 255, 255), True,
                       align="center")
        self._text(surf, "Esc back to learning · F3/F4 scroll" if looping
                   else "Space preview · Enter practice · "
                        "Shift+Enter bullet · Esc back",
                   panel.centerx, panel.bottom - 24, 14, DIM,
                   align="center", max_w=panel.w - 24)
