import time
from collections import deque

from PySide6.QtCore import QObject, QTimer, Signal

from services.middleware import describe_send_result
from state.temp_status import ALARM_TIERS, NO_DATA, is_escalation, temp_status
from utils import ConfigService, setup_logger
from utils.audio_alerts import AudioAlerts
from utils.sensor_log import SensorLogWriter
from .use_channels import ChannelManager
from .use_sensor import SensorController
from .use_watchdog import HardwareWatchdog
from .use_safety import SafetyController
from .use_selection import SelectionManager
from .waveform_auth import WaveformAuth

# ECM's TX LINK graph keeps the last 40 transmissions.
TX_HISTORY_LEN = 40

UPTIME_TICK_MS = 1000
# How many 1s ticks between persisting uptime to config.json while the app
# is running - so a crash/power loss only loses a few seconds of credit
# instead of the whole session (which only saved on a clean shutdown()).
UPTIME_SAVE_EVERY_TICKS = 30


class AppController(QObject):

    uptime_changed = Signal(int)  # total accumulated uptime, in seconds
    # App-wide event log (ECM's status console): waveform changes,
    # security alerts and the like, already "[HH:MM:SS] "-stamped. The
    # main window shows these in its Logs panel next to the TX/RX lines.
    event_logged = Signal(str)
    tx_recorded = Signal()
    temp_status_changed = Signal(str)  # ECM tier: OPTIMAL / NORMAL / LOW ALERT / WARNING / CRITICAL / NO DATA

    def __init__(self, config: ConfigService | None = None, logger=None):
        # config/logger are injectable (rather than always constructed
        # here) so tests can point them at a temp dir instead of the real
        # ConfigService.CONFIG_PATH/log folder - see
        # tests/dry_run.py's make_app_controller().
        super().__init__()
        self.config = config or ConfigService()
        self.logger = logger or setup_logger(self.config.get("log_folder", "logs"))
        self.audio = AudioAlerts(self.config)
        self.temp_status = NO_DATA
        self.channels = ChannelManager(self.config, self.logger)
        # (accepted, channel number, return code), oldest first.
        self.tx_history: deque = deque(maxlen=TX_HISTORY_LEN)
        self._last_tx_code: dict[int, object] = {}
        self.channels.tx_result.connect(self._on_tx_result)

        # ECM's hardware-drop alarm + auto-reconnect watchdog
        # (use_watchdog.py). Silent until the rack has been reached
        # once this session. config "hardware_watchdog": false turns
        # its timer off.
        self.watchdog = HardwareWatchdog(
            self.channels.port_scheduler, self._probe_hardware,
            enabled=self.config.get("hardware_watchdog", True) is not False, parent=self,
        )
        self.watchdog.dropped.connect(self._on_hardware_dropped)
        self.watchdog.recovered.connect(self._on_hardware_recovered)

        # Amplifier temperature/humidity sensors - a real, separate raw
        # serial (Modbus RTU) connection, unrelated to the RS-422/
        # Transit.dll bus above. The kill switch listens to it directly
        # and forces every channel off the moment the rack-wide average
        # reading crosses KILL_SWITCH_THRESHOLD_C (use_safety.py).
        self.sensor = SensorController()
        self.safety = SafetyController(self.channels)
        self.sensor_log = SensorLogWriter(self.config)
        self.sensor.changed.connect(self._on_sensor_changed)
        self.selection = SelectionManager()
        self.waveform_auth = WaveformAuth(self.config)
        # Starts with every channel selected, matching the Bulk Actions
        # combo's own new default ("Select All", not "Custom") - direct
        # request. BulkActionsBar's _sync_row_select_combo() picks this
        # up automatically (selected == every address -> "Select All"),
        # no separate combo-index wiring needed here.
        self.selection.select_all(self.channels.controllers.keys())

        self._uptime_base = self.config.get("total_uptime_seconds", 0) or 0
        self._session_start = time.monotonic()
        self._uptime_ticks_since_save = 0
        self._uptime_timer = QTimer(self)
        self._uptime_timer.timeout.connect(self._on_uptime_tick)
        self._uptime_timer.start(UPTIME_TICK_MS)

    def log_event(self, text: str):
        line = f"[{time.strftime('%H:%M:%S')}] {text}"
        self.logger.info(text)
        self.event_logged.emit(line)

    def _on_tx_result(self, channel: int, ok: bool, code):
        self.tx_history.append((ok, channel, code))
        self.tx_recorded.emit()
        # Logged when a channel's result CHANGES, not on every send - a
        # DLL that refuses every frame would otherwise add a second line
        # for each TX line already in the log.
        previous = self._last_tx_code.get(channel, "none")
        self._last_tx_code[channel] = code if not ok else "ok"
        if not ok and code != previous:
            self.log_event(f"CH{channel:02d}: {describe_send_result(code)}")
            self.audio.play("error")
        elif ok and previous not in ("ok", "none"):
            self.log_event(f"CH{channel:02d}: commands accepted again")
        if not ok and code == -1:
            self.watchdog.verify_after_send_failure()

    def _probe_hardware(self) -> bool:
        # One AutoConnectSDR() + DisconnectSDR() - the same check the
        # Connection card's Connect button has always done.
        from .use_connection import ConnectionController

        probe = ConnectionController()
        connected = probe.connect(
            "DLL",
            self.config.get("baud_rate", 115200),
            self.config.get("parity", "N"),
            self.config.get("data_bits", 8),
        )
        probe.disconnect()
        return connected

    def _on_hardware_dropped(self):
        self.log_event("CRITICAL ALARM: Device dropped unexpectedly!")
        self.audio.play("error")

    def _on_hardware_recovered(self):
        self.log_event("RECONNECT SUCCESS: Hardware re-established")

    def current_uptime_seconds(self) -> int:
        return int(self._uptime_base + (time.monotonic() - self._session_start))

    def _on_sensor_changed(self):
        avg = self.sensor.average_temperature()
        self.safety.on_sensor_reading(avg)
        self.sensor_log.tick(self.sensor.units)
        self._update_temp_status(avg)

    def _update_temp_status(self, avg):
        status = temp_status(avg)
        if status == self.temp_status:
            return
        previous, self.temp_status = self.temp_status, status
        reading = f" ({avg:.1f} C average)" if avg is not None else ""
        self.log_event(f"TEMP STATUS: {status}{reading}")
        if status in ALARM_TIERS and is_escalation(previous, status):
            self.audio.play("error")
        self.temp_status_changed.emit(status)

    def _on_uptime_tick(self):
        seconds = self.current_uptime_seconds()
        self.uptime_changed.emit(seconds)
        self._uptime_ticks_since_save += 1
        if self._uptime_ticks_since_save >= UPTIME_SAVE_EVERY_TICKS:
            self._uptime_ticks_since_save = 0
            self._save_uptime(seconds)

    def _save_uptime(self, seconds: int | None = None):
        if seconds is None:
            seconds = self.current_uptime_seconds()
        self.config.set("total_uptime_seconds", seconds)
        self.config.save()

    def shutdown(self):
        self._uptime_timer.stop()
        self.watchdog.stop()
        self.sensor.disconnect()
        self.channels.end_sessions()
        self.channels.save_all()
        self.channels.shutdown()
        self._save_uptime()
        self.config.save()
