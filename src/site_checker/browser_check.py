"""Уровни 2–4: открытие страницы в Chromium через прокси, проверка содержимого, скриншот."""

from __future__ import annotations

import time
from pathlib import Path

from playwright.sync_api import Browser, Error as PWError, TimeoutError as PWTimeout

from .config import Defaults, Proxy, UrlCheck
from .http_check import UA
from .models import BrowserResult

# Типы ресурсов, без которых страница реально «сломана». Аналитику, рекламу,
# шрифты и сторонние виджеты не считаем.
IMPORTANT_RESOURCES = {"document", "stylesheet", "script", "image"}


def _same_site(url: str, page_url: str) -> bool:
    from urllib.parse import urlsplit

    a, b = urlsplit(url).hostname or "", urlsplit(page_url).hostname or ""
    root = ".".join(b.split(".")[-2:])
    return a == b or a.endswith("." + root)


def check_in_browser(
    browser: Browser,
    url_check: UrlCheck,
    proxy: Proxy,
    defaults: Defaults,
    screenshot_path: Path,
) -> BrowserResult:
    res = BrowserResult()
    ctx = browser.new_context(
        proxy=proxy.playwright_proxy(),
        user_agent=UA,
        viewport={"width": 1366, "height": 900},
        ignore_https_errors=False,
    )
    page = ctx.new_page()
    page.on("pageerror", lambda e: res.js_errors.append(str(e)[:300]))

    def on_failed(req):
        if req.resource_type in IMPORTANT_RESOURCES and _same_site(req.url, url_check.url):
            res.failed_requests.append(f"{req.resource_type} {req.url[:200]} ({req.failure})")

    def on_response(resp):
        req = resp.request
        if resp.status >= 400 and req.resource_type in IMPORTANT_RESOURCES and _same_site(req.url, url_check.url):
            if req.resource_type != "document":
                res.failed_requests.append(f"{req.resource_type} {req.url[:200]} (HTTP {resp.status})")

    page.on("requestfailed", on_failed)
    page.on("response", on_response)

    timeout_ms = int(defaults.timeout_s * 1000)
    t0 = time.monotonic()
    try:
        resp = page.goto(url_check.url, wait_until="domcontentloaded", timeout=timeout_ms)
        # Даём догрузиться основному контенту, но не ждём бесконечно (аналитика может висеть).
        try:
            page.wait_for_load_state("networkidle", timeout=min(timeout_ms, 10_000))
        except PWTimeout:
            pass
        res.load_time_ms = int((time.monotonic() - t0) * 1000)
        res.loaded = True
        res.status_code = resp.status if resp else None
        res.final_url = page.url
        res.title = page.title()
        text = page.inner_text("body") if page.query_selector("body") else ""
        res.text_length = len(text.strip())
        low = (text + " " + (res.title or "")).lower()
        html_low = page.content().lower()

        if url_check.expect_title_contains is not None:
            res.title_ok = url_check.expect_title_contains.lower() in (res.title or "").lower()
        res.missing_text = [t for t in url_check.expect_text if t.lower() not in low]
        if res.text_length < url_check.min_text_length:
            res.missing_text.append(f"<видимого текста {res.text_length} < {url_check.min_text_length} символов>")
        for sel in url_check.expect_selectors:
            try:
                el = page.query_selector(sel)
                if not el or not el.is_visible():
                    res.missing_selectors.append(sel)
            except PWError:
                res.missing_selectors.append(sel)
        res.block_hits = [t for t in defaults.block_text + url_check.block_text if t.lower() in low]
        res.captcha_hits = [t for t in defaults.captcha_text if t.lower() in low]
        # Частые признаки антибот-защиты в HTML, даже если на экране их не видно.
        for marker in ("cf-challenge", "challenges.cloudflare.com", "g-recaptcha", "hcaptcha.com"):
            if marker in html_low and marker not in res.captcha_hits:
                res.captcha_hits.append(marker)
    except PWTimeout:
        res.error = f"timeout {defaults.timeout_s}s"
    except PWError as e:
        res.error = str(e).splitlines()[0][:300]
    finally:
        try:
            screenshot_path.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(screenshot_path), full_page=False, timeout=10_000)
            res.screenshot = str(screenshot_path)
        except PWError:
            pass
        ctx.close()
    return res
