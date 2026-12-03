import sqlite3
import zipfile

import pytest

from site_checker.backup import make_backup, restore_backup
from site_checker.cli import main
from site_checker.storage import Storage


def _setup(tmp_path):
    src = tmp_path / "win"
    data = src / "data"
    Storage(data)  # создаёт базу со схемой
    (src / "config.yaml").write_text("sites: []\nproxies: []\n", encoding="utf-8")
    (src / ".env").write_text("ADMIN_PASSWORD=Kolibri-2026\r\nPROXY_A=h:1:u:p\r\n", encoding="utf-8")
    (data / ".session_secret").write_text("abc", encoding="utf-8")
    (data / "screenshots" / "run_00001").mkdir(parents=True)
    (data / "screenshots" / "run_00001" / "a.png").write_bytes(b"\x89PNG fake")
    (data / "reports").mkdir()
    (data / "reports" / "2026-12-02.json").write_text("{}", encoding="utf-8")
    (data / "logs").mkdir()
    (data / "logs" / "braverave.log").write_text("secret log", encoding="utf-8")
    with sqlite3.connect(data / "checks.db") as c:
        c.execute("INSERT INTO runs(started_at, trigger) VALUES ('2026-12-02T10:00:00', 'test')")
        c.execute("INSERT INTO results(run_id, ts, site_id, mirror, mirror_role, page, url, proxy_id, status, screenshot) "
                  "VALUES (1, '2026-12-02T10:00:00', 's', 'm', 'main', '/', 'u', 'p', 'ok', 'screenshots\\run_00001\\a.png')")
    return src, data


def test_backup_and_restore_roundtrip(tmp_path):
    src, data = _setup(tmp_path)
    out = make_backup(src / "config.yaml", data, tmp_path / "b.zip")
    names = set(zipfile.ZipFile(out).namelist())
    assert {"config.yaml", ".env", "data/checks.db", "data/.session_secret",
            "data/screenshots/run_00001/a.png", "data/reports/2026-12-02.json"} <= names
    assert not any("logs" in n for n in names)

    dst = tmp_path / "vps"
    restore_backup(out, dst / "config.yaml", dst / "data")
    assert (dst / ".env").read_text(encoding="utf-8").startswith("ADMIN_PASSWORD=Kolibri-2026")
    assert (dst / "data" / "screenshots" / "run_00001" / "a.png").is_file()
    with sqlite3.connect(dst / "data" / "checks.db") as c:
        assert c.execute("SELECT screenshot FROM results").fetchone()[0] == "screenshots/run_00001/a.png"


def test_restore_refuses_to_overwrite_without_force(tmp_path):
    src, data = _setup(tmp_path)
    out = make_backup(src / "config.yaml", data, tmp_path / "b.zip", screens=False)
    assert not any("screenshots" in n for n in zipfile.ZipFile(out).namelist())
    with pytest.raises(FileExistsError):
        restore_backup(out, src / "config.yaml", data)
    done = restore_backup(out, src / "config.yaml", data, force=True)
    assert any(d.startswith("прежние") for d in done)
    assert list(src.glob("before-restore-*/config.yaml"))


def test_restore_ignores_unexpected_and_unsafe_files(tmp_path):
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("config.yaml", "sites: []\n")
        z.writestr("../evil.txt", "x")
        z.writestr("data/../../evil2.txt", "x")
        z.writestr("start.bat", "evil")
    dst = tmp_path / "vps"
    restore_backup(bad, dst / "config.yaml", dst / "data")
    assert (dst / "config.yaml").is_file()
    assert not (tmp_path / "evil.txt").exists() and not (dst / "start.bat").exists()


def test_cli_backup_restore(tmp_path, capsys):
    src, data = _setup(tmp_path)
    out = tmp_path / "x.zip"
    assert main(["--config", str(src / "config.yaml"), "--data", str(data), "backup", "--out", str(out)]) == 0
    dst = tmp_path / "vps"
    assert main(["--config", str(dst / "config.yaml"), "--data", str(dst / "data"), "restore", str(out)]) == 0
    assert main(["--config", str(dst / "config.yaml"), "--data", str(dst / "data"), "restore", str(out)]) == 2
