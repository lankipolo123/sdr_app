import hashlib

from services import middleware


def _hash_password(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


class WaveformAuth:
    """Password gate for PRN Mode 2, PRN Mode 3 and CW (see
    state/waveforms.py PROTECTED_WAVEFORMS), copied from ECM Management
    System, which asks for a password every time one of these is chosen.

    When the loaded Transit.dll exports ValidateDllPassword (ECM's newer
    DLL), that check is the authority, exactly as in ECM. Older DLLs
    don't have it, so this falls back to a local password the user sets
    on first use - only its sha256 hash is stored, under config.json's
    waveform_password_hash. A cw_password_hash left by older versions of
    this app (which gated CW alone the same way) is honored too."""

    CONFIG_KEY = "waveform_password_hash"
    LEGACY_CONFIG_KEY = "cw_password_hash"

    def __init__(self, config_service):
        self.config = config_service

    def uses_dll(self) -> bool:
        return middleware.dll_has_password_validation()

    def _stored_hash(self) -> str | None:
        return self.config.get(self.CONFIG_KEY) or self.config.get(self.LEGACY_CONFIG_KEY)

    def local_password_set(self) -> bool:
        return bool(self._stored_hash())

    def set_local_password(self, password: str):
        self.config.set(self.CONFIG_KEY, _hash_password(password))
        self.config.save()

    def verify(self, password: str) -> bool:
        if self.uses_dll():
            ok, _error = middleware.dll_validate_password(password)
            return bool(ok)
        stored = self._stored_hash()
        return bool(stored) and _hash_password(password) == stored
