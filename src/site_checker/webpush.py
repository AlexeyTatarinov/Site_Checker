"""Пуш-уведомления в браузер и установленное приложение (PWA) по стандарту Web Push.

Бесплатно: сообщения доставляют сами браузеры (Google для Chrome/Android, Mozilla, Apple, Microsoft).
Нужны только ключи VAPID: они создаются один раз и лежат в папке данных (data/vapid_private.pem).
Шифрование RFC 8291 (aes128gcm) и подпись VAPID (RFC 8292) сделаны здесь на библиотеке cryptography,
без тяжёлых зависимостей. Если cryptography не установлена, пуши просто недоступны, остальное работает.
"""

from __future__ import annotations

import base64
import json
import os
import struct
import time
from pathlib import Path
from urllib.parse import urlsplit

KEY_FILE = "vapid_private.pem"

# Пуш-сервисы браузеров. На другие адреса сервер ничего не отправляет (защита от подмены адреса подписки).
PUSH_HOSTS = ("fcm.googleapis.com", "android.googleapis.com", "updates.push.services.mozilla.com",
              "web.push.apple.com", "notify.windows.com")
PUSH_SUFFIXES = (".push.services.mozilla.com", ".notify.windows.com", ".push.apple.com", ".googleapis.com")
MAX_PAYLOAD = 3000


def available() -> bool:
    try:
        import cryptography  # noqa: F401
    except ImportError:
        return False
    return True


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64u_dec(s: str) -> bytes:
    s = (s or "").strip()
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def allowed_endpoint(url: str) -> bool:
    try:
        u = urlsplit(url)
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    if u.scheme != "https" or u.port not in (None, 443) or u.username or len(url) > 1000:
        return False
    return host in PUSH_HOSTS or host.endswith(PUSH_SUFFIXES)


# --- ключи VAPID ---
def _load_or_create(data_dir: Path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    path = Path(data_dir) / KEY_FILE
    if path.exists():
        return serialization.load_pem_private_key(path.read_bytes(), password=None)
    key = ec.generate_private_key(ec.SECP256R1())
    path.parent.mkdir(parents=True, exist_ok=True)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(pem)
    return key


def _raw_public(key) -> bytes:
    from cryptography.hazmat.primitives import serialization

    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def public_key(data_dir: Path) -> str:
    """Открытый ключ для браузера (applicationServerKey). Создаёт пару ключей при первом вызове."""
    return b64u(_raw_public(_load_or_create(data_dir)))


def vapid_header(key, endpoint: str, subject: str, ttl_s: int = 12 * 3600) -> str:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

    u = urlsplit(endpoint)
    header = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    claims = b64u(json.dumps({"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + ttl_s, "sub": subject},
                             separators=(",", ":")).encode())
    signing_input = f"{header}.{claims}".encode()
    r, s = decode_dss_signature(key.sign(signing_input, ec.ECDSA(hashes.SHA256())))
    jwt = f"{header}.{claims}.{b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
    return f"vapid t={jwt}, k={b64u(_raw_public(key))}"


# --- шифрование содержимого (RFC 8291, aes128gcm) ---
def encrypt(p256dh: str, auth: str, payload: bytes, *, _salt: bytes | None = None, _server_key=None) -> bytes:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    ua_pub = b64u_dec(p256dh)
    auth_secret = b64u_dec(auth)
    if len(ua_pub) != 65 or len(auth_secret) < 16:
        raise ValueError("неверная подписка")
    as_key = _server_key or ec.generate_private_key(ec.SECP256R1())
    as_pub = as_key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    shared = as_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub))
    ikm = HKDF(hashes.SHA256(), 32, salt=auth_secret, info=b"WebPush: info\x00" + ua_pub + as_pub).derive(shared)
    salt = _salt or os.urandom(16)
    cek = HKDF(hashes.SHA256(), 16, salt=salt, info=b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(hashes.SHA256(), 12, salt=salt, info=b"Content-Encoding: nonce\x00").derive(ikm)
    body = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)  # \x02 = последняя (единственная) запись
    return salt + struct.pack("!IB", 4096, len(as_pub)) + as_pub + body


def payload(title: str, body: str, url: str = "/", tag: str = "braverave") -> bytes:
    """JSON для service worker. Длинный текст обрезаем: у пуша предел около 4 КБ."""
    body = body or ""
    while True:
        raw = json.dumps({"title": title[:200], "body": body, "url": url, "tag": tag}, ensure_ascii=False).encode()
        if len(raw) <= MAX_PAYLOAD or not body:
            return raw
        body = body[: int(len(body) * 0.8)].rstrip() + "…"


def send(sub: dict, data: bytes, data_dir: Path, subject: str, timeout: float = 15) -> int:
    """Отправить одно сообщение. Возвращает HTTP-код пуш-сервиса (201 = принято, 404/410 = подписки больше нет)."""
    import httpx

    endpoint = sub["endpoint"]
    if not allowed_endpoint(endpoint):
        return 400
    key = _load_or_create(data_dir)
    body = encrypt(sub["p256dh"], sub["auth"], data)
    headers = {
        "Authorization": vapid_header(key, endpoint, subject or "mailto:braverave@example.com"),
        "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
        "TTL": "86400", "Urgency": "high",
    }
    r = httpx.post(endpoint, content=body, headers=headers, timeout=timeout)
    return r.status_code
