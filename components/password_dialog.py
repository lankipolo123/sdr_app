from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton
from PySide6.QtCore import Qt, QEventLoop
from PySide6.QtGui import QColor, QPainter

from styles import theme_colors

_OVERLAY_COLOR = QColor(31, 41, 55, 90)


class PasswordDialog(QWidget):
    """Modal password prompt, same overlay/panel style as ConfirmDialog.
    confirm=True adds a second "confirm password" field for setting a new
    password; otherwise it's a single field for an existing one. An
    optional on_submit(password) -> (ok, error_message) verifies inline -
    on failure the dialog shows the error and stays open (fields cleared)
    instead of closing, so a typo doesn't restart the whole flow."""

    def __init__(self, parent, title: str, message: str, confirm: bool = False,
                 ok_text: str = "Unlock", on_submit=None):
        top_level = parent.window() if parent is not None else None
        super().__init__(top_level)
        self._confirm = confirm
        self._on_submit = on_submit
        self._submitted_password = None
        self._loop = None

        if top_level is not None:
            self.setGeometry(top_level.rect())

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        panel = QLabel()
        panel.setObjectName("PasswordPanel")
        panel.setAttribute(Qt.WA_StyledBackground, True)
        panel.setMinimumWidth(340)
        panel.setMaximumWidth(340)
        panel.setStyleSheet(
            f"#PasswordPanel {{ background: {theme_colors.SURFACE}; border-radius: 12px; "
            f"border: 1px solid {theme_colors.BORDER_SUBTLE}; }}"
        )

        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(24, 20, 24, 20)
        panel_layout.setSpacing(10)

        title_label = QLabel(title)
        title_label.setWordWrap(True)
        title_label.setStyleSheet(
            f"color: {theme_colors.TEXT_DARK}; font-size: 17px; font-weight: 700; background: transparent;"
        )
        panel_layout.addWidget(title_label)

        message_label = QLabel(message)
        message_label.setWordWrap(True)
        message_label.setMinimumWidth(292)
        message_label.setStyleSheet(
            f"color: {theme_colors.TEXT_MUTED}; font-size: 13px; background: transparent;"
        )
        panel_layout.addWidget(message_label)

        self.password_field = QLineEdit()
        self.password_field.setEchoMode(QLineEdit.Password)
        self.password_field.setPlaceholderText("Password")
        self.password_field.returnPressed.connect(self._on_submit_clicked)
        panel_layout.addWidget(self.password_field)

        self.confirm_field = None
        if confirm:
            self.confirm_field = QLineEdit()
            self.confirm_field.setEchoMode(QLineEdit.Password)
            self.confirm_field.setPlaceholderText("Confirm password")
            self.confirm_field.returnPressed.connect(self._on_submit_clicked)
            panel_layout.addWidget(self.confirm_field)

        self.error_label = QLabel("")
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet(
            f"color: {theme_colors.STATUS_ERROR}; font-size: 12px; background: transparent;"
        )
        self.error_label.hide()
        panel_layout.addWidget(self.error_label)

        btn_row = QHBoxLayout()
        btn_row.addStretch()

        cancel_btn = QPushButton("Cancel")
        cancel_btn.setCursor(Qt.PointingHandCursor)
        cancel_btn.setMinimumSize(90, 32)
        cancel_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {theme_colors.TEXT_DARK}; "
            f"border: 1px solid {theme_colors.BORDER_SUBTLE}; border-radius: 4px; padding: 6px 16px; }}"
            f"QPushButton:hover {{ border-color: {theme_colors.TEXT_DARK}; }}"
        )
        cancel_btn.clicked.connect(self._on_cancel)
        btn_row.addWidget(cancel_btn)

        ok_btn = QPushButton(ok_text)
        ok_btn.setCursor(Qt.PointingHandCursor)
        ok_btn.setMinimumSize(90, 32)
        ok_btn.setStyleSheet(
            f"QPushButton {{ background: {theme_colors.ACCENT_BLUE}; color: white; "
            f"border: none; border-radius: 4px; padding: 6px 16px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {theme_colors.ACCENT_BLUE_DARK}; }}"
            f"QPushButton:pressed {{ background: {theme_colors.ACCENT_BLUE_DARK}; }}"
        )
        ok_btn.clicked.connect(self._on_submit_clicked)
        btn_row.addWidget(ok_btn)

        panel_layout.addLayout(btn_row)

        outer.addStretch()
        center_row = QHBoxLayout()
        center_row.addStretch()
        center_row.addWidget(panel)
        center_row.addStretch()
        outer.addLayout(center_row)
        outer.addStretch()

    def showEvent(self, event):
        super().showEvent(event)
        self.password_field.setFocus()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), _OVERLAY_COLOR)

    def _on_submit_clicked(self):
        password = self.password_field.text()
        if not password:
            self._show_error("Enter a password.")
            return
        if self._confirm and password != self.confirm_field.text():
            self._show_error("Passwords don't match.")
            return
        if self._on_submit is not None:
            ok, error = self._on_submit(password)
            if not ok:
                self._show_error(error or "That password doesn't match.")
                self.password_field.clear()
                if self.confirm_field is not None:
                    self.confirm_field.clear()
                self.password_field.setFocus()
                return
        self._submitted_password = password
        self._close()

    def _show_error(self, text: str):
        self.error_label.setText(text)
        self.error_label.show()

    def _on_cancel(self):
        self._close()

    def _close(self):
        self.hide()
        if self._loop is not None:
            self._loop.quit()

    @staticmethod
    def _run(dialog: "PasswordDialog") -> str | None:
        dialog.show()
        dialog.raise_()
        loop = QEventLoop()
        dialog._loop = loop
        loop.exec()
        password = dialog._submitted_password
        dialog.deleteLater()
        return password

    @staticmethod
    def ask(parent, title: str, message: str, ok_text: str = "Unlock", on_submit=None) -> str | None:
        dialog = PasswordDialog(parent, title, message, confirm=False, ok_text=ok_text, on_submit=on_submit)
        return PasswordDialog._run(dialog)

    @staticmethod
    def set_new(parent, title: str, message: str, ok_text: str = "Set Password") -> str | None:
        dialog = PasswordDialog(parent, title, message, confirm=True, ok_text=ok_text)
        return PasswordDialog._run(dialog)


def request_waveform_access(parent, auth, label: str, target: str, on_denied=None) -> bool:
    """One gate for every protected-waveform change (a single card, or a
    whole Bulk Actions batch - one prompt per batch, same as ECM).
    Returns True only once the password has been accepted. on_denied()
    is called for every wrong password typed (ECM logs each one as a
    "SECURITY ALERT: Access Denied"); a wrong password keeps the dialog
    open for another try, Cancel gives up."""

    def _verify(password):
        ok = auth.verify(password)
        if not ok and on_denied is not None:
            on_denied()
        return ok, None if ok else "Access denied - wrong password."

    if auth.uses_dll():
        password = PasswordDialog.ask(
            parent, "Security Authorization Required",
            f"Enter the authorization password to set {target} to {label}.",
            on_submit=_verify,
        )
        return password is not None

    if not auth.local_password_set():
        password = PasswordDialog.set_new(
            parent, "Set Waveform Password",
            "PRN Mode 2, PRN Mode 3 and CW need a password. This Transit.dll "
            "doesn't provide one, so set your own now - only a hash of it is saved.",
        )
        if not password:
            return False
        auth.set_local_password(password)
        return True

    password = PasswordDialog.ask(
        parent, "Security Authorization Required",
        f"Enter the waveform password to set {target} to {label}.",
        on_submit=_verify,
    )
    return password is not None
