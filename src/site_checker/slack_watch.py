"""Читает канал Slack и применяет замены зеркал из новых сообщений.

Работает опросом conversations.history раз в poll_interval_s секунд: это подходит и для
личного токена (xoxp-…), и для бота (xoxb-…), не требует открытого наружу адреса и
работает с локального компьютера. Позиция чтения хранится в базе (kv: slack_last_ts).
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone

import httpx

from .mirror_changes import ingest

log = logging.getLogger(__name__)
API = "https://slack.com/api/conversations.history"


class SlackError(RuntimeError):
    pass


def fetch_since(token: str, channel: str, oldest: str, client: httpx.Client | None = None) -> list[dict]:
    """Сообщения канала новее oldest (Slack ts), от старых к новым. Ответы в тредах не входят."""
    own = client is None
    client = client or httpx.Client(timeout=20)
    out: list[dict] = []
    cursor = None
    try:
        while True:
            params = {"channel": channel, "oldest": oldest, "limit": 200}
            if cursor:
                params["cursor"] = cursor
            r = client.get(API, params=params, headers={"Authorization": f"Bearer {token}"})
            if r.status_code == 429:
                time.sleep(int(r.headers.get("Retry-After", "5")))
                continue
            data = r.json()
            if not data.get("ok"):
                raise SlackError(data.get("error", f"HTTP {r.status_code}"))
            out.extend(data.get("messages", []))
            cursor = (data.get("response_metadata") or {}).get("next_cursor")
            if not (data.get("has_more") and cursor):
                break
    finally:
        if own:
            client.close()
    out = [m for m in out if float(m["ts"]) > float(oldest)]
    return sorted(out, key=lambda m: float(m["ts"]))


def poll_once(manager, client: httpx.Client | None = None) -> int:
    """Один опрос канала. Возвращает, сколько сообщений обработано."""
    cfg = manager.config()
    sl = cfg.slack
    if not sl or not sl.enabled:
        return 0
    storage = manager.storage
    key = f"slack_last_ts:{sl.channel}"
    oldest = storage.kv_get(key)
    if oldest is None:
        oldest = f"{time.time() - sl.backfill_hours * 3600:.6f}"
        storage.kv_set(key, oldest)
    msgs = fetch_since(sl.token, sl.channel, oldest, client)
    n = 0
    for m in msgs:
        if _handle(manager, sl, m):
            n += 1
        storage.kv_set(key, m["ts"])
    return n


def _handle(manager, sl, m: dict) -> bool:
    if m.get("subtype") and m["subtype"] not in ("bot_message", "thread_broadcast"):
        return False  # вход/выход из канала, смена темы и т.п.
    if sl.only_users and m.get("user") not in sl.only_users:
        return False
    text = m.get("text") or ""
    ts = datetime.fromtimestamp(float(m["ts"]), timezone.utc).isoformat(timespec="seconds")
    # Конфиг читаем заново: предыдущее сообщение могло уже что-то заменить.
    res = ingest(manager.config(), manager.storage, text, "slack", m["ts"], m.get("user") or m.get("username"), ts)
    for r in res:
        if r.ok:
            log.info("Slack: %s → %s (%s)", r.old_url, r.new_url, r.site_id)
        else:
            log.warning("Slack: не применил «%s → %s»: %s", r.old_token, r.new_token, r.problem)
    return True


class SlackWatcher(threading.Thread):
    def __init__(self, manager):
        super().__init__(daemon=True)
        self.manager = manager
        self._stop = threading.Event()
        self.last_error: str | None = None
        self.last_poll: datetime | None = None

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        while not self._stop.is_set():
            interval = 60
            try:
                sl = self.manager.config().slack
                if sl and sl.enabled:
                    interval = max(sl.poll_interval_s, 10)
                    poll_once(self.manager)
                    self.last_poll = datetime.now(timezone.utc)
                    self.last_error = None
            except Exception as e:  # noqa: BLE001
                self.last_error = f"{type(e).__name__}: {e}"
                log.warning("Slack: %s", self.last_error)
            self._stop.wait(interval)
