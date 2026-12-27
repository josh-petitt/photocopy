from pathlib import Path

import pytest

from photocopy.settings import Settings, SettingsError, load_settings


def test_missing_file_uses_defaults(tmp_path: Path) -> None:
    assert load_settings(tmp_path / "settings.json") == Settings()
    assert Settings().destination is None
    assert Settings().database == Path("photocopy.db")


def test_load(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(r'{"destination": "\\\\nas\\photos", "database": "photos.db"}')
    settings = load_settings(path)
    assert settings.destination == Path(r"\\nas\photos")
    assert settings.database == Path("photos.db")


def test_example_file_is_valid() -> None:
    example = Path(__file__).parent.parent / "settings.example.json"
    assert load_settings(example).destination == Path(r"\\nas\photos")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("{not json", "Invalid settings"),
        ('{"destintion": "x"}', "destintion: Extra inputs are not permitted"),
        ('{"database": 5}', "database:"),
    ],
)
def test_invalid(tmp_path: Path, text: str, message: str) -> None:
    path = tmp_path / "settings.json"
    path.write_text(text)
    with pytest.raises(SettingsError, match=message):
        load_settings(path)


def test_small_file_limit(tmp_path: Path) -> None:
    assert Settings().small_file_bytes == 30_000_000
    path = tmp_path / "settings.json"
    path.write_text('{"small_file_mb": 50}')
    assert load_settings(path).small_file_bytes == 50_000_000


@pytest.mark.parametrize("value", ["0", "-5", '"big"'])
def test_small_file_limit_invalid(tmp_path: Path, value: str) -> None:
    path = tmp_path / "settings.json"
    path.write_text(f'{{"small_file_mb": {value}}}')
    with pytest.raises(SettingsError, match="small_file_mb"):
        load_settings(path)


def test_extension_defaults() -> None:
    assert Settings().picture_extensions == (".HEIC", ".JPG", ".PNG")
    assert Settings().movie_extensions == (".MOV",)


def test_extensions_are_upper_cased(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"picture_extensions": [".heic", ".Jpeg"], "movie_extensions": [".mov"]}')
    settings = load_settings(path)
    assert settings.picture_extensions == (".HEIC", ".JPEG")
    assert settings.movie_extensions == (".MOV",)


@pytest.mark.parametrize("value", ['["HEIC"]', '["."]', '".HEIC"'])
def test_invalid_extensions(tmp_path: Path, value: str) -> None:
    path = tmp_path / "settings.json"
    path.write_text(f'{{"picture_extensions": {value}}}')
    with pytest.raises(SettingsError, match="picture_extensions"):
        load_settings(path)
