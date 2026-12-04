"""Пишет status.json для страницы «Обновление» (вызывается из updater.sh от root).

Папка update/ принадлежит программе, поэтому пишем безопасно: старый файл читаем без перехода по
ссылкам, новый создаём через mkstemp и переименовываем (подложенная ссылка просто заменяется).
Аргументы: путь к папке, затем пары ключ=значение. Значения current/previous вида "hash|date|subject",
available = путь к файлу со строками того же вида, log = путь к журналу (берутся последние строки).
"""
import json
import os
import sys
import tempfile
from datetime import datetime, timezone


def commit(s):
    h, _, rest = s.partition("|")
    d, _, subj = rest.partition("|")
    return {"commit": h, "date": d, "subject": subj[:200]} if h else {}


def main():
    folder = sys.argv[1]
    if os.path.islink(folder) or not os.path.isdir(folder):
        return
    path = os.path.join(folder, "status.json")
    st = {}
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, encoding="utf-8") as f:
            st = json.load(f)
        if not isinstance(st, dict):
            st = {}
    except (OSError, ValueError):
        st = {}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for arg in sys.argv[2:]:
        k, _, v = arg.partition("=")
        if k in ("current", "previous"):
            st[k] = commit(v)
        elif k == "available":
            rows = []
            if v and os.path.isfile(v):
                with open(v, encoding="utf-8", errors="replace") as f:
                    rows = [commit(ln.rstrip("\n")) for ln in f if ln.strip()]
            st[k] = rows[:30]
        elif k == "log":
            try:
                with open(v, encoding="utf-8", errors="replace") as f:
                    st[k] = "".join(f.readlines()[-80:])
            except OSError:
                st[k] = ""
        elif k in ("started_at", "finished_at", "checked_at") and v == "now":
            st[k] = now
        elif k in ("state", "step", "error", "branch", "started_at", "finished_at", "checked_at"):
            st[k] = v
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".status-", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


if __name__ == "__main__":
    main()
