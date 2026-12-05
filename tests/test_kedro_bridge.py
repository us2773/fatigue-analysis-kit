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
    result = subprocess.run([sys.executable, "-m", "kedro", "set", "filter", "--env", "base", "--output", str(target)],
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
