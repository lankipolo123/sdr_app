import contextlib

from PySide6.QtWidgets import QComboBox, QHBoxLayout, QVBoxLayout, QLabel, QCheckBox, QPushButton, QSizePolicy
from PySide6.QtCore import Qt, QTimer, Signal

from .card import Card
from .power_button import PowerButton
from .level_slider import LevelSlider
from .password_dialog import request_waveform_access
from styles import theme_colors
from styles.theme_colors import checkbox_style
from state.level_map import LEVEL_TO_HEX, HEX_TO_LEVEL, LEVEL_LABELS, LEVEL_LABELS_FULL
from state.band_modes import (
    BAND_CODES, BAND_FULL, band_labels, band_long_name, band_range_text, has_split_bands,
)
from state.waveforms import (
    DEFAULT_WAVEFORM, PROTECTED_WAVEFORMS, WAVEFORM_CODES, WAVEFORM_LABELS, waveform_description,
)
from utils.time_format import format_uptime

SLIDER_SEND_DEBOUNCE_MS = 250
UPTIME_TICK_MS = 1000


class _ClickableLabel(QLabel):
    """Plain QLabel with a click signal - used for the status text/dot so
    it can double as the per-channel kill-switch reset control (click a
    tripped card's status to reset just that one), same idiom the C
    rewrite's status line uses."""

    clicked = Signal()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class _WaveformCombo(QComboBox):
    """QComboBox that ignores the mouse wheel. The card grid scrolls, and a
    stock combo would grab every wheel tick that passes over it - each
    one changing the channel's waveform (and popping the password
    prompt for the protected ones) while someone is only scrolling the
    page. Ignoring the event hands it on to the scroll area instead."""

    def wheelEvent(self, event):
        event.ignore()


@contextlib.contextmanager
def _signal_lock(widget):
    widget.blockSignals(True)
    try:
        yield
    finally:
        widget.blockSignals(False)


class ChannelCard(Card):

    MIN_WIDTH = 180
    MAX_WIDTH = 300
    MAX_HEIGHT = 150

    def __init__(self, controller, state, safety, selection, waveform_auth=None, log_event=None,
                 play_sound=None, parent=None):
        super().__init__(f"CH{state.display_number:02d}", icon="broadcast-tower.png")
        self.setMinimumWidth(self.MIN_WIDTH)
        self.setMaximumWidth(self.MAX_WIDTH)
        self.setMaximumHeight(self.MAX_HEIGHT)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.layout().setContentsMargins(6, 5, 6, 5)
        # Header-to-body gap trimmed from Card's 6px to 3px: it pays for
        # the waveform dropdown being a few px taller than the title it
        # shares the header row with, so the card - and the 4x4 grid -
        # stays exactly as tall as before the dropdown came back.
        self.layout().setSpacing(3)
        self.body_layout.setSpacing(3)
        self.controller = controller
        self.state = state
        self.safety = safety
        self.selection = selection
        self.waveform_auth = waveform_auth
        self._log_event = log_event
        self._play_sound = play_sound
        self.address = state.data.address
        self._pending_level = None
        self._send_debounce = QTimer(self)
        self._send_debounce.setSingleShot(True)
        self._send_debounce.timeout.connect(self._send_debounced_level)

        # Bulk Actions selection - inserted at the front of the card's
        # own header row (title/icon), which Card already built.
        self.select_checkbox = QCheckBox()
        self.select_checkbox.setStyleSheet(checkbox_style())
        self.select_checkbox.setToolTip(f"Select {self.controller.display_name} for bulk actions")
        # Set BEFORE connecting toggled - selection now starts with every
        # channel already selected (see AppController), so this has to
        # prime the checkbox's own checked state from that, and doing it
        # after connecting would fire toggled -> selection.toggle(),
        # which FLIPS rather than sets and would immediately deselect
        # this channel.
        self.select_checkbox.setChecked(self.selection.is_selected(self.address))
        self.select_checkbox.toggled.connect(lambda: self.selection.toggle(self.address))
        # Only shown in Custom mode - direct request, see SelectionManager's
        # own comment on custom_mode for why.
        self.select_checkbox.setVisible(self.selection.custom_mode)
        self.header_layout.insertWidget(0, self.select_checkbox)
        self.selection.changed.connect(self._on_selection_changed)

        # Per-channel waveform (Signal Control mode byte), back by direct
        # request with ECM Management System's labels: PRN Mode 1-3 and
        # CW. Sits at the right end of the header row, after Card's own
        # stretch, so the card doesn't get any taller. Applies on pick
        # (ECM's buttons do too - no separate Set button); PRN Mode 2/3
        # and CW ask for the password first (see _on_waveform_activated).
        self.waveform_combo = _WaveformCombo()
        for mode in WAVEFORM_CODES:
            self.waveform_combo.addItem(WAVEFORM_LABELS[mode], mode)
            tip = waveform_description(mode)
            if mode in PROTECTED_WAVEFORMS:
                tip += " - password required"
            self.waveform_combo.setItemData(self.waveform_combo.count() - 1, tip, Qt.ToolTipRole)
        self.waveform_combo.setFixedHeight(18)
        self.waveform_combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.waveform_combo.setCursor(Qt.PointingHandCursor)
        self.waveform_combo.activated.connect(self._on_waveform_activated)
        self.header_layout.addWidget(self.waveform_combo)

        self.status_dot = _ClickableLabel()
        self.status_dot.setFixedSize(8, 8)
        self.status_text = _ClickableLabel("STANDBY")
        self.status_dot.clicked.connect(self._on_status_clicked)
        self.status_text.clicked.connect(self._on_status_clicked)

        main_row = QHBoxLayout()
        main_row.setSpacing(6)

        left_col = QVBoxLayout()
        left_col.setSpacing(4)

        self.toggle = PowerButton()
        left_col.addWidget(self.toggle)

        status_row = QHBoxLayout()
        status_row.addWidget(self.status_dot)
        status_row.addWidget(self.status_text)
        status_row.addStretch()
        left_col.addLayout(status_row)

        # Real operating frequency range for this unit - the channel's
        # fixed full band (main.c's own per-card frequency label), or
        # just its uplink/downlink half while one of ECM's UL/DL bands
        # is active. Same state/band_modes.py source the Spectrum plot's
        # axis uses, so the two stay consistent; refreshed whenever the
        # band changes (_refresh_band_controls()).
        self.freq_label = QLabel(band_range_text(self.address, self.controller.effective_band()))
        self.freq_label.setStyleSheet(f"color: {theme_colors.TEXT_MUTED}; font-size: 10px;")
        left_col.addWidget(self.freq_label)

        left_col.addStretch()
        main_row.addLayout(left_col, 1)

        slider_row = QHBoxLayout()
        slider_row.setSpacing(4)
        self.slider = LevelSlider()
        slider_row.addWidget(self.slider)

        labels_col = QVBoxLayout()
        labels_col.setContentsMargins(0, 0, 0, 0)
        labels_col.setSpacing(0)
        self.level_labels = [None] * 4
        for level in reversed(range(4)):
            lbl = QLabel(LEVEL_LABELS[level])
            lbl.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
            lbl.setToolTip(f"L{level} - {LEVEL_LABELS_FULL[level]}")
            labels_col.addWidget(lbl, 1)
            self.level_labels[level] = lbl
        slider_row.addLayout(labels_col)
        main_row.addLayout(slider_row)

        self.body_layout.addLayout(main_row)

        # Live-ticking "Up HH:MM:SS" odometer (see ChannelState's
        # current_uptime_seconds()) - an odometer fact about the
        # hardware, independent of connection status, same as the C
        # rewrite's per-channel uptime.
        self.uptime_label = QLabel()
        self.uptime_label.setStyleSheet(f"color: {theme_colors.TEXT_MUTED}; font-size: 10px;")
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(2)
        bottom_row.addWidget(self.uptime_label)
        bottom_row.addStretch()

        # ECM's FL/UL/DL band buttons (FL/T1/T2 on CH7's TDD band) - only
        # on the six channels that have split bands (state/band_modes.py).
        self.band_buttons: dict[int, QPushButton] = {}
        if has_split_bands(self.address):
            labels = band_labels(self.address)
            for band in BAND_CODES:
                btn = QPushButton(labels[band])
                btn.setCheckable(True)
                btn.setFixedSize(24, 15)
                btn.setCursor(Qt.PointingHandCursor)
                tip = f"{band_long_name(self.address, band)} band: {band_range_text(self.address, band)}"
                if band != BAND_FULL:
                    tip += " - High power only, PRN Mode 1-3, channel ON"
                btn.setToolTip(tip)
                btn.clicked.connect(lambda _checked=False, b=band: self._on_band_clicked(b))
                bottom_row.addWidget(btn)
                self.band_buttons[band] = btn
            self._style_band_buttons()
        self.body_layout.addLayout(bottom_row)
        self._uptime_timer = QTimer(self)
        self._uptime_timer.timeout.connect(self._refresh_uptime)
        self._uptime_timer.start(UPTIME_TICK_MS)
        self._refresh_uptime()

        self.toggle.toggled.connect(self._on_toggle)
        self.slider.valueChanged.connect(self._on_slider)
        self.safety.changed.connect(self._on_safety_changed)

        self._style_border()
        self.slider.setEnabled(False)

        state.changed.connect(self._on_hardware_state_changed)
        self._on_hardware_state_changed()

        self.controller.busy_changed.connect(self._on_busy_changed)

    def _style_waveform_combo(self, is_on: bool):
        text_color = theme_colors.ACCENT_BLUE if is_on else theme_colors.TEXT_MUTED
        self.waveform_combo.setStyleSheet(
            f"QComboBox {{ color: {text_color}; font-size: 10px; font-weight: 600; "
            f"padding: 0px 4px; border-radius: 5px; }}"
            f"QComboBox::drop-down {{ width: 16px; }}"
            f"QComboBox::down-arrow {{ width: 9px; height: 9px; margin-right: 3px; }}"
            f"QComboBox QAbstractItemView {{ font-size: 11px; font-weight: 400; }}"
        )

    def _current_waveform(self) -> int:
        # The controller's view, not just applied state: a pick that's
        # still queued/in flight keeps showing instead of flicking back
        # to the old waveform whenever another command settles first.
        mode = self.controller.effective_mode()
        return mode if mode in WAVEFORM_LABELS else DEFAULT_WAVEFORM

    def _sync_waveform_combo(self):
        index = WAVEFORM_CODES.index(self._current_waveform())
        if self.waveform_combo.currentIndex() != index:
            with _signal_lock(self.waveform_combo):
                self.waveform_combo.setCurrentIndex(index)
        self.waveform_combo.setToolTip(f"Waveform: {waveform_description(self._current_waveform())}")

    def _log(self, text: str):
        if self._log_event is not None:
            self._log_event(text)

    def _sound(self, kind: str):
        # ECM's per-action alert tones: "high" for anything that lands
        # on High power, "normal" for other changes, "error" when a
        # request is refused.
        if self._play_sound is not None:
            self._play_sound(kind)

    def _on_waveform_activated(self, index: int):
        mode = WAVEFORM_CODES[index]
        if mode == self._current_waveform():
            return
        name = self.controller.display_name
        label = WAVEFORM_LABELS[mode]
        if mode in PROTECTED_WAVEFORMS:
            granted = self.waveform_auth is not None and request_waveform_access(
                self, self.waveform_auth, label, name,
                on_denied=lambda: self._log(f"SECURITY ALERT: Access Denied - wrong password for {name} {label}"),
            )
            if not granted:
                # Back to what the channel is really running - nothing
                # was sent.
                self._sync_waveform_combo()
                self._log(f"{name}: {label} not applied (no authorization)")
                self._sound("error")
                return
        band_before = self.controller.effective_band()
        self.controller.set_mode(mode)
        self._sync_waveform_combo()
        self._refresh_band_controls()
        self._refresh_slider_enabled(self.toggle.isChecked())
        self._log(f"{name}: waveform -> {waveform_description(mode)}")
        self._sound("normal")
        if self.controller.effective_band() != band_before:
            self._log(f"{name}: band -> Full ({label} runs on the full band only)")

    def _style_band_buttons(self):
        for band, btn in self.band_buttons.items():
            btn.setStyleSheet(
                f"QPushButton {{ background: transparent; color: {theme_colors.TEXT_MUTED}; "
                f"border: 1px solid {theme_colors.BORDER_SUBTLE}; border-radius: 4px; "
                f"padding: 0px; font-size: 9px; font-weight: 700; }}"
                f"QPushButton:checked {{ background: {theme_colors.ACCENT_BLUE}; color: white; "
                f"border-color: {theme_colors.ACCENT_BLUE}; }}"
                f"QPushButton:disabled {{ color: {theme_colors.BORDER_SUBTLE}; }}"
                f"QPushButton:checked:disabled {{ background: {theme_colors.BORDER_SUBTLE}; color: {theme_colors.TEXT_MUTED}; }}"
            )

    def _refresh_slider_enabled(self, is_on: bool):
        # ECM locks the power ladder while UL/DL is active (those bands
        # only transmit at High); FL or OFF frees it again.
        band = self.controller.effective_band()
        self.slider.setEnabled(is_on and band == BAND_FULL)
        self.slider.setToolTip(
            f"Locked at High while on {band_long_name(self.address, band)} - pick FL to change the level"
            if is_on and band != BAND_FULL else ""
        )

    def _refresh_band_controls(self):
        band = self.controller.effective_band()
        self.freq_label.setText(band_range_text(self.address, band))
        if not self.band_buttons:
            return
        split_ok = self.toggle.isChecked() and self.controller.can_use_split_band()
        for code, btn in self.band_buttons.items():
            with _signal_lock(btn):
                btn.setChecked(code == band)
            btn.setEnabled(code == BAND_FULL or split_ok)

    def _on_band_clicked(self, band: int):
        if band == self.controller.effective_band():
            self._refresh_band_controls()
            return
        name = self.controller.display_name
        if not self.controller.set_band(band):
            self._refresh_band_controls()
            return
        if band != BAND_FULL:
            # Forced to High (see ChannelController.set_band()) - show it
            # now rather than only once the frame settles.
            with _signal_lock(self.slider):
                self.slider.setValue(3)
            self._update_status(3)
        self._refresh_band_controls()
        self._refresh_slider_enabled(self.toggle.isChecked())
        self._log(f"{name}: band -> {band_long_name(self.address, band)} ({band_range_text(self.address, band)})")
        self._sound("high" if band != BAND_FULL else "normal")

    def _style_border(self, is_on: bool = False):
        if self.safety.is_tripped(self.address):
            border_color = theme_colors.STATUS_ERROR
        else:
            border_color = theme_colors.ACCENT_BLUE if is_on else theme_colors.BORDER_SUBTLE
        self.setStyleSheet(
            f"#Card {{ background: {theme_colors.SURFACE}; border: 1px solid {border_color}; border-radius: 10px; }}"
        )

    def _on_toggle(self, checked: bool):
        if checked and not self.safety.allow_power_on(self.address):
            with _signal_lock(self.toggle):
                self.toggle.setChecked(False)
            self._sound("error")
            return
        if checked:
            self.controller.turn_output_on()
        else:
            self.controller.turn_output_off()
        self._sound("normal")
        self._refresh_slider_enabled(checked)
        self._style_border(is_on=checked)
        self._style_waveform_combo(is_on=checked)
        self._refresh_band_controls()
        target_level = self.state.data.last_level if checked else 0
        with _signal_lock(self.slider):
            self.slider.setValue(target_level)
        self._update_status(target_level)

    def _on_slider(self, value: int):
        if value > 0:
            self.state.data.last_level = value
        should_be_checked = value > 0
        if self.toggle.isChecked() != should_be_checked:
            with _signal_lock(self.toggle):
                self.toggle.setChecked(should_be_checked)
            self._refresh_slider_enabled(should_be_checked)
            self._style_border(is_on=should_be_checked)
            self._style_waveform_combo(is_on=should_be_checked)
            self._refresh_band_controls()
        self._update_status(value)
        self._pending_level = value
        self._send_debounce.start(SLIDER_SEND_DEBOUNCE_MS)

    def _send_debounced_level(self):
        if self._pending_level is not None:
            self._send_level(self._pending_level)
            self._pending_level = None

    def _send_level(self, level: int):
        if level > 0 and not self.safety.allow_power_on(self.address):
            with _signal_lock(self.slider):
                self.slider.setValue(0)
            with _signal_lock(self.toggle):
                self.toggle.setChecked(False)
            self.slider.setEnabled(False)
            self._style_border(is_on=False)
            self._style_waveform_combo(is_on=False)
            self._refresh_band_controls()
            self._update_status(0)
            return
        code = LEVEL_TO_HEX[level]
        if code is None:
            self.controller.turn_output_off()
        elif self.state.data.output_on:
            self.controller.set_power(code)
        else:
            self.controller.resume_output(code)
        self._sound("high" if level == 3 else "normal")


    def _on_busy_changed(self, busy: bool):
        if busy:
            self.status_text.setText("SENDING...")
            self.status_text.setStyleSheet(f"color: {theme_colors.ACCENT_BLUE}; font-size: 12px; font-weight: 600;")
            self.status_dot.setStyleSheet(f"background: {theme_colors.ACCENT_BLUE}; border-radius: 4px;")
        else:
            self._update_status(self.slider.value())


    def _on_hardware_state_changed(self):
        d = self.state.data
        level = 0 if not d.output_on else HEX_TO_LEVEL.get(d.power_code, d.last_level)

        if self.toggle.isChecked() != d.output_on:
            with _signal_lock(self.toggle):
                self.toggle.setChecked(d.output_on)

        self._refresh_slider_enabled(d.output_on)
        self._style_border(is_on=d.output_on)
        self._style_waveform_combo(is_on=d.output_on)
        self._sync_waveform_combo()
        self._refresh_band_controls()

        if self.slider.value() != level:
            with _signal_lock(self.slider):
                self.slider.setValue(level)

        if level > 0:
            d.last_level = level

        self._update_status(level)

    def _update_status(self, level: int):
        tripped = self.safety.is_tripped(self.address)
        is_on = level > 0
        if tripped:
            self.status_text.setText("TRIPPED")
            color = theme_colors.STATUS_ERROR
        else:
            self.status_text.setText(LEVEL_LABELS[level].upper() if is_on else "STANDBY")
            color = theme_colors.STATUS_OK if is_on else theme_colors.TEXT_MUTED
        self.status_text.setStyleSheet(f"color: {color}; font-size: 12px; font-weight: 600;")
        self.status_dot.setStyleSheet(f"background: {color}; border-radius: 4px;")
        cursor = Qt.PointingHandCursor if tripped else Qt.ArrowCursor
        self.status_text.setCursor(cursor)
        self.status_dot.setCursor(cursor)
        self.status_text.setToolTip("Click to reset this channel's kill switch trip" if tripped else "")

        for i, lbl in enumerate(self.level_labels):
            active = i == level
            lbl.setStyleSheet(
                f"color: {theme_colors.ACCENT_BLUE if active else theme_colors.TEXT_MUTED}; "
                f"font-weight: {'700' if active else '400'}; font-size: 11px;"
            )

    def _on_status_clicked(self):
        if self.safety.is_tripped(self.address):
            self.safety.reset_one(self.address)

    def _on_safety_changed(self):
        self._style_border(is_on=self.toggle.isChecked())
        self._update_status(self.slider.value())

    def _refresh_uptime(self):
        self.uptime_label.setText(f"Up {format_uptime(int(self.state.current_uptime_seconds()))}")

    def _on_selection_changed(self):
        is_selected = self.selection.is_selected(self.address)
        if self.select_checkbox.isChecked() != is_selected:
            with _signal_lock(self.select_checkbox):
                self.select_checkbox.setChecked(is_selected)
        self.select_checkbox.setVisible(self.selection.custom_mode)
