"""Access to iPhone files through the Windows shell, as shown in File Explorer.

This needs only the USB driver Windows installs for the phone, not Apple Mobile
Device Service. Paths are relative to the phone's "Internal Storage" folder, so
"/DCIM" is the photos folder.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

import win32com.client

THIS_PC = 17  # ShellSpecialFolderConstants.ssfDRIVES
PHONE_NAME = "Apple iPhone"
STORAGE_NAME = "Internal Storage"
PHOTOS_DIR = "/DCIM"


@dataclass(frozen=True)
class Entry:
    """A file or directory on the iPhone."""

    name: str
    is_dir: bool
    size: int | None  # Bytes; None for directories or when Windows does not report it.

    def __str__(self) -> str:
        return f"{self.name}/" if self.is_dir else self.name


class PhoneNotFoundError(Exception):
    """No iPhone is visible in File Explorer."""


class PathNotFoundError(Exception):
    """A path does not exist on the iPhone."""


def _this_pc() -> Any:
    return win32com.client.Dispatch("Shell.Application").Namespace(THIS_PC)


def _find(folder: Any, name: str) -> Any | None:
    for item in folder.Items():
        if item.Name == name:
            return item
    return None


def _storage() -> Any:
    phone = _find(_this_pc(), PHONE_NAME)
    if phone is None:
        raise PhoneNotFoundError(PHONE_NAME)
    storage = _find(phone.GetFolder, STORAGE_NAME)
    if storage is None:
        raise PhoneNotFoundError(rf"{PHONE_NAME}\{STORAGE_NAME}")
    return storage.GetFolder


def _resolve(path: str) -> Any:
    folder = _storage()
    for part in PurePosixPath("/", path).parts[1:]:
        item = _find(folder, part)
        if item is None or not item.IsFolder:
            raise PathNotFoundError(path)
        folder = item.GetFolder
    return folder


def phone_visible() -> bool:
    """Return whether the iPhone's storage is visible in File Explorer."""
    try:
        _storage()
    except PhoneNotFoundError:
        return False
    return True


def _size(item: Any) -> int | None:
    # FolderItem.Size is always 0 for phone files; the System.Size property is not.
    if item.IsFolder:
        return None
    size = item.ExtendedProperty("System.Size")
    return None if size is None else int(size)


def list_dir(path: str) -> list[Entry]:
    """Return the entries of a directory, sorted by name."""
    entries = [Entry(item.Name, item.IsFolder, _size(item)) for item in _resolve(path).Items()]
    return sorted(entries, key=lambda entry: entry.name)


def walk(path: str) -> Iterator[tuple[str, Entry]]:
    """Yield the full path and entry of every file under a directory, sorted by path."""
    yield from _walk(PurePosixPath("/", path), _resolve(path))


def _walk(path: PurePosixPath, folder: Any) -> Iterator[tuple[str, Entry]]:
    for item in sorted(folder.Items(), key=lambda item: item.Name):
        if item.IsFolder:
            yield from _walk(path / item.Name, item.GetFolder)
        else:
            yield str(path / item.Name), Entry(item.Name, False, _size(item))
