"""Pure baseline selection and relative feature-count assessment.

This module does not read or update stored measurements or expose an API.
"""
from dataclasses import dataclass
from datetime import datetime
from itertools import combinations
from typing import Literal, Mapping, Sequence

from .comparison import finite
from .selection import Rule, Selection


@dataclass(frozen=True)
class Snapshot:
    measurement_id: str
    user_id: str
    captured_at: datetime
    features: Mapping[str, float | None]


@dataclass(frozen=True)
class OverallAssessment:
    changed_feature_count: int
    message: str
    description: str
    previous_changed_feature_count: int | None
    comparison_to_previous: Literal["more", "fewer", "same"] | None


def _rules(selection: Selection) -> tuple[Rule, ...]:
    rules = selection.selected_features
    if any(rule.tired_dir not in ("up", "down") for rule in rules):
        raise ValueError("Baseline selection requires an up or down direction")
    return rules


def _check_snapshots(snapshots: Sequence[Snapshot]) -> None:
    ids = set()
    users = set()
    for snapshot in snapshots:
        if not snapshot.measurement_id or not snapshot.user_id:
            raise ValueError("Measurement and user IDs must not be empty")
        if snapshot.measurement_id in ids:
            raise ValueError("Duplicate measurement ID")
        if snapshot.captured_at.tzinfo is None or snapshot.captured_at.utcoffset() is None:
            raise ValueError("Capture time must include a time zone")
        ids.add(snapshot.measurement_id)
        users.add(snapshot.user_id)
    if len(users) > 1:
        raise ValueError("Measurements must belong to the same user")


def _complete(snapshot: Snapshot, rules: tuple[Rule, ...]) -> bool:
    return all(finite(snapshot.features.get(rule.id)) is not None for rule in rules)


def _compare(left: Snapshot, right: Snapshot, rule: Rule) -> int:
    """Return 1 if left is more tired, -1 if right is, otherwise 0."""
    left_value = finite(left.features.get(rule.id))
    right_value = finite(right.features.get(rule.id))
    if left_value is None or right_value is None:
        raise ValueError("Comparison requires finite feature values")
    difference = left_value - right_value
    if finite(difference) is None:
        raise ValueError("Feature difference must be finite")
    if abs(difference) <= rule.unchanged:
        return 0
    more_tired = difference > 0 if rule.tired_dir == "up" else difference < 0
    return 1 if more_tired else -1


def select_baseline(snapshots: Sequence[Snapshot], selection: Selection) -> Snapshot | None:
    """Select the most frequent pairwise winner; ties favor the earliest snapshot."""
    rules = _rules(selection)
    _check_snapshots(snapshots)
    eligible = [snapshot for snapshot in snapshots if _complete(snapshot, rules)]
    if not eligible:
        return None
    wins = {snapshot.measurement_id: 0 for snapshot in eligible}
    for left, right in combinations(eligible, 2):
        comparisons = [_compare(left, right, rule) for rule in rules]
        left_lower = comparisons.count(-1)
        right_lower = comparisons.count(1)
        if left_lower > right_lower:
            wins[left.measurement_id] += 1
        elif right_lower > left_lower:
            wins[right.measurement_id] += 1
    return min(eligible, key=lambda item: (-wins[item.measurement_id], item.captured_at, item.measurement_id))


def assess_measurement(
    baseline: Snapshot | None,
    current: Snapshot,
    previous: Snapshot | None,
    selection: Selection,
) -> OverallAssessment | None:
    """Count tired-direction changes relative to the same pre-update baseline."""
    rules = _rules(selection)
    if selection.overall_assessments is None:
        raise ValueError("Overall assessment ranges are not configured")
    # Baseline and previous may refer to the same measurement; check each identity once.
    snapshots = [item for item in (baseline, current, previous) if item is not None]
    by_id: dict[str, Snapshot] = {}
    for item in snapshots:
        existing = by_id.get(item.measurement_id)
        if existing is not None and existing != item:
            raise ValueError("Conflicting snapshots for the same measurement ID")
        by_id[item.measurement_id] = item
    _check_snapshots(list(by_id.values()))
    if baseline is None or not _complete(baseline, rules) or not _complete(current, rules):
        return None

    def count(snapshot: Snapshot) -> int:
        return sum(_compare(snapshot, baseline, rule) == 1 for rule in rules)

    current_count = count(current)
    previous_count = count(previous) if previous is not None and _complete(previous, rules) else None
    comparison_to_previous = None
    if previous_count is not None:
        comparison_to_previous = ("more" if current_count > previous_count else
                                  "fewer" if current_count < previous_count else "same")
    assessment = next(item for item in selection.overall_assessments
                      if item.min <= current_count <= item.max)
    return OverallAssessment(current_count, assessment.message, assessment.description,
                             previous_count, comparison_to_previous)
