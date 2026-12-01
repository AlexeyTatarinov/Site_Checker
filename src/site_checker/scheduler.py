"""Запуск прогонов: по расписанию (несколько раз в день) и вручную с дашборда."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import Config, Schedule, load_config
from .runner import run_all
from .storage import Storage

log = logging.getLogger("site_checker")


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
        self.running = False
        self.last_error: str | None = None

    def config(self) -> Config:
        return load_config(self.config_path)

    def start(self, trigger: str) -> bool:
        with self._lock:
            if self.running:
                return False
            self.running = True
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


class Scheduler(threading.Thread):
    def __init__(self, manager: RunManager):
        super().__init__(daemon=True)
        self.manager = manager
        self._stop = threading.Event()
        self.next_at: datetime | None = None

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                schedule = self.manager.config().schedule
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
                    if not self.manager.start("schedule"):
                        log.warning("прошлый прогон ещё идёт, пропускаю этот запуск")
                    break
                self._stop.wait(min(left, 60))
                if datetime.now().astimezone() >= self.next_at:
                    continue  # время пришло: запуск на следующем шаге цикла
                try:
                    if next_run_time(datetime.now().astimezone(), self.manager.config().schedule) != self.next_at:
                        break
                except Exception:  # noqa: BLE001
                    pass
