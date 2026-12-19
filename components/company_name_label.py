from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import QWidget

from utils.system_report import DEFAULT_COMPANY_NAME

# The wordmark's look at its full size - what the plain "HELIX DEFENSE"
# QLabel used (18px, weight 900, 3px letter spacing).
FULL_PX = 18
MIN_PX = 8
FULL_LETTER_SPACING = 3.0


def _wordmark_font(base: QFont, px: int) -> QFont:
    font = QFont(base)
    font.setPixelSize(px)
    font.setWeight(QFont.Black)
    font.setLetterSpacing(QFont.AbsoluteSpacing, FULL_LETTER_SPACING * px / FULL_PX)
    return font


class CompanyNameLabel(QWidget):
    """ECM's EditableCompanyLabelInsideContainer: the company name under
    the logo, click to change it. Always exactly as wide as the default
    "HELIX DEFENSE" wordmark, so a longer name shrinks to fit (ECM's
    paintEvent does the same) instead of pushing the header apart."""

    clicked = Signal()

    def __init__(self, text: str, color: str, parent=None):
        super().__init__(parent)
        self._text = text
        self._color = QColor(color)
        full = _wordmark_font(self.font(), FULL_PX)
        # Same width the old QLabel took (Qt counts the trailing letter
        # spacing there), so the header lines up exactly as before.
        self.setFixedSize(QFontMetrics(full).horizontalAdvance(DEFAULT_COMPANY_NAME) + 1, QFontMetrics(full).height() + 1)
        self.setCursor(Qt.PointingHandCursor)
        self._refresh_tooltip()

    def text(self) -> str:
        return self._text

    def setText(self, text: str):
        self._text = text
        self._refresh_tooltip()
        self.update()

    def _refresh_tooltip(self):
        self.setToolTip(f"{self._text}\nClick to change the company name")

    def fitted_font(self) -> QFont:
        for px in range(FULL_PX, MIN_PX - 1, -1):
            font = _wordmark_font(self.font(), px)
            if QFontMetrics(font).horizontalAdvance(self._text) <= self.width():
                return font
        return _wordmark_font(self.font(), MIN_PX)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.TextAntialiasing)
        font = self.fitted_font()
        painter.setFont(font)
        painter.setPen(self._color)
        # Drawn the way the old QLabel(AlignCenter) drew it, so the
        # default name renders exactly as before.
        text = QFontMetrics(font).elidedText(self._text, Qt.ElideRight, self.width())
        painter.drawText(self.rect(), Qt.AlignCenter, text)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)
