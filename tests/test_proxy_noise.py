from datetime import datetime, timedelta, timezone

from site_checker import http_check, quick
from site_checker.config import Config
from site_checker.mapdata import build_map, hide_proxy_issues
from site_checker.models import BrowserResult, CheckResult, GeoResult, HttpResult, Status
from site_checker.storage import Storage

CFG = {
    "proxies": [{"id": "ar", "country": "AR", "proxy": "h.example:1000:u:p"}],
    "sites": [{"id": "s", "name": "S", "mirrors": {"main": ["http://a.com"]}, "pages": [{"path": "/"}], "proxies": ["ar"]}],
}


def _res(job, status, reasons, ts):
    return CheckResult(timestamp=ts, site_id=job.site.id, mirror=job.mirror, mirror_role="main", page=job.page.label,
                       url=job.url, proxy_id="ar", proxy_country="AR", proxy_city="", geo=GeoResult(ok=True, country="AR"),
                       http=HttpResult(status_code=200), browser=BrowserResult(loaded=True), status=status, reasons=reasons)


def test_failure_confirmed_only_when_control_passes(monkeypatch):
    cfg = Config.model_validate(CFG)
    job = cfg.jobs()[0]
    geo = GeoResult(ok=True, country="AR", matches_expected=True)
    monkeypatch.setattr(quick, "fetch_html", lambda *a, **k: (HttpResult(status_code=403, bytes_down=3000), "<title>403</title>"))
    monkeypatch.setattr(quick, "control_check", lambda p, t: (False, "timeout"))
    r = quick.quick_check(job, cfg, geo)
    assert r.status == Status.INCONCLUSIVE and r.reasons[0].startswith("проблема с прокси")
    monkeypatch.setattr(quick, "control_check", lambda p, t: (True, "HTTP 204"))
    r = quick.quick_check(job, cfg, geo)
    assert r.status == Status.INACCESSIBLE and any("подтверждено" in x for x in r.reasons)
    calls = iter([(HttpResult(status_code=403, bytes_down=3000), "x"), (HttpResult(status_code=200, bytes_down=9000), "<title>ok</title>" + "t" * 500)])
    monkeypatch.setattr(quick, "fetch_html", lambda *a, **k: next(calls))
    r = quick.quick_check(job, cfg, geo)
    assert r.status == Status.ACCESSIBLE


def test_proxy_hiccup_keeps_last_good_and_viewer_sees_no_proxy_noise(tmp_path):
    cfg = Config.model_validate(CFG)
    job = cfg.jobs()[0]
    st = Storage(tmp_path)
    now = datetime.now(timezone.utc)
    rid = st.start_run("quick", 1)
    st.add_result(rid, _res(job, Status.ACCESSIBLE, ["ок"], (now - timedelta(minutes=20)).isoformat(timespec="seconds")), "quick")
    st.add_result(rid, _res(job, Status.INCONCLUSIVE, ["проблема с прокси: 503"], now.isoformat(timespec="seconds")), "quick")
    snap = build_map(cfg, st, lambda ts: ts)
    m = snap["links"][0]["mirrors"][0]
    assert m["state"] == "ok" and m["proxy_note"] and snap["summary"]["problems"] == 0 and snap["summary"]["proxy"] == 1
    v = hide_proxy_issues(snap)
    assert v["summary"]["proxy"] == 0 and "proxy_note" not in v["links"][0]["mirrors"][0] and v["dots"][0]["proxy_reason"] is None


def test_proxy_alert_after_threshold(tmp_path):
    from site_checker import notify

    cfg = Config.model_validate({**CFG, "schedule": {"proxy_alert_min": 30}})
    job = cfg.jobs()[0]
    st = Storage(tmp_path)
    now = datetime.now(timezone.utc)
    rid = st.start_run("quick", 1)
    st.add_result(rid, _res(job, Status.ACCESSIBLE, ["ок"], (now - timedelta(minutes=50)).isoformat(timespec="seconds")), "quick")
    st.add_result(rid, _res(job, Status.INCONCLUSIVE, ["проблема с прокси: 503"], (now - timedelta(minutes=40)).isoformat(timespec="seconds")), "quick")
    assert notify.proxy_alerts(cfg, st) == []  # 10 минут сбоя < 30
    st.add_result(rid, _res(job, Status.INCONCLUSIVE, ["проблема с прокси: 503"], now.isoformat(timespec="seconds")), "quick")
    a = notify.proxy_alerts(cfg, st)
    assert len(a) == 1 and a[0]["minutes"] >= 49
    assert len(notify.check_and_notify(cfg, st)) == 1
    st.add_result(rid, _res(job, Status.ACCESSIBLE, ["ок"], (now + timedelta(minutes=1)).isoformat(timespec="seconds")), "quick")
    assert notify.proxy_alerts(cfg, st) == []
