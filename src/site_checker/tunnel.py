"""Временная публичная ссылка через Cloudflare Quick Tunnel (trycloudflare.com).

Нужна для тестового показа людям из других стран: сервер слушает только 127.0.0.1, а программа
cloudflared открывает к нему исходящее соединение и получает адрес вида https://xxx.trycloudflare.com.
Регистрация в Cloudflare не нужна. Ссылка меняется при каждом запуске и перестаёт работать, когда
окно программы закрыто.
"""

from __future__ import annotations

import atexit
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

log = logging.getLogger(__name__)

RELEASES = "https://github.com/cloudflare/cloudflared/releases/latest/download/"
URL_RE = re.compile(r"https://[a-z0-9][a-z0-9-]*\.trycloudflare\.com")

_state: dict = {"url": None, "proc": None, "error": None}


def public_url() -> str | None:
    """Публичная ссылка, если туннель уже поднят (для страницы «Настройки»)."""
    return _state["url"]


def share_mode() -> bool:
    return _state["proc"] is not None


def _asset() -> tuple[str, str]:
    """(имя файла в релизе, имя файла у нас)."""
    machine = platform.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "386" if machine in ("x86", "i386", "i686") else "amd64"
    if sys.platform.startswith("win"):
        return f"cloudflared-windows-{arch}.exe", "cloudflared.exe"
    if sys.platform == "darwin":
        return f"cloudflared-darwin-{arch}.tgz", "cloudflared"
    return f"cloudflared-linux-{arch}", "cloudflared"


def find_or_download(tools_dir: str | Path) -> Path:
    """Путь к cloudflared: уже установленный, лежащий в tools/ или скачанный с GitHub Cloudflare."""
    asset, name = _asset()
    local = Path(tools_dir) / name
    if local.exists() and local.stat().st_size > 1_000_000:
        return local
    found = shutil.which("cloudflared")
    if found:
        return Path(found)
    if asset.endswith(".tgz"):
        raise RuntimeError("Установите cloudflared: brew install cloudflared")
    import httpx

    local.parent.mkdir(parents=True, exist_ok=True)
    tmp = local.with_suffix(local.suffix + ".part")
    print(f"  Скачиваю cloudflared (~40 МБ, один раз) с {RELEASES}{asset} ...", flush=True)
    with httpx.stream("GET", RELEASES + asset, follow_redirects=True, timeout=120) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            for chunk in r.iter_bytes(1 << 16):
                f.write(chunk)
    if tmp.stat().st_size < 1_000_000:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("cloudflared скачался не полностью, попробуйте ещё раз")
    tmp.replace(local)
    if not sys.platform.startswith("win"):
        local.chmod(0o755)
    return local


def _banner(url: str) -> str:
    line = "=" * 64
    return (f"\n{line}\n  ССЫЛКА ДЛЯ ПОКАЗА:  {url}\n\n"
            "  Отправьте людям эту ссылку, логин и пароль ЗРИТЕЛЯ (пароль лучше отдельным сообщением).\n"
            "  Ссылка работает, пока открыто это окно. После перезапуска будет новая ссылка.\n"
            f"  Её же можно скопировать в Настройки -> «Доступ».\n{line}\n")


def _reader(proc: subprocess.Popen) -> None:
    from collections import deque

    last: deque[str] = deque(maxlen=4)
    for raw in proc.stdout:  # type: ignore[union-attr]
        line = raw.rstrip()
        if line:
            last.append(line)
        if not _state["url"]:
            m = URL_RE.search(line)
            if m and "api.trycloudflare.com" not in m.group(0):
                _state["url"] = m.group(0)
                log.info("Публичная ссылка: %s", _state["url"])
                print(_banner(_state["url"]), flush=True)
                continue
        low = line.lower()
        if " err " in low or "error" in low or "failed" in low:
            log.warning("cloudflared: %s", line)
    code = proc.wait()
    had_url = _state["url"]
    _state["url"] = None
    _state["error"] = f"cloudflared остановился (код {code})"
    log.warning("Туннель закрыт: cloudflared завершился с кодом %s", code)
    if _state.get("proc") is proc and not _state.get("stopping"):
        tail = "\n    ".join(last)
        print(f"\n  Публичная ссылка {'перестала работать' if had_url else 'не открылась'}. Последние сообщения cloudflared:\n"
              f"    {tail}\n  Проверьте интернет и запустите start-share.bat ещё раз. Если не поможет, пришлите скриншот этого окна.\n",
              flush=True)


def start(port: int, tools_dir: str | Path) -> None:
    """Скачать при необходимости и запустить cloudflared в фоне. Ссылка появится через 5-15 секунд."""
    exe = find_or_download(tools_dir)
    cmd = [str(exe), "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            text=True, encoding="utf-8", errors="replace", creationflags=flags)
    _state.update(proc=proc, url=None, error=None, stopping=False)
    atexit.register(stop)
    threading.Thread(target=_reader, args=(proc,), daemon=True, name="cloudflared").start()
    print("  Открываю туннель Cloudflare, ссылка появится здесь через 5-15 секунд...", flush=True)


def stop() -> None:
    _state["stopping"] = True
    proc = _state.get("proc")
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def env_flag() -> bool:
    return os.environ.get("SITE_CHECKER_SHARE", "").strip().lower() in ("1", "true", "yes", "on")
