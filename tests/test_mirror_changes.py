import json

import httpx
from fastapi.testclient import TestClient

from site_checker.config import Config
from site_checker.mirror_changes import apply_changes, ingest, parse_pairs, resolve_text
from site_checker.scheduler import RunManager
from site_checker.slack_watch import poll_once
from site_checker.storage import Storage
from site_checker.web import create_app

CFG = {
    "proxies": [{"id": "p1"}],
    "sites": [
        {"id": "a", "mirrors": {"main": ["https://brand0.19.com", "https://brand-a2.com"], "backup": ["https://a-bk.net"]},
         "proxies": ["p1"]},
        {"id": "b", "mirrors": {"main": ["https://bbb7.org/"], "backup": []}, "proxies": ["p1"]},
    ],
}

CFG_YAML = """
proxies: [{id: p1}]
sites:
  - id: a
    mirrors: {main: [https://brand0.19.com, https://brand-a2.com], backup: [https://a-bk.net]}
    proxies: [p1]
"""


def cfg():
    return Config.model_validate(CFG)


def test_parse_pairs_formats():
    assert parse_pairs("поменяли 0.19 → 0.44") == [("0.19", "0.44")]
    assert parse_pairs("0.19 -> 0.44, 0.20->0.45") == [("0.19", "0.44"), ("0.20", "0.45")]
    assert parse_pairs("заменили brand-a2.com на brand-a9.com.") == [("brand-a2.com", "brand-a9.com")]
    assert parse_pairs("<https://a-bk.net|a-bk.net> => <https://a-new.net>") == [("https://a-bk.net", "https://a-new.net")]
    assert parse_pairs("всем привет, сегодня без изменений") == []


def test_resolve_fragment_and_full_domain():
    r = resolve_text(cfg(), "0.19 → 0.44\nbrand-a2.com -> brand-a9.io\nbbb7 → bbb8")
    assert [x.ok for x in r] == [True, True, True]
    assert r[0].new_url == "https://brand0.44.com" and r[0].site_id == "a" and r[0].role == "main"
    assert r[1].new_url == "https://brand-a9.io"
    assert r[2].new_url == "https://bbb8.org" and r[2].site_id == "b"


def test_resolve_problems():
    r = resolve_text(cfg(), "zzz.com → yyy.com\nbrand → brand9\nbrand-a2.com → a-bk.net")
    assert "не найден" in r[0].problem
    assert "нескольким" in r[1].problem and len(r[1].candidates) == 2
    assert "уже есть" in r[2].problem


def test_apply_chain_and_original_untouched():
    c = cfg()
    out = apply_changes(c, [
        {"site_id": "a", "old_url": "https://brand0.19.com", "new_url": "https://brand0.44.com"},
        {"site_id": "a", "old_url": "https://brand0.44.com", "new_url": "https://brand0.50.com"},
    ])
    assert out.sites[0].mirrors.main[0] == "https://brand0.50.com"
    assert c.sites[0].mirrors.main[0] == "https://brand0.19.com"


def test_manager_applies_and_revert(tmp_path):
    (tmp_path / "config.yaml").write_text(CFG_YAML)
    st = Storage(tmp_path / "data")
    m = RunManager(tmp_path / "config.yaml", st)
    ingest(m.config(), st, "0.19 → 0.44", "manual")
    ingest(m.config(), st, "0.44 → 0.50", "manual")
    assert m.config().sites[0].mirrors.main[0] == "https://brand0.50.com"
    assert {j.mirror for j in m.config().jobs()} >= {"https://brand0.50.com"}
    last = st.mirror_changes()[0]
    st.set_mirror_change_status(last["id"], "reverted")
    assert m.config().sites[0].mirrors.main[0] == "https://brand0.44.com"


def test_slack_poll(tmp_path, monkeypatch):
    monkeypatch.setenv("SLACK_TOKEN", "xoxp-test")
    (tmp_path / "config.yaml").write_text(CFG_YAML + "slack: {channel: C123, token: '${SLACK_TOKEN}', backfill_hours: 1}\n")
    st = Storage(tmp_path / "data")
    m = RunManager(tmp_path / "config.yaml", st)
    import time
    now = time.time()
    msgs = [
        {"ts": f"{now - 10:.6f}", "user": "U1", "text": "0.19 → 0.44"},
        {"ts": f"{now - 20:.6f}", "user": "U2", "subtype": "channel_join", "text": "joined 1.1 → 2.2"},
    ]
    seen = []

    def handler(req):
        seen.append(req)
        assert req.headers["authorization"] == "Bearer xoxp-test"
        assert req.url.params["channel"] == "C123"
        return httpx.Response(200, json={"ok": True, "messages": msgs, "has_more": False})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert poll_once(m, client) == 1
    assert m.config().sites[0].mirrors.main[0] == "https://brand0.44.com"
    # повторный опрос: те же сообщения старше сохранённой позиции, ничего не применяется дважды
    assert poll_once(m, client) == 0
    assert len(st.mirror_changes()) == 1 and st.mirror_changes()[0]["author"] == "U1"


def test_slack_error_reported(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(CFG_YAML + "slack: {channel: C123, token: xoxp-bad}\n")
    m = RunManager(tmp_path / "config.yaml", Storage(tmp_path / "data"))
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"ok": False, "error": "not_in_channel"})))
    try:
        poll_once(m, client)
        raise AssertionError("должна быть ошибка")
    except Exception as e:  # noqa: BLE001
        assert "not_in_channel" in str(e)


def test_web_paste_and_api(tmp_path, monkeypatch):
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    (tmp_path / "config.yaml").write_text(CFG_YAML)
    app = create_app(tmp_path / "config.yaml", tmp_path / "data", enable_scheduler=False)
    c = TestClient(app)
    pv = c.post("/mirrors/paste", data={"text": "0.19 → 0.44", "action": "preview"})
    assert "применится" in pv.text and "brand0.44.com" in pv.text
    assert app.state.storage.mirror_changes() == []
    c.post("/mirrors/paste", data={"text": "0.19 → 0.44", "action": "apply"})
    page = c.get("/mirrors").text
    assert "применена" in page and "https://brand0.44.com" in page
    r = c.post("/api/mirror-changes", json={"text": "a-bk.net → a-bk2.net", "source": "telegram", "ref": "1"}).json()
    assert r[0]["applied"] and r[0]["new"] == "https://a-bk2.net"
    assert c.post("/api/mirror-changes", json={"text": "a-bk.net → a-bk2.net", "source": "telegram", "ref": "1"}).json() == []
    cid = app.state.storage.mirror_changes()[0]["id"]
    c.post(f"/mirrors/{cid}/revert")
    assert "откачена" in c.get("/mirrors").text
    assert json.dumps(c.get("/api/latest").json()) == "[]"
