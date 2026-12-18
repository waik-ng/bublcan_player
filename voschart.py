"""Parse MyCanMusic .vos chart files (CAN type-2 and type-3) into a
unified in-memory chart model.

Format knowledge: see the vos-bpm-tuner repo's docs/format-notes.md.
Key facts this module relies on (all verified byte-exactly on real
files):

* Type-2 (header u32 = 2): container of subfiles; ``Vosctemp.trk``
  holds note arrays, ``VOSCTEMP.mid`` holds ONLY tempo/program/
  controller events -- the embedded MIDI has no note events.  The
  game synthesizes audio from the .trk notes themselves.
* Type-3 (header u32 = 3): ``inf`` segment holds note arrays, ``mid``
  segment is the same kind of note-less MIDI.
* Note times are in tt, 768 tt = 1 quarter note, in both formats.
* Playable ("user") notes carry a lane 0..6 (scale degree).  Type-2
  stores it in the user-note list's ``key`` field; type-3 packs it
  into the note's ``keyboard`` byte as ``(user ? 0x80 : 0) |
  lane << 4 | channel``.
* Note arrays correspond to instruments: type-2 array info carries
  the GM program (128 = drums), type-3 array type is the program
  (0x80000000 = drums).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

TT_PER_QUARTER = 768


def _u16(data: bytes, pos: int) -> int:
    return struct.unpack_from("<H", data, pos)[0]


def _u32(data: bytes, pos: int) -> int:
    return struct.unpack_from("<I", data, pos)[0]


def _decode_score(text: str) -> float:
    """Plausibility of a legacy decoding.

    MyCanMusic is a Korean game: titles/artists are usually EUC-KR
    (Hangul, sometimes hanja), but EUC-KR bytes also decode cleanly
    as GBK into rare hanzi mojibake, so first-success order is not
    enough -- score every candidate. Hangul/kana count most; hanzi
    that are common enough for GB2312 count next; rare hanzi,
    halfwidth katakana and enclosed glyphs are mojibake smells.
    """
    score = 0.0
    for ch in text:
        o = ord(ch)
        if 0xAC00 <= o <= 0xD7A3:            # Hangul syllable
            score += 3
        elif 0x3040 <= o <= 0x30FF:          # kana
            score += 3
        elif 0x4E00 <= o <= 0x9FFF:          # hanzi / hanja / kanji
            try:
                ch.encode("gb2312")
                score += 2
            except UnicodeEncodeError:
                score += 0.5
        elif 0xFF61 <= o <= 0xFF9F:          # halfwidth katakana
            score -= 3
        elif 0x2460 <= o <= 0x24FF:          # enclosed alphanumerics
            score -= 3
        elif o in (0x2661, 0x3001, 0x2605):  # ♡ 、 ★ in chart titles
            score += 1
        elif o == 0xFFFD:
            score -= 10
    return score


_FORCE_ENCODING = None


def set_text_encoding(enc):
    """Force one legacy encoding for chart strings (e.g. "gbk" for a
    Chinese-authored chart whose title the scorer reads as Korean)."""
    global _FORCE_ENCODING
    _FORCE_ENCODING = enc


def decode_text(raw: bytes) -> str:
    """Chart strings are legacy-encoded (EUC-KR / GBK / Big5 / ...).

    Score lenient decodings for every candidate rather than only
    strict successes: a title can be valid EUC-KR except for one
    stray byte (7225 has 0xB1 before "MAHO"), and strict-only
    scoring lets a clean Big5 mojibake decoding win by default.
    The replacement character is heavily penalized by
    _decode_score, then stripped from the displayed result.
    """
    if _FORCE_ENCODING:
        return raw.decode(_FORCE_ENCODING,
                          errors="replace").replace("\ufffd", "")
    if all(b < 0x80 for b in raw):
        return raw.decode("ascii", errors="replace")
    try:
        return raw.decode("utf-8").replace("\ufffd", "")
    except UnicodeDecodeError:
        pass
    best, best_score = "", None
    for enc in ("euc_kr", "gbk", "big5", "shift_jis"):
        text = raw.decode(enc, errors="replace")
        score = _decode_score(text)
        if best_score is None or score > best_score:
            best, best_score = text, score
    return best.replace("\ufffd", "")


@dataclass
class Note:
    tt: int            # start, tt units (768 = quarter note)
    dur_tt: int        # length, tt units
    pitch: int         # MIDI note number
    channel: int       # MIDI channel 0..15 (9 = drums)
    program: int       # GM program 0..127, 128 = drum kit
    vol: int           # velocity-ish 0..127
    lane: int = -1     # 0..6 for user notes, -1 otherwise
    is_user: bool = False
    is_long: bool = False
    covered: bool = False   # inside a same-lane hold: unhittable, filtered
    t: float = 0.0     # start, musical seconds at 100% speed
    dur: float = 0.0   # length, musical seconds at 100% speed


@dataclass
class TempoMap:
    """Piecewise tt -> seconds conversion from MIDI tempo events."""

    # (tt_start, sec_start, sec_per_tt), sorted by tt_start
    segments: list = field(default_factory=list)

    @classmethod
    def from_events(cls, events):
        """events: iterable of (tt, microseconds_per_quarter)."""
        pts = sorted({int(tt): mpqn for tt, mpqn in events}.items())
        if not pts:
            pts = [(0, 500_000)]  # no tempo events: default 120 BPM
        elif pts[0][0] > 0:
            # First tempo event slightly after 0 (common): extend it
            # back rather than assuming 120 BPM for the intro.
            pts.insert(0, (0, pts[0][1]))
        segments = []
        sec = 0.0
        for i, (tt, mpqn) in enumerate(pts):
            if i > 0:
                prev_tt, prev_mpqn = pts[i - 1]
                sec += (tt - prev_tt) * (prev_mpqn / 1e6) / TT_PER_QUARTER
            segments.append((tt, sec, (mpqn / 1e6) / TT_PER_QUARTER))
        return cls(segments)

    def tt_to_sec(self, tt: float) -> float:
        seg = self.segments[0]
        for s in self.segments:
            if s[0] <= tt:
                seg = s
            else:
                break
        return seg[1] + (tt - seg[0]) * seg[2]

    def sec_to_tt(self, sec: float) -> float:
        seg = self.segments[0]
        for s in self.segments:
            if s[1] <= sec:
                seg = s
            else:
                break
        return seg[0] + (sec - seg[1]) / seg[2]

    @property
    def bpm(self) -> float:
        """BPM of the first tempo segment (for display)."""
        return 60.0 / (self.segments[0][2] * TT_PER_QUARTER)


@dataclass
class Chart:
    title: str
    artist: str
    level: int
    source_type: int                 # 2 or 3
    notes: list                      # all Note, sorted by tt
    tempo_map: TempoMap
    duration: float                  # musical seconds at 100%
    # channel -> [(t_sec, cc_number, value)] for CC7/CC10/CC11
    cc_events: dict = field(default_factory=dict)
    file_name: str = ""

    @property
    def user_notes(self):
        return [n for n in self.notes if n.is_user]

    @property
    def song_key(self) -> str:
        return f"{self.file_name}|{self.title}"


# ---------------------------------------------------------------- MIDI

def parse_midi(mid: bytes):
    """Extract tempo events (in tt), initial programs and CC automation.

    The embedded MIDI contains no note events; we only need the tempo
    map plus channel setup.  Running status is kept across meta
    events (some authoring tools do that).
    """
    if mid[:4] != b"MThd":
        raise ValueError("embedded .mid: bad magic")
    _fmt, ntrk, division = struct.unpack_from(">HHH", mid, 8)
    if division & 0x8000:
        raise ValueError("SMPTE division MIDI not supported")
    tempos = []          # (tt, mpqn)
    programs = {}        # channel -> program (first seen wins)
    cc_events = {}       # channel -> [(tick, cc, value)]
    pos = 14
    for _ in range(ntrk):
        if mid[pos:pos + 4] != b"MTrk":
            raise ValueError("embedded .mid: bad track magic")
        tlen = struct.unpack_from(">I", mid, pos + 4)[0]
        end = pos + 8 + tlen
        p = pos + 8
        tick = 0
        running = None
        while p < end:
            delta = 0
            while True:
                b = mid[p]; p += 1
                delta = (delta << 7) | (b & 0x7F)
                if not b & 0x80:
                    break
            tick += delta
            b = mid[p]
            if b & 0x80:
                status = b; p += 1
                if status < 0xF0:
                    running = status
            else:
                if running is None:
                    raise ValueError("embedded .mid: running status with no status")
                status = running
            if status == 0xFF:
                meta = mid[p]; p += 1
                ln = 0
                while True:
                    bb = mid[p]; p += 1
                    ln = (ln << 7) | (bb & 0x7F)
                    if not bb & 0x80:
                        break
                if meta == 0x51 and ln == 3:
                    mpqn = int.from_bytes(mid[p:p + 3], "big")
                    tempos.append((tick * TT_PER_QUARTER // division, mpqn))
                p += ln
            elif status in (0xF0, 0xF7):
                ln = 0
                while True:
                    bb = mid[p]; p += 1
                    ln = (ln << 7) | (bb & 0x7F)
                    if not bb & 0x80:
                        break
                p += ln
            else:
                hi, ch = status & 0xF0, status & 0x0F
                if hi == 0xC0:
                    programs.setdefault(ch, mid[p])
                    p += 1
                elif hi == 0xD0:
                    p += 1
                else:
                    if hi == 0xB0 and mid[p] in (7, 10, 11):
                        cc_events.setdefault(ch, []).append(
                            (tick, mid[p], mid[p + 1]))
                    p += 2
        pos = end
    return tempos, programs, cc_events, division


def is_hold(note: Note) -> bool:
    # Bar-rendered notes must behave as holds; medium notes below
    # this threshold are taps and render as plain heads.
    return note.is_long or note.dur >= 0.5


def _mark_covered(chart: Chart) -> None:
    """Flag user notes that fall inside a same-lane long note.

    Charts are assembled from multiple instrument tracks, so a held
    long note often has same-lane notes inside it; those cannot be
    hit without releasing the hold, so players filter them out.
    Only holds that are not themselves covered cover other notes.
    """
    # A head anywhere before the tail is unhittable without
    # breaking the hold -- including the last 80 ms, which used
    # to leak through as a tap mixed into the tail.  The filter
    # also extends a 32nd note (96 tt) past the tail: a same-lane
    # head in [tail_tt, tail_tt + 96) sits too close behind the
    # release to hit cleanly, so it is covered too.  A head
    # exactly 96 tt after the tail (a full 32nd later) stays
    # playable.  Comparisons in tt units so boundary heads are
    # not eaten by float error.
    active = {}  # lane -> list of (head_t, tail_tt) of live holds
    # Same-lane notes at the exact same tick (e.g. a tap stacked
    # on a hold head from another track): only the longest is
    # playable, the rest are covered -- otherwise pressing the
    # lane hits the tap and the hold breaks immediately.
    seen = {}
    for note in sorted((n for n in chart.notes if n.is_user),
                       key=lambda n: (n.tt, -n.dur_tt)):
        key = (note.lane, note.tt)
        if key in seen:
            note.covered = True
        else:
            seen[key] = note
    for note in sorted((n for n in chart.notes if n.is_user
                        and not n.covered),
                       key=lambda n: n.t):
        spans = active.get(note.lane, [])
        note.covered = any(head + 0.03 < note.t
                           and note.tt < tail_tt + TT_PER_QUARTER // 8
                           for head, tail_tt in spans)
        if is_hold(note) and not note.covered:
            active.setdefault(note.lane, []).append(
                (note.t, note.tt + note.dur_tt))


def _finish(chart: Chart, cc_tick_events, division) -> Chart:
    tm = chart.tempo_map
    for n in chart.notes:
        n.t = tm.tt_to_sec(n.tt)
        n.dur = max(tm.tt_to_sec(n.tt + n.dur_tt) - n.t, 0.0)
    chart.notes.sort(key=lambda n: (n.tt, n.channel, n.pitch))
    _mark_covered(chart)
    last = max((n.t + n.dur for n in chart.notes), default=0.0)
    chart.duration = last
    for ch, evs in cc_tick_events.items():
        chart.cc_events[ch] = [
            (tm.tt_to_sec(tick * TT_PER_QUARTER / division), cc, val)
            for tick, cc, val in sorted(evs)
        ]
    return chart


# -------------------------------------------------------------- type-2

def _split_container(data: bytes):
    if len(data) < 4 or _u32(data, 0) != 2:
        raise ValueError("not a type-2 .vos file (header u32 != 2)")
    parts = []
    pos = 4
    while pos < len(data):
        nlen = _u32(data, pos); pos += 4
        name = data[pos:pos + nlen]; pos += nlen
        dlen = _u32(data, pos); pos += 4
        if pos + dlen > len(data):
            raise ValueError(
                f"container truncated: {name!r} declares {dlen} bytes, "
                f"only {len(data) - pos} remain")
        parts.append((name, data[pos:pos + dlen]))
        pos += dlen
    return parts


def parse_type2(data: bytes, file_name: str = "") -> Chart:
    parts = _split_container(data)
    trk = next((d for n, d in parts if n.lower().endswith(b".trk")), None)
    mid = next((d for n, d in parts if n.lower().endswith(b".mid")), None)
    if trk is None or mid is None:
        raise ValueError("type-2 container missing .trk or .mid subfile")
    if trk[:4] != b"VOS0":
        raise ValueError("bad .trk magic")
    version = trk[4:6]
    pos = 6
    strings = {}
    for name in ("title", "artist", "comment", "vos_author", "str"):
        n = _u16(trk, pos); pos += 2
        strings[name] = decode_text(trk[pos:pos + n]); pos += n
    pos += 11
    _length_tt = _u32(trk, pos); pos += 4
    _length = _u32(trk, pos); pos += 4
    pos += 1024
    narr = _u32(trk, pos); pos += 8
    arr_programs = []
    for _ in range(narr):
        arr_programs.append(_u32(trk, pos + 1)); pos += 5
    pos += 1
    level = trk[pos]; pos += 1
    n = _u16(trk, pos); pos += 2 + n + 4
    arrays = []
    notes = []
    for ai in range(narr):
        nnote = _u32(trk, pos); pos += 4
        arr = []
        for _ in range(nnote):
            rec = trk[pos:pos + 16]; pos += 16
            note = Note(
                tt=_u32(rec, 1), dur_tt=_u32(rec, 11), pitch=rec[5],
                channel=rec[6] & 0x0F,
                program=128 if arr_programs[ai] >= 128 else arr_programs[ai],
                vol=rec[7], is_user=bool(rec[8]), is_long=bool(rec[10]))
            if note.channel == 9:
                note.program = 128
            arr.append(note)
            notes.append(note)
        arrays.append(arr)
    if version != b"06":
        pos += 4  # zero u32 after note arrays (VOS006 omits it)
    nunote = _u32(trk, pos); pos += 4
    for _ in range(nunote):
        arr_idx, idx, key = trk[pos], _u32(trk, pos + 1), trk[pos + 5]
        pos += 6
        if arr_idx < len(arrays) and idx < len(arrays[arr_idx]):
            note = arrays[arr_idx][idx]
            note.is_user = True
            note.lane = key if 0 <= key <= 6 else -1
    tempos, _programs, cc, division = parse_midi(mid)
    chart = Chart(title=strings["title"], artist=strings["artist"],
                  level=level + 1,  # stored level is 0-based (6033: 9->Lv10)
                  source_type=2, notes=notes,
                  tempo_map=TempoMap.from_events(tempos), duration=0.0,
                  file_name=file_name)
    return _finish(chart, cc, division)


# -------------------------------------------------------------- type-3

def parse_type3(data: bytes, file_name: str = "") -> Chart:
    if len(data) < 4 or _u32(data, 0) != 3:
        raise ValueError("not a type-3 .vos file (header u32 != 3)")
    pos = 4
    segments = []
    ofs = _u32(data, pos); pos += 4
    while True:
        name_raw = data[pos:pos + 16]; pos += 16
        name = name_raw.split(b"\x00")[0]
        if name == b"EOF" or name_raw[:4] == b"\xb1\xe0\xd0\xb4" or ofs == len(data):
            break
        next_ofs = _u32(data, pos); pos += 4
        segments.append((name, ofs, next_ofs))
        ofs = next_ofs
    by_name = {n: (s, e) for n, s, e in segments}
    if b"inf" not in by_name or b"mid" not in by_name:
        raise ValueError(f"type-3: expected inf+mid segments, got {list(by_name)}")
    inf_s, inf_e = by_name[b"inf"]
    mid_s, mid_e = by_name[b"mid"]

    def u8str(p):
        n = data[p]
        return decode_text(data[p + 1:p + 1 + n]), p + 1 + n

    p = inf_s
    if data[p:p + 4] == b"VOS1":
        p += 4 + 66
        _, p = u8str(p)
    title, p = u8str(p)
    artist, p = u8str(p)
    _comment, p = u8str(p)
    _author, p = u8str(p)
    p += 2                      # song_type, ext_type
    p += 4                      # song_length
    level = data[p]; p += 1
    p += 1023                   # pad
    notes = []
    seen = set()
    while p < inf_e:
        arr_type = _u32(data, p)
        nnote = _u32(data, p + 4)
        p += 8 + 14
        program = 128 if arr_type >= 128 else arr_type
        for _ in range(nnote):
            rec = data[p:p + 13]; p += 13
            seq, dur = _u32(rec, 0), _u32(rec, 4)
            channel = rec[8] & 0x0F
            pitch, vol, kbd, ntype = rec[9], rec[10], rec[11], rec[12]
            is_user = bool(kbd & 0x80)
            lane = ((kbd & 0x7F) >> 4) if is_user else -1
            if lane > 6:
                lane = -1
            # The last array duplicates the user notes; drop exact dupes.
            key = (seq, dur, channel, pitch)
            if key in seen:
                continue
            seen.add(key)
            notes.append(Note(
                tt=seq, dur_tt=dur, pitch=pitch, channel=channel,
                program=128 if channel == 9 else program, vol=vol,
                lane=lane, is_user=is_user, is_long=(ntype == 128)))
    tempos, _programs, cc, division = parse_midi(data[mid_s:mid_e])
    chart = Chart(title=title, artist=artist, level=level + 1,
                  source_type=3, notes=notes,
                  tempo_map=TempoMap.from_events(tempos), duration=0.0,
                  file_name=file_name)
    return _finish(chart, cc, division)


def load_chart(path: str) -> Chart:
    import os
    if path.lower().endswith(".osu"):
        import osuchart
        return osuchart.load_chart(path)
    if ".ojn" in path.lower():
        import ojnchart
        return ojnchart.load_chart(path)
    with open(path, "rb") as f:
        data = f.read()
    if len(data) < 4:
        raise ValueError("file too small to be a .vos chart")
    header = _u32(data, 0)
    name = os.path.basename(path)
    if header == 2:
        return parse_type2(data, name)
    if header == 3:
        return parse_type3(data, name)
    raise ValueError(f"unknown .vos header {header} (expected 2 or 3)")


# ------------------------------------------------- quick (header-only)
def _read_at(f, pos, n):
    f.seek(pos)
    data = f.read(n)
    if len(data) != n:
        raise ValueError("unexpected end of file in header")
    return data


def _quick_type2(f, size):
    """Title/artist/level from the .trk header only.

    Walks the container by seeking over subfile bodies (validating
    declared lengths against the file size, so truncated files are
    still errors), then reads just the .trk string block and the
    level byte after the array-info table.
    """
    pos, trk = 4, None
    while pos < size:
        nlen = _u32(_read_at(f, pos, 4), 0); pos += 4
        if nlen > 4096:
            raise ValueError("type-2 container: implausible name length")
        name = _read_at(f, pos, nlen); pos += nlen
        dlen = _u32(_read_at(f, pos, 4), 0); pos += 4
        if pos + dlen > size:
            raise ValueError(
                f"container truncated: {name!r} declares {dlen} bytes, "
                f"only {size - pos} remain")
        if name.lower().endswith(b".trk"):
            trk = (pos, dlen)
        pos += dlen
    if trk is None:
        raise ValueError("type-2 container missing .trk subfile")
    base, dlen = trk
    head = _read_at(f, base, min(dlen, 8192))
    if head[:4] != b"VOS0":
        raise ValueError("bad .trk magic")
    pos = 6
    strings = {}
    for name in ("title", "artist"):
        n = _u16(head, pos); pos += 2
        strings[name] = decode_text(head[pos:pos + n]); pos += n
    for name in ("comment", "vos_author", "str"):
        n = _u16(head, pos); pos += 2 + n
    # 11 pad + length_tt + length + 1024 pad, then narr (+4 unknown)
    narr_pos = pos + 11 + 8 + 1024
    narr = _u32(_read_at(f, base + narr_pos, 4), 0)
    if narr > 100000:
        raise ValueError("type-2 .trk: implausible array count")
    level_pos = narr_pos + 8 + 5 * narr + 1
    level = _read_at(f, base + level_pos, 1)[0]
    return strings["title"], strings["artist"], level + 1  # 0-based stored


def _quick_type3(f, size):
    """Title/artist/level from the inf segment header only."""
    pos, ofs, inf = 8, _u32(_read_at(f, 4, 4), 0), None
    for _ in range(64):                 # segment table is tiny
        name_raw = _read_at(f, pos, 16); pos += 16
        name = name_raw.split(b"\x00")[0]
        if name == b"EOF" or name_raw[:4] == b"\xb1\xe0\xd0\xb4" \
                or ofs == size:
            break
        next_ofs = _u32(_read_at(f, pos, 4), 0); pos += 4
        if ofs > size or next_ofs > size:
            raise ValueError("type-3: segment offset beyond end of file")
        if name == b"inf":
            inf = ofs
        ofs = next_ofs
    if inf is None:
        raise ValueError("type-3: no inf segment")
    head = _read_at(f, inf, min(size - inf, 4096))

    def u8str(p):
        n = head[p]
        return decode_text(head[p + 1:p + 1 + n]), p + 1 + n

    p = 0
    if head[p:p + 4] == b"VOS1":
        p += 4 + 66
        _, p = u8str(p)
    title, p = u8str(p)
    artist, p = u8str(p)
    _comment, p = u8str(p)
    _author, p = u8str(p)
    p += 2 + 4                          # song/ext type, song_length
    return title, artist, head[p] + 1   # stored level is 0-based


def quick_metadata(path):
    """Essential metadata (title/artist/level) without parsing notes.

    Reads only bounded header regions (seeking over bodies), so a
    library scan over thousands of charts stays fast. Detailed
    metadata (BPM/duration/notes/density) is filled lazily by a
    full parse when a song is selected. Raises ValueError on
    truncated/broken files, same as load_chart for header damage.
    """
    import os
    if path.lower().endswith(".osu"):
        import osuchart
        return osuchart.quick_metadata(path)
    if ".ojn" in path.lower():
        import ojnchart
        return ojnchart.quick_metadata(path)
    size = os.path.getsize(path)
    if size < 4:
        raise ValueError("file too small to be a .vos chart")
    with open(path, "rb") as f:
        header = _u32(_read_at(f, 0, 4), 0)
        if header == 2:
            title, artist, level = _quick_type2(f, size)
        elif header == 3:
            title, artist, level = _quick_type3(f, size)
        else:
            raise ValueError(
                f"unknown .vos header {header} (expected 2 or 3)")
    return {"title": title, "artist": artist, "level": level,
            "source_type": header}
