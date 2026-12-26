import logging
from pathlib import Path

import pytest
from pymobiledevice3.exceptions import (
    ConnectionFailedToUsbmuxdError,
    NoDeviceConnectedError,
    PairingDialogResponsePendingError,
    PasswordRequiredError,
    UserDeniedPairingError,
)
from typer.testing import CliRunner

import photocopy
from photocopy import copycheck, device, explorer, services, usb
from photocopy.__main__ import CliFormatter, app, format_bytes

runner = CliRunner()


@pytest.fixture(autouse=True)
def capture_info(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="photocopy")


@pytest.fixture(autouse=True)
def wpd_running(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(services, "service_state", lambda name: "Running")


@pytest.fixture(autouse=True)
def phone_in_explorer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(explorer, "phone_visible", lambda: True)


def test_version() -> None:
    assert photocopy.__version__ == "0.1.0"


def test_no_args_shows_help() -> None:
    result = runner.invoke(app, [])
    assert "--list-iphone" in result.output


def test_help() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "--list-iphone" in result.output


def test_list(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_list_dir(path: str) -> list[explorer.Entry]:
        assert path == "/DCIM/202612__"
        return [
            explorer.Entry("Edits", True, None),
            explorer.Entry("IMG_0001.HEIC", False, 1_963_128),
            explorer.Entry("IMG_0002.MOV", False, 512),
        ]

    monkeypatch.setattr(explorer, "list_dir", fake_list_dir)
    result = runner.invoke(app, ["--list-iphone", "/DCIM/202612__"])
    assert result.exit_code == 0
    assert caplog.messages == [
        "            Edits/",
        "    2.0 MB  IMG_0001.HEIC",
        "   512.0 B  IMG_0002.MOV",
    ]


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (explorer.PhoneNotFoundError(), "No iPhone found"),
        (explorer.PathNotFoundError("/nope"), "No such directory on iPhone: /nope"),
    ],
)
def test_list_errors(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    message: str,
) -> None:
    def fake_list_dir(path: str) -> list[explorer.Entry]:
        raise error

    monkeypatch.setattr(explorer, "list_dir", fake_list_dir)
    result = runner.invoke(app, ["--list-iphone", "/nope"])
    assert result.exit_code == 1
    assert message in caplog.text


def test_init_db(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["--init-db"])
    assert result.exit_code == 0
    assert "Initialized database" in caplog.text
    assert (tmp_path / "photocopy.db").exists()


STATUS = device.PhoneStatus(
    name="Test iPhone",
    model="iPhone 15 Pro (iPhone16,1)",
    ios_version="18.2",
    udid="00008110-000A1B2C3D4E5F60",
    total_bytes=128_000_000_000,
    free_bytes=45_200_000_000,
    photo_folders=3,
)


def test_check_phone(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_check_phone() -> device.PhoneStatus:
        return STATUS

    monkeypatch.setattr(device, "check_phone", fake_check_phone)
    result = runner.invoke(app, ["--check-phone"])
    assert result.exit_code == 0
    assert "WPDBusEnum) is running" in caplog.text
    assert r"iPhone found in File Explorer (This PC\Apple iPhone\Internal Storage)" in caplog.text
    assert "iPhone connected" in caplog.text
    assert "Test iPhone" in caplog.text
    assert "iPhone 15 Pro (iPhone16,1)" in caplog.text
    assert "18.2" in caplog.text
    assert "45.2 GB free of 128.0 GB" in caplog.text
    assert "3 folders in /DCIM" in caplog.text


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (ConnectionFailedToUsbmuxdError(), "Could not reach Apple Mobile Device Service"),
        (NoDeviceConnectedError(), "No iPhone found"),
        (PasswordRequiredError(), "iPhone is locked"),
        (PairingDialogResponsePendingError(), "Tap Trust"),
        (UserDeniedPairingError(), "not trusted"),
    ],
)
def test_check_phone_errors(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    message: str,
) -> None:
    async def fake_check_phone() -> device.PhoneStatus:
        raise error

    monkeypatch.setattr(device, "check_phone", fake_check_phone)
    result = runner.invoke(app, ["--check-phone"])
    assert result.exit_code == 1
    assert message in caplog.text
    assert caplog.records[-1].levelno == logging.ERROR


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        (512, "512.0 B"),
        (1_500, "1.5 KB"),
        (45_200_000_000, "45.2 GB"),
        (2_000_000_000_000, "2.0 TB"),
    ],
)
def test_format_bytes(size: int, expected: str) -> None:
    assert format_bytes(size) == expected


def fake_usb(monkeypatch: pytest.MonkeyPatch, devices: list[usb.UsbDevice]) -> None:
    monkeypatch.setattr(usb, "list_usb_devices", lambda: devices)


def test_check_usb_finds_iphone(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_usb(
        monkeypatch,
        [
            usb.UsbDevice(
                "Apple Mobile Device USB Composite Device",
                r"USB\VID_05AC&PID_12A8\00008101001125D42E81001E",
                0,
            ),
            usb.UsbDevice("USB Root Hub (USB 3.0)", r"USB\ROOT_HUB30\5&25366ABC&0&0", 0),
        ],
    )
    result = runner.invoke(app, ["--check-usb"])
    assert result.exit_code == 0
    assert "Apple Mobile Device USB Composite Device [OK]" in caplog.text
    assert "Serial: 00008101001125D42E81001E" in caplog.text
    assert "No failed USB devices (2 checked)." in caplog.text


def test_check_usb_reports_failed_devices(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_usb(
        monkeypatch,
        [
            usb.UsbDevice("Apple iPhone", r"USB\VID_05AC&PID_12A8&MI_00\6&1&2&0000", 0),
            usb.UsbDevice("Unknown USB Device", r"USB\VID_0000&PID_0002\5&1&0&3", 43),
        ],
    )
    result = runner.invoke(app, ["--check-usb"])
    assert result.exit_code == 0
    assert ("photocopy", logging.ERROR, "Failed USB devices:") in caplog.record_tuples
    assert "Unknown USB Device (code 43)" in caplog.text


@pytest.mark.parametrize(
    "devices",
    [
        [],
        [usb.UsbDevice("Apple iPhone", r"USB\VID_05AC&PID_12A8&MI_00\6&1&2&0000", 10)],
    ],
)
def test_check_usb_without_working_iphone(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, devices: list[usb.UsbDevice]
) -> None:
    fake_usb(monkeypatch, devices)
    result = runner.invoke(app, ["--check-usb"])
    assert result.exit_code == 1
    assert "No working iPhone on USB" in caplog.text
    assert caplog.records[-1].levelno == logging.ERROR


@pytest.mark.parametrize(
    ("state", "message"),
    [
        ("Stopped", "WPDBusEnum) is stopped. Start it"),
        (None, "WPDBusEnum) is not installed"),
    ],
)
def test_check_phone_wpd_not_running(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    state: str | None,
    message: str,
) -> None:
    async def fake_check_phone() -> device.PhoneStatus:
        raise AssertionError("phone should not be checked")

    monkeypatch.setattr(services, "service_state", lambda name: state)
    monkeypatch.setattr(device, "check_phone", fake_check_phone)
    result = runner.invoke(app, ["--check-phone"])
    assert result.exit_code == 1
    assert message in caplog.text
    assert caplog.records[-1].levelno == logging.ERROR


@pytest.mark.parametrize(
    ("level", "expected"),
    [(logging.INFO, "hello"), (logging.ERROR, "ERROR: hello"), (logging.WARNING, "WARNING: hello")],
)
def test_cli_formatter(level: int, expected: str) -> None:
    record = logging.LogRecord("photocopy", level, __file__, 1, "hello", None, None)
    assert CliFormatter().format(record) == expected


def test_check_phone_not_in_explorer(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_check_phone() -> device.PhoneStatus:
        raise AssertionError("phone should not be checked")

    monkeypatch.setattr(explorer, "phone_visible", lambda: False)
    monkeypatch.setattr(device, "check_phone", fake_check_phone)
    result = runner.invoke(app, ["--check-phone"])
    assert result.exit_code == 1
    assert "iPhone not found in File Explorer" in caplog.text
    assert caplog.records[-1].levelno == logging.ERROR


def test_list_defaults_to_dcim(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_list_dir(path: str) -> list[explorer.Entry]:
        assert path == "/DCIM"
        return [explorer.Entry("202612__", True, None)]

    monkeypatch.setattr(explorer, "list_dir", fake_list_dir)
    result = runner.invoke(app, ["--list-iphone"])
    assert result.exit_code == 0
    assert [m.strip() for m in caplog.messages] == ["202612__/"]


def test_list_default_before_another_option(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(explorer, "list_dir", lambda path: [explorer.Entry(path, True, None)])
    result = runner.invoke(app, ["--list-iphone", "--init-db"])
    assert result.exit_code == 0
    assert "/DCIM/" in [m.strip() for m in caplog.messages]
    assert (tmp_path / "photocopy.db").exists()


def test_dir_without_list_is_rejected() -> None:
    result = runner.invoke(app, ["/DCIM"])
    assert result.exit_code == 2
    assert "DIR can only be used with --list-iphone" in result.output


def test_settings_defaults(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["--settings"])
    assert result.exit_code == 0
    assert "(not found, using defaults)" in caplog.text
    assert "destination:    (not set)" in caplog.text
    assert "database:       photocopy.db" in caplog.text
    assert "small_file_mb:  100" in caplog.text


def test_settings_from_file(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "settings.json").write_text('{"destination": "photos", "database": "my.db"}')
    result = runner.invoke(app, ["--settings"])
    assert result.exit_code == 0
    assert f"Settings file: {tmp_path / 'settings.json'}" in caplog.messages
    assert "destination:    photos" in caplog.text
    assert "database:       my.db" in caplog.text


def test_settings_invalid(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "settings.json").write_text('{"destintion": "photos"}')
    result = runner.invoke(app, ["--settings"])
    assert result.exit_code == 1
    assert "destintion: Extra inputs are not permitted" in caplog.text
    assert caplog.records[-1].levelno == logging.ERROR


def test_init_db_uses_database_setting(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "settings.json").write_text('{"database": "data/photos.db"}')
    result = runner.invoke(app, ["--init-db"])
    assert result.exit_code == 0
    assert (tmp_path / "data" / "photos.db").exists()
    assert not (tmp_path / "photocopy.db").exists()
    assert f"Initialized database: {tmp_path / 'data' / 'photos.db'}" in caplog.messages


def test_init_db_invalid_settings(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "settings.json").write_text("{not json")
    result = runner.invoke(app, ["--init-db"])
    assert result.exit_code == 1
    assert "Invalid settings" in caplog.text
    assert not (tmp_path / "photocopy.db").exists()


def test_init_db_missing_folder(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "settings.json").write_text('{"database": "missing/photos.db"}')
    result = runner.invoke(app, ["--init-db"])
    assert result.exit_code == 1
    assert "Could not create database" in caplog.text
    assert caplog.records[-1].levelno == logging.ERROR


def test_list_small(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "settings.json").write_text('{"small_file_mb": 10}')

    def fake_walk(path: str) -> list[tuple[str, explorer.Entry]]:
        assert path == "/DCIM"
        return [
            ("/DCIM/202612__/IMG_0001.HEIC", explorer.Entry("IMG_0001.HEIC", False, 2_000_000)),
            ("/DCIM/202612__/IMG_0002.MOV", explorer.Entry("IMG_0002.MOV", False, 250_000_000)),
            ("/DCIM/202612__/IMG_0003.HEIC", explorer.Entry("IMG_0003.HEIC", False, 9_999_999)),
            ("/DCIM/202612__/IMG_0004.MOV", explorer.Entry("IMG_0004.MOV", False, 10_000_000)),
            ("/DCIM/202612__/IMG_0005.HEIC", explorer.Entry("IMG_0005.HEIC", False, None)),
        ]

    monkeypatch.setattr(explorer, "walk", fake_walk)
    result = runner.invoke(app, ["--list-iphone-small"])
    assert result.exit_code == 0
    assert caplog.messages == [
        "    2.0 MB  /DCIM/202612__/IMG_0001.HEIC",
        "   10.0 MB  /DCIM/202612__/IMG_0003.HEIC",
        "2 files under 10.0 MB (12.0 MB total), 2 larger, 1 with unknown size",
    ]


def test_list_small_dir(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def fake_walk(path: str) -> list[tuple[str, explorer.Entry]]:
        seen.append(path)
        return []

    monkeypatch.setattr(explorer, "walk", fake_walk)
    result = runner.invoke(app, ["--list-iphone-small", "/DCIM/202612__"])
    assert result.exit_code == 0
    assert seen == ["/DCIM/202612__"]
    assert caplog.messages[-1].startswith("0 files under 100.0 MB")


def test_list_small_missing_dir(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_walk(path: str) -> list[tuple[str, explorer.Entry]]:
        raise explorer.PathNotFoundError(path)

    monkeypatch.setattr(explorer, "walk", fake_walk)
    result = runner.invoke(app, ["--list-iphone-small", "/nope"])
    assert result.exit_code == 1
    assert "No such directory on iPhone: /nope" in caplog.text
    assert caplog.records[-1].levelno == logging.ERROR


def test_list_large(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "settings.json").write_text('{"small_file_mb": 10}')

    def fake_walk(path: str) -> list[tuple[str, explorer.Entry]]:
        assert path == "/DCIM"
        return [
            ("/DCIM/202612__/IMG_0001.HEIC", explorer.Entry("IMG_0001.HEIC", False, 2_000_000)),
            ("/DCIM/202612__/IMG_0002.MOV", explorer.Entry("IMG_0002.MOV", False, 250_000_000)),
            ("/DCIM/202612__/IMG_0003.HEIC", explorer.Entry("IMG_0003.HEIC", False, 9_999_999)),
            ("/DCIM/202612__/IMG_0004.MOV", explorer.Entry("IMG_0004.MOV", False, 10_000_000)),
            ("/DCIM/202612__/IMG_0005.HEIC", explorer.Entry("IMG_0005.HEIC", False, None)),
        ]

    monkeypatch.setattr(explorer, "walk", fake_walk)
    result = runner.invoke(app, ["--list-iphone-large"])
    assert result.exit_code == 0
    assert caplog.messages == [
        "  250.0 MB  /DCIM/202612__/IMG_0002.MOV",
        "   10.0 MB  /DCIM/202612__/IMG_0004.MOV",
        "2 files of 10.0 MB or more (260.0 MB total), 2 smaller, 1 with unknown size",
    ]


def test_list_large_dir(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def fake_walk(path: str) -> list[tuple[str, explorer.Entry]]:
        seen.append(path)
        return []

    monkeypatch.setattr(explorer, "walk", fake_walk)
    result = runner.invoke(app, ["--list-iphone-large", "/DCIM/202303__"])
    assert result.exit_code == 0
    assert seen == ["/DCIM/202303__"]
    assert caplog.messages[-1].startswith("0 files of 100.0 MB or more")


@pytest.mark.parametrize("option", ["--list", "--list-small", "--list-large"])
def test_old_list_options_removed(option: str) -> None:
    result = runner.invoke(app, [option])
    assert result.exit_code == 2
    assert "No such option" in result.output


def fake_phone_files(monkeypatch: pytest.MonkeyPatch, files: dict[str, int | None]) -> list[str]:
    """Make explorer.walk return ``files`` (path -> size); return the paths walked."""
    walked: list[str] = []

    def fake_walk(path: str) -> list[tuple[str, explorer.Entry]]:
        walked.append(path)
        return [(p, explorer.Entry(p.rsplit("/", 1)[1], False, s)) for p, s in files.items()]

    monkeypatch.setattr(explorer, "walk", fake_walk)
    return walked


def test_check_copy(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dest = tmp_path / "dest"
    (dest / "202612__").mkdir(parents=True)
    (dest / "202612__" / "IMG_0001.HEIC").write_bytes(b"x" * 2_000)
    (dest / "202612__" / "IMG_0002.MOV").write_bytes(b"x" * 1_000)
    walked = fake_phone_files(
        monkeypatch,
        {
            "/DCIM/202612__/IMG_0001.HEIC": 2_000,
            "/DCIM/202612__/IMG_0002.MOV": 5_000,
            "/DCIM/202612__/IMG_0003.HEIC": 3_000,
            "/DCIM/202612__/IMG_0004.HEIC": None,
        },
    )
    result = runner.invoke(app, ["--check-copy", "/DCIM", str(dest)])
    assert result.exit_code == 0
    assert walked == ["/DCIM"]
    assert caplog.messages == [
        "    5.0 KB  /DCIM/202612__/IMG_0002.MOV (size differs: 1.0 KB in destination)",
        "    3.0 KB  /DCIM/202612__/IMG_0003.HEIC (missing)",
        "            /DCIM/202612__/IMG_0004.HEIC (missing)",
        "1 copied, 2 missing, 1 size differs, 0 unknown (8.0 KB to copy)",
    ]
    assert caplog.records[0].levelno == logging.ERROR
    assert caplog.records[1].levelno == logging.INFO


def test_check_copy_uses_settings(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "photos").mkdir()
    (tmp_path / "settings.json").write_text('{"destination": "photos"}')
    walked = fake_phone_files(monkeypatch, {})
    result = runner.invoke(app, ["--check-copy"])
    assert result.exit_code == 0
    assert walked == ["/DCIM"]
    assert caplog.messages[-1] == "0 copied, 0 missing, 0 size differs, 0 unknown (0.0 B to copy)"


def test_check_copy_no_destination(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["--check-copy"])
    assert result.exit_code == 1
    assert "No destination folder" in caplog.text
    assert caplog.records[-1].levelno == logging.ERROR


def test_check_copy_destination_not_found(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    walked = fake_phone_files(monkeypatch, {})
    result = runner.invoke(app, ["--check-copy", "/DCIM", str(tmp_path / "nope")])
    assert result.exit_code == 1
    assert walked == []
    assert f"Destination folder not found: {tmp_path / 'nope'}" in caplog.text


def test_dest_without_check_copy_is_rejected() -> None:
    result = runner.invoke(app, ["--list-iphone", "/DCIM", "somewhere"])
    assert result.exit_code == 2
    assert "DEST can only be used with --check-copy" in result.output


def test_check_dirs(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[Path] = []

    def fake_check_dirs(root: Path) -> list[copycheck.DirStatus]:
        seen.append(root)
        return [
            copycheck.DirStatus("202610__", 109, None),
            copycheck.DirStatus("202611__", 50, 50),
            copycheck.DirStatus("202612__", 120, 40),
        ]

    monkeypatch.setattr(copycheck, "check_dirs", fake_check_dirs)
    result = runner.invoke(app, ["--check-dirs", str(tmp_path)])
    assert result.exit_code == 0
    assert seen == [tmp_path]
    assert caplog.messages == [
        "   109 files  202610__ (missing)",
        "   120 files  202612__ (partial: 40 in destination)",
        "1 copied, 1 missing, 1 partial",
    ]


def test_check_dirs_uses_settings(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "photos").mkdir()
    (tmp_path / "settings.json").write_text('{"destination": "photos"}')
    seen: list[Path] = []
    monkeypatch.setattr(copycheck, "check_dirs", lambda root: seen.append(root) or [])
    result = runner.invoke(app, ["--check-dirs"])
    assert result.exit_code == 0
    assert seen == [Path("photos")]
    assert caplog.messages == ["0 copied, 0 missing, 0 partial"]


@pytest.mark.parametrize("args", [["--check-dirs"], ["--check-dirs", "nope"]])
def test_check_dirs_bad_destination(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    args: list[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, args)
    assert result.exit_code == 1
    assert "No destination folder" in caplog.text or "Destination folder not found" in caplog.text
    assert caplog.records[-1].levelno == logging.ERROR


def test_check_dirs_no_phone(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fake_check_dirs(root: Path) -> list[copycheck.DirStatus]:
        raise explorer.PhoneNotFoundError()

    monkeypatch.setattr(copycheck, "check_dirs", fake_check_dirs)
    result = runner.invoke(app, ["--check-dirs", str(tmp_path)])
    assert result.exit_code == 1
    assert "No iPhone found" in caplog.text


def test_check_dirs_with_dir_and_list_is_rejected(tmp_path: Path) -> None:
    result = runner.invoke(app, ["--check-dirs", "--list-iphone", str(tmp_path)])
    assert result.exit_code == 2
    assert "cannot be combined" in result.output
