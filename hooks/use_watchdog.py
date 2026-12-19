from PySide6.QtCore import QObject, QTimer, Signal

# ECM Management System's hardware watchdog (its heartbeat_timer /
# _check_heartbeat / _handle_unplugged_alarm / auto_reconnect_sdr /
# _handle_recovered_port), adapted to this app's connection model.
#
# ECM keeps one COM connection open and asks CheckConnection() on a
# timer. This app never keeps one open - every channel command does its
# own AutoConnectSDR() -> send -> DisconnectSDR() (use_channel.py's
# _find_and_open_connection()) - so the heartbeat here is the same
# connect-then-disconnect probe as the Connection card's own Connect
# button. It goes through the channels' shared PortScheduler, the same
# queue every channel command waits in, so a heartbeat can never land
# in the middle of a real command on the same port.
HEARTBEAT_MS = 10000   # while connected: is the rack still there?
RECONNECT_MS = 5000    # while dropped: same 5s as the launch retry (sdr_c's)

UNKNOWN = "unknown"      # never reached the rack this session - no alarm for that
CONNECTED = "connected"
DROPPED = "dropped"


class HardwareWatchdog(QObject):

    state_changed = Signal(str)
    dropped = Signal()
    recovered = Signal()

    def __init__(self, port_scheduler, probe, enabled: bool = True, parent=None):
        super().__init__(parent)
        self._scheduler = port_scheduler
        self._probe = probe            # () -> bool: one connect + disconnect
        self.enabled = enabled         # config "hardware_watchdog": false turns the timer off
        self.state = UNKNOWN
        self._check_pending = False
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.check)

    def probe_now(self) -> bool:
        """Synchronous probe for the launch power-on, its retry and the
        Connect button - the result feeds the watchdog too."""
        connected = bool(self._probe())
        self.report(connected)
        return connected

    def check(self):
        """Queued probe (heartbeat / reconnect tick / a send that found
        no hardware). Runs when the port is free."""
        if self._check_pending:
            return
        self._check_pending = True
        self._scheduler.acquire(self, self._run_check)

    def verify_after_send_failure(self):
        # A channel command that couldn't reach the hardware (ECM's -1)
        # is a hint, not proof - confirm with a probe instead of raising
        # the alarm on one failed send. Deferred so it never runs inside
        # the failing channel's own signal handler.
        if self.enabled and self.state == CONNECTED:
            QTimer.singleShot(0, self.check)

    def report(self, connected: bool):
        previous = self.state
        if connected:
            self.state = CONNECTED
        elif previous == CONNECTED:
            self.state = DROPPED
        if self.state == previous:
            return
        self._schedule()
        self.state_changed.emit(self.state)
        if self.state == DROPPED:
            self.dropped.emit()
        elif previous == DROPPED:
            self.recovered.emit()

    def stop(self):
        self._timer.stop()
        self._scheduler.cancel(self)
        self._check_pending = False

    def _schedule(self):
        if not self.enabled or self.state == UNKNOWN:
            self._timer.stop()
            return
        self._timer.start(HEARTBEAT_MS if self.state == CONNECTED else RECONNECT_MS)

    def _run_check(self):
        try:
            connected = bool(self._probe())
        finally:
            self._check_pending = False
            self._scheduler.release(self)
        self.report(connected)
