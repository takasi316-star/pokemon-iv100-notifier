"""Main entrypoint and scheduling loop for the IV100 Pokemon notifier."""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from filter_utils import filter_spawns, prune_notified_spawns
from gist_store import GistStore
from telegram_notify import TelegramNotifier
from twpkinfo_client import ScraperBlockedError, fetch_spawns

TZ_TAIPEI = timezone(timedelta(hours=8))
SCAN_INTERVAL_SEC = 600  # 10 minutes
ALERT_COOLDOWN_SEC = 3600  # 60 minutes


def _parse_iso(ts_str: str | None) -> datetime | None:
    if not ts_str:
        return None
    try:
        dt = datetime.fromisoformat(ts_str)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=TZ_TAIPEI)
    except ValueError:
        return None


def _should_send_health_alert(health: dict[str, Any], now_dt: datetime) -> bool:
    last_alert = _parse_iso(health.get("last_alert_at"))
    if last_alert is None:
        return True
    return (now_dt - last_alert).total_seconds() >= ALERT_COOLDOWN_SEC


def _run_single_tick(
    store: GistStore,
    notifier: TelegramNotifier,
    mode: str,
    force_report_empty: bool = False,
) -> tuple[bool, bool]:
    """Execute one scrape-filter-notify cycle.

    Returns (should_continue_loop, was_blocked).
    """
    now_dt = datetime.now(TZ_TAIPEI)
    now_ts = int(now_dt.timestamp())
    state = store.load_state()
    settings = state["settings"]
    tracking = state["tracking"]

    if mode == "daily" and settings.get("schedule_paused"):
        print("[daily] Schedule is paused via /pause. Exiting.")
        return False, False

    if mode == "burst":
        burst_until = _parse_iso(tracking.get("burst_until"))
        if burst_until is None or now_dt > burst_until:
            print("[burst] Burst window expired or stopped via /stop. Exiting.")
            return False, False

    if mode == "daily" and (now_dt.hour > 12 or (now_dt.hour == 12 and now_dt.minute > 5)):
        print("[daily] Past 12:05 UTC+8 daily window. Exiting.")
        return False, False

    loc = state["location"]
    lat = float(loc["lat"])
    lng = float(loc["lng"])
    zoom_out_clicks = int(settings.get("zoom_out_clicks", 3))
    report_empty = force_report_empty or bool(tracking.get("notify_empty_once"))

    try:
        spawns, meta = fetch_spawns(lat=lat, lng=lng, zoom_out_clicks=zoom_out_clicks, headless=True)
        print(
            f"[{mode}] Scanned ({lat:.5f}, {lng:.5f}) zoom={meta['zoom']} "
            f"markers={meta['total_markers']} high_iv={meta['high_iv_markers']}"
        )
    except ScraperBlockedError as exc:
        print(f"[{mode}] Blocked by target site: {exc}", file=sys.stderr)
        state["health"]["consecutive_failures"] = int(state["health"].get("consecutive_failures", 0)) + 1
        if _should_send_health_alert(state["health"], now_dt):
            notifier.send_text(
                f"⚠️ <b>報寶貝爬蟲已暫停（遇網站阻擋或驗證）</b>\n"
                f"原因：<code>{exc}</code>\n"
                f"系統已自動中止本次抓取，請稍後人工確認網站狀態。"
            )
            state["health"]["last_alert_at"] = now_dt.isoformat()
        store.save_state(state)
        return False, True
    except Exception as exc:  # noqa: BLE001
        print(f"[{mode}] Scan failed: {exc}", file=sys.stderr)
        failures = int(state["health"].get("consecutive_failures", 0)) + 1
        state["health"]["consecutive_failures"] = failures
        if failures >= 2 and _should_send_health_alert(state["health"], now_dt):
            notifier.send_text(
                f"⚠️ <b>報寶貝爬蟲連續失敗 ({failures} 次)</b>\n"
                f"錯誤：<code>{str(exc)[:200]}</code>\n"
                f"請檢查 GitHub Actions 執行紀錄。"
            )
            state["health"]["last_alert_at"] = now_dt.isoformat()
        store.save_state(state)
        return True, False

    state["health"]["consecutive_failures"] = 0
    notified = prune_notified_spawns(state.get("notified_spawns") or {}, now_dt)
    matched = filter_spawns(spawns, lat, lng, settings, notified, now_ts)

    if matched:
        notifier.notify_spawns(matched)
        for spawn, _, _ in matched:
            notified[spawn.dedup_key()] = now_dt.isoformat()
        print(f"[{mode}] Sent {len(matched)} IV100 alert(s).")
    elif report_empty:
        iv100_total = sum(1 for s in spawns if s.iv_percent >= 99.99)
        notifier.send_text(
            f"🔍 <b>掃描完成</b>\n"
            f"📍 定位：<code>{lat:.5f}, {lng:.5f}</code>（zoom {meta['zoom']}）\n"
            f"📊 視野內標記：{meta['total_markers']} 隻（IV100 共 {iv100_total} 隻，無未通知且符合剩餘時間條件的目標）"
        )

    if tracking.get("notify_empty_once"):
        tracking["notify_empty_once"] = False

    state["notified_spawns"] = notified
    store.save_state(state)
    return True, False


def _in_daily_window(now_dt: datetime) -> bool:
    """Return True during the daily 10:00 ~ 12:05 (UTC+8) monitoring window."""
    if now_dt.hour == 10 or now_dt.hour == 11:
        return True
    return now_dt.hour == 12 and now_dt.minute <= 5


def _run_loop(mode: str, store: GistStore, notifier: TelegramNotifier) -> int:
    active_mode = mode
    if active_mode == "scan":
        _, blocked = _run_single_tick(store, notifier, mode="scan", force_report_empty=True)
        if blocked:
            return 2
        now_dt = datetime.now(TZ_TAIPEI)
        if not _in_daily_window(now_dt):
            return 0
        # Continue remaining 10:00~12:00 window if not paused
        state = store.load_state()
        if state["settings"].get("schedule_paused"):
            return 0
        active_mode = "daily"
        time.sleep(SCAN_INTERVAL_SEC)

    max_ticks = 16
    for tick in range(max_ticks):
        tick_start = time.monotonic()
        should_continue, blocked = _run_single_tick(store, notifier, mode=active_mode)
        if blocked:
            return 2

        now_dt = datetime.now(TZ_TAIPEI)
        if not should_continue:
            # If burst stopped/expired while still inside 10:00~12:00 window, resume daily checks unless paused
            if active_mode == "burst" and _in_daily_window(now_dt):
                state = store.load_state()
                if not state["settings"].get("schedule_paused"):
                    print("[burst] Switching back to remaining daily 10:00~12:00 window.")
                    active_mode = "daily"
                    elapsed = time.monotonic() - tick_start
                    time.sleep(max(10.0, SCAN_INTERVAL_SEC - elapsed))
                    continue
            return 0

        if tick == max_ticks - 1:
            break

        if active_mode == "daily" and (now_dt.hour > 12 or (now_dt.hour == 11 and now_dt.minute >= 55)):
            break

        elapsed = time.monotonic() - tick_start
        sleep_sec = max(10.0, SCAN_INTERVAL_SEC - elapsed)
        print(f"[{active_mode}] Sleeping {sleep_sec:.1f}s until next 10-minute tick...")
        time.sleep(sleep_sec)

    return 0


def _run_dry_run(lat: float, lng: float, zoom_out_clicks: int, headless: bool) -> int:
    spawns, meta = fetch_spawns(lat=lat, lng=lng, zoom_out_clicks=zoom_out_clicks, headless=headless)
    now_ts = int(datetime.now(TZ_TAIPEI).timestamp())
    settings = {"radius_km": None, "min_remaining_minutes": 8, "exclude_pokemon": []}
    matched = filter_spawns(spawns, lat, lng, settings, {}, now_ts)

    print(f"Dry-run scan complete: zoom={meta['zoom']}, total_markers={meta['total_markers']}, high_iv={meta['high_iv_markers']}")
    if not matched:
        print("No IV100 Pokemon >= 8 min remaining found in viewport.")
        for s in sorted(spawns, key=lambda x: x.iv_percent, reverse=True)[:5]:
            print(f"  Top high-IV sample: {s.name} (#{s.pokedex_id:03d}) IV={s.iv_percent:.0f}% at ({s.lat:.5f}, {s.lng:.5f})")
        return 0

    for spawn, dist_m, rem_secs in matched:
        print("-" * 40)
        print(TelegramNotifier.format_spawn_alert(spawn, dist_m, rem_secs))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Pokemon GO IV100 Notifier Runner")
    parser.add_argument("--mode", choices=["daily", "burst", "scan"], default=os.getenv("SCAN_MODE", "scan"))
    parser.add_argument("--dry-run", action="store_true", help="Run locally without Gist or Telegram")
    parser.add_argument("--lat", type=float, default=25.033964)
    parser.add_argument("--lng", type=float, default=121.564468)
    parser.add_argument("--zoom-out-clicks", type=int, default=3)
    parser.add_argument("--headed", action="store_true", help="Show Chromium window during dry-run")
    args = parser.parse_args()

    if args.dry_run:
        return _run_dry_run(args.lat, args.lng, args.zoom_out_clicks, headless=not args.headed)

    gist_id = os.environ["GIST_ID"]
    github_token = os.environ["GIST_TOKEN"]
    bot_token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id = os.environ["TELEGRAM_CHAT_ID"]

    store = GistStore(gist_id=gist_id, github_token=github_token)
    notifier = TelegramNotifier(bot_token=bot_token, chat_id=chat_id)
    return _run_loop(args.mode, store, notifier)


if __name__ == "__main__":
    raise SystemExit(main())
