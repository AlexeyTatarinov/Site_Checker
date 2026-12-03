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
CREATE TABLE IF NOT EXISTS mirror_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    action TEXT NOT NULL DEFAULT 'replace', -- replace | add | reserve | crm | none
    kind TEXT NOT NULL DEFAULT 'live',      -- live | reserve | crm
    sites TEXT,                       -- id сайтов через запятую (пусто = все, где есть старое зеркало)
    label TEXT,                       -- «AR main», «резерв (main)»
    old_url TEXT,
    new_url TEXT,
    status TEXT NOT NULL,             -- proposed | applied | rejected | reverted | unresolved | ignored
    problem TEXT,                     -- почему не понял (для unresolved)
    probe TEXT,                       -- результат пробной лёгкой проверки нового домена
    source TEXT NOT NULL,             -- slack | manual | api
    source_ref TEXT,                  -- ts сообщения в Slack, чтобы не разобрать дважды
    link TEXT,                        -- ссылка на сообщение в Slack
    message TEXT,
    author TEXT,
    decided_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_mirror_changes_ref ON mirror_changes(source, source_ref);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


HOLD_HOURS = 3  # сколько часов держим последний подтверждённый результат, пока прокси сбоит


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
    def start_run(self, trigger: str, total: int, started_at: str | None = None) -> int:
        with self._lock, self._conn() as c:
            cur = c.execute("INSERT INTO runs(started_at, trigger, total) VALUES (?,?,?)", (started_at or _now(), trigger, total))
            return int(cur.lastrowid)

    def finish_run(self, run_id: int, error: str | None = None, finished_at: str | None = None) -> None:
        with self._lock, self._conn() as c:
            c.execute("UPDATE runs SET finished_at=?, error=? WHERE id=?", (finished_at or _now(), error, run_id))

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

    def latest_results(self, kinds: tuple[str, ...] = ("full", "alarm", "quick"), at: str | None = None,
                       conclusive: bool = False) -> list[dict]:
        """Последний результат заданных видов для каждой комбинации сайт × зеркало × страница × прокси.

        at: ISO-время в UTC; тогда берётся состояние на этот момент (для машины времени).
        """
        marks = ",".join("?" * len(kinds))
        cond, args = "", list(kinds)
        if at:
            cond = " AND ts <= ?"
            args.append(at)
        if conclusive:
            cond += " AND status != 'Inconclusive'"
        with self._conn() as c:
            rows = c.execute(
                f"""SELECT r.* FROM results r
                   JOIN (SELECT MAX(id) AS id FROM results WHERE kind IN ({marks}){cond}
                         GROUP BY site_id, mirror, page, proxy_id) m ON m.id = r.id""",
                args,
            )
            return [dict(r) for r in rows]

    def problem_rows(self, since: str) -> list[dict]:
        """Все не-«Доступен» результаты начиная с since (для полосы истории)."""
        with self._conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT ts, status, reasons FROM results WHERE ts >= ? AND status != 'Accessible' ORDER BY ts", (since,))]

    def traffic(self, since: str) -> dict:
        """Трафик лёгких проверок через прокси с момента since: число проверок и байты (оценка снизу)."""
        with self._conn() as c:
            row = c.execute(
                """SELECT COUNT(*) AS n, SUM(COALESCE(json_extract(details, '$.http.bytes_down'), 0)) AS b,
                          COUNT(json_extract(details, '$.http.bytes_down')) AS m
                   FROM results WHERE kind = 'quick' AND ts >= ?""", (since,)).fetchone()
            full = c.execute("SELECT COUNT(*) AS n FROM results WHERE kind != 'quick' AND ts >= ?", (since,)).fetchone()
            return {"quick": row["n"] or 0, "quick_bytes": int(row["b"] or 0), "measured": row["m"] or 0,
                    "browser": full["n"] or 0}

    def proxy_health(self) -> dict[str, dict]:
        """По каждому прокси: время последнего результата, последнего подтверждённого и первого вообще."""
        with self._conn() as c:
            rows = c.execute(
                """SELECT proxy_id, MAX(ts) AS last, MIN(ts) AS first,
                          MAX(CASE WHEN status != 'Inconclusive' THEN ts END) AS good
                   FROM results GROUP BY proxy_id""").fetchall()
            out = {r["proxy_id"]: dict(r) for r in rows}
            for pid, d in out.items():
                row = c.execute("SELECT reasons FROM results WHERE proxy_id=? ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
                d["reason"] = row["reasons"] if row else ""
            return out

    def time_range(self) -> tuple[str | None, str | None]:
        with self._conn() as c:
            row = c.execute("SELECT MIN(ts) AS a, MAX(ts) AS b FROM results").fetchone()
            return row["a"], row["b"]

    def add_many(self, run_id: int, items: list[tuple[CheckResult, str]]) -> None:
        """Пакетная запись (для демо и импорта)."""
        rows = []
        for r, kind in items:
            shot = r.browser.screenshot
            if shot:
                try:
                    shot = str(Path(shot).resolve().relative_to(self.data_dir.resolve()))
                except ValueError:
                    pass
            rows.append((
                run_id, r.timestamp, r.site_id, r.mirror, r.mirror_role, r.page, r.url, r.proxy_id,
                r.proxy_country, r.proxy_city, r.status.value, "; ".join(r.reasons),
                r.browser.status_code or r.http.status_code, r.geo.exit_ip,
                None if r.geo.matches_expected is None else int(r.geo.matches_expected),
                shot, json.dumps(r.to_dict(), ensure_ascii=False), kind,
            ))
        with self._lock, self._conn() as c:
            c.executemany(
                """INSERT INTO results(run_id, ts, site_id, mirror, mirror_role, page, url, proxy_id,
                   proxy_country, proxy_city, status, reasons, http_status, exit_ip, geo_ok, screenshot, details, kind)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                rows,
            )
            c.execute("UPDATE runs SET done = done + ? WHERE id=?", (len(rows), run_id))

    def effective_latest(self, at: str | None = None) -> dict[tuple, dict]:
        """Текущее состояние каждой пары для карты и таблицы.

        Основа: последняя браузерная проверка (в ней скриншот и полная картина).
        Если после неё быстрая проверка увидела проблему, показываем быструю: это тревога.
        Если быстрая всё ещё видит проблему, а браузерная после неё сказала «Доступен», верим браузерной.
        """
        key = lambda r: (r["site_id"], r["mirror"], r["page"], r["proxy_id"])  # noqa: E731
        full = {key(r): r for r in self.latest_results(("full", "alarm"), at)}
        quick = {key(r): r for r in self.latest_results(("quick",), at)}
        out = dict(full)
        for k, q in quick.items():
            f = full.get(k)
            if f is None or (q["id"] > f["id"] and q["status"] != "Accessible"):
                out[k] = q
        # Если последняя проверка не удалась из-за прокси, показываем последний подтверждённый результат
        # (не старше HOLD_HOURS), а сбой прокси прикладываем пометкой для администратора.
        stale = [k for k, r in out.items() if r["status"] == "Inconclusive"]
        if stale:
            good = {key(r): r for r in self.latest_results(("full", "alarm", "quick"), at, conclusive=True)}
            from datetime import datetime, timedelta

            for k in stale:
                g = good.get(k)
                if g and datetime.fromisoformat(out[k]["ts"]) - datetime.fromisoformat(g["ts"]) <= timedelta(hours=HOLD_HOURS):
                    out[k] = {**g, "_proxy_note": out[k]["reasons"], "_proxy_ts": out[k]["ts"]}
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

    # --- замены зеркал (см. mirror_changes.py) ---
    def add_mirror_change(self, *, action, kind, sites, label, old_url, new_url, status, problem, source,
                          source_ref, message, author=None, ts: str | None = None, link: str | None = None) -> int:
        with self._lock, self._conn() as c:
            cur = c.execute(
                """INSERT INTO mirror_changes(ts, action, kind, sites, label, old_url, new_url, status, problem,
                   source, source_ref, link, message, author) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (ts or _now(), action, kind, sites, label, old_url, new_url, status, problem,
                 source, source_ref, link, message, author),
            )
            return int(cur.lastrowid)

    def seen_source_ref(self, source: str, ref: str) -> bool:
        with self._conn() as c:
            return c.execute("SELECT 1 FROM mirror_changes WHERE source=? AND source_ref=? LIMIT 1",
                             (source, ref)).fetchone() is not None

    def open_change_keys(self) -> set[tuple[str, str, str]]:
        """Предложения, которые уже ждут решения или применены: второй раз их не предлагаем."""
        with self._conn() as c:
            return {(r["action"], r["old_url"] or "", r["new_url"] or "") for r in c.execute(
                "SELECT action, old_url, new_url FROM mirror_changes WHERE status IN ('proposed','applied')")}

    def active_mirror_changes(self) -> list[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM mirror_changes WHERE status='applied' ORDER BY id")]

    def mirror_changes(self, statuses: tuple[str, ...] | None = None, n: int = 300) -> list[dict]:
        with self._conn() as c:
            if statuses:
                marks = ",".join("?" * len(statuses))
                rows = c.execute(f"SELECT * FROM mirror_changes WHERE status IN ({marks}) ORDER BY id DESC LIMIT ?",
                                 (*statuses, n))
            else:
                rows = c.execute("SELECT * FROM mirror_changes WHERE status != 'ignored' ORDER BY id DESC LIMIT ?", (n,))
            return [dict(r) for r in rows]

    def count_proposed(self) -> int:
        with self._conn() as c:
            return int(c.execute("SELECT COUNT(*) FROM mirror_changes WHERE status='proposed'").fetchone()[0])

    def mirror_change(self, cid: int) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM mirror_changes WHERE id=?", (cid,)).fetchone()
            return dict(r) if r else None

    def update_mirror_change(self, cid: int, **fields) -> None:
        allowed = {"status", "action", "old_url", "sites", "probe", "decided_at"}
        sets = {k: v for k, v in fields.items() if k in allowed}
        if not sets:
            return
        with self._lock, self._conn() as c:
            c.execute(f"UPDATE mirror_changes SET {', '.join(k + '=?' for k in sets)} WHERE id=?", (*sets.values(), cid))

    def kv_get(self, k: str) -> str | None:
        with self._conn() as c:
            r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
            return r["v"] if r else None

    def kv_set(self, k: str, v: str) -> None:
        with self._lock, self._conn() as c:
            c.execute("INSERT INTO kv(k, v) VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))
