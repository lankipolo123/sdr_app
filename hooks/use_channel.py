import struct
from collections import deque

from PySide6.QtCore import QObject, QTimer, Signal

from services.middleware import dll_log_text
from services.protocol import commands, constants as c
from services.protocol.packet_parser import ParsedFrame, describe_command
from state.band_modes import (
    BAND_ALLOWED_WAVEFORMS, BAND_FULL, band_freq_bw, band_long_name, normalize_band,
)
from state.channel_state import ChannelState
from state.level_map import LEVEL_TO_HEX, HEX_TO_LEVEL, LEVEL_LABELS_FULL
from state.waveforms import DEFAULT_WAVEFORM, waveform_description
from .use_connection import ConnectionController

RESPONSE_TIMEOUT_MS = 300
RETRY_MAX_ATTEMPTS = 1


class ChannelController(QObject):

    command_timeout = Signal(str)
    busy_changed = Signal(bool)
    # One per frame handed to the DLL (or that couldn't be): whether
    # SendCommandToSDR accepted it, and its return code (None = the DLL
    # couldn't be called at all). Feeds ECM's TX LINK graph.
    tx_result = Signal(bool, object)
    raw_tx = Signal(bytes)
    raw_rx = Signal(bytes)

    def __init__(self, state: ChannelState, baud: int = 115200, parity: str = "N",
                 data_bits: int = 8, logger=None, preferred_port: str | None = None,
                 port_scheduler=None):
        super().__init__()
        self.state = state
        self.baud = baud
        self.parity = parity
        self.data_bits = data_bits
        self.logger = logger
        self.preferred_port = preferred_port
        self.port_scheduler = port_scheduler
        self._awaiting_port = False
        self._temp_conn: ConnectionController | None = None
        self._pending_timer: QTimer | None = None
        self._pending_label = None
        self._pending_state_update: dict | None = None
        self._pending_frame: bytes | None = None
        self._pending_attempt = 0
        self._queue: deque = deque()
        self._busy = False
        # What ON/OFF state was last actually QUEUED, updated the
        # instant a command is enqueued - not what's been confirmed or
        # even applied yet (self.state.data.output_on only changes once
        # a command SETTLES). resume_output() reads this to decide
        # whether Output ON still needs enqueuing, matching sdr_c's
        # g_last_queued_output (channels.c) rather than gating on
        # applied state: two rapid resume-from-off calls before the
        # first settles would otherwise both see output_on=False and
        # each enqueue a duplicate Output ON + Set Power pair.
        self._last_queued_output_on: bool | None = None
        # Same idea for the Signal Control frame's mode and power bytes:
        # what was last QUEUED, while anything is still in flight. A
        # waveform pick followed by a slider move before the first frame
        # settles would otherwise build the second frame from the old,
        # still-applied mode and quietly undo the pick. Cleared once the
        # queue drains (state is then authoritative again), on a device
        # reject, and on cancel_pending().
        self._queued_mode: int | None = None
        self._queued_power_code: int | None = None
        self._queued_band: int | None = None


    @property
    def address(self) -> int:
        return self.state.data.address

    @property
    def wire_address(self) -> int:
        return self.state.display_number

    @property
    def display_name(self) -> str:
        return f"CH{self.state.display_number:02d}"


    def turn_output_on(self):
        self._last_queued_output_on = True
        self._enqueue(commands.output_on(self.wire_address), "Output ON", {"output_on": True})

    def turn_output_off(self):
        self._last_queued_output_on = False
        self._enqueue(commands.output_off(self.wire_address), "Output OFF", {"output_on": False})

    def _current_mode(self) -> int:
        if self._queued_mode is not None:
            return self._queued_mode
        d = self.state.data
        return d.mode if d.mode is not None else c.BLIND_DEFAULT_MODE

    def _current_power_code(self) -> int:
        if self._queued_power_code is not None:
            return self._queued_power_code
        d = self.state.data
        return d.power_code if d.power_code is not None else LEVEL_TO_HEX[d.last_level]

    def _current_band(self) -> int:
        if self._queued_band is not None:
            return self._queued_band
        return normalize_band(self.address, self.state.data.band)

    def effective_mode(self) -> int:
        """The waveform this channel is on, or about to be on once what's
        queued settles - what the card's waveform dropdown shows."""
        return self._current_mode()

    def effective_band(self) -> int:
        """Same for the FL/UL/DL band."""
        return self._current_band()

    def _clear_queued_signal(self):
        self._queued_mode = None
        self._queued_power_code = None
        self._queued_band = None

    def _send_signal(self, mode: int, power_code: int, label: str, state_update: dict, band: int | None = None):
        # Frequency/bandwidth are this channel's own real, fixed hardware
        # band (state/channel_bands.py) - always sent as-is, never a
        # shared guessed default, matching sdr_c's channel_set_level()
        # (always calls channel_freq_mhz(index)/channel_bandwidth_mhz(index),
        # no blind-default fallback exists on that side at all). Sending
        # a WRONG channel's frequency here would be a real RF correctness
        # bug, not a display-only one. While a channel is on its UL or DL
        # band (ECM's split bands, state/band_modes.py) that half's own
        # centre/bandwidth goes out instead - the same bytes ECM's
        # transit.dll sends for it.
        band = self._current_band() if band is None else normalize_band(self.address, band)
        freq, bandwidth = band_freq_bw(self.address, band)
        frame = commands.set_signal(self.wire_address, mode, freq, bandwidth, power_code)
        self._queued_mode = mode
        self._queued_power_code = power_code
        self._queued_band = band
        self._enqueue(frame, label, state_update)

    def set_power(self, power_code: int):
        level_name = LEVEL_LABELS_FULL.get(HEX_TO_LEVEL.get(power_code), "unknown level")
        self._send_signal(self._current_mode(), power_code, f"Power -> {level_name}", {"power_code": power_code})

    def set_mode(self, mode: int):
        label = f"Mode -> {waveform_description(mode)}"
        update = {"mode": mode}
        band = None
        if mode not in BAND_ALLOWED_WAVEFORMS and self._current_band() != BAND_FULL:
            # ECM only runs UL/DL with PRN Mode 1-3 - CW goes back to the
            # full band in the same frame.
            band = BAND_FULL
            update["band"] = BAND_FULL
            label += ", band -> Full"
        self._send_signal(mode, self._current_power_code(), label, update, band=band)

    def can_use_split_band(self) -> bool:
        return self._current_mode() in BAND_ALLOWED_WAVEFORMS

    def set_band(self, band: int) -> bool:
        """ECM's FL/UL/DL buttons. UL/DL transmit at High only - ECM's
        frames for them always carry power 00 and it locks the power
        ladder while one is active - so switching to one forces High;
        going back to FL keeps the current level. Returns False (nothing
        sent) for a band this channel doesn't have, or UL/DL while it's
        on CW."""
        band = normalize_band(self.address, band)
        if band != BAND_FULL and not self.can_use_split_band():
            return False
        if band != BAND_FULL:
            power_code = LEVEL_TO_HEX[3]
            update = {"band": band, "power_code": power_code}
        else:
            power_code = self._current_power_code()
            update = {"band": band}
        freq, bandwidth = band_freq_bw(self.address, band)
        self._send_signal(
            self._current_mode(), power_code,
            f"Band -> {band_long_name(self.address, band)} ({freq} MHz, {bandwidth} MHz wide)",
            update, band=band,
        )
        return True

    def ensure_output_on(self):
        if self._last_queued_output_on is not True:
            self.turn_output_on()

    def resume_output(self, power_code: int):
        self.ensure_output_on()
        self.set_power(power_code)

    def apply_defaults(self):
        """Reset to Default for one channel: Output ON, then PRN Mode 1 at
        HIGH on the full band in a single Signal Control frame - same as
        sdr_c's on_reset_to_default_clicked(), which also forces the
        waveform back to Pseudo Random Noise rather than keeping whatever
        the channel was last set to."""
        self.ensure_output_on()
        high = LEVEL_TO_HEX[3]
        self._send_signal(
            DEFAULT_WAVEFORM, high, f"Defaults -> {waveform_description(DEFAULT_WAVEFORM)}, Full band, High",
            {"mode": DEFAULT_WAVEFORM, "power_code": high, "band": BAND_FULL}, band=BAND_FULL,
        )

    def read_status(self):
        self._enqueue(commands.query_status(self.wire_address), "Status query")


    def _enqueue(self, frame: bytes, label: str, state_update: dict | None = None):
        self._queue.append((frame, label, state_update))
        if self._pending_timer is None and self._temp_conn is None and not self._awaiting_port:
            self._send_next()

    def _set_busy(self, value: bool):
        if self._busy == value:
            return
        self._busy = value
        self.busy_changed.emit(value)

    def _send_next(self):
        if not self._queue:
            self._clear_queued_signal()
            if self.port_scheduler is not None:
                self.port_scheduler.release(self)
            self._set_busy(False)
            return
        frame, label, state_update = self._queue.popleft()
        self._pending_attempt = 0
        self._pending_frame, self._pending_label, self._pending_state_update = frame, label, state_update
        self._set_busy(True)
        self._request_attempt()


    def _request_attempt(self):
        if self.port_scheduler is None:
            self._open_and_send(self._pending_frame, self._pending_label, self._pending_state_update)
            return
        self.port_scheduler.release(self)
        self._awaiting_port = True
        self.port_scheduler.acquire(self, self._on_port_granted)

    def _on_port_granted(self):
        self._awaiting_port = False
        self._open_and_send(self._pending_frame, self._pending_label, self._pending_state_update)


    def _open_and_send(self, frame: bytes, label: str, state_update: dict | None):
        conn = self._find_and_open_connection()
        if conn is None:
            if self.logger:
                self.logger.warning(f"TX ch{self.wire_address} ({label}): no port opened successfully.")
            # Same as ECM's -1: hardware not reachable.
            self.tx_result.emit(False, -1)
            self._pending_frame = frame
            self._pending_label = label
            self._pending_state_update = state_update
            self._on_response_timeout()
            return

        self._temp_conn = conn
        conn.frame_received.connect(self._on_frame_received)
        conn.raw_tx.connect(self.raw_tx.emit)
        conn.raw_rx.connect(self.raw_rx.emit)
        conn.raw_rx.connect(self._on_raw_rx_bytes)
        self._send(frame, label, state_update)

    def _on_raw_rx_bytes(self, chunk: bytes):
        if self.logger:
            self.logger.info(f"RAW RX ch{self.wire_address}: {dll_log_text(chunk)}")

    def _find_and_open_connection(self) -> ConnectionController | None:
        ports = ConnectionController.list_ports()
        if self.preferred_port in ports:
            ports = [self.preferred_port] + [p for p in ports if p != self.preferred_port]
        for port in ports:
            conn = ConnectionController()
            if conn.connect(port, self.baud, self.parity, self.data_bits):
                self.preferred_port = port
                return conn
        return None

    def _send(self, frame: bytes, label: str, state_update: dict | None = None):
        if self.logger:
            attempt_note = f" (attempt {self._pending_attempt + 1}/{RETRY_MAX_ATTEMPTS})" if self._pending_attempt else ""
            self.logger.info(
                f"TX ch{self.wire_address} ({label}){attempt_note}: "
                f"{describe_command(frame)} | {dll_log_text(frame)}"
            )

        sent = self._temp_conn.send(frame)
        code = self._temp_conn.last_return_code
        if not sent:
            self.tx_result.emit(False, code if code is None or code < 0 else -1)
            self._close_temp_conn()
            self._send_next()
            return
        self.tx_result.emit(code is not None and code >= 0, code)

        self._pending_frame = frame
        self._pending_label = label
        self._pending_state_update = state_update
        self._pending_timer = QTimer()
        self._pending_timer.setSingleShot(True)
        self._pending_timer.timeout.connect(self._on_response_timeout)
        self._pending_timer.start(RESPONSE_TIMEOUT_MS)

    def _close_temp_conn(self):
        if self._temp_conn is not None:
            for signal, slot in (
                (self._temp_conn.frame_received, self._on_frame_received),
                (self._temp_conn.raw_tx, self.raw_tx.emit),
                (self._temp_conn.raw_rx, self.raw_rx.emit),
                (self._temp_conn.raw_rx, self._on_raw_rx_bytes),
            ):
                try:
                    signal.disconnect(slot)
                except (TypeError, RuntimeError):
                    pass
            self._temp_conn.disconnect()
            self._temp_conn = None

    def _on_frame_received(self, frame: ParsedFrame):
        if frame.addr != self.wire_address:
            return
        self.handle_frame(frame)


    def _reset_pending(self) -> tuple[str | None, dict | None]:
        label = self._pending_label
        state_update = self._pending_state_update
        if self._pending_timer is not None:
            self._pending_timer.stop()
            self._pending_timer = None
        self._pending_label = None
        self._pending_state_update = None
        self._pending_frame = None
        self._pending_attempt = 0
        return label, state_update

    def _cancel_pending_timeout(self):
        self._reset_pending()

    def cancel_pending(self):
        self._cancel_pending_timeout()
        self._close_temp_conn()
        self._queue.clear()
        self._clear_queued_signal()
        self._awaiting_port = False
        if self.port_scheduler is not None:
            self.port_scheduler.cancel(self)
        self._set_busy(False)

    def _on_response_timeout(self):
        self._pending_attempt += 1
        if self._pending_attempt < RETRY_MAX_ATTEMPTS:
            self._pending_timer = None
            self._close_temp_conn()
            self._request_attempt()
            return

        label, state_update = self._reset_pending()
        self._close_temp_conn()

        if state_update:
            msg = (
                f"{self.display_name}: no response after {RETRY_MAX_ATTEMPTS} attempts "
                f"for {label} - applied anyway, UNCONFIRMED (module may not have received it)."
            )
            if self.logger:
                self.logger.warning(msg)
            self.command_timeout.emit(msg)
            self.state.update(unconfirmed=True, **state_update)
        else:
            msg = f"{self.display_name}: no response after {RETRY_MAX_ATTEMPTS} attempts for: {label}"
            if self.logger:
                self.logger.warning(msg)
            self.command_timeout.emit(msg)
            self.state.update(unconfirmed=True)
        self._send_next()

    def handle_frame(self, frame: ParsedFrame):
        pending_label = self._pending_label
        is_ack = frame.type in (c.TYPE_OUTPUT_SWITCH, c.TYPE_SIGNAL_CONTROL) and len(frame.buf) == 1
        is_status = frame.type == c.TYPE_STATUS_QUERY and len(frame.buf) >= 6

        if is_status and pending_label != "Status query":
            if self.logger:
                self.logger.warning(
                    f"{self.display_name}: ignoring unexpected Status Query frame "
                    f"while waiting for {pending_label or 'nothing'} - likely "
                    f"collision noise, not a real response: {dll_log_text(frame.raw)}"
                )
            return
        if not is_ack and not is_status:
            if self.logger:
                self.logger.warning(
                    f"{self.display_name}: ignoring unrecognized frame while "
                    f"waiting for {pending_label or 'nothing'}: {dll_log_text(frame.raw)}"
                )
            return

        pending_update = self._pending_state_update
        self._cancel_pending_timeout()
        self._close_temp_conn()
        if self.logger:
            self.logger.info(f"RX ch{self.wire_address}: {dll_log_text(frame.raw)} -> {frame.describe()}")

        if is_ack:
            if frame.buf[0] == c.RESP_SUCCESS:
                if pending_update:
                    self.state.update(unconfirmed=False, **pending_update)
            else:
                msg = f"{self.display_name}: device rejected {pending_label or 'command'}"
                if self.logger:
                    self.logger.warning(msg)
                self.command_timeout.emit(msg)
                self._clear_queued_signal()
                self.state.update()
            self._send_next()
        else:
            output = frame.buf[0]
            mode = frame.buf[1]
            freq = struct.unpack(">H", frame.buf[2:4])[0]
            bw_code = frame.buf[4]
            pw_code = frame.buf[5]
            self.state.update(
                unconfirmed=False,
                output_on=bool(output),
                mode=mode,
                frequency_mhz=freq,
                bandwidth_mhz=c.BANDWIDTH_CODES_REV.get(bw_code),
                power_code=pw_code,
            )
            self._send_next()
