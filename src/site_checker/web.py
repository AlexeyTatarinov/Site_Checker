"""Онлайн-дашборд: состояние всех зеркал со всех гео, история, скриншоты, ручной запуск."""

from __future__ import annotations

import json
import logging
import os
import time
from collections import Counter
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .report import daily_report, frame_label, hour_frames, to_csv
from .classify import is_proxy_issue
from .geo import country_info
from .mapdata import build_map, hide_proxy_issues
from markupsafe import Markup, escape

from . import auth, i18n, tunnel
from . import settings as settings_mod
from .geo import COUNTRIES
from .scheduler import ConfigError, QuickScheduler, ReportWriter, RunManager, Scheduler
from .storage import Storage

log = logging.getLogger(__name__)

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


def _lan_ips() -> list[str]:
    from .cli import lan_ips

    return lan_ips()


def create_app(config_path: str | Path, data_dir: str | Path, enable_scheduler: bool = True) -> FastAPI:
    storage = Storage(data_dir)
    storage.mark_interrupted_runs()
    manager = RunManager(config_path, storage)
    scheduler = Scheduler(manager)
    quick_scheduler = QuickScheduler(manager)
    report_writer = ReportWriter(manager)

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

    app = FastAPI(title="BraveRave", lifespan=lifespan)
    data_path = Path(data_dir)

    @app.middleware("http")
    async def access(request: Request, call_next):
        """Язык интерфейса (cookie lang, по умолчанию английский) и права: администратор или зритель."""
        request.state.lang = i18n.norm(request.cookies.get("lang"))
        if not auth.login_required():
            request.state.role = "admin"  # пароль не задан: локальный режим, вход не спрашивается
        else:
            request.state.role = auth.read_token(request.cookies.get(auth.COOKIE), data_path)
        path = request.url.path
        if path in ("/login", "/healthz") or path.startswith(("/static/", "/lang/")):
            return await call_next(request)
        role = request.state.role
        if role is None:
            if path.startswith("/api/"):
                return JSONResponse({"error": "login required"}, status_code=401)
            return RedirectResponse("/login", status_code=303)
        if role == "viewer" and not auth.viewer_allowed(path, request.method):
            if path.startswith("/api/"):
                return JSONResponse({"error": "admin only"}, status_code=403)
            return RedirectResponse("/", status_code=303)
        return await call_next(request)

    def render(request: Request, name: str, ctx: dict):
        lang = request.state.lang
        ctx = {
            **ctx, "lang": lang, "langs": i18n.LANGS, "role": request.state.role,
            "login_on": auth.login_required(),
            "_": lambda key, **kw: i18n.tr(key, lang, **kw),
        }
        return TEMPLATES.TemplateResponse(request, name, ctx)

    @app.get("/lang/{code}")
    def set_lang(request: Request, code: str):
        resp = RedirectResponse(request.headers.get("referer") or "/", status_code=303)
        resp.set_cookie("lang", i18n.norm(code), max_age=365 * 24 * 3600, samesite="lax")
        return resp

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request, err: int = 0):
        if not auth.login_required():
            return RedirectResponse("/", status_code=303)
        return render(request, "login.html", {"err": err})

    limiter = auth.LoginLimiter()
    app.state.login_limiter = limiter

    def set_session(request: Request, resp, role: str) -> None:
        # По https (туннель Cloudflare) cookie помечается secure: браузер не отправит её по http.
        resp.set_cookie(auth.COOKIE, auth.make_token(role, data_path), max_age=auth.MAX_AGE, httponly=True,
                        samesite="lax", secure=request.url.scheme == "https")

    @app.post("/login")
    def login(request: Request, username: str = Form(""), password: str = Form("")):
        ip = auth.client_ip(request)
        if limiter.blocked(ip):
            log.warning("Вход заблокирован после многих ошибок: %s", ip)
            return RedirectResponse("/login?err=2", status_code=303)
        role = auth.check_login(username, password)
        if not role:
            limiter.fail(ip)
            log.warning("Неверный логин или пароль с адреса %s", ip)
            time.sleep(limiter.DELAY)  # замедляем подбор
            return RedirectResponse("/login?err=1", status_code=303)
        limiter.success(ip)
        resp = RedirectResponse("/", status_code=303)
        set_session(request, resp, role)
        return resp

    @app.get("/logout")
    def logout():
        resp = RedirectResponse("/login" if auth.login_required() else "/", status_code=303)
        resp.delete_cookie(auth.COOKIE)
        return resp
    @app.exception_handler(ConfigError)
    def config_error(request: Request, exc: ConfigError):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": str(exc)}, status_code=503)
        return RedirectResponse("/settings", status_code=303)

    config_path = Path(config_path)
    template_path = config_path.parent / "config.india.yaml"

    def checks_form(raw: dict) -> dict:
        from .config import CostSettings, Defaults, Schedule

        sch = Schedule.model_validate({k: v for k, v in (raw.get("schedule") or {}).items() if k in Schedule.model_fields})
        dfl = Defaults.model_validate({k: v for k, v in (raw.get("defaults") or {}).items() if k in Defaults.model_fields})
        cost = CostSettings.model_validate(raw.get("cost") or {})
        every = "0"
        for h in (1, 2, 3, 4, 6, 8, 12, 24):
            if sch.times == [f"{x:02d}:00" for x in range(0, 24, h)]:
                every = str(h)
        if sch.times and every == "0":
            every = "custom"
        a, _, b = (sch.active_hours or "09:00-21:00").partition("-")
        return {
            "paused": sch.paused, "quick_interval_min": sch.quick_interval_min, "alarm_enabled": sch.alarm_enabled,
            "alarm_cooldown_min": sch.alarm_cooldown_min, "proxy_alert_min": sch.proxy_alert_min, "full_every_h": every, "full_times": ", ".join(sch.times),
            "limit_hours": bool(sch.active_hours), "active_from": a, "active_to": b, "timezone": sch.timezone,
            "quick_max_kb": dfl.quick_max_kb, "retries": dfl.retries,
            "price_per_gb": cost.price_per_gb, "multiplier": cost.multiplier, "full_mb": cost.full_mb, "quick_kb": cost.quick_kb,
        }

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
        return render(request, "settings.html", {
            "form": form, "problem": problem, "saved": saved, "countries": countries,
            "running": manager.running,
            "checks": checks_form(raw),
            "pairs": sum(len(s.get("proxies") or []) * (len((s.get("mirrors") or {}).get("main") or []) + len((s.get("mirrors") or {}).get("backup") or [])) * max(1, len(s.get("pages") or [1])) for s in raw.get("sites") or []),
            "traffic": storage.traffic((datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="seconds")),
            "phone_urls": [f"http://{ip}:{os.environ['SITE_CHECKER_PUBLIC_PORT']}" for ip in _lan_ips()] if os.environ.get("SITE_CHECKER_PUBLIC_PORT") else [],
            "access": {"admin_user": auth.admin_user(), "viewer_user": auth.viewer_user(),
                       "admin_set": bool(auth.admin_password()), "viewer_set": bool(auth.viewer_password()),
                       "admin_weak": bool(auth.admin_password()) and auth.weak_password(auth.admin_password()),
                       "viewer_weak": bool(auth.viewer_password()) and auth.weak_password(auth.viewer_password())},
            "share": {"on": tunnel.share_mode(), "url": tunnel.public_url()},
        })

    @app.post("/api/pause")
    async def pause(request: Request):
        """Пауза или продолжение автопроверок (кнопка в шапке)."""
        body = await request.json()
        settings_mod.set_paused(config_path, bool(body.get("paused")))
        return {"ok": True, "paused": bool(body.get("paused"))}

    @app.post("/api/settings")
    async def settings_save(request: Request):
        if manager.config_path.exists():
            try:
                if manager.config().demo:
                    raise HTTPException(400, "в демо-режиме настройки не сохраняются")
            except ConfigError:
                pass
        body = await request.json()
        errors = settings_mod.save(config_path, body, template_path)
        if errors:
            return JSONResponse({"ok": False, "errors": errors})
        resp = JSONResponse({"ok": True, "errors": []})
        if auth.login_required():
            # Администратор, который только что задал или сменил пароль, остаётся в системе.
            set_session(request, resp, "admin")
        return resp

    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")

    def fmt_time(ts: str | None, tz: ZoneInfo) -> str:
        if not ts:
            return ""
        return datetime.fromisoformat(ts).astimezone(tz).strftime("%d.%m %H:%M")

    def t_html(ts: str | None, tz: ZoneInfo):
        """Время в странице: сервер пишет запасной вариант, браузер переводит в часовой пояс зрителя."""
        if not ts:
            return ""
        return Markup('<time data-ts="{}">{}</time>').format(ts, fmt_time(ts, tz))

    def next_check_ts(cfg):
        if cfg.schedule.paused:
            return None
        cands = [x for x in (quick_scheduler.next_at if cfg.schedule.quick_interval_min else None,
                             scheduler.next_at) if x]
        return min(cands).astimezone(timezone.utc).isoformat(timespec="seconds") if cands else None

    def run_progress():
        if not (manager.running or manager.quick_running):
            return None
        r = storage.last_runs(1)
        if not r or r[0].get("finished_at"):
            return {"done": 0, "total": 0}
        return {"done": r[0]["done"], "total": r[0]["total"]}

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
            "t": lambda ts: t_html(ts, tz),
        }

    @app.get("/", response_class=HTMLResponse)
    def map_page(request: Request):
        cfg = manager.config()
        tz = ZoneInfo(cfg.schedule.timezone)
        return render(request, "map.html", {**common(cfg, tz), "js_l": i18n.table(request.state.lang)})

    @app.get("/api/map")
    def api_map(request: Request, at: str | None = None):
        """Снимок дашборда: сейчас или на момент at (ISO, UTC) для машины времени."""
        cfg = manager.config()
        tz = ZoneInfo(cfg.schedule.timezone)
        if at:
            at = datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat(timespec="seconds")
        snap = build_map(cfg, storage, lambda ts: fmt_time(ts, tz), at=at)
        snap["label"] = frame_label(datetime.fromisoformat(at), tz) if at else ""
        if not at:
            snap["next_ts"] = next_check_ts(cfg)
            snap["progress"] = run_progress()
            snap["manual_only"] = not cfg.schedule.times and not cfg.schedule.quick_interval_min
            snap["paused"] = cfg.schedule.paused
            snap["active_hours"] = cfg.schedule.active_hours
        if getattr(request.state, "role", "admin") != "admin":
            hide_proxy_issues(snap)
        elif not at:
            from .notify import proxy_alerts

            snap["proxy_alerts"] = proxy_alerts(cfg, storage)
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
            for role, title in (("main", "tb_main_mirrors"), ("backup", "tb_backup_mirrors")):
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
                                counts["st_nodata"] += 1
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
        return render(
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

    @app.post("/run-quick")
    def run_quick_now(request: Request):
        manager.start_quick()
        return RedirectResponse(request.headers.get("referer") or "/", status_code=303)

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
        return render(
            request,
            "result.html",
            {"r": r, "d": details, "hist": hist, "css": STATUS_CSS, "ru": STATUS_RU, "t": lambda ts: t_html(ts, tz)},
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

    @app.get("/logs", response_class=HTMLResponse)
    def logs(request: Request):
        """Журнал программы (последние строки), для разбора ошибок. Только администратору."""
        from html import escape

        from .logfile import log_path, tail

        text = tail(data_dir) or "(журнал пока пуст / log is empty)"
        return HTMLResponse(
            "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            "<title>BraveRave log</title><body style='margin:0;background:#0b1020;color:#d6deeb;font:12px/1.5 ui-monospace,monospace'>"
            f"<div style='padding:10px 14px;background:#111a33;position:sticky;top:0'><a href='/' style='color:#7aa2ff'>←</a> "
            f"{escape(str(log_path(data_dir)))} · <a href='/logs' style='color:#7aa2ff'>↻</a></div>"
            f"<pre style='margin:0;padding:12px 14px;white-space:pre-wrap;word-break:break-all'>{escape(text)}</pre>"
            "<script>scrollTo(0,document.body.scrollHeight)</script>")

    @app.get("/healthz", dependencies=[])
    def health():
        return {"ok": True, "running": manager.running}

    app.state.manager = manager
    app.state.storage = storage
    return app
