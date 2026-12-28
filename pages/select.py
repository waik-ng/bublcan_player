"""select page: draw + event handling mixins."""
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

class SelectDraw:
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
            lx, ly = self._anchor_pos(surf, rect.x, rect.y, 16, 5)
            self._text(surf, label, lx, ly, 18,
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
        # selection highlight + caret anchored in device px to
        # the rendered text width: as logical rect/line they
        # rounded separately from the text blit, so their
        # offset from the glyphs varied as the text changed
        def _raw_w(img):
            return img.surf.get_width() \
                if isinstance(img, ScaledImg) else img.get_width()
        if sel and app.search:
            if isinstance(surf, ScaledSurf):
                k = surf.k
                x1 = round(text_x * k) + (_raw_w(self.font(19).render(
                    app.search[:sel[0]], True, TEXT)) if sel[0] else 0)
                x2 = round(text_x * k) + _raw_w(self.font(19).render(
                    app.search[:sel[1]], True, TEXT))
                hl = pygame.Surface(
                    (max(2, x2 - x1), max(2, round(26 * k))),
                    pygame.SRCALPHA)
                hl.fill((40, 150, 255, 90))
                surf.blit(ScaledImg(hl, k),
                          (x1 / k, (round(24 * k) + round(7 * k)) / k))
            else:
                x1 = text_x + (self.font(19).render(app.search[:sel[0]], True, TEXT).get_width() if sel[0] else 0)
                x2 = text_x + self.font(19).render(app.search[:sel[1]], True, TEXT).get_width()
                hl = pygame.Surface((max(2, x2 - x1), 26),
                                    pygame.SRCALPHA)
                hl.fill((40, 150, 255, 90))
                surf.blit(hl, (x1, 31))
        self._text(surf, label, text_x, 34, 19,
                   TEXT if app.search else DIM, max_w=rect.width - 32)
        if app.focus == "search" and int(time.perf_counter() * 2) % 2 == 0:
            if isinstance(surf, ScaledSurf):
                k = surf.k
                prefix = app.search[:app.search_caret]
                dev_x = round(text_x * k) + (_raw_w(
                    self.font(19).render(prefix, True, TEXT))
                    if prefix else 0)
                pygame.draw.line(
                    surf.canvas, FOCUS_FRAME,
                    (dev_x, round(24 * k) + round(8 * k)),
                    (dev_x, round(24 * k) + round(34 * k)),
                    max(1, round(2 * k)))
            else:
                cx = self._search_caret_x(text_x, app)
                pygame.draw.line(surf, FOCUS_FRAME, (cx, 32),
                                 (cx, 58), 2)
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
            lx, ly = self._anchor_pos(surf, chip.x, chip.y, 10, 4)
            self._text(surf, label, lx, ly, 14,
                       TEXT if active else DIM, active)
            xx, xy = self._anchor_pos(surf, chip.right, chip.y,
                                      -10, 3)
            self._text(surf, "×", xx, xy, 15, DIM, align="right")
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
            tx, ty = self._anchor_pos(surf, x, y, 34, 8)
            self._text(surf, e["title"], tx, ty,
                       20 + round(5 * fq), TEXT, sel, max_w=rw - 150)
            dur = practice.fmt_time(e["duration"]) \
                if e.get("duration") is not None else "…"
            tx, ty = self._anchor_pos(surf, x, y, 34,
                                      int(40 + 2 * fq))
            self._text(surf, f"#{library.file_stem(e)} · "
                             f"{e['artist'] or '-'} · Lv{e['level']} · "
                             f"{dur}",
                       tx, ty, 16, DIM, max_w=rw - 150)
            best = library.best_overall(app.scores, app.song_key(e))
            if best:
                gcol = GRADE_COLORS.get(best["grade"], DIM)
                gsize = 48 + round(6 * fq)
                gx, gy = self._anchor_pos(surf, x + rw, y, -84, 8)
                self._text(surf, best["grade"], gx, gy,
                           gsize, gcol, True,
                           outline=(255, 255, 255))
                if library.is_all_combo(best):
                    self._ac_badge(surf, x + rw - 84 + gsize * 0.3,
                                   y + 8, gsize)
            if app.song_key(e) in app.scores.get("favorites", []):
                sx_, sy_ = self._anchor_pos(surf, x + rw, y,
                                            -122, 16)
                self._text(surf, "★", sx_, sy_, 22, CANDY_PINK)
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


class SelectKeys:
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
        self._remember_selection()

    def _remember_selection(self):
        """Persist cursor song (+ folder context) for next
        startup. Last SELECTED, not last played. Skipped while a
        startup restore is pending so the initial Recent list
        cannot overwrite the saved song before it is applied."""
        if getattr(self, "_restore_pending", None):
            return
        if self.demo_sandbox or not self.selected:
            return
        path = self.selected["path"]
        changed = library.set_folder_cursor(
            self.settings, self.folder, path)
        if self.settings.get("last_selected_path") != path or \
                self.settings.get("last_selected_folder") != self.folder:
            self.settings["last_selected_path"] = path
            self.settings["last_selected_folder"] = self.folder
            changed = True
        if changed:
            self.dirty_stores.add("settings")

    def _try_restore_selection(self, final=False):
        """Startup: land on previous session's cursor song.
        Called after scan refreshes; final=True once scan done
        (missing song then falls back to Recent)."""
        pending = getattr(self, "_restore_pending", None)
        if not pending or self.demo_sandbox:
            self._restore_pending = None
            return
        entry = self.index.by_path(pending)
        if entry is None:
            if final:
                self._restore_pending = None
                # fall back to current behavior: Recent, top
                if self.folder != "@recent":
                    self.folder = "@recent"
                    self.folder_cursor = 1
                    self.search = library.get_folder_filter(
                        self.settings, self.folder)
                    self.search_caret = len(self.search)
                    self.refresh_entries()
                self.focus = "list"
            return
        saved = self.settings.get("last_selected_folder") or ""
        real = library._effective_folder(entry.get("rel", ""))
        items = [f for f, _ in self.folder_items()]
        for folder in dict.fromkeys((saved, real)):
            if folder not in items:
                continue
            self.folder = folder
            self.folder_cursor = items.index(folder)
            self.search = library.get_folder_filter(
                self.settings, folder)
            self.search_caret = len(self.search)
            self.search_anchor = None
            self.refresh_entries(keep_cursor=True, keep_path=pending)
            if self.selected and self.selected["path"] == pending:
                break
            # filtered out / not in this virtual folder: retry
            # unfiltered before giving up on this folder
            if self.search:
                self.search = ""
                self.search_caret = 0
                library.set_folder_filter(self.settings, folder, "")
                self.refresh_entries(keep_cursor=True,
                                     keep_path=pending)
                if self.selected and \
                        self.selected["path"] == pending:
                    break
        self._restore_pending = None
        self.focus = "list"
        self._settle_select_visual()
        self._remember_selection()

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
        """Switch folder, restoring its own remembered filter
        and cursor song (scroll position). Remembered song
        filtered out -> nearest index (clamped old cursor)."""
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
        keep = library.get_folder_cursor(self.settings, folder)
        if keep:
            self.refresh_entries(keep_cursor=True, keep_path=keep)
        else:
            self.refresh_entries()
        # snap: don't slide across unrelated songs
        self.list_visual = float(self.cursor)
        self.list_visual_vel = 0.0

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
        if event.key == pygame.K_SPACE:
            self._space_latched = False
        if self._nav_hold and event.key == self._nav_hold["key"]:
            self._nav_hold = None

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
        self._restore_pending = None
        # land back on the list with song focus (Esc from the
        # detail it opens, or Esc cancelling the spin)
        self.set_focus("list")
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
        self.set_focus("list")
        self._settle_select_visual()
        self._sel_changed_at = time.perf_counter()
        self._remember_selection()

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
        self._restore_pending = None
        if self.entries:
            new = max(0, min(len(self.entries) - 1,
                             self.cursor + delta))
            if new != self.cursor:
                self.cursor = new
                self.play_ui_tick()
                self._sel_changed_at = time.perf_counter()
                self._stop_preview()
                self._remember_selection()

    def _move_folder(self, delta):
        self._restore_pending = None
        items = self.folder_items()
        old = self.folder_cursor
        self.folder_cursor = max(0, min(len(items) - 1,
                                        self.folder_cursor + delta))
        if self.folder_cursor != old:
            self.play_ui_tick()
        self.switch_folder(items[self.folder_cursor][0])

