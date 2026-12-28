"""Headless smoke tests: SDL dummy drivers + silent clock engine."""
import os, sys, tempfile, time
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

os.environ.setdefault(
    "VOS_PRACTICE_STATS",
    os.path.join(tempfile.mkdtemp(), "practice_stats.json"))
os.environ.setdefault(
    "VOS_LAST_REPLAY",
    os.path.join(tempfile.mkdtemp(), "last_replay.json"))
import pygame
pygame.init()
screen = pygame.display.set_mode((1280, 800))

import practice
from player import Game, ClockEngine, Renderer
from voschart import decode_text, load_chart, quick_metadata, \
    set_text_encoding

FILES = os.environ.get(
    "VOS_SAMPLES",
    os.path.normpath(os.path.join(os.path.dirname(__file__),
                                  "..", "..", "user", "files")))

# 1) parse every sample (4198 is genuinely truncated)
import glob
ok = 0
for path in sorted(glob.glob(f"{FILES}/*.vos")):
    try:
        c = load_chart(path)
        assert c.user_notes and all(0 <= n.lane <= 6 for n in c.user_notes)
        assert c.duration > 0
        ok += 1
    except ValueError as e:
        assert "truncated" in str(e), (path, e)
print(f"parse: {ok} charts ok")

# 1a) legacy title decoding: score lenient candidates so one stray
# byte cannot make an otherwise-correct EUC-KR title lose to clean
# Big5 mojibake (7225-style; synthetic bytes, no user file needed)
_stray_title = (
    "も～っとおジャ魔女どれみ(못~토 오자마녀 도레미) 3"
    .encode("euc_kr") + b"\xb1MAHO" + "堂".encode("euc_kr"))
assert decode_text(_stray_title) == \
    "も～っとおジャ魔女どれみ(못~토 오자마녀 도레미) 3MAHO堂"
assert "\ufffd" not in decode_text(_stray_title)
# known Korean / mixed-script samples keep their titles
assert quick_metadata(f"{FILES}/6033.vos")["title"] == \
    "少女綺想曲 - Dream Battle (For kenta♡Vinkha)"
assert quick_metadata(f"{FILES}/3363.vos")["title"] == \
    "1 아틀란티스소녀_보아_(edit)"
assert quick_metadata(f"{FILES}/7725.vos")["artist"] == \
    "주걸륜(周杰倫)"
# a Chinese GBK title still wins over the other legacy candidates
assert decode_text("烟花易冷".encode("gbk")) == "烟花易冷"
# --encoding force still overrides scoring (and drops stray bytes)
try:
    set_text_encoding("gbk")
    assert decode_text("烟花易冷".encode("gbk")) == "烟花易冷"
    set_text_encoding("euc_kr")
    assert decode_text(_stray_title).endswith("3MAHO堂")
finally:
    set_text_encoding(None)
print("legacy title decoding ok")

# 2) game flow on 7725: perfect-play every user note
game = Game(ClockEngine(), has_audio=False)
game.load(f"{FILES}/7725.vos")
assert game.mode == "play" and game.playing
for ns in list(game.note_states):
    game.held.add(ns.note.lane)
    game.engine.seek(ns.note.t / game.speed)
    game.press_lane(ns.note.lane)
game.engine.seek(game.chart.duration / game.speed + 1)
game.update()
playable = sum(1 for ns in game.note_states if ns.state != "covered")
from player import is_hold_note as _ihn
holds_playable = sum(1 for ns in game.note_states
                     if ns.state != "covered" and _ihn(ns.note))
print("perfect play counts:", game.counts, "combo", game.max_combo)
# heads all PERFECT; tails held through -> BAD each (overhold)
assert game.counts["PERFECT"] == playable
assert game.counts["BAD"] == holds_playable
assert game.counts["MISS"] == 0
# hold head+tail both judged: total = notes + holds, accuracy
# never exceeds 1 and results accuracy == final in-play accuracy
assert game.total_notes == playable + holds_playable
assert sum(game.counts.values()) == game.total_notes
assert game.accuracy() <= 1.0
assert abs(game.result["accuracy"] - game.accuracy()) < 1e-4  # entry rounds to 4dp

# 3) miss sweep: restart, jump to end, everything misses
game.restart()
game.engine.seek(game.chart.duration / game.speed + 1)
game.update()
print("miss-all counts:", game.counts, "mode", game.mode)
# missed hold head counts head+tail: MISS == total judged count
assert game.counts["MISS"] == game.total_notes == playable + holds_playable
assert abs(game.result["accuracy"] - game.accuracy()) < 1e-4  # entry rounds to 4dp
assert game.mode == "results"

# 4) BPM change keeps musical position, re-renders shorter buffer
game.load(f"{FILES}/7725.vos")
game.engine.seek(5.0)
game.set_speed(0.8)
assert abs(game.pos - 5.0) < 0.05, game.pos
assert game.engine.duration > 15.4 / 0.8
print(f"speed change ok, buffer {game.engine.duration:.1f}s at 80%")

# 5) learning mode: sections, weak detection, loop wrap records stats
game.load(f"{FILES}/6033.vos")
game.stats = {}
playable = game.playable_sections()
print(f"6033 sections: {len(game.sections)} playable {len(playable)}")
assert len(playable) >= 10
section = playable[3]
game.start_section_loop(section)
# play the section badly: hit nothing, run past loop end
start, end = game._loop_bounds_musical(section)
game.engine.seek(end / game.speed + 0.01)
game.update()   # triggers wrap handling via loop_count
game.update()
acc = practice.section_accuracy(game.stats, game.chart.song_key, section.idx)
print(f"section {section.idx} accuracy after silent loop: {acc}")
assert acc == 0.0
weak = practice.weak_sections(game.stats, game.chart.song_key, game.sections)
assert weak and weak[0].idx == section.idx
# stats persistence roundtrip
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "stats.json")
    practice.save_stats(game.stats, p)
    assert practice.load_stats(p) == game.stats
print("learning mode ok")

# 6) rendering: play / learning / results / empty overlays, dummy surface
renderer = Renderer()
game.enter_learning()
renderer.draw(screen, game, 144, 144)
game.exit_learning()
for _ in range(30):
    game.update()
    renderer.draw(screen, game, 144, 144)
game.mode = "results"
renderer.draw(screen, game, 144, 144)
empty = Game(ClockEngine(), has_audio=False)
renderer.draw(screen, empty, 60, None)
pygame.display.flip()
print("render ok")
print("ALL SMOKE TESTS PASSED")

# 7) long-note hold: complete when held, BAD when released early
game.load(f"{FILES}/6033.vos")
from player import is_hold_note
holds = [ns for ns in game.note_states if is_hold_note(ns.note) and ns.note.dur > 0.5]
print(f"6033 hold notes: {len(holds)}")
assert holds
ns = holds[0]
game.held.add(ns.note.lane)
game.engine.seek(ns.note.t / game.speed)
game.press_lane(ns.note.lane)
assert ns.state == "holding", ns.state
game.engine.seek((ns.note.t + ns.note.dur) / game.speed)
game.key_up(ns.note.lane)          # release exactly at tail
assert ns.state == "hit", ns.state
assert game.last_judgment[0] == "PERFECT", game.last_judgment
game.held.clear()
game.load(f"{FILES}/6033.vos")
holds = [ns for ns in game.note_states
         if is_hold_note(ns.note) and ns.note.dur > 0.5]
ns2 = holds[0]
game.held.add(ns2.note.lane)
game.engine.seek(ns2.note.t / game.speed)
game.press_lane(ns2.note.lane)
assert ns2.state == "holding"
game.engine.seek((ns2.note.t + 0.05) / game.speed)
game.key_up(ns2.note.lane)         # release way before tail
assert ns2.state == "broken", ns2.state
assert game.last_judgment[0] == "BAD", game.last_judgment
assert game.counts["BAD"] == 1 and game.counts["MISS"] == 0
# broken hold stays visible (faded lane color), falling through
# the judgment line under the keys, for its remaining length;
# re-pressing during it must not revive it or spawn bubbles
game.engine.seek((ns2.note.t + ns2.note.dur * 0.5) / game.speed)
game.events.clear()
counts_before = dict(game.counts)
game.held.add(ns2.note.lane)
game.press_lane(ns2.note.lane)
assert ns2.state == "broken" and game.counts == counts_before
assert game.events == [], game.events   # no hit event -> no bubble
renderer._hold_bubbles = []
renderer.draw(screen, game, 120, 240)
assert renderer._hold_bubbles == []     # not holding -> no risers
_x0, _lw, _jy = renderer._lane_geometry(1280, 800)
_cx = _x0 + ns2.note.lane * _lw + _lw // 2
# remaining column: lane-color pixel just above judgment line
from player import LANE_COLORS as _LC
_dim = tuple(int(c * 0.55 + 18) for c in _LC[ns2.note.lane])
_samples = [screen.get_at((_cx, _jy - dy))[:3]
            for dy in (24, 40, 56, 72)]
assert any(all(abs(px[i] - _dim[i]) <= 2 for i in range(3))
           for px in _samples), (_samples, _dim)
game.held.clear()
# missed hold head (never pressed): same as broken -- remaining
# length stays visible faded, re-press does not revive
game.load(f"{FILES}/6033.vos")
holds = [ns for ns in game.note_states
         if is_hold_note(ns.note) and ns.note.dur > 0.5]
ns4 = holds[0]
game.engine.seek((ns4.note.t + ns4.note.dur * 0.5) / game.speed)
game.update()                       # miss sweep marks the head
assert ns4.state == "missed", ns4.state
game.events.clear()
counts_before = dict(game.counts)
game.held.add(ns4.note.lane)
game.press_lane(ns4.note.lane)
assert ns4.state == "missed" and game.counts == counts_before
assert game.events == [], game.events
renderer._hold_bubbles = []
renderer.draw(screen, game, 120, 240)
assert renderer._hold_bubbles == []
_samples = [screen.get_at((_cx, _jy - dy))[:3]
            for dy in (24, 40, 56, 72)]
assert any(all(abs(px[i] - _dim[i]) <= 2 for i in range(3))
           for px in _samples), (_samples, _dim)
game.held.clear()
print("missed hold visible ok")
# regression: hold longer than 4 s must not vanish at head+4 s.
# The draw window used to reach back a fixed 4 s from pos, so
# 2226's 12 s hold disappeared mid-hold (state still "holding");
# same for broken/missed remaining columns.
game.load(f"{FILES}/2226.vos")
_long = max((n for n in game.note_states if is_hold_note(n.note)),
            key=lambda n: n.note.dur)
assert _long.note.dur > 8, _long.note.dur
game.held.add(_long.note.lane)
game.engine.seek(_long.note.t / game.speed)
game.press_lane(_long.note.lane)
assert _long.state == "holding", _long.state
_lcx = _x0 + _long.note.lane * _lw + _lw // 2
_lcol = _LC[_long.note.lane]
for _dt in (4.1, 8.0, _long.note.dur - 0.5):
    game.engine.seek((_long.note.t + _dt) / game.speed)
    game.update()
    renderer.draw(screen, game, 120, 240)
    assert _long.state == "holding", (_dt, _long.state)
    _samples = [screen.get_at((_lcx, _jy - dy))[:3]
                for dy in (24, 40, 56, 72, 120)]
    assert any(all(abs(px[i] - _lcol[i]) <= 48 for i in range(3))
               for px in _samples), (_dt, _samples, _lcol)
# break it late: remaining column also stays past head+4 s
game.engine.seek((_long.note.t + 5.0) / game.speed)
game.key_up(_long.note.lane)
assert _long.state == "broken", _long.state
game.engine.seek((_long.note.t + 9.0) / game.speed)
game.update()
renderer.draw(screen, game, 120, 240)
_ldim = tuple(int(c * 0.55 + 18) for c in _lcol)
_samples = [screen.get_at((_lcx, _jy - dy))[:3]
            for dy in (24, 40, 56, 72)]
assert any(all(abs(px[i] - _ldim[i]) <= 2 for i in range(3))
           for px in _samples), (_samples, _ldim)
game.held.clear()
print("long hold (>4s) stays visible ok")
# keys are the topmost field layer and hold bodies clip at the
# judgment line: mid-hold, the pixel below the line in the held
# lane is the key cap's own pixel, not the hold column
game.load(f"{FILES}/2226.vos")
_long = max((n for n in game.note_states if is_hold_note(n.note)),
            key=lambda n: n.note.dur)
game.held.add(_long.note.lane)
game.engine.seek(_long.note.t / game.speed)
game.press_lane(_long.note.lane)
assert _long.state == "holding"
game.engine.seek((_long.note.t + 2.0) / game.speed)
game.update()
renderer._effects = []
renderer._ghosts = []
renderer.draw(screen, game, 120, 240)
_cap = renderer._key_cap(_long.note.lane, True, _lw, 46)
# cap top = judge_y+16+5 (held press-down); sample 12px in,
# off-center to avoid the key label glyph
_sx = _x0 + _long.note.lane * _lw + 3 + 8
_sy = _jy + 21 + 12
assert screen.get_at((_sx, _sy))[:3] == _cap.get_at((8, 12))[:3], (
    screen.get_at((_sx, _sy)), _cap.get_at((8, 12)))
# holding hold does not appear below the line (gap between
# line and cap is lane background, not hold color)
_gap = screen.get_at((_lcx, _jy + 8))[:3]
assert all(abs(_gap[i] - _lcol[i]) > 12 for i in range(3)), _gap
game.held.clear()
print("keys topmost / hold clipped at line ok")
# broken hold falls THROUGH the line (faded, visible in the gap
# below it) but slides under the key cap (cap pixel on top)
game.load(f"{FILES}/2226.vos")
_long = max((n for n in game.note_states if is_hold_note(n.note)),
            key=lambda n: n.note.dur)
game.held.add(_long.note.lane)
game.engine.seek(_long.note.t / game.speed)
game.press_lane(_long.note.lane)
game.engine.seek((_long.note.t + 0.5) / game.speed)
game.key_up(_long.note.lane)
assert _long.state == "broken"
game.held.clear()
game.engine.seek((_long.note.t + 2.0) / game.speed)
game.update()
renderer._effects = []
renderer._ghosts = []
renderer.draw(screen, game, 120, 240)
_ldim = tuple(int(c * 0.55 + 18) for c in _LC[_long.note.lane])
_below = screen.get_at((_lcx, _jy + 13))[:3]
assert all(abs(_below[i] - _ldim[i]) <= 2 for i in range(3)), (
    _below, _ldim)
_cap = renderer._key_cap(_long.note.lane, False, _lw, 46)
_sx = _x0 + _long.note.lane * _lw + 3 + 8
_sy = _jy + 16 + 12
assert screen.get_at((_sx, _sy))[:3] == _cap.get_at((8, 12))[:3], (
    screen.get_at((_sx, _sy)), _cap.get_at((8, 12)))
print("broken hold through line under keys ok")
# key cap label follows rebinding (cache key includes the label)
import common as _common
_cap_a = renderer._key_cap(0, False, _lw, 46)
_old_label = _common.LANE_LABELS[0]
_common.LANE_LABELS[0] = "Z"
_cap_b = renderer._key_cap(0, False, _lw, 46)
_common.LANE_LABELS[0] = _old_label
_sa = _cap_a.surf if hasattr(_cap_a, "surf") else _cap_a
_sb = _cap_b.surf if hasattr(_cap_b, "surf") else _cap_b
assert pygame.image.tostring(_sa, "RGBA") != \
    pygame.image.tostring(_sb, "RGBA")
print("key cap rebind label ok")
# tap notes span the full lane width (1px inset, 2px seam)
assert renderer._note_img(0, "live", _lw - 2).get_width() == _lw - 2
# legacy persisted counts: BREAK folds into BAD, missing keys fill 0
import library as _lib
assert _lib.normalize_counts({"PERFECT": 3, "BREAK": 2}) == {
    "PERFECT": 3, "GREAT": 0, "GOOD": 0, "MISS": 0, "BAD": 2}
assert _lib.make_score_entry(
    {"PERFECT": 8, "BREAK": 2}, 10, 8, 1.0, 1.0)["counts"]["BAD"] == 2
# overhold: release after tail + window grades BAD
game = Game()
game.load(f"{FILES}/6033.vos")
ns3 = next(n for n in game.note_states
           if is_hold_note(n.note) and n.note.dur > 0.5)
game.held.add(ns3.note.lane)
game.engine.seek(ns3.note.t / game.speed)
game.press_lane(ns3.note.lane)
assert ns3.state == "holding"
game.engine.seek((ns3.note.t + ns3.note.dur + 1.0) / game.speed)
game.key_up(ns3.note.lane)
assert ns3.state == "broken" and game.last_judgment[0] == "BAD", \
    (ns3.state, game.last_judgment)
print("hold late-release regression ok")
print("hold complete/BAD ok")

# natural finish flushes pending/holding so accuracy does not jump:
# judged == total_notes and results acc == final in-play acc
game = Game()
game.load(f"{FILES}/6033.vos")
res = game.finish_run(early=False)   # everything still pending
assert sum(game.counts.values()) == game.total_notes
assert game.counts["MISS"] == game.total_notes
assert res["accuracy"] == game.accuracy() == 0.0
game = Game()
game.load(f"{FILES}/6033.vos")
ns5 = next(n for n in game.note_states
           if is_hold_note(n.note) and n.note.dur > 0.5)
game.held.add(ns5.note.lane)
game.engine.seek(ns5.note.t / game.speed)
game.press_lane(ns5.note.lane)
assert ns5.state == "holding"
res = game.finish_run(early=False)   # held to end: tail resolves
assert ns5.state == "broken" and game.counts["BAD"] >= 1
assert sum(game.counts.values()) == game.total_notes
assert abs(res["accuracy"] - game.accuracy()) < 1e-4
game.held.clear()
# early end keeps the penalty: unjudged notes score 0
game = Game()
game.load(f"{FILES}/6033.vos")
res = game.finish_run(early=True)
assert sum(game.counts.values()) == 0 < game.total_notes
assert res["accuracy"] == 0.0 and res["early"]
print("finish flush / accuracy continuity ok")
# completion = judged/total: Esc in the tail after last note -> 1.0 + AC;
# mid-song Esc -> <1, no AC
game = Game(); game.load(f"{FILES}/6033.vos")
game.counts["PERFECT"] = game.total_notes
res = game.finish_run(early=True)
assert res["completion"] == 1.0 and _lib.is_all_combo(res), res
game = Game(); game.load(f"{FILES}/6033.vos")
game.counts["PERFECT"] = game.total_notes // 2
res = game.finish_run(early=True)
assert 0 < res["completion"] < 1.0 and not _lib.is_all_combo(res), res
print("completion judged/total + tail AC ok")

# 8) covered notes: same-lane notes inside holds are filtered
c = load_chart(f"{FILES}/6033.vos")
covered = [n for n in c.user_notes if n.covered]
print(f"6033 covered notes: {len(covered)}")
assert len(covered) == 80
game.load(f"{FILES}/6033.vos")
assert all(ns.state == "covered" for ns in game.note_states
           if ns.note.covered)
assert sum(s.user_count for s in game.sections) == \
    len(c.user_notes) - len(covered)
print("covered filtering ok")
# near-tail regression: head in last 80ms before tail is covered;
# heads within a 32nd (96tt) after the tail are covered too, a
# full 32nd or more after the tail stays playable
from voschart import Note as _Note, Chart as _Chart, TempoMap as _TM, \
    _mark_covered as _mc
def _mk(tt, dur_tt, lane=0, long=False):
    n = _Note(tt=tt, dur_tt=dur_tt, pitch=60, channel=0, program=0,
              vol=100, lane=lane, is_user=True, is_long=long)
    n.t = tt / 768 * 0.5          # 120 BPM: quarter = 0.5s
    n.dur = dur_tt / 768 * 0.5
    return n
_hold = _mk(0, 1536, long=True)            # tail tt=1536, t=1.0s
_leak = _mk(1536 - 46, 96)                 # 30ms before tail
_gap0 = _mk(1536, 96)                      # exactly on tail
_gap50 = _mk(1536 + 50, 96)                # 50tt after tail
_gap95 = _mk(1536 + 95, 96)                # 95tt after tail
_gap96 = _mk(1536 + 96, 96)                # exactly a 32nd after
_gap150 = _mk(1536 + 150, 96)              # beyond a 32nd
_other = _mk(1536 + 50, 96, lane=1)        # other lane, close after
_ch = _Chart("t", "a", 1, 2,
             [_hold, _leak, _gap0, _gap50, _gap95, _gap96, _gap150,
              _other],
             _TM.from_events([(0, 500000)]), 2.0)
_mc(_ch)
assert _leak.covered and _gap0.covered and _gap50.covered \
    and _gap95.covered
assert not _gap96.covered and not _gap150.covered \
    and not _other.covered
# a hold starting within 96tt after the tail is itself covered and
# does not cover notes inside it (no chain extension)
_hold2 = _mk(0, 1536, long=True)
_inner_hold = _mk(1536 + 48, 1536, long=True)   # covered by _hold2
_inside_inner = _mk(1536 + 48 + 768, 96)        # inside _inner_hold
_ch2 = _Chart("t", "a", 1, 2, [_hold2, _inner_hold, _inside_inner],
              _TM.from_events([(0, 500000)]), 3.0)
_mc(_ch2)
assert _inner_hold.covered and not _inside_inner.covered
print("covered near-tail regression ok")

# 9) keysound: clips pre-rendered, hit plays voice, miss uh-oh, toggle
class FakeEngine(ClockEngine):
    def __init__(self):
        super().__init__()
        self.voices = {}
        self.sfx = []
    def play_voice(self, buf, vid):
        self.voices[vid] = buf
    def stop_voice(self, vid):
        self.voices.pop(vid, None)
    def clear_voices(self):
        self.voices.clear()
    def play_sfx(self, buf):
        self.sfx.append(buf)

from player import ClockEngine
fake = FakeEngine()
game = Game(fake)
game.load(f"{FILES}/6033.vos")
assert game.keysound and game._clips, "keysound clips missing"
ns = next(n for n in game.note_states if n.state == "pending")
game.held.add(ns.note.lane)
fake.seek(ns.note.t / game.speed)
game.press_lane(ns.note.lane)
assert fake.voices, "hit did not trigger keysound voice"
if ns.state == "holding":
    game.key_up(ns.note.lane)
    assert not fake.voices, "hold release did not stop voice"
# miss -> uh-oh on one fixed voice (retrigger, never stacked copies
# of the 0.53 s wav), throttled across MISS and BAD alike
game2 = Game(FakeEngine())
game2.load(f"{FILES}/7725.vos")
game2.engine.seek(30.0)
game2.combo = 60   # uh oh only when a 50+ combo breaks
game2.update()
assert "uh_oh" in game2.engine.voices, "miss did not play uh-oh"
assert not game2.engine.sfx, "uh-oh must not stack via play_sfx"
# immediate retrigger is throttled; after the window it restarts
# the same single voice
game2.engine.voices.clear()
game2._play_miss_sound(60)
assert "uh_oh" not in game2.engine.voices, "miss sound not throttled"
game2._last_thud = 0.0
game2._play_miss_sound(60)
assert list(game2.engine.voices) == ["uh_oh"]
# below 50 combo: no uh oh
game2.engine.voices.clear()
game2._last_thud = 0.0
game2._play_miss_sound(49)
assert "uh_oh" not in game2.engine.voices
# keysound off + hitsound on: miss feedback is the click, and
# BAD goes through the same path (was silent before)
game2.keysound = False
game2.hitsound = True
game2._last_thud = 0.0
game2._play_miss_sound()
assert game2.engine.sfx, "hitsound-only miss click missing"
# uh-oh buffer is the synthesized glide (0.28 s), no wav shipped
import synth as _synth
assert abs(len(_synth.make_miss_sound()) / 48000 - 0.28) < 0.01
# toggle off -> backing includes user notes, no crash
game.toggle_keysound()
assert not game.keysound
game.toggle_keysound()
assert game.keysound
print("keysound ok")

# 9b) empty press: sounds (nearest lane note borrowed), no judgment
_ge = Game(FakeEngine())
_ge.load(f"{FILES}/6033.vos")
_ge.mode = "play"
_ns = next(n for n in _ge.note_states if n.state == "pending")
# press 2 s before the note: outside judge window, inside borrow range
_ge.engine.seek(max(0.0, (_ns.note.t - 2.0) / _ge.speed))
_counts_before = dict(_ge.counts)
_ge.press_lane(_ns.note.lane)
_empty = [v for k, v in _ge.engine.voices.items()
          if isinstance(k, tuple) and k[0] == "empty"]
assert _empty, "empty press did not play keysound"
assert _ge.counts == _counts_before and _ge.combo == 0, \
    "empty press must not judge"
assert len(_empty[0]) <= int(0.6 * 48000), "empty clip not truncated"
# judged press: exactly its own voice, no empty voice added
_ge.engine.voices.clear()
_ge.engine.seek(_ns.note.t / _ge.speed)
_ge.press_lane(_ns.note.lane)
assert _ge.engine.voices and not any(
    isinstance(k, tuple) and k[0] == "empty"
    for k in _ge.engine.voices), "judged press double-sounded"
# keysound off: empty press silent
_ge.keysound = False
_ge.engine.voices.clear()
_ge.engine.seek(max(0.0, (_ns.note.t - 2.0) / _ge.speed))
_ge.press_lane(_ns.note.lane)
assert not _ge.engine.voices, "empty press sounded with keysound off"
_ge.keysound = True
# cache bounded
for _i in range(200):
    _ge._cache_empty_clip(("x", _i), _empty[0])
assert len(_ge._empty_clips) <= 64, "empty clip cache unbounded"
print("empty press keysound ok")

# 10) voice mixer thread safety: main thread hammers play/stop/clear
# while a callback thread mixes (regression: "dictionary changed size
# during iteration" crash when a key was pressed mid-callback)
import threading
import numpy as np
from player import VoiceMixer
mixer = VoiceMixer()
sr = 48000
clip = np.full((sr // 2, 2), 0.25, dtype=np.float32)
errors = []
def hammer_main():
    try:
        for i in range(3000):
            mixer.play(clip, i % 40)        # over the 32-voice cap
            if i % 3 == 0:
                mixer.stop(i % 40, sr)
            if i % 500 == 499:
                mixer.clear()
    except Exception as e:                  # noqa: BLE001
        errors.append(e)
def hammer_callback():
    try:
        out = np.zeros((512, 2), dtype=np.float32)
        for _ in range(3000):
            out[:] = 0
            mixer.mix(out, 512, sr)
    except Exception as e:                  # noqa: BLE001
        errors.append(e)
threads = [threading.Thread(target=hammer_main),
           threading.Thread(target=hammer_callback)]
for t in threads:
    t.start()
for t in threads:
    t.join()
assert not errors, errors
assert len(mixer) <= VoiceMixer.MAX_VOICES
# fade-out actually removes a stopped voice within ~30 ms + a block
mixer.clear()
mixer.play(clip, 1)
out = np.zeros((512, 2), dtype=np.float32)
mixer.mix(out, 512, sr)
assert out.any() and len(mixer) == 1
mixer.stop(1, sr)
for _ in range(10):
    out[:] = 0
    mixer.mix(out, 512, sr)
assert len(mixer) == 0, "stopped voice never faded out"
# replacing a voice id does not evict an unrelated voice at the cap
mixer.clear()
for i in range(VoiceMixer.MAX_VOICES):
    mixer.play(clip, i)
mixer.play(clip, 0)
assert len(mixer) == VoiceMixer.MAX_VOICES
print("voice mixer thread-safety ok")

# 11) skipped holds (seek landing inside one) must not draw as
# full-width live columns over the square keys
game = Game(ClockEngine(), has_audio=False)
game.load(f"{FILES}/6033.vos", speed=0.5, scroll=1.5)
game.seek(43.0)
game.engine.pause()
spanning = [ns for ns in game.note_states
            if ns.state == "skipped" and is_hold_note(ns.note)
            and ns.note.t < game.pos < ns.note.t + ns.note.dur]
assert spanning, "expected skipped holds spanning the seek point"
renderer.draw(screen, game, 240, 240)
x0, lane_w, judge_y = renderer._lane_geometry(1280, 800)
for ns in spanning:
    # a point on the key cap, and one in the lane above the line:
    # neither may be the skipped-gray or a lane-colored column
    cap_px = screen.get_at((x0 + ns.note.lane * lane_w + 8,
                            judge_y + 22))[:3]
    lane_px = screen.get_at((x0 + ns.note.lane * lane_w + lane_w // 2,
                             judge_y - 200))[:3]
    assert cap_px != (58, 62, 74), (ns.note.lane, cap_px)
    assert lane_px != (58, 62, 74), (ns.note.lane, lane_px)
    assert not (lane_px[0] > 150 and lane_px[1] > 100), \
        (ns.note.lane, lane_px)
print("skipped-hold rendering ok")

# 12) app must never resize the OS window (black-screens on
# Windows): no Window.size / minimum_size fiddling in player.py
_src_text = open(os.path.join(os.path.dirname(__file__), "..",
                              "player.py"), encoding="utf-8").read()
for _bad in ("Window.size", "minimum_size", "_apply_window_size",
             "from pygame._sdl2"):
    assert _bad not in _src_text, _bad
print("no OS window resize in player.py ok")

# 12b) content scale math / clamp / migration / mouse mapping
# (window itself is never resized: that black-screens on Windows)
import library as _lib2
assert _lib2.step_content_scale(1.0, -1) == round(1 / 1.1, 4)
assert _lib2.step_content_scale(
    _lib2.step_content_scale(1.0, -1), 1) == 1.0
assert _lib2.step_content_scale(0.5, -3) == 0.5
assert _lib2.step_content_scale(1.0, 3) == 1.0   # capped at 100%
assert _lib2.clamp_content_scale("junk") == 1.0
assert _lib2.clamp_content_scale(99) == 1.0
assert _lib2.content_rect(1.0) == (0, 0, 1080, 720)
assert _lib2.content_rect(0.8) == (108, 72, 864, 576)
assert _lib2.map_content_mouse((540, 360), 1.0) == (540, 360)
_mx, _my = _lib2.map_content_mouse((540, 360), 0.8)
assert abs(_mx - 540) < 0.01 and abs(_my - 360) < 0.01, (_mx, _my)
_mx, _my = _lib2.map_content_mouse((108, 72), 0.8)
assert abs(_mx) < 0.01 and abs(_my) < 0.01
assert _lib2.map_content_mouse((10, 10), 0.8)[0] < 0  # margin: no hit
# click offset regression: drawn center must map back to the
# region center at every content scale and actual window size,
# whether event.pos arrives in logical coords (documented
# SCALED behavior) or window pixels (observed on Windows after
# resize/fullscreen: clicks landed below the cursor, so the
# search box / chips needed aiming above them)
_targets = [(776, 46), (530, 82), (228, 458), (763, 160),
            (780, 379), (540, 360), (60, 60), (1020, 680)]
_scales, _cs = [], 1.0
while _cs > 0.5:            # every content scale step
    _scales.append(round(_cs, 4))
    _cs = _lib2.step_content_scale(_cs, -1)
_scales.append(0.5)
for _win in [(1080, 720), (2160, 1440), (1350, 900), (900, 600),
             (1080, 1920), (1920, 1080), (2560, 1440),
             (800, 1280), (3840, 2160)]:
    _s, _ox, _oy = _lib2.letterbox_transform(_win)
    for _cs in _scales:
        _cx, _cy, _cw, _ch = _lib2.content_rect(_cs)
        for _tx, _ty in _targets:
            _drawn_logical = (_cx + _tx * _cs, _cy + _ty * _cs)
            _physical = (_ox + _drawn_logical[0] * _s,
                         _oy + _drawn_logical[1] * _s)
            # logical event / physical event / DPI mismatch
            # (window_size in device px, physical in points)
            for _event_pos, _phys, _win_in in (
                    (_drawn_logical, _physical, _win),
                    (_physical, _physical, _win),
                    (_drawn_logical, _drawn_logical,
                     (_win[0] * 2, _win[1] * 2))):
                _mx, _my = _lib2.map_content_mouse(
                    _event_pos, _cs, window_size=_win_in,
                    physical_pos=_phys, mouse_pos=_drawn_logical)
                assert abs(_mx - _tx) < 0.6 and abs(_my - _ty) < 0.6, \
                    (_win, _cs, _tx, _ty, _event_pos, _mx, _my)
        # letterbox/content margin click maps outside the UI
        _mx, _my = _lib2.map_content_mouse(
            (_ox + 4, _oy + 4), _cs, window_size=_win,
            physical_pos=(_ox + 4, _oy + 4))
        if _cs < 1.0:
            assert _mx < 0 and _my < 0, (_win, _cs, _mx, _my)
# stale-transform pos (matches neither space): trust cursor
_mx, _my = _lib2.map_content_mouse(
    (999, 999), 1.0, window_size=(2160, 1440),
    physical_pos=(1552, 92))
assert abs(_mx - 776) < 0.6 and abs(_my - 46) < 0.6, (_mx, _my)
print("mouse mapping window/content scale ok")
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "settings.json")
    _lib2.save_settings({"content_scale": 0.81}, p)
    assert _lib2.load_settings(p)["content_scale"] == 0.81
    _lib2.save_settings({"content_scale": 99}, p)
    assert _lib2.load_settings(p)["content_scale"] == 1.0
    # legacy window_scale migrates, capped at 100%
    _lib2.save_settings({"window_scale": 0.81}, p)
    assert _lib2.load_settings(p)["content_scale"] == 0.81
    _lib2.save_settings({"window_scale": 1.5}, p)
    assert _lib2.load_settings(p)["content_scale"] == 1.0
    _lib2.save_settings({"window_scale": 0.7,
                         "content_scale": 0.9}, p)
    assert _lib2.load_settings(p)["content_scale"] == 0.9
# present_content: 100% identity, 80% centered with BG margins
from player import present_content, BG as _BG
_src = pygame.Surface((1080, 720)); _src.fill((200, 30, 30))
_dst = pygame.Surface((1080, 720)); _dst.fill((0, 0, 0))
assert present_content(_dst, _src, 1.0) == (0, 0, 1080, 720)
assert _dst.get_at((5, 5))[:3] == (200, 30, 30)
_dst.fill((0, 0, 0))
assert present_content(_dst, _src, 0.8) == (108, 72, 864, 576)
assert _dst.get_at((5, 5))[:3] == _BG
_c = _dst.get_at((540, 360))  # smoothscale shifts ~2
assert all(abs(_c[i] - (200, 30, 30)[i]) <= 3
           for i in range(3)), _c
print("content scale math/migration/mouse/present ok")

# 13) library: index scan + incremental cache + search syntax
import json, shutil
import library
with tempfile.TemporaryDirectory() as d:
    lib = os.path.join(d, "lib")
    os.makedirs(os.path.join(lib, "sub"))
    for name in ("7725.vos", "6033.vos"):
        shutil.copy(os.path.join(FILES, name), os.path.join(lib, name))
    shutil.copy(os.path.join(FILES, "1000.vos"),
                os.path.join(lib, "sub", "1000.vos"))
    shutil.copy(os.path.join(FILES, "4198.vos"),
                os.path.join(lib, "4198.vos"))   # truncated: skipped
    idx = library.LibraryIndex(os.path.join(d, "index.json"))
    stats = idx.scan(lib)
    assert stats["indexed"] == 3 and stats["errors"] == 1, stats
    assert idx.folders() == ["", "sub"], idx.folders()
    assert len(idx.in_folder("")) == 2
    assert len(idx.in_folder("sub")) == 1
    entry = next(e for e in idx.entries.values()
                 if e["file_name"] == "6033.vos")
    # quick scan: essential fields only, detail not filled yet
    assert entry["level"] == 10 and entry["title"] and entry["artist"]  # raw 9 + 1
    assert not library.has_detail(entry)
    assert entry["bpm_main"] is None and entry["notes"] is None
    assert entry["duration"] is None and entry["density"] == []
    # bpm/notes filters do not match unfilled entries
    assert library.filter_entries([entry], "bpm>100") == []
    assert library.filter_entries([entry], "notes>100") == []
    # lazy detail fill: new dict, original untouched, persisted
    filled = idx.fill_detail(entry)
    assert filled is not entry and not library.has_detail(entry)
    assert library.has_detail(filled) and filled["notes"] > 2000
    assert len(filled["density"]) == library.DENSITY_BUCKETS
    assert 0 <= library.densest_start(filled, 8.0) <= filled["duration"]
    assert library.filter_entries([filled], "bpm>100")
    idx.flush_cache()   # detail save is debounced; flush to persist
    idx_re = library.LibraryIndex(
        os.path.join(d, "index.json")).load_cache()
    re_entry = next(e for e in idx_re.entries.values()
                    if e["file_name"] == "6033.vos")
    assert library.has_detail(re_entry), "filled detail must persist"
    # other entries stay quick-only after reload
    other = next(e for e in idx_re.entries.values()
                 if e["file_name"] == "7725.vos")
    assert not library.has_detail(other) and other["level"] == 6  # raw 5 + 1
    # incremental: rescan parses nothing new
    stats2 = idx.scan(lib)
    assert stats2["parsed"] == 0, stats2
    # cache roundtrip
    idx2 = library.LibraryIndex(os.path.join(d, "index.json")).load_cache()
    assert len(idx2.entries) == 3
    # search syntax
    entries = list(idx.entries.values())
    assert len(library.filter_entries(entries, "lv:10")) == 1
    assert len(library.filter_entries(entries, "lv:9")) == 0
    assert len(library.filter_entries(entries, "lv:6-10")) >= 2
    assert len(library.filter_entries(entries, "author:zun")) == 1
    # only 6033 has detail filled, so bpm filter matches just it
    assert len(library.filter_entries(entries, "bpm>100 lv>=10")) == 1
    assert len(library.filter_entries(entries, "dream")) == 1
    assert len(library.filter_entries(entries, "lv:99")) == 0
print("library index/search ok")
# 13a2) index caches: folders/in_folder cached per version, warm
# rescan does not rewrite the cache file, stripped cache roundtrip
with tempfile.TemporaryDirectory() as d:
    lib = os.path.join(d, "lib")
    os.makedirs(os.path.join(lib, "sub"))
    for name in ("7725.vos", "6033.vos"):
        shutil.copy(os.path.join(FILES, name), os.path.join(lib, name))
    shutil.copy(os.path.join(FILES, "1000.vos"),
                os.path.join(lib, "sub", "1000.vos"))
    cache = os.path.join(d, "index.json")
    idx = library.LibraryIndex(cache)
    idx.scan(lib)
    f1 = idx.folders()
    assert idx.folders() is f1, "folders() must be cached"
    g1 = idx.in_folder("")
    assert [e["file_name"] for e in g1] == ["6033.vos", "7725.vos"]
    g1.clear()                      # mutating the copy is safe
    assert len(idx.in_folder("")) == 2
    assert idx.by_path(os.path.join(lib, "6033.vos"))["level"] == 10
    # scan is memory-only; cache file written on exit flush
    assert not os.path.exists(cache)
    idx.flush_cache()
    # warm rescan: nothing parsed, cache file untouched
    mtime = os.stat(cache).st_mtime_ns
    stats = idx.scan(lib)
    assert stats["parsed"] == 0 and os.stat(cache).st_mtime_ns == mtime
    # stripped cache: derived fields rebuilt on load
    raw = json.load(open(cache, encoding="utf-8"))
    assert all("path" not in e and "file_name" not in e
               for e in raw["entries"].values())
    idx2 = library.LibraryIndex(cache).load_cache()
    e = idx2.by_path(os.path.join(lib, "sub", "1000.vos"))
    assert e["file_name"] == "1000.vos" and e["rel"].endswith("1000.vos")
    assert idx2.folders() == ["", "sub"]
    # mutation invalidates caches
    os.makedirs(os.path.join(lib, "deep"))
    shutil.copy(os.path.join(FILES, "699.vos"),
                os.path.join(lib, "deep", "699.vos"))
    idx.scan(lib)
    assert "deep" in idx.folders()
    assert [e["file_name"] for e in idx.in_folder("deep")] == ["699.vos"]
print("index cache perf guards ok")
# 13b) F-key function bindings: defaults, migration, custom kept
with tempfile.TemporaryDirectory() as d:
    sp = os.path.join(d, "settings.json")
    keys = library.load_settings(sp)["keys"]
    assert keys["pause"] == "f1" and keys["restart"] == "f2"
    assert keys["scroll_down"] == "f3" and keys["scroll_up"] == "f4"
    assert keys["favorite"] == "f5" and keys["random"] == "f6"
    assert keys["learning"] == "f7" and keys["keysound_toggle"] == "f8"
    assert keys["debug"] == "f9" and keys["ghost"] == "f10"
    assert keys["fullscreen"] == "f11" and keys["quit"] == "f12"
    assert keys["end_song"] == "escape"
    # old untouched defaults migrate; customized bindings are kept
    library.save_settings({"keys": {"pause": "p", "quit": "q",
                                    "scroll_up": "up",
                                    "scroll_down": "down"}}, sp)
    keys = library.load_settings(sp)["keys"]
    assert keys["pause"] == "f1" and keys["quit"] == "f12"
    assert keys["scroll_up"] == "f4" and keys["scroll_down"] == "f3"
    library.save_settings({"keys": {"pause": "x", "quit": "f5"}}, sp)
    keys = library.load_settings(sp)["keys"]
    assert keys["pause"] == "x"          # custom kept
    assert keys["quit"] == "f5"          # custom kept...
    assert keys["favorite"] == ""        # ...new default yields
print("f-key bindings ok")


# 14) settings + per-(song,speed) scroll persistence, speed formula
with tempfile.TemporaryDirectory() as d:
    sp = os.path.join(d, "settings.json")
    settings = library.load_settings(sp)
    assert settings["keys"]["quit"] == "f12"
    assert settings["keys"]["end_song"] == "escape"
    settings["keys"]["quit"] = "escape"     # must be sanitized on load
    library.save_settings(settings, sp)
    assert library.load_settings(sp)["keys"]["quit"] == "f12"
    settings = library.load_settings(sp)
    # default BPM speed + scroll step settings (sanitized on load)
    assert settings["default_speed_pct"] == 100
    assert settings["scroll_step"] == 0.25
    settings["default_speed_pct"] = 83
    settings["scroll_step"] = 0.33
    library.save_settings(settings, sp)
    settings = library.load_settings(sp)
    assert settings["default_speed_pct"] == 85   # snapped to 5
    settings["default_speed_pct"] = 5    # lower bound is 5%
    library.save_settings(settings, sp)
    assert library.load_settings(sp)["default_speed_pct"] == 5
    settings["default_speed_pct"] = 1    # below bound clamps to 5
    library.save_settings(settings, sp)
    settings = library.load_settings(sp)
    assert settings["default_speed_pct"] == 5
    assert settings["scroll_step"] == 0.35       # snapped to 0.05
    settings["default_speed_pct"] = 100
    settings["scroll_step"] = 0.25
    # scroll stepping lands on the configured grid
    assert library.step_scroll(1.0, 1) == 1.25
    assert library.step_scroll(1.1, 1) == 1.25   # off-grid saved value
    assert library.step_scroll(1.1, -1) == 1.0
    assert library.step_scroll(0.5, -1) == 0.4   # off-grid floor
    assert library.step_scroll(0.4, 1) == 0.5
    assert library.step_scroll(3.0, 1) == 3.0
    assert library.step_scroll(1.0, 1, step=0.1) == 1.1
    # proportional effective BPM: preset 140 BPM @ x1.5 is the
    # anchor; higher effective BPM -> higher auto scroll, constant
    # measure length (examples at step 0.05; default step 0.25
    # snaps them to the grid, floored)
    assert library.default_scroll(140, 1.5, 140, 1.0,
                                  mode="proportional") == 1.5
    assert library.default_scroll(140, 1.5, 200, 1.0, step=0.05,
                                  mode="proportional") == 2.1
    assert library.default_scroll(140, 1.5, 200, 0.5, step=0.05,
                                  mode="proportional") == 1.05
    assert library.default_scroll(140, 1.5, 400, 0.5, step=0.05,
                                  mode="proportional") == 2.1
    assert library.default_scroll(140, 1.5, 200, 1.0,
                                  mode="proportional") == 2.0
    assert library.default_scroll(140, 1.5, 200, 0.5,
                                  mode="proportional") == 1.0
    assert library.default_scroll(140, 1.5, 70, 0.3,
                                  mode="proportional") == 0.4
    assert library.default_scroll(140, 1.5, 400, 1.5,
                                  mode="proportional") == 3.0
    assert library.default_scroll(140, 1.5, None, 0.5,
                                  mode="proportional") == 1.5
    # default mode is constant
    assert library.default_scroll(140, 1.5, 400, 1.5) == 1.5
    # scroll auto modes: constant / proportional / inverse,
    # all floored to step and clamped
    assert library.default_scroll(200, 1.5, 100, 1.0,
                                  mode="constant") == 1.5
    assert library.default_scroll(200, 1.5, 300, 1.5,
                                  mode="constant") == 1.5
    assert library.default_scroll(200, 1.5, None, 1.0,
                                  mode="constant") == 1.5
    assert library.default_scroll(200, 1.0, 300, 1.0,
                                  mode="proportional") == 1.5
    assert library.default_scroll(200, 1.0, 100, 1.0,
                                  mode="inverse") == 2.0
    assert library.default_scroll(200, 1.0, 300, 1.0,
                                  mode="inverse") == 0.5  # 0.67 floor
    assert library.default_scroll(200, 1.0, 100, 0.5,
                                  mode="inverse") == 3.0  # clamp
    assert library.default_scroll(200, 1.0, 300, 1.0,
                                  mode="junk") == 1.0  # -> constant
    assert settings["scroll_auto_mode"] == "constant"
    settings["scroll_auto_mode"] = "bogus"
    library.save_settings(settings, sp)
    assert library.load_settings(sp)["scroll_auto_mode"] == \
        "constant"
    settings["scroll_auto_mode"] = "constant"
    library.save_settings(settings, sp)
    settings = library.load_settings(sp)
    assert settings["scroll_auto_mode"] == "constant"
    settings["scroll_auto_mode"] = "proportional"
    # sample cache cap: default 1 GB, junk -> 1024, persists
    assert settings["sample_cache_mb"] == 1024
    settings["sample_cache_mb"] = "bogus"
    library.save_settings(settings, sp)
    assert library.load_settings(sp)["sample_cache_mb"] == 1024
    settings["sample_cache_mb"] = 512
    library.save_settings(settings, sp)
    settings = library.load_settings(sp)
    assert settings["sample_cache_mb"] == 512
    settings["sample_cache_mb"] = 1024
    scores = library.load_scores(os.path.join(d, "scores.json"))
    # same 200 BPM song (preset 200 @ x1): scroll tracks BPM%
    for pct, want in ((50, 0.5), (100, 1.0), (150, 1.5)):
        assert library.effective_scroll(
            scores, "song", pct, settings, 200) == (want, True)
    scroll, auto = library.effective_scroll(scores, "song", 80,
                                            settings, 140)
    assert (scroll, auto) == (0.5, True)  # eff 112 -> 0.56 -> floor
    settings["scroll_auto_mode"] = "constant"
    assert library.effective_scroll(
        scores, "song", 100, settings, 300) == (1.0, True)
    settings["scroll_auto_mode"] = "inverse"
    assert library.effective_scroll(
        scores, "song", 100, settings, 100) == (2.0, True)
    settings["scroll_auto_mode"] = "proportional"
    library.set_scroll_override(scores, "song", 80, 2.0)
    scroll, auto = library.effective_scroll(scores, "song", 80,
                                            settings, 140)
    assert (scroll, auto) == (2.0, False)
    # other speed unaffected; reset back to auto
    assert library.effective_scroll(scores, "song", 100,
                                    settings, 140)[1] is True
    library.set_scroll_override(scores, "song", 80, None)
    assert library.effective_scroll(scores, "song", 80,
                                    settings, 140) == (0.5, True)
    library.save_scores(scores, os.path.join(d, "scores.json"))
    assert library.load_scores(os.path.join(d, "scores.json")) == scores
print("settings/scroll persistence ok")

# 14b) file-number display + numeric sort (999 < 6033 < 10000)
def _fake_entry(name):
    return {"file_name": name, "path": "/x/" + name, "title": name,
            "artist": "", "level": 1}
names = ["10000.vos", "6033.vos", "999.vos", "abc.vos", "0502.vos"]
ordered = [library.file_stem(e) for e in sorted(
    map(_fake_entry, names), key=library.number_sort_key)]
assert ordered == ["0502", "999", "6033", "10000", "abc"], ordered
assert library.file_stem(_fake_entry("6033.vos")) == "6033"
assert library.file_stem(_fake_entry("my song.vos")) == "my song"
with tempfile.TemporaryDirectory() as d:
    idx = library.LibraryIndex(os.path.join(d, "index.json"))
    for n in names:
        e = _fake_entry(n)
        e.update(rel=n, mtime=1.0, size=1)
        idx.entries[n] = e
    assert [library.file_stem(e) for e in idx.in_folder("")] == ordered
    # filter keeps number order
    assert [library.file_stem(e) for e in
            library.filter_entries(idx.in_folder(""), "0")] == \
        ["0502", "6033", "10000"]
print("file number sort ok")

# 15) score/grade + leaderboard top10 + per-speed isolation
score, acc, grade = library.score_result(
    {"PERFECT": 90, "GREAT": 10, "GOOD": 0, "MISS": 0}, 100)
assert (score, grade) == (990000, "S"), (score, grade)
score, acc, grade = library.score_result(
    {"PERFECT": 50, "GREAT": 0, "GOOD": 0, "MISS": 0}, 100)
assert (score, grade) == (500000, "D")   # early end: unjudged = 0
scores = {"songs": {}, "favorites": [], "recent": []}
for i in range(12):
    e = library.make_score_entry({"PERFECT": i * 10}, 100, i, 1.5, 1.0,
                                 date=f"2026-12-{i + 1:02d}")
    rank = library.add_score(scores, "song", 80, e)
board = library.leaderboard(scores, "song", 80)
assert len(board) == 10 and board[0]["score"] == 1000000
assert board[-1]["score"] == 200000
assert library.leaderboard(scores, "song", 100) == []
assert library.best_overall(scores, "song")["score"] == 1000000
print("score/leaderboard ok")

# 16) app flow: detail -> countdown -> play (BPM locked) -> early end
# records leaderboard; random lands on detail; settings rebind guard
from player import App
with tempfile.TemporaryDirectory() as d:
    lib = os.path.join(d, "lib")
    os.makedirs(lib)
    for name in ("7725.vos", "6033.vos"):
        shutil.copy(os.path.join(FILES, name), os.path.join(lib, name))
    settings = library.load_settings(os.path.join(d, "settings.json"))
    settings["library_root"] = lib
    settings["default_speed_pct"] = 80
    scores = library.load_scores(os.path.join(d, "scores.json"))
    idx = library.LibraryIndex(os.path.join(d, "index.json"))
    idx.scan(lib)
    # persist to temp files, not the app dir, during the test
    library.save_settings = lambda s, p=None: None
    library.save_scores = lambda s, p=None: None
    try:
        app = App(ClockEngine(), False, settings=settings,
                  scores=scores, index=idx)
        assert app.screen == "menu"
        # startup default folder is Recent (2026-12-17)
        assert app.folder == "@recent" and app.folder_cursor == 1
        app.folder = ""              # library root for the rest
        app.folder_cursor = 2
        # content scale hotkeys: - shrinks content 10%, = grows
        # back; OS window size never changes; typing - in search
        # must not rescale
        _w0 = pygame.display.get_window_size()
        assert settings["content_scale"] == 1.0
        assert app.handle_key(pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_MINUS, mod=0, unicode="-"))
        assert settings["content_scale"] == round(1 / 1.1, 4)
        assert pygame.display.get_window_size() == _w0
        assert app.handle_key(pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_EQUALS, mod=0, unicode="="))
        assert settings["content_scale"] == 1.0
        assert pygame.display.get_window_size() == _w0
        app.screen = "select"
        app.focus = "search"
        app.search = ""
        _scale_before = settings["content_scale"]
        app.handle_key(pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_MINUS, mod=0, unicode="-"))
        assert settings["content_scale"] == _scale_before
        assert pygame.display.get_window_size() == _w0
        assert "-" in app.search, app.search
        app.search = ""
        app.focus = "list"
        app.screen = "menu"
        print("content scale hotkeys ok")
        app.screen = "select"
        app.refresh_entries()
        assert len(app.entries) == 2
        # search filter through the app
        app.search = "lv:10"
        app.refresh_entries()
        assert len(app.entries) == 1
        app.search = ""
        app.refresh_entries()
        # random roulette lands on detail, not direct play; the
        # unwrapped visual cursor settles exactly on the pick so
        # Esc back to the list does not scroll again (regression)
        app.start_random()
        app.list_visual = app.cursor + 2 * len(app.entries) + 0.37
        app.list_visual_vel = 55.0
        app.folder_visual = app.folder_cursor + 0.6
        app.folder_visual_vel = 9.0
        app.roulette["until"] = 0
        app.update()
        assert app.screen == "detail" and app.detail is not None
        assert app.list_visual == float(app.cursor), app.list_visual
        assert app.list_visual_vel == 0.0
        assert app.folder_visual == float(app.folder_cursor)
        assert app.folder_visual_vel == 0.0
        pick = app.cursor
        assert app.handle_key(pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=0,
            unicode="")) is True
        app.handle_key_up(pygame.event.Event(pygame.KEYUP, key=pygame.K_ESCAPE))
        assert app.screen == "select" and app.cursor == pick
        assert app.list_visual == float(pick)
        assert app.list_visual_vel == 0.0
        _now = _time.perf_counter() if "_time" in dir() else 0
        import time as _t2
        _now = _t2.perf_counter()
        app._last_update_at = _now
        for _i in range(30):            # no animation pending
            app._animate_select(_now + (_i + 1) / 120)
            assert app.list_visual == float(pick)
            assert app.list_visual_vel == 0.0
        # normal Enter -> detail -> Esc also restores instantly,
        # even if Enter was pressed mid-scroll-animation
        app.list_visual = float(app.cursor) + 0.45
        app.list_visual_vel = -20.0
        assert app.handle_key(pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_RETURN, mod=0,
            unicode="")) is True
        assert app.screen == "detail"
        assert app.list_visual == float(app.cursor)
        assert app.list_visual_vel == 0.0
        assert app.handle_key(pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=0,
            unicode="")) is True
        app.handle_key_up(pygame.event.Event(pygame.KEYUP, key=pygame.K_ESCAPE))
        assert app.screen == "select"
        assert app.list_visual == float(app.cursor)
        assert app.list_visual_vel == 0.0
        # random -> detail -> list rebuilds underneath (scan
        # refresh inserts a song before the pick) -> Esc must
        # still land on the random song, by path not index
        app.start_random()
        app.roulette["until"] = 0
        app.update()
        assert app.screen == "detail"
        _pick_path = app.detail["path"]
        _orig_folder_entries = app.folder_entries
        _fake = dict(app.entries[0])
        _fake["path"] = os.path.join(lib, "0001.vos")
        _fake["file_name"] = "0001.vos"
        app.folder_entries = lambda: [_fake] + _orig_folder_entries()
        try:
            assert app.handle_key(pygame.event.Event(
                pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=0,
                unicode="")) is True
            app.handle_key_up(pygame.event.Event(pygame.KEYUP, key=pygame.K_ESCAPE))
        finally:
            app.folder_entries = _orig_folder_entries
        assert app.screen == "select"
        assert app.selected["path"] == _pick_path, \
            (app.selected["path"], _pick_path)
        assert app.list_visual == float(app.cursor)
        assert app.list_visual_vel == 0.0
        app.refresh_entries(keep_cursor=True)
        assert app.selected["path"] == _pick_path
        app.open_detail(app.selected)
        # F6 on detail: back to list, ~1s roulette spin in same
        # folder/filter (2 songs: must switch), lands on new
        # detail; Esc back stays on the latest song
        assert app.handle_key(pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_F6, mod=0,
            unicode="")) is True
        assert app.screen == "select" and app.roulette is not None
        assert app.roulette["span"] == 1.0
        assert app.roulette["target_path"] != _pick_path
        app.roulette["until"] = 0
        app.update()
        assert app.screen == "detail" and app.roulette is None
        assert app.detail["path"] != _pick_path
        _pick_path = app.detail["path"]
        assert app.selected["path"] == _pick_path
        assert app.handle_key(pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=0,
            unicode="")) is True
        app.handle_key_up(pygame.event.Event(pygame.KEYUP, key=pygame.K_ESCAPE))
        assert app.screen == "select"
        assert app.selected["path"] == _pick_path
        assert app.list_visual == float(app.cursor)
        # Esc during the spin cancels onto the list at target
        app.open_detail(app.selected)
        assert app.handle_key(pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_F6, mod=0,
            unicode="")) is True
        assert app.screen == "select" and app.roulette is not None
        _target_path = app.roulette["target_path"]
        assert app.handle_key(pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=0,
            unicode="")) is True
        app.handle_key_up(pygame.event.Event(pygame.KEYUP, key=pygame.K_ESCAPE))
        assert app.screen == "select" and app.roulette is None
        assert app.selected["path"] == _target_path
        assert app.list_visual == float(app.cursor)
        assert app.list_visual_vel == 0.0
        app.open_detail(app.selected)
        # detail: never-opened song starts at default BPM speed
        assert app.detail_speed == 80
        # per-song last-used speed takes precedence over default
        key = app.song_key(app.detail)
        app.scores["songs"].setdefault(key, {"speeds": {}})[
            "last_speed"] = 65
        app.open_detail(app.detail)
        assert app.detail_speed == 65
        app.detail_adjust_speed(15)
        assert app.detail_speed == 80
        before = app.detail_scroll
        app.detail_adjust_scroll(1)
        assert app.detail_scroll == library.step_scroll(before, 1)
        assert not app.detail_scroll_auto
        app.detail_reset_scroll_auto()
        assert app.detail_scroll_auto
        # async load: Enter -> loading -> game -> full countdown
        import time as _time
        surf = pygame.Surface((1080, 720))
        def wait_loaded(app, timeout=30):
            t0 = _time.perf_counter()
            while app.screen == "loading":
                app.update()
                assert _time.perf_counter() - t0 < timeout
                _time.sleep(0.01)
            return _time.perf_counter() - t0
        assert app.start_play()
        assert app.screen in ("loading", "game")
        if app.screen == "loading":
            renderer.draw_app(surf, app, 120, 240)  # loading screen
        wait_loaded(app)
        assert app.screen == "game" and app.game.mode == "countdown"
        # countdown starts on gameplay screen: full ~3s remain
        # even though loading already took time
        assert 2.5 < app.game.countdown_left() <= 3.0, \
            app.game.countdown_left()
        renderer.draw_app(surf, app, 120, 240)  # countdown over lanes
        _x0, _lw, _jy = renderer._lane_geometry(1080, 720)
        _in = surf.get_at((_x0 + 4, 4))[:3]
        _out = surf.get_at((_x0 + _lw * 7 + 30, 4))[:3]
        assert _in != _out, (_in, _out)  # dim overlay only on field
        ev = pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE,
                                mod=0, unicode="")
        assert app.handle_key(ev) is True
        app.handle_key_up(pygame.event.Event(pygame.KEYUP, key=pygame.K_ESCAPE))
        assert app.screen == "detail"
        # play again (preload cache: instant), countdown expire,
        # BPM locked, scroll writes back
        assert app.start_play()
        wait_loaded(app)
        app.game.countdown_until = 0
        app.update()
        assert app.game.mode == "play" and app.game.playing
        speed_before = app.game.speed
        app.game.set_speed(speed_before + 0.05)
        assert app.game.speed == speed_before, "BPM must lock in-game"
        # no in-game BPM hotkeys: arrows/comma/period do nothing
        msg_before = app.game.message
        for k in (pygame.K_LEFT, pygame.K_RIGHT, pygame.K_COMMA,
                  pygame.K_PERIOD):
            assert app.handle_key(pygame.event.Event(
                pygame.KEYDOWN, key=k, mod=0, unicode="")) is True
            assert app.game.speed == speed_before
            assert app.game.message == msg_before
        app.game.set_scroll(2.2)
        rec = library.speed_record(app.scores, app.song_key(app.detail), 80)
        assert rec["scroll"] == 2.2
        # hit a few notes, then Esc early-end -> results + leaderboard
        for ns in list(app.game.note_states)[:5]:
            if ns.state == "pending":
                app.game.held.add(ns.note.lane)
                app.game.engine.seek(ns.note.t / app.game.speed)
                app.game.press_lane(ns.note.lane)
        assert app.handle_key(ev) is True
        app.handle_key_up(pygame.event.Event(pygame.KEYUP, key=pygame.K_ESCAPE))
        assert app.game.mode == "results"
        assert app.game.result["early"] is True
        # accuracy < 60% runs are not recorded (user rule
        # 2026-12-17): no leaderboard rank, board stays empty
        assert app.game.result["accuracy"] < 0.60
        assert app.game.result["rank"] is None
        board = library.leaderboard(app.scores,
                                    app.song_key(app.detail), 80)
        assert len(board) == 0
        # results -> detail; quit key is F12, Esc never quits
        assert app.handle_key(ev) is True
        app.handle_key_up(pygame.event.Event(pygame.KEYUP, key=pygame.K_ESCAPE))
        assert app.screen == "detail"
        # Esc latch: one physical press = one level back.
        # Held/repeat/queued Esc (no KEYUP between) must not
        # cascade detail -> select -> menu; distinct presses do.
        # no timed guard: distinct Esc right after entering
        # detail acts immediately (latch alone prevents cascade)
        for _ in range(5):
            assert app.handle_key(ev) is True
        assert app.screen == "select"      # only first press acted
        app.handle_key_up(pygame.event.Event(
            pygame.KEYUP, key=pygame.K_ESCAPE))
        assert app.handle_key(ev) is True
        assert app.screen == "menu"        # next distinct press
        app.handle_key_up(pygame.event.Event(
            pygame.KEYUP, key=pygame.K_ESCAPE))
        # Space latch: one physical press = one toggle/confirm.
        # Learning preview: repeat/queued Space (no KEYUP between)
        # must not start then immediately stop the preview.
        space = pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_SPACE, mod=0, unicode=" ")
        space_up = pygame.event.Event(
            pygame.KEYUP, key=pygame.K_SPACE)
        app.screen = "game"
        app.game.mode = "learning"
        toggles = []
        _orig_toggle = app.game.toggle_learn_preview
        app.game.toggle_learn_preview = lambda: toggles.append(1)
        for _ in range(5):
            assert app.handle_key(space) is True
        assert len(toggles) == 1, toggles
        app.handle_key_up(space_up)
        assert app.handle_key(space) is True
        assert len(toggles) == 2, toggles   # distinct press toggles
        app.handle_key_up(space_up)
        app.game.toggle_learn_preview = _orig_toggle
        # confirm cascade: held Space menu -> select only, never
        # select -> detail -> play from the same press
        app.screen = "menu"
        app.menu_cursor = 0
        for _ in range(5):
            assert app.handle_key(space) is True
        assert app.screen == "select", app.screen
        app.handle_key_up(space_up)
        # search typing is exempt: held Space inserts spaces,
        # but leaving search while still held must not confirm
        app.focus = "search"
        app.search = ""
        app.search_caret = 0
        app.search_anchor = None
        for _ in range(3):
            assert app.handle_key(space) is True
        assert app.search == "   ", repr(app.search)
        app.focus = "list"
        assert app.handle_key(space) is True
        assert app.screen == "select", app.screen
        app.handle_key_up(space_up)
        app.search = ""
        app.search_caret = 0
        # main-menu version label is a GitHub link: click region
        # in logical coords (content scaling applies on top),
        # click opens the repo in the browser
        import app as _app_mod
        app.screen = "menu"
        renderer.draw_app(surf, app, 120, 240)
        vrect = next(r for r, a, d in app.click_regions
                     if a == "version_link")
        opened = []
        _orig_open = _app_mod.webbrowser.open
        _app_mod.webbrowser.open = opened.append
        try:
            app.handle_click(vrect.center)
            app.handle_click((5, 5))       # elsewhere: no-op
        finally:
            _app_mod.webbrowser.open = _orig_open
        assert opened == [
            "https://github.com/waik-ng/bublcan_player"], opened
        assert app.screen == "menu"
        # favorites + recent
        app.screen = "select"
        app.refresh_entries()
        assert app.handle_key(pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_F5, mod=0, unicode="")) is True
        assert app.scores["favorites"]
        assert app.scores["recent"]
        # letter function keys are inert now (F-key row only):
        # F/R/Q/P in select do nothing and never quit
        fav_before = list(app.scores["favorites"])
        for k in (pygame.K_f, pygame.K_r, pygame.K_q, pygame.K_p,
                  pygame.K_l, pygame.K_a):
            assert app.handle_key(pygame.event.Event(
                pygame.KEYDOWN, key=k, mod=0, unicode="")) is True
        assert app.scores["favorites"] == fav_before
        assert app.screen == "select" and app.roulette is None
        # F12 quits, Esc does not
        assert app.handle_key(pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_F12, mod=0, unicode="")) is False
        # settings: rebind quit to Esc is rejected
        app.screen = "settings"
        app.rebinding = "quit"
        assert app.handle_key(ev) is True   # Esc cancels rebind
        app.rebinding = "lane0"
        assert app.handle_key(pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_a, mod=0, unicode="a")) is True
        assert app.settings["keys"]["lane0"] == "a"
        # render every app screen headless
        surf = pygame.Surface((1080, 720))
        for scr in ("menu", "select", "detail", "settings"):
            app.screen = scr
            renderer.draw_app(surf, app, 120, 240)
        app.screen = "game"
        renderer.draw_app(surf, app, 120, 240)   # results overlay
        app.game.start_countdown(3.0)
        renderer.draw_app(surf, app, 120, 240)   # countdown overlay
    finally:
        import importlib
        importlib.reload(library)
print("app flow ok")

# 17) concurrency: scan/fill threads vs UI iteration (regression:
# RuntimeError dictionary changed size during iteration in folders())
import threading as _threading
with tempfile.TemporaryDirectory() as d:
    lib = os.path.join(d, "lib")
    os.makedirs(os.path.join(lib, "sub"))
    for i in range(60):
        name = ("7725.vos", "6033.vos", "1000.vos")[i % 3]
        shutil.copy(os.path.join(FILES, name),
                    os.path.join(lib, "sub" if i % 2 else "",
                                 f"{i:03d}.vos"))
    idx = library.LibraryIndex(os.path.join(d, "index.json"))
    errors = []

    def scan_loop():
        try:
            for _ in range(6):
                with idx._lock:
                    idx.entries.clear()  # force reparse each round
                idx.scan(lib)
        except Exception as e:
            errors.append(e)

    def fill_loop():
        try:
            for _ in range(30):
                for e in list(idx.entries.values())[:5]:
                    idx.fill_detail(e, save=False)
        except Exception as e:
            errors.append(e)

    threads = [_threading.Thread(target=scan_loop),
               _threading.Thread(target=fill_loop)]
    for th in threads:
        th.start()
    while any(th.is_alive() for th in threads):
        idx.folders()
        idx.in_folder("")
        idx.in_folder("sub")
        idx.by_path(os.path.join(lib, "000.vos"))
        library.filter_entries(idx.in_folder(""), "lv:5-9 dream")
    for th in threads:
        th.join()
    assert not errors, errors
    assert idx.scan(lib)["indexed"] == 60
print("concurrency ok")

# 18) old full-detail cache (no "detail" flag) still loads as filled
with tempfile.TemporaryDirectory() as d:
    cache = os.path.join(d, "index.json")
    old_entry = library.chart_metadata(
        load_chart(os.path.join(FILES, "7725.vos")),
        os.path.join(FILES, "7725.vos"))
    del old_entry["detail"]
    old_entry.update(rel="7725.vos", mtime=1.0, size=2)
    with open(cache, "w", encoding="utf-8") as f:
        json.dump({"version": library.LibraryIndex.CACHE_VERSION,
                   "root": d, "entries": {"7725.vos": old_entry},
                   "errors": {}}, f)
    idx = library.LibraryIndex(cache).load_cache()
    e = idx.entries["7725.vos"]
    assert library.has_detail(e) and e["bpm_main"] is not None
    assert library.filter_entries([e], "bpm>100")
    # pre-v3 caches are dropped, not mis-shown: pre-v2 mixed raw
    # type-2 levels with display levels, and v2 may contain titles
    # mojibake-decoded before lenient legacy scoring. The one-time
    # quick header rescan rebuilds entries (detail refills lazily).
    assert library.LibraryIndex.CACHE_VERSION >= 3  # bumped for ojn title decoding (v8)
    for old_version in (None, 2):
        payload = {"root": d, "entries": {"7725.vos": old_entry},
                   "errors": {}}
        if old_version is not None:
            payload["version"] = old_version
        with open(cache, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        idx = library.LibraryIndex(cache).load_cache()
        assert idx.entries == {}, \
            f"pre-v3 cache ({old_version}) must be invalidated"
print("old cache compat ok")
# 19) async load: cancel on loading screen, rapid Enter/Esc/Enter
# race, preload makes Enter instant; level display/filter semantics
assert load_chart(os.path.join(FILES, "6033.vos")).level == 10
import voschart as _vc
assert _vc.quick_metadata(os.path.join(FILES, "6033.vos"))["level"] == 10
with tempfile.TemporaryDirectory() as d:
    lib = os.path.join(d, "lib")
    os.makedirs(lib)
    shutil.copy(os.path.join(FILES, "6033.vos"),
                os.path.join(lib, "6033.vos"))
    settings = library.load_settings(os.path.join(d, "settings.json"))
    settings["library_root"] = lib
    scores = library.load_scores(os.path.join(d, "scores.json"))
    idx = library.LibraryIndex(os.path.join(d, "index.json"))
    idx.scan(lib)
    library.save_settings = lambda s, p=None: None
    library.save_scores = lambda s, p=None: None
    try:
        app = App(ClockEngine(), False, settings=settings,
                  scores=scores, index=idx)
        app.folder = ""              # root, not default Recent
        app.folder_cursor = 2
        app.screen = "select"
        app.refresh_entries()
        app.open_detail(app.entries[0])
        app.detail_speed = 80
        # Enter immediately (preload not done): loading screen,
        # UI update() stays responsive, Esc cancels to detail
        assert app.start_play()
        assert app.screen == "loading"
        surf = pygame.Surface((1080, 720))
        renderer.draw_app(surf, app, 120, 240)
        esc = pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE,
                                 mod=0, unicode="")
        assert app.handle_key(esc) is True
        app.handle_key_up(pygame.event.Event(pygame.KEYUP, key=pygame.K_ESCAPE))
        assert app.screen == "detail" and app.loading is None
        # rapid re-Enter adopts the same in-flight render
        assert app.start_play()
        assert app.screen in ("loading", "game")
        t0 = _time.perf_counter()
        while app.screen == "loading":
            app.update()
            assert _time.perf_counter() - t0 < 30
            _time.sleep(0.01)
        assert app.screen == "game"
        assert app.game.mode in ("countdown", "play")
        assert app.game.chart.level == 10
        # back to detail; preload cache -> Enter is instant
        app.handle_key(esc); app.handle_key_up(pygame.event.Event(pygame.KEYUP, key=pygame.K_ESCAPE))  # end/countdown cancel
        if app.game.mode == "results":
            app.handle_key(esc); app.handle_key_up(pygame.event.Event(pygame.KEYUP, key=pygame.K_ESCAPE))
        assert app.screen == "detail"
        assert app.preload_ready()
        t0 = _time.perf_counter()
        assert app.start_play()
        assert app.screen == "game", "preloaded Enter must be instant"
        assert _time.perf_counter() - t0 < 0.5
    finally:
        import importlib
        importlib.reload(library)
print("async load ok")

# 20) select UX: focus cycling, search caret, hold acceleration,
# scroll animation convergence, wheel
from player import (next_select_focus, hold_repeat_rate,
                    hold_max_rate, page_jump, spring_step)
assert [next_select_focus(f) for f in ("folders", "search", "list")] == \
    ["search", "list", "folders"]
assert next_select_focus("list", -1) == "search"
assert next_select_focus("bogus") == "list"
assert hold_repeat_rate(0.0) == 0.0
assert hold_repeat_rate(0.34) == 0.0          # tap = one step only
rates = [hold_repeat_rate(t) for t in (0.4, 0.8, 1.2, 1.75, 3.0)]
assert rates == sorted(rates) and rates[0] > 0 and rates[-1] == 42.0
# top rate scales with list size: clamp(count/8, 42, 900)
assert hold_max_rate(0) == 42.0 and hold_max_rate(40) == 42.0
assert hold_max_rate(7000) == 875.0 and hold_max_rate(100000) == 900.0
assert hold_repeat_rate(10.0, 7000) == 875.0
assert hold_repeat_rate(10.0, 40) == 42.0
# huge lists ramp slower (~2.5 s to top) than small ones (1.4 s)
assert hold_repeat_rate(1.75, 7000) < 875.0
assert hold_repeat_rate(2.85, 7000) == 875.0
big = [hold_repeat_rate(t, 7000) for t in (0.4, 1.0, 1.8, 2.85)]
assert big == sorted(big) and big[0] > 0
assert page_jump(40) == 10 and page_jump(500) == 50
assert page_jump(7000) == 100 and page_jump(0) == 10
pos, vel = 0.0, 0.0
for _ in range(240):                            # 2 s at 120 fps
    pos, vel = spring_step(pos, vel, 20.0, 1 / 120)
assert pos == 20.0 and vel == 0.0, (pos, vel)
with tempfile.TemporaryDirectory() as d:
    lib = os.path.join(d, "lib")
    os.makedirs(lib)
    for i in range(40):
        shutil.copy(os.path.join(FILES, "7725.vos"),
                    os.path.join(lib, f"{1000 + i}.vos"))
    settings = library.load_settings(os.path.join(d, "settings.json"))
    settings["library_root"] = lib
    scores = library.load_scores(os.path.join(d, "scores.json"))
    idx = library.LibraryIndex(os.path.join(d, "index.json"))
    idx.scan(lib)
    library.save_settings = lambda s, p=None: None
    library.save_scores = lambda s, p=None: None
    try:
        app = App(ClockEngine(), False, settings=settings,
                  scores=scores, index=idx)
        app.folder = ""              # root, not default Recent
        app.folder_cursor = 2
        app.screen = "select"
        app.refresh_entries()
        assert len(app.entries) == 40 and app.focus == "list"

        def key(k, uni="", mod=0):
            return pygame.event.Event(pygame.KEYDOWN, key=k, mod=mod,
                                      unicode=uni)
        # Tab cycles folders -> search -> list; Shift+Tab reverses
        app.handle_key(key(pygame.K_TAB)); assert app.focus == "folders"
        app.handle_key(key(pygame.K_TAB)); assert app.focus == "search"
        app.handle_key(key(pygame.K_TAB)); assert app.focus == "list"
        app.handle_key(key(pygame.K_TAB, mod=pygame.KMOD_SHIFT))
        assert app.focus == "search"
        # search caret editing + boundary focus switch
        for ch in "lv:6":
            app.handle_key(key(pygame.K_a, ch))
        assert app.search == "lv:6" and app.search_caret == 4
        app.handle_key(key(pygame.K_LEFT)); assert app.search_caret == 3
        app.handle_key(key(pygame.K_BACKSPACE))
        assert app.search == "lv6" and app.search_caret == 2
        app.handle_key(key(pygame.K_HOME)); assert app.search_caret == 0
        app.handle_key(key(pygame.K_LEFT))
        assert app.focus == "folders"           # caret boundary
        app.handle_key(key(pygame.K_RIGHT))
        assert app.focus == "search"
        app.handle_key(key(pygame.K_RETURN))    # confirm, not open
        assert app.focus == "list" and app.screen == "select"
        app.search = ""; app.refresh_entries()
        # "/" is NOT a search shortcut anymore; Tab focuses search,
        # and "/" typed while search is focused just types
        assert app.focus == "list"
        app.handle_key(key(pygame.K_SLASH, "/"))
        assert app.focus == "list" and app.search == ""
        app.handle_key(key(pygame.K_TAB))
        app.handle_key(key(pygame.K_TAB)); assert app.focus == "search"
        app.handle_key(key(pygame.K_SLASH, "/"))
        assert app.search == "/"
        app.search = ""; app.search_caret = 0; app.refresh_entries()
        # plain Up/Down in search cycle recent history, NOT focus;
        # Esc search -> list (filter kept)
        app.handle_key(key(pygame.K_DOWN))
        assert app.focus == "search" and app.search == ""
        app.handle_key(key(pygame.K_UP))
        assert app.focus == "search" and app.search == "lv6"
        app.handle_key(key(pygame.K_DOWN))
        assert app.focus == "search" and app.search == ""
        app.handle_key(key(pygame.K_ESCAPE)); app.handle_key_up(pygame.event.Event(pygame.KEYUP, key=pygame.K_ESCAPE)); assert app.focus == "list"
        assert app.screen == "select"
        # F11 fullscreen is global: one request per press from
        # menu/select/settings (main loop performs the actual
        # set_mode outside the event loop)
        for scr in ("menu", "select", "settings"):
            app.screen = scr
            app.fullscreen_request = False
            app.handle_key(key(pygame.K_F11))
            assert app.fullscreen_request and app.screen == scr
        app.screen = "select"; app.focus = "list"
        # hold Down: tap = 1 step, OS repeat ignored, then accelerates
        app.cursor = 0; app.list_visual = 0.0
        app.handle_key(key(pygame.K_DOWN))
        assert app.cursor == 1
        app.handle_key(key(pygame.K_DOWN))      # OS repeat event
        assert app.cursor == 1
        t0 = app._nav_hold["since"]
        app._update_nav_hold(t0 + 0.30)
        assert app.cursor == 1                  # still in tap delay
        t = t0 + 0.30
        while t < t0 + 2.5:
            t += 1 / 120
            app._update_nav_hold(t)
        assert app.cursor > 15, app.cursor      # accelerated
        app.handle_key_up(pygame.event.Event(
            pygame.KEYUP, key=pygame.K_DOWN, mod=0, unicode=""))
        assert app._nav_hold is None
        app.cursor = 10
        before = app.cursor
        app.handle_key(key(pygame.K_DOWN))      # fresh tap = 1 step
        assert app.cursor == before + 1
        app.handle_key_up(pygame.event.Event(
            pygame.KEYUP, key=pygame.K_DOWN, mod=0, unicode=""))
        # scroll animation converges to the integer cursor
        app.cursor = 30; app.list_visual = 0.0; app.list_visual_vel = 0.0
        now = _time.perf_counter()
        app._last_update_at = now
        for i in range(240):
            app._animate_select(now + (i + 1) / 120)
        assert app.list_visual == 30.0
        # wheel: list area moves songs, folder area moves folders
        app.cursor = 5
        app.handle_wheel(-1, (700, 300))
        assert app.cursor == 6 and app.focus == "list"
        fc = app.folder_cursor
        app.handle_wheel(1, (100, 500))
        assert app.folder_cursor == fc - 1 and app.focus == "folders"
        # render select with each focus (red frame paths)
        surf = pygame.Surface((1080, 720))
        for foc in ("folders", "search", "list"):
            app.set_focus(foc)
            renderer.draw_app(surf, app, 120, 240)
        # recent filters are per-folder: wheel moved to another
        # folder (no chips there); back at root, "lv6" chip is
        # there. Enter confirms + saves, empty never saved
        assert app.recent_filters == [], app.recent_filters
        app.switch_folder("")
        assert app.recent_filters == ["lv6"], app.recent_filters
        app.set_focus("search")
        for ch in "author:zun":
            app.handle_key(key(pygame.K_a, ch))
        app.handle_key(key(pygame.K_RETURN))
        assert app.focus == "list"
        assert app.recent_filters == ["author:zun", "lv6"]
        app.search = ""; app.refresh_entries()
        app.set_focus("search")
        app.handle_key(key(pygame.K_RETURN))
        assert app.recent_filters == ["author:zun", "lv6"]
        # plain Up/Down history: older/newer, draft restored,
        # focus stays in search throughout
        app.set_focus("search")
        for ch in "draft":
            app.handle_key(key(pygame.K_a, ch))
        app.handle_key(key(pygame.K_UP))
        assert app.search == "author:zun" and app.focus == "search"
        app.handle_key(key(pygame.K_UP))
        assert app.search == "lv6"
        app.handle_key(key(pygame.K_UP))
        assert app.search == "lv6"          # oldest: stays
        app.handle_key(key(pygame.K_DOWN))
        assert app.search == "author:zun"
        app.handle_key(key(pygame.K_DOWN))
        assert app.search == "draft"        # draft restored
        app.search = ""; app.refresh_entries()
        app.handle_key(key(pygame.K_ESCAPE)); app.handle_key_up(pygame.event.Event(pygame.KEYUP, key=pygame.K_ESCAPE))
        # chip click applies instantly + focus list; x removes;
        # right-click chip removes too
        renderer.draw_app(surf, app, 120, 240)
        chip = next(r for r, a, d in app.click_regions
                    if a == "recent_filter" and d == "lv6")
        app.handle_click((chip.x + 5, chip.centery))
        assert app.search == "lv6" and app.focus == "list"
        assert app.recent_filters == ["lv6", "author:zun"]
        renderer.draw_app(surf, app, 120, 240)
        xrect = next(r for r, a, d in app.click_regions
                     if a == "recent_filter_remove"
                     and d == "author:zun")
        app.handle_click(xrect.center)
        assert app.recent_filters == ["lv6"]
        renderer.draw_app(surf, app, 120, 240)
        chip = next(r for r, a, d in app.click_regions
                    if a == "recent_filter" and d == "lv6")
        app.handle_click((chip.x + 5, chip.centery), button=3)
        assert app.recent_filters == []
        # active (bold) long chip: label measured bold, so it
        # never overlaps the x remove mark; width is stable
        long_q = "author:verylongname bpm>140 lv:5-9"
        library.push_recent_filter(app.settings, long_q, app.folder)
        app.search = long_q; app.refresh_entries()
        renderer.draw_app(surf, app, 120, 240)
        chip = next(r for r, a, d in app.click_regions
                    if a == "recent_filter" and d == long_q)
        xrect = next(r for r, a, d in app.click_regions
                     if a == "recent_filter_remove" and d == long_q)
        fitted = renderer._fit(long_q, 14, True, 118)
        bold_w = renderer.font(14, True).render(
            fitted, True, (0, 0, 0)).get_width()
        assert chip.x + 10 + bold_w + 8 <= xrect.x + 4, \
            (chip, xrect, bold_w)
        assert xrect.right == chip.right
        app.search = ""; app.refresh_entries()
        renderer.draw_app(surf, app, 120, 240)
        chip2 = next(r for r, a, d in app.click_regions
                     if a == "recent_filter" and d == long_q)
        assert chip2.width == chip.width     # no active/inactive shift
        # regression: with the cursor a few songs down, the
        # clipped row above the carousel used to keep its full
        # click rect over the search box + chips and steal
        # their clicks (only the search box's top strip worked)
        app.entries = [{"title": f"Song {i}", "artist": "a",
                        "level": 5, "duration": 120,
                        "path": f"/x/{i}.vos"}
                       for i in range(30)]
        app.cursor = 10; app.list_visual = 10.0
        app.focus = "list"; app.search = ""
        app.settings["folder_recent_filters"] = {app.folder: ["lv6"]}
        renderer.draw_app(surf, app, 120, 240)
        srect = next(r for r, a, d in app.click_regions
                     if a == "search")
        app.handle_click(srect.center)
        assert app.focus == "search" and app.cursor == 10, \
            (app.focus, app.cursor)
        app.focus = "list"
        renderer.draw_app(surf, app, 120, 240)
        chip = next(r for r, a, d in app.click_regions
                    if a == "recent_filter" and d == "lv6")
        app.handle_click((chip.x + 5, chip.centery))
        assert app.search == "lv6" and app.focus == "list", \
            (app.search, app.focus)
        app.search = ""; app.refresh_entries()
        app.settings["folder_recent_filters"] = {}
        # dedupe move-to-front + cap at 20
        for q in ["a", "b", "c", "d", "e", "f", "g", "c", ""]:
            library.push_recent_filter(app.settings, q, app.folder)
        assert app.recent_filters == ["c", "g", "f", "e", "d", "b", "a"]
        app.settings["folder_recent_filters"] = {}
        for i in range(25):
            library.push_recent_filter(
                app.settings, f"q{i}", app.folder)
        assert app.recent_filters == [f"q{i}" for i in range(24, 4, -1)]
        assert len(app.recent_filters) == 20
    finally:
        import importlib
        importlib.reload(library)
# judgment windows: clamp/order/persistence/custom boundaries
assert library.clamp_judge_windows(40, 80, 140) == (40, 80, 140)
assert library.clamp_judge_windows(90, 50, 30) == (90, 95, 100)
assert library.clamp_judge_windows(1, 999, 999) == (5, 200, 300)
assert library.clamp_judge_windows(42, 83, 141) == (40, 85, 140)
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "settings.json")
    st = library.load_settings(p)
    assert (st["judge_perfect_ms"], st["judge_great_ms"],
            st["judge_good_ms"]) == (40, 80, 140)
    st["judge_perfect_ms"] = 25
    st["judge_great_ms"] = 60
    st["judge_good_ms"] = 200
    library.save_settings(st, p)
    st2 = library.load_settings(p)
    assert (st2["judge_perfect_ms"], st2["judge_great_ms"],
            st2["judge_good_ms"]) == (25, 60, 200)
_g = Game(ClockEngine(), False)
assert _g._tail_grade(0.039) == "PERFECT"
assert _g._tail_grade(0.041) == "GREAT"
_g.set_judge_windows_ms(25, 60, 200)
assert _g._tail_grade(0.039) == "GREAT"     # was PERFECT at 40ms
assert _g._tail_grade(0.150) == "GOOD"      # was beyond 140ms
assert abs(_g.miss_window - 0.200) < 1e-9
print("judge windows ok")
# recent filters persist + junk sanitized on load
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "settings.json")
    st = library.load_settings(p)
    assert st["recent_filters"] == []
    library.push_recent_filter(st, "lv:5-9")
    library.push_recent_filter(st, "author:zun")
    library.save_settings(st, p)
    assert library.load_settings(p)["recent_filters"] == \
        ["author:zun", "lv:5-9"]
    st["folder_recent_filters"] = {"@recent": [
        " lv:10 ", "", "LV:10", 42, None,
        "a", "b", "c", "d", "e", "f"], "junk": "nope", 7: ["x"]}
    library.save_settings(st, p)
    loaded = library.load_settings(p)
    assert loaded["folder_recent_filters"] == \
        {"@recent": ["lv:10", "a", "b", "c", "d", "e", "f"],
         "7": ["x"]}   # JSON object keys are strings
    # legacy global chips migrate to the Recent folder
    st = library.load_settings(p)
    st["folder_recent_filters"] = {}
    st["recent_filters"] = ["old1", "old2"]
    library.save_settings(st, p)
    loaded = library.load_settings(p)
    assert loaded["folder_recent_filters"] == \
        {"@recent": ["old1", "old2"]}
print("recent filters ok")
# last filter persists across sessions; empty clears; junk -> ""
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "settings.json")
    st = library.load_settings(p)
    assert st["last_filter"] == ""
    assert library.set_last_filter(st, " lv:10 ")
    assert not library.set_last_filter(st, "lv:10")   # no change
    library.save_settings(st, p)
    assert library.load_settings(p)["last_filter"] == "lv:10"
    assert library.set_last_filter(st, "")            # clear
    library.save_settings(st, p)
    assert library.load_settings(p)["last_filter"] == ""
    st["last_filter"] = 42
    library.save_settings(st, p)
    assert library.load_settings(p)["last_filter"] == ""
    # App restores it into the search box, caret at end, and
    # confirming an emptied box clears the saved value
    st = library.load_settings(p)
    st["last_filter"] = "author:zun"
    _orig_save = library.save_settings
    library.save_settings = lambda s, p=None: None
    try:
        _app = App(ClockEngine(), False, settings=st,
                   scores=library.load_scores(
                       os.path.join(d, "scores.json")),
                   index=library.LibraryIndex(
                       os.path.join(d, "index.json")))
        assert _app.search == "author:zun"
        assert _app.search_caret == len("author:zun")
        _app.search = ""
        _app._remember_search()
        assert st["last_filter"] == ""
        _app.search = "lv:6"
        _app._remember_search()
        assert st["last_filter"] == "lv:6"
        assert st["recent_filters"][0] == "lv:6"
    finally:
        library.save_settings = _orig_save
print("last filter ok")
# search caret x == text x (placeholder start) when empty;
# the fallback font renders "" as a space, which used to push
# the initial caret one space right
class _CaretApp:
    search = ""
    search_caret = 0
_ca = _CaretApp()
assert renderer._search_caret_x(516, _ca) == 516
_ca.search = "lv"
_ca.search_caret = 0
assert renderer._search_caret_x(516, _ca) == 516
_ca.search_caret = 1
assert renderer._search_caret_x(516, _ca) == 516 + \
    renderer.font(19).render("l", True, (0, 0, 0)).get_width()
_ca.search_caret = 2
assert renderer._search_caret_x(516, _ca) == 516 + \
    renderer.font(19).render("lv", True, (0, 0, 0)).get_width()
print("search caret ok")
# frosted glass opacity: default 100%, legacy bool migrates,
# percent persists, rendering at 100/0 both work
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "settings.json")
    st = library.load_settings(p)
    assert st["frosted_opacity_pct"] == 50
    st["frosted_opacity_pct"] = 40
    library.save_settings(st, p)
    assert library.load_settings(p)["frosted_opacity_pct"] == 40
    st["frosted_opacity_pct"] = "junk"
    library.save_settings(st, p)
    assert library.load_settings(p)["frosted_opacity_pct"] == 50
    # legacy bool migration
    import json as _json
    with open(p, "w") as _f:
        _json.dump({"frosted_glass": False}, _f)
    assert library.load_settings(p)["frosted_opacity_pct"] == 0
    lib = os.path.join(d, "lib")
    os.makedirs(lib)
    shutil.copy(os.path.join(FILES, "6033.vos"),
                os.path.join(lib, "6033.vos"))
    st = library.load_settings(p)
    st["library_root"] = lib
    st["recent_filters"] = ["lv:10"]
    idx = library.LibraryIndex(os.path.join(d, "index.json"))
    idx.scan(lib)
    _orig_save = library.save_settings
    library.save_settings = lambda s, p=None: None
    try:
        _app = App(ClockEngine(), False, settings=st,
                   scores=library.load_scores(
                       os.path.join(d, "scores.json")), index=idx)
        _app.folder = ""             # root, not default Recent
        _app.folder_cursor = 2
        _surf = pygame.Surface((1080, 720))
        for _frosted in (100, 0):
            st["frosted_opacity_pct"] = _frosted
            _app.screen = "select"
            _app.refresh_entries()
            renderer.draw_app(_surf, _app, 120, 240)
            assert renderer.frosted_scale == _frosted / 100.0
            if _frosted:
                assert renderer._glass_variants  # tinted blur cached
            _app.open_detail(_app.entries[0])
            _app.screen = "detail"
            renderer.draw_app(_surf, _app, 120, 240)
            _app.screen = "settings"
            renderer.draw_app(_surf, _app, 120, 240)
            _app.screen = "game"
            _app.game.mode = "results"
            _app.game.result = {
                "score": 900000, "accuracy": 0.9, "grade": "A",
                "max_combo": 100, "completion": 1.0, "scroll": 1.5,
                "rank": 1, "speed_pct": 100,
                "counts": {"PERFECT": 90, "GREAT": 10, "GOOD": 0,
                           "MISS": 0, "BAD": 0}}
            renderer.draw_app(_surf, _app, 120, 240)
        assert renderer._glass_blur is not None
        # settings row toggles it
        _rows = _app.settings_rows()
        assert ("value", "Frosted glass opacity",
                "frosted_opacity_pct") in _rows
        st["frosted_opacity_pct"] = 100
        _app._adjust_setting("frosted_opacity_pct", -1)
        assert st["frosted_opacity_pct"] == 90
    finally:
        library.save_settings = _orig_save
print("frosted glass ok")

# UI sounds: select tick (throttled) + countdown beeps, toggleable
import time as _time
import synth as _synth_ui
for _k, _dur in (("tick", 0.035), ("beep", 0.14), ("go", 0.30)):
    _b = _synth_ui.make_ui_sound(_k)
    assert _b.shape[1] == 2 and _b.dtype.name == "float32"
    assert abs(len(_b) / _synth_ui.SAMPLE_RATE - _dur) < 0.01
    assert 0.05 < float(abs(_b).max()) < 0.2   # modest, no clipping

class _SpyEngine(ClockEngine):
    def __init__(self):
        super().__init__()
        self.sfx = []
    def play_sfx(self, buf):
        self.sfx.append(buf)

# countdown: beep at 3 (start), 2, 1, then higher GO at play
_spy = _SpyEngine()
_g = Game(_spy, has_audio=False)
_g.load(f"{FILES}/7725.vos")
_g.start_countdown(3.0)
assert len(_spy.sfx) == 1 and _spy.sfx[-1] is _g._ui_beep
for _left in (2.5, 2.0, 1.5, 1.0, 0.5):
    _g.countdown_until = _time.perf_counter() + _left
    _g.update()
assert len(_spy.sfx) == 3 and all(b is _g._ui_beep for b in _spy.sfx)
_g.countdown_until = _time.perf_counter() - 0.1
_g.update()
assert _g.mode == "play" and len(_spy.sfx) == 4
assert _spy.sfx[-1] is _g._ui_go
# toggle off: silent countdown; silent engine never crashes
_spy.sfx.clear()
_g.ui_sounds = False
_g.start_countdown(3.0)
_g.countdown_until = _time.perf_counter() - 0.1
_g.update()
assert _spy.sfx == []
_g2 = Game(ClockEngine(), has_audio=False)
_g2.load(f"{FILES}/7725.vos")
_g2.start_countdown(3.0)
_g2.countdown_until = _time.perf_counter() - 0.1
_g2.update()
assert _g2.mode == "play"

# select tick: throttled, folder+song, off = silent, setting row
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "settings.json")
    st = library.load_settings(p)
    assert st["ui_sounds"] is True
    st["ui_sounds"] = False
    library.save_settings(st, p)
    assert library.load_settings(p)["ui_sounds"] is False
    st = library.load_settings(p)
    st["ui_sounds"] = True
    _spy2 = _SpyEngine()
    _app = App(_spy2, False, settings=st,
               scores=library.load_scores(os.path.join(d, "sc.json")),
               index=library.LibraryIndex(os.path.join(d, "i.json")))
    _app.entries = [{"path": str(i)} for i in range(50)]
    _app.screen = "select"
    _hits = [_app.play_ui_tick(1000.0 + i * 0.01) for i in range(12)]
    assert _hits.count(True) == 3 and len(_spy2.sfx) == 3  # 50ms gate
    _app._last_ui_tick = 0.0
    _spy2.sfx.clear()
    _app._move_cursor(1)
    _app._move_cursor(1)          # same instant: throttled
    assert _app.cursor == 2 and len(_spy2.sfx) == 1
    _app._last_ui_tick = 0.0
    _app._move_folder(-1)
    assert len(_spy2.sfx) == 2    # folder move ticks too
    _app._last_ui_tick = 0.0
    _app._move_folder(-1)
    _app._last_ui_tick = 0.0
    _before = len(_spy2.sfx)
    _app._move_folder(-1)         # at boundary: no move, no tick
    assert len(_spy2.sfx) == _before
    assert ("value", "UI sounds", "ui_sounds") in _app.settings_rows()
    _orig_save_ui = (library.save_settings, library.save_scores)
    library.save_settings = lambda s, p=None: None
    library.save_scores = lambda s, p=None: None
    try:
        _app._adjust_setting("ui_sounds", 1)
    finally:
        library.save_settings, library.save_scores = _orig_save_ui
    assert st["ui_sounds"] is False and _app.game.ui_sounds is False
    _app._last_ui_tick = 0.0
    assert _app.play_ui_tick(2000.0) is False
print("ui sounds ok")

# bubble size: 50-200% step 10 default 100, persists, scales radii
assert library.clamp_bubble_size_pct(100) == 100
assert library.clamp_bubble_size_pct(47) == 50
assert library.clamp_bubble_size_pct(123) == 120
assert library.clamp_bubble_size_pct(999) == 200
assert library.clamp_bubble_size_pct("junk") == 120
assert library.clamp_bubble_size_pct(None) == 120
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "settings.json")
    st = library.load_settings(p)
    assert st["bubble_size_pct"] == 120
    st["bubble_size_pct"] = 150
    library.save_settings(st, p)
    assert library.load_settings(p)["bubble_size_pct"] == 150
    st["bubble_size_pct"] = 999
    library.save_settings(st, p)
    assert library.load_settings(p)["bubble_size_pct"] == 200
    st["bubble_size_pct"] = "junk"
    library.save_settings(st, p)
    assert library.load_settings(p)["bubble_size_pct"] == 120
    # settings row adjusts in 10% steps, clamped, live renderer sync
    st = library.load_settings(p)
    _app = App(ClockEngine(), False, settings=st,
               scores=library.load_scores(os.path.join(d, "sc.json")),
               index=library.LibraryIndex(os.path.join(d, "i.json")))
    assert ("value", "Bubble size", "bubble_size_pct") in \
        _app.settings_rows()
    _orig_save_b = (library.save_settings, library.save_scores)
    library.save_settings = lambda s, p=None: None
    library.save_scores = lambda s, p=None: None
    try:
        _app._adjust_setting("bubble_size_pct", 1)
        assert st["bubble_size_pct"] == 130   # 120 default + 10
        for _ in range(20):
            _app._adjust_setting("bubble_size_pct", 1)
        assert st["bubble_size_pct"] == 200
        for _ in range(30):
            _app._adjust_setting("bubble_size_pct", -1)
        assert st["bubble_size_pct"] == 50
    finally:
        library.save_settings, library.save_scores = _orig_save_b
    _app.screen = "settings"
    renderer.draw_app(pygame.Surface((1080, 720)), _app, 120, 240)
    assert renderer.bubble_size_pct == 50
    assert renderer._bubble_scale() == 0.5
renderer.bubble_size_pct = 200
assert renderer._bubble_scale() == 2.0
renderer.bubble_size_pct = 100
assert renderer._bubble_scale() == 1.0
print("bubble size ok")
# synth.render window clipping: notes crossing the preview
# window edges must not crash (drum one-shot shorter than note
# dur, already silent at window start -> empty seg regression)
import synth as _synth
from voschart import Chart as _Chart, Note as _Note, TempoMap as _TM
def _mk(t, dur, pitch=60, program=0, channel=0):
    return _Note(tt=int(t * 768), dur_tt=int(dur * 768), pitch=pitch,
                 channel=channel, program=program, vol=100,
                 t=t, dur=dur)
_win_chart = _Chart(
    title="win", artist="", level=1, source_type=2,
    notes=[
        _mk(0.0, 5.0, pitch=36, program=128, channel=9),  # kick wave
        # 0.28s but note dur 5s: overlaps window, wave long over
        _mk(9.0, 4.0),          # crosses window start (sustain)
        _mk(11.5, 4.0),         # crosses window end
        _mk(2.0, 1.0),          # fully before window
        _mk(20.0, 1.0),         # fully after window
        _mk(5.0, 10.0, program=48),  # long hold spanning window
        _mk(10.5, 0.5),         # inside
    ],
    tempo_map=_TM.from_events([(0, 500_000)]), duration=25.0)
_buf = _synth.render(_win_chart, speed=1.0, start_sec=10.0,
                     end_sec=12.0)
assert _buf.shape == (2 * _synth.SAMPLE_RATE, 2), _buf.shape
assert abs(_buf).max() > 0.1          # spanning/inside notes sound
_buf = _synth.render(_win_chart, speed=0.8, start_sec=10.0,
                     end_sec=12.0)
assert _buf.shape[1] == 2 and len(_buf) > 0
# degenerate windows
assert _synth.render(_win_chart, start_sec=12.0,
                     end_sec=12.0).shape == (0, 2)
print("synth window clip ok")

# redesigned learning mode: histogram, last-5 recording, trim
# anchors/playhead, preview, loop from trim start, stats
_orig_save_stats = practice.save_stats
practice.save_stats = lambda stats, path=None: None
try:
    _lg = Game(ClockEngine(), has_audio=False)
    _lg.stats = {}
    _lg.load(f"{FILES}/6033.vos")
    _chart = _lg.chart
    _total = practice.chart_total_bars(_chart)
    assert practice.bucket_bars(129) == 2
    assert practice.bucket_bars(60) == 1
    assert practice.bucket_bars(200) == 4
    # record 7 plays -> only last 5 kept; errors clustered bar 60-85
    for _p in range(7):
        _ev = []
        for _n in _chart.user_notes:
            if _n.covered:
                continue
            _bar = _n.tt // practice.BAR_TT
            if 60 <= _bar < 86 and _n.tt % 5 == 0:
                _ev.append([_n.tt, practice.EV_MISS])
            elif 60 <= _bar < 86 and _n.tt % 7 == 0:
                _ev.append([_n.tt, practice.EV_BAD])
            else:
                _ev.append([_n.tt, practice.EV_PERFECT])
        practice.record_play(_lg.stats, _chart.song_key, _ev, 80)
    _plays = practice.recorded_plays(_lg.stats, _chart.song_key)
    assert len(_plays) == practice.MAX_RECORDED_PLAYS == 5
    _buckets = practice.histogram(_chart, _plays)
    assert 40 <= len(_buckets) <= 80, len(_buckets)
    assert sum(b["notes"] for b in _buckets) == sum(
        1 for n in _chart.user_notes if not n.covered)
    assert sum(b["miss"] for b in _buckets) > 0
    assert sum(b["bad"] for b in _buckets) > 0
    _peak = max(_buckets, key=lambda b: b["miss"] + b["bad"])
    assert 58 <= _peak["bar0"] < 88, _peak
    # old section stats coexist with new underscore keys
    practice.record_section_result(_lg.stats, _chart.song_key, 3,
                                   10, 5)
    assert practice.section_accuracy(
        _lg.stats, _chart.song_key, 3) == 10 / 15
    # default trim lands on the error cluster; saved trim wins
    _lg.enter_learning()
    assert _lg.mode == "learning"
    assert 40 <= _lg.learn_trim[0] <= 70, _lg.learn_trim
    assert _lg.learn_trim[1] - _lg.learn_trim[0] >= 8
    _st = _lg.learn_stats()
    assert _st["notes"] > 0 and _st["miss"] > 0 and _st["bad"] > 0
    assert 0 < _st["accuracy"] < 1
    # anchor clamp/snap/min-range
    _lg.learn_trim = (10, 20)
    _lg.move_learn_anchor(50, anchor=0)
    assert _lg.learn_trim == (19, 20), _lg.learn_trim
    _lg.move_learn_anchor(-50, anchor=1)
    assert _lg.learn_trim == (19, 20)
    _lg.set_learn_anchor_bar(0, -5)
    assert _lg.learn_trim == (0, 20)
    _lg.set_learn_anchor_bar(1, 10 ** 6)
    assert _lg.learn_trim == (0, _total)
    _lg.learn_trim = (60, 86)
    _lg._persist_trim()
    assert practice.saved_trim(_lg.stats, _chart.song_key,
                               _total) == (60, 86)
    # playhead clamps inside trim
    _lg.set_learn_playhead_tt(0)
    assert _lg.learn_playhead_tt == 60 * practice.BAR_TT
    _lg.set_learn_playhead_tt(10 ** 9)
    assert _lg.learn_playhead_tt == 86 * practice.BAR_TT
    _lg.set_learn_playhead_tt(73 * practice.BAR_TT)
    # preview plays from playhead, stops at trim end / toggle
    _lg.start_learn_preview()
    assert _lg.learn_previewing
    _lg.toggle_learn_preview()
    assert not _lg.learn_previewing
    _lg.start_learn_preview()
    _lg._learn_preview_started -= 10 ** 6
    _lg.update()
    assert not _lg.learn_previewing
    assert _lg.learn_playhead_tt == 86 * practice.BAR_TT
    # practice starts at trim START (not playhead), 1-bar lead,
    # and does NOT auto-loop (engine loop stays unset)
    _lg.set_learn_playhead_tt(73 * practice.BAR_TT)
    _lg.start_trim_loop()
    assert _lg.mode == "play" and _lg.loop_section is not None
    assert _lg.engine.loop is None
    assert _lg.loop_section.tt0 == 60 * practice.BAR_TT
    _lead_start, _loop_end = _lg._loop_bounds_musical(
        _lg.loop_section)
    assert abs(_lead_start - _chart.tempo_map.tt_to_sec(
        59 * practice.BAR_TT)) < 1e-6
    assert abs(_lg.pos - _lead_start) < 0.05, _lg.pos
    # notes outside trim are skipped, inside playable
    assert all(ns.state == "skipped" for ns in _lg.note_states
               if not (60 * practice.BAR_TT <= ns.note.tt
                       < 86 * practice.BAR_TT)
               and ns.state != "covered")
    # no pad notes in practice: drawn notes are ONLY heads inside
    # [trim_start, trim_end) -- count-in shows no pre-trim notes,
    # and looking ahead past the end shows no post-trim notes.
    # Preview scrub still shows the full chart.
    _t0, _t1 = _lg.learn_trim_times()
    for _pos in (_lead_start, _t0, _t1 - 0.1):
        _vis = renderer._visible_note_states(_lg, _pos, 30.0)
        assert _vis and all(_t0 <= ns.note.t < _t1 for ns in _vis), \
            (_pos, [(ns.note.tt, ns.state) for ns in _vis[:5]])
    _vis_prev = renderer._visible_note_states(
        _lg, _t1 - 0.1, 30.0, preview=True)
    assert any(ns.note.t >= _t1 for ns in _vis_prev)
    _vis_prev = renderer._visible_note_states(
        _lg, _lead_start, 30.0, preview=True)
    assert any(ns.note.t < _t0 for ns in _vis_prev)
    # pad notes are not judged either: pressing at a pre/post
    # note's exact time changes no counts
    _pad = [ns for ns in _lg.note_states
            if ns.state == "skipped" and not ns.note.covered]
    assert _pad
    for _ns in (_pad[0], _pad[-1]):
        _lg.engine.seek(_ns.note.t / _lg.speed)
        _lg.press_lane(_ns.note.lane)
        assert sum(_lg.counts.values()) == 0, _lg.counts
        assert _ns.state == "skipped"
    # crossing holds: head before trim -> inactive (hidden);
    # head inside, tail past end -> tail clipped to trim end
    import types as _tmod
    _before = _tmod.SimpleNamespace(t=_t0 - 1.0, dur=3.0)
    _cross = _tmod.SimpleNamespace(t=_t1 - 1.0, dur=3.0)
    assert not _lg._active(_before)
    assert _lg._active(_cross)
    assert _lg.note_tail_time(_cross) == _t1
    # practice denominator counts only trim notes
    assert _lg.total_notes == sum(
        2 if _ihn(ns.note) else 1 for ns in _lg.note_states
        if ns.state != "covered" and _t0 <= ns.note.t < _t1)
    _lg.exit_section_loop()
    assert _lg.mode == "learning" and _lg.learn_trim == (60, 86)
    # accuracy < 60% plays are not recorded into learning
    # stats (user rule 2026-12-17): all-miss finish records none
    _lg2 = Game(ClockEngine(), has_audio=False)
    _lg2.stats = {}
    _lg2.load(f"{FILES}/7725.vos")
    _lg2.engine.seek(_lg2.chart.duration / _lg2.speed + 1)
    _lg2.update()       # natural finish, everything missed
    assert _lg2.counts["MISS"] > 0
    _plays2 = practice.recorded_plays(_lg2.stats,
                                      _lg2.chart.song_key)
    assert len(_plays2) == 0
    # learning screen renders (1080x720) with click regions
    _surf = pygame.Surface((1080, 720))
    renderer.draw(_surf, _lg, 120, 120)
    assert _lg.learn_geom and _lg.learn_geom["x1"] > \
        _lg.learn_geom["x0"]
    # anchor handles outrank the playhead handle (playhead parked
    # at trim start must not steal the start anchor's grab area)
    import types as _types
    _fake_app = _types.SimpleNamespace(click_regions=[])
    renderer.draw(_surf, _lg, 120, 120, _fake_app)
    _drag = [d for _r, a, d in _fake_app.click_regions
             if a == "learn_drag"]
    assert _drag[-2:] == ["start", "end"], _drag
    assert ("learn_loop", None) in [
        (a, d) for _r, a, d in _fake_app.click_regions]
    # integrated screen: histogram panel sits right of the field
    assert _lg.learn_geom["panel"][0] > 480, _lg.learn_geom
    assert _lg.learn_geom["x0"] > _lg.learn_geom["panel"][0]
    _preview_panel = tuple(_lg.learn_geom["panel"])
    # scrubbing moves the frozen-chart preview position
    _lg.set_learn_playhead_tt(65 * practice.BAR_TT)
    _pos65 = _lg.learn_preview_pos
    assert abs(_pos65 - _chart.tempo_map.tt_to_sec(
        65 * practice.BAR_TT)) < 1e-9
    _lg.set_learn_playhead_tt(80 * practice.BAR_TT)
    assert _lg.learn_preview_pos > _pos65 + 10
    renderer.draw(_surf, _lg, 120, 120, _fake_app)
    # Space preview: playhead advances, toggle pauses back to scrub
    _lg.set_learn_playhead_tt(73 * practice.BAR_TT)
    _lg.start_learn_preview()
    assert _lg.learn_previewing
    _lg._learn_preview_started -= 1.0
    _lg.update()
    assert _lg.learn_playhead_tt > 73 * practice.BAR_TT
    _lg.toggle_learn_preview()
    assert not _lg.learn_previewing
    # practice keeps the learning panel (display-only, no
    # click regions) with the playhead tracking position
    _lg.start_trim_loop()
    assert _lg.learn_playhead_tt == 60 * practice.BAR_TT
    _fake_app.click_regions = []
    renderer.draw(_surf, _lg, 120, 120, _fake_app)
    assert not [a for _r, a, _d in _fake_app.click_regions
                if a.startswith("learn_")]
    # panel occupies the SAME rect in preview and practice
    assert tuple(_lg.learn_geom["panel"]) == _preview_panel, (
        _preview_panel, _lg.learn_geom["panel"])
    assert tuple(renderer._learning_panel_rect(1080, 720)) == \
        _preview_panel
    # panel body is cached (practice fps): same cache object on
    # redraw, rebuilt when the trim changes; learn_stats cached
    _cache1 = renderer._learn_panel_cache
    renderer.draw(_surf, _lg, 120, 120, _fake_app)
    assert renderer._learn_panel_cache is _cache1
    assert _lg.learn_stats() is _lg.learn_stats()
    _lg.learn_trim = (61, 86)
    renderer.draw(_surf, _lg, 120, 120, _fake_app)
    assert renderer._learn_panel_cache is not _cache1
    _lg.learn_trim = (60, 86)
    # panel cache crop must not overshoot its canvas at any
    # window size / content scale (rounding crash 2026-12-19:
    # separately-rounded origin+size vs canvas, off by a pixel)
    from ui import ScaledSurf as _SS, _scaled_draw as _sd, \
        content_transform as _ct
    for _size in ((1080, 1920), (1080, 720), (1920, 1080),
                  (800, 600), (3840, 2160), (720, 1280),
                  (1366, 768), (1024, 768)):
        for _sc in (1.0, 0.9, 0.826, 0.75, 0.5, 0.909, 0.683):
            _k = _ct(_size, _sc)[0]
            _canvas = pygame.Surface(
                (max(2, round(1080 * _k)),
                 max(2, round(720 * _k))))
            renderer._learn_panel_cache = None
            renderer.ui_scale = _k
            with _sd(_k):
                renderer.draw(_SS(_canvas, _k), _lg, 120, 120)
    renderer.ui_scale = 1.0
    renderer._learn_panel_cache = None
    # learning geometry == normal gameplay geometry at 1080x720:
    # same lane geometry, same field rect, panel = side panel area
    assert renderer._learning_panel_rect(1080, 720) == \
        renderer._side_panel_rect(1080, 720)
    assert renderer._learning_field_rect(1080, 720) == \
        renderer._field_rect(1080, 720)
    _gx0, _glw, _gjy = renderer._lane_geometry(1080, 720)
    assert tuple(renderer._field_rect(1080, 720)) == \
        (_gx0 - 8, 0, _glw * 7 + 16, _gjy + 120)
    assert tuple(renderer._side_panel_rect(1080, 720)) == \
        (_gx0 + _glw * 7 + 44, 36,
         1080 - (_gx0 + _glw * 7 + 44) - 28, 628)
    _mid = _chart.tempo_map.tt_to_sec(73 * practice.BAR_TT)
    _lg.engine.seek(_mid / _lg.speed)
    _lg.update()
    assert abs(_lg.learn_playhead_tt
               - 73 * practice.BAR_TT) < practice.BAR_TT
    assert _lg.mode == "play"      # mid-trim: still practicing
    # reaching the trim end stops (no wrap) and returns to the
    # learning edit screen, trim kept, playhead at trim start;
    # practice data stays out of the last-5 stats
    _plays_before = len(practice.recorded_plays(
        _lg.stats, _chart.song_key))
    _end = _chart.tempo_map.tt_to_sec(86 * practice.BAR_TT)
    _lg.engine.seek((_end + 1.0) / _lg.speed)
    _lg.update()
    assert _lg.mode == "learning", _lg.mode
    assert _lg.loop_section is None and _lg.engine.loop is None
    assert _lg.learn_trim == (60, 86)
    assert _lg.learn_playhead_tt == 60 * practice.BAR_TT
    assert len(practice.recorded_plays(
        _lg.stats, _chart.song_key)) == _plays_before
    # Esc from learning returns to the song detail page
    _lg._was_playing = False   # entered from detail, not mid-play
    _lg.engine.pause()
    _esc_app = _types.SimpleNamespace(
        game=_lg, detail=object(), screen="game")
    _esc_app._to_detail_guarded = \
        lambda: App._to_detail_guarded(_esc_app)
    assert App._key_game(_esc_app, pygame.event.Event(
        pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=0)) is True
    assert _esc_app.screen == "detail"
finally:
    practice.save_stats = _orig_save_stats
print("learning histogram/trim ok")

# --demo autoplay: Gaussian sigma is in judged (real) ms at any
# BPM speed. 100% sigma=60 misses a handful; 50% learning trim
# practice sigma=30 must be clean (unscaled noise acted like
# sigma=50 at 50% speed and missed a note)
_demo_vos = os.path.normpath(os.path.join(
    os.path.dirname(__file__), "..", "songs", "demo", "demo.vos"))
_dg = Game(ClockEngine(), has_audio=False)
_dg.demo_sandbox = True
_dg.load(_demo_vos, speed=1.0)
_dg.demo_auto = True
_dg.demo_sigma_ms = 60.0
_t = 0.0
while _dg.mode == "play" and _t < _dg.chart.duration + 2:
    _dg.engine.seek(_t)
    _dg.update()
    _t += 1 / 240
print("demo 100% counts:", _dg.counts, "combo", _dg.max_combo)
assert _dg.mode == "results"
assert 3 <= _dg.counts["MISS"] <= 8, _dg.counts
assert _dg.counts["BAD"] <= 2, _dg.counts
_dg = Game(ClockEngine(), has_audio=False)
_dg.demo_sandbox = True
_dg.load(_demo_vos, speed=0.5)
_dg.mode = "learning"
_dg.learn_trim = (4, 8)
_dg.demo_auto = True
_dg.demo_clean = True   # practice offsets clamped: never miss
_dg.demo_sigma_ms = 30.0
_dg.start_trim_loop()
_t = _dg.pos
while _dg.mode == "play" and _t < _dg.chart.duration + 2:
    _dg.engine.seek(_t / 0.5)
    _dg.update()
    _t += 1 / 240
print("demo 50% practice counts:", _dg.counts,
      "combo", _dg.max_combo)
assert _dg.mode == "learning", _dg.mode
assert _dg.counts["MISS"] == 0 and _dg.counts["BAD"] == 0, \
    _dg.counts
print("demo autoplay ok")
print("select UX ok")
# static-frame cache: transient layers (held key cap, hit
# effect, ghost) present when the cache rebuilds mid-play
# (scroll change / resize / fullscreen) must not bake in --
# same bug class as the countdown "3" staying on screen
import time as _time
with tempfile.TemporaryDirectory() as _d:
    _st = library.load_settings(os.path.join(_d, "s.json"))
    _st["bg_animation"] = False
    _st["library_root"] = os.path.join(
        os.path.dirname(__file__), "..", "songs")
    library.save_settings = lambda s, p=None: None
    library.save_scores = lambda s, p=None: None
    _app = App(ClockEngine(), False, settings=_st,
               scores=library.load_scores(
                   os.path.join(_d, "sc.json")),
               index=library.LibraryIndex(
                   os.path.join(_d, "i.json")))
    _app.game.load(_demo_vos)
    _app.screen = "game"
    _app.game.mode = "play"
    _app.game.engine.pause()
    _app.game.engine.seek(5.0)
    _app.game.message_until = 0
    _r = Renderer()
    def _frame(rend):
        dst = pygame.Surface((1920, 1080))
        rend.draw_frame(dst, _app, 120, 240, 1.0)
        return pygame.image.tostring(dst, "RGB")
    _frame(_r)                      # build static cache
    _app.game.held.add(3)
    _r.press_flash(3)
    _r._effects.append({"lane": 3, "grade": "PERFECT",
                        "t0": _time.perf_counter(),
                        "particles": []})
    _r.spawn_ghost(3, "PERFECT")
    _app.game.scroll = round(_app.game.scroll + 0.25, 2)
    _frame(_r)                      # rebuild while transient
    _app.game.held.clear()
    _r._pressed_until = [0] * 7
    _r._effects.clear()
    _r._ghosts.clear()
    _after = _frame(_r)
    assert _after == _frame(Renderer()), \
        "transient layer baked into static frame"
    print("static cache transient ok")

# O2Jam old OJM/OMC + missing difficulties (28/2671 regression):
# WAV samples must decode (synth used to skip non-ogg, muting
# old banks), and a chart with only HX must not list EX/NX
# (2671 NX used to parse the cover JPEG as a garbage chart)
import struct as _struct
import ojnchart as _ojn
import synth as _synth
with tempfile.TemporaryDirectory() as _d:
    _pcm = (np.sin(np.arange(4410) * 0.1) * 12000).astype("<i2").tobytes()
    _wh = bytearray(56)
    _struct.pack_into("<hhiihhii", _wh, 32, 1, 1, 44100, 88200, 2, 16, 0, len(_pcm))
    _ogg = 20 + 56 + len(_pcm)
    _ojm = os.path.join(_d, "x.ojm")
    with open(_ojm, "wb") as _f:
        _f.write(b"OJM\x00" + _struct.pack("<iiii", 65536, 20, _ogg, _ogg)
                 + bytes(_wh) + _pcm)
    class _C:
        ojm_path = _ojm
    _dec = _synth._ojn_decoded(_C(), 48000)
    assert 0 in _dec and abs(_dec[0]).max() > 0.1, _dec.keys()
    # header-only .ojn: HX only (levels 0/0/40, NX range empty)
    _hdr = bytearray(300)
    _hdr[4:7] = b"ojn"
    _struct.pack_into("<f", _hdr, 16, 120.0)
    _struct.pack_into("<hhh", _hdr, 20, 0, 0, 40)
    _struct.pack_into("<iiii", _hdr, 284, 300, 396, 396, 396)
    _ojn_path = os.path.join(_d, "x.ojn")
    with open(_ojn_path, "wb") as _f:
        _f.write(bytes(_hdr) + b"\xff\xd8\xff" + b"x" * 100)
    assert _ojn.available_diffs(_ojn_path) == ["HX"]
    assert _ojn.load_chart(_ojn_path + "#NX").notes == []
print("ojn old-format ok")

# ojn title/artist decoding: GBK/Big5/EUC-KR/hanja/kana cases
# from the o2mania pack audit (1376 headers). Chinese GBK titles
# that read as hangul must flip; real Korean must not.
def _ojn_hdr(title_raw, artist_raw, charter_raw=b""):
    _h = bytearray(300)
    _h[4:7] = b"ojn"
    _h[108:108 + len(title_raw)] = title_raw
    _h[172:172 + len(artist_raw)] = artist_raw
    _h[204:204 + len(charter_raw)] = charter_raw
    return _ojn._header(bytes(_h))
_cases = [
    ("七里香", "周杰伦", "gbk"), ("东风破", "周杰伦", "gbk"),
    ("快乐崇拜", "潘玮柏vs张韶涵", "gbk"),
    ("大地", "BEYOND", "gbk"), ("马龙白兰度", "刘德华", "gbk"),
    ("婚礼进行曲", "Tina", "gbk"),
    ("[百事]Identity", "封印ミ鬼精靈", "gbk"),
    ("第II天堂", "Jacob.Lin", "big5"),
    ("Free Night", "張震嶽", "big5"),
    ("Symphony No.40", "莫札特 Mozart", "big5"),
    ("福爾摩斯", "NoteFactory", "euc-kr"),
    ("春を待つ", "Islet", "euc-kr"),
    ("Victim", "서태지", "euc-kr"), ("Eyes", "바다", "euc-kr"),
    ("[SEasy]아름다운 날", "BeautifulDay", "euc-kr"),
    ("V3 (O2 Version)", "BeautifulDay", "ascii"),
]
for _t, _a, _enc in _cases:
    _h = _ojn_hdr(_t.encode(_enc), _a.encode(_enc))
    assert (_h["title"], _h["artist"]) == (_t, _a), (_t, _a, _h)
print("ojn title decoding ok")

# ojn gain staging: backing peak-normalizes to 0.89 and keysound
# clips share that gain (plus per-note vol/pan) instead of playing
# raw samples ~3x too loud over the BGM
import types as _types
_synth._ojn_gain_cache.clear()
_fake_samples = {1: np.full((4800, 2), 2.0, dtype=np.float32),
                 2: np.full((4800, 2), 1.0, dtype=np.float32)}
_real_decoded = _synth._ojn_decoded
_synth._ojn_decoded = lambda chart, sr, progress=None: _fake_samples
try:
    _note = _types.SimpleNamespace(sample_id=2, vol=136, pan=15,
                                   t=0.0)
    _chart = _types.SimpleNamespace(
        source_type=5, title="gain test", duration=1.0,
        ojm_path="fake.ojm", bgm_events=[(0.0, 1, 16, 7)],
        user_notes=[_note])
    _backing = _synth.render(_chart, include_user=False)
    assert abs(np.max(np.abs(_backing)) - 0.89) < 1e-5
    _clip = _synth.render_keysound_clips(_chart)[id(_note)]
    # note gain 1.4 x 0.65 keysound balance, backing gain
    # 0.89/2, pan 15 = full right
    assert abs(_clip[0, 1] - 1.4 * 0.65 * 0.89 / 2) < 1e-5, _clip[0]
    assert _clip[0, 0] < _clip[0, 1]
    # full mix (preview / keysound-off) shares the same gain
    # staging instead of renormalizing: BGM 2.0 + user 0.91 on
    # the right, all x backing gain 0.89/2
    _full = _synth.render(_chart, include_user=True)
    assert abs(_full[0, 1] - (2.0 + 1.4 * 0.65) * 0.89 / 2) < 1e-5, _full[0]
finally:
    _synth._ojn_decoded = _real_decoded
    _synth._ojn_gain_cache.clear()
print("ojn gain staging ok")

# last-play replay: record a formal run on the bundled demo,
# then play the inputs back and require identical judgment counts;
# replay finish must not overwrite the saved replay
import library as _lib
_demo = os.path.join(os.path.dirname(__file__), "..",
                     "songs", "demo", "demo.vos")
_rg = Game(ClockEngine(), has_audio=False)
_rg.load(_demo)
_events = []
for _i, _ns in enumerate(list(_rg.note_states)):
    if _ns.state == "covered":
        continue
    # off-frame press times near grade boundaries: replay must
    # judge at recorded t, not frame pos, or counts shift
    _off = (0.037, -0.041, 0.077, -0.083)[_i % 4]
    _events.append((_ns.note.t + _off, _ns.note.lane, 1))
    _events.append((_ns.note.t + _ns.note.dur + _off,
                    _ns.note.lane, 0))
for _t, _lane, _down in sorted(_events):
    _rg.engine.seek(max(0.0, _t) / _rg.speed)
    if _down:
        _rg.held.add(_lane)
        _rg.press_lane(_lane)
    else:
        _rg.key_up(_lane)
    _rg.update()
_rg.engine.seek(_rg.chart.duration / _rg.speed + 1)
_rg.update()
assert _rg.mode == "results", _rg.mode
_recorded_counts = dict(_rg.counts)
# finish writes nothing to disk; replay lives in memory
_saved = _rg.last_replay_data
assert _saved and "replay" in _rg.dirty_stores
assert _saved and _saved["inputs"], _saved
assert _saved["title"] == _rg.chart.title
_rg2 = Game(ClockEngine(), has_audio=False)
_rg2.load(_saved["path"], speed=_saved["speed_pct"] / 100,
          scroll=_saved["scroll"])
_rg2.start_replay_playback(_saved)
_t = 0.0
while _t < _rg2.chart.duration + 1.0 and _rg2.mode == "play":
    _t += 1 / 30  # coarse frames
    _rg2.engine.seek(_t / _rg2.speed)
    _rg2.update()
assert _rg2.mode == "results", _rg2.mode
assert _rg2.counts == _recorded_counts, \
    (_rg2.counts, _recorded_counts)
assert _rg2.last_replay_data is None   # replay never overwrites
print("last-play replay ok", _recorded_counts)

# accuracy < 60% formal run must NOT replace the last replay
# (same gate as leaderboard/learning, user rule 2026-12-19)
_rg3 = Game(ClockEngine(), has_audio=False)
_rg3.load(_demo)
_rg3.last_replay_data = _saved
_rg3.engine.seek(_rg3.chart.duration / _rg3.speed + 1)
_rg3.update()       # natural finish, everything missed
assert _rg3.mode == "results" and _rg3.counts["MISS"] > 0
assert _rg3.last_replay_data is _saved, \
    "low-accuracy run overwrote last replay"
assert "replay" not in _rg3.dirty_stores
print("last-play replay accuracy gate ok")

import practice as _practice
# memory-only state: finish/settings changes write nothing;
# exit flush (App.flush_all) writes every dirty store
with tempfile.TemporaryDirectory() as _d:
    _st = _lib.load_settings(os.path.join(_d, "settings.json"))
    _st["library_root"] = ""
    _app2 = App(ClockEngine(), False, settings=_st,
                scores={"songs": {}, "favorites": [], "recent": []},
                index=_lib.LibraryIndex(os.path.join(_d, "index.json")))
    _app2.settings["fps"] = 90
    _app2.save_all()
    _app2.game.stats = {"song": {"_plays": []}}
    _app2.game.dirty_stores.add("stats")
    _app2.game.last_replay_data = {"path": "x.vos", "title": "T",
                                  "inputs": [[0.1, 0, 1]]}
    _app2.game.dirty_stores.add("replay")
    # nothing on disk yet (settings/scores go to the data dir,
    # so check the env-redirected stats/replay paths + index)
    assert not os.path.exists(os.path.join(_d, "index.json"))
    _stats_path = os.environ["VOS_PRACTICE_STATS"]
    _replay_path = os.environ["VOS_LAST_REPLAY"]
    _before = {p: (os.path.getmtime(p) if os.path.exists(p) else None)
               for p in (_stats_path, _replay_path)}
    # settings/scores flush targets the real data dir: capture
    _written = {}
    _orig_ss, _orig_sc = _lib.save_settings, _lib.save_scores
    _lib.save_settings = lambda s, p=None: _written.update(settings=s)
    _lib.save_scores = lambda s, p=None: _written.update(scores=s)
    try:
        _app2.flush_all()
    finally:
        _lib.save_settings, _lib.save_scores = _orig_ss, _orig_sc
    assert _written["settings"]["fps"] == 90
    assert _written["scores"]["recent"] == []
    assert _practice.load_stats(_stats_path) == {"song": {"_plays": []}}
    assert _lib.load_last_replay()["title"] == "T"
    assert not _app2.dirty_stores and not _app2.game.dirty_stores
print("memory-only state + exit flush ok")

# regression: formal play -> watch the replay -> quit must
# still flush the fresh replay (replay finish used to clear
# the in-memory copy and re-read the stale/absent file)
with tempfile.TemporaryDirectory() as _d:
    _old_env = os.environ.get("VOS_LAST_REPLAY")
    _rp = os.path.join(_d, "last_replay.json")
    os.environ["VOS_LAST_REPLAY"] = _rp
    try:
        _st = _lib.load_settings(os.path.join(_d, "settings.json"))
        _st["library_root"] = ""
        _app3 = App(ClockEngine(), False, settings=_st,
                    scores={"songs": {}, "favorites": [],
                            "recent": []},
                    index=_lib.LibraryIndex(
                        os.path.join(_d, "index.json")))
        _fresh = {"path": _demo, "title": "FreshReplay",
                  "speed_pct": 100, "scroll": 1.0,
                  "keysound": True, "offset_ms": 0,
                  "judge_ms": [40, 80, 140],
                  "inputs": [[0.1, 0, 1], [0.2, 0, 0]]}
        # as finish_run + _record_finish leave it after a
        # formal run (nothing on disk yet)
        _app3.game.last_replay_data = _fresh
        _app3.game.dirty_stores.add("replay")
        _app3.last_replay = _fresh
        assert not os.path.exists(_rp)
        # watch the replay to the end
        _app3.game.load(_demo)
        _app3.game.start_replay_playback(_fresh)
        _app3.game.engine.seek(_app3.game.chart.duration + 1)
        _app3.game.update()
        assert _app3.game.mode == "results"
        assert _app3.game.last_replay_data is _fresh, \
            "replay finish cleared the fresh replay"
        assert _app3.last_replay is _fresh
        # exit flush writes it; next launch reads it back
        _orig_ss, _orig_sc = _lib.save_settings, _lib.save_scores
        _lib.save_settings = lambda s, p=None: None
        _lib.save_scores = lambda s, p=None: None
        try:
            _app3.flush_all()
        finally:
            _lib.save_settings, _lib.save_scores = \
                _orig_ss, _orig_sc
        assert os.path.exists(_rp), "last_replay.json not flushed"
        _back = _lib.load_last_replay()
        assert _back["title"] == "FreshReplay"
        assert _back["inputs"] == [[0.1, 0, 1], [0.2, 0, 0]]
        _app4 = App(ClockEngine(), False, settings=_st,
                    scores={"songs": {}, "favorites": [],
                            "recent": []},
                    index=_lib.LibraryIndex(
                        os.path.join(_d, "index2.json")))
        assert _app4.last_replay["title"] == "FreshReplay"
    finally:
        if _old_env is None:
            os.environ.pop("VOS_LAST_REPLAY", None)
        else:
            os.environ["VOS_LAST_REPLAY"] = _old_env
print("replay flush after replay playback ok")
print("ALL SMOKE TESTS PASSED (incl. library/app)")





def test_per_folder_filter():
    import library
    st = {}
    assert library.get_folder_filter(st, "@recent") == ""
    library.set_folder_filter(st, "@recent", "lv:5")
    library.set_folder_filter(st, "rock", "bpm>140")
    library.set_folder_filter(st, "@fav", "dream")
    assert library.get_folder_filter(st, "@recent") == "lv:5"
    assert library.get_folder_filter(st, "rock") == "bpm>140"
    assert library.get_folder_filter(st, "@fav") == "dream"
    library.set_folder_filter(st, "rock", "")
    assert library.get_folder_filter(st, "rock") == ""
    assert "rock" not in st["folder_filters"]
    print("per-folder filter ok")


test_per_folder_filter()


def test_per_folder_recent_filters():
    import library
    st = {}
    library.push_recent_filter(st, "lv:5", "@recent")
    library.push_recent_filter(st, "dream", "@fav")
    library.push_recent_filter(st, "bpm>140", "rock")
    library.push_recent_filter(st, "lv:9", "rock")
    library.push_recent_filter(st, "bpm>140", "rock")  # to front
    assert library.get_folder_recent_filters(st, "@recent") == ["lv:5"]
    assert library.get_folder_recent_filters(st, "@fav") == ["dream"]
    assert library.get_folder_recent_filters(st, "rock") == \
        ["bpm>140", "lv:9"]
    assert library.get_folder_recent_filters(st, "pop") == []
    # removing affects only that folder
    assert library.remove_recent_filter(st, "bpm>140", "rock")
    assert not library.remove_recent_filter(st, "dream", "rock")
    assert library.get_folder_recent_filters(st, "rock") == ["lv:9"]
    assert library.get_folder_recent_filters(st, "@fav") == ["dream"]
    # cap 20 per folder
    for i in range(25):
        library.push_recent_filter(st, f"q{i}", "pop")
    assert len(library.get_folder_recent_filters(st, "pop")) == 20
    assert library.get_folder_recent_filters(st, "@recent") == ["lv:5"]
    print("per-folder recent filters ok")


test_per_folder_recent_filters()

# results -> detail transition: glass blur cached per accent (no
# rebuild ping-pong), GC collected on results screen, preload
# re-render debounced on detail return
def test_results_to_detail_no_rebuild():
    import gc as _gc
    with tempfile.TemporaryDirectory() as _d:
        _st = library.load_settings(os.path.join(_d, "s.json"))
        _st["library_root"] = os.path.join(
            os.path.dirname(__file__), "..", "songs")
        _app = App(ClockEngine(), False, settings=_st,
                   scores=library.load_scores(
                       os.path.join(_d, "sc.json")),
                   index=library.LibraryIndex(
                       os.path.join(_d, "i.json")))
        _demo = os.path.join(os.path.dirname(__file__), "..",
                             "songs", "demo", "demo.vos")
        _app.game.load(_demo)
        _app.detail = {"path": _demo, "title": "t", "artist": "a",
                       "level": 7, "duration": 25.0,
                       "bpm_main": 120.0, "notes": 10,
                       "density": [1] * 16}
        _app.entries = [_app.detail]
        _r = Renderer()
        _dst = pygame.Surface((1080, 1920))
        _app.screen = "detail"
        _r.draw_frame(_dst, _app, 120, 240, 1.0)
        _cyan = _r._glass_blur
        _app.screen = "game"
        _app.game.mode = "results"
        _app.game.result = {"score": 1, "accuracy": 0.5,
                            "grade": "D", "max_combo": 1,
                            "counts": {}, "completion": 1.0,
                            "speed_pct": 100, "scroll": 1.0}
        _gc.disable()           # as during play
        _r.draw_frame(_dst, _app, 120, 240, 1.0)   # summary up
        _r.draw_frame(_dst, _app, 120, 240, 1.0)   # GC collect here
        assert _r._results_gc_for == id(_app.game.result)
        # GC must come back on results: leaving it disabled while
        # the summary idles let cyclic garbage grow unbounded
        # (8.6 GB / Not Responding after 30 min, 2026-12-24)
        assert _gc.isenabled(), "GC still disabled on results"
        # paused play and learning are idle screens too
        _app.game.mode = "play"
        _app.game.engine.playing = False
        _gc.disable()
        _r.draw_frame(_dst, _app, 120, 240, 1.0)
        assert _gc.isenabled(), "GC still disabled while paused"
        _app.game.mode = "learning"
        _gc.disable()
        _r.draw_frame(_dst, _app, 120, 240, 1.0)
        assert _gc.isenabled(), "GC still disabled in learning"
        # actually playing keeps GC off
        _app.game.mode = "play"
        _app.game.engine.playing = True
        _r.draw_frame(_dst, _app, 120, 240, 1.0)
        assert not _gc.isenabled(), "GC enabled during play"
        _app.game.engine.playing = False
        _app.game.mode = "results"
        _app._preload_at = 0.0
        _app._to_detail_guarded()
        assert _app.screen == "detail"
        assert _app._preload_at > time.perf_counter(), \
            "preload re-render not debounced on detail return"
        _r.draw_frame(_dst, _app, 120, 240, 1.0)
        assert _r._glass_blur[0] == _cyan[0] and \
            _r._glass_blur[1] is _cyan[1], \
            "detail glass blur rebuilt after results"
        _gc.enable()
    print("results->detail transition ok")


test_results_to_detail_no_rebuild()


def test_per_song_memory_retention():
    # each song played used to pin hundreds of MB: unbounded
    # _ojn_sample_cache, per-note clip copies, retained template
    # cache, and last song's audio held at select/menu
    import numpy as _np
    import synth as _synth
    # ojn sample cache is byte-capped LRU
    _saved = list(_synth._ojn_sample_cache.items())
    try:
        _synth.set_sample_cache_mb(1024)
        assert _synth._OJN_CACHE_MAX_BYTES == 1024 * 1024 * 1024
        _synth._ojn_sample_cache.clear()
        for i in range(4):      # 160 MB each, 640 MB total
            _synth._ojn_sample_cache[f"fake{i}"] = {
                0: _np.zeros((20_000_000, 2), dtype=_np.float32)}
        assert len(_synth._ojn_sample_cache) == 4
        # lowering the cap evicts immediately (LRU first)
        _synth.set_sample_cache_mb(256)
        assert _synth._OJN_CACHE_MAX_BYTES == 256 * 1024 * 1024
        assert list(_synth._ojn_sample_cache) == ["fake3"]
        _synth.set_sample_cache_mb("junk")   # -> 1024
        assert _synth._OJN_CACHE_MAX_BYTES == 1024 * 1024 * 1024
    finally:
        _synth.set_sample_cache_mb(1024)
        _synth._ojn_sample_cache.clear()
        _synth._ojn_sample_cache.update(_saved)
    # demo song: clips deduped/shared, template cache dropped,
    # release_song frees chart/audio, app update at select too
    _demo = os.path.join(os.path.dirname(__file__), "..",
                         "songs", "demo", "demo.vos")
    _g = Game(ClockEngine(), False)
    _g.load(_demo, autoplay=False)
    _uniq = {id(a) for a in _g._clips.values()}
    assert len(_uniq) < len(_g._clips), "clips not deduped"
    assert _g._template_cache == {}, "template cache retained"
    _g.release_song()
    assert _g.chart is None and _g._clips == {} \
        and _g._render_cache == {} and _g.engine.buf is None
    print("per-song memory retention ok")


test_per_song_memory_retention()


def test_bullettime():
    # bullet-time practice: normal speed to the GREAT window,
    # then exponential creep that never crosses the line;
    # position judgment; trim-segment entry from learning
    from bullettime import BulletTime, MIN_DIST
    import practice as _practice
    from voschart import Chart, Note, TempoMap

    def mk(tt, lane, dur_tt=0, long=False):
        n = Note(tt=tt, dur_tt=dur_tt, pitch=60, channel=0,
                 program=0, vol=100, lane=lane, is_user=True,
                 is_long=long)
        n.t, n.dur = tt / 768 * 0.5, dur_tt / 768 * 0.5
        return n

    def advance(bt, secs=5.0):
        for _ in range(int(secs * 120)):
            bt.update(1 / 120)

    def near(bt, t):
        # asymptotic approach: just short of the stop point
        return t - 0.01 < bt.pos < t

    notes = [mk(1536, 0), mk(3072, 1, 3072, True),
             mk(7680, 2), mk(7680, 3),
             mk(9216, 4, 1536, True), mk(9984, 5)]
    chart = Chart(title="synth", artist="", level=1, source_type=2,
                  notes=notes,
                  tempo_map=TempoMap.from_events([(0, 500000)]),
                  duration=8.0)
    g = Game(ClockEngine(), False)
    bt = BulletTime(g)
    bt.start(chart)
    # normal speed before GREAT: 0.5s in, pos is 0.5 (no easing)
    advance(bt, 0.5)
    assert abs(bt.pos - 0.5) < 1e-9
    # long wait: creeps to just short of the line, never crosses
    advance(bt, 30)
    assert bt._waiting_for_press() and near(bt, 1.0)
    assert 1.0 - bt.pos >= MIN_DIST - 1e-12
    p = bt.pos
    bt.press_lane(3)                    # wrong: no advance
    assert bt.wrong == 1 and bt.pos == p and g.combo == 0
    g.held.add(0); bt.press_lane(0)     # correct in GREAT clears
    g.held.discard(0); bt.update(1 / 120)
    advance(bt)
    assert near(bt, 2.0) and bt._waiting_for_press()
    g.held.add(1); bt.press_lane(1)     # hold head
    advance(bt, 0.3)
    p = bt.pos
    assert 2.0 < p < 4.0
    g.held.discard(1)                  # early release freezes
    advance(bt, 2)
    assert abs(bt.pos - p) < 1e-9
    g.held.add(1); bt.press_lane(1)     # re-press resumes
    advance(bt, 10)
    assert near(bt, 4.0) and bt._waiting_for_release()
    advance(bt, 10)
    assert bt.pos < 4.0                 # holding: creep, no clear
    g.held.discard(1); bt.update(1 / 120)
    assert bt.cleared == 3              # tap + head + tail
    advance(bt)
    assert near(bt, 5.0)
    g.held.add(2); bt.press_lane(2)     # chord partial: waits
    advance(bt, 1)
    assert bt.pos < 5.0 and bt._waiting_for_press()
    g.held.add(3); bt.press_lane(3)
    g.held.discard(2); g.held.discard(3); bt.update(1 / 120)
    advance(bt)
    assert near(bt, 6.0)
    g.held.add(4); bt.press_lane(4)     # hold, tap inside its span
    advance(bt)
    assert near(bt, 6.5) and bt._waiting_for_press()
    g.held.add(5); bt.press_lane(5)
    g.held.discard(5); bt.update(1 / 120)
    advance(bt)
    assert near(bt, 7.0) and bt._waiting_for_release()
    g.held.discard(4); bt.update(1 / 120)
    assert bt.finished and bt.cleared == bt.total == 8
    bt.exit()
    assert g._judge_pos is None
    # trim segment: only groups inside [t0, t1), hold tail
    # clipped at t1, 1-bar lead-in, return_to learning
    g = Game(ClockEngine(), False)
    bt = BulletTime(g)
    section = _practice.Section(idx=-1, tt0=3072, tt1=6144,
                                t0=2.0, t1=4.0, user_count=1)
    bt.start(chart, section=section, return_to="learning")
    assert bt.total == 2 and len(bt.groups) == 1
    assert bt.pos == 0.0                # lead-in from bar 0
    advance(bt)
    assert near(bt, 2.0)
    g.held.add(1); bt.press_lane(1)
    advance(bt, 10)
    assert near(bt, 4.0) and bt._waiting_for_release()
    g.held.discard(1); bt.update(1 / 120)
    assert bt.finished and bt.cleared == 2
    assert bt.return_to == "learning"
    bt.exit()
    assert g.loop_section is None
    # demo chart: full auto-clear reaches completion
    g = Game(ClockEngine(), False)
    bt = BulletTime(g)
    bt.start(load_chart(os.path.join(
        os.path.dirname(__file__), "..", "songs", "demo",
        "demo.vos")), scroll=1.5)
    steps = 0
    while not bt.finished and steps < 200000:
        steps += 1
        if bt._waiting_for_press():
            for ns in list(bt.remaining):
                g.held.add(ns.note.lane)
                bt.press_lane(ns.note.lane)
        elif bt._waiting_for_release():
            for ns in list(bt.active_holds):
                g.held.discard(ns.note.lane)
            bt.update(1 / 120)
        else:
            hold_lanes = {ns.note.lane for ns in bt.active_holds}
            for lane in list(g.held):
                if lane not in hold_lanes:
                    g.held.discard(lane)
            g.held.update(hold_lanes)
            # buffered presses for the next group speed this up
            bt.update(1 / 120)
    assert bt.finished and bt.cleared == bt.total
    # App entry: learning Shift+Enter = bullet time over trim,
    # plain Enter = practice, Esc back to learning edit; detail
    # Shift+F7 is just learning (no full-song bullet time)
    with tempfile.TemporaryDirectory() as d:
        settings = library.load_settings(
            os.path.join(d, "settings.json"))
        app = App(ClockEngine(), False, settings=settings,
                  scores={}, index=library.LibraryIndex(
                      os.path.join(d, "index.json")))
        demo = os.path.join(os.path.dirname(__file__), "..",
                            "songs", "demo", "demo.vos")
        app.game.load(demo)
        app.game.stats = {}
        app.game.enter_learning()
        app.screen = "game"
        app.handle_key(pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_RETURN, mod=0,
            unicode="\r"))
        assert app.game.mode == "play" and \
            app.game.loop_section is not None   # practice
        app.handle_key(pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=0,
            unicode=""))
        app.handle_key_up(pygame.event.Event(
            pygame.KEYUP, key=pygame.K_ESCAPE))
        assert app.game.mode == "learning"
        app.handle_key(pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_RETURN,
            mod=pygame.KMOD_SHIFT, unicode="\r"))
        assert app.game.mode == "bullettime"
        assert app.bullettime.return_to == "learning"
        assert app.bullettime.total > 0
        app.handle_key(pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=0,
            unicode=""))
        app.handle_key_up(pygame.event.Event(
            pygame.KEYUP, key=pygame.K_ESCAPE))
        assert app.game.mode == "learning"
        assert app.screen == "game"
        # detail Shift+F7: learning only, never bullet time
        app.screen = "detail"
        app.detail = {"path": demo, "title": "demo"}
        calls = []
        app.start_play = lambda learning=False: \
            calls.append(learning) or True
        app.handle_key(pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_F7,
            mod=pygame.KMOD_SHIFT, unicode=""))
        assert calls == [True] and app.game.mode != "bullettime"
        assert not hasattr(app, "start_bullettime")
    print("bullettime ok")


test_bullettime()


def test_random_focus_and_restore():
    """F6 random puts focus on song list; startup restores the
    previous session's cursor song + folder, missing -> Recent."""
    import copy as _copy
    with tempfile.TemporaryDirectory() as d:
        for sub, names in (("a", ("1.vos", "2.vos")),
                           ("b", ("3.vos", "4.vos"))):
            os.makedirs(os.path.join(d, sub))
            for n in names:
                shutil.copy(os.path.join(FILES, "7725.vos"),
                            os.path.join(d, sub, n))

        def make(saved):
            st = _copy.deepcopy(library.DEFAULT_SETTINGS)
            st.update(saved)
            st["library_root"] = d
            idx = library.LibraryIndex(
                os.path.join(d, "idx.json"))
            app = App(ClockEngine(), False, settings=st,
                      scores={"songs": {}, "favorites": [],
                              "recent": []}, index=idx)
            for _ in range(100):
                app.update()
                if not app.scan_state and not app._restore_pending:
                    break
                time.sleep(0.02)
            app.update()
            return app

        app = make({})
        app.switch_folder("b")
        app._move_cursor(1)
        assert app.selected["file_name"] == "4.vos"
        assert app.settings["last_selected_folder"] == "b"
        saved = dict(app.settings)
        # random from folders focus -> list focus, Esc back too
        app.screen = "select"
        app.set_focus("folders")
        app.start_random(span=0.01)
        assert app.focus == "list"
        app.roulette["until"] = 0
        app.update()
        assert app.screen == "detail"
        app.handle_key(pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=0, unicode=""))
        assert app.screen == "select" and app.focus == "list"
        # restart lands on last cursor song in its folder;
        # go through load_settings (real startup path: unknown
        # keys are dropped there, which once ate last_selected_*)
        spath = os.path.join(d, "settings.json")
        with open(spath, "w") as f:
            json.dump(saved, f)
        loaded = library.load_settings(spath)
        assert loaded["last_selected_folder"] == "b"
        assert loaded["folder_cursors"].get("b", "").endswith("4.vos")
        app2 = make(loaded)
        assert app2.folder == "b" and app2.focus == "list"
        assert app2.selected["file_name"] == "4.vos"
        app2._move_cursor(-1)
        assert app2.selected["file_name"] == "3.vos"
        # per-folder cursor memory: a -> b -> a restores each
        app2.switch_folder("a")
        app2._move_cursor(1)
        assert app2.selected["file_name"] == "2.vos"
        app2.switch_folder("b")
        assert app2.selected["file_name"] == "3.vos"
        app2.switch_folder("a")
        assert app2.selected["file_name"] == "2.vos"
        # remembered song filtered out -> clamped, no crash
        library.set_folder_filter(app2.settings, "b", "id:4")
        app2.switch_folder("b")
        assert app2.selected["file_name"] == "4.vos"
        library.set_folder_filter(app2.settings, "b", "")
        # selection made in Recent restores Recent
        app2.scores["recent"] = [os.path.join(d, "a", "1.vos")]
        app2.switch_folder("@recent")
        assert app2.selected["file_name"] == "1.vos"
        saved_r = dict(app2.settings)
        assert saved_r["last_selected_folder"] == "@recent"
        app_r = make(saved_r)
        # scores not carried in make(): song absent from Recent
        # list, restore retries its real folder
        assert app_r.selected["file_name"] == "1.vos"
        # missing song falls back to Recent
        saved["last_selected_path"] = os.path.join(d, "b", "gone.vos")
        app3 = make(saved)
        assert app3.folder == "@recent"
        assert app3._restore_pending is None
    print("random focus + restore ok")


test_random_focus_and_restore()


def test_play_mode():
    """Play mode Normal/Mirror/Random lane mapping: settings
    persistence, mirror + seeded random, keysound follows the
    note, stats stay on original lanes (tt-keyed), replay
    round-trip with seed, old replay JSON = normal, learning
    page fixes one seed (preview/practice/bullet time share
    it, restarts reuse it, re-entry picks a new one), formal
    play reshuffles every start."""
    import playmode as _pm
    demo = os.path.join(os.path.dirname(__file__), "..",
                        "songs", "demo", "demo.vos")
    # settings: default normal, junk -> normal, row present
    with tempfile.TemporaryDirectory() as d:
        sp = os.path.join(d, "settings.json")
        st = library.load_settings(sp)
        assert st["play_mode"] == "normal"
        # write directly: earlier tests leave save_settings stubbed
        st["play_mode"] = "bogus"
        with open(sp, "w") as f:
            json.dump(st, f)
        assert library.load_settings(sp)["play_mode"] == "normal"
        st["play_mode"] = "mirror"
        with open(sp, "w") as f:
            json.dump(st, f)
        assert library.load_settings(sp)["play_mode"] == "mirror"
        app = App(ClockEngine(), False, settings=st, scores={},
                  index=library.LibraryIndex(
                      os.path.join(d, "index.json")))
        assert ("value", "Play mode", "play_mode") \
            in app.settings_rows()
        assert app.game.play_mode == "mirror"
        _orig = (library.save_settings, library.save_scores)
        library.save_settings = lambda s, p=None: None
        library.save_scores = lambda s, p=None: None
        try:
            app._adjust_setting("play_mode", 1)
        finally:
            library.save_settings, library.save_scores = _orig
        assert st["play_mode"] == "random"
        assert app.game.play_mode == "random"
    # helper: mirror, random seed reproducibility, bijection
    assert _pm.lane_map("mirror") == ([6, 5, 4, 3, 2, 1, 0], None)
    m1, s1 = _pm.lane_map("random", 12345)
    m2, _ = _pm.lane_map("random", 12345)
    assert m1 == m2 and sorted(m1) == list(range(7))
    assert _pm.normalize("junk") == "normal"
    # mirror session: lanes flipped, orig preserved, re-apply
    # from orig (cached chart reuse does not double-map)
    g = Game(ClockEngine(), False)
    g.load(demo)
    orig = [(n.tt, n.lane) for n in g.chart.user_notes]
    g.play_mode = "mirror"
    g.start_countdown(0)
    assert all(n.lane == 6 - n.orig_lane
               for n in g.chart.user_notes if 0 <= n.orig_lane <= 6)
    g.start_countdown(0)
    assert all(n.lane == 6 - n.orig_lane
               for n in g.chart.user_notes if 0 <= n.orig_lane <= 6)
    g.play_mode = "normal"
    g.start_countdown(0)
    assert [(n.tt, n.lane) for n in g.chart.user_notes] == orig
    # keysound follows the note: pressing the mapped lane plays
    # that note's clip (clips keyed by note identity)
    g.play_mode = "mirror"
    g.start_countdown(0)
    ns = next(s for s in g.note_states
              if s.state == "pending" and s.note.orig_lane != 3)
    played = []
    g.engine.play_voice = lambda buf, vid: played.append(buf)
    g.engine.seek(ns.note.t / g.speed)
    g.held.add(ns.note.lane)
    g.press_lane(ns.note.lane)
    assert g.counts["PERFECT"] == 1
    assert played and played[-1] is g._clips[id(ns.note)]
    # stats recorded by tt (original lane): run events carry
    # the chart tt regardless of mapping
    assert g._run_events == [[ns.note.tt, 0]] or \
        g._run_events[0][0] == ns.note.tt
    # random formal run -> replay carries mode+seed and the
    # playback reproduces mapping + counts; inputs are physical
    g = Game(ClockEngine(), False)
    g.load(demo)
    g.play_mode = "random"
    g.start_countdown(0)
    seed, mapping = g.play_seed, list(g.lane_map)
    assert seed is not None and sorted(mapping) == list(range(7))
    events = []
    for ns in list(g.note_states):
        if ns.state == "covered":
            continue
        events.append((ns.note.t, ns.note.lane, 1))
        events.append((ns.note.t + ns.note.dur, ns.note.lane, 0))
    for t, lane, down in sorted(events):
        g.engine.seek(max(0.0, t) / g.speed)
        if down:
            g.held.add(lane)
            g.press_lane(lane)
        else:
            g.key_up(lane)
        g.update()
    g.engine.seek(g.chart.duration / g.speed + 1)
    g.update()
    assert g.mode == "results" and g.counts["MISS"] == 0
    saved = g.last_replay_data
    assert saved["play_mode"] == "random"
    assert saved["play_seed"] == seed
    counts = dict(g.counts)
    g2 = Game(ClockEngine(), False)
    g2.load(saved["path"])
    g2.start_replay_playback(saved)
    assert g2.lane_map == mapping and g2.play_seed == seed
    t = 0.0
    while t < g2.chart.duration + 1.0 and g2.mode == "play":
        t += 1 / 30
        g2.engine.seek(t / g2.speed)
        g2.update()
    assert g2.counts == counts, (g2.counts, counts)
    # old replay JSON without play fields = normal mapping
    old = {k: v for k, v in saved.items()
           if k not in ("play_mode", "play_seed")}
    g3 = Game(ClockEngine(), False)
    g3.load(old["path"])
    g3.play_mode = "mirror"     # setting must not leak into replay
    g3.start_replay_playback(old)
    assert g3.session_play_mode == "normal"
    assert g3.lane_map == list(range(7))
    assert all(n.lane == n.orig_lane for n in g3.chart.user_notes
               if 0 <= n.orig_lane <= 6)
    # learning page: entry fixes one seed, preview already
    # mapped, practice repeats/restarts reuse it
    g = Game(ClockEngine(), False)
    g.load(demo)
    g.stats = {}
    g.play_mode = "mirror"
    g.enter_learning()
    assert all(n.lane == 6 - n.orig_lane
               for n in g.chart.user_notes if 0 <= n.orig_lane <= 6)
    g.start_trim_loop()
    assert all(n.lane == 6 - n.orig_lane
               for n in g.chart.user_notes if 0 <= n.orig_lane <= 6)
    g.exit_section_loop()
    g.exit_learning()
    # leaving restores the pre-entry (identity) mapping
    assert all(n.lane == n.orig_lane for n in g.chart.user_notes
               if 0 <= n.orig_lane <= 6)
    g.play_mode = "random"
    g.enter_learning()
    learn_seed, learn_map = g.play_seed, list(g.lane_map)
    assert learn_seed is not None
    assert g.learn_play_seed == learn_seed
    assert all(n.lane == learn_map[n.orig_lane]
               for n in g.chart.user_notes if 0 <= n.orig_lane <= 6)
    for _ in range(3):
        g.start_trim_loop()     # Enter repeat inside the page
        assert g.play_seed == learn_seed
        assert g.lane_map == learn_map
        g.restart()             # restart of the practice pass
        assert g.play_seed == learn_seed
        assert g.lane_map == learn_map
        g.exit_section_loop()
        assert g.mode == "learning"
        assert g.lane_map == learn_map   # preview still mapped
    # bullet time inside the page shares the seed; F2/Enter
    # restart and re-start from learning reuse it too
    from bullettime import BulletTime
    bt = BulletTime(g)
    bt.start(g.chart, return_to="learning")
    assert g.play_seed == learn_seed and g.lane_map == learn_map
    assert all(ns.note.lane == learn_map[ns.note.orig_lane]
               for _t, members in bt.groups for ns in members)
    for _ in range(3):
        bt.restart()
        assert g.play_seed == learn_seed
        assert g.lane_map == learn_map
    bt.exit()
    g.mode = "learning"         # app handler parks it here
    bt.start(g.chart, return_to="learning")
    assert g.play_seed == learn_seed and g.lane_map == learn_map
    bt.exit()
    g.mode = "learning"
    # leaving + re-entering picks a new seed
    g.exit_learning()
    seeds = set()
    for _ in range(5):
        g.enter_learning()
        seeds.add(g.play_seed)
        g.exit_learning()
    assert len(seeds) > 1
    # formal play still reshuffles every start
    seeds = set()
    for _ in range(5):
        g.start_countdown(0)
        seeds.add(g.play_seed)
    assert len(seeds) > 1
    # bullet time outside learning: restart reuses its session
    g = Game(ClockEngine(), False)
    g.load(demo)
    g.play_mode = "mirror"
    bt = BulletTime(g)
    bt.start(g.chart)
    assert all(ns.note.lane == 6 - ns.note.orig_lane
               for _t, members in bt.groups for ns in members)
    bt.exit()
    g.play_mode = "random"
    bt.start(g.chart)
    seed = g.play_seed
    for _ in range(3):
        bt.restart()
        assert g.play_seed == seed
        assert sorted(g.lane_map) == list(range(7))
    bt.exit()
    print("play mode ok")


test_play_mode()
