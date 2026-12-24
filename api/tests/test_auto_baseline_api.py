import asyncio
import sqlite3
from datetime import datetime, timezone
from threading import Event, Thread

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from fatigue_analysis_api.app import Settings, create_app
from fatigue_analysis_api.auto_baseline import AutoBaselineService, BaselineHistoryChanged
from fatigue_analysis_api.schema_v3 import Base
from fatigue_analysis_api.selection import load_map


@pytest.fixture
def configured_v3(tmp_path, monkeypatch):
    monkeypatch.setenv("API_SELECTED_FEATURES_VERSION", "261217_demo")
    directory = tmp_path / "10_measurements" / "sample" / "v3"
    directory.mkdir(parents=True)
    path = directory / "measurements.sqlite3"
    selected = load_map()
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    with engine.begin() as connection:
        Base.metadata.create_all(connection)
        connection.exec_driver_sql("PRAGMA user_version = 3")
        connection.exec_driver_sql("INSERT INTO users (user_id, name) VALUES ('u', 'User'), ('empty', 'Empty')")
        connection.exec_driver_sql("""INSERT INTO measurements (measurement_id, user_id, captured_at, tag)
            VALUES ('old','u','2026-12-01T00:00:00.000000+00:00','入室'),
                   ('new','u','2026-12-02T00:00:00.000000+00:00','退室'),
                   ('partial','empty','2026-12-01T00:00:00.000000+00:00',NULL)""")
        for rule in selected.selected_features:
            tired = -1.0 if rule.tired_dir == "down" else 1.0
            connection.exec_driver_sql(
                "INSERT INTO measurement_features (measurement_id,feature_id,feature_value) VALUES (?,?,?)",
                ("old", rule.id, tired),
            )
            connection.exec_driver_sql(
                "INSERT INTO measurement_features (measurement_id,feature_id,feature_value) VALUES (?,?,?)",
                ("new", rule.id, 0.0),
            )
        connection.exec_driver_sql("INSERT INTO measurement_features VALUES ('partial', 'AU02_trend_mean', 1)")
        connection.exec_driver_sql("INSERT INTO user_baselines VALUES ('u', 'old'), ('empty', 'partial')")
    engine.dispose()
    with TestClient(create_app(Settings(tmp_path, db_purpose="sample", db_schema="v3"))) as client:
        yield client, path


def baseline(path, user="u"):
    with sqlite3.connect(path) as connection:
        row = connection.execute("SELECT measurement_id FROM user_baselines WHERE user_id = ?", (user,)).fetchone()
        return row[0] if row else None


def test_comparison_response_uses_existing_baseline_before_background_update(configured_v3):
    client, path = configured_v3
    response = client.get("/v3/users/u/measurements/new/comparisons")
    assert response.status_code == 200
    assert set(response.json()) == {"measurement_id", "previous", "baseline", "advise"}
    assert response.json()["baseline"]["reference"]["measurement_id"] == "old"
    assert baseline(path) == "new"


def test_api_reselects_idempotently_without_custom_credentials(configured_v3):
    client, path = configured_v3
    url = "/v3/users/u/baseline/auto-select"
    for _ in range(2):
        response = client.post(url)
        assert response.status_code == 200
        assert response.json() == {"measurement_id": "new", "tag": "退室"}
        assert response.headers["cache-control"] == "no-store"
    assert baseline(path) == "new"
    assert client.post("/v3/users/missing/baseline/auto-select").status_code == 404


def test_no_complete_candidate_preserves_existing_baseline(configured_v3):
    client, path = configured_v3
    response = client.post("/v3/users/empty/baseline/auto-select")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "BASELINE_CANDIDATE_NOT_FOUND"
    assert baseline(path, "empty") == "partial"


def test_unsupported_direction_rejects_selection_without_updating(configured_v3, monkeypatch):
    client, path = configured_v3
    monkeypatch.setenv("API_SELECTED_FEATURES_VERSION", "261101_ddi")
    response = client.post("/v3/users/u/baseline/auto-select")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "BASELINE_SELECTION_INVALID"
    assert baseline(path) == "old"


def test_failed_background_selection_does_not_change_response_or_baseline(configured_v3, monkeypatch):
    client, path = configured_v3

    def fail(*args):
        raise ValueError("selection error")

    monkeypatch.setattr(AutoBaselineService, "select_and_update", fail)
    response = client.get("/v3/users/u/measurements/new/comparisons")
    assert response.status_code == 200
    assert response.json()["baseline"]["reference"]["measurement_id"] == "old"
    assert baseline(path) == "old"


def test_response_is_sent_before_background_selection_completes(configured_v3, monkeypatch):
    client, _ = configured_v3
    started, release = Event(), Event()

    def slow_select(*args):
        started.set()
        assert release.wait(5)
        return "ok", "new", None

    monkeypatch.setattr(AutoBaselineService, "select_and_update", slow_select)

    async def exercise():
        body_sent = asyncio.Event()
        first_request = True

        async def receive():
            nonlocal first_request
            if first_request:
                first_request = False
                return {"type": "http.request", "body": b"", "more_body": False}
            await asyncio.Event().wait()

        async def send(message):
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                body_sent.set()

        path = "/v3/users/u/measurements/new/comparisons"
        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.1"},
                 "http_version": "1.1", "method": "GET", "scheme": "http", "path": path,
                 "raw_path": path.encode(), "query_string": b"", "root_path": "",
                 "headers": [(b"host", b"testserver")], "client": ("127.0.0.1", 1234),
                 "server": ("testserver", 80)}
        task = asyncio.create_task(client.app(scope, receive, send))
        try:
            assert await asyncio.to_thread(started.wait, 5)
            assert body_sent.is_set()
        finally:
            release.set()
            await asyncio.wait_for(task, timeout=5)

    asyncio.run(exercise())


def test_history_change_avoids_overwriting_baseline(monkeypatch):
    selected = load_map("261217_demo")
    monkeypatch.setattr("fatigue_analysis_api.auto_baseline.load_map", lambda: selected)
    from types import SimpleNamespace

    item = SimpleNamespace(measurement_id="one", user_id="u", captured_at=datetime.now(timezone.utc),
                           features={rule.id: 0.0 for rule in selected.selected_features})

    class ChangingStore:
        calls = 0
        updated = False

        def history(self, user_id):
            self.calls += 1
            return SimpleNamespace(measurements=[item], baseline_measurement_id=str(self.calls))

        def get_measurement(self, user_id, measurement_id, selected_ids):
            return item

        def set_baseline_v3(self, *args):
            self.updated = True
            return "ok", None

    store = ChangingStore()
    with pytest.raises(BaselineHistoryChanged):
        AutoBaselineService(store).select_and_update("u")
    assert not store.updated


def test_repeated_background_requests_are_coalesced_and_rechecked():
    service = AutoBaselineService(None)
    entered, release = Event(), Event()
    calls = []

    def fake_select(user_id):
        calls.append(user_id)
        if len(calls) == 1:
            entered.set()
            assert release.wait(5)
        return "ok", "one", None

    service.select_and_update = fake_select
    worker = Thread(target=service.update_after_response, args=("u",))
    worker.start()
    try:
        assert entered.wait(5)
        service.update_after_response("u")
        service.update_after_response("u")
    finally:
        release.set()
        worker.join(5)
    assert not worker.is_alive()
    assert calls == ["u", "u"]
