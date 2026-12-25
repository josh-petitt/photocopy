"""SQLite database of files copied from the iPhone."""

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import DateTime, Engine, Integer, String, UniqueConstraint, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

DEFAULT_DATABASE = Path("photocopy.db")


class Base(DeclarativeBase):
    pass


class CopiedFile(Base):
    """A file that has been copied from a device to the destination."""

    __tablename__ = "copied_files"
    __table_args__ = (UniqueConstraint("device_id", "source_path"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[str] = mapped_column(String, doc="Unique device identifier (UDID).")
    source_path: Mapped[str] = mapped_column(String, doc="Path of the file on the device.")
    destination_path: Mapped[str] = mapped_column(String, doc="Path the file was copied to.")
    size: Mapped[int] = mapped_column(Integer, doc="File size in bytes.")
    modified_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), doc="Modification time of the file on the device."
    )
    copied_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


def get_engine(path: Path = DEFAULT_DATABASE) -> Engine:
    """Return an engine for the SQLite database at ``path``."""
    return create_engine(f"sqlite:///{path}")


def init_db(path: Path = DEFAULT_DATABASE) -> None:
    """Create the database and its tables. Existing tables are left untouched."""
    engine = get_engine(path)
    Base.metadata.create_all(engine)
    engine.dispose()
