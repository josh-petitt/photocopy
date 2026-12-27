import asyncio
import hashlib
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Any

import pytest
from pymobiledevice3.exceptions import AfcException, AfcFileNotFoundError

from photocopy import copier, device
from photocopy.device import PhoneFile

UDID = "00008101-001125D42E81001E"
MODIFIED = datetime(2022, 12, 24, 18, 30, 5, tzinfo=UTC)


class FakeAfc:
    """Stands in for AfcService over ``files`` (real path -> contents)."""

    def __init__(self, files: dict[str, bytes], fail_after: int | None = None) -> None:
        self.files = files
        self.fail_after = fail_after  # Raise on reads after this many bytes.
        self.hashed: dict[str, bytes] = {}  # Contents to hash, if not those in files.
        self.modes: list[str] = []
        self.open_handles: set[int] = set()
        self.positions: dict[int, tuple[str, int]] = {}

    def __call__(self, lockdown: object) -> FakeAfc:
        return self

    async def __aenter__(self) -> FakeAfc:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None

    async def stat(self, path: str) -> dict[str, Any]:
        if path not in self.files:
            raise AfcFileNotFoundError("not found", None)
        return {
            "st_size": len(self.files[path]),
            "st_mtime": MODIFIED.astimezone().replace(tzinfo=None),
        }

    async def listdir(self, path: str) -> list[str]:
        prefix = path.rstrip("/") + "/"
        return sorted({p[len(prefix) :].split("/")[0] for p in self.files if p.startswith(prefix)})

    async def fopen(self, path: str, mode: str = "r") -> int:
        self.modes.append(mode)
        handle = len(self.positions) + 1
        self.positions[handle] = (path, 0)
        self.open_handles.add(handle)
        return handle

    async def fread(self, handle: int, size: int) -> bytes:
        path, position = self.positions[handle]
        if self.fail_after is not None and position >= self.fail_after:
            raise AfcException("Failed to read from the file.", None)
        chunk = self.files[path][position : position + size]
        self.positions[handle] = (path, position + len(chunk))
        return chunk

    async def get_file_hash(self, path: str) -> bytes:
        return hashlib.sha1(self.hashed.get(path, self.files[path])).digest()

    async def fclose(self, handle: int) -> None:
        self.open_handles.discard(handle)


class FakeLockdown:
    udid = UDID

    async def __aenter__(self) -> FakeLockdown:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None


@pytest.fixture
def fake_afc(monkeypatch: pytest.MonkeyPatch) -> FakeAfc:
    afc = FakeAfc(
        {
            "/DCIM/112APPLE/IMG_3859.MOV": b"x" * 10,
            "/DCIM/113APPLE/IMG_3859.MOV": b"y" * 20,
            "/DCIM/113APPLE/IMG_3860.HEIC": b"z",
        }
    )

    async def create_using_usbmux() -> FakeLockdown:
        return FakeLockdown()

    monkeypatch.setattr(device, "create_using_usbmux", create_using_usbmux)
    monkeypatch.setattr(device, "AfcService", afc)
    return afc


@pytest.mark.usefixtures("fake_afc")
def test_locate_real_path() -> None:
    found = asyncio.run(device.locate("/DCIM/113APPLE/IMG_3859.MOV"))
    assert found == [PhoneFile("/DCIM/113APPLE/IMG_3859.MOV", 20)]
    # The phone gives local time; it is kept as UTC.
    assert (found[0].device_id, found[0].modified_at) == (UDID, MODIFIED)


@pytest.mark.usefixtures("fake_afc")
def test_locate_by_name_gives_udid_and_time() -> None:
    found = asyncio.run(device.locate("/DCIM/202212__/IMG_3859.MOV", 20))
    assert [(f.device_id, f.modified_at) for f in found] == [(UDID, MODIFIED)]
    found = asyncio.run(device.locate("/DCIM/202306__/IMG_1167.MOV", 20))  # By size.
    assert [(f.device_id, f.modified_at) for f in found] == [(UDID, MODIFIED)]


@pytest.mark.usefixtures("fake_afc")
def test_locate_explorer_path_by_name() -> None:
    found = asyncio.run(device.locate("/DCIM/202212__/IMG_3859.MOV"))
    assert found == [
        PhoneFile("/DCIM/112APPLE/IMG_3859.MOV", 10),
        PhoneFile("/DCIM/113APPLE/IMG_3859.MOV", 20),
    ]


@pytest.mark.usefixtures("fake_afc")
def test_locate_explorer_path_by_name_and_size() -> None:
    found = asyncio.run(device.locate("/DCIM/202212__/IMG_3859.MOV", 20))
    assert found == [PhoneFile("/DCIM/113APPLE/IMG_3859.MOV", 20)]
    assert asyncio.run(device.locate("/DCIM/202212__/IMG_9999.MOV")) == []


def test_copy_file(fake_afc: FakeAfc, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(device, "CHUNK_SIZE", 3)  # Several reads.
    destination = tmp_path / "202212__" / "IMG_3859.MOV"
    asyncio.run(device.copy_file(PhoneFile("/DCIM/113APPLE/IMG_3859.MOV", 20), destination))
    assert destination.read_bytes() == b"y" * 20
    assert fake_afc.modes == ["r"]  # Opened read-only.
    assert fake_afc.open_handles == set()


def test_copy_file_read_error(
    fake_afc: FakeAfc, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(device, "CHUNK_SIZE", 4)
    fake_afc.fail_after = 8
    destination = tmp_path / "IMG_3859.MOV"
    with pytest.raises(AfcException):
        asyncio.run(device.copy_file(PhoneFile("/DCIM/113APPLE/IMG_3859.MOV", 20), destination))
    assert not destination.exists()
    assert list(tmp_path.glob(f"*{copier.PARTIAL_SUFFIX}")) == []
    assert fake_afc.open_handles == set()


@pytest.mark.usefixtures("fake_afc")
def test_copy_file_short_read(tmp_path: Path) -> None:
    destination = tmp_path / "IMG_3859.MOV"
    with pytest.raises(copier.CopyError, match="read 20 of 25 bytes"):
        asyncio.run(device.copy_file(PhoneFile("/DCIM/113APPLE/IMG_3859.MOV", 25), destination))
    assert not destination.exists()


@pytest.mark.usefixtures("fake_afc")
def test_locate_falls_back_to_size() -> None:
    # File Explorer shows the original name; the iPhone stores it as IMG_3859.MOV.
    found = asyncio.run(device.locate("/DCIM/202306__/IMG_1167.MOV", 20))
    assert found == [PhoneFile("/DCIM/113APPLE/IMG_3859.MOV", 20)]


@pytest.mark.usefixtures("fake_afc")
def test_locate_size_fallback_needs_size_and_a_match() -> None:
    assert asyncio.run(device.locate("/DCIM/202306__/IMG_1167.MOV")) == []
    assert asyncio.run(device.locate("/DCIM/202306__/IMG_1167.MOV", 999)) == []


@pytest.mark.usefixtures("fake_afc")
def test_locate_prefers_name_over_size() -> None:
    # IMG_3860.HEIC is 1 byte; a name match is used even if another file has the size.
    found = asyncio.run(device.locate("/DCIM/202212__/IMG_3859.MOV", 10))
    assert found == [PhoneFile("/DCIM/112APPLE/IMG_3859.MOV", 10)]


@pytest.mark.usefixtures("fake_afc")
def test_session_photo_files() -> None:
    async def photo_files() -> tuple[str, list[PhoneFile]]:
        async with device.PhoneSession() as session:
            return session.udid, await session.photo_files()

    udid, files = asyncio.run(photo_files())
    assert udid == UDID
    assert files == [
        PhoneFile("/DCIM/112APPLE/IMG_3859.MOV", 10),
        PhoneFile("/DCIM/113APPLE/IMG_3859.MOV", 20),
        PhoneFile("/DCIM/113APPLE/IMG_3860.HEIC", 1),
    ]
    assert {(f.device_id, f.modified_at) for f in files} == {(UDID, MODIFIED)}


def test_session_copies_several_files(fake_afc: FakeAfc, tmp_path: Path) -> None:
    async def copy_two() -> None:
        async with device.PhoneSession() as session:
            await session.copy_file(PhoneFile("/DCIM/112APPLE/IMG_3859.MOV", 10), tmp_path / "a")
            await session.copy_file(PhoneFile("/DCIM/113APPLE/IMG_3860.HEIC", 1), tmp_path / "b")

    asyncio.run(copy_two())
    assert (tmp_path / "a").read_bytes() == b"x" * 10
    assert (tmp_path / "b").read_bytes() == b"z"
    assert fake_afc.modes == ["r", "r"]
    assert fake_afc.open_handles == set()


@pytest.mark.usefixtures("fake_afc")
def test_copy_file_returns_hashes(tmp_path: Path) -> None:
    source = PhoneFile("/DCIM/112APPLE/IMG_3859.MOV", 10)
    hashes = asyncio.run(device.copy_file(source, tmp_path / "a"))
    sha1 = hashlib.sha1(b"x" * 10).hexdigest()
    assert hashes == device.CopyHashes(phone=sha1, copy=sha1)


def test_corrupted_copy_is_not_kept(fake_afc: FakeAfc, tmp_path: Path) -> None:
    source = PhoneFile("/DCIM/112APPLE/IMG_3859.MOV", 10)
    fake_afc.hashed[source.path] = b"x" * 9 + b"y"  # The same size as what is read.
    (tmp_path / "a").write_bytes(b"old")
    with pytest.raises(copier.CopyError, match="the copy is corrupted"):
        asyncio.run(device.copy_file(source, tmp_path / "a"))
    assert [p.name for p in tmp_path.iterdir()] == ["a"]  # No .partial file.
    assert (tmp_path / "a").read_bytes() == b"old"
    assert fake_afc.open_handles == set()


def test_session_needs_connecting() -> None:
    with pytest.raises(RuntimeError, match="not connected"):
        _ = device.PhoneSession().afc


INDEX = device.PhoneIndex(
    [
        PhoneFile("/DCIM/112APPLE/IMG_3859.MOV", 10),
        PhoneFile("/DCIM/113APPLE/IMG_3859.MOV", 20),
        PhoneFile("/DCIM/113APPLE/IMG_3860.HEIC", 1),
        PhoneFile("/DCIM/113APPLE/IMG_3861.AAE", 1),
    ]
)


def test_index_finds_by_name_and_size() -> None:
    assert INDEX.find("IMG_3859.MOV", 20) == [PhoneFile("/DCIM/113APPLE/IMG_3859.MOV", 20)]
    assert len(INDEX.find("IMG_3859.MOV", None)) == 2  # Size unknown: every file of the name.
    assert INDEX.find("IMG_9999.MOV", None) == []


def test_index_falls_back_to_size() -> None:
    assert INDEX.find("IMG_1167.MOV", 20) == [PhoneFile("/DCIM/113APPLE/IMG_3859.MOV", 20)]
    assert len(INDEX.find("IMG_1167.AAE", 1)) == 2  # Ambiguous; the caller decides.
    assert INDEX.find("IMG_1167.MOV", 999) == []


EDITS = "/PhotoData/Mutations/DCIM/113APPLE/IMG_3860/Adjustments"


def test_shown_name() -> None:
    assert device.shown_name("/DCIM/113APPLE/IMG_3860.AAE") == "IMG_3860.AAE"
    assert device.shown_name(f"{EDITS}/Adjustments.plist") == "IMG_3860.AAE"
    assert device.shown_name(f"{EDITS}/FullSizeRender.heic") == "IMG_E3860.HEIC"


def test_photo_files_includes_edits(fake_afc: FakeAfc) -> None:
    fake_afc.files |= {
        "/DCIM/113APPLE/IMG_3860.AAE": b"a" * 4,
        f"{EDITS}/Adjustments.plist": b"b" * 5,
        f"{EDITS}/FullSizeRender.heic": b"c" * 6,
        f"{EDITS}/PenultimateFullSizeRender.heic": b"d" * 7,  # Not shown in File Explorer.
    }

    async def photo_files() -> list[PhoneFile]:
        async with device.PhoneSession() as session:
            return await session.photo_files()

    files = asyncio.run(photo_files())
    assert files[-2:] == [
        PhoneFile(f"{EDITS}/Adjustments.plist", 5),
        PhoneFile(f"{EDITS}/FullSizeRender.heic", 6),
    ]
    assert len(files) == 6
    index = device.PhoneIndex(files)
    assert index.find("IMG_3860.AAE", 4) == [PhoneFile("/DCIM/113APPLE/IMG_3860.AAE", 4)]
    assert index.find("IMG_3860.AAE", 5) == [PhoneFile(f"{EDITS}/Adjustments.plist", 5)]
    assert index.find("IMG_E3860.HEIC", 6) == [PhoneFile(f"{EDITS}/FullSizeRender.heic", 6)]
