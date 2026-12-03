"""Уровень 1: HTTP-проверка через прокси и проверка геолокации выходного IP."""

from __future__ import annotations

import time

import httpx

from .config import Proxy
from .models import GeoResult, HttpResult

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

# Бесплатный сервис геолокации. Возвращает ip, country (ISO), city.
GEO_URL = "https://ipinfo.io/json"


def _client(proxy: Proxy, timeout_s: float) -> httpx.Client:
    return httpx.Client(
        proxy=proxy.httpx_url(),
        timeout=timeout_s,
        follow_redirects=True,
        headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"},
    )


def check_geo(proxy: Proxy, timeout_s: float, geo_url: str = GEO_URL) -> GeoResult:
    try:
        with _client(proxy, timeout_s) as c:
            r = c.get(geo_url)
        if r.status_code == 407:
            return GeoResult(error="прокси отклонил логин/пароль (HTTP 407)")
        if r.status_code >= 400:
            return GeoResult(error=f"сервис геолокации ответил HTTP {r.status_code}")
        data = r.json()
    except httpx.ProxyError as e:
        msg = str(e)
        if "407" in msg:
            return GeoResult(error="прокси отклонил логин/пароль (HTTP 407)")
        return GeoResult(error=f"прокси не отвечает: {msg[:200]}")
    except Exception as e:  # noqa: BLE001
        return GeoResult(error=f"{type(e).__name__}: {e}")
    # Поддерживаем формат ipinfo.io (ip, country, city) и ip-api.com (query, countryCode, city).
    res = GeoResult(
        ok=True,
        exit_ip=data.get("ip") or data.get("query"),
        country=data.get("countryCode") or data.get("country"),
        city=data.get("city"),
    )
    if proxy.country:
        country_ok = (res.country or "").upper() == proxy.country.upper()
        # Город сверяем мягко: геобазы часто расходятся (Mumbai/Bombay, Delhi/New Delhi).
        city_ok = not proxy.city or proxy.city.lower() in (res.city or "").lower() or (res.city or "").lower() in proxy.city.lower()
        res.matches_expected = country_ok and city_ok
    return res


def check_http(url: str, proxy: Proxy, timeout_s: float) -> HttpResult:
    t0 = time.monotonic()
    try:
        with _client(proxy, timeout_s) as c:
            r = c.get(url)
        return HttpResult(
            ok=r.status_code < 400,
            status_code=r.status_code,
            response_time_ms=int((time.monotonic() - t0) * 1000),
            final_url=str(r.url),
        )
    except (httpx.ProxyError, httpx.ConnectTimeout) as e:
        return HttpResult(error=f"proxy/connect: {type(e).__name__}: {e}")
    except Exception as e:  # noqa: BLE001
        return HttpResult(error=f"{type(e).__name__}: {e}", response_time_ms=int((time.monotonic() - t0) * 1000))


def fetch_html(url: str, proxy: Proxy, timeout_s: float, max_bytes: int = 512_000) -> tuple[HttpResult, str]:
    """Быстрая проверка: только HTML страницы (без картинок, скриптов, стилей), не больше max_bytes.

    Обычно это 50–300 КБ трафика прокси на одну проверку.
    """
    t0 = time.monotonic()
    try:
        with _client(proxy, timeout_s) as c, c.stream("GET", url) as r:
            buf = bytearray()
            for chunk in r.iter_bytes():
                buf.extend(chunk)
                if len(buf) >= max_bytes:
                    break
            html = buf.decode(r.encoding or "utf-8", errors="replace")
            return (
                HttpResult(
                    ok=r.status_code < 400,
                    status_code=r.status_code,
                    response_time_ms=int((time.monotonic() - t0) * 1000),
                    final_url=str(r.url),
                    bytes_down=max(r.num_bytes_downloaded, len(buf)),  # wire bytes, or at least the page size
                ),
                html,
            )
    except (httpx.ProxyError, httpx.ConnectTimeout) as e:
        return HttpResult(error=f"proxy/connect: {type(e).__name__}: {e}"), ""
    except Exception as e:  # noqa: BLE001
        return HttpResult(error=f"{type(e).__name__}: {e}", response_time_ms=int((time.monotonic() - t0) * 1000)), ""
