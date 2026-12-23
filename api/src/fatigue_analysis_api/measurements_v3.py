"""V3 measurement storage; existing V2 storage remains unchanged."""
from datetime import UTC

from sqlalchemy import delete, exists, func, select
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


    @staticmethod
    def _utc_string(value):
        return value.astimezone(UTC).isoformat(timespec="microseconds")

    def create_empty_measurement(self, user_id, measurement_id, captured_at, tag):
        with self._session() as session:
            if session.get(User, user_id) is None:
                return None
            row = Measurement(measurement_id=measurement_id, user_id=user_id,
                              captured_at=self._utc_string(captured_at), tag=tag)
            session.add(row)
            session.flush()
            return {"measurement_id": row.measurement_id, "user_id": row.user_id,
                    "captured_at": row.captured_at, "tag": row.tag}

    def list_measurements(self, start, end, limit, offset):
        condition = (Measurement.captured_at >= self._utc_string(start),
                     Measurement.captured_at < self._utc_string(end))
        with self._session() as session:
            total = session.scalar(select(func.count()).select_from(Measurement).where(*condition))
            rows = session.execute(select(Measurement.measurement_id, Measurement.user_id,
                                          Measurement.captured_at, Measurement.tag)
                                   .where(*condition)
                                   .order_by(Measurement.captured_at, Measurement.measurement_id)
                                   .limit(limit).offset(offset))
            return {"measurements": [dict(row._mapping) for row in rows], "total": total,
                    "limit": limit, "offset": offset}

    def update_measurement(self, user_id, measurement_id, changes):
        with self._session() as session:
            row = session.scalar(select(Measurement).where(Measurement.user_id == user_id,
                                  Measurement.measurement_id == measurement_id))
            if row is None:
                return None
            if "captured_at" in changes:
                row.captured_at = self._utc_string(changes["captured_at"])
            if "tag" in changes:
                row.tag = changes["tag"]
            session.flush()
            return {"measurement_id": row.measurement_id, "user_id": row.user_id,
                    "captured_at": row.captured_at, "tag": row.tag}

    def delete_measurement(self, user_id, measurement_id):
        with self._session() as session:
            row = session.scalar(select(Measurement).where(Measurement.user_id == user_id,
                                  Measurement.measurement_id == measurement_id))
            if row is None:
                return False
            session.execute(delete(UserBaseline).where(UserBaseline.user_id == user_id,
                                                       UserBaseline.measurement_id == measurement_id))
            session.execute(delete(MeasurementFeature).where(MeasurementFeature.measurement_id == measurement_id))
            session.delete(row)
            return True

    def feature_count(self, user_id, measurement_id):
        with self._session() as session:
            found = session.scalar(select(exists().where(Measurement.user_id == user_id,
                                                           Measurement.measurement_id == measurement_id)))
            if not found:
                return None
            return session.scalar(select(func.count()).select_from(MeasurementFeature)
                                  .where(MeasurementFeature.measurement_id == measurement_id))
