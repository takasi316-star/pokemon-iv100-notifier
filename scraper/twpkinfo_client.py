"""Playwright client for fetching IV100 Pokemon spawns from twpkinfo.com/ipoke.aspx."""

from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import Browser, Page, Response, sync_playwright

from filter_utils import PokemonSpawn

TARGET_URL = "https://twpkinfo.com/ipoke.aspx"

AD_DOMAINS = (
    "googlesyndication.com",
    "doubleclick.net",
    "googleadservices.com",
    "adservice.google.com",
    "fundingchoicesmessages.google.com",
    "adtrafficquality.google",
    "vidoomy.com",
    "id5-sync.com",
    "tamedia.com.tw",
    "googletagmanager.com",
    "google-analytics.com",
    "imasdk.googleapis.com",
)


class ScraperBlockedError(RuntimeError):
    """Raised when the target site returns an anti-bot challenge, CAPTCHA, or HTTP block."""


def _build_host_resolver_rules() -> str:
    rules: list[str] = []
    for domain in AD_DOMAINS:
        rules.append(f"MAP *.{domain} 127.0.0.1")
        rules.append(f"MAP {domain} 127.0.0.1")
    return ",".join(rules)


def _is_blocked_page(title: str, body_text: str) -> str | None:
    lowered = f"{title}\n{body_text}".lower()
    markers = (
        ("just a moment", "Cloudflare challenge detected"),
        ("verify you are human", "Human verification gate detected"),
        ("cf-turnstile", "Cloudflare Turnstile detected"),
        ("g-recaptcha", "reCAPTCHA challenge detected"),
        ("hcaptcha", "hCaptcha challenge detected"),
        ("access denied", "Access denied block page detected"),
    )
    for token, reason in markers:
        if token in lowered:
            return reason
    return None


def _parse_marker_records(raw_markers: list[dict[str, Any]], dex_names: dict[str, str]) -> list[PokemonSpawn]:
    spawns: list[PokemonSpawn] = []
    img_re = re.compile(r"/images/poke\d*/(\d+)(?:[^/\"]*)?\.png", re.IGNORECASE)
    iv100_re = re.compile(r"(?:/images/IV100\.png|poke_divIcon[^\"']*iv100)", re.IGNORECASE)
    iv_re = re.compile(r'class="[^"]*_iv[^"]*"[^>]*>\s*(\d+)', re.IGNORECASE)

    for marker in raw_markers:
        icon_html = marker.get("iconHtml") or ""
        img_match = img_re.search(icon_html)
        if not img_match:
            continue

        pokedex_id = int(img_match.group(1))
        if iv100_re.search(icon_html):
            iv_percent = 100.0
        else:
            iv_match = iv_re.search(icon_html)
            if not iv_match:
                continue
            iv_percent = float(int(iv_match.group(1)))
        raw_times = marker.get("times")
        expire_ts: int | None = None
        if raw_times is not None and str(raw_times).isdigit():
            val = int(raw_times)
            expire_ts = val // 1000 if val > 10_000_000_000 else val

        name = dex_names.get(str(pokedex_id)) or f"寶可夢 #{pokedex_id:03d}"
        spawns.append(
            PokemonSpawn(
                pokedex_id=pokedex_id,
                name=name,
                lat=float(marker["lat"]),
                lng=float(marker["lng"]),
                iv_percent=iv_percent,
                attack=15 if iv_percent >= 100 else None,
                defense=15 if iv_percent >= 100 else None,
                stamina=15 if iv_percent >= 100 else None,
                cp=None,
                level=None,
                expire_ts=expire_ts,
                approx_minutes=None,
            )
        )
    return spawns


def _attach_ad_route_blocker(page: Page) -> None:
    def _handle_route(route) -> None:
        url = route.request.url.lower()
        if any(domain in url for domain in AD_DOMAINS):
            route.abort()
            return
        route.continue_()

    page.route("**/*", _handle_route)


def _wait_for_fp1(responses: list[dict[str, Any]], min_count: int, timeout_sec: float = 10.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if len(responses) >= min_count:
            return
        time.sleep(0.2)


def _scrape_in_browser(
    browser: Browser,
    lat: float,
    lng: float,
    zoom_out_clicks: int = 3,
    timeout_ms: int = 30_000,
) -> tuple[list[PokemonSpawn], dict[str, Any]]:
    """Run a clean isolated BrowserContext scan for one coordinate pair."""
    fp1_events: list[dict[str, Any]] = []

    def _on_response(resp: Response) -> None:
        if "fp1.ashx" not in resp.url:
            return
        qs = parse_qs(urlparse(resp.url).query)
        mode_e = (qs.get("e") or [""])[0]
        fp1_events.append({"status": resp.status, "e": mode_e, "url": resp.url})

    context = browser.new_context(
        viewport={"width": 1280, "height": 900},
        geolocation={"latitude": lat, "longitude": lng, "accuracy": 20},
        permissions=["geolocation"],
        locale="zh-TW",
        timezone_id="Asia/Taipei",
    )
    try:
        page = context.new_page()
        page.set_default_timeout(timeout_ms)
        _attach_ad_route_blocker(page)
        page.on("response", _on_response)

        resp = page.goto(TARGET_URL, wait_until="domcontentloaded")
        if resp is not None and resp.status in (403, 429):
            raise ScraperBlockedError(f"HTTP {resp.status} returned by {TARGET_URL}")

        page.wait_for_selector("#map", state="attached")
        page.wait_for_function("() => Boolean(window.map && document.querySelector('a[title=\"我的位置\"]'))")

        # Check for CAPTCHA / Cloudflare block pages before interacting.
        gate_check = page.evaluate(
            "() => ({ title: document.title, text: (document.body && document.body.innerText) || '', hasTurnstile: !!document.querySelector('[name=\"cf-turnstile-response\"], .g-recaptcha, .h-captcha') })"
        )
        if gate_check.get("hasTurnstile"):
            raise ScraperBlockedError("CAPTCHA widget detected on page")
        block_reason = _is_blocked_page(gate_check.get("title", ""), gate_check.get("text", ""))
        if block_reason:
            raise ScraperBlockedError(block_reason)

        # Wait briefly for initial load requests to settle, then trigger Locate.
        page.wait_for_timeout(1500)
        before_locate = len(fp1_events)
        page.click('a[title="我的位置"]')
        _wait_for_fp1(fp1_events, before_locate + 1, timeout_sec=8.0)
        page.wait_for_timeout(1000)

        # Ensure "強制顯示IV大於80的寶可夢" (#show_high_iv) is enabled.
        page.evaluate(
            """() => {
                const cb = document.querySelector('#show_high_iv');
                if (cb && !cb.checked) cb.click();
            }"""
        )
        page.wait_for_timeout(500)

        # Zoom out step-by-step so intermediate zoom levels do not race the final e=2 response.
        clicks = max(0, min(6, int(zoom_out_clicks)))
        for _ in range(clicks):
            before_zoom = len(fp1_events)
            page.click(".leaflet-control-zoom-out")
            _wait_for_fp1(fp1_events, before_zoom + 1, timeout_sec=6.0)
            page.wait_for_timeout(800)

        # Wait for any trailing XHR and ensure the final zoom layer has loaded cleanly.
        page.wait_for_timeout(2000)
        zoom_level = int(page.evaluate("() => window.map.getZoom()"))
        if zoom_level <= 15 and fp1_events and fp1_events[-1].get("e") != "2":
            before_nudge = len(fp1_events)
            page.evaluate("() => window.map.panBy([1, 0])")
            _wait_for_fp1(fp1_events, before_nudge + 1, timeout_sec=8.0)
            page.wait_for_timeout(1500)

        if any(ev["status"] in (403, 429) for ev in fp1_events):
            raise ScraperBlockedError("fp1.ashx returned HTTP 403/429 rate limit or block")

        extracted = page.evaluate(
            """() => {
                const dexNames = {};
                const pokeArr = window.poke && window.poke.poke;
                if (Array.isArray(pokeArr)) {
                    for (const item of pokeArr) {
                        if (item && item.id) {
                            dexNames[String(item.id)] = item.zhtwofficial || item.zhtw || item.name || '';
                        }
                    }
                }
                const markers = [];
                const layers = (window.map && window.map._layers) || {};
                for (const layer of Object.values(layers)) {
                    if (layer && typeof layer.getLatLng === 'function' && layer.options && layer.options.times !== undefined) {
                        const ll = layer.getLatLng();
                        const iconHtml = (layer.options.icon && layer.options.icon.options && layer.options.icon.options.html) || '';
                        markers.push({
                            lat: ll.lat,
                            lng: ll.lng,
                            times: layer.options.times,
                            iconHtml
                        });
                    }
                }
                const center = window.map.getCenter();
                return {
                    zoom: window.map.getZoom(),
                    center: { lat: center.lat, lng: center.lng },
                    dexNames,
                    markers
                };
            }"""
        )

        spawns = _parse_marker_records(extracted["markers"], extracted["dexNames"])
        meta = {
            "zoom": extracted["zoom"],
            "center": extracted["center"],
            "total_markers": len(extracted["markers"]),
            "high_iv_markers": len(spawns),
            "fp1_requests": len(fp1_events),
            "last_fp1_mode": fp1_events[-1]["e"] if fp1_events else None,
        }
        return spawns, meta
    finally:
        context.close()


def fetch_spawns(
    lat: float,
    lng: float,
    zoom_out_clicks: int = 3,
    headless: bool = True,
    timeout_ms: int = 30_000,
) -> tuple[list[PokemonSpawn], dict[str, Any]]:
    """Open twpkinfo.com/ipoke.aspx at (lat, lng), zoom out, and return parsed high-IV spawns."""
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=headless,
            args=[
                "--disable-gpu",
                f"--host-resolver-rules={_build_host_resolver_rules()}",
            ],
        )
        try:
            return _scrape_in_browser(browser, lat, lng, zoom_out_clicks=zoom_out_clicks, timeout_ms=timeout_ms)
        finally:
            browser.close()


def fetch_spawns_batch(
    targets: list[dict[str, Any]],
    headless: bool = True,
    timeout_ms: int = 30_000,
) -> dict[str, dict[str, Any]]:
    """Scan multiple user coordinates in one shared Chromium process.

    Each target dict requires: id, lat, lng, zoom_out_clicks.
    Returns mapping id -> {"spawns": ..., "meta": ...} or {"error": str}.
    Raises ScraperBlockedError immediately if any target hits a CAPTCHA or HTTP block.
    """
    if not targets:
        return {}

    results: dict[str, dict[str, Any]] = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=headless,
            args=[
                "--disable-gpu",
                f"--host-resolver-rules={_build_host_resolver_rules()}",
            ],
        )
        try:
            for item in targets:
                uid = str(item["id"])
                try:
                    spawns, meta = _scrape_in_browser(
                        browser,
                        lat=float(item["lat"]),
                        lng=float(item["lng"]),
                        zoom_out_clicks=int(item.get("zoom_out_clicks", 3)),
                        timeout_ms=timeout_ms,
                    )
                    results[uid] = {"spawns": spawns, "meta": meta}
                except ScraperBlockedError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    results[uid] = {"error": str(exc)}
        finally:
            browser.close()

    return results
