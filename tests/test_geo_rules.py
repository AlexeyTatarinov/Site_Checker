from site_checker.classify import classify
from site_checker.models import BrowserResult, GeoResult, HttpResult, Status


def test_city_accent_and_country_only():
    from site_checker import http_check
    from site_checker.config import Proxy

    class R:
        status_code = 200

        def json(self):
            return {"ip": "1.2.3.4", "country": "CO", "city": "Bogotá"}

    class C:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url):
            return R()

    http_check._client, old = (lambda p, t: C()), http_check._client
    try:
        g = http_check.check_geo(Proxy(id="co", country="CO", city="Bogota", proxy="h:1:u:p"), 5)
    finally:
        http_check._client = old
    assert g.matches_expected is True and g.city_ok is True


def test_geo_failed_but_site_answered_is_judged_by_site():
    geo = GeoResult(ok=False, error="сервис геолокации ответил HTTP 503")
    br = BrowserResult(loaded=True, status_code=200, title="x", text_length=500)
    st, reasons = classify(geo, HttpResult(ok=True, status_code=200), br, False)
    assert st == Status.ACCESSIBLE and "страна прокси не проверена" in reasons[0]


def test_geo_failed_and_site_failed_is_proxy_problem():
    geo = GeoResult(ok=False, error="прокси не отвечает")
    br = BrowserResult(loaded=False, error="proxy/connect: прокси вернул HTTP 503 без страницы (3 попытки)")
    st, reasons = classify(geo, HttpResult(status_code=503), br, False)
    assert st == Status.INCONCLUSIVE and reasons[0].startswith("проблема с прокси")
