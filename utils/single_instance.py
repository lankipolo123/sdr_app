import os

from PySide6.QtCore import QDir, QLockFile

# ECM Management System's single-instance guard (a QLockFile named
# ECM_Management_System_Instance.lock in the temp folder): a second copy
# of the app would fight the first one over the same RS-422 port and
# channels.ini, so it just says so and quits.
LOCK_FILE_NAME = "PseudoRandomNoiseController_Instance.lock"
ALREADY_RUNNING_TITLE = "Instance Running"
ALREADY_RUNNING_TEXT = "Pseudo Random Noise Controller is already running."


def default_lock_path() -> str:
    return os.path.join(QDir.tempPath(), LOCK_FILE_NAME)


def acquire_instance_lock(path: str | None = None) -> QLockFile | None:
    """The held lock (keep a reference for the app's lifetime), or None
    if another copy is running. A lock left behind by a copy that
    crashed is noticed (its process is gone) and taken over."""
    lock = QLockFile(path or default_lock_path())
    lock.setStaleLockTime(0)  # never by age - only a dead owner counts as stale
    if lock.tryLock(100):
        return lock
    return None
