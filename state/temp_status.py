# ECM Management System's temperature status tiers, by the average
# amplifier temperature (deg C): the highest threshold reached wins.
TEMP_TIERS = [
    (40.0, "CRITICAL"),
    (35.0, "WARNING"),
    (32.0, "LOW ALERT"),
    (28.0, "NORMAL"),
]
OPTIMAL = "OPTIMAL"
NO_DATA = "NO DATA"

# Tiers that sound ECM's error tone when the temperature climbs into
# them. CRITICAL also lines up with the kill switch (use_safety.py's
# KILL_SWITCH_THRESHOLD_C, 40 C).
ALARM_TIERS = ("WARNING", "CRITICAL")

TIER_ORDER = [NO_DATA, OPTIMAL, "NORMAL", "LOW ALERT", "WARNING", "CRITICAL"]

# ECM's own colors for each tier - vivid enough to read on both themes.
TIER_COLORS = {
    "CRITICAL": "#EF4444",
    "WARNING": "#F97316",
    "LOW ALERT": "#F59E0B",
    "NORMAL": "#10B981",
    OPTIMAL: "#38BDF8",
}


def temp_status(avg_c: float | None) -> str:
    if avg_c is None:
        return NO_DATA
    for threshold, label in TEMP_TIERS:
        if avg_c >= threshold:
            return label
    return OPTIMAL


def is_escalation(old: str, new: str) -> bool:
    return TIER_ORDER.index(new) > TIER_ORDER.index(old)
