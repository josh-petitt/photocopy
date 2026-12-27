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


def test_destinations_by_phone(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    old = "0123456789abcdef0123456789abcdef01234567"
    path.write_text(
        '{"destination": "other", "destinations": '
        f'{{"00008101001125d42e81001e": "mine", "{old.upper()}": "old"}}}}'
    )
    settings = load_settings(path)
    assert settings.destination_for_phone("00008101-001125D42E81001E") == Path("mine")
    assert settings.destination_for_phone(old) == Path("old")
    assert settings.destination_for_phone("00008110-000A1B2C3D4E5F60") == Path("other")
    assert Settings().destination_for_phone(old) is None


@pytest.mark.parametrize(
    ("destinations", "message"),
    [
        ('{"my phone": "a"}', "is not a UDID"),
        (
            '{"00008101-001125D42E81001E": "a", "00008101001125D42E81001E": "b"}',
            "more than once",
        ),
    ],
)
def test_invalid_destinations(tmp_path: Path, destinations: str, message: str) -> None:
    path = tmp_path / "settings.json"
    path.write_text(f'{{"destinations": {destinations}}}')
    with pytest.raises(SettingsError, match=message):
        load_settings(path)
