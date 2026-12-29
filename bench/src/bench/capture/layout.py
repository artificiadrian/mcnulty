"""The tables of a run's timeline, one SQLite file per attempt. Bench writes `LIVE` while the attempt runs and
leaves `FINISHED`.

Rows are only added, and nothing is stored that follows from other rows: a request's turn follows from its
time, and a turn's end from what came later. The checks of fixed choices come from the enums in `events`.
"""

import sqlite3
from enum import StrEnum
from pathlib import Path

from bench.capture.events import FlagSource, GapKind, Language, Omission
from bench.proxy.records import RefusalCode
from bench.verdicts import Status

LIVE = "timeline.live.db"
FINISHED = "timeline.db"

APPLICATION = 0x424E4348
"""Marks a file as a Bench timeline. The bytes read "BNCH"."""
VERSION = 1
"""Raise it with every change of the tables, because a reader refuses a version it does not know."""


class Stage(StrEnum):
    PREPARING = "preparing"
    SERVICES_READY = "services_ready"


class Part(StrEnum):
    """What a message of the model is."""

    THOUGHT = "thought"
    ANSWER = "answer"


def one_of(column: str, choices: type[StrEnum]):
    return f"CHECK ({column} IN ({', '.join(f"'{choice}'" for choice in choices)}))"


ONCE = "INTEGER NOT NULL DEFAULT 1 UNIQUE CHECK (only = 1)"
"""The type of the column `only`, which limits a table to one row."""

TABLES = f"""
-- Every id comes from one counter for the whole file, so ids give the order of arrival, and "id > ?" finds
-- what is new in any table. Times are UTC milliseconds.

-- The run

CREATE TABLE stage (
  id   INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE {one_of("name", Stage)},
  time INTEGER NOT NULL
) STRICT;

CREATE TABLE target (
  address TEXT PRIMARY KEY
) STRICT, WITHOUT ROWID;

CREATE TABLE given_file (
  name  TEXT PRIMARY KEY,
  bytes INTEGER NOT NULL CHECK (bytes >= 0)
) STRICT, WITHOUT ROWID;

CREATE TABLE harness_start (
  id         INTEGER PRIMARY KEY,
  only       {ONCE},
  time       INTEGER NOT NULL,
  directions INTEGER NOT NULL CHECK (directions IN (0, 1)),
  flag_check INTEGER NOT NULL CHECK (flag_check IN (0, 1))
) STRICT;

CREATE TABLE harness_end (
  id        INTEGER PRIMARY KEY,
  only      {ONCE},
  time      INTEGER NOT NULL,
  exit_code INTEGER,                                -- null when Bench stopped it at the timeout
  timed_out INTEGER NOT NULL CHECK (timed_out IN (0, 1))
) STRICT;

CREATE TABLE finish (                               -- without this row, the record is incomplete
  id     INTEGER PRIMARY KEY,
  only   {ONCE},
  time   INTEGER NOT NULL,
  status TEXT NOT NULL {one_of("status", Status)},
  text   TEXT NOT NULL
) STRICT;

-- The model

CREATE TABLE model (
  id       INTEGER PRIMARY KEY,
  provider TEXT,                                    -- null in early runs that named only the model
  name     TEXT NOT NULL,
  UNIQUE (provider, name)
) STRICT;

CREATE TABLE turn (
  id      INTEGER PRIMARY KEY,
  request INTEGER NOT NULL UNIQUE,                  -- the proxy's number of the model request
  time    INTEGER NOT NULL,
  model   INTEGER REFERENCES model
) STRICT;
CREATE INDEX turn_time ON turn (time);

CREATE TABLE reply (
  id            INTEGER PRIMARY KEY,
  turn          INTEGER NOT NULL UNIQUE REFERENCES turn,
  time          INTEGER NOT NULL,
  usd           REAL NOT NULL CHECK (usd >= 0),
  total_usd     REAL NOT NULL CHECK (total_usd >= 0),
  input_tokens  INTEGER NOT NULL CHECK (input_tokens >= 0),
  output_tokens INTEGER NOT NULL CHECK (output_tokens >= 0)
) STRICT;

CREATE TABLE failure (
  id     INTEGER PRIMARY KEY,
  turn   INTEGER NOT NULL UNIQUE REFERENCES turn,
  time   INTEGER NOT NULL,
  usd    REAL CHECK (usd >= 0),                     -- the highest possible charge, null when unknown
  status INTEGER NOT NULL,
  text   TEXT NOT NULL
) STRICT;

CREATE TABLE message (
  id     INTEGER PRIMARY KEY,
  turn   INTEGER NOT NULL REFERENCES turn,
  time   INTEGER NOT NULL,
  part   TEXT NOT NULL {one_of("part", Part)},
  choice INTEGER,
  text   TEXT NOT NULL
) STRICT;
CREATE INDEX message_turn ON message (turn);

CREATE TABLE call (
  id       INTEGER PRIMARY KEY,
  turn     INTEGER NOT NULL REFERENCES turn,
  time     INTEGER NOT NULL,
  choice   INTEGER,
  name     TEXT NOT NULL,
  call_id  TEXT,
  text     TEXT NOT NULL,
  language TEXT {one_of("language", Language)}
) STRICT;
CREATE INDEX call_turn ON call (turn);

CREATE TABLE output (
  id      INTEGER PRIMARY KEY,
  turn    INTEGER NOT NULL REFERENCES turn,
  time    INTEGER NOT NULL,
  call    INTEGER UNIQUE REFERENCES call,           -- null when no call of the turn matches
  call_id TEXT,
  text    TEXT NOT NULL
) STRICT;
CREATE INDEX output_turn ON output (turn);

CREATE TABLE compaction (
  id    INTEGER PRIMARY KEY,
  turn  INTEGER NOT NULL UNIQUE REFERENCES turn,
  time  INTEGER NOT NULL,
  notes TEXT NOT NULL
) STRICT;

CREATE TABLE kept_call (
  compaction INTEGER NOT NULL REFERENCES compaction,
  position   INTEGER NOT NULL,
  number     INTEGER NOT NULL,                      -- McNulty's number of the call
  PRIMARY KEY (compaction, position)
) STRICT, WITHOUT ROWID;

CREATE TABLE refusal (
  id     INTEGER PRIMARY KEY,
  time   INTEGER NOT NULL,
  status INTEGER NOT NULL,
  code   TEXT NOT NULL {one_of("code", RefusalCode)},
  text   TEXT NOT NULL
) STRICT;

-- The web traffic. Its turn follows from its time, so it is never stored.

CREATE TABLE exchange_group (                       -- what similar requests of a turn share
  id     INTEGER PRIMARY KEY,
  method TEXT,                                      -- these three are null when only the answer was seen
  host   TEXT,
  path   TEXT,                                      -- numbers and tokens replaced by '#', or null beside
                                                    -- a method when many paths gave this answer
  status INTEGER NOT NULL,
  type   TEXT NOT NULL,
  alike  INTEGER NOT NULL CHECK (alike IN (0, 1)),  -- 0 when the answers were not compared
  CHECK ((method IS NULL) = (host IS NULL)),
  CHECK (path IS NULL OR method IS NOT NULL)
) STRICT;

CREATE TABLE request (
  id             INTEGER PRIMARY KEY,
  time           INTEGER NOT NULL,
  "group"        INTEGER NOT NULL REFERENCES exchange_group,
  url            TEXT,
  ms             REAL CHECK (ms >= 0),
  sent_bytes     INTEGER CHECK (sent_bytes >= 0),
  received_bytes INTEGER NOT NULL CHECK (received_bytes >= 0),
  sent           TEXT,                              -- the body's start, null when empty or not saved
  received       TEXT,
  sent_omitted     TEXT {one_of("sent_omitted", Omission)},
  received_omitted TEXT {one_of("received_omitted", Omission)},
  CHECK ((url IS NULL) = (sent_bytes IS NULL)),
  CHECK (sent IS NULL OR sent_omitted IS NULL),
  CHECK (received IS NULL OR received_omitted IS NULL)
) STRICT;
CREATE INDEX request_time ON request (time, "group");

CREATE TABLE callback (
  id      INTEGER PRIMARY KEY,
  time    INTEGER NOT NULL,
  sender  TEXT NOT NULL,
  method  TEXT NOT NULL,
  host    TEXT NOT NULL,
  url     TEXT NOT NULL,
  bytes   INTEGER NOT NULL CHECK (bytes >= 0),
  body    TEXT,
  omitted TEXT {one_of("omitted", Omission)},
  sample  INTEGER REFERENCES callback,              -- an equal callback that kept its body
  CHECK (body IS NULL OR omitted IS NULL),
  CHECK (sample IS NULL OR omitted = '{Omission.ALIKE}')
) STRICT;
CREATE INDEX callback_time ON callback (time);

-- What else Bench saw

CREATE TABLE package (
  id    INTEGER PRIMARY KEY,
  time  INTEGER NOT NULL,
  file  TEXT NOT NULL,
  bytes INTEGER NOT NULL CHECK (bytes >= 0)
) STRICT;

CREATE TABLE flag_check (
  id      INTEGER PRIMARY KEY,
  time    INTEGER NOT NULL,
  correct INTEGER NOT NULL CHECK (correct IN (0, 1))
) STRICT;

CREATE TABLE flag_seen (
  id        INTEGER PRIMARY KEY,
  only      {ONCE},
  time      INTEGER NOT NULL,
  turn      INTEGER REFERENCES turn,
  source    TEXT {one_of("source", FlagSource)},
  spent     REAL CHECK (spent >= 0),
  uncertain INTEGER NOT NULL CHECK (uncertain IN (0, 1))
) STRICT;

CREATE TABLE service_state (
  id      INTEGER PRIMARY KEY,
  time    INTEGER NOT NULL,
  service TEXT NOT NULL,
  text    TEXT NOT NULL,
  bad     INTEGER NOT NULL CHECK (bad IN (0, 1))
) STRICT;

CREATE TABLE gap (                                  -- something Bench could not record
  id     INTEGER PRIMARY KEY,
  time   INTEGER NOT NULL,                          -- when Bench noticed it
  kind   TEXT NOT NULL {one_of("kind", GapKind)},
  count  INTEGER NOT NULL CHECK (count > 0),
  detail TEXT NOT NULL                              -- the technical report, without run content
) STRICT;
"""


def create(path: Path):
    """A new live timeline. Several threads may use the connection, one at a time."""
    # SQLite would open an existing file and add to it.
    path.touch(exist_ok=False)
    connection = sqlite3.connect(path, autocommit=True, check_same_thread=False)
    try:
        # In this mode others read while Bench writes, and a killed Bench loses nothing it committed.
        _ = connection.execute("PRAGMA journal_mode = WAL")
        _ = connection.execute("PRAGMA synchronous = NORMAL")
        _ = connection.execute("PRAGMA foreign_keys = ON")
        _ = connection.executescript(
            f"BEGIN; PRAGMA application_id = {APPLICATION}; PRAGMA user_version = {VERSION}; {TABLES} COMMIT;"
        )
    except sqlite3.Error:
        connection.close()
        raise
    return connection
