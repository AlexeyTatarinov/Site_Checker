"""Отправка сообщений в канал или группу Telegram через бота (Bot API, бесплатно).

Токен бота лежит только в .env (TELEGRAM_BOT_TOKEN): на страницы, в журнал и в config.yaml он не попадает.
"""

from __future__ import annotations

import logging
import os

import httpx

log = logging.getLogger("site_checker")
ENV = "TELEGRAM_BOT_TOKEN"
API = "https://api.telegram.org"
MAX_LEN = 4000  # у Telegram предел 4096 символов на сообщение

# httpx пишет адрес каждого запроса в журнал на уровне INFO, а в адресе Bot API есть токен.
logging.getLogger("httpx").setLevel(logging.WARNING)


class TelegramError(Exception):
    pass


class TelegramAuthError(TelegramError):
    """Telegram ответил 401: токен неверный или бот удалён."""


def token() -> str:
    return (os.environ.get(ENV) or "").strip()


def _clean(text: str, tok: str) -> str:
    return text.replace(tok, "***") if tok else text


def _call(method: str, tok: str, payload: dict | None = None, proxy: str = "", timeout: float = 15) -> dict:
    if not tok:
        raise TelegramError("не задан токен бота")
    try:
        with httpx.Client(proxy=proxy or None, timeout=timeout) as c:
            r = c.post(f"{API}/bot{tok}/{method}", json=payload or {})
        data = r.json()
    except Exception as e:  # noqa: BLE001
        raise TelegramError(_clean(f"нет связи с api.telegram.org: {type(e).__name__}: {e}", tok)) from None
    if not data.get("ok"):
        desc = str(data.get("description") or f"HTTP {r.status_code}")
        hint = ""
        if r.status_code == 401:
            hint = " (токен неверный: возьмите его заново у @BotFather)"
        elif "chat not found" in desc:
            hint = " (бот не видит этот чат: добавьте его в канал администратором и проверьте ID)"
        elif "not enough rights" in desc or r.status_code == 403:
            hint = " (у бота нет права публиковать: сделайте его администратором канала)"
        raise (TelegramAuthError if r.status_code == 401 else TelegramError)(_clean(desc + hint, tok))
    return data.get("result") or {}


def split(text: str) -> list[str]:
    """Длинный текст режем по строкам на части до MAX_LEN."""
    parts, cur = [], ""
    for line in text.split("\n"):
        while len(line) > MAX_LEN:
            parts.append(line[:MAX_LEN])
            line = line[MAX_LEN:]
        if len(cur) + len(line) + 1 > MAX_LEN:
            parts.append(cur.rstrip("\n"))
            cur = ""
        cur += line + "\n"
    if cur.strip():
        parts.append(cur.rstrip("\n"))
    return parts


def send(chat_id: str, text_html: str, tok: str | None = None, proxy: str = "") -> None:
    tok = tok if tok is not None else token()
    chat_id = (chat_id or "").strip()
    if not chat_id:
        raise TelegramError("не указан ID канала")
    for part in split(text_html):
        _call("sendMessage", tok, {"chat_id": chat_id, "text": part, "parse_mode": "HTML",
                                   "disable_web_page_preview": True}, proxy)


def valid_shape(tok: str) -> bool:
    """Токен от @BotFather выглядит как 123456789:AA… (цифры, двоеточие, буквы/цифры/_/-)."""
    head, _, tail = (tok or "").partition(":")
    return head.isdigit() and 6 <= len(tail) <= 200 and all(c.isalnum() or c in "_-" for c in tail)


def tail(tok: str | None = None) -> str:
    """Последние 4 символа токена: по ним видно, какой токен сохранён, но сам токен не раскрывается."""
    tok = tok if tok is not None else token()
    return tok[-4:] if len(tok) >= 20 else ""


def bot_name(tok: str | None = None, proxy: str = "", timeout: float = 15) -> str:
    me = _call("getMe", tok if tok is not None else token(), proxy=proxy, timeout=timeout)
    return "@" + str(me.get("username") or "?")


def find_chats(tok: str | None = None, proxy: str = "") -> list[dict]:
    """Каналы и группы, куда недавно добавили бота или где он видел сообщения (по getUpdates)."""
    upd = _call("getUpdates", tok if tok is not None else token(),
                {"allowed_updates": ["my_chat_member", "channel_post", "message"]}, proxy)
    seen: dict[str, dict] = {}
    for u in upd if isinstance(upd, list) else []:
        for k in ("my_chat_member", "channel_post", "message", "edited_channel_post"):
            chat = (u.get(k) or {}).get("chat")
            if chat and chat.get("type") in ("channel", "group", "supergroup"):
                seen[str(chat["id"])] = {"id": str(chat["id"]), "title": chat.get("title") or "", "type": chat["type"]}
    return list(seen.values())
