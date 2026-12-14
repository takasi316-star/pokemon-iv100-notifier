"""Telegram Bot API notification formatter and sender."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import requests

from filter_utils import PokemonSpawn

TZ_TAIPEI = timezone(timedelta(hours=8))


class TelegramNotifier:
    """Send formatted IV100 spawn alerts and status warnings via Telegram Bot API."""

    def __init__(self, bot_token: str, default_chat_id: str, timeout_sec: int = 15) -> None:
        self.default_chat_id = str(default_chat_id)
        self.timeout_sec = timeout_sec
        self.send_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"

    def send_text(
        self,
        text: str,
        chat_id: str | None = None,
        disable_preview: bool = True,
    ) -> None:
        """Send a plain/HTML message to a specific Telegram chat (or default_chat_id)."""
        target_chat_id = str(chat_id or self.default_chat_id)
        resp = requests.post(
            self.send_url,
            json={
                "chat_id": target_chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": disable_preview,
            },
            timeout=self.timeout_sec,
        )
        resp.raise_for_status()

    @staticmethod
    def format_spawn_alert(spawn: PokemonSpawn, distance_m: float, remaining_secs: int) -> str:
        """Format a single IV100 spawn notification message."""
        mins, secs = divmod(max(0, remaining_secs), 60)
        now_dt = datetime.now(TZ_TAIPEI)
        expire_dt = (
            datetime.fromtimestamp(spawn.expire_ts, tz=TZ_TAIPEI)
            if spawn.expire_ts is not None
            else now_dt + timedelta(seconds=remaining_secs)
        )
        expire_str = expire_dt.strftime("%H:%M:%S")

        extra_parts: list[str] = []
        if spawn.cp is not None:
            extra_parts.append(f"CP {spawn.cp}")
        if spawn.level is not None:
            extra_parts.append(f"Lv.{spawn.level}")
        extra_text = f" ({' / '.join(extra_parts)})" if extra_parts else ""

        dist_text = (
            f"約 {int(round(distance_m))} 公尺"
            if distance_m < 1000
            else f"約 {distance_m / 1000:.2f} 公里"
        )
        time_prefix = "" if spawn.expire_ts is not None else "大約 "

        maps_url = f"https://www.google.com/maps/search/?api=1&query={spawn.lat:.6f},{spawn.lng:.6f}"
        return (
            f"🎯 <b>發現 IV 100% 寶可夢！</b>\n\n"
            f"🐾 <b>寶可夢</b>：{spawn.name} (#{spawn.pokedex_id:03d}){extra_text}\n"
            f"📏 <b>距離</b>：{dist_text}\n"
            f"⏳ <b>剩餘時間</b>：{time_prefix}{mins} 分 {secs} 秒（至 {expire_str} 消失）\n"
            f"📍 <b>座標</b>：<code>{spawn.lat:.6f}, {spawn.lng:.6f}</code>\n\n"
            f"🗺️ <a href=\"{maps_url}\">點此開啟 Google Maps 導航</a>"
        )

    def notify_spawns(
        self,
        matched: list[tuple[PokemonSpawn, float, int]],
        chat_id: str | None = None,
    ) -> None:
        """Send one Telegram message per matched IV100 Pokemon to the given chat."""
        for spawn, dist_m, rem_secs in matched:
            msg = self.format_spawn_alert(spawn, dist_m, rem_secs)
            self.send_text(msg, chat_id=chat_id, disable_preview=False)
