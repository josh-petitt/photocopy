from collections.abc import Iterator
from pathlib import Path

import pytest

from photocopy import copier
from photocopy.copier import CopyError, copy_file
from photocopy.explorer import PhoneReader, PhoneReadError


class FakeReader(PhoneReader):
    """Returns ``chunks`` for any path, then raises ``error`` if given."""

    def __init__(self, chunks: list[bytes], error: BaseException | None = None) -> None:
        self.chunks = chunks
        self.error = error
        self.paths: list[str] = []

    def read(self, path: str, item_id: str = "") -> Iterator[bytes]:
        self.paths.append(path)
        yield from self.chunks
        if self.error:
            raise self.error


def partials(folder: Path) -> list[Path]:
    return list(folder.rglob(f"*{copier.PARTIAL_SUFFIX}"))


def test_copy_file(tmp_path: Path) -> None:
    destination = tmp_path / "202612__" / "IMG_0001.HEIC"
    reader = FakeReader([b"abc", b"defg"])
    copy_file(reader, "/DCIM/202612__/IMG_0001.HEIC", destination, 7)
    assert destination.read_bytes() == b"abcdefg"
    assert reader.paths == ["/DCIM/202612__/IMG_0001.HEIC"]
    assert partials(tmp_path) == []


def test_short_read_leaves_no_file(tmp_path: Path) -> None:
    destination = tmp_path / "IMG_0001.HEIC"
    with pytest.raises(CopyError, match="read 3 of 7 bytes"):
        copy_file(FakeReader([b"abc"]), "/DCIM/IMG_0001.HEIC", destination, 7)
    assert not destination.exists()
    assert partials(tmp_path) == []


def test_read_error_keeps_existing_copy(tmp_path: Path) -> None:
    destination = tmp_path / "IMG_0001.HEIC"
    destination.write_bytes(b"old")
    reader = FakeReader([b"abc"], PhoneReadError("The system cannot read from the device."))
    with pytest.raises(PhoneReadError):
        copy_file(reader, "/DCIM/IMG_0001.HEIC", destination, 7)
    assert destination.read_bytes() == b"old"
    assert partials(tmp_path) == []


def test_replaces_incomplete_copy(tmp_path: Path) -> None:
    destination = tmp_path / "IMG_0001.HEIC"
    destination.write_bytes(b"abc")
    copy_file(FakeReader([b"abcdefg"]), "/DCIM/IMG_0001.HEIC", destination, 7)
    assert destination.read_bytes() == b"abcdefg"


def test_interrupt_removes_partial(tmp_path: Path) -> None:
    destination = tmp_path / "IMG_0001.HEIC"
    with pytest.raises(KeyboardInterrupt):
        copy_file(FakeReader([b"abc"], KeyboardInterrupt()), "/DCIM/x", destination, 7)
    assert partials(tmp_path) == []
