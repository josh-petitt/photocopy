"""Compare files on the iPhone with their copies in the destination folder."""

from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath

from photocopy import explorer


class CopyState(StrEnum):
    COPIED = "copied"
    MISSING = "missing"
    SIZE_DIFFERS = "size differs"
    UNKNOWN = "unknown"  # Windows did not report the size on the iPhone.


@dataclass(frozen=True)
class CopyStatus:
    """An iPhone file and the state of its copy in the destination."""

    source: str
    destination: Path
    source_size: int | None
    destination_size: int | None

    @property
    def state(self) -> CopyState:
        if self.destination_size is None:
            return CopyState.MISSING
        if self.source_size is None:
            return CopyState.UNKNOWN
        if self.source_size != self.destination_size:
            return CopyState.SIZE_DIFFERS
        return CopyState.COPIED


def destination_for(source: str, source_root: str, destination_root: Path) -> Path:
    """Return where ``source`` is copied to under ``destination_root``.

    Paths are kept relative to /DCIM, so the YYYYMM__ folders are kept in the
    destination. Sources outside /DCIM are kept relative to ``source_root``.
    """
    path = PurePosixPath(source)
    root = PurePosixPath("/", source_root)
    photos = PurePosixPath(explorer.PHOTOS_DIR)
    base = photos if root == photos or photos in root.parents else root
    return destination_root.joinpath(*path.relative_to(base).parts)


def _size(path: Path) -> int | None:
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return None


class DirState(StrEnum):
    COPIED = "copied"
    MISSING = "missing"
    PARTIAL = "partial"  # Fewer files in the destination than on the iPhone.


@dataclass(frozen=True)
class DirStatus:
    """An iPhone photo folder and the state of its copy in the destination root."""

    name: str
    source_files: int
    destination_files: int | None  # None if the folder is not in the destination.

    @property
    def state(self) -> DirState:
        if self.destination_files is None:
            return DirState.MISSING
        if self.destination_files < self.source_files:
            return DirState.PARTIAL
        return DirState.COPIED


def _count_files(path: Path) -> int | None:
    if not path.is_dir():
        return None
    return sum(1 for child in path.iterdir() if child.is_file())


def check_dirs(destination_root: Path) -> Iterator[DirStatus]:
    """Yield the copy status of every folder in /DCIM on the iPhone."""
    for folder in explorer.list_dir(explorer.PHOTOS_DIR):
        if not folder.is_dir:
            continue
        entries = explorer.list_dir(f"{explorer.PHOTOS_DIR}/{folder.name}")
        source_files = sum(1 for entry in entries if not entry.is_dir)
        yield DirStatus(folder.name, source_files, _count_files(destination_root / folder.name))


def check_copy(source_root: str, destination_root: Path) -> Iterator[CopyStatus]:
    """Yield the copy status of every file under ``source_root`` on the iPhone."""
    for source, entry in explorer.walk(source_root):
        destination = destination_for(source, source_root, destination_root)
        yield CopyStatus(source, destination, entry.size, _size(destination))
