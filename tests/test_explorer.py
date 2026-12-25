from dataclasses import dataclass, field

import pytest

from photocopy import explorer


@dataclass
class FakeItem:
    """Stands in for a Windows shell FolderItem."""

    Name: str
    children: list[FakeItem] | None = None
    IsFolder: bool = field(init=False)

    def __post_init__(self) -> None:
        self.IsFolder = self.children is not None

    @property
    def GetFolder(self) -> FakeFolder:
        return FakeFolder(self.children or [])


@dataclass
class FakeFolder:
    """Stands in for a Windows shell Folder."""

    items: list[FakeItem]

    def Items(self) -> list[FakeItem]:
        return self.items


def phone(storage: list[FakeItem]) -> FakeFolder:
    return FakeFolder(
        [
            FakeItem("Windows (C:)", []),
            FakeItem("Apple iPhone", [FakeItem("Internal Storage", storage)]),
        ]
    )


@pytest.fixture
def this_pc(monkeypatch: pytest.MonkeyPatch) -> FakeFolder:
    pc = phone(
        [
            FakeItem(
                "DCIM",
                [
                    FakeItem("202612__", [FakeItem("IMG_0002.HEIC"), FakeItem("IMG_0001.HEIC")]),
                    FakeItem("202611__", []),
                ],
            )
        ]
    )
    monkeypatch.setattr(explorer, "_this_pc", lambda: pc)
    return pc


@pytest.mark.usefixtures("this_pc")
def test_list_root() -> None:
    assert explorer.list_dir("/") == ["DCIM/"]


@pytest.mark.usefixtures("this_pc")
def test_list_dcim() -> None:
    assert explorer.list_dir("/DCIM") == ["202611__/", "202612__/"]


@pytest.mark.usefixtures("this_pc")
def test_list_files_without_leading_slash() -> None:
    assert explorer.list_dir("DCIM/202612__") == ["IMG_0001.HEIC", "IMG_0002.HEIC"]


@pytest.mark.usefixtures("this_pc")
@pytest.mark.parametrize("path", ["/nope", "/DCIM/nope", "/DCIM/202612__/IMG_0001.HEIC"])
def test_missing_path(path: str) -> None:
    with pytest.raises(explorer.PathNotFoundError):
        explorer.list_dir(path)


def test_no_phone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(explorer, "_this_pc", lambda: FakeFolder([FakeItem("Windows (C:)", [])]))
    with pytest.raises(explorer.PhoneNotFoundError):
        explorer.list_dir("/")
