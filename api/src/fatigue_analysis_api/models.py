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
