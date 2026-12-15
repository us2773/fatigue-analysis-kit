"""Create an empty database explicitly; never overwrite an existing file."""

import argparse
import re
import sqlite3
from pathlib import Path

from sqlalchemy import create_engine

from .measurements import Base, SCHEMA_VERSION


def main() -> None:
    parser = argparse.ArgumentParser(description="Create an empty measurement database")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--purpose", required=True)
    parser.add_argument("--schema", required=True)
    parser.add_argument("--name", default="measurements.sqlite3")
    args = parser.parse_args()
    for value in (args.purpose, args.schema):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            parser.error("purpose and schema must be directory names containing letters, digits, _ or -")
    if not re.fullmatch(r"[A-Za-z0-9_-]+\.(?:sqlite3|sqlite|db)", args.name):
        parser.error("name must be a database filename ending in .sqlite3, .sqlite or .db")
    directory = args.data_dir / "10_measurements" / args.purpose / args.schema
    directory.mkdir(parents=True, exist_ok=True)
    if any(p.is_file() and p.suffix.lower() in {".sqlite", ".sqlite3", ".db"} for p in directory.iterdir()):
        parser.error("directory already contains a database file")
    path = directory / args.name
    try:
        with path.open("xb"):
            pass
        engine = create_engine("sqlite+pysqlite://", creator=lambda: sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True))
        try:
            with engine.begin() as connection:
                Base.metadata.create_all(connection)
                connection.exec_driver_sql(f"PRAGMA user_version = {SCHEMA_VERSION}")
        finally:
            engine.dispose()
    except FileExistsError:
        parser.error("database file already exists")
    print(f"Created database: {path}")


if __name__ == "__main__":
    main()
