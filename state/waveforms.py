from services.protocol import constants as c

# ECM Management System's own labels for the four Signal Control mode
# bytes. ECM's transit.dll builds its frames with exactly these bytes
# (00/01/02/03), the same values services/protocol/constants.py already
# names - ECM just shows them as PRN Mode 1-3 and CW.
WAVEFORM_LABELS = {
    c.MODE_WHITE_NOISE: "PRN Mode 1",
    c.MODE_LINEAR_SWEEP: "PRN Mode 2",
    c.MODE_COMB_SPECTRUM: "PRN Mode 3",
    c.MODE_SINGLE: "CW",
}

WAVEFORM_CODES = list(WAVEFORM_LABELS)

# What each one actually is, for logs/tooltips/the spectrum caption.
# Not c.MODE_NAMES: those strings are also channels.ini's stored values
# (and MODE_NAMES[3] already carries its own "(CW)"), so they stay as-is.
WAVEFORM_KINDS = {
    c.MODE_WHITE_NOISE: "Pseudo Random Noise",
    c.MODE_LINEAR_SWEEP: "Linear Sweep",
    c.MODE_COMB_SPECTRUM: "Multi-tone",
    c.MODE_SINGLE: "Continuous Wave",
}

# Same set ECM asks a password for (its per-channel modulation buttons
# 1, 2 and 3); PRN Mode 1 is always free.
PROTECTED_WAVEFORMS = frozenset({c.MODE_LINEAR_SWEEP, c.MODE_COMB_SPECTRUM, c.MODE_SINGLE})

DEFAULT_WAVEFORM = c.MODE_WHITE_NOISE


def waveform_label(mode: int | None) -> str:
    return WAVEFORM_LABELS.get(mode if mode is not None else DEFAULT_WAVEFORM, "Unknown")


def waveform_description(mode: int | None) -> str:
    mode = mode if mode is not None else DEFAULT_WAVEFORM
    return f"{waveform_label(mode)} ({WAVEFORM_KINDS.get(mode, 'unknown')})"
