import struct
from dataclasses import dataclass, field
from datetime import datetime
from fractions import Fraction
from typing import Any

from photocopy import metadata


@dataclass
class Tag:
    """Stands in for an exifread IfdTag."""

    values: list[Any] = field(default_factory=list)
    text: str = ""

    def __str__(self) -> str:
        return self.text or str(self.values[0])


# Tags as read from a real iPhone 7 photo.
IPHONE_TAGS: dict[str, Any] = {
    "Image Make": Tag(text="Apple"),
    "Image Model": Tag(text="iPhone 7"),
    "Image Software": Tag(text="12.0"),
    "EXIF DateTimeOriginal": Tag(text="2018:10:21 13:41:58"),
    "EXIF LensModel": Tag(text="iPhone 7 back camera 3.99mm f/1.8"),
    "EXIF ExifImageWidth": Tag([1473]),
    "EXIF ExifImageLength": Tag([3024]),
    "EXIF ExposureTime": Tag([Fraction(1, 496)]),
    "EXIF FNumber": Tag([Fraction(9, 5)]),
    "EXIF ISOSpeedRatings": Tag([20]),
    "EXIF FocalLength": Tag([Fraction(399, 100)]),
    "EXIF FocalLengthIn35mmFilm": Tag([69]),
    "GPS GPSLatitude": Tag([37, 26, Fraction(1494, 25)]),
    "GPS GPSLatitudeRef": Tag(text="N"),
    "GPS GPSLongitude": Tag([93, 11, Fraction(196, 5)]),
    "GPS GPSLongitudeRef": Tag(text="W"),
    "GPS GPSAltitude": Tag([Fraction(1216661, 3477)]),
    "GPS GPSAltitudeRef": Tag([0]),
}


def test_summarize_iphone_photo() -> None:
    assert metadata.summarize(IPHONE_TAGS) == [
        ("Date taken", "2018-10-21 13:41:58"),
        ("Camera", "Apple iPhone 7"),
        ("Lens", "iPhone 7 back camera 3.99mm f/1.8"),
        ("Dimensions", "1473 x 3024"),
        ("Exposure", "1/496 s, f/1.8, ISO 20"),
        ("Focal length", "3.99 mm (69 mm in 35 mm film)"),
        ("Software", "12.0"),
        ("Location", "37.44993, -93.19422 (altitude 350 m)"),
    ]


def test_summarize_details() -> None:
    tags: dict[str, Any] = {
        "Image Make": Tag(text="Canon"),
        "Image Model": Tag(text="Canon EOS R5"),  # Model already names the maker.
        "EXIF DateTimeOriginal": Tag(text="2026:12:01 09:05:00"),
        "EXIF OffsetTimeOriginal": Tag(text="+01:00"),
        "EXIF ExposureTime": Tag([Fraction(2)]),
        "GPS GPSLatitude": Tag([33, 51, 0]),
        "GPS GPSLatitudeRef": Tag(text="S"),
        "GPS GPSLongitude": Tag([151, 12, 0]),
        "GPS GPSLongitudeRef": Tag(text="E"),
    }
    assert metadata.summarize(tags) == [
        ("Date taken", "2026-12-01 09:05:00 +01:00"),
        ("Camera", "Canon EOS R5"),
        ("Exposure", "2 s"),
        ("Location", "-33.85000, 151.20000"),
    ]


def test_summarize_nothing() -> None:
    assert metadata.summarize({}) == []


def jpeg_with_exif(make: str, model: str) -> bytes:
    """Build a minimal JPEG whose EXIF data has only a camera make and model."""
    strings = [(0x010F, make.encode() + b"\0"), (0x0110, model.encode() + b"\0")]
    data_start = 8 + 2 + 12 * len(strings) + 4
    entries, data = b"", b""
    for tag, value in strings:
        entries += struct.pack("<HHII", tag, 2, len(value), data_start + len(data))
        data += value
    tiff = b"II*\x00" + struct.pack("<I", 8) + struct.pack("<H", len(strings)) + entries
    tiff += struct.pack("<I", 0) + data
    app1 = b"Exif\x00\x00" + tiff
    return b"\xff\xd8\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xd9"


def test_read_tags_from_image_bytes() -> None:
    tags = metadata.read_tags(jpeg_with_exif("Apple", "iPhone 12"))
    assert metadata.summarize(tags) == [("Camera", "Apple iPhone 12")]


def test_read_tags_without_exif() -> None:
    assert metadata.read_tags(b"\xff\xd8\xff\xd9") == {}


def test_extract_iphone_photo() -> None:
    exif = metadata.extract(IPHONE_TAGS)
    assert exif.date_taken == datetime(2018, 10, 21, 13, 41, 58)
    assert exif.utc_offset is None
    assert (exif.camera_make, exif.camera_model) == ("Apple", "iPhone 7")
    assert (exif.width, exif.height) == (1473, 3024)
    assert exif.exposure_time == 1 / 496
    assert (exif.f_number, exif.iso, exif.focal_length) == (1.8, 20, 3.99)
    assert exif.focal_length_35mm == 69
    assert exif.latitude is not None and round(exif.latitude, 5) == 37.44993
    assert exif.longitude is not None and round(exif.longitude, 5) == -93.19422
    assert exif.altitude is not None and round(exif.altitude) == 350
    assert not exif.is_empty()


def test_extract_below_sea_level() -> None:
    tags: dict[str, Any] = {"GPS GPSAltitude": Tag([Fraction(28)]), "GPS GPSAltitudeRef": Tag([1])}
    assert metadata.extract(tags).altitude == -28


def test_extract_nothing() -> None:
    assert metadata.extract({}).is_empty()
