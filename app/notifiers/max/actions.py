"""Domain-separated, signed MAX callback payloads."""

import hashlib
import hmac
import re

from app.settings import Config

ACTIONS = {"ack": "acknowledge", "resolve": "resolve", "s1h": "shelve", "uns": "unshelve"}


def build_max_action_data(action, alert_id, channel_id):
    if action not in ACTIONS or int(alert_id) < 1 or int(channel_id) < 1:
        raise ValueError("Invalid MAX action")
    payload = f"irmax:{action}:{int(alert_id)}:{int(channel_id)}"
    signature = hmac.new(Config.SECRET_KEY.encode(), payload.encode(), hashlib.sha256)
    return f"{payload}:{signature.hexdigest()[:32]}"


def parse_max_action_data(value):
    if not isinstance(value, str) or len(value) > 200:
        return None
    match = re.fullmatch(r"irmax:(ack|resolve|s1h|uns):([1-9]\d{0,18}):([1-9]\d{0,18}):([a-f0-9]{32})", value)
    if not match:
        return None
    action, alert_id, channel_id, _ = match.groups()
    if not hmac.compare_digest(value, build_max_action_data(action, alert_id, channel_id)):
        return None
    return {"action": ACTIONS[action], "alert_id": int(alert_id), "channel_id": int(channel_id)}
