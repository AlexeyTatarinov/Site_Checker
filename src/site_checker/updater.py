"""Кнопка «Обновить» на сервере.

Программа сама себя НЕ обновляет и доступа к Docker не имеет: так даже взломанный дашборд не получит
власть над сервером. Она только кладёт просьбу в файл, а обновляет служба сервера (deploy/updater.sh,
запускается systemd от root, когда файл появляется):

    <папка config.yaml>/update/request.json   программа -> сервер: {"action": "check" | "update"}
    <папка config.yaml>/update/status.json    сервер -> программа: ход обновления, версии, журнал

Служба принимает только эти два слова. Откуда скачивать (репозиторий, ветка) задаёт сервер, а не
дашборд. Если новая версия не запустилась, служба сама возвращает прежнюю.

Работает только там, где задано SITE_CHECKER_UPDATER=1 (так делает deploy/docker-compose.yml).
На Windows кнопки нет: обновление там через start.bat.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

ACTIONS = ("check", "update")
STALE_REQUEST_S = 600  # просьба лежит 10 минут и никто её не взял: служба на сервере не работает


def enabled() -> bool:
    return os.environ.get("SITE_CHECKER_UPDATER", "").strip().lower() in ("1", "true", "yes", "on")


def version() -> dict:
    """Версия, из которой собран работающий образ (вписывается при сборке)."""
    raw = os.environ.get("BRAVERAVE_VERSION", "").strip()
    commit, _, date = raw.partition(" ")
    return {"commit": commit or "dev", "date": date}


def folder(config_path: str | Path) -> Path:
    return Path(config_path).resolve().parent / "update"


def read_status(config_path: str | Path) -> dict:
    f = folder(config_path) / "status.json"
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def pending(config_path: str | Path) -> dict | None:
    f = folder(config_path) / "request.json"
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    data["stale"] = time.time() - float(data.get("ts") or 0) > STALE_REQUEST_S
    return data


def request(config_path: str | Path, action: str, who: str = "admin") -> bool:
    """Положить просьбу для службы сервера. False, если уже идёт другая."""
    if action not in ACTIONS:
        raise ValueError("unknown action")
    d = folder(config_path)
    d.mkdir(parents=True, exist_ok=True)
    p = pending(config_path)
    if p and not p["stale"]:
        return False
    if read_status(config_path).get("state") in ("checking", "updating", "rolling_back"):
        return False
    tmp = d / f".request-{os.getpid()}.tmp"
    tmp.write_text(json.dumps({"action": action, "ts": time.time(), "by": who}), encoding="utf-8")
    tmp.replace(d / "request.json")  # атомарно: служба не прочитает половину файла
    return True


def view(config_path: str | Path) -> dict:
    st = read_status(config_path)
    cur = version()
    avail = st.get("available") if isinstance(st.get("available"), list) else []
    return {
        "enabled": enabled(),
        "running": cur,
        "status": st,
        "available": avail[:30],
        "pending": pending(config_path),
        "busy": st.get("state") in ("checking", "updating", "rolling_back"),
    }
