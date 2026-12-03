"""Файл журнала data/logs/braverave.log: что проверялось, чем закончилось, ошибки прокси, вес трафика.

Пишется по кругу (5 файлов по 2 МБ), поэтому не разрастается. Пароли прокси из .env в журнал не попадают:
перед записью они заменяются на ***.
"""

from __future__ import annotations

import logging
import os
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_NAME = "braverave.log"


def _secrets() -> list[str]:
    out = []
    for k, v in os.environ.items():
        if not v or not (k.startswith("PROXY") or k.endswith(("PASSWORD", "TOKEN"))):
            continue
        out.append(v)
        m = re.match(r"^(?:\w+://)?(?:[^:@]+:([^@]+)@|[^:]+:\d+:[^:]+:(.+)$)", v)
        if m and (m.group(1) or m.group(2)):
            out.append(m.group(1) or m.group(2))
    return sorted({s for s in out if len(s) >= 6}, key=len, reverse=True)


# Логин:пароль внутри адреса: http://user:pass@host → http://***@host
_URL_CREDS = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@")


def mask(text: str, extra: list[str] | tuple[str, ...] = ()) -> str:
    for s in _all_secrets(extra):
        text = text.replace(s, "***")
    return _URL_CREDS.sub(r"\1***@", text)


def _all_secrets(extra=()) -> list[str]:
    out = set(_secrets()) | {e for e in extra if e and len(e) >= 4}
    return sorted(out, key=len, reverse=True)


def scrub(obj, extra: list[str] | tuple[str, ...] = ()):
    """То же, что mask, но для целых ответов (словари и списки): пароли прокси не уходят на страницы."""
    secrets_ = _all_secrets(extra)

    def walk(x):
        if isinstance(x, str):
            for s in secrets_:
                if s in x:
                    x = x.replace(s, "***")
            return _URL_CREDS.sub(r"\1***@", x) if "@" in x else x
        if isinstance(x, dict):
            return {k: walk(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [walk(v) for v in x]
        return x

    return walk(obj)


class _MaskFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = mask(record.getMessage())
        record.args = None
        return True


def log_path(data_dir) -> Path:
    return Path(data_dir) / "logs" / LOG_NAME


def setup_file_log(data_dir) -> Path:
    path = log_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    if any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        return path
    h = RotatingFileHandler(path, maxBytes=2_000_000, backupCount=4, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    h.addFilter(_MaskFilter())
    root.addHandler(h)
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    return path


def tail(data_dir, lines: int = 400) -> str:
    path = log_path(data_dir)
    if not path.exists():
        return ""
    with path.open("rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 400_000))
        data = f.read().decode("utf-8", errors="replace")
    return mask("\n".join(data.splitlines()[-lines:]))
