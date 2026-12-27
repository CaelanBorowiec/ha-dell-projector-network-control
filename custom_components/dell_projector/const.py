"""Constants for the Dell Projector Network Interface integration."""

from __future__ import annotations

DOMAIN = "dell_projector"

MANUFACTURER = "Dell"
DEFAULT_MODEL = "Projector"

# The projector web server is single-threaded; polling too aggressively causes
# multi-second timeouts. Steady-state polls stay slow. Warm-up and cooling
# are reported by the firmware and finish on their own, so those polls are
# only fast enough to notice the change.
DEFAULT_SCAN_INTERVAL_SECONDS = 60
FAST_SCAN_INTERVAL_SECONDS = 10
# A 7609WU that answers SNMP is checked this often. The web pages are still
# read on the slower interval so video mode and the other HTTP-only fields
# stay current.
SNMP_SCAN_INTERVAL_SECONDS = 10

# Re-fetch /home.htm (static identity fields) every N steady-state polls.
HOME_REFRESH_EVERY_N_POLLS = 15

# Keep the last good snapshot for a few failed polls, then mark the device
# unavailable so an outage is visible.
POLL_FAILURES_BEFORE_UNAVAILABLE = 3

CONF_NOTE_USERNAME = "administrator"  # firmware-fixed, informational only

# --- Source codes (PrjSRC command values / DSP_SOURCE status values) ---------
SOURCE_CODES: dict[int, str] = {
    113: "VGA-A",
    114: "VGA-B",
    115: "S-Video",
    116: "Composite Video",
    117: "Component",
    118: "DisplayPort",
    119: "HDMI-A",
    120: "HDMI-B",
}
SOURCE_NAMES_TO_CODES: dict[str, int] = {v: k for k, v in SOURCE_CODES.items()}

# --- Video modes (VideoMode) --------------------------------------------------
VIDEO_MODE_CODES: dict[int, str] = {
    0: "Presentation",
    1: "Bright",
    2: "Movie",
    3: "sRGB",
    4: "Custom",
}
VIDEO_MODE_NAMES_TO_CODES: dict[str, int] = {v: k for k, v in VIDEO_MODE_CODES.items()}

# --- Projection modes (PrjMode) ----------------------------------------------
PROJECTION_MODE_CODES: dict[int, str] = {
    0: "Front Projection - Desktop",
    1: "Front Projection - Ceiling Mount",
    2: "Rear Projection - Desktop",
    3: "Rear Projection - Ceiling Mount",
}
PROJECTION_MODE_NAMES_TO_CODES: dict[str, int] = {
    v: k for k, v in PROJECTION_MODE_CODES.items()
}

# --- Aspect ratios (Aspect) ---------------------------------------------------
ASPECT_CODES: dict[int, str] = {
    1: "1:1",
    2: "4:3",
    3: "16:9",
}
ASPECT_NAMES_TO_CODES: dict[str, int] = {v: k for k, v in ASPECT_CODES.items()}

# --- Power saving timeout (PwSave, minutes; 0 = off) --------------------------
POWER_SAVING_CODES: dict[int, str] = {
    0: "Off",
    5: "5 min",
    15: "15 min",
    30: "30 min",
    45: "45 min",
    60: "60 min",
    120: "120 min",
}
POWER_SAVING_NAMES_TO_CODES: dict[str, int] = {
    v: k for k, v in POWER_SAVING_CODES.items()
}

# Brightness / contrast 0-100, volume 0-20
BRIGHTNESS_MIN, BRIGHTNESS_MAX = 0, 100
CONTRAST_MIN, CONTRAST_MAX = 0, 100
VOLUME_MIN, VOLUME_MAX = 0, 20
