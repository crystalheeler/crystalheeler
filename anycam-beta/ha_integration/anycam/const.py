"""Constants for the AnyCam integration (AnyCam 4.4.0, D10 and D11)."""

DOMAIN = "anycam"
VERSION = "1.0.3"                       # keep equal to manifest.json
INTEGRATION_HEADER = "X-AnyCam-Integration"
CARD_URL = "/anycam_static/anycam-card.js"
# 4.7.0 (C40): feed_lost after the camera's alert time, feed_restored when its video is back
EVENT_TYPES = ["motion_started", "recording_saved", "camera_offline", "feed_lost", "feed_restored"]


def signal_state(entry_id: str) -> str:
    return f"{DOMAIN}_state_{entry_id}"


def signal_event(entry_id: str) -> str:
    return f"{DOMAIN}_event_{entry_id}"
