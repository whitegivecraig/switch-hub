# -*- coding: utf-8 -*-
"""Steam & Epic Free Games Detector and Persistent-Browser Claimer.

Compliance note:
- Never attempts to solve, click through, or bypass CAPTCHAs / anti-bot challenges.
- If login or human verification is required, pauses cleanly, keeps the visible browser
  window open for the user, and returns status `NEEDS_LOGIN` or `CAPTCHA_REQUIRED`.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from .config import BROWSER_PROFILE_DIR, GAMES_STATE_FILE, ensure_data_dirs

EPIC_FREE_API = (
    "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions"
    "?locale=zh-CN&country=CN&allowCountries=CN"
)
STEAM_SPECIALS_FREE_API = (
    "https://store.steampowered.com/search/results/"
    "?query&maxprice=free&specials=1&json=1&cc=cn&l=schinese"
)
STEAM_APPDETAILS_API = "https://store.steampowered.com/api/appdetails"

EDGE_PATHS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
]


def _load_state() -> dict[str, Any]:
    ensure_data_dirs()
    if GAMES_STATE_FILE.exists():
        try:
            return json.loads(GAMES_STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"claimed": {}, "last_check": None}


def _save_state(state: dict[str, Any]) -> None:
    ensure_data_dirs()
    GAMES_STATE_FILE.write_text(
        json.dumps(state, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _find_browser_exe() -> str | None:
    for p in EDGE_PATHS:
        if os.path.exists(p):
            return p
    return None


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except Exception:
        return None


def fetch_epic_free_games(timeout: float = 15.0) -> dict[str, Any]:
    """Fetch current and upcoming free games from Epic Games Store official API."""
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) SwitchHub/2.0"}
    with httpx.Client(timeout=timeout, headers=headers, follow_redirects=True) as client:
        r = client.get(EPIC_FREE_API)
        r.raise_for_status()
        payload = r.json()

    elements = (
        payload.get("data", {})
        .get("Catalog", {})
        .get("searchStore", {})
        .get("elements", [])
    )
    now = datetime.now(timezone.utc)
    current: list[dict[str, Any]] = []
    upcoming: list[dict[str, Any]] = []

    for el in elements:
        title = el.get("title") or "Unknown"
        if title.lower() == "mystery game":
            pass
        promos = el.get("promotions") or {}
        price_info = (el.get("price") or {}).get("totalPrice") or {}
        discount_price = price_info.get("discountPrice")
        orig_price_fmt = (price_info.get("fmtPrice") or {}).get("originalPrice") or ""

        slug = ""
        offer_mappings = el.get("offerMappings") or []
        catalog_mappings = (el.get("catalogNs") or {}).get("mappings") or []
        for m in offer_mappings + catalog_mappings:
            if m.get("pageSlug"):
                slug = m["pageSlug"]
                break
        if not slug:
            slug = el.get("productSlug") or el.get("urlSlug") or ""
        slug = slug.split("/")[0] if slug else ""
        url = f"https://store.epicgames.com/zh-CN/p/{slug}" if slug else "https://store.epicgames.com/zh-CN/free-games"

        # Current promotional offers
        matched_current = False
        for group in promos.get("promotionalOffers") or []:
            for offer in group.get("promotionalOffers") or []:
                disc = (offer.get("discountSetting") or {}).get("discountPercentage")
                start_dt = _parse_iso(offer.get("startDate"))
                end_dt = _parse_iso(offer.get("endDate"))
                if (disc == 0 or discount_price == 0) and (
                    (start_dt is None or start_dt <= now) and (end_dt is None or end_dt >= now)
                ):
                    current.append({
                        "store": "epic",
                        "id": str(el.get("id") or slug or title),
                        "title": title,
                        "url": url,
                        "original_price": orig_price_fmt,
                        "start_date": offer.get("startDate"),
                        "end_date": offer.get("endDate"),
                    })
                    matched_current = True
                    break
            if matched_current:
                break

        if matched_current:
            continue

        # Upcoming promotional offers
        matched_upcoming = False
        for group in promos.get("upcomingPromotionalOffers") or []:
            for offer in group.get("promotionalOffers") or []:
                disc = (offer.get("discountSetting") or {}).get("discountPercentage")
                if disc == 0:
                    upcoming.append({
                        "store": "epic",
                        "id": str(el.get("id") or slug or title),
                        "title": title,
                        "url": url,
                        "original_price": orig_price_fmt,
                        "start_date": offer.get("startDate"),
                        "end_date": offer.get("endDate"),
                    })
                    matched_upcoming = True
                    break
            if matched_upcoming:
                break

    return {"store": "epic", "current": current, "upcoming": upcoming}


def fetch_steam_free_games(timeout: float = 15.0) -> dict[str, Any]:
    """Detect Steam 100%-off limited-time free-to-keep promotions."""
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) SwitchHub/2.0"}
    current: list[dict[str, Any]] = []

    with httpx.Client(timeout=timeout, headers=headers, follow_redirects=True) as client:
        r = client.get(STEAM_SPECIALS_FREE_API)
        r.raise_for_status()
        data = r.json()
        items = data.get("items") or []

        # Extract candidate appids from logo URLs (e.g. /apps/12345/)
        seen_ids: set[str] = set()
        candidates: list[tuple[str, str]] = []
        for it in items[:25]:
            logo = str(it.get("logo") or "")
            name = str(it.get("name") or "")
            m = re.search(r"/apps/(\d+)/", logo)
            if m:
                appid = m.group(1)
                if appid not in seen_ids:
                    seen_ids.add(appid)
                    candidates.append((appid, name))

        # Verify via appdetails to filter true 100%-off free-to-keep promotions
        for appid, fallback_name in candidates[:12]:
            try:
                dr = client.get(
                    STEAM_APPDETAILS_API,
                    params={"appids": appid, "cc": "cn", "l": "schinese"},
                )
                if dr.status_code != 200:
                    continue
                entry = (dr.json() or {}).get(appid) or {}
                if not entry.get("success"):
                    continue
                info = entry.get("data") or {}
                po = info.get("price_overview") or {}
                discount_pct = int(po.get("discount_percent") or 0)
                final_price = po.get("final")
                # True limited-time free-to-keep: discount_percent == 100 OR (not permanent F2P & final == 0)
                if discount_pct == 100 or (not info.get("is_free") and final_price == 0):
                    current.append({
                        "store": "steam",
                        "id": appid,
                        "title": info.get("name") or fallback_name,
                        "url": f"https://store.steampowered.com/app/{appid}/",
                        "original_price": po.get("initial_formatted") or "",
                        "discount_percent": discount_pct,
                    })
            except Exception:
                continue

    return {"store": "steam", "current": current, "upcoming": []}


def check_all_free_games() -> dict[str, Any]:
    """Query both Steam and Epic for current & upcoming free games."""
    state = _load_state()
    claimed_map = state.get("claimed") or {}

    result: dict[str, Any] = {
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "epic": {"current": [], "upcoming": [], "error": None},
        "steam": {"current": [], "upcoming": [], "error": None},
    }

    try:
        epic_data = fetch_epic_free_games()
        for g in epic_data["current"]:
            g["claimed"] = f"epic:{g['id']}" in claimed_map
        result["epic"] = epic_data
    except Exception as exc:
        result["epic"]["error"] = str(exc)

    try:
        steam_data = fetch_steam_free_games()
        for g in steam_data["current"]:
            g["claimed"] = f"steam:{g['id']}" in claimed_map
        result["steam"] = steam_data
    except Exception as exc:
        result["steam"]["error"] = str(exc)

    state["last_check"] = result["checked_at"]
    _save_state(state)
    return result


def _detect_captcha_on_page(page: Any) -> bool:
    """Detect visible CAPTCHA/anti-bot frames so we immediately pause for user action."""
    try:
        selectors = [
            "iframe[src*='hcaptcha']",
            "iframe[src*='recaptcha']",
            "iframe[src*='arkoselabs']",
            "iframe[src*='funcaptcha']",
            "iframe[src*='challenges.cloudflare.com']",
            "[class*='h-captcha']",
            "[class*='g-recaptcha']",
        ]
        for sel in selectors:
            loc = page.locator(sel)
            if loc.count() > 0:
                return True
    except Exception:
        pass
    return False


def _claim_with_playwright(games: list[dict[str, Any]], headless: bool = False) -> list[dict[str, Any]]:
    from playwright.sync_api import sync_playwright

    ensure_data_dirs()
    state = _load_state()
    outcomes: list[dict[str, Any]] = []

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(BROWSER_PROFILE_DIR),
            channel="msedge",
            headless=headless,
            viewport={"width": 1280, "height": 860},
        )
        page = context.pages[0] if context.pages else context.new_page()

        for g in games:
            store = g["store"]
            gid = g["id"]
            title = g["title"]
            url = g["url"]
            key = f"{store}:{gid}"

            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(2500)

                if _detect_captcha_on_page(page):
                    outcomes.append({
                        "store": store,
                        "title": title,
                        "url": url,
                        "status": "CAPTCHA_REQUIRED",
                        "message": "检测到人机验证，已暂停自动操作，请在浏览器窗口中人工完成验证。",
                    })
                    continue

                if store == "steam":
                    # Check if logged in
                    if page.locator("#account_pulldown").count() == 0:
                        outcomes.append({
                            "store": store,
                            "title": title,
                            "url": url,
                            "status": "NEEDS_LOGIN",
                            "message": "Steam 尚未在该持久化浏览器中登录，请先在打开的 Edge 窗口完成登录。",
                        })
                        continue
                    # Check if already owned
                    if page.locator(".already_in_library").count() > 0:
                        state.setdefault("claimed", {})[key] = time.strftime("%Y-%m-%d %H:%M:%S")
                        outcomes.append({
                            "store": store,
                            "title": title,
                            "url": url,
                            "status": "ALREADY_OWNED",
                            "message": "该游戏已在 Steam 库中。",
                        })
                        continue
                    # Look for Add to Account button
                    add_btn = page.locator("a.btn_green_steamui:has-text('添加到账户'), a.btn_green_steamui:has-text('Add to Account')").first
                    if add_btn.count() > 0:
                        add_btn.click()
                        page.wait_for_timeout(3000)
                        state.setdefault("claimed", {})[key] = time.strftime("%Y-%m-%d %H:%M:%S")
                        outcomes.append({
                            "store": store,
                            "title": title,
                            "url": url,
                            "status": "CLAIMED",
                            "message": "已点击添加到 Steam 账户！",
                        })
                    else:
                        outcomes.append({
                            "store": store,
                            "title": title,
                            "url": url,
                            "status": "MANUAL_CHECK",
                            "message": "未找到免费入库按钮（可能需要年龄确认或地区限制），请在浏览器页面确认。",
                        })

                elif store == "epic":
                    body_text = page.locator("body").inner_text(timeout=5000)
                    if "已在库中" in body_text or "In Library" in body_text:
                        state.setdefault("claimed", {})[key] = time.strftime("%Y-%m-%d %H:%M:%S")
                        outcomes.append({
                            "store": store,
                            "title": title,
                            "url": url,
                            "status": "ALREADY_OWNED",
                            "message": "该游戏已在 Epic 游戏库中。",
                        })
                        continue

                    get_btn = page.locator("button:has-text('获取'), button:has-text('GET')").first
                    if get_btn.count() == 0:
                        outcomes.append({
                            "store": store,
                            "title": title,
                            "url": url,
                            "status": "MANUAL_CHECK",
                            "message": "未找到『获取』按钮（可能需要先登录 Epic 或确认年龄），请查看浏览器页面。",
                        })
                        continue

                    get_btn.click()
                    page.wait_for_timeout(4000)

                    if "id/login" in page.url or "accounts.epicgames.com" in page.url:
                        outcomes.append({
                            "store": store,
                            "title": title,
                            "url": url,
                            "status": "NEEDS_LOGIN",
                            "message": "Epic 需要登录，请在弹出的 Edge 窗口完成登录后重试（登录态会自动保存）。",
                        })
                        continue

                    if _detect_captcha_on_page(page):
                        outcomes.append({
                            "store": store,
                            "title": title,
                            "url": url,
                            "status": "CAPTCHA_REQUIRED",
                            "message": "Epic 结账触发了人机验证，已暂停自动点击，请在浏览器窗口中亲自完成验证并下单。",
                        })
                        continue

                    # Look for Place Order button inside checkout iframe or main page
                    placed = False
                    for frame in page.frames:
                        try:
                            btn = frame.locator("button:has-text('下订单'), button:has-text('Place Order')").first
                            if btn.count() > 0:
                                btn.click()
                                page.wait_for_timeout(3500)
                                placed = True
                                break
                        except Exception:
                            continue

                    if _detect_captcha_on_page(page):
                        outcomes.append({
                            "store": store,
                            "title": title,
                            "url": url,
                            "status": "CAPTCHA_REQUIRED",
                            "message": "下单时触发了人机验证，请直接在浏览器窗口完成验证。",
                        })
                    elif placed:
                        state.setdefault("claimed", {})[key] = time.strftime("%Y-%m-%d %H:%M:%S")
                        outcomes.append({
                            "store": store,
                            "title": title,
                            "url": url,
                            "status": "CLAIMED",
                            "message": "已提交 Epic 免费订单！",
                        })
                    else:
                        outcomes.append({
                            "store": store,
                            "title": title,
                            "url": url,
                            "status": "MANUAL_CHECK",
                            "message": "已进入领取流程但未自动定位到下单按钮，请在浏览器页面完成确认。",
                        })

            except Exception as exc:
                outcomes.append({
                    "store": store,
                    "title": title,
                    "url": url,
                    "status": "ERROR",
                    "message": str(exc)[:300],
                })

        _save_state(state)
        # If any game needs human action (login/captcha), keep window open for 2 seconds or let user handle via launched browser
        needs_human = any(o["status"] in ("NEEDS_LOGIN", "CAPTCHA_REQUIRED", "MANUAL_CHECK") for o in outcomes)
        context.close()
        if needs_human:
            # Re-open the exact URLs in visible persistent Edge so user can finish seamlessly without blocking
            urls = [o["url"] for o in outcomes if o["status"] in ("NEEDS_LOGIN", "CAPTCHA_REQUIRED", "MANUAL_CHECK")]
            _open_in_persistent_edge(urls)

    return outcomes


def _open_in_persistent_edge(urls: list[str]) -> bool:
    exe = _find_browser_exe()
    if not exe or not urls:
        return False
    ensure_data_dirs()
    cmd = [exe, f"--user-data-dir={BROWSER_PROFILE_DIR}", *urls]
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def claim_free_games(store: str = "all", open_browser: bool = True) -> dict[str, Any]:
    """Check current free games and attempt claiming via persistent Edge session.

    If Playwright is installed, drives the claim flow automatically (pausing immediately
    for any login or CAPTCHA). Otherwise opens the unclaimed game URLs in a dedicated
    persistent Edge profile so the user can claim with 1 click.
    """
    info = check_all_free_games()
    targets: list[dict[str, Any]] = []
    if store in ("all", "epic"):
        targets.extend(info.get("epic", {}).get("current") or [])
    if store in ("all", "steam"):
        targets.extend(info.get("steam", {}).get("current") or [])

    if not targets:
        return {
            "ok": True,
            "mode": "none",
            "message": f"当前在 {store} 平台未发现限时免费游戏。",
            "outcomes": [],
            "check_snapshot": info,
        }

    unclaimed = [g for g in targets if not g.get("claimed")]
    if not unclaimed:
        return {
            "ok": True,
            "mode": "cached",
            "message": "当前所有限免游戏均已记录为已领取。",
            "outcomes": [
                {"store": g["store"], "title": g["title"], "url": g["url"], "status": "ALREADY_CLAIMED"}
                for g in targets
            ],
            "check_snapshot": info,
        }

    # Try Playwright first if installed
    try:
        import playwright  # noqa: F401
        outcomes = _claim_with_playwright(unclaimed, headless=False)
        return {
            "ok": True,
            "mode": "playwright_edge",
            "outcomes": outcomes,
            "check_snapshot": info,
        }
    except ImportError:
        opened = _open_in_persistent_edge([g["url"] for g in unclaimed]) if open_browser else False
        return {
            "ok": True,
            "mode": "persistent_edge_launch",
            "browser_opened": opened,
            "message": (
                "未安装 playwright，已使用持久化 Edge 浏览器打开待领取游戏页面，请在窗口中一键领取"
                "（如需自动点击领取流程，可执行 `pip install playwright`）。"
            ),
            "outcomes": [
                {
                    "store": g["store"],
                    "title": g["title"],
                    "url": g["url"],
                    "status": "OPENED_IN_BROWSER" if opened else "READY_TO_CLAIM",
                }
                for g in unclaimed
            ],
            "check_snapshot": info,
        }


def format_games_report(info: dict[str, Any]) -> str:
    """Format a human/QQ-friendly summary of current Steam & Epic free games."""
    lines = [f"🎮 Steam & Epic 限免情报 ({info.get('checked_at', '')})"]

    epic = info.get("epic") or {}
    lines.append("\n【Epic Games】")
    if epic.get("error"):
        lines.append(f"  ⚠️ 查询失败: {epic['error']}")
    elif epic.get("current"):
        for g in epic["current"]:
            flag = "✅已领" if g.get("claimed") else "🎁可领"
            price = f" (原价 {g['original_price']})" if g.get("original_price") else ""
            lines.append(f"  • [{flag}] {g['title']}{price}\n    {g['url']}")
    else:
        lines.append("  • 当前无正在进行的免费游戏")

    if epic.get("upcoming"):
        lines.append("  📅 即将免费:")
        for g in epic["upcoming"][:3]:
            lines.append(f"    - {g['title']}")

    steam = info.get("steam") or {}
    lines.append("\n【Steam 喜加一 (100% Off)】")
    if steam.get("error"):
        lines.append(f"  ⚠️ 查询失败: {steam['error']}")
    elif steam.get("current"):
        for g in steam["current"]:
            flag = "✅已领" if g.get("claimed") else "🎁可领"
            price = f" (原价 {g['original_price']})" if g.get("original_price") else ""
            lines.append(f"  • [{flag}] {g['title']}{price}\n    {g['url']}")
    else:
        lines.append("  • 当前暂无 100% 折扣限时免费游戏")

    return "\n".join(lines)
