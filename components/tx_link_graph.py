from PySide6.QtWidgets import QWidget, QSizePolicy
from PySide6.QtCore import Qt, QPointF, QRectF
from PySide6.QtGui import QPainter, QColor, QPen, QBrush, QFont

from styles import theme_colors
from services.middleware import describe_send_result

GRAPH_HEIGHT = 46
CAPTION = "TX LINK (GREEN: ACK | RED: ERR)"


class TxLinkGraph(QWidget):
    """ECM Management System's transmission telemetry strip: the last 40
    frames handed to Transit.dll, oldest on the left, as a step line
    that sits high for every send SendCommandToSDR accepted (green dot)
    and drops for every one it refused or couldn't reach (red dot - its
    -1/-2/-3 code is in the tooltip and the Logs panel). It only says
    whether the DLL took the frame; this app still has no reply from the
    hardware itself to confirm it arrived."""

    def __init__(self, app_controller, parent=None):
        super().__init__(parent)
        self.app = app_controller
        self.setFixedHeight(GRAPH_HEIGHT)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._font = QFont()
        self._font.setPointSize(7)
        self._font.setBold(True)
        self.app.tx_recorded.connect(self._on_recorded)
        self._refresh_tooltip()

    def _on_recorded(self):
        self._refresh_tooltip()
        self.update()

    def _refresh_tooltip(self):
        history = self.app.tx_history
        if not history:
            self.setToolTip("No transmissions yet")
            return
        ok_count = sum(1 for ok, _ch, _code in history if ok)
        ok, channel, code = history[-1]
        self.setToolTip(
            f"Last {len(history)} sends: {ok_count} accepted, {len(history) - ok_count} failed\n"
            f"Latest: CH{channel:02d} - {describe_send_result(code)}"
        )

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)

        painter.setPen(QPen(QColor(theme_colors.BORDER_SUBTLE), 1))
        painter.setBrush(QBrush(QColor(theme_colors.FIELD_BG)))
        painter.drawRoundedRect(rect, 6, 6)

        painter.setFont(self._font)
        painter.setPen(QColor(theme_colors.TEXT_MUTED))
        painter.drawText(rect.adjusted(8, 3, -8, 0), Qt.AlignLeft | Qt.AlignTop, CAPTION)

        left, right = rect.left() + 8, rect.right() - 8
        high_y = rect.top() + 20
        low_y = rect.bottom() - 7
        painter.setPen(QPen(QColor(theme_colors.BORDER_SUBTLE), 1, Qt.DashLine))
        painter.drawLine(QPointF(left, low_y), QPointF(right, low_y))

        history = list(self.app.tx_history)
        if not history:
            return
        slots = self.app.tx_history.maxlen or len(history)
        step_w = (right - left) / max(1, slots - 1)
        # Newest is pinned to the right edge, like a live strip chart.
        start_x = right - step_w * (len(history) - 1)
        points = [
            QPointF(start_x + i * step_w, high_y if ok else low_y)
            for i, (ok, _ch, _code) in enumerate(history)
        ]

        painter.setPen(QPen(QColor(theme_colors.TEXT_MUTED), 1))
        for a, b in zip(points, points[1:]):
            painter.drawLine(a, QPointF(b.x(), a.y()))
            painter.drawLine(QPointF(b.x(), a.y()), b)

        painter.setPen(Qt.NoPen)
        ok_color = QColor(theme_colors.STATUS_OK)
        err_color = QColor(theme_colors.STATUS_ERROR)
        for point, (ok, _ch, _code) in zip(points, history):
            painter.setBrush(ok_color if ok else err_color)
            painter.drawEllipse(point, 2.6, 2.6)
