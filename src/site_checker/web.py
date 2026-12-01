"""Онлайн-дашборд: состояние всех зеркал со всех гео, история, скриншоты, ручной запуск."""

from __future__ import annotations

import json
import os
import secrets
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates

from .report import to_csv
from .scheduler import RunManager, Scheduler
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


PROXY_ISSUE_PREFIXES = ("проблема с прокси", "гео не совпало")


def _is_proxy_issue(r: dict) -> bool:
    """Сбой прокси или неверное гео: это не проблема сайта, показываем отдельно."""
    return r["status"] == "Inconclusive" and (r.get("reasons") or "").startswith(PROXY_ISSUE_PREFIXES)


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
    auth = _auth_dependency()
    @asynccontextmanager
    async def lifespan(_app):
        if enable_scheduler:
            scheduler.start()
        yield
        scheduler.stop()

    app = FastAPI(title="Site Checker", dependencies=[Depends(auth)], lifespan=lifespan)

    def fmt_time(ts: str | None, tz: ZoneInfo) -> str:
        if not ts:
            return ""
        return datetime.fromisoformat(ts).astimezone(tz).strftime("%d.%m %H:%M")

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        cfg = manager.config()
        tz = ZoneInfo(cfg.schedule.timezone)
        latest = {(r["site_id"], r["mirror"], r["page"], r["proxy_id"]): r for r in storage.latest_results()}
        counts: Counter = Counter()
        problems = []
        proxy_problems: dict[str, dict] = {}
        sites = []
        for s in cfg.sites:
            proxies = [cfg.proxy(pid) for pid in s.proxies]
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
                                if _is_proxy_issue(r):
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

        runs = storage.last_runs(5)
        return TEMPLATES.TemplateResponse(
            request,
            "index.html",
            {
                "sites": sites,
                "counts": counts,
                "problems": problems,
                "proxy_problems": list(proxy_problems.values()),
                "runs": runs,
                "running": manager.running,
                "last_error": manager.last_error,
                "next_at": scheduler.next_at.astimezone(tz).strftime("%d.%m %H:%M") if scheduler.next_at else "—",
                "schedule": cfg.schedule,
                "css": STATUS_CSS,
                "ru": STATUS_RU,
                "t": lambda ts: fmt_time(ts, tz),
            },
        )

    @app.post("/run")
    def run_now():
        manager.start("manual")
        return RedirectResponse("/", status_code=303)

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
        rows = storage.run_results(run) if run else storage.latest_results()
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
            for r in storage.latest_results()
        ]

    @app.get("/healthz", dependencies=[])
    def health():
        return {"ok": True, "running": manager.running}

    app.state.manager = manager
    app.state.storage = storage
    return app
