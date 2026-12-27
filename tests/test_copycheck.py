from pathlib import Path

import pytest

from photocopy import explorer
from photocopy.copycheck import (
    CopyState,
    CopyStatus,
    DirState,
    DirStatus,
    check_copy,
    check_dirs,
    destination_for,
    photos_destination,
    select_with_aae,
)

DEST = Path("dest")


@pytest.mark.parametrize(
    ("source", "source_root", "expected"),
    [
        ("/DCIM/202612__/IMG_0001.HEIC", "/DCIM", DEST / "202612__" / "IMG_0001.HEIC"),
        ("/DCIM/202612__/IMG_0001.HEIC", "/DCIM/202612__", DEST / "IMG_0001.HEIC"),
        ("/DCIM/202612__/IMG_0001.HEIC", "DCIM/202612__", DEST / "IMG_0001.HEIC"),
        ("/DCIM/202612__/IMG_0001.HEIC", "/", DEST / "DCIM" / "202612__" / "IMG_0001.HEIC"),
        ("/Other/a/file.txt", "/Other", DEST / "a" / "file.txt"),
    ],
)
def test_destination_for(source: str, source_root: str, expected: Path) -> None:
    assert destination_for(source, source_root, DEST) == expected


@pytest.mark.parametrize(
    ("source_root", "expected"),
    [
        ("/DCIM", DEST),
        ("/DCIM/202612__", DEST / "202612__"),
        ("DCIM/202612__/", DEST / "202612__"),
        ("/", None),
        ("/Other", None),
        ("/DCIMX", None),
    ],
)
def test_photos_destination(source_root: str, expected: Path | None) -> None:
    assert photos_destination(DEST, source_root) == expected


@pytest.mark.parametrize(
    ("source_size", "destination_size", "state"),
    [
        (100, 100, CopyState.COPIED),
        (100, None, CopyState.MISSING),
        (None, None, CopyState.MISSING),
        (100, 40, CopyState.SIZE_DIFFERS),
        (100, 150, CopyState.SIZE_DIFFERS),
        (None, 100, CopyState.UNKNOWN),
    ],
)
def test_state(source_size: int | None, destination_size: int | None, state: CopyState) -> None:
    assert CopyStatus("/DCIM/a", DEST / "a", source_size, destination_size).state is state


def test_check_copy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    month = tmp_path / "202612__"
    month.mkdir()
    (month / "IMG_0001.HEIC").write_bytes(b"x" * 10)
    (month / "IMG_0002.MOV").write_bytes(b"x" * 4)

    def fake_walk(path: str) -> list[tuple[str, explorer.Entry]]:
        assert path == "/DCIM"
        return [
            ("/DCIM/202612__/IMG_0001.HEIC", explorer.Entry("IMG_0001.HEIC", False, 10)),
            ("/DCIM/202612__/IMG_0002.MOV", explorer.Entry("IMG_0002.MOV", False, 20)),
            ("/DCIM/202612__/IMG_0003.HEIC", explorer.Entry("IMG_0003.HEIC", False, 5)),
        ]

    monkeypatch.setattr(explorer, "walk", fake_walk)
    statuses = list(check_copy("/DCIM", tmp_path))
    assert [s.state for s in statuses] == [
        CopyState.COPIED,
        CopyState.SIZE_DIFFERS,
        CopyState.MISSING,
    ]
    assert statuses[1] == CopyStatus("/DCIM/202612__/IMG_0002.MOV", month / "IMG_0002.MOV", 20, 4)


@pytest.mark.parametrize(
    ("source_files", "destination_files", "state"),
    [
        (10, None, DirState.MISSING),
        (10, 4, DirState.PARTIAL),
        (10, 10, DirState.COPIED),
        (10, 12, DirState.COPIED),
        (0, 0, DirState.COPIED),
    ],
)
def test_dir_state(source_files: int, destination_files: int | None, state: DirState) -> None:
    assert DirStatus("202612__", source_files, destination_files).state is state


def test_check_dirs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "202611__").mkdir()
    (tmp_path / "202611__" / "a.HEIC").write_bytes(b"x")
    (tmp_path / "202611__" / "b.HEIC").write_bytes(b"x")
    (tmp_path / "202612__").mkdir()
    (tmp_path / "202612__" / "a.HEIC").write_bytes(b"x")
    (tmp_path / "202612__" / "sub").mkdir()  # Folders are not counted as files.

    phone = {
        "/DCIM": [
            explorer.Entry("202610__", True, None),
            explorer.Entry("202611__", True, None),
            explorer.Entry("202612__", True, None),
            explorer.Entry("stray.txt", False, 1),
        ],
        "/DCIM/202610__": [explorer.Entry("a.HEIC", False, 1)],
        "/DCIM/202611__": [explorer.Entry("a.HEIC", False, 1), explorer.Entry("b.HEIC", False, 1)],
        "/DCIM/202612__": [
            explorer.Entry("a.HEIC", False, 1),
            explorer.Entry("b.HEIC", False, 1),
            explorer.Entry("c.HEIC", False, 1),
            explorer.Entry("Edits", True, None),
        ],
    }
    monkeypatch.setattr(explorer, "list_dir", lambda path: phone[path])
    assert list(check_dirs(tmp_path)) == [
        DirStatus("202610__", 1, None),
        DirStatus("202611__", 2, 2),
        DirStatus("202612__", 3, 1),
    ]


def status(source: str) -> CopyStatus:
    return CopyStatus(source, DEST / source.rsplit("/", 1)[1], 1, None)


def test_select_with_aae() -> None:
    statuses = [
        status("/DCIM/202612__/IMG_0001.AAE"),
        status("/DCIM/202612__/IMG_0001 (2).AAE"),
        status("/DCIM/202612__/IMG_0001.HEIC"),
        status("/DCIM/202612__/IMG_0001.MOV"),  # Live Photo video: a movie, not a picture.
        status("/DCIM/202612__/IMG_0002.MOV"),
        status("/DCIM/202612__/IMG_0002.AAE"),  # Belongs to a movie only.
        status("/DCIM/202612__/IMG_0003.png"),
        status("/DCIM/202611__/IMG_0001.AAE"),  # Same name, but a different folder.
        status("/DCIM/202612__/IMG_0004.JPEG"),
    ]
    selected = select_with_aae(statuses, (".HEIC", ".JPG", ".PNG"))
    assert [s.source for s in selected] == [
        "/DCIM/202612__/IMG_0001.AAE",
        "/DCIM/202612__/IMG_0001 (2).AAE",
        "/DCIM/202612__/IMG_0001.HEIC",
        "/DCIM/202612__/IMG_0003.png",
    ]


@pytest.mark.parametrize(
    ("copies", "expected"),
    [
        ({}, ["a.AAE", "a (2).AAE"]),
        ({"a.AAE": 10}, ["a.AAE", "a (2).AAE"]),
        ({"a.AAE": 10, "a (17).AAE": 20}, ["a.AAE", "a (17).AAE"]),  # Copied by File Explorer.
        ({"a.AAE": 20, "a (1).AAE": 10}, ["a (1).AAE", "a.AAE"]),
        ({"a.AAE": 20}, ["a (2).AAE", "a.AAE"]),  # Does not replace the other file's copy.
        ({"a.AAE": 20, "a (2).AAE": 5}, ["a (3).AAE", "a.AAE"]),
        ({"a.AAE": 10, "a (17).AAE": 5}, ["a.AAE", "a (2).AAE"]),  # Another size.
    ],
)
def test_check_copy_duplicate_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, copies: dict[str, int], expected: list[str]
) -> None:
    files = [
        ("/DCIM/202612__/a.AAE", explorer.Entry("a.AAE", False, 10)),
        ("/DCIM/202612__/a (2).AAE", explorer.Entry("a.AAE", False, 20)),
    ]
    monkeypatch.setattr(explorer, "walk", lambda path: iter(files))
    for name, size in copies.items():
        (tmp_path / name).write_bytes(b"x" * size)
    statuses = list(check_copy("/DCIM/202612__", tmp_path))
    assert [s.destination.name for s in statuses] == expected
    assert [s.destination_size for s in statuses] == [copies.get(name) for name in expected]
