from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFrame, QComboBox
from PySide6.QtCore import Qt

from styles import theme_colors
from state.level_map import LEVEL_LABELS
from state.waveforms import PROTECTED_WAVEFORMS, WAVEFORM_CODES, WAVEFORM_LABELS, waveform_description
from .password_dialog import request_waveform_access

# Matches main_page.py's CHANNELS_PER_ROW - the grid is 4 cards wide,
# so "1st Row" is addresses 0-3, "2nd Row" 4-7, etc. Direct port of
# main.c's IDC_BULK_ROWSELECT_COMBO items/bulk_select_row(): picking a
# row REPLACES the whole selection with exactly that row, not additive.
ROW_SIZE = 4
ROW_SELECT_ITEMS = ["1st Row", "2nd Row", "3rd Row", "4th Row", "Select All", "Custom"]
CUSTOM_INDEX = len(ROW_SELECT_ITEMS) - 1


def _btn_style() -> str:
    # A function, not a module-level string - theme_colors.BORDER_SUBTLE
    # would otherwise be frozen in at import time and go stale after a
    # theme toggle.
    return f"QPushButton {{ border: 1px solid {theme_colors.BORDER_SUBTLE}; border-radius: 5px; padding: 3px 8px; font-size: 11px; }}"


def _colored_btn(text: str, bg: str) -> QPushButton:
    btn = QPushButton(text)
    btn.setCursor(Qt.PointingHandCursor)
    btn.setStyleSheet(
        f"QPushButton {{ background: {bg}; border: 1px solid {bg}; border-radius: 5px; "
        f"padding: 3px 10px; font-size: 11px; font-weight: 600; color: white; }}"
        f"QPushButton:hover {{ background: {bg}; }}"
    )
    return btn


class BulkActionsBar(QFrame):
    """Direct port of the C rewrite's Bulk Actions panel: check a card's
    checkbox to select it (see ChannelCard/SelectionManager), then apply
    ON/OFF/level to every selected channel at once. A compact 2-column
    panel - ON/OFF and Clear/Select All stacked on the left, Off/Low/
    Med/High stacked on the right - same shape as the C rewrite's own
    Bulk Actions card, not a single wide row. Loops the same per-channel
    controller calls a single card already uses - no new subsystem
    needed, this is purely a convenience over the existing
    ChannelController API."""

    def __init__(self, app_controller, parent=None):
        super().__init__(parent)
        self.app = app_controller
        self.setObjectName("BulkActionsBar")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(
            f"#BulkActionsBar {{ background: {theme_colors.SURFACE}; border: 2px solid {theme_colors.BORDER_SUBTLE}; border-radius: 10px; }}"
        )

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(8)

        self.title_label = QLabel("Bulk Actions")
        self.title_label.setStyleSheet(f"color: {theme_colors.TEXT_DARK}; font-weight: 700; font-size: 12px;")
        outer.addWidget(self.title_label)

        columns = QHBoxLayout()
        columns.setSpacing(10)

        left_col = QVBoxLayout()
        left_col.setSpacing(4)

        on_off_row = QHBoxLayout()
        on_off_row.setSpacing(6)
        on_btn = _colored_btn("ON", theme_colors.STATUS_OK)
        on_btn.clicked.connect(self._on_bulk_on)
        on_off_row.addWidget(on_btn)
        off_btn = _colored_btn("OFF", theme_colors.STATUS_ERROR)
        off_btn.clicked.connect(self._on_bulk_off)
        on_off_row.addWidget(off_btn)
        left_col.addLayout(on_off_row)

        select_row = QHBoxLayout()
        select_row.setSpacing(6)
        select_all_btn = QPushButton("Select All")
        select_all_btn.setCursor(Qt.PointingHandCursor)
        select_all_btn.setStyleSheet(_btn_style())
        select_all_btn.clicked.connect(self._on_select_all)
        select_row.addWidget(select_all_btn)
        clear_btn = QPushButton("Clear")
        clear_btn.setCursor(Qt.PointingHandCursor)
        clear_btn.setStyleSheet(_btn_style())
        clear_btn.clicked.connect(self.app.selection.clear)
        select_row.addWidget(clear_btn)
        left_col.addLayout(select_row)

        self.row_select_combo = QComboBox()
        self.row_select_combo.addItems(ROW_SELECT_ITEMS)
        self.row_select_combo.setCurrentIndex(CUSTOM_INDEX)
        self.row_select_combo.currentIndexChanged.connect(self._on_row_select_changed)
        left_col.addWidget(self.row_select_combo)

        # Waveform for every selected channel at once - ECM's batch
        # modulation apply. One password prompt covers the whole batch
        # when the waveform is protected (PRN Mode 2/3, CW).
        waveform_row = QHBoxLayout()
        waveform_row.setSpacing(6)
        self.waveform_combo = QComboBox()
        for mode in WAVEFORM_CODES:
            self.waveform_combo.addItem(WAVEFORM_LABELS[mode], mode)
            tip = waveform_description(mode)
            if mode in PROTECTED_WAVEFORMS:
                tip += " - password required"
            self.waveform_combo.setItemData(self.waveform_combo.count() - 1, tip, Qt.ToolTipRole)
        self.waveform_combo.setToolTip("Waveform to apply to every selected channel")
        waveform_row.addWidget(self.waveform_combo, 1)
        self.waveform_apply_btn = QPushButton("Apply")
        self.waveform_apply_btn.setCursor(Qt.PointingHandCursor)
        self.waveform_apply_btn.setStyleSheet(_btn_style())
        self.waveform_apply_btn.setToolTip("Set the selected channels to this waveform")
        self.waveform_apply_btn.clicked.connect(self._on_bulk_waveform)
        waveform_row.addWidget(self.waveform_apply_btn)
        left_col.addLayout(waveform_row)

        left_col.addStretch(1)
        columns.addLayout(left_col, 1)
        columns.addWidget(self._divider())

        right_col = QVBoxLayout()
        right_col.setSpacing(4)
        right_col.addWidget(QLabel("Level:"))
        for level in reversed((0, 1, 2, 3)):
            btn = QPushButton(LEVEL_LABELS[level])
            btn.setCursor(Qt.PointingHandCursor)
            btn.setStyleSheet(_btn_style())
            btn.clicked.connect(lambda _checked=False, lvl=level: self._on_bulk_level(lvl))
            right_col.addWidget(btn)
        columns.addLayout(right_col)

        outer.addLayout(columns)
        outer.addStretch(1)

        self.app.selection.changed.connect(self._refresh_title)
        self._refresh_title()

    @staticmethod
    def _divider() -> QFrame:
        line = QFrame()
        line.setFrameShape(QFrame.VLine)
        line.setStyleSheet(f"color: {theme_colors.BORDER_SUBTLE};")
        return line

    def _refresh_title(self):
        count = len(self.app.selection.selected)
        self.title_label.setText(f"Bulk Actions ({count} selected)" if count else "Bulk Actions")
        self._sync_row_select_combo()

    def _sync_row_select_combo(self):
        # Keeps the combo's shown choice honest even when the selection
        # changes some other way (a single checkbox, Clear) - direct
        # port of main.c's bulk_set_rowselect_combo() callers, which
        # exist for the same reason: nothing else kept the combo in
        # sync, so it kept showing a stale preset name.
        #
        # custom_mode is read here, never written - it's real state set
        # at the point of each action (SelectionManager's toggle()/
        # select_all()/clear()/set_custom_mode()), not re-derived from
        # comparing the current set to every preset. Re-deriving it here
        # used to silently snap an explicit "Custom" pick straight back
        # to "Select All" the instant the selection still happened to
        # equal every channel (which it always does right after
        # startup) - this only ever moves the WIDGET to match already-
        # known state, it doesn't decide what that state is.
        if self.app.selection.custom_mode:
            index = CUSTOM_INDEX
        else:
            total = len(self.app.channels.controllers)
            selected = self.app.selection.selected
            index = 4 if selected == set(range(total)) else CUSTOM_INDEX
            for row in range(4):
                row_set = set(a for a in range(row * ROW_SIZE, (row + 1) * ROW_SIZE) if a < total)
                if selected == row_set:
                    index = row
                    break
        if self.row_select_combo.currentIndex() != index:
            self.row_select_combo.blockSignals(True)
            self.row_select_combo.setCurrentIndex(index)
            self.row_select_combo.blockSignals(False)

    def _on_row_select_changed(self, index: int):
        total = len(self.app.channels.controllers)
        if index < 4:
            lo, hi = index * ROW_SIZE, (index + 1) * ROW_SIZE
            self.app.selection.select_all(a for a in range(lo, hi) if a < total)
        elif index == 4:
            self.app.selection.select_all(range(total))
        else:
            # Picking "Custom" directly (not just landing on it because
            # the selection stopped matching a preset) leaves the
            # selection itself untouched, same as main.c's own handling -
            # but it still needs to reveal every card's checkbox, which
            # select_all()'s selection.changed emit above would have done
            # for the other branches.
            self.app.selection.set_custom_mode(True)

    def _on_select_all(self):
        self.app.selection.select_all(range(len(self.app.channels.controllers)))

    def _on_bulk_on(self):
        # Tripped channels are skipped for ON, same as the C rewrite's
        # Bulk ON - OFF and Set are never gated by a trip.
        for address in self.app.selection.selected:
            if self.app.safety.allow_power_on(address):
                self.app.channels.get_controller(address).turn_output_on()
        self.app.audio.play("normal")

    def _on_bulk_off(self):
        for address in self.app.selection.selected:
            self.app.channels.get_controller(address).turn_output_off()
        self.app.audio.play("normal")

    def _on_bulk_level(self, level: int):
        from state.level_map import LEVEL_TO_HEX
        from state.band_modes import BAND_FULL
        code = LEVEL_TO_HEX[level]
        locked = []
        for address in sorted(self.app.selection.selected):
            if code is not None and not self.app.safety.allow_power_on(address):
                continue
            controller = self.app.channels.get_controller(address)
            if code is not None and controller.effective_band() != BAND_FULL:
                # UL/DL transmit at High only and lock the card's own
                # level slider (ECM's power-ladder lock) - a bulk level
                # leaves them alone too. Off still goes through below.
                locked.append(controller.display_name)
                continue
            if code is None:
                controller.turn_output_off()
            elif controller.state.data.output_on:
                controller.set_power(code)
            else:
                controller.resume_output(code)
        self.app.audio.play("high" if level == 3 else "normal")
        if locked:
            self.app.log_event(
                f"Bulk level {LEVEL_LABELS[level]}: skipped {', '.join(locked)} "
                f"(UL/DL band - power fixed at High)"
            )

    def _on_bulk_waveform(self):
        mode = self.waveform_combo.currentData()
        label = WAVEFORM_LABELS[mode]
        targets = sorted(self.app.selection.selected)
        if not targets:
            self.app.log_event(f"Bulk waveform: no channels selected - {label} not applied")
            return
        names = ", ".join(self.app.channels.get_controller(a).display_name for a in targets)
        if mode in PROTECTED_WAVEFORMS:
            target_text = f"{len(targets)} selected channel{'s' if len(targets) != 1 else ''}"
            granted = request_waveform_access(
                self, self.app.waveform_auth, label, target_text,
                on_denied=lambda: self.app.log_event(
                    f"SECURITY ALERT: Access Denied - wrong password for bulk {label}"
                ),
            )
            if not granted:
                self.app.log_event(f"Bulk waveform: {label} not applied (no authorization)")
                self.app.audio.play("error")
                return
        for address in targets:
            self.app.channels.get_controller(address).set_mode(mode)
        self.app.log_event(f"Bulk waveform -> {waveform_description(mode)}: {names}")
        self.app.audio.play("normal")
