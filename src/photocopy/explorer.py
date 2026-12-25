"""Access to iPhone files through the Windows shell, as shown in File Explorer.

This needs only the USB driver Windows installs for the phone, not Apple Mobile
Device Service. Paths are relative to the phone's "Internal Storage" folder, so
"/DCIM" is the photos folder.
"""

from pathlib import PurePosixPath
from typing import Any

import win32com.client

THIS_PC = 17  # ShellSpecialFolderConstants.ssfDRIVES
PHONE_NAME = "Apple iPhone"
STORAGE_NAME = "Internal Storage"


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


def list_dir(path: str) -> list[str]:
    """Return the sorted entry names of a directory, with a trailing "/" on directories."""
    return sorted(
        f"{item.Name}/" if item.IsFolder else item.Name for item in _resolve(path).Items()
    )
