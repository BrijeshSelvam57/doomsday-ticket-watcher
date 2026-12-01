"""Standalone Avengers: Doomsday (Dec 17, Chennai English 3D) ticket checker and notifier."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
import html
import json
import os
from pathlib import Path
import re
import smtplib
import subprocess
import sys
import threading
from typing import Any

if sys.platform == "win32":
    import winsound

from dotenv import load_dotenv
from playwright.sync_api import Browser, BrowserContext, Page, TimeoutError as PwTimeoutError, sync_playwright

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
ENV_PATH = BASE_DIR / ".env"

ALERT_SUBJECT = "Avengers Doomsday Dec 17 English 3D Tickets Open"
ENGLISH_3D_RE = re.compile(r"(3d|pxl|p\[?xl\]?|imax|4dx|epiq|big\s?pix)", re.I)
BLOCK_PATTERNS = (
    "verify you are human",
    "attention required! | cloudflare",
    "just a moment...",
    "err_cert_authority_invalid",
    "access denied",
)


@dataclass
class VenueShowing:
    """Represents a single open venue and its showtimes on a ticketing site."""

    site: str
    name: str
    format_name: str
    showtimes: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    booking_url: str = ""


@dataclass
class SiteCheckResult:
    """Outcome of checking a single ticketing platform."""

    site: str
    ok: bool
    venues: list[VenueShowing] = field(default_factory=list)
    error: str = ""
    blocked: bool = False


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    """Load configuration and saved baseline/alerted state from JSON."""
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def save_config(config: dict[str, Any], path: Path = CONFIG_PATH) -> None:
    """Persist configuration and updated alerted state atomically."""
    tmp_path = path.with_suffix(".tmp")
    with tmp_path.open("w", encoding="utf-8") as fh:
        json.dump(config, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    tmp_path.replace(path)


def _refresh_env() -> None:
    """Load .env when present locally without overriding CI environment secrets."""
    if ENV_PATH.exists():
        load_dotenv(ENV_PATH, override=True)


def load_gmail_password() -> str:
    """Read GMAIL_APP_PASSWORD from .env (if present) or process environment."""
    _refresh_env()
    return os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()


def save_env_vars(updates: dict[str, str]) -> None:
    """Update one or more KEY=VALUE entries in local .env file."""
    existing: dict[str, str] = {}
    order: list[str] = []
    if ENV_PATH.exists():
        for raw in ENV_PATH.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            existing[k] = v
            if k not in order:
                order.append(k)
    for k, v in updates.items():
        existing[k] = v
        if k not in order:
            order.append(k)
    ENV_PATH.write_text("\n".join(f"{k}={existing[k]}" for k in order) + "\n", encoding="utf-8")


def save_gmail_password(app_password: str) -> None:
    """Save GMAIL_APP_PASSWORD into local .env file."""
    save_env_vars({"GMAIL_APP_PASSWORD": app_password.replace(" ", "").strip()})


def get_sender_email(config: dict[str, Any]) -> str:
    """Resolve sender email from environment or config.json."""
    _refresh_env()
    return (os.getenv("SENDER_EMAIL", "").strip() or str(config.get("sender_email", "")).strip())


def get_recipients(config: dict[str, Any]) -> list[str]:
    """Resolve recipient email list from environment or config.json."""
    _refresh_env()
    env_val = os.getenv("RECIPIENT_EMAILS", "").strip()
    if env_val:
        return [r.strip() for r in env_val.split(",") if r.strip()]
    return [str(r).strip() for r in config.get("recipients", []) if str(r).strip()]


def _bool_env(name: str, default: bool) -> bool:
    val = os.getenv(name, "").strip().lower()
    if val in {"1", "true", "yes", "on"}:
        return True
    if val in {"0", "false", "no", "off"}:
        return False
    return default


def normalize_venue_name(name: str) -> str:
    """Normalize theatre names for resilient baseline matching."""
    cleaned = re.sub(r"[^a-z0-9]+", " ", name.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def is_priority_venue(name: str, priority_keywords: list[str]) -> bool:
    """Return True if a venue matches any priority watch keyword."""
    norm_name = normalize_venue_name(name)
    return any(normalize_venue_name(kw) in norm_name for kw in priority_keywords if kw.strip())


def detect_block_or_captcha(page: Page) -> str | None:
    """Check if the page presents an anti-bot/CAPTCHA gate without attempting bypass."""
    try:
        title = (page.title() or "").lower()
        body = (page.locator("body").inner_text(timeout=3000) or "").lower()
    except Exception:
        return None
    sample = f"{title}\n{body[:1500]}"
    for marker in BLOCK_PATTERNS:
        if marker in sample:
            return f"Blocked or gated by site check ({marker})"
    return None


def launch_installed_browser(pw: Any, preferred_channel: str, headless: bool) -> Browser:
    """Launch Chrome/Edge on Windows or Playwright Chromium on Linux CI."""
    if sys.platform != "win32":
        channels: list[str | None] = [None]
        headless = True
    else:
        channels = [preferred_channel, "msedge" if preferred_channel != "msedge" else "chrome", None]
    last_exc: Exception | None = None
    for channel in channels:
        try:
            kwargs: dict[str, Any] = {"headless": headless}
            if not headless and sys.platform == "win32":
                kwargs["args"] = ["--start-minimized"]
            if channel:
                kwargs["channel"] = channel
            return pw.chromium.launch(**kwargs)
        except Exception as exc:
            last_exc = exc
    raise RuntimeError(f"Could not launch Chrome/Edge/Chromium: {last_exc}")


def check_district(context: BrowserContext, urls: dict[str, str]) -> SiteCheckResult:
    """Check District.in for Dec 17 Chennai English 3D venues and new 3D formats."""
    page = context.new_page()
    url = urls["district"]
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        proceed_btn = page.get_by_role("button", name=re.compile(r"^Proceed$", re.I)).first
        showtime_item = page.get_by_role("listitem").filter(has_text=re.compile(r"\d{1,2}:\d{2}\s*(?:AM|PM)", re.I)).first

        # Wait for either the language modal ("Proceed") or showtime listitems to hydrate.
        try:
            proceed_btn.or_(showtime_item).first.wait_for(state="visible", timeout=15000)
        except PwTimeoutError:
            pass

        if blocked := detect_block_or_captcha(page):
            return SiteCheckResult(site="district", ok=False, error=blocked, blocked=True)

        if proceed_btn.is_visible():
            proceed_btn.click()

        try:
            showtime_item.wait_for(state="visible", timeout=15000)
        except PwTimeoutError:
            dec17_link = page.locator('a[href*="fromdate=2026-12-17"]').first
            if dec17_link.count() > 0:
                dec17_link.click()
                showtime_item.wait_for(state="visible", timeout=15000)

        raw_items = page.get_by_role("listitem").all_inner_texts()
        venues: list[VenueShowing] = []
        for item in raw_items:
            lines = [ln.strip() for ln in item.splitlines() if ln.strip()]
            if not lines:
                continue
            venue_name = lines[0]
            rest = " ".join(lines[1:])
            if not ENGLISH_3D_RE.search(rest):
                continue
            showtimes = sorted(set(re.findall(r"\b\d{1,2}:\d{2}\s*(?:AM|PM)\b", item, re.I)))
            tags = [
                tag
                for tag in ("PXL", "BIGPIX", "IMAX", "4DX", "ATMOS", "SANGAM 4K", "4K DOLBY")
                if re.search(rf"\b{re.escape(tag)}\b", item, re.I)
            ]
            venues.append(
                VenueShowing(
                    site="district",
                    name=venue_name,
                    format_name="English 3D",
                    showtimes=showtimes,
                    tags=tags,
                    booking_url=page.url,
                )
            )
        return SiteCheckResult(site="district", ok=True, venues=venues)
    except Exception as exc:
        return SiteCheckResult(site="district", ok=False, error=str(exc))
    finally:
        page.close()


def check_pvr(context: BrowserContext, urls: dict[str, str]) -> SiteCheckResult:
    """Check PVR Cinemas Chennai sessions page for Dec 17 English 3D showtimes."""
    page = context.new_page()
    url = urls["pvr"]
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        page.get_by_text("Thu", exact=False).first.wait_for(state="visible", timeout=15000)
        page.locator('[role="region"]').first.wait_for(state="visible", timeout=15000)
        if blocked := detect_block_or_captcha(page):
            return SiteCheckResult(site="pvr", ok=False, error=blocked, blocked=True)

        # Ensure Dec 17 is active if another date happened to load first.
        header_text = page.locator("body").inner_text(timeout=5000)
        if "Dec 17" not in header_text and "17" in header_text:
            dec17 = page.get_by_text(re.compile(r"^\s*17\s*Thu\s*$", re.I)).first
            if dec17.is_visible():
                dec17.click()
                page.wait_for_timeout(1500)

        extracted: list[dict[str, Any]] = page.evaluate(
            """() => {
                const regions = Array.from(document.querySelectorAll('[role="region"]'));
                return regions.map(reg => {
                    const aria = reg.getAttribute('aria-label') || '';
                    const prev = reg.previousElementSibling;
                    const h2 = prev ? prev.querySelector('h2') : null;
                    const name = (h2 ? h2.innerText : aria.split(/\\d+\\.\\d+\\s*km/i)[0]).trim();
                    const text = reg.innerText || '';
                    return { name, text };
                });
            }"""
        )
        venues: list[VenueShowing] = []
        for entry in extracted:
            name = (entry.get("name") or "").strip()
            text = entry.get("text") or ""
            if not name:
                continue
            # Match showtime cards that include English and 3D / PXL / IMAX / 4DX.
            cards = re.findall(r"(\d{1,2}:\d{2}\s*(?:AM|PM))([\s\S]{0,120}?)(?=\d{1,2}:\d{2}\s*(?:AM|PM)|$)", text, re.I)
            en_times: list[str] = []
            tags: set[str] = set()
            for tm, meta in cards:
                if re.search(r"English", meta, re.I) and ENGLISH_3D_RE.search(meta):
                    en_times.append(tm.upper())
                    for tag in ("PXL", "BIGPIX", "ATMOS", "IMAX", "4DX"):
                        if re.search(rf"\b{tag}\b", meta, re.I):
                            tags.add(tag)
            if en_times:
                venues.append(
                    VenueShowing(
                        site="pvr",
                        name=name,
                        format_name="English -3D",
                        showtimes=en_times,
                        tags=sorted(tags),
                        booking_url=page.url,
                    )
                )
        return SiteCheckResult(site="pvr", ok=True, venues=venues)
    except Exception as exc:
        return SiteCheckResult(site="pvr", ok=False, error=str(exc))
    finally:
        page.close()


def _collect_bms_grid(page: Page, booking_url: str, format_label: str) -> list[VenueShowing]:
    """Scroll BookMyShow's virtualized showtime grid top-to-bottom and extract venues."""
    refresh_btn = page.get_by_text("Refresh page", exact=False)
    if refresh_btn.count() > 0 and refresh_btn.first.is_visible():
        refresh_btn.first.click()
        page.wait_for_timeout(2500)

    grid = page.get_by_role("grid", name="grid")
    grid.wait_for(state="visible", timeout=15000)

    seen_venues: dict[str, VenueShowing] = {}
    for _ in range(8):
        rows = grid.evaluate(
            """(el) => {
                let cur = el;
                while (cur && cur.children.length === 1) {
                    cur = cur.children[0];
                }
                return Array.from(cur ? cur.children : [])
                    .map(c => c.innerText.trim())
                    .filter(Boolean);
            }"""
        )
        for block in rows:
            lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
            if not lines:
                continue
            venue_name = lines[0]
            if re.search(r"Cancellation available|Non-cancellable|^\d{1,2}:\d{2}", venue_name, re.I):
                continue
            times = sorted(set(re.findall(r"\b\d{1,2}:\d{2}\s*(?:AM|PM)\b", block, re.I)))
            tags = [
                tag
                for tag in ("PXL", "BIGPIX", "IMAX", "4DX", "4K DOLBY ATMOS", "4K DOLBY 7.1")
                if re.search(rf"\b{re.escape(tag)}\b", block, re.I)
            ]
            key = normalize_venue_name(venue_name)
            if key not in seen_venues and times:
                seen_venues[key] = VenueShowing(
                    site="bookmyshow",
                    name=venue_name,
                    format_name=format_label,
                    showtimes=times,
                    tags=tags,
                    booking_url=booking_url,
                )
        page.mouse.wheel(0, 800)
        page.wait_for_timeout(250)
    return list(seen_venues.values())


def check_bookmyshow(context: BrowserContext, urls: dict[str, str]) -> SiteCheckResult:
    """Check BookMyShow for all English 3D formats on Dec 17, 2026 in Chennai."""
    page = context.new_page()
    base_url = urls["bookmyshow_en_3d"]
    try:
        page.goto(base_url, wait_until="domcontentloaded", timeout=30000)
        if blocked := detect_block_or_captcha(page):
            return SiteCheckResult(site="bookmyshow", ok=False, error=blocked, blocked=True)
        page.get_by_text(re.compile(r"THU|Refresh page|PVR|INOX", re.I)).first.wait_for(state="visible", timeout=15000)

        all_venues: dict[str, VenueShowing] = {}
        for showing in _collect_bms_grid(page, base_url, "MS-Infinity Vsn 3d"):
            all_venues.setdefault(normalize_venue_name(showing.name), showing)

        # Check the on-page language/format dropdown for any additional English 3D formats.
        try:
            fmt_trigger = page.get_by_text(re.compile(r"English\s*-\s*MS-Infinity Vsn 3d", re.I)).first
            if fmt_trigger.is_visible():
                fmt_trigger.click()
                page.get_by_text(re.compile(r"Select language and format", re.I)).first.wait_for(state="visible", timeout=5000)
                english_item = page.get_by_role("listitem").filter(has_text=re.compile(r"^English\b", re.I)).first
                extra_names = [
                    ln.strip()
                    for ln in english_item.inner_text(timeout=3000).splitlines()[1:]
                    if ln.strip()
                    and ENGLISH_3D_RE.search(ln)
                    and "ms-infinity vsn 3d" not in ln.lower()
                    and "select all" not in ln.lower()
                ]
                for fmt_name in extra_names:
                    btn = page.get_by_text(fmt_name, exact=True).first
                    if btn.is_visible():
                        btn.click()
                        page.wait_for_timeout(2000)
                        if blocked := detect_block_or_captcha(page):
                            return SiteCheckResult(site="bookmyshow", ok=False, error=blocked, blocked=True)
                        for showing in _collect_bms_grid(page, page.url, fmt_name):
                            all_venues.setdefault(normalize_venue_name(showing.name), showing)
        except PwTimeoutError:
            pass

        return SiteCheckResult(site="bookmyshow", ok=True, venues=list(all_venues.values()))
    except Exception as exc:
        return SiteCheckResult(site="bookmyshow", ok=False, error=str(exc))
    finally:
        page.close()


def find_new_openings(config: dict[str, Any], results: list[SiteCheckResult]) -> list[VenueShowing]:
    """Compare live venues against baselines and already_alerted lists per site."""
    baselines = config.get("baselines", {})
    alerted = config.get("already_alerted", {})
    new_openings: list[VenueShowing] = []

    for res in results:
        if not res.ok:
            continue
        known_norm = {
            normalize_venue_name(name)
            for name in (baselines.get(res.site, []) + alerted.get(res.site, []))
        }
        for venue in res.venues:
            if normalize_venue_name(venue.name) not in known_norm:
                new_openings.append(venue)
    return new_openings


def send_gmail_smtp(config: dict[str, Any], subject: str, body_text: str, body_html: str) -> None:
    """Send an email via Gmail SMTP SSL using GMAIL_APP_PASSWORD."""
    app_password = load_gmail_password()
    if not app_password:
        raise RuntimeError(
            "GMAIL_APP_PASSWORD is missing. Add your 16-character Google App Password in the app or .env file."
        )
    sender = get_sender_email(config)
    if not sender:
        raise RuntimeError("SENDER_EMAIL is missing.")
    recipients = get_recipients(config)
    if not recipients:
        raise RuntimeError("No recipient email addresses configured.")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg.set_content(body_text)
    msg.add_alternative(body_html, subtype="html")

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as smtp:
        smtp.login(sender, app_password)
        smtp.send_message(msg)


def show_windows_alert(title: str, message: str) -> None:
    """Play an audible chime and show a Windows desktop notification + popup."""
    if sys.platform != "win32":
        return

    def _worker() -> None:
        try:
            for _ in range(2):
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        except Exception:
            pass
        # Trigger Windows 10/11 toast via PowerShell, and fallback/pair with a topmost MessageBox.
        ps_script = (
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null; "
            "$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
            "$textNodes = $template.GetElementsByTagName('text'); "
            "$textNodes.Item(0).AppendChild($template.CreateTextNode($env:WATCHER_TITLE)) > $null; "
            "$textNodes.Item(1).AppendChild($template.CreateTextNode($env:WATCHER_BODY)) > $null; "
            "$toast = [Windows.UI.Notifications.ToastNotification]::new($template); "
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Windows PowerShell').Show($toast)"
        )
        env = os.environ.copy()
        env["WATCHER_TITLE"] = title
        env["WATCHER_BODY"] = message[:240]
        subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
            env=env,
            capture_output=True,
            timeout=8,
            check=False,
        )
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, message, title, 0x00000040 | 0x00040000)
        except Exception:
            pass

    threading.Thread(target=_worker, daemon=True).start()


def format_alert_email(new_openings: list[VenueShowing], priority_keywords: list[str]) -> tuple[str, str]:
    """Build plain-text and HTML alert email bodies for newly opened venues."""
    priority_hits = [v for v in new_openings if is_priority_venue(v.name, priority_keywords)]
    lines = ["Avengers: Doomsday (Dec 17, 2026 - Chennai English 3D) new ticket openings:", ""]
    if priority_hits:
        lines.append("PRIORITY WATCH MATCH:")
        for v in priority_hits:
            tags = f" [{' / '.join(v.tags)}]" if v.tags else ""
            times = ", ".join(v.showtimes) if v.showtimes else "Check site"
            lines.append(f"- [{v.site.upper()}] {v.name}{tags} ({v.format_name}) -> {times}")
        lines.append("")

    lines.append("All newly opened Chennai English 3D listings:")
    for v in new_openings:
        tags = f" [{' / '.join(v.tags)}]" if v.tags else ""
        times = ", ".join(v.showtimes) if v.showtimes else "Check site"
        lines.append(f"- [{v.site.upper()}] {v.name}{tags} ({v.format_name}) -> {times} | {v.booking_url}")

    text_body = "\n".join(lines)
    html_items = []
    for v in new_openings:
        badge = " <b>[PRIORITY]</b>" if is_priority_venue(v.name, priority_keywords) else ""
        tags = f" <code>{' / '.join(v.tags)}</code>" if v.tags else ""
        times = html.escape(", ".join(v.showtimes) if v.showtimes else "Check site")
        safe_url = html.escape(v.booking_url, quote=True)
        html_items.append(
            f"<li><b>[{html.escape(v.site.upper())}]</b> {html.escape(v.name)}{tags}{badge} "
            f"({html.escape(v.format_name)}) — {times} — <a href=\"{safe_url}\">Book</a></li>"
        )
    html_body = (
        "<h3>Avengers: Doomsday — Dec 17 Chennai English 3D Tickets Open</h3>"
        f"<ul>{''.join(html_items)}</ul>"
    )
    return text_body, html_body


def run_once(config_path: Path = CONFIG_PATH, ci_mode: bool = False) -> tuple[list[SiteCheckResult], list[VenueShowing], str | None]:
    """Execute one check cycle across enabled sites and dispatch alerts on new openings."""
    _refresh_env()
    config = load_config(config_path)
    ist_now = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    target_date_str = str(config.get("target_date", "")).strip()
    if target_date_str and ist_now.date() > date.fromisoformat(target_date_str):
        return [], [], None

    urls = config["urls"]
    headless = _bool_env("HEADLESS", bool(config.get("headless", True)))
    check_bms = _bool_env("CHECK_BOOKMYSHOW", bool(config.get("check_bookmyshow", True)))
    channel = str(config.get("browser_channel", "chrome"))

    with sync_playwright() as pw:
        browser = launch_installed_browser(pw, channel, headless=headless)
        try:
            context = browser.new_context(viewport={"width": 1280, "height": 800})
            results = [
                check_district(context, urls),
                check_pvr(context, urls),
            ]
            if check_bms:
                results.append(check_bookmyshow(context, urls))
        finally:
            browser.close()

    new_openings = find_new_openings(config, results)
    email_err: str | None = None
    alerted_changed = False
    if new_openings:
        text_body, html_body = format_alert_email(new_openings, config.get("priority_watch_venues", []))
        popup_summary = "\n".join(f"[{v.site.upper()}] {v.name}" for v in new_openings[:6])
        show_windows_alert("Doomsday Dec 17 Tickets Open!", popup_summary)
        try:
            send_gmail_smtp(config, ALERT_SUBJECT, text_body, html_body)
            alerted = config.setdefault("already_alerted", {"district": [], "pvr": [], "bookmyshow": []})
            for v in new_openings:
                site_list = alerted.setdefault(v.site, [])
                if v.name not in site_list:
                    site_list.append(v.name)
                    alerted_changed = True
        except Exception as exc:
            email_err = str(exc)

    if not ci_mode or alerted_changed:
        config["last_checked"] = ist_now.isoformat(timespec="seconds")
        save_config(config, config_path)
    return results, new_openings, email_err


def send_test_alert(config_path: Path = CONFIG_PATH) -> str | None:
    """Send a test email (matching the iPhone Shortcut subject filter) and Windows popup."""
    config = load_config(config_path)
    text_body = (
        "Test alert from your standalone Doomsday Ticket Watcher.\n\n"
        "Watching District.in, PVR Cinemas, and BookMyShow every 5 minutes for "
        "Avengers: Doomsday (Dec 17, 2026 - Chennai English 3D), including PVR XB Mall, "
        "PVR Heritage, Varadharaja, and Vettri."
    )
    html_body = (
        "<p><b>Test alert</b> from your standalone Doomsday Ticket Watcher.</p>"
        "<p>Watching District.in, PVR Cinemas, and BookMyShow every 5 minutes for "
        "<b>Avengers: Doomsday (Dec 17, 2026 — Chennai English 3D)</b>.</p>"
    )
    show_windows_alert("Test: Doomsday Watcher", "Popup & sound alert test succeeded!")
    try:
        send_gmail_smtp(config, ALERT_SUBJECT, text_body, html_body)
        return None
    except Exception as exc:
        return str(exc)


def main() -> int:
    parser = argparse.ArgumentParser(description="Standalone Doomsday Dec 17 ticket checker.")
    parser.add_argument("--once", action="store_true", help="Run a single check across enabled sites and exit.")
    parser.add_argument("--ci", action="store_true", help="Only update config.json when new venues are alerted.")
    parser.add_argument("--test-alert", action="store_true", help="Send a test email and Windows alert.")
    args = parser.parse_args()

    if args.test_alert:
        err = send_test_alert()
        if err:
            print(f"Popup shown, but email failed: {err}")
            return 1
        print("Test alert email and popup succeeded.")
        return 0

    results, new_openings, email_err = run_once(ci_mode=args.ci)
    if not results:
        print("Target date passed; skipping check.")
        return 0
    for res in results:
        if res.ok:
            print(f"[{res.site.upper()}] OK - {len(res.venues)} English 3D venue(s) open")
        else:
            print(f"[{res.site.upper()}] ERROR - {res.error}")
    if new_openings:
        print(f"NEW OPENINGS FOUND ({len(new_openings)}):")
        for v in new_openings:
            print(f"  - [{v.site.upper()}] {v.name} ({', '.join(v.showtimes)})")
        if email_err:
            print(f"Email warning: {email_err}")
    else:
        print("No new Chennai English 3D openings yet.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
