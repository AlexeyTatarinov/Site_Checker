"""Публичная ссылка через Cloudflare: пароли, защита от перебора, secure-куки, вывод ссылки."""

import io

from fastapi.testclient import TestClient

from site_checker import auth, cli, tunnel
from site_checker.web import create_app

CFG = """
proxies:
  - {id: p1, country: IN, city: Mumbai, proxy: "10.0.0.1:3128:u:p"}
sites:
  - id: s
    mirrors: {main: [https://a.com]}
    proxies: [p1]
"""


def _app(tmp_path, monkeypatch, viewer="Strong-view-42"):
    monkeypatch.setenv("ADMIN_PASSWORD", "Admin-pass-77")
    monkeypatch.setenv("VIEWER_PASSWORD", viewer)
    monkeypatch.setattr(auth.LoginLimiter, "DELAY", 0)
    (tmp_path / "config.yaml").write_text(CFG)
    return create_app(tmp_path / "config.yaml", tmp_path / "data", enable_scheduler=False)


def test_weak_password():
    assert auth.weak_password("1111") and auth.weak_password("abc") and auth.weak_password("12345678")
    assert auth.weak_password("aaaaaaaaaa")
    assert not auth.weak_password("Strong-view-42")


def test_share_requires_both_passwords(monkeypatch, capsys):
    monkeypatch.setenv("ADMIN_PASSWORD", "Admin-pass-77")
    monkeypatch.delenv("VIEWER_PASSWORD", raising=False)
    assert not cli.share_ready()
    assert "зрителя" in capsys.readouterr().out
    monkeypatch.setenv("VIEWER_PASSWORD", "1111")
    assert not cli.share_ready()  # простой пароль: ссылку не открываем
    assert "слишком простой" in capsys.readouterr().out
    monkeypatch.setenv("VIEWER_PASSWORD", "Admin-pass-77")
    assert not cli.share_ready()  # одинаковые пароли у администратора и зрителя
    monkeypatch.setenv("VIEWER_PASSWORD", "Strong-view-42")
    assert cli.share_ready()


def test_bruteforce_blocked_per_ip(tmp_path, monkeypatch):
    c = TestClient(_app(tmp_path, monkeypatch), follow_redirects=False, client=("127.0.0.1", 50000))
    bad = {"username": "viewer", "password": "nope"}
    for i in range(auth.LoginLimiter.MAX_FAILS - 1):
        r = c.post("/login", data=bad, headers={"CF-Connecting-IP": "1.2.3.4"})
        assert r.headers["location"] == f"/login?err=1&left={auth.LoginLimiter.MAX_FAILS - 1 - i}"
    # Последняя неверная попытка сразу сообщает о блокировке
    r = c.post("/login", data=bad, headers={"CF-Connecting-IP": "1.2.3.4"})
    assert r.headers["location"] == "/login?err=2"
    # Теперь даже верный пароль с этого адреса не пускает
    r = c.post("/login", data={"username": "viewer", "password": "Strong-view-42"}, headers={"CF-Connecting-IP": "1.2.3.4"})
    assert r.headers["location"] == "/login?err=2"
    # С другого адреса вход работает
    r = c.post("/login", data={"username": "viewer", "password": "Strong-view-42"}, headers={"CF-Connecting-IP": "5.6.7.8"})
    assert r.headers["location"] == "/"
    c.cookies.set("lang", "ru")
    assert "Попробуйте через 15 минут" in c.get("/login?err=2").text


def test_limiter_global_cap_and_expiry():
    lim = auth.LoginLimiter()
    for i in range(auth.LoginLimiter.GLOBAL_FAILS):
        lim.fail(f"10.0.0.{i}", now=1000)
    assert lim.blocked("9.9.9.9", now=1001)
    assert not lim.blocked("9.9.9.9", now=1000 + auth.LoginLimiter.BLOCK + 1)


def test_secure_cookie_over_https(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    good = {"username": "admin", "password": "Admin-pass-77"}
    r = TestClient(app, base_url="https://x.trycloudflare.com", follow_redirects=False).post("/login", data=good)
    assert "secure" in r.headers["set-cookie"].lower()
    r = TestClient(app, follow_redirects=False).post("/login", data=good)
    assert "secure" not in r.headers["set-cookie"].lower()


def test_settings_shows_share_link_and_weak_warning(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch, viewer="1111")
    c = TestClient(app)
    c.post("/login", data={"username": "admin", "password": "Admin-pass-77"})
    page = c.get("/settings/access", cookies={"lang": "ru"}).text
    assert "start-share.bat" in page and "Слишком простой пароль" in page
    monkeypatch.setitem(tunnel._state, "proc", object())
    monkeypatch.setitem(tunnel._state, "url", "https://abc-def.trycloudflare.com")
    page = c.get("/settings/access", cookies={"lang": "ru"}).text
    assert 'value="https://abc-def.trycloudflare.com"' in page and "Копировать" in page


def test_reader_parses_url(monkeypatch, capsys):
    monkeypatch.setitem(tunnel._state, "url", None)

    class P:
        stdout = io.StringIO(
            "2026-12-03T10:00:00Z INF Requesting new quick Tunnel on trycloudflare.com...\n"
            "2026-12-03T10:00:02Z INF |  https://cold-river-abc.trycloudflare.com  |\n")

        def wait(self):
            return 0

    seen = []
    monkeypatch.setattr(tunnel, "_state", {"url": None, "proc": None, "error": None})
    orig = tunnel._banner
    monkeypatch.setattr(tunnel, "_banner", lambda u: seen.append(u) or orig(u))
    tunnel._reader(P())
    assert seen == ["https://cold-river-abc.trycloudflare.com"]
    assert "ССЫЛКА ДЛЯ ПОКАЗА" in capsys.readouterr().out
