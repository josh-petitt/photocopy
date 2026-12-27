"""Access to files on a USB-connected iPhone through pymobiledevice3.

Everything here only reads from the phone.
"""

import importlib.metadata
from collections import defaultdict
from collections.abc import Iterable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from types import TracebackType

from pymobiledevice3 import usbmux
from pymobiledevice3.exceptions import AfcFileNotFoundError
from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.services.afc import AfcService

from photocopy import copier

PHOTOS_DIR = "/DCIM"
# The edits of each photo, in <folder>/<photo name>/Adjustments. File Explorer shows these
# beside the photo itself; see ``shown_name``.
EDITS_DIR = "/PhotoData/Mutations/DCIM"
EDIT_SETTINGS = "Adjustments.plist"
EDITED_PHOTO = "FullSizeRender"  # With the extension of a picture or movie.
CHUNK_SIZE = 4 * 1024 * 1024  # The most AFC reads in one request.


@dataclass(frozen=True)
class PhoneFile:
    """A file by its real path on the iPhone, such as /DCIM/113APPLE/IMG_3859.MOV.

    File Explorer shows the same files in YYYYMM__ month folders instead.

    Attributes:
        path: The real path on the iPhone.
        size: Bytes.
        device_id: The UDID of the iPhone.
        modified_at: When the file was last modified, in UTC.
    """

    path: str
    size: int
    device_id: str = field(default="", compare=False)
    modified_at: datetime | None = field(default=None, compare=False)


def shown_name(path: str) -> str:
    """Return the name File Explorer normally shows for the file at a real path.

    That is the file's own name, except for the edits of a photo. Those of IMG_0001.HEIC are
    shown as IMG_0001.AAE (the edit settings) and IMG_E0001.HEIC (the edited photo). The
    photo can have an IMG_0001.AAE in /DCIM too, so File Explorer shows that name twice.
    """
    file = PurePosixPath(path)
    if PurePosixPath(EDITS_DIR) not in file.parents:
        return file.name
    photo = file.parent.parent.name
    if file.name == EDIT_SETTINGS:
        return f"{photo}.AAE"
    return photo.replace("IMG_", "IMG_E", 1) + file.suffix.upper()


@dataclass(frozen=True)
class CopyHashes:
    """The SHA-1 hashes of a copied file, in hexadecimal. They match in a good copy.

    Attributes:
        phone: The hash of the original, calculated by the iPhone.
        copy: The hash of the copy, calculated by reading it back from the destination.
    """

    phone: str
    copy: str


async def _stat(afc: AfcService, path: str) -> tuple[int, datetime] | None:
    """Return the size and modification time (UTC) of a file, or None if not found."""
    try:
        stat = await afc.stat(path)
    except AfcFileNotFoundError:
        return None
    # pymobiledevice3 gives st_mtime in local time, without a time zone.
    return int(stat["st_size"]), stat["st_mtime"].astimezone(UTC)


async def locate(path: str, size: int | None = None) -> list[PhoneFile]:
    """Return the iPhone files that ``path`` refers to.

    ``path`` is either a real path (/DCIM/113APPLE/IMG_3859.MOV) or a File Explorer
    path (/DCIM/202212__/IMG_3859.MOV). For the latter, every /DCIM folder is searched
    for the file name, keeping only files of ``size`` bytes if given.

    File Explorer can show a file under its original name, such as IMG_1167.MOV for a
    video imported from another device, while the iPhone stores it under a new name,
    such as IMG_4359.MOV. So if no file has the name, files of exactly ``size`` bytes
    are returned instead.

    Each file carries the iPhone's UDID and its modification time.
    """
    async with await create_using_usbmux() as lockdown, AfcService(lockdown) as afc:
        udid = lockdown.udid or ""

        async def phone_file(candidate: str, wanted_size: int | None) -> PhoneFile | None:
            """Return the file at ``candidate`` if it exists and has ``wanted_size``."""
            stat = await _stat(afc, candidate)
            if stat is None or wanted_size not in (None, stat[0]):
                return None
            return PhoneFile(candidate, stat[0], udid, stat[1])

        direct = await phone_file(path, None)
        if direct is not None:
            return [direct]
        name = PurePosixPath(path).name
        folders = sorted(await afc.listdir(PHOTOS_DIR))
        found = []
        for folder in folders:
            if match := await phone_file(f"{PHOTOS_DIR}/{folder}/{name}", size):
                found.append(match)
        if found or size is None:
            return found
        for folder in folders:
            for file_name in sorted(await afc.listdir(f"{PHOTOS_DIR}/{folder}")):
                if match := await phone_file(f"{PHOTOS_DIR}/{folder}/{file_name}", size):
                    found.append(match)
        return found


class PhoneSession:
    """An open connection to the iPhone's files, for many reads in a row. Only reads.

    Use as ``async with PhoneSession() as session``.

    Attributes:
        udid: The UDID of the iPhone, once connected.
    """

    def __init__(self) -> None:
        """Create a session; the iPhone is connected on entering it."""
        self.udid = ""
        self._stack = AsyncExitStack()
        self._afc: AfcService | None = None

    async def __aenter__(self) -> PhoneSession:
        """Connect to the iPhone."""
        lockdown = await self._stack.enter_async_context(await create_using_usbmux())
        self._afc = await self._stack.enter_async_context(AfcService(lockdown))
        self.udid = lockdown.udid or ""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Close the connection."""
        self._afc = None
        await self._stack.__aexit__(exc_type, exc, tb)

    @property
    def afc(self) -> AfcService:
        """The AFC service of the open connection."""
        if self._afc is None:
            raise RuntimeError("PhoneSession is not connected")
        return self._afc

    async def photo_files(self) -> list[PhoneFile]:
        """Return every file in the folders of /DCIM, then the edits of those photos."""
        found = []
        for folder in sorted(await self.afc.listdir(PHOTOS_DIR)):
            for name in sorted(await self.afc.listdir(f"{PHOTOS_DIR}/{folder}")):
                path = f"{PHOTOS_DIR}/{folder}/{name}"
                stat = await self.afc.stat(path)
                if stat.get("st_ifmt") == "S_IFDIR":
                    continue
                size, modified_at = int(stat["st_size"]), stat["st_mtime"].astimezone(UTC)
                found.append(PhoneFile(path, size, self.udid, modified_at))
        return found + await self._edit_files()

    async def _list_if_exists(self, path: str) -> list[str]:
        """Return the sorted entry names of a directory; none if it does not exist."""
        try:
            return sorted(await self.afc.listdir(path))
        except AfcFileNotFoundError:
            return []

    async def _edit_files(self) -> list[PhoneFile]:
        """Return the edit settings and edited photos in ``EDITS_DIR``, sorted by path."""
        found = []
        for folder in await self._list_if_exists(EDITS_DIR):
            for photo in await self._list_if_exists(f"{EDITS_DIR}/{folder}"):
                edits = f"{EDITS_DIR}/{folder}/{photo}/Adjustments"
                for name in await self._list_if_exists(edits):
                    # Other files here are working files that File Explorer does not show.
                    if name != EDIT_SETTINGS and PurePosixPath(name).stem != EDITED_PHOTO:
                        continue
                    if stat := await _stat(self.afc, f"{edits}/{name}"):
                        found.append(PhoneFile(f"{edits}/{name}", stat[0], self.udid, stat[1]))
        return found

    async def copy_file(self, source: PhoneFile, destination: Path) -> CopyHashes:
        """Copy ``source`` to ``destination``, opening it read-only on the iPhone.

        The copy is read back, and must have the same hash as ``source`` on the iPhone.
        Returns both hashes.
        """
        phone_sha1 = (await self.afc.get_file_hash(source.path)).hex()
        copy_sha1 = ""

        def verify(copy: Path) -> None:
            """Hash ``copy``, raising CopyError if it differs from the original."""
            nonlocal copy_sha1
            copy_sha1 = copier.file_sha1(copy)
            if copy_sha1 != phone_sha1:
                raise copier.CopyError(
                    f"the copy is corrupted: its SHA-1 is {copy_sha1}, not {phone_sha1}"
                )

        handle = await self.afc.fopen(source.path, "r")
        try:
            with copier.verified_file(destination, source.size, verify) as file:
                while chunk := await self.afc.fread(handle, CHUNK_SIZE):
                    file.write(chunk)
        finally:
            await self.afc.fclose(handle)
        return CopyHashes(phone_sha1, copy_sha1)


async def copy_file(source: PhoneFile, destination: Path) -> CopyHashes:
    """Copy ``source`` to ``destination`` in a session of its own; return the hashes."""
    async with PhoneSession() as session:
        return await session.copy_file(source, destination)


class PhoneIndex:
    """The files on the iPhone, for finding the real file behind a File Explorer path."""

    def __init__(self, files: Iterable[PhoneFile]) -> None:
        """Index ``files`` by the name File Explorer shows and by size."""
        self._by_name = defaultdict[str, list[PhoneFile]](list)
        self._by_size = defaultdict[int, list[PhoneFile]](list)
        for file in files:
            self._by_name[shown_name(file.path)].append(file)
            self._by_size[file.size].append(file)

    def find(self, name: str, size: int | None) -> list[PhoneFile]:
        """Return the files named ``name``, keeping only files of ``size`` bytes if given.

        As in ``locate``, if no file has the name, the files of exactly ``size`` bytes are
        returned instead, since File Explorer can show a file under its original name.
        """
        named = [f for f in self._by_name.get(name, []) if size in (None, f.size)]
        if named or size is None:
            return named
        return list(self._by_size.get(size, []))


def library_version() -> str:
    """Return the installed pymobiledevice3 version."""
    return importlib.metadata.version("pymobiledevice3")


async def usb_devices() -> list[str]:
    """Return the UDIDs of devices connected by USB, as listed by Apple Mobile Device Service."""
    return [d.serial for d in await usbmux.list_devices() if d.connection_type == "USB"]


@dataclass(frozen=True)
class PhoneStatus:
    """Identity and storage details of the connected iPhone.

    Attributes:
        name: The name given to the iPhone, such as "My iPhone".
        model: The model and product type, such as "iPhone 12 (iPhone13,2)".
        ios_version: Such as "17.5.1".
        udid: The unique device identifier.
        total_bytes: The size of the iPhone's storage.
        free_bytes: The free space on the iPhone.
        photo_folders: The number of folders in /DCIM.
    """

    name: str
    model: str
    ios_version: str
    udid: str
    total_bytes: int
    free_bytes: int
    photo_folders: int


async def list_dir(path: str) -> list[str]:
    """Return the sorted entry names of a directory on the connected iPhone."""
    async with await create_using_usbmux() as lockdown, AfcService(lockdown) as afc:
        return sorted(await afc.listdir(path))


async def check_phone() -> PhoneStatus:
    """Connect to the iPhone and return its status."""
    async with await create_using_usbmux() as lockdown, AfcService(lockdown) as afc:
        info = await afc.get_device_info()
        try:
            photo_folders = len(await afc.listdir(PHOTOS_DIR))
        except AfcFileNotFoundError:
            photo_folders = 0
        values = lockdown.short_info
        product_type = values.get("ProductType") or "unknown"
        return PhoneStatus(
            name=values.get("DeviceName") or "unknown",
            model=f"{lockdown.display_name or 'iPhone'} ({product_type})",
            ios_version=lockdown.product_version,
            udid=values.get("UniqueDeviceID") or "unknown",
            total_bytes=int(info.get("FSTotalBytes", 0)),
            free_bytes=int(info.get("FSFreeBytes", 0)),
            photo_folders=photo_folders,
        )
