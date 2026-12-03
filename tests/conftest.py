import pytest

from site_checker import auth


@pytest.fixture(autouse=True)
def _testserver_is_local(monkeypatch):
    # TestClient ходит на http://testserver: считаем его «этим компьютером», как 127.0.0.1.
    monkeypatch.setattr(auth, "LOCAL_NAMES", auth.LOCAL_NAMES + ("testserver",))
