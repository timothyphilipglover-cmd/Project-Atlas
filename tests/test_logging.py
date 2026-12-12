import json
import logging
import re
import stat

from market_intelligence.logging_setup import configure_logging, redact
from market_intelligence.paths import resolve_data_dir


def test_data_dir_precedence(tmp_path, monkeypatch, isolated_data_dir):
    # env (set by conftest) beats configured
    assert resolve_data_dir(str(tmp_path / "cfg")) == isolated_data_dir
    # explicit override beats env
    assert resolve_data_dir(str(tmp_path / "cfg"), override=str(tmp_path / "cli")) == tmp_path / "cli"
    # configured used when env missing
    monkeypatch.delenv("MI_DATA_DIR")
    assert resolve_data_dir(str(tmp_path / "cfg")) == tmp_path / "cfg"


def test_data_dir_created_private(isolated_data_dir):
    d = resolve_data_dir(None)
    assert d.is_dir()
    assert stat.S_IMODE(d.stat().st_mode) == 0o700


def test_existing_data_dir_permissions_untouched(tmp_path):
    existing = tmp_path / "existing"
    existing.mkdir(mode=0o755)
    existing.chmod(0o755)
    assert resolve_data_dir(None, override=str(existing)) == existing
    assert stat.S_IMODE(existing.stat().st_mode) == 0o755


def test_redact_patterns():
    assert redact("api_key=abc123 ok") == "api_key=*** ok"
    assert redact("token: xyz") == "token: ***"
    assert redact("Authorization: Bearer abc.def-ghi") == "Authorization: ***"
    assert redact("hash " + "a" * 40) == "hash ***"
    assert redact("symbol AAPL price 10") == "symbol AAPL price 10"


def test_log_file_written_and_redacted(isolated_data_dir):
    d = resolve_data_dir(None)
    logger = configure_logging("INFO", json_mode=False, redact_secrets=True, data_dir=d)
    logging.getLogger("market_intelligence.test").info("loaded api_key=%s", "supersecret")
    for h in logger.handlers:
        h.flush()
    text = (d / "logs" / "market_intelligence.log").read_text()
    assert "api_key=***" in text
    assert "supersecret" not in text
    # timestamps are UTC, ISO-like, with a Z suffix
    assert re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ INFO ", text)


def test_json_mode_one_object_per_line(isolated_data_dir):
    d = resolve_data_dir(None)
    logger = configure_logging("INFO", json_mode=True, redact_secrets=True, data_dir=d)
    logging.getLogger("market_intelligence.test").info("hello")
    logging.getLogger("market_intelligence.test").warning("world")
    for h in logger.handlers:
        h.flush()
    lines = (d / "logs" / "market_intelligence.log").read_text().splitlines()
    records = [json.loads(line) for line in lines]
    assert [r["msg"] for r in records][-2:] == ["hello", "world"]
    assert {"ts", "level", "logger", "msg"} <= set(records[-1])
