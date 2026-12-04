"""SQLite storage for users, measurement results and baseline selections."""

import argparse
import os
from contextlib import contextmanager
from datetime import UTC
from pathlib import Path
from threading import Lock
from uuid import uuid4

from sqlalchemy import (
    URL,
    Column,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Table,
    UniqueConstraint,
    create_engine,
    event,
    literal,
    select,
)
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from sqlalchemy.pool import NullPool

from .models import (
    AnalysisResult,
    MeasurementHistory,
    MeasurementReference,
    MeasurementSnapshot,
    MeasurementSummary,
    Metadata,
    UserIdentity,
)


# Initial database schema. Adding a selected feature requires a schema migration.
FEATURE_COLUMNS = (
    "AU02_trend_mean", "AU04_trend_mean", "AU05_trend_mean", "AU14_trend_mean",
    "AU15_trend_mean", "AU17_trend_mean", "AU45_trend_mean",
    "AU01_trend_var", "AU02_trend_var", "AU07_trend_var", "AU14_trend_var",
    "AU15_trend_var", "AU17_trend_var", "AU20_trend_var", "AU25_trend_var",
    "AU26_trend_var", "AU45_trend_var",
    "AU01_peakfreq", "AU07_peakfreq", "AU25_peakfreq", "AU26_peakfreq",
)
SCHEMA_VERSION = 1


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    user_id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]


class Measurement(Base):
    __table__ = Table(
        "measurements",
        Base.metadata,
        Column("measurement_id", String, primary_key=True),
        Column("user_id", ForeignKey("users.user_id"), nullable=False),
        Column("captured_at", String, nullable=False),
        Column("pipeline", String),
        Column("analysis_version", String),
        Column("parameter_set_id", String),
        *(Column(feature, Float) for feature in FEATURE_COLUMNS),
        UniqueConstraint("user_id", "measurement_id"),
    )


Index(
    "measurements_history",
    Measurement.user_id,
    Measurement.captured_at.desc(),
    Measurement.measurement_id.desc(),
)


class UserBaseline(Base):
    __tablename__ = "user_baselines"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "measurement_id"],
            ["measurements.user_id", "measurements.measurement_id"],
        ),
    )

    user_id: Mapped[str] = mapped_column(primary_key=True)
    measurement_id: Mapped[str]


class MeasurementDatabaseError(Exception):
    """The measurement database cannot be opened with the current schema."""


def _configure_connection(dbapi_connection, _record) -> None:
    # Let SQLAlchemy issue BEGIN explicitly, including for reads and schema creation.
    dbapi_connection.isolation_level = None
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys = ON")
    finally:
        cursor.close()


def _begin_transaction(connection) -> None:
    connection.exec_driver_sql("BEGIN")


class MeasurementStore:
    def __init__(self, data_dir: Path, mode: str):
        filename = "measurements.sqlite3" if mode == "real" else "sample.sqlite3"
        self.path = data_dir / "10_measurements" / filename
        self._engine = create_engine(
            URL.create("sqlite+pysqlite", database=str(self.path.resolve())),
            poolclass=NullPool,
        )
        event.listen(self._engine, "connect", _configure_connection)
        event.listen(self._engine, "begin", _begin_transaction)
        self._sessions = sessionmaker(self._engine)
        self._initialization_lock = Lock()
        self._initialized = False

    def _initialize(self) -> None:
        with self._initialization_lock:
            if self._initialized:
                return
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            except OSError as exc:
                raise MeasurementDatabaseError("Cannot create the measurement directory") from exc
            with self._engine.begin() as connection:
                version = connection.exec_driver_sql("PRAGMA user_version").scalar_one()
                if version == 0:
                    Base.metadata.create_all(connection)
                    connection.exec_driver_sql(f"PRAGMA user_version = {SCHEMA_VERSION}")
                elif version != SCHEMA_VERSION:
                    raise MeasurementDatabaseError("Unsupported measurement database schema")
            self._initialized = True

    @contextmanager
    def _session(self):
        self._initialize()
        with self._sessions.begin() as session:
            yield session

    def register_user(self, user_id: str, name: str) -> None:
        if not user_id.strip() or "/" in user_id or user_id in {".", ".."}:
            raise ValueError("The user ID must be a nonempty URL path segment")
        if not name.strip():
            raise ValueError("The user name must be nonempty")
        with self._session() as session:
            statement = insert(User).values(user_id=user_id, name=name)
            session.execute(
                statement.on_conflict_do_update(
                    index_elements=[User.user_id], set_={"name": statement.excluded.name}
                )
            )

    def list_users(self) -> list[UserIdentity]:
        with self._session() as session:
            users = session.scalars(select(User).order_by(User.user_id))
            return [UserIdentity(user_id=user.user_id, name=user.name) for user in users]

    def create_user(self, name: str, allow_duplicate: bool) -> UserIdentity | None:
        user = UserIdentity(user_id=uuid4().hex, name=name)
        values = select(literal(user.user_id), literal(name))
        if not allow_duplicate:
            # Check and insert in one SQLite write to avoid racing another registration.
            values = values.where(~select(User.user_id).where(User.name == name).exists())
        with self._session() as session:
            result = session.execute(insert(User.__table__).from_select(["user_id", "name"], values))
            return user if result.rowcount == 1 else None

    def has_user(self, user_id: str) -> bool:
        with self._session() as session:
            return session.get(User, user_id) is not None

    def save_measurement(
        self,
        measurement: MeasurementReference,
        result: AnalysisResult,
        metadata: Metadata,
    ) -> None:
        values = {feature.id: feature.value for feature in result.features}
        # 特徴量IDを列名として使うため、重複・未定義の列・欠損値を保存前に検出する。
        if (
            len(values) != len(result.features)
            or not values
            or values.keys() - FEATURE_COLUMNS
            or any(value is None for value in values.values())
        ):
            raise ValueError("Result is incompatible with the measurement schema")
        # 履歴は日時文字列で並べるため、時差と小数秒の桁数をそろえる。
        captured_at = measurement.captured_at.astimezone(UTC).isoformat(timespec="microseconds")
        with self._session() as session:
            session.add(
                Measurement(
                    measurement_id=measurement.measurement_id,
                    user_id=measurement.user_id,
                    captured_at=captured_at,
                    pipeline=metadata.pipeline,
                    analysis_version=metadata.analysis_version,
                    parameter_set_id=metadata.parameter_set_id,
                    **values,
                )
            )

    def get_measurement(self, user_id: str, measurement_id: str) -> MeasurementSnapshot | None:
        with self._session() as session:
            row = session.scalar(
                select(Measurement).where(
                    Measurement.user_id == user_id, Measurement.measurement_id == measurement_id
                )
            )
            if row is None:
                return None
            return MeasurementSnapshot(
                measurement_id=row.measurement_id,
                user_id=row.user_id,
                captured_at=row.captured_at,
                features={feature: getattr(row, feature) for feature in FEATURE_COLUMNS},
                metadata=Metadata(
                    pipeline=row.pipeline,
                    analysis_version=row.analysis_version,
                    parameter_set_id=row.parameter_set_id,
                ),
            )

    def history(self, user_id: str) -> MeasurementHistory | None:
        with self._session() as session:
            if session.get(User, user_id) is None:
                return None
            baseline = session.get(UserBaseline, user_id)
            rows = session.execute(
                select(Measurement.measurement_id, Measurement.captured_at)
                .where(Measurement.user_id == user_id)
                .order_by(Measurement.captured_at.desc(), Measurement.measurement_id.desc())
            )
            return MeasurementHistory(
                measurements=[
                    MeasurementSummary(measurement_id=row.measurement_id, captured_at=row.captured_at)
                    for row in rows
                ],
                baseline_measurement_id=baseline.measurement_id if baseline else None,
            )

    def set_baseline(self, user_id: str, measurement_id: str) -> bool:
        selection = select(Measurement.user_id, Measurement.measurement_id).where(
            Measurement.user_id == user_id, Measurement.measurement_id == measurement_id
        )
        statement = insert(UserBaseline.__table__).from_select(
            ["user_id", "measurement_id"], selection
        )
        with self._session() as session:
            result = session.execute(statement.on_conflict_do_update(
                index_elements=[UserBaseline.user_id],
                set_={"measurement_id": statement.excluded.measurement_id},
            ))
            return result.rowcount == 1


def main() -> None:
    parser = argparse.ArgumentParser(description="Register or update a v2 measurement user.")
    parser.add_argument("--data-dir", type=Path, default=os.environ.get("FF_API_DATA_DIR", "data"))
    parser.add_argument("--mode", choices=("sample", "real"),
                        default=os.environ.get("FF_API_ANALYSIS_MODE", "sample"))
    parser.add_argument("user_id")
    parser.add_argument("name")
    args = parser.parse_args()
    try:
        MeasurementStore(args.data_dir, args.mode).register_user(args.user_id, args.name)
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
