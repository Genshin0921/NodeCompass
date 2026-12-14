import pytest

from proxy_manager.storage.database import Database


@pytest.fixture
def database(tmp_path):
    db = Database(tmp_path / "fixture.sqlite3")
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(autouse=True)
def isolate_cheap_credentials(monkeypatch):
    from proxy_manager.security.proxy_cheap import ProxyCheapStore
    from uuid import uuid4
    target = "NodeCompass/test/" + uuid4().hex
    monkeypatch.setattr("proxy_manager.ui.pages.provider_settings.ProxyCheapStore", lambda: ProxyCheapStore(target))
