"""User settings, read from settings.json."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, PositiveInt, ValidationError, field_validator

from photocopy.db import DEFAULT_DATABASE

SETTINGS_FILE = Path("settings.json")


class SettingsError(Exception):
    """The settings file could not be read or is invalid."""


class Settings(BaseModel):
    """Settings from settings.json; missing keys use their defaults.

    Attributes:
        destination: The destination root folder, matching /DCIM on the iPhone.
        database: The path to the SQLite database.
        small_file_mb: Files below this many MB count as small.
        picture_extensions: The upper-case file extensions copied by --copy-pictures.
        movie_extensions: The upper-case file extensions copied by --copy-movie.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    destination: Path | None = None
    database: Path = DEFAULT_DATABASE
    small_file_mb: PositiveInt = 30
    picture_extensions: tuple[str, ...] = (".HEIC", ".JPG", ".PNG")
    movie_extensions: tuple[str, ...] = (".MOV",)

    @field_validator("picture_extensions", "movie_extensions")
    @classmethod
    def _normalize_extensions(cls, extensions: tuple[str, ...]) -> tuple[str, ...]:
        """Upper-case each extension, so matching ignores case; each must start with "."."""
        for extension in extensions:
            if not extension.startswith(".") or len(extension) < 2:
                raise ValueError(f'"{extension}" is not an extension like ".HEIC"')
        return tuple(extension.upper() for extension in extensions)

    @property
    def small_file_bytes(self) -> int:
        """The small file limit in bytes (1 MB is 1,000,000 bytes)."""
        return self.small_file_mb * 1_000_000


def load_settings(path: Path = SETTINGS_FILE) -> Settings:
    """Read settings from ``path``, or return the defaults if it does not exist."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Settings()
    except OSError as exc:
        raise SettingsError(f"Could not read '{path}': {exc.strerror}") from exc
    try:
        return Settings.model_validate_json(text)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(map(str, error['loc'])) or 'file'}: {error['msg']}"
            for error in exc.errors()
        )
        raise SettingsError(f"Invalid settings in '{path}': {problems}") from exc
