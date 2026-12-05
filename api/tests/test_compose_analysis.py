import json
import subprocess
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as parquet
import pytest
import yaml
from fastapi.testclient import TestClient

from fatigue_analysis_api.app import Settings, create_app
from fatigue_analysis_api.compose_analysis import AnalysisExecutionError, ComposeAnalyzer
from fatigue_analysis_api.measurements import MeasurementStore
from fatigue_analysis_api.models import AnalysisResponse, AnalysisResult, Feature, Metadata


@pytest.fixture
def adapter(tmp_path):
    (tmp_path / "compose.yaml").write_text("services: {}")
    return ComposeAnalyzer(tmp_path, tmp_path / "data", "adopted-env",
                           version="test-code", parameter_set_id="test-config")


def fake_services(adapter, monkeypatch, *, wrong_movie=False, wrong_id=False):
    calls = []
    def execute(analysis_id, stage, service, args):
        calls.append((stage, service, args))
        if service == "openface":
            return
        manifest = Path(args[args.index("--manifest") + 1])
        manifest = adapter.data_dir / manifest.relative_to("/app/data")
        config = {
            "select_movie": ("movie_list", "data/02_intermediate/movie_list.json", None),
            "analyze": ("filtered_integrated_feature", "data/04_feature/filtered.parquet", "exact-analysis"),
            "json_response": ("json_response", "data/09_json_response/response.json", "exact-json"),
        }
        dataset, filepath, version = config[stage]
        info = {"pipeline": stage, "dataset": dataset, "filepath": filepath, "version": version}
        path = adapter._output_path(info, stage)
        path.parent.mkdir(parents=True, exist_ok=True)
        if stage == "select_movie":
            path.write_text(json.dumps(["old-movie" if wrong_movie else analysis_id]))
            info["openface"] = {
                "input_dir": "data/01_raw/movie", "temporary_dir": "data/02_intermediate/openface_temporary",
                "result_dir": "data/02_intermediate/openface_result", "au_model": "static",
            }
        elif stage == "analyze":
            # A different, newer version exists, and must not be selected.
            other = path.parent.parent / "zzz-newer" / path.name
            other.parent.mkdir()
            other.write_bytes(b"unrelated")
        else:
            params = json.loads(args[args.index("--params-json") + 1])["json_response"]
            versions = json.loads(args[args.index("--load-versions-json") + 1])
            assert versions == {"filtered_integrated_feature": "exact-analysis"}
            assert params["analysis_id"] == analysis_id
            response = AnalysisResponse(
                analysis_id="wrong" if wrong_id else analysis_id, status="succeeded",
                result=AnalysisResult(features=[Feature(id="feature", label="特徴量", value=2.18)]),
                metadata=Metadata(pipeline="analyze", analysis_version="test-code", parameter_set_id="test-config"),
            )
            path.write_text(response.model_dump_json(), encoding="utf-8")
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps(info))
    monkeypatch.setattr(adapter, "_run_service", execute)
    return calls


def test_real_adapter_uses_exact_versions_and_checks_request_id(adapter, monkeypatch):
    calls = fake_services(adapter, monkeypatch)
    video = adapter.data_dir / "01_raw/movie" / f"{uuid4().hex}.mov"
    result = adapter.analyze(video, "daily")
    assert result.features[0].value == 2.18
    assert [call[0] for call in calls] == ["select_movie", "au_extraction", "analyze", "json_response"]
    assert json.loads(calls[0][2][calls[0][2].index("--params-json") + 1])["openface"]["input_ext"] == "/*.mov"


@pytest.mark.parametrize("wrong_movie,wrong_id,code", [
    (True, False, "VIDEO_MISMATCH"), (False, True, "ANALYSIS_ID_MISMATCH"),
])
def test_unrelated_results_never_become_success(adapter, monkeypatch, wrong_movie, wrong_id, code):
    calls = fake_services(adapter, monkeypatch, wrong_movie=wrong_movie, wrong_id=wrong_id)
    with pytest.raises(AnalysisExecutionError, match=code):
        adapter.analyze(Path(f"{uuid4().hex}.mp4"), "daily")
    if wrong_movie:
        assert len(calls) == 1


def test_v2_queries_adopted_features_and_reselects_without_reanalysis(adapter, monkeypatch, tmp_path):
    feature_map = tmp_path / "selection.yaml"
    def select_features(*ids):
        feature_map.write_text(yaml.safe_dump({"selected_features": [
            {"id": key, "label": key, "tired_dir": "up"} for key in ids
        ]}), encoding="utf-8")
    select_features("AU04_trend_mean", "AU02_trend_mean")
    monkeypatch.setenv("FF_SELECTED_FEATURES_MAP", str(feature_map))
    monkeypatch.setattr(adapter, "_extract_aus", lambda video: video.stem)
    def extract(analysis_id, stage):
        assert stage == "extract_all_features"
        manifest = {"pipeline": stage, "dataset": "integrated_feature",
                    "filepath": "data/all.parquet", "version": analysis_id}
        path = adapter._output_path(manifest, stage)
        path.parent.mkdir(parents=True)
        table = pa.table({"AU02_trend_mean": [2.0], "AU04_trend_mean": [4.0],
                          "AU01_peakfreq": [0.0], "AU25_trend_var": [float("nan")],
                          "movie": [analysis_id]})
        table = table.replace_schema_metadata({b"pandas": b'{"index_columns":["movie"]}'})
        parquet.write_table(table, path)
        return manifest
    monkeypatch.setattr(adapter, "_kedro", extract)
    class AcceptVideo:
        def validate(self, video):
            pass
    store = MeasurementStore(adapter.data_dir, "real")
    store.register_user("user", "Test")
    with TestClient(create_app(Settings(adapter.data_dir), analyzer=adapter, validator=AcceptVideo())) as client:
        result = client.post("/v2/analyses", params={
            "pipeline": "daily", "user_id": "user", "captured_at": "2026-12-05T00:00:00Z",
        }, content=b"synthetic", headers={"Content-Type": "video/mp4"})
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["status"] == "succeeded"
    assert [(f["id"], f["value"]) for f in body["result"]["features"]] == [
        ("AU04_trend_mean", 4.0), ("AU02_trend_mean", 2.0)]
    mid = body["measurement"]["measurement_id"]
    with closing(sqlite3.connect(store.path)) as db:
        assert dict(db.execute("SELECT feature_id, feature_value FROM measurement_features "
                               "WHERE measurement_id = ?", (mid,))) == {
            "AU02_trend_mean": 2.0, "AU04_trend_mean": 4.0,
            "AU01_peakfreq": 0.0, "AU25_trend_var": None,
        }
    select_features("AU01_peakfreq")
    assert store.get_measurement("user", mid).features == {"AU01_peakfreq": 0.0}


@pytest.mark.parametrize("stopped", [True, False])
def test_timeout_stops_named_container_or_requires_input_preservation(adapter, monkeypatch, stopped):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 1)
    monkeypatch.setattr(subprocess, "run", timeout)
    names = []
    monkeypatch.setattr(adapter, "_remove_container", lambda name: names.append(name) or stopped)
    with pytest.raises(AnalysisExecutionError) as error:
        adapter._run_service("id", "analyze", "kedro", ["run"])
    assert error.value.preserve_input == (not stopped)
    assert error.value.code == ("ANALYSIS_TIMEOUT" if stopped else "ANALYSIS_STOP_UNCONFIRMED")
    assert names == ["ff-api-id-analyze"]


def test_api_to_real_adapter_returns_contract_and_archives_only_its_video(adapter, monkeypatch):
    fake_services(adapter, monkeypatch)
    class AcceptVideo:
        def validate(self, video):
            pass
    with TestClient(create_app(Settings(adapter.data_dir), analyzer=adapter, validator=AcceptVideo())) as client:
        result = client.post("/v1/analyses?pipeline=daily", content=b"synthetic",
                             headers={"Content-Type": "video/mp4"})
    assert result.status_code == 200, result.text
    response = result.json()
    assert response["metadata"]["pipeline"] == "analyze"
    assert response["result"]["features"][0]["value"] == 2.18
    assert (adapter.data_dir / "01_raw/processed_movie" / f"{response['analysis_id']}.mp4").read_bytes() == b"synthetic"


def test_unconfirmed_stop_blocks_next_request_without_moving_active_input(adapter, monkeypatch):
    def still_running(*_):
        raise AnalysisExecutionError("ANALYSIS_STOP_UNCONFIRMED", "analyze", preserve_input=True)
    monkeypatch.setattr(adapter, "analyze", still_running)
    class AcceptVideo:
        def validate(self, video):
            pass
    with TestClient(create_app(Settings(adapter.data_dir), analyzer=adapter, validator=AcceptVideo())) as client:
        headers = {"Content-Type": "video/mp4"}
        first = client.post("/v1/analyses?pipeline=daily", content=b"one", headers=headers)
        second = client.post("/v1/analyses?pipeline=daily", content=b"two", headers=headers)
    assert first.status_code == 500 and second.status_code == 409
    assert second.json()["error"]["code"] == "PENDING_VIDEO_EXISTS"
    assert len(list((adapter.data_dir / "01_raw/movie").glob("*.mp4"))) == 1


def test_daemon_host_paths_are_used_for_child_mounts(tmp_path):
    (tmp_path / "compose.yaml").write_text("services: {}")
    value = ComposeAnalyzer(tmp_path, tmp_path / "data", "env", host_project_dir="C:/research/kit")
    assert value.child_env["STACK_DATA_DIR"] == "C:/research/kit/data"
    assert value.child_env["STACK_CONF_DIR"] == "C:/research/kit/fatigued-face-space/conf"
