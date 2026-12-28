"""settings page: draw + event handling mixins."""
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
                page_jump, spring_step, SELECT_FOCUS_ORDER, FOCUS_FRAME,
                _open_folder_dialog)

class SettingsDraw:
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
                img = self.font(16, True).render(label, True, ACCENT)
                lw = img.get_width()
                if isinstance(surf, ScaledSurf):
                    # rule anchored in device px to the label's
                    # rendered width + gap, like _text alignment
                    k = surf.k
                    raw_w = img.surf.get_width() \
                        if isinstance(img, ScaledImg) else lw
                    ly = round((y + 5) * k) + round(10 * k)
                    pygame.draw.line(
                        surf.canvas, (150, 200, 228),
                        (round(60 * k) + raw_w + round(12 * k), ly),
                        (round(800 * k), ly), max(1, round(2 * k)))
                else:
                    pygame.draw.line(surf, (150, 200, 228),
                                     (72 + lw, y + 15),
                                     (800, y + 15), 2)
            else:
                sel = i == app.settings_cursor
                rect = pygame.Rect(52, y - 2, 760, row_h)
                if sel:
                    self._card(surf, rect, (226, 248, 238), CANDY_MINT,
                               radius=10)
                lx, ly = self._anchor_pos(surf, rect.x, rect.y,
                                          20, 4)
                self._text(surf, label, lx, ly, 19,
                           TEXT if sel else DIM, sel)
                if kind == "bind":
                    name = app.settings["keys"].get(target, "")
                    value = ("press a key..." if app.rebinding == target
                             else _key_label(name) if name else "-")
                elif kind == "folder":
                    value = (app.settings.get("library_root") or "(not set)").replace("\\", "/")
                elif target == "default_speed_pct":
                    value = f"{app.settings[target]}%"
                elif target == "sample_cache_mb":
                    _mb = library.normalize_sample_cache_mb(
                        app.settings.get(target))
                    value = (f"{_mb // 1024} GB" if _mb >= 1024
                             else f"{_mb} MB")
                elif target == "play_mode":
                    value = library.PLAY_MODE_LABELS[
                        library.normalize_play_mode(
                            app.settings.get(target))]
                elif target == "scroll_auto_mode":
                    value = library.SCROLL_AUTO_MODE_LABELS[
                        library.normalize_scroll_auto_mode(
                            app.settings.get(target))]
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
                vx, vy = self._anchor_pos(surf, rect.right, rect.y,
                                          -22, 4)
                self._text(surf, value, vx, vy, 19, (10, 112, 70),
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


class SettingsKeys:
    def _move_settings(self, steps):
        selectable = self._settings_selectable()
        if not selectable:
            return
        i = selectable.index(self.settings_cursor) \
            if self.settings_cursor in selectable else 0
        i = max(0, min(len(selectable) - 1, i + steps))
        self.settings_cursor = selectable[i]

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
                 ("value", "Scroll auto mode", "scroll_auto_mode"),
                 ("value", "Scroll preset BPM", "preset_bpm"),
                 ("value", "Scroll preset scroll", "preset_scroll"),
                 ("value", "Scroll step", "scroll_step"),
                 ("value", "Countdown (3s)", "countdown"),
                 ("value", "Sample cache", "sample_cache_mb"),
                 ("value", "Play mode", "play_mode"),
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
        elif target == "scroll_auto_mode":
            modes = library.SCROLL_AUTO_MODES
            cur = library.normalize_scroll_auto_mode(s.get(target))
            s[target] = modes[(modes.index(cur) + delta) % len(modes)]
        elif target == "play_mode":
            modes = library.PLAY_MODES
            cur = library.normalize_play_mode(s.get(target))
            s[target] = modes[(modes.index(cur) + delta) % len(modes)]
            self.game.play_mode = s[target]
        elif target == "sample_cache_mb":
            choices = library.SAMPLE_CACHE_MB_CHOICES
            cur = library.normalize_sample_cache_mb(s.get(target))
            s[target] = choices[(choices.index(cur) + delta)
                                % len(choices)]
            synth.set_sample_cache_mb(s[target])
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

