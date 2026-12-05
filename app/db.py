"""SQLite helpers. Plain functions, no ORM. The schema lives in schema.sql."""
from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def connect(path: str = ":memory:", check_same_thread: bool = False) -> sqlite3.Connection:
    """Open (and if needed create) the database.

    check_same_thread is off because the Streamlit confirm screen reruns the script on a
    different thread each time while holding one connection. Only one script run touches
    the connection at a time, which is what sqlite3 needs.
    """
    con = sqlite3.connect(path, check_same_thread=check_same_thread)
    con.row_factory = sqlite3.Row
    exists = con.execute(
        "select 1 from sqlite_master where type='table' and name='users'"
    ).fetchone()
    if not exists:
        con.executescript(SCHEMA_PATH.read_text())
    return con


def add_user(con: sqlite3.Connection, user_id: str, name: str, role: str,
             department: str = "digital_engineering") -> None:
    con.execute(
        "insert or ignore into users(id, name, role, department) values (?,?,?,?)",
        (user_id, name, role, department),
    )
    con.commit()
