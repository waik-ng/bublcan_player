"""Play mode lane mapping: Normal / Mirror / Random.

Mapping is a permutation of the 7 lanes applied to user notes at
session start. Formal play reshuffles Random every start; the
learning page fixes one seed on entry (preview, practice and
bullet time share it, restarts inside the page reuse it, leaving
and re-entering picks a new one). Notes keep their identity --
only ``lane``
changes, ``orig_lane`` remembers the chart lane -- so keysound
clips (keyed by note) follow the note, covered-note filtering
(already done at parse time on original lanes) is unaffected,
and learning stats (keyed by tt) stay on original lanes. A
permutation is bijective, so mapping creates no new same-lane
collisions. Prepared/cached charts are safe to reuse: applying
a new map always starts from ``orig_lane``.
"""
from __future__ import annotations
import random

MODES = ("normal", "mirror", "random")
LABELS = {"normal": "Normal", "mirror": "Mirror", "random": "Random"}


def normalize(value):
    """Saved play mode, junk/missing -> normal."""
    return value if value in MODES else "normal"


def lane_map(mode, seed=None):
    """(map, seed): map[original lane] = played lane.

    Random is a pure shuffle; the seed is generated when not
    given and returned so a replay can reproduce the mapping.
    """
    mode = normalize(mode)
    if mode == "mirror":
        return [6 - lane for lane in range(7)], None
    if mode == "random":
        if seed is None:
            seed = random.randrange(2 ** 31)
        perm = list(range(7))
        random.Random(seed).shuffle(perm)
        return perm, seed
    return list(range(7)), None


def capture(chart):
    """Remember original lanes once, before any mapping."""
    if chart is None:
        return
    for note in chart.user_notes:
        if getattr(note, "orig_lane", None) is None:
            note.orig_lane = note.lane


def apply(chart, mapping):
    """Point every user note at its mapped lane (from orig)."""
    capture(chart)
    if chart is None:
        return
    for note in chart.user_notes:
        if 0 <= note.orig_lane <= 6:
            note.lane = mapping[note.orig_lane]
