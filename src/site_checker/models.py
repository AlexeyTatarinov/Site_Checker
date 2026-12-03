"""Структура результата одной проверки (сайт + URL + прокси)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum


class Status(str, Enum):
    ACCESSIBLE = "Accessible"
    PARTIAL = "Partially Accessible"
    INACCESSIBLE = "Inaccessible"
    CAPTCHA = "Captcha / Anti-bot"  # отдельно: пользователь может иметь доступ
    INCONCLUSIVE = "Inconclusive"


@dataclass
class HttpResult:
    ok: bool = False
    status_code: int | None = None
    response_time_ms: int | None = None
    final_url: str | None = None
    error: str | None = None
    # Сколько байт страницы пришло через прокси (в сжатом виде, как считает провайдер, без заголовков и TLS).
    bytes_down: int | None = None


@dataclass
class GeoResult:
    ok: bool = False
    exit_ip: str | None = None
    country: str | None = None
    city: str | None = None
    matches_expected: bool | None = None  # страна совпала
    city_ok: bool | None = None  # город совпал (у ротируемых прокси часто нет, это не ошибка)
    error: str | None = None


@dataclass
class BrowserResult:
    loaded: bool = False
    status_code: int | None = None
    final_url: str | None = None
    title: str | None = None
    text_length: int = 0
    load_time_ms: int | None = None
    title_ok: bool | None = None
    missing_text: list[str] = field(default_factory=list)
    missing_selectors: list[str] = field(default_factory=list)
    block_hits: list[str] = field(default_factory=list)
    captcha_hits: list[str] = field(default_factory=list)
    js_errors: list[str] = field(default_factory=list)
    failed_requests: list[str] = field(default_factory=list)
    screenshot: str | None = None
    error: str | None = None


@dataclass
class CheckResult:
    timestamp: str
    site_id: str
    mirror: str
    mirror_role: str
    page: str
    url: str
    proxy_id: str
    proxy_country: str
    proxy_city: str
    geo: GeoResult
    http: HttpResult
    browser: BrowserResult
    status: Status = Status.INCONCLUSIVE
    reasons: list[str] = field(default_factory=list)
    attempts: int = 1

    def to_dict(self) -> dict:
        d = asdict(self)
        d["status"] = self.status.value
        return d
