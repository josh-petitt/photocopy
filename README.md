# Photocopy

This is a small utility program written in Python to help copy iPhone photos to a NFS location.

The problem with just using File Explorer on Windows to move files is that it sometimes errors with large files.
This makes it difficult to determine where the copy left off.
Also for some files, File Explorer will only copy part of the file, resulting in a corrupted copy.

The features are:

- Works on Windows, runs in Python 3.
- Non-destructive copy, it only copies it does not delete. Files on the iPhone are only ever read.
- Verified copies. Each file is written to `<name>.partial` and renamed only once its size matches the iPhone,
  so a failed or interrupted copy never leaves a partial file under the real name.
  `--copy-dir` and `--copy-movie` also read each copy back and compare its SHA-1 hash with the iPhone's.
- Stores metadata about copied files in a SQLite database (so far `--copy-dir` and `--copy-movie` record to it).
- Manages user settings via settings.json file.

File Explorer shows the iPhone's photos in folders with the format `/DCIM/YYYYMM__`, one per month.
Paths in `photocopy` use the same format, for example `/DCIM/202303__/IMG_4089.MOV`.
The copy commands keep the same `YYYYMM__` folder structure in the destination folder.

The iPhone itself stores the files in folders such as `/DCIM/100APPLE`.
`pymobiledevice3` sees these real folders, and `--copy-dir` and `--copy-movie` find files in them by name and size.

### Edited photos

The iPhone keeps the edits of a photo outside `/DCIM`, but File Explorer shows them beside the photo.
It can show the same `.AAE` name twice. For an edited `IMG_5379.HEIC`:

| File Explorer | On the iPhone |
|---|---|
| `IMG_5379.AAE` | `/DCIM/115APPLE/IMG_5379.AAE` |
| `IMG_5379.AAE` (again) | `/PhotoData/Mutations/DCIM/115APPLE/IMG_5379/Adjustments/Adjustments.plist` |
| `IMG_E5379.HEIC` | `/PhotoData/Mutations/DCIM/115APPLE/IMG_5379/Adjustments/FullSizeRender.heic` |

`photocopy` shows and copies the second `.AAE` file as `IMG_5379 (2).AAE`.
Windows numbers such files differently, counting up over all the files copied together, for example
`IMG_5379 (1).AAE` then `IMG_5381 (2).AAE`. Copies made by Windows are recognized by their size,
whatever their number, and are not copied again.

### Requirements of each command

To use the advanced features (`--copy-dir`, `--copy-movie` and the full `--check-phone` report) you must have iTunes
or the Apple Devices app installed. This provides Apple Mobile Device Service, which allows
`pymobiledevice3` to access the iPhone. iTunes does not need to be running, and is best closed while copying.
You can use the `--check-phone` command to verify that `pymobiledevice3` is working.

The other commands use the same access as File Explorer and need only the USB driver Windows installs
for the iPhone.


## Available commands

`photocopy` uses a command line interface (CLI) for all interaction.

Output is written to stdout, so it can be piped, for example `python -m photocopy --report-copied | select -first 3`.
File paths in the output are shown in single quotes, except in the `--report-copied` report.

Most commands take an iPhone folder `<dir>`, which defaults to `/DCIM`.
The copy commands also take a destination folder `<dest folder>` that matches `<dir>`.
If `<dest folder>` is left out, it is the destination setting plus the `YYYYMM__` folder,
for example `U:\Photos\202303__` for `/DCIM/202303__`.
Each iPhone can have its own destination; see the `destinations` setting.

The following commands are supported:

Show help

    python -m photocopy --help

Show settings

    python -m photocopy --settings

Initialize the database. Run it again after updating `photocopy` to add anything an older database lacks;
existing records are kept.

    python -m photocopy --init-db

List records in the database. Each line shows when the file was copied, its size, its SHA-1 hash,
the UDID of the iPhone, and the source and destination paths.
The hash is `-` for files recorded before hashes were stored.

    python -m photocopy --list-db

Check that an iPhone is connected and give status.
Reports whether iTunes is running, checks the Portable Device Enumerator Service (`WPDBusEnum`),
looks for the iPhone in File Explorer, and checks that `pymobiledevice3` is working.

    python -m photocopy --check-phone

Check USB devices and look for iPhone or failed USB devices.

    python -m photocopy --check-usb

List the contents of a directory.

    python -m photocopy --list-iphone [dir]

List only the small files in a directory and its subdirectories. Uses settings for small size limit.

    python -m photocopy --list-iphone-small [dir]

List only the large files in a directory and its subdirectories. Uses settings for small size limit.

    python -m photocopy --list-iphone-large [dir]

Find a file on the iPhone with a specific name and output the full iPhone path.
Searches every folder in `/DCIM`. Case does not matter, and `*` and `?` can be used as wildcards,
for example `IMG_70*.HEIC`.

    python -m photocopy --find-iphone-file <name>

Show metadata about an image, such as date taken, camera, lens, dimensions, exposure and location.
`<path>` can be a path on the iPhone or a file on this computer, such as a copy in NFS storage.
Uses settings for picture file extensions.

    python -m photocopy --show-meta <path>

Checks the source and destination root folders and list directories that are not yet copied.
`<dest root>` defaults to the destination setting of the iPhone.

    python -m photocopy --check-dirs [dest root]

Checks the source and destination folders and lists files that are not yet copied.

    python -m photocopy --check-copy [iphone folder] [dest folder]

Output a report of copied files where each line is the path of a copied file.

    python -m photocopy --report-copied [iphone folder] [dest folder]

Copy small files from iphone to destination.

    python -m photocopy --copy-small [iphone folder] [dest folder]

Copy picture files from iphone to destination. Uses settings for picture file extensions.
Also copies the `.AAE` photo edit files that belong to each picture.

    python -m photocopy --copy-pictures [iphone folder] [dest folder]

Copy one movie file from iphone to destination folder, using `pymobiledevice3`.
Uses settings for movie file extensions.
After the copy is verified, including its SHA-1 hash, it is recorded in the database, which must first be created with `--init-db`.
Copying the same file again replaces its record. A file that is already copied is skipped and not recorded.

    python -m photocopy --copy-movie <iphone path> [dest folder]

Copy movie files from iphone to destination. Not yet implemented.

    python -m photocopy --copy-movies <iphone folder> <dest folder>

Copy an entire directory, using `pymobiledevice3`. Use default destination and source directory if dest folder is not provided.
First checks that `pymobiledevice3` can reach the iPhone and that the database has been created with `--init-db`.
File Explorer lists the files in the `YYYYMM__` folders; each is then matched to its real file on the iPhone by name
and size, or by size alone when the iPhone stores it under another name (shown as "stored as" in the output).
The edits of each photo are copied too; see [Edited photos](#edited-photos).
The iPhone calculates the SHA-1 hash of each file, and the copy is read back from the destination and must match it.
A copy that does not match is reported and deleted, and any existing copy is kept.
Each verified copy is recorded in the database with both hashes.
Files that are already copied, judged by their size, are skipped and not recorded.
An existing copy with a different size is replaced.
A file that is not found, or matches more than one file on the iPhone, is reported and not copied.

    python -m photocopy --copy-dir [iphone folder] [dest folder]

## Settings

Settings are read from `settings.json` in the current folder. Copy `settings.example.json` to get started.
Any setting left out uses its default.

    {
        "destination": "U:\\Photos",
        "destinations": {
            "00008110-000A1B2C3D4E5F60": "U:\\Other phone"
        },
        "database": "photocopy.db",
        "small_file_mb": 30,
        "picture_extensions": [".HEIC", ".JPG", ".PNG"],
        "movie_extensions": [".MOV"]
    }

- destination - The destination root folder, matching `/DCIM` on the iPhone. Used for every iPhone not listed
  in `destinations`. No default.
- destinations - The destination root folders of specific iPhones, by UDID. Optional.
- database - The path to the SQLite database. Default `photocopy.db`.
- small_file_mb - Files below this many MB count as small. Default 30.
- picture_extensions - The file extensions copied by `--copy-pictures`. Default `.HEIC`, `.JPG`, `.PNG`.
- movie_extensions - The file extensions copied by `--copy-movie`. Default `.MOV`.


### Different destinations for different iPhones

Add each iPhone's UDID and folder to `destinations`. Use `--check-phone` to see the UDID of the connected iPhone.
The hyphen and case of the UDID do not matter.

The destination is chosen in this order:

1. The destination folder given on the command line.
2. The connected iPhone's folder in `destinations`.
3. The `destination` setting. Leave it out to get an error, instead of a copy, for an iPhone that is not listed.

When `destinations` is used, connect only one iPhone at a time, or give the destination folder on the command line.


## About the database

The `photocopy` database is a SQLite database that stores metadata about the copied files.

The `copied_files` table contains the following fields:

- id - The record number
- device_id - The unique device identifier (UDID) of the iPhone
- source_path - The path to the file on the iPhone. For `--copy-dir` and `--copy-movie` this is the real path, such as `/DCIM/114APPLE/IMG_4359.MOV`
- destination_path - The path to the file in NFS storage
- size - The number of bytes of the file
- modified_at - When the file was last modified on the iPhone
- copied_at - When the file was copied
- phone_sha1 - The SHA-1 hash of the original file, calculated by the iPhone
- copy_sha1 - The SHA-1 hash of the copy, calculated by reading it back from NFS storage

The hashes are empty for files recorded before hashes were stored.
For the edits of a photo, `source_path` is the path in `/PhotoData/Mutations/DCIM`.

Each iPhone can have only one record per `source_path`.

The `image_metadata` table holds the EXIF metadata of copied images, one record per image.
Files without EXIF metadata, such as movies, have no record. Fields the image does not record are empty.

- copied_file_id - The `id` of the file in `copied_files`
- date_taken - When the photo was taken, in local time where it was taken
- utc_offset - The local time's offset from UTC, such as `-06:00`
- camera_make - Such as `Apple`
- camera_model - Such as `iPhone 12`
- lens_model - The lens, such as `iPhone 12 back dual wide camera 4.2mm f/1.6`
- software - The software version; the iOS version for iPhone photos
- width - The width in pixels
- height - The height in pixels
- exposure_time - The exposure time in seconds
- f_number - The aperture f-number
- iso - The ISO speed
- focal_length - The focal length in millimetres
- focal_length_35mm - The equivalent focal length in 35 mm film
- latitude - In decimal degrees, negative for south
- longitude - In decimal degrees, negative for west
- altitude - In metres, negative below sea level

Run `--init-db` again to add the `image_metadata` table or the hash fields to a database created before they existed.
Existing records are kept.

## Requirements

- Your phone must be connected via USB and unlocked.
- Uses `pywin32` for accessing iPhone files through File Explorer and for Windows device and service checks.
- Uses `pymobiledevice3` for `--copy-dir`, `--copy-movie` and the `--check-phone` report.
- Uses `exifread` for reading image metadata in `--show-meta`.
- Uses `pyproject.toml` for managing the project.
- Uses `typer` for command line interface.
- Uses `ruff` for static analysis.
- Uses `mypy` in strict mode and type hinting.
- Uses `pytest` for unit tests.
- Uses docstrings in Google style for documentation, checked by `ruff` and generated with `pydoc`.
- Uses `sqlalchemy` for ORM access to SQLite database.
- Uses `pydantic` for data validation and transformation.
- Uses builtin Python `logging` for output.

## How to install Python

Install the Python Install Manager

    winget install --name "Python Install Manager" --exact --source winget

Install Python 3.15

    py install 3.15

Create the .venv

    py -m venv .venv

Activate the virtual environment

    .\.venv\Scripts\Activate.ps1

For development, install this module into the .venv

    python -m pip install -e ".[dev]"

Run the static analysis, type checking and unit tests

    ruff check .
    mypy
    pytest

Generate the HTML documentation into the `docs` folder, then open `docs\index.html`

    python scripts/build_docs.py

Or read the documentation of a module in the terminal, or browse it all in a web browser

    python -m pydoc photocopy.device
    python -m pydoc -b
