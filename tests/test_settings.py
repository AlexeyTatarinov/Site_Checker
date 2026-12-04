import yaml
from fastapi.testclient import TestClient

from site_checker.config import load_config
from site_checker.web import create_app

CFG = """
schedule: {times: [], quick_interval_min: 30}
proxies:
  - {id: india-1, country: IN, proxy: "${PROXY_INDIA}"}
sites:
  - id: s
    name: S
    mirrors: {main: [https://a.com]}
    pages: [{path: /, min_text_length: 200}]
    proxies: [india-1]
"""


def _app(tmp_path, monkeypatch, cfg=CFG, env="PROXY_INDIA=http://u:secret_country-IN@h.example:1000\n"):
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    monkeypatch.delenv("PROXY_INDIA", raising=False)
    (tmp_path / "config.yaml").write_text(cfg, encoding="utf-8")
    (tmp_path / ".env").write_text("# comment\n" + env, encoding="utf-8")
    return TestClient(create_app(tmp_path / "config.yaml", tmp_path / "data", enable_scheduler=False))


def test_form_shows_current_settings_without_password(tmp_path, monkeypatch):
    c = _app(tmp_path, monkeypatch)
    html = c.get("/settings/proxies").text
    assert "h.example:1000" in html and "secret" not in html


def test_save_keeps_password_and_env_name(tmp_path, monkeypatch):
    c = _app(tmp_path, monkeypatch)
    form = {
        "proxies": [{"id": "india-1", "country": "IN", "city": "", "address": "h.example:1000", "username": "u2", "password": ""}],
        "sites": [{"id": "s", "name": "S", "title": "Brand", "main": "a.com\nhttps://b.com/", "backup": "", "proxies": ["india-1"]},
                  {"id": "", "name": "New site", "title": "", "main": "https://n.com", "backup": "https://n2.com", "proxies": ["india-1"]}],
    }
    r = c.post("/api/settings", json=form).json()
    assert r["ok"], r
    raw = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
    assert raw["schedule"]["quick_interval_min"] == 30
    assert raw["proxies"][0]["proxy"] == "${PROXY_INDIA}"
    assert raw["sites"][0]["mirrors"]["main"] == ["https://a.com", "https://b.com"]
    assert raw["sites"][0]["pages"][0] == {"path": "/", "min_text_length": 200, "expect_title_contains": "Brand"}
    assert raw["sites"][1]["id"] == "new-site" and raw["sites"][1]["proxies"] == ["india-1"]
    env = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "PROXY_INDIA=h.example:1000:u2:secret_country-IN" in env and "# comment" in env
    cfg = load_config(tmp_path / "config.yaml")
    assert cfg.proxies[0].password == "secret_country-IN" and cfg.proxies[0].username == "u2"


def test_full_proxy_string_in_address(tmp_path, monkeypatch):
    c = _app(tmp_path, monkeypatch, env="PROXY_INDIA=\n")
    form = {"proxies": [{"id": "india-1", "country": "IN", "address": "h.example:1000:usr:pw:x"}],
            "sites": [{"id": "s", "name": "S", "main": "https://a.com", "proxies": ["india-1"]}]}
    assert c.post("/api/settings", json=form).json()["ok"]
    assert load_config(tmp_path / "config.yaml").proxies[0].password == "pw:x"


def test_errors_are_reported_and_nothing_written(tmp_path, monkeypatch):
    c = _app(tmp_path, monkeypatch)
    before = (tmp_path / "config.yaml").read_text(encoding="utf-8")
    r = c.post("/api/settings", json={"proxies": [{"country": "IN", "address": "bad address"}], "sites": []}).json()
    assert not r["ok"] and len(r["errors"]) == 1
    assert (tmp_path / "config.yaml").read_text(encoding="utf-8") == before


def test_broken_config_sends_to_settings(tmp_path, monkeypatch):
    c = _app(tmp_path, monkeypatch, cfg="sites:\n  - mirrors:\n      main:\nhttps://x.com\nhttps://y.com\n")
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/settings"
    assert "не читается" in c.get("/settings").text


def test_evomi_isp_suffix():
    from site_checker.settings import evomi_isp
    assert evomi_isp("pw_country-IN_city-delhi", "Jio") == "pw_country-IN_city-delhi_isp-jio"
    assert evomi_isp("pw_country-IN_isp-airtel_city-delhi", "Vodafone Idea") == "pw_country-IN_city-delhi_isp-vodafone_idea"
    assert evomi_isp("pw_country-IN_isp-verizon_wireless", "") == "pw_country-IN"


def test_copy_proxy_with_other_isp(tmp_path, monkeypatch):
    c = _app(tmp_path, monkeypatch, env="PROXY_INDIA=core-residential.evomi.com:1000:u:pw_country-IN\n")
    form = {"proxies": [
        {"id": "india-1", "country": "IN", "isp": "Jio", "isp_code": "jio", "address": "core-residential.evomi.com:1000", "username": "u"},
        {"id": "", "_key": "new-1", "copy_from": "india-1", "country": "IN", "isp": "Airtel", "isp_code": "airtel", "address": "core-residential.evomi.com:1000", "username": "u"},
    ], "sites": [{"id": "s", "name": "S", "main": "https://a.com", "proxies": ["india-1", "new-1"]}]}
    r = c.post("/api/settings", json=form).json()
    assert r["ok"], r
    cfg = load_config(tmp_path / "config.yaml")
    assert [p.password for p in cfg.proxies] == ["pw_country-IN_isp-jio", "pw_country-IN_isp-airtel"]
    assert [p.isp for p in cfg.proxies] == ["Jio", "Airtel"]
    assert cfg.sites[0].proxies == ["india-1", "in-2"]


def test_checks_section_saved_and_pause(tmp_path, monkeypatch):
    c = _app(tmp_path, monkeypatch)
    html = c.get("/settings").text
    assert 'id="ckPaused"' in html and 'id="costTotal"' in html
    form = {
        "proxies": [{"id": "india-1", "country": "IN", "city": "", "address": "h.example:1000", "username": "u", "password": ""}],
        "sites": [{"id": "s", "name": "S", "title": "", "main": "https://a.com", "backup": "", "proxies": ["india-1"]}],
        "checks": {"paused": True, "quick_interval_min": "10", "alarm_enabled": True, "alarm_cooldown_min": "60",
                   "full_every_h": "6", "limit_hours": True, "active_from": "08:00", "active_to": "23:00",
                   "timezone": "Europe/Paris", "quick_max_kb": "200", "retries": "1", "price_per_gb": "0.49", "multiplier": "4"},
    }
    r = c.post("/api/settings", json=form)
    assert r.status_code == 200 and r.json().get("ok"), r.text
    cfg = load_config(tmp_path / "config.yaml")
    s = cfg.schedule
    assert s.paused and s.quick_interval_min == 10 and s.times == ["00:00", "06:00", "12:00", "18:00"]
    assert s.active_hours == "08:00-23:00" and cfg.cost.multiplier == 4
    assert c.get("/api/map").json()["paused"] is True
    assert c.post("/api/pause", json={"paused": False}).json()["paused"] is False
    assert load_config(tmp_path / "config.yaml").schedule.paused is False


def test_active_hours_overnight():
    from datetime import datetime, timezone

    from site_checker.config import Schedule

    s = Schedule(active_hours="22:00-06:00", timezone="UTC")
    assert s.is_active(datetime(2026, 1, 1, 23, 0, tzinfo=timezone.utc))
    assert s.is_active(datetime(2026, 1, 1, 5, 0, tzinfo=timezone.utc))
    assert not s.is_active(datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc))
    assert not Schedule(paused=True).is_active(datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc))


def test_raw_line_saved_as_is(tmp_path, monkeypatch):
    c = _app(tmp_path, monkeypatch)
    raw = "core-residential.evomi.com:1000:bob:pw_country-AR_city-buenos.aires_isp-telecom"
    form = {
        "proxies": [{"id": "india-1", "country": "IN", "isp": "Jio", "address": "h.example:1000", "username": "u"},
                    {"id": "", "_key": "new-1", "country": "AR", "isp": "Telecom", "city": "Buenos Aires", "line": "  " + raw + " "},
                    {"id": "", "_key": "new-2", "country": "AR", "isp": "Claro", "line": "bob:pw_country-AR@core-residential.evomi.com:1000"}],
        "sites": [{"id": "s", "name": "S", "title": "", "main": "https://a.com", "backup": "", "proxies": ["india-1"]},
                  {"id": "", "name": "LatAm", "title": "", "main": "https://b.com", "backup": "", "proxies": ["new-1", "new-2"]}],
    }
    r = c.post("/api/settings", json=form)
    assert r.json().get("ok"), r.text
    env = (tmp_path / ".env").read_text()
    assert raw in env and "http://bob:pw_country-AR@core-residential.evomi.com:1000" in env
    cfg = load_config(tmp_path / "config.yaml")
    assert [p.password for p in cfg.proxies] == ["secret_country-IN", raw.split(":", 3)[3], "pw_country-AR"]
    assert [p.isp for p in cfg.proxies] == ["Jio", "Telecom", "Claro"]
    assert cfg.sites[0].proxies == ["india-1"] and cfg.sites[1].proxies == [p.id for p in cfg.proxies[1:]]
    # повторное сохранение без изменений ничего в строках не меняет
    html = c.get("/settings").text
    assert "pw_country-AR" not in html
    ids = [p.id for p in cfg.proxies]
    form["proxies"] = [{"id": ids[0], "country": "IN", "isp": "Jio", "address": "h.example:1000", "username": "u"},
                       {"id": ids[1], "country": "AR", "isp": "Telecom", "address": "core-residential.evomi.com:1000", "username": "bob"},
                       {"id": ids[2], "country": "AR", "isp": "Claro", "address": "core-residential.evomi.com:1000", "username": "bob"}]
    form["sites"][1]["id"], form["sites"][1]["proxies"] = cfg.sites[1].id, ids[1:]
    assert c.post("/api/settings", json=form).json().get("ok")
    cfg = load_config(tmp_path / "config.yaml")
    assert [p.password for p in cfg.proxies] == ["secret_country-IN", raw.split(":", 3)[3], "pw_country-AR"]
    assert cfg.sites[0].proxies == ["india-1"] and cfg.sites[1].proxies == ids[1:]


def test_scheme_plus_colon_line(tmp_path, monkeypatch):
    from site_checker.config import Proxy

    p = Proxy(id="x", proxy="http://core-residential.evomi.com:1000:bob:pw_country-AR_city-buenos.aires")
    assert (p.host, p.port, p.username, p.password) == ("core-residential.evomi.com", 1000, "bob", "pw_country-AR_city-buenos.aires")
    c = _app(tmp_path, monkeypatch)
    form = {"proxies": [{"id": "", "_key": "new-0", "country": "AR", "line": "http://core-residential.evomi.com:1000:bob:pw_country-AR"},
                        {"id": "", "country": "CO", "line": "nonsense-line"}],
            "sites": [{"id": "s", "name": "S", "main": "https://a.com", "proxies": ["new-0"]}]}
    r = c.post("/api/settings", json=form).json()
    assert not r.get("ok") and any("CO" in e for e in r["errors"])
    form["proxies"].pop()
    assert c.post("/api/settings", json=form).json().get("ok")
    assert load_config(tmp_path / "config.yaml").proxies[0].password == "pw_country-AR"
    assert "evomi.com:1000:bob:" in c.get("/settings/proxies").text


def test_fetch_html_measures_bytes(monkeypatch):
    import httpx

    from site_checker import http_check
    from site_checker.config import Proxy

    body = b"<html>" + b"x" * 5000 + b"</html>"
    monkeypatch.setattr(http_check, "_client", lambda proxy, t: httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=body))))
    r, html = http_check.fetch_html("https://a.com", Proxy(id="x"), 5)
    assert r.bytes_down == len(body) and len(html) == len(body)


def test_site_without_proxies_is_saved_but_flagged(tmp_path, monkeypatch):
    """Сайт без прокси сохраняется (на вкладке «Сайты» он помечен «не проверяется»), а сайт без зеркал нет."""
    c = _app(tmp_path, monkeypatch)
    r = c.post("/api/settings", json={"sites": [{"id": "s", "name": "S", "main": "https://a.com", "proxies": []}]}).json()
    assert r["ok"], r
    assert load_config(tmp_path / "config.yaml").sites[0].proxies == []
    r = c.post("/api/settings", json={"sites": [{"id": "s", "name": "S", "main": "", "proxies": ["india-1"]}]}).json()
    assert not r["ok"] and "S" in r["errors"][0]


def test_tabs_save_only_their_part(tmp_path, monkeypatch):
    """Вкладка «Прокси» шлёт только прокси, «Сайты» только сайты: остальное не трогается, .env не переписывается зря."""
    c = _app(tmp_path, monkeypatch, env="PROXY_INDIA=http://u:secret_country-IN@h.example:1000\n")
    env_before = (tmp_path / ".env").read_text(encoding="utf-8")
    # прокси: только подпись поменяли, плюс новый прокси из строки, привязанный к сайту из окна прокси
    form = {"proxies": [{"id": "india-1", "country": "IN", "isp": "Jio", "address": "h.example:1000", "username": "u", "_key": "india-1"},
                        {"id": "", "country": "", "line": "h.example:1000:u2:pw_country-AR_isp-claro", "_key": "new-0", "city": "Buenos Aires"}],
            "attach": {"new-0": ["s"]}}
    form["proxies"][1]["country"] = "AR"
    assert c.post("/api/settings", json=form).json()["ok"]
    assert (tmp_path / ".env").read_text(encoding="utf-8").startswith(env_before)  # строку india-1 не переписали
    raw = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
    assert raw["proxies"][0] == {"id": "india-1", "country": "IN", "isp": "Jio", "proxy": "${PROXY_INDIA}"}
    new_id = raw["proxies"][1]["id"]
    assert raw["sites"][0]["proxies"] == ["india-1", new_id] and raw["sites"][0]["mirrors"]["main"] == ["https://a.com"]
    # сайты: только сайты, прокси остаются
    r = c.post("/api/settings", json={"sites": [{"id": "s", "name": "S", "main": "a.com", "backup": "b.com", "proxies": [new_id]},
                                                {"id": "", "name": "Two", "main": "two.com", "proxies": ["india-1", "ghost"]}]}).json()
    assert r["ok"], r
    cfg = load_config(tmp_path / "config.yaml")
    assert [p.id for p in cfg.proxies] == ["india-1", new_id] and cfg.proxies[1].password == "pw_country-AR_isp-claro"
    assert cfg.sites[0].proxies == [new_id] and cfg.sites[1].proxies == ["india-1"] and cfg.sites[0].mirrors.backup == ["https://b.com"]
    # удаление прокси отвязывает его от сайтов
    r = c.post("/api/settings", json={"proxies": [{"id": "india-1", "country": "IN", "address": "h.example:1000", "username": "u"}]}).json()
    assert r["ok"], r
    cfg = load_config(tmp_path / "config.yaml")
    assert [p.id for p in cfg.proxies] == ["india-1"] and cfg.sites[0].proxies == [] and cfg.sites[1].proxies == ["india-1"]


def test_settings_tabs_render(tmp_path, monkeypatch):
    c = _app(tmp_path, monkeypatch)
    for tab, marker in (("", 'id="checksCard"'), ("/proxies", 'id="pxWin"'), ("/sites", 'id="stWin"'),
                        ("/access", 'id="adminUser"'), ("/alerts", 'id="alertsCard"')):
        html = c.get("/settings" + tab).text
        assert marker in html and 'class="stabs"' in html and "secret" not in html
    assert c.get("/settings/nope").headers.get("location", "/settings") == "/settings"
