"""Access to iPhone files through the Windows shell, as shown in File Explorer.

This needs only the USB driver Windows installs for the phone, not Apple Mobile
Device Service. Paths are relative to the phone's "Internal Storage" folder, so
"/DCIM" is the photos folder.
"""

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

import pythoncom
import pywintypes
import win32com.client
from win32com.shell import shell, shellcon

THIS_PC = 17  # ShellSpecialFolderConstants.ssfDRIVES
THIS_PC_PARSING_NAME = "::{20D04FE0-3AEA-1069-A2D8-08002B30309D}"
PHONE_NAME = "Apple iPhone"
STORAGE_NAME = "Internal Storage"
PHOTOS_DIR = "/DCIM"
CHUNK_SIZE = 256 * 1024  # Reads of 1 MB fail on the iPhone with a device read error.


@dataclass(frozen=True)
class Entry:
    """A file or directory on the iPhone.

    Attributes:
        name: The name shown in File Explorer.
        is_dir: Whether the entry is a directory.
        size: Bytes; None for directories or when Windows does not report it.
        id: The phone's ID for the item. Names are not unique: iOS can keep two
            different .AAE edit files with the same name in one folder.
    """

    name: str
    is_dir: bool
    size: int | None
    id: str = field(default="", compare=False)

    def __str__(self) -> str:
        """Return the name, with a trailing "/" for directories."""
        return f"{self.name}/" if self.is_dir else self.name


class PhoneNotFoundError(Exception):
    """No iPhone is visible in File Explorer."""


class PathNotFoundError(Exception):
    """A path does not exist on the iPhone."""


class PhoneReadError(Exception):
    """A file on the iPhone could not be read."""


def _this_pc() -> Any:
    """Return the shell's This PC folder, where the iPhone appears."""
    return win32com.client.Dispatch("Shell.Application").Namespace(THIS_PC)


def _find(folder: Any, name: str) -> Any | None:
    """Return the item named ``name`` in a shell folder, or None if there is none."""
    for item in folder.Items():
        if item.Name == name:
            return item
    return None


def _storage() -> Any:
    """Return the iPhone's Internal Storage folder, raising PhoneNotFoundError if absent."""
    phone = _find(_this_pc(), PHONE_NAME)
    if phone is None:
        raise PhoneNotFoundError(PHONE_NAME)
    storage = _find(phone.GetFolder, STORAGE_NAME)
    if storage is None:
        raise PhoneNotFoundError(rf"{PHONE_NAME}\{STORAGE_NAME}")
    return storage.GetFolder


def _resolve(path: str) -> Any:
    """Return the shell folder at ``path``, raising PathNotFoundError if it is missing."""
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
    """Return the size of a file in bytes, or None for folders and unknown sizes."""
    # FolderItem.Size is always 0 for phone files; the System.Size property is not.
    if item.IsFolder:
        return None
    size = item.ExtendedProperty("System.Size")
    return None if size is None else int(size)


def list_dir(path: str) -> list[Entry]:
    """Return the entries of a directory, sorted by name."""
    entries = [Entry(item.Name, item.IsFolder, _size(item)) for item in _resolve(path).Items()]
    return sorted(entries, key=lambda entry: entry.name)


def _item_id(item: Any) -> str:
    """Return the phone's ID for an item, such as "{00001B46-0000-...}".

    The ID is the last part of FolderItem.Path.
    """
    return str(item.Path).rpartition("\\")[2]


def _numbered(name: str, number: int) -> str:
    """Return ``name`` for the first file with a name, "stem (2).ext" for the second, etc."""
    if number == 1:
        return name
    path = PurePosixPath(name)
    return f"{path.stem} ({number}){path.suffix}"


def walk(path: str) -> Iterator[tuple[str, Entry]]:
    """Yield a unique path and the entry of every file under a directory, sorted by path.

    Files sharing a name in a folder get numbered paths ("IMG_0001 (2).AAE"). They are
    ordered by size, which stays the same between connections, unlike the phone's IDs.
    """
    yield from _walk(PurePosixPath("/", path), _resolve(path))


def _walk(path: PurePosixPath, folder: Any) -> Iterator[tuple[str, Entry]]:
    """Yield the files under the shell ``folder`` at ``path``, as ``walk`` does."""
    entries = [
        (item, Entry(item.Name, item.IsFolder, _size(item), _item_id(item)))
        for item in folder.Items()
    ]
    entries.sort(key=lambda pair: (pair[1].name, pair[1].size or 0, pair[1].id))
    seen = Counter[str]()
    for item, entry in entries:
        if entry.is_dir:
            yield from _walk(path / entry.name, item.GetFolder)
        else:
            seen[entry.name] += 1
            yield str(path / _numbered(entry.name, seen[entry.name])), entry


def _this_pc_shell_folder() -> Any:
    """Return This PC as an IShellFolder, which can open files as streams."""
    desktop = shell.SHGetDesktopFolder()
    # The pywin32 stubs require a bind context, but None is valid and the usual choice.
    _, pidl, _ = desktop.ParseDisplayName(0, None, THIS_PC_PARSING_NAME, 0)  # type: ignore[arg-type]
    return desktop.BindToObject(pidl, None, shell.IID_IShellFolder)  # type: ignore[arg-type]


# SHGDN_FOREDITING keeps the file extension even when Explorer hides extensions.
_NAME = shellcon.SHGDN_INFOLDER | shellcon.SHGDN_FOREDITING
# For phone items, the parsing name is the item's ID, as in FolderItem.Path.
_ID = shellcon.SHGDN_INFOLDER | shellcon.SHGDN_FORPARSING


def _children(folder: Any, name_type: int = _NAME) -> dict[str, Any]:
    """Map the names (or IDs) of a shell folder's children to their item ID lists."""
    flags = shellcon.SHCONTF_FOLDERS | shellcon.SHCONTF_NONFOLDERS | shellcon.SHCONTF_INCLUDEHIDDEN
    return {
        folder.GetDisplayNameOf(pidl, name_type): pidl
        for pidl in folder.EnumObjects(0, flags) or []
    }


@dataclass(frozen=True)
class _Folder:
    """A cached IShellFolder with its children's item ID lists by name and by ID."""

    folder: Any
    by_name: dict[str, Any]
    by_id: dict[str, Any]


class PhoneReader:
    """Reads file contents from the iPhone, caching folders between reads.

    File Explorer's own copy runs in the background and can stop part way, so
    files are read as streams instead.
    """

    def __init__(self) -> None:
        """Create a reader; the iPhone is not opened until the first read."""
        self._folders: dict[PurePosixPath, _Folder] = {}

    def _folder(self, path: PurePosixPath) -> _Folder:
        """Return the folder at ``path``, opening and caching it and its parents."""
        if path not in self._folders:
            if path == PurePosixPath("/"):
                folder = _this_pc_shell_folder()
                for name in (PHONE_NAME, STORAGE_NAME):
                    pidl = _children(folder).get(name)
                    if pidl is None:
                        raise PhoneNotFoundError(name)
                    folder = folder.BindToObject(pidl, None, shell.IID_IShellFolder)
            else:
                parent = self._folder(path.parent)
                pidl = parent.by_name.get(path.name)
                if pidl is None:
                    raise PathNotFoundError(str(path))
                folder = parent.folder.BindToObject(pidl, None, shell.IID_IShellFolder)
            self._folders[path] = _Folder(folder, _children(folder), _children(folder, _ID))
        return self._folders[path]

    def read(self, path: str, item_id: str = "") -> Iterator[bytes]:
        """Yield the contents of a file on the iPhone in chunks.

        ``item_id`` (from ``Entry.id``) picks the exact file; otherwise it is found by name.
        """
        file = PurePosixPath("/", path)
        try:
            parent = self._folder(file.parent)
            folder = parent.folder
            pidl = parent.by_id.get(item_id) if item_id else parent.by_name.get(file.name)
            if pidl is None:
                raise PhoneReadError(f"'{file}' not found")
            stream = folder.BindToStorage(pidl, None, pythoncom.IID_IStream)
            while chunk := stream.Read(CHUNK_SIZE):
                yield chunk
        except PathNotFoundError as exc:
            raise PhoneReadError(f"'{exc}' not found") from exc
        except pywintypes.com_error as exc:
            # The arguments are (hresult, message, excepinfo, argerror).
            raise PhoneReadError(str(exc.args[1])) from exc
