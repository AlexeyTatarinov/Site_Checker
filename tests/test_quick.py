from site_checker.config import Config
from site_checker.models import CheckResult, GeoResult, HttpResult, BrowserResult, Status
from site_checker.quick import html_to_browser_result
from site_checker.classify import classify
from site_checker.storage import Storage

CFG = Config.model_validate({
    "defaults": {"block_text": ["not available in your region"], "captcha_text": ["verify you are human"]},
    "proxies": [{"id": "p"}],
    "sites": [{"id": "s", "mirrors": {"main": ["https://a.com"]}, "proxies": ["p"]}],
})
JOB = CFG.jobs()[0]
GEO = GeoResult(ok=True, matches_expected=True)


def quick_status(html, code=200):
    br = html_to_browser_result(html, code, "https://a.com/", CFG, JOB)
    return classify(GEO, HttpResult(ok=code < 400, status_code=code), br, False)[0], br


def test_quick_ok_ignores_scripts():
    st, br = quick_status("<html><title>Brand &amp; Co</title><script>var x='not available in your region'</script><body>Hi</body></html>")
    assert st == Status.ACCESSIBLE and br.title == "Brand & Co"


def test_quick_block_and_captcha():
    assert quick_status("<body>Sorry, not available in your region</body>")[0] != Status.ACCESSIBLE
    assert quick_status('<div class="g-recaptcha"></div>')[0] == Status.CAPTCHA


def _r(status, reasons="x"):
    return CheckResult(timestamp="2026-12-01T10:00:00+00:00", site_id="s", mirror="https://a.com", mirror_role="main",
                       page="/", url="https://a.com/", proxy_id="p", proxy_country="", proxy_city="",
                       geo=GEO, http=HttpResult(), browser=BrowserResult(), status=status, reasons=[reasons])


def test_effective_latest(tmp_path):
    st = Storage(tmp_path)
    run = st.start_run("x", 0)
    key = ("s", "https://a.com", "/", "p")
    st.add_result(run, _r(Status.ACCESSIBLE), "full")
    st.add_result(run, _r(Status.ACCESSIBLE), "quick")
    assert st.effective_latest()[key]["kind"] == "full"        # быстрая «всё ок» не затирает полную
    st.add_result(run, _r(Status.INACCESSIBLE), "quick")
    assert st.effective_latest()[key]["kind"] == "quick"       # тревога от быстрой видна сразу
    st.add_result(run, _r(Status.ACCESSIBLE), "alarm")
    assert st.effective_latest()[key]["kind"] == "alarm"       # браузер по тревоге сказал «ок» — верим ему
