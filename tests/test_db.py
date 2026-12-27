from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from photocopy.db import (
    CopiedFile,
    ImageMetadata,
    get_engine,
    init_db,
    is_initialized,
    list_copied_files,
    record_copy,
)
from photocopy.metadata import Exif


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


def test_list_copied_files_oldest_first(tmp_path: Path) -> None:
    path = tmp_path / "photocopy.db"
    init_db(path)
    with Session(get_engine(path)) as session:
        session.add_all(
            [
                make_file(source_path="/DCIM/b.HEIC", copied_at=datetime(2026, 12, 2, tzinfo=UTC)),
                make_file(source_path="/DCIM/a.HEIC", copied_at=datetime(2026, 12, 1, tzinfo=UTC)),
            ]
        )
        session.commit()
    before = path.read_bytes()
    assert [f.source_path for f in list_copied_files(path)] == ["/DCIM/a.HEIC", "/DCIM/b.HEIC"]
    assert path.read_bytes() == before


def test_list_copied_files_does_not_create_database(tmp_path: Path) -> None:
    path = tmp_path / "missing.db"
    with pytest.raises(OperationalError):
        list_copied_files(path)
    assert not path.exists()


EXIF = Exif(
    date_taken=datetime(2025, 2, 1, 9, 33, 13),
    utc_offset="-06:00",
    camera_make="Apple",
    camera_model="iPhone 12",
    lens_model="iPhone 12 back dual wide camera 4.2mm f/1.6",
    software="16.5.1",
    width=4032,
    height=3024,
    exposure_time=1 / 60,
    f_number=1.6,
    iso=500,
    focal_length=4.2,
    focal_length_35mm=26,
    latitude=37.27581,
    longitude=-92.97436,
    altitude=433.2,
)


def test_init_db_creates_image_metadata_table(tmp_path: Path) -> None:
    path = tmp_path / "photocopy.db"
    init_db(path)
    assert inspect(get_engine(path)).has_table("image_metadata")


def test_init_db_adds_image_metadata_to_older_database(tmp_path: Path) -> None:
    path = tmp_path / "photocopy.db"
    engine = get_engine(path)
    CopiedFile.__table__.create(engine)  # type: ignore[attr-defined]  # A database from before.
    with Session(engine) as session:
        session.add(make_file())
        session.commit()
    engine.dispose()

    init_db(path)

    assert inspect(get_engine(path)).has_table("image_metadata")
    with Session(get_engine(path)) as session:
        assert session.query(CopiedFile).count() == 1


def test_init_db_adds_hashes_to_older_database(tmp_path: Path) -> None:
    path = tmp_path / "photocopy.db"
    init_db(path)
    engine = get_engine(path)
    with Session(engine) as session:
        session.add(make_file())
        session.commit()
        session.execute(text("ALTER TABLE copied_files DROP COLUMN phone_sha1"))
        session.execute(text("ALTER TABLE copied_files DROP COLUMN copy_sha1"))
        session.commit()
    engine.dispose()
    assert not is_initialized(path)

    init_db(path)
    assert is_initialized(path)
    [file] = list_copied_files(path)
    assert (file.size, file.phone_sha1, file.copy_sha1) == (1234, None, None)


def test_image_metadata_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "photocopy.db"
    init_db(path)
    with Session(get_engine(path)) as session:
        file = make_file()
        file.image_metadata = ImageMetadata.from_exif(EXIF)
        session.add(file)
        session.commit()

    with Session(get_engine(path)) as session:
        stored = session.scalars(select(CopiedFile)).one()
        assert stored.image_metadata is not None
        assert stored.image_metadata.to_exif() == EXIF


def test_image_metadata_is_optional_and_deleted_with_its_file(tmp_path: Path) -> None:
    path = tmp_path / "photocopy.db"
    init_db(path)
    with Session(get_engine(path)) as session:
        movie = make_file(source_path="/DCIM/IMG_0002.MOV")
        photo = make_file()
        photo.image_metadata = ImageMetadata.from_exif(EXIF)
        session.add_all([movie, photo])
        session.commit()
        assert movie.image_metadata is None
        session.delete(photo)
        session.commit()
        assert session.query(ImageMetadata).count() == 0


def test_is_initialized(tmp_path: Path) -> None:
    database = tmp_path / "photocopy.db"
    assert not is_initialized(database)
    assert not database.exists()  # Checking does not create it.
    database.touch()  # An empty file has no tables.
    assert not is_initialized(database)
    init_db(database)
    assert is_initialized(database)


def test_record_copy_adds_then_replaces(tmp_path: Path) -> None:
    database = tmp_path / "photocopy.db"
    init_db(database)

    def record(destination_path: str, size: int, sha1: str) -> None:
        record_copy(
            database,
            device_id="00008110-000A1B2C3D4E5F60",
            source_path="/DCIM/113APPLE/IMG_3859.MOV",
            destination_path=destination_path,
            size=size,
            modified_at=datetime(2022, 12, 24, 18, 30, tzinfo=UTC),
            phone_sha1=sha1,
            copy_sha1=sha1 + "copy",
        )

    record(r"U:\a\IMG_3859.MOV", 10, "aa")
    [first] = list_copied_files(database)
    record(r"U:\b\IMG_3859.MOV", 20, "bb")
    [second] = list_copied_files(database)
    assert second.id == first.id
    assert (second.destination_path, second.size) == (r"U:\b\IMG_3859.MOV", 20)
    assert (first.phone_sha1, first.copy_sha1) == ("aa", "aacopy")
    assert (second.phone_sha1, second.copy_sha1) == ("bb", "bbcopy")
    assert second.copied_at >= first.copied_at
    record_copy(  # Another phone's file of the same path is a separate record.
        database,
        device_id="other",
        source_path="/DCIM/113APPLE/IMG_3859.MOV",
        destination_path=r"U:\c\IMG_3859.MOV",
        size=30,
        modified_at=datetime(2022, 12, 24, tzinfo=UTC),
        phone_sha1="cc",
        copy_sha1="cc",
    )
    assert len(list_copied_files(database)) == 2
