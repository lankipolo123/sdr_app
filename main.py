import importlib
import os
import sys

import crypto_loader

crypto_loader.install()


def self_test() -> int:
    # Release check (release.yml runs the built .exe with --self-test):
    # the app's modules ship encrypted, so PyInstaller can't see what
    # they import - a stdlib module missing from build_exe.py's
    # HIDDEN_IMPORTS only shows up when that module is imported on the
    # real Windows build. Import every one of them here and fail the
    # release instead of shipping it. The exe is windowed (no console),
    # so the result goes to the file named by SELF_TEST_LOG.
    failures = []
    names = crypto_loader.encrypted_module_names()
    if not names:
        failures.append("no encrypted module archive found")
    for name in names:
        try:
            importlib.import_module(name)
        except Exception as exc:  # report every failure, not just the first
            failures.append(f"{name}: {exc!r}")
    if sys.platform == "win32":
        try:
            from utils import audio_alerts
            if audio_alerts.winsound is None:
                failures.append("winsound not bundled - alert sounds would be silent")
        except Exception as exc:
            failures.append(f"utils.audio_alerts: {exc!r}")
    report = "\n".join([f"{len(names)} modules imported"] + failures + ["FAILED" if failures else "OK"])
    log_path = os.environ.get("SELF_TEST_LOG")
    if log_path:
        with open(log_path, "w", encoding="utf-8") as f:
            f.write(report + "\n")
    else:
        print(report)
    return 1 if failures else 0


if __name__ == "__main__" and "--self-test" in sys.argv:
    sys.exit(self_test())

run = importlib.import_module("app").run

if __name__ == "__main__":
    run()
