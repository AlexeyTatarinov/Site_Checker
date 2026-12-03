import time

import httpx
from fastapi.testclient import TestClient

from site_checker.config import Config
from site_checker.mirror_changes import apply_changes, ingest, parse_pairs, propose
from site_checker.scheduler import RunManager
from site_checker import slack_watch
from site_checker.slack_watch import poll_once
from site_checker.storage import Storage
from site_checker.web import create_app

CFG = {
    "proxies": [{"id": "ar1", "country": "AR"}, {"id": "br1", "country": "BR"}, {"id": "in1", "country": "IN"}],
    "sites": [
        {"id": "olasbet", "mirrors": {"main": ["http://olasbet019.com", "http://olasbet31.com", "http://olasbet723.com"]},
         "proxies": ["ar1"]},
        {"id": "olasbet-brazil", "mirrors": {"main": ["http://olasbet019.com", "http://olasbet723.com"]},
         "proxies": ["ar1", "br1"]},
        {"id": "9winz", "mirrors": {"main": ["https://www.9winz.com", "https://www.9winz019.com"]}, "proxies": ["in1"]},
    ],
}

CFG_YAML = """
proxies: [{id: ar1, country: AR}, {id: br1, country: BR}]
sites:
  - id: olasbet
    mirrors: {main: [http://olasbet019.com, http://olasbet31.com, http://olasbet723.com]}
    proxies: [ar1]
  - id: olasbet-brazil
    mirrors: {main: [http://olasbet019.com, http://olasbet723.com]}
    proxies: [ar1, br1]
"""

EXTRACT = """Актуальные домены OlasBet
Живые (поток):
AR main olasbet044
AR native app olasbet31
BR main olasbet723
Резерв DNS: 467/260/426 (main), 93 (native)
CRM транзит: olas-tr1.xyz, olas-tr2.xyz
"""


def cfg():
    return Config.model_validate(CFG)


def test_parse_pairs_formats():
    assert parse_pairs("поменяли 019 → 044") == [("019", "044")]
    assert parse_pairs("0.19 -> 0.44, 0.20->0.45") == [("0.19", "0.44"), ("0.20", "0.45")]
    assert parse_pairs("заменили olasbet019.com на olasbet044.com.") == [("olasbet019.com", "olasbet044.com")]
    assert parse_pairs("<http://olasbet019.com|olasbet019.com> => <http://olasbet044.com>") == [
        ("http://olasbet019.com", "http://olasbet044.com")]
    assert parse_pairs("всем привет, сегодня без изменений") == []


def test_swap_covers_all_sites_sharing_the_mirror():
    assert "напишите бренд" in propose(cfg(), "019 → 044")[0].problem  # 019 есть у olasbet и у 9winz
    p = propose(cfg(), "OlasBet: 019 → 044")
    assert len(p) == 1 and p[0].ok and p[0].action == "replace"
    assert p[0].old_url == "http://olasbet019.com" and p[0].new_url == "http://olasbet044.com"
    assert p[0].sites == ["olasbet", "olasbet-brazil"]


def test_swap_rejects_foreign_domain_and_unknown():
    p = propose(cfg(), "olasbet019.com → evil-site.com\nzzz.com → yyy.com\n019 → 9winz777")
    assert "не похож на домен бренда" in p[0].problem
    assert "не найден" in p[1].problem
    assert "019" in p[2].raw and "нескольким" in p[2].problem  # 019 есть и у olasbet, и у 9winz


def test_extract_live_reserve_crm():
    p = propose(cfg(), EXTRACT)
    live = [x for x in p if x.action == "add"]
    assert [x.new_url for x in live] == ["http://olasbet044.com"]  # 31 и 723 уже проверяются
    assert live[0].label == "AR main" and live[0].sites == ["olasbet", "olasbet-brazil"]
    reserve = sorted(x.new_url for x in p if x.action == "reserve")
    assert reserve == ["http://olasbet260.com", "http://olasbet426.com", "http://olasbet467.com", "http://olasbet93.com"]
    crm = sorted(x.new_url for x in p if x.action == "crm")
    assert crm == ["https://olas-tr1.xyz", "https://olas-tr2.xyz"]


def test_extract_country_narrows_sites():
    p = propose(cfg(), "BR main olasbet811")
    assert p[0].action == "add" and p[0].sites == ["olasbet-brazil"]


def test_chatter_with_numbers_is_ignored():
    assert propose(cfg(), "olasbet лагает с 15 до 16, проверьте") == []


def test_random_link_is_not_a_mirror():
    p = propose(cfg(), "Живые: смотрите https://docs.google.com/abc и olasbet044")
    adds = [x for x in p if x.action == "add"]
    assert [x.new_url for x in adds if x.ok] == ["http://olasbet044.com"]
    assert any("не похож" in (x.problem or "") for x in adds)


def test_apply_replace_and_add():
    c = cfg()
    out = apply_changes(c, [
        {"action": "replace", "sites": "", "old_url": "http://olasbet019.com", "new_url": "http://olasbet044.com"},
        {"action": "add", "sites": "olasbet", "old_url": None, "new_url": "http://olasbet055.com"},
        {"action": "reserve", "sites": "", "old_url": None, "new_url": "http://olasbet467.com"},
    ])
    assert out.sites[0].mirrors.main == ["http://olasbet044.com", "http://olasbet31.com", "http://olasbet723.com",
                                         "http://olasbet055.com"]
    assert out.sites[1].mirrors.main[0] == "http://olasbet044.com"
    assert "http://olasbet055.com" not in out.sites[1].mirrors.main
    assert c.sites[0].mirrors.main[0] == "http://olasbet019.com"


def test_nothing_applies_automatically(tmp_path):
    (tmp_path / "config.yaml").write_text(CFG_YAML)
    st = Storage(tmp_path / "data")
    m = RunManager(tmp_path / "config.yaml", st)
    ingest(m.config(), st, "019 → 044", "manual")
    assert m.config().sites[0].mirrors.main[0] == "http://olasbet019.com"
    ch = st.mirror_changes(("proposed",))[0]
    st.update_mirror_change(ch["id"], status="applied")
    assert m.config().sites[0].mirrors.main[0] == "http://olasbet044.com"
    st.update_mirror_change(ch["id"], status="reverted")
    assert m.config().sites[0].mirrors.main[0] == "http://olasbet019.com"
    # повтор того же предложения не дублируется, пока первое ждёт решения
    ingest(m.config(), st, "019 → 044", "manual")
    ingest(m.config(), st, "019 → 044", "manual")
    assert len(st.mirror_changes(("proposed",))) == 1


def _slack_client(msgs, seen=None):
    def handler(req):
        if seen is not None:
            seen.append(req)
        assert req.headers["authorization"] == "Bearer xoxb-test-123456"
        if req.url.path.endswith("auth.test"):
            return httpx.Response(200, json={"ok": True, "team": "Team", "user": "braverave"})
        assert req.url.params["channel"] == "C0123ABCD"
        return httpx.Response(200, json={"ok": True, "messages": msgs, "has_more": False})
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_slack_off_by_default(tmp_path, monkeypatch):
    monkeypatch.setenv("SLACK_TOKEN", "xoxb-test-123456")
    (tmp_path / "config.yaml").write_text(CFG_YAML)
    m = RunManager(tmp_path / "config.yaml", Storage(tmp_path / "data"))
    seen = []
    assert m.config().slack.enabled is False
    assert poll_once(m, _slack_client([], seen)) == 0 and seen == []


def test_slack_poll_creates_proposals_only(tmp_path, monkeypatch):
    monkeypatch.setenv("SLACK_TOKEN", "xoxb-test-123456")
    (tmp_path / "config.yaml").write_text(CFG_YAML + "slack: {enabled: true, channel: C0123ABCD, backfill_hours: 1}\n")
    st = Storage(tmp_path / "data")
    m = RunManager(tmp_path / "config.yaml", st)
    now = time.time()
    msgs = [
        {"ts": f"{now - 10:.6f}", "user": "U1", "text": "019 → 044"},
        {"ts": f"{now - 20:.6f}", "user": "U2", "subtype": "channel_join", "text": "joined 31 → 32"},
        {"ts": f"{now - 30:.6f}", "user": "U3", "text": "всем привет"},
    ]
    client = _slack_client(msgs)
    assert poll_once(m, client) == 2
    assert m.config().sites[0].mirrors.main[0] == "http://olasbet019.com"  # не применено само
    props = st.mirror_changes(("proposed",))
    assert len(props) == 1 and props[0]["author"] == "U1" and props[0]["link"].startswith("https://slack.com/archives/C0123ABCD/p")
    assert poll_once(m, client) == 0  # позиция запомнена


def test_slack_error_is_explained(tmp_path, monkeypatch):
    monkeypatch.setenv("SLACK_TOKEN", "xoxb-test-123456")
    (tmp_path / "config.yaml").write_text(CFG_YAML + "slack: {enabled: true, channel: C0123ABCD}\n")
    m = RunManager(tmp_path / "config.yaml", Storage(tmp_path / "data"))
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"ok": False, "error": "not_in_channel"})))
    try:
        poll_once(m, client)
        raise AssertionError("должна быть ошибка")
    except slack_watch.SlackError as e:
        assert "/invite @BraveRave" in str(e)


def test_web_flow(tmp_path, monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("SLACK_TOKEN", raising=False)
    (tmp_path / "config.yaml").write_text(CFG_YAML)
    app = create_app(tmp_path / "config.yaml", tmp_path / "data", enable_scheduler=False)
    st = app.state.storage
    c = TestClient(app)
    assert "Slack" in c.get("/domains").text
    pv = c.post("/domains/paste", data={"text": EXTRACT, "action": "preview"})
    assert "olasbet044" in pv.text and st.mirror_changes() == []
    c.post("/domains/paste", data={"text": EXTRACT, "action": "propose"})
    props = st.mirror_changes(("proposed",))
    add = next(p for p in props if p["action"] == "add")
    # админ выбирает: новое живое зеркало заменяет olasbet019
    c.post(f"/domains/{add['id']}/apply", data={"target": "http://olasbet019.com"})
    cfg = app.state.manager.config()
    assert cfg.sites[0].mirrors.main[0] == "http://olasbet044.com" and cfg.sites[1].mirrors.main[0] == "http://olasbet044.com"
    page = c.get("/domains").text
    assert "olasbet467" in page  # резерв ждёт решения
    c.post(f"/domains/{add['id']}/undo")
    assert app.state.manager.config().sites[0].mirrors.main[0] == "http://olasbet019.com"
    rej = next(p for p in props if p["action"] == "crm")
    c.post(f"/domains/{rej['id']}/reject")
    assert st.mirror_change(rej["id"])["status"] == "rejected"
    # настройки Slack: токен уходит в .env, в config.yaml его нет, на страницу не выводится
    r = c.post("/domains/slack", data={"enabled": "1", "channel": "c0123abcd", "token": "xoxb-1111-2222-secretvalue",
                                       "poll_interval_s": "60", "backfill_hours": "24"})
    assert r.status_code == 200
    assert "secretvalue" not in (tmp_path / "config.yaml").read_text()
    assert "SLACK_TOKEN=xoxb-1111-2222-secretvalue" in (tmp_path / ".env").read_text()
    assert app.state.manager.config().slack.enabled and app.state.manager.config().slack.channel == "C0123ABCD"
    assert "secretvalue" not in c.get("/domains").text
    bad = c.post("/domains/slack", data={"channel": "C0123ABCD", "token": "hello"})
    assert "xoxb" in bad.text
    assert "Request to Install" in c.get("/domains/guide").text
    assert "channels:history" in c.get("/domains/manifest.yaml").text
    api = c.post("/api/mirror-changes", json={"text": "31 → 32", "source": "telegram", "ref": "1"}).json()
    assert api[0]["proposed"] and api[0]["new"] == "http://olasbet32.com"


def test_viewer_cannot_see_domains(tmp_path, monkeypatch):
    from site_checker import auth

    monkeypatch.setenv("ADMIN_PASSWORD", "Adm1nPassw0rdX")
    monkeypatch.setenv("VIEWER_PASSWORD", "V1ewerPassw0rdY")
    (tmp_path / "config.yaml").write_text(CFG_YAML)
    app = create_app(tmp_path / "config.yaml", tmp_path / "data", enable_scheduler=False)
    c = TestClient(app)
    c.post("/login", data={"username": auth.viewer_user(), "password": "V1ewerPassw0rdY"})
    r = c.get("/domains", follow_redirects=False)
    assert r.status_code == 303
    assert c.post("/api/mirror-changes", json={"text": "019 → 044"}).status_code == 403


def test_reserve_labels_per_group_and_no_duplicate_after_swap(tmp_path):
    p = propose(cfg(), "OlasBet резерв DNS: 467/260 (main), 93 (native)")
    assert {(x.new_url, x.label) for x in p} == {("http://olasbet467.com", "main"), ("http://olasbet260.com", "main"),
                                                ("http://olasbet93.com", "native")}
    (tmp_path / "config.yaml").write_text(CFG_YAML)
    st = Storage(tmp_path / "data")
    m = RunManager(tmp_path / "config.yaml", st)
    ingest(m.config(), st, "OlasBet: 019 → 044", "slack", "1")
    ingest(m.config(), st, "Живые: AR main olasbet044", "manual")
    assert [c["action"] for c in st.mirror_changes(("proposed",))] == ["replace"]
