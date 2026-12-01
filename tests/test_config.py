import pytest

from site_checker.config import Config, load_config


def test_example_config_loads(monkeypatch):
    monkeypatch.setenv("PROXY_MUMBAI_PASSWORD", "s3cr:et")
    monkeypatch.setenv("PROXY_MUMBAI_USER", "user")
    cfg = load_config("config.example.yaml")
    p = cfg.proxy("mumbai-1")
    assert p.password == "s3cr:et"
    assert p.httpx_url() == "http://user:s3cr%3Aet@proxy.example.com:10001"
    assert cfg.proxy("direct").is_direct


def test_mirrors_expand():
    cfg = Config.model_validate({
        "proxies": [{"id": "p"}],
        "sites": [{"id": "s", "urls": [{"url": "https://a.com/login?x=1"}], "mirrors": ["https://b.net"]}],
        "assignments": [{"site": "s", "proxies": ["p"]}],
    })
    assert [u.url for u in cfg.site("s").all_url_checks()] == ["https://a.com/login?x=1", "https://b.net/login?x=1"]


def test_unknown_proxy_rejected():
    with pytest.raises(ValueError):
        Config.model_validate({
            "proxies": [{"id": "p"}],
            "sites": [{"id": "s", "urls": [{"url": "https://a.com"}]}],
            "assignments": [{"site": "s", "proxies": ["nope"]}],
        })
