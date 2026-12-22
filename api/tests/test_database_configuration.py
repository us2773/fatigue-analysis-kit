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


@pytest.mark.parametrize("version", [1, 2, 3])
def test_create_requested_schema(tmp_path, version):
    args = [sys.executable, "-m", "fatigue_analysis_api.database_admin", "--data-dir", str(tmp_path),
            "--purpose", "lab", "--schema", f"v{version}"]
    result = subprocess.run(args, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    path = tmp_path / "10_measurements" / "lab" / f"v{version}" / "measurements.sqlite3"
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (version,)
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        columns = {row[1] for row in connection.execute("PRAGMA table_info(measurements)")}
        assert {"users", "measurements", "user_baselines"} <= tables
        if version == 1:
            assert "measurement_features" not in tables
            assert {"AU02_trend_mean", "AU45_trend_var", "AU26_peakfreq"} <= columns
            assert len(columns) == 27
        else:
            assert "measurement_features" in tables
            assert "AU02_trend_mean" not in columns
    if version == 1:
        with pytest.raises(ValueError, match="schema version"):
            configured_database(tmp_path, "real", "lab", "v1")
    elif version == 2:
        assert configured_database(tmp_path, "real", "lab", "v2") == path
    else:
        with pytest.raises(ValueError, match="schema version"):
            configured_database(tmp_path, "real", "lab", "v3")


def test_v3_tags_constraints_and_no_features(tmp_path):
    args = [sys.executable, "-m", "fatigue_analysis_api.database_admin", "--data-dir", str(tmp_path),
            "--purpose", "lab", "--schema", "v3"]
    assert subprocess.run(args, capture_output=True).returncode == 0
    path = tmp_path / "10_measurements" / "lab" / "v3" / "measurements.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("INSERT INTO users (user_id, name) VALUES ('u', 'User'), ('other', 'Other')")
        connection.execute("INSERT INTO measurements (measurement_id, user_id, captured_at, tag) VALUES (?, ?, ?, ?)",
                           ('m1', 'u', '2026-12-22T10:00:00Z', '自由なタグ'))
        connection.execute("INSERT INTO measurements (measurement_id, user_id, captured_at) VALUES (?, ?, ?)",
                           ('m2', 'u', '2026-12-22T11:00:00Z'))
        assert connection.execute("SELECT tag FROM measurements ORDER BY measurement_id").fetchall() == [('自由なタグ',), (None,)]
        assert connection.execute("SELECT COUNT(*) FROM measurement_features").fetchone() == (0,)
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("INSERT INTO user_baselines (user_id, measurement_id) VALUES ('other', 'm1')")
    assert subprocess.run(args, capture_output=True).returncode != 0


def test_unknown_schema_does_not_create_directory(tmp_path):
    args = [sys.executable, "-m", "fatigue_analysis_api.database_admin", "--data-dir", str(tmp_path),
            "--purpose", "lab", "--schema", "v4"]
    assert subprocess.run(args, capture_output=True).returncode != 0
    assert not (tmp_path / "10_measurements").exists()
