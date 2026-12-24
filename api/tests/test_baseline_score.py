from datetime import datetime, timedelta, timezone
from itertools import permutations

import pytest

from fatigue_analysis_api.baseline_score import Snapshot, score_measurement, select_baseline
from fatigue_analysis_api.selection import Selection, load_map


@pytest.fixture
def selection():
    return Selection(version="261217_test", selected_features=[
        dict(id=f"f{i}", label=f"f{i}", tired_dir="down" if i == 7 else "up")
        for i in range(8)
    ])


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
    selection = Selection(version="261217_test", selected_features=rules)
    baseline = snapshot("base", [0] * 8)
    current = snapshot("current", [.1] * 4 + [.10001] * 4, 2)
    assert score_measurement(baseline, current, None, selection).count == 4


@pytest.mark.parametrize("count,level", [(0, 0), (2, 0), (3, 1), (4, 1),
                                          (5, 2), (6, 2), (7, 3), (8, 3)])
def test_score_boundaries_and_tired_direction(selection, count, level):
    baseline = snapshot("base", [0] * 8)
    values = [1 if i < count else 0 for i in range(7)] + [-1 if count == 8 else 0]
    current = snapshot("current", values, 2)
    result = score_measurement(baseline, current, None, selection)
    assert (result.count, result.level, result.previous_count, result.trend) == (count, level, None, None)


@pytest.mark.parametrize("previous_count,current_count,trend", [(2, 4, "increased"),
    (5, 3, "decreased"), (4, 4, "unchanged")])
def test_previous_and_current_use_same_baseline(selection, previous_count, current_count, trend):
    baseline = snapshot("base", [5] * 8)
    previous = snapshot("previous", [6 if i < previous_count else 5 for i in range(7)] + [5], 2)
    current = snapshot("current", [6 if i < current_count else 5 for i in range(7)] + [5], 3)
    result = score_measurement(baseline, current, previous, selection)
    assert (result.count, result.previous_count, result.trend) == (current_count, previous_count, trend)


def test_missing_baseline_current_and_previous(selection):
    good = snapshot("good", [1] * 8)
    missing = snapshot("missing", [None] + [1] * 7, 2)
    assert score_measurement(None, good, None, selection) is None
    assert score_measurement(missing, good, None, selection) is None
    assert score_measurement(good, missing, None, selection) is None
    result = score_measurement(good, good, missing, selection)
    assert result.count == 0 and result.previous_count is None and result.trend is None


def test_rejects_cross_user_duplicate_and_invalid_configuration(selection):
    first = snapshot("a", [0] * 8)
    with pytest.raises(ValueError, match="same user"):
        select_baseline([first, snapshot("b", [0] * 8, user="other")], selection)
    with pytest.raises(ValueError, match="Duplicate"):
        select_baseline([first, first], selection)
    with pytest.raises(ValueError, match="time zone"):
        select_baseline([snapshot("b", [0] * 8, when=datetime(2026, 1, 1))], selection)
    with pytest.raises(ValueError, match="same user"):
        score_measurement(first, snapshot("b", [0] * 8, user="other"), None, selection)
    bad_direction = Selection(version="261217_test", selected_features=[
        dict(id=f"f{i}", label=f"f{i}", tired_dir="change" if i == 0 else "up") for i in range(8)])
    with pytest.raises(ValueError, match="up or down"):
        select_baseline([first], bad_direction)
    with pytest.raises(ValueError, match="eight"):
        select_baseline([first], Selection(version="261217_test", selected_features=[
            dict(id="f0", label="f0", tired_dir="up")]))


def test_current_system_selection_is_compatible():
    selected = load_map("261217_demo")
    features = {rule.id: 0. for rule in selected.selected_features}
    one = Snapshot("one", "u", datetime.now(timezone.utc) - timedelta(days=1), features)
    two = Snapshot("two", "u", datetime.now(timezone.utc), features)
    assert select_baseline([two, one], selected) == one
    assert score_measurement(one, two, one, selected).count == 0
