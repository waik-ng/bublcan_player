"""Fonts, scaled-surface plumbing, theme/background, shared draw helpers."""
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

_FONT_PATHS = {}
_FONT_STACKS = {}

_FONT_CANDIDATES = ["malgungothic", "malgun gothic", "notosanscjkkr",
                    "notosanscjk", "noto sans cjk", "notoserifcjk",
                    "microsoftyahei", "microsoft yahei",
                    "microsoftjhenghei", "yugothic", "meiryo",
                    "nanumgothic", "gulim", "pingfangsc",
                    "arialunicode", "arial unicode ms", "dejavusans"]


def _font_stack_paths(bold=False):
    """All installed candidate fonts, Hangul-capable first.

    No single stock Windows font covers both Hangul and simplified
    Chinese (Malgun Gothic lacks 进/选/载..., YaHei lacks Hangul),
    so text rendering falls back per character through this stack.
    """
    if bold not in _FONT_STACKS:
        paths, seen = [], set()
        for name in _FONT_CANDIDATES:
            path = pygame.font.match_font(name, bold=bold)
            if path and path not in seen:
                seen.add(path)
                paths.append(path)
        _FONT_STACKS[bold] = paths
    return _FONT_STACKS[bold]


class _FallbackFont:
    """pygame Font lookalike: render() with per-character fallback."""

    def __init__(self, size, bold=False):
        self._fonts = []
        self._paths = []
        for path in _font_stack_paths(bold):
            try:
                self._fonts.append(pygame.font.Font(path, size))
                self._paths.append(path.lower())
            except Exception:
                continue
        if not self._fonts:
            self._fonts = [pygame.font.Font(None, size)]
            self._paths = [""]
        self._choice = {}
        self._render_cache = {}
        # SDL_ttf reports .notdef metrics for missing glyphs, so
        # coverage is tested by comparing the rendered pixels with
        # the font's .notdef (U+FFFE) rendering.
        self._notdef = [self._signature(f, "\ufffe") for f in self._fonts]

    @staticmethod
    def _signature(font, ch):
        try:
            img = font.render(ch, True, (255, 255, 255))
            return (img.get_size(),
                    pygame.image.tostring(img, "RGBA"))
        except Exception:
            return None

    _KOREAN_FONT_HINTS = ("malgun", "gulim", "batang", "dotum",
                          "nanum", "notosanscjkkr")

    def _font_for(self, ch):
        idx = self._choice.get(ch)
        if idx is None:
            idx = len(self._fonts) - 1
            # Korean fonts render ASCII backslash as the won sign
            # (paths looked garbled), so ASCII prefers other fonts
            order = range(len(self._fonts))
            if ord(ch) < 128:
                order = sorted(order, key=lambda i: any(
                    h in self._paths[i]
                    for h in self._KOREAN_FONT_HINTS))
            for i in order:
                if self._signature(self._fonts[i], ch) != \
                        self._notdef[i]:
                    idx = i
                    break
            self._choice[ch] = idx
        return self._fonts[idx]

    def render(self, text, antialias, color, background=None):
        # HUD/panel text is re-rendered every frame; at 240 Hz that
        # alone can eat the frame budget. Surfaces are only blitted,
        # never mutated, so caching them is safe.
        key = (text, color, background)
        img = self._render_cache.get(key)
        if img is not None:
            return img
        img = self._render_uncached(text, antialias, color, background)
        if len(self._render_cache) > 384:
            self._render_cache.clear()
        self._render_cache[key] = img
        return img

    def _render_uncached(self, text, antialias, color, background=None):
        if not text:
            return self._fonts[0].render(" ", antialias, color)
        runs = []          # (font, substring)
        for ch in text:
            f = self._font_for(ch)
            if runs and runs[-1][0] is f:
                runs[-1][1] += ch
            else:
                runs.append([f, ch])
        if len(runs) == 1:
            return runs[0][0].render(text, antialias, color)
        parts = [f.render(part, antialias, color) for f, part in runs]
        width = sum(p.get_width() for p in parts)
        height = max(p.get_height() for p in parts)
        surf = pygame.Surface((width, height), pygame.SRCALPHA)
        x = 0
        for p in parts:
            surf.blit(p, (x, height - p.get_height()))
            x += p.get_width()
        return surf


def _font_path(bold=False):
    """Pick a system font that actually covers Hangul + Han + kana.

    Chart titles/artists are Korean/Chinese/Japanese Unicode; a font
    without Hangul (e.g. Microsoft YaHei) renders tofu boxes, so probe
    glyph coverage instead of trusting the first installed name.
    Windows ships Malgun Gothic (Hangul) -- it wins there; Noto CJK
    wins on Linux/macOS.
    """
    if bold in _FONT_PATHS:
        return _FONT_PATHS[bold]
    names = ["malgungothic", "malgun gothic", "notosanscjkkr",
             "notosanscjk", "noto sans cjk", "notoserifcjk",
             "microsoftyahei", "microsoftjhenghei", "yugothic",
             "meiryo", "nanumgothic", "gulim", "pingfangsc",
             "arialunicode", "arial unicode ms", "dejavusans"]
    probe = "한中あ"
    best, best_score = None, -1
    for name in names:
        path = pygame.font.match_font(name, bold=bold)
        if not path:
            continue
        try:
            test = pygame.font.Font(path, 16)
            score = sum(1 for ch in probe
                        if test.metrics(ch)[0] is not None)
        except Exception:
            continue
        if score > best_score:
            best, best_score = path, score
            if score == len(probe):
                break
    _FONT_PATHS[bold] = best
    return best


def _font(size, bold=False):
    path = _font_path(bold)
    if path:
        try:
            return pygame.font.Font(path, size)
        except Exception:
            pass
    return pygame.font.Font(None, size)


_scaled_blit_cache = {}


class ScaledImg:
    """Image rendered at ui_scale; reports logical size."""
    def __init__(self, surf, scale):
        self.surf, self.scale = surf, scale
    def get_width(self):
        return round(self.surf.get_width() / self.scale)
    def get_height(self):
        return round(self.surf.get_height() / self.scale)
    def get_size(self):
        return (self.get_width(), self.get_height())


class ScaledSurf:
    """1080x720 logical drawing surface backed by a native-size
    canvas: coordinates, clips and blits scale by k, text images
    (ScaledImg) blit 1:1, other sprites smoothscale. Background
    is drawn separately filling the whole window."""
    def __init__(self, canvas, k):
        self.canvas, self.k = canvas, k
        self._clip = None
    def get_size(self):
        return (1080, 720)
    def get_width(self):
        return 1080
    def get_height(self):
        return 720
    def fill(self, color):
        self.canvas.fill(color)
    def set_clip(self, rect):
        self._clip = rect
        if rect is None:
            self.canvas.set_clip(None)
        else:
            r = pygame.Rect(rect)
            self.canvas.set_clip(pygame.Rect(
                round(r.x * self.k), round(r.y * self.k),
                round(r.w * self.k), round(r.h * self.k)))
    def get_clip(self):
        return self._clip or pygame.Rect(0, 0, 1080, 720)
    def blit(self, img, pos, area=None, special_flags=0):
        x, y = round(pos[0] * self.k), round(pos[1] * self.k)
        if isinstance(img, ScaledImg):
            self.canvas.blit(img.surf, (x, y), area, special_flags)
            return
        if area is not None:
            a = pygame.Rect(area)
            img = img.subsurface(a)
        if self.k != 1.0:
            key = (id(img), round(self.k, 3))
            hit = _scaled_blit_cache.get(key)
            if hit is not None and hit[0] is img:
                img = hit[1]
            else:
                scaled = pygame.transform.smoothscale(
                    img, (max(1, round(img.get_width() * self.k)),
                          max(1, round(img.get_height() * self.k))))
                if img.get_flags() & pygame.SRCALPHA:
                    # macOS display format has alpha; smoothscale
                    # output can lose per-pixel alpha and blit as
                    # black squares (bubble effects, 2026-12-17)
                    scaled = scaled.convert_alpha()
                if len(_scaled_blit_cache) > 512:
                    _scaled_blit_cache.clear()
                _scaled_blit_cache[key] = (img, scaled)
                img = scaled
        self.canvas.blit(img, (x, y), None, special_flags)


def _scaled_draw(k):
    """Context: pygame.draw.* on ScaledSurf scales coords."""
    import contextlib
    orig = {n: getattr(pygame.draw, n) for n in
            ("rect", "circle", "ellipse", "line", "polygon", "arc",
             "lines", "aaline", "aalines")}
    def pt(p):
        return (p[0] * k, p[1] * k)
    def rc(r):
        r = pygame.Rect(r)
        return pygame.Rect(round(r.x * k), round(r.y * k),
                           max(1, round(r.w * k)),
                           max(1, round(r.h * k)))
    def wrap(name):
        fn = orig[name]
        def f(surf, color, *a, **kw):
            if not isinstance(surf, ScaledSurf):
                return fn(surf, color, *a, **kw)
            a = list(a)
            if name in ("rect", "ellipse", "arc"):
                a[0] = rc(a[0])
                if name == "rect" and "border_radius" in kw:
                    kw["border_radius"] = round(
                        kw["border_radius"] * k)
            elif name == "circle":
                a[0] = pt(a[0]); a[1] = max(1, round(a[1] * k))
            elif name in ("line", "aaline"):
                a[0] = pt(a[0]); a[1] = pt(a[1])
            elif name in ("polygon", "lines", "aalines"):
                idx = 0 if name == "polygon" else 1
                a[idx] = [pt(p) for p in a[idx]]
            # scale the width argument only, by position: the
            # old "scale the last numeric arg" rule double-scaled
            # a filled circle's radius (its last arg when no
            # width is given), so AC-badge / playhead-marker /
            # ghost / particle circles grew by k**2 instead of
            # k, and never scaled an arc's width at all.
            # aaline(s) last arg is a blend flag, not a width.
            width_idx = {"rect": 1, "ellipse": 1, "polygon": 1,
                         "circle": 2, "line": 2, "lines": 2,
                         "arc": 3}.get(name)
            if width_idx is not None and len(a) > width_idx and \
                    isinstance(a[width_idx], (int, float)):
                a[width_idx] = max(1, round(a[width_idx] * k)) \
                    if a[width_idx] else 0
            return fn(surf.canvas, color, *a, **kw)
        return f
    @contextlib.contextmanager
    def ctx():
        for n in orig:
            setattr(pygame.draw, n, wrap(n))
        try:
            yield
        finally:
            for n, fn in orig.items():
                setattr(pygame.draw, n, fn)
    return ctx()


class RendererBase:
    """Shared rendering: background, glass, lanes, effects, frame."""

    def __init__(self):
        self.fonts = {}
        self._pressed_until = [0.0] * 7
        self._effects = []          # dicts: lane, grade, t0, particles
        self._lane_flash = {}       # lane -> (wall_time, grade)
        self._last_combo = 0
        self._combo_pop_t = 0.0
        self._ghosts = []           # (lane, grade, wall_time)
        self._frame = 0
        # Static-layer caches: these surfaces used to be rebuilt from
        # scratch every frame (background gradient, beat halo, key
        # beams/caps, judgment glow). At 240 Hz the frame budget is
        # ~4.2 ms, so anything that only depends on window size /
        # lane / held state is rendered once and blitted.
        self._bg_cache = {}
        self._app_bg_cache = {}
        # frosted glass: blurred copy of the static app background
        # (built once per bg), tinted variants, rounded masks and
        # one reused scratch surface; panels only crop+mask per
        # frame, never blur per frame
        self.frosted = True
        self.frosted_scale = 1.0
        self.bubble_size_pct = 100  # settings, live-synced
        self.bg_style = BG_STYLE
        self._glass_blur = None     # (bg_key, blurred surface)
        # per-accent blur cache: results (default accent) ->
        # detail (cyan) used to rebuild the 1080x720 blur and
        # drop every tinted variant on each switch, which was
        # most of the first detail frame's extra cost
        self._glass_blurs = {}      # bg_key -> blurred surface
        self._glass_variants = {}   # (bg_key, fill, alpha) -> surf
        self._glass_mask_cache = {}
        self._glass_shadow_cache = {}
        self._glass_scratch = None
        # native-window glass: blurred window background per
        # (w, h, accent, style), so panels crop what is actually
        # behind them at any window size/ratio (the logical
        # 1080x720 blur put a blurred can inside portrait tiles
        # where the window background has none)
        self._native_glass = {}
        self._native_mask_cache = {}
        self._glass_scratch_native = None
        self._frame_transform = None  # (k, x, y, win_size)
        self._glass_accent = (96, 176, 224)
        self._skew_panel_cache = {}
        self._skew_frame_cache = {}
        self._beam_cache = {}
        self._cap_cache = {}
        self._cap_glow_cache = {}
        self._halo_cache = {}
        self._judge_glow_cache = {}
        self._note_img_cache = {}
        self._hold_img_cache = {}
        self._hold_colors = [
            [tuple(int(c * 0.96) for c in LANE_COLORS[lane])]
            * 40 for lane in range(7)]   # flat fill, no gradient

    @staticmethod
    def _pastel_gradient(w, h, top=(252, 250, 244),
                         bottom=(230, 240, 249)):
        ys = np.arange(h, dtype=np.float32)
        f = (ys / max(1, h - 1))[:, None]
        arr = np.empty((h, w, 3), dtype=np.float32)
        for i in range(3):
            arr[:, :, i] = top[i] + (bottom[i] - top[i]) * f
        return arr

    @staticmethod
    def _convert(img, alpha=False):
        """Convert a frombuffer surface to display format:
        blitting raw RGB/RGBA byte-order surfaces takes SDL's
        slow per-pixel path (~40x slower measured).

        Opaque images must end up alpha=255 everywhere: on macOS
        the display format has an alpha channel and convert()
        of an RGB surface leaves alpha=0, so the (procedural)
        background blitted as fully transparent and the window
        showed black (CI mac build, 2026-12-17)."""
        try:
            out = img.convert_alpha()
            if not alpha:
                out.fill((0, 0, 0, 255),
                         special_flags=pygame.BLEND_RGBA_MAX)
            return out
        except Exception:
            return img

    @staticmethod
    def _cute_decor(surf, seed=7, count=26, alpha_mul=1.0,
                    r_max=15, glow=False, cols=None):
        """Soft bubbles/stars sprinkled on a cached static layer."""
        rng = random.Random(seed)
        w, h = surf.get_size()
        overlay = pygame.Surface((w, h), pygame.SRCALPHA)
        cols = cols or [(130, 205, 240), (150, 225, 195),
                        (255, 214, 130), (190, 185, 245),
                        (248, 190, 214)]
        for _ in range(count):
            x, y = rng.uniform(0, w), rng.uniform(0, h)
            r = rng.uniform(4, r_max)
            col = cols[rng.randrange(len(cols))]
            if rng.random() < 0.65:
                if glow:    # soft halo behind the bubble ring
                    pygame.draw.circle(
                        overlay,
                        (*col, int(36 * alpha_mul)),
                        (int(x), int(y)), int(r * 1.9))
                pygame.draw.circle(
                    overlay,
                    (*col, min(255, int(52 * alpha_mul))),
                    (int(x), int(y)), int(r), 2)
                pygame.draw.circle(
                    overlay,
                    (255, 255, 255, min(255, int(70 * alpha_mul))),
                    (int(x - r * 0.35), int(y - r * 0.35)),
                    max(1, int(r * 0.22)))
            else:
                pts = []
                for k in range(10):
                    ang = -math.pi / 2 + k * math.pi / 5
                    rr = r if k % 2 == 0 else r * 0.45
                    pts.append((x + rr * math.cos(ang),
                                y + rr * math.sin(ang)))
                pygame.draw.polygon(
                    overlay,
                    (*col, min(255, int(72 * alpha_mul))), pts)
        surf.blit(overlay, (0, 0))

    @staticmethod
    def _note_decor(surf, seed=23, count=14, cols=None,
                    outline=False):
        """Floating eighth notes on a cached static layer."""
        rng = random.Random(seed)
        w, h = surf.get_size()
        overlay = pygame.Surface((w, h), pygame.SRCALPHA)
        cols = cols or [(64, 150, 215), (90, 190, 155),
                        (150, 125, 230), (235, 170, 60),
                        (240, 130, 175)]
        for _ in range(count):
            x, y = rng.uniform(0.03, 0.97) * w, \
                rng.uniform(0.05, 0.95) * h
            s = rng.uniform(13, 30)          # note-head width
            col = cols[rng.randrange(len(cols))]
            a = rng.randint(70, 130)
            # head + stem + flag (simple eighth-note glyph)
            sx = x + s - 3
            if outline:
                pygame.draw.ellipse(overlay, (*col, a),
                                    (x, y, s, s * 0.72), 2)
                pygame.draw.line(overlay, (*col, a),
                                 (sx, y - s * 1.7), (sx, y + s * 0.15), 2)
                pygame.draw.polygon(overlay, (*col, a), [
                    (sx + 2, y - s * 1.7), (sx + s * 0.62, y - s * 1.32),
                    (sx + 2, y - s * 0.95)], 2)
            else:
                pygame.draw.ellipse(overlay, (*col, a),
                                    (x, y, s, s * 0.72))
                pygame.draw.rect(overlay, (*col, a),
                                 (sx, y - s * 1.7, 3, s * 1.85))
                pygame.draw.polygon(overlay, (*col, a), [
                    (sx + 3, y - s * 1.7), (sx + s * 0.62, y - s * 1.32),
                    (sx + 3, y - s * 0.95)])
        surf.blit(overlay, (0, 0))

    def _background(self, w, h):
        surf = self._bg_cache.get((w, h))
        if surf is None:
            arr = self._pastel_gradient(w, h)
            surf = self._convert(pygame.image.frombuffer(
                np.clip(arr, 0, 255).astype(np.uint8).tobytes(),
                (w, h), "RGB"))
            self._cute_decor(surf, seed=11)
            self._bg_cache = {(w, h): surf}
        return surf

    def font(self, size, bold=False):
        k = getattr(self, "ui_scale", 1.0)
        scaled = max(6, round(size * k))
        key = (scaled, bold)
        if key not in self.fonts:
            dlog(f"font cache miss size={scaled} bold={bold}")
            if len(self.fonts) > 64:
                self.fonts.clear()
            self.fonts[key] = _FallbackFont(scaled, bold)
        base = self.fonts[key]
        if k == 1.0:
            return base
        class _F:
            def render(self, *a, **kw):
                return ScaledImg(base.render(*a, **kw), k)
        return _F()

    def _fit(self, text, size, bold, max_w):
        """Truncate text with an ellipsis so it fits max_w pixels."""
        font = self.font(size, bold)
        if font.render(text, True, TEXT).get_width() <= max_w:
            return text
        while text and font.render(text + "…", True, TEXT).get_width() > max_w:
            text = text[:-1]
        return text + "…" if text else "…"

    def _outlined_sprite(self, text, size, bold, color, outline):
        """Text + outline as one cached sprite at device scale.
        Blitting the outline copies at logical (x+dx, y+dy) let
        ScaledSurf round each copy separately, so outline
        thickness varied by a device pixel (and could vanish on
        one side at k<1) as the grade tile slid; as a single
        image the outline geometry is fixed. Returns
        (sprite, logical_width, pad_device_px)."""
        k = getattr(self, "ui_scale", 1.0)
        cache = getattr(self, "_outlined_sprite_cache", None)
        if cache is None:
            cache = self._outlined_sprite_cache = {}
        key = (text, size, bold, color, outline, round(k, 3))
        hit = cache.get(key)
        if hit is not None:
            return hit
        img = self.font(size, bold).render(text, True, color)
        oimg = self.font(size, bold).render(text, True, outline)
        raw = img.surf if isinstance(img, ScaledImg) else img
        oraw = oimg.surf if isinstance(oimg, ScaledImg) else oimg
        r = max(1, round(size / 54))
        pad = max(1, round(r * k))
        comp = pygame.Surface(
            (raw.get_width() + pad * 2, raw.get_height() + pad * 2),
            pygame.SRCALPHA)
        for dx in range(-r, r + 1):
            for dy in range(-r, r + 1):
                if dx or dy:
                    comp.blit(oraw, (pad + round(dx * pad / r),
                                     pad + round(dy * pad / r)))
        comp.blit(raw, (pad, pad))
        if len(cache) > 64:
            cache.clear()
        hit = cache[key] = (comp, img.get_width(), pad)
        return hit

    @staticmethod
    def _anchor_pos(surf, x, y, dx, dy):
        """Logical pos for a point offset (dx, dy) from (x, y),
        anchored in device px: blitting at logical (x+dx,
        y+dy) let ScaledSurf round the offset separately, so
        a widget's internal text pad varied by a device px as
        the widget moved. Identical at k=1."""
        if isinstance(surf, ScaledSurf):
            k = surf.k
            return ((round(x * k) + round(dx * k)) / k,
                    (round(y * k) + round(dy * k)) / k)
        return (x + dx, y + dy)

    def _text(self, surf, text, x, y, size=20, color=TEXT, bold=False,
              max_w=None, align="left", outline=None):
        if max_w:
            text = self._fit(text, size, bold, max_w)
        # center/right alignment is anchored in device px
        # (anchor device x minus the rendered device width):
        # subtracting the logical width first let ScaledSurf
        # round separately, so the text's offset from its
        # anchor varied by a device px as the label changed.
        if outline is not None:
            comp, width, pad = self._outlined_sprite(
                text, size, bold, color, outline)
            k = getattr(self, "ui_scale", 1.0)
            if isinstance(surf, ScaledSurf):
                raw_w = comp.get_width() - pad * 2
                dev_x = round(x * k)
                if align == "center":
                    dev_x -= raw_w // 2
                elif align == "right":
                    dev_x -= raw_w
                surf.blit(ScaledImg(comp, k),
                          ((dev_x - pad) / k,
                           (round(y * k) - pad) / k))
            else:
                if align == "center":
                    x -= width // 2
                elif align == "right":
                    x -= width
                surf.blit(comp, (x - pad, y - pad))
            return width
        img = self.font(size, bold).render(text, True, color)
        if isinstance(surf, ScaledSurf) and align != "left":
            raw = img.surf if isinstance(img, ScaledImg) else img
            dev_x = round(x * surf.k)
            if align == "center":
                dev_x -= raw.get_width() // 2
            elif align == "right":
                dev_x -= raw.get_width()
            surf.blit(img, (dev_x / surf.k, y))
            return img.get_width()
        if align == "center":
            x -= img.get_width() // 2
        elif align == "right":
            x -= img.get_width()
        surf.blit(img, (x, y))
        return img.get_width()

    def _cap_metrics(self, size, bold):
        """(cap_top, cap_height) of rendered text at this size,
        measured from an 'H' so icons can center on the cap
        height whatever font the platform picked."""
        cache = getattr(self, "_cap_cache", None)
        if cache is None:
            cache = self._cap_cache = {}
        key = (size, bold, getattr(self, "ui_scale", 1.0))
        if key not in cache:
            img = self.font(size, bold).render("H", True, TEXT)
            raw = img.surf if isinstance(img, ScaledImg) else img
            bb = raw.get_bounding_rect()
            k = img.scale if isinstance(img, ScaledImg) else 1.0
            cache[key] = (bb.y / k, bb.height / k)
        return cache[key]

    def _icon_text_width(self, icon, text, size, bold=False):
        _top, cap_h = self._cap_metrics(size, bold)
        icon_w = round(cap_h * (0.85 if icon == "play" else 0.78))
        gap = round(size * 0.45)
        return (icon_w + gap + self.font(size, bold)
                .render(text, True, TEXT).get_width())

    def _icon_sprite(self, icon, size, bold, color, cap_h):
        """Play/pause icon as one cached sprite rendered at
        device scale (like text via ScaledImg). Drawing the two
        pause bars as separate rects let ScaledSurf scale/round
        each bar independently, so their spacing jumped by a
        device pixel as x moved; as a single image the internal
        geometry is fixed and only the whole icon shifts."""
        k = getattr(self, "ui_scale", 1.0)
        cache = getattr(self, "_icon_cache", None)
        if cache is None:
            cache = self._icon_cache = {}
        key = (icon, size, bold, color, round(k, 3))
        img = cache.get(key)
        if img is None:
            icon_w = round(cap_h * (0.85 if icon == "play"
                                    else 0.78))
            hh = round(cap_h * 0.46)
            w = max(2, round(icon_w * k))
            h = max(2, round(hh * 2 * k))
            spr = pygame.Surface((w, h), pygame.SRCALPHA)
            if icon == "play":
                pygame.draw.polygon(spr, color, [
                    (0, 0), (0, h - 1), (w - 1, h // 2)])
            else:
                bar_w = max(2, round(cap_h * 0.28 * k))
                r = round(k)
                for bx in (0, w - bar_w):
                    pygame.draw.rect(spr, color,
                                     (bx, 0, bar_w, h),
                                     border_radius=r)
            if len(cache) > 64:
                cache.clear()
            img = cache[key] = ScaledImg(spr, k)
        return img

    def _icon_text_sprite(self, icon, text, size, bold, color):
        """Play/pause icon + label as one cached sprite at
        device scale. The icon alone was already a sprite, but
        blitting icon and label separately let ScaledSurf round
        each position independently, so the icon-to-label gap
        varied by 1-2 device px as the (centered) label moved
        or changed width. Returns (sprite, logical_total_width,
        text_top_offset_device_px)."""
        k = getattr(self, "ui_scale", 1.0)
        cache = getattr(self, "_icon_text_cache", None)
        if cache is None:
            cache = self._icon_text_cache = {}
        key = (icon, text, size, bold, color, round(k, 3))
        hit = cache.get(key)
        if hit is not None:
            return hit
        cap_top, cap_h = self._cap_metrics(size, bold)
        icon_w = round(cap_h * (0.85 if icon == "play" else 0.78))
        gap = round(size * 0.45)
        img = self.font(size, bold).render(text, True, color)
        raw = img.surf if isinstance(img, ScaledImg) else img
        total = icon_w + gap + img.get_width()
        icon_img = self._icon_sprite(icon, size, bold, color, cap_h)
        icon_raw = icon_img.surf
        text_left = round((icon_w + gap) * k)
        # icon centered on the text cap height, in device px
        icon_top = round((cap_top + cap_h / 2) * k) \
            - icon_raw.get_height() // 2
        top = min(0, icon_top)
        comp = pygame.Surface(
            (text_left + raw.get_width(),
             max(raw.get_height(), icon_top + icon_raw.get_height())
             - top),
            pygame.SRCALPHA)
        comp.blit(icon_raw, (0, icon_top - top))
        comp.blit(raw, (text_left, -top))
        if len(cache) > 64:
            cache.clear()
        hit = cache[key] = (comp, total, -top)
        return hit

    def _icon_text(self, surf, icon, text, x, y, size=20,
                   color=TEXT, bold=False, align="center"):
        """Play/pause icon + label. The icon is drawn as vector
        shapes centered on the text cap height: the ▶/❚❚ glyphs
        come from a fallback font whose line metrics differ from
        the label font, so as text they sat visibly low."""
        comp, total, top_off = self._icon_text_sprite(
            icon, text, size, bold, color)
        k = getattr(self, "ui_scale", 1.0)
        if isinstance(surf, ScaledSurf):
            # center/right anchored in device px, like _text
            dev_x = round(x * k)
            if align == "center":
                dev_x -= comp.get_width() // 2
            elif align == "right":
                dev_x -= comp.get_width()
            surf.blit(ScaledImg(comp, k),
                      (dev_x / k, y - top_off / k))
        else:
            if align == "center":
                x -= total / 2
            elif align == "right":
                x -= total
            surf.blit(comp, (round(x), y - top_off))
        return total

    def _icon_pill_sprite(self, icon, text, size, bold, color,
                          fill, radius, w, h, text_dy):
        """Pill button/chip + icon label as one cached sprite
        at device scale: drawing the pill rect and the centered
        label separately let their relative pads vary by 1-2
        device px as the pill moved (learning preview button
        tracks the playhead) or its label width changed."""
        k = getattr(self, "ui_scale", 1.0)
        cache = getattr(self, "_icon_pill_cache", None)
        if cache is None:
            cache = self._icon_pill_cache = {}
        key = (icon, text, size, bold, color, fill, radius, w, h,
               text_dy, round(k, 3))
        hit = cache.get(key)
        if hit is not None:
            return hit
        comp, _total, top_off = self._icon_text_sprite(
            icon, text, size, bold, color)
        dw, dh = max(2, round(w * k)), max(2, round(h * k))
        spr = pygame.Surface((dw, dh), pygame.SRCALPHA)
        pygame.draw.rect(spr, fill, (0, 0, dw, dh),
                         border_radius=round(radius * k))
        spr.blit(comp, ((dw - comp.get_width()) // 2,
                        round(text_dy * k) - top_off))
        if len(cache) > 64:
            cache.clear()
        hit = cache[key] = spr
        return hit

    def _draw_icon_pill(self, surf, rect, fill, radius, icon, text,
                        size, color, bold, text_dy):
        spr = self._icon_pill_sprite(
            icon, text, size, bold, color, fill, radius,
            rect.width, rect.height, text_dy)
        k = getattr(self, "ui_scale", 1.0)
        if isinstance(surf, ScaledSurf):
            surf.blit(ScaledImg(spr, k), rect.topleft)
        else:
            surf.blit(spr, rect.topleft)

    def _draw_text_pill(self, surf, rect, fill, radius, text,
                        size, color, bold, pad_x, pad_y):
        """Pill + text as one cached sprite at device scale
        (message pill: x depends on message width, and the
        text pad varied by a device px with it)."""
        k = getattr(self, "ui_scale", 1.0)
        cache = getattr(self, "_text_pill_cache", None)
        if cache is None:
            cache = self._text_pill_cache = {}
        key = (text, size, bold, color, fill, radius,
               rect.width, rect.height, pad_x, pad_y, round(k, 3))
        spr = cache.get(key)
        if spr is None:
            img = self.font(size, bold).render(text, True, color)
            raw = img.surf if isinstance(img, ScaledImg) else img
            dw = raw.get_width() + round(pad_x * k) * 2
            dh = max(2, round(rect.height * k))
            spr = pygame.Surface((dw, dh), pygame.SRCALPHA)
            pygame.draw.rect(spr, fill, (0, 0, dw, dh),
                             border_radius=round(radius * k))
            spr.blit(raw, (round(pad_x * k), round(pad_y * k)))
            if len(cache) > 64:
                cache.clear()
            cache[key] = spr
        if isinstance(surf, ScaledSurf):
            surf.blit(ScaledImg(spr, k), rect.topleft)
        else:
            surf.blit(spr, rect.topleft)

    def _slider_handle_sprite(self, kind, active=False):
        """Learning trim-slider handle (anchor/playhead) as one
        cached sprite rendered at device scale, like the
        play/pause icon. Drawing the handle body, outline and
        grip lines as separate rects/lines let ScaledSurf
        scale/round each piece independently, so grip spacing
        and outline thickness jumped by a device pixel as the
        handle moved; as a single image the internal geometry
        is fixed and only the whole handle shifts."""
        k = getattr(self, "ui_scale", 1.0)
        cache = getattr(self, "_slider_handle_cache", None)
        if cache is None:
            cache = self._slider_handle_cache = {}
        key = (kind, active, round(k, 3))
        img = cache.get(key)
        if img is None:
            if kind == "anchor":
                lw, lh, radius = 22, 30, 9
                edge = (10, 150, 140) if active else (120, 170, 165)
                edge_w = 3 if active else 2
                grips, grip_half = (-4, 0, 4), 7
                grip_color = (10, 150, 140)
            else:  # playhead
                lw, lh, radius = 20, 32, 8
                edge = (90, 100, 115)
                edge_w = 2
                grips, grip_half = (-3, 3), 8
                grip_color = (90, 100, 115)
            w = max(2, round(lw * k))
            h = max(2, round(lh * k))
            spr = pygame.Surface((w, h), pygame.SRCALPHA)
            pygame.draw.rect(spr, (255, 255, 255), (0, 0, w, h),
                             border_radius=round(radius * k))
            pygame.draw.rect(spr, edge, (0, 0, w, h),
                             max(1, round(edge_w * k)),
                             border_radius=round(radius * k))
            grip_w = max(1, round(2 * k))
            cy = h / 2
            for dx in grips:
                gx = round(w / 2 + dx * k - grip_w / 2)
                pygame.draw.rect(
                    spr, grip_color,
                    (gx, round(cy - grip_half * k), grip_w,
                     max(1, round(grip_half * 2 * k))))
            if len(cache) > 32:
                cache.clear()
            img = cache[key] = ScaledImg(spr, k)
        return img

    def _draw_slider_handle(self, surf, kind, cx, cy, active=False):
        img = self._slider_handle_sprite(kind, active)
        lw, lh = (22, 30) if kind == "anchor" else (20, 32)
        if isinstance(surf, ScaledSurf):
            # blit anchored by device center, so the handle's
            # center stays on the slider position as it moves
            k = surf.k
            surf.blit(img, ((round(cx * k)
                             - img.surf.get_width() // 2) / k,
                            (round(cy * k)
                             - img.surf.get_height() // 2) / k))
        else:
            surf.blit(img.surf,
                      (round(cx - lw / 2), round(cy - lh / 2)))

    def _glass_variant(self, fill, alpha):
        """Blurred app background pre-tinted with a translucent
        fill (cached); panels crop from this, so the per-frame
        cost is one masked blit, no blur."""
        if self._glass_blur is None:
            return None
        bg_key, blurred = self._glass_blur
        key = (bg_key, fill, alpha)
        img = self._glass_variants.get(key)
        if img is None:
            img = blurred.copy()
            tint = pygame.Surface(img.get_size(), pygame.SRCALPHA)
            tint.fill((*fill, alpha))
            img.blit(tint, (0, 0))
            if len(self._glass_variants) > 12:
                self._glass_variants.clear()
            self._glass_variants[key] = img
        return img

    def _rounded_mask(self, w, h, radius):
        key = (w, h, radius)
        img = self._glass_mask_cache.get(key)
        if img is None:
            img = pygame.Surface((w, h), pygame.SRCALPHA)
            pygame.draw.rect(img, (255, 255, 255, 255), (0, 0, w, h),
                             border_radius=radius)
            if len(self._glass_mask_cache) > 64:
                self._glass_mask_cache.clear()
            self._glass_mask_cache[key] = img
        return img

    def _glass_shadow(self, w, h, radius):
        key = (w, h, radius)
        img = self._glass_shadow_cache.get(key)
        if img is None:
            img = pygame.Surface((w, h), pygame.SRCALPHA)
            pygame.draw.rect(img, (110, 140, 165, 64), (0, 0, w, h),
                             border_radius=radius)
            if len(self._glass_shadow_cache) > 64:
                self._glass_shadow_cache.clear()
            self._glass_shadow_cache[key] = img
        return img

    def _blit_glass(self, surf, rect, fill, alpha, mask,
                    mask_offset=(0, 0)):
        """Crop the tinted blurred background at rect, cut it to
        mask shape, blit. Reuses one scratch surface. In a
        scaled frame, crop the blurred *window* background at
        the panel's actual window position; the logical blur
        is the fallback (first frame, direct draw_app calls)."""
        if isinstance(surf, ScaledSurf) and \
                self._frame_transform is not None:
            k, ox, oy, win = self._frame_transform
            src = self._native_glass.get(
                (win[0], win[1], self._glass_accent,
                 self.bg_style))
            if src is not None:
                nw = max(1, round(rect.width * k))
                nh = max(1, round(rect.height * k))
                scratch = self._glass_scratch_native
                if scratch is None or \
                        scratch.get_width() < nw or \
                        scratch.get_height() < nh:
                    scratch = pygame.Surface(
                        (max(nw, scratch.get_width()
                             if scratch else 0),
                         max(nh, scratch.get_height()
                             if scratch else 0)),
                        pygame.SRCALPHA)
                    self._glass_scratch_native = scratch
                scratch.fill((0, 0, 0, 0), (0, 0, nw, nh))
                crop = pygame.Rect(round(ox + rect.x * k),
                                   round(oy + rect.y * k),
                                   nw, nh)
                inter = crop.clip(src.get_rect())
                if inter.width > 0 and inter.height > 0:
                    scratch.blit(
                        src, (inter.x - crop.x,
                              inter.y - crop.y), area=inter)
                tint = pygame.Surface((nw, nh), pygame.SRCALPHA)
                tint.fill((*fill, alpha))
                scratch.blit(tint, (0, 0))
                mkey = (id(mask), k)
                nmask = self._native_mask_cache.get(mkey)
                if nmask is None:
                    if len(self._native_mask_cache) > 64:
                        self._native_mask_cache.clear()
                    nmask = pygame.transform.smoothscale(
                        mask, (max(1, round(mask.get_width() * k)),
                               max(1, round(
                                   mask.get_height() * k))))
                    self._native_mask_cache[mkey] = nmask
                mx = round(mask_offset[0] * k)
                my = round(mask_offset[1] * k)
                scratch.blit(nmask, (-mx, -my),
                             area=pygame.Rect(mx, my, nw, nh),
                             special_flags=pygame.BLEND_RGBA_MULT)
                surf.canvas.blit(
                    scratch, (round(rect.x * k),
                              round(rect.y * k)),
                    area=pygame.Rect(0, 0, nw, nh))
                return True
        src = self._glass_variant(fill, alpha)
        if src is None:
            return False
        w, h = rect.width, rect.height
        scratch = self._glass_scratch
        if scratch is None or scratch.get_width() < w \
                or scratch.get_height() < h:
            scratch = pygame.Surface(
                (max(w, scratch.get_width() if scratch else 0),
                 max(h, scratch.get_height() if scratch else 0)),
                pygame.SRCALPHA)
            self._glass_scratch = scratch
        scratch.fill((0, 0, 0, 0), (0, 0, w, h))
        # crop area may stick out of the background (animated
        # tiles); intersect so blit areas stay valid
        inter = rect.clip(src.get_rect())
        if inter.width > 0 and inter.height > 0:
            scratch.blit(src, (inter.x - rect.x, inter.y - rect.y),
                         area=inter)
        scratch.blit(mask, (-mask_offset[0], -mask_offset[1]),
                     area=pygame.Rect(mask_offset[0], mask_offset[1],
                                      w, h),
                     special_flags=pygame.BLEND_RGBA_MULT)
        surf.blit(scratch, rect.topleft, area=pygame.Rect(0, 0, w, h))
        return True

    def _card(self, surf, rect, fill=PANEL, border=PANEL_BORDER,
              radius=14, alpha=None):
        # Shadow / border / highlight are anchored to the
        # card's device rect, not scaled as independent logical
        # rects/lines: through ScaledSurf each rounded
        # separately, so shadow protrusion and the highlight's
        # offset from the top edge varied by 1-2 device px as
        # a card moved (sliding folder rows, chips whose x
        # depends on preceding label widths). The frosted
        # glass crop itself is position-dependent background,
        # so the card cannot be one sprite without changing
        # its look; anchoring keeps every internal offset
        # fixed in device px instead. Identical at k=1.
        scaled = isinstance(surf, ScaledSurf)
        if scaled:
            k = surf.k
            dx, dy = round(rect.x * k), round(rect.y * k)
            dw, dh = round(rect.width * k), round(rect.height * k)
            dev = pygame.Rect(dx, dy, dw, dh)
            dev_radius = round(radius * k)
            dev_width = max(1, round(k))
        if self.frosted and self._glass_blur is not None:
            if alpha is None:
                alpha = 138 if fill == PANEL else 158
            alpha = int(round(alpha * self.frosted_scale))
            if scaled:
                surf.blit(self._glass_shadow(rect.width,
                                             rect.height, radius),
                          ((dx + round(3 * k)) / k,
                           (dy + round(5 * k)) / k))
            else:
                surf.blit(self._glass_shadow(rect.width,
                                             rect.height, radius),
                          (rect.x + 3, rect.y + 5))
            if self._blit_glass(surf, rect, fill, alpha,
                                self._rounded_mask(rect.width,
                                                   rect.height,
                                                   radius)):
                # pale border + top highlight for the glass edge
                edge = tuple(int(c + (255 - c) * 0.45) for c in border)
                if scaled:
                    pygame.draw.rect(surf.canvas, edge, dev,
                                     dev_width,
                                     border_radius=dev_radius)
                    hy = dy + dev_width
                    pygame.draw.line(
                        surf.canvas, (255, 255, 255),
                        (dx + dev_radius, hy),
                        (dx + dw - round((radius + 1) * k), hy),
                        dev_width)
                else:
                    pygame.draw.rect(surf, edge, rect, 1,
                                     border_radius=radius)
                    pygame.draw.line(
                        surf, (255, 255, 255),
                        (rect.x + radius, rect.y + 1),
                        (rect.right - radius - 1, rect.y + 1), 1)
                return
        if scaled:
            pygame.draw.rect(
                surf.canvas, PANEL_SHADOW,
                (dx + round(3 * k), dy + round(4 * k), dw, dh),
                border_radius=dev_radius)
            pygame.draw.rect(surf.canvas, fill, dev,
                             border_radius=dev_radius)
            pygame.draw.rect(surf.canvas, border, dev, dev_width,
                             border_radius=dev_radius)
            return
        shadow = rect.move(3, 4)
        pygame.draw.rect(surf, PANEL_SHADOW, shadow,
                         border_radius=radius)
        pygame.draw.rect(surf, fill, rect, border_radius=radius)
        pygame.draw.rect(surf, border, rect, 1, border_radius=radius)

    def _lv_chip(self, surf, level, x, y, size=20):
        """Cute rounded Lv chip; returns chip width. Rendered
        as one cached sprite at device scale (shadow, fill,
        border and label together): drawn as separate rects +
        text, the right pad varied by a device pixel across
        levels at some scales as the label width changed."""
        k = getattr(self, "ui_scale", 1.0)
        cache = getattr(self, "_lv_chip_cache", None)
        if cache is None:
            cache = self._lv_chip_cache = {}
        key = (level, size, round(k, 3))
        hit = cache.get(key)
        if hit is None:
            label = f"Lv {level}"
            img = self.font(size, True).render(
                label, True, (62, 42, 72))
            raw = img.surf if isinstance(img, ScaledImg) else img
            logical_w = img.get_width() + 22
            pad_x = round(11 * k)
            dw = raw.get_width() + pad_x * 2
            dh = round((size + 12) * k)
            sh_x, sh_y = round(2 * k), round(3 * k)
            spr = pygame.Surface((dw + sh_x, dh + sh_y),
                                 pygame.SRCALPHA)
            pygame.draw.rect(spr, PANEL_SHADOW,
                             (sh_x, sh_y, dw, dh),
                             border_radius=dh // 2)
            pygame.draw.rect(spr, library.lv_color(level),
                             (0, 0, dw, dh), border_radius=dh // 2)
            pygame.draw.rect(spr, (255, 255, 255), (0, 0, dw, dh),
                             max(1, round(2 * k)),
                             border_radius=dh // 2)
            spr.blit(raw, (pad_x, round(5 * k)))
            if len(cache) > 64:
                cache.clear()
            hit = cache[key] = (spr, logical_w)
        spr, logical_w = hit
        if isinstance(surf, ScaledSurf):
            surf.blit(ScaledImg(spr, k), (x, y))
        else:
            surf.blit(spr, (x, y))
        return logical_w

    @staticmethod
    def _edge_coverage(xs, edge_x, slope):
        """Fraction of each pixel left of a diagonal edge, quantized
        to 16 substeps (analytic 16x supersampling of the edge only:
        a full 16x layer at 1080x720 would be 17280x11520)."""
        # perpendicular distance from pixel center to the edge line
        d = (xs + 0.5 - edge_x) / math.sqrt(1.0 + slope * slope)
        cov = np.clip(0.5 - d, 0.0, 1.0)
        return np.round(cov * 16) / 16.0

    @staticmethod
    def _gradient_stops(t, stops):
        """Piecewise-linear RGB gradient; t is an (h, w) float
        array in [0, 1], stops = [(pos, (r, g, b)), ...]."""
        arr = np.empty(t.shape + (3,), dtype=np.float32)
        for (p0, c0), (p1, c1) in zip(stops, stops[1:]):
            f = np.clip((t - p0) / max(1e-6, p1 - p0), 0.0, 1.0)
            seg = np.empty(t.shape + (3,), dtype=np.float32)
            for i in range(3):
                seg[:, :, i] = c0[i] + (c1[i] - c0[i]) * f
            arr = seg if p0 == stops[0][0] else np.where(
                (t >= p0)[:, :, None], seg, arr)
        return arr

    @staticmethod
    def _blend_blob(arr, cx, cy, radius, color, strength):
        """Soft radial color blob blended into an (h, w, 3)
        float array; cx/cy/radius in pixels."""
        h, w = arr.shape[:2]
        ys = np.arange(h, dtype=np.float32)[:, None]
        xs = np.arange(w, dtype=np.float32)[None, :]
        d2 = ((xs - cx) ** 2 + (ys - cy) ** 2) / (radius ** 2)
        a = (strength * np.exp(-d2 * 2.2))[:, :, None]
        arr[:] = arr * (1 - a) + \
            np.array(color, dtype=np.float32) * a

    def _arr_surf(self, arr):
        h, w = arr.shape[:2]
        return self._convert(pygame.image.frombuffer(
            np.clip(arr, 0, 255).astype(np.uint8).tobytes(),
            (w, h), "RGB"))

    def _make_app_bg(self, w, h, accent, style):
        """Procedural static app background (cached by caller).
        Richer variants give the frosted panels colored light to
        blur; the left/top text zone stays light in all of them."""
        ys = np.arange(h, dtype=np.float32)
        if style == "a":
            # sky -> mint -> lavender diagonal + big soft blobs
            t = (np.arange(w, dtype=np.float32)[None, :] / w * 0.55
                 + ys[:, None] / h * 0.45)
            arr = self._gradient_stops(t, [
                (0.0, (216, 240, 252)), (0.5, (206, 246, 230)),
                (1.0, (228, 221, 252))])
            for fx, fy, fr, col, s in (
                    (0.80, 0.16, 0.36, (86, 178, 242), 0.60),
                    (0.97, 0.74, 0.40, (148, 128, 242), 0.55),
                    (0.56, 0.98, 0.38, (74, 214, 172), 0.55),
                    (0.10, 0.88, 0.30, (255, 204, 118), 0.48),
                    (0.36, 0.04, 0.27, (250, 168, 204), 0.42),
                    (0.63, 0.46, 0.29, (116, 208, 250), 0.48),
                    (0.06, 0.10, 0.34, (255, 255, 255), 0.38)):
                self._blend_blob(arr, fx * w, fy * h, fr * w, col, s)
            img = self._arr_surf(arr)
            self._cute_decor(img, seed=31, count=44, alpha_mul=1.7,
                             r_max=22)
            return img
        if style == "b":
            # pastel base + diagonal sine ribbons + floating notes
            arr = self._pastel_gradient(w, h, top=(250, 248, 240),
                                        bottom=(224, 238, 250))
            xs = np.arange(w, dtype=np.float32)[None, :]
            yy = ys[:, None]
            for y0, slope, amp, freq, phase, col, s, wid in (
                    (0.16, 0.22, 42, 1.1, 0.0, (96, 190, 245), 0.55, 74),
                    (0.40, 0.20, 54, 0.9, 1.7, (110, 222, 185), 0.50, 88),
                    (0.64, 0.24, 46, 1.2, 3.4, (168, 152, 248), 0.50, 82),
                    (0.88, 0.18, 58, 0.8, 5.1, (252, 196, 110), 0.46, 78),
                    (0.04, 0.26, 36, 1.4, 2.6, (248, 168, 208), 0.42, 58)):
                center = y0 * h + slope * (xs - w / 2) + \
                    amp * np.sin(xs / w * freq * 2 * np.pi + phase)
                a = (s * np.exp(-(((yy - center) / wid) ** 2))) \
                    [:, :, None]
                arr = arr * (1 - a) + \
                    np.array(col, dtype=np.float32) * a
            self._blend_blob(arr, 0.08 * w, 0.10 * h, 0.34 * w,
                             (255, 255, 255), 0.36)
            img = self._arr_surf(arr)
            self._note_decor(img, seed=23, count=16)
            self._cute_decor(img, seed=41, count=36, alpha_mul=1.5,
                             r_max=19)
            return img
        if style == "bigcan":
            # Light Bubble Sky (variant B) + big B2 can hero on the right
            # (mock bg_bigcan_a). Light left/top for slate text,
            # saturated azure right, cyan->cream horizon bottom.
            t = np.clip(np.arange(w, dtype=np.float32)[None, :] / w
                        * 0.78 + ys[:, None] / h * 0.34 - 0.08,
                        0.0, 1.0)
            arr = self._gradient_stops(t, [
                (0.0, (224, 244, 254)), (0.38, (158, 218, 252)),
                (0.72, (96, 186, 248)), (1.0, (70, 160, 238))])
            # cyan glow lower-left, warm horizon at very bottom
            self._blend_blob(arr, 0.30 * w, 0.82 * h, 0.42 * w,
                             (110, 224, 232), 0.50)
            self._blend_blob(arr, 0.08 * w, 0.06 * h, 0.36 * w,
                             (255, 255, 255), 0.42)
            dock = np.clip((ys / h - 0.90) / 0.10, 0.0, 1.0)
            a = (dock * 0.72)[:, None, None]
            arr = arr * (1 - a) + np.array(
                (252, 246, 224), dtype=np.float32) * a
            img = self._arr_surf(arr)
            # soft clouds along the bottom
            cloud = pygame.Surface((w, h), pygame.SRCALPHA)
            rng = random.Random(7)
            for i in range(26):
                cx = rng.uniform(-0.05, 1.05) * w
                cy = h * rng.uniform(0.86, 1.02)
                rw = rng.uniform(90, 240)
                rh = rw * rng.uniform(0.22, 0.34)
                pygame.draw.ellipse(
                    cloud, (255, 255, 255, rng.randint(36, 92)),
                    (cx - rw / 2, cy - rh / 2, rw, rh))
            img.blit(cloud, (0, 0))
            # big can, right side, partially cropped
            can_h = int(h * 1.08)
            sprite = self._bublcan_sprite(can_h)
            img.blit(sprite, (int(w * 0.595), int(h * 0.045)))
            # static sparkles
            sp = pygame.Surface((w, h), pygame.SRCALPHA)
            for i in range(46):
                x = rng.uniform(0, w); y = rng.uniform(0, h * 0.9)
                r = rng.uniform(2, 6); al = rng.randint(70, 190)
                pygame.draw.line(sp, (255, 255, 255, al),
                                 (x - r, y), (x + r, y), 2)
                pygame.draw.line(sp, (255, 255, 255, al),
                                 (x, y - r), (x, y + r), 2)
            img.blit(sp, (0, 0))
            return img
        if style in ("b2", "b3"):
            # B composition, neutral palette: slate/teal/steel/gold,
            # no pink/lavender; b3 = minimal 3 ribbons, clean base
            minimal = style == "b3"
            arr = self._pastel_gradient(
                w, h,
                top=(246, 248, 250) if minimal else (240, 245, 249),
                bottom=(224, 235, 243) if minimal else (208, 226, 238))
            xs = np.arange(w, dtype=np.float32)[None, :]
            yy = ys[:, None]
            ribbons = (
                (0.30, 0.20, 48, 1.0, 1.2, (70, 152, 146), 0.46, 72),
                (0.62, 0.23, 44, 1.15, 3.6, (82, 122, 166), 0.50, 80),
                (0.90, 0.17, 52, 0.85, 5.0, (192, 154, 82), 0.40, 66),
            ) if minimal else (
                (0.16, 0.22, 42, 1.1, 0.0, (84, 124, 168), 0.52, 74),
                (0.40, 0.20, 54, 0.9, 1.7, (62, 158, 150), 0.50, 88),
                (0.64, 0.24, 46, 1.2, 3.4, (104, 138, 172), 0.50, 82),
                (0.88, 0.18, 58, 0.8, 5.1, (196, 158, 84), 0.44, 78),
                (0.04, 0.26, 36, 1.4, 2.6, (72, 98, 132), 0.46, 58),
            )
            for y0, slope, amp, freq, phase, col, s_, wid in ribbons:
                center = y0 * h + slope * (xs - w / 2) + \
                    amp * np.sin(xs / w * freq * 2 * np.pi + phase)
                a = (s_ * np.exp(-(((yy - center) / wid) ** 2))) \
                    [:, :, None]
                arr = arr * (1 - a) + \
                    np.array(col, dtype=np.float32) * a
            self._blend_blob(arr, 0.08 * w, 0.10 * h, 0.34 * w,
                             (255, 255, 255), 0.34)
            img = self._arr_surf(arr)
            self._note_decor(
                img, seed=23, count=8 if minimal else 14,
                cols=[(70, 110, 152), (56, 140, 134),
                      (176, 140, 74), (96, 124, 152)],
                outline=True)
            self._cute_decor(
                img, seed=41, count=14 if minimal else 30,
                alpha_mul=1.2, r_max=17,
                cols=[(120, 160, 196), (110, 184, 176),
                      (206, 178, 116), (150, 172, 198)])
            return img
        if style == "c":
            # pale sky top-left -> deep blue-violet bottom-right;
            # glass panels over the deep side pop hardest, direct
            # text stays on the light side
            t = np.clip(np.arange(w, dtype=np.float32)[None, :] / w
                        * 0.74 + ys[:, None] / h * 0.50 - 0.10,
                        0.0, 1.0)
            arr = self._gradient_stops(t, [
                (0.0, (228, 243, 253)), (0.45, (122, 162, 238)),
                (1.0, (60, 56, 152))])
            for fx, fy, fr, col, s in (
                    (0.84, 0.14, 0.34, (64, 200, 250), 0.55),
                    (0.98, 0.78, 0.40, (150, 92, 246), 0.55),
                    (0.60, 0.96, 0.34, (70, 220, 200), 0.42),
                    (0.70, 0.44, 0.26, (244, 140, 200), 0.36)):
                self._blend_blob(arr, fx * w, fy * h, fr * w, col, s)
            # pale dock strip along the bottom for the hint line
            dock = np.clip((ys / h - 0.925) / 0.075, 0.0, 1.0)
            a = (dock * 0.55)[:, None, None]
            arr = arr * (1 - a) + 255.0 * a
            img = self._arr_surf(arr)
            # subtle lane lines + judgment line on the deep side
            overlay = pygame.Surface((w, h), pygame.SRCALPHA)
            for i in range(7):
                lx = int(w * (0.53 + i * 0.068))
                pygame.draw.line(overlay, (255, 255, 255, 42),
                                 (lx + 26, 0), (lx, h), 2)
            pygame.draw.line(overlay, (255, 255, 255, 64),
                             (int(w * 0.50), int(h * 0.90)),
                             (w, int(h * 0.90)), 3)
            img.blit(overlay, (0, 0))
            self._cute_decor(img, seed=53, count=48, alpha_mul=2.0,
                             r_max=24, glow=True)
            return img
        # "current": diagonal wedge, 16-substep analytic edge AA
        arr = self._pastel_gradient(w, h)
        stripe = tuple(int(c + (255 - c) * 0.38) for c in accent)
        for (top, bottom, color) in (
                (0.52, 0.36, stripe), (0.50, 0.34, (237, 246, 250))):
            edge = (top + (bottom - top) * ys / h) * w
            x0 = max(0, int(edge.min()) - 2)
            x1 = min(w, int(edge.max()) + 3)
            arr[:, :x0] = color
            xs = np.arange(x0, x1, dtype=np.float32)[None, :]
            cov = self._edge_coverage(
                xs, edge[:, None], (bottom - top) * w / h)
            strip = arr[:, x0:x1]
            arr[:, x0:x1] = strip * (1 - cov[:, :, None]) + \
                np.array(color, dtype=np.float32) * cov[:, :, None]
        img = self._arr_surf(arr)
        self._cute_decor(img, seed=hash(accent) & 0xFFFF)
        return img

    def _draw_bg_animation(self, surf):
        """Slow bubble drift + sparkle breathing over static bg.
        Phase accumulates with motion factor so switching to
        gameplay slows smoothly instead of jumping."""
        if not getattr(self, "bg_animation", True):
            return
        if self.bg_style != "bigcan":
            return
        w, h = surf.get_size()
        now = time.perf_counter()
        last = getattr(self, "_bg_anim_last", now)
        self._bg_anim_last = now
        phase = getattr(self, "_bg_anim_phase", 0.0) + \
            min(0.1, max(0.0, now - last)) * \
            getattr(self, "_bg_motion", 1.0)
        self._bg_anim_phase = phase
        rng = random.Random(99)
        cols = [(90, 205, 220), (120, 170, 250),
                (160, 130, 240), (245, 190, 80)]
        for i in range(26):
            bx0 = rng.uniform(0.02, 0.98) * w
            by0 = rng.uniform(0, 1.15) * h
            r = rng.uniform(9, 52)
            speed = rng.uniform(4, 10) * (0.6 + r / 60.0)
            sway = rng.uniform(6, 20)
            ph = rng.uniform(0, 6.28)
            y = (by0 - phase * speed) % (h + 140) - 70
            x = bx0 + math.sin(phase * 0.55 + ph) * sway
            alpha = int(120 + 70 * math.sin(phase * 0.8 + ph))
            layer = pygame.Surface((int(r * 2) + 8, int(r * 2) + 8),
                                   pygame.SRCALPHA)
            c = layer.get_width() // 2
            for k, col in enumerate(cols):
                pygame.draw.arc(layer, (*col, alpha),
                                (c - r, c - r, r * 2, r * 2),
                                k * 1.57 + ph, k * 1.57 + ph + 1.15,
                                max(2, int(r / 9)))
            pygame.draw.ellipse(
                layer, (255, 255, 255, min(220, alpha + 60)),
                (c - r * 0.55, c - r * 0.62, r * 0.42, r * 0.26))
            surf.blit(layer, (int(x) - c, int(y) - c))
        # breathing sparkles
        for i in range(18):
            x = rng.uniform(0.02, 0.98) * w
            y = rng.uniform(0.03, 0.88) * h
            ph = rng.uniform(0, 6.28)
            a = int(70 + 130 * (0.5 + 0.5 *
                                math.sin(phase * 1.6 + ph)))
            r = 3 + 3 * (0.5 + 0.5 * math.sin(phase * 1.6 + ph))
            pygame.draw.line(surf, (255, 255, 255), (x - r, y),
                             (x + r, y), 2)
            pygame.draw.line(surf, (255, 255, 255), (x, y - r),
                             (x, y + r), 2)

    @staticmethod
    def _blur_bg(img, w, h):
        # frosted-glass backdrop: downscale+upscale twice for a
        # soft blur, built once per background
        small = pygame.transform.smoothscale(
            img, (max(8, w // 16), max(8, h // 16)))
        blurred = pygame.transform.smoothscale(small, (w, h))
        small = pygame.transform.smoothscale(
            blurred, (max(8, w // 12), max(8, h // 12)))
        return pygame.transform.smoothscale(small, (w, h))

    def _app_bg(self, surf, accent=(96, 176, 224), glass=True):
        """Static app background (cached per size/accent/style)
        plus its blurred frosted-glass backdrop. glass=False for
        the native-size window background: panels crop the blur
        in logical 1080x720 coords, and rebuilding the single-
        slot blur at window size every frame (then back) was
        the menu fps killer at any window size != 1080x720."""
        w, h = surf.get_size()
        key = (w, h, accent, self.bg_style)
        img = self._app_bg_cache.get(key)
        if img is None:
            img = self._make_app_bg(w, h, accent, self.bg_style)
            if len(self._app_bg_cache) > 8:
                self._app_bg_cache.clear()
            self._app_bg_cache[key] = img
        if glass:
            self._glass_accent = accent
            blurred = self._glass_blurs.get(key)
            if blurred is None:
                if len(self._glass_blurs) > 8:
                    self._glass_blurs.clear()
                    self._glass_variants.clear()
                blurred = self._blur_bg(img, w, h)
                self._glass_blurs[key] = blurred
            self._glass_blur = (key, blurred)
        elif key not in self._native_glass:
            if len(self._native_glass) > 4:
                self._native_glass.clear()
            self._native_glass[key] = self._blur_bg(img, w, h)
        self.present_bg = ("app", accent)
        if not getattr(self, "skip_bg", False):
            surf.blit(img, (0, 0))
            self._draw_bg_animation(surf)

    def _skew_panel(self, w, h, skew, fill, bar, fill_alpha=255):
        """Anti-aliased skewed panel sprite (cached): parallelogram
        + left color bar with 16-substep analytic edge coverage.
        fill_alpha < 255 makes the body translucent (frosted
        glass: body comes from the blurred crop, bar stays solid;
        fill_alpha=0 draws only the bar)."""
        key = (w, h, skew, fill, bar, fill_alpha)
        img = self._skew_panel_cache.get(key)
        if img is None:
            ys = np.arange(h, dtype=np.float64)
            xs = np.arange(w, dtype=np.float64)[None, :]
            t = ys / h
            slope = skew / h
            # inside = right of left edge AND left of right edge
            cov_in = (1 - self._edge_coverage(
                xs, (skew * (1 - t))[:, None], -slope)) * \
                self._edge_coverage(xs, (w - skew * t)[:, None], -slope)
            cov_bar = (1 - self._edge_coverage(
                xs, (skew * (1 - t))[:, None], -slope)) * \
                self._edge_coverage(
                    xs, (10 + skew * (1 - t))[:, None], -slope)
            rgb = np.empty((h, w, 3), dtype=np.float64)
            rgb[:] = fill
            rgb = rgb * (1 - cov_bar[:, :, None]) + \
                np.array(bar, dtype=np.float64) * cov_bar[:, :, None]
            alpha = cov_in * (fill_alpha
                              + cov_bar * (255 - fill_alpha))
            rgba = np.dstack([np.clip(rgb, 0, 255),
                              alpha]).astype(np.uint8)
            img = self._convert(pygame.image.frombuffer(
                rgba.tobytes(), (w, h), "RGBA"), alpha=True)
            if len(self._skew_panel_cache) > 64:
                self._skew_panel_cache.clear()
            self._skew_panel_cache[key] = img
        return img

    def _draw_skew_tile(self, surf, x, y, rw, rh, skew, fill, bar,
                        top=0, bottom=None):
        """Skewed tile with soft shadow; frosted mode crops the
        blurred background through the tile mask (animated tiles
        just crop at their current position) and draws only the
        solid color bar on top. top/bottom slice the tile to the
        visible band so off-screen alpha work is skipped."""
        if bottom is None:
            bottom = rh
        if bottom <= top:
            return
        if isinstance(surf, ScaledSurf):
            # shadow polygon anchored to the tile's device
            # rect: scaled as independent logical points, its
            # protrusion past the tile varied by a device px
            # as the tile slid. Identical at k=1.
            k = surf.k
            dx, dy = round(x * k), round(y * k)
            dw, dh = round(rw * k), round(rh * k)
            pygame.draw.polygon(surf.canvas, PANEL_SHADOW, [
                (dx + round((skew + 4) * k), dy + round(5 * k)),
                (dx + dw + round(4 * k), dy + round(5 * k)),
                (dx + dw + round((4 - skew) * k),
                 dy + dh + round(5 * k)),
                (dx + round(4 * k), dy + dh + round(5 * k))])
        else:
            pygame.draw.polygon(surf, PANEL_SHADOW, [
                (x + skew + 4, y + 5), (x + rw + 4, y + 5),
                (x + rw - skew + 4, y + rh + 5), (x + 4, y + rh + 5)])
        area = pygame.Rect(0, top, rw, bottom - top)
        if self.frosted and self._glass_blur is not None:
            mask = self._skew_panel(rw, rh, skew, (255, 255, 255),
                                    (255, 255, 255))
            alpha = int(round((138 if fill == PANEL else 158)
                              * self.frosted_scale))
            if self._blit_glass(
                    surf, pygame.Rect(x, y + top, rw, bottom - top),
                    fill, alpha, mask, mask_offset=(0, top)):
                panel = self._skew_panel(rw, rh, skew, fill, bar,
                                         fill_alpha=0)
                surf.blit(panel, (x, y + top), area=area)
                # pale glass edge following the tile outline
                clip = surf.get_clip()
                surf.set_clip(clip.clip(
                    pygame.Rect(x - 4, y + top, rw + 8, bottom - top)))
                self._skew_focus_frame(
                    surf, pygame.Rect(x, y, rw, rh), skew,
                    color=(232, 243, 249))
                surf.set_clip(clip)
                return
        panel = self._skew_panel(rw, rh, skew, fill, bar)
        surf.blit(panel, (x, y + top), area=area)

    def _app_message(self, surf, app):
        if app.message and time.perf_counter() < app.message_until:
            w, h = surf.get_size()
            self._text(surf, app.message, w // 2, h - 38, 18, ACCENT,
                       True, w - 60, "center")

    def draw_frame(self, dst, app, fps, refresh_hz, scale):
        """Background fills the whole window (no boundary);
        components draw proportionally scaled at native
        resolution (text re-rendered at scaled size, AA)."""
        k, x, y, w, h = content_transform(dst.get_size(), scale)
        state = (app.screen, app.game.mode)
        if app.screen == "game" and app.game.mode == "countdown" \
                and getattr(self, "_prewarmed_for", None) is not \
                app.game.chart:
            self._prewarmed_for = app.game.chart
            dlog("countdown prewarm start")
            self.ui_scale = k
            for n in range(2, 20):
                self._combo_img(str(n), 96)
                self._combo_img(str(n), 115)
            for grade in ("PERFECT", "GREAT", "GOOD", "MISS", "BAD"):
                for size in (34, 42, 50):
                    self.font(size, True).render(grade, True, TEXT)
            for lane in range(7):
                self._key_cap(lane, True, 53, 46)
                self._key_cap(lane, False, 53, 46)
            # results screen fonts (grade 150 / score 56 / ...)
            # so the first results frame has no font-cache miss
            for size, bold in ((150, True), (56, True), (40, True),
                               (24, True), (24, False), (21, False),
                               (19, False)):
                self.font(size, bold).render("S 0123456789", True,
                                             TEXT)
            # first-hit path: effects, judgment, combo, panel
            scratch = pygame.Surface(
                (max(2, round(1080 * k)), max(2, round(720 * k))),
                pygame.SRCALPHA)
            surf = ScaledSurf(scratch, k)
            game = app.game
            saved = (game.combo, game.last_judgment,
                     list(self._effects))
            with _scaled_draw(k):
                for grade in ("PERFECT", "GREAT", "GOOD", "MISS"):
                    self.spawn("hit", 3, grade)
                self._draw_effects(surf, 108, 53, 552)
                game.combo, game.last_judgment = 10, (
                    "PERFECT", 0.0, time.perf_counter())
                self._draw_hud(surf, game, 120, 240, app)
                # first-hold path: beams + hold bubbles
                for lane in range(7):
                    surf.blit(self._beam(lane, 53, 184),
                              (108 + lane * 53, 552 - 184))
                self._hold_bubbles = [
                    (lane, time.perf_counter(), 0.0, 12.0, 160.0,
                     0.0) for lane in range(7)]
                self._draw_hold_bubbles(surf, 108, 53, 552)
                self._hold_bubbles = []
            game.combo, game.last_judgment = saved[0], saved[1]
            self._effects = saved[2]
            # first keysound/hitsound voice + GC, in countdown
            try:
                import numpy as _np
                game.engine.play_voice(
                    _np.zeros((64, 2), dtype=_np.float32),
                    "prewarm")
                game.engine.play_sfx(
                    _np.zeros((64, 2), dtype=_np.float32))
            except Exception:
                pass
            import gc as _gc
            _gc.collect()
            _gc.disable()   # no GC pauses during play
        # GC stays off only while a song is actually running
        # (countdown / playing, incl. practice). Every idle
        # screen -- results, pause, learning, menus -- must get
        # it back: results used to keep GC disabled for as long
        # as the summary stayed up, so cyclic per-frame garbage
        # accumulated unbounded (8.6 GB after 30 min idle).
        import gc as _gc
        _running = app.screen == "game" and (
            app.game.mode == "countdown" or
            (app.game.mode == "play" and app.game.engine.playing))
        if _running:
            if _gc.isenabled():
                _gc.disable()
        elif app.screen == "game" and app.game.mode == "results":
            # collect once the summary is already on screen
            # (second results frame), instead of leaving it for
            # the first detail frame after Esc (full collect
            # over the stats/scores graph measured ~100ms with
            # 300 recorded songs), then re-enable GC for good
            # identity, not id(): a new result dict can reuse a
            # freed one's id and would skip the collect/enable
            if getattr(self, "_results_gc_for_obj", None) \
                    is not app.game.result:
                if getattr(self, "_results_gc_seen_obj", None) \
                        is app.game.result:
                    self._results_gc_for_obj = app.game.result
                    self._results_gc_for = id(app.game.result)
                    if not _gc.isenabled():
                        _gc.collect()
                        _gc.enable()
                else:
                    self._results_gc_seen_obj = app.game.result
        elif not _gc.isenabled():
            _gc.collect()
            _gc.enable()
        if state != getattr(self, "_prev_state", None):
            if app.screen == "game" and app.game.mode in (
                    "countdown", "ready", "play"):
                # fresh run: no leftover bubbles/effects/ghosts
                self._effects = []
                self._hold_bubbles = []
                self._ghosts = []
                self._lane_flash = {}
            self._prev_state = state
        self.ui_scale = k
        self._frame_transform = (k, x, y, dst.get_size())
        self.skip_bg = True
        if getattr(self, "_frame_canvas", None) is None or \
                self._frame_canvas.get_size() != (w, h):
            # opaque canvas: an SRCALPHA canvas keeps alpha<255
            # where text/effects blit, and macOS compositing
            # showed those areas as black/color blocks
            self._frame_canvas = pygame.Surface((w, h))
        canvas = self._frame_canvas
        game = app.game
        use_static = app.screen == "game" and game.chart is not None \
            and game.mode in ("play", "countdown", "ready",
                              "practice")
        # The canvas is prefilled with the opaque background crop
        # instead of starting transparent: text blitted onto a
        # transparent canvas keeps RGB with alpha=0 outside the
        # glyphs, and macOS SDL compositing showed those pixels
        # as solid color blocks over a black window (CI mac
        # build, 2026-12-17; Windows was fine). Everything the
        # window finally receives is opaque.
        if use_static:
            key = (dst.get_size(), round(k, 3), id(game.chart),
                   game.scroll, game.speed, game.keysound,
                   game.offset_ms, game.ghost, game.debug,
                   getattr(game, "session_play_mode", "normal"),
                   app.settings.get("bubble_size_pct"),
                   app.settings.get("frosted_opacity_pct"))
            if getattr(self, "_static_key", None) != key:
                self._static_build = True
                dlog("static layer rebuild")
                canvas.blit(self._background(*dst.get_size()),
                            (-x, -y))
                with _scaled_draw(k):
                    self.draw_app(ScaledSurf(canvas, k), app, fps,
                                  refresh_hz)
                self._static_build = False
                static = pygame.Surface(dst.get_size())
                static.blit(self._background(*dst.get_size()), (0, 0))
                static.blit(canvas, (x, y))
                self._static_frame, self._static_key = static, key
            # only the strips outside the content rect need the
            # static frame; the content area is overdrawn by the
            # canvas blit below (full-window blit saved per frame)
            dw, dh = dst.get_size()
            if y > 0:
                dst.blit(self._static_frame, (0, 0),
                         (0, 0, dw, y))
            if y + h < dh:
                dst.blit(self._static_frame, (0, y + h),
                         (0, y + h, dw, dh - y - h))
            if x > 0:
                dst.blit(self._static_frame, (0, y), (0, y, x, h))
            if x + w < dw:
                dst.blit(self._static_frame, (x + w, y),
                         (x + w, y, dw - x - w, h))
            canvas.blit(self._static_frame, (-x, -y))
            self._dynamic_only = True
            with _scaled_draw(k):
                self.draw_app(ScaledSurf(canvas, k), app, fps,
                              refresh_hz)
            self._dynamic_only = False
            dst.blit(canvas, (x, y))
            self.ui_scale = 1.0
            return
        # background first (accent must match the screen's own
        # _app_bg call in draw_app), then components over its crop
        if app.screen == "game" and game.mode != "results":
            dst.blit(self._background(*dst.get_size()), (0, 0))
        else:
            accent = {"detail": CANDY_CYAN,
                      "loading": CANDY_CYAN,
                      "settings": CANDY_MINT}.get(
                          app.screen, (96, 176, 224))
            self.skip_bg = False
            self._app_bg(dst, accent=accent, glass=False)
            self.skip_bg = True
        canvas.blit(dst, (-x, -y))
        with _scaled_draw(k):
            self.draw_app(ScaledSurf(canvas, k), app, fps,
                          refresh_hz)
        dst.blit(canvas, (x, y))
        self.ui_scale = 1.0

    def draw_app(self, surf, app, fps, refresh_hz):
        self.frosted = True
        self.frosted_scale = max(0, min(100, app.settings.get(
            "frosted_opacity_pct", 100))) / 100.0
        self.bg_animation = bool(app.settings.get("bg_animation", True))
        # background motion: full in menus, subtle during play
        if app.screen == "game" and app.game.mode in (
                "play", "practice", "countdown", "bullettime"):
            self._bg_motion = 0.12
        elif app.screen == "game":
            self._bg_motion = 0.35
        else:
            self._bg_motion = 1.0
        self.bubble_size_pct = library.clamp_bubble_size_pct(
            app.settings.get("bubble_size_pct", 100))
        app.click_regions = []
        if app.screen == "game":
            if app.game.mode == "bullettime":
                self._draw_bullettime(surf, app, fps, refresh_hz)
                return
            self.draw(surf, app.game, fps, refresh_hz, app)
            if app.game.mode == "countdown" and not getattr(
                    self, "_static_build", False):
                self._draw_countdown(surf, app)
            elif app.game.mode == "results":
                self._draw_app_results(surf, app)
            return
        if app.screen == "menu":
            self._draw_menu(surf, app)
        elif app.screen == "select":
            self._draw_select(surf, app)
        elif app.screen == "detail":
            self._draw_detail(surf, app)
        elif app.screen == "settings":
            self._draw_settings(surf, app)
        elif app.screen == "loading":
            self._draw_loading(surf, app)
        self._app_message(surf, app)

    def _bublcan_sprite(self, height):
        """Cached background can sprite (can_bg.png, no bubbles;
        the small app icon keeps its bubbles)."""
        cache = getattr(self, "_bublcan_cache", None)
        if cache is not None and cache[0] == height:
            return cache[1]
        path = library.resource_path("can_bg.png")
        try:
            img = pygame.image.load(path).convert_alpha()
            img = pygame.transform.smoothscale(img, (height, height))
            # source art is 512px; at 4K/portrait it upscales ~4x
            # and edges alias -- soften alpha with a down/up pass
            if height > 700:
                small = pygame.transform.smoothscale(
                    img, (height // 2, height // 2))
                img = pygame.transform.smoothscale(
                    small, (height, height))
        except Exception:
            img = pygame.Surface((height, height), pygame.SRCALPHA)
        self._bublcan_cache = (height, img)
        return img

    def _draw_density(self, surf, entry, x, y, w, hgt):
        density = entry.get("density") or []
        if not density:
            return
        # reveal animation: sweep left->right once (ease-in-out,
        # so it starts and lands gently), then stay full.
        # Restarts when the song changes.
        reveal = 1.0
        if getattr(self, "bg_animation", True):
            key = entry.get("path") or entry.get("title")
            now = time.perf_counter()
            if getattr(self, "_density_key", None) != key:
                self._density_key = key
                self._density_t0 = now
            cycle = now - self._density_t0
            if cycle < 1.0:
                t = cycle / 1.0
                reveal = t * t * (3 - 2 * t)   # smoothstep
        peak = max(density) or 1
        bw = max(2, w // len(density))
        clip = surf.get_clip()
        surf.set_clip(clip.clip(
            pygame.Rect(x, y - 2, int(w * reveal), hgt + 4)))
        for i, v in enumerate(density):
            bh = max(2, int(hgt * v / peak))
            color = CANDY_PINK if v > peak * 0.8 else CANDY_CYAN
            pygame.draw.rect(surf, color,
                             (x + i * bw, y + hgt - bh, bw - 1, bh),
                             border_radius=1)
        surf.set_clip(clip)
        pygame.draw.line(surf, PANEL_BORDER, (x, y + hgt),
                         (x + w, y + hgt), 1)

    @staticmethod
    def _focus_frame(surf, rect, focused):
        """Search box frame: clear red when focused, else subtle."""
        if focused:
            pygame.draw.rect(surf, FOCUS_FRAME, rect, 3,
                             border_radius=14)
        else:
            pygame.draw.rect(surf, PANEL_BORDER, rect, 1,
                             border_radius=14)

    @staticmethod
    def _row_focus_frame(surf, rect):
        """Red frame around the specific selected folder/song row,
        following its animated position during scroll. Anchored
        to the row's device rect: as an independent logical
        rect, the frame-to-row gap varied by a device px as
        the row slid."""
        if isinstance(surf, ScaledSurf):
            k = surf.k
            gap = round(4 * k)
            pygame.draw.rect(
                surf.canvas, FOCUS_FRAME,
                (round(rect.x * k) - gap, round(rect.y * k) - gap,
                 round(rect.width * k) + gap * 2,
                 round(rect.height * k) + gap * 2),
                max(1, round(3 * k)), border_radius=round(12 * k))
            return
        pygame.draw.rect(surf, FOCUS_FRAME, rect.inflate(4, 4), 3,
                         border_radius=12)

    def _skew_focus_frame(self, surf, rect, skew=24, color=None):
        """Outline following the skewed song-tile polygon (same
        parallelogram as _skew_panel), AA edges via the 16-substep
        analytic coverage; sprite cached per size so it tracks
        the animated tile position at no per-frame cost. Band
        ~4px centered on the tile edge. Default color is the
        sky-blue focus frame; frosted tiles pass a pale edge."""
        if color is None:
            color = FOCUS_FRAME
        w, h = rect.width, rect.height
        key = (w, h, skew, color)
        img = self._skew_frame_cache.get(key)
        if img is None:
            pad = 4
            W, H = w + 2 * pad, h + 2 * pad
            ys = np.arange(H, dtype=np.float64)
            xs = np.arange(W, dtype=np.float64)[None, :]

            def inside(top, bottom, left_top, right_top,
                       left_bot, right_bot):
                t = np.clip((ys - top) / max(1.0, bottom - top),
                            0.0, 1.0)
                lx = (left_top + (left_bot - left_top) * t)[:, None]
                rx = (right_top + (right_bot - right_top) * t)[:, None]
                slope = (left_bot - left_top) / max(1.0, bottom - top)
                cov = (1 - self._edge_coverage(xs, lx, slope)) * \
                    self._edge_coverage(xs, rx, slope)
                # vertical AA at top/bottom edges
                vy = np.clip(np.minimum(ys + 0.5 - top,
                                        bottom - ys - 0.5) + 0.5,
                             0.0, 1.0)[:, None]
                return cov * vy

            # outer polygon: tile expanded ~2px; inner: shrunk ~2px
            outer = inside(pad - 2, pad + h + 2,
                           pad + skew - 2, pad + w + 2,
                           pad - 2, pad + w - skew + 2)
            inner = inside(pad + 2, pad + h - 2,
                           pad + skew + 2, pad + w - 2,
                           pad + 2, pad + w - skew - 2)
            cov = np.clip(outer - inner, 0.0, 1.0)
            rgba = np.empty((H, W, 4), dtype=np.uint8)
            rgba[:, :, :3] = color
            rgba[:, :, 3] = (cov * 255).astype(np.uint8)
            img = self._convert(pygame.image.frombuffer(
                rgba.tobytes(), (W, H), "RGBA"), alpha=True)
            if len(self._skew_frame_cache) > 32:
                self._skew_frame_cache.clear()
            self._skew_frame_cache[key] = img
        if isinstance(surf, ScaledSurf):
            # blit anchored to the tile's device position, so
            # the frame-to-tile offset is fixed as the tile
            # slides (independent logical blit positions
            # rounded separately and the offset varied by 1px)
            k = surf.k
            surf.blit(img, ((round(rect.x * k) - round(4 * k)) / k,
                            (round(rect.y * k) - round(4 * k)) / k))
        else:
            surf.blit(img, (rect.x - 4, rect.y - 4))

    def _search_caret_x(self, text_x, app):
        """Caret x for the search box: exactly where the next
        typed character will appear (placeholder starts at the
        same text_x). An empty prefix measures 0 -- the fallback
        font renders "" as a space, which used to push the
        initial caret one space right of the placeholder."""
        prefix = app.search[:app.search_caret]
        if not prefix:
            return text_x
        return text_x + self.font(19).render(
            prefix, True, TEXT).get_width()

    def _draw_bg_panel(self, surf, bg_path, rect):
        """Song background image behind the title panel, cover-
        cropped, with a light overlay so text stays readable."""
        cache = getattr(self, "_bg_cache", None)
        if cache is None:
            cache = self._bg_cache = {}
        key = (bg_path if isinstance(bg_path, str) else id(bg_path), rect.width, rect.height)
        img = cache.get(key)
        if img is None:
            try:
                import io
                src = io.BytesIO(bg_path) if isinstance(
                    bg_path, (bytes, bytearray)) else bg_path
                raw = self._convert(pygame.image.load(src))
            except Exception:
                raw = False
            if raw:
                scale = min(rect.width / raw.get_width(),
                            rect.height / raw.get_height())
                scaled = pygame.transform.smoothscale(
                    raw, (int(raw.get_width() * scale) + 1,
                          int(raw.get_height() * scale) + 1))
                img = scaled
            else:
                img = False
            if len(cache) > 24:
                cache.clear()
            cache[key] = img
        if img:
            # equal white margin on top/bottom/right: rect is
            # already inset by the margin, so shift left by the
            # extra vertical centering space
            extra = (rect.height - img.get_height()) // 2
            surf.blit(img, (rect.right - img.get_width() - extra,
                            rect.y + extra))

    def _ac_badge(self, surf, grade_cx, grade_top, rank_size):
        # iPhone-notification style red badge; one proportion
        # everywhere: diameter 0.30x rank size, center offset
        # (+0.27, +0.39) x rank size from grade center/top,
        # overlapping the grade's top-right corner.
        r = max(3, round(rank_size * 0.15))
        cx = round(grade_cx + rank_size * 0.27)
        cy = round(grade_top + rank_size * 0.39)
        # one cached sprite at device scale (white ring, red
        # disc and AC label together): as separate circles +
        # text through ScaledSurf, the ring thickness varied
        # by a device pixel as the select tile slid at some
        # scales and the ring vanished entirely at k=0.5
        # (filled-circle radius was also double-scaled by
        # _scaled_draw, fixed there).
        k = getattr(self, "ui_scale", 1.0)
        cache = getattr(self, "_ac_badge_cache", None)
        if cache is None:
            cache = self._ac_badge_cache = {}
        key = (rank_size, round(k, 3))
        spr = cache.get(key)
        if spr is None:
            red_r = max(1, round(r * k))
            white_r = max(red_r + 1, round((r + 2) * k))
            d = white_r * 2
            spr = pygame.Surface((d, d), pygame.SRCALPHA)
            pygame.draw.circle(spr, (255, 255, 255),
                               (d / 2, d / 2), white_r)
            pygame.draw.circle(spr, (255, 59, 48),
                               (d / 2, d / 2), red_r)
            if r >= 8:
                img = self.font(max(9, int(r * 0.9)), True).render(
                    "AC", True, (255, 255, 255))
                raw = img.surf if isinstance(img, ScaledImg) else img
                spr.blit(raw, ((d - raw.get_width()) // 2,
                               round((r + 2 - r * 0.68) * k)))
            if len(cache) > 32:
                cache.clear()
            cache[key] = spr
        if isinstance(surf, ScaledSurf):
            surf.blit(ScaledImg(spr, k),
                      ((round(cx * k) - spr.get_width() // 2) / k,
                       (round(cy * k) - spr.get_height() // 2) / k))
        else:
            surf.blit(spr, (cx - (r + 2), cy - (r + 2)))

    def _draw_loading(self, surf, app):
        w, h = surf.get_size()
        self._app_bg(surf, accent=CANDY_CYAN)
        title = app.detail["title"] if app.detail else ""
        self._text(surf, title, w // 2, 150, 34, TEXT, True,
                   w - 80, "center")
        stage, frac = app.load_status()
        # countdown starts only once the gameplay screen is up;
        # while loading, just show Loading + progress
        dots = "." * (1 + int(time.perf_counter() * 3) % 3)
        self._text(surf, f"Loading{dots}", w // 2, 280, 44,
                   TEXT, True, align="center")
        # progress bar with animated sheen (never looks frozen)
        bx, bw, by = w // 2 - 260, 520, 470
        pygame.draw.rect(surf, (224, 233, 238), (bx, by, bw, 18),
                         border_radius=9)
        fill = int(bw * max(0.02, min(1.0, frac)))
        pygame.draw.rect(surf, CANDY_CYAN, (bx, by, fill, 18),
                         border_radius=9)
        if fill > 40:
            # constant-speed sweep across the whole bar, clipped
            # to the filled part: modulo-fill made the sheen jump
            # whenever progress updated
            sweep = (time.perf_counter() * 300) % (bw + 72) - 36
            sx = bx + sweep
            x0 = max(bx, sx)
            x1 = min(bx + fill, sx + 36)
            if x1 - x0 >= 4:
                pygame.draw.rect(surf, (255, 255, 255),
                                 (round(x0), by + 3,
                                  round(x1 - x0), 5),
                                 border_radius=3)
        self._text(surf, f"{stage} · {int(frac * 100)}%",
                   w // 2, by + 30, 18, DIM, align="center")
        self._text(surf, "Esc cancels", w // 2, by + 62, 16, DIM,
                   align="center")

    def _draw_empty(self, surf):
        w, h = surf.get_size()
        lines = [
            ("BublCan Player", 40, True, TEXT),
            ("Run from the command line: python player.py song.vos", 20, False, DIM),
        ]
        y = h // 2 - 90
        for text, size, bold, color in lines:
            text = self._fit(text, size, bold, w - 48)
            img = self.font(size, bold).render(text, True, color)
            surf.blit(img, ((w - img.get_width()) // 2, y))
            y += size + 26


_scaled_cache = {}


def content_transform(win_size, scale):
    """(k, x, y, w, h): 1080x720 content fitted proportionally
    into any window size/ratio, times content_scale, centered."""
    scale = library.clamp_content_scale(scale)
    k = min(win_size[0] / 1080, win_size[1] / 720) * scale
    w, h = round(1080 * k), round(720 * k)
    return k, (win_size[0] - w) // 2, (win_size[1] - h) // 2, w, h


def present_content(dst, src, scale, renderer=None):
    """Background fills the whole window at native resolution;
    the 1080x720 UI components scale proportionally (any ratio,
    4K included) and center, shrunk further by content_scale."""
    k, x, y, w, h = content_transform(dst.get_size(), scale)
    if renderer is not None:
        kind, accent = getattr(renderer, "present_bg",
                               ("app", (96, 176, 224)))
        if kind == "game":
            dst.blit(renderer._background(*dst.get_size()), (0, 0))
        else:
            renderer._app_bg(dst, accent=accent, glass=False)
            renderer._draw_bg_animation(dst)
    else:
        dst.fill(BG)
    if (w, h) == src.get_size():
        dst.blit(src, (x, y))
    else:
        dest = _scaled_cache.get((w, h))
        if dest is None:
            _scaled_cache.clear()
            dest = pygame.Surface((w, h))
            _scaled_cache[(w, h)] = dest
        pygame.transform.smoothscale(src, (w, h), dest)
        dst.blit(dest, (x, y))
    return (x, y, w, h)


def _physical_mouse_pos():
    """Cursor position in actual window pixels (global mouse
    minus window position), or None if unavailable. Ground
    truth for resolve_mouse_logical: SCALED event.pos is
    supposed to be logical already, but after manual resize /
    fullscreen on Windows it can arrive in window pixels,
    which shifted clicks below the cursor."""
    try:
        gx, gy = pygame.mouse.get_pos(desktop=True)
        wx, wy = pygame.display.get_window_position()
        return (gx - wx, gy - wy)
    except Exception:
        return None


def _mouse_content_pos(pos, scale):
    """Event/get_pos mouse coords -> UI content coords,
    accounting actual window size vs logical canvas vs
    content_scale (see library.resolve_mouse_logical)."""
    try:
        # surface size (what draw_frame uses), not window size:
        # on Windows DPI scaling they can differ, which shifted
        # clicks vertically
        surf = pygame.display.get_surface()
        window_size = surf.get_size() if surf else None
    except Exception:
        window_size = None
    try:
        mouse_pos = pygame.mouse.get_pos()
    except Exception:
        mouse_pos = None
    if window_size:
        k, x, y, _w, _h = content_transform(window_size, scale)
        return ((pos[0] - x) / k, (pos[1] - y) / k)
    return pos


def _disable_ime():
    """Detach the IME from the game window (Windows).

    IME state is per-window on Windows: the console being in English
    mode does not carry over, and a fresh GUI window defaults back to
    the Chinese IME, which then swallows letter keys.  Associating a
    NULL IME context makes the window receive raw key events.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        hwnd = pygame.display.get_wm_info().get("window")
        if hwnd:
            ctypes.windll.imm32.ImmAssociateContext(hwnd, None)
    except Exception:
        pass




# ------------------------------------------------------------ app shell
def _key_code(name):
    try:
        return pygame.key.key_code(name)
    except Exception:
        return None


def _key_label(name):
    return {"space": "SPC", "escape": "Esc", "up": "Up", "down": "Down",
            "left": "Left", "right": "Right"}.get(name, name.upper())



# ------------------------------------------------- select-screen UX
# Three focus areas on the select screen, Tab cycles in this order.
SELECT_FOCUS_ORDER = ("folders", "search", "list")
FOCUS_FRAME = (40, 150, 255)     # sky-blue focus frame


def next_select_focus(current, step=1):
    """Next focus area in Tab order (wraps; unknown -> song list)."""
    if current not in SELECT_FOCUS_ORDER:
        return "list"
    i = SELECT_FOCUS_ORDER.index(current)
    return SELECT_FOCUS_ORDER[(i + step) % len(SELECT_FOCUS_ORDER)]


def hold_max_rate(count):
    """Top hold-scroll rate (items/sec) for a list of `count` items.

    Scales with list size so huge libraries stay traversable:
    clamp(count / 8, 42, 900) -- 7000 songs -> 875/sec (full
    traversal ~8 s at top speed), small lists keep 42/sec.
    """
    return max(42.0, min(900.0, (count or 0) / 8.0))


def hold_repeat_rate(elapsed, count=0):
    """Items/sec while holding Up/Down, as a function of hold time.

    Pure function (unit-tested): no repeat during the initial
    0.35 s (a tap is exactly one step), then a smoothstep ramp
    from 6 to hold_max_rate(count). Ramp takes 1.4 s for small
    lists, stretching to ~2.5 s for huge ones so the fast end
    stays controllable.
    """
    if elapsed < 0.35:
        return 0.0
    top = hold_max_rate(count)
    ramp = 1.4 + 1.1 * (top - 42.0) / (900.0 - 42.0)
    t = min(1.0, (elapsed - 0.35) / ramp)
    smooth = t * t * (3.0 - 2.0 * t)
    return 6.0 + (top - 6.0) * smooth


def page_jump(count):
    """PageUp/PageDown step: 10% of the list, clamped 10..100."""
    return max(10, min(100, (count or 0) // 10))


def spring_step(pos, vel, target, dt, stiffness=170.0, damping=24.0):
    """One semi-implicit spring step for list scroll animation.

    Slightly under-damped for a soft settle; snaps when close.
    Pure function (unit-tested for convergence).
    """
    if dt <= 0:
        return pos, vel
    dt = min(dt, 0.05)
    accel = stiffness * (target - pos) - damping * vel
    vel += accel * dt
    pos += vel * dt
    if abs(target - pos) < 0.0015 and abs(vel) < 0.02:
        return float(target), 0.0
    return pos, vel

def _open_folder_dialog():
    if sys.platform == "darwin":
        # tkinter in the bundled Python crashes on macOS; use the
        # native folder chooser via osascript instead
        try:
            import subprocess
            out = subprocess.run(
                ["osascript", "-e",
                 'POSIX path of (choose folder with prompt '
                 '"Choose library folder")'],
                capture_output=True, text=True, timeout=300)
            path = out.stdout.strip()
            return path or None
        except Exception:
            return None
    try:
        import tkinter
        from tkinter import filedialog
        root = tkinter.Tk()
        root.withdraw()
        path = filedialog.askdirectory(title="Choose library folder")
        root.destroy()
        return path or None
    except Exception:
        return None

