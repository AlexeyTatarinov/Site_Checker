from fastapi.testclient import TestClient

from site_checker.web import create_app

CFG = """
schedule: {times: [], quick_interval_min: 10, paused: true}
proxies:
  - {id: in-1, country: IN, proxy: ""}
sites:
  - id: s
    name: S
    mirrors: {main: [https://a.com]}
    pages: [{path: /, min_text_length: 200}]
    proxies: [in-1]
"""


def test_quick_button_runs_while_paused(tmp_path, monkeypatch):
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    (tmp_path / "config.yaml").write_text(CFG, encoding="utf-8")
    app = create_app(tmp_path / "config.yaml", tmp_path / "data", enable_scheduler=False)
    calls = []
    from site_checker import scheduler

    monkeypatch.setattr(scheduler, "run_quick", lambda cfg, st, log=None: calls.append(cfg) or (None, [("job", "r")]))
    monkeypatch.setattr(scheduler, "run_all", lambda *a, **k: calls.append("browser"))
    c = TestClient(app)
    assert 'action="/run-quick"' in c.get("/").text
    c.post("/run-quick", follow_redirects=False)
    import time

    for _ in range(50):
        if calls:
            break
        time.sleep(0.02)
    time.sleep(0.05)
    assert len(calls) == 1 and calls[0] != "browser"  # только лёгкая, без браузера
