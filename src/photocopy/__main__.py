import asyncio
import logging
import sys
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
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
from sqlalchemy.exc import OperationalError

from photocopy import copycheck, db, device, explorer, services, settings, usb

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


def check_explorer() -> None:
    """Exit non-zero unless the iPhone is visible in File Explorer."""
    location = rf"This PC\{explorer.PHONE_NAME}\{explorer.STORAGE_NAME}"
    if not explorer.phone_visible():
        raise fail(
            f"iPhone not found in File Explorer ({location}). "
            "Unlock the phone and tap Allow when asked about this computer."
        )
    logger.info("iPhone found in File Explorer (%s)", location)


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


@contextmanager
def explorer_errors(path: str) -> Iterator[None]:
    """Turn File Explorer errors into readable messages and a non-zero exit."""
    try:
        yield
    except explorer.PhoneNotFoundError:
        raise fail("No iPhone found. Connect it via USB and unlock it.") from None
    except explorer.PathNotFoundError:
        raise fail(f"No such directory on iPhone: {path}") from None


def show_files_by_size(path: str, limit: int, *, large: bool) -> None:
    """Log every file under ``path`` below ``limit`` bytes (or at/above it if ``large``),
    then a summary."""
    shown = other = unknown = total = 0
    with explorer_errors(path):
        for file_path, entry in explorer.walk(path):
            if entry.size is None:
                unknown += 1
            elif (entry.size >= limit) == large:
                shown += 1
                total += entry.size
                logger.info("%10s  %s", format_bytes(entry.size), file_path)
            else:
                other += 1
    if large:
        template = "%d files of %s or more (%s total), %d smaller, %d with unknown size"
    else:
        template = "%d files under %s (%s total), %d larger, %d with unknown size"
    logger.info(template, shown, format_bytes(limit), format_bytes(total), other, unknown)


def show_copy_status(source: str, destination: Path) -> None:
    """Log files under ``source`` that are not fully copied to ``destination``, then a summary."""
    counts = Counter[copycheck.CopyState]()
    to_copy = 0
    with explorer_errors(source):
        for status in copycheck.check_copy(source, destination):
            counts[status.state] += 1
            size = "" if status.source_size is None else format_bytes(status.source_size)
            match status.state:
                case copycheck.CopyState.MISSING:
                    to_copy += status.source_size or 0
                    logger.info("%10s  %s (missing)", size, status.source)
                case copycheck.CopyState.SIZE_DIFFERS:
                    to_copy += status.source_size or 0
                    logger.error(
                        "%10s  %s (size differs: %s in destination)",
                        size,
                        status.source,
                        format_bytes(status.destination_size or 0),
                    )
                case copycheck.CopyState.UNKNOWN:
                    logger.info("%10s  %s (size unknown on iPhone)", size, status.source)
    logger.info(
        "%d copied, %d missing, %d size differs, %d unknown (%s to copy)",
        counts[copycheck.CopyState.COPIED],
        counts[copycheck.CopyState.MISSING],
        counts[copycheck.CopyState.SIZE_DIFFERS],
        counts[copycheck.CopyState.UNKNOWN],
        format_bytes(to_copy),
    )


def show_dir_status(destination_root: Path) -> None:
    """Log iPhone photo folders that are missing or partial in ``destination_root``."""
    counts = Counter[copycheck.DirState]()
    with explorer_errors(explorer.PHOTOS_DIR):
        for status in copycheck.check_dirs(destination_root):
            counts[status.state] += 1
            match status.state:
                case copycheck.DirState.MISSING:
                    logger.info("%6d files  %s (missing)", status.source_files, status.name)
                case copycheck.DirState.PARTIAL:
                    logger.info(
                        "%6d files  %s (partial: %d in destination)",
                        status.source_files,
                        status.name,
                        status.destination_files,
                    )
    logger.info(
        "%d copied, %d missing, %d partial",
        counts[copycheck.DirState.COPIED],
        counts[copycheck.DirState.MISSING],
        counts[copycheck.DirState.PARTIAL],
    )


def resolve_destination(given: Path | None) -> Path:
    """Return ``given`` or the destination setting, exiting non-zero if it is not a folder."""
    destination = given or load_settings().destination
    if destination is None:
        raise fail(
            "No destination folder. Give one on the command line "
            "or set destination in settings.json."
        )
    if not destination.is_dir():
        raise fail(f"Destination folder not found: {destination}")
    return destination


def load_settings() -> settings.Settings:
    """Load settings, exiting non-zero if the settings file is invalid."""
    try:
        return settings.load_settings()
    except settings.SettingsError as exc:
        raise fail(str(exc)) from None


def show_settings() -> None:
    """Log the current settings and where they came from."""
    path = settings.SETTINGS_FILE.resolve()
    current = load_settings()
    if settings.SETTINGS_FILE.exists():
        logger.info("Settings file: %s", path)
    else:
        logger.info("Settings file: %s (not found, using defaults)", path)
    for name, value in current.model_dump().items():
        logger.info("  %-15s %s", f"{name}:", "(not set)" if value is None else value)


@app.command(no_args_is_help=True)
def main(
    settings_: Annotated[
        bool, typer.Option("--settings", help="Show the current settings.")
    ] = False,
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
    list_iphone: Annotated[
        bool,
        typer.Option(
            "--list-iphone", help=f"List DIR on the iPhone (default: {explorer.PHOTOS_DIR})."
        ),
    ] = False,
    list_iphone_small: Annotated[
        bool,
        typer.Option(
            "--list-iphone-small",
            help="List files under the small_file_mb setting in DIR and its subdirectories.",
        ),
    ] = False,
    list_iphone_large: Annotated[
        bool,
        typer.Option(
            "--list-iphone-large",
            help="List files at or over the small_file_mb setting in DIR and its subdirectories.",
        ),
    ] = False,
    check_dirs: Annotated[
        bool,
        typer.Option(
            "--check-dirs",
            help=f"List folders in {explorer.PHOTOS_DIR} not yet copied to the destination root "
            "given as DIR (default: destination setting).",
        ),
    ] = False,
    check_copy: Annotated[
        bool,
        typer.Option(
            "--check-copy",
            help="List files in DIR on the iPhone that are not yet copied to DEST.",
        ),
    ] = False,
    directory: Annotated[
        str | None,
        typer.Argument(
            metavar="DIR",
            help=f"Directory on the iPhone for the list and copy options "
            f"(default: {explorer.PHOTOS_DIR}); destination root for --check-dirs.",
            show_default=False,
        ),
    ] = None,
    destination: Annotated[
        Path | None,
        typer.Argument(
            metavar="DEST",
            help="Destination folder for --check-copy (default: destination setting).",
            show_default=False,
        ),
    ] = None,
) -> None:
    """Copy iPhone photos to an NFS location."""
    iphone_dir_options = list_iphone or list_iphone_small or list_iphone_large or check_copy
    if directory is not None and not (iphone_dir_options or check_dirs):
        raise typer.BadParameter(
            "DIR can only be used with --list-iphone, --list-iphone-small, "
            "--list-iphone-large, --check-copy or --check-dirs.",
            param_hint="DIR",
        )
    if directory is not None and check_dirs and iphone_dir_options:
        raise typer.BadParameter(
            "--check-dirs uses DIR as the destination root, so it cannot be combined with "
            "the list options or --check-copy when DIR is given.",
            param_hint="DIR",
        )
    if destination is not None and not check_copy:
        raise typer.BadParameter("DEST can only be used with --check-copy.", param_hint="DEST")
    path = directory or explorer.PHOTOS_DIR
    if settings_:
        show_settings()
    if init_db:
        database = load_settings().database
        try:
            db.init_db(database)
        except OperationalError:
            raise fail(f"Could not create database: {database.resolve()}") from None
        logger.info("Initialized database: %s", database.resolve())
    if check_phone:
        check_wpd_enumerator()
        check_explorer()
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
    if list_iphone:
        with explorer_errors(path):
            entries = explorer.list_dir(path)
        for entry in entries:
            size = "" if entry.size is None else format_bytes(entry.size)
            logger.info("%10s  %s", size, entry)
    if list_iphone_small:
        show_files_by_size(path, load_settings().small_file_bytes, large=False)
    if list_iphone_large:
        show_files_by_size(path, load_settings().small_file_bytes, large=True)
    if check_dirs:
        show_dir_status(resolve_destination(Path(directory) if directory else None))
    if check_copy:
        show_copy_status(path, resolve_destination(destination))


def run() -> None:
    """Entry point: set up logging and run the CLI."""
    configure_logging()
    app(prog_name="photocopy")


if __name__ == "__main__":
    run()
