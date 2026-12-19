from PySide6.QtWidgets import QDialog, QVBoxLayout, QLabel, QTableWidget, QTableWidgetItem, QHeaderView
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor

from styles import theme_colors
from state.channel_state import SESSION_HISTORY_LEN
from utils.time_format import format_uptime

EMPTY_RECORD = "--:--:--  --/--/----"


def history_column_labels() -> list[str]:
    labels = [f"Record {i}" for i in range(1, SESSION_HISTORY_LEN + 1)]
    labels[0] += " (Newest)"
    labels[-1] += " (Oldest)"
    return labels


def format_record(record) -> str:
    if not record:
        return EMPTY_RECORD
    seconds, date_str = record
    return f"{format_uptime(seconds)}  {date_str}"


class UptimeHistoryDialog(QDialog):
    """ECM Management System's "Channel Uptime History" window: one row
    per channel, its last five ON sessions (how long, and the date each
    ended), newest on the left. A snapshot of when it was opened."""

    def __init__(self, parent, channels):
        super().__init__(parent)
        self.setWindowTitle("Channel Uptime History")
        self.resize(820, 560)

        layout = QVBoxLayout(self)
        note = QLabel(
            "Each record is one ON session: how long it ran, and the date it ended "
            "(turned OFF, or the app closed while it was ON)."
        )
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {theme_colors.TEXT_MUTED}; font-size: 11px;")
        layout.addWidget(note)

        addresses = sorted(channels.states)
        self.table = QTableWidget(len(addresses), SESSION_HISTORY_LEN)
        self.table.setHorizontalHeaderLabels(history_column_labels())
        self.table.setVerticalHeaderLabels([f"CH {a + 1:02d}" for a in addresses])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.NoSelection)
        self.table.setFocusPolicy(Qt.NoFocus)
        self.table.setStyleSheet(
            f"QTableWidget {{ border: 1px solid {theme_colors.BORDER_SUBTLE}; font-size: 12px; "
            f"color: {theme_colors.TEXT_DARK}; gridline-color: {theme_colors.BORDER_SUBTLE}; }}"
        )
        for row, address in enumerate(addresses):
            history = channels.states[address].data.session_history
            for col in range(SESSION_HISTORY_LEN):
                item = QTableWidgetItem(format_record(history[col] if col < len(history) else None))
                item.setTextAlignment(Qt.AlignCenter)
                if col >= len(history):
                    item.setForeground(QColor(theme_colors.TEXT_MUTED))
                self.table.setItem(row, col, item)
        layout.addWidget(self.table)
