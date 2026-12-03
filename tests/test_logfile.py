import logging

from site_checker import logfile


def test_log_masks_proxy_password(tmp_path, monkeypatch):
    monkeypatch.setenv("PROXY_AR", "http://core.example.com:1000:bob:Secr3tPass_country-AR")
    path = logfile.setup_file_log(tmp_path)
    logging.getLogger("site_checker").warning("proxy error for http://core.example.com:1000:bob:Secr3tPass_country-AR")
    for h in logging.getLogger().handlers:
        h.flush()
    text = path.read_text(encoding="utf-8")
    assert "Secr3tPass" not in text and "***" in text
    assert "Secr3tPass" not in logfile.tail(tmp_path)
    for h in list(logging.getLogger().handlers):
        if isinstance(h, logging.handlers.RotatingFileHandler):
            logging.getLogger().removeHandler(h)
