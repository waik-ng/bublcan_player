"""Pre-render a chart's notes to a stereo PCM buffer with numpy.

The .vos embedded MIDI contains no note events, so audio is
synthesized from the chart notes themselves (pitch / channel /
program / volume), like the original game does.  Rendering offline
(up front) is what makes sample-accurate sync and instant BPM
percentage changes possible: at speed f, every event time is simply
divided by f and re-rendered -- pitch is unchanged.

This is a deliberately simple synth (harmonic stack + envelope per
GM program family, synthesized drums).  A SoundFont backend can
replace it later without touching the player.
"""

from __future__ import annotations

import bisect
import os
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np

SAMPLE_RATE = 48000

# GM program family -> (envelope class, brightness 0..1)
_FAMILIES = [
    (0, 7, "perc", 0.7),      # piano
    (8, 15, "perc", 0.5),     # chromatic percussion
    (16, 23, "sustain", 0.4), # organ
    (24, 31, "perc", 0.6),    # guitar
    (32, 39, "perc", 0.35),   # bass
    (40, 47, "sustain", 0.55),# strings / harp-ish
    (48, 55, "sustain", 0.5), # ensemble / choir
    (56, 63, "sustain", 0.75),# brass
    (64, 71, "sustain", 0.45),# reed
    (72, 79, "sustain", 0.25),# pipe
    (80, 87, "sustain", 0.8), # synth lead
    (88, 95, "sustain", 0.4), # synth pad
    (96, 103, "sustain", 0.6),# synth FX
    (104, 111, "perc", 0.6),  # ethnic
    (112, 119, "perc", 0.7),  # percussive
    (120, 127, "perc", 0.5),  # SFX
]


def _family(program: int):
    for lo, hi, env, bright in _FAMILIES:
        if lo <= program <= hi:
            return env, bright
    return "perc", 0.5


_rng = np.random.default_rng(20261213)
_NOISE = _rng.standard_normal(SAMPLE_RATE * 3).astype(np.float32)


def _noise(n: int, seed: int) -> np.ndarray:
    start = (seed * 7919) % (len(_NOISE) - n - 1)
    return _NOISE[start:start + n]


def _drum_wave(pitch: int, dur: float, sr: int) -> np.ndarray:
    """Synthesized GM drum one-shot, peak ~1."""
    if pitch in (35, 36):                      # kick
        n = int(0.28 * sr)
        t = np.arange(n) / sr
        freq = 45 + 105 * np.exp(-t * 55)
        phase = 2 * np.pi * np.cumsum(freq) / sr
        return (np.sin(phase) * np.exp(-t * 14)).astype(np.float32)
    if pitch in (38, 40):                      # snare
        n = int(0.18 * sr)
        t = np.arange(n) / sr
        body = np.sin(2 * np.pi * 190 * t) * np.exp(-t * 45)
        snap = np.diff(_noise(n, pitch), prepend=0) * np.exp(-t * 28)
        return (0.6 * body + 0.8 * snap).astype(np.float32)
    if pitch in (42, 44, 46, 49, 51, 52, 55, 57, 59):   # hats / cymbals
        length = {42: 0.05, 44: 0.05, 46: 0.35, 49: 1.4, 51: 0.7,
                  52: 1.0, 55: 0.5, 57: 1.2, 59: 0.7}[pitch]
        n = int(length * sr)
        t = np.arange(n) / sr
        hp = np.diff(_noise(n, pitch * 3), prepend=0)
        hp = np.diff(hp, prepend=0)
        return (hp * np.exp(-t * (4.5 / length)) * 0.7).astype(np.float32)
    if pitch in (41, 43, 45, 47, 48, 50):      # toms
        n = int(0.32 * sr)
        t = np.arange(n) / sr
        f = 440.0 * 2 ** ((pitch - 69) / 12)
        return (np.sin(2 * np.pi * f * t) * np.exp(-t * 16)).astype(np.float32)
    # generic percussion tick
    n = int(min(max(dur, 0.06), 0.3) * sr)
    t = np.arange(n) / sr
    return (_noise(n, pitch * 7) * np.exp(-t * 30) * 0.6).astype(np.float32)


def _note_wave(pitch: int, program: int, dur: float, sr: int) -> np.ndarray:
    env_class, bright = _family(program)
    if env_class == "perc":
        render_dur = min(max(dur, 0.25), 2.5)
    else:
        render_dur = min(dur + 0.15, 8.0)
    n = max(int(render_dur * sr), 64)
    t = np.arange(n, dtype=np.float32) / sr
    f = 440.0 * 2 ** ((pitch - 69) / 12)
    rolloff = 0.25 + 0.55 * bright
    # harmonics via sin(k*theta) recurrence: one sin/cos pair total
    # instead of a full sin() per harmonic (max error ~1e-4)
    theta = (2 * np.pi * f * t).astype(np.float32)
    s1, c1 = np.sin(theta), np.cos(theta)
    wave = s1.copy()
    sk, ck, amp, k = s1, c1, 1.0, 1
    while k < 8 and (k + 1) * f < sr * 0.45:
        sk, ck = sk * c1 + ck * s1, ck * c1 - sk * s1
        amp *= rolloff
        wave += amp * sk
        k += 1
    # envelope (in-place where possible: fewer full-length
    # temps, values unchanged)
    attack = 0.003 if env_class == "perc" else 0.03
    env = np.minimum(t / attack, 1.0)
    tmp = np.empty_like(t)
    if env_class == "perc":
        tau = max(dur, 0.3) / 3.0
        np.divide(t, -tau, out=tmp)
        np.exp(tmp, out=tmp)
        env *= tmp
        # note-off cut
        off = t > dur
        if off.any():
            env[off] *= np.exp(-(t[off] - dur) * 60)
    else:
        np.multiply(t, -2.0, out=tmp)
        np.exp(tmp, out=tmp)
        tmp *= 0.15
        tmp += 0.85
        env *= tmp
        off = t > dur
        if off.any():
            env[off] *= np.exp(-(t[off] - dur) * 25)
    wave *= env
    peak = np.max(np.abs(wave)) or 1.0
    wave /= peak
    return wave


class _ChannelAutomation:
    """CC7 (volume) / CC11 (expression) / CC10 (pan) at a time."""

    def __init__(self, cc_events: dict):
        self.by_channel = {}
        for ch, evs in cc_events.items():
            times = [e[0] for e in evs]
            self.by_channel[ch] = (times, evs)

    def gain_pan(self, channel: int, t: float):
        vol, expr, pan = 100, 127, 64
        entry = self.by_channel.get(channel)
        if entry:
            times, evs = entry
            i = bisect.bisect_right(times, t)
            for _t, cc, val in evs[:i]:
                if cc == 7:
                    vol = val
                elif cc == 11:
                    expr = val
                elif cc == 10:
                    pan = val
        gain = (vol / 127) * (expr / 127)
        # equal-power pan, pan 64 = center
        angle = (pan / 127) * (np.pi / 2)
        return gain, float(np.cos(angle)), float(np.sin(angle))


def _time_stretch(buf, speed, progress=None):
    """WSOLA stretch: output length = len/speed, pitch
    preserved. Similarity search around the nominal input
    position keeps waveforms phase-aligned (plain overlap-add
    sounded smeared on chunked BGM)."""
    if abs(speed - 1.0) < 1e-6:
        return buf
    win, hop, tol = 4096, 512, 1024
    out_len = int(len(buf) / speed)
    out = np.zeros((out_len + win, 2), dtype=np.float32)
    norm = np.zeros(out_len + win, dtype=np.float32)
    window = np.hanning(win).astype(np.float32)
    mono = buf.mean(axis=1)
    # Similarity search dominated stretch time (~70%): full-rate
    # correlate over +-tol per hop. Coarse search on 4x-decimated
    # mono + full-rate refine within +-8 finds the same peak in
    # ~93% of isolated trials (rest are near-equal grains; RMS /
    # sample-jump metrics unchanged) at ~1/7 the search cost.
    # Thread-parallel chunks measured SLOWER (np.correlate holds
    # the GIL), so this stays serial. 2026-12-27 benchmark, V3 HX:
    # 50% 5.1->1.9s, 20% 11.8->4.2s.
    mono4 = np.ascontiguousarray(mono[::4])
    seg = np.empty((win, 2), dtype=np.float32)
    pos_out = 0
    while pos_out < out_len:
        nominal = int(pos_out * speed)
        if nominal + win + tol >= len(buf):
            break
        if pos_out >= hop:
            # find offset maximizing correlation with the
            # already-written overlap region (channel sum;
            # scale is irrelevant to argmax)
            ref = (out[pos_out:pos_out + hop, 0]
                   + out[pos_out:pos_out + hop, 1])
            lo = max(0, nominal - tol)
            hi = min(len(buf) - win, nominal + tol)
            lo4 = lo // 4
            seg4 = mono4[lo4:(hi + hop) // 4]
            ref4 = np.ascontiguousarray(ref[::4])
            if len(seg4) >= len(ref4):
                center = (lo4 + int(np.argmax(
                    np.correlate(seg4, ref4, mode="valid")))) * 4
                rlo = max(lo, center - 8)
                rhi = min(hi, center + 8)
                scores = np.correlate(mono[rlo:rhi + hop], ref,
                                       mode="valid")
                nominal = rlo + int(np.argmax(scores))
        np.multiply(buf[nominal:nominal + win], window[:, None],
                    out=seg)
        out[pos_out:pos_out + win] += seg
        norm[pos_out:pos_out + win] += window
        pos_out += hop
        if progress is not None and pos_out % (hop * 64) < hop:
            progress(min(1.0, pos_out / max(1, out_len)))
    norm[norm < 1e-6] = 1.0
    out = (out[:out_len] / norm[:out_len, None]).astype(np.float32)
    # WSOLA overlap averaging drops loudness (~25% RMS at 70%
    # on V3); restore the input RMS so BPM% doesn't change
    # volume (peak overshoot is caught by the soft limiter)
    rms_in = float(np.sqrt(np.dot(buf.ravel(), buf.ravel())
                           / max(1, buf.size)))
    rms_out = float(np.sqrt(np.dot(out.ravel(), out.ravel())
                            / max(1, out.size)))
    if rms_in > 0 and rms_out > 0:
        out *= np.float32(min(1.6, max(0.8, rms_in / rms_out)))
    return out


def render_osu(chart, speed=1.0, sample_rate=SAMPLE_RATE,
               progress=None):
    """Decode the mapset audio (ogg/mp3/wav) to PCM and stretch
    for BPM%. No keysounds: the audio is the full song."""
    import miniaudio
    dec = miniaudio.decode_file(
        chart.audio_path,
        output_format=miniaudio.SampleFormat.FLOAT32,
        nchannels=2, sample_rate=sample_rate)
    buf = np.frombuffer(dec.samples, dtype=np.float32).reshape(-1, 2).copy()
    if progress is not None:
        progress(0.4)
    if abs(speed - 1.0) < 1e-6:
        if progress is not None:
            progress(1.0)
        return buf
    return _time_stretch(
        buf, speed,
        progress=(lambda f: progress(0.4 + 0.6 * f))
        if progress is not None else None)


from collections import OrderedDict

# Decoded .ojm sample banks are huge (40-180 MB of float32 PCM
# per song) and were cached forever: every O2Jam song played
# permanently added its bank to RSS. LRU with a byte cap keeps
# the current song (keysound toggle / re-render stays fast)
# without unbounded growth across songs. Cap is the Sample
# cache setting (default 1 GB, roughly the last 10 songs'
# banks; total peak stays under ~2 GB).
_OJN_CACHE_MAX_BYTES = 1024 * 1024 * 1024
_ojn_sample_cache = OrderedDict()


def _ojn_cache_bytes():
    return sum(a.nbytes for d in _ojn_sample_cache.values()
               for a in d.values())


def _evict_ojn_cache():
    # always keep the most recent bank (current song), even if
    # it alone exceeds the cap
    while (len(_ojn_sample_cache) > 1
           and _ojn_cache_bytes() > _OJN_CACHE_MAX_BYTES):
        _ojn_sample_cache.popitem(last=False)


def set_sample_cache_mb(mb):
    """Apply the Sample cache setting; evict immediately when
    the cap is lowered."""
    global _OJN_CACHE_MAX_BYTES
    try:
        mb = int(float(mb))
    except Exception:
        mb = 1024
    if mb not in (256, 512, 1024, 2048):
        mb = 1024
    _OJN_CACHE_MAX_BYTES = mb * 1024 * 1024
    _evict_ojn_cache()


def _ojn_decoded(chart, sample_rate, progress=None):
    """{sample_id: stereo float32 PCM} decoded from the .ojm."""
    path = chart.ojm_path
    if path in _ojn_sample_cache:
        _ojn_sample_cache.move_to_end(path)
        return _ojn_sample_cache[path]
    import miniaudio
    import ojnchart
    out = {}
    # decrypt/read is the first chunk, PCM decode the rest
    items = list(ojnchart.load_samples(
        path,
        progress=(lambda f: progress(0.35 * f))
        if progress is not None else None).items())
    for i, (sid, (kind, raw)) in enumerate(items):
        if progress is not None and i % 16 == 0:
            progress(0.35 + 0.65 * i / max(1, len(items)))
        # old OJM/OMC banks are mostly WAV samples; skipping
        # non-ogg here silently muted those songs entirely
        try:
            dec = miniaudio.decode(
                raw, output_format=miniaudio.SampleFormat.FLOAT32,
                nchannels=2, sample_rate=sample_rate)
            out[sid] = np.frombuffer(
                dec.samples, dtype=np.float32).reshape(-1, 2).copy()
        except Exception:
            pass
    _ojn_sample_cache[path] = out
    _evict_ojn_cache()
    if progress is not None:
        progress(1.0)
    return out


def _mix(buf, clip, at, gain=1.0, pan=7):
    if at >= len(buf):
        return
    end = min(len(buf), at + len(clip))
    if end <= max(at, 0):
        return
    seg = clip[max(0, -at):end - at]
    left = gain * (1.0 - max(0, pan - 7) / 14.0)
    right = gain * (1.0 - max(0, 7 - pan) / 14.0)
    buf[max(at, 0):end, 0] += seg[:, 0] * left
    buf[max(at, 0):end, 1] += seg[:, 1] * right


_ojn_gain_cache = {}


def _ojn_note_gain(note):
    return (note.vol - 40) / 96.0 + 0.4


def _ojn_backing_gain(chart, sample_rate, progress=None):
    """Gain that peak-normalizes the full backing track to 0.89.

    Keysound clips must use this same gain (plus their per-note
    vol/pan): normalizing the backing alone while playing raw
    samples as keysounds left the keysounds up to ~3x too loud
    relative to the BGM on songs whose raw backing peak is well
    over 1 (V3 raw peak 2.65), so the BGM sounded buried and the
    mix ran into the soft limiter on every hit.
    """
    key = (getattr(chart, "ojm_path", ""), chart.title,
           len(chart.bgm_events), len(chart.user_notes))
    gain = _ojn_gain_cache.get(key)
    if gain is not None:
        return gain
    samples = _ojn_decoded(chart, sample_rate)
    buf = np.zeros((int((chart.duration + 1.5) * sample_rate), 2),
                   dtype=np.float32)
    for i, (t, sid, vol, pan) in enumerate(chart.bgm_events):
        if progress is not None and i % 64 == 0:
            progress(i / max(1, len(chart.bgm_events)))
        clip = samples.get(sid)
        if clip is not None:
            _mix(buf, clip, int(t * sample_rate),
                 gain=vol / 16.0, pan=pan)
    peak = float(np.max(np.abs(buf))) if len(buf) else 0.0
    if peak <= 0:
        # no BGM track: normalize on the user notes instead
        for note in chart.user_notes:
            clip = samples.get(getattr(note, "sample_id", 0))
            if clip is not None:
                _mix(buf, clip, int(note.t * sample_rate),
                     gain=_ojn_note_gain(note),
                     pan=getattr(note, "pan", 7))
        peak = float(np.max(np.abs(buf))) if len(buf) else 0.0
    gain = 0.89 / peak if peak > 0 else 1.0
    if len(_ojn_gain_cache) > 64:
        _ojn_gain_cache.clear()
    _ojn_gain_cache[key] = gain
    return gain


def render_ojn(chart, speed=1.0, sample_rate=SAMPLE_RATE,
               include_user=True, start_sec=0.0, end_sec=None,
               progress=None):
    # measured on V3: sample decode dominates at 100% (~3.3s of
    # ~3.7s), gain mix next; report decode 0-0.8, mix 0.8-1
    samples = _ojn_decoded(
        chart, sample_rate,
        progress=(lambda f: progress(0.8 * f))
        if progress is not None else None)
    if end_sec is None:
        end_sec = chart.duration + 1.5
    total = max(0.0, (end_sec - start_sec) / speed)
    buf = np.zeros((int(total * sample_rate), 2), dtype=np.float32)
    for i, (t, sid, vol, pan) in enumerate(chart.bgm_events):
        if progress is not None and i % 64 == 0:
            progress(0.8 + 0.1 * i / max(1, len(chart.bgm_events)))
        clip = samples.get(sid)
        if clip is not None:
            _mix(buf, clip, int((t - start_sec) / speed
                                * sample_rate),
                 gain=vol / 16.0, pan=pan)
    if include_user:
        # same balance as keysound mode (user notes at 0.65), so
        # preview / keysound-off / learning preview match gameplay;
        # renormalizing the full mix here used to pull the BGM
        # down below its keysound-mode level (V3: full RMS 0.102
        # vs backing alone 0.131)
        for note in chart.user_notes:
            clip = samples.get(getattr(note, "sample_id", 0))
            if clip is not None:
                _mix(buf, clip, int((note.t - start_sec) / speed
                                    * sample_rate),
                     gain=_ojn_note_gain(note) * 0.65,
                     pan=getattr(note, "pan", 7))
    # both modes share the backing gain the keysound clips use,
    # from the full track, not this window
    buf *= _ojn_backing_gain(
        chart, sample_rate,
        progress=(lambda f: progress(0.9 + 0.1 * f))
        if progress is not None else None)
    if progress is not None:
        progress(1.0)
    return buf


def render_ojn_speed(chart, speed=1.0, sample_rate=SAMPLE_RATE,
                     include_user=True, start_sec=0.0,
                     end_sec=None, progress=None):
    """Speed != 100%: mix at 100% then time-stretch the whole
    mix (WSOLA, pitch preserved). Placing raw sample chunks
    at scaled times left gaps/overlaps in chunked BGM."""
    if abs(speed - 1.0) < 1e-9:
        return render_ojn(chart, 1.0, sample_rate, include_user,
                          start_sec, end_sec, progress=progress)
    # measured on V3 at 70%: decode+mix ~3.7s, stretch ~7.6s
    buf = render_ojn(
        chart, 1.0, sample_rate, include_user, start_sec, end_sec,
        progress=(lambda f: progress(0.35 * f))
        if progress is not None else None)
    # no re-normalize after stretching: the backing gain must
    # stay the one the (unstretched) keysound clips use
    return _time_stretch(
        buf, speed,
        progress=(lambda f: progress(0.35 + 0.65 * f))
        if progress is not None else None)


def render(chart, speed: float = 1.0, sample_rate: int = SAMPLE_RATE,
           include_user: bool = True, start_sec: float = 0.0,
           end_sec: float = None, cache: dict = None,
           progress=None) -> np.ndarray:
    """Render chart audio at the given speed factor (1.0 = 100%).

    Returns float32 stereo array of shape (frames, 2), peak ~0.89.
    start_sec/end_sec (musical seconds) render only a window --
    used for the song-select audio preview.
    """
    if getattr(chart, "source_type", None) == 5:
        return render_ojn_speed(chart, speed, sample_rate,
                                include_user,
                                start_sec, end_sec,
                                progress=progress)
    if getattr(chart, "source_type", None) == 4:
        buf = render_osu(chart, speed, sample_rate,
                         progress=progress)
        a = int(start_sec / speed * sample_rate)
        b = int(end_sec / speed * sample_rate) if end_sec else len(buf)
        return buf[a:b]
    sr = sample_rate
    if end_sec is None:
        end_sec = chart.duration + 1.5 * speed
    total = max(0.0, (end_sec - start_sec) / speed)
    buf = np.zeros((int(total * sr), 2), dtype=np.float32)
    automation = _ChannelAutomation(chart.cc_events)
    if cache is None:
        cache = {}
    total_notes = max(1, len(chart.notes))
    # Collect jobs first (note order preserved) so templates
    # can be generated in parallel and the slice-add can be
    # partitioned by time segment. Per-sample add order stays
    # the serial order, so output is bit-identical.
    jobs = []          # (start, key, amp_l, amp_r)
    needed = {}        # key -> (pitch, program, dur, is_drum)
    for ni, note in enumerate(chart.notes):
        if progress is not None and ni % 256 == 0:
            progress(0.2 * ni / total_notes)
        # covered user notes are not playable, so they belong
        # in the backing track or they would be silent
        if note.is_user and not include_user and not note.covered:
            continue
        if note.t + note.dur < start_sec or note.t > end_sec:
            continue
        start = int((note.t - start_sec) / speed * sr)
        if start >= len(buf):
            continue
        dur = max(note.dur / speed, 0.04)
        is_drum = note.program >= 128 or note.channel == 9
        # template cache: quantize duration to 50 ms buckets;
        # first note with a key defines the template, as before
        bucket = int(dur * 20)
        key = (note.pitch, 128 if is_drum else note.program, bucket)
        if key not in cache and key not in needed:
            needed[key] = (note.pitch, note.program, dur, is_drum)
        gain, pan_l, pan_r = automation.gain_pan(note.channel, note.t)
        amp = 0.16 * (note.vol / 127) ** 1.4 * gain
        jobs.append((start, key, amp * pan_l * 1.414,
                     amp * pan_r * 1.414))
    workers = min(8, os.cpu_count() or 1)
    # templates: independent, numpy releases the GIL
    if needed:
        def make(item):
            key, (pitch, program, dur, is_drum) = item
            wave = (_drum_wave(pitch, dur, sr) if is_drum
                    else _note_wave(pitch, program, dur, sr))
            return key, wave
        items = list(needed.items())
        # parallel only for large template work (low BPM%):
        # at 100% the per-template numpy calls are small and
        # thread/GIL contention costs more than it saves
        est_samples = sum(min(dur, 8.0) for _k, (_p, _pr, dur, _d)
                          in items) * sr
        if workers > 1 and len(items) > 50 and est_samples > 30_000_000:
            # batch into a few chunks: one future per template
            # drowns in scheduling/GIL contention
            nchunk = workers * 4
            chunks = [items[i::nchunk] for i in range(nchunk)]

            def make_chunk(chunk):
                return [make(it) for it in chunk]

            done = 0
            with ThreadPoolExecutor(max_workers=workers) as ex:
                futs = [ex.submit(make_chunk, c) for c in chunks if c]
                for fut in as_completed(futs):
                    for key, wave in fut.result():
                        cache[key] = wave
                    done += 1
                    if progress is not None:
                        progress(0.2 + 0.3 * done / len(futs))
        else:
            for it in items:
                key, wave = make(it)
                cache[key] = wave
    if progress is not None:
        progress(0.5)
    # slice-add, partitioned by time segment when large
    resolved = [(start, cache[key], amp_l, amp_r)
                for start, key, amp_l, amp_r in jobs]
    slice_samples = sum(
        max(0, min(start + len(wave), len(buf)) - max(0, start))
        for start, wave, _l, _r in resolved)

    def add_range(seg_lo, seg_hi, seg_jobs=None):
        for start, wave, amp_l, amp_r in (
                resolved if seg_jobs is None else seg_jobs):
            # clip wave to [lo, hi); lo-start keeps the
            # envelope phase for notes overlapping the window
            lo = max(seg_lo, start)
            hi = min(seg_hi, start + len(wave), len(buf))
            if hi <= lo:
                continue
            seg = wave[lo - start:hi - start]
            buf[lo:hi, 0] += seg * amp_l
            buf[lo:hi, 1] += seg * amp_r

    if workers > 1 and slice_samples > 250_000_000 and len(buf):
        nseg = workers * 4
        bounds = [(len(buf) * i // nseg, len(buf) * (i + 1) // nseg)
                  for i in range(nseg)]
        # pre-bucket jobs into the segments they overlap (in
        # note order, so per-sample add order is unchanged);
        # scanning every job per segment cost more than it saved
        seg_len = max(1, len(buf) // nseg)
        buckets = [[] for _ in range(nseg)]
        for job in resolved:
            start, wave = job[0], job[1]
            lo = min(nseg - 1, max(0, start) // seg_len)
            hi = min(nseg - 1,
                     max(0, start + len(wave) - 1) // seg_len)
            for si in range(lo, hi + 1):
                buckets[si].append(job)
        done = 0
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(add_range, lo, hi, buckets[i])
                    for i, (lo, hi) in enumerate(bounds) if hi > lo]
            for fut in as_completed(futs):
                fut.result()
                done += 1
                if progress is not None:
                    progress(0.5 + 0.45 * done / len(futs))
    else:
        add_range(0, len(buf))
    # soft clip + normalize, in place (the old version
    # allocated two full-size temps here: at 5% speed that
    # was ~1.2 GB of extra traffic and peak RSS)
    if len(buf):
        def clip_range(seg_lo, seg_hi):
            part = buf[seg_lo:seg_hi]
            part *= np.float32(1.1)
            np.tanh(part, out=part)
            return float(np.max(np.abs(part))) if len(part) else 0.0

        def scale_range(seg_lo, seg_hi, factor):
            buf[seg_lo:seg_hi] *= factor

        if workers > 1 and len(buf) > 16_000_000:
            nseg = workers * 4
            bounds = [(len(buf) * i // nseg,
                       len(buf) * (i + 1) // nseg)
                      for i in range(nseg)]
            bounds = [(lo, hi) for lo, hi in bounds if hi > lo]
            with ThreadPoolExecutor(max_workers=workers) as ex:
                peak = max(ex.map(lambda b: clip_range(*b), bounds))
                factor = 0.89 / (peak or 1.0)
                list(ex.map(lambda b: scale_range(b[0], b[1], factor),
                            bounds))
        else:
            peak = clip_range(0, len(buf))
            buf *= 0.89 / (peak or 1.0)
    if progress is not None:
        progress(1.0)
    return buf

def make_hitsound(kind: str, sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    """Short key-tap feedback sound (stereo float32)."""
    sr = sample_rate
    if kind == "miss":
        n = int(0.07 * sr)
        t = np.arange(n) / sr
        wave = np.sin(2 * np.pi * 130 * t) * np.exp(-t * 55) * 0.65
    else:
        freq = 2400 if kind == "PERFECT" else 1800
        n = int(0.035 * sr)
        t = np.arange(n) / sr
        click = np.diff(_noise(n, 99), prepend=0) * np.exp(-t * 320)
        ping = np.sin(2 * np.pi * freq * t) * np.exp(-t * 160)
        wave = click * 1.0 + ping * 0.65
    wave = np.clip(wave, -1, 1).astype(np.float32)
    return np.stack([wave, wave], axis=1)


def render_keysound_clips(chart, speed: float = 1.0,
                          sample_rate: int = SAMPLE_RATE,
                          cache: dict = None, progress=None) -> dict:
    """Pre-render one clip per user note for keysound playback.

    Returns {id(note): stereo float32 buffer}. The note only sounds
    when the player hits it (original-game behaviour); the backing
    render excludes user notes. Same amp/pan automation as render()
    so keysounds sit in the mix like they did in the full render,
    with a gain lift to compensate for the backing normalization.
    """
    sr = sample_rate
    if getattr(chart, "source_type", None) == 5:
        samples = _ojn_decoded(chart, sr)
        gain = _ojn_backing_gain(chart, sr)
        clips, by_key = {}, {}
        for i, n in enumerate(chart.user_notes):
            if progress is not None and i % 128 == 0:
                progress(i / max(1, len(chart.user_notes)))
            sid = getattr(n, "sample_id", 0)
            if sid not in samples:
                continue
            pan = getattr(n, "pan", 7)
            key = (sid, n.vol, pan)
            clip = by_key.get(key)
            if clip is None:
                left = 1.0 - max(0, pan - 7) / 14.0
                right = 1.0 - max(0, 7 - pan) / 14.0
                clip = samples[sid] * np.float32(
                    _ojn_note_gain(n) * gain * 0.65)
                clip = clip * np.array([left, right],
                                       dtype=np.float32)
                by_key[key] = clip
            clips[id(n)] = clip
        if progress is not None:
            progress(1.0)
        return clips
    automation = _ChannelAutomation(chart.cc_events)
    if cache is None:
        cache = {}
    clips = {}
    # dedupe: notes sharing template + amp/pan share one clip
    # array. Per-note copies cost 312 MB on 6033 (2885 notes,
    # only ~895 distinct clips); sharing cuts that by ~2/3.
    by_key = {}
    total_notes = max(1, len(chart.user_notes))
    for ni, note in enumerate(chart.user_notes):
        if progress is not None and ni % 256 == 0:
            progress(ni / total_notes)
        if note.covered:
            continue
        dur = max(note.dur / speed, 0.04)
        is_drum = note.program >= 128 or note.channel == 9
        bucket = int(dur * 20)
        key = (note.pitch, 128 if is_drum else note.program, bucket)
        wave = cache.get(key)
        if wave is None:
            if is_drum:
                wave = _drum_wave(note.pitch, dur, sr)
            else:
                wave = _note_wave(note.pitch, note.program, dur, sr)
            cache[key] = wave
        gain, pan_l, pan_r = automation.gain_pan(note.channel, note.t)
        amp = 0.16 * (note.vol / 127) ** 1.4 * gain * 1.0
        ckey = (key, round(amp, 6), round(pan_l, 5), round(pan_r, 5))
        clip = by_key.get(ckey)
        if clip is None:
            clip = np.empty((len(wave), 2), dtype=np.float32)
            clip[:, 0] = wave * (amp * pan_l * 1.414)
            clip[:, 1] = wave * (amp * pan_r * 1.414)
            by_key[ckey] = clip
        clips[id(note)] = clip
    return clips


def make_note_clip(pitch: int, program: int = 0, vol: int = 100,
                   dur: float = 0.5,
                   sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    """Single short note clip (stereo float32) for empty-press
    keysound fallback when a lane has no chart note to borrow."""
    sr = sample_rate
    if program >= 128:
        wave = _drum_wave(pitch, dur, sr)
    else:
        wave = _note_wave(pitch, program, dur, sr)
    amp = 0.16 * (vol / 127) ** 1.4  # match keysound clip amp
    clip = np.empty((len(wave), 2), dtype=np.float32)
    clip[:, 0] = wave * amp
    clip[:, 1] = wave * amp
    return clip


def make_miss_sound(sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    """The original's little 'uh oh': two descending pitch glides."""
    sr = sample_rate
    parts = []
    for f0, f1, dur in ((392.0, 349.0, 0.11), (330.0, 262.0, 0.17)):
        n = int(dur * sr)
        t = np.arange(n) / sr
        freq = f0 + (f1 - f0) * (t / dur)
        phase = 2 * np.pi * np.cumsum(freq) / sr
        wave = (np.sin(phase) + 0.45 * np.sin(2 * phase)
                + 0.18 * np.sin(3 * phase))
        env = np.sin(np.pi * t / dur) ** 1.5
        parts.append(wave * env)
    wave = np.concatenate(parts) * 0.16
    return np.stack([wave, wave], axis=1).astype(np.float32)




def make_ui_sound(kind: str, sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    """Short UI feedback sounds (stereo float32, ~-18 dB peak).

    "tick": soft select-navigation blip. "beep": countdown 3/2/1
    (880 Hz). "go": higher/longer start beep (1320 Hz) when play
    begins. Quiet on purpose so they sit under preview music.
    """
    sr = sample_rate
    if kind == "tick":
        dur, freq, amp = 0.035, 1400.0, 0.10
    elif kind == "beep":
        dur, freq, amp = 0.14, 880.0, 0.12
    elif kind == "go":
        dur, freq, amp = 0.30, 1320.0, 0.13
    else:
        raise ValueError(f"unknown ui sound {kind!r}")
    n = int(dur * sr)
    t = np.arange(n) / sr
    wave = np.sin(2 * np.pi * freq * t)         + 0.25 * np.sin(2 * np.pi * freq * 2 * t)
    if kind == "tick":
        env = np.exp(-t * 90)
    else:
        # smooth attack/release so the beep does not click
        attack = np.minimum(1.0, t / 0.005)
        release = np.minimum(1.0, (dur - t) / 0.03)
        env = attack * release
    wave = (wave * env * amp).astype(np.float32)
    return np.stack([wave, wave], axis=1)
