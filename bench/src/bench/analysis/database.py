"""Opens a run's timeline for reading. Every read opens the file, looks at one state of it and closes it,
because an open read would make a live file grow."""

import sqlite3
from collections.abc import Generator, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import BeforeValidator, TypeAdapter

from bench.capture.layout import APPLICATION, FINISHED, LIVE, VERSION
from bench.capture.timeline import EPOCH, MILLISECOND
from bench.saved.archive import is_file


class LayoutError(ValueError):
    """The file is no timeline that this Bench can read."""


def from_milliseconds(value: int):
    return EPOCH + timedelta(milliseconds=value)


def to_milliseconds(time: datetime):
    return (time - EPOCH) // MILLISECOND


type Moment = Annotated[datetime, BeforeValidator(from_milliseconds)]
"""A time as the file holds it."""


@lru_cache
def adapter[T](shape: type[T]) -> TypeAdapter[T]:
    return TypeAdapter(shape)


@dataclass(frozen=True, slots=True)
class Database:
    """One state of a timeline."""

    connection: sqlite3.Connection

    def rows[T](self, shape: type[T], query: str, *values: object) -> Iterator[T]:
        """The rows of a query, each checked against `shape`, a named tuple of its columns."""
        read = adapter(shape).validate_python
        return map(read, self.connection.execute(query, values))

    def numbers(self, query: str, *values: object) -> Iterator[tuple[int, ...]]:
        """The rows of a query for whole numbers that can never be null. For many rows, which need no check
        beyond that of the table."""
        return self.connection.execute(query, values)

    def durations(self, query: str, *values: object) -> Iterator[tuple[int, float]]:
        """The same for a query that asks for an id and a number of milliseconds."""
        return self.connection.execute(query, values)


def locate(run_dir: Path):
    """The file that holds an attempt's timeline. The finished one is complete once it exists."""
    finished = run_dir / FINISHED
    return finished if is_file(finished) else run_dir / LIVE


def check_layout(database: Database, path: Path):
    def read(pragma: str):
        [(value,)] = database.numbers(f"PRAGMA {pragma}")
        return value

    if not read("schema_version"):
        # Bench has just made the file, or was killed right then.
        raise FileNotFoundError(path)
    if read("application_id") != APPLICATION:
        message = f"{path} is no Bench timeline"
        raise LayoutError(message)
    if (version := read("user_version")) != VERSION:
        message = f"{path} has layout {version}, and this Bench reads layout {VERSION}"
        raise LayoutError(message)


@contextmanager
def open_timeline(run_dir: Path) -> Generator[Database]:
    path = locate(run_dir)
    if not is_file(path):
        raise FileNotFoundError(path)
    with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True, autocommit=True)) as found:
        _ = found.execute("BEGIN")
        database = Database(found)
        check_layout(database, path)
        if path.name == FINISHED or not is_file(run_dir / FINISHED):
            yield database
            return
    # The attempt ended while its live file was opened, which can then lack its newest part.
    with open_timeline(run_dir) as finished:
        yield finished
