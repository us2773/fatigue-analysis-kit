import sqlite3

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from fatigue_analysis_api.app import Settings, create_app
from fatigue_analysis_api.schema_v3 import Base


class AcceptVideo:
    def validate(self, video):
        pass


@pytest.fixture
def client_v3(tmp_path, monkeypatch):
    monkeypatch.setenv("API_SELECTED_FEATURES_VERSION", "261206_ddi")
    directory = tmp_path / "10_measurements" / "sample" / "v3"
    directory.mkdir(parents=True)
    path = directory / "measurements.sqlite3"
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    with engine.begin() as conn:
        Base.metadata.create_all(conn)
        conn.exec_driver_sql("PRAGMA user_version = 3")
        conn.exec_driver_sql("INSERT INTO users (user_id, name) VALUES ('u', 'User')")
        conn.exec_driver_sql("""INSERT INTO measurements (measurement_id, user_id, captured_at, tag)
            VALUES ('old','u','2026-12-01T00:00:00.000000+00:00','in'),
                   ('empty','u','2026-12-02T00:00:00.000000+00:00','out'),
                   ('new','u','2026-12-03T00:00:00.000000+00:00',NULL)""")
        conn.exec_driver_sql("""INSERT INTO measurement_features (measurement_id, feature_id, feature_value)
            VALUES ('old','AU02_trend_mean',1), ('new','AU02_trend_mean',2),
                   ('new','AU04_trend_mean',3)""")
    engine.dispose()
    settings = Settings(tmp_path, db_purpose="sample", db_schema="v3")
    with TestClient(create_app(settings, validator=AcceptVideo())) as client:
        yield client, path


def test_v3_history_baseline_and_version_guard(client_v3):
    client, path = client_v3
    assert client.get('/v2/users').json()['error']['code'] == 'API_DB_VERSION_MISMATCH'
    assert client.get('/v3/users').json()['users'] == [{'user_id': 'u', 'name': 'User'}]
    history = client.get('/v3/users/u/measurements').json()
    assert [(m['measurement_id'], m['tag']) for m in history['measurements']] == [
        ('new', None), ('empty', 'out'), ('old', 'in')]
    response = client.put('/v3/users/u/baseline', json={'measurement_id': 'empty'})
    assert response.status_code == 400
    assert response.json()['error']['code'] == 'MEASUREMENT_FEATURES_EMPTY'
    response = client.put('/v3/users/u/baseline', json={'measurement_id': 'old'})
    assert response.json() == {'measurement_id': 'old', 'tag': 'in'}
    assert client.put('/v3/users/u/baseline', json={'measurement_id': 'missing'}).status_code == 404
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT measurement_id FROM user_baselines').fetchone() == ('old',)


def test_comparison_skips_empty_and_keeps_existing_missing_feature_result(client_v3):
    client, _ = client_v3
    body = client.get('/v3/users/u/measurements/new/comparisons').json()
    assert body['previous']['reference']['measurement_id'] == 'old'
    assert body['previous']['status'] == 'failed'
    assert 'AU04_trend_mean' in body['previous']['error']['feature_ids']
    assert all(f['describe'] is None for f in body['previous']['features'])
    for url in ['/v3/users/u/comparisons?reference_id=empty&target_id=new',
                '/v3/users/u/comparisons?reference_id=old&target_id=empty',
                '/v3/users/u/measurements/empty/comparisons']:
        response = client.get(url)
        assert response.status_code == 400
        assert response.json()['error']['code'] == 'MEASUREMENT_FEATURES_EMPTY'
    assert client.get('/v3/users/u/comparisons?reference_id=missing&target_id=new').status_code == 404


def test_v3_analysis_persists_optional_tag(client_v3):
    client, path = client_v3
    url = '/v3/analyses?user_id=u&captured_at=2026-12-04T00:00:00%2B00:00'
    for suffix, expected in [('&tag=arrival', 'arrival'), ('', None)]:
        response = client.post(url + suffix, content=b'video', headers={'Content-Type': 'video/mp4'})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body['schema_version'] == '3.0'
        assert body['measurement']['tag'] == expected
        with sqlite3.connect(path) as conn:
            assert conn.execute('SELECT tag FROM measurements WHERE measurement_id = ?',
                                (body['analysis_id'],)).fetchone() == (expected,)
    assert client.post(url + '&tag=a&tag=b', content=b'video',
                       headers={'Content-Type': 'video/mp4'}).status_code == 400


def test_v3_sample_reads_real_database_without_writing(tmp_path, monkeypatch):
    from fatigue_analysis_api.app import SAMPLE_MEASUREMENT_ID, SAMPLE_USER_ID
    from fatigue_analysis_api.measurements import load_selection

    class RealAnalyzer:
        mode = 'real'
        result_pipeline = 'test'
        version = None
        parameter_set_id = None

    monkeypatch.setenv('API_SELECTED_FEATURES_VERSION', '261206_ddi')
    directory = tmp_path / '10_measurements' / 'lab' / 'v3'
    directory.mkdir(parents=True)
    path = directory / 'measurements.sqlite3'
    engine = create_engine(f'sqlite:///{path.as_posix()}')
    values = {key: float(index) for index, key in enumerate(load_selection())}
    with engine.begin() as conn:
        Base.metadata.create_all(conn)
        conn.exec_driver_sql('PRAGMA user_version = 3')
        conn.exec_driver_sql('INSERT INTO users (user_id, name) VALUES (?, ?)', (SAMPLE_USER_ID, 'Sample'))
        conn.exec_driver_sql('INSERT INTO measurements (measurement_id, user_id, captured_at, tag) VALUES (?, ?, ?, ?)',
                             (SAMPLE_MEASUREMENT_ID, SAMPLE_USER_ID, '2026-12-02T00:00:00+00:00', 'sample'))
        for key, value in values.items():
            conn.exec_driver_sql('INSERT INTO measurement_features (measurement_id, feature_id, feature_value) VALUES (?, ?, ?)',
                                 (SAMPLE_MEASUREMENT_ID, key, value))
    engine.dispose()
    with TestClient(create_app(Settings(tmp_path, db_purpose='lab', db_schema='v3'), analyzer=RealAnalyzer())) as client:
        response = client.post('/v3/sample-analyses')
        assert response.status_code == 200
        assert response.json()['schema_version'] == '3.0'
        assert response.json()['measurement']['tag'] == 'sample'
        assert {f['id']: f['value'] for f in response.json()['result']['features']} == values
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT COUNT(*) FROM measurements').fetchone() == (1,)


def test_v2_db_rejects_v3_requests(tmp_path, monkeypatch):
    from fatigue_analysis_api.measurements import MeasurementStore

    monkeypatch.setenv('API_SELECTED_FEATURES_VERSION', '261206_ddi')
    MeasurementStore(tmp_path, 'sample').register_user('u', 'User')
    with TestClient(create_app(Settings(tmp_path))) as client:
        assert client.get('/v2/users').status_code == 200
        response = client.get('/v3/users')
        assert response.status_code == 409
        assert response.json()['error']['code'] == 'API_DB_VERSION_MISMATCH'
