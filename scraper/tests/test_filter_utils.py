"""Unit tests for filter_utils and Telegram alert formatting."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from filter_utils import PokemonSpawn, filter_spawns, haversine_meters, prune_notified_spawns
from telegram_notify import TelegramNotifier
from twpkinfo_client import _parse_marker_records

TZ_TAIPEI = timezone(timedelta(hours=8))


class FilterUtilsTests(unittest.TestCase):
    def test_haversine_sanity(self) -> None:
        dist = haversine_meters(25.033964, 121.564468, 25.033964, 121.574468)
        self.assertGreater(dist, 900)
        self.assertLess(dist, 1100)

    def test_filter_iv100_time_blacklist_and_dedup(self) -> None:
        now_ts = 1_796_000_000
        spawns = [
            PokemonSpawn(149, "快龍", 25.035, 121.565, 100.0, 15, 15, 15, None, None, now_ts + 700, None),
            PokemonSpawn(16, "波波", 25.035, 121.565, 100.0, 15, 15, 15, None, None, now_ts + 700, None),
            PokemonSpawn(39, "胖丁", 25.035, 121.565, 97.0, None, None, None, None, None, now_ts + 700, None),
            PokemonSpawn(131, "拉普拉斯", 25.035, 121.565, 100.0, 15, 15, 15, None, None, now_ts + 300, None),
        ]
        settings = {"radius_km": None, "min_remaining_minutes": 8, "exclude_pokemon": ["波波"]}
        matched = filter_spawns(spawns, 25.033964, 121.564468, settings, {}, now_ts)
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0][0].name, "快龍")

        # Dedup prevents second alert for the same spawn
        notified = {matched[0][0].dedup_key(): datetime.now(TZ_TAIPEI).isoformat()}
        matched_again = filter_spawns(spawns, 25.033964, 121.564468, settings, notified, now_ts)
        self.assertEqual(matched_again, [])

    def test_prune_notified_spawns(self) -> None:
        now_dt = datetime(2026, 11, 30, 12, 0, 0, tzinfo=TZ_TAIPEI)
        entries = {
            "old": (now_dt - timedelta(hours=3)).isoformat(),
            "recent": (now_dt - timedelta(minutes=30)).isoformat(),
        }
        pruned = prune_notified_spawns(entries, now_dt)
        self.assertEqual(list(pruned.keys()), ["recent"])

    def test_format_alert_contains_maps_link(self) -> None:
        now_ts = int(datetime.now(TZ_TAIPEI).timestamp())
        spawn = PokemonSpawn(149, "快龍", 25.03512, 121.56320, 100.0, 15, 15, 15, None, None, now_ts + 620, None)
        msg = TelegramNotifier.format_spawn_alert(spawn, 512.0, 620)
        self.assertIn("快龍 (#149)", msg)
        self.assertIn("https://www.google.com/maps/search/?api=1&query=25.035120,121.563200", msg)

    def test_parse_marker_records_detects_iv100_image_and_forms(self) -> None:
        raw_markers = [
            {
                "lat": 25.013991,
                "lng": 121.569605,
                "times": "1797230049000",
                "iconHtml": '<div class="poke_divIcon_div"><img src="/images/poke1/546.png" class="poke_divIcon45_img"><div><img src="/images/IV100.png" class="poke_divIcon26_iv100_img"></div></div>',
            },
            {
                "lat": 25.020000,
                "lng": 121.560000,
                "times": "1797230049000",
                "iconHtml": '<div class="poke_divIcon_div"><img src="/images/poke1/19-1.png" class="poke_divIcon45_img"><div><img src="/images/IV100.png" class="poke_divIcon26_iv100_img"></div></div>',
            },
            {
                "lat": 25.034544,
                "lng": 121.558374,
                "times": "1797230049000",
                "iconHtml": '<div class="poke_divIcon_div"><img src="/images/poke1/39.png" class="poke_divIcon45_img"><div class="poke_divIcon45_iv_90">97</div></div>',
            },
        ]
        spawns = _parse_marker_records(raw_markers, {"546": "木棉球", "19": "小拉達", "39": "胖丁"})
        self.assertEqual(len(spawns), 3)
        self.assertEqual((spawns[0].pokedex_id, spawns[0].name, spawns[0].iv_percent), (546, "木棉球", 100.0))
        self.assertEqual((spawns[1].pokedex_id, spawns[1].name, spawns[1].iv_percent), (19, "小拉達", 100.0))
        self.assertEqual((spawns[2].pokedex_id, spawns[2].name, spawns[2].iv_percent), (39, "胖丁", 97.0))


if __name__ == "__main__":
    unittest.main()
