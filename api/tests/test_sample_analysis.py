import asyncio
from datetime import datetime, timezone

import httpx

from fatigue_analysis_api.app import SAMPLE_MEASUREMENT_ID, SAMPLE_USER_ID, Settings, create_app
from fatigue_analysis_api.measurements import MeasurementStore, load_selection
from fatigue_analysis_api.models import MeasurementReference, Metadata


class RealAnalyzer:
    mode = "real"
    result_pipeline = "test"
    version = None
    parameter_set_id = None


def test_sample_returns_saved_measurement_without_writing(tmp_path, monkeypatch):
    store = MeasurementStore(tmp_path, "real")
    store.register_user(SAMPLE_USER_ID, "Admin")
    labels = load_selection()
    reference = MeasurementReference(measurement_id=SAMPLE_MEASUREMENT_ID, user_id=SAMPLE_USER_ID,
                                     captured_at=datetime(2026, 12, 2, tzinfo=timezone.utc))
    values = {key: float(index) for index, key in enumerate(labels)}
    store.save_measurement(reference, values, Metadata(pipeline="sample"), list(labels))
    before = store.history(SAMPLE_USER_ID)
    waits = []

    async def fake_sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr("fatigue_analysis_api.app.asyncio.sleep", fake_sleep)

    async def run():
        app = create_app(Settings(tmp_path), analyzer=RealAnalyzer())
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post('/v2/sample-analyses?delay_seconds=3')
            assert response.status_code == 200
            body = response.json()
            assert body['measurement']['measurement_id'] == body['analysis_id'] == SAMPLE_MEASUREMENT_ID
            assert body['measurement']['user_id'] == SAMPLE_USER_ID
            assert {f['id']: f['value'] for f in body['result']['features']} == values
            assert response.headers['X-Analysis-Mode'] == 'sample'
            assert (await client.post('/v2/sample-analyses?delay_seconds=301')).status_code == 422
    asyncio.run(run())
    assert waits == [3]
    assert store.history(SAMPLE_USER_ID) == before
    assert not (tmp_path / '01_raw').exists()


def test_sample_missing_database_does_not_create_it(tmp_path):
    async def run():
        app = create_app(Settings(tmp_path), analyzer=RealAnalyzer())
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.post('/v2/sample-analyses')
            assert response.status_code == 404
            assert response.json()['error']['code'] == 'SAMPLE_MEASUREMENT_NOT_FOUND'
    asyncio.run(run())
    assert not (tmp_path / '10_measurements').exists()
