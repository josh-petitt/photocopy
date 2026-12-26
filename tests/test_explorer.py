from dataclasses import dataclass, field

import pytest

from photocopy import explorer


@dataclass
class FakeItem:
    """Stands in for a Windows shell FolderItem."""

    Name: str
    children: list[FakeItem] | None = None
    size: int | None = None
    IsFolder: bool = field(init=False)

    def __post_init__(self) -> None:
        self.IsFolder = self.children is not None

    def ExtendedProperty(self, name: str) -> int | None:
        assert name == "System.Size"
        return self.size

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
                    FakeItem(
                        "202612__",
                        [
                            FakeItem("IMG_0002.HEIC", size=1_672_756),
                            FakeItem("IMG_0001.HEIC", size=1_963_128),
                            FakeItem("IMG_0003.HEIC"),
                        ],
                    ),
                    FakeItem("202611__", []),
                ],
            )
        ]
    )
    monkeypatch.setattr(explorer, "_this_pc", lambda: pc)
    return pc


@pytest.mark.usefixtures("this_pc")
def test_list_root() -> None:
    assert explorer.list_dir("/") == [explorer.Entry("DCIM", True, None)]


@pytest.mark.usefixtures("this_pc")
def test_list_dcim() -> None:
    entries = explorer.list_dir("/DCIM")
    assert [str(entry) for entry in entries] == ["202611__/", "202612__/"]
    assert all(entry.size is None for entry in entries)


@pytest.mark.usefixtures("this_pc")
def test_list_files_with_sizes() -> None:
    assert explorer.list_dir("DCIM/202612__") == [
        explorer.Entry("IMG_0001.HEIC", False, 1_963_128),
        explorer.Entry("IMG_0002.HEIC", False, 1_672_756),
        explorer.Entry("IMG_0003.HEIC", False, None),
    ]


@pytest.mark.usefixtures("this_pc")
@pytest.mark.parametrize("path", ["/nope", "/DCIM/nope", "/DCIM/202612__/IMG_0001.HEIC"])
def test_missing_path(path: str) -> None:
    with pytest.raises(explorer.PathNotFoundError):
        explorer.list_dir(path)


def test_no_phone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(explorer, "_this_pc", lambda: FakeFolder([FakeItem("Windows (C:)", [])]))
    with pytest.raises(explorer.PhoneNotFoundError):
        explorer.list_dir("/")


@pytest.mark.usefixtures("this_pc")
def test_phone_visible() -> None:
    assert explorer.phone_visible()


def test_phone_not_visible(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(explorer, "_this_pc", lambda: FakeFolder([FakeItem("Windows (C:)", [])]))
    assert not explorer.phone_visible()


def test_phone_without_storage_not_visible(monkeypatch: pytest.MonkeyPatch) -> None:
    pc = FakeFolder([FakeItem("Apple iPhone", [])])
    monkeypatch.setattr(explorer, "_this_pc", lambda: pc)
    assert not explorer.phone_visible()


@pytest.mark.usefixtures("this_pc")
def test_walk() -> None:
    assert list(explorer.walk("/DCIM")) == [
        ("/DCIM/202612__/IMG_0001.HEIC", explorer.Entry("IMG_0001.HEIC", False, 1_963_128)),
        ("/DCIM/202612__/IMG_0002.HEIC", explorer.Entry("IMG_0002.HEIC", False, 1_672_756)),
        ("/DCIM/202612__/IMG_0003.HEIC", explorer.Entry("IMG_0003.HEIC", False, None)),
    ]


@pytest.mark.usefixtures("this_pc")
def test_walk_missing_path() -> None:
    with pytest.raises(explorer.PathNotFoundError):
        list(explorer.walk("/nope"))
