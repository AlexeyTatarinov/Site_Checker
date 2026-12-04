"""Оповещения: только подтверждённые падения и восстановления, сбои прокси молчат, по умолчанию всё выключено.
Telegram (токен не утекает), Web Push (шифрование и подпись по стандарту), права зрителя на подписку."""

import json
import logging
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from site_checker import alerts, auth, telegram, webpush
from site_checker.config import Config
from site_checker.models import BrowserResult, CheckResult, GeoResult, HttpResult, Status
from site_checker.storage import Storage
from site_checker.web import create_app

CFG = {
    "proxies": [{"id": "in-jio", "country": "IN", "isp": "Jio", "proxy": "h.example:1000:u:p"},
                {"id": "in-airtel", "country": "IN", "isp": "Airtel", "proxy": "h.example:1000:u:p2"},
                {"id": "ar", "country": "AR", "isp": "Claro", "proxy": "h.example:1000:u:p3"}],
    "sites": [{"id": "ob", "name": "OlasBet", "mirrors": {"main": ["https://olasbet019.com"], "backup": ["https://olasbet467.com"]},
               "pages": [{"path": "/"}], "proxies": ["in-jio", "in-airtel", "ar"]}],
}
needs_crypto = pytest.mark.skipif(not webpush.available(), reason="нужна cryptography (pip install .[push])")
ON = {"alerts": {"enabled": True, "confirm_checks": 2}}


def _cfg(extra=None):
    return Config.model_validate({**CFG, **(extra or {})})


class Clock:
    def __init__(self):
        self.t = datetime.now(timezone.utc) - timedelta(minutes=50)

    def tick(self, minutes=10):
        self.t += timedelta(minutes=minutes)
        return self.t.isoformat(timespec="seconds")


def _add(st, cfg, proxy, status, ts, mirror="https://olasbet019.com", reasons=("HTTP 403",), kind="quick"):
    job = next(j for j in cfg.jobs() if j.proxy.id == proxy and j.mirror == mirror)
    run = st.start_run(kind, 1)
    st.add_result(run, CheckResult(
        timestamp=ts, site_id=job.site.id, mirror=job.mirror, mirror_role=job.mirror_role, page=job.page.label,
        url=job.url, proxy_id=proxy, proxy_country=job.proxy.country, proxy_city="", geo=GeoResult(ok=True),
        http=HttpResult(status_code=200), browser=BrowserResult(loaded=True), status=status, reasons=list(reasons)), kind)


def test_off_by_default_does_nothing(tmp_path):
    cfg = _cfg()
    assert cfg.alerts.enabled is False and cfg.alerts.telegram.enabled is False and cfg.alerts.push.enabled is False
    st = Storage(tmp_path)
    c = Clock()
    for _ in range(3):
        _add(st, cfg, "in-jio", Status.INACCESSIBLE, c.tick())
        assert alerts.process(cfg, st, background=False) == []
    assert st.alert_pairs() == {} and st.alert_log() == []


def test_down_after_confirmations_then_recovery_once(tmp_path):
    cfg = _cfg(ON)
    st = Storage(tmp_path)
    c = Clock()
    _add(st, cfg, "in-jio", Status.INACCESSIBLE, c.tick())
    assert alerts.evaluate(cfg, st) == []                       # 1-я неудача: ещё рано
    assert alerts.evaluate(cfg, st) == []                       # ту же проверку дважды не считаем
    _add(st, cfg, "in-jio", Status.INACCESSIBLE, c.tick())
    ev = alerts.evaluate(cfg, st)
    assert [e["kind"] for e in ev] == ["down"] and ev[0]["isp"] == "Jio"
    _add(st, cfg, "in-jio", Status.INACCESSIBLE, c.tick())
    assert alerts.evaluate(cfg, st) == []                       # уже сообщили, не повторяем
    _add(st, cfg, "in-jio", Status.ACCESSIBLE, c.tick(), reasons=["ок"], kind="full")
    ev = alerts.evaluate(cfg, st)
    assert [e["kind"] for e in ev] == ["up"]
    msg = alerts.compose(ev, cfg)[0]
    assert "снова открывается" in msg["title"] and any("не работало" in x for x in msg["lines"])


def test_proxy_failures_never_alert_and_do_not_break_the_streak(tmp_path):
    cfg = _cfg(ON)
    st = Storage(tmp_path)
    c = Clock()
    for _ in range(4):  # прокси лежит: «не ясно» много раз подряд
        _add(st, cfg, "ar", Status.INCONCLUSIVE, c.tick(), reasons=["проблема с прокси: 503"])
        assert alerts.evaluate(cfg, st) == []
    _add(st, cfg, "in-jio", Status.INACCESSIBLE, c.tick())
    alerts.evaluate(cfg, st)
    _add(st, cfg, "in-jio", Status.INCONCLUSIVE, c.tick(), reasons=["проблема с прокси: timeout"])
    assert alerts.evaluate(cfg, st) == []                       # сбой прокси ничего не меняет
    _add(st, cfg, "in-jio", Status.INACCESSIBLE, c.tick())
    assert [e["kind"] for e in alerts.evaluate(cfg, st)] == ["down"]


def test_partial_and_backup_switches(tmp_path):
    cfg = _cfg(ON)
    st = Storage(tmp_path)
    c = Clock()
    for _ in range(3):
        _add(st, cfg, "ar", Status.PARTIAL, c.tick(), reasons=["нет текста"])
        assert alerts.evaluate(cfg, st) == []                   # «частично» по умолчанию не тревога
    cfg2 = _cfg({"alerts": {"enabled": True, "confirm_checks": 1, "partial": True, "backup_mirrors": False}})
    _add(st, cfg2, "ar", Status.PARTIAL, c.tick(), reasons=["нет текста"])
    assert [e["kind"] for e in alerts.evaluate(cfg2, st)] == ["warn"]
    _add(st, cfg2, "ar", Status.INACCESSIBLE, c.tick(), mirror="https://olasbet467.com")
    assert alerts.evaluate(cfg2, st) == []                      # запасные выключены


def test_stale_results_are_ignored(tmp_path):
    cfg = _cfg({"alerts": {"enabled": True, "confirm_checks": 1}})
    st = Storage(tmp_path)
    old = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat(timespec="seconds")
    _add(st, cfg, "in-jio", Status.INACCESSIBLE, old)
    assert alerts.evaluate(cfg, st) == []


def test_message_groups_isps_by_country():
    cfg = _cfg(ON)
    ev = [{"kind": "down", "site": "OlasBet", "site_id": "ob", "mirror": "https://olasbet019.com", "host": "olasbet019.com",
           "role": "main", "page": "", "country": "IN", "isp": isp, "since": "2026-12-03T18:40:00+00:00",
           "ts": "2026-12-03T18:50:00+00:00", "reason": "HTTP 403"} for isp in ("Jio", "Airtel")]
    m = alerts.compose(ev, cfg)
    assert len(m) == 1 and m[0]["title"] == "🔴 OlasBet: olasbet019.com не открывается"
    assert m[0]["lines"][0] == "Индия: Jio, Airtel" and "21:40" in m[0]["lines"][1]
    assert alerts.compose(ev, cfg, "en")[0]["lines"][0] == "India: Jio, Airtel"
    html = alerts.telegram_text(m, cfg)
    assert html.startswith("<b>🔴 OlasBet") and "Причина: HTTP 403" in html


def test_process_sends_to_telegram_and_logs(tmp_path, monkeypatch):
    cfg = _cfg({"alerts": {"enabled": True, "confirm_checks": 1, "telegram": {"enabled": True, "chat_id": "-1001"}}})
    st = Storage(tmp_path)
    sent = []
    monkeypatch.setattr(telegram, "send", lambda chat, text, tok=None, proxy="": sent.append((chat, text)))
    _add(st, cfg, "in-jio", Status.INACCESSIBLE, Clock().tick())
    alerts.process(cfg, st, background=False)
    assert sent and sent[0][0] == "-1001" and "olasbet019.com" in sent[0][1]
    log = st.alert_log()
    assert log[0]["kind"] == "down" and log[0]["channels"] == "telegram: ok"


def test_telegram_token_never_leaks(monkeypatch, caplog):
    tok = "123456789:AAFakeTokenValue_abc"

    class Resp:
        status_code = 401

        def json(self):
            return {"ok": False, "description": "Unauthorized"}

    class Client:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, json=None):
            assert tok in url
            logging.getLogger("httpx").info("HTTP Request: POST %s", url)  # как делает сам httpx
            return Resp()

    monkeypatch.setattr(telegram.httpx, "Client", Client)
    caplog.set_level(logging.INFO)
    with pytest.raises(telegram.TelegramError) as e:
        telegram.send("-1001", "hi", tok)
    assert tok not in str(e.value) and "@BotFather" in str(e.value)
    assert tok not in caplog.text


def test_telegram_split_long_text():
    parts = telegram.split("\n".join("строка %d " % i + "x" * 100 for i in range(200)))
    assert len(parts) > 1 and all(len(p) <= telegram.MAX_LEN for p in parts)


# ---------- Web Push ----------

def _decrypt(priv, auth_secret: bytes, body: bytes) -> bytes:
    """Сторона браузера (RFC 8291): расшифровать то, что отправил сервер."""
    import struct

    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    salt, rs, idlen = body[:16], *struct.unpack("!IB", body[16:21])
    as_pub, ct = body[21:21 + idlen], body[21 + idlen:]
    ua_pub = priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    shared = priv.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
    ikm = HKDF(hashes.SHA256(), 32, salt=auth_secret, info=b"WebPush: info\x00" + ua_pub + as_pub).derive(shared)
    cek = HKDF(hashes.SHA256(), 16, salt=salt, info=b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(hashes.SHA256(), 12, salt=salt, info=b"Content-Encoding: nonce\x00").derive(ikm)
    pt = AESGCM(cek).decrypt(nonce, ct, None)
    assert rs == 4096 and pt.endswith(b"\x02")
    return pt[:-1]


@needs_crypto
def test_webpush_encrypt_roundtrip_and_vapid_signature(tmp_path):
    import os

    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

    priv = ec.generate_private_key(ec.SECP256R1())
    pub = priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    auth_secret = os.urandom(16)
    data = webpush.payload("🔴 OlasBet", "Индия: Jio", "/", "ob")
    body = webpush.encrypt(webpush.b64u(pub), webpush.b64u(auth_secret), data)
    assert json.loads(_decrypt(priv, auth_secret, body))["body"] == "Индия: Jio"

    key_b64 = webpush.public_key(tmp_path)
    assert webpush.public_key(tmp_path) == key_b64 and len(webpush.b64u_dec(key_b64)) == 65  # ключ создаётся один раз
    hdr = webpush.vapid_header(webpush._load_or_create(tmp_path), "https://fcm.googleapis.com/fcm/send/x", "mailto:a@b.c")
    jwt, k = hdr[len("vapid t="):].split(", k=")
    h, c, s = jwt.split(".")
    assert k == key_b64 and json.loads(webpush.b64u_dec(c))["aud"] == "https://fcm.googleapis.com"
    raw = webpush.b64u_dec(s)
    sig = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), webpush.b64u_dec(k)).verify(
        sig, f"{h}.{c}".encode(), ec.ECDSA(hashes.SHA256()))


def test_push_endpoint_whitelist_and_payload_limit():
    assert webpush.allowed_endpoint("https://fcm.googleapis.com/fcm/send/abc")
    assert webpush.allowed_endpoint("https://web.push.apple.com/QGx")
    assert webpush.allowed_endpoint("https://updates.push.services.mozilla.com/wpush/v2/x")
    for bad in ("http://fcm.googleapis.com/x", "https://127.0.0.1/x", "https://evil.com/fcm.googleapis.com",
                "https://fcm.googleapis.com.evil.com/x", "https://user:pw@fcm.googleapis.com/x", "https://fcm.googleapis.com:8443/x"):
        assert not webpush.allowed_endpoint(bad), bad
    assert len(webpush.payload("t", "я" * 5000)) <= webpush.MAX_PAYLOAD


@needs_crypto
def test_push_gone_subscription_is_removed(tmp_path, monkeypatch):
    cfg = _cfg({"alerts": {"enabled": True, "push": {"enabled": True}}})
    st = Storage(tmp_path)
    st.add_push_sub("https://fcm.googleapis.com/fcm/send/a", "x" * 87, "y" * 22, "viewer")
    st.add_push_sub("https://fcm.googleapis.com/fcm/send/b", "x" * 87, "y" * 22, "admin")
    monkeypatch.setattr(webpush, "send", lambda sub, data, d, s: 410 if sub["endpoint"].endswith("/a") else 201)
    assert alerts.push_all(cfg, st, alerts.test_message(cfg)) == (1, 0)
    assert [s["role"] for s in st.push_subs()] == ["admin"]


@needs_crypto
def test_proxy_warning_goes_only_to_admins(tmp_path, monkeypatch):
    cfg = _cfg({"alerts": {"enabled": True, "telegram": {"enabled": True, "chat_id": "-1"},
                           "push": {"enabled": True, "admin_proxy_warnings": True}}})
    st = Storage(tmp_path)
    st.add_push_sub("https://fcm.googleapis.com/fcm/send/v", "x" * 87, "y" * 22, "viewer")
    st.add_push_sub("https://fcm.googleapis.com/fcm/send/a", "x" * 87, "y" * 22, "admin")
    got, tg = [], []
    monkeypatch.setattr(webpush, "send", lambda sub, data, d, s: got.append(sub["role"]) or 201)
    monkeypatch.setattr(telegram, "send", lambda *a, **k: tg.append(a))
    alerts.deliver(cfg, st, [{"kind": "proxy", "title": "t", "lines": ["x"], "tag": "p"}], "proxy", admin_only=True)
    assert got == ["admin"] and tg == []


# ---------- страницы и права ----------
ADMIN, VIEWER = "Kolibri-2026-mart", "Pelican-view-42"
YAML = """
proxies:
  - {id: p1, country: IN, isp: Jio, proxy: "gate.example.com:1000:user7:pw"}
sites:
  - id: s
    mirrors: {main: [https://a.com]}
    proxies: [p1]
"""


@pytest.fixture
def app(tmp_path, monkeypatch):
    for k in ("ADMIN_PASSWORD", "VIEWER_PASSWORD", "DASHBOARD_PASSWORD", "ADMIN_USER", "VIEWER_USER", telegram.ENV):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ADMIN_PASSWORD", ADMIN)
    monkeypatch.setenv("VIEWER_PASSWORD", VIEWER)
    monkeypatch.setattr(auth.LoginLimiter, "DELAY", 0)
    (tmp_path / "config.yaml").write_text(YAML)
    return create_app(tmp_path / "config.yaml", tmp_path / "data", enable_scheduler=False)


def _login(app, who):
    c = TestClient(app, follow_redirects=False)
    assert c.post("/login", data={"username": who, "password": ADMIN if who == "admin" else VIEWER}).status_code == 303
    return c


def test_pwa_files_are_public_and_bell_hidden_while_off(app):
    anon = TestClient(app, follow_redirects=False)
    m = anon.get("/manifest.webmanifest")
    assert m.status_code == 200 and m.json()["display"] == "standalone" and "manifest" in m.headers["content-type"]
    assert anon.get("/sw.js").status_code == 200 and anon.get("/static/icon-192.png").status_code == 200
    v = _login(app, "viewer")
    assert 'id="pushBtn"' not in v.get("/").text                 # пуши выключены: колокольчика нет
    assert v.get("/api/push/key").status_code == 404


def test_save_alerts_keeps_token_secret(app, tmp_path, monkeypatch):
    monkeypatch.setattr(telegram, "bot_name", lambda tok, proxy="", timeout=15: "@brave_bot")
    a = _login(app, "admin")
    tok = "123456789:AAFakeTokenValue_abc"
    r = a.post("/api/alerts", json={"enabled": True, "confirm_checks": 3, "lang": "en",
                                    "telegram": {"enabled": True, "token": tok, "chat_id": "-1001"},
                                    "push": {"enabled": True}})
    assert r.json()["ok"], r.json()
    cfg_text = (tmp_path / "config.yaml").read_text()
    assert tok not in cfg_text and "-1001" in cfg_text and "confirm_checks: 3" in cfg_text
    assert tok in (tmp_path / ".env").read_text()
    page = a.get("/settings/alerts").text
    assert tok not in page and 'id="alertsCard"' in page
    assert "@brave_bot" in page and "…_abc" in page and "brave_bot" in (tmp_path / "config.yaml").read_text()
    # основная форма настроек не стирает раздел оповещений
    cfg = app.state.manager.config()
    assert cfg.alerts.enabled and cfg.alerts.telegram.chat_id == "-1001" and cfg.alerts.lang == "en"
    assert a.post("/api/alerts", json={"telegram": {"enabled": True, "chat_id": ""}}).json()["ok"] is False


@needs_crypto
def test_viewer_can_only_subscribe(app):
    a = _login(app, "admin")
    assert a.post("/api/alerts", json={"enabled": True, "push": {"enabled": True}}).json()["ok"]
    v = _login(app, "viewer")
    assert 'id="pushBtn"' in v.get("/").text
    assert len(webpush.b64u_dec(v.get("/api/push/key").json()["key"])) == 65
    sub = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": {"p256dh": "B" * 87, "auth": "a" * 22}}
    assert v.post("/api/push/subscribe", json={"subscription": sub}).json()["ok"]
    assert app.state.storage.push_subs()[0]["role"] == "viewer"
    bad = {**sub, "endpoint": "https://169.254.169.254/latest"}
    assert v.post("/api/push/subscribe", json={"subscription": bad}).status_code == 400
    assert v.post("/api/push/subscribe", json={"subscription": sub}, headers={"Origin": "https://evil.com"}).status_code == 403
    for path in ("/api/alerts", "/api/alerts/test", "/api/alerts/telegram-chats"):
        assert v.post(path, json={}).status_code == 403
    assert v.post("/api/push/unsubscribe", json={"endpoint": sub["endpoint"]}).json()["ok"]
    assert app.state.storage.push_subs() == []
