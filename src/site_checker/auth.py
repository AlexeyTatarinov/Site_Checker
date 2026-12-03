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
MAX_AGE = 30 * 24 * 3600  # зритель: 30 дней
ADMIN_MAX_AGE = 7 * 24 * 3600  # администратор: 7 дней, потом вход заново


def max_age(role: str) -> int:
    return ADMIN_MAX_AGE if role == "admin" else MAX_AGE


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
    payload = f"{role}|{int(time.time()) + max_age(role)}|{_pw_tag(pw)}"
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
VIEWER_PATHS = ("/", "/api/map", "/api/status", "/healthz", "/login", "/logout", "/lang", "/api/push/key",
                "/manifest.webmanifest", "/sw.js")
# Зритель может включить или выключить пуш-уведомления на своём телефоне (и больше ничего не меняет).
VIEWER_POST = ("/login", "/logout", "/api/push/subscribe", "/api/push/unsubscribe")
VIEWER_PREFIXES = ("/static/", "/shot/", "/lang/")


def viewer_allowed(path: str, method: str) -> bool:
    if method not in ("GET", "HEAD"):
        return path in VIEWER_POST
    return path in VIEWER_PATHS or path.startswith(VIEWER_PREFIXES)


# Пароли, которые подбирают первыми. Сравниваем без учёта регистра и без цифр/знаков в конце.
COMMON = {
    "password", "passw0rd", "qwerty", "qwertyuiop", "asdfgh", "zxcvbn", "admin", "administrator", "viewer",
    "letmein", "welcome", "iloveyou", "monkey", "dragon", "master", "secret", "login", "abc", "abcdef",
    "test", "testing", "braverave", "olasbet", "changeme", "default", "parol", "privet", "1q2w3e", "1q2w3e4r",
    "qazwsx", "zaq12wsx", "superman", "football", "sunshine", "trustno",
}


_LEET = str.maketrans({"@": "a", "0": "o", "1": "i", "3": "e", "$": "s", "4": "a", "5": "s", "7": "t"})


def weak_password(pw: str, user: str = "") -> bool:
    """Слишком простой пароль для показа в интернете.

    Нужно: от 8 символов, есть и буквы, и цифры, не меньше 4 разных символов, не из списка
    самых частых паролей (password1, qwerty123, admin2024 …) и не логин с цифрами в конце.
    """
    pw = pw or ""
    if len(pw) < 8 or len(set(pw)) < 4:
        return True
    if not any(c.isalpha() for c in pw) or not any(c.isdigit() for c in pw):
        return True
    user = (user or "").strip().lower()
    low = pw.lower()
    for v in (low, low.translate(_LEET)):  # P@ssw0rd → password
        core = v.rstrip("0123456789!@#$%^&*._-")  # admin2024! → admin
        if core in COMMON or v in COMMON or (user and user in (v, core)):
            return True
    return False


class LoginLimiter:
    """Защита от перебора паролей.

    С одного адреса: после MAX_FAILS ошибок за WINDOW секунд вход блокируется на BLOCK секунд.
    Со всех адресов вместе: после GLOBAL_FAILS ошибок за WINDOW вход закрыт для всех на BLOCK
    (на случай перебора с множества адресов). Удачный вход сбрасывает счётчик адреса.
    """

    MAX_FAILS = 3
    GLOBAL_FAILS = 50
    WINDOW = 10 * 60
    BLOCK = 15 * 60
    DELAY = 1.0  # пауза после неверного пароля, секунды

    def __init__(self) -> None:
        import threading

        self._lock = threading.Lock()
        self._fails: dict[str, list[float]] = {}
        self._all: list[float] = []
        self._blocked: dict[str, float] = {}

    def blocked(self, ip: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        with self._lock:
            if self._blocked.get(ip, 0) > now:
                return True
            # Общая блокировка не касается входа с самого компьютера, где запущена программа:
            # иначе перебором из интернета можно было бы запереть администратора снаружи.
            return ip not in LOCAL and self._blocked.get("*", 0) > now

    def left(self, ip: str, now: float | None = None) -> int:
        """Сколько неверных попыток осталось до блокировки."""
        now = time.time() if now is None else now
        with self._lock:
            n = len([t for t in self._fails.get(ip, []) if t > now - self.WINDOW])
        return max(0, self.MAX_FAILS - n)

    def fail(self, ip: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            lst = [t for t in self._fails.get(ip, []) if t > now - self.WINDOW] + [now]
            self._fails[ip] = lst
            self._all = [t for t in self._all if t > now - self.WINDOW] + [now]
            if len(lst) >= self.MAX_FAILS:
                self._blocked[ip] = now + self.BLOCK
                self._fails[ip] = []
            if len(self._all) >= self.GLOBAL_FAILS:
                self._blocked["*"] = now + self.BLOCK
                self._all = []
            if len(self._fails) > 10_000:  # не даём словарю расти бесконечно
                self._fails = {k: v for k, v in self._fails.items() if v and v[-1] > now - self.WINDOW}

    def success(self, ip: str) -> None:
        with self._lock:
            self._fails.pop(ip, None)


LOCAL = ("127.0.0.1", "::1")


def client_ip(request) -> str:
    """Адрес посетителя. За туннелем Cloudflare подключение идёт с 127.0.0.1, настоящий адрес в CF-Connecting-IP."""
    host = request.client.host if request.client else ""
    if host in LOCAL:
        cf = request.headers.get("cf-connecting-ip")
        if cf:
            return cf.strip()
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            return fwd.split(",")[0].strip()
    return host or "?"


def _host_of(value: str | None) -> str:
    from urllib.parse import urlsplit

    if not value:
        return ""
    try:
        return (urlsplit(value).netloc or "").lower()
    except ValueError:
        return "?"


def allowed_hosts(request, extra: tuple[str, ...] = ()) -> set[str]:
    hosts = {(request.headers.get("host") or "").lower()}
    if request.client and request.client.host in LOCAL:
        fwd = request.headers.get("x-forwarded-host")
        if fwd:
            hosts.add(fwd.split(",")[0].strip().lower())
    hosts.update(h.lower() for h in extra if h)
    hosts.discard("")
    return hosts


def same_origin(request, extra: tuple[str, ...] = ()) -> bool:
    """Защита от подделки запросов с чужих сайтов (CSRF).

    Браузер всегда указывает, с какой страницы отправлена форма или fetch (Origin, иначе Referer).
    Изменять что-то можно только со страниц самой программы. Запросы без этих заголовков
    (не из браузера: curl, тесты) пропускаем: чужой сайт не может заставить браузер их убрать.
    """
    origin = request.headers.get("origin")
    if origin is not None:
        if origin.strip().lower() == "null":
            return False
        return _host_of(origin) in allowed_hosts(request, extra)
    ref = request.headers.get("referer")
    if ref:
        return _host_of(ref) in allowed_hosts(request, extra)
    return True


LOCAL_NAMES = ("127.0.0.1", "localhost", "[::1]")


def local_host_header(request) -> bool:
    """Адрес в строке браузера указывает на этот компьютер (защита от DNS rebinding в режиме без пароля)."""
    host = (request.headers.get("host") or "").lower()
    name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    return name in LOCAL_NAMES


def safe_back(request, default: str = "/") -> str:
    """Куда вернуться после кнопки: только на страницу этой же программы, не на чужой сайт."""
    from urllib.parse import urlsplit

    ref = request.headers.get("referer")
    if not ref or _host_of(ref) not in allowed_hosts(request):
        return default
    u = urlsplit(ref)
    path = u.path or "/"
    if not path.startswith("/") or path.startswith("//"):
        return default
    return path + (f"?{u.query}" if u.query else "")
