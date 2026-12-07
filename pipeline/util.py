"""파이프라인 공통 도구: 실행 문맥, 표 파일 읽기(인코딩·구분자 자동), 열 이름 매핑, 작업 DB, 지표·리포트."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator

from . import config


class StepError(RuntimeError):
    """사용자가 고칠 수 있는 문제(파일 없음, 열 이름 불일치 등). 메시지에 고치는 방법을 담는다."""


@dataclass
class Ctx:
    raw: Path = config.RAW_DIR
    work: Path = config.WORK_DIR
    out: Path = config.OUT_DB
    rules: Path = config.RULES_DIR
    draft: bool = False
    backend_name: str | None = None
    quiet: bool = False
    options: dict[str, Any] = field(default_factory=dict)  # 단계별 선택값(--crs-d1, --template 등)
    scenario_out: Path = config.SCENARIO_DIR / "scenarios_real.json"
    _backend: Any = field(default=None, repr=False)

    @property
    def stage_db(self) -> Path:
        return self.work / "build.sqlite"

    @property
    def reports(self) -> Path:
        p = self.work / "reports"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def backend(self):
        if self._backend is None:
            from .geo import get_backend

            self._backend = get_backend(self.backend_name)
        return self._backend

    def say(self, msg: str) -> None:
        if not self.quiet:
            print(msg, flush=True)


# ---------------------------------------------------------------- 작업 DB

STAGE_DDL = """
CREATE TABLE IF NOT EXISTS stg_metric (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS stg_parcel_extra (pnu TEXT PRIMARY KEY, jimok TEXT, jibun_raw TEXT);
CREATE TABLE IF NOT EXISTS stg_bjdong (bjdong_code TEXT PRIMARY KEY, name TEXT NOT NULL, source TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS stg_building_addr (bld_pk TEXT PRIMARY KEY, road_addr TEXT, plat_addr TEXT);
CREATE TABLE IF NOT EXISTS stg_ledger_zone (pnu TEXT NOT NULL, zone_name TEXT NOT NULL, PRIMARY KEY (pnu, zone_name));
CREATE TABLE IF NOT EXISTS stg_school_point (school_id TEXT PRIMARY KEY, x REAL, y REAL, matched_by TEXT NOT NULL);
"""


def connect(ctx: Ctx) -> sqlite3.Connection:
    if not ctx.stage_db.exists():
        raise StepError(f"작업 DB가 없어요({ctx.stage_db}). 00_scope부터 실행하세요: python -m pipeline.run")
    con = sqlite3.connect(ctx.stage_db)
    con.row_factory = sqlite3.Row
    return con


def set_metric(con: sqlite3.Connection, key: str, value: Any) -> None:
    con.execute("INSERT OR REPLACE INTO stg_metric VALUES (?, ?)", (key, json.dumps(value, ensure_ascii=False)))


def get_metric(con: sqlite3.Connection, key: str, default: Any = None) -> Any:
    row = con.execute("SELECT value FROM stg_metric WHERE key = ?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def write_csv(path: Path, header: list[str], rows: Iterable[Iterable[Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        for r in rows:
            w.writerow(r)
            n += 1
    return n


def gu_names(con: sqlite3.Connection) -> dict[str, str]:
    return {r["sgg_code"]: r["sgg_name"] for r in con.execute("SELECT sgg_code, sgg_name FROM sgg_scope")}


def in_scope_codes(con: sqlite3.Connection) -> list[str]:
    return [r[0] for r in con.execute("SELECT sgg_code FROM sgg_scope WHERE in_scope = 1 ORDER BY sgg_code")]


# ---------------------------------------------------------------- 파일 찾기·읽기

def list_files(folder: Path, suffixes: tuple[str, ...], exclude: tuple[str, ...] = ()) -> list[Path]:
    if not folder.exists():
        return []
    out = []
    for p in sorted(folder.rglob("*")):
        if p.is_file() and p.suffix.lower() in suffixes and p.name not in exclude and not p.name.startswith("~$"):
            out.append(p)
    return out


def detect_encoding(path: Path) -> str:
    with path.open("rb") as f:
        head = f.read(1 << 20)
    try:
        head.decode("utf-8")
        return "utf-8-sig"
    except UnicodeDecodeError as exc:
        # 1MB 경계에서 멀티바이트 문자가 잘린 경우는 UTF-8로 본다
        if exc.start >= len(head) - 3:
            return "utf-8-sig"
        return "cp949"


def norm_header(h: str) -> str:
    """'관리_건축물대장_PK' · '관리 건축물대장 PK' → '관리건축물대장pk', '면적(㎡)' → '면적'."""
    h = (h or "").replace("﻿", "")
    h = re.sub(r"\([^)]*\)", "", h)
    return re.sub(r"[\s_\-.·/]", "", h).lower()


def _open_text(path: Path, encoding: str):
    return path.open("r", encoding=encoding, errors="replace", newline="")


def read_rows(path: Path, header: list[str] | None = None) -> tuple[list[str], Iterator[list[str]]]:
    """CSV·TXT(쉼표·파이프·탭 자동) 또는 XLSX. 반환: (헤더, 행 반복자).

    header를 주면 헤더 줄이 없는 파일로 보고 첫 줄부터 데이터로 읽는다(건축HUB 일괄 파일 등).
    파일은 반복을 시작할 때 열고 끝나면 닫는다(헤더만 볼 때 파일 핸들이 남지 않게).
    """
    if path.suffix.lower() == ".xlsx":
        try:
            import openpyxl  # type: ignore
        except ImportError as exc:
            raise StepError(f"{path.name}: XLSX를 읽으려면 openpyxl이 필요해요(pip install openpyxl). CSV로 받아도 돼요.") from exc

        def cells(row: tuple) -> list[str]:
            return ["" if v is None else str(v) for v in row]

        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            first = cells(next(wb.worksheets[0].iter_rows(values_only=True), ()))
        finally:
            wb.close()

        def gen() -> Iterator[list[str]]:
            book = openpyxl.load_workbook(path, read_only=True, data_only=True)
            try:
                it = book.worksheets[0].iter_rows(values_only=True)
                if header is None:
                    next(it, None)
                for row in it:
                    yield cells(row)
            finally:
                book.close()

        return (header if header is not None else first), gen()
    enc = detect_encoding(path)
    with _open_text(path, enc) as f:
        first_line = f.readline()
    delim = max((",", "|", "\t"), key=first_line.count)
    first = next(csv.reader(io.StringIO(first_line), delimiter=delim), [])

    def gen2() -> Iterator[list[str]]:
        with _open_text(path, enc) as fh:
            if header is None:
                fh.readline()
            for row in csv.reader(fh, delimiter=delim):
                if row:
                    yield row

    return (header if header is not None else first), gen2()


def open_table(path: Path, overrides: dict[str, dict[str, Any]]) -> tuple[list[str], Iterator[list[str]]]:
    """raw/columns.json의 "headers"에 이 파일 이름이 있으면 그 열 이름으로 헤더 없는 파일을 읽는다."""
    given = (overrides.get("headers") or {}).get(path.name)
    if given is None:
        return read_rows(path)
    names = given.split("|") if isinstance(given, str) else [str(x) for x in given]
    return read_rows(path, header=[n.strip() for n in names])


_DATA_LIKE = re.compile(r"^(?:\d{5,}|\d+-\d+|서울특별시.*|.*번지)$")


def looks_headerless(header: list[str]) -> bool:
    """첫 줄이 열 이름이 아니라 데이터처럼 보이면 True(코드·PK·주소 값이 여럿)."""
    hits = sum(1 for h in header if _DATA_LIKE.match((h or "").strip()))
    return hits >= 2


def load_overrides(raw: Path) -> dict[str, dict[str, Any]]:
    p = raw / "columns.json"
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise StepError(f"{p}의 JSON 형식이 틀렸어요: {exc}") from exc
    return {k: v for k, v in data.items() if isinstance(v, dict)}


def resolve_columns(header: list[str], spec: dict[str, tuple[str, ...]], required: Iterable[str],
                    dataset: str, file: Path, overrides: dict[str, dict[str, Any]]) -> dict[str, int]:
    """필드 → 열 번호. 별칭은 norm_header 기준으로 비교하고, raw/columns.json이 있으면 그것을 먼저 쓴다."""
    normed = [norm_header(h) for h in header]
    over = overrides.get(dataset, {})
    out: dict[str, int] = {}
    for fld, aliases in spec.items():
        if fld in over:
            key = norm_header(over[fld])
            if key not in normed:
                raise StepError(f"{file.name}: columns.json의 {dataset}.{fld} = '{over[fld]}' 열이 파일에 없어요. 헤더: {header}")
            out[fld] = normed.index(key)
            continue
        for a in aliases:
            key = norm_header(a)
            if key in normed:
                out[fld] = normed.index(key)
                break
    missing = [f for f in required if f not in out]
    if missing:
        hint = {f: "<파일의 열 이름>" for f in missing}
        extra = ""
        if looks_headerless(header):
            extra = (
                "\n  첫 줄이 데이터처럼 보여요(헤더 없는 파일). 내려받은 곳의 '레이아웃(항목 정의서)' 순서대로 열 이름을 적어"
                f' raw/columns.json에 {{"headers": {{"{file.name}": "열1|열2|..."}}}} 처럼 넣으면 그 이름으로 읽어요.'
            )
        raise StepError(
            f"{file.name}: 필요한 열을 찾지 못했어요 → {missing}\n"
            f"  파일 헤더(첫 줄): {header[:40]}\n"
            f"  raw/columns.json에 이렇게 적어 연결하세요: {json.dumps({dataset: hint}, ensure_ascii=False)}{extra}"
        )
    return out


def clean(v: Any) -> str:
    """판다스 NaN·None·숫자를 깔끔한 문자열로."""
    if v is None:
        return ""
    if isinstance(v, float):
        if v != v:  # NaN
            return ""
        if v.is_integer():
            return str(int(v))
    return str(v).strip()


def sha256_files(paths: Iterable[Path], base: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(paths):
        h.update(str(p.relative_to(base)).replace("\\", "/").encode("utf-8"))
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    return h.hexdigest()


def stable_order_key(text: str, salt: str = "yeogi") -> str:
    """'무작위' 표본을 매번 같게 뽑기 위한 정렬 키."""
    return hashlib.sha256((salt + text).encode("utf-8")).hexdigest()


def fail(msg: str) -> None:
    print(msg, file=sys.stderr)


def safe_console() -> None:
    """Windows 콘솔·리디렉션(cp949)에서 표현 못 하는 글자가 있어도 멈추지 않게 한다."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass
