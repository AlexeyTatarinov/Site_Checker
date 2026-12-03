"""Онлайн-дашборд: состояние всех зеркал со всех гео, история, скриншоты, ручной запуск."""

from __future__ import annotations

import json
import os
import secrets
from collections import Counter
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .report import daily_report, frame_label, hour_frames, to_csv
from .classify import is_proxy_issue
from .geo import country_info
from .mapdata import build_map
from . import settings as settings_mod
from .geo import COUNTRIES
from .scheduler import ConfigError, QuickScheduler, ReportWriter, RunManager, Scheduler
from .storage import Storage

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

STATUS_CSS = {
    "Accessible": "ok",
    "Partially Accessible": "partial",
    "Inaccessible": "bad",
    "Captcha / Anti-bot": "captcha",
    "Inconclusive": "unknown",
}
STATUS_RU = {
    "Accessible": "Доступен",
    "Partially Accessible": "Частично",
    "Inaccessible": "Недоступен",
    "Captcha / Anti-bot": "Капча",
    "Inconclusive": "Не ясно",
}


def _auth_dependency():
    user = os.environ.get("DASHBOARD_USER", "admin")
    password = os.environ.get("DASHBOARD_PASSWORD")
    if not password:
        return lambda: None  # без пароля: только для локального запуска
    security = HTTPBasic()

    def check(creds: HTTPBasicCredentials = Depends(security)):
        ok = secrets.compare_digest(creds.username, user) and secrets.compare_digest(creds.password, password)
        if not ok:
            raise HTTPException(401, "Неверный логин или пароль", headers={"WWW-Authenticate": "Basic"})

    return check


def create_app(config_path: str | Path, data_dir: str | Path, enable_scheduler: bool = True) -> FastAPI:
    storage = Storage(data_dir)
    storage.mark_interrupted_runs()
    manager = RunManager(config_path, storage)
    scheduler = Scheduler(manager)
    quick_scheduler = QuickScheduler(manager)
    report_writer = ReportWriter(manager)
    auth = _auth_dependency()

    @asynccontextmanager
    async def lifespan(_app):
        try:
            demo = manager.config().demo
        except ConfigError:
            demo = False  # настройки ещё не заполнены: потоки подождут, пока их сохранят
        if enable_scheduler and not demo:
            scheduler.start()
            quick_scheduler.start()
            report_writer.start()
        yield
        report_writer.stop()
        scheduler.stop()
        quick_scheduler.stop()

    app = FastAPI(title="Site Checker", dependencies=[Depends(auth)], lifespan=lifespan)
    @app.exception_handler(ConfigError)
    def config_error(request: Request, exc: ConfigError):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": str(exc)}, status_code=503)
        return RedirectResponse("/settings", status_code=303)

    config_path = Path(config_path)
    template_path = config_path.parent / "config.india.yaml"

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request, saved: int = 0):
        env_path = config_path.parent / ".env"
        raw, parse_err = settings_mod.load_raw(config_path, template_path)
        form = settings_mod.to_form(raw, settings_mod.read_env(env_path))
        problem = parse_err
        if not problem:
            try:
                manager.config()
            except ConfigError as e:
                problem = str(e)
        countries = sorted(((k, v[1]) for k, v in COUNTRIES.items()), key=lambda x: x[1])
        return TEMPLATES.TemplateResponse(request, "settings.html", {
            "form": form, "problem": problem, "saved": saved, "countries": countries,
            "running": manager.running,
        })

    @app.post("/api/settings")
    async def settings_save(request: Request):
        if manager.config_path.exists():
            try:
                if manager.config().demo:
                    raise HTTPException(400, "в демо-режиме настройки не сохраняются")
            except ConfigError:
                pass
        errors = settings_mod.save(config_path, await request.json(), template_path)
        return {"ok": not errors, "errors": errors}

    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")

    def fmt_time(ts: str | None, tz: ZoneInfo) -> str:
        if not ts:
            return ""
        return datetime.fromisoformat(ts).astimezone(tz).strftime("%d.%m %H:%M")

    def common(cfg, tz) -> dict:
        return {
            "running": manager.running,
            "quick_running": manager.quick_running,
            "last_error": manager.last_error,
            "next_at": scheduler.next_at.astimezone(tz).strftime("%d.%m %H:%M") if scheduler.next_at else "—",
            "next_quick": quick_scheduler.next_at.astimezone(tz).strftime("%H:%M") if quick_scheduler.next_at else None,
            "schedule": cfg.schedule,
            "demo": cfg.demo,
            "css": STATUS_CSS,
            "ru": STATUS_RU,
            "t": lambda ts: fmt_time(ts, tz),
        }

    @app.get("/", response_class=HTMLResponse)
    def map_page(request: Request):
        cfg = manager.config()
        tz = ZoneInfo(cfg.schedule.timezone)
        return TEMPLATES.TemplateResponse(request, "map.html", common(cfg, tz))

    @app.get("/api/map")
    def api_map(at: str | None = None):
        """Снимок дашборда: сейчас или на момент at (ISO, UTC) для машины времени."""
        cfg = manager.config()
        tz = ZoneInfo(cfg.schedule.timezone)
        if at:
            at = datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat(timespec="seconds")
        snap = build_map(cfg, storage, lambda ts: fmt_time(ts, tz), at=at)
        snap["label"] = frame_label(datetime.fromisoformat(at), tz) if at else "сейчас"
        return snap

    @app.get("/api/timeline")
    def api_timeline(days: int = 7):
        """Почасовая шкала для машины времени: последние N дней до текущего часа."""
        cfg = manager.config()
        tz = ZoneInfo(cfg.schedule.timezone)
        first, _ = storage.time_range()
        now = datetime.now(timezone.utc)
        today = now.astimezone(tz).date()
        frames = []
        for d in range(days - 1, -1, -1):
            day = today - timedelta(days=d)
            for end in hour_frames(day, tz):
                if first and end < datetime.fromisoformat(first):
                    continue
                frames.append({"at": end.astimezone(timezone.utc).isoformat(timespec="seconds"), "label": frame_label(end, tz),
                               "day": day.isoformat()})
        # Полоса «тепла»: для каждого часа худшее, что случалось в этом часе.
        if frames:
            lo = (datetime.fromisoformat(frames[0]["at"]) - timedelta(hours=1)).isoformat(timespec="seconds")
            bad_rows = storage.problem_rows(lo)
            ends = [datetime.fromisoformat(f["at"]) for f in frames]
            heat = [set() for _ in frames]
            import bisect

            for r in bad_rows:
                t = datetime.fromisoformat(r["ts"])
                i = bisect.bisect_left(ends, t)
                if i >= len(frames) or t <= ends[i] - timedelta(hours=1):
                    continue
                if is_proxy_issue(r):
                    heat[i].add("proxy")
                elif r["status"] == "Inaccessible":
                    heat[i].add("bad")
                else:
                    heat[i].add("warn")
            for f, h in zip(frames, heat):
                f["heat"] = "bad" if "bad" in h else "warn" if "warn" in h else "proxy" if "proxy" in h else "ok"
        return {"timezone": cfg.schedule.timezone, "frames": frames}

    @app.get("/api/report/{day}.json")
    def api_report(day: str):
        """Ежедневный отчёт (24 почасовых снимка) для скачивания и последующей загрузки в дашборд."""
        cfg = manager.config()
        tz = ZoneInfo(cfg.schedule.timezone)
        try:
            d = date.fromisoformat(day)
        except ValueError:
            raise HTTPException(400, "дата в формате ГГГГ-ММ-ДД")
        rep = daily_report(cfg, storage, d, lambda ts: fmt_time(ts, tz))
        return Response(
            json.dumps(rep, ensure_ascii=False), media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="site-checker-{day}.json"'},
        )

    @app.get("/table", response_class=HTMLResponse)
    def index(request: Request, country: str | None = None, proxy: str | None = None):
        cfg = manager.config()
        tz = ZoneInfo(cfg.schedule.timezone)
        latest = storage.effective_latest()
        counts: Counter = Counter()
        problems = []
        proxy_problems: dict[str, dict] = {}
        sites = []
        for s in cfg.sites:
            proxies = [
                cfg.proxy(pid) for pid in s.proxies
                if (not country or cfg.proxy(pid).country.upper() == country.upper()) and (not proxy or pid == proxy)
            ]
            if not proxies:
                continue
            groups = []
            for role, title in (("main", "Основные зеркала"), ("backup", "Запасные зеркала")):
                rows = []
                for mirror, r_role in s.mirror_list():
                    if r_role != role:
                        continue
                    for page in s.pages:
                        cells = []
                        for p in proxies:
                            r = latest.get((s.id, mirror, page.label, p.id))
                            if r:
                                counts[r["status"]] += 1
                                if is_proxy_issue(r):
                                    pp = proxy_problems.setdefault(p.id, {"proxy": p, "reason": r["reasons"], "n": 0, "ts": r["ts"]})
                                    pp["n"] += 1
                                elif r["status"] != "Accessible":
                                    problems.append((s, mirror, role, page.label, p, r))
                            else:
                                counts["нет данных"] += 1
                            cells.append(r)
                        rows.append({"mirror": mirror, "page": page.label, "multi_page": len(s.pages) > 1, "cells": cells})
                if rows:
                    groups.append({"title": title, "rows": rows})
            sites.append({"site": s, "proxies": proxies, "groups": groups})

        runs = storage.last_runs(8)
        flt = None
        if country:
            flt = country_info(country)[1]
        if proxy:
            flt = f"прокси {proxy}"
        return TEMPLATES.TemplateResponse(
            request,
            "table.html",
            {
                "sites": sites,
                "counts": counts,
                "problems": problems,
                "proxy_problems": list(proxy_problems.values()),
                "runs": runs,
                "filter": flt,
                **common(cfg, tz),
            },
        )

    @app.post("/run")
    def run_now(request: Request):
        manager.start("manual")
        return RedirectResponse(request.headers.get("referer") or "/", status_code=303)

    @app.get("/result/{rid}", response_class=HTMLResponse)
    def result(request: Request, rid: int):
        r = storage.result(rid)
        if not r:
            raise HTTPException(404)
        cfg = manager.config()
        tz = ZoneInfo(cfg.schedule.timezone)
        details = json.loads(r["details"])
        hist = storage.history(r["site_id"], r["mirror"], r["page"], r["proxy_id"])
        return TEMPLATES.TemplateResponse(
            request,
            "result.html",
            {"r": r, "d": details, "hist": hist, "css": STATUS_CSS, "ru": STATUS_RU, "t": lambda ts: fmt_time(ts, tz)},
        )

    @app.get("/shot/{path:path}")
    def shot(path: str):
        base = storage.data_dir.resolve()
        f = (base / path).resolve()
        if base not in f.parents or not f.is_file():
            raise HTTPException(404)
        return FileResponse(f)

    @app.get("/export.csv")
    def export(run: int | None = None):
        rows = storage.run_results(run) if run else list(storage.effective_latest().values())
        name = f"site_checker_run_{run}.csv" if run else "site_checker_latest.csv"
        return Response(
            to_csv(rows), media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    @app.get("/api/latest")
    def api_latest():
        """Для будущего Telegram-бота и интеграций."""
        return [
            {k: r[k] for k in ("id", "ts", "site_id", "mirror", "mirror_role", "page", "url", "proxy_id",
                               "proxy_country", "proxy_city", "status", "reasons", "http_status")}
            for r in storage.effective_latest().values()
        ]

    @app.get("/healthz", dependencies=[])
    def health():
        return {"ok": True, "running": manager.running}

    app.state.manager = manager
    app.state.storage = storage
    return app
