"""SQLite database of files copied from the iPhone."""

from dataclasses import fields
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import (
    DateTime,
    Engine,
    Float,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    create_engine,
    inspect,
    select,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship

from photocopy.metadata import Exif

DEFAULT_DATABASE = Path("photocopy.db")


class Base(DeclarativeBase):
    """The base class of the database models."""


class CopiedFile(Base):
    """A file that has been copied from a device to the destination.

    Each device has at most one record per ``source_path``.

    Attributes:
        id: The record number.
        device_id: The unique device identifier (UDID) of the iPhone.
        source_path: The path of the file on the iPhone.
        destination_path: The path the file was copied to.
        size: The file size in bytes.
        modified_at: When the file was last modified on the iPhone, in UTC.
        copied_at: When the file was copied, in UTC.
        phone_sha1: The SHA-1 hash of the original in hexadecimal, calculated by the
            iPhone; None for files recorded before hashes were stored.
        copy_sha1: The same for the copy, calculated by reading it from the destination.
        image_metadata: The image's EXIF metadata; None for files without it.
    """

    __tablename__ = "copied_files"
    __table_args__ = (UniqueConstraint("device_id", "source_path"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[str] = mapped_column(String)
    source_path: Mapped[str] = mapped_column(String)
    destination_path: Mapped[str] = mapped_column(String)
    size: Mapped[int] = mapped_column(Integer)
    modified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    copied_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    phone_sha1: Mapped[str | None] = mapped_column(String)
    copy_sha1: Mapped[str | None] = mapped_column(String)
    image_metadata: Mapped[ImageMetadata | None] = relationship(
        back_populates="copied_file", cascade="all, delete-orphan"
    )


class ImageMetadata(Base):
    """EXIF metadata of a copied image. Only images have it, so it has its own table.

    The values are those of ``metadata.Exif``, which describes each one; values the
    image does not record are None.

    Attributes:
        copied_file_id: The ``id`` of the image in copied_files.
        copied_file: The image's copied_files record.
    """

    __tablename__ = "image_metadata"

    copied_file_id: Mapped[int] = mapped_column(ForeignKey("copied_files.id"), primary_key=True)
    date_taken: Mapped[datetime | None] = mapped_column(DateTime)
    utc_offset: Mapped[str | None] = mapped_column(String)
    camera_make: Mapped[str | None] = mapped_column(String)
    camera_model: Mapped[str | None] = mapped_column(String)
    lens_model: Mapped[str | None] = mapped_column(String)
    software: Mapped[str | None] = mapped_column(String)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    exposure_time: Mapped[float | None] = mapped_column(Float)
    f_number: Mapped[float | None] = mapped_column(Float)
    iso: Mapped[int | None] = mapped_column(Integer)
    focal_length: Mapped[float | None] = mapped_column(Float)
    focal_length_35mm: Mapped[int | None] = mapped_column(Integer)
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    altitude: Mapped[float | None] = mapped_column(Float)
    copied_file: Mapped[CopiedFile] = relationship(back_populates="image_metadata")

    @classmethod
    def from_exif(cls, exif: Exif) -> ImageMetadata:
        """Return a record holding the values of ``exif``."""
        return cls(**{f.name: getattr(exif, f.name) for f in fields(exif)})

    def to_exif(self) -> Exif:
        """Return the stored values as ``Exif``, for example to describe them."""
        return Exif(**{f.name: getattr(self, f.name) for f in fields(Exif)})


def get_engine(path: Path = DEFAULT_DATABASE, *, read_only: bool = False) -> Engine:
    """Return an engine for the SQLite database at ``path``.

    A read-only engine never creates or changes the database file.
    """
    if read_only:
        return create_engine(f"sqlite:///file:{path.resolve().as_posix()}?mode=ro&uri=true")
    return create_engine(f"sqlite:///{path}")


def list_copied_files(path: Path = DEFAULT_DATABASE) -> list[CopiedFile]:
    """Return every copied file recorded in the database, oldest first. Only reads."""
    engine = get_engine(path, read_only=True)
    try:
        with Session(engine) as session:
            query = select(CopiedFile).order_by(CopiedFile.copied_at, CopiedFile.id)
            return list(session.scalars(query))
    finally:
        engine.dispose()


def _missing_columns(engine: Engine) -> list[str]:
    """Return the hash columns that copied_files lacks, as in an older database."""
    existing = {column["name"] for column in inspect(engine).get_columns(CopiedFile.__tablename__)}
    return [name for name in ("phone_sha1", "copy_sha1") if name not in existing]


def is_initialized(path: Path = DEFAULT_DATABASE) -> bool:
    """Return whether the database exists and has an up-to-date copied_files table. Only reads."""
    if not path.is_file():
        return False
    engine = get_engine(path, read_only=True)
    try:
        return inspect(engine).has_table(CopiedFile.__tablename__) and not _missing_columns(engine)
    finally:
        engine.dispose()


def record_copy(
    path: Path,
    *,
    device_id: str,
    source_path: str,
    destination_path: str,
    size: int,
    modified_at: datetime,
    phone_sha1: str,
    copy_sha1: str,
) -> None:
    """Record that a file was copied, replacing any earlier record of the same file."""
    engine = get_engine(path)
    try:
        with Session(engine) as session, session.begin():
            query = select(CopiedFile).filter_by(device_id=device_id, source_path=source_path)
            record = session.scalars(query).one_or_none()
            if record is None:
                record = CopiedFile(device_id=device_id, source_path=source_path)
                session.add(record)
            record.destination_path = destination_path
            record.size = size
            record.modified_at = modified_at
            record.phone_sha1 = phone_sha1
            record.copy_sha1 = copy_sha1
            record.copied_at = datetime.now(UTC)
    finally:
        engine.dispose()


def init_db(path: Path = DEFAULT_DATABASE) -> None:
    """Create the database and any missing tables, and any missing hash columns.

    Existing rows are kept, so running it on an older database brings it up to date.
    """
    engine = get_engine(path)
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        for name in _missing_columns(engine):
            connection.execute(text(f"ALTER TABLE copied_files ADD COLUMN {name} VARCHAR"))
    engine.dispose()
