import pytest

from photocopy import usb
from photocopy.usb import UsbDevice

PHONE = UsbDevice(
    "Apple Mobile Device USB Composite Device",
    r"USB\VID_05AC&PID_12A8\00008101001125D42E81001E",
    0,
)
PHONE_INTERFACE = UsbDevice("Apple iPhone", r"USB\VID_05AC&PID_12A8&MI_00\6&18B8FB5C&2&0000", 0)
HUB = UsbDevice("USB Root Hub (USB 3.0)", r"USB\ROOT_HUB30\5&25366ABC&0&0", 0)
KEYBOARD = UsbDevice("USB Composite Device", r"USB\VID_1038&PID_1610\5&17411534&0&2", 0)


def test_is_apple() -> None:
    assert PHONE.is_apple
    assert PHONE_INTERFACE.is_apple
    assert not KEYBOARD.is_apple
    assert not HUB.is_apple


def test_serial() -> None:
    assert PHONE.serial == "00008101001125D42E81001E"
    assert PHONE_INTERFACE.serial is None
    assert KEYBOARD.serial is None


@pytest.mark.parametrize(("code", "failed"), [(0, False), (45, False), (28, True), (43, True)])
def test_has_failed(code: int, failed: bool) -> None:
    assert UsbDevice("Device", r"USB\VID_1234&PID_5678\1", code).has_failed is failed


def test_problem() -> None:
    assert "reported problems" in UsbDevice("Device", "USB\\X\1", 43).problem
    assert UsbDevice("Device", "USB\\X\1", 99).problem == "Device has a problem."


def test_connected_udids(monkeypatch: pytest.MonkeyPatch) -> None:
    unplugged = UsbDevice("iPhone", r"USB\VID_05AC&PID_12A8\00008110000A1B2C3D4E5F60", 45)
    apple_keyboard = UsbDevice("Keyboard", r"USB\VID_05AC&PID_0267\F0T1234ABCD", 0)
    devices = [PHONE, PHONE_INTERFACE, HUB, KEYBOARD, unplugged, apple_keyboard]
    monkeypatch.setattr(usb, "list_usb_devices", lambda: devices)
    assert usb.connected_udids() == ["00008101-001125D42E81001E"]
