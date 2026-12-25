"""Audio engines: sample-clock playback + voice mixing."""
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

class ClockEngine:
    """Silent fallback: position from a monotonic clock.

    Used when sounddevice/PortAudio is unavailable (and in tests).
    Same interface as SoundDeviceEngine.
    """

    def __init__(self):
        self.buf = None
        self.sr = synth.SAMPLE_RATE
        self.playing = False
        self.loop = None            # (start_sec, end_sec)
        self.loop_count = 0
        self._anchor = 0.0          # perf_counter at position _pos0
        self._pos0 = 0.0

    def set_buffer(self, buf, sr):
        self.buf = buf
        self.sr = sr
        self._pos0 = 0.0
        self.playing = False
        self.loop_count = 0

    def drop_buffer(self):
        """Release the song buffer, keep voices/preview."""
        self.buf = None
        self.playing = False
        self.loop = None

    @property
    def duration(self):
        return len(self.buf) / self.sr if self.buf is not None else 0.0

    def play(self, from_sec=0.0):
        self._pos0 = from_sec
        self._anchor = time.perf_counter()
        self.playing = True

    def pause(self):
        self._pos0 = self.position()
        self.playing = False

    def resume(self):
        self._anchor = time.perf_counter()
        self.playing = True

    def seek(self, sec):
        self._pos0 = sec
        self._anchor = time.perf_counter()

    def set_loop(self, start_sec, end_sec):
        self.loop = (start_sec, end_sec)
        self.loop_count = 0

    def clear_loop(self):
        self.loop = None

    def position(self):
        if not self.playing:
            return self._pos0
        pos = self._pos0 + (time.perf_counter() - self._anchor)
        if self.loop:
            start, end = self.loop
            if pos >= end:
                span = end - start
                wraps = int((pos - start) // span)
                self.loop_count += wraps
                pos = start + (pos - start) % span
                self._pos0 = pos
                self._anchor = time.perf_counter()
        return min(pos, self.duration)

    def play_sfx(self, buf):
        pass

    def play_voice(self, buf, voice_id):
        pass

    def stop_voice(self, voice_id):
        pass

    def clear_voices(self):
        pass

    def fade_voices(self):
        pass

    @property
    def ended(self):
        return (self.buf is not None and not self.loop
                and self.position() >= self.duration - 0.05)


class VoiceMixer:
    """Keysound/hitsound voices, shared between threads.

    The main thread adds/stops/clears voices on key events while the
    PortAudio callback mixes them. All dict/voice-field access goes
    through a lock; mixing itself runs outside the lock on a snapshot
    so the callback never blocks key handling (or vice versa) for
    more than a dict operation. The commit step re-checks identity:
    a voice replaced or cleared mid-block is not resurrected or
    deleted by the callback finishing that block, and a fade-out
    requested mid-block is preserved instead of being overwritten
    by the callback's stale copy.
    """

    MAX_VOICES = 32
    FADE_SEC = 0.03

    def __init__(self):
        self._voices = {}           # id -> [buffer, offset, fade_left]
        self._lock = threading.Lock()

    def __len__(self):
        with self._lock:
            return len(self._voices)

    def play(self, buf, voice_id):
        with self._lock:
            if voice_id not in self._voices:
                while len(self._voices) >= self.MAX_VOICES:
                    self._voices.pop(next(iter(self._voices)), None)
            self._voices[voice_id] = [buf, 0, None]

    def stop(self, voice_id, sr):
        """Fade a voice out over FADE_SEC (hold release / break)."""
        with self._lock:
            voice = self._voices.get(voice_id)
            if voice is not None and voice[2] is None:
                voice[2] = int(self.FADE_SEC * sr)

    def clear(self):
        with self._lock:
            self._voices.clear()

    def fade_all(self, sr):
        """Fade every voice out over FADE_SEC (song end)."""
        with self._lock:
            for voice in self._voices.values():
                if voice[2] is None:
                    voice[2] = int(self.FADE_SEC * sr)

    def mix(self, outdata, frames, sr):
        """Mix active voices into outdata[:frames]; soft-limit."""
        with self._lock:
            snapshot = [(vid, voice, voice[0], voice[1], voice[2])
                        for vid, voice in self._voices.items()]
        if not snapshot:
            return
        fade_total = int(self.FADE_SEC * sr)
        results = []
        for vid, voice, buf, offset, fade_left in snapshot:
            orig_fade = fade_left
            take = min(frames, len(buf) - offset)
            if fade_left is not None:
                take = min(take, fade_left)
            if take > 0:
                seg = buf[offset:offset + take]
                if fade_left is not None:
                    ramp = np.linspace(fade_left, fade_left - take,
                                       take, dtype=np.float32)
                    seg = seg * (ramp / fade_total)[:, None]
                outdata[:take] += seg
                offset += take
                if fade_left is not None:
                    fade_left -= take
            results.append((vid, voice, orig_fade, offset, fade_left))
        with self._lock:
            for vid, voice, orig_fade, offset, fade_left in results:
                if self._voices.get(vid) is not voice:
                    continue        # replaced/cleared mid-block
                if offset >= len(voice[0]) or fade_left == 0:
                    self._voices.pop(vid, None)
                elif orig_fade is None and voice[2] is not None:
                    voice[1] = offset   # keep the fade just requested
                else:
                    voice[1], voice[2] = offset, fade_left
        np.tanh(outdata, out=outdata)   # soft limit the mix


class SoundDeviceEngine:
    """Sample-counted playback via PortAudio (sounddevice).

    The frame counter advanced in the audio callback IS the song
    position, so visuals locked to it cannot drift from the audio.
    """

    def __init__(self):
        import sounddevice as sd
        self.sd = sd
        self.buf = None
        self.sr = synth.SAMPLE_RATE
        self.playing = False
        self.loop = None            # (start_frame, end_frame)
        self.loop_count = 0
        self._frame = 0
        self._stream = None
        self._mixer = VoiceMixer()
        self._sfx_counter = 0
        # Guards transport state (_frame/playing/loop/loop_count)
        # shared with the callback: without it a seek landing
        # mid-callback could be overwritten by the callback's
        # read-modify-write of _frame. Never hold it across
        # stream.stop(), which waits for the callback.
        self._lock = threading.Lock()

    def start_idle(self):
        """Open the output stream with no song buffer (preview)."""
        if self._stream is None:
            self._stream = self.sd.OutputStream(
                samplerate=self.sr, channels=2, dtype="float32",
                callback=self._callback, blocksize=512, latency="low")
            self._stream.start()

    def set_buffer(self, buf, sr):
        self.close()
        self._mixer.clear()         # no old-speed voices in new buffer
        with self._lock:
            self.buf = buf
            self.sr = sr
            self._frame = 0
            self.playing = False
            self.loop_count = 0
        self._stream = self.sd.OutputStream(
            samplerate=sr, channels=2, dtype="float32",
            callback=self._callback, blocksize=512, latency="low")
        self._stream.start()

    def drop_buffer(self):
        """Release the song buffer, keep stream + voices
        (select-screen preview) alive."""
        with self._lock:
            self.buf = None
            self.playing = False
            self.loop = None
            self._frame = 0

    def close(self):
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    @property
    def duration(self):
        with self._lock:
            buf, sr = self.buf, self.sr
        return len(buf) / sr if buf is not None else 0.0

    def play_sfx(self, buf):
        self._sfx_counter -= 1
        self.play_voice(buf, self._sfx_counter)

    def play_voice(self, buf, voice_id):
        dlog_once("first_voice", f"first keysound voice {voice_id}")
        self._mixer.play(buf, voice_id)

    def stop_voice(self, voice_id):
        self._mixer.stop(voice_id, self.sr)

    def clear_voices(self):
        self._mixer.clear()

    def fade_voices(self):
        self._mixer.fade_all(self.sr)

    def _callback(self, outdata, frames, _time, _status):
        outdata[:] = 0
        with self._lock:
            sr = self.sr
            if self.playing and self.buf is not None:
                pos = 0
                while pos < frames:
                    if self.loop:
                        start, end = self.loop
                        if self._frame >= end:
                            self._frame = start
                            self.loop_count += 1
                        avail = end - self._frame
                    else:
                        avail = len(self.buf) - self._frame
                    if avail <= 0:
                        self.playing = False
                        break
                    take = min(avail, frames - pos)
                    outdata[pos:pos + take] = \
                        self.buf[self._frame:self._frame + take]
                    self._frame += take
                    pos += take
        # mix keysound voices / hitsounds on top
        self._mixer.mix(outdata, frames, sr)

    def play(self, from_sec=0.0):
        with self._lock:
            self._frame = int(from_sec * self.sr)
            self.playing = True

    def pause(self):
        with self._lock:
            self.playing = False

    def resume(self):
        with self._lock:
            self.playing = True

    def seek(self, sec):
        with self._lock:
            self._frame = int(sec * self.sr)

    def set_loop(self, start_sec, end_sec):
        with self._lock:
            self.loop = (int(start_sec * self.sr),
                         int(end_sec * self.sr))
            self.loop_count = 0

    def clear_loop(self):
        with self._lock:
            self.loop = None

    def position(self):
        with self._lock:
            return self._frame / self.sr

    @property
    def ended(self):
        return (self.buf is not None and not self.loop
                and self._frame >= len(self.buf) - self.sr // 20)


def make_engine():
    try:
        return SoundDeviceEngine(), True
    except Exception as e:
        print(f"[audio] sounddevice unavailable ({e}); "
              f"running silent clock mode. Install with: pip install sounddevice",
              file=sys.stderr)
        return ClockEngine(), False
