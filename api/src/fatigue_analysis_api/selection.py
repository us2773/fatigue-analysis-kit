"""Versioned system-owned selection; no experiment configuration imports."""
import os
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    tired_dir: Literal["up", "down", "change"]
    description: str | None = None
    unchanged: FiniteFloat = Field(default=0, ge=0)
    thresholds: tuple[FiniteFloat, ...] = (0.01, 0.1, 0.5)
    degrees: tuple[str, ...] = ("", "", "", "")

    @model_validator(mode="after")
    def valid(self):
        if self.id != self.id.strip() or not self.label.strip():
            raise ValueError("Invalid ID or label")
        if (any(t <= self.unchanged for t in self.thresholds)
                or any(a >= b for a, b in zip(self.thresholds, self.thresholds[1:]))
                or len(self.degrees) != len(self.thresholds) + 1):
            raise ValueError("Thresholds must increase; degrees needs an overflow entry")
        return self


class OverallAssessmentRange(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    min: int = Field(ge=0, strict=True)
    max: int = Field(ge=0, strict=True)
    message: str = Field(min_length=1)
    description: str = Field(min_length=1)

    @model_validator(mode="after")
    def valid(self):
        if self.min > self.max:
            raise ValueError("Assessment range minimum exceeds maximum")
        if not self.message.strip() or not self.description.strip():
            raise ValueError("Assessment message and description must not be blank")
        return self


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    version: str
    selected_features: tuple[Rule, ...]
    overall_assessments: tuple[OverallAssessmentRange, ...] | None = None
    previous: str = "前回より"
    baseline: str = "普段と比べて"

    @model_validator(mode="after")
    def unique(self):
        ids = [r.id for r in self.selected_features]
        if not ids or len(ids) != len(set(ids)):
            raise ValueError("Selection must have unique, nonempty IDs")
        if self.overall_assessments is not None:
            expected = 0
            for assessment in sorted(self.overall_assessments, key=lambda item: item.min):
                if assessment.min != expected:
                    raise ValueError("Assessment ranges must not overlap or have gaps")
                expected = assessment.max + 1
            if expected != len(ids) + 1:
                raise ValueError("Assessment ranges must cover zero through the feature count")
        return self

    @property
    def labels(self):
        return {r.id: r.label for r in self.selected_features}


def load_map(version: str | None = None) -> Selection:
    version = version if version is not None else os.environ.get("API_SELECTED_FEATURES_VERSION", "")
    if not version.strip():
        raise ValueError("API_SELECTED_FEATURES_VERSION is required")
    if not re.fullmatch(r"[0-9]{6}_[A-Za-z0-9][A-Za-z0-9_-]*", version):
        raise ValueError("Invalid selection version")
    if os.environ.get("FF_SELECTED_FEATURES_MAP"):
        raise ValueError("Use API_SELECTED_FEATURES_VERSION instead of FF_SELECTED_FEATURES_MAP")
    root = Path(os.environ.get("FF_API_PROJECT_DIR", Path(__file__).resolve().parents[3]))
    path = root / "api/config/selected_features_map" / version / "selected_features_map.yaml"
    with path.open(encoding="utf-8") as stream:
        config = yaml.safe_load(stream)
    return Selection(version=version, **config)
