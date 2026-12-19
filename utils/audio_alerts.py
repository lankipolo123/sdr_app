import os

from utils.app_paths import resource_path

# ECM Management System's three alert sounds (its alarm/ folder,
# copied as-is): a short confirm blip, a brighter one for High power,
# and an error tone.
SOUND_FILES = {
    "normal": "normal.wav",
    "high": "high.wav",
    "error": "error.wav",
}

try:
    import winsound  # stdlib on Windows - no extra dependency or installer size
except ImportError:  # not Windows (dry runs, dev boxes): stay silent
    winsound = None


class AudioAlerts:
    """ECM's TacticalAudio, without pygame: plays one of the three wavs
    asynchronously through Windows' own winsound. A newer sound cuts off
    one still playing, same as a single pygame channel. Can be muted;
    the choice is kept in config.json ("sound_enabled")."""

    CONFIG_KEY = "sound_enabled"

    def __init__(self, config):
        self.config = config
        self.played: list[str] = []  # every sound asked for while enabled (dry runs read this)

    @property
    def enabled(self) -> bool:
        value = self.config.get(self.CONFIG_KEY)
        return True if value is None else bool(value)

    def set_enabled(self, enabled: bool):
        self.config.set(self.CONFIG_KEY, bool(enabled))
        self.config.save()

    @staticmethod
    def sound_path(kind: str) -> str:
        return resource_path("assets", "sounds", SOUND_FILES[kind])

    def play(self, kind: str):
        if kind not in SOUND_FILES or not self.enabled:
            return
        self.played.append(kind)
        if winsound is None:
            return
        path = self.sound_path(kind)
        if not os.path.exists(path):
            return
        try:
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        except RuntimeError:
            pass
