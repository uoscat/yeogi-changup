"""읽기 전용 SQLite 접근.

- 연결 URI: file:...?mode=ro&immutable=1 → 쓰기·잠금·WAL이 없다.
- 도구 호출마다 짧은 연결을 열고 닫는다(수십 µs). MCP 서버는 동기 도구를 작업 스레드에서
  돌리므로, 스레드 간에 연결을 공유하지 않는 편이 단순하고 안전하다.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator

from . import config


class DatabaseMissing(RuntimeError):
    pass


@contextmanager
def session(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    target = (path or config.db_path()).resolve()
    if not target.is_file():
        raise DatabaseMissing(f"진단 DB 파일이 없습니다: {target}")
    con = sqlite3.connect(target.as_uri() + "?mode=ro&immutable=1", uri=True)
    con.row_factory = sqlite3.Row
    try:
        yield con
    finally:
        con.close()


def rows(con: sqlite3.Connection, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
    return con.execute(sql, tuple(params)).fetchall()


def one(con: sqlite3.Connection, sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
    return con.execute(sql, tuple(params)).fetchone()
