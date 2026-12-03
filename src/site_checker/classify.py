"""Итоговый статус по результатам всех уровней. Логика отдельно, чтобы её легко тестировать."""

from __future__ import annotations

from .models import BrowserResult, GeoResult, HttpResult, Status

PROXY_ERROR_MARKERS = ("ERR_PROXY", "ERR_TUNNEL", "proxy/connect", "ProxyError", "407")


def classify(geo: GeoResult, http: HttpResult, br: BrowserResult, is_direct: bool) -> tuple[Status, list[str]]:
    status, reasons = _classify(geo, http, br, is_direct)
    if not is_direct and status != Status.INCONCLUSIVE:
        if not geo.ok:
            reasons = [r for r in reasons if r != "ок"] + [f"страна прокси не проверена ({geo.error})"]
        elif geo.city_ok is False:
            reasons = [r for r in reasons if r != "ок"] + [f"город другой: {geo.city}"]
    return status, reasons


def _classify(geo: GeoResult, http: HttpResult, br: BrowserResult, is_direct: bool) -> tuple[Status, list[str]]:
    reasons: list[str] = []

    # 1. Сначала убеждаемся, что сам прокси работает и стоит в нужной стране.
    if not is_direct:
        # Сайт ответил, а сервис геолокации нет: сам прокси работает, судим по сайту.
        if not geo.ok and not (br.loaded and br.status_code):
            return Status.INCONCLUSIVE, [f"проблема с прокси: {geo.error}"]
        if geo.ok and geo.matches_expected is False:
            return Status.INCONCLUSIVE, [f"гео не совпало: IP {geo.exit_ip} → {geo.country}/{geo.city}"]

    # 2. Ошибка прокси на самой проверке — это не блокировка сайта.
    err = br.error or ""
    if not br.loaded and any(m in err for m in PROXY_ERROR_MARKERS):
        return Status.INCONCLUSIVE, [f"проблема с прокси: {err}"]

    # 3. Страница не открылась в браузере.
    if not br.loaded:
        reasons.append(f"браузер: {err or 'не загрузилась'}")
        if http.error:
            reasons.append(f"http: {http.error}")
        if "timeout" in err and http.ok:
            return Status.INCONCLUSIVE, reasons
        return Status.INACCESSIBLE, reasons

    # 4. CAPTCHA / антибот: фиксируем отдельно.
    if br.captcha_hits:
        return Status.CAPTCHA, [f"антибот: {', '.join(br.captcha_hits)}"]

    # 5. Явная блокировка или ошибка сервера на основном документе.
    if br.block_hits:
        reasons.append(f"признаки блокировки: {', '.join(br.block_hits)}")
    if br.status_code and br.status_code >= 400:
        reasons.append(f"HTTP {br.status_code} в браузере")
    content_missing = bool(br.missing_text or br.missing_selectors or br.title_ok is False)
    if reasons and content_missing:
        return Status.INACCESSIBLE, reasons

    # 6. Проверка «та ли это страница».
    if br.title_ok is False:
        reasons.append(f"заголовок не тот: «{br.title}»")
    if br.missing_text:
        reasons.append(f"нет текста: {br.missing_text}")
    if br.missing_selectors:
        reasons.append(f"нет элементов: {br.missing_selectors}")
    if content_missing:
        return Status.INACCESSIBLE if br.text_length < 50 else Status.PARTIAL, reasons
    if reasons:  # контент есть, но есть и тревожные признаки
        return Status.PARTIAL, reasons

    # 7. Контент на месте: смотрим на поломанные ресурсы и JS.
    if br.failed_requests:
        reasons.append(f"не загрузились ресурсы: {len(br.failed_requests)}")
    if br.js_errors:
        reasons.append(f"JS-ошибки: {len(br.js_errors)}")
    if br.failed_requests:
        return Status.PARTIAL, reasons
    return Status.ACCESSIBLE, reasons or ["ок"]


PROXY_ISSUE_PREFIXES = ("проблема с прокси", "гео не совпало")


def is_proxy_issue(r: dict) -> bool:
    """Сбой прокси или неверное гео: это не проблема сайта, показываем отдельно."""
    return r["status"] == "Inconclusive" and (r.get("reasons") or "").startswith(PROXY_ISSUE_PREFIXES)
