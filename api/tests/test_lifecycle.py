import asyncio
import threading

import httpx
from fastapi.testclient import TestClient

from fatigue_analysis_api.analysis import SampleAnalyzer
from fatigue_analysis_api.app import Settings, create_app


class AcceptVideo:
    def validate(self, video):
        pass


def send(client):
    return client.post("/v1/analyses?pipeline=daily", content=b"video",
                       headers={"Content-Type": "video/mp4"})


def test_leftover_rejected_before_upload_and_not_modified(tmp_path):
    pending = tmp_path / "01_raw/movie/previous.mp4"
    pending.parent.mkdir(parents=True)
    pending.write_bytes(b"original")
    with TestClient(create_app(Settings(tmp_path), validator=AcceptVideo())) as client:
        result = send(client)
    assert result.status_code == 409
    assert result.json()["error"]["code"] == "PENDING_VIDEO_EXISTS"
    assert list(pending.parent.iterdir()) == [pending]
    assert pending.read_bytes() == b"original"


def test_failure_archives_input_and_releases_lock_for_next_request(tmp_path):
    class FailsOnce(SampleAnalyzer):
        calls = 0
        def analyze(self, video, pipeline):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("test failure")
            return super().analyze(video, pipeline)

    with TestClient(create_app(Settings(tmp_path), analyzer=FailsOnce(), validator=AcceptVideo())) as client:
        first, second = send(client), send(client)
    assert first.status_code == 500 and second.status_code == 200
    assert len(list((tmp_path / "01_raw/failed_movie").glob("*.mp4"))) == 1
    assert len(list((tmp_path / "01_raw/processed_movie").glob("*.mp4"))) == 1
    assert not list((tmp_path / "01_raw/movie").iterdir())


def test_disconnect_keeps_lock_until_analysis_stops(tmp_path):
    entered, release = threading.Event(), threading.Event()
    class Blocking(SampleAnalyzer):
        def analyze(self, video, pipeline):
            entered.set()
            assert release.wait(5)
            assert video.exists()
            return super().analyze(video, pipeline)

    async def exercise():
        app = create_app(Settings(tmp_path), analyzer=Blocking(), validator=AcceptVideo())
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            async def post():
                return await client.post("/v1/analyses?pipeline=daily", content=b"video",
                                         headers={"Content-Type": "video/mp4"})
            first = asyncio.create_task(post())
            try:
                assert await asyncio.to_thread(entered.wait, 5)
                first.cancel()
                await asyncio.sleep(0)
                second = await post()
                assert second.status_code == 409
                assert second.json()["error"]["code"] == "SERVER_BUSY"
            finally:
                release.set()
                try:
                    await first
                except asyncio.CancelledError:
                    pass
            assert (await post()).status_code == 200
    asyncio.run(exercise())
