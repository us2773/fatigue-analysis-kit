"""Version 3 measurement schema and mappings."""

from sqlalchemy import Column, ForeignKey, ForeignKeyConstraint, Index, String, Table, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

SCHEMA_VERSION = 3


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
        Column("tag", String, nullable=True),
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


