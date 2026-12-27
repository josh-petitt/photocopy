"""The photocopy command line interface: ``python -m photocopy --help``.

Each command is a boolean option, such as --check-phone or --copy-pictures, and
most commands take an iPhone folder DIR and a destination folder DEST. All output
is written through the "photocopy" logger to stdout.
"""

import asyncio
import errno
import fnmatch
import logging
import os
import re
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Annotated, TextIO

import typer
from pymobiledevice3.exceptions import (
    AfcException,
    ConnectionFailedToUsbmuxdError,
    NoDeviceConnectedError,
    PairingDialogResponsePendingError,
    PasswordRequiredError,
    PyMobileDevice3Exception,
    UserDeniedPairingError,
)
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from photocopy import (
    copier,
    copycheck,
    db,
    device,
    explorer,
    metadata,
    services,
    settings,
    usb,
)

app = typer.Typer(add_completion=False)
logger = logging.getLogger("photocopy")


class CliFormatter(logging.Formatter):
    """Show info messages as plain text and prefix other levels with their name."""

    def format(self, record: logging.LogRecord) -> str:
        """Return the message, prefixed with "ERROR: " and the like unless it is info."""
        message = super().format(record)
        return message if record.levelno == logging.INFO else f"{record.levelname}: {message}"


class StdoutHandler(logging.StreamHandler[TextIO]):
    """Writes log messages to a stream and stops the program once the stream is closed.

    The stream is closed when, for example, output is piped to `select -first 1`.
    """

    def handleError(self, record: logging.LogRecord) -> None:
        """Stop with BrokenPipeError if the stream was closed; otherwise report the error."""
        error = sys.exc_info()[1]
        # A closed pipe is BrokenPipeError, or EINVAL on Windows.
        if isinstance(error, BrokenPipeError) or (
            isinstance(error, OSError) and error.errno == errno.EINVAL
        ):
            # Send anything still buffered nowhere, so flushing on exit does not fail too.
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, self.stream.fileno())
            os.close(devnull)
            # Typer exits quietly on EPIPE.
            raise BrokenPipeError(errno.EPIPE, "output closed") from error
        super().handleError(record)


def configure_logging() -> None:
    """Send log messages at info level and above to stdout."""
    handler = StdoutHandler(sys.stdout)
    handler.setFormatter(CliFormatter())
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)


def quoted(path: object) -> str:
    """Return ``path`` in single quotes, as file paths are shown in all output."""
    return f"'{path}'"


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
        raise fail(f"pymobiledevice3 could not access the iPhone: {exc}") from None


def check_pymobiledevice3() -> None:
    """Exit non-zero unless pymobiledevice3 can list, connect to and read from the iPhone.

    Only reads: lists devices, opens a session, and reads device details and /DCIM.
    """
    logger.info("pymobiledevice3 %s", device.library_version())
    with phone_errors():
        udids = asyncio.run(device.usb_devices())
        if not udids:
            raise NoDeviceConnectedError()
        logger.info("  Apple Mobile Device Service: reachable, %d device(s) on USB", len(udids))
        status = asyncio.run(device.check_phone())
    logger.info("  Session and file access: OK")
    logger.info("pymobiledevice3 is working")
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
    logger.info("  Photos:   %d folders in %s", status.photo_folders, quoted(device.PHOTOS_DIR))


def require_pymobiledevice3() -> None:
    """Exit non-zero unless pymobiledevice3 can reach the iPhone and read its files.

    A shorter form of ``check_pymobiledevice3`` for use before copying. Only reads.
    """
    with phone_errors():
        if not asyncio.run(device.usb_devices()):
            raise NoDeviceConnectedError()
        status = asyncio.run(device.check_phone())
    logger.info(
        "pymobiledevice3 %s is working: %s, iOS %s",
        device.library_version(),
        status.name,
        status.ios_version,
    )


def format_bytes(size: int) -> str:
    """Format ``size`` in decimal units, as iOS reports storage."""
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1000:
            return f"{value:.1f} {unit}"
        value /= 1000
    return f"{value:.1f} TB"


def check_itunes() -> None:
    """Report whether iTunes is running; it can sync with or hold on to the phone."""
    if services.process_running(services.ITUNES):
        logger.warning(
            "iTunes is running. It can interfere with the phone; close it before copying."
        )
    else:
        logger.info("iTunes is not running")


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
            f"iPhone not found in File Explorer ({quoted(location)}). "
            "Unlock the phone and tap Allow when asked about this computer."
        )
    logger.info("iPhone found in File Explorer (%s)", quoted(location))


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
        raise fail(f"No such directory on iPhone: {quoted(path)}") from None


def show_files_by_size(path: str, limit: int, *, large: bool) -> None:
    """Log every file under ``path`` below ``limit`` bytes, then a summary.

    If ``large``, log the files at or above ``limit`` bytes instead.
    """
    shown = other = unknown = total = 0
    with explorer_errors(path):
        for file_path, entry in explorer.walk(path):
            if entry.size is None:
                unknown += 1
            elif (entry.size >= limit) == large:
                shown += 1
                total += entry.size
                logger.info("%10s  %s", format_bytes(entry.size), quoted(file_path))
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
                    logger.info("%10s  %s (missing)", size, quoted(status.source))
                case copycheck.CopyState.SIZE_DIFFERS:
                    to_copy += status.source_size or 0
                    logger.error(
                        "%10s  %s (size differs: %s in destination)",
                        size,
                        quoted(status.source),
                        format_bytes(status.destination_size or 0),
                    )
                case copycheck.CopyState.UNKNOWN:
                    logger.info("%10s  %s (size unknown on iPhone)", size, quoted(status.source))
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


def report_copied_files(source: str, destination: Path) -> None:
    """Log the iPhone path of each file under ``source`` that is copied to ``destination``.

    Only paths are logged, one per line, so the output can be saved or piped as is.
    """
    with explorer_errors(source):
        for status in copycheck.check_copy(source, destination):
            if status.state is copycheck.CopyState.COPIED:
                logger.info(status.source)


def copy_files(
    source: str,
    destination: Path,
    select: Callable[[list[copycheck.CopyStatus]], list[copycheck.CopyStatus]],
    skipped_reason: str,
) -> None:
    """Copy the files under ``source`` chosen by ``select`` that are not yet copied.

    Files of unknown size are skipped, since their copies could not be checked.
    Exits non-zero after trying every file if any copy failed.
    """
    reader = explorer.PhoneReader()
    copied = already = failed = copied_bytes = 0
    with explorer_errors(source):
        statuses = list(copycheck.check_copy(source, destination))
        selected = select(statuses)
        skipped = len(statuses) - len(selected)
        for status in selected:
            size = status.source_size
            if size is None:
                skipped += 1
                continue
            if status.state is copycheck.CopyState.COPIED:
                already += 1
                continue
            try:
                copier.copy_file(reader, status.source, status.destination, size, status.source_id)
            except (explorer.PhoneReadError, copier.CopyError, OSError) as exc:
                failed += 1
                logger.error("Failed to copy %s: %s", quoted(status.source), exc)
                continue
            copied += 1
            copied_bytes += size
            if status.state is copycheck.CopyState.SIZE_DIFFERS:
                note = " (replaced incomplete copy)"
            else:
                note = ""
            logger.info("%10s  %s%s", format_bytes(size), quoted(status.source), note)
    logger.info(
        "Copied %d files (%s), %d already copied, %d failed, %d skipped (%s)",
        copied,
        format_bytes(copied_bytes),
        already,
        failed,
        skipped,
        skipped_reason,
    )
    if failed:
        raise typer.Exit(1)


def copy_small_files(source: str, destination: Path, limit: int) -> None:
    """Copy files under ``source`` smaller than ``limit`` bytes that are not yet copied."""

    def small(statuses: list[copycheck.CopyStatus]) -> list[copycheck.CopyStatus]:
        """Return the files of known size below ``limit``."""
        return [s for s in statuses if s.source_size is not None and s.source_size < limit]

    copy_files(source, destination, small, "large or unknown size")


def copy_pictures(source: str, destination: Path, extensions: tuple[str, ...]) -> None:
    """Copy picture files under ``source``, and their .AAE edit files, that are not yet copied."""

    def pictures(statuses: list[copycheck.CopyStatus]) -> list[copycheck.CopyStatus]:
        """Return the pictures and their .AAE edit files."""
        return copycheck.select_with_aae(statuses, extensions)

    copy_files(source, destination, pictures, "not pictures or unknown size")


def configured_destination() -> Path:
    """Return the destination root from the settings, exiting non-zero if there is none.

    The connected iPhone is only looked up if the ``destinations`` setting is used.
    """
    current = load_settings()
    destination = current.destination
    phone = ""
    if current.destinations:
        udids = usb.connected_udids()
        if not udids:
            raise fail("No iPhone found. Connect it via USB and unlock it.")
        if len(udids) > 1:
            raise fail(
                f"More than one iPhone is connected ({', '.join(udids)}), so the destination "
                "is not clear. Connect only one."
            )
        destination = current.destination_for_phone(udids[0])
        phone = f" for iPhone {udids[0]}"
    if destination is None:
        raise fail(
            f"No destination folder{phone}. Give one on the command line "
            "or set destination or destinations in settings.json."
        )
    return destination


def resolve_destination(given: Path | None) -> Path:
    """Return ``given`` or the iPhone's destination setting; exit non-zero if not a folder."""
    destination = given or configured_destination()
    if not destination.is_dir():
        raise fail(f"Destination folder not found: {quoted(destination)}")
    return destination


def resolve_dest_for_dir(given: Path | None, source: str) -> Path:
    """Return the destination folder that corresponds to ``source`` on the iPhone.

    DEST, when given, corresponds to DIR and must exist. Otherwise the destination
    setting corresponds to /DCIM, and DIR's folders under /DCIM are added to it; that
    folder may not exist yet.
    """
    if given is not None:
        return resolve_destination(given)
    destination = copycheck.photos_destination(resolve_destination(None), source)
    if destination is None:
        raise fail(
            f"Give DEST for {quoted(source)}: the destination setting is for "
            f"{quoted(explorer.PHOTOS_DIR)}."
        )
    return destination


_APPLE_FOLDER = re.compile(r"^\d{3}APPLE$")  # Real /DCIM folders, as pymobiledevice3 sees them.


def explorer_size(source: str) -> int | None:
    """Return the size File Explorer shows for ``source``, or None if it is not shown."""
    path = PurePosixPath("/", source)
    try:
        entries = explorer.list_dir(str(path.parent))
    except explorer.PhoneNotFoundError, explorer.PathNotFoundError:
        return None
    sizes = [e.size for e in entries if e.name == path.name and not e.is_dir]
    return sizes[0] if len(sizes) == 1 else None


def find_files(pattern: str) -> None:
    """Log every file under /DCIM whose name matches ``pattern``, then a count.

    Case does not matter, and ``*`` and ``?`` are wildcards.
    """
    found = 0
    with explorer_errors(explorer.PHOTOS_DIR):
        for path, entry in explorer.walk(explorer.PHOTOS_DIR):
            if fnmatch.fnmatch(entry.name.casefold(), pattern.casefold()):
                found += 1
                size = "" if entry.size is None else format_bytes(entry.size)
                logger.info("%10s  %s", size, quoted(path))
    logger.info("%d files named %s in %s", found, quoted(pattern), quoted(explorer.PHOTOS_DIR))


def show_image_metadata(source: str, extensions: tuple[str, ...]) -> None:
    """Log the EXIF metadata of an image on the iPhone or on this computer.

    ``source`` is read from this computer if such a file exists, otherwise from the
    iPhone, where it is only read.
    """
    local = Path(source)
    if local.suffix.upper() not in extensions:
        raise fail(
            f"{quoted(source)} is not a picture (picture_extensions: {', '.join(extensions)})."
        )
    if local.is_file():
        data = local.read_bytes()
    else:
        with explorer_errors(str(PurePosixPath("/", source).parent)):
            try:
                data = b"".join(explorer.PhoneReader().read(source))
            except explorer.PhoneReadError as exc:
                raise fail(f"Could not read {quoted(source)}: {exc}") from None
    logger.info("%s (%s)", quoted(source), format_bytes(len(data)))
    fields = metadata.summarize(metadata.read_tags(data))
    if not fields:
        logger.info("  No metadata found")
    width = max((len(label) for label, _ in fields), default=0) + 1
    for label, value in fields:
        logger.info("  %-*s %s", width, f"{label}:", value)


def copy_movie(
    source: str, given_destination: Path | None, extensions: tuple[str, ...], database: Path
) -> None:
    """Copy one movie file from the iPhone through pymobiledevice3, verifying the copy.

    ``source`` can be a File Explorer path (/DCIM/202212__/IMG_3859.MOV) or a real one
    (/DCIM/113APPLE/IMG_3859.MOV). It is copied into ``given_destination``, or else the
    destination setting plus its YYYYMM__ folder. The copy is then recorded in
    ``database`` under the movie's real path on the iPhone.
    """
    path = PurePosixPath("/", source)
    if path.suffix.upper() not in extensions:
        raise fail(f"{quoted(path)} is not a movie (movie_extensions: {', '.join(extensions)}).")
    if given_destination is None and _APPLE_FOLDER.match(path.parent.name):
        raise fail(
            f"Give DEST for {quoted(path)}: {path.parent.name} is not a YYYYMM__ folder, "
            "so it has no place under the destination setting."
        )
    folder = resolve_dest_for_dir(given_destination, str(path.parent))
    destination = folder / path.name
    with phone_errors():
        found = asyncio.run(device.locate(str(path), explorer_size(str(path))))
        if not found:
            raise fail(f"{quoted(path)} not found on the iPhone.")
        if len(found) > 1:
            paths = ", ".join(quoted(f.path) for f in found)
            raise fail(f"{quoted(path)} matches more than one file on the iPhone: {paths}")
        movie = found[0]
        if destination.exists() and destination.stat().st_size == movie.size:
            logger.info(
                "%10s  %s already copied to %s",
                format_bytes(movie.size),
                quoted(path),
                quoted(destination),
            )
            return
        if not db.is_initialized(database):
            raise fail(
                f"Database not ready: {quoted(database.resolve())}. "
                "Create or update it with --init-db."
            )
        replacing = destination.exists()
        logger.info(
            "Copying %s (%s) to %s",
            quoted(movie.path),
            format_bytes(movie.size),
            quoted(destination),
        )
        start = time.perf_counter()
        try:
            hashes = asyncio.run(device.copy_file(movie, destination))
        except (copier.CopyError, OSError) as exc:
            raise fail(f"Failed to copy {quoted(path)}: {exc}") from None
    seconds = max(time.perf_counter() - start, 0.001)
    note = " (replaced incomplete copy)" if replacing else ""
    logger.info(
        "%10s  %s copied in %.1fs (%.1f MB/s)%s",
        format_bytes(movie.size),
        quoted(path),
        seconds,
        movie.size / seconds / 1_000_000,
        note,
    )
    try:
        db.record_copy(
            database,
            device_id=movie.device_id,
            source_path=movie.path,
            destination_path=str(destination.absolute()),
            size=movie.size,
            modified_at=movie.modified_at or datetime.now(UTC),
            phone_sha1=hashes.phone,
            copy_sha1=hashes.copy,
        )
    except SQLAlchemyError as exc:
        raise fail(
            f"Copied {quoted(path)}, but could not record it in {quoted(database.resolve())}: {exc}"
        ) from None
    logger.info("Recorded %s in %s", quoted(movie.path), quoted(database.resolve()))


def copy_dir(source: str, destination: Path, database: Path) -> None:
    """Copy every file under ``source`` on the iPhone that is not yet copied to ``destination``.

    File Explorer lists the files, in its YYYYMM__ folders, and where each is copied to.
    Each file is matched to its real file on the iPhone by name and size, or by size
    alone when the iPhone stores it under another name, then copied with pymobiledevice3,
    checked against the SHA-1 hash calculated by the iPhone, and recorded with both hashes
    in ``database``. Exits non-zero after trying every file if any could not be matched,
    copied or recorded.
    """
    if not db.is_initialized(database):
        raise fail(
            f"Database not ready: {quoted(database.resolve())}. Create or update it with --init-db."
        )
    require_pymobiledevice3()
    with explorer_errors(source):
        statuses = list(copycheck.check_copy(source, destination))
    pending = [s for s in statuses if s.state is not copycheck.CopyState.COPIED]
    with phone_errors():
        counts, copied_bytes = asyncio.run(_copy_with_pymobiledevice3(pending, database))
    logger.info(
        "Copied %d files (%s), %d already copied, %d failed",
        counts["copied"],
        format_bytes(copied_bytes),
        len(statuses) - len(pending) + counts["already"],
        counts["failed"],
    )
    if counts["failed"]:
        raise typer.Exit(1)


async def _copy_with_pymobiledevice3(
    pending: list[copycheck.CopyStatus], database: Path
) -> tuple[Counter[str], int]:
    """Copy and record each of ``pending`` in one session; return counts and bytes copied.

    The counts are of "copied", "already" (copied, though File Explorer did not show the
    size) and "failed" files.
    """
    counts = Counter[str]()
    copied_bytes = 0
    claimed: set[str] = set()  # Real paths already matched, so no file is copied twice.
    async with device.PhoneSession() as session:
        index = device.PhoneIndex(await session.photo_files())
        for status in pending:
            found = index.find(copycheck.original_name(status.source), status.source_size)
            found = [f for f in found if f.path not in claimed]
            if len(found) != 1:
                counts["failed"] += 1
                problem = "not found" if not found else f"matches {len(found)} files"
                logger.error("%s %s on the iPhone", quoted(status.source), problem)
                continue
            phone_file = found[0]
            claimed.add(phone_file.path)
            if status.destination_size == phone_file.size:
                counts["already"] += 1
                continue
            stored_as = ""
            if PurePosixPath(phone_file.path).name != copycheck.original_name(status.source):
                stored_as = f" (stored as {quoted(phone_file.path)})"
            logger.info(
                "Copying %s%s (%s) to %s",
                quoted(status.source),
                stored_as,
                format_bytes(phone_file.size),
                quoted(status.destination),
            )
            start = time.perf_counter()
            try:
                hashes = await session.copy_file(phone_file, status.destination)
            except (copier.CopyError, AfcException, OSError) as exc:
                counts["failed"] += 1
                logger.error("Failed to copy %s: %s", quoted(status.source), exc)
                continue
            try:
                db.record_copy(
                    database,
                    device_id=phone_file.device_id,
                    source_path=phone_file.path,
                    destination_path=str(status.destination.absolute()),
                    size=phone_file.size,
                    modified_at=phone_file.modified_at or datetime.now(UTC),
                    phone_sha1=hashes.phone,
                    copy_sha1=hashes.copy,
                )
            except SQLAlchemyError as exc:
                counts["failed"] += 1
                logger.error("Copied %s, but could not record it: %s", quoted(status.source), exc)
                continue
            counts["copied"] += 1
            copied_bytes += phone_file.size
            seconds = max(time.perf_counter() - start, 0.001)
            note = " (replaced incomplete copy)" if status.destination_size is not None else ""
            logger.info(
                "%10s  %s copied in %.1fs (%.1f MB/s)%s",
                format_bytes(phone_file.size),
                quoted(status.source),
                seconds,
                phone_file.size / seconds / 1_000_000,
                note,
            )
    return counts, copied_bytes


def load_settings() -> settings.Settings:
    """Load settings, exiting non-zero if the settings file is invalid."""
    try:
        return settings.load_settings()
    except settings.SettingsError as exc:
        raise fail(str(exc)) from None


def show_database(database: Path) -> None:
    """Log each copied file recorded in ``database``, oldest first, then a count.

    Each line has the iPhone's UDID and the file's SHA-1 hash, or "-" if it was recorded
    before hashes were stored. A copy is only recorded if its hash matches the iPhone's, so
    one is shown.
    """
    if not database.is_file():
        raise fail(f"Database not found: {quoted(database.resolve())}. Create it with --init-db.")
    try:
        records = db.list_copied_files(database)
    except OperationalError as exc:
        raise fail(
            f"Could not read database {quoted(database.resolve())}: {exc.orig}. "
            "Create or update it with --init-db."
        ) from None
    for record in records:
        logger.info(
            "%s  %10s  %-40s  %-25s  %s -> %s",
            f"{record.copied_at:%Y-%m-%d %H:%M}",
            format_bytes(record.size),
            record.copy_sha1 or "-",
            record.device_id,
            quoted(record.source_path),
            quoted(record.destination_path),
        )
    logger.info("%d files in %s", len(records), quoted(database.resolve()))


def show_settings() -> None:
    """Log the current settings and where they came from."""
    path = settings.SETTINGS_FILE.resolve()
    current = load_settings()
    if settings.SETTINGS_FILE.exists():
        logger.info("Settings file: %s", quoted(path))
    else:
        logger.info("Settings file: %s (not found, using defaults)", quoted(path))
    values = current.model_dump()
    width = max(len(name) for name in values) + 1
    for name, value in values.items():
        if value is None or value == {}:
            text = "(not set)"
        elif isinstance(value, dict):
            text = ", ".join(f"{udid} -> {quoted(path)}" for udid, path in value.items())
        elif isinstance(value, tuple):
            text = ", ".join(value)
        elif isinstance(value, Path):
            text = quoted(value)
        else:
            text = str(value)
        logger.info("  %-*s %s", width, f"{name}:", text)


@app.command(no_args_is_help=True)
def main(
    settings_: Annotated[
        bool, typer.Option("--settings", help="Show the current settings.")
    ] = False,
    init_db: Annotated[
        bool, typer.Option("--init-db", help="Create the database of copied files.")
    ] = False,
    list_db: Annotated[
        bool, typer.Option("--list-db", help="List the copied files recorded in the database.")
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
    report_copied: Annotated[
        bool,
        typer.Option(
            "--report-copied",
            help="List the path of each file in DIR on the iPhone that has already been "
            "copied to DEST.",
        ),
    ] = False,
    copy_small: Annotated[
        bool,
        typer.Option(
            "--copy-small",
            help="Copy files under the small_file_mb setting from DIR on the iPhone to DEST.",
        ),
    ] = False,
    copy_pictures_: Annotated[
        bool,
        typer.Option(
            "--copy-pictures",
            help="Copy files with the picture_extensions setting, and their .AAE edit files, "
            "from DIR on the iPhone to DEST.",
        ),
    ] = False,
    copy_movie_: Annotated[
        bool,
        typer.Option(
            "--copy-movie",
            help="Copy one movie file, given as DIR, from the iPhone to the folder DEST "
            "using pymobiledevice3.",
        ),
    ] = False,
    copy_dir_: Annotated[
        bool,
        typer.Option(
            "--copy-dir",
            help="Copy every file in DIR on the iPhone to DEST using pymobiledevice3, "
            "recording each in the database.",
        ),
    ] = False,
    show_meta: Annotated[
        bool,
        typer.Option(
            "--show-meta",
            help="Show the metadata of an image, given as DIR: a path on the iPhone or a "
            "file on this computer.",
        ),
    ] = False,
    find_iphone_file: Annotated[
        bool,
        typer.Option(
            "--find-iphone-file",
            help=f"Find files named DIR anywhere under {explorer.PHOTOS_DIR} on the iPhone; "
            "case does not matter and * and ? are wildcards.",
        ),
    ] = False,
    directory: Annotated[
        str | None,
        typer.Argument(
            metavar="DIR",
            help=f"Directory on the iPhone for the list and copy options "
            f"(default: {explorer.PHOTOS_DIR}); the file for --copy-movie and --show-meta; "
            "the name for --find-iphone-file; destination root for --check-dirs.",
            show_default=False,
        ),
    ] = None,
    destination: Annotated[
        Path | None,
        typer.Argument(
            metavar="DEST",
            help="Destination folder that matches DIR, for --check-copy, --report-copied, "
            "--copy-small, --copy-pictures, --copy-dir and --copy-movie (default: the destination "
            "setting plus DIR's folder under "
            f"{explorer.PHOTOS_DIR}, e.g. Photos\\202612__ for {explorer.PHOTOS_DIR}/202612__).",
            show_default=False,
        ),
    ] = None,
) -> None:
    """Copy iPhone photos to an NFS location."""
    dest_options = (
        check_copy or report_copied or copy_small or copy_pictures_ or copy_dir_ or copy_movie_
    )
    iphone_dir_options = list_iphone or list_iphone_small or list_iphone_large or dest_options
    if directory is not None and not (
        iphone_dir_options or check_dirs or show_meta or find_iphone_file
    ):
        raise typer.BadParameter(
            "DIR can only be used with --list-iphone, --list-iphone-small, "
            "--list-iphone-large, --check-copy, --report-copied, --copy-small, "
            "--copy-pictures, --copy-dir, --copy-movie, --show-meta, --find-iphone-file "
            "or --check-dirs.",
            param_hint="DIR",
        )
    if copy_movie_ and directory is None:
        raise typer.BadParameter(
            "--copy-movie needs the movie's path on the iPhone.", param_hint="DIR"
        )
    if show_meta and directory is None:
        raise typer.BadParameter("--show-meta needs the path of an image.", param_hint="DIR")
    if find_iphone_file and directory is None:
        raise typer.BadParameter(
            "--find-iphone-file needs the name of the file to find.", param_hint="DIR"
        )
    folder_dir_options = (
        list_iphone
        or list_iphone_small
        or list_iphone_large
        or check_dirs
        or check_copy
        or report_copied
        or copy_small
        or copy_pictures_
        or copy_dir_
    )
    # These options use DIR as one file or name, not a folder.
    single_dir_options = {
        "--copy-movie": copy_movie_,
        "--show-meta": show_meta,
        "--find-iphone-file": find_iphone_file,
    }
    used_single = [option for option, used in single_dir_options.items() if used]
    if used_single and (folder_dir_options or len(used_single) > 1):
        raise typer.BadParameter(
            f"{used_single[0]} uses DIR as a file or name, so it cannot be combined with "
            "other options that use DIR.",
            param_hint="DIR",
        )
    if directory is not None and check_dirs and iphone_dir_options:
        raise typer.BadParameter(
            "--check-dirs uses DIR as the destination root, so it cannot be combined with "
            "the list, check-copy, report-copied or copy options when DIR is given.",
            param_hint="DIR",
        )
    if destination is not None and not dest_options:
        raise typer.BadParameter(
            "DEST can only be used with --check-copy, --report-copied, --copy-small, "
            "--copy-pictures, --copy-dir or --copy-movie.",
            param_hint="DEST",
        )
    path = directory or explorer.PHOTOS_DIR
    if settings_:
        show_settings()
    if init_db:
        database = load_settings().database
        try:
            db.init_db(database)
        except OperationalError:
            raise fail(f"Could not create database: {quoted(database.resolve())}") from None
        logger.info("Initialized database: %s", quoted(database.resolve()))
    if list_db:
        show_database(load_settings().database)
    if check_phone:
        check_itunes()
        check_wpd_enumerator()
        check_explorer()
        check_pymobiledevice3()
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
        show_copy_status(path, resolve_dest_for_dir(destination, path))
    if report_copied:
        report_copied_files(path, resolve_dest_for_dir(destination, path))
    if copy_small:
        copy_small_files(
            path, resolve_dest_for_dir(destination, path), load_settings().small_file_bytes
        )
    if copy_pictures_:
        copy_pictures(
            path, resolve_dest_for_dir(destination, path), load_settings().picture_extensions
        )
    if copy_dir_:
        copy_dir(path, resolve_dest_for_dir(destination, path), load_settings().database)
    if copy_movie_:
        current = load_settings()
        copy_movie(path, destination, current.movie_extensions, current.database)
    if show_meta:
        show_image_metadata(path, load_settings().picture_extensions)
    if find_iphone_file:
        find_files(path)


def run() -> None:
    """Entry point: set up logging and run the CLI."""
    configure_logging()
    app(prog_name="photocopy")


if __name__ == "__main__":
    run()
