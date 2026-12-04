"""Кнопка «Обновить»: только администратору, только где включено, только просьба в файл."""

import json
import os
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from site_checker import updater
from tests.test_security import _app, _login

ROOT = Path(__file__).resolve().parents[1]
JSON = {"Content-Type": "application/json"}


def test_hidden_when_not_enabled(tmp_path, monkeypatch):
    monkeypatch.delenv("SITE_CHECKER_UPDATER", raising=False)
    c = _login(_app(tmp_path, monkeypatch), "admin")
    assert c.get("/update").status_code == 404
    assert c.post("/api/update/check", headers=JSON, content="{}").status_code == 404
    assert "/update" not in c.get("/").text


def test_admin_requests_update(tmp_path, monkeypatch):
    monkeypatch.setenv("SITE_CHECKER_UPDATER", "1")
    monkeypatch.setenv("BRAVERAVE_VERSION", "abc1234 2026-12-04T10:00:00+00:00")
    app = _app(tmp_path, monkeypatch)
    c = _login(app, "admin")
    assert "/update" in c.get("/").text
    page = c.get("/update")
    assert page.status_code == 200 and "abc1234" in page.text

    assert c.post("/api/update/check").status_code == 415  # обычной формой нельзя, только fetch с JSON
    assert c.post("/api/update/reboot", headers=JSON, content="{}").status_code == 404
    r = c.post("/api/update/check", headers=JSON, content="{}")
    assert r.status_code == 200 and r.json()["pending"]["action"] == "check"
    req = json.loads((tmp_path / "update" / "request.json").read_text())
    assert req["action"] == "check"
    assert c.post("/api/update/update", headers=JSON, content="{}").status_code == 409  # одна просьба за раз

    # Служба сервера взяла просьбу и пишет ход обновления.
    (tmp_path / "update" / "request.json").unlink()
    (tmp_path / "update" / "status.json").write_text(json.dumps({"state": "updating", "step": "сборка"}))
    v = c.get("/api/update").json()
    assert v["busy"] and v["running"]["commit"] == "abc1234"
    assert c.post("/api/update/update", headers=JSON, content="{}").status_code == 409


def test_viewer_and_other_sites_cannot(tmp_path, monkeypatch):
    monkeypatch.setenv("SITE_CHECKER_UPDATER", "1")
    app = _app(tmp_path, monkeypatch)
    v = _login(app, "viewer")
    assert v.get("/update").status_code in (303, 403)
    assert v.post("/api/update/update", headers=JSON, content="{}").status_code in (303, 401, 403)
    a = _login(app, "admin")
    r = a.post("/api/update/update", headers={**JSON, "Origin": "https://evil.example"}, content="{}")
    assert r.status_code == 403
    assert not (tmp_path / "update" / "request.json").exists()
    anon = TestClient(app, follow_redirects=False)
    assert anon.post("/api/update/update", headers=JSON, content="{}").status_code in (303, 401, 403)


def test_stale_request_can_be_replaced(tmp_path):
    cfg = tmp_path / "config.yaml"
    assert updater.request(cfg, "check")
    f = tmp_path / "update" / "request.json"
    f.write_text(json.dumps({"action": "check", "ts": 0}))
    assert updater.pending(cfg)["stale"]
    assert updater.request(cfg, "update")


def test_status_writer_does_not_follow_symlinks(tmp_path):
    folder = tmp_path / "update"
    folder.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    os.symlink(victim, folder / "status.json")
    av = tmp_path / "av.txt"
    av.write_text("abc123|2026-12-04T10:00:00+00:00|Новая кнопка\n")
    subprocess.run([sys.executable, "-I", str(ROOT / "deploy" / "status_write.py"), str(folder),
                    "state=checked", f"available={av}", "checked_at=now", "current=def456|2026-12-03|Было"], check=True)
    assert victim.read_text() == "keep me"
    st = json.loads((folder / "status.json").read_text())
    assert not (folder / "status.json").is_symlink()
    assert st["state"] == "checked" and st["available"][0]["subject"] == "Новая кнопка"
    assert st["current"]["commit"] == "def456"
