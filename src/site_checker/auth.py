"""Вход на дашборд: администратор (всё) и зритель (только карта).

Логины и пароли лежат в .env:
    ADMIN_USER / ADMIN_PASSWORD     — может всё: настройки, проверки, таблица, история
    VIEWER_USER / VIEWER_PASSWORD   — видит только карту; один логин можно раздать многим людям
Если ADMIN_PASSWORD не задан (старое имя DASHBOARD_PASSWORD тоже подходит), вход не спрашивается и
все считаются администратором. Так удобно на своём компьютере, но не для показа другим.

Сессия хранится в подписанной cookie (HMAC), поэтому одновременных входов под одним логином
может быть сколько угодно, сервер ничего не запоминает.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time
from pathlib import Path

COOKIE = "br_session"
MAX_AGE = 30 * 24 * 3600  # 30 дней


def admin_user() -> str:
    return os.environ.get("ADMIN_USER") or os.environ.get("DASHBOARD_USER") or "admin"


def admin_password() -> str:
    return os.environ.get("ADMIN_PASSWORD") or os.environ.get("DASHBOARD_PASSWORD") or ""


def viewer_user() -> str:
    return os.environ.get("VIEWER_USER") or "viewer"


def viewer_password() -> str:
    return os.environ.get("VIEWER_PASSWORD") or ""


def login_required() -> bool:
    return bool(admin_password())


def _secret(data_dir: Path) -> bytes:
    env = os.environ.get("SESSION_SECRET")
    if env:
        return env.encode()
    f = Path(data_dir) / ".session_secret"
    if not f.exists():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(secrets.token_hex(32), encoding="utf-8")
    return f.read_text(encoding="utf-8").strip().encode()


def _pw_tag(password: str) -> str:
    # Смена пароля разлогинивает всех, кто вошёл со старым.
    return hashlib.sha256(password.encode()).hexdigest()[:10]


def make_token(role: str, data_dir: Path) -> str:
    pw = admin_password() if role == "admin" else viewer_password()
    payload = f"{role}|{int(time.time()) + MAX_AGE}|{_pw_tag(pw)}"
    sig = hmac.new(_secret(data_dir), payload.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}|{sig}".encode()).decode()


def read_token(token: str | None, data_dir: Path) -> str | None:
    if not token:
        return None
    try:
        role, exp, tag, sig = base64.urlsafe_b64decode(token.encode()).decode().split("|")
    except Exception:  # noqa: BLE001
        return None
    payload = f"{role}|{exp}|{tag}"
    good = hmac.new(_secret(data_dir), payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, good) or int(exp) < time.time():
        return None
    pw = admin_password() if role == "admin" else viewer_password() if role == "viewer" else None
    if not pw or tag != _pw_tag(pw):
        return None
    return role


def _eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())  # строки с не-ASCII символами сравниваем как байты


def check_login(user: str, password: str) -> str | None:
    user = (user or "").strip()
    if admin_password() and _eq(user, admin_user()) and _eq(password, admin_password()):
        return "admin"
    if viewer_password() and _eq(user, viewer_user()) and _eq(password, viewer_password()):
        return "viewer"
    return None


# Куда зрителю можно. Всё остальное только администратору.
VIEWER_PATHS = ("/", "/api/map", "/api/status", "/healthz", "/login", "/logout", "/lang")
VIEWER_PREFIXES = ("/static/", "/shot/", "/lang/")


def viewer_allowed(path: str, method: str) -> bool:
    if method not in ("GET", "HEAD"):
        return path in ("/login", "/logout")
    return path in VIEWER_PATHS or path.startswith(VIEWER_PREFIXES)
