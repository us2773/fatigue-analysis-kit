"""Response contract shared by sample and future real analysis adapters."""

from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AnalysisError(Contract):
    code: str
    message: str
    stage: str
    detail: str | None = None


class Feature(Contract):
    id: str
    label: str
    value: FiniteFloat | None
    describe: str | None = None
    error: AnalysisError | None = None


class Summary(Contract):
    message: str | None = None
    advise: str | None = None


class AnalysisResult(Contract):
    features: list[Feature]
    summary: Summary = Field(default_factory=Summary)


class Metadata(Contract):
    pipeline: str | None = None
    analysis_version: str | None = None
    parameter_set_id: str | None = None


class AnalysisResponse(Contract):
    schema_version: str = "1.0"
    analysis_id: str
    status: Literal["succeeded", "partial", "failed"]
    result: AnalysisResult | None = None
    error: AnalysisError | None = None
    metadata: Metadata = Field(default_factory=Metadata)


class UserIdentity(Contract):
    user_id: str
    name: str


class UserDirectory(Contract):
    users: list[UserIdentity]


class UserRegistration(Contract):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    allow_duplicate: bool = False


class MeasurementSummary(Contract):
    measurement_id: str
    captured_at: AwareDatetime


class MeasurementReference(MeasurementSummary):
    user_id: str


class MeasurementSnapshot(MeasurementReference):
    """A stored measurement ready to pass to a comparison module."""

    features: dict[str, FiniteFloat | None]
    metadata: Metadata


class AnalysisResponseV2(AnalysisResponse):
    schema_version: Literal["2.0"] = "2.0"
    measurement: MeasurementReference | None = None


class MeasurementHistory(Contract):
    measurements: list[MeasurementSummary]
    baseline_measurement_id: str | None


class BaselineSelection(Contract):
    measurement_id: str = Field(min_length=1)


class ComparedFeature(Contract):
    id: str
    label: str
    reference: FiniteFloat | None
    target: FiniteFloat | None
    difference: FiniteFloat | None
    describe: str | None


class ComparisonWarning(Contract):
    field: Literal["pipeline", "analysis_version", "parameter_set_id"]
    reason: Literal["unknown", "mismatch"]


class ComparisonMetadata(Contract):
    selection_version: str
    warnings: list[ComparisonWarning]


class ComparisonError(Contract):
    code: str
    message: str
    feature_ids: list[str]


class ComparisonResult(Contract):
    status: Literal["succeeded", "failed"]
    reference: MeasurementSummary
    target: MeasurementSummary
    features: list[ComparedFeature]
    summary: str | None
    error: ComparisonError | None
    metadata: ComparisonMetadata


class MeasurementComparisons(Contract):
    measurement_id: str
    previous: ComparisonResult | None
    baseline: ComparisonResult | None
    advise: str | None


class OverallAssessmentResponse(Contract):
    message: str
    description: str
    changed_feature_count: int
    previous_changed_feature_count: int | None
    comparison_to_previous: Literal["more", "fewer", "same"] | None


class MeasurementComparisonsV3(MeasurementComparisons):
    overall_assessment: OverallAssessmentResponse | None = None


class MeasurementSummaryV3(MeasurementSummary):
    tag: str | None = None


class MeasurementReferenceV3(MeasurementReference):
    tag: str | None = None


class AnalysisResponseV3(AnalysisResponse):
    schema_version: Literal["3.0"] = "3.0"
    measurement: MeasurementReferenceV3 | None = None


class MeasurementHistoryV3(Contract):
    measurements: list[MeasurementSummaryV3]
    baseline_measurement_id: str | None


class BaselineSelectionV3(BaselineSelection):
    tag: str | None = None
