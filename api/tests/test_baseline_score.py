import json
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from itertools import permutations
from pathlib import Path

import pytest
import yaml

from fatigue_analysis_api.baseline_score import Snapshot, assess_measurement, select_baseline
from fatigue_analysis_api.models import MeasurementComparisons
from fatigue_analysis_api.selection import Selection, load_map


def ranges():
    return [dict(min=minimum, max=maximum, message=f"level-{level}", description=f"description-{level}")
            for level, (minimum, maximum) in enumerate([(0, 2), (3, 4), (5, 6), (7, 8)])]


@pytest.fixture
def selection():
    return Selection(version="261217_test", selected_features=[
        dict(id=f"f{i}", label=f"f{i}", tired_dir="down" if i == 7 else "up")
        for i in range(8)
    ], overall_assessments=ranges())


def snapshot(name, values, day=1, user="u", when=None):
    return Snapshot(name, user, when or datetime(2026, 1, day, tzinfo=timezone.utc),
                    {f"f{i}": value for i, value in enumerate(values)})


def test_pairwise_majority_and_ties_are_independent_of_input_order(selection):
    # Each vector wins one pair: A beats B, B beats C, C beats A (5 vs 3).
    # f7 is reversed because this feature's tired direction is down.
    a = snapshot("a", [1, 1, 2, 2, 3, 3, 1, -3], 1)
    b = snapshot("b", [2, 2, 3, 3, 1, 1, 2, -1], 2)
    c = snapshot("c", [3, 3, 1, 1, 2, 2, 3, -2], 3)
    for ordering in permutations([a, b, c]):
        assert select_baseline(ordering, selection) == a


def test_lower_wins_and_down_direction_is_reversed(selection):
    older = snapshot("a", [1] * 8, 1)
    newer = snapshot("b", [0] * 7 + [2], 2)
    assert select_baseline([older, newer], selection) == newer


def test_single_all_draw_and_equal_time_tie(selection):
    first = snapshot("b", [1] * 8)
    same_time = snapshot("a", [1] * 8)
    later = snapshot("c", [1] * 8, 2)
    assert select_baseline([later], selection) == later
    assert select_baseline([later, first, same_time], selection) == same_time


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), True, "1"])
def test_incomplete_or_invalid_measurements_are_excluded(selection, bad):
    good = snapshot("good", [2] * 8, 2)
    invalid = snapshot("invalid", [bad] + [0] * 7)
    assert select_baseline([invalid, good], selection) == good
    assert select_baseline([invalid], selection) is None
    assert select_baseline([], selection) is None


def test_feature_specific_threshold_is_respected():
    rules = [dict(id=f"f{i}", label=f"f{i}", tired_dir="up", unchanged=.1,
                  thresholds=[.5], degrees=["", ""]) for i in range(8)]
    selection = Selection(version="261217_test", selected_features=rules, overall_assessments=ranges())
    baseline = snapshot("base", [0] * 8)
    current = snapshot("current", [.1] * 4 + [.10001] * 4, 2)
    assert assess_measurement(baseline, current, None, selection).changed_feature_count == 4


@pytest.mark.parametrize("count,level", [(0, 0), (2, 0), (3, 1), (4, 1),
                                          (5, 2), (6, 2), (7, 3), (8, 3)])
def test_score_boundaries_and_tired_direction(selection, count, level):
    baseline = snapshot("base", [0] * 8)
    values = [1 if i < count else 0 for i in range(7)] + [-1 if count == 8 else 0]
    current = snapshot("current", values, 2)
    result = assess_measurement(baseline, current, None, selection)
    assert (result.changed_feature_count, result.message, result.description,
            result.previous_changed_feature_count, result.comparison_to_previous) == (
        count, f"level-{level}", f"description-{level}", None, None)


@pytest.mark.parametrize("previous_count,current_count,comparison", [(2, 4, "more"),
    (5, 3, "fewer"), (4, 4, "same")])
def test_previous_and_current_use_same_baseline(selection, previous_count, current_count, comparison):
    baseline = snapshot("base", [5] * 8)
    previous = snapshot("previous", [6 if i < previous_count else 5 for i in range(7)] + [5], 2)
    current = snapshot("current", [6 if i < current_count else 5 for i in range(7)] + [5], 3)
    result = assess_measurement(baseline, current, previous, selection)
    assert (result.changed_feature_count, result.previous_changed_feature_count,
            result.comparison_to_previous) == (current_count, previous_count, comparison)


def test_missing_baseline_current_and_previous(selection):
    good = snapshot("good", [1] * 8)
    missing = snapshot("missing", [None] + [1] * 7, 2)
    assert assess_measurement(None, good, None, selection) is None
    assert assess_measurement(missing, good, None, selection) is None
    assert assess_measurement(good, missing, None, selection) is None
    result = assess_measurement(good, good, missing, selection)
    assert (result.changed_feature_count == 0 and result.previous_changed_feature_count is None
            and result.comparison_to_previous is None)


def test_rejects_cross_user_duplicate_and_invalid_configuration(selection):
    first = snapshot("a", [0] * 8)
    with pytest.raises(ValueError, match="same user"):
        select_baseline([first, snapshot("b", [0] * 8, user="other")], selection)
    with pytest.raises(ValueError, match="Duplicate"):
        select_baseline([first, first], selection)
    with pytest.raises(ValueError, match="time zone"):
        select_baseline([snapshot("b", [0] * 8, when=datetime(2026, 1, 1))], selection)
    with pytest.raises(ValueError, match="same user"):
        assess_measurement(first, snapshot("b", [0] * 8, user="other"), None, selection)
    bad_direction = Selection(version="261217_test", selected_features=[
        dict(id=f"f{i}", label=f"f{i}", tired_dir="change" if i == 0 else "up") for i in range(8)])
    with pytest.raises(ValueError, match="up or down"):
        select_baseline([first], bad_direction)


def test_current_system_selection_is_compatible():
    selected = load_map("261217_demo")
    features = {rule.id: 0. for rule in selected.selected_features}
    one = Snapshot("one", "u", datetime.now(timezone.utc) - timedelta(days=1), features)
    two = Snapshot("two", "u", datetime.now(timezone.utc), features)
    assert select_baseline([two, one], selected) == one
    result = assess_measurement(one, two, one, selected)
    assert result.changed_feature_count == 0
    assert result.message == "元気そうに見えるよ！"
    assert "ほとんど現れていません" in result.description


@pytest.mark.parametrize("feature_count", [1, 3, 9, 12])
def test_variable_feature_counts_and_configured_number_of_assessments(feature_count):
    rules = [dict(id=f"f{i}", label=f"f{i}", tired_dir="up") for i in range(feature_count)]
    assessments = [dict(min=0, max=0, message="unchanged", description="none")]
    if feature_count:
        assessments.append(dict(min=1, max=feature_count, message="changed", description="some"))
    selected = Selection(version="261217_test", selected_features=rules, overall_assessments=assessments)
    baseline = snapshot("base", [0] * feature_count)
    current = snapshot("current", [1] * feature_count, 2)
    assert select_baseline([current, baseline], selected) == baseline
    result = assess_measurement(baseline, current, None, selected)
    assert (result.changed_feature_count, result.message, result.description) == (feature_count, "changed", "some")


def test_baseline_uses_only_selected_features():
    selected = Selection(version="261217_test", selected_features=[
        dict(id="f1", label="f1", tired_dir="up")])
    older = snapshot("a", [0, 2])
    newer = snapshot("b", [100, 1], 2)
    assert select_baseline([older, newer], selected) == newer


def test_legacy_selection_can_be_read_and_used_for_baseline_without_assessments():
    selected = Selection(version="261217_test", selected_features=[
        dict(id="f0", label="f0", tired_dir="up")])
    one = snapshot("one", [0])
    assert select_baseline([one], selected) == one
    with pytest.raises(ValueError, match="not configured"):
        assess_measurement(one, one, None, selected)


@pytest.mark.parametrize("assessments", [
    [],
    [dict(min=0, max=1, message="x", description="x")],
    [dict(min=0, max=1, message="x", description="x"),
     dict(min=3, max=3, message="y", description="y")],
    [dict(min=0, max=2, message="x", description="x"),
     dict(min=2, max=3, message="y", description="y")],
    [dict(min=0, max=4, message="x", description="x")],
    [dict(min=3, max=0, message="x", description="x")],
    [dict(min=0, max=3, message=" ", description="x")],
    [dict(min=0, max=3, message="x", description=" ")],
    [dict(min=False, max=3, message="x", description="x")],
])
def test_invalid_assessment_ranges_are_rejected(assessments):
    rules = [dict(id=f"f{i}", label=f"f{i}", tired_dir="up") for i in range(3)]
    with pytest.raises(ValueError):
        Selection(version="261217_test", selected_features=rules, overall_assessments=assessments)


def test_loaded_map_changes_feature_count_ranges_and_messages(tmp_path, monkeypatch):
    monkeypatch.setenv("FF_API_PROJECT_DIR", str(tmp_path))
    monkeypatch.delenv("FF_SELECTED_FEATURES_MAP", raising=False)
    path = tmp_path / "api/config/selected_features_map/261217_test/selected_features_map.yaml"
    path.parent.mkdir(parents=True)

    def write_map(count):
        config = {
            "selected_features": [dict(id=f"f{i}", label=f"f{i}", tired_dir="up") for i in range(count)],
            "overall_assessments": [dict(min=i, max=i, message=f"message-{i}", description=f"description-{i}")
                                    for i in range(count + 1)],
        }
        path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")

    for count in (3, 5):
        write_map(count)
        selection = load_map("261217_test")
        baseline = snapshot("base", [0] * count)
        current = snapshot("current", [1] * count, 2)
        assert select_baseline([current, baseline], selection) == baseline
        assessment = assess_measurement(baseline, current, None, selection)
        assert (assessment.changed_feature_count, assessment.message, assessment.description) == (
            count, f"message-{count}", f"description-{count}")


def test_response_example_preserves_existing_shape_and_matches_assessment():
    from fatigue_analysis_api.models import MeasurementComparisonsV3

    path = Path(__file__).parents[1] / "examples/v3-comparisons-with-overall-assessment.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    MeasurementComparisonsV3.model_validate(data)
    original_fields = {key: value for key, value in data.items() if key != "overall_assessment"}
    MeasurementComparisons.model_validate(original_fields)
    baseline_comparison = data["baseline"]
    previous_comparison = data["previous"]

    def from_comparison(comparison, side):
        measurement = comparison[side]
        features = {feature["id"]: feature[side] for feature in comparison["features"]}
        return Snapshot(measurement["measurement_id"], "example-user",
                        datetime.fromisoformat(measurement["captured_at"]), features)

    baseline = from_comparison(baseline_comparison, "reference")
    current = from_comparison(baseline_comparison, "target")
    previous = from_comparison(previous_comparison, "reference")
    assert current == from_comparison(previous_comparison, "target")
    assert asdict(assess_measurement(baseline, current, previous, load_map("261217_demo"))) == data["overall_assessment"]
