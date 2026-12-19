from services.protocol import constants as c
from state.channel_bands import CHANNEL_FREQ_MHZ, CHANNEL_BANDWIDTH_MHZ

# ECM Management System's per-channel band buttons. FL transmits the
# channel's whole band (this app's own state/channel_bands.py values,
# unchanged); UL and DL narrow it to just the uplink or downlink half.
BAND_FULL = 0
BAND_UL = 1
BAND_DL = 2
BAND_CODES = (BAND_FULL, BAND_UL, BAND_DL)

# Centre frequency and bandwidth (MHz) of each split band, read byte for
# byte out of the Signal Control frames ECM's transit.dll sends for its
# X#UL<n>/X#DL<n> tokens (keys here are 0-based addresses, so 0 = CH1).
# Only these six channels have them - ECM's MODE_ENABLED_CHANNELS.
SPLIT_BANDS = {
    0: {BAND_UL: (725, 50), BAND_DL: (780, 50)},
    1: {BAND_UL: (829, 20), BAND_DL: (874, 20)},
    2: {BAND_UL: (889, 50), BAND_DL: (942, 50)},
    4: {BAND_UL: (1747, 100), BAND_DL: (1842, 100)},
    5: {BAND_UL: (1950, 100), BAND_DL: (2140, 100)},
    6: {BAND_UL: (2310, 20), BAND_DL: (2325, 20)},
}

# ECM labels one channel's split as T1/T2 rather than UL/DL. CH7
# (2300-2400 MHz) is a TDD band - uplink and downlink share it in time,
# not frequency - so that's the one it applies to here.
TDD_ADDRESSES = frozenset({6})

# ECM only offers UL/DL while the channel runs PRN Mode 1-3 (its
# MODE_ALLOWED_MODULATIONS) - never CW.
BAND_ALLOWED_WAVEFORMS = frozenset({c.MODE_WHITE_NOISE, c.MODE_LINEAR_SWEEP, c.MODE_COMB_SPECTRUM})

# What channels.ini / saved configs store - the same three words for
# every channel, whatever the buttons are labelled.
BAND_STORE_NAMES = {BAND_FULL: "FL", BAND_UL: "UL", BAND_DL: "DL"}
BAND_FROM_STORE_NAME = {name: code for code, name in BAND_STORE_NAMES.items()}


def has_split_bands(address: int) -> bool:
    return address in SPLIT_BANDS


def band_labels(address: int) -> dict[int, str]:
    if address in TDD_ADDRESSES:
        return {BAND_FULL: "FL", BAND_UL: "T1", BAND_DL: "T2"}
    return {BAND_FULL: "FL", BAND_UL: "UL", BAND_DL: "DL"}


def band_long_name(address: int, band: int) -> str:
    if band == BAND_FULL:
        return "Full"
    if address in TDD_ADDRESSES:
        return "T1" if band == BAND_UL else "T2"
    return "Uplink" if band == BAND_UL else "Downlink"


def normalize_band(address: int, band: int | None) -> int:
    if band in (BAND_UL, BAND_DL) and has_split_bands(address):
        return band
    return BAND_FULL


def band_freq_bw(address: int, band: int | None) -> tuple[int, int]:
    """(centre MHz, bandwidth MHz) to put in this channel's Signal
    Control frame for `band`. FL - and any band a channel doesn't have -
    is the channel's own full band."""
    band = normalize_band(address, band)
    if band == BAND_FULL:
        return CHANNEL_FREQ_MHZ[address], CHANNEL_BANDWIDTH_MHZ[address]
    return SPLIT_BANDS[address][band]


def band_range_text(address: int, band: int | None) -> str:
    freq, bw = band_freq_bw(address, band)
    return f"{freq - bw // 2}-{freq + bw // 2} MHz"
