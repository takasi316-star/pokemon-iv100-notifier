"""Main entrypoint and multi-user scheduling loop for the IV100 Pokemon notifier."""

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
from twpkinfo_client import ScraperBlockedError, fetch_spawns, fetch_spawns_batch

TZ_TAIPEI = timezone(timedelta(hours=8))
SCAN_INTERVAL_SEC = 600  # 10 minutes
USER_COOLDOWN_SEC = 540  # 9 minutes (avoids re-scanning another user if a friend triggers mid-interval)
MIN_SLEEP_SEC = 30.0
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


def _in_daily_window(now_dt: datetime) -> bool:
    """Return True during the daily 10:00 ~ 12:05 (UTC+8) monitoring window."""
    if now_dt.hour == 10 or now_dt.hour == 11:
        return True
    return now_dt.hour == 12 and now_dt.minute <= 5


def _is_user_active(user_entry: dict[str, Any], now_dt: datetime) -> bool:
    """Return True if this whitelisted user has a location and an active burst, pending scan, or daily schedule."""
    if not isinstance(user_entry.get("location"), dict):
        return False
    tracking = user_entry.get("tracking") or {}
    settings = user_entry.get("settings") or {}
    if tracking.get("notify_empty_once"):
        return True
    burst_until = _parse_iso(tracking.get("burst_until"))
    if burst_until is not None and now_dt <= burst_until:
        return True
    if _in_daily_window(now_dt) and not settings.get("schedule_paused"):
        return True
    return False


def _seconds_until_due(user_entry: dict[str, Any], now_dt: datetime) -> float:
    """Return seconds until this user is due for their next scan (0.0 if due now)."""
    tracking = user_entry.get("tracking") or {}
    if tracking.get("notify_empty_once"):
        return 0.0
    last_scanned = _parse_iso(tracking.get("last_scanned_at"))
    if last_scanned is None:
        return 0.0
    elapsed = (now_dt - last_scanned).total_seconds()
    if elapsed >= USER_COOLDOWN_SEC:
        return 0.0
    return max(0.0, SCAN_INTERVAL_SEC - elapsed)


def _select_due_users(
    state: dict[str, Any],
    now_dt: datetime,
    admin_chat_id: str,
    mode: str,
    force_report_empty: bool,
) -> tuple[list[dict[str, Any]], bool]:
    """Identify users due for scanning right now and whether any user remains active."""
    whitelist = {str(x) for x in (state.get("whitelist") or [])}
    whitelist.add(str(admin_chat_id))
    users = state.get("users") or {}

    due_targets: list[dict[str, Any]] = []
    any_active = False

    for uid, udata in users.items():
        if str(uid) not in whitelist:
            continue
        if not _is_user_active(udata, now_dt):
            continue
        any_active = True
        if _seconds_until_due(udata, now_dt) <= 0.0:
            loc = udata["location"]
            due_targets.append(
                {
                    "id": str(uid),
                    "lat": float(loc["lat"]),
                    "lng": float(loc["lng"]),
                    "zoom_out_clicks": int((udata.get("settings") or {}).get("zoom_out_clicks", 3)),
                    "report_empty": bool((udata.get("tracking") or {}).get("notify_empty_once")),
                }
            )

    # Fallback when triggered manually from GitHub UI (mode=scan) with no pending /scan flag
    if mode == "scan" and force_report_empty and not due_targets:
        admin_entry = users.get(str(admin_chat_id))
        if admin_entry and isinstance(admin_entry.get("location"), dict):
            loc = admin_entry["location"]
            due_targets.append(
                {
                    "id": str(admin_chat_id),
                    "lat": float(loc["lat"]),
                    "lng": float(loc["lng"]),
                    "zoom_out_clicks": int((admin_entry.get("settings") or {}).get("zoom_out_clicks", 3)),
                    "report_empty": True,
                }
            )
            any_active = True

    return due_targets, any_active


def _run_multi_user_tick(
    store: GistStore,
    notifier: TelegramNotifier,
    admin_chat_id: str,
    mode: str,
    force_report_empty: bool = False,
) -> tuple[bool, bool, float]:
    """Execute one scan tick for all due whitelisted users.

    Returns (should_continue_loop, was_blocked, next_sleep_sec).
    """
    now_dt = datetime.now(TZ_TAIPEI)
    now_ts = int(now_dt.timestamp())
    state = store.load_state()

    due_targets, any_active = _select_due_users(state, now_dt, admin_chat_id, mode, force_report_empty)
    if not any_active:
        print(f"[{mode}] No active whitelisted users right now. Exiting.")
        return False, False, 0.0

    if due_targets:
        try:
            batch_results = fetch_spawns_batch(due_targets, headless=True)
        except ScraperBlockedError as exc:
            print(f"[{mode}] Blocked by target site: {exc}", file=sys.stderr)
            state["health"]["consecutive_failures"] = int(state["health"].get("consecutive_failures", 0)) + 1
            if _should_send_health_alert(state["health"], now_dt):
                notifier.send_text(
                    f"⚠️ <b>報寶貝爬蟲已暫停（遇網站阻擋或驗證）</b>\n"
                    f"原因：<code>{exc}</code>\n"
                    f"系統已自動中止本次抓取，請稍後人工確認網站狀態。",
                    chat_id=admin_chat_id,
                )
                state["health"]["last_alert_at"] = now_dt.isoformat()
            store.save_state(state)
            return False, True, 0.0

        any_success = False
        last_err: str | None = None
        for target in due_targets:
            uid = target["id"]
            uentry = state["users"][uid]
            res = batch_results.get(uid) or {"error": "Missing scan result"}
            if "error" in res:
                last_err = res["error"]
                print(f"[{mode}] Scan failed for user {uid}: {last_err}", file=sys.stderr)
                continue

            any_success = True
            spawns = res["spawns"]
            meta = res["meta"]
            lat = target["lat"]
            lng = target["lng"]

            print(
                f"[{mode}] User {uid} scanned ({lat:.5f}, {lng:.5f}) zoom={meta['zoom']} "
                f"markers={meta['total_markers']} high_iv={meta['high_iv_markers']}"
            )

            notified = prune_notified_spawns(uentry.get("notified_spawns") or {}, now_dt)
            matched = filter_spawns(spawns, lat, lng, uentry["settings"], notified, now_ts)

            if matched:
                try:
                    notifier.notify_spawns(matched, chat_id=uid)
                    for spawn, _, _ in matched:
                        notified[spawn.dedup_key()] = now_dt.isoformat()
                    print(f"[{mode}] Sent {len(matched)} IV100 alert(s) to user {uid}.")
                except Exception as exc:  # noqa: BLE001
                    print(f"[{mode}] Failed to notify user {uid}: {exc}", file=sys.stderr)
            elif target["report_empty"]:
                iv100_total = sum(1 for s in spawns if s.iv_percent >= 99.99)
                try:
                    notifier.send_text(
                        f"🔍 <b>掃描完成</b>\n"
                        f"📍 定位：<code>{lat:.5f}, {lng:.5f}</code>（zoom {meta['zoom']}）\n"
                        f"📊 視野內標記：{meta['total_markers']} 隻（IV100 共 {iv100_total} 隻，無未通知且符合剩餘時間條件的目標）",
                        chat_id=uid,
                    )
                except Exception as exc:  # noqa: BLE001
                    print(f"[{mode}] Failed to send empty report to user {uid}: {exc}", file=sys.stderr)

            uentry["notified_spawns"] = notified
            uentry["tracking"]["notify_empty_once"] = False
            uentry["tracking"]["last_scanned_at"] = now_dt.isoformat()

        if any_success:
            state["health"]["consecutive_failures"] = 0
        elif last_err:
            failures = int(state["health"].get("consecutive_failures", 0)) + 1
            state["health"]["consecutive_failures"] = failures
            if failures >= 2 and _should_send_health_alert(state["health"], now_dt):
                notifier.send_text(
                    f"⚠️ <b>報寶貝爬蟲連續失敗 ({failures} 次)</b>\n"
                    f"錯誤：<code>{last_err[:200]}</code>\n"
                    f"請檢查 GitHub Actions 執行紀錄。",
                    chat_id=admin_chat_id,
                )
                state["health"]["last_alert_at"] = now_dt.isoformat()

        store.save_state(state)

    # Compute earliest next due time across still-active users
    after_dt = datetime.now(TZ_TAIPEI)
    whitelist = {str(x) for x in (state.get("whitelist") or [])}
    whitelist.add(str(admin_chat_id))
    next_delays: list[float] = []
    for uid, udata in (state.get("users") or {}).items():
        if str(uid) not in whitelist:
            continue
        if not _is_user_active(udata, after_dt):
            continue
        next_delays.append(_seconds_until_due(udata, after_dt))

    if not next_delays:
        return False, False, 0.0

    sleep_sec = max(MIN_SLEEP_SEC, min(SCAN_INTERVAL_SEC, min(next_delays)))
    return True, False, sleep_sec


def _run_loop(mode: str, store: GistStore, notifier: TelegramNotifier, admin_chat_id: str) -> int:
    if mode == "scan":
        should_continue, blocked, sleep_sec = _run_multi_user_tick(
            store, notifier, admin_chat_id, mode="scan", force_report_empty=True
        )
        if blocked:
            return 2
        if not should_continue:
            return 0
        # Continue if any user is currently in an active burst or inside the 10:00~12:00 daily window
        now_dt = datetime.now(TZ_TAIPEI)
        if not _in_daily_window(now_dt) and sleep_sec <= 0:
            return 0
        print(f"[scan] Active tracking/window detected; continuing loop in {sleep_sec:.1f}s...")
        time.sleep(sleep_sec)

    max_ticks = 30
    for tick in range(max_ticks):
        should_continue, blocked, sleep_sec = _run_multi_user_tick(
            store, notifier, admin_chat_id, mode=mode
        )
        if blocked:
            return 2
        if not should_continue or tick == max_ticks - 1:
            return 0

        print(f"[{mode}] Sleeping {sleep_sec:.1f}s until next user tick...")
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
    admin_chat_id = os.environ["TELEGRAM_CHAT_ID"]

    store = GistStore(gist_id=gist_id, github_token=github_token, admin_chat_id=admin_chat_id)
    notifier = TelegramNotifier(bot_token=bot_token, default_chat_id=admin_chat_id)
    return _run_loop(args.mode, store, notifier, admin_chat_id=admin_chat_id)


if __name__ == "__main__":
    raise SystemExit(main())
