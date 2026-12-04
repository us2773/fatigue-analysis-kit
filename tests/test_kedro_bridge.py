"""Exercise the actual Kedro session/Parquet/JSON boundary with synthetic data."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("kedro")
pd = pytest.importorskip("pandas")
yaml = pytest.importorskip("yaml")
pytest.importorskip("pyarrow")

ROOT = Path(__file__).resolve().parents[1]


def project(tmp_path):
    root = tmp_path / "project"
    (root / "src/fatigued_face_space/common").mkdir(parents=True)
    (root / ".git").mkdir()
    (root / "conf/base").mkdir(parents=True)
    shutil.copyfile(ROOT / "fatigued-face-space/pyproject.toml", root / "pyproject.toml")
    (root / "conf/base/parameters.yml").write_text("{}")
    return root


def test_saved_parquet_to_json_and_exact_manifest(tmp_path):
    from fatigued_face_space.common.selected_features import load_selected_features
    root = project(tmp_path)
    data = root / "data"
    parquet = data / "features.parquet/source/features.parquet"
    parquet.parent.mkdir(parents=True)
    pd.DataFrame({entry["id"]: [2.18] for entry in load_selected_features()}, index=["movie"]).to_parquet(parquet)
    catalog = {
        "filtered_integrated_feature": {"type": "pandas.ParquetDataset", "filepath": "data/features.parquet", "versioned": True},
        "json_response": {"type": "json.JSONDataset", "filepath": "data/response.json", "versioned": True,
                          "save_args": {"allow_nan": False}},
    }
    (root / "conf/base/catalog.yml").write_text(yaml.safe_dump(catalog))
    manifest = data / "run.json"
    result = subprocess.run([
        sys.executable, str(ROOT / "scripts/run_kedro.py"), "--env", "base",
        "--pipeline", "json_response", "--manifest", str(manifest),
        "--params-json", json.dumps({"json_response": {"analysis_id": "req-1",
            "expected_movie_name": "movie.mp4", "analysis_version": "test", "parameter_set_id": "params"}}),
        "--load-versions-json", json.dumps({"filtered_integrated_feature": "source"}),
    ], cwd=root, env={**os.environ, "DO_NOT_TRACK": "1"}, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    info = json.loads(manifest.read_text())
    response = json.loads((root / info["filepath"] / info["version"] / "response.json").read_text())
    assert response["analysis_id"] == "req-1"
    assert response["status"] == "succeeded"
    assert len(response["result"]["features"]) == len(load_selected_features())


def test_set_filter_selects_latest_saved_version_with_actual_catalog(tmp_path):
    root = project(tmp_path)
    target = root / "src/fatigued_face_space/common/selected_features_map.yaml"
    target.write_text("original")
    for version, feature in [("2026-01", "AU01_trend_mean"), ("2026-02", "AU02_trend_mean")]:
        path = root / "data/selection.yaml" / version / "selection.yaml"
        path.parent.mkdir(parents=True)
        path.write_text(yaml.safe_dump({"selected_features": [
            {"id": feature, "label": feature, "tired_dir": "up"}]}))
    (root / "conf/base/catalog.yml").write_text(yaml.safe_dump({"selected_features_map": {
        "type": "yaml.YAMLDataset", "filepath": "data/selection.yaml", "versioned": True}}))
    result = subprocess.run([sys.executable, "-m", "kedro", "set", "filter", "--env", "base"],
                            cwd=root, input="y\n", capture_output=True, text=True,
                            env={**os.environ, "DO_NOT_TRACK": "1"}, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "2026-02" in result.stdout
    assert yaml.safe_load(target.read_text())["selected_features"][0]["id"] == "AU02_trend_mean"


def test_selection_runtime_override_keeps_other_openface_settings(tmp_path):
    root = project(tmp_path)
    movies = root / "data/01_raw/movie"
    movies.mkdir(parents=True)
    (movies / "test.mov").write_bytes(b"synthetic")
    (root / "conf/base/parameters.yml").write_text(yaml.safe_dump({"openface": {
        "input_dir": "data/01_raw/movie", "input_ext": "/*.mp4",
        "temporary_dir": "data/02_intermediate/openface_temporary",
        "result_dir": "data/02_intermediate/openface_result", "result_ext": "/*.parquet",
        "au_model": "static"}}))
    (root / "conf/base/catalog.yml").write_text(yaml.safe_dump({"movie_list": {
        "type": "json.JSONDataset", "filepath": "data/movie_list.json"}}))
    manifest = root / "data/selected.json"
    result = subprocess.run([sys.executable, str(ROOT / "scripts/run_kedro.py"),
        "--env", "base", "--pipeline", "select_movie", "--manifest", str(manifest),
        "--params-json", json.dumps({"openface": {"input_ext": "/*.mov"}})],
        cwd=root, capture_output=True, text=True, timeout=60,
        env={**os.environ, "DO_NOT_TRACK": "1"})
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads((root / "data/movie_list.json").read_text()) == ["test"]
    assert json.loads(manifest.read_text())["openface"]["au_model"] == "static"
