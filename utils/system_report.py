import csv
import time

from state.band_modes import band_long_name, band_range_text, normalize_band
from state.level_map import HEX_TO_LEVEL, LEVEL_LABELS_FULL
from state.waveforms import waveform_description
from utils.time_format import format_uptime

DEFAULT_COMPANY_NAME = "HELIX DEFENSE"
DEFAULT_REPORT_NAME = "system_report.csv"
CHANNEL_COLUMNS = [
    "Channel", "Output", "Waveform", "Band", "Frequency", "Level", "Kill switch",
    "Total uptime", "Last session", "Last session ended",
]


def company_name(config) -> str:
    return (config.get("company_name") or "").strip() or DEFAULT_COMPANY_NAME


def build_system_report(app, log_lines: list[str]) -> list[list[str]]:
    """ECM Management System's "Save Tactical System Report", as rows
    for a real CSV: company header and timestamp, one row per channel
    (what it's set to, its uptime and last session), then the Logs
    panel's lines. Everything comes from this app's own commanded state
    - same caveat as the cards: no hardware readback exists."""
    rows = [
        [f"{company_name(app.config)} - System Report"],
        ["Generated", time.strftime("%a, %Y-%m-%d %I:%M:%S %p")],
        ["App uptime", format_uptime(app.current_uptime_seconds())],
    ]
    avg = app.sensor.average_temperature()
    rows.append(["Average amplifier temperature", f"{avg:.1f} C" if avg is not None else "no reading"])
    tripped = app.safety.tripped_addresses()
    rows.append(["Kill switch", ", ".join(f"CH{a + 1:02d}" for a in tripped) + " tripped" if tripped else "clear"])
    rows.append([])
    rows.append(CHANNEL_COLUMNS)

    for address in sorted(app.channels.states):
        state = app.channels.states[address]
        d = state.data
        band = normalize_band(address, d.band)
        level = HEX_TO_LEVEL.get(d.power_code, d.last_level) if d.output_on else 0
        last = d.session_history[0] if d.session_history else None
        rows.append([
            f"CH {address + 1:02d}",
            "ON" if d.output_on else "OFF",
            waveform_description(d.mode),
            band_long_name(address, band),
            band_range_text(address, band),
            LEVEL_LABELS_FULL.get(level, "Unknown"),
            "TRIPPED" if app.safety.is_tripped(address) else "ok",
            format_uptime(int(state.current_uptime_seconds())),
            format_uptime(last[0]) if last else "",
            last[1] if last else "",
        ])

    rows.append([])
    rows.append(["Log"])
    rows.extend([line] for line in log_lines)
    return rows


def write_system_report(path: str, rows: list[list[str]]):
    # utf-8-sig so Excel opens it with the right encoding.
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        csv.writer(f).writerows(rows)
