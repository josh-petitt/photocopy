# Photocopy

This is a small utility program written in Python to help copy iPhone photos to a NFS location.

The features are:

- Works on Windows, runs in Python 3.
- Non-destructive copy, it only copies it does not delete.
- Stores copied files in to metadata in SQLite database.
- Manages user settings via settings.json file.

## Available commands

`photocopy` uses a command line interface (CLI) for all interaction.

The following commands are supported:

Show help

    python -m photocopy --help

Initialize the database

    python -m photocopy --init-db

Check that an iPhone is connected and give status

    python -m photocopy --check-phone

Check USB devices and look for iPhone or failed USB devices

    python -m photocopy --check-usb

List the contents of a directory

    python -m photocopy --list <dir>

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

