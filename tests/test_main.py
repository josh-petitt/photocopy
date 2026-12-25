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
from photocopy import device, explorer, services, usb
from photocopy.__main__ import CliFormatter, app, format_bytes

runner = CliRunner()


@pytest.fixture(autouse=True)
def capture_info(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="photocopy")


@pytest.fixture(autouse=True)
def wpd_running(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(services, "service_state", lambda name: "Running")


def test_version() -> None:
    assert photocopy.__version__ == "0.1.0"


def test_no_args_shows_help() -> None:
    result = runner.invoke(app, [])
    assert "--list" in result.output


def test_help() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "--list" in result.output


def test_list(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_list_dir(path: str) -> list[str]:
        assert path == "/DCIM"
        return ["202611__/", "202612__/"]

    monkeypatch.setattr(explorer, "list_dir", fake_list_dir)
    result = runner.invoke(app, ["--list", "/DCIM"])
    assert result.exit_code == 0
    assert caplog.messages == ["202611__/", "202612__/"]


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
    def fake_list_dir(path: str) -> list[str]:
        raise error

    monkeypatch.setattr(explorer, "list_dir", fake_list_dir)
    result = runner.invoke(app, ["--list", "/nope"])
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
