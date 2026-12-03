"""Предупреждения администратору о том, что через какой-то прокси давно нет данных.

Сейчас: баннер на карте (только администратору) и запись в журнал.
Потом сюда же подключим личный Telegram администратора: send_admin() — единственное место отправки.
Зрителям и в общий чат эти предупреждения не идут никогда.
"""

from __future__ import annotations

import logging
from datetime import datetime

from .config import Config
from .storage import Storage

log = logging.getLogger("site_checker")
_sent: set[str] = set()  # о каком сбое уже предупредили (чтобы не повторять каждые 10 минут)

TIPS = [
    "баланс трафика в кабинете Evomi",
    "страницу статуса Evomi (нет ли сбоя у провайдера)",
    "убрать из строки прокси город (_city-…), оставить только страну: так больше свободных IP",
]


def proxy_alerts(cfg: Config, storage: Storage) -> list[dict]:
    """Прокси, через которые нет подтверждённых данных дольше порога. Длительность считаем по самим
    проверкам (от последнего удачного результата до последнего неудачного), поэтому пауза её не наращивает."""
    limit = cfg.schedule.proxy_alert_min
    if limit <= 0:
        return []
    health = storage.proxy_health()
    out = []
    for p in cfg.proxies:
        h = health.get(p.id)
        if not h or (h["good"] and h["good"] >= h["last"]):
            continue
        since = h["good"] or h["first"]
        minutes = int((datetime.fromisoformat(h["last"]) - datetime.fromisoformat(since)).total_seconds() // 60)
        if minutes < limit:
            continue
        out.append({"proxy": p.id, "label": p.label(), "country": p.country, "since_ts": since,
                    "last_ts": h["last"], "minutes": minutes, "reason": h["reason"], "never_ok": not h["good"]})
    return out


def send_admin(text: str, cfg: Config | None = None, storage: Storage | None = None) -> None:
    """Единая точка отправки администратору: журнал и, если включено в «Оповещениях», пуш только админам.
    В общий Telegram-канал (руководству) эти предупреждения не идут никогда."""
    log.warning("ПРЕДУПРЕЖДЕНИЕ АДМИНУ: %s", text)
    if cfg is not None and storage is not None:
        try:
            from .alerts import admin_warning

            admin_warning(cfg, storage, text)
        except Exception:  # noqa: BLE001
            log.exception("пуш администратору не ушёл")


def check_and_notify(cfg: Config, storage: Storage) -> list[dict]:
    alerts = proxy_alerts(cfg, storage)
    active = set()
    for a in alerts:
        key = f"{a['proxy']}|{a['since_ts']}"
        active.add(key)
        if key not in _sent:
            _sent.add(key)
            send_admin(f"через прокси {a['label']} нет данных уже {a['minutes']} мин. Причина: {a['reason']}. "
                       f"Проверьте: {'; '.join(TIPS)}.", cfg, storage)
    for key in list(_sent):
        if key not in active:
            _sent.discard(key)
            send_admin(f"прокси {key.split('|')[0]} снова работает", cfg, storage)
    return alerts
