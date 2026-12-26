# Photocopy

This is a small utility program written in Python to help copy iPhone photos to a NFS location.

The problem with just using File Explorer on Windows to move files is that it sometimes errors with large files.
This makes it difficult to determine where the copy left off.
Also for some files, File Explorer will only copy part of the file, resulting in a corrupted copy.

The features are:

- Works on Windows, runs in Python 3.
- Non-destructive copy, it only copies it does not delete.
- Stores copied files in to metadata in SQLite database.
- Manages user settings via settings.json file.

The iPhone stores files in folders with the following format `/DCIM/YYYYMM__`.
The copy commands will keep the same `YYYYMM__` folder structure in the destination folder.


## Available commands

`photocopy` uses a command line interface (CLI) for all interaction.

The following commands are supported:

Show help

    python -m photocopy --help

Show settings

    python -m photocopy --settings

Initialize the database

    python -m photocopy --init-db

Check that an iPhone is connected and give status

    python -m photocopy --check-phone

Check USB devices and look for iPhone or failed USB devices

    python -m photocopy --check-usb

List the contents of a directory

    python -m photocopy --list-iphone <dir>

List only the small files in a directory. Uses settings for small size limit.

    python -m photocopy --list-iphone-small

List only the large files in a directory. Uses settings for small size limit.

    python -m photocopy --list-iphone-large

Checks the source and destination root folders and list directories that are not yet copied.

    python -m photocopy --check-dirs <dest root>

Checks the source and destination folders and lists files that are not yet copied.

    python -m photocopy --check-copy <iphone folder> <dest folder>


## About the database

The `photocopy` database is a SQLite database that stores metadata about the copied files.

The `files` table contains the following fields:

- path - The path to the file in NFS storage
- size - The number of bytes of the file

## Requirements

- Your phone must be connected via USB and unlocked.
- Uses `pymobiledevice3` for accessing iPhone files.
- Uses `project.toml` for managing the project.
- Uses `typer` for command line interface.
- Uses `ruff` for static analysis.
- Uses `mypy` and type hinting.
- Uses `pytest` for unit tests.
- Uses `sqlalchemy` for ORM access to SQLite database.
- Uses `pydantic` for data validation and transfomation.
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

