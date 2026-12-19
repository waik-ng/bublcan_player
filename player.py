"""BublCan Player -- rhythm game chart player (Python prototype).

Cross-platform, native high-refresh rendering: the audio sample
clock is the single source of truth for song position, and note
positions are computed from it every frame, so playback stays smooth
and in sync at 60/120/144/240 Hz alike.

Layout: common (config/theme) / engine (audio) / game (judgment) /
ui (fonts, background, shared draw) / pages (per-page draw+events) /
app (state machine + main loop). This module is the entry point and
re-exports the public names tests and tools import.

Run:  python player.py [song.vos] [--speed 80] [--scroll 1.2]
      (or start without arguments for the main menu)
"""

from common import *  # noqa: F401,F403  (BUILD, theme, lane config...)
from common import dlog, dlog_once, fmt_scroll, set_lane_keys  # noqa: F401
from engine import (ClockEngine, SoundDeviceEngine, VoiceMixer,  # noqa: F401
                    make_engine)
from game import Game, LoadCancelled, NoteState, is_hold_note  # noqa: F401
from ui import (RendererBase, ScaledImg, ScaledSurf, content_transform,  # noqa: F401
                hold_max_rate, hold_repeat_rate, next_select_focus,
                page_jump, present_content, spring_step)
from app import App, Renderer, main  # noqa: F401

if __name__ == "__main__":
    main()
