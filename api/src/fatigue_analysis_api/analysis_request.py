"""動画分析APIが受け付けるクエリとアップロードヘッダー。"""

from datetime import UTC, datetime

from starlette.datastructures import Headers, QueryParams

from .models import MeasurementReference, MeasurementReferenceV3
from .storage import UploadError, media_extension


def parse_analysis_query(
    params: QueryParams,
    allowed_pipelines: list[str],
    analysis_id: str,
    *,
    v2: bool,
    v3: bool = False,
) -> tuple[str, MeasurementReference | None]:
    """パイプラインを選び、v2では保存する測定の利用者とUTC撮影日時を確定する。"""
    # Legacy pipeline is accepted but never selects server execution conditions.
    permitted = {"pipeline", "user_id", "captured_at"} if v2 else {"pipeline"}
    if v3:
        permitted.add("tag")
        if len(params.getlist("tag")) > 1:
            raise UploadError("INVALID_ANALYSIS_REQUEST", "tagは1つだけ指定してください。")
    if set(params) - permitted or len(params.getlist("pipeline")) > 1:
        raise UploadError("INVALID_ANALYSIS_REQUEST", "指定できないクエリがあります。")
    pipeline = allowed_pipelines[0]
    if not v2:
        return pipeline, None
    if (len(params.getlist("user_id")) != 1 or len(params.getlist("captured_at")) != 1
            or not params["user_id"].strip()):
        raise UploadError("INVALID_ANALYSIS_REQUEST", "user_idとcaptured_atをそれぞれ1つ指定してください。")
    try:
        captured_at = datetime.fromisoformat(params["captured_at"])
        if captured_at.utcoffset() is None:
            raise ValueError("Missing time offset")
        captured_at = captured_at.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise UploadError(
            "INVALID_CAPTURED_AT", "captured_atに時差付きの撮影日時を指定してください。"
        ) from exc

    reference = MeasurementReferenceV3 if v3 else MeasurementReference
    extra = {"tag": params.get("tag")} if v3 else {}
    return pipeline, reference(
        measurement_id=analysis_id, user_id=params["user_id"], captured_at=captured_at, **extra
    )


def validate_upload_headers(headers: Headers, max_bytes: int) -> str:
    """動画の拡張子を決める。長さが未指定でも受信中の容量制限は適用される。"""
    extension = media_extension(headers.get("content-type", ""))
    raw_length = headers.get("content-length")
    if raw_length is not None:
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise UploadError("INVALID_CONTENT_LENGTH", "Content-Lengthが不正です。") from exc
        if length < 0:
            raise UploadError("INVALID_CONTENT_LENGTH", "Content-Lengthが不正です。")
        if length > max_bytes:
            raise UploadError("VIDEO_TOO_LARGE", "動画の容量が上限を超えています。", 413)
    return extension
