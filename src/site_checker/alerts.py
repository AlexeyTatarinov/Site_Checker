"""Оповещения о падении и восстановлении зеркал: канал Telegram и пуши в приложение (PWA).

Правила (чтобы руководство не получало ложных тревог):
  * Смотрим ровно на то, что показывает карта (Storage.effective_latest), каждую новую проверку учитываем один раз.
  * Сбой прокси («не ясно», «проблема с прокси», пометка о сбое прокси) не считается ни падением, ни
    восстановлением: такая проверка просто пропускается. Красное только при работающем прокси.
  * О падении сообщаем, когда confirm_checks подтверждённых проверок подряд показали «недоступен»
    (каждая быстрая проверка сама уже перепроверена ещё двумя IP и контрольным запросом).
  * О восстановлении — после первой подтверждённой удачной проверки, и только если о падении сообщали.
  * Старые результаты (старше STALE_H часов) не учитываем: после долгого простоя программы не шлём старьё.
По умолчанию оповещения выключены (alerts.enabled: false), и тогда этот модуль ничего не делает.
"""

from __future__ import annotations

import html
import logging
import threading
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .config import Config
from .geo import country_info
from .storage import Storage

log = logging.getLogger("site_checker")
STALE_H = 2
_send_lock = threading.Lock()

BAD = {"Inaccessible"}
WARN = {"Partially Accessible", "Captcha / Anti-bot"}

# Тексты сообщений. Язык выбирается в настройках оповещений (не зависит от языка интерфейса).
M = {
    "down": {"ru": "🔴 {site}: {host} не открывается", "en": "🔴 {site}: {host} is down",
             "uk": "🔴 {site}: {host} не відкривається"},
    "warn": {"ru": "🟠 {site}: {host} открывается частично", "en": "🟠 {site}: {host} opens only partially",
             "uk": "🟠 {site}: {host} відкривається частково"},
    "up": {"ru": "🟢 {site}: {host} снова открывается", "en": "🟢 {site}: {host} is back up",
           "uk": "🟢 {site}: {host} знову відкривається"},
    "backup": {"ru": "запасное зеркало", "en": "backup mirror", "uk": "запасне дзеркало"},
    "since": {"ru": "с {t}", "en": "since {t}", "uk": "з {t}"},
    "was_down": {"ru": "не работало {d}", "en": "was down for {d}", "uk": "не працювало {d}"},
    "reason": {"ru": "Причина", "en": "Reason", "uk": "Причина"},
    "open": {"ru": "Открыть карту", "en": "Open the map", "uk": "Відкрити мапу"},
    "many": {"ru": "BraveRave: изменений {n}", "en": "BraveRave: {n} changes", "uk": "BraveRave: змін {n}"},
    "test": {"ru": "✅ BraveRave: тестовое сообщение. Оповещения о зеркалах будут приходить сюда.",
             "en": "✅ BraveRave: test message. Mirror alerts will arrive here.",
             "uk": "✅ BraveRave: тестове повідомлення. Сповіщення про дзеркала надходитимуть сюди."},
    "h": {"ru": "ч", "en": "h", "uk": "год"},
    "m": {"ru": "мин", "en": "min", "uk": "хв"},
}

COUNTRY_EN = {
    "IN": "India", "AR": "Argentina", "BR": "Brazil", "CL": "Chile", "MX": "Mexico", "CO": "Colombia",
    "PE": "Peru", "EC": "Ecuador", "VE": "Venezuela", "UY": "Uruguay", "PY": "Paraguay", "BO": "Bolivia",
    "PK": "Pakistan", "BD": "Bangladesh", "LK": "Sri Lanka", "NP": "Nepal", "RU": "Russia", "UA": "Ukraine",
}
COUNTRY_UK = {"IN": "Індія", "AR": "Аргентина", "BR": "Бразилія", "CL": "Чилі", "MX": "Мексика", "CO": "Колумбія",
              "PE": "Перу", "EC": "Еквадор"}


def t(key: str, lang: str, **kw) -> str:
    d = M[key]
    return d.get(lang, d["ru"]).format(**kw)


def country_name(code: str, lang: str) -> str:
    code = (code or "").upper()
    if lang == "en":
        return COUNTRY_EN.get(code) or code
    if lang == "uk" and code in COUNTRY_UK:
        return COUNTRY_UK[code]
    return country_info(code)[1] or code


def _host(url: str) -> str:
    from urllib.parse import urlsplit

    h = urlsplit(url).netloc or url
    return h[4:] if h.startswith("www.") else h


def _dur(seconds: float, lang: str) -> str:
    mins = max(1, int(seconds // 60))
    h, m = divmod(mins, 60)
    return (f"{h} {t('h', lang)} " if h else "") + (f"{m} {t('m', lang)}" if m or not h else "")


# --- подсчёт падений и восстановлений ---
def evaluate(cfg: Config, storage: Storage, now: datetime | None = None) -> list[dict]:
    """Сравнивает свежие результаты с запомненным состоянием и возвращает события down/warn/up.
    Состояние пар сохраняется в базе, так что перезапуск программы не повторяет старые оповещения."""
    a = cfg.alerts
    now = now or datetime.now(timezone.utc)
    eff = storage.effective_latest()
    known = storage.alert_pairs()
    changed, events = [], []
    for job in cfg.jobs():
        if job.mirror_role == "backup" and not a.backup_mirrors:
            continue
        r = eff.get(job.key)
        if not r or r.get("_proxy_note") or r["status"] == "Inconclusive":
            continue  # нет данных или сейчас сбоит прокси: ничего не меняем
        key = "|".join(job.key)
        st = known.get(key) or {"key": key, "last_rid": None, "bad_streak": 0, "bad_since": None, "alerted": 0,
                                "state": None, "reason": ""}
        if st["last_rid"] == r["id"]:
            continue  # эту проверку уже учли
        st = dict(st, last_rid=r["id"])
        try:
            age = now - datetime.fromisoformat(r["ts"])
        except ValueError:
            age = timedelta(0)
        if age > timedelta(hours=STALE_H):
            changed.append(st)
            continue
        status = r["status"]
        bad = status in BAD or (a.partial and status in WARN)
        if bad:
            st["bad_streak"] = int(st["bad_streak"] or 0) + 1
            st["bad_since"] = st["bad_since"] or r["ts"]
            st["reason"] = (r.get("reasons") or "")[:300]
            state = "down" if status in BAD else "warn"
            if not st["alerted"] and st["bad_streak"] >= a.confirm_checks:
                st["alerted"] = 1
                events.append(_event(state, job, r, st))
            st["state"] = state
        elif status == "Accessible":
            if st["alerted"] and a.recovery:
                events.append(_event("up", job, r, st))
            st.update(bad_streak=0, bad_since=None, alerted=0, state="ok", reason="")
        # «частично» при выключенном partial: серию не прерываем и не продолжаем
        changed.append(st)
    storage.save_alert_pairs(changed)
    return events


def _event(kind: str, job, r: dict, st: dict) -> dict:
    return {
        "kind": kind, "site": job.site.label, "site_id": job.site.id, "mirror": job.mirror, "host": _host(job.mirror),
        "role": job.mirror_role, "page": job.page.label if len(job.site.pages) > 1 else "",
        "country": job.proxy.country.upper(), "isp": job.proxy.isp or job.proxy.city or job.proxy.id,
        "since": st.get("bad_since"), "ts": r["ts"], "reason": st.get("reason") or r.get("reasons") or "",
    }


# --- текст сообщений ---
def compose(events: list[dict], cfg: Config, lang: str | None = None) -> list[dict]:
    """События одного круга проверок → сообщения: одно на зеркало и тип, страны и провайдеры списком."""
    lang = lang or cfg.alerts.lang
    tz = ZoneInfo(cfg.schedule.timezone)
    tzname = datetime.now(tz).strftime("%Z") or cfg.schedule.timezone
    groups: dict[tuple, list[dict]] = {}
    for e in events:
        groups.setdefault((e["kind"], e["site_id"], e["mirror"], e["page"]), []).append(e)
    order = {"down": 0, "warn": 1, "up": 2}
    out = []
    for (kind, _sid, _mirror, page), evs in sorted(groups.items(), key=lambda kv: (order[kv[0][0]], kv[0][1])):
        e0 = evs[0]
        title = t(kind, lang, site=e0["site"], host=e0["host"] + (f" {page}" if page else ""))
        lines = []
        if e0["role"] == "backup":
            title += f" ({t('backup', lang)})"
        by_country: dict[str, list[str]] = {}
        for e in evs:
            by_country.setdefault(e["country"], [])
            if e["isp"] not in by_country[e["country"]]:
                by_country[e["country"]].append(e["isp"])
        for c, isps in by_country.items():
            lines.append(f"{country_name(c, lang)}: {', '.join(isps)}")
        if kind == "up":
            starts = [datetime.fromisoformat(e["since"]) for e in evs if e.get("since")]
            if starts:
                lines.append(t("was_down", lang, d=_dur((datetime.fromisoformat(e0["ts"]) - min(starts)).total_seconds(), lang)))
        else:
            since = min((e["since"] or e["ts"]) for e in evs)
            lines.append(t("since", lang, t=datetime.fromisoformat(since).astimezone(tz).strftime("%d.%m %H:%M") + f" {tzname}"))
            if e0["reason"]:
                lines.append(f"{t('reason', lang)}: {e0['reason'][:200]}")
        out.append({"kind": kind, "title": title, "lines": lines, "tag": f"{e0['site_id']}|{e0['host']}"})
    return out


def telegram_text(msgs: list[dict], cfg: Config) -> str:
    blocks = []
    for m in msgs:
        blocks.append("<b>" + html.escape(m["title"]) + "</b>\n" + "\n".join(html.escape(x) for x in m["lines"]))
    text = "\n\n".join(blocks)
    if cfg.alerts.link:
        text += f'\n\n<a href="{html.escape(cfg.alerts.link, quote=True)}">{html.escape(t("open", cfg.alerts.lang))}</a>'
    return text


def push_message(msgs: list[dict], lang: str) -> tuple[str, str, str]:
    if len(msgs) == 1:
        return msgs[0]["title"], "\n".join(msgs[0]["lines"]), msgs[0]["tag"]
    return t("many", lang, n=len(msgs)), "\n".join(m["title"] for m in msgs), "braverave-many"


# --- доставка ---
def deliver(cfg: Config, storage: Storage, msgs: list[dict], kind: str, admin_only: bool = False) -> str:
    """Отправляет в включённые каналы. Возвращает краткий итог для журнала. Ошибки канала не роняют проверки."""
    from . import telegram, webpush

    a = cfg.alerts
    plain = "\n\n".join(m["title"] + "\n" + "\n".join(m["lines"]) for m in msgs)
    log_id = storage.add_alert_log(kind, plain, "…")
    res = []
    if a.telegram.enabled and not admin_only:
        try:
            telegram.send(a.telegram.chat_id, telegram_text(msgs, cfg), proxy=a.telegram.proxy)
            res.append("telegram: ok")
        except Exception as e:  # noqa: BLE001
            res.append(f"telegram: {e}")
            log.error("Оповещение в Telegram не ушло: %s", e)
    if a.push.enabled and webpush.available():
        ok, fail = push_all(cfg, storage, msgs, role="admin" if admin_only else None)
        res.append(f"push: {ok} ok" + (f", {fail} ошибок" if fail else ""))
    summary = "; ".join(res) or "нет включённых каналов"
    storage.set_alert_channels(log_id, summary)
    log.warning("ОПОВЕЩЕНИЕ (%s): %s → %s", kind, plain.replace("\n", " | "), summary)
    return summary


def push_all(cfg: Config, storage: Storage, msgs: list[dict], role: str | None = None,
             subs: list[dict] | None = None) -> tuple[int, int]:
    from . import webpush

    ok = fail = 0
    for sub in subs if subs is not None else storage.push_subs(role):
        lang = sub.get("lang") or cfg.alerts.lang
        title, body, tag = push_message(compose_cache(msgs, lang, cfg), lang)
        try:
            code = webpush.send(sub, webpush.payload(title, body, "/", tag), storage.data_dir, push_subject(cfg))
        except Exception as e:  # noqa: BLE001
            log.error("Пуш не ушёл: %s", e)
            fail += 1
            continue
        if code in (404, 410):
            storage.remove_push_sub(sub["endpoint"])  # человек отписался или удалил приложение
        elif code >= 300:
            fail += 1
            log.error("Пуш-сервис ответил %s", code)
        else:
            ok += 1
    return ok, fail


def compose_cache(msgs: list[dict], lang: str, cfg: Config) -> list[dict]:
    """Сообщения уже собраны на языке оповещений; если у подписчика другой язык, пересобираем из событий."""
    events = [e for m in msgs for e in m.get("_events", [])]
    if not events or lang == cfg.alerts.lang:
        return msgs
    return compose(events, cfg, lang)


def push_subject(cfg: Config) -> str:
    s = (cfg.alerts.push.subject or "").strip()
    if s.startswith(("https://", "mailto:")):
        return s
    if cfg.alerts.link.startswith("https://"):
        from urllib.parse import urlsplit

        u = urlsplit(cfg.alerts.link)
        return f"https://{u.netloc}"
    return "mailto:braverave@example.com"


def process(cfg: Config, storage: Storage, background: bool = True) -> list[dict]:
    """Вызывается после каждого круга проверок. Если оповещения выключены или демо, ничего не делает."""
    if cfg.demo or not cfg.alerts.enabled:
        return []
    with _send_lock:
        events = evaluate(cfg, storage)
    if not events:
        return []
    msgs = compose(events, cfg)
    for m in msgs:  # исходные события, чтобы пересобрать текст на языке подписчика пуша
        m["_events"] = [e for e in events if f"{e['site_id']}|{e['host']}" == m["tag"]]
    kind = "down" if any(m["kind"] != "up" for m in msgs) else "up"
    if background:
        threading.Thread(target=deliver, args=(cfg, storage, msgs, kind), daemon=True).start()
    else:
        deliver(cfg, storage, msgs, kind)
    return events


def admin_warning(cfg: Config, storage: Storage, text: str) -> None:
    """Предупреждение о прокси: только администраторам в пуш (если включено). В Telegram-канал не идёт никогда."""
    if cfg.demo or not cfg.alerts.enabled or not cfg.alerts.push.enabled or not cfg.alerts.push.admin_proxy_warnings:
        return
    msgs = [{"kind": "proxy", "title": "BraveRave: прокси", "lines": [text], "tag": "braverave-proxy"}]
    threading.Thread(target=deliver, args=(cfg, storage, msgs, "proxy", True), daemon=True).start()


def test_message(cfg: Config) -> list[dict]:
    return [{"kind": "test", "title": t("test", cfg.alerts.lang), "lines": [], "tag": "braverave-test"}]
