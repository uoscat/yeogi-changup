"""법정동 코드(10자리) ↔ 법정동명 사전과 지번 주소 문자열 해석.

PNU 앞 10자리는 법정동 코드다. 건축물대장에 코드가 없고 이름만 있으면(서울 열린데이터광장 파일 등) 이 사전으로 코드를 찾는다.
사전은 먼저 넣은 것이 우선한다: raw/ref의 '법정동코드 전체자료' → 연속지적도의 주소 열 → 건축물대장(코드와 대지위치가 함께 있는 행).
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import Iterable

from . import columns as C
from .util import Ctx, StepError, list_files, load_overrides, open_table, resolve_columns, write_csv

PLAT_RE = re.compile(
    r"([가-힣]+구)\s+([가-힣][가-힣0-9]*(?:동|가|리))\s*(산)?\s*(\d{1,4})(?:\s*-\s*(\d{1,4}))?(?!\d)"
)


@dataclass(frozen=True)
class Plat:
    gu: str
    dong: str
    san: bool
    main: int
    sub: int


def parse_plat(text: str) -> Plat | None:
    """'서울특별시 성동구 성수동2가 333-16번지' → Plat('성동구', '성수동2가', False, 333, 16)."""
    m = PLAT_RE.search(text or "")
    if not m:
        return None
    return Plat(m.group(1), m.group(2), bool(m.group(3)), int(m.group(4)), int(m.group(5) or 0))


def dong_of(text: str) -> tuple[str, str] | None:
    """'서울특별시 성동구 성수동1가' 또는 주소 문자열 → ('성동구', '성수동1가')."""
    m = re.search(r"([가-힣]+구)\s+([가-힣][가-힣0-9]*(?:동|가|리))(?=\s|$|\d|산)", text or "")
    return (m.group(1), m.group(2)) if m else None


def add_pairs(con: sqlite3.Connection, pairs: Iterable[tuple[str, str]], source: str) -> list[tuple[str, str, str, str]]:
    """(10자리 코드, 법정동명)을 넣는다. 이미 다른 이름이 있으면 바꾸지 않고 충돌 목록으로 돌려준다."""
    conflicts = []
    for code, name in sorted(set(pairs)):
        row = con.execute("SELECT name, source FROM stg_bjdong WHERE bjdong_code = ?", (code,)).fetchone()
        if row is None:
            con.execute("INSERT INTO stg_bjdong VALUES (?,?,?)", (code, name, source))
        elif row[0] != name:
            conflicts.append((code, row[0], row[1], f"{name} ({source})"))
    return conflicts


def load_reference(ctx: Ctx, sgg_codes: Iterable[str]) -> list[tuple[str, str]]:
    """raw/ref/*.txt|csv(법정동코드 전체자료)에서 대상·이웃 구의 현존 법정동만 읽는다."""
    wanted = set(sgg_codes)
    files = list_files(ctx.raw / "ref", (".txt", ".csv", ".xlsx"))
    over = load_overrides(ctx.raw)
    out: list[tuple[str, str]] = []
    for f in files:
        header, rows = open_table(f, over)
        col = resolve_columns(header, C.BJDONG_REF, C.BJDONG_REF_REQUIRED, "ref", f, over)
        for r in rows:
            def g(k: str) -> str:
                return r[col[k]].strip() if k in col and col[k] < len(r) else ""

            code = re.sub(r"\D", "", g("code"))
            if len(code) != 10 or code[:5] not in wanted or code[5:] == "00000":
                continue
            if "abolished" in col and "폐지" in g("abolished"):
                continue
            name = g("name").split()
            if name:
                out.append((code, name[-1]))
    return out


def name_index(con: sqlite3.Connection) -> dict[tuple[str, str], str]:
    """(시군구 코드 5자리, 법정동명) → 10자리 코드."""
    return {(code[:5], name): code for code, name in con.execute("SELECT bjdong_code, name FROM stg_bjdong ORDER BY 1")}


def report_conflicts(ctx: Ctx, conflicts: list[tuple[str, str, str, str]]) -> None:
    if conflicts:
        write_csv(ctx.reports / "bjdong_conflicts.csv", ["법정동코드", "먼저 넣은 이름", "출처", "다른 출처의 이름"], conflicts)
        ctx.say(f"  법정동 이름이 출처마다 다른 코드 {len(conflicts)}개(먼저 넣은 이름을 씀): reports/bjdong_conflicts.csv")


def require(con: sqlite3.Connection, what: str) -> None:
    n = con.execute("SELECT COUNT(*) FROM stg_bjdong").fetchone()[0]
    if n == 0:
        raise StepError(
            f"{what}에 법정동 코드가 없고 이름만 있어서, 법정동 이름 → 코드 사전이 필요해요.\n"
            "  행정표준코드관리시스템(code.go.kr)의 '법정동코드 전체자료'를 받아 raw/ref/ 폴더에 넣은 뒤 02_parcels부터 다시 실행하세요.\n"
            "  (파일 안에 법정동코드·법정동명 열이 있으면 돼요. 공공데이터포털의 법정동코드 CSV도 됩니다.)"
        )
