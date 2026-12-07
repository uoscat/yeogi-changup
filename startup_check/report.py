"""F4 고정 형식 보고서. 형식은 기획서 1단계 ④ '고정 출력 형식(F4)'을 그대로 따른다.

모델은 이 텍스트를 바꾸지 않고 전달만 한다. 같은 site_id면 글자 하나까지 같다.
"""
from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from . import config, db
from .config import VERDICT_LABEL, VERDICT_RANK

if TYPE_CHECKING:  # pragma: no cover
    from .core import Part, Site


def _dedupe(items: list[str]) -> list[str]:
    out: list[str] = []
    for item in items:
        if item and item not in out:
            out.append(item)
    return out


def build_report(con: sqlite3.Connection, site: "Site", parts: list["Part"], verdict: str) -> str:
    from .core import PART_ORDER, _build_info, _msg, fmt_area

    by_key = {p.key: p for p in parts}

    heads: list[str] = []
    for key in PART_ORDER:
        p = by_key[key]
        if p.verdict == verdict and p.headline and p.headline not in heads:
            heads.append(p.headline)
    headline = " · ".join(heads[:2]) if heads else "확인된 제한 없음"

    # 체크리스트: 판정이 만든 조건(심각한 것부터) → 공통 고정 항목 → 업종별 고정 항목.
    # 입점 불가면 다른 조건은 의미가 없어 불가 사유의 안내만 남긴다.
    ordered = sorted(parts, key=lambda p: (-VERDICT_RANK[p.verdict], PART_ORDER.index(p.key)))
    if verdict == "불가":
        ordered = [p for p in ordered if p.verdict == "불가"]
    generated = [c for p in ordered for c in p.checks]
    floor_word = site.floor.label if site.floor.gb != "NA" else "입점 층"
    fixed = [
        r["text"].format(floor=floor_word)
        for r in db.rows(con, "SELECT text FROM checklist_item WHERE biz_code = '*' ORDER BY seq")
    ]
    if verdict != "불가":  # 입점 불가면 인허가 준비 항목은 의미가 없어 뺀다
        fixed += [
            r["text"]
            for r in db.rows(con, "SELECT text FROM checklist_item WHERE biz_code = ? ORDER BY seq", (site.biz.code,))
        ]
    items = _dedupe(generated + fixed)[: config.MAX_CHECKLIST]

    refs = {
        r["dataset_id"]: r["reference_date"]
        for r in db.rows(con, "SELECT dataset_id, reference_date FROM dataset_version ORDER BY dataset_id")
    }
    info = _build_info(con)
    data_line = (
        f"데이터 기준일: 용도지역 {refs.get('D1_zoning', '-')} · 건축물대장 {refs.get('D3_building', '-')}"
        f" · 학교 {refs.get('D5_school', '-')} (DB {info.get('db_version', '?')})"
    )

    def render(checklist: list[str]) -> str:
        lines: list[str] = []
        banner = {"SAMPLE": "SAMPLE_BANNER", "DRAFT": "DRAFT_BANNER"}.get(info.get("data_mode", ""))
        if banner:
            lines.append(_msg(con, banner))
        lines.append(f"[종합 판정] {VERDICT_LABEL[verdict]} — {headline}")
        lines.append(f"대상: {site.display_addr}, {site.floor.label} · {site.biz.name} · {fmt_area(site.area_m2)}")
        lines.append("")
        lines.append("| 항목 | 결과 | 근거 |")
        lines.append("| --- | --- | --- |")
        lines.append(f"| 용도지역 | {by_key['zoning'].result} | {by_key['zoning'].basis} |")
        lines.append(f"| 건축물 용도 | {by_key['building'].result} | {by_key['building'].basis} |")
        lines.append(f"| 교육환경보호구역 | {by_key['school'].result} | {by_key['school'].basis} |")
        lines.append("")
        lines.append("계약 전 확인할 것")
        lines.extend(f"{i}. {text}" for i, text in enumerate(checklist, 1))
        lines.append("")
        lines.append(data_line)
        lines.append(_msg(con, "DISCLAIMER"))
        return "\n".join(lines)

    report = render(items)
    while len(report) > config.MAX_REPORT_CHARS and len(items) > 2:
        items = items[:-1]
        report = render(items)
    return report
