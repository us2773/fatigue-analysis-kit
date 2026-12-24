"""Single-worker video API. Run with: uvicorn fatigue_analysis_api.app:app."""

import asyncio
import logging
import os
from dataclasses import dataclass
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.requests import ClientDisconnect

from .comparison_routes import comparison_router
from .auto_baseline import AutoBaselineService, BaselineHistoryChanged
from .analysis import Analyzer, SampleAnalyzer
from .analysis_request import parse_analysis_query, validate_upload_headers
from .compose_analysis import AnalysisExecutionError, ComposeAnalyzer
from .measurements import MeasurementDatabaseError, MeasurementStore, configured_database, load_selection, selected_result
from .measurements_v3 import MeasurementStoreV3
from .measurement_routes_v3 import measurement_router
from .models import (
    AnalysisResponseV3, MeasurementHistoryV3, BaselineSelectionV3,
    AnalysisError,
    AnalysisResponse,
    AnalysisResponseV2,
    BaselineSelection,
    MeasurementHistory,
    Metadata,
    UserDirectory,
    UserIdentity,
    UserRegistration,
)
from .storage import UploadError, VideoStore
from .video import FFprobeValidator, VideoValidator

logger = logging.getLogger("uvicorn.error")

SAMPLE_USER_ID = "4f32397f6b1d4634bebe6a952e4cf989"
SAMPLE_MEASUREMENT_ID = "f4cfb90109784af0b91862b2434ccd30"


async def run_adapter(func, *args):
    # Cancelling an HTTP request does not stop a thread. Keep the single-request
    # lock until the adapter actually stops using the input file.
    work = asyncio.create_task(asyncio.to_thread(func, *args))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        try:
            await work
        finally:
            raise


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    max_upload_bytes: int = 256 * 1024 * 1024
    ffprobe: str = "ffprobe"
    db_purpose: str | None = None
    db_schema: str | None = None

    def __post_init__(self):
        if self.max_upload_bytes <= 0:
            raise ValueError("max_upload_bytes must be positive")

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            data_dir=Path(os.environ.get("FF_API_DATA_DIR", "data")).resolve(),
            max_upload_bytes=int(os.environ.get("API_MAX_UPLOAD_BYTES", 256 * 1024 * 1024)),
            ffprobe=os.environ.get("FF_API_FFPROBE", "ffprobe"),
            db_purpose=os.environ.get("DB_PURPOSE", ""),
            db_schema=os.environ.get("DB_SCHEMA", ""),
        )


def create_app(
    settings: Settings | None = None,
    analyzer: Analyzer | None = None,
    validator: VideoValidator | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    if analyzer is None:
        mode = os.environ.get("FF_ANALYSIS_MODE", "sample")
        if mode == "sample":
            analyzer = SampleAnalyzer()
        elif mode == "real":
            analyzer = ComposeAnalyzer(
                project_dir=Path(os.environ.get("FF_API_PROJECT_DIR", ".")),
                data_dir=settings.data_dir, env=os.environ.get("FF_ENV", ""),
                version=os.environ.get("FF_ANALYSIS_VERSION") or None,
                pipeline=os.environ.get("FF_PIPELINE", ""),
                timeout=float(os.environ.get("API_STAGE_TIMEOUT", "600")),
                compose_project=os.environ.get("DOCKER_COMPOSE_PROJECT", ""),
                host_project_dir=os.environ.get("DOCKER_HOST_PROJECT_DIR"),
                openface_user=os.environ.get("DOCKER_OPENFACE_USER") or None,
            )
        else:
            raise ValueError("FF_ANALYSIS_MODE must be sample or real")
    validator = validator or FFprobeValidator(settings.ffprobe)
    store = VideoStore(settings.data_dir, settings.max_upload_bytes)
    is_v3 = settings.db_schema == "v3"
    store_class = MeasurementStoreV3 if is_v3 else MeasurementStore
    measurements = store_class(settings.data_dir, analyzer.mode)
    auto_baseline = AutoBaselineService(measurements)
    allowed_pipelines = [analyzer.result_pipeline] if analyzer.mode == "real" else ["daily"]
    busy = asyncio.Lock()
    @asynccontextmanager
    async def lifespan(_app):
        load_selection()
        if settings.db_purpose is not None:
            path = configured_database(settings.data_dir, analyzer.mode, settings.db_purpose, settings.db_schema or "", expected_version=3 if is_v3 else 2)
            measurements.select_existing(path)
            logger.info("analysis_mode=%s db_purpose=%s db_schema=%s database=%s", analyzer.mode,
                        settings.db_purpose, settings.db_schema, path.name)
        yield

    app = FastAPI(title="Fatigue analysis API", version="0.1.0", lifespan=lifespan)
    @app.middleware("http")
    async def log_request(request: Request, call_next):
        path = request.url.path
        if (is_v3 and path.startswith("/v2/")) or (not is_v3 and path.startswith("/v3/")):
            return JSONResponse({"error": {"code": "API_DB_VERSION_MISMATCH",
                                          "message": "接続中のDBではこのAPIバージョンを利用できません。",
                                          "stage": "request", "detail": None}},
                                status_code=409, headers={"Cache-Control": "no-store"})
        response = await call_next(request)
        route = request.scope.get("route")
        logger.info("request method=%s route=%s status=%s", request.method,
                    getattr(route, "path", "unmatched"), response.status_code)
        return response
    v2_router = APIRouter(prefix="/v2")
    app.include_router(comparison_router(measurements))
    app.include_router(comparison_router(measurements, v3=True, auto_baseline=auto_baseline))
    v3_router = APIRouter(prefix="/v3")

    @app.get("/health")
    async def health():
        return {"status": "ok", "analysis_mode": analyzer.mode, "pipelines": allowed_pipelines}

    def resource_error(code, message, http_status, stage="request"):
        error = AnalysisError(code=code, message=message, stage=stage)
        return JSONResponse(
            {"error": error.model_dump(mode="json")},
            status_code=http_status,
            headers={"Cache-Control": "no-store"},
        )

    @app.exception_handler(MeasurementDatabaseError)
    @app.exception_handler(SQLAlchemyError)
    async def measurement_database_error(_request: Request, error: Exception):
        logger.error("measurement_database_error=%s", type(error).__name__)
        return resource_error(
            "MEASUREMENT_DB_UNAVAILABLE", "測定結果DBに接続できませんでした。", 500, "measurement_storage"
        )

    @v2_router.get("/users", response_model=UserDirectory)
    def list_users(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return UserDirectory(users=measurements.list_users())

    @v2_router.post("/sample-analyses", response_model=AnalysisResponseV2)
    async def sample_analysis(delay_seconds: float = Query(default=0, ge=0, le=300)):
        if analyzer.mode != "real":
            return resource_error("SAMPLE_REQUIRES_REAL_DB", "実分析用DBを使用するモードで実行してください。", 409)
        if not measurements.path.is_file():
            return resource_error("SAMPLE_MEASUREMENT_NOT_FOUND", "サンプル測定が見つかりません。", 404)
        labels = load_selection()
        snapshot = await run_adapter(
            lambda: measurements.get_measurement(SAMPLE_USER_ID, SAMPLE_MEASUREMENT_ID, selected_ids=list(labels))
        )
        if snapshot is None:
            return resource_error("SAMPLE_MEASUREMENT_NOT_FOUND", "サンプル測定が見つかりません。", 404)
        if any(value is None for value in snapshot.features.values()):
            return resource_error("SAMPLE_FEATURES_MISSING", "サンプル測定の特徴量が不足しています。", 500)
        await asyncio.sleep(delay_seconds)
        response = AnalysisResponseV2(
            analysis_id=snapshot.measurement_id, status="succeeded",
            result=selected_result(snapshot.features, labels), metadata=snapshot.metadata,
            measurement=snapshot.model_dump(include={"measurement_id", "user_id", "captured_at"}),
        )
        return JSONResponse(response.model_dump(mode="json"), headers={"X-Analysis-Mode": "sample", "Cache-Control": "no-store"})

    @v2_router.post("/users", response_model=UserIdentity, status_code=201)
    def register_user(registration: UserRegistration, response: Response):
        user = measurements.create_user(registration.name, registration.allow_duplicate)
        if user is None:
            return resource_error("USER_NAME_EXISTS", "同じ表示名の利用者がすでに登録されています。", 409)
        response.headers["Cache-Control"] = "no-store"
        return user

    @v2_router.get("/users/{user_id}/measurements", response_model=MeasurementHistory)
    def measurement_history(user_id: str, response: Response):
        history = measurements.history(user_id)
        if history is None:
            return resource_error("USER_NOT_FOUND", "指定された利用者が見つかりません。", 404)
        response.headers["Cache-Control"] = "no-store"
        return history

    @v2_router.put("/users/{user_id}/baseline", response_model=BaselineSelection)
    def set_baseline(user_id: str, baseline: BaselineSelection, response: Response):
        if not measurements.set_baseline(user_id, baseline.measurement_id):
            return resource_error("MEASUREMENT_NOT_FOUND", "指定された利用者の測定が見つかりません。", 404)
        response.headers["Cache-Control"] = "no-store"
        return baseline

    async def analyze(request: Request, *, v2: bool, v3: bool = False):
        analysis_id = uuid4().hex
        response_type = AnalysisResponseV3 if v3 else AnalysisResponseV2 if v2 else AnalysisResponse
        metadata = Metadata(
            analysis_version=analyzer.version,
            parameter_set_id=analyzer.parameter_set_id,
        )
        headers = {"X-Analysis-Mode": analyzer.mode, "Cache-Control": "no-store"}

        def fail(code, message, http_status, stage, detail=None):
            # Log server-generated IDs/codes only, never filenames, bodies or exception text.
            logger.warning("analysis_id=%s code=%s stage=%s", analysis_id, code, stage)
            response = response_type(
                analysis_id=analysis_id,
                status="failed",
                metadata=metadata,
                error=AnalysisError(
                    code=code, message=message, stage=stage, detail=detail
                ),
            )
            return JSONResponse(
                response.model_dump(mode="json"),
                status_code=http_status,
                headers=headers,
            )

        try:
            pipeline, measurement = parse_analysis_query(
                request.query_params, allowed_pipelines, analysis_id, v2=v2, v3=v3
            )
        except UploadError as exc:
            return fail(exc.code, str(exc), exc.http_status, "request")

        if measurement is not None:
            try:
                registered = await run_adapter(measurements.has_user, measurement.user_id)
            except (MeasurementDatabaseError, SQLAlchemyError) as exc:
                return fail(
                    "MEASUREMENT_DB_UNAVAILABLE", "測定結果DBに接続できませんでした。",
                    500, "measurement_storage", type(exc).__name__,
                )
            if not registered:
                return fail("USER_NOT_FOUND", "指定された利用者が見つかりません。", 404, "request")

        try:
            extension = validate_upload_headers(request.headers, settings.max_upload_bytes)
        except UploadError as exc:
            return fail(exc.code, str(exc), exc.http_status, "request")

        if busy.locked():
            return fail(
                "SERVER_BUSY", "別の動画を処理中です。完了後に再試行してください。",
                409, "request",
            )

        # 入力フォルダは分析間で共有する。受信から保管・測定保存までを一度に1件に限る。
        async with busy:
            stage = "upload"
            video = None
            validated = False
            archived = False
            preserve_input = False
            try:
                stage = "request"
                store.ensure_empty()
                stage = "upload"
                with store.begin(analysis_id, extension) as pending:
                    async for chunk in request.stream():
                        pending.write(chunk)
                    video = pending.finish()

                stage = "video_validation"
                await run_adapter(validator.validate, video)
                validated = True
                metadata.pipeline = getattr(analyzer, "result_pipeline", pipeline)
                stage = "analysis"
                extract_for_storage = measurement is not None and isinstance(analyzer, ComposeAnalyzer)
                if extract_for_storage:
                    values = await run_adapter(analyzer.extract_all, video)
                    labels = load_selection()
                    if not labels.keys() <= values.keys():
                        raise AnalysisExecutionError("INVALID_ANALYSIS_OUTPUT", "json_response")
                    result = selected_result(values, labels)
                else:
                    result = await run_adapter(analyzer.analyze, video, pipeline)
                    values = {feature.id: feature.value for feature in result.features}
                available = sum(feature.value is not None for feature in result.features)
                if not available:
                    status = "failed"
                elif available < len(result.features):
                    status = "partial"
                else:
                    status = "succeeded"
                error = None
                if not available:
                    error = AnalysisError(
                        code="NO_VALID_FEATURES",
                        message="算出できた特徴量がありません。",
                        stage="analysis",
                    )
                response = response_type(
                    analysis_id=analysis_id,
                    status=status,
                    result=result,
                    metadata=metadata,
                    error=error,
                )

                stage = "archive"
                store.archive(video, failed=status == "failed")
                archived = True

                # 一部成功の特徴量は応答に含めるが、履歴に登録するのは全項目が成功した測定だけ。
                if measurement is not None and status == "succeeded":
                    stage = "measurement_storage"
                    try:
                        saved = await run_adapter(
                            measurements.save_measurement, measurement, values, metadata,
                            list(labels) if extract_for_storage else list(values),
                        )
                        if extract_for_storage:
                            response.result = selected_result(saved, labels)
                    except (MeasurementDatabaseError, SQLAlchemyError, ValueError) as exc:
                        return fail(
                            "MEASUREMENT_SAVE_FAILED", "測定結果を保存できませんでした。",
                            500, stage, type(exc).__name__,
                        )
                    response.measurement = measurement
                logger.info("analysis_id=%s status=%s mode=%s", analysis_id, status, analyzer.mode)
                return JSONResponse(response.model_dump(mode="json"), headers=headers)
            except UploadError as exc:
                return fail(exc.code, str(exc), exc.http_status, stage)
            except ClientDisconnect:
                return fail("UPLOAD_INTERRUPTED", "動画の送信が中断されました。", 400, stage)
            except AnalysisExecutionError as exc:
                preserve_input = exc.preserve_input
                return fail(exc.code, "分析処理を完了できませんでした。サーバログを確認してください。",
                            504 if exc.code == "ANALYSIS_TIMEOUT" else 500, exc.stage)
            except Exception as exc:
                # A class name helps debugging without disclosing paths or raw data.
                return fail("INTERNAL_ERROR", "サーバ処理に失敗しました。", 500, stage, type(exc).__name__)
            finally:
                # コンテナの停止を確認できない場合、処理が参照中の入力を元の場所に残す。
                if video is not None and validated and not archived and not preserve_input:
                    try:
                        store.archive(video, failed=True)
                    except OSError:
                        # Keep a leftover input rather than deleting it. The next
                        # request will be rejected until an operator resolves it.
                        logger.error("analysis_id=%s code=ARCHIVE_FAILED", analysis_id)
                elif video is not None and not validated:
                    try:
                        video.unlink(missing_ok=True)
                    except OSError:
                        logger.error("analysis_id=%s code=UPLOAD_CLEANUP_FAILED", analysis_id)

    @app.post("/v1/analyses", response_model=AnalysisResponse)
    async def analyze_v1(request: Request):
        return await analyze(request, v2=False)

    @v2_router.post("/analyses", response_model=AnalysisResponseV2)
    async def analyze_v2(request: Request):
        return await analyze(request, v2=True)

    @v3_router.get("/users", response_model=UserDirectory)
    def list_users_v3(response: Response):
        return list_users(response)

    @v3_router.post("/users", response_model=UserIdentity, status_code=201)
    def register_user_v3(registration: UserRegistration, response: Response):
        return register_user(registration, response)

    @v3_router.get("/users/{user_id}/measurements", response_model=MeasurementHistoryV3)
    def measurement_history_v3(user_id: str, response: Response):
        return measurement_history(user_id, response)

    @v3_router.put("/users/{user_id}/baseline", response_model=BaselineSelectionV3)
    def set_baseline_v3(user_id: str, baseline: BaselineSelection, response: Response):
        result, tag = measurements.set_baseline_v3(user_id, baseline.measurement_id)
        if result == "missing":
            return resource_error("MEASUREMENT_NOT_FOUND", "指定された利用者の測定が見つかりません。", 404)
        if result == "empty":
            return resource_error("MEASUREMENT_FEATURES_EMPTY", "特徴量のない測定は基準に設定できません。", 400)
        response.headers["Cache-Control"] = "no-store"
        return BaselineSelectionV3(measurement_id=baseline.measurement_id, tag=tag)

    @v3_router.post("/users/{user_id}/baseline/auto-select", response_model=BaselineSelectionV3)
    async def auto_select_baseline(user_id: str):
        try:
            status, measurement_id, tag = await asyncio.to_thread(auto_baseline.select_and_update, user_id)
        except BaselineHistoryChanged:
            return resource_error("BASELINE_HISTORY_CHANGED", "記録が変更されたため、もう一度実行してください。", 409)
        except ValueError:
            return resource_error("BASELINE_SELECTION_INVALID", "基準表情を選定できませんでした。", 422)
        if status == "user_missing":
            return resource_error("USER_NOT_FOUND", "指定された利用者が見つかりません。", 404)
        if status == "no_candidate":
            return resource_error("BASELINE_CANDIDATE_NOT_FOUND", "基準にできる測定がありません。", 409)
        return JSONResponse({"measurement_id": measurement_id, "tag": tag},
                            headers={"Cache-Control": "no-store"})

    @v3_router.post("/analyses", response_model=AnalysisResponseV3)
    async def analyze_v3(request: Request):
        return await analyze(request, v2=True, v3=True)

    @v3_router.post("/sample-analyses", response_model=AnalysisResponseV3)
    async def sample_analysis_v3(delay_seconds: float = Query(default=0, ge=0, le=300)):
        import json
        result = await sample_analysis(delay_seconds)
        if result.status_code != 200:
            return result
        body = json.loads(result.body)
        body["schema_version"] = "3.0"
        body["measurement"]["tag"] = measurements.measurement_tag(SAMPLE_USER_ID, SAMPLE_MEASUREMENT_ID)
        return JSONResponse(body, headers={"X-Analysis-Mode": "sample", "Cache-Control": "no-store"})

    app.include_router(v2_router)
    app.include_router(v3_router)
    app.include_router(measurement_router(measurements, resource_error))
    return app


app = create_app()
