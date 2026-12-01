"""Прогон всех назначений «сайт × прокси × URL»."""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from pathlib import Path

from playwright.sync_api import sync_playwright

from .browser_check import check_in_browser
from .classify import classify
from .config import Config
from .http_check import check_geo, check_http
from .models import CheckResult


def _slug(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "_", s).strip("_")[:80]


def run_all(cfg: Config, out_dir: Path, only_site: str | None = None, only_proxy: str | None = None) -> tuple[list[CheckResult], Path]:
    run_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    run_dir = out_dir / run_id
    results: list[CheckResult] = []
    timeout = cfg.defaults.timeout_s

    with sync_playwright() as pw:
        # SITE_CHECKER_CHROMIUM: путь к своему Chromium, если не используется встроенный в Playwright
        browser = pw.chromium.launch(executable_path=os.environ.get("SITE_CHECKER_CHROMIUM") or None)
        geo_cache: dict = {}
        for a in cfg.assignments:
            if only_site and a.site != only_site:
                continue
            site = cfg.site(a.site)
            for pid in a.proxies:
                if only_proxy and pid != only_proxy:
                    continue
                proxy = cfg.proxy(pid)
                if pid not in geo_cache:
                    geo_cache[pid] = check_geo(proxy, timeout)
                geo = geo_cache[pid]
                for uc in site.all_url_checks():
                    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    http = check_http(uc.url, proxy, timeout)
                    shot = run_dir / "screenshots" / f"{_slug(site.id)}__{_slug(pid)}__{_slug(uc.url)}.png"
                    br = check_in_browser(browser, uc, proxy, cfg.defaults, shot)
                    status, reasons = classify(geo, http, br, proxy.is_direct)
                    r = CheckResult(
                        timestamp=ts, site_id=site.id, url=uc.url, proxy_id=pid,
                        proxy_country=proxy.country, proxy_city=proxy.city,
                        geo=geo, http=http, browser=br, status=status, reasons=reasons,
                    )
                    print(f"[{status.value}] {site.id} via {proxy.label()}: {uc.url}")
                    results.append(r)
        browser.close()
    return results, run_dir
