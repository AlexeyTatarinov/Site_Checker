import pytest

from site_checker.config import Config, Proxy, load_config


def test_example_config_loads(monkeypatch):
    monkeypatch.setenv("PROXY_MUMBAI_1", "1.2.3.4:8080:user:p@ss:word")
    monkeypatch.setenv("PROXY_DELHI_1", "1.2.3.5:8080:user:pass # x")
    monkeypatch.setenv("PROXY_BANGALORE_1", "1.2.3.6:8080")
    cfg = load_config("config.example.yaml")
    p = cfg.proxy("mumbai-1")
    assert (p.host, p.port, p.username, p.password) == ("1.2.3.4", 8080, "user", "p@ss:word")
    assert p.httpx_url() == "http://user:p%40ss%3Aword@1.2.3.4:8080"
    assert p.playwright_proxy() == {"server": "http://1.2.3.4:8080", "username": "user", "password": "p@ss:word"}
    assert cfg.proxy("direct").is_direct


@pytest.mark.parametrize("s,expected", [
    ("host.com:3128", ("host.com", 3128, None, None)),
    ("http://u:p@host.com:3128", ("host.com", 3128, "u", "p")),
    ("host.com:3128:u:p", ("host.com", 3128, "u", "p")),
])
def test_proxy_formats(s, expected):
    p = Proxy(id="x", proxy=s)
    assert (p.host, p.port, p.username, p.password) == expected


def test_bad_proxy_format():
    with pytest.raises(ValueError):
        Proxy(id="x", proxy="host:1:2")


def _cfg(**site):
    base = {"id": "s", "mirrors": {"main": ["https://a.com", "https://b.com/"], "backup": ["https://c.com"]},
            "pages": [{"path": "/"}, {"path": "/login?x=1", "name": "Вход"}], "proxies": ["p1", "p2"]}
    base.update(site)
    return Config.model_validate({"proxies": [{"id": "p1"}, {"id": "p2"}], "sites": [base]})


def test_jobs_matrix():
    jobs = _cfg().jobs()
    assert len(jobs) == 3 * 2 * 2
    urls = {j.url for j in jobs}
    assert "https://b.com/login?x=1" in urls and "https://c.com/" in urls
    assert {j.mirror_role for j in jobs if j.mirror == "https://c.com"} == {"backup"}
    assert len(_cfg().jobs(only_proxy="p1")) == 6


def test_unknown_proxy_rejected():
    with pytest.raises(ValueError):
        _cfg(proxies=["nope"])


def test_bad_schedule_rejected():
    with pytest.raises(ValueError):
        Config.model_validate({"schedule": {"times": ["9:00"]}, "proxies": [], "sites": []})


def test_missing_env_is_clear_error(monkeypatch, tmp_path):
    (tmp_path / "c.yaml").write_text("proxies: [{id: a, proxy: '${NOPE_X}'}]\nsites: []\n")
    with pytest.raises(ValueError, match="NOPE_X"):
        load_config(tmp_path / "c.yaml")
