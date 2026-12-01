from site_checker.classify import classify
from site_checker.models import BrowserResult, GeoResult, HttpResult, Status

GEO_OK = GeoResult(ok=True, exit_ip="1.2.3.4", country="IN", city="Mumbai", matches_expected=True)
HTTP_OK = HttpResult(ok=True, status_code=200)


def page(**kw):
    base = dict(loaded=True, status_code=200, title="Shop", text_length=2000)
    base.update(kw)
    return BrowserResult(**base)


def test_accessible():
    assert classify(GEO_OK, HTTP_OK, page(), False)[0] == Status.ACCESSIBLE


def test_200_with_block_page_is_inaccessible():
    br = page(block_hits=["not available in your region"], missing_text=["Добро пожаловать"], text_length=40)
    assert classify(GEO_OK, HTTP_OK, br, False)[0] == Status.INACCESSIBLE


def test_wrong_page_with_content_is_partial():
    br = page(missing_selectors=["#login"])
    assert classify(GEO_OK, HTTP_OK, br, False)[0] == Status.PARTIAL


def test_captcha_separate():
    assert classify(GEO_OK, HTTP_OK, page(captcha_hits=["cf-challenge"]), False)[0] == Status.CAPTCHA


def test_proxy_down_is_inconclusive_not_blocked():
    geo = GeoResult(ok=False, error="ProxyError")
    assert classify(geo, HttpResult(error="proxy/connect"), BrowserResult(), False)[0] == Status.INCONCLUSIVE


def test_geo_mismatch_is_inconclusive():
    geo = GeoResult(ok=True, country="DE", city="Berlin", matches_expected=False)
    assert classify(geo, HTTP_OK, page(), False)[0] == Status.INCONCLUSIVE


def test_connection_failure_is_inaccessible():
    br = BrowserResult(error="net::ERR_CONNECTION_RESET")
    assert classify(GEO_OK, HttpResult(error="ConnectError"), br, False)[0] == Status.INACCESSIBLE


def test_broken_resources_partial():
    assert classify(GEO_OK, HTTP_OK, page(failed_requests=["stylesheet x"]), False)[0] == Status.PARTIAL
