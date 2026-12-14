"""Private GitHub Gist state persistence helper (multi-user whitelist schema)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

TZ_TAIPEI = timezone(timedelta(hours=8))
GIST_FILENAME = "state.json"


def default_user_entry(location: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return default per-user configuration and tracking state."""
    return {
        "location": location,
        "settings": {
            "zoom_out_clicks": 3,
            "radius_km": None,
            "min_remaining_minutes": 8,
            "exclude_pokemon": [],
            "schedule_paused": False,
        },
        "tracking": {
            "burst_until": None,
            "notify_empty_once": False,
            "last_scanned_at": None,
        },
        "notified_spawns": {},
    }


def default_state(admin_chat_id: str | None = None) -> dict[str, Any]:
    """Return initial multi-user state schema."""
    users: dict[str, Any] = {}
    whitelist: list[str] = []
    if admin_chat_id:
        uid = str(admin_chat_id)
        whitelist.append(uid)
        users[uid] = default_user_entry(
            location={
                "lat": 25.033964,
                "lng": 121.564468,
                "updated_at": datetime.now(TZ_TAIPEI).isoformat(),
            }
        )
    return {
        "whitelist": whitelist,
        "users": users,
        "health": {
            "consecutive_failures": 0,
            "last_alert_at": None,
        },
    }


def migrate_state(parsed: dict[str, Any], admin_chat_id: str) -> dict[str, Any]:
    """Migrate legacy single-user state.json to multi-user schema if needed."""
    admin_id = str(admin_chat_id)
    if isinstance(parsed.get("users"), dict):
        base = default_state()
        raw_wl = parsed.get("whitelist") or []
        base["whitelist"] = [str(x) for x in raw_wl if str(x).strip()]
        if admin_id and admin_id not in base["whitelist"]:
            base["whitelist"].insert(0, admin_id)
        for uid, udata in parsed["users"].items():
            if not isinstance(udata, dict):
                continue
            entry = default_user_entry()
            if isinstance(udata.get("location"), dict):
                entry["location"] = udata["location"]
            if isinstance(udata.get("settings"), dict):
                entry["settings"].update(udata["settings"])
            if isinstance(udata.get("tracking"), dict):
                entry["tracking"].update(udata["tracking"])
            if isinstance(udata.get("notified_spawns"), dict):
                entry["notified_spawns"] = udata["notified_spawns"]
            base["users"][str(uid)] = entry
        if isinstance(parsed.get("health"), dict):
            base["health"].update(parsed["health"])
        return base

    # Legacy single-user format migration
    migrated = default_state(admin_id)
    user_entry = migrated["users"][admin_id]
    if isinstance(parsed.get("location"), dict):
        user_entry["location"] = parsed["location"]
    if isinstance(parsed.get("settings"), dict):
        user_entry["settings"].update(parsed["settings"])
    if isinstance(parsed.get("tracking"), dict):
        user_entry["tracking"].update(parsed["tracking"])
    if isinstance(parsed.get("notified_spawns"), dict):
        user_entry["notified_spawns"] = parsed["notified_spawns"]
    if isinstance(parsed.get("health"), dict):
        migrated["health"].update(parsed["health"])
    return migrated


class GistStore:
    """Read and write state.json stored in a Private GitHub Gist."""

    def __init__(self, gist_id: str, github_token: str, admin_chat_id: str, timeout_sec: int = 15) -> None:
        self.gist_id = gist_id
        self.admin_chat_id = str(admin_chat_id)
        self.timeout_sec = timeout_sec
        self.api_url = f"https://api.github.com/gists/{gist_id}"
        self.headers = {
            "Authorization": f"Bearer {github_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def load_state(self) -> dict[str, Any]:
        """Fetch, parse, and normalize state.json from the Gist."""
        resp = requests.get(self.api_url, headers=self.headers, timeout=self.timeout_sec)
        resp.raise_for_status()
        payload = resp.json()
        files = payload.get("files") or {}
        file_obj = files.get(GIST_FILENAME)
        if not file_obj or not file_obj.get("content"):
            return default_state(self.admin_chat_id)

        parsed = json.loads(file_obj["content"])
        return migrate_state(parsed, self.admin_chat_id)

    def save_state(self, state: dict[str, Any]) -> None:
        """Persist state.json back to the Private GitHub Gist."""
        body = {
            "files": {
                GIST_FILENAME: {
                    "content": json.dumps(state, ensure_ascii=False, indent=2),
                }
            }
        }
        resp = requests.patch(
            self.api_url,
            headers=self.headers,
            json=body,
            timeout=self.timeout_sec,
        )
        resp.raise_for_status()
