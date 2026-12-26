"""User settings, read from settings.json."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, PositiveInt, ValidationError

from photocopy.db import DEFAULT_DATABASE

SETTINGS_FILE = Path("settings.json")


class SettingsError(Exception):
    """The settings file could not be read or is invalid."""


class Settings(BaseModel):
    """Settings from settings.json; missing keys use their defaults."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    destination: Path | None = None
    database: Path = DEFAULT_DATABASE
    small_file_mb: PositiveInt = 100  # Files below this many MB count as small.

    @property
    def small_file_bytes(self) -> int:
        return self.small_file_mb * 1_000_000


def load_settings(path: Path = SETTINGS_FILE) -> Settings:
    """Read settings from ``path``, or return the defaults if it does not exist."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Settings()
    except OSError as exc:
        raise SettingsError(f"Could not read {path}: {exc.strerror}") from exc
    try:
        return Settings.model_validate_json(text)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(map(str, error['loc'])) or 'file'}: {error['msg']}"
            for error in exc.errors()
        )
        raise SettingsError(f"Invalid settings in {path}: {problems}") from exc
