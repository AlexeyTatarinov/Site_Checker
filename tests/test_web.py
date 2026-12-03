from fastapi.testclient import TestClient

from site_checker.models import BrowserResult, CheckResult, GeoResult, HttpResult, Status
from site_checker.web import create_app

CFG = """
proxies:
  - {id: p1, country: IN, city: Mumbai, proxy: "10.0.0.1:3128:u:p"}
sites:
  - id: s
    mirrors: {main: [https://a.com], backup: [https://b.com]}
    proxies: [p1]
"""


def _result(mirror, status, reasons):
    return CheckResult(
        timestamp="2026-12-01T10:00:00+00:00", site_id="s", mirror=mirror, mirror_role="main", page="/",
        url=mirror + "/", proxy_id="p1", proxy_country="IN", proxy_city="Mumbai",
        geo=GeoResult(ok=True), http=HttpResult(status_code=200), browser=BrowserResult(loaded=True),
        status=status, reasons=reasons,
    )


def test_dashboard_renders(tmp_path, monkeypatch):
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    (tmp_path / "config.yaml").write_text(CFG)
    app = create_app(tmp_path / "config.yaml", tmp_path / "data", enable_scheduler=False)
    st = app.state.storage
    run = st.start_run("cli", 2)
    st.add_result(run, _result("https://a.com", Status.ACCESSIBLE, ["ок"]))
    st.add_result(run, _result("https://b.com", Status.INACCESSIBLE, ["признаки блокировки: access denied"]))
    st.finish_run(run)
    c = TestClient(app)
    assert "map" in c.get("/").text
    m = c.get("/api/map").json()
    assert m["summary"]["pairs"] == 2 and m["summary"]["problems"] == 1
    assert m["dots"][0]["state"] == "bad" and m["countries"][0]["name"] == "Индия"
    assert m["links"][0]["state"] == "bad" and m["sites"][0]["state"] == "bad"
    ms = {x["host"]: x for x in m["links"][0]["mirrors"]}
    assert ms["a.com"]["state"] == "ok" and ms["b.com"]["state"] == "bad" and ms["b.com"]["reason"]
    past = c.get("/api/map", params={"at": "2026-12-01T09:00:00Z"}).json()
    assert past["summary"]["nodata"] == 2  # до первой проверки данных нет
    assert c.get("/api/timeline").status_code == 200
    rep = c.get("/api/report/2026-12-01.json").json()
    assert rep["format"] == "site-checker-daily" and rep["frames"]
    html = c.get("/table").text
    assert "Main mirrors" in html and "Backup mirrors" in html
    assert "Site problems (1)" in html and "access denied" in html
    assert c.get("/result/1").status_code == 200
    csv = c.get("/export.csv").text
    assert "https://b.com" in csv and "Недоступ" not in csv  # статус в CSV на английском, как в концепции
    assert c.get("/shot/../../etc/passwd").status_code == 404


def test_admin_and_viewer_roles(tmp_path, monkeypatch):
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    monkeypatch.setenv("ADMIN_PASSWORD", "adminpw")
    monkeypatch.setenv("VIEWER_PASSWORD", "viewpw")
    (tmp_path / "config.yaml").write_text(CFG)
    app = create_app(tmp_path / "config.yaml", tmp_path / "data", enable_scheduler=False)
    anon = TestClient(app)
    r = anon.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert anon.get("/api/map").status_code == 401
    assert anon.post("/login", data={"username": "admin", "password": "bad"}, follow_redirects=False).headers["location"].startswith("/login?err=1")

    # Один логин зрителя для многих: две независимые сессии работают одновременно.
    v1, v2 = TestClient(app), TestClient(app)
    for v in (v1, v2):
        v.post("/login", data={"username": "viewer", "password": "viewpw"})
        assert v.get("/").status_code == 200 and v.get("/api/map").status_code == 200
    page = v1.get("/").text
    assert 'href="/settings"' not in page and 'action="/run"' not in page and "/logout" in page
    for path in ("/settings", "/table", "/result/1", "/api/timeline", "/export.csv"):
        assert v1.get(path, follow_redirects=False).status_code in (303, 403), path
    assert v1.post("/run", follow_redirects=False).status_code in (303, 403)
    assert v1.post("/api/settings", json={}).status_code == 403

    a = TestClient(app)
    a.post("/login", data={"username": "admin", "password": "adminpw"})
    assert a.get("/settings").status_code == 200 and "/settings" in a.get("/").text

    # Смена пароля зрителя выкидывает старые сессии зрителей.
    monkeypatch.setenv("VIEWER_PASSWORD", "newpw1")
    assert v1.get("/", follow_redirects=False).status_code == 303


def test_language_switch(tmp_path, monkeypatch):
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    (tmp_path / "config.yaml").write_text(CFG)
    c = TestClient(create_app(tmp_path / "config.yaml", tmp_path / "data", enable_scheduler=False))
    assert "Check now" in c.get("/").text
    c.get("/lang/ru")
    assert "Проверить сейчас" in c.get("/").text
    c.get("/lang/uk")
    assert "Перевірити зараз" in c.get("/").text


def test_cityless_proxies_do_not_overlap(tmp_path, monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    (tmp_path / "config.yaml").write_text("""
proxies:
  - {id: a, country: IN, isp: Airtel, proxy: "10.0.0.1:3128:u:p"}
  - {id: b, country: IN, isp: Jio, proxy: "10.0.0.2:3128:u:p"}
  - {id: c, country: IN, isp: Any, proxy: "10.0.0.3:3128:u:p", lat: 12.97, lon: 77.59}
sites:
  - id: s
    mirrors: {main: [https://a.com]}
    proxies: [a, b, c]
""")
    app = create_app(tmp_path / "config.yaml", tmp_path / "data", enable_scheduler=False)
    dots = {d["id"]: d for d in TestClient(app).get("/api/map").json()["dots"]}
    pos = {k: (d["lat"], d["lon"]) for k, d in dots.items()}
    assert len(set(pos.values())) == 3 and pos["c"] == (12.97, 77.59)
    assert dots["a"]["label"] == "IN / Airtel"
