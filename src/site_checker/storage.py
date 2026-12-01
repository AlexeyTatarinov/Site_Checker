"""История проверок в SQLite. Файл базы и скриншоты лежат в одной папке данных (data/)."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .models import CheckResult

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    trigger TEXT NOT NULL,            -- schedule | manual | cli | quick | alarm
    total INTEGER DEFAULT 0,
    done INTEGER DEFAULT 0,
    error TEXT
);
CREATE TABLE IF NOT EXISTS results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    ts TEXT NOT NULL,
    site_id TEXT NOT NULL,
    mirror TEXT NOT NULL,
    mirror_role TEXT NOT NULL,
    page TEXT NOT NULL,
    url TEXT NOT NULL,
    proxy_id TEXT NOT NULL,
    proxy_country TEXT,
    proxy_city TEXT,
    status TEXT NOT NULL,
    reasons TEXT,
    http_status INTEGER,
    exit_ip TEXT,
    geo_ok INTEGER,
    screenshot TEXT,                  -- путь относительно папки данных
    details TEXT,                     -- полный JSON результата
    kind TEXT NOT NULL DEFAULT 'full' -- full: браузер по расписанию/вручную, alarm: браузер по тревоге, quick: только HTML
);
CREATE INDEX IF NOT EXISTS ix_results_key ON results(site_id, mirror, page, proxy_id, id);
CREATE INDEX IF NOT EXISTS ix_results_run ON results(run_id);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Storage:
    def __init__(self, data_dir: str | Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.screens_dir = self.data_dir / "screenshots"
        self.db_path = self.data_dir / "checks.db"
        self._lock = threading.Lock()
        with self._conn() as c:
            c.executescript(SCHEMA)
            cols = {r["name"] for r in c.execute("PRAGMA table_info(results)")}
            if "kind" not in cols:  # база от старой версии
                c.execute("ALTER TABLE results ADD COLUMN kind TEXT NOT NULL DEFAULT 'full'")
            c.execute("CREATE INDEX IF NOT EXISTS ix_results_kind ON results(kind, site_id, mirror, page, proxy_id, id)")

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # --- запись ---
    def start_run(self, trigger: str, total: int) -> int:
        with self._lock, self._conn() as c:
            cur = c.execute("INSERT INTO runs(started_at, trigger, total) VALUES (?,?,?)", (_now(), trigger, total))
            return int(cur.lastrowid)

    def finish_run(self, run_id: int, error: str | None = None) -> None:
        with self._lock, self._conn() as c:
            c.execute("UPDATE runs SET finished_at=?, error=? WHERE id=?", (_now(), error, run_id))

    def add_result(self, run_id: int, r: CheckResult, kind: str = "full") -> int:
        shot = r.browser.screenshot
        if shot:
            try:
                shot = str(Path(shot).resolve().relative_to(self.data_dir.resolve()))
            except ValueError:
                pass
        with self._lock, self._conn() as c:
            c.execute(
                """INSERT INTO results(run_id, ts, site_id, mirror, mirror_role, page, url, proxy_id,
                   proxy_country, proxy_city, status, reasons, http_status, exit_ip, geo_ok, screenshot, details, kind)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run_id, r.timestamp, r.site_id, r.mirror, r.mirror_role, r.page, r.url, r.proxy_id,
                    r.proxy_country, r.proxy_city, r.status.value, "; ".join(r.reasons),
                    r.browser.status_code or r.http.status_code, r.geo.exit_ip,
                    None if r.geo.matches_expected is None else int(r.geo.matches_expected),
                    shot, json.dumps(r.to_dict(), ensure_ascii=False), kind,
                ),
            )
            c.execute("UPDATE runs SET done = done + 1 WHERE id=?", (run_id,))
            return int(c.execute("SELECT last_insert_rowid()").fetchone()[0])

    def mark_interrupted_runs(self) -> None:
        """После перезапуска сервера незавершённые прогоны помечаем как прерванные."""
        with self._lock, self._conn() as c:
            c.execute("UPDATE runs SET finished_at=?, error='прервано перезапуском' WHERE finished_at IS NULL", (_now(),))

    # --- чтение ---
    def last_runs(self, n: int = 10) -> list[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (n,))]

    def latest_results(self, kinds: tuple[str, ...] = ("full", "alarm", "quick")) -> list[dict]:
        """Последний результат заданных видов для каждой комбинации сайт × зеркало × страница × прокси."""
        marks = ",".join("?" * len(kinds))
        with self._conn() as c:
            rows = c.execute(
                f"""SELECT r.* FROM results r
                   JOIN (SELECT MAX(id) AS id FROM results WHERE kind IN ({marks})
                         GROUP BY site_id, mirror, page, proxy_id) m ON m.id = r.id""",
                kinds,
            )
            return [dict(r) for r in rows]

    def effective_latest(self) -> dict[tuple, dict]:
        """Текущее состояние каждой пары для карты и таблицы.

        Основа: последняя браузерная проверка (в ней скриншот и полная картина).
        Если после неё быстрая проверка увидела проблему, показываем быструю: это тревога.
        Если быстрая всё ещё видит проблему, а браузерная после неё сказала «Доступен», верим браузерной.
        """
        key = lambda r: (r["site_id"], r["mirror"], r["page"], r["proxy_id"])  # noqa: E731
        full = {key(r): r for r in self.latest_results(("full", "alarm"))}
        quick = {key(r): r for r in self.latest_results(("quick",))}
        out = dict(full)
        for k, q in quick.items():
            f = full.get(k)
            if f is None or (q["id"] > f["id"] and q["status"] != "Accessible"):
                out[k] = q
        return out

    def last_browser_check_ts(self, site_id: str, mirror: str, page: str, proxy_id: str) -> str | None:
        with self._conn() as c:
            row = c.execute(
                """SELECT MAX(ts) AS ts FROM results WHERE kind IN ('full','alarm')
                   AND site_id=? AND mirror=? AND page=? AND proxy_id=?""",
                (site_id, mirror, page, proxy_id),
            ).fetchone()
            return row["ts"] if row else None

    def result(self, rid: int) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM results WHERE id=?", (rid,)).fetchone()
            return dict(row) if row else None

    def history(self, site_id: str, mirror: str, page: str, proxy_id: str, n: int = 30) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                """SELECT id, ts, status, reasons, http_status, screenshot, kind FROM results
                   WHERE site_id=? AND mirror=? AND page=? AND proxy_id=? ORDER BY id DESC LIMIT ?""",
                (site_id, mirror, page, proxy_id, n),
            )
            return [dict(r) for r in rows]

    def run_results(self, run_id: int) -> list[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM results WHERE run_id=? ORDER BY id", (run_id,))]
