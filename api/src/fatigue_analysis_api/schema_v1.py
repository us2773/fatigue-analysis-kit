"""Frozen definition of the original selected-feature measurement schema."""

from sqlalchemy import Column, Float, ForeignKey, ForeignKeyConstraint, Index, MetaData, String, Table, UniqueConstraint

metadata = MetaData()
FEATURE_COLUMNS = (
    "AU02_trend_mean", "AU04_trend_mean", "AU05_trend_mean", "AU14_trend_mean",
    "AU15_trend_mean", "AU17_trend_mean", "AU45_trend_mean",
    "AU01_trend_var", "AU02_trend_var", "AU07_trend_var", "AU14_trend_var",
    "AU15_trend_var", "AU17_trend_var", "AU20_trend_var", "AU25_trend_var",
    "AU26_trend_var", "AU45_trend_var",
    "AU01_peakfreq", "AU07_peakfreq", "AU25_peakfreq", "AU26_peakfreq",
)

users = Table("users", metadata, Column("user_id", String, primary_key=True), Column("name", String, nullable=False))
measurements = Table(
    "measurements", metadata,
    Column("measurement_id", String, primary_key=True),
    Column("user_id", ForeignKey("users.user_id"), nullable=False),
    Column("captured_at", String, nullable=False),
    Column("pipeline", String), Column("analysis_version", String), Column("parameter_set_id", String),
    *(Column(feature, Float) for feature in FEATURE_COLUMNS),
    UniqueConstraint("user_id", "measurement_id"),
)
Index("measurements_history", measurements.c.user_id, measurements.c.captured_at.desc(), measurements.c.measurement_id.desc())
Table(
    "user_baselines", metadata,
    Column("user_id", String, primary_key=True), Column("measurement_id", String, nullable=False),
    ForeignKeyConstraint(["user_id", "measurement_id"], ["measurements.user_id", "measurements.measurement_id"]),
)
