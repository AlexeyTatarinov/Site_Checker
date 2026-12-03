"""Читает один канал Slack и превращает сообщения о доменах в ПРЕДЛОЖЕНИЯ на странице «Домены».

Только чтение: conversations.history раз в poll_interval_s секунд. Подходит и бот-токен (xoxb-…,
бот должен быть добавлен в канал), и личный токен (xoxp-…). Не нужен открытый наружу адрес,
работает и с домашнего компьютера, и с VPS. Ничего не пишет в Slack и ничего не применяет сам.

Токен берётся из .env (SLACK_TOKEN). Позиция чтения хранится в базе (kv), после перезапуска
сообщения не теряются и не разбираются второй раз.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timezone

import httpx

from .mirror_changes import ingest

log = logging.getLogger(__name__)
API = "https://slack.com/api/"
TOKEN_ENV = "SLACK_TOKEN"

# Понятные объяснения частых ошибок Slack API.
ERRORS = {
    "not_in_channel": "бот не добавлен в канал: в канале напишите /invite @BraveRave",
    "channel_not_found": "канал не найден: проверьте ID канала, а для закрытого канала добавьте боту groups:history",
    "invalid_auth": "токен неверный или отозван: вставьте новый",
    "not_authed": "токен не задан",
    "token_revoked": "токен отозван (приложение удалили или переустановили): вставьте новый",
    "account_inactive": "токен отключён: приложение удалено из воркспейса",
    "missing_scope": "у приложения нет права на чтение истории: добавьте channels:history (и groups:history) и переустановите",
    "ratelimited": "Slack просит реже: увеличьте интервал опроса",
}


class SlackError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(ERRORS.get(code, code))


def token() -> str:
    return (os.environ.get(TOKEN_ENV) or "").strip()


def _call(client: httpx.Client, method: str, tok: str, params: dict) -> dict:
    for _ in range(3):
        r = client.get(API + method, params=params, headers={"Authorization": f"Bearer {tok}"})
        if r.status_code == 429:
            time.sleep(min(int(r.headers.get("Retry-After", "5")), 30))
            continue
        data = r.json()
        if not data.get("ok"):
            raise SlackError(data.get("error", f"HTTP {r.status_code}"))
        return data
    raise SlackError("ratelimited")


def fetch_since(tok: str, channel: str, oldest: str, client: httpx.Client | None = None) -> list[dict]:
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
            data = _call(client, "conversations.history", tok, params)
            out.extend(data.get("messages", []))
            cursor = (data.get("response_metadata") or {}).get("next_cursor")
            if not (data.get("has_more") and cursor) or len(out) > 2000:
                break
    finally:
        if own:
            client.close()
    out = [m for m in out if float(m["ts"]) > float(oldest)]
    return sorted(out, key=lambda m: float(m["ts"]))


def test_connection(tok: str, channel: str, client: httpx.Client | None = None) -> str:
    """Кнопка «Проверить подключение»: читает одно последнее сообщение. Возвращает описание или бросает SlackError."""
    own = client is None
    client = client or httpx.Client(timeout=20)
    try:
        who = _call(client, "auth.test", tok, {})
        data = _call(client, "conversations.history", tok, {"channel": channel, "limit": 1})
    finally:
        if own:
            client.close()
    n = len(data.get("messages", []))
    return f"{who.get('team', '')} · {who.get('user', '')} · канал читается ({'есть сообщения' if n else 'пока пусто'})"


def _link(channel: str, ts: str) -> str:
    return f"https://slack.com/archives/{channel}/p{ts.replace('.', '')}"


def poll_once(manager, client: httpx.Client | None = None) -> int:
    """Один опрос канала. Возвращает, сколько сообщений разобрано."""
    sl = manager.config().slack
    tok = token()
    if not sl.enabled or not sl.channel or not tok:
        return 0
    storage = manager.storage
    key = f"slack_last_ts:{sl.channel}"
    oldest = storage.kv_get(key)
    if oldest is None:
        oldest = f"{time.time() - sl.backfill_hours * 3600:.6f}"
        storage.kv_set(key, oldest)
    n = 0
    for m in fetch_since(tok, sl.channel, oldest, client):
        if _handle(manager, sl, m):
            n += 1
        storage.kv_set(key, m["ts"])
    return n


def _handle(manager, sl, m: dict) -> bool:
    if m.get("subtype") and m["subtype"] not in ("bot_message", "thread_broadcast"):
        return False  # вход в канал, смена темы, правка и т.п.
    if sl.only_users and m.get("user") not in sl.only_users:
        return False
    text = m.get("text") or ""
    for f in m.get("files") or []:  # выгрузку иногда кладут сниппетом
        text += "\n" + (f.get("preview") or "")
    if not text.strip():
        return False
    ts = datetime.fromtimestamp(float(m["ts"]), timezone.utc).isoformat(timespec="seconds")
    res = ingest(manager.config(), manager.storage, text, "slack", m["ts"],
                 m.get("user") or m.get("username"), ts, _link(sl.channel, m["ts"]))
    for p in res:
        log.info("Slack: предложение %s %s → %s%s", p.action, p.old_url or "", p.new_url or "",
                 f" (не понял: {p.problem})" if p.problem else "")
    return True


class SlackWatcher(threading.Thread):
    def __init__(self, manager):
        super().__init__(daemon=True)
        self.manager = manager
        self._stop = threading.Event()
        self._kick = threading.Event()
        self.last_error: str | None = None
        self.last_poll: datetime | None = None

    def stop(self) -> None:
        self._stop.set()
        self._kick.set()

    def kick(self) -> None:
        """Прочитать канал сейчас (после сохранения настроек)."""
        self._kick.set()

    def run(self) -> None:
        while not self._stop.is_set():
            interval = 60
            try:
                sl = self.manager.config().slack
                interval = sl.poll_interval_s
                if sl.enabled and sl.channel and token():
                    poll_once(self.manager)
                    self.last_poll = datetime.now(timezone.utc)
                    self.last_error = None
            except Exception as e:  # noqa: BLE001
                self.last_error = str(e) if isinstance(e, SlackError) else f"{type(e).__name__}: {e}"
                log.warning("Slack: %s", self.last_error)
            self._kick.wait(interval)
            self._kick.clear()
