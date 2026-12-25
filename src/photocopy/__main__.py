import asyncio
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

import typer
from pymobiledevice3.exceptions import (
    ConnectionFailedToUsbmuxdError,
    NoDeviceConnectedError,
    PairingDialogResponsePendingError,
    PasswordRequiredError,
    PyMobileDevice3Exception,
    UserDeniedPairingError,
)

from photocopy import db, device, explorer, services, usb

app = typer.Typer(add_completion=False)
logger = logging.getLogger("photocopy")


class CliFormatter(logging.Formatter):
    """Show info messages as plain text and prefix other levels with their name."""

    def format(self, record: logging.LogRecord) -> str:
        message = super().format(record)
        return message if record.levelno == logging.INFO else f"{record.levelname}: {message}"


def configure_logging() -> None:
    """Send log messages at info level and above to stdout."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(CliFormatter())
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)


def fail(message: str) -> typer.Exit:
    """Log ``message`` as an error and return an exit to raise."""
    logger.error(message)
    return typer.Exit(1)


@contextmanager
def phone_errors() -> Iterator[None]:
    """Turn iPhone connection errors into readable messages and a non-zero exit."""
    try:
        yield
    except ConnectionFailedToUsbmuxdError:
        raise fail(
            "Could not reach Apple Mobile Device Service. "
            "Install the Apple Devices app from the Microsoft Store."
        ) from None
    except NoDeviceConnectedError:
        raise fail("No iPhone found. Connect it via USB and unlock it.") from None
    except PasswordRequiredError:
        raise fail("iPhone is locked. Unlock it and try again.") from None
    except PairingDialogResponsePendingError:
        raise fail("Tap Trust on the iPhone, then try again.") from None
    except UserDeniedPairingError:
        raise fail("This computer is not trusted. Reconnect the iPhone and tap Trust.") from None
    except PyMobileDevice3Exception as exc:
        raise fail(f"Could not access iPhone: {exc}") from None


def format_bytes(size: int) -> str:
    """Format ``size`` in decimal units, as iOS reports storage."""
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1000:
            return f"{value:.1f} {unit}"
        value /= 1000
    return f"{value:.1f} TB"


def check_wpd_enumerator() -> None:
    """Exit non-zero unless the Portable Device Enumerator Service is running."""
    state = services.service_state(services.WPD_ENUMERATOR)
    name = f"Portable Device Enumerator Service ({services.WPD_ENUMERATOR})"
    if state is None:
        raise fail(f"{name} is not installed.")
    if state != "Running":
        raise fail(
            f"{name} is {state.lower()}. "
            f"Start it from an administrator PowerShell: Start-Service {services.WPD_ENUMERATOR}"
        )
    logger.info("%s is running", name)


def show_usb_status() -> None:
    """Report Apple and failed USB devices; exit non-zero if no working iPhone is found."""
    devices = usb.list_usb_devices()
    apple = [d for d in devices if d.is_apple]
    failed = [d for d in devices if d.has_failed]

    if apple:
        logger.info("Apple USB devices:")
        for d in apple:
            if d.has_failed:
                logger.error("  %s [FAILED: %s]", d.name, d.problem)
            else:
                logger.info("  %s [OK]", d.name)
            if d.serial:
                logger.info("    Serial: %s", d.serial)
    else:
        logger.info("No Apple USB devices found.")

    if failed:
        logger.error("Failed USB devices:")
        for d in failed:
            logger.error("  %s (code %d): %s", d.name, d.error_code, d.problem)
            logger.error("    %s", d.device_id)
    else:
        logger.info("No failed USB devices (%d checked).", len(devices))

    if not any(not d.has_failed for d in apple):
        raise fail("No working iPhone on USB. Check the cable and unlock the phone.")


@app.command(no_args_is_help=True)
def main(
    init_db: Annotated[
        bool, typer.Option("--init-db", help="Create the database of copied files.")
    ] = False,
    check_phone: Annotated[
        bool,
        typer.Option("--check-phone", help="Check that an iPhone is connected and show status."),
    ] = False,
    check_usb: Annotated[
        bool,
        typer.Option("--check-usb", help="Check USB devices for an iPhone or failed devices."),
    ] = False,
    list_dir: Annotated[
        str | None,
        typer.Option(
            "--list", metavar="DIR", help="List the contents of a directory on the iPhone."
        ),
    ] = None,
) -> None:
    """Copy iPhone photos to an NFS location."""
    if init_db:
        db.init_db()
        logger.info("Initialized database: %s", db.DEFAULT_DATABASE.resolve())
    if check_phone:
        check_wpd_enumerator()
        with phone_errors():
            status = asyncio.run(device.check_phone())
        logger.info("iPhone connected")
        logger.info("  Name:     %s", status.name)
        logger.info("  Model:    %s", status.model)
        logger.info("  iOS:      %s", status.ios_version)
        logger.info("  UDID:     %s", status.udid)
        logger.info(
            "  Storage:  %s free of %s",
            format_bytes(status.free_bytes),
            format_bytes(status.total_bytes),
        )
        logger.info("  Photos:   %d folders in %s", status.photo_folders, device.PHOTOS_DIR)
    if check_usb:
        show_usb_status()
    if list_dir is not None:
        try:
            entries = explorer.list_dir(list_dir)
        except explorer.PhoneNotFoundError:
            raise fail("No iPhone found. Connect it via USB and unlock it.") from None
        except explorer.PathNotFoundError:
            raise fail(f"No such directory on iPhone: {list_dir}") from None
        for entry in entries:
            logger.info(entry)


def run() -> None:
    """Entry point: set up logging and run the CLI."""
    configure_logging()
    app(prog_name="photocopy")


if __name__ == "__main__":
    run()
