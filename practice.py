"""Learning mode data layer: chart sections + per-section error stats.

A chart is split into sections of a few bars.  Every play (full song
or section loop) records hits/misses per section; sections whose
accuracy stays low are the ones worth looping in practice.  Stats
persist as JSON so weak spots survive between sessions.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass

from voschart import TT_PER_QUARTER


@dataclass
class Section:
    idx: int
    tt0: int
    tt1: int
    t0: float          # musical seconds at 100%
    t1: float
    user_count: int    # playable notes in this section
    label_override: str = None

    @property
    def label(self) -> str:
        if self.label_override:
            return self.label_override
        return f"Section {self.idx + 1}  {fmt_time(self.t0)}-{fmt_time(self.t1)}"


def fmt_time(sec: float) -> str:
    sec = max(sec, 0)
    return f"{int(sec // 60)}:{int(sec % 60):02d}"


def make_sections(chart, bars_per_section: int = 4,
                  beats_per_bar: int = 4) -> list:
    """Split chart into fixed-bar sections (4/4 assumed; the embedded
    MIDI carries no time-signature meta in observed files)."""
    section_tt = bars_per_section * beats_per_bar * TT_PER_QUARTER
    end_tt = max((n.tt + n.dur_tt for n in chart.notes), default=0)
    n_sections = max(1, (end_tt + section_tt - 1) // section_tt)
    sections = []
    for i in range(n_sections):
        tt0, tt1 = i * section_tt, (i + 1) * section_tt
        count = sum(1 for n in chart.notes
                    if n.is_user and not n.covered and tt0 <= n.tt < tt1)
        sections.append(Section(
            idx=i, tt0=tt0, tt1=tt1,
            t0=chart.tempo_map.tt_to_sec(tt0),
            t1=chart.tempo_map.tt_to_sec(tt1),
            user_count=count))
    return sections


def section_index_for(sections: list, t_sec: float) -> int:
    for s in sections:
        if s.t0 <= t_sec < s.t1:
            return s.idx
    return sections[-1].idx if sections else 0


# ------------------------------------------------------------ stats IO

def default_stats_path() -> str:
    # env override lets headless tests avoid touching real stats
    if os.environ.get("VOS_PRACTICE_STATS"):
        return os.environ["VOS_PRACTICE_STATS"]
    import library
    return os.path.join(library.data_dir(), "practice_stats.json")


def load_stats(path: str = None) -> dict:
    path = path or default_stats_path()
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_stats(stats: dict, path: str = None) -> None:
    path = path or default_stats_path()
    tmp = path + ".tmp"
    # compact: indent=1 exploded nested [tt, code] event lists
    # (44MB / ~4s per write at 300 recorded songs, twice per
    # finish) -- dumps() also uses the C encoder
    text = json.dumps(stats, ensure_ascii=False,
                      separators=(",", ":"))
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)



def _cow_song(stats: dict, song_key: str) -> dict:
    # copy-on-write per song entry
    song = dict(stats.get(song_key, {}))
    stats[song_key] = song
    return song


def record_section_result(stats: dict, song_key: str, section_idx: int,
                          hits: int, misses: int) -> dict:
    """Fold one section play into the stats; returns the section entry."""
    if hits + misses == 0:
        return {}
    song = _cow_song(stats, song_key)
    entry = dict(song.get(str(section_idx), {
        "attempts": 0, "hits": 0, "misses": 0,
        "last_accuracy": None, "best_accuracy": None, "updated": None}))
    song[str(section_idx)] = entry
    entry["attempts"] += 1
    entry["hits"] += hits
    entry["misses"] += misses
    acc = hits / (hits + misses)
    entry["last_accuracy"] = round(acc, 4)
    entry["best_accuracy"] = round(max(acc, entry["best_accuracy"] or 0), 4)
    entry["updated"] = time.strftime("%Y-%m-%d %H:%M")
    return entry


def section_accuracy(stats: dict, song_key: str, section_idx: int):
    """Overall accuracy for a section, or None if never played."""
    entry = stats.get(song_key, {}).get(str(section_idx))
    if not entry or entry["hits"] + entry["misses"] == 0:
        return None
    return entry["hits"] / (entry["hits"] + entry["misses"])


def weak_sections(stats: dict, song_key: str, sections: list,
                  threshold: float = 0.90) -> list:
    """Sections with measured accuracy below threshold, worst first."""
    scored = []
    for s in sections:
        if s.user_count == 0:
            continue
        acc = section_accuracy(stats, song_key, s.idx)
        if acc is not None and acc < threshold:
            entry = stats[song_key][str(s.idx)]
            scored.append((acc, -entry["misses"], s))
    scored.sort(key=lambda x: (x[0], x[1]))
    return [s for _acc, _neg, s in scored]

# --------------------------------------- learning histogram / trim
# Redesigned learning screen: one histogram (density columns with
# BAD/MISS stacked on top) + a dual-anchor trim slider with a
# preview playhead.  Error data comes from the last few recorded
# plays, keyed by tt so it is speed-agnostic.  The old per-section
# entries live in the same per-song dict under numeric keys; the
# new data uses underscore keys so both coexist harmlessly.

BAR_TT = 4 * TT_PER_QUARTER     # 4/4 assumed, as in make_sections
MAX_RECORDED_PLAYS = 5

# judgment event codes stored per play: [tt, code]
EV_MISS, EV_BAD, EV_GOOD, EV_GREAT, EV_PERFECT = 0, 1, 2, 3, 4
_EV_WEIGHT = {EV_MISS: 0.0, EV_BAD: 0.0, EV_GOOD: 0.8,
              EV_GREAT: 0.9, EV_PERFECT: 1.0}


def chart_total_bars(chart) -> int:
    end_tt = max((n.tt + n.dur_tt for n in chart.notes), default=0)
    return max(1, (end_tt + BAR_TT - 1) // BAR_TT)


def bucket_bars(total_bars: int) -> int:
    """Bars per histogram column: 2 by default, adapted so the
    column count lands near 40-80 for short/long songs."""
    bars = 1
    while total_bars // bars > 80:
        bars *= 2
    if total_bars // bars < 40 and total_bars >= 80:
        bars = 2
    return bars


def record_play(stats: dict, song_key: str, events: list,
                speed_pct=None) -> dict:
    """Append one finished/ended play's judgment events
    ([tt, code] pairs), keeping only the last few plays."""
    song = _cow_song(stats, song_key)
    plays = list(song.get("_plays", []))
    song["_plays"] = plays
    plays.append({
        "date": time.strftime("%Y-%m-%d %H:%M"),
        "speed_pct": speed_pct,
        "events": [[int(tt), int(code)] for tt, code in events],
    })
    del plays[:-MAX_RECORDED_PLAYS]
    return plays[-1]


def recorded_plays(stats: dict, song_key: str) -> list:
    plays = stats.get(song_key, {}).get("_plays", [])
    return plays if isinstance(plays, list) else []


def histogram(chart, plays: list) -> list:
    """Per-bucket columns: playable note count (density) with
    aggregated MISS/BAD counts from the recorded plays."""
    total_bars = chart_total_bars(chart)
    per = bucket_bars(total_bars)
    n_buckets = max(1, (total_bars + per - 1) // per)
    buckets = [{"bar0": i * per, "bar1": min(total_bars, (i + 1) * per),
                "notes": 0, "miss": 0, "bad": 0}
               for i in range(n_buckets)]
    bucket_tt = per * BAR_TT
    for n in chart.notes:
        if n.is_user and not n.covered:
            i = min(n_buckets - 1, n.tt // bucket_tt)
            buckets[i]["notes"] += 1
    for play in plays:
        for tt, code in play.get("events", []):
            if code not in (EV_MISS, EV_BAD):
                continue
            i = min(n_buckets - 1, max(0, int(tt)) // bucket_tt)
            buckets[i]["miss" if code == EV_MISS else "bad"] += 1
    return buckets


def clamp_trim(start_bar: int, end_bar: int, total_bars: int):
    """Trim window in bars, [start, end), at least 1 bar wide."""
    total_bars = max(1, int(total_bars))
    start = max(0, min(int(start_bar), total_bars - 1))
    end = max(start + 1, min(int(end_bar), total_bars))
    return start, end


def move_trim_anchor(start_bar: int, end_bar: int, anchor: int,
                     delta_bars: int, total_bars: int):
    """Move one anchor (0=start, 1=end) by whole bars, snapped to
    bar lines, never crossing the other anchor (min range 1 bar)."""
    start, end = clamp_trim(start_bar, end_bar, total_bars)
    if anchor == 0:
        start = max(0, min(start + delta_bars, end - 1))
    else:
        end = max(start + 1, min(end + delta_bars, total_bars))
    return start, end


def set_trim_anchor(start_bar: int, end_bar: int, anchor: int,
                    bar: int, total_bars: int):
    start, end = clamp_trim(start_bar, end_bar, total_bars)
    if anchor == 0:
        start = max(0, min(int(bar), end - 1))
    else:
        end = max(start + 1, min(int(bar), total_bars))
    return start, end


def save_trim(stats: dict, song_key: str, start_bar: int,
              end_bar: int) -> None:
    _cow_song(stats, song_key)["_trim"] = [int(start_bar),
                                           int(end_bar)]


def saved_trim(stats: dict, song_key: str, total_bars: int):
    trim = stats.get(song_key, {}).get("_trim")
    if (isinstance(trim, (list, tuple)) and len(trim) == 2
            and all(isinstance(v, (int, float)) for v in trim)):
        return clamp_trim(int(trim[0]), int(trim[1]), total_bars)
    return None


def default_trim(chart, plays: list):
    """First-open trim: the window (about a quarter of the song,
    8-32 bars) with the densest recorded miss/bad cluster; with
    no error data, the densest-note window instead."""
    total_bars = chart_total_bars(chart)
    width = max(1, min(32, max(8, total_bars // 4), total_bars))
    per_bar = [0] * total_bars
    for play in plays:
        for tt, code in play.get("events", []):
            if code in (EV_MISS, EV_BAD):
                per_bar[min(total_bars - 1,
                            max(0, int(tt)) // BAR_TT)] += 1
    if not any(per_bar):
        for n in chart.notes:
            if n.is_user and not n.covered:
                per_bar[min(total_bars - 1, n.tt // BAR_TT)] += 1
    best_start, best_sum = 0, -1
    window = sum(per_bar[:width])
    for start in range(0, total_bars - width + 1):
        if start:
            window += per_bar[start + width - 1] - per_bar[start - 1]
        if window > best_sum:
            best_start, best_sum = start, window
    return best_start, best_start + width


def trim_stats(chart, plays: list, start_bar: int, end_bar: int) -> dict:
    """Selected-range stats: chart notes in range, aggregated
    MISS/BAD over recorded plays, weighted accuracy over the
    judgments recorded inside the range (None if no data)."""
    tt0, tt1 = start_bar * BAR_TT, end_bar * BAR_TT
    notes = sum(1 for n in chart.notes
                if n.is_user and not n.covered and tt0 <= n.tt < tt1)
    miss = bad = judged = 0
    weighted = 0.0
    for play in plays:
        for tt, code in play.get("events", []):
            if tt0 <= tt < tt1:
                judged += 1
                weighted += _EV_WEIGHT.get(code, 0.0)
                if code == EV_MISS:
                    miss += 1
                elif code == EV_BAD:
                    bad += 1
    return {"bars": end_bar - start_bar, "notes": notes,
            "miss": miss, "bad": bad,
            "accuracy": (weighted / judged) if judged else None,
            "plays": len(plays)}
