import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fatigue_analysis_api.comparison import compare_measurements, describe_feature
from fatigue_analysis_api.selection import load_map, Selection
from fatigue_analysis_api.app import create_app, Settings
from fatigue_analysis_api.measurements import MeasurementStore
from fatigue_analysis_api.models import MeasurementReference, Metadata


@pytest.fixture
def selection():
    return Selection(version="261206_test", selected_features=[dict(
        id="AU02_trend_mean", label="眉", tired_dir="up", description="上がっています。")])


def snapshot(value, mid="a", user="u"):
    return dict(measurement_id=mid, user_id=user, captured_at="2026-12-01T00:00:00Z",
                features={"AU02_trend_mean": value}, metadata=dict(
                    pipeline="analyze", analysis_version="v1", parameter_set_id="p1"))


def test_descriptions_and_directions(selection):
    assert describe_feature("AU02_trend_mean", 1, 2, 0, selection) == "前回より、上がっています。"
    assert describe_feature("AU02_trend_mean", 1, 2, 1, selection) == "普段と比べて、上がっています。"
    for target in (0, 1):
        assert describe_feature("AU02_trend_mean", 1, target, 0, selection) is None
    with pytest.raises(ValueError):
        describe_feature("AU03_trend_mean", 1, 2, 0, selection)


@pytest.mark.parametrize("bad", [None, "2", True, float("nan"), float("inf")])
def test_invalid_values_keep_available_side(selection, bad):
    result = compare_measurements(snapshot(1), snapshot(bad), 0, selection)
    assert result["status"] == "failed"
    assert result["features"][0] == dict(id="AU02_trend_mean", label="眉", reference=1.,
                                        target=None, difference=None, describe=None)
    json.dumps(result, allow_nan=False)


def test_metadata_and_identity_are_independent(selection):
    ref, target = snapshot(1), snapshot(2, user="other")
    target["metadata"].update(pipeline="different", parameter_set_id=None)
    result = compare_measurements(ref, target, 0, selection)
    assert result["status"] == "succeeded"
    assert result["metadata"]["warnings"] == [dict(field="pipeline", reason="mismatch"),
                                               dict(field="parameter_set_id", reason="unknown")]
    assert compare_measurements(ref, ref, 0, selection)["metadata"]["warnings"] == []


@pytest.mark.parametrize("ref_version,target_version", [
    (None, None), (None, "v1"), ("v1", None), ("", "v1"), ("v1", ""),
    ("v1", "v1"), ("v1", "v2"),
])
def test_optional_analysis_version_warnings(selection, ref_version, target_version):
    ref, target = snapshot(1), snapshot(2)
    ref["metadata"]["analysis_version"] = ref_version
    target["metadata"]["analysis_version"] = target_version
    expected = ([dict(field="analysis_version", reason="mismatch")]
                if ref_version and target_version and ref_version != target_version else [])
    assert compare_measurements(ref, target, 0, selection)["metadata"]["warnings"] == expected


def test_missing_metadata_retains_required_condition_warnings(selection):
    ref, target = snapshot(1), snapshot(2)
    ref.pop("metadata")
    assert compare_measurements(ref, target, 0, selection)["metadata"]["warnings"] == [
        dict(field="pipeline", reason="unknown"),
        dict(field="parameter_set_id", reason="unknown"),
    ]


def test_threshold_equalities_and_overflow():
    selection = Selection(version="261206_test", selected_features=[dict(
        id="x", label="x", tired_dir="down", description="下がっています。",
        unchanged=.01, thresholds=[.1,.5], degrees=["少し", "", "かなり"])])
    assert describe_feature("x", 0., -.01, 0, selection) is None
    assert describe_feature("x", 0., -.1, 0, selection) == "前回より、少し下がっています。"
    assert describe_feature("x", 0., -.5, 0, selection) == "前回より、下がっています。"
    assert describe_feature("x", 0., -1., 0, selection) == "前回より、かなり下がっています。"


def test_failed_comparison_keeps_good_difference_but_no_descriptions(selection):
    selection = Selection(version="261206_test", selected_features=[
        selection.selected_features[0], dict(id="bad", label="bad", tired_dir="up")])
    result = compare_measurements(snapshot(1), snapshot(2), 0, selection)
    assert result["status"] == "failed"
    assert result["features"][0]["difference"] == 1
    assert all(f["describe"] is None for f in result["features"])
    assert result["error"]["feature_ids"] == ["bad"]


def test_all_shipped_maps_are_valid():
    root = Path(__file__).parents[1] / "config/selected_features_map"
    for directory in root.iterdir():
        assert load_map(directory.name).selected_features


@pytest.mark.parametrize("value", [None, "", "  "])
def test_selection_version_is_required(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("API_SELECTED_FEATURES_VERSION", raising=False)
    else:
        monkeypatch.setenv("API_SELECTED_FEATURES_VERSION", value)
    with pytest.raises(ValueError, match="API_SELECTED_FEATURES_VERSION is required"):
        load_map()


def test_api_startup_requires_selection_version(monkeypatch, tmp_path):
    monkeypatch.delenv("API_SELECTED_FEATURES_VERSION", raising=False)
    with pytest.raises(ValueError, match="API_SELECTED_FEATURES_VERSION is required"):
        with TestClient(create_app(Settings(tmp_path))):
            pass


@pytest.mark.parametrize("difference,degree", [
    (.001, "少しだけ"), (.01, "少しだけ"), (.010001, ""),
    (.1, ""), (.100001, "かなり"), (.5, "かなり"), (.500001, "かなり"),
])
@pytest.mark.parametrize("method,prefix", [(0, "前回より"), (1, "普段と比べて")])
def test_experiment_degrees_for_current_map(difference, degree, method, prefix):
    selection = load_map("261206_ddi")
    for rule in selection.selected_features:
        target = -difference if rule.tired_dir == "down" else difference
        assert describe_feature(rule.id, 0, target, method, selection) == (
            f"{prefix}、{degree}{rule.description}")
        assert describe_feature(rule.id, 0, 0, method, selection) is None
        assert describe_feature(rule.id, 0, -target, method, selection) is None


@pytest.mark.parametrize("version", ["../bad", "C:/bad", "261206_../bad"])
def test_version_is_not_a_path(version):
    with pytest.raises(ValueError):
        load_map(version)


def test_comparison_api_scopes_and_selects(tmp_path):
    store = MeasurementStore(tmp_path, "sample")
    store.register_user("u", "User")
    store.register_user("v", "Other")
    selection = load_map()
    for mid, day, user in [("a", 1, "u"), ("b", 2, "u"), ("c", 3, "u"), ("x", 1, "v")]:
        store.save_measurement(MeasurementReference(measurement_id=mid, user_id=user,
            captured_at=f"2026-12-{day:02}T00:00:00Z"),
            {key: float(day) for key in selection.labels}, Metadata(), list(selection.labels))
    store.set_baseline("u", "a")
    with TestClient(create_app(Settings(tmp_path))) as client:
        result = client.get('/v2/users/u/measurements/c/comparisons')
        assert result.status_code == 200
        body = result.json()
        assert body['previous']['reference']['measurement_id'] == 'b'
        assert body['baseline']['reference']['measurement_id'] == 'a'
        assert len(body['previous']['features']) == len(selection.labels)
        assert body['advise'] is None
        assert body['previous']['metadata']['warnings'] == [
            dict(field="pipeline", reason="unknown"),
            dict(field="parameter_set_id", reason="unknown"),
        ]
        assert client.get('/v2/users/u/measurements/a/comparisons').json()['previous'] is None
        assert client.get('/v2/users/u/comparisons?reference_id=x&target_id=c').status_code == 404
        assert client.get('/v2/users/u/comparisons?reference_id=a&target_id=c&method=7').status_code == 422
        assert client.get('/v2/users/u/comparisons?reference_id=a&target_id=c&method=1').json()['status'] == 'succeeded'
