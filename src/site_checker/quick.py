"""Быстрая проверка без браузера: только HTML страницы.

Она дешёвая по трафику и ловит «жёсткие» признаки проблемы: нет соединения, HTTP-ошибка,
текст блокировки или капчи в HTML. Содержимое страницы (тексты, элементы) она не проверяет,
потому что многие сайты дорисовывают их скриптами, и это дало бы ложные тревоги.
Если быстрая проверка что-то нашла, запускается полная проверка в браузере со скриншотом.
"""

from __future__ import annotations

import html as html_lib
import re
from datetime import datetime, timezone

from .classify import classify
from .config import Config, Job
from .http_check import fetch_html
from .models import BrowserResult, CheckResult, GeoResult, Status

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_STRIP_RE = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>|<[^>]+>", re.I | re.S)
CAPTCHA_MARKERS = ("cf-challenge", "challenges.cloudflare.com", "g-recaptcha", "hcaptcha.com")


def html_to_browser_result(html: str, status_code: int | None, final_url: str | None, cfg: Config, job: Job) -> BrowserResult:
    title_m = _TITLE_RE.search(html)
    title = html_lib.unescape(title_m.group(1).strip()) if title_m else None
    text = html_lib.unescape(_STRIP_RE.sub(" ", html))
    low = (text + " " + (title or "")).lower()
    html_low = html.lower()
    br = BrowserResult(loaded=True, status_code=status_code, final_url=final_url, title=title, text_length=len(text.strip()))
    br.block_hits = [t for t in cfg.defaults.block_text + job.page.block_text if t.lower() in low]
    br.captcha_hits = [t for t in cfg.defaults.captcha_text if t.lower() in low]
    br.captcha_hits += [m for m in CAPTCHA_MARKERS if m in html_low and m not in br.captcha_hits]
    return br


def quick_check(job: Job, cfg: Config, geo: GeoResult) -> CheckResult:
    http, html = fetch_html(job.url, job.proxy, cfg.defaults.timeout_s, cfg.defaults.quick_max_kb * 1024)
    if http.status_code is None:
        br = BrowserResult(loaded=False, error=http.error)
    else:
        br = html_to_browser_result(html, http.status_code, http.final_url, cfg, job)
    status, reasons = classify(geo, http, br, job.proxy.is_direct)
    if status == Status.PARTIAL and (http.status_code or 0) >= 400:
        status = Status.INACCESSIBLE
    return CheckResult(
        timestamp=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        site_id=job.site.id, mirror=job.mirror, mirror_role=job.mirror_role, page=job.page.label,
        url=job.url, proxy_id=job.proxy.id, proxy_country=job.proxy.country, proxy_city=job.proxy.city,
        geo=geo, http=http, browser=br, status=status, reasons=reasons,
    )
