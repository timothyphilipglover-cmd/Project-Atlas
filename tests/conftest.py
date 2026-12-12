"""Shared test fixtures.

Every test gets an isolated data directory via MI_DATA_DIR so nothing is ever
written to ~/Library/Application Support/MarketIntelligence.
"""

from __future__ import annotations

import pytest

from market_intelligence.db import connect, migrate_database
from market_intelligence.registry import AssetRepository


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path, monkeypatch):
    data_dir = tmp_path / "mi-data"
    monkeypatch.setenv("MI_DATA_DIR", str(data_dir))
    monkeypatch.delenv("MI_CONFIG", raising=False)
    # Avoid picking up a developer's ./config/config.toml.
    monkeypatch.chdir(tmp_path)
    return data_dir


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Tests are offline: any provider HTTP request fails loudly instead of reaching out."""
    import urllib.request
    from urllib.parse import urlparse

    real = urllib.request.urlopen

    def guarded(req, *a, **k):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if urlparse(url).hostname not in ("127.0.0.1", "localhost", "::1"):
            raise AssertionError(f"network access attempted during tests: {url}")
        return real(req, *a, **k)

    monkeypatch.setattr(urllib.request, "urlopen", guarded)


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "test.db"


@pytest.fixture
def conn(db_path):
    connection = connect(db_path)
    migrate_database(connection)
    yield connection
    connection.close()


@pytest.fixture
def repo(conn):
    return AssetRepository(conn, max_assets=50)
