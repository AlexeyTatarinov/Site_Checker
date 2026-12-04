"""Онлайн-дашборд: состояние всех зеркал со всех гео, история, скриншоты, ручной запуск."""

from __future__ import annotations

import asyncio
import json
import logging
import os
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
from .logfile import mask, scrub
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
# Что странице можно загружать: только свои файлы и шрифт Lexend с Google Fonts.
CSP = "; ".join((
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline'",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src 'self' https://fonts.gstatic.com data:",
    "img-src 'self' data: blob:",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
))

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

    # Встроенные страницы описания API (/docs, /redoc) наружу не нужны.
    app = FastAPI(title="BraveRave", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    data_path = Path(data_dir)

    def public_hosts() -> tuple[str, ...]:
        url = tunnel.public_url()
        return (url.split("://", 1)[1].lower(),) if url else ()

    @app.middleware("http")
    async def access(request: Request, call_next):
        """Язык интерфейса (cookie lang, по умолчанию английский) и права: администратор или зритель."""
        request.state.lang = i18n.norm(request.cookies.get("lang"))
        if not auth.login_required():
            # Пароль не задан: локальный режим, вход не спрашивается. Тогда программа отвечает только
            # по адресу 127.0.0.1/localhost, чтобы чужой сайт не смог достучаться до неё через свой домен.
            if not auth.local_host_header(request):
                return _secure(Response("Set an admin password to open BraveRave by another address.",
                                        status_code=403, media_type="text/plain"), request)
            request.state.role = "admin"
        else:
            request.state.role = auth.read_token(request.cookies.get(auth.COOKIE), data_path)
        if request.method not in ("GET", "HEAD", "OPTIONS") and not auth.same_origin(request, public_hosts()):
            log.warning("Отклонён запрос %s %s с чужой страницы (Origin %s) с адреса %s", request.method,
                        request.url.path, request.headers.get("origin") or request.headers.get("referer"),
                        auth.client_ip(request))
            return _secure(JSONResponse({"error": "cross-site request blocked"}, status_code=403), request)
        return _secure(await _no_secrets(await _route(request, call_next)), request)

    _pw_cache: dict = {"key": None, "list": []}

    def config_secrets() -> list[str]:
        """Пароли прокси из config.yaml (если они там, а не в .env). Перечитываем, только когда файл изменился."""
        try:
            key = manager.config_path.stat().st_mtime_ns
        except OSError:
            return []
        if _pw_cache["key"] != key:
            try:
                _pw_cache["list"] = proxy_secrets(manager.config())
            except ConfigError:
                _pw_cache["list"] = []
            _pw_cache["key"] = key
        return _pw_cache["list"]

    async def _no_secrets(resp):
        """Последний рубеж: из любой страницы и любого ответа API вырезаем пароли прокси и логин:пароль@ в адресах."""
        ctype = (resp.headers.get("content-type") or "").lower()
        if not ctype.startswith(("text/html", "application/json", "text/csv", "text/plain")) or not hasattr(resp, "body_iterator"):
            return resp
        body = b"".join([chunk async for chunk in resp.body_iterator])
        text = body.decode("utf-8", errors="replace")
        clean = mask(text, config_secrets())
        headers = {k: v for k, v in resp.headers.items() if k.lower() != "content-length"}
        return Response(clean.encode("utf-8") if clean != text else body, status_code=resp.status_code,
                        headers=headers, media_type=None)

    def _secure(resp, request: Request):
        """Заголовки безопасности на каждый ответ."""
        h = resp.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Referrer-Policy", "same-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()")
        h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        h.setdefault("Content-Security-Policy", CSP)
        if request.url.scheme == "https":
            h.setdefault("Strict-Transport-Security", "max-age=31536000")
        if request.url.path.startswith(("/api/", "/settings", "/logs", "/result/", "/table", "/export")):
            h.setdefault("Cache-Control", "no-store")
        return resp

    async def _route(request: Request, call_next):
        path = request.url.path
        if path in ("/login", "/healthz", "/manifest.webmanifest", "/sw.js") or path.startswith(("/static/", "/lang/")):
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

    def proxy_secrets(cfg) -> list[str]:
        """Пароли прокси из настроек: их вырезаем из всего, что уходит на страницы."""
        return [p.password for p in cfg.proxies if p.password]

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
        resp = RedirectResponse(auth.safe_back(request), status_code=303)
        resp.set_cookie("lang", i18n.norm(code), max_age=365 * 24 * 3600, samesite="lax")
        return resp

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request, err: int = 0, left: int = -1):
        if not auth.login_required():
            return RedirectResponse("/", status_code=303)
        return render(request, "login.html", {"err": err, "left": max(-1, min(left, auth.LoginLimiter.MAX_FAILS))})

    limiter = auth.LoginLimiter()
    app.state.login_limiter = limiter

    def set_session(request: Request, resp, role: str) -> None:
        # По https (туннель Cloudflare) cookie помечается secure: браузер не отправит её по http.
        secure = request.url.scheme == "https" or tunnel.share_mode()
        resp.set_cookie(auth.COOKIE, auth.make_token(role, data_path), max_age=auth.max_age(role), httponly=True,
                        samesite="lax", secure=secure, path="/")

    @app.post("/login")
    async def login(request: Request, username: str = Form("", max_length=200), password: str = Form("", max_length=200)):
        ip = auth.client_ip(request)
        if limiter.blocked(ip):
            log.warning("Вход заблокирован после многих ошибок: %s", ip)
            return RedirectResponse("/login?err=2", status_code=303)
        role = auth.check_login(username, password)
        if not role:
            limiter.fail(ip)
            log.warning("Неверный логин или пароль с адреса %s (логин %r)", ip, (username or "")[:40])
            await asyncio.sleep(limiter.DELAY)  # замедляем подбор, не занимая потоки сервера
            if limiter.blocked(ip):
                log.warning("Адрес %s заблокирован на %d мин после %d неверных попыток", ip,
                            limiter.BLOCK // 60, limiter.MAX_FAILS)
                return RedirectResponse("/login?err=2", status_code=303)
            return RedirectResponse(f"/login?err=1&left={limiter.left(ip)}", status_code=303)
        limiter.success(ip)
        log.info("Вход: %s с адреса %s", "администратор" if role == "admin" else "зритель", ip)
        resp = RedirectResponse("/", status_code=303)
        set_session(request, resp, role)
        return resp

    @app.get("/logout")
    def logout():
        resp = RedirectResponse("/login" if auth.login_required() else "/", status_code=303)
        resp.delete_cookie(auth.COOKIE, path="/")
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

    SETTINGS_TABS = {"checks": "settings.html", "proxies": "settings_proxies.html", "sites": "settings_sites.html",
                     "access": "settings_access.html", "alerts": "settings_alerts.html"}

    def proxy_state(health: dict, pid: str) -> str:
        """Точка у прокси на странице «Прокси»: ok = недавно были настоящие ответы, warn = только сбои прокси, none = нет данных."""
        h = health.get(pid) or {}
        if not h.get("last"):
            return "none"
        if h.get("good") and h["good"] >= (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat(timespec="seconds"):
            return "ok"
        return "warn"

    def settings_ctx(request: Request, tab: str, saved: int = 0) -> dict:
        env_path = config_path.parent / ".env"
        raw, parse_err = settings_mod.load_raw(config_path, template_path)
        form = settings_mod.to_form(raw, settings_mod.read_env(env_path))
        problem = parse_err
        if not problem:
            try:
                manager.config()
            except ConfigError as e:
                problem = str(e)
        health = storage.proxy_health()
        for p in form["proxies"]:
            p["state"] = proxy_state(health, p["id"])
            p["last"] = (health.get(p["id"]) or {}).get("last") or ""
        countries = sorted(((k, v[1]) for k, v in COUNTRIES.items()), key=lambda x: x[1])
        ctx = {
            "tab": tab, "form": form, "problem": problem, "saved": saved, "countries": countries,
            "running": manager.running,
            "checks": checks_form(raw),
            "pairs": sum(len(s.get("proxies") or []) * (len((s.get("mirrors") or {}).get("main") or []) + len((s.get("mirrors") or {}).get("backup") or [])) * max(1, len(s.get("pages") or [1])) for s in raw.get("sites") or []),
            "traffic": storage.traffic((datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="seconds")),
        }
        if tab == "access":
            ctx.update({
                "phone_urls": [f"http://{ip}:{os.environ['SITE_CHECKER_PUBLIC_PORT']}" for ip in _lan_ips()] if os.environ.get("SITE_CHECKER_PUBLIC_PORT") else [],
                "access": {"admin_user": auth.admin_user(), "viewer_user": auth.viewer_user(),
                           "admin_set": bool(auth.admin_password()), "viewer_set": bool(auth.viewer_password()),
                           "admin_weak": bool(auth.admin_password()) and auth.weak_password(auth.admin_password(), auth.admin_user()),
                           "viewer_weak": bool(auth.viewer_password()) and auth.weak_password(auth.viewer_password(), auth.viewer_user())},
                "share": {"on": tunnel.share_mode(), "url": tunnel.public_url()},
            })
        if tab == "alerts":
            ctx["alerts"] = alerts_form(raw)
        ctx["access_warn"] = not auth.admin_password()
        return ctx

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request, saved: int = 0):
        return render(request, SETTINGS_TABS["checks"], settings_ctx(request, "checks", saved))

    @app.get("/settings/{tab}", response_class=HTMLResponse)
    def settings_tab(request: Request, tab: str, saved: int = 0):
        if tab not in SETTINGS_TABS or tab == "checks":
            return RedirectResponse("/settings", status_code=303)
        return render(request, SETTINGS_TABS[tab], settings_ctx(request, tab, saved))

    async def json_body(request: Request) -> dict:
        # Только настоящий JSON от страниц программы: обычная HTML-форма с чужого сайта так отправить не может.
        if "application/json" not in (request.headers.get("content-type") or "").lower():
            raise HTTPException(415, "application/json expected")
        if int(request.headers.get("content-length") or 0) > 2_000_000:
            raise HTTPException(413, "too large")
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "bad json")
        if not isinstance(body, dict):
            raise HTTPException(400, "bad json")
        return body

    @app.post("/api/pause")
    async def pause(request: Request):
        """Пауза или продолжение автопроверок (кнопка в шапке)."""
        body = await json_body(request)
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
        body = await json_body(request)
        errors = settings_mod.save(config_path, body, template_path)
        if errors:
            return JSONResponse({"ok": False, "errors": errors})
        resp = JSONResponse({"ok": True, "errors": []})
        if auth.login_required():
            # Администратор, который только что задал или сменил пароль, остаётся в системе.
            set_session(request, resp, "admin")
        return resp

    # ---------------- оповещения: Telegram и пуши (PWA) ----------------
    def push_on(cfg) -> bool:
        from . import webpush

        return bool(cfg.alerts.enabled and cfg.alerts.push.enabled and not cfg.demo and webpush.available())

    def alerts_form(raw: dict) -> dict:
        from . import telegram, webpush
        from .config import Alerts

        try:
            a = Alerts.model_validate(raw.get("alerts") or {})
        except Exception:  # noqa: BLE001
            a = Alerts()
        return {**a.model_dump(), "token_set": bool(telegram.token()), "token_tail": telegram.tail(), "push_lib": webpush.available(),
                "subs": storage.count_push_subs(), "log": storage.alert_log(10)}

    @app.post("/api/alerts")
    async def alerts_save(request: Request):
        """Сохранить раздел «Оповещения»: config.yaml (alerts:) и токен бота в .env."""
        from . import telegram
        from .config import Alerts

        body = await json_body(request)
        raw, err = settings_mod.load_raw(config_path)
        if err:
            return JSONResponse({"ok": False, "errors": [err]})
        old = raw.get("alerts") or {}
        tg, push = body.get("telegram") or {}, body.get("push") or {}
        new = {
            "enabled": bool(body.get("enabled")),
            "confirm_checks": body.get("confirm_checks", old.get("confirm_checks", 2)),
            "partial": bool(body.get("partial")), "backup_mirrors": bool(body.get("backup_mirrors")),
            "recovery": bool(body.get("recovery")), "lang": i18n.norm(body.get("lang") or "ru"),
            "link": str(body.get("link") or "").strip(),
            "telegram": {"enabled": bool(tg.get("enabled")), "chat_id": str(tg.get("chat_id") or "").strip(),
                         "proxy": str(tg.get("proxy") or (old.get("telegram") or {}).get("proxy") or "").strip(),
                         "bot_name": str((old.get("telegram") or {}).get("bot_name") or "")},
            "push": {"enabled": bool(push.get("enabled")), "subject": str(push.get("subject") or "").strip(),
                     "admin_proxy_warnings": bool(push.get("admin_proxy_warnings"))},
        }
        if new["link"] and not new["link"].startswith(("https://", "http://")):
            return JSONResponse({"ok": False, "errors": ["Ссылка на дашборд должна начинаться с https:// / Link must start with https://"]})
        if not new["push"]["subject"] and request.url.scheme == "https" and request.url.hostname not in ("localhost", "127.0.0.1"):
            if not tunnel.public_url():  # у временной ссылки Cloudflare адрес меняется, её не запоминаем
                new["push"]["subject"] = f"https://{request.url.netloc}"
        try:
            Alerts.model_validate(new)
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"ok": False, "errors": [f"Оповещения: {e}"]})
        token = str(tg.get("token") or "").strip()
        warn = ""
        if token:
            if not telegram.valid_shape(token):
                return JSONResponse({"ok": False, "errors": ["Токен бота выглядит неверно: нужен вид 123456789:AA… от @BotFather / "
                                                             "Bot token looks wrong: it should look like 123456789:AA… from @BotFather"]})
            # Сразу спрашиваем у Telegram, чей это токен: неверный не сохраняем, а имя бота показываем на странице.
            try:
                new["telegram"]["bot_name"] = await asyncio.to_thread(telegram.bot_name, token, new["telegram"]["proxy"], 8)
            except telegram.TelegramAuthError as e:
                return JSONResponse({"ok": False, "errors": [f"Telegram не принял токен: {e}"]})
            except telegram.TelegramError as e:
                new["telegram"]["bot_name"] = ""
                warn = f"Токен сохранён, но проверить его не удалось: {e}"
            settings_mod.write_env(config_path.parent / ".env", {telegram.ENV: token})
        if new["telegram"]["enabled"] and not (telegram.token() and new["telegram"]["chat_id"]):
            return JSONResponse({"ok": False, "errors": ["Для Telegram нужны токен бота и ID канала / Telegram needs a bot token and a channel ID"]})
        raw["alerts"] = new
        settings_mod._write_config(config_path, raw)
        return {"ok": True, "errors": [], "warning": warn, "bot": new["telegram"]["bot_name"]}

    @app.post("/api/alerts/telegram-token-clear")
    async def alerts_token_clear(request: Request):
        """Убрать токен бота из .env (например, бота сменили). Отправка в Telegram при этом выключается."""
        from . import telegram

        await json_body(request)
        settings_mod.write_env(config_path.parent / ".env", {telegram.ENV: ""})
        raw, err = settings_mod.load_raw(config_path)
        if not err and raw.get("alerts"):
            tg = dict((raw["alerts"].get("telegram") or {}))
            tg.update({"enabled": False, "bot_name": ""})
            raw["alerts"]["telegram"] = tg
            settings_mod._write_config(config_path, raw)
        return {"ok": True}

    @app.post("/api/alerts/test")
    async def alerts_test(request: Request):
        """Тестовое сообщение в выбранный канал (по сохранённым настройкам или по введённым сейчас)."""
        from . import alerts as alerts_mod, telegram, webpush

        body = await json_body(request)
        cfg = manager.config()
        msgs = alerts_mod.test_message(cfg)
        if body.get("channel") == "telegram":
            tok = str(body.get("token") or "").strip() or telegram.token()
            chat = str(body.get("chat_id") or "").strip() or cfg.alerts.telegram.chat_id
            try:
                await asyncio.to_thread(telegram.send, chat, alerts_mod.telegram_text(msgs, cfg), tok, cfg.alerts.telegram.proxy)
                name = await asyncio.to_thread(telegram.bot_name, tok, cfg.alerts.telegram.proxy)
            except telegram.TelegramError as e:
                return {"ok": False, "error": str(e)}
            storage.add_alert_log("test", msgs[0]["title"], "telegram: ok")
            return {"ok": True, "info": name}
        if not webpush.available():
            return {"ok": False, "error": "нет библиотеки cryptography: pip install cryptography"}
        only_me = str(body.get("endpoint") or "")
        subs = [x for x in storage.push_subs() if not only_me or x["endpoint"] == only_me]
        if not subs:
            return {"ok": False, "error": "нет подписок: нажмите колокольчик на карте и разрешите уведомления"}
        ok, fail = await asyncio.to_thread(alerts_mod.push_all, cfg, storage, msgs, None, subs)
        storage.add_alert_log("test", msgs[0]["title"], f"push: {ok} ok, {fail} ошибок")
        return {"ok": ok > 0, "info": f"{ok}/{ok + fail}", "error": "" if ok else "пуш-сервис не принял сообщение"}

    @app.post("/api/alerts/telegram-chats")
    async def alerts_chats(request: Request):
        """Найти ID канала: каналы и группы, куда недавно добавили бота."""
        from . import telegram

        body = await json_body(request)
        tok = str(body.get("token") or "").strip() or telegram.token()
        try:
            cfg = manager.config()
            proxy = cfg.alerts.telegram.proxy
        except ConfigError:
            proxy = ""
        try:
            chats = await asyncio.to_thread(telegram.find_chats, tok, proxy)
        except telegram.TelegramError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "chats": chats}

    @app.get("/api/push/key")
    def push_key():
        from . import webpush

        cfg = manager.config()
        if not push_on(cfg):
            return JSONResponse({"error": "push is off"}, status_code=404)
        return {"key": webpush.public_key(storage.data_dir)}

    @app.post("/api/push/subscribe")
    async def push_subscribe(request: Request):
        from . import webpush

        body = await json_body(request)
        if not push_on(manager.config()):
            return JSONResponse({"error": "push is off"}, status_code=404)
        sub = body.get("subscription") or {}
        keys = sub.get("keys") or {}
        endpoint, p256dh, auth_key = str(sub.get("endpoint") or ""), str(keys.get("p256dh") or ""), str(keys.get("auth") or "")
        if not webpush.allowed_endpoint(endpoint) or not (40 <= len(p256dh) <= 120) or not (10 <= len(auth_key) <= 60):
            return JSONResponse({"error": "bad subscription"}, status_code=400)
        if sum(storage.count_push_subs().values()) >= 500:
            return JSONResponse({"error": "too many subscriptions"}, status_code=429)
        storage.add_push_sub(endpoint, p256dh, auth_key, request.state.role, request.state.lang,
                             request.headers.get("user-agent") or "")
        return {"ok": True}

    @app.post("/api/push/unsubscribe")
    async def push_unsubscribe(request: Request):
        body = await json_body(request)
        storage.remove_push_sub(str(body.get("endpoint") or ""))
        return {"ok": True}

    @app.get("/manifest.webmanifest")
    def manifest():
        """Описание приложения: на телефоне «Установить» / «На экран Домой» открывает карту как отдельное приложение."""
        data = {
            "name": "BraveRave", "short_name": "BraveRave", "start_url": "/", "scope": "/", "display": "standalone",
            "background_color": "#0b0e14", "theme_color": "#0b0e14",
            "description": "Site availability by region",
            "icons": [{"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png"},
                      {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png"},
                      {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}],
        }
        return Response(json.dumps(data), media_type="application/manifest+json")

    @app.get("/sw.js")
    def service_worker():
        return FileResponse(Path(__file__).parent / "static" / "sw.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})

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
        return render(request, "map.html", {**common(cfg, tz), "js_l": i18n.table(request.state.lang),
                                            "push_on": push_on(cfg)})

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
        return scrub(snap, proxy_secrets(cfg))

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
        return RedirectResponse(auth.safe_back(request), status_code=303)

    @app.post("/run")
    def run_now(request: Request):
        manager.start("manual")
        return RedirectResponse(auth.safe_back(request), status_code=303)

    @app.get("/result/{rid}", response_class=HTMLResponse)
    def result(request: Request, rid: int):
        r = storage.result(rid)
        if not r:
            raise HTTPException(404)
        cfg = manager.config()
        tz = ZoneInfo(cfg.schedule.timezone)
        details = scrub(json.loads(r["details"]), proxy_secrets(cfg))
        r = scrub(dict(r), proxy_secrets(cfg))
        hist = storage.history(r["site_id"], r["mirror"], r["page"], r["proxy_id"])
        return render(
            request,
            "result.html",
            {"r": r, "d": details, "hist": hist, "css": STATUS_CSS, "ru": STATUS_RU, "t": lambda ts: t_html(ts, tz)},
        )

    @app.get("/shot/{path:path}")
    def shot(path: str):
        # Отдаём только картинки из папки скриншотов: база, журнал и ключ сессий рядом, их не показываем.
        base = storage.screens_dir.resolve()
        rel = path[len("screenshots/"):] if path.startswith("screenshots/") else path
        f = (base / rel).resolve()
        if base not in f.parents or not f.is_file() or f.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
            raise HTTPException(404)
        return FileResponse(f, headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/export.csv")
    def export(run: int | None = None):
        rows = storage.run_results(run) if run else list(storage.effective_latest().values())
        name = f"site_checker_run_{run}.csv" if run else "site_checker_latest.csv"
        return Response(
            mask(to_csv(rows), proxy_secrets(manager.config())), media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    @app.get("/api/latest")
    def api_latest():
        """Для будущего Telegram-бота и интеграций."""
        return scrub([
            {k: r[k] for k in ("id", "ts", "site_id", "mirror", "mirror_role", "page", "url", "proxy_id",
                               "proxy_country", "proxy_city", "status", "reasons", "http_status")}
            for r in storage.effective_latest().values()
        ], proxy_secrets(manager.config()))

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
