"""Identity checks and measurement selection belong to the HTTP caller."""
from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Query, Response
from fastapi.responses import JSONResponse

from .comparison import ComparisonMethod, compare_measurements
from .selection import load_map
from .models import ComparisonResult, MeasurementComparisons


def comparison_router(store, *, v3=False, auto_baseline=None):
    router = APIRouter(prefix=f"/v{3 if v3 else 2}/users/{{user_id}}")

    def no_features():
        return JSONResponse({"error": {"code": "MEASUREMENT_FEATURES_EMPTY",
                                      "message": "特徴量のない測定は比較できません。"}},
                            status_code=400, headers={"Cache-Control": "no-store"})

    def missing():
        return JSONResponse({"error": {"code": "MEASUREMENT_NOT_FOUND",
                                      "message": "指定された利用者の測定が見つかりません。"}},
                            status_code=404, headers={"Cache-Control": "no-store"})

    def snapshot(user_id, mid, ids):
        value = store.get_measurement(user_id, mid, selected_ids=ids)
        return value.model_dump(mode="json") if value else None

    @router.get("/comparisons", response_model=ComparisonResult)
    def pair(user_id: str, response: Response, reference_id: str, target_id: str,
             method: ComparisonMethod = Query(ComparisonMethod.PREVIOUS)):
        response.headers["Cache-Control"] = "no-store"
        selection = load_map()
        reference = snapshot(user_id, reference_id, list(selection.labels))
        target = snapshot(user_id, target_id, list(selection.labels))
        if reference is None or target is None:
            return missing()
        if v3 and (not store.has_features(reference_id) or not store.has_features(target_id)):
            return no_features()
        return compare_measurements(reference, target, method, selection)

    @router.get("/measurements/{measurement_id}/comparisons", response_model=MeasurementComparisons)
    def comparisons(user_id: str, measurement_id: str, response: Response, background_tasks: BackgroundTasks):
        response.headers["Cache-Control"] = "no-store"
        selection = load_map()
        ids = list(selection.labels)
        target = snapshot(user_id, measurement_id, ids)
        if target is None:
            return missing()
        if v3 and not store.has_features(measurement_id):
            return no_features()
        history = store.history(user_id)
        # Strictly earlier capture time; ties use the history's stable ID order.
        target_time = datetime.fromisoformat(target["captured_at"].replace("Z", "+00:00"))
        previous_id = next((m.measurement_id for m in history.measurements
                            if m.captured_at < target_time and
                            (not v3 or store.has_features(m.measurement_id))), None)
        result = dict(measurement_id=measurement_id, previous=None, baseline=None, advise=None)
        for key, mid, method in [("previous", previous_id, ComparisonMethod.PREVIOUS),
                                 ("baseline", history.baseline_measurement_id, ComparisonMethod.BASELINE)]:
            if mid is not None:
                reference = snapshot(user_id, mid, ids)
                if reference is None:
                    return missing()
                if v3 and not store.has_features(mid):
                    return no_features()
                result[key] = compare_measurements(reference, target, method, selection)
        if v3 and auto_baseline is not None:
            background_tasks.add_task(auto_baseline.update_after_response, user_id)
        return result

    return router
