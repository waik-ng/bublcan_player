"""osu!mania (.osu) chart support: parse into the shared Chart
model. Audio is the mapset's .ogg/.mp3 (no keysounds in the
O2Jam converts); BPM% time-stretches it in synth.render_osu."""
import os, re
from voschart import Chart, Note, TempoMap, TT_PER_QUARTER

def _sections(path):
    sec, out = None, {}
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if line.startswith("[") and line.endswith("]"):
                sec = line[1:-1]; out.setdefault(sec, [])
            elif sec and line and not line.startswith("//"):
                out[sec].append(line)
    return out

def _kv(lines):
    d = {}
    for line in lines:
        if ":" in line:
            k, v = line.split(":", 1); d[k.strip()] = v.strip()
    return d

def quick_metadata(path):
    s = _sections(path)
    meta, diff = _kv(s.get("Metadata", [])), _kv(s.get("Difficulty", []))
    ver = meta.get("Version", "")
    m = re.search(r"\[(\d+)\]\s*$", ver)
    level = int(m.group(1)) if m else int(float(diff.get("OverallDifficulty", 5)))
    title = meta.get("TitleUnicode") or meta.get("Title", "?")
    if ver:
        title = f"{title} {ver}"
    bg = ""
    for line in s.get("Events", []):
        p = line.split(",")
        if len(p) >= 3 and p[0] == "0" and p[1] == "0":
            bg = p[2].strip().strip('"')
    return {"title": title, "artist": meta.get("ArtistUnicode") or meta.get("Artist", ""),
            "level": level, "source_type": 4, "bg": bg}

def load_chart(path):
    s = _sections(path)
    gen, meta, diff = _kv(s.get("General", [])), _kv(s.get("Metadata", [])), _kv(s.get("Difficulty", []))
    if gen.get("Mode", "3") != "3":
        raise ValueError("only osu!mania (Mode 3) charts supported")
    keys = int(float(diff.get("CircleSize", 7)))
    # main BPM: longest-lived uninherited timing point
    tempos = []
    for line in s.get("TimingPoints", []):
        p = line.split(",")
        if len(p) >= 2 and float(p[1]) > 0:
            tempos.append((float(p[0]), float(p[1])))
    beat_ms = tempos[0][1] if tempos else 500.0
    bpm = 60000.0 / beat_ms
    notes = []
    for line in s.get("HitObjects", []):
        p = line.split(",")
        if len(p) < 5:
            continue
        x, t_ms, typ = float(p[0]), float(p[2]), int(p[3])
        lane = min(keys - 1, max(0, int(x * keys / 512)))
        end_ms = t_ms
        if typ & 128 and len(p) >= 6:
            end_ms = float(p[5].split(":")[0])
        tt = int(round(t_ms / beat_ms * TT_PER_QUARTER))
        dur_tt = max(0, int(round((end_ms - t_ms) / beat_ms * TT_PER_QUARTER)))
        notes.append(Note(tt=tt, dur_tt=dur_tt, pitch=60 + lane, channel=0,
                          program=0, vol=100, lane=lane, is_user=True,
                          is_long=bool(typ & 128),
                          t=t_ms / 1000.0, dur=(end_ms - t_ms) / 1000.0))
    notes.sort(key=lambda n: (n.tt, n.lane))
    q = quick_metadata(path)
    audio = gen.get("AudioFilename", "")
    audio_path = os.path.join(os.path.dirname(os.path.abspath(path)), audio) if audio else ""
    duration = max((n.t + n.dur for n in notes), default=0) + 2.0
    chart = Chart(title=q["title"], artist=q["artist"], level=q["level"],
                  source_type=4, notes=notes,
                  tempo_map=TempoMap.from_events([(0, int(beat_ms * 1000))]),
                  duration=duration, file_name=os.path.basename(path))
    chart.audio_path = audio_path
    chart.bg_path = os.path.join(os.path.dirname(os.path.abspath(path)), q["bg"]) if q.get("bg") else "" 
    chart.lanes = keys
    return chart
