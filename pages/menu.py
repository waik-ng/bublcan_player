"""menu page: draw + event handling mixins."""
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

class MenuDraw:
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
        # version label is a link to the GitHub repo: hover
        # recolors + underlines it and shows a hand cursor;
        # click region is in logical coords like every other
        # region, so content scaling/mouse mapping just works
        _vw = self.font(20, True).render("v1.1.0", True, DIM).get_width()
        _vrect = pygame.Rect(_x + 10, 148, _vw + 8, 30)
        try:
            _mpos = _mouse_content_pos(
                pygame.mouse.get_pos(),
                app.settings.get("content_scale", 1.0))
        except Exception:
            _mpos = (-1, -1)
        _hover = _vrect.collidepoint(_mpos)
        try:
            pygame.mouse.set_cursor(
                pygame.SYSTEM_CURSOR_HAND if _hover
                else pygame.SYSTEM_CURSOR_ARROW)
        except Exception:
            pass
        _vcolor = (0, 140, 255) if _hover else DIM
        self._text(surf, "v1.1.0", _x + 14, 152, 20, _vcolor, True)
        if _hover:
            pygame.draw.line(surf, _vcolor, (_x + 14, 176),
                             (_x + 14 + _vw, 176), 2)
            # tooltip pill under the label (logical coords, so
            # it scales with the rest of the content)
            _tip = "Check for Updates"
            _tw = self.font(15, True).render(
                _tip, True, LIGHT_TEXT).get_width()
            _pill = pygame.Rect(_x + 10, 184, _tw + 24, 30)
            pygame.draw.rect(surf, (28, 52, 86), _pill,
                             border_radius=15)
            self._text(surf, _tip, _pill.x + 12, _pill.y + 6,
                       15, LIGHT_TEXT, True)
        app.click_regions.append((_vrect, "version_link", None))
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


class MenuKeys:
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

