from dataclasses import dataclass, field

import pytest
import pywintypes
from win32com.shell import shellcon

from photocopy import explorer


@dataclass
class FakeItem:
    """Stands in for a Windows shell FolderItem."""

    Name: str
    children: list[FakeItem] | None = None
    size: int | None = None
    item_id: str = ""
    IsFolder: bool = field(init=False)

    def __post_init__(self) -> None:
        self.IsFolder = self.children is not None

    def ExtendedProperty(self, name: str) -> int | None:
        assert name == "System.Size"
        return self.size

    @property
    def Path(self) -> str:
        return "::{20D04FE0}\\\\?\\usb#vid_05ac\\SID-{10001}\\" + (self.item_id or self.Name)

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


class FakeStream:
    """Stands in for an IStream over ``data``; raises ``error`` after the first read."""

    def __init__(self, data: bytes, error: Exception | None = None) -> None:
        self.data = data
        self.error = error
        self.read_sizes: list[int] = []

    def Read(self, size: int) -> bytes:
        if self.error and self.read_sizes:
            raise self.error
        self.read_sizes.append(size)
        chunk, self.data = self.data[:size], self.data[size:]
        return chunk


class FakeShellFolder:
    """Stands in for an IShellFolder.

    Children are keyed by item ID, which is also their name unless ``names`` says otherwise.
    """

    def __init__(
        self,
        children: dict[str, FakeShellFolder | FakeStream],
        names: dict[str, str] | None = None,
    ) -> None:
        self.children = children
        self.names = names or {}

    def EnumObjects(self, hwnd: int, flags: int) -> list[str] | None:
        return list(self.children) or None  # pywin32 returns None for empty folders.

    def GetDisplayNameOf(self, pidl: str, flags: int) -> str:
        if flags & shellcon.SHGDN_FORPARSING:
            return pidl
        return self.names.get(pidl, pidl)

    def BindToObject(self, pidl: str, bc: object, iid: object) -> FakeShellFolder:
        child = self.children[pidl]
        assert isinstance(child, FakeShellFolder)
        return child

    def BindToStorage(self, pidl: str, bc: object, iid: object) -> FakeStream:
        child = self.children[pidl]
        assert isinstance(child, FakeStream)
        return child


def shell_phone(dcim: dict[str, FakeShellFolder | FakeStream]) -> FakeShellFolder:
    """Return a fake This PC folder with an iPhone whose /DCIM holds ``dcim``."""
    storage = FakeShellFolder({"DCIM": FakeShellFolder(dcim)})
    return FakeShellFolder({"Apple iPhone": FakeShellFolder({"Internal Storage": storage})})


def test_reader_reads_in_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    data = bytes(range(256)) * 3000  # 768,000 bytes: two full chunks and a short one.
    stream = FakeStream(data)
    pc = shell_phone({"202612__": FakeShellFolder({"IMG_0001.HEIC": stream})})
    monkeypatch.setattr(explorer, "_this_pc_shell_folder", lambda: pc)
    chunks = list(explorer.PhoneReader().read("/DCIM/202612__/IMG_0001.HEIC"))
    assert b"".join(chunks) == data
    assert set(stream.read_sizes) == {explorer.CHUNK_SIZE}


def test_reader_caches_folders(monkeypatch: pytest.MonkeyPatch) -> None:
    pc = shell_phone(
        {"202612__": FakeShellFolder({"a.HEIC": FakeStream(b"a"), "b.HEIC": FakeStream(b"b")})}
    )
    calls: list[int] = []

    def this_pc() -> FakeShellFolder:
        calls.append(1)
        return pc

    monkeypatch.setattr(explorer, "_this_pc_shell_folder", this_pc)
    reader = explorer.PhoneReader()
    assert b"".join(reader.read("/DCIM/202612__/a.HEIC")) == b"a"
    assert b"".join(reader.read("/DCIM/202612__/b.HEIC")) == b"b"
    assert calls == [1]


@pytest.mark.parametrize("path", ["/DCIM/202612__/nope.HEIC", "/DCIM/nope/IMG_0001.HEIC"])
def test_reader_missing_file(monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    pc = shell_phone({"202612__": FakeShellFolder({})})
    monkeypatch.setattr(explorer, "_this_pc_shell_folder", lambda: pc)
    with pytest.raises(explorer.PhoneReadError, match="not found"):
        list(explorer.PhoneReader().read(path))


def test_reader_device_error(monkeypatch: pytest.MonkeyPatch) -> None:
    error = pywintypes.com_error(
        -2147024866, "The system cannot read from the specified device.", None, None
    )
    stream = FakeStream(b"x" * 600_000, error)
    pc = shell_phone({"202612__": FakeShellFolder({"IMG_0001.MOV": stream})})
    monkeypatch.setattr(explorer, "_this_pc_shell_folder", lambda: pc)
    with pytest.raises(explorer.PhoneReadError, match="cannot read from the specified device"):
        list(explorer.PhoneReader().read("/DCIM/202612__/IMG_0001.MOV"))


def test_reader_no_phone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(explorer, "_this_pc_shell_folder", lambda: FakeShellFolder({}))
    with pytest.raises(explorer.PhoneNotFoundError):
        list(explorer.PhoneReader().read("/DCIM/202612__/IMG_0001.HEIC"))


def test_walk_numbers_duplicate_names(monkeypatch: pytest.MonkeyPatch) -> None:
    pc = phone(
        [
            FakeItem(
                "DCIM",
                [
                    FakeItem(
                        "202612__",
                        [
                            FakeItem("IMG_0001.AAE", size=1569, item_id="{B}"),
                            FakeItem("IMG_0001.HEIC", size=2000, item_id="{C}"),
                            FakeItem("IMG_0001.AAE", size=1510, item_id="{A}"),
                        ],
                    )
                ],
            )
        ]
    )
    monkeypatch.setattr(explorer, "_this_pc", lambda: pc)
    files = list(explorer.walk("/DCIM"))
    assert [(path, entry.size, entry.id) for path, entry in files] == [
        ("/DCIM/202612__/IMG_0001.AAE", 1510, "{A}"),
        ("/DCIM/202612__/IMG_0001 (2).AAE", 1569, "{B}"),
        ("/DCIM/202612__/IMG_0001.HEIC", 2000, "{C}"),
    ]
    assert files[1][1].name == "IMG_0001.AAE"


def test_reader_reads_by_id(monkeypatch: pytest.MonkeyPatch) -> None:
    month = FakeShellFolder(
        {"{A}": FakeStream(b"small"), "{B}": FakeStream(b"larger")},
        names={"{A}": "IMG_0001.AAE", "{B}": "IMG_0001.AAE"},
    )
    monkeypatch.setattr(explorer, "_this_pc_shell_folder", lambda: shell_phone({"202612__": month}))
    reader = explorer.PhoneReader()
    assert b"".join(reader.read("/DCIM/202612__/IMG_0001 (2).AAE", "{B}")) == b"larger"
    assert b"".join(reader.read("/DCIM/202612__/IMG_0001.AAE", "{A}")) == b"small"
    with pytest.raises(explorer.PhoneReadError, match="not found"):
        list(reader.read("/DCIM/202612__/IMG_0001.AAE", "{gone}"))


def test_numbered() -> None:
    assert explorer._numbered("IMG_0001.AAE", 1) == "IMG_0001.AAE"
    assert explorer._numbered("IMG_0001.AAE", 2) == "IMG_0001 (2).AAE"
    assert explorer._numbered("README", 3) == "README (3)"
