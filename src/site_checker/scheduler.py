"""Запуск прогонов: по расписанию (несколько раз в день) и вручную с дашборда."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import Config, Schedule, load_config
from .runner import run_all, run_quick
from .classify import PROXY_ISSUE_PREFIXES
from .storage import Storage

log = logging.getLogger("site_checker")


class ConfigError(Exception):
    """config.yaml или .env не заполнены или с ошибкой: дашборд отправляет на страницу «Настройки»."""


def next_run_time(now: datetime, schedule: Schedule) -> datetime:
    """Ближайшее время из расписания строго после now (now с часовым поясом)."""
    tz = ZoneInfo(schedule.timezone)
    local = now.astimezone(tz)
    for day in range(0, 2):
        d = (local + timedelta(days=day)).date()
        for t in schedule.times:
            h, m = map(int, t.split(":"))
            cand = datetime(d.year, d.month, d.day, h, m, tzinfo=tz)
            if cand > local:
                return cand
    raise ValueError("пустое расписание")


class RunManager:
    """Следит, чтобы одновременно шёл только один прогон. Конфиг перечитывается перед каждым прогоном."""

    def __init__(self, config_path: str | Path, storage: Storage):
        self.config_path = Path(config_path)
        self.storage = storage
        self._lock = threading.Lock()
        self.running = False          # идёт браузерная проверка (плановая, ручная или по тревоге)
        self.quick_running = False
        self.last_error: str | None = None
        self.running_since: float | None = None   # для проверки «не зависла ли полная проверка»
        self.quick_since: float | None = None

    def config(self) -> Config:
        try:
            return load_config(self.config_path)
        except Exception as e:  # noqa: BLE001
            raise ConfigError(str(e)) from e

    def start(self, trigger: str) -> bool:
        if self.config().demo:
            return False
        with self._lock:
            if self.running:
                return False
            self.running = True
            self.running_since = time.monotonic()
        threading.Thread(target=self._run, args=(trigger,), daemon=True).start()
        return True

    def _run(self, trigger: str) -> None:
        try:
            cfg = self.config()
            run_all(cfg, self.storage, trigger=trigger, log=log.info)
            self.last_error = None
        except Exception as e:  # noqa: BLE001
            self.last_error = f"{type(e).__name__}: {e}"
            log.exception("прогон упал")
        finally:
            self.running = False
            self.running_since = None

    def start_quick(self) -> bool:
        """Кнопка «Лёгкая проверка»: один круг лёгких проверок вручную, работает и на паузе, без скриншотов."""
        if self.config().demo or self.quick_running:
            return False
        threading.Thread(target=self.run_quick_and_alarm, kwargs={"manual": True}, daemon=True).start()
        return True

    def run_quick_and_alarm(self, manual: bool = False) -> None:
        """Быстрая проверка всех пар; где нашлась проблема, сразу браузер со скриншотом (с лимитом частоты)."""
        cfg = self.config()
        if cfg.demo or self.quick_running or (not manual and not cfg.schedule.is_active(datetime.now().astimezone())):
            return
        self.quick_running = True
        self.quick_since = time.monotonic()
        try:
            _, bad = run_quick(cfg, self.storage, log=log.info)
            try:
                from .notify import check_and_notify

                check_and_notify(cfg, self.storage)
            except Exception:  # noqa: BLE001
                log.exception("проверка предупреждений о прокси упала")
            if manual or not cfg.schedule.alarm_enabled:
                return
            cooldown = timedelta(minutes=cfg.schedule.alarm_cooldown_min)
            now = datetime.now().astimezone()
            alarm_jobs = []
            for job, r in bad:
                if r.status.value == "Inconclusive" or any(x.startswith(PROXY_ISSUE_PREFIXES) for x in r.reasons):
                    continue  # прокси не работает: браузер через него тоже ничего не покажет
                last = self.storage.last_browser_check_ts(*job.key)
                if last and now - datetime.fromisoformat(last) < cooldown:
                    continue
                alarm_jobs.append(job)
            if not alarm_jobs:
                return
            with self._lock:
                if self.running:
                    log.info("тревога: идёт полная проверка, она покроет и эти пары")
                    return
                self.running = True
                self.running_since = time.monotonic()
                self.quick_since = None  # лёгкая часть закончилась, дальше браузер по тревоге (его меряет running_since)
            try:
                log.warning("тревога: %d пар, запускаю проверку в браузере", len(alarm_jobs))
                run_all(cfg, self.storage, trigger="alarm", log=log.info, jobs=alarm_jobs, kind="alarm")
            finally:
                self.running = False
                self.running_since = None
        except Exception:  # noqa: BLE001
            log.exception("быстрая проверка упала")
        finally:
            self.quick_running = False
            self.quick_since = None

    # Когда считать проверку зависшей (тогда /healthz отвечает 503, и на сервере сторож перезапускает
    # программу). Главное правило: 10 минут без единого шага. Один шаг (одна пара или гео одного прокси)
    # даже при мёртвом прокси укладывается в ~4 минуты, а зависший браузер шагов не делает совсем.
    # Плюс общий предел на случай, если шаги идут, но проверка почему-то не кончается.
    NO_PROGRESS_S = 10 * 60
    MAX_QUICK_S = 30 * 60
    MAX_FULL_S = 60 * 60

    def problem(self) -> str | None:
        now = time.monotonic()
        idle = now - self.storage.last_progress
        for since, what, cap in ((self.running_since, "полная", self.MAX_FULL_S), (self.quick_since, "лёгкая", self.MAX_QUICK_S)):
            if not since:
                continue
            if now - since > self.NO_PROGRESS_S and idle > self.NO_PROGRESS_S:
                return f"{what} проверка зависла: {int(idle / 60)} мин без единого шага"
            if now - since > cap:
                return f"{what} проверка идёт уже {int((now - since) / 60)} мин"
        return None


class QuickScheduler(threading.Thread):
    """Быстрая проверка каждые quick_interval_min минут."""

    def __init__(self, manager: RunManager):
        super().__init__(daemon=True, name="quick-checks")
        self.manager = manager
        self._stop = threading.Event()
        self.next_at: datetime | None = None
        # Для /healthz: идут ли лёгкие проверки по плану. На паузе и вне часов работы не считается.
        self.active = False
        self.interval_min = 0
        self.last_done = time.monotonic()

    def stop(self) -> None:
        self._stop.set()

    def overdue(self) -> str | None:
        """Лёгкие проверки должны идти, а последняя закончилась больше 2,5 интервалов назад."""
        if not self.active or self.interval_min <= 0:
            return None
        m = getattr(self, "manager", None)
        if m and m.quick_since:
            return None  # проверка идёт прямо сейчас: за неё отвечает правило «без единого шага»
        limit = max(2.5 * self.interval_min * 60, 15 * 60)
        late = time.monotonic() - self.last_done
        if late > limit:
            return f"лёгкие проверки не запускаются: последняя закончилась {int(late / 60)} мин назад (интервал {self.interval_min} мин)"
        return None

    def run(self) -> None:
        self._stop.wait(30)  # дать серверу спокойно стартовать
        last_run: datetime | None = None
        while not self._stop.is_set():
            try:
                sch = self.manager.config().schedule
                interval = sch.quick_interval_min
                active = sch.is_active(datetime.now().astimezone())
            except Exception:  # noqa: BLE001
                interval, active = 0, False
            # Настройки перечитываются каждые 20 секунд: пауза, интервал и часы работы действуют сразу.
            if interval <= 0 or not active:
                self.next_at = None
                self.active = False
                self._stop.wait(20)
                continue
            if not self.active:  # только что сняли с паузы или начались часы работы: отсчёт с этого момента
                self.last_done = time.monotonic()
            self.active, self.interval_min = True, interval
            now = datetime.now().astimezone()
            due = last_run + timedelta(minutes=interval) if last_run else now
            if now >= due:
                last_run = now
                self.next_at = now + timedelta(minutes=interval)
                self.manager.run_quick_and_alarm()
                self.last_done = time.monotonic()
            else:
                self.next_at = due
            self._stop.wait(20)


class Scheduler(threading.Thread):
    def __init__(self, manager: RunManager):
        super().__init__(daemon=True, name="schedule")
        self.manager = manager
        self._stop = threading.Event()
        self.next_at: datetime | None = None

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                schedule = self.manager.config().schedule
                if not schedule.times:
                    # Расписание пустое: полные проверки только по кнопке «Проверить сейчас».
                    self.next_at = None
                    self._stop.wait(60)
                    continue
                self.next_at = next_run_time(datetime.now().astimezone(), schedule)
            except Exception:  # noqa: BLE001
                log.exception("не удалось прочитать расписание, повтор через минуту")
                self._stop.wait(60)
                continue
            log.info("следующий прогон: %s", self.next_at.isoformat())
            # Спим короткими шагами, чтобы подхватывать изменения расписания в конфиге.
            while not self._stop.is_set():
                left = (self.next_at - datetime.now().astimezone()).total_seconds()
                if left <= 0:
                    if not self.manager.config().schedule.is_active(datetime.now().astimezone()):
                        log.info("плановая проверка пропущена: пауза или вне часов работы")
                    elif not self.manager.start("schedule"):
                        log.warning("прошлый прогон ещё идёт, пропускаю этот запуск")
                    break
                self._stop.wait(min(left, 60))
                if datetime.now().astimezone() >= self.next_at:
                    continue  # время пришло: запуск на следующем шаге цикла
                try:
                    sch = self.manager.config().schedule
                    if not sch.times or next_run_time(datetime.now().astimezone(), sch) != self.next_at:
                        break
                except Exception:  # noqa: BLE001
                    pass


class ReportWriter(threading.Thread):
    """Раз в сутки сохраняет отчёт за вчера в data/reports/ГГГГ-ММ-ДД.json."""

    def __init__(self, manager: RunManager):
        super().__init__(daemon=True, name="reports-cleanup")
        self.manager = manager
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        import json

        from .report import daily_report

        while not self._stop.is_set():
            try:
                cfg = self.manager.config()
                tz = ZoneInfo(cfg.schedule.timezone)
                yesterday = datetime.now(tz).date() - timedelta(days=1)
                out = self.manager.storage.data_dir / "reports" / f"{yesterday.isoformat()}.json"
                if not out.exists():
                    out.parent.mkdir(parents=True, exist_ok=True)
                    fmt = lambda ts: datetime.fromisoformat(ts).astimezone(tz).strftime("%d.%m %H:%M") if ts else ""  # noqa: E731
                    rep = daily_report(cfg, self.manager.storage, yesterday, fmt)
                    out.write_text(json.dumps(rep, ensure_ascii=False), encoding="utf-8")
                    log.info("сохранён отчёт %s", out)
            except Exception:  # noqa: BLE001
                log.exception("не удалось сохранить ежедневный отчёт")
            self._prune()
            self._stop.wait(600)

    _last_prune: float = 0.0

    def _prune(self) -> None:
        """Раз в сутки удаляет старую историю и скриншоты, если задано SITE_CHECKER_KEEP_DAYS (на сервере 90)."""
        import os

        try:
            days = int(os.environ.get("SITE_CHECKER_KEEP_DAYS") or 0)
            shots = int(os.environ.get("SITE_CHECKER_KEEP_SHOTS_DAYS") or days)
        except ValueError:
            return
        if days <= 0 and shots <= 0 or time.monotonic() - self._last_prune < 86400 and self._last_prune:
            return
        self._last_prune = time.monotonic()
        try:
            out = self.manager.storage.prune(days, shots)
            if any(out.values()):
                log.info("очистка старше %s дн. (скриншоты %s дн.): прогонов %d, результатов %d, папок скриншотов %d",
                         days, shots, out["runs"], out["results"], out["shot_dirs"])
        except Exception:  # noqa: BLE001
            log.exception("очистка старой истории не удалась")
