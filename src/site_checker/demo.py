"""Демо-режим: правдоподобные выдуманные данные, чтобы посмотреть дашборд без своих прокси.

    site-checker demo            создать демо-данные в папке demo/ и открыть дашборд
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from .config import load_config
from .models import BrowserResult, CheckResult, GeoResult, HttpResult, Status
from .storage import Storage

PROXIES = [
    ("in-mumbai-1", "IN", "Mumbai"), ("in-mumbai-2", "IN", "Mumbai"), ("in-delhi-1", "IN", "Delhi"),
    ("in-bangalore-1", "IN", "Bangalore"),
    ("ar-ba-1", "AR", "Buenos Aires"), ("ar-cordoba-1", "AR", "Cordoba"),
    ("cl-santiago-1", "CL", "Santiago"),
    ("mx-cdmx-1", "MX", "Mexico City"), ("mx-gdl-1", "MX", "Guadalajara"), ("mx-mty-1", "MX", "Monterrey"),
    ("co-bogota-1", "CO", "Bogota"), ("co-medellin-1", "CO", "Medellin"),
]
LATAM = [p[0] for p in PROXIES if p[1] != "IN"]
INDIA = [p[0] for p in PROXIES if p[1] == "IN"]

SITES = [
    ("brand-a", "Brand A", "brand-a", INDIA + LATAM),
    ("brand-b", "Brand B", "brand-b", INDIA),
    ("brand-c", "Brand C", "brand-c", LATAM),
]

# Текущие проблемы в демо: (сайт, номер зеркала 1..6, прокси) → сценарий
SCENARIOS = {
    ("brand-b", 2, "in-delhi-1"): "block",
    ("brand-a", 4, "co-bogota-1"): "captcha",
    ("brand-c", 3, "mx-mty-1"): "reset",
}
DEAD_PROXY = "ar-cordoba-1"

PAGE_OK = """<html><head><title>{name} — Official site</title><style>
body{{margin:0;font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0}}
header{{display:flex;justify-content:space-between;align-items:center;padding:18px 40px;background:#111827}}
.logo{{font-weight:800;font-size:26px;color:{color}}} .btn{{background:{color};color:#111;padding:10px 22px;border-radius:8px;font-weight:700;margin-left:10px}}
.hero{{margin:40px;padding:60px;border-radius:18px;background:linear-gradient(120deg,{color}55,#1e293b)}}
.hero h1{{font-size:44px;margin:0 0 12px}} .grid{{display:grid;grid-template-columns:repeat(4,1fr);gap:18px;margin:0 40px}}
.tile{{height:150px;border-radius:12px;background:#1e293b;display:flex;align-items:end;padding:12px;font-weight:600}}
</style></head><body><header><div class="logo">{name}</div><div><span class="btn">Login</span><span class="btn">Sign up</span></div></header>
<div class="hero"><h1>Welcome to {name}</h1><div>Bonus up to 100% on your first deposit</div></div>
<div class="grid"><div class="tile">Popular</div><div class="tile">New</div><div class="tile">Live</div><div class="tile">Top</div></div></body></html>"""
PAGE_BLOCK = """<html><head><title>Notice</title></head><body style="font-family:system-ui;display:flex;align-items:center;justify-content:center;height:90vh;background:#f8fafc">
<div style="text-align:center;color:#334155"><div style="font-size:64px">⚠</div><h1>Sorry, this service is not available in your region.</h1>
<p>Due to local regulations we cannot offer our services in your country.</p></div></body></html>"""
PAGE_CAPTCHA = """<html><head><title>Just a moment...</title></head><body style="font-family:system-ui;background:#fff;color:#222;padding:80px 120px">
<h1 style="font-weight:500">brand-a-4.example</h1><h2 style="font-weight:400">Verify you are human by completing the action below.</h2>
<div style="border:1px solid #ddd;width:300px;padding:20px;border-radius:4px;margin:30px 0">☐ &nbsp; I am human</div>
<p style="color:#666">brand-a-4.example needs to review the security of your connection before proceeding.</p></body></html>"""
PAGE_RESET = """<html><head><title>brand-c-3.example</title></head><body style="font-family:system-ui;background:#fff;color:#5f6368;padding:110px 0 0 22%">
<div style="font-size:60px">☹</div><h1 style="color:#202124;font-weight:400;font-size:28px">This site can't be reached</h1>
<p>The connection was reset.</p><p>Try:<br>• Checking the connection<br>• Checking the proxy and the firewall</p>
<p style="font-size:13px">ERR_CONNECTION_RESET</p></body></html>"""

COLORS = {"brand-a": "#22d3ee", "brand-b": "#a3e635", "brand-c": "#f472b6"}


def _render_screens(out: Path) -> dict[str, str]:
    """Рисуем картинки «что видит пользователь». Если браузер недоступен, демо будет без скриншотов."""
    import os

    pages = {f"ok_{sid}": PAGE_OK.format(name=name, color=COLORS[sid]) for sid, name, _, _ in SITES}
    pages.update({"block": PAGE_BLOCK, "captcha": PAGE_CAPTCHA, "reset": PAGE_RESET})
    out.mkdir(parents=True, exist_ok=True)
    done = {}
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            b = pw.chromium.launch(executable_path=os.environ.get("SITE_CHECKER_CHROMIUM") or None)
            page = b.new_page(viewport={"width": 1366, "height": 900})
            for name, html in pages.items():
                page.set_content(html)
                f = out / f"{name}.png"
                page.screenshot(path=str(f))
                done[name] = f"screenshots/demo/{name}.png"
            b.close()
    except Exception as e:  # noqa: BLE001
        print(f"Скриншоты для демо не созданы ({type(e).__name__}): дашборд будет без картинок")
    return done


def create_demo(demo_dir: str | Path) -> Path:
    demo_dir = Path(demo_dir)
    demo_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = demo_dir / "config.yaml"
    cfg = {
        "demo": True,
        "schedule": {"timezone": "Europe/Moscow", "times": ["09:00", "15:00", "21:00"], "quick_interval_min": 10},
        "map": {"highlight": ["IN", "AR", "CL", "MX", "CO"]},
        "proxies": [{"id": pid, "country": c, "city": city, "proxy": f"10.0.0.{i + 1}:3128"}
                    for i, (pid, c, city) in enumerate(PROXIES)],
        "sites": [
            {
                "id": sid, "name": name,
                "mirrors": {"main": [f"https://{dom}-{n}.example" for n in (1, 2, 3)],
                            "backup": [f"https://{dom}-{n}.example" for n in (4, 5, 6)]},
                "pages": [{"path": "/", "name": "Главная", "expect_title_contains": name,
                           "expect_selectors": ["header .logo"], "expect_text": ["Login"]}],
                "proxies": proxies,
            }
            for sid, name, dom, proxies in SITES
        ],
    }
    cfg_path.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")
    config = load_config(cfg_path)

    db = demo_dir / "data" / "checks.db"
    if db.exists():
        db.unlink()
    storage = Storage(demo_dir / "data")
    shots = _render_screens(storage.screens_dir / "demo")
    rnd = random.Random(42)
    tz = ZoneInfo("Europe/Moscow")
    now = datetime.now(timezone.utc)

    def geo_for(p, dead: bool) -> GeoResult:
        if dead:
            return GeoResult(error="прокси отклонил логин/пароль (HTTP 407)")
        return GeoResult(ok=True, exit_ip=f"103.{rnd.randint(1, 250)}.{rnd.randint(1, 250)}.{rnd.randint(1, 250)}",
                         country=p.country, city=p.city, matches_expected=True)

    def result(job, ts: datetime, kind: str, scenario: str | None, dead: bool) -> CheckResult:
        p = job.proxy
        geo = geo_for(p, dead)
        http = HttpResult(ok=True, status_code=200, response_time_ms=rnd.randint(180, 900), final_url=job.url)
        br = BrowserResult(loaded=True, status_code=200, final_url=job.url, title=f"{job.site.label} — Official site",
                           text_length=rnd.randint(900, 2400), load_time_ms=rnd.randint(1200, 4200), title_ok=True)
        status, reasons = Status.ACCESSIBLE, ["ок"]
        shot = shots.get(f"ok_{job.site.id}")
        if dead:
            status, reasons, shot = Status.INCONCLUSIVE, [f"проблема с прокси: {geo.error}"], None
            http, br = HttpResult(error="proxy/connect: 407"), BrowserResult(error="net::ERR_PROXY_CONNECTION_FAILED")
        elif scenario == "block":
            br.title, br.title_ok, br.text_length = "Notice", False, 140
            br.block_hits, br.missing_text, br.missing_selectors = ["not available in your region"], ["Login"], ["header .logo"]
            status, reasons, shot = Status.INACCESSIBLE, ["признаки блокировки: not available in your region"], shots.get("block")
        elif scenario == "captcha":
            br.title, br.title_ok = "Just a moment...", False
            br.captcha_hits = ["verify you are human", "cf-challenge"]
            status, reasons, shot = Status.CAPTCHA, ["антибот: verify you are human, cf-challenge"], shots.get("captcha")
        elif scenario == "reset":
            http = HttpResult(error="ReadError: connection reset by peer", response_time_ms=rnd.randint(300, 900))
            br = BrowserResult(error="Page.goto: net::ERR_CONNECTION_RESET")
            status = Status.INACCESSIBLE
            reasons = ["браузер: Page.goto: net::ERR_CONNECTION_RESET", "http: ReadError: connection reset by peer"]
            shot = shots.get("reset")
        if kind == "quick":
            shot = None
            if status == Status.ACCESSIBLE:
                reasons = ["ок"]
        br.screenshot = str(storage.data_dir / shot) if shot else None
        return CheckResult(
            timestamp=ts.isoformat(timespec="seconds"), site_id=job.site.id, mirror=job.mirror,
            mirror_role=job.mirror_role, page=job.page.label, url=job.url, proxy_id=p.id,
            proxy_country=p.country, proxy_city=p.city, geo=geo, http=http, browser=br,
            status=status, reasons=reasons,
        )

    def mirror_no(job) -> int:
        return int(job.mirror.rsplit("-", 1)[1].split(".")[0])

    jobs = config.jobs()
    # Полные проверки за двое суток по расписанию. Проблемы появились недавно.
    full_times = []
    day = now.astimezone(tz).date() - timedelta(days=2)
    while day <= now.astimezone(tz).date():
        for t in config.schedule.times:
            h, m = map(int, t.split(":"))
            ts = datetime(day.year, day.month, day.day, h, m, tzinfo=tz).astimezone(timezone.utc)
            if ts < now - timedelta(minutes=40):
                full_times.append(ts)
        day += timedelta(days=1)
    for i, ts in enumerate(full_times):
        recent = i >= len(full_times) - 2
        run = storage.start_run("schedule", len(jobs))
        for j in jobs:
            sc = SCENARIOS.get((j.site.id, mirror_no(j), j.proxy.id))
            # Блокировка в Дели появилась только сегодня; капча и Монтеррей раньше были в порядке.
            sc = sc if recent and sc != "reset" else None
            dead = j.proxy.id == DEAD_PROXY and i >= len(full_times) - 1
            storage.add_result(run, result(j, ts + timedelta(seconds=rnd.randint(0, 600)), "full", sc, dead), "full")
        storage.finish_run(run)

    # Быстрые проверки каждые 10 минут за последние 3 часа; Монтеррей упал 30 минут назад → тревога.
    start = now - timedelta(hours=3)
    t = start
    while t < now:
        run = storage.start_run("quick", len(jobs))
        for j in jobs:
            sc = SCENARIOS.get((j.site.id, mirror_no(j), j.proxy.id))
            if sc == "reset" and t < now - timedelta(minutes=30):
                sc = None
            dead = j.proxy.id == DEAD_PROXY
            storage.add_result(run, result(j, t, "quick", sc, dead), "quick")
        storage.finish_run(run)
        if now - timedelta(minutes=30) <= t < now - timedelta(minutes=20):
            alarm_jobs = [j for j in jobs if SCENARIOS.get((j.site.id, mirror_no(j), j.proxy.id)) == "reset"]
            run = storage.start_run("alarm", len(alarm_jobs))
            for j in alarm_jobs:
                storage.add_result(run, result(j, t + timedelta(minutes=1), "alarm", "reset", False), "alarm")
            storage.finish_run(run)
        t += timedelta(minutes=10)
    return cfg_path
