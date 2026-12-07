"""Filtering, distance calculation, and deduplication utilities."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

TZ_TAIPEI = timezone(timedelta(hours=8))
EARTH_RADIUS_M = 6_371_000.0


@dataclass(frozen=True)
class PokemonSpawn:
    """Normalized representation of a wild Pokemon spawn from ipoke.aspx."""

    pokedex_id: int
    name: str
    lat: float
    lng: float
    iv_percent: float
    attack: int | None
    defense: int | None
    stamina: int | None
    cp: int | None
    level: int | None
    expire_ts: int | None  # Unix seconds
    approx_minutes: int | None

    def dedup_key(self) -> str:
        """Build a stable deduplication key from rounded coordinates, dex id, and expiry."""
        bucket = (self.expire_ts // 60) if self.expire_ts is not None else 0
        return f"{self.lat:.5f}_{self.lng:.5f}_{self.pokedex_id}_{bucket}"


def haversine_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute great-circle distance in meters between two WGS84 coordinates."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)

    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    return 2.0 * EARTH_RADIUS_M * math.asin(math.sqrt(a))


def remaining_seconds(spawn: PokemonSpawn, now_ts: int) -> int | None:
    """Return remaining seconds until despawn, or None if unavailable."""
    if spawn.expire_ts is not None:
        return max(0, spawn.expire_ts - now_ts)
    if spawn.approx_minutes is not None:
        return max(0, spawn.approx_minutes * 60)
    return None


def is_excluded(spawn: PokemonSpawn, exclude_list: list[str]) -> bool:
    """Check whether a spawn matches any entry in the user's exclusion list."""
    if not exclude_list:
        return False
    normalized_targets = {item.strip().lower() for item in exclude_list if item.strip()}
    if not normalized_targets:
        return False
    candidates = {
        str(spawn.pokedex_id),
        f"{spawn.pokedex_id:03d}",
        f"#{spawn.pokedex_id}",
        f"#{spawn.pokedex_id:03d}",
        spawn.name.strip().lower(),
    }
    return any(
        cand in normalized_targets or any(t in spawn.name.lower() for t in normalized_targets if len(t) >= 2)
        for cand in candidates
    )


def filter_spawns(
    spawns: list[PokemonSpawn],
    origin_lat: float,
    origin_lng: float,
    settings: dict[str, Any],
    notified_spawns: dict[str, str],
    now_ts: int,
) -> list[tuple[PokemonSpawn, float, int]]:
    """Filter spawns for IV 100%, optional radius, minimum remaining time, blacklist, and dedup.

    Returns a list of (spawn, distance_meters, remaining_secs) sorted by nearest first.
    """
    radius_km = settings.get("radius_km")
    min_rem_sec = int(settings.get("min_remaining_minutes", 8)) * 60
    exclude_list = list(settings.get("exclude_pokemon") or [])

    matched: list[tuple[PokemonSpawn, float, int]] = []
    for spawn in spawns:
        if spawn.iv_percent < 99.99:
            continue
        rem_sec = remaining_seconds(spawn, now_ts)
        if rem_sec is None or rem_sec < min_rem_sec:
            continue
        if is_excluded(spawn, exclude_list):
            continue
        dist_m = haversine_meters(origin_lat, origin_lng, spawn.lat, spawn.lng)
        if radius_km is not None and dist_m > float(radius_km) * 1000.0:
            continue
        if spawn.dedup_key() in notified_spawns:
            continue
        matched.append((spawn, dist_m, rem_sec))

    matched.sort(key=lambda item: item[1])
    return matched


def prune_notified_spawns(notified_spawns: dict[str, str], now_dt: datetime) -> dict[str, str]:
    """Remove deduplication entries older than 2 hours to keep state.json compact."""
    cutoff = now_dt - timedelta(hours=2)
    kept: dict[str, str] = {}
    for key, ts_str in notified_spawns.items():
        try:
            ts = datetime.fromisoformat(ts_str)
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=TZ_TAIPEI)
            if ts >= cutoff:
                kept[key] = ts_str
        except ValueError:
            continue
    return kept
