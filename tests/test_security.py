"""Безопасность: вход, блокировка, роли, CSRF, заголовки, скриншоты, пароли прокси не утекают."""

import pytest
from fastapi.testclient import TestClient

from site_checker import auth, cli, settings as settings_mod
from site_checker.logfile import mask, scrub
from site_checker.models import BrowserResult, CheckResult, GeoResult, HttpResult, Status
from site_checker.web import create_app

SECRET = "Zx9SecretPw_country-IN"
CFG = f"""
proxies:
  - {{id: p1, country: IN, city: Mumbai, proxy: "gate.example.com:1000:user7:{SECRET}"}}
sites:
  - id: s
    mirrors: {{main: [https://a.com]}}
    proxies: [p1]
"""
ADMIN, VIEWER = "Kolibri-2026-mart", "Pelican-view-42"


def _app(tmp_path, monkeypatch, admin=ADMIN, viewer=VIEWER):
    for k in ("ADMIN_PASSWORD", "VIEWER_PASSWORD", "DASHBOARD_PASSWORD", "ADMIN_USER", "VIEWER_USER"):
        monkeypatch.delenv(k, raising=False)
    if admin:
        monkeypatch.setenv("ADMIN_PASSWORD", admin)
    if viewer:
        monkeypatch.setenv("VIEWER_PASSWORD", viewer)
    monkeypatch.setattr(auth.LoginLimiter, "DELAY", 0)
    (tmp_path / "config.yaml").write_text(CFG)
    return create_app(tmp_path / "config.yaml", tmp_path / "data", enable_scheduler=False)


def _login(app, who):
    c = TestClient(app, follow_redirects=False)
    pw = ADMIN if who == "admin" else VIEWER
    r = c.post("/login", data={"username": who, "password": pw})
    assert r.headers["location"] == "/"
    return c


def _add_result(app, reasons, shot=None):
    st = app.state.storage
    run = st.start_run("cli", 1)
    st.add_result(run, CheckResult(
        timestamp="2026-12-01T10:00:00+00:00", site_id="s", mirror="https://a.com", mirror_role="main", page="/",
        url="https://a.com/", proxy_id="p1", proxy_country="IN", proxy_city="Mumbai",
        geo=GeoResult(ok=True), http=HttpResult(status_code=200), browser=BrowserResult(loaded=True, screenshot=shot),
        status=Status.INACCESSIBLE, reasons=reasons,
    ))
    st.finish_run(run)


# ---------- пароли ----------

@pytest.mark.parametrize("pw", ["1111", "abc", "12345678", "abcdefgh", "password1", "Qwerty123", "admin2024!",
                                "aaaa1111", "P@ssw0rd", "changeme1"])
def test_weak_passwords(pw):
    assert auth.weak_password(pw)


def test_password_equal_to_login_is_weak():
    assert auth.weak_password("ivanov2026", "ivanov")
    assert not auth.weak_password(ADMIN, "admin") and not auth.weak_password(VIEWER, "viewer")


def test_settings_refuse_weak_and_equal_passwords(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch, admin=None, viewer=None)
    c = TestClient(app)
    form = {"proxies": [{"id": "p1", "country": "IN", "city": "Mumbai", "address": "gate.example.com:1000",
                         "username": "user7", "password": SECRET}],
            "sites": [{"id": "s", "name": "S", "main": "https://a.com", "backup": "", "proxies": ["p1"]}]}
    errs = settings_mod.save(tmp_path / "config.yaml", {**form, "access": {"admin_password": "qwerty123"}})
    assert errs and "слишком простой" in errs[0]
    errs = settings_mod.save(tmp_path / "config.yaml", {**form, "access": {"admin_password": ADMIN, "viewer_password": ADMIN}})
    assert errs and "отличаться" in errs[0]
    assert "ADMIN_PASSWORD" not in (tmp_path / ".env").read_text() if (tmp_path / ".env").exists() else True
    assert c.get("/healthz").status_code == 200


def test_share_refuses_weak_passwords(monkeypatch, capsys):
    monkeypatch.setenv("ADMIN_PASSWORD", "password1")
    monkeypatch.setenv("VIEWER_PASSWORD", VIEWER)
    assert not cli.share_ready()
    assert "администратора" in capsys.readouterr().out


# ---------- вход и блокировка ----------

def test_three_wrong_attempts_block_for_15_minutes(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    c = TestClient(app, follow_redirects=False, client=("127.0.0.1", 5000))
    h = {"CF-Connecting-IP": "203.0.113.5"}
    assert auth.LoginLimiter.MAX_FAILS == 3 and auth.LoginLimiter.BLOCK == 15 * 60
    locs = [c.post("/login", data={"username": "admin", "password": "x"}, headers=h).headers["location"] for _ in range(3)]
    assert locs == ["/login?err=1&left=2", "/login?err=1&left=1", "/login?err=2"]
    # Верный пароль с этого адреса тоже не пускает, пока идёт блокировка
    assert c.post("/login", data={"username": "admin", "password": ADMIN}, headers=h).headers["location"] == "/login?err=2"
    c.cookies.set("lang", "ru")
    assert "Осталось попыток до блокировки на 15 минут: 2" in c.get("/login?err=1&left=2").text


def test_global_block_does_not_lock_out_local_admin():
    lim = auth.LoginLimiter()
    for i in range(auth.LoginLimiter.GLOBAL_FAILS):
        lim.fail(f"198.51.100.{i}", now=1000)
    assert lim.blocked("192.0.2.1", now=1001)  # из интернета вход закрыт для всех
    assert not lim.blocked("127.0.0.1", now=1001)  # но на самом компьютере администратор войдёт


def test_cf_header_trusted_only_from_tunnel(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    # Из Wi-Fi сети (не через туннель) подменить адрес заголовком нельзя
    c = TestClient(app, follow_redirects=False, client=("192.168.1.50", 5000))
    for i in range(3):
        c.post("/login", data={"username": "admin", "password": "x"}, headers={"CF-Connecting-IP": f"1.1.1.{i}"})
    assert c.post("/login", data={"username": "admin", "password": ADMIN}).headers["location"] == "/login?err=2"


def test_session_cookie_flags(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    c = TestClient(app, follow_redirects=False, base_url="https://testserver")
    r = c.post("/login", data={"username": "admin", "password": ADMIN})
    sc = r.headers["set-cookie"].lower()
    assert "httponly" in sc and "secure" in sc and "samesite=lax" in sc
    assert f"max-age={7 * 24 * 3600}" in sc  # администратор входит заново раз в неделю
    r = c.post("/login", data={"username": "viewer", "password": VIEWER})
    assert f"max-age={30 * 24 * 3600}" in r.headers["set-cookie"].lower()


def test_forged_or_old_cookie_rejected(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    v = _login(app, "viewer")
    token = v.cookies.get(auth.COOKIE)
    import base64

    role, exp, tag, sig = base64.urlsafe_b64decode(token).decode().split("|")
    forged = base64.urlsafe_b64encode(f"admin|{exp}|{tag}|{sig}".encode()).decode()
    c = TestClient(app, follow_redirects=False)
    c.cookies.set(auth.COOKIE, forged)
    assert c.get("/settings").headers["location"] == "/login"
    # Смена пароля зрителя выкидывает всех, кто вошёл со старым
    monkeypatch.setenv("VIEWER_PASSWORD", "Another-view-77")
    assert v.get("/").headers["location"] == "/login"


# ---------- роли ----------

def test_viewer_cannot_reach_admin_things(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    v = _login(app, "viewer")
    for path in ("/settings", "/table", "/logs", "/export.csv", "/result/1"):
        assert v.get(path).status_code == 303, path
    for path in ("/api/latest", "/api/timeline", "/api/report/2026-12-01.json"):
        assert v.get(path).status_code == 403, path
    assert v.post("/api/settings", json={}).status_code == 403
    assert v.post("/api/pause", json={"paused": True}).status_code == 403
    assert v.post("/run").status_code == 303 and v.post("/run-quick").status_code == 303
    assert not app.state.manager.running


def test_no_api_docs(tmp_path, monkeypatch):
    a = _login(_app(tmp_path, monkeypatch), "admin")
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert a.get(path).status_code == 404


# ---------- подделка запросов с чужих сайтов ----------

def test_cross_site_post_blocked(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    a = _login(app, "admin")
    evil = {"Origin": "https://evil.trycloudflare.com"}
    assert a.post("/api/pause", json={"paused": True}, headers=evil).status_code == 403
    assert a.post("/run", headers=evil).status_code == 403
    assert a.post("/api/pause", json={"paused": True}, headers={"Origin": "null"}).status_code == 403
    assert a.post("/api/pause", json={"paused": True}, headers={"Referer": "https://evil.com/x"}).status_code == 403
    assert a.post("/login", data={"username": "admin", "password": ADMIN}, headers=evil).status_code == 403
    # Со своей страницы всё работает
    assert a.post("/api/pause", json={"paused": True}, headers={"Origin": "http://testserver"}).json()["ok"]


def test_json_api_needs_json(tmp_path, monkeypatch):
    a = _login(_app(tmp_path, monkeypatch), "admin")
    r = a.post("/api/pause", content='{"paused": true}', headers={"Content-Type": "text/plain"})
    assert r.status_code == 415


def test_no_open_redirect(tmp_path, monkeypatch):
    a = _login(_app(tmp_path, monkeypatch), "admin")
    assert a.get("/lang/ru", headers={"Referer": "https://evil.com/phish"}).headers["location"] == "/"
    assert a.get("/lang/ru", headers={"Referer": "http://testserver/settings?x=1"}).headers["location"] == "/settings?x=1"


def test_no_password_mode_answers_only_on_localhost(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch, admin=None, viewer=None)
    c = TestClient(app, follow_redirects=False)
    assert c.get("/api/map", headers={"Host": "127.0.0.1:8000"}).status_code == 200
    # DNS rebinding: чужой домен, указывающий на 127.0.0.1, ничего не получит и не изменит
    assert c.get("/api/map", headers={"Host": "attacker.example:8000"}).status_code == 403
    assert c.post("/api/pause", json={"paused": True}, headers={"Host": "attacker.example"}).status_code == 403


# ---------- заголовки ----------

def test_security_headers(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    c = TestClient(app, base_url="https://testserver")
    for r in (c.get("/login"), _login(app, "admin").get("/settings")):
        h = r.headers
        assert h["x-frame-options"] == "DENY" and h["x-content-type-options"] == "nosniff"
        assert "frame-ancestors 'none'" in h["content-security-policy"]
        assert h["referrer-policy"] == "same-origin"
    assert "strict-transport-security" in c.get("/login").headers
    assert _login(app, "admin").get("/settings").headers["cache-control"] == "no-store"


# ---------- файлы и секреты ----------

def test_shot_serves_only_screenshots(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    st = app.state.storage
    st.screens_dir.mkdir(parents=True, exist_ok=True)
    (st.screens_dir / "a.png").write_bytes(b"\x89PNG\r\n")
    v = _login(app, "viewer")
    assert v.get("/shot/screenshots/a.png").status_code == 200
    (st.data_dir / ".session_secret").exists() or auth.make_token("admin", st.data_dir)
    for bad in ("/shot/.session_secret", "/shot/checks.db", "/shot/logs/braverave.log", "/shot/screenshots/../checks.db",
                "/shot/%2e%2e/config.yaml", "/shot/screenshots/../../.env"):
        assert v.get(bad).status_code in (303, 403, 404), bad


def test_proxy_password_never_reaches_pages(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    _add_result(app, [f"ProxyError: http://user7:{SECRET}@gate.example.com:1000 refused",
                      f"timeout via gate.example.com:1000:user7:{SECRET}"])
    a, v = _login(app, "admin"), _login(app, "viewer")
    pages = [a.get("/api/map").text, v.get("/api/map").text, a.get("/api/latest").text, a.get("/export.csv").text,
             a.get("/table").text, a.get("/settings").text, a.get("/result/1").text, v.get("/").text]
    for text in pages:
        assert SECRET not in text
    assert "***" in a.get("/api/latest").text


def test_mask_helpers(monkeypatch):
    monkeypatch.setenv("PROXY_P9", "h.example:1:u:Another-Pw-123")
    assert mask("x http://bob:hunter2pw@h:1 y") == "x http://***@h:1 y"
    assert "Another-Pw-123" not in mask("err Another-Pw-123")
    assert scrub({"a": ["k Another-Pw-123", 5]}, ["zzzz-extra"]) == {"a": ["k ***", 5]}
    assert scrub("p zzzz-extra", ["zzzz-extra"]) == "p ***"
