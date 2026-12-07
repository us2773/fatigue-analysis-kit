"""Pure comparison of two snapshots, independent of storage and identity policy."""
import math
from bisect import bisect_left
from enum import IntEnum, StrEnum

from .selection import Selection, load_map


class ComparisonMethod(IntEnum):
    PREVIOUS = 0
    BASELINE = 1


class FeatureId(StrEnum):
    AU02_TREND_MEAN = "AU02_trend_mean"
    AU04_TREND_MEAN = "AU04_trend_mean"
    AU05_TREND_MEAN = "AU05_trend_mean"
    AU14_TREND_MEAN = "AU14_trend_mean"
    AU15_TREND_MEAN = "AU15_trend_mean"
    AU17_TREND_MEAN = "AU17_trend_mean"
    AU45_TREND_MEAN = "AU45_trend_mean"
    AU01_PEAKFREQ = "AU01_peakfreq"
    AU26_PEAKFREQ = "AU26_peakfreq"


def finite(value):
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


def generate_description(rule, difference, method, selection):
    prefix = selection.previous if ComparisonMethod(method) == ComparisonMethod.PREVIOUS else selection.baseline
    degree = rule.degrees[bisect_left(rule.thresholds, abs(difference))]
    return f"{prefix}、{degree}{rule.description}"


def describe_feature(feature_id: str, reference: float, target: float,
                     method: int, selection: Selection | None = None) -> str | None:
    selection = selection or load_map()
    method = ComparisonMethod(method)
    rule = next((r for r in selection.selected_features if r.id == feature_id), None)
    if rule is None:
        raise ValueError("Unknown selected feature ID")
    if finite(reference) is None or finite(target) is None:
        raise ValueError("Comparison requires finite numbers")
    difference = target - reference
    if not math.isfinite(difference):
        raise ValueError("Nonfinite difference")
    if (abs(difference) <= rule.unchanged or not rule.description
            or (rule.tired_dir == "up" and difference < 0)
            or (rule.tired_dir == "down" and difference > 0)):
        return None
    return generate_description(rule, difference, method, selection)


def compare_measurements(reference: dict, target: dict, method: int,
                         selection: Selection | None = None) -> dict:
    selection = selection or load_map()
    method = ComparisonMethod(method)
    features, invalid = [], []
    for rule in selection.selected_features:
        ref = finite(reference["features"].get(rule.id))
        val = finite(target["features"].get(rule.id))
        diff = finite(val - ref) if ref is not None and val is not None else None
        if diff is None:
            invalid.append(rule.id)
        features.append(dict(id=rule.id, label=rule.label, reference=ref, target=val,
                             difference=diff, describe=None))
    if not invalid:
        for feature in features:
            feature["describe"] = describe_feature(feature["id"], feature["reference"],
                                                     feature["target"], method, selection)
    warnings = []
    for field in ("pipeline", "analysis_version", "parameter_set_id"):
        ref = reference.get("metadata", {}).get(field)
        val = target.get("metadata", {}).get(field)
        # Optional legacy version: only compare it when both measurements specify it.
        if field == "analysis_version" and (not ref or not val):
            continue
        reason = "unknown" if not ref or not val else "mismatch" if ref != val else None
        if reason:
            warnings.append(dict(field=field, reason=reason))
    return dict(status="failed" if invalid else "succeeded",
                reference={k: reference[k] for k in ("measurement_id", "captured_at")},
                target={k: target[k] for k in ("measurement_id", "captured_at")},
                features=features, summary=None,
                error=dict(code="FEATURE_VALUE_UNAVAILABLE", message="比較に必要な値または差が不正です。",
                           feature_ids=invalid) if invalid else None,
                metadata=dict(selection_version=selection.version, warnings=warnings))
