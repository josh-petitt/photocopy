"""Copy files from the iPhone to the destination, verifying each copy."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

from photocopy.explorer import PhoneReader

PARTIAL_SUFFIX = ".partial"


class CopyError(Exception):
    """A copy did not complete."""


@contextmanager
def verified_file(destination: Path, size: int) -> Iterator[BinaryIO]:
    """Open a file to write a copy of ``size`` bytes to ``destination``.

    The copy is written to ``<destination>.partial`` and renamed only once exactly
    ``size`` bytes are written, so ``destination`` is never a partial copy. On any
    error, including Ctrl+C, the partial file is removed.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + PARTIAL_SUFFIX)
    try:
        with partial.open("wb") as file:
            yield file
        written = partial.stat().st_size
        if written != size:
            raise CopyError(f"read {written} of {size} bytes")
        partial.replace(destination)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


def copy_file(
    reader: PhoneReader, source: str, destination: Path, size: int, source_id: str = ""
) -> None:
    """Copy ``source`` on the iPhone (the item ``source_id``, if given) to ``destination``."""
    with verified_file(destination, size) as file:
        for chunk in reader.read(source, source_id):
            file.write(chunk)
