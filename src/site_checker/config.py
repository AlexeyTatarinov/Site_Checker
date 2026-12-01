"""Загрузка и валидация конфигурации (YAML + переменные окружения для секретов)."""

from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import yaml
from pydantic import BaseModel, Field, model_validator

_ENV_RE = re.compile(r"\$\{([A-Z0-9_]+)\}")


class Defaults(BaseModel):
    timeout_s: float = 30
    block_text: list[str] = Field(default_factory=list)
    captcha_text: list[str] = Field(default_factory=list)


class Proxy(BaseModel):
    id: str
    country: str = ""
    city: str = ""
    server: str = ""  # пусто = прямое подключение
    username: str | None = None
    password: str | None = None

    @property
    def is_direct(self) -> bool:
        return not self.server

    def httpx_url(self) -> str | None:
        """URL прокси для httpx: scheme://user:pass@host:port."""
        if self.is_direct:
            return None
        parts = urlsplit(self.server)
        netloc = parts.netloc
        if self.username:
            from urllib.parse import quote

            cred = quote(self.username, safe="")
            if self.password:
                cred += ":" + quote(self.password, safe="")
            netloc = f"{cred}@{netloc}"
        return urlunsplit((parts.scheme, netloc, "", "", ""))

    def playwright_proxy(self) -> dict | None:
        if self.is_direct:
            return None
        p: dict = {"server": self.server}
        if self.username:
            p["username"] = self.username
        if self.password:
            p["password"] = self.password
        return p

    def label(self) -> str:
        loc = "/".join(x for x in (self.country, self.city) if x)
        return f"{self.id} ({loc})" if loc else self.id


class UrlCheck(BaseModel):
    url: str
    expect_title_contains: str | None = None
    expect_text: list[str] = Field(default_factory=list)
    expect_selectors: list[str] = Field(default_factory=list)
    block_text: list[str] = Field(default_factory=list)
    min_text_length: int = 0


class Site(BaseModel):
    id: str
    name: str = ""
    urls: list[UrlCheck]
    # Базовые адреса зеркал (https://mirror.example). Каждый URL сайта
    # проверяется и на каждом зеркале с теми же правилами.
    mirrors: list[str] = Field(default_factory=list)

    def all_url_checks(self) -> list[UrlCheck]:
        out = list(self.urls)
        for mirror in self.mirrors:
            m = urlsplit(mirror)
            for u in self.urls:
                p = urlsplit(u.url)
                out.append(
                    u.model_copy(update={"url": urlunsplit((m.scheme, m.netloc, p.path, p.query, p.fragment))})
                )
        return out


class Assignment(BaseModel):
    site: str
    proxies: list[str]


class Config(BaseModel):
    defaults: Defaults = Field(default_factory=Defaults)
    proxies: list[Proxy]
    sites: list[Site]
    assignments: list[Assignment]

    @model_validator(mode="after")
    def _check_refs(self) -> "Config":
        proxy_ids = {p.id for p in self.proxies}
        site_ids = {s.id for s in self.sites}
        for a in self.assignments:
            if a.site not in site_ids:
                raise ValueError(f"assignment: неизвестный сайт '{a.site}'")
            for pid in a.proxies:
                if pid not in proxy_ids:
                    raise ValueError(f"assignment для '{a.site}': неизвестный прокси '{pid}'")
        return self

    def proxy(self, pid: str) -> Proxy:
        return next(p for p in self.proxies if p.id == pid)

    def site(self, sid: str) -> Site:
        return next(s for s in self.sites if s.id == sid)


def _expand_env(text: str) -> str:
    def repl(m: re.Match) -> str:
        return os.environ.get(m.group(1), "")

    return _ENV_RE.sub(repl, text)


def load_dotenv(path: Path) -> None:
    """Минимальная загрузка .env без внешних зависимостей. Не перетирает уже заданные переменные."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def load_config(path: str | Path) -> Config:
    path = Path(path)
    load_dotenv(path.parent / ".env")
    raw = yaml.safe_load(_expand_env(path.read_text(encoding="utf-8")))
    return Config.model_validate(raw)
