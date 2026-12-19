"""results page: draw + event handling mixins."""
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

class ResultsDraw:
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

