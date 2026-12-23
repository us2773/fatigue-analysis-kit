"""V3 endpoints for recording and retrieving measurements without analysis."""
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Query, Response
from pydantic import AwareDatetime, Field, model_validator

from .models import Contract, MeasurementReferenceV3


class ManualMeasurement(Contract):
    captured_at: AwareDatetime
    tag: str | None = None


class MeasurementUpdate(Contract):
    captured_at: AwareDatetime | None = None
    tag: str | None = None

    @model_validator(mode="after")
    def validate_changes(self):
        if not self.model_fields_set:
            raise ValueError("修正する項目を指定してください。")
        if "captured_at" in self.model_fields_set and self.captured_at is None:
            raise ValueError("captured_atに日時を指定してください。")
        return self


class MeasurementPage(Contract):
    measurements: list[MeasurementReferenceV3]
    total: int = Field(ge=0)
    limit: int
    offset: int


class FeatureCount(Contract):
    count: int = Field(ge=0)


def measurement_router(store, resource_error):
    router = APIRouter(prefix="/v3")

    def missing():
        return resource_error("MEASUREMENT_NOT_FOUND", "指定された利用者の測定が見つかりません。", 404)

    @router.post("/users/{user_id}/measurements", response_model=MeasurementReferenceV3, status_code=201)
    def create(user_id: str, data: ManualMeasurement, response: Response):
        item = store.create_empty_measurement(user_id, uuid4().hex, data.captured_at, data.tag)
        if item is None:
            return resource_error("USER_NOT_FOUND", "指定された利用者が見つかりません。", 404)
        response.headers["Cache-Control"] = "no-store"
        return item

    @router.get("/measurements", response_model=MeasurementPage)
    def list_all(response: Response, start: AwareDatetime, end: AwareDatetime,
                 limit: Annotated[int, Query(ge=1, le=1000)] = 100,
                 offset: Annotated[int, Query(ge=0)] = 0):
        if start >= end:
            return resource_error("INVALID_MEASUREMENT_RANGE", "終了日時は開始日時より後にしてください。", 400)
        response.headers["Cache-Control"] = "no-store"
        return store.list_measurements(start, end, limit, offset)

    @router.patch("/users/{user_id}/measurements/{measurement_id}", response_model=MeasurementReferenceV3)
    def update(user_id: str, measurement_id: str, data: MeasurementUpdate, response: Response):
        item = store.update_measurement(user_id, measurement_id, data.model_dump(exclude_unset=True))
        if item is None:
            return missing()
        response.headers["Cache-Control"] = "no-store"
        return item

    @router.delete("/users/{user_id}/measurements/{measurement_id}", status_code=204)
    def remove(user_id: str, measurement_id: str):
        if not store.delete_measurement(user_id, measurement_id):
            return missing()
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @router.get("/users/{user_id}/measurements/{measurement_id}/features/count", response_model=FeatureCount)
    def count(user_id: str, measurement_id: str, response: Response):
        result = store.feature_count(user_id, measurement_id)
        if result is None:
            return missing()
        response.headers["Cache-Control"] = "no-store"
        return {"count": result}

    return router
