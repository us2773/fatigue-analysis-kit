"""SQLite storage for users, measurement results and baseline selections."""

import argparse
import math
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC
from pathlib import Path
from threading import Lock
from uuid import uuid4

from .selection import load_map
from sqlalchemy import (
    URL,
    Column,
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
    AnalysisError,
    Feature,
    MeasurementHistory,
    MeasurementReference,
    MeasurementSnapshot,
    MeasurementSummary,
    Metadata,
    UserIdentity,
)


SCHEMA_VERSION = 2


def load_selection() -> dict[str, str]:
    return load_map().labels


def selected_result(values: dict[str, float | None], labels: dict[str, str]) -> AnalysisResult:
    features = []
    for feature_id, label in labels.items():
        value = values[feature_id]
        error = None if value is not None else AnalysisError(
            code="FEATURE_VALUE_UNAVAILABLE", stage="json_response",
            message="特徴量の値が欠損、非数値、または非有限値です。",
        )
        features.append(Feature(id=feature_id, label=label, value=value, error=error))
    return AnalysisResult(features=features)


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
        UniqueConstraint("user_id", "measurement_id"),
    )


Index(
    "measurements_history",
    Measurement.user_id,
    Measurement.captured_at.desc(),
    Measurement.measurement_id.desc(),
)


class MeasurementFeature(Base):
    __tablename__ = "measurement_features"

    measurement_id: Mapped[str] = mapped_column(ForeignKey("measurements.measurement_id"), primary_key=True)
    feature_id: Mapped[str] = mapped_column(primary_key=True)
    feature_value: Mapped[float | None]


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


def configured_database(data_dir: Path, mode: str, purpose: str, schema: str) -> Path:
    """Resolve one existing database without creating files or accepting path traversal."""
    for name, value in (("FF_API_DB_PURPOSE", purpose), ("FF_API_DB_SCHEMA", schema)):
        if not value or value in {".", ".."} or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            raise ValueError(f"{name} must be a nonempty directory name containing letters, digits, _ or -")
    if mode not in {"sample", "real"} or (mode == "sample") != (purpose.casefold() == "sample"):
        raise ValueError("sample mode requires sample purpose; real mode requires another purpose")
    root = (data_dir / "10_measurements").resolve()
    purpose_dir = root / purpose
    schema_dir = purpose_dir / schema
    if purpose_dir.is_symlink() or schema_dir.is_symlink():
        raise ValueError("Database directories must not be symbolic links")
    directory = schema_dir.resolve()
    if not directory.is_relative_to(root) or not directory.is_dir():
        raise ValueError("Configured database directory does not exist or is outside the data directory")
    files = [p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in {".sqlite", ".sqlite3", ".db"}]
    if len(files) != 1 or files[0].is_symlink():
        raise ValueError("Configured database directory must contain exactly one database file (.sqlite, .sqlite3 or .db)")
    # Read-only validation avoids creating or initializing an accidentally selected file.
    try:
        with closing(sqlite3.connect(files[0].resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            if connection.execute("PRAGMA user_version").fetchone() != (SCHEMA_VERSION,):
                raise ValueError("Unsupported database schema version")
    except sqlite3.Error as exc:
        raise ValueError("Cannot open configured database") from exc
    return files[0]


class MeasurementStore:
    def __init__(self, data_dir: Path, mode: str, path: Path | None = None):
        filename = "measurements.sqlite3" if mode == "real" else "sample.sqlite3"
        self._legacy_path = data_dir / "10_measurements" / filename
        self.path = path or self._legacy_path.with_stem(self._legacy_path.stem + "_v2")
        database_url = URL.create("sqlite+pysqlite", database=str(self.path.resolve()))
        options = {"creator": lambda: sqlite3.connect(self.path.resolve().as_uri() + "?mode=rw", uri=True)} if path else {}
        self._engine = create_engine(
            database_url,
            poolclass=NullPool,
            **options,
        )
        event.listen(self._engine, "connect", _configure_connection)
        event.listen(self._engine, "begin", _begin_transaction)
        self._sessions = sessionmaker(self._engine)
        self._initialization_lock = Lock()
        self._initialized = False

    def select_existing(self, path: Path) -> None:
        replacement = MeasurementStore(path.parent, "real", path=path)
        self._engine.dispose()
        self.path = replacement.path
        self._engine = replacement._engine
        self._sessions = replacement._sessions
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
                    if self._legacy_path.is_file():
                        uri = self._legacy_path.resolve().as_uri() + "?mode=ro"
                        with closing(sqlite3.connect(uri, uri=True)) as legacy:
                            if legacy.execute("PRAGMA user_version").fetchone() != (1,):
                                raise MeasurementDatabaseError("Unsupported legacy measurement schema")
                            users = [{"user_id": uid, "name": name} for uid, name in
                                     legacy.execute("SELECT user_id, name FROM users")]
                        if users:
                            connection.execute(insert(User), users)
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
        values: dict[str, float | None],
        metadata: Metadata,
        selected_ids: list[str],
    ) -> dict[str, float | None]:
        if any(not isinstance(key, str) or not key.strip() or
               (value is not None and (type(value) not in (int, float) or not math.isfinite(value)))
               for key, value in values.items()):
            raise ValueError("Feature values must be finite numbers or None")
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
                )
            )

            session.flush()
            session.execute(insert(MeasurementFeature), [
                {"measurement_id": measurement.measurement_id, "feature_id": key, "feature_value": value}
                for key, value in values.items()
            ])
            return self._selected_values(session, measurement.measurement_id, selected_ids)

    @staticmethod
    def _selected_values(session, measurement_id, selected_ids):
        rows = session.execute(
            select(MeasurementFeature.feature_id, MeasurementFeature.feature_value).where(
                MeasurementFeature.measurement_id == measurement_id,
                MeasurementFeature.feature_id.in_(selected_ids),
            )
        )
        values = dict(rows.all())
        return {key: values.get(key) for key in selected_ids}

    def get_measurement(self, user_id: str, measurement_id: str, *, selected_ids=None) -> MeasurementSnapshot | None:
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
                features=self._selected_values(session, measurement_id, list(load_selection()) if selected_ids is None else selected_ids),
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
    parser.add_argument("--purpose", default=os.environ.get("FF_API_DB_PURPOSE", ""))
    parser.add_argument("--schema", default=os.environ.get("FF_API_DB_SCHEMA", ""))
    parser.add_argument("user_id")
    parser.add_argument("name")
    args = parser.parse_args()
    try:
        path = configured_database(args.data_dir, args.mode, args.purpose, args.schema)
        MeasurementStore(args.data_dir, args.mode, path=path).register_user(args.user_id, args.name)
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
