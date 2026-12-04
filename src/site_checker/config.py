"""Загрузка и валидация конфигурации (YAML + переменные окружения для секретов)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

_ENV_RE = re.compile(r"\$\{([A-Z0-9_]+)\}")


class Defaults(BaseModel):
    timeout_s: float = 30
    # Сколько раз перепроверить, если результат не Accessible (защита от случайных сбоев).
    retries: int = 1
    # Сколько браузеров работает одновременно.
    concurrency: int = 3
    # Сервис определения IP и геолокации (формат ipinfo.io или ip-api.com).
    geo_url: str = "https://ipinfo.io/json"
    # Быстрая проверка читает не больше стольких КБ HTML (экономия трафика прокси).
    quick_max_kb: int = 200
    block_text: list[str] = Field(default_factory=list)
    captcha_text: list[str] = Field(default_factory=list)


class Schedule(BaseModel):
    timezone: str = "Europe/Moscow"
    # Полная проверка в браузере со скриншотами в эти часы.
    times: list[str] = Field(default_factory=lambda: ["09:00", "15:00", "21:00"])
    # Быстрая проверка (только HTML, без браузера и картинок) каждые N минут. 0 = выключена.
    quick_interval_min: int = 10
    # Если быстрая проверка нашла проблему, сразу запускается полная проверка этой пары
    # «зеркало + прокси» со скриншотом. Но не чаще, чем раз в N минут на одну пару.
    alarm_cooldown_min: int = 60
    # Предупредить администратора, если через прокси нет данных дольше стольких минут (0 = не предупреждать).
    proxy_alert_min: int = 30
    # Скриншот в браузере сразу, когда лёгкая проверка нашла проблему.
    alarm_enabled: bool = True
    # Пауза: автоматические проверки (лёгкие, по расписанию, тревоги) не идут. Кнопка «Проверить сейчас» работает.
    paused: bool = False
    # Часы работы автопроверок, например "09:00-21:00" (по timezone). Пусто = круглосуточно.
    active_hours: str = ""

    @field_validator("active_hours")
    @classmethod
    def _hours(cls, v: str) -> str:
        v = (v or "").strip()
        if v and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-3]):[0-5]\d", v):
            raise ValueError(f"часы работы '{v}' должны быть в формате ЧЧ:ММ-ЧЧ:ММ")
        return v

    def is_active(self, now) -> bool:
        """Можно ли сейчас запускать автопроверки (не пауза и попадаем в часы работы)."""
        if self.paused:
            return False
        if not self.active_hours:
            return True
        from zoneinfo import ZoneInfo

        local = now.astimezone(ZoneInfo(self.timezone))
        a, b = self.active_hours.split("-")
        cur = local.strftime("%H:%M")
        return a <= cur < b if a <= b else (cur >= a or cur < b)

    @field_validator("times")
    @classmethod
    def _hhmm(cls, v: list[str]) -> list[str]:
        for t in v:
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t):
                raise ValueError(f"время '{t}' должно быть в формате ЧЧ:ММ")
        return sorted(v)


class Proxy(BaseModel):
    id: str
    country: str = ""
    city: str = ""
    # Провайдер (ISP), через которого выходит прокси: подпись на карте, например "Jio".
    isp: str = ""
    # host:port:user:pass  |  host:port  |  http://user:pass@host:port  |  пусто = без прокси
    proxy: str = ""
    # Координаты точки на карте, если город не из встроенного справочника.
    lat: float | None = None
    lon: float | None = None

    # Разобранные части (заполняются автоматически)
    scheme: str = "http"
    host: str = ""
    port: int | None = None
    username: str | None = None
    password: str | None = None

    @model_validator(mode="after")
    def _parse(self) -> "Proxy":
        s = self.proxy.strip()
        if not s:
            return self
        if "://" in s and "@" not in s and s.split("://", 1)[1].count(":") >= 3:
            # Evomi и др. иногда дают http://host:port:login:password — схема + формат через двоеточие.
            self.scheme, s = s.split("://", 1)
        if "://" in s:
            u = urlsplit(s)
            self.scheme = u.scheme
            self.host = u.hostname or ""
            self.port = u.port
            self.username = unquote(u.username) if u.username else None
            self.password = unquote(u.password) if u.password else None
        else:
            parts = s.split(":")
            if len(parts) == 2:
                self.host, port = parts
            elif len(parts) >= 4:
                # пароль может содержать двоеточие
                self.host, port, self.username, self.password = parts[0], parts[1], parts[2], ":".join(parts[3:])
            else:
                raise ValueError(f"прокси '{self.id}': ожидается host:port:user:pass или host:port")
            self.port = int(port)
        if not self.host or not self.port:
            raise ValueError(f"прокси '{self.id}': не удалось разобрать адрес")
        return self

    @property
    def is_direct(self) -> bool:
        return not self.host

    @property
    def server(self) -> str:
        return f"{self.scheme}://{self.host}:{self.port}"

    def httpx_url(self) -> str | None:
        if self.is_direct:
            return None
        cred = ""
        if self.username:
            cred = quote(self.username, safe="")
            if self.password:
                cred += ":" + quote(self.password, safe="")
            cred += "@"
        return f"{self.scheme}://{cred}{self.host}:{self.port}"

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
        loc = " / ".join(x for x in (self.country, self.city, self.isp) if x)
        return loc or self.id


class PageRules(BaseModel):
    """Какую страницу открыть на каждом зеркале и как понять, что она «правильная»."""

    path: str = "/"
    name: str = ""
    expect_title_contains: str | None = None
    expect_text: list[str] = Field(default_factory=list)
    expect_selectors: list[str] = Field(default_factory=list)
    block_text: list[str] = Field(default_factory=list)
    min_text_length: int = 0

    @property
    def label(self) -> str:
        return self.name or self.path


class Mirrors(BaseModel):
    main: list[str] = Field(default_factory=list)
    backup: list[str] = Field(default_factory=list)


class Site(BaseModel):
    id: str
    name: str = ""
    mirrors: Mirrors
    pages: list[PageRules] = Field(default_factory=lambda: [PageRules()])
    # Через какие прокси проверять этот сайт (один прокси может обслуживать много сайтов).
    proxies: list[str]

    @property
    def label(self) -> str:
        return self.name or self.id

    def mirror_list(self) -> list[tuple[str, str]]:
        return [(m.rstrip("/"), "main") for m in self.mirrors.main] + [
            (m.rstrip("/"), "backup") for m in self.mirrors.backup
        ]


@dataclass(frozen=True)
class Job:
    """Одна проверка: сайт × зеркало × страница × прокси."""

    site: Site
    mirror: str
    mirror_role: str
    page: PageRules
    proxy: Proxy

    @property
    def key(self) -> tuple[str, str, str, str]:
        return (self.site.id, self.mirror, self.page.label, self.proxy.id)

    @property
    def url(self) -> str:
        m = urlsplit(self.mirror)
        p = urlsplit(self.page.path)
        return urlunsplit((m.scheme or "https", m.netloc, p.path or "/", p.query, ""))


class CostSettings(BaseModel):
    """Для подсказок о расходе трафика на странице «Настройки»."""
    price_per_gb: float = 0.49      # $ за ГБ у провайдера прокси
    multiplier: float = 1           # множитель расхода (например, ×4 за фильтр провайдера у Evomi)
    full_mb: float = 4              # примерный вес одной проверки в браузере со скриншотом, МБ
    quick_kb: float = 50            # примерный вес лёгкой проверки, КБ (пока нет реальных замеров)


class MapSettings(BaseModel):
    # Какие страны подсветить на карте (ISO2). Пусто = страны из списка прокси.
    highlight: list[str] = Field(default_factory=list)


class TelegramAlerts(BaseModel):
    """Канал или группа в Telegram. Токен бота хранится только в .env (TELEGRAM_BOT_TOKEN), не здесь."""
    enabled: bool = False
    chat_id: str = ""               # -100… у закрытого канала или @имя у открытого
    proxy: str = ""                 # если api.telegram.org с сервера не открывается: http://host:port
    bot_name: str = ""              # @имя бота, которое Telegram назвал при сохранении токена (только подпись)


class PushAlerts(BaseModel):
    """Пуш-уведомления в установленное приложение (PWA). Работают только по https (или на localhost)."""
    enabled: bool = False
    # Контакт для пуш-сервисов (VAPID): https://ваш-домен или mailto:почта. Пусто = адрес дашборда.
    subject: str = ""
    # Администратору: ещё и предупреждения «через прокси давно нет данных» (зрителям никогда).
    admin_proxy_warnings: bool = False


class Alerts(BaseModel):
    """Оповещения о падении и восстановлении зеркал. По умолчанию всё выключено."""
    enabled: bool = False
    # Сколько подтверждённых проверок подряд должны показать проблему, прежде чем сообщить.
    confirm_checks: int = Field(2, ge=1, le=5)
    partial: bool = False           # сообщать и о «частично доступен» / капче
    backup_mirrors: bool = True     # следить и за запасными зеркалами
    recovery: bool = True           # сообщать, когда зеркало снова открывается
    lang: str = "ru"                # язык сообщений: ru | en | uk
    link: str = ""                  # ссылка на дашборд в конце сообщения (по желанию)
    telegram: TelegramAlerts = Field(default_factory=TelegramAlerts)
    push: PushAlerts = Field(default_factory=PushAlerts)


class Config(BaseModel):
    defaults: Defaults = Field(default_factory=Defaults)
    schedule: Schedule = Field(default_factory=Schedule)
    map: MapSettings = Field(default_factory=MapSettings)
    cost: CostSettings = Field(default_factory=CostSettings)
    alerts: Alerts = Field(default_factory=Alerts)
    # Демо-режим: данные сгенерированы, реальные проверки отключены.
    demo: bool = False
    proxies: list[Proxy]
    sites: list[Site]

    @model_validator(mode="after")
    def _check_refs(self) -> "Config":
        ids = [p.id for p in self.proxies]
        if len(ids) != len(set(ids)):
            raise ValueError("id прокси должны быть уникальными")
        sids = [s.id for s in self.sites]
        if len(sids) != len(set(sids)):
            raise ValueError("id сайтов должны быть уникальными")
        for s in self.sites:
            if not s.mirror_list():
                raise ValueError(f"сайт '{s.id}': нет ни одного зеркала")
            for pid in s.proxies:
                if pid not in ids:
                    raise ValueError(f"сайт '{s.id}': неизвестный прокси '{pid}'")
        return self

    def proxy(self, pid: str) -> Proxy:
        return next(p for p in self.proxies if p.id == pid)

    def site(self, sid: str) -> Site:
        return next(s for s in self.sites if s.id == sid)

    def jobs(self, only_site: str | None = None, only_proxy: str | None = None) -> list[Job]:
        out = []
        for s in self.sites:
            if only_site and s.id != only_site:
                continue
            for pid in s.proxies:
                if only_proxy and pid != only_proxy:
                    continue
                for mirror, role in s.mirror_list():
                    for page in s.pages:
                        out.append(Job(s, mirror, role, page, self.proxy(pid)))
        return out


def _expand_env(obj):
    """Подставляет ${VAR} из окружения уже после разбора YAML, чтобы спецсимволы в паролях ничего не ломали."""
    if isinstance(obj, dict):
        return {k: _expand_env(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_expand_env(v) for v in obj]
    if isinstance(obj, str):
        def repl(m: re.Match) -> str:
            val = os.environ.get(m.group(1))
            if not val:
                raise ValueError(f"переменная {m.group(1)} не задана в .env (или удалите этот прокси из config.yaml)")
            return val

        return _ENV_RE.sub(repl, obj)
    return obj


def load_dotenv(path: Path) -> None:
    """Минимальная загрузка .env. Уже заданные переменные окружения не перетирает."""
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
    raw = _expand_env(yaml.safe_load(path.read_text(encoding="utf-8")))
    return Config.model_validate(raw)
