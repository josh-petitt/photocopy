import errno
import io
import logging
import os
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

import pytest
from pymobiledevice3.exceptions import (
    ConnectionFailedToUsbmuxdError,
    NoDeviceConnectedError,
    PairingDialogResponsePendingError,
    PasswordRequiredError,
    PyMobileDevice3Exception,
    UserDeniedPairingError,
)
from sqlalchemy.orm import Session
from typer.testing import CliRunner

import photocopy
from photocopy import copier, copycheck, db, device, explorer, services, usb
from photocopy.__main__ import CliFormatter, StdoutHandler, app, format_bytes
from tests.test_metadata import jpeg_with_exif

runner = CliRunner()


@pytest.fixture(autouse=True)
def capture_info(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="photocopy")


@pytest.fixture(autouse=True)
def wpd_running(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(services, "service_state", lambda name: "Running")


@pytest.fixture(autouse=True)
def itunes_not_running(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(services, "process_running", lambda name: False)


@pytest.fixture(autouse=True)
def one_usb_device(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_usb_devices() -> list[str]:
        return ["00008101-001125D42E81001E"]

    monkeypatch.setattr(device, "usb_devices", fake_usb_devices)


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
        (explorer.PathNotFoundError("/nope"), "No such directory on iPhone: '/nope'"),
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
    assert r"iPhone found in File Explorer ('This PC\Apple iPhone\Internal Storage')" in caplog.text
    assert "iPhone connected" in caplog.text
    assert "Test iPhone" in caplog.text
    assert "iPhone 15 Pro (iPhone16,1)" in caplog.text
    assert "18.2" in caplog.text
    assert "45.2 GB free of 128.0 GB" in caplog.text
    assert "3 folders in '/DCIM'" in caplog.text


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
    assert "destination:        (not set)" in caplog.text
    assert "database:           'photocopy.db'" in caplog.text
    assert "small_file_mb:      30" in caplog.text
    assert "picture_extensions: .HEIC, .JPG, .PNG" in caplog.text
    assert "movie_extensions:   .MOV" in caplog.text


def test_settings_from_file(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "settings.json").write_text('{"destination": "photos", "database": "my.db"}')
    result = runner.invoke(app, ["--settings"])
    assert result.exit_code == 0
    assert f"Settings file: '{tmp_path / 'settings.json'}'" in caplog.messages
    assert "destination:        'photos'" in caplog.text
    assert "database:           'my.db'" in caplog.text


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
    assert f"Initialized database: '{tmp_path / 'data' / 'photos.db'}'" in caplog.messages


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
        "    2.0 MB  '/DCIM/202612__/IMG_0001.HEIC'",
        "   10.0 MB  '/DCIM/202612__/IMG_0003.HEIC'",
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
    assert caplog.messages[-1].startswith("0 files under 30.0 MB")


def test_list_small_missing_dir(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_walk(path: str) -> list[tuple[str, explorer.Entry]]:
        raise explorer.PathNotFoundError(path)

    monkeypatch.setattr(explorer, "walk", fake_walk)
    result = runner.invoke(app, ["--list-iphone-small", "/nope"])
    assert result.exit_code == 1
    assert "No such directory on iPhone: '/nope'" in caplog.text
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
        "  250.0 MB  '/DCIM/202612__/IMG_0002.MOV'",
        "   10.0 MB  '/DCIM/202612__/IMG_0004.MOV'",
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
    assert caplog.messages[-1].startswith("0 files of 30.0 MB or more")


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
        "    5.0 KB  '/DCIM/202612__/IMG_0002.MOV' (size differs: 1.0 KB in destination)",
        "    3.0 KB  '/DCIM/202612__/IMG_0003.HEIC' (missing)",
        "            '/DCIM/202612__/IMG_0004.HEIC' (missing)",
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
    assert f"Destination folder not found: '{tmp_path / 'nope'}'" in caplog.text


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

    def fake_check_dirs(root: Path) -> list[copycheck.DirStatus]:
        seen.append(root)
        return []

    monkeypatch.setattr(copycheck, "check_dirs", fake_check_dirs)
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


def copy_statuses(dest: Path) -> list[copycheck.CopyStatus]:
    """One file in each copy state, plus one large file (default limit is 30 MB)."""
    month = dest / "202612__"
    return [
        copycheck.CopyStatus("/DCIM/202612__/a.HEIC", month / "a.HEIC", 2_000, 2_000),
        copycheck.CopyStatus("/DCIM/202612__/b.HEIC", month / "b.HEIC", 3_000, None),
        copycheck.CopyStatus("/DCIM/202612__/c.HEIC", month / "c.HEIC", 4_000, 1_000),
        copycheck.CopyStatus("/DCIM/202612__/d.MOV", month / "d.MOV", 50_000_000, None),
        copycheck.CopyStatus("/DCIM/202612__/e.HEIC", month / "e.HEIC", None, None),
    ]


def test_copy_small(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    copied: list[tuple[str, Path, int]] = []

    def fake_copy_file(
        reader: object, source: str, destination: Path, size: int, source_id: str
    ) -> None:
        copied.append((source, destination, size))

    monkeypatch.setattr(copycheck, "check_copy", lambda source, dest: copy_statuses(dest))
    monkeypatch.setattr(copier, "copy_file", fake_copy_file)
    result = runner.invoke(app, ["--copy-small", "/DCIM", str(tmp_path)])
    assert result.exit_code == 0
    assert copied == [
        ("/DCIM/202612__/b.HEIC", tmp_path / "202612__" / "b.HEIC", 3_000),
        ("/DCIM/202612__/c.HEIC", tmp_path / "202612__" / "c.HEIC", 4_000),
    ]
    assert caplog.messages == [
        "    3.0 KB  '/DCIM/202612__/b.HEIC'",
        "    4.0 KB  '/DCIM/202612__/c.HEIC' (replaced incomplete copy)",
        "Copied 2 files (7.0 KB), 1 already copied, 0 failed, 2 skipped (large or unknown size)",
    ]


def test_copy_small_continues_after_failure(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    copied: list[str] = []

    def fake_copy_file(
        reader: object, source: str, destination: Path, size: int, source_id: str
    ) -> None:
        if source.endswith("b.HEIC"):
            raise explorer.PhoneReadError("The system cannot read from the specified device.")
        copied.append(source)

    monkeypatch.setattr(copycheck, "check_copy", lambda source, dest: copy_statuses(dest))
    monkeypatch.setattr(copier, "copy_file", fake_copy_file)
    result = runner.invoke(app, ["--copy-small", "/DCIM", str(tmp_path)])
    assert result.exit_code == 1
    assert copied == ["/DCIM/202612__/c.HEIC"]
    assert (
        "photocopy",
        logging.ERROR,
        "Failed to copy '/DCIM/202612__/b.HEIC': The system cannot read from the specified device.",
    ) in caplog.record_tuples
    assert caplog.messages[-1].startswith("Copied 1 files (4.0 KB), 1 already copied, 1 failed")


def test_copy_small_writes_files(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    files = {"/DCIM/202612__/a.HEIC": b"hello", "/DCIM/202612__/b.MOV": b"x" * 40_000_000}
    fake_phone_files(monkeypatch, {path: len(data) for path, data in files.items()})

    class FakeReader:
        def read(self, path: str, item_id: str = "") -> Iterator[bytes]:
            yield files[path]

    monkeypatch.setattr(explorer, "PhoneReader", FakeReader)
    result = runner.invoke(app, ["--copy-small", "/DCIM", str(tmp_path)])
    assert result.exit_code == 0
    assert (tmp_path / "202612__" / "a.HEIC").read_bytes() == b"hello"
    assert not (tmp_path / "202612__" / "b.MOV").exists()
    assert list(tmp_path.rglob("*.partial")) == []


def test_copy_small_destination_not_found(caplog: pytest.LogCaptureFixture, tmp_path: Path) -> None:
    result = runner.invoke(app, ["--copy-small", "/DCIM", str(tmp_path / "nope")])
    assert result.exit_code == 1
    assert "Destination folder not found" in caplog.text


def test_report_copied(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[tuple[str, Path]] = []

    def fake_check_copy(source: str, dest: Path) -> list[copycheck.CopyStatus]:
        seen.append((source, dest))
        return copy_statuses(dest) + [
            copycheck.CopyStatus(
                "/DCIM/202612__/a (2).AAE", dest / "202612__" / "a (2).AAE", 1_569, 1_569
            ),
            copycheck.CopyStatus("/DCIM/202612__/f.HEIC", dest / "202612__" / "f.HEIC", None, 9),
        ]

    monkeypatch.setattr(copycheck, "check_copy", fake_check_copy)
    result = runner.invoke(app, ["--report-copied", "/DCIM/202612__", str(tmp_path)])
    assert result.exit_code == 0
    assert seen == [("/DCIM/202612__", tmp_path)]
    assert caplog.messages == ["/DCIM/202612__/a.HEIC", "/DCIM/202612__/a (2).AAE"]


def test_report_copied_real_files(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    month = tmp_path / "202612__"
    month.mkdir()
    (month / "IMG_0001.HEIC").write_bytes(b"x" * 10)
    (month / "IMG_0002.HEIC").write_bytes(b"x" * 3)
    fake_phone_files(
        monkeypatch,
        {
            "/DCIM/202612__/IMG_0001.HEIC": 10,
            "/DCIM/202612__/IMG_0002.HEIC": 20,
            "/DCIM/202612__/IMG_0003.HEIC": 5,
        },
    )
    result = runner.invoke(app, ["--report-copied", "/DCIM", str(tmp_path)])
    assert result.exit_code == 0
    assert caplog.messages == ["/DCIM/202612__/IMG_0001.HEIC"]


def test_report_copied_uses_settings(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "photos").mkdir()
    (tmp_path / "settings.json").write_text('{"destination": "photos"}')
    walked = fake_phone_files(monkeypatch, {})
    result = runner.invoke(app, ["--report-copied"])
    assert result.exit_code == 0
    assert walked == ["/DCIM"]
    assert caplog.messages == []


def test_report_copied_destination_not_found(
    caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    result = runner.invoke(app, ["--report-copied", "/DCIM", str(tmp_path / "nope")])
    assert result.exit_code == 1
    assert "Destination folder not found" in caplog.text


def test_report_copied_dest_matches_dir(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    month = tmp_path / "202502__"
    month.mkdir()
    (month / "IMG_7168.HEIC").write_bytes(b"x" * 10)
    fake_phone_files(
        monkeypatch, {"/DCIM/202502__/IMG_7168.HEIC": 10, "/DCIM/202502__/IMG_7169.HEIC": 5}
    )
    result = runner.invoke(app, ["--report-copied", "/DCIM/202502__", str(month)])
    assert result.exit_code == 0
    assert caplog.messages == ["/DCIM/202502__/IMG_7168.HEIC"]


def test_copy_commands_add_month_to_destination_setting(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "photos" / "202502__").mkdir(parents=True)
    (tmp_path / "photos" / "202502__" / "IMG_7168.HEIC").write_bytes(b"x" * 10)
    (tmp_path / "settings.json").write_text('{"destination": "photos"}')
    seen: list[Path] = []

    def fake_check_copy(source: str, dest: Path) -> list[copycheck.CopyStatus]:
        seen.append(dest)
        return []

    monkeypatch.setattr(copycheck, "check_copy", fake_check_copy)
    for args in (["--report-copied", "/DCIM/202502__"], ["--check-copy", "/DCIM/202612__"]):
        result = runner.invoke(app, args)
        assert result.exit_code == 0
    assert seen == [Path("photos") / "202502__", Path("photos") / "202612__"]


def test_copy_commands_need_dest_outside_dcim(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "photos").mkdir()
    (tmp_path / "settings.json").write_text('{"destination": "photos"}')
    result = runner.invoke(app, ["--report-copied", "/"])
    assert result.exit_code == 1
    assert "Give DEST for '/'" in caplog.text


def test_report_copy_renamed() -> None:
    result = runner.invoke(app, ["--report-copy"])
    assert result.exit_code == 2
    assert "No such option" in result.output


def pipe_logger(stream: TextIO) -> logging.Logger:
    log = logging.getLogger(f"photocopy-test-{id(stream)}")
    log.propagate = False
    log.setLevel(logging.INFO)
    log.addHandler(StdoutHandler(stream))
    return log


def test_stdout_handler_stops_when_pipe_closed() -> None:
    read_fd, write_fd = os.pipe()
    os.close(read_fd)  # As when output is piped to `select -first 1`.
    with os.fdopen(write_fd, "w") as stream:
        log = pipe_logger(stream)
        with pytest.raises(BrokenPipeError) as raised:
            for _ in range(1000):  # Enough to fill any buffer.
                log.info("/DCIM/202502__/IMG_7166.AAE")
        assert raised.value.errno == errno.EPIPE
        stream.write("anything still buffered")
        stream.flush()  # Now goes to the null device instead of failing.


class BrokenStream(io.StringIO):
    def write(self, text: str) -> int:
        raise ValueError("not a pipe problem")


def test_stdout_handler_reports_other_errors(capsys: pytest.CaptureFixture[str]) -> None:
    pipe_logger(BrokenStream()).info("hello")
    assert "not a pipe problem" in capsys.readouterr().err


def test_check_phone_reports_itunes_not_running(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_check_phone() -> device.PhoneStatus:
        return STATUS

    monkeypatch.setattr(device, "check_phone", fake_check_phone)
    result = runner.invoke(app, ["--check-phone"])
    assert result.exit_code == 0
    assert caplog.messages[0] == "iTunes is not running"


def test_check_phone_warns_when_itunes_running(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    names: list[str] = []

    def fake_process_running(name: str) -> bool:
        names.append(name)
        return True

    async def fake_check_phone() -> device.PhoneStatus:
        return STATUS

    monkeypatch.setattr(services, "process_running", fake_process_running)
    monkeypatch.setattr(device, "check_phone", fake_check_phone)
    result = runner.invoke(app, ["--check-phone"])
    assert result.exit_code == 0  # A warning, not a failed check.
    assert names == ["iTunes.exe"]
    assert caplog.records[0].levelno == logging.WARNING
    assert caplog.messages[0].startswith("iTunes is running.")
    assert "iPhone connected" in caplog.text


def test_itunes_reported_before_failed_checks(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(services, "process_running", lambda name: True)
    monkeypatch.setattr(services, "service_state", lambda name: "Stopped")
    result = runner.invoke(app, ["--check-phone"])
    assert result.exit_code == 1
    assert caplog.messages[0].startswith("iTunes is running.")


def test_copy_pictures(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    month = tmp_path / "202612__"
    statuses = [
        copycheck.CopyStatus("/DCIM/202612__/a.HEIC", month / "a.HEIC", 2_000, 2_000),
        copycheck.CopyStatus("/DCIM/202612__/b.AAE", month / "b.AAE", 1_000, None),
        copycheck.CopyStatus("/DCIM/202612__/b.JPG", month / "b.JPG", 50_000_000, None),
        copycheck.CopyStatus("/DCIM/202612__/b.MOV", month / "b.MOV", 90_000_000, None),
        copycheck.CopyStatus("/DCIM/202612__/c.PNG", month / "c.PNG", None, None),
    ]
    copied: list[str] = []

    def fake_copy_file(
        reader: object, source: str, destination: Path, size: int, source_id: str
    ) -> None:
        copied.append(source)

    monkeypatch.setattr(copycheck, "check_copy", lambda source, dest: statuses)
    monkeypatch.setattr(copier, "copy_file", fake_copy_file)
    result = runner.invoke(app, ["--copy-pictures", "/DCIM/202612__", str(tmp_path)])
    assert result.exit_code == 0
    assert copied == ["/DCIM/202612__/b.AAE", "/DCIM/202612__/b.JPG"]
    assert caplog.messages[-1] == (
        "Copied 2 files (50.0 MB), 1 already copied, 0 failed, "
        "2 skipped (not pictures or unknown size)"
    )


def test_copy_pictures_uses_extension_setting(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "photos").mkdir()
    (tmp_path / "settings.json").write_text(
        '{"destination": "photos", "picture_extensions": [".jpeg"]}'
    )
    files = {
        "/DCIM/202612__/IMG_0001.JPEG": b"jpeg",
        "/DCIM/202612__/IMG_0001.AAE": b"<plist/>",
        "/DCIM/202612__/IMG_0002.HEIC": b"heic",
    }
    fake_phone_files(monkeypatch, {path: len(data) for path, data in files.items()})

    class FakeReader:
        def read(self, path: str, item_id: str = "") -> Iterator[bytes]:
            yield files[path]

    monkeypatch.setattr(explorer, "PhoneReader", FakeReader)
    result = runner.invoke(app, ["--copy-pictures", "/DCIM/202612__"])
    assert result.exit_code == 0
    month = tmp_path / "photos" / "202612__"
    assert sorted(p.name for p in month.iterdir()) == ["IMG_0001.AAE", "IMG_0001.JPEG"]
    assert (month / "IMG_0001.JPEG").read_bytes() == b"jpeg"


def test_check_phone_reports_pymobiledevice3_working(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_check_phone() -> device.PhoneStatus:
        return STATUS

    monkeypatch.setattr(device, "check_phone", fake_check_phone)
    monkeypatch.setattr(device, "library_version", lambda: "11.84.0")
    result = runner.invoke(app, ["--check-phone"])
    assert result.exit_code == 0
    start = caplog.messages.index("pymobiledevice3 11.84.0")
    assert caplog.messages[start : start + 5] == [
        "pymobiledevice3 11.84.0",
        "  Apple Mobile Device Service: reachable, 1 device(s) on USB",
        "  Session and file access: OK",
        "pymobiledevice3 is working",
        "iPhone connected",
    ]


def test_check_phone_no_usb_device(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_devices() -> list[str]:
        return []

    async def fake_check_phone() -> device.PhoneStatus:
        raise AssertionError("no session should be opened without a device")

    monkeypatch.setattr(device, "usb_devices", no_devices)
    monkeypatch.setattr(device, "check_phone", fake_check_phone)
    result = runner.invoke(app, ["--check-phone"])
    assert result.exit_code == 1
    assert "No iPhone found" in caplog.text
    assert "pymobiledevice3 is working" not in caplog.text


def test_check_phone_service_unreachable_when_listing(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unreachable() -> list[str]:
        raise ConnectionFailedToUsbmuxdError()

    monkeypatch.setattr(device, "usb_devices", unreachable)
    result = runner.invoke(app, ["--check-phone"])
    assert result.exit_code == 1
    assert "Could not reach Apple Mobile Device Service" in caplog.text
    assert caplog.records[-1].levelno == logging.ERROR


def test_check_phone_other_pymobiledevice3_error(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken() -> device.PhoneStatus:
        raise PyMobileDevice3Exception("service went away")

    monkeypatch.setattr(device, "check_phone", broken)
    result = runner.invoke(app, ["--check-phone"])
    assert result.exit_code == 1
    assert "pymobiledevice3 could not access the iPhone: service went away" in caplog.text


MOVIE_MODIFIED = datetime(2022, 12, 24, 18, 30, 5, tzinfo=UTC)
MOVIE = device.PhoneFile(
    "/DCIM/113APPLE/IMG_3859.MOV", 2_000_000, "00008101-001125D42E81001E", MOVIE_MODIFIED
)


def fake_movie_phone(
    monkeypatch: pytest.MonkeyPatch,
    workdir: Path,
    found: list[device.PhoneFile],
    explorer_size: int | None,
    *,
    init_db: bool = True,
) -> list[tuple[str, int | None]]:
    """Fake locating and copying a movie; return the (path, size) lookups made.

    Runs in ``workdir``, with a new photocopy.db there unless ``init_db`` is False.
    """
    monkeypatch.chdir(workdir)
    if init_db:
        db.init_db(workdir / "photocopy.db")
    lookups: list[tuple[str, int | None]] = []

    async def fake_locate(path: str, size: int | None = None) -> list[device.PhoneFile]:
        lookups.append((path, size))
        return found

    async def fake_copy_file(source: device.PhoneFile, destination: Path) -> device.CopyHashes:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"m" * source.size)
        return device.CopyHashes("phone hash", "copy hash")

    entries = (
        [] if explorer_size is None else [explorer.Entry("IMG_3859.MOV", False, explorer_size)]
    )
    monkeypatch.setattr(explorer, "list_dir", lambda path: entries)
    monkeypatch.setattr(device, "locate", fake_locate)
    monkeypatch.setattr(device, "copy_file", fake_copy_file)
    return lookups


def test_copy_movie(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lookups = fake_movie_phone(monkeypatch, tmp_path, [MOVIE], 2_000_000)
    result = runner.invoke(app, ["--copy-movie", "/DCIM/202212__/IMG_3859.MOV", str(tmp_path)])
    assert result.exit_code == 0
    assert lookups == [("/DCIM/202212__/IMG_3859.MOV", 2_000_000)]
    assert (tmp_path / "IMG_3859.MOV").stat().st_size == 2_000_000
    assert caplog.messages[0] == (
        f"Copying '/DCIM/113APPLE/IMG_3859.MOV' (2.0 MB) to '{tmp_path / 'IMG_3859.MOV'}'"
    )
    assert "'/DCIM/202212__/IMG_3859.MOV' copied in" in caplog.messages[1]
    database = tmp_path / "photocopy.db"
    assert caplog.messages[2] == f"Recorded '/DCIM/113APPLE/IMG_3859.MOV' in '{database}'"
    [record] = db.list_copied_files(database)
    assert record.device_id == "00008101-001125D42E81001E"
    assert record.source_path == "/DCIM/113APPLE/IMG_3859.MOV"
    assert record.destination_path == str(tmp_path / "IMG_3859.MOV")
    assert record.size == 2_000_000
    assert (record.phone_sha1, record.copy_sha1) == ("phone hash", "copy hash")
    # SQLite drops the time zone; the stored times are UTC.
    assert record.modified_at == MOVIE_MODIFIED.replace(tzinfo=None)


def test_copy_movie_without_database(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_movie_phone(monkeypatch, tmp_path, [MOVIE], None, init_db=False)
    result = runner.invoke(app, ["--copy-movie", "/DCIM/202212__/IMG_3859.MOV", str(tmp_path)])
    assert result.exit_code == 1
    assert "Create or update it with --init-db" in caplog.text
    assert not (tmp_path / "IMG_3859.MOV").exists()  # Nothing copied that cannot be recorded.
    assert not (tmp_path / "photocopy.db").exists()


def test_copy_movie_default_destination(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "photos").mkdir()
    (tmp_path / "settings.json").write_text('{"destination": "photos"}')
    fake_movie_phone(monkeypatch, tmp_path, [MOVIE], None)
    result = runner.invoke(app, ["--copy-movie", "/DCIM/202212__/IMG_3859.MOV"])
    assert result.exit_code == 0
    assert (tmp_path / "photos" / "202212__" / "IMG_3859.MOV").exists()


def test_copy_movie_already_copied(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "IMG_3859.MOV").write_bytes(b"m" * 2_000_000)
    copies: list[Path] = []
    fake_movie_phone(monkeypatch, tmp_path, [MOVIE], None)

    async def no_copy(source: device.PhoneFile, destination: Path) -> None:
        copies.append(destination)

    monkeypatch.setattr(device, "copy_file", no_copy)
    result = runner.invoke(app, ["--copy-movie", "/DCIM/202212__/IMG_3859.MOV", str(tmp_path)])
    assert result.exit_code == 0
    assert copies == []
    assert "already copied" in caplog.messages[-1]
    assert db.list_copied_files(tmp_path / "photocopy.db") == []


def test_copy_movie_replaces_incomplete_copy(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "IMG_3859.MOV").write_bytes(b"m" * 100)
    fake_movie_phone(monkeypatch, tmp_path, [MOVIE], None)
    result = runner.invoke(app, ["--copy-movie", "/DCIM/202212__/IMG_3859.MOV", str(tmp_path)])
    assert result.exit_code == 0
    assert (tmp_path / "IMG_3859.MOV").stat().st_size == 2_000_000
    assert caplog.messages[-2].endswith("(replaced incomplete copy)")
    assert len(db.list_copied_files(tmp_path / "photocopy.db")) == 1


@pytest.mark.parametrize(
    ("found", "message"),
    [
        ([], "not found on the iPhone"),
        ([MOVIE, device.PhoneFile("/DCIM/112APPLE/IMG_3859.MOV", 5)], "matches more than one"),
    ],
)
def test_copy_movie_not_located(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    found: list[device.PhoneFile],
    message: str,
) -> None:
    fake_movie_phone(monkeypatch, tmp_path, found, None)
    result = runner.invoke(app, ["--copy-movie", "/DCIM/202212__/IMG_3859.MOV", str(tmp_path)])
    assert result.exit_code == 1
    assert message in caplog.text
    assert not (tmp_path / "IMG_3859.MOV").exists()


def test_copy_movie_failure(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_movie_phone(monkeypatch, tmp_path, [MOVIE], None)

    async def failing_copy(source: device.PhoneFile, destination: Path) -> None:
        raise copier.CopyError("read 100 of 2000000 bytes")

    monkeypatch.setattr(device, "copy_file", failing_copy)
    result = runner.invoke(app, ["--copy-movie", "/DCIM/202212__/IMG_3859.MOV", str(tmp_path)])
    assert result.exit_code == 1
    assert "Failed to copy '/DCIM/202212__/IMG_3859.MOV': read 100 of 2000000 bytes" in caplog.text
    assert db.list_copied_files(tmp_path / "photocopy.db") == []


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--copy-movie", "/DCIM/202212__/IMG_3860.HEIC", "."], "is not a movie"),
        (["--copy-movie", "/DCIM/113APPLE/IMG_3859.MOV"], "is not a YYYYMM__ folder"),
    ],
)
def test_copy_movie_rejected(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    args: list[str],
    message: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "photos").mkdir()
    (tmp_path / "settings.json").write_text('{"destination": "photos"}')
    lookups = fake_movie_phone(monkeypatch, tmp_path, [MOVIE], None)
    result = runner.invoke(app, args)
    assert result.exit_code == 1
    assert message in caplog.text
    assert lookups == []


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--copy-movie"], "needs the movie's path"),
        (["--copy-movie", "--list-iphone", "/DCIM/202212__/IMG_3859.MOV"], "cannot be combined"),
    ],
)
def test_copy_movie_bad_arguments(args: list[str], message: str) -> None:
    result = runner.invoke(app, args)
    assert result.exit_code == 2
    # Typer wraps errors in a box, which can split the message across lines.
    assert message in " ".join(result.output.replace("│", " ").split())


def test_list_db(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    database = tmp_path / "photocopy.db"
    db.init_db(database)
    with Session(db.get_engine(database)) as session:
        session.add(
            db.CopiedFile(
                device_id="00008101-001125D42E81001E",
                source_path="/DCIM/114APPLE/IMG_4090.AAE",
                destination_path=r"U:\Photos\202303__\IMG_4090.AAE",
                size=1_100,
                modified_at=datetime(2023, 3, 1, tzinfo=UTC),
                copied_at=datetime(2026, 12, 27, 9, 30, tzinfo=UTC),
                phone_sha1="ab" * 20,
                copy_sha1="ab" * 20,
            )
        )
        session.add(  # Recorded before hashes were stored.
            db.CopiedFile(
                device_id="00008101-001125D42E81001E",
                source_path="/DCIM/202303__/IMG_4089.MOV",
                destination_path=r"U:\Photos\202303__\IMG_4089.MOV",
                size=369_100_000,
                modified_at=datetime(2023, 3, 1, tzinfo=UTC),
                copied_at=datetime(2026, 12, 26, 9, 30, tzinfo=UTC),
            )
        )
        session.commit()
    result = runner.invoke(app, ["--list-db"])
    assert result.exit_code == 0
    assert caplog.messages == [
        f"2026-12-26 09:30    369.1 MB  {'-':40}  00008101-001125D42E81001E  "
        r"'/DCIM/202303__/IMG_4089.MOV' -> 'U:\Photos\202303__\IMG_4089.MOV'",
        f"2026-12-27 09:30      1.1 KB  {'ab' * 20}  00008101-001125D42E81001E  "
        r"'/DCIM/114APPLE/IMG_4090.AAE' -> 'U:\Photos\202303__\IMG_4090.AAE'",
        f"2 files in '{database}'",
    ]


def test_list_db_empty(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    db.init_db(tmp_path / "photocopy.db")
    result = runner.invoke(app, ["--list-db"])
    assert result.exit_code == 0
    assert caplog.messages == [f"0 files in '{tmp_path / 'photocopy.db'}'"]


def test_list_db_missing(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["--list-db"])
    assert result.exit_code == 1
    assert "Database not found" in caplog.text
    assert "--init-db" in caplog.text
    assert not (tmp_path / "photocopy.db").exists()


def test_list_db_without_table(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "photocopy.db").write_bytes(b"")  # An empty file is an empty SQLite database.
    result = runner.invoke(app, ["--list-db"])
    assert result.exit_code == 1
    assert "no such table: copied_files" in caplog.text
    assert caplog.records[-1].levelno == logging.ERROR


def test_show_meta_local_file(caplog: pytest.LogCaptureFixture, tmp_path: Path) -> None:
    image = tmp_path / "IMG_0001.JPG"
    image.write_bytes(jpeg_with_exif("Apple", "iPhone 12"))
    result = runner.invoke(app, ["--show-meta", str(image)])
    assert result.exit_code == 0
    assert caplog.messages == [
        f"'{image}' ({format_bytes(image.stat().st_size)})",
        "  Camera: Apple iPhone 12",
    ]


def test_show_meta_phone_file(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = jpeg_with_exif("Apple", "iPhone 7")
    paths: list[str] = []

    class FakeReader:
        def read(self, path: str, item_id: str = "") -> Iterator[bytes]:
            paths.append(path)
            yield data

    monkeypatch.setattr(explorer, "PhoneReader", FakeReader)
    result = runner.invoke(app, ["--show-meta", "/DCIM/201810__/UHLX9968.HEIC"])
    assert result.exit_code == 0
    assert paths == ["/DCIM/201810__/UHLX9968.HEIC"]
    assert caplog.messages[0] == f"'/DCIM/201810__/UHLX9968.HEIC' ({format_bytes(len(data))})"
    assert caplog.messages[1] == "  Camera: Apple iPhone 7"


def test_show_meta_no_metadata(caplog: pytest.LogCaptureFixture, tmp_path: Path) -> None:
    image = tmp_path / "plain.PNG"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    result = runner.invoke(app, ["--show-meta", str(image)])
    assert result.exit_code == 0
    assert caplog.messages[-1] == "  No metadata found"


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (explorer.PhoneReadError("'/DCIM/201810__/nope.HEIC' not found"), "Could not read"),
        (explorer.PhoneNotFoundError(), "No iPhone found"),
    ],
)
def test_show_meta_phone_errors(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    message: str,
) -> None:
    class FailingReader:
        def read(self, path: str, item_id: str = "") -> Iterator[bytes]:
            raise error
            yield b""

    monkeypatch.setattr(explorer, "PhoneReader", FailingReader)
    result = runner.invoke(app, ["--show-meta", "/DCIM/201810__/nope.HEIC"])
    assert result.exit_code == 1
    assert message in caplog.text


def test_show_meta_not_a_picture(caplog: pytest.LogCaptureFixture) -> None:
    result = runner.invoke(app, ["--show-meta", "/DCIM/202303__/IMG_4089.MOV"])
    assert result.exit_code == 1
    assert "'/DCIM/202303__/IMG_4089.MOV' is not a picture" in caplog.text


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--show-meta"], "needs the path of an image"),
        (["--show-meta", "--list-iphone", "/DCIM/201810__/UHLX9968.HEIC"], "cannot be combined"),
        (["--show-meta", "/DCIM/201810__/UHLX9968.HEIC", "somewhere"], "DEST can only be used"),
    ],
)
def test_show_meta_bad_arguments(args: list[str], message: str) -> None:
    result = runner.invoke(app, args)
    assert result.exit_code == 2
    assert message in " ".join(result.output.replace("│", " ").split())


PHONE_FILES = [
    ("/DCIM/202502__/IMG_7104.HEIC", explorer.Entry("IMG_7104.HEIC", False, 2_100_000)),
    ("/DCIM/202502__/IMG_7104.AAE", explorer.Entry("IMG_7104.AAE", False, 1_246)),
    ("/DCIM/202502__/IMG_7104 (2).AAE", explorer.Entry("IMG_7104.AAE", False, 1_302)),
    ("/DCIM/202503__/IMG_7200.MOV", explorer.Entry("IMG_7200.MOV", False, 40_000_000)),
]


def fake_walk_phone(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    walked: list[str] = []

    def fake_walk(path: str) -> list[tuple[str, explorer.Entry]]:
        walked.append(path)
        return PHONE_FILES

    monkeypatch.setattr(explorer, "walk", fake_walk)
    return walked


def test_find_iphone_file(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    walked = fake_walk_phone(monkeypatch)
    result = runner.invoke(app, ["--find-iphone-file", "img_7104.heic"])
    assert result.exit_code == 0
    assert walked == ["/DCIM"]
    assert caplog.messages == [
        "    2.1 MB  '/DCIM/202502__/IMG_7104.HEIC'",
        "1 files named 'img_7104.heic' in '/DCIM'",
    ]


def test_find_iphone_file_duplicate_names(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_walk_phone(monkeypatch)
    result = runner.invoke(app, ["--find-iphone-file", "IMG_7104.AAE"])
    assert result.exit_code == 0
    assert caplog.messages == [
        "    1.2 KB  '/DCIM/202502__/IMG_7104.AAE'",
        "    1.3 KB  '/DCIM/202502__/IMG_7104 (2).AAE'",
        "2 files named 'IMG_7104.AAE' in '/DCIM'",
    ]


@pytest.mark.parametrize(
    ("pattern", "count"),
    [("IMG_7104.*", 3), ("*.mov", 1), ("IMG_72??.MOV", 1), ("nope.HEIC", 0)],
)
def test_find_iphone_file_wildcards(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, pattern: str, count: int
) -> None:
    fake_walk_phone(monkeypatch)
    result = runner.invoke(app, ["--find-iphone-file", pattern])
    assert result.exit_code == 0
    assert caplog.messages[-1] == f"{count} files named '{pattern}' in '/DCIM'"
    assert len(caplog.messages) == count + 1


def test_find_iphone_file_no_phone(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_phone(path: str) -> list[tuple[str, explorer.Entry]]:
        raise explorer.PhoneNotFoundError()

    monkeypatch.setattr(explorer, "walk", no_phone)
    result = runner.invoke(app, ["--find-iphone-file", "IMG_7104.HEIC"])
    assert result.exit_code == 1
    assert "No iPhone found" in caplog.text


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--find-iphone-file"], "needs the name of the file to find"),
        (["--find-iphone-file", "--list-iphone", "IMG_7104.HEIC"], "cannot be combined"),
        (["--find-iphone-file", "--show-meta", "IMG_7104.HEIC"], "cannot be combined"),
    ],
)
def test_find_iphone_file_bad_arguments(args: list[str], message: str) -> None:
    result = runner.invoke(app, args)
    assert result.exit_code == 2
    assert message in " ".join(result.output.replace("│", " ").split())


class FakeSession:
    """Stands in for device.PhoneSession over ``files`` (real path -> size)."""

    def __init__(self, files: dict[str, int], fail: set[str] | None = None) -> None:
        self.files = files
        self.fail = fail or set()
        self.copied: list[tuple[str, Path]] = []

    def __call__(self) -> FakeSession:
        return self

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def photo_files(self) -> list[device.PhoneFile]:
        return [
            device.PhoneFile(path, size, "00008101-001125D42E81001E", MOVIE_MODIFIED)
            for path, size in self.files.items()
        ]

    async def copy_file(self, source: device.PhoneFile, destination: Path) -> device.CopyHashes:
        if source.path in self.fail:
            raise copier.CopyError(f"read 0 of {source.size} bytes")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"p" * source.size)
        self.copied.append((source.path, destination))
        return device.CopyHashes(f"phone {source.path}", f"copy {destination}")


def fake_copy_dir_phone(
    monkeypatch: pytest.MonkeyPatch,
    workdir: Path,
    statuses: list[copycheck.CopyStatus],
    session: FakeSession,
    *,
    init_db: bool = True,
) -> None:
    """Fake File Explorer's ``statuses`` and the iPhone's files, in ``workdir``."""
    monkeypatch.chdir(workdir)
    if init_db:
        db.init_db(workdir / "photocopy.db")

    async def fake_check_phone() -> device.PhoneStatus:
        return STATUS

    monkeypatch.setattr(device, "check_phone", fake_check_phone)
    monkeypatch.setattr(copycheck, "check_copy", lambda source, dest: statuses)
    monkeypatch.setattr(device, "PhoneSession", session)


def without_timing(messages: list[str]) -> list[str]:
    """Remove the time and speed from "copied in 0.0s (0.0 MB/s)" messages."""
    return [re.sub(r" copied in [\d.]+s \([\d.]+ MB/s\)", " copied", m) for m in messages]


def copy_dir_statuses(month: Path) -> list[copycheck.CopyStatus]:
    """Files in a File Explorer month folder, in every state --copy-dir handles."""
    month.mkdir(parents=True, exist_ok=True)
    (month / "h.HEIC").write_bytes(b"h" * 8)
    source = "/DCIM/202612__/"
    return [
        copycheck.CopyStatus(source + "a.HEIC", month / "a.HEIC", 2, 2),  # Copied.
        copycheck.CopyStatus(source + "b.HEIC", month / "b.HEIC", 3, None),  # Missing.
        copycheck.CopyStatus(source + "c.HEIC", month / "c.HEIC", 4, 1),  # Size differs.
        copycheck.CopyStatus(source + "e.HEIC", month / "e.HEIC", None, None),  # Size unknown.
        copycheck.CopyStatus(source + "IMG_1167.MOV", month / "IMG_1167.MOV", 6, None),
        copycheck.CopyStatus(source + "g (2).AAE", month / "g (2).AAE", 7, None),
        copycheck.CopyStatus(source + "h.HEIC", month / "h.HEIC", None, 8),  # Copied.
    ]


AFC_FILES = {
    "/DCIM/100APPLE/a.HEIC": 2,
    "/DCIM/100APPLE/b.HEIC": 3,
    "/DCIM/100APPLE/c.HEIC": 4,
    "/DCIM/100APPLE/e.HEIC": 5,
    "/DCIM/101APPLE/IMG_4359.MOV": 6,
    "/DCIM/101APPLE/g.AAE": 7,
    "/DCIM/101APPLE/h.HEIC": 8,
}


def test_copy_dir(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    month = tmp_path / "202612__"
    session = FakeSession(AFC_FILES)
    fake_copy_dir_phone(monkeypatch, tmp_path, copy_dir_statuses(month), session)
    result = runner.invoke(app, ["--copy-dir", "/DCIM/202612__", str(month)])
    assert result.exit_code == 0
    version = device.library_version()
    assert caplog.messages[0] == f"pymobiledevice3 {version} is working: Test iPhone, iOS 18.2"
    assert session.copied == [
        ("/DCIM/100APPLE/b.HEIC", month / "b.HEIC"),
        ("/DCIM/100APPLE/c.HEIC", month / "c.HEIC"),
        ("/DCIM/100APPLE/e.HEIC", month / "e.HEIC"),
        ("/DCIM/101APPLE/IMG_4359.MOV", month / "IMG_1167.MOV"),
        ("/DCIM/101APPLE/g.AAE", month / "g (2).AAE"),
    ]
    m = month
    assert without_timing(caplog.messages[1:]) == [
        f"Copying '/DCIM/202612__/b.HEIC' (3.0 B) to '{m / 'b.HEIC'}'",
        "     3.0 B  '/DCIM/202612__/b.HEIC' copied",
        f"Copying '/DCIM/202612__/c.HEIC' (4.0 B) to '{m / 'c.HEIC'}'",
        "     4.0 B  '/DCIM/202612__/c.HEIC' copied (replaced incomplete copy)",
        f"Copying '/DCIM/202612__/e.HEIC' (5.0 B) to '{m / 'e.HEIC'}'",
        "     5.0 B  '/DCIM/202612__/e.HEIC' copied",
        "Copying '/DCIM/202612__/IMG_1167.MOV' (stored as '/DCIM/101APPLE/IMG_4359.MOV') "
        f"(6.0 B) to '{m / 'IMG_1167.MOV'}'",
        "     6.0 B  '/DCIM/202612__/IMG_1167.MOV' copied",
        f"Copying '/DCIM/202612__/g (2).AAE' (7.0 B) to '{m / 'g (2).AAE'}'",
        "     7.0 B  '/DCIM/202612__/g (2).AAE' copied",
        "Copied 5 files (25.0 B), 2 already copied, 0 failed",
    ]
    records = {r.source_path: r for r in db.list_copied_files(tmp_path / "photocopy.db")}
    assert sorted(records) == sorted(path for path, _ in session.copied)
    movie = records["/DCIM/101APPLE/IMG_4359.MOV"]
    assert movie.destination_path == str(month / "IMG_1167.MOV")
    assert (movie.device_id, movie.size) == ("00008101-001125D42E81001E", 6)
    assert movie.modified_at == MOVIE_MODIFIED.replace(tzinfo=None)
    assert (movie.phone_sha1, movie.copy_sha1) == (
        "phone /DCIM/101APPLE/IMG_4359.MOV",
        f"copy {month / 'IMG_1167.MOV'}",
    )


def test_copy_dir_default_destination(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "photos").mkdir()
    (tmp_path / "settings.json").write_text('{"destination": "photos"}')
    month = tmp_path / "photos" / "202612__"
    statuses = [copycheck.CopyStatus("/DCIM/202612__/b.HEIC", month / "b.HEIC", 3, None)]
    destinations: list[Path] = []

    def fake_check_copy(source: str, dest: Path) -> list[copycheck.CopyStatus]:
        destinations.append(dest)
        return statuses

    fake_copy_dir_phone(monkeypatch, tmp_path, statuses, FakeSession(AFC_FILES))
    monkeypatch.setattr(copycheck, "check_copy", fake_check_copy)
    result = runner.invoke(app, ["--copy-dir", "/DCIM/202612__"])
    assert result.exit_code == 0
    assert destinations == [Path("photos") / "202612__"]
    assert (month / "b.HEIC").exists()


def test_copy_dir_failures(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    month = tmp_path / "202612__"
    month.mkdir()
    source = "/DCIM/202612__/"
    statuses = [
        copycheck.CopyStatus(source + "b.HEIC", month / "b.HEIC", 3, None),  # Copy fails.
        copycheck.CopyStatus(source + "x.AAE", month / "x.AAE", 99, None),  # Not on the iPhone.
        copycheck.CopyStatus(source + "y.AAE", month / "y.AAE", 1, None),  # Two of 1 byte.
        copycheck.CopyStatus(source + "e.HEIC", month / "e.HEIC", 5, None),  # Copied.
    ]
    session = FakeSession(
        {**AFC_FILES, "/DCIM/102APPLE/p.AAE": 1, "/DCIM/102APPLE/q.AAE": 1},
        fail={"/DCIM/100APPLE/b.HEIC"},
    )
    fake_copy_dir_phone(monkeypatch, tmp_path, statuses, session)
    result = runner.invoke(app, ["--copy-dir", "/DCIM/202612__", str(month)])
    assert result.exit_code == 1  # After trying every file.
    assert without_timing(caplog.messages[1:]) == [
        f"Copying '/DCIM/202612__/b.HEIC' (3.0 B) to '{month / 'b.HEIC'}'",
        "Failed to copy '/DCIM/202612__/b.HEIC': read 0 of 3 bytes",
        "'/DCIM/202612__/x.AAE' not found on the iPhone",
        "'/DCIM/202612__/y.AAE' matches 2 files on the iPhone",
        f"Copying '/DCIM/202612__/e.HEIC' (5.0 B) to '{month / 'e.HEIC'}'",
        "     5.0 B  '/DCIM/202612__/e.HEIC' copied",
        "Copied 1 files (5.0 B), 0 already copied, 3 failed",
    ]
    records = db.list_copied_files(tmp_path / "photocopy.db")
    assert [r.source_path for r in records] == ["/DCIM/100APPLE/e.HEIC"]


def test_copy_dir_copies_edits(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    month = tmp_path / "202612__"
    month.mkdir()
    source = "/DCIM/202612__/"
    edits = "/PhotoData/Mutations/DCIM/100APPLE/IMG_1/Adjustments"
    statuses = [
        copycheck.CopyStatus(source + "IMG_1.AAE", month / "IMG_1.AAE", 10, None),
        copycheck.CopyStatus(source + "IMG_1 (2).AAE", month / "IMG_1 (2).AAE", 11, None),
        copycheck.CopyStatus(source + "IMG_E1.HEIC", month / "IMG_E1.HEIC", 12, None),
    ]
    session = FakeSession(
        {
            "/DCIM/100APPLE/IMG_1.AAE": 10,
            f"{edits}/Adjustments.plist": 11,
            f"{edits}/FullSizeRender.heic": 12,
        }
    )
    fake_copy_dir_phone(monkeypatch, tmp_path, statuses, session)
    result = runner.invoke(app, ["--copy-dir", "/DCIM/202612__", str(month)])
    assert result.exit_code == 0
    assert session.copied == [
        ("/DCIM/100APPLE/IMG_1.AAE", month / "IMG_1.AAE"),
        (f"{edits}/Adjustments.plist", month / "IMG_1 (2).AAE"),
        (f"{edits}/FullSizeRender.heic", month / "IMG_E1.HEIC"),
    ]
    assert len(db.list_copied_files(tmp_path / "photocopy.db")) == 3


def test_copy_dir_does_not_copy_one_file_twice(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Two File Explorer names that match the same iPhone file by size: only the first gets it.
    month = tmp_path / "202612__"
    month.mkdir()
    statuses = [
        copycheck.CopyStatus("/DCIM/202612__/IMG_1.MOV", month / "IMG_1.MOV", 6, None),
        copycheck.CopyStatus("/DCIM/202612__/IMG_2.MOV", month / "IMG_2.MOV", 6, None),
    ]
    session = FakeSession(AFC_FILES)
    fake_copy_dir_phone(monkeypatch, tmp_path, statuses, session)
    result = runner.invoke(app, ["--copy-dir", "/DCIM/202612__", str(month)])
    assert result.exit_code == 1
    assert session.copied == [("/DCIM/101APPLE/IMG_4359.MOV", month / "IMG_1.MOV")]
    assert "'/DCIM/202612__/IMG_2.MOV' not found on the iPhone" in caplog.messages


def test_copy_dir_checks_before_copying(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    month = tmp_path / "202612__"
    session = FakeSession(AFC_FILES)
    fake_copy_dir_phone(monkeypatch, tmp_path, copy_dir_statuses(month), session, init_db=False)
    result = runner.invoke(app, ["--copy-dir", "/DCIM/202612__", str(month)])
    assert result.exit_code == 1
    assert "Create or update it with --init-db" in caplog.text
    assert session.copied == []

    db.init_db(tmp_path / "photocopy.db")

    async def no_devices() -> list[str]:
        return []

    monkeypatch.setattr(device, "usb_devices", no_devices)
    result = runner.invoke(app, ["--copy-dir", "/DCIM/202612__", str(month)])
    assert result.exit_code == 1
    assert "No iPhone found" in caplog.messages[-1]
    assert session.copied == []


def test_copy_dir_service_unreachable(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    month = tmp_path / "202612__"
    month.mkdir()
    fake_copy_dir_phone(monkeypatch, tmp_path, [], FakeSession(AFC_FILES))

    async def unreachable() -> list[str]:
        raise ConnectionFailedToUsbmuxdError()

    monkeypatch.setattr(device, "usb_devices", unreachable)
    result = runner.invoke(app, ["--copy-dir", "/DCIM/202612__", str(month)])
    assert result.exit_code == 1
    assert "Could not reach Apple Mobile Device Service" in caplog.text


def test_copy_dir_cannot_combine_with_single_file_options() -> None:
    result = runner.invoke(app, ["--copy-dir", "--copy-movie", "/DCIM/202612__/IMG_1.MOV"])
    assert result.exit_code == 2
    assert "cannot be combined" in " ".join(result.output.replace("│", " ").split())


MY_PHONE = "00008101-001125D42E81001E"
OTHER_PHONE = "00008110-000A1B2C3D4E5F60"


@pytest.mark.parametrize(
    ("udids", "default", "expected"),
    [
        ([MY_PHONE], '"destination": "photos", ', Path("mine") / "202612__"),
        ([OTHER_PHONE], '"destination": "photos", ', Path("photos") / "202612__"),
        ([OTHER_PHONE], "", f"No destination folder for iPhone {OTHER_PHONE}"),
        ([], '"destination": "photos", ', "No iPhone found"),
        ([MY_PHONE, OTHER_PHONE], "", "More than one iPhone is connected"),
    ],
)
def test_destination_by_phone(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    udids: list[str],
    default: str,
    expected: Path | str,
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "photos").mkdir()
    (tmp_path / "mine").mkdir()
    (tmp_path / "settings.json").write_text(
        f'{{{default}"destinations": {{"{MY_PHONE}": "mine"}}}}'
    )
    used: list[Path] = []

    def fake_check_copy(source: str, dest: Path) -> list[copycheck.CopyStatus]:
        used.append(dest)
        return []

    monkeypatch.setattr(usb, "connected_udids", lambda: udids)
    monkeypatch.setattr(copycheck, "check_copy", fake_check_copy)
    result = runner.invoke(app, ["--check-copy", "/DCIM/202612__"])
    if isinstance(expected, Path):
        assert result.exit_code == 0
        assert used == [expected]
    else:
        assert result.exit_code == 1
        assert expected in caplog.text
        assert used == []


def test_settings_shows_destinations(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "settings.json").write_text(f'{{"destinations": {{"{MY_PHONE}": "mine"}}}}')
    result = runner.invoke(app, ["--settings"])
    assert result.exit_code == 0
    assert f"{MY_PHONE} -> 'mine'" in caplog.text
