"""Прогон всех проверок «сайт × зеркало × страница × прокси» в несколько параллельных браузеров."""

from __future__ import annotations

import os
import queue
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

from playwright.sync_api import sync_playwright

from .browser_check import check_in_browser
from .classify import classify
from .config import Config, Job
from .http_check import check_geo, check_http
from .models import CheckResult, GeoResult, Status
from .storage import Storage


def _slug(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "_", s).strip("_")[:80]


def _check_once(job: Job, browser, cfg: Config, geo: GeoResult, shot: Path) -> CheckResult:
    timeout = cfg.defaults.timeout_s
    http = check_http(job.url, job.proxy, timeout)
    br = check_in_browser(browser, job.url, job.page, job.proxy, cfg.defaults, shot)
    status, reasons = classify(geo, http, br, job.proxy.is_direct)
    return CheckResult(
        timestamp=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        site_id=job.site.id, mirror=job.mirror, mirror_role=job.mirror_role, page=job.page.label,
        url=job.url, proxy_id=job.proxy.id, proxy_country=job.proxy.country, proxy_city=job.proxy.city,
        geo=geo, http=http, browser=br, status=status, reasons=reasons,
    )


def run_all(
    cfg: Config,
    storage: Storage,
    trigger: str = "cli",
    only_site: str | None = None,
    only_proxy: str | None = None,
    log=print,
    jobs: list[Job] | None = None,
    kind: str = "full",
) -> tuple[int, list[CheckResult]]:
    if jobs is None:
        jobs = cfg.jobs(only_site, only_proxy)
    run_id = storage.start_run(trigger, len(jobs))
    shots_dir = storage.screens_dir / f"run_{run_id:05d}"
    results: list[CheckResult] = []
    res_lock = threading.Lock()
    error = None
    try:
        # Гео каждого прокси проверяем один раз за прогон.
        geo_cache: dict[str, GeoResult] = {}
        for p in {j.proxy.id: j.proxy for j in jobs}.values():
            g = geo_cache[p.id] = check_geo(p, cfg.defaults.timeout_s, cfg.defaults.geo_url)
            storage.touch()
            log(f"proxy {p.id}: ip={g.exit_ip} {g.country}/{g.city} match={g.matches_expected} err={g.error}")

        q: queue.Queue[Job] = queue.Queue()
        for j in jobs:
            q.put(j)
        errors: list[str] = []

        def worker():
            try:
                with sync_playwright() as pw:
                    # SITE_CHECKER_CHROMIUM: путь к своему Chromium, если не используется встроенный в Playwright
                    browser = pw.chromium.launch(executable_path=os.environ.get("SITE_CHECKER_CHROMIUM") or None)
                    try:
                        while True:
                            try:
                                job = q.get_nowait()
                            except queue.Empty:
                                return
                            shot = shots_dir / f"{_slug(job.site.id)}__{_slug(job.proxy.id)}__{_slug(job.url)}.png"
                            geo = geo_cache[job.proxy.id]
                            r = _check_once(job, browser, cfg, geo, shot)
                            # Перепроверка, чтобы не поднимать тревогу из-за разового сбоя.
                            # Если сам прокси не работает, перепроверять смысла нет.
                            attempt = 1
                            while r.status != Status.ACCESSIBLE and attempt <= cfg.defaults.retries and (geo.ok or job.proxy.is_direct):
                                attempt += 1
                                r = _check_once(job, browser, cfg, geo, shot)
                            r.attempts = attempt
                            storage.add_result(run_id, r, kind)
                            with res_lock:
                                results.append(r)
                            log(f"[{r.status.value}] браузер {job.site.id} {job.url} через {job.proxy.id}"
                                + (f" — {'; '.join(r.reasons)}" if r.reasons else ""))
                    finally:
                        browser.close()
            except Exception as e:  # noqa: BLE001
                errors.append(f"{type(e).__name__}: {str(e).splitlines()[0]}")

        n = max(1, min(cfg.defaults.concurrency, len(jobs)))
        threads = [threading.Thread(target=worker, daemon=True) for _ in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if errors:
            error = "; ".join(sorted(set(errors)))
            log(f"ошибки воркеров: {error}")
    except Exception as e:  # noqa: BLE001
        error = f"{type(e).__name__}: {e}"
        raise
    finally:
        storage.finish_run(run_id, error)
    return run_id, results


def run_quick(cfg: Config, storage: Storage, log=print, workers: int = 10) -> tuple[int, list[tuple[Job, CheckResult]]]:
    """Быстрая проверка всех пар без браузера. Возвращает пары, где что-то не так."""
    from concurrent.futures import ThreadPoolExecutor

    from .quick import quick_check

    jobs = cfg.jobs()
    run_id = storage.start_run("quick", len(jobs))
    bad: list[tuple[Job, CheckResult]] = []
    error = None
    try:
        geo_cache = {}
        for p in {j.proxy.id: j.proxy for j in jobs}.values():
            geo_cache[p.id] = check_geo(p, cfg.defaults.timeout_s, cfg.defaults.geo_url)
            storage.touch()

        for pid, g in geo_cache.items():
            log(f"прокси {pid}: ip={g.exit_ip} {g.country}/{g.city} совпадает={g.matches_expected} ошибка={g.error}")

        def one(job: Job):
            r = quick_check(job, cfg, geo_cache[job.proxy.id])
            storage.add_result(run_id, r, "quick")
            kb = (r.http.bytes_down or 0) / 1024 if r.http else 0
            code = r.http.status_code if r.http else None
            log(f"[{r.status.value}] лёгкая {job.site.id} {job.url} через {job.proxy.id}: HTTP {code}, {kb:.0f} КБ"
                + (f" — {'; '.join(r.reasons)}" if r.reasons else ""))
            return job, r

        with ThreadPoolExecutor(max_workers=workers) as ex:
            for job, r in ex.map(one, jobs):
                if r.status != Status.ACCESSIBLE:
                    bad.append((job, r))
        log(f"быстрая проверка: {len(jobs)} пар, проблем {len(bad)}")
    except Exception as e:  # noqa: BLE001
        error = f"{type(e).__name__}: {e}"
        raise
    finally:
        storage.finish_run(run_id, error)
    return run_id, bad
