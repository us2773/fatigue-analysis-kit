import sqlite3
import logging
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from fatigue_analysis_api.app import Settings, create_app
from fatigue_analysis_api.measurements import MeasurementStore, configured_database


def create_db(root, purpose="sample", schema="v2"):
    directory = root / "10_measurements" / purpose / schema
    directory.mkdir(parents=True)
    path = directory / "measurements.sqlite3"
    # Use the existing initialization logic to construct a real schema.
    store = MeasurementStore(root, "sample")
    store.register_user("test", "Test")
    store._engine.dispose()
    store.path.replace(path)
    return path


def test_explicit_database_is_used_at_startup(tmp_path):
    path = create_db(tmp_path)
    settings = Settings(tmp_path, db_purpose="sample", db_schema="v2")
    with TestClient(create_app(settings)) as client:
        assert client.get("/v2/users").json()["users"][0]["user_id"] == "test"
    assert path.exists()


@pytest.mark.parametrize("mode,purpose", [("sample", "lab"), ("real", "sample")])
def test_reject_wrong_mode(tmp_path, mode, purpose):
    with pytest.raises(ValueError, match="purpose"):
        configured_database(tmp_path, mode, purpose, "v2")


def test_exactly_one_existing_database(tmp_path):
    directory = tmp_path / "10_measurements" / "lab" / "v2"
    directory.mkdir(parents=True)
    with pytest.raises(ValueError, match="exactly one"):
        configured_database(tmp_path, "real", "lab", "v2")
    for filename in ("one.db", "two.sqlite3"):
        sqlite3.connect(directory / filename).close()
    with pytest.raises(ValueError, match="exactly one"):
        configured_database(tmp_path, "real", "lab", "v2")


def test_reject_invalid_path_and_wrong_schema(tmp_path):
    with pytest.raises(ValueError, match="directory name"):
        configured_database(tmp_path, "real", "../sample", "v2")
    directory = tmp_path / "10_measurements" / "lab" / "v2"
    directory.mkdir(parents=True)
    sqlite3.connect(directory / "one.db").close()
    with pytest.raises(ValueError, match="schema version"):
        configured_database(tmp_path, "real", "lab", "v2")


def test_server_refuses_invalid_database_at_startup(tmp_path):
    app = create_app(Settings(tmp_path, db_purpose="sample", db_schema="v2"))
    with pytest.raises(ValueError, match="directory"):
        with TestClient(app):
            pass


def test_access_log_omits_query_values(tmp_path, caplog):
    path = create_db(tmp_path)
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        with TestClient(create_app(Settings(tmp_path, db_purpose="sample", db_schema="v2"))) as client:
            client.get("/health?user_id=private-user")
    assert path.exists()
    assert "request method=GET route=/health status=200" in caplog.text
    assert "private-user" not in caplog.text


def test_database_creation_requires_explicit_empty_directory(tmp_path):
    args = [sys.executable, "-m", "fatigue_analysis_api.database_admin", "--data-dir", str(tmp_path),
            "--purpose", "lab", "--schema", "v2"]
    assert subprocess.run(args, capture_output=True).returncode == 0
    database = configured_database(tmp_path, "real", "lab", "v2")
    assert database.exists()
    assert subprocess.run(args, capture_output=True).returncode != 0
