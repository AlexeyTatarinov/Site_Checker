"""Демо-режим: правдоподобные выдуманные данные за неделю, чтобы посмотреть дашборд без своих прокси.

    site-checker demo            создать демо-данные в папке demo/ и открыть дашборд
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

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
    ("br-sp-1", "BR", "Sao Paulo"), ("br-rio-1", "BR", "Rio de Janeiro"),
]
LATAM = [p[0] for p in PROXIES if p[1] != "IN"]
INDIA = [p[0] for p in PROXIES if p[1] == "IN"]
BRAZIL = [p[0] for p in PROXIES if p[1] == "BR"]

SITES = [
    ("brand-a", "Brand A", "brand-a", INDIA + LATAM),
    ("brand-b", "Brand B", "brand-b", INDIA + BRAZIL),
    ("brand-c", "Brand C", "brand-c", LATAM),
    ("brand-d", "Brand D", "brand-d", BRAZIL + ["mx-cdmx-1", "mx-gdl-1", "co-bogota-1"]),
]

# Инциденты: (сайт или None, номер зеркала или None, прокси, сценарий, начало часов назад, конец часов назад или None)
INCIDENTS = [
    ("brand-b", 2, "in-delhi-1", "block", 27, None),
    ("brand-a", 4, "co-bogota-1", "captcha", 9, None),
    ("brand-c", 3, "mx-mty-1", "reset", 0.6, None),
    (None, None, "ar-cordoba-1", "proxy", 14, None),
    ("brand-d", None, "br-sp-1", "block", 75, 63),
    (None, None, "in-mumbai-2", "proxy", 122, 116),
    ("brand-a", 1, "cl-santiago-1", "reset", 98, 95),
    ("brand-c", 2, "br-rio-1", "partial", 50, 45),
    ("brand-b", 5, "in-bangalore-1", "captcha", 140, 137),
]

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

COLORS = {"brand-a": "#22d3ee", "brand-b": "#a3e635", "brand-c": "#f472b6", "brand-d": "#fb923c"}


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


def create_demo(demo_dir: str | Path, days: int = 7) -> Path:
    demo_dir = Path(demo_dir)
    demo_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = demo_dir / "config.yaml"
    cfg = {
        "demo": True,
        "schedule": {"timezone": "Europe/Moscow", "times": ["09:00", "15:00", "21:00"], "quick_interval_min": 10},
        "map": {"highlight": ["IN", "AR", "CL", "MX", "CO", "BR"]},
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
    now = datetime.now(timezone.utc).replace(microsecond=0)
    jobs = config.jobs()

    def mirror_no(job) -> int:
        return int(job.mirror.rsplit("-", 1)[1].split(".")[0])

    def scenario(job, t: datetime) -> str | None:
        for site, mno, proxy, sc, start_h, end_h in INCIDENTS:
            if proxy != job.proxy.id or (site and site != job.site.id) or (mno and mno != mirror_no(job)):
                continue
            if now - timedelta(hours=start_h) <= t and (end_h is None or t < now - timedelta(hours=end_h)):
                return sc
        return None

    def result(job, ts: datetime, sc: str | None, with_shot: bool) -> CheckResult:
        p = job.proxy
        geo = GeoResult(ok=True, exit_ip=f"103.{rnd.randint(1, 250)}.{rnd.randint(1, 250)}.{rnd.randint(1, 250)}",
                        country=p.country, city=p.city, matches_expected=True)
        http = HttpResult(ok=True, status_code=200, response_time_ms=rnd.randint(180, 900), final_url=job.url)
        br = BrowserResult(loaded=True, status_code=200, final_url=job.url, title=f"{job.site.label} — Official site",
                           text_length=rnd.randint(900, 2400), load_time_ms=rnd.randint(1200, 4200), title_ok=True)
        status, reasons = Status.ACCESSIBLE, ["ок"]
        shot = shots.get(f"ok_{job.site.id}")
        if sc == "proxy":
            geo = GeoResult(error="прокси отклонил логин/пароль (HTTP 407)")
            status, reasons, shot = Status.INCONCLUSIVE, [f"проблема с прокси: {geo.error}"], None
            http, br = HttpResult(error="proxy/connect: 407"), BrowserResult(error="net::ERR_PROXY_CONNECTION_FAILED")
        elif sc == "block":
            br.title, br.title_ok, br.text_length = "Notice", False, 140
            br.block_hits, br.missing_text, br.missing_selectors = ["not available in your region"], ["Login"], ["header .logo"]
            status, reasons, shot = Status.INACCESSIBLE, ["признаки блокировки: not available in your region"], shots.get("block")
        elif sc == "captcha":
            br.title, br.title_ok = "Just a moment...", False
            br.captcha_hits = ["verify you are human", "cf-challenge"]
            status, reasons, shot = Status.CAPTCHA, ["антибот: verify you are human, cf-challenge"], shots.get("captcha")
        elif sc == "reset":
            http = HttpResult(error="ReadError: connection reset by peer", response_time_ms=rnd.randint(300, 900))
            br = BrowserResult(error="Page.goto: net::ERR_CONNECTION_RESET")
            status = Status.INACCESSIBLE
            reasons = ["браузер: Page.goto: net::ERR_CONNECTION_RESET", "http: ReadError: connection reset by peer"]
            shot = shots.get("reset")
        elif sc == "partial":
            br.missing_selectors = ["header .logo"]
            status, reasons = Status.PARTIAL, ["нет элементов: ['header .logo']"]
        br.screenshot = str(storage.data_dir / shot) if (shot and with_shot) else None
        return CheckResult(
            timestamp=ts.isoformat(timespec="seconds"), site_id=job.site.id, mirror=job.mirror,
            mirror_role=job.mirror_role, page=job.page.label, url=job.url, proxy_id=p.id,
            proxy_country=p.country, proxy_city=p.city, geo=geo, http=http, browser=br,
            status=status, reasons=reasons,
        )

    # Быстрая проверка раз в час (в живом режиме чаще), полная с браузером 3 раза в день,
    # и браузер по тревоге в момент, когда что-то сломалось.
    tz = config.schedule.timezone
    from zoneinfo import ZoneInfo

    full_hours = {int(x.split(":")[0]) for x in config.schedule.times}
    prev: dict = {}
    t = (now - timedelta(days=days)).replace(minute=5, second=0)
    while t <= now:
        local_hour = t.astimezone(ZoneInfo(tz)).hour
        full = local_hour in full_hours
        kind = "full" if full else "quick"
        run = storage.start_run("schedule" if full else "quick", len(jobs), started_at=t.isoformat(timespec="seconds"))
        items = []
        alarms = []
        for j in jobs:
            sc = scenario(j, t)
            ts = t + timedelta(seconds=rnd.randint(0, 900))
            items.append((result(j, ts, sc, full), kind))
            if sc and sc != "proxy" and not full and prev.get(j.key) != sc:
                alarms.append((result(j, ts + timedelta(minutes=2), sc, True), "alarm"))
            prev[j.key] = sc
        storage.add_many(run, items)
        storage.finish_run(run, finished_at=(t + timedelta(minutes=15)).isoformat(timespec="seconds"))
        if alarms:
            arun = storage.start_run("alarm", len(alarms), started_at=(t + timedelta(minutes=2)).isoformat(timespec="seconds"))
            storage.add_many(arun, alarms)
            storage.finish_run(arun, finished_at=(t + timedelta(minutes=5)).isoformat(timespec="seconds"))
        t += timedelta(hours=1)
    # Свежая быстрая проверка, чтобы «сейчас» было действительно сейчас (включая тревогу в Монтеррее).
    t = now - timedelta(minutes=3)
    run = storage.start_run("quick", len(jobs), started_at=t.isoformat(timespec="seconds"))
    items, alarms = [], []
    for j in jobs:
        sc = scenario(j, t)
        items.append((result(j, t, sc, False), "quick"))
        if sc and sc != "proxy" and prev.get(j.key) != sc:
            alarms.append((result(j, t + timedelta(seconds=90), sc, True), "alarm"))
    storage.add_many(run, items)
    storage.finish_run(run)
    if alarms:
        arun = storage.start_run("alarm", len(alarms))
        storage.add_many(arun, alarms)
        storage.finish_run(arun)
    return cfg_path
