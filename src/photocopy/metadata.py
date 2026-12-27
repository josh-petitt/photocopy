"""Read the EXIF metadata of an image, such as date taken, camera and location."""

import io
from dataclasses import dataclass, fields
from datetime import datetime
from fractions import Fraction
from typing import Any

import exifread


@dataclass(frozen=True)
class Exif:
    """The main EXIF values of an image; None where the image does not record one.

    Attributes:
        date_taken: Local time where the photo was taken.
        utc_offset: The local time's offset from UTC, such as "-06:00", when recorded.
        camera_make: Such as "Apple".
        camera_model: Such as "iPhone 12".
        lens_model: Such as "iPhone 12 back dual wide camera 4.2mm f/1.6".
        software: The software version; the iOS version for iPhone photos.
        width: Pixels.
        height: Pixels.
        exposure_time: Seconds.
        f_number: The aperture f-number.
        iso: The ISO speed.
        focal_length: Millimetres.
        focal_length_35mm: The equivalent focal length in 35 mm film.
        latitude: Decimal degrees, negative for south.
        longitude: Decimal degrees, negative for west.
        altitude: Metres, negative below sea level.
    """

    date_taken: datetime | None = None
    utc_offset: str | None = None
    camera_make: str | None = None
    camera_model: str | None = None
    lens_model: str | None = None
    software: str | None = None
    width: int | None = None
    height: int | None = None
    exposure_time: float | None = None
    f_number: float | None = None
    iso: int | None = None
    focal_length: float | None = None
    focal_length_35mm: int | None = None
    latitude: float | None = None
    longitude: float | None = None
    altitude: float | None = None

    def is_empty(self) -> bool:
        """Return whether the image records none of the values."""
        return all(getattr(self, f.name) is None for f in fields(self))


def read_tags(data: bytes) -> dict[str, Any]:
    """Return the EXIF tags of an image (JPEG, HEIC, PNG and others), or {} if it has none."""
    return exifread.process_file(io.BytesIO(data), details=False, extract_thumbnail=False)


def _first(tags: dict[str, Any], name: str) -> Any:
    """Return the first value of a tag, or None if the tag is missing or empty."""
    tag = tags.get(name)
    return tag.values[0] if tag is not None and len(tag.values) > 0 else None


def _text(tags: dict[str, Any], name: str) -> str | None:
    """Return a tag as stripped text, or None if it is missing or blank."""
    tag = tags.get(name)
    text = str(tag).strip() if tag is not None else ""
    return text or None


def _float(tags: dict[str, Any], name: str) -> float | None:
    """Return the first value of a tag as a float, or None if it is missing."""
    value = _first(tags, name)
    return None if value is None else float(value)


def _int(tags: dict[str, Any], name: str) -> int | None:
    """Return the first value of a tag as an int, or None if it is missing."""
    value = _first(tags, name)
    return None if value is None else int(value)


def _date_taken(tags: dict[str, Any]) -> datetime | None:
    """Return when the photo was taken, or None if not recorded or not a valid date."""
    text = _text(tags, "EXIF DateTimeOriginal") or _text(tags, "Image DateTime")
    try:
        return datetime.strptime(text, "%Y:%m:%d %H:%M:%S") if text else None
    except ValueError:
        return None


def _degrees(tags: dict[str, Any], name: str) -> float | None:
    """Return a GPS coordinate in decimal degrees, negative for south and west."""
    tag = tags.get(f"GPS {name}")
    if tag is None or len(tag.values) != 3:
        return None
    parts = [float(part) for part in tag.values]
    degrees = parts[0] + parts[1] / 60 + parts[2] / 3600
    return -degrees if _text(tags, f"GPS {name}Ref") in ("S", "W") else degrees


def _altitude(tags: dict[str, Any]) -> float | None:
    """Return the GPS altitude in metres, negative below sea level."""
    altitude = _float(tags, "GPS GPSAltitude")
    if altitude is None:
        return None
    return -altitude if _int(tags, "GPS GPSAltitudeRef") == 1 else altitude


def extract(tags: dict[str, Any]) -> Exif:
    """Return the main values from EXIF tags read by ``read_tags``."""
    return Exif(
        date_taken=_date_taken(tags),
        utc_offset=_text(tags, "EXIF OffsetTimeOriginal"),
        camera_make=_text(tags, "Image Make"),
        camera_model=_text(tags, "Image Model"),
        lens_model=_text(tags, "EXIF LensModel"),
        software=_text(tags, "Image Software"),
        width=_int(tags, "EXIF ExifImageWidth"),
        height=_int(tags, "EXIF ExifImageLength"),
        exposure_time=_float(tags, "EXIF ExposureTime"),
        f_number=_float(tags, "EXIF FNumber"),
        iso=_int(tags, "EXIF ISOSpeedRatings"),
        focal_length=_float(tags, "EXIF FocalLength"),
        focal_length_35mm=_int(tags, "EXIF FocalLengthIn35mmFilm"),
        latitude=_degrees(tags, "GPSLatitude"),
        longitude=_degrees(tags, "GPSLongitude"),
        altitude=_altitude(tags),
    )


def _number(value: float) -> str:
    """Format a number without needless decimals: 1.8, 20, 3.99."""
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _camera(exif: Exif) -> str | None:
    """Return the make and model, such as "Apple iPhone 7", without repeating the make."""
    make, model = exif.camera_make, exif.camera_model
    if make and model and model.startswith(make):
        return model
    return " ".join(filter(None, [make, model])) or None


def _exposure(exif: Exif) -> str | None:
    """Return the exposure, such as "1/496 s, f/1.8, ISO 20"."""
    parts = []
    if exif.exposure_time is not None:
        seconds = exif.exposure_time
        fraction = Fraction(seconds).limit_denominator(100_000)
        parts.append(f"{fraction} s" if seconds < 1 else f"{_number(seconds)} s")
    if exif.f_number is not None:
        parts.append(f"f/{_number(exif.f_number)}")
    if exif.iso is not None:
        parts.append(f"ISO {exif.iso}")
    return ", ".join(parts) or None


def _focal_length(exif: Exif) -> str | None:
    """Return the focal length, such as "3.99 mm (69 mm in 35 mm film)"."""
    if exif.focal_length is None:
        return None
    text = f"{_number(exif.focal_length)} mm"
    if exif.focal_length_35mm is not None:
        text += f" ({exif.focal_length_35mm} mm in 35 mm film)"
    return text


def _location(exif: Exif) -> str | None:
    """Return the location, such as "37.44993, -93.19422 (altitude 350 m)"."""
    if exif.latitude is None or exif.longitude is None:
        return None
    text = f"{exif.latitude:.5f}, {exif.longitude:.5f}"
    if exif.altitude is not None:
        text += f" (altitude {exif.altitude:.0f} m)"
    return text


def describe(exif: Exif) -> list[tuple[str, str]]:
    """Return the values as readable (label, value) pairs, leaving out missing ones."""
    date = None
    if exif.date_taken is not None:
        date = f"{exif.date_taken:%Y-%m-%d %H:%M:%S}"
        if exif.utc_offset:
            date += f" {exif.utc_offset}"
    dimensions = f"{exif.width} x {exif.height}" if exif.width and exif.height else None
    pairs = [
        ("Date taken", date),
        ("Camera", _camera(exif)),
        ("Lens", exif.lens_model),
        ("Dimensions", dimensions),
        ("Exposure", _exposure(exif)),
        ("Focal length", _focal_length(exif)),
        ("Software", exif.software),
        ("Location", _location(exif)),
    ]
    return [(label, value) for label, value in pairs if value]


def summarize(tags: dict[str, Any]) -> list[tuple[str, str]]:
    """Return the main metadata from EXIF tags as readable (label, value) pairs."""
    return describe(extract(tags))
