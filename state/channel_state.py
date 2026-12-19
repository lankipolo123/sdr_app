import time
from dataclasses import dataclass, field
from PySide6.QtCore import QObject, Signal

from .level_map import DEFAULT_RESUME_LEVEL


@dataclass
class ChannelStateData:
    address: int
    output_on: bool = False
    mode: int | None = None
    frequency_mhz: int | None = None
    bandwidth_mhz: int | None = None
    power_code: int | None = None
    last_level: int = DEFAULT_RESUME_LEVEL
    # ECM's FL/UL/DL band (state/band_modes.py): BAND_FULL = the
    # channel's whole band, BAND_UL/BAND_DL = just its uplink/downlink
    # half. Only CH1-3 and CH5-7 can be anything but full.
    band: int = 0
    # Tracked for parity with sdr_c's ChannelState.unconfirmed
    # (channels.h) - true whenever the last applied state was optimistic
    # (settled on timeout, never ACKed), false once/if a real confirmed
    # response is ever received. Deliberately NOT surfaced as a UI badge:
    # sdr_c's own source comment (main.c, the channel-card repaint path)
    # explains why it tracks this without ever displaying it - "every
    # blind send ends up unconfirmed by design... that flag isn't worth
    # repeating" - since there's currently no confirmed-response path on
    # either side, this would always read true for every channel and
    # carry zero information as a badge, exactly the reasoning sdr_c
    # itself gives for leaving it undisplayed.
    unconfirmed: bool = False
    # Cumulative ON-time, in seconds, accumulated BEFORE the channel's
    # current ON period (or the whole total, while it's off) - an
    # odometer, not an app-uptime counter. See ChannelState's
    # current_uptime_seconds()/_on_since for the live-tracking half of
    # this, direct port of the C rewrite's
    # g_channel_uptime_base_seconds/g_channel_on_since_ms.
    uptime_base_seconds: float = 0.0
    # ECM's Channel Uptime History: this channel's last few ON
    # sessions, newest first, as (length in seconds, "MM/DD/YYYY" it
    # ended). A session ends when the channel goes OFF, or when the app
    # closes while it's still ON (ChannelState.end_session()).
    session_history: list = field(default_factory=list)


SESSION_HISTORY_LEN = 5


class ChannelState(QObject):

    changed = Signal()

    def __init__(self, address: int):
        super().__init__()
        self.data = ChannelStateData(address=address)
        self._on_since: float | None = None

    @property
    def display_number(self) -> int:
        return self.data.address + 1

    def init_uptime_tracking(self):
        """Call once, after any saved fields (including output_on) have
        been applied directly to self.data at construction - see
        ChannelManager._make_state(). A channel restored as already ON
        starts a fresh ON period timed from app launch (the app has no
        way to know how long it was ON while it wasn't running, so that
        gap isn't credited - only time the app actually tracked ever
        counts), same behavior as the C rewrite's first WM_TIMER tick
        after startup."""
        self._on_since = time.monotonic() if self.data.output_on else None

    def current_uptime_seconds(self) -> float:
        live = (time.monotonic() - self._on_since) if self._on_since is not None else 0.0
        return self.data.uptime_base_seconds + live

    def _record_session(self, seconds: float):
        if seconds < 1:
            return
        self.data.session_history.insert(0, (int(seconds), time.strftime("%m/%d/%Y")))
        del self.data.session_history[SESSION_HISTORY_LEN:]

    def end_session(self):
        """Closes the current ON period into the history without
        turning anything off - for app shutdown, where the hardware may
        well stay on but this app stops tracking it. The total
        (current_uptime_seconds()) is unchanged; a channel restored as
        ON next launch starts a new session."""
        if self._on_since is None:
            return
        session = time.monotonic() - self._on_since
        self.data.uptime_base_seconds += session
        self._on_since = None
        self._record_session(session)

    def update(self, **kwargs):
        if "output_on" in kwargs and kwargs["output_on"] != self.data.output_on:
            if kwargs["output_on"]:
                self._on_since = time.monotonic()
            elif self._on_since is not None:
                session = time.monotonic() - self._on_since
                self.data.uptime_base_seconds += session
                self._on_since = None
                self._record_session(session)
        for k, v in kwargs.items():
            setattr(self.data, k, v)
        self.changed.emit()
