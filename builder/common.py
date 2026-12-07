"""빌드 공통: CSV 읽기, 정규화 해시, DB 지문(fingerprint), 규칙표 적재·검증."""
from __future__ import annotations

import csv
import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Iterable

RULE_FILES = (
    "business_type.csv",
    "biz_alias.csv",
    "zoning_rule.csv",
    "use_compat.csv",
    "checklist_item.csv",
    "message_template.csv",
    "use_class_map.csv",  # 빌드 때 층별 용도명 → use_class 분류에만 쓴다(DB 표로는 넣지 않음)
)
DATA_TABLES = (
    "dataset_version", "sgg_scope", "parcel", "address_index", "building", "building_floor",
    "parcel_zoning", "parcel_plan_area", "school", "school_boundary", "school_gate",
    "parcel_school_distance",
)
RULE_TABLES = ("business_type", "biz_alias", "zoning_rule", "use_compat", "checklist_item", "message_template")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class BuildError(RuntimeError):
    def __init__(self, problems: list[str]):
        super().__init__("빌드 검증 실패:\n- " + "\n- ".join(problems))
        self.problems = problems


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return [{k: (v or "").strip() for k, v in row.items()} for row in csv.DictReader(f)]


def file_sha256(paths: Iterable[Path]) -> str:
    """줄바꿈을 \\n으로 맞춘 뒤 해시(Windows 체크아웃에서도 같은 값)."""
    h = hashlib.sha256()
    for p in paths:
        h.update(p.name.encode("utf-8"))
        h.update(p.read_text(encoding="utf-8-sig").replace("\r\n", "\n").encode("utf-8"))
    return h.hexdigest()


def none_if_blank(v: str) -> str | None:
    return v if v != "" else None


def table_fingerprint(con: sqlite3.Connection, tables: Iterable[str]) -> str:
    """표 내용을 정렬해 직렬화한 sha256. 파일 바이트가 아니라 내용 기준이라 VACUUM·OS와 무관하다."""
    h = hashlib.sha256()
    for t in tables:
        cols = [r[1] for r in con.execute(f"PRAGMA table_info({t})")]
        order = ", ".join(f'"{c}"' for c in cols)
        h.update(f"#{t}:{','.join(cols)}\n".encode("utf-8"))
        for row in con.execute(f'SELECT * FROM "{t}" ORDER BY {order}'):
            h.update(json.dumps(list(row), ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            h.update(b"\n")
    return h.hexdigest()


def load_rules(con: sqlite3.Connection, rules_dir: Path, mode: str) -> list[str]:
    """rules/*.csv 적재. 근거 조문·확인일이 비면 실패하고, REAL 모드는 확인일이 날짜여야 한다."""
    problems: list[str] = []
    data = {name: read_csv(rules_dir / name) for name in RULE_FILES}

    for r in sorted(data["business_type.csv"], key=lambda r: r["biz_code"]):
        for col in ("detail_keywords", "edu_exempt"):
            try:
                json.loads(r[col] or "[]")
            except json.JSONDecodeError:
                problems.append(f"business_type {r['biz_code']}: {col} JSON 오류")
        con.execute(
            "INSERT INTO business_type VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (r["biz_code"], r["biz_name"], r["license_name"],
             float(r["area_limit_m2"]) if r["area_limit_m2"] else None,
             r["use_below"], r["basis_below"], none_if_blank(r["use_above"]), none_if_blank(r["basis_above"]),
             int(r["ledger_change"] or 0), r["detail_keywords"] or "[]",
             int(r["edu_item_no"]) if r["edu_item_no"] else None,
             int(r["edu_note_item"]) if r["edu_note_item"] else None,
             r["edu_exempt"] or "[]"),
        )
    codes = {r["biz_code"] for r in data["business_type.csv"]}

    for r in sorted(data["biz_alias.csv"], key=lambda r: r["alias_key"]):
        key = re.sub(r"[^0-9a-z가-힣]", "", r["alias_key"].lower())
        if key != r["alias_key"]:
            problems.append(f"biz_alias '{r['alias_key']}': 공백·기호 없는 소문자로 적어야 함")
        if r["biz_code"] and r["biz_code"] not in codes:
            problems.append(f"biz_alias '{r['alias_key']}': 없는 업종 {r['biz_code']}")
        con.execute("INSERT INTO biz_alias VALUES (?,?,?)", (r["alias_key"], none_if_blank(r["biz_code"]), r["note"]))

    for r in sorted(data["zoning_rule.csv"], key=lambda r: (r["zone_name"], r["use_class"], r["biz_code"])):
        tag = f"zoning_rule ({r['zone_name']}, {r['use_class']}, {r['biz_code']})"
        if not r["legal_basis"]:
            problems.append(f"{tag}: 근거 조문(legal_basis)이 비어 있음")
        if not r["verified_at"]:
            problems.append(f"{tag}: 확인일(verified_at)이 비어 있음")
        elif mode == "REAL" and not DATE_RE.match(r["verified_at"]):
            problems.append(f"{tag}: 원문 대조 전('{r['verified_at']}') — 실데이터 빌드는 확인일이 있어야 함")
        if r["biz_code"] not in ("*", *codes):
            problems.append(f"{tag}: 없는 업종")
        if r["legal_basis"] and r["verified_at"]:  # 근거 없는 판정은 DB에 들어가지 않는다
            con.execute(
                "INSERT INTO zoning_rule VALUES (?,?,?,?,?,?,?,?)",
                (r["zone_name"], r["use_class"], r["biz_code"] or "*", r["verdict"], none_if_blank(r["condition"]),
                 r["legal_basis"], r["source_url"], r["verified_at"]),
            )

    for r in sorted(data["use_compat.csv"], key=lambda r: (r["registered_class"], r["required_class"])):
        con.execute("INSERT INTO use_compat VALUES (?,?,?,?)",
                    (r["registered_class"], r["required_class"], r["verdict"], r["note"]))
    for r in sorted(data["checklist_item.csv"], key=lambda r: (r["biz_code"], int(r["seq"]))):
        if r["biz_code"] != "*" and r["biz_code"] not in codes:
            problems.append(f"checklist_item: 없는 업종 {r['biz_code']}")
        con.execute("INSERT INTO checklist_item VALUES (?,?,?)", (r["biz_code"], int(r["seq"]), r["text"]))
    for r in sorted(data["message_template.csv"], key=lambda r: r["key"]):
        con.execute("INSERT INTO message_template VALUES (?,?)", (r["key"], r["text"]))
    return problems


def rule_files(rules_dir: Path) -> list[Path]:
    return [rules_dir / n for n in RULE_FILES]

