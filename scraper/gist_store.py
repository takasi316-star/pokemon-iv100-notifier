"""Private GitHub Gist state persistence helper."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import requests

TZ_TAIPEI = timezone(timedelta(hours=8))
GIST_FILENAME = "state.json"


def default_state() -> dict[str, Any]:
    """Return initial default state schema if the Gist file is empty or missing."""
    return {
        "location": {
            "lat": 25.033964,
            "lng": 121.564468,
            "updated_at": datetime.now(TZ_TAIPEI).isoformat(),
        },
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
            "active_run_id": None,
        },
        "notified_spawns": {},
        "health": {
            "consecutive_failures": 0,
            "last_alert_at": None,
        },
    }


class GistStore:
    """Read and write state.json stored in a Private GitHub Gist."""

    def __init__(self, gist_id: str, github_token: str, timeout_sec: int = 15) -> None:
        self.gist_id = gist_id
        self.timeout_sec = timeout_sec
        self.api_url = f"https://api.github.com/gists/{gist_id}"
        self.headers = {
            "Authorization": f"Bearer {github_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def load_state(self) -> dict[str, Any]:
        """Fetch and parse state.json from the Gist, merging missing default keys."""
        resp = requests.get(self.api_url, headers=self.headers, timeout=self.timeout_sec)
        resp.raise_for_status()
        payload = resp.json()
        files = payload.get("files") or {}
        file_obj = files.get(GIST_FILENAME)
        if not file_obj or not file_obj.get("content"):
            return default_state()

        import json

        parsed = json.loads(file_obj["content"])
        base = default_state()
        for section in ("location", "settings", "tracking", "health"):
            if isinstance(parsed.get(section), dict):
                base[section].update(parsed[section])
        if isinstance(parsed.get("notified_spawns"), dict):
            base["notified_spawns"] = parsed["notified_spawns"]
        return base

    def save_state(self, state: dict[str, Any]) -> None:
        """Persist state.json back to the Private GitHub Gist."""
        import json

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
