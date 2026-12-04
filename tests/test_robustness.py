"""Надёжность на сервере: очистка старой истории и проверка «не зависла ли программа»."""

import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from site_checker.storage import Storage
from tests.test_security import _add_result, _app


def _old_run(st: Storage, days_ago: int) -> int:
    ts = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat(timespec="seconds")
    rid = st.start_run("cli", 1, started_at=ts)
    st.finish_run(rid, finished_at=ts)
    d = st.screens_dir / f"run_{rid:05d}"
    d.mkdir(parents=True)
    (d / "a.png").write_bytes(b"png")
    with sqlite3.connect(st.db_path) as c:
        c.execute("INSERT INTO results(run_id, ts, site_id, mirror, mirror_role, page, url, proxy_id, status, screenshot) "
                  "VALUES (?, ?, 's', 'm', 'main', '/', 'u', 'p', 'Accessible', ?)", (rid, ts, f"screenshots/run_{rid:05d}/a.png"))
    return rid


def test_prune_removes_only_old(tmp_path):
    st = Storage(tmp_path)
    old, mid, new = _old_run(st, 120), _old_run(st, 40), _old_run(st, 1)
    orphan = st.screens_dir / "run_09999"
    orphan.mkdir()
    long_ago = time.time() - 200 * 86400
    os.utime(orphan, (long_ago, long_ago))

    out = st.prune(90, 30)
    assert out["runs"] == 1 and out["results"] == 1
    assert not (st.screens_dir / f"run_{old:05d}").exists()
    assert not (st.screens_dir / f"run_{mid:05d}").exists()  # скриншоты старше 30 дней
    assert (st.screens_dir / f"run_{new:05d}" / "a.png").exists()
    assert not orphan.exists()
    with sqlite3.connect(st.db_path) as c:
        rows = dict(c.execute("SELECT run_id, screenshot FROM results"))
    assert old not in rows and rows[mid] is None and rows[new].endswith("a.png")


def test_prune_off_by_default(tmp_path):
    st = Storage(tmp_path)
    _old_run(st, 400)
    assert st.prune(0, 0) == {"runs": 0, "results": 0, "shot_dirs": 0}


def test_healthz_reports_stuck_check(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    c = TestClient(app)
    assert c.get("/healthz").status_code == 200
    m = app.state.manager
    m.running_since = time.monotonic() - m.MAX_FULL_S - 60
    r = c.get("/healthz")
    assert r.status_code == 503 and "полная проверка" in r.json()["problem"]
    m.running_since = None
    m.quick_since = time.monotonic() - m.MAX_QUICK_S - 60
    assert c.get("/healthz").status_code == 503
    m.quick_since = None
    _add_result(app, [])
    assert c.get("/healthz").status_code == 200


def test_hang_is_no_progress_not_slowness(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    c = TestClient(app)
    m = app.state.manager
    now = time.monotonic()
    # Идёт 25 минут, но шаги делаются: медленная, а не зависшая.
    m.running_since = now - 25 * 60
    m.storage.last_progress = now - 60
    assert c.get("/healthz").status_code == 200
    # 11 минут ни одного шага: зависла.
    m.storage.last_progress = now - 11 * 60
    r = c.get("/healthz")
    assert r.status_code == 503 and "без единого шага" in r.json()["problem"]
    # Лёгкая: то же правило.
    m.running_since = None
    m.quick_since = now - 12 * 60
    assert c.get("/healthz").status_code == 503
    m.storage.touch()
    assert c.get("/healthz").status_code == 200


def test_quick_checks_overdue_but_not_on_pause():
    from site_checker.scheduler import QuickScheduler

    q = QuickScheduler.__new__(QuickScheduler)
    q.active, q.interval_min, q.last_done = True, 10, time.monotonic() - 26 * 60
    assert "не запускаются" in q.overdue()
    q.last_done = time.monotonic() - 20 * 60
    assert q.overdue() is None
    q.active, q.last_done = False, time.monotonic() - 10 * 3600  # пауза: не считается
    assert q.overdue() is None
