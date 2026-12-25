from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from photocopy.db import CopiedFile, get_engine, init_db


def make_file(**overrides: object) -> CopiedFile:
    values: dict[str, object] = {
        "device_id": "00008110-000A1B2C3D4E5F60",
        "source_path": "/DCIM/100APPLE/IMG_0001.HEIC",
        "destination_path": r"\\nas\photos\IMG_0001.HEIC",
        "size": 1234,
        "modified_at": datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
    }
    values.update(overrides)
    return CopiedFile(**values)


def test_init_db_creates_table(tmp_path: Path) -> None:
    path = tmp_path / "photocopy.db"
    init_db(path)
    assert path.exists()
    assert inspect(get_engine(path)).has_table("copied_files")


def test_init_db_keeps_existing_rows(tmp_path: Path) -> None:
    path = tmp_path / "photocopy.db"
    init_db(path)
    with Session(get_engine(path)) as session:
        session.add(make_file())
        session.commit()

    init_db(path)

    with Session(get_engine(path)) as session:
        assert session.query(CopiedFile).count() == 1


def test_copied_at_defaults_to_now(tmp_path: Path) -> None:
    path = tmp_path / "photocopy.db"
    init_db(path)
    with Session(get_engine(path)) as session:
        file = make_file()
        session.add(file)
        session.commit()
        assert file.copied_at is not None


def test_source_path_unique_per_device(tmp_path: Path) -> None:
    path = tmp_path / "photocopy.db"
    init_db(path)
    with Session(get_engine(path)) as session:
        session.add_all([make_file(), make_file()])
        with pytest.raises(IntegrityError):
            session.commit()
