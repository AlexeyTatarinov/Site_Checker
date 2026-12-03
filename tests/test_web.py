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
    assert "Основные зеркала" in html and "Запасные зеркала" in html
    assert "Проблемы с сайтами (1)" in html and "access denied" in html
    assert c.get("/result/1").status_code == 200
    csv = c.get("/export.csv").text
    assert "https://b.com" in csv and "Недоступ" not in csv  # статус в CSV на английском, как в концепции
    assert c.get("/shot/../../etc/passwd").status_code == 404


def test_password_required(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHBOARD_PASSWORD", "x")
    (tmp_path / "config.yaml").write_text(CFG)
    c = TestClient(create_app(tmp_path / "config.yaml", tmp_path / "data", enable_scheduler=False))
    assert c.get("/").status_code == 401
    assert c.get("/", auth=("admin", "x")).status_code == 200
