"""V3 measurement storage; existing V2 storage remains unchanged."""
from datetime import UTC

from sqlalchemy import exists, select
from sqlalchemy.dialects.sqlite import insert

from .measurements import MeasurementDatabaseError, MeasurementStore
from .models import MeasurementHistoryV3, MeasurementSummaryV3
from .schema_v3 import Measurement, MeasurementFeature, User, UserBaseline


class MeasurementStoreV3(MeasurementStore):
    def _initialize(self):
        with self._initialization_lock:
            if self._initialized:
                return
            with self._engine.begin() as connection:
                if connection.exec_driver_sql("PRAGMA user_version").scalar_one() != 3:
                    raise MeasurementDatabaseError("Unsupported measurement database schema")
            self._initialized = True

    def save_measurement(self, measurement, values, metadata, selected_ids):
        import math
        if any(not isinstance(key, str) or not key.strip() or
               (value is not None and (type(value) not in (int, float) or not math.isfinite(value)))
               for key, value in values.items()):
            raise ValueError("Feature values must be finite numbers or None")
        captured_at = measurement.captured_at.astimezone(UTC).isoformat(timespec="microseconds")
        with self._session() as session:
            session.add(Measurement(measurement_id=measurement.measurement_id, user_id=measurement.user_id,
                                    captured_at=captured_at, tag=measurement.tag, pipeline=metadata.pipeline,
                                    analysis_version=metadata.analysis_version, parameter_set_id=metadata.parameter_set_id))
            session.flush()
            if values:
                session.execute(insert(MeasurementFeature), [
                    {"measurement_id": measurement.measurement_id, "feature_id": key, "feature_value": value}
                    for key, value in values.items()])
            return self._selected_values(session, measurement.measurement_id, selected_ids)

    def history(self, user_id):
        with self._session() as session:
            if session.get(User, user_id) is None:
                return None
            baseline = session.get(UserBaseline, user_id)
            rows = session.execute(select(Measurement.measurement_id, Measurement.captured_at, Measurement.tag)
                                   .where(Measurement.user_id == user_id)
                                   .order_by(Measurement.captured_at.desc(), Measurement.measurement_id.desc()))
            return MeasurementHistoryV3(
                measurements=[MeasurementSummaryV3(measurement_id=r.measurement_id, captured_at=r.captured_at,
                                                    tag=r.tag) for r in rows],
                baseline_measurement_id=baseline.measurement_id if baseline else None)

    def measurement_tag(self, user_id, measurement_id):
        with self._session() as session:
            return session.scalar(select(Measurement.tag).where(Measurement.user_id == user_id,
                                  Measurement.measurement_id == measurement_id))

    def has_features(self, measurement_id):
        with self._session() as session:
            return session.scalar(select(exists().where(MeasurementFeature.measurement_id == measurement_id)))

    def set_baseline_v3(self, user_id, measurement_id):
        with self._session() as session:
            row = session.execute(select(Measurement.tag).where(Measurement.user_id == user_id,
                                  Measurement.measurement_id == measurement_id)).first()
            if row is None:
                return "missing", None
            has_features = session.scalar(select(exists().where(MeasurementFeature.measurement_id == measurement_id)))
            if not has_features:
                return "empty", None
            statement = insert(UserBaseline).values(user_id=user_id, measurement_id=measurement_id)
            session.execute(statement.on_conflict_do_update(index_elements=[UserBaseline.user_id],
                            set_={"measurement_id": statement.excluded.measurement_id}))
            return "ok", row.tag
