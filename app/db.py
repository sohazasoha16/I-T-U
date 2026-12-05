"""SQLite helpers. Plain functions, no ORM. The schema lives in schema.sql."""
from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def connect(path: str = ":memory:") -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    exists = con.execute(
        "select 1 from sqlite_master where type='table' and name='users'"
    ).fetchone()
    if not exists:
        con.executescript(SCHEMA_PATH.read_text())
    return con


def add_user(con: sqlite3.Connection, user_id: str, name: str, role: str,
             department: str = "mining_ops") -> None:
    con.execute(
        "insert or ignore into users(id, name, role, department) values (?,?,?,?)",
        (user_id, name, role, department),
    )
    con.commit()
