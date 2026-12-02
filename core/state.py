"""State poll theo dự án: state/<project>.json (cursor từng channel + thời điểm cảnh báo hết model)."""
import json
import os
from typing import Any, Dict

MAX_PROCESSED_IDS = 300


def load_state(path: str) -> Dict[str, Any]:
    state: Dict[str, Any] = {}
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                state = json.load(f)
        except (OSError, json.JSONDecodeError):
            state = {}
    state.setdefault("channels", {})
    return state


def channel_state(state: Dict[str, Any], channel_id: str) -> Dict[str, Any]:
    ch = state["channels"].setdefault(channel_id, {})
    ch.setdefault("last_seen_ts", 0.0)
    ch.setdefault("processed_ids", [])
    return ch


def save_state(path: str, state: Dict[str, Any]) -> None:
    for ch in state.get("channels", {}).values():
        ids = ch.get("processed_ids", [])
        if len(ids) > MAX_PROCESSED_IDS:
            ch["processed_ids"] = ids[-MAX_PROCESSED_IDS:]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, path)
