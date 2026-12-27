"""Compare files on the iPhone with their copies in the destination folder."""

import glob
import re
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from itertools import count, groupby
from pathlib import Path, PurePosixPath

from photocopy import explorer

AAE = ".AAE"  # Photo edits, named after the photo: IMG_0001.HEIC -> IMG_0001.AAE.
_NUMBER = re.compile(r" \(\d+\)$")  # Added by explorer.walk to duplicate names.


class CopyState(StrEnum):
    """The state of a file's copy in the destination.

    UNKNOWN means Windows did not report the file's size on the iPhone.
    """

    COPIED = "copied"
    MISSING = "missing"
    SIZE_DIFFERS = "size differs"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class CopyStatus:
    """An iPhone file and the state of its copy in the destination.

    Attributes:
        source: The file's path on the iPhone, as given by ``explorer.walk``.
        destination: Where the file is copied to.
        source_size: Bytes on the iPhone; None if Windows does not report it.
        destination_size: Bytes of the copy; None if there is no copy.
        source_id: The ``Entry.id`` of the iPhone file.
    """

    source: str
    destination: Path
    source_size: int | None
    destination_size: int | None
    source_id: str = field(default="", compare=False)

    @property
    def state(self) -> CopyState:
        """Compare the sizes of the file and its copy."""
        if self.destination_size is None:
            return CopyState.MISSING
        if self.source_size is None:
            return CopyState.UNKNOWN
        if self.source_size != self.destination_size:
            return CopyState.SIZE_DIFFERS
        return CopyState.COPIED


def destination_for(source: str, source_root: str, destination_root: Path) -> Path:
    """Return where ``source`` under ``source_root`` is copied to.

    ``destination_root`` is the folder that corresponds to ``source_root``.
    """
    path = PurePosixPath(source).relative_to(PurePosixPath("/", source_root))
    return destination_root.joinpath(*path.parts)


def photos_destination(photos_root: Path, source_root: str) -> Path | None:
    """Return the folder that corresponds to ``source_root``, or None if outside /DCIM.

    ``photos_root`` is the folder that corresponds to /DCIM. This keeps the YYYYMM__
    folders: /DCIM/202612__ corresponds to photos_root/202612__.
    """
    root = PurePosixPath("/", source_root)
    photos = PurePosixPath(explorer.PHOTOS_DIR)
    if root != photos and photos not in root.parents:
        return None
    return photos_root.joinpath(*root.relative_to(photos).parts)


def _size(path: Path) -> int | None:
    """Return the size of a local file in bytes, or None if it does not exist."""
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return None


class DirState(StrEnum):
    """The state of a folder's copy in the destination root.

    PARTIAL means the destination has fewer files than the iPhone.
    """

    COPIED = "copied"
    MISSING = "missing"
    PARTIAL = "partial"


@dataclass(frozen=True)
class DirStatus:
    """An iPhone photo folder and the state of its copy in the destination root.

    Attributes:
        name: The folder name, such as 202612__.
        source_files: The number of files in the folder on the iPhone.
        destination_files: The number of files in the destination folder; None if
            the folder is not in the destination.
    """

    name: str
    source_files: int
    destination_files: int | None

    @property
    def state(self) -> DirState:
        """Compare the number of files on the iPhone and in the destination."""
        if self.destination_files is None:
            return DirState.MISSING
        if self.destination_files < self.source_files:
            return DirState.PARTIAL
        return DirState.COPIED


def _count_files(path: Path) -> int | None:
    """Return the number of files directly in a local folder, or None if it is missing."""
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
    # ``walk`` yields the files that share a name in a folder one after another.
    for _, group in groupby(
        explorer.walk(source_root), lambda file: (PurePosixPath(file[0]).parent, file[1].name)
    ):
        files = list(group)
        destinations = [destination_for(path, source_root, destination_root) for path, _ in files]
        if len(files) > 1:
            destinations = _match_duplicates(destinations, [entry.size for _, entry in files])
        for (source, entry), destination in zip(files, destinations, strict=True):
            yield CopyStatus(source, destination, entry.size, _size(destination), entry.id)


def _match_duplicates(destinations: list[Path], sizes: list[int | None]) -> list[Path]:
    """Return where each of several iPhone files that share a name is, or should be, copied.

    ``destinations`` are their default paths: "IMG_0001.AAE", "IMG_0001 (2).AAE", etc. Copies
    made with File Explorer can have any number, since Windows counts up over all the files
    copied together: "IMG_0001 (1).AAE", "IMG_0002 (2).AAE". So an existing copy with any
    number is recognized by its size. The other files keep their default path, or get the
    next free number if that path already holds the copy of another of the files.
    """
    first = destinations[0]
    copies = {first: _size(first)}
    for path in sorted(first.parent.glob(f"{glob.escape(first.stem)} (*){first.suffix}")):
        if _NUMBER.sub("", path.stem) == first.stem:
            copies[path] = _size(path)
    matched: dict[int, Path] = {}
    for i, (default, size) in enumerate(zip(destinations, sizes, strict=True)):
        for path in (default, *copies):  # Prefer the default path.
            if size is not None and copies.get(path) == size and path not in matched.values():
                matched[i] = path
                break
    taken = set(matched.values())
    reserved = {*copies, *(d for i, d in enumerate(destinations) if i not in matched)}
    result = []
    for i, default in enumerate(destinations):
        path = matched.get(i, default)
        if i not in matched and path in taken:
            numbered = (first.with_stem(f"{first.stem} ({n})") for n in count(2))
            path = next(p for p in numbered if p not in taken | reserved)
        taken.add(path)
        result.append(path)
    return result


def original_name(source: str) -> str:
    """Return the file name of ``source`` without a duplicate number.

    ``explorer.walk`` numbers duplicate names; this undoes it: "IMG_0001 (2).AAE"
    becomes "IMG_0001.AAE".
    """
    path = PurePosixPath(source)
    return _NUMBER.sub("", path.stem) + path.suffix


def _group(source: str) -> tuple[PurePosixPath, str]:
    """Return the folder and the name without extension or duplicate number."""
    path = PurePosixPath(source)
    return path.parent, _NUMBER.sub("", path.stem)


def select_with_aae(
    statuses: Iterable[CopyStatus], extensions: Collection[str]
) -> list[CopyStatus]:
    """Return the files with one of ``extensions``, plus the .AAE edit files that belong to them.

    An .AAE file belongs to a file in the same folder with the same name. The order is kept.
    """
    statuses = list(statuses)
    wanted = {extension.upper() for extension in extensions}
    groups = {
        _group(s.source) for s in statuses if PurePosixPath(s.source).suffix.upper() in wanted
    }
    return [
        s
        for s in statuses
        if (suffix := PurePosixPath(s.source).suffix.upper()) in wanted
        or (suffix == AAE and _group(s.source) in groups)
    ]
