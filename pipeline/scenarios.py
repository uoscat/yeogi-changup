"""실데이터 시연·검증 시나리오(T1~T10) 고르기와 파일 만들기.

샘플 시나리오(scenarios/scenarios.json)와 같은 열 가지 상황을 실제 필지에서 찾는다. 후보는 SQL로 좁힌 뒤
런타임 판정 코드(startup_check.core)를 그대로 돌려 원하는 판정이 나오는 첫 후보를 고른다. 후보 순서는
PNU 해시로 정해 매번 같다. 고른 주소는 사람이 토지이음·정부24로 한 번 더 확인한 뒤 시연에 쓴다.
"""
from __future__ import annotations

import json
import os
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

from startup_check.config import ABSOLUTE_ZONE_M, RELATIVE_ZONE_M, VERDICT_LABEL

from . import config
from .util import stable_order_key

EXEMPT = set(config.EXEMPT_FOR_REGULATED)
MAX_TRIES = 300


@contextmanager
def runtime_db(path: Path) -> Iterator[None]:
    """런타임 코드가 읽을 DB를 잠시 바꾼다(STARTUP_CHECK_DB)."""
    old = os.environ.get("STARTUP_CHECK_DB")
    os.environ["STARTUP_CHECK_DB"] = str(Path(path).resolve())
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("STARTUP_CHECK_DB", None)
        else:
            os.environ["STARTUP_CHECK_DB"] = old


def _call(tool: str, **args: Any) -> dict[str, Any]:
    from startup_check import core

    fn = {core.TOOL_F1: core.resolve_address_and_business, core.TOOL_F2: core.check_zoning_and_building,
          core.TOOL_F3: core.check_school_protection_zone, core.TOOL_F4: core.generate_startup_diagnosis_report}[tool]
    return json.loads(core.to_json(fn(**args)))


F1, F2, F3, F4 = ("resolve_address_and_business", "check_zoning_and_building", "check_school_protection_zone",
                  "generate_startup_diagnosis_report")


# ---------------------------------------------------------------- 후보

def _sites(con) -> list[dict[str, Any]]:
    """도로명 주소가 한 건물로만 이어지고, 용도지역이 한 가지(95% 이상)인 대상 구 건물의 지상층들."""
    sql = """
    WITH road AS (
      SELECT addr_key, sgg_code, MIN(pnu) AS pnu, MIN(bld_pk) AS bld_pk, MIN(name) AS name, MIN(display_addr) AS display
      FROM address_index WHERE addr_type = 'road' AND bld_pk <> ''
      GROUP BY addr_key, sgg_code HAVING COUNT(*) = 1
    ), fl AS (
      SELECT bld_pk, flr_no, MIN(use_class) AS use_class, MIN(COALESCE(etc_purps, '')) AS etc,
             MIN(purps_name) AS purps, MIN(area_m2) AS area
      FROM building_floor WHERE flr_gb = '지상' GROUP BY bld_pk, flr_no HAVING COUNT(*) = 1
    )
    SELECT r.addr_key, r.sgg_code, r.pnu, r.bld_pk, r.name, r.display, s.sgg_name,
           f.flr_no, f.use_class, f.etc, f.purps, f.area, z.zone_name
    FROM road r JOIN fl f ON f.bld_pk = r.bld_pk
    JOIN parcel_zoning z ON z.pnu = r.pnu AND z.share >= 0.95
    JOIN sgg_scope s ON s.sgg_code = r.sgg_code AND s.in_scope = 1
    """
    rows = [dict(r) for r in con.execute(sql)]
    rows.sort(key=lambda r: (stable_order_key(f"{r['pnu']}|{r['bld_pk']}|{r['flr_no']}"),))
    return rows


def _context(con) -> dict[str, Any]:
    rules = {(r[0], r[1], r[2]): r[3] for r in con.execute("SELECT zone_name, use_class, biz_code, verdict FROM zoning_rule")}
    plans = {r[0] for r in con.execute("SELECT pnu FROM parcel_plan_area")}
    dist: dict[str, list[tuple[float, float | None, str]]] = defaultdict(list)
    for r in con.execute("""SELECT d.pnu, d.d_boundary_m, d.d_gate_m, s.level FROM parcel_school_distance d
                            JOIN school s ON s.school_id = d.school_id ORDER BY d.pnu, d.d_boundary_m, d.school_id"""):
        dist[r[0]].append((r[1], r[2], r[3]))
    return {"rules": rules, "plans": plans, "dist": dist}


def _regulated(dist: list[tuple[float, float | None, str]]) -> list[tuple[float, float | None, str]]:
    return [d for d in dist if d[2] not in EXEMPT]


def _area(row: dict[str, Any], lo: float, hi: float, default: int) -> int:
    a = row.get("area")
    return int(round(a)) if a and lo <= a < hi else default


Kind = dict[str, Any]


def _gate_pref(ctx: dict[str, Any], r: dict[str, Any]) -> tuple[int, float]:
    """절대보호구역 시연은 출입문 40~48m를 먼저 고른다(지도에서 재도 50m 안이 분명하고, 기준선 가까이라 설명이 쉬움)."""
    dg = max(d[1] for d in _regulated(ctx["dist"].get(r["pnu"], [])) if d[1] is not None and d[1] <= ABSOLUTE_ZONE_M)
    return (0 if 40.0 <= dg <= 48.0 else 1, -dg)


def zone_verdict(ctx: dict[str, Any], zone: str, cls: str, biz: str) -> str | None:
    """런타임과 같은 순서로 규칙을 찾는다: 업종 전용 행 → 전체('*') 행."""
    rules = ctx["rules"]
    return rules.get((zone, cls, biz), rules.get((zone, cls, "*")))


def kinds() -> list[Kind]:
    """시나리오별: 후보 조건(filter), 정렬(prefer), 인자(args), 기대 판정(want)."""

    def ok_zone(ctx, r, cls, biz):
        return zone_verdict(ctx, r["zone_name"], cls, biz) == "가능" and r["pnu"] not in ctx["plans"]

    def no_regulated_within(ctx, r, m):
        return all(d[0] > m for d in _regulated(ctx["dist"].get(r["pnu"], [])))

    def no_school_within(ctx, r, m):  # 유치원·대학까지 포함해 m 안에 학교가 하나도 없음
        return all(d[0] > m for d in ctx["dist"].get(r["pnu"], []))

    return [
        {"id": "T1", "biz": "카페", "title": "카페, 보호구역 밖, 용도 일치",
         "filter": lambda c, r: r["flr_no"] == 1 and r["use_class"] == "1종근생" and ok_zone(c, r, "1종근생", "CAFE")
         and no_school_within(c, r, RELATIVE_ZONE_M),
         "prefer": lambda c, r: 0 if "휴게음식점" in r["etc"] else 1,
         "area": lambda r: _area(r, 30, 300, 85),
         "calls": (F2, F3, F4), "want": {F2: ("가능",), F3: ("가능",), F4: ("가능",)}},
        {"id": "T2", "biz": "코인노래방", "title": "노래연습장, 상대보호구역(교육지원청 심의)",
         "filter": lambda c, r: r["use_class"] == "2종근생" and ok_zone(c, r, "2종근생", "KARAOKE")
         and no_regulated_within(c, r, ABSOLUTE_ZONE_M)
         and any(ABSOLUTE_ZONE_M < d[0] <= RELATIVE_ZONE_M for d in _regulated(c["dist"].get(r["pnu"], []))),
         "prefer": lambda c, r: (0 if "노래연습장" in r["etc"] else 1, 0 if r["flr_no"] == 2 else 1),
         "area": lambda r: 50,
         "calls": (F2, F3, F4), "want": {F2: ("가능",), F3: ("조건부",), F4: ("조건부",)}},
        {"id": "T3", "biz": "코인노래방", "title": "용도지역만 묻는 질문: 불허 용도지역의 노래연습장",
         "filter": lambda c, r: r["flr_no"] == 1 and zone_verdict(c, r["zone_name"], "2종근생", "KARAOKE") == "불가"
         and r["pnu"] not in c["plans"],
         "prefer": lambda c, r: (0 if r["use_class"] in ("1종근생", "2종근생") else 1),
         "area": lambda r: 60,
         "calls": (F2,), "want": {F2: ("불가",)}},
        {"id": "T4", "biz": "카페", "title": "카페, 지구단위계획구역 안(판정 보류)",
         "filter": lambda c, r: r["flr_no"] == 1 and r["pnu"] in c["plans"],
         "prefer": lambda c, r: (0 if "성수" in r["display"] or "성수" in r["name"] else 1, 0 if r["use_class"] == "1종근생" else 1),
         "area": lambda r: _area(r, 30, 300, 120),
         "calls": (F2, F3, F4), "want": {F2: ("보류",), F4: ("보류",)}},
        {"id": "T5", "biz": "PC방", "title": "보호구역만 묻는 질문: PC방, 학교 출입문 50m 이내(절대보호구역)",
         "filter": lambda c, r: r["use_class"] == "2종근생"
         and any(d[1] is not None and d[1] <= ABSOLUTE_ZONE_M for d in _regulated(c["dist"].get(r["pnu"], []))),
         "prefer": lambda c, r: _gate_pref(c, r),
         "area": lambda r: 80,
         "calls": (F3,), "want": {F3: ("불가",)}},
        {"id": "T6", "biz": "피시방", "title": "보호구역만 묻는 질문: PC방, 경계 50m 바로 밖(상대보호구역)",
         "filter": lambda c, r: r["use_class"] == "2종근생" and no_regulated_within(c, r, ABSOLUTE_ZONE_M)
         and any(ABSOLUTE_ZONE_M < d[0] <= config.BOUNDARY_BAND[1] for d in _regulated(c["dist"].get(r["pnu"], []))),
         "prefer": lambda c, r: min(d[0] for d in _regulated(c["dist"].get(r["pnu"], []))),
         "area": lambda r: 90,
         "calls": (F3,), "want": {F3: ("조건부",)}},
    ]


def _floor_text(n: int) -> str:
    return f"{n}층"


def _addr_text(r: dict[str, Any]) -> str:
    return f"{r['sgg_name']} {r['addr_key']}"


def _evaluate(kind: Kind, r: dict[str, Any]) -> dict[str, Any] | None:
    args = {"address": _addr_text(r), "business": kind["biz"], "floor": _floor_text(r["flr_no"]), "area": f"{kind['area'](r)}㎡"}
    f1 = _call(F1, **args)
    if f1.get("status") != "OK":
        return None
    outs = {}
    for tool in kind["calls"]:
        out = _call(tool, site_id=f1["site_id"])
        if out.get("status") != "OK":
            return None
        want = kind["want"].get(tool)
        if want and out.get("verdict") not in want:
            return None
        outs[tool] = out
    return {"args": args, "site": r, "f1": f1, "outs": outs}


def pick(con, db_path: Path, say: Callable[[str], None]) -> dict[str, Any]:
    """T1~T6은 실제 필지에서 고르고, T7(오타)·T9(업종 밖)는 T2 주소를 다시 쓴다."""
    ctx = _context(con)
    sites = _sites(con)
    picks: dict[str, Any] = {}
    with runtime_db(db_path):
        for kind in kinds():
            cands = [r for r in sites if kind["filter"](ctx, r)]
            cands.sort(key=lambda r: kind["prefer"](ctx, r))  # 안정 정렬이라 같은 우선순위 안에서는 해시 순서 유지
            hit = None
            for r in cands[:MAX_TRIES]:
                hit = _evaluate(kind, r)
                if hit:
                    break
            if hit is None:
                say(f"  {kind['id']}: 조건에 맞는 실제 필지를 찾지 못함(후보 {len(cands)}곳) — 시나리오에서 뺌")
                continue
            picks[kind["id"]] = {"args": hit["args"], "title": kind["title"], "calls": list(kind["calls"]),
                                 "pnu": hit["site"]["pnu"], "zone": hit["site"]["zone_name"],
                                 "floor_use": f"{hit['site']['purps']} {hit['site']['etc']}".strip()}
        tried = []
        for src in ("T2", "T1", "T4", "T3"):
            base = picks.get(src)
            if not base:
                continue
            road = base["args"]["address"].split()
            name = road[1]
            typo = name[:-1] + {"로": "료", "길": "긴"}.get(name[-1], name[-1])
            if typo == name:
                continue
            args = {**base["args"], "address": " ".join([road[0], typo, *road[2:]]), "business": "노래방"}
            f1 = _call(F1, **args)
            cands = f1.get("candidates") or []
            if f1.get("status") == "CANDIDATES" and cands and cands[0].endswith(" ".join(road[1:])):
                picks["T7"] = {"args": args, "fixed": cands[0], "title": "주소 오타 → 후보 제시 후 되물기", "from": src}
                break
            tried.append(f"{typo}→{f1.get('status')}")
        if "T7" not in picks:
            say(f"  T7: 오타 주소가 원래 주소를 첫 후보로 내는 경우를 찾지 못해 뺌({', '.join(tried) or '기준 주소 없음'})")
    return picks


# ---------------------------------------------------------------- 시나리오 파일

def _utterance(sid: str, a: dict[str, str], fixed: str = "") -> str:
    addr, fl, area = a["address"], a["floor"], a["area"]
    return {
        "T1": f"{addr} {fl}에 카페 {area} 차려도 될까?",
        "T2": f"{addr} {fl}에서 코인노래방 {area} 하려는데 가능해?",
        "T3": f"{addr} {fl} {area}, 용도지역상 코인노래방 열 수 있어?",
        "T4": f"{addr} {fl} {area} 카페 창업 진단해줘",
        "T5": f"{addr} {fl} PC방 {area}, 학교 보호구역에 걸려?",
        "T6": f"{addr} {fl} 피시방 {area}, 학교 보호구역에 걸려?",
        "T7": f"{addr} {fl} 노래방 {area} 돼? → (후보 확인 후) 응, {fixed.replace('서울 ', '')} 맞아",
        "T9": f"{addr} {fl}에 네일샵 해도 돼?",
    }[sid]


TOOL_LABEL = {F2: "F2 용도지역·건물", F3: "F3 교육환경보호구역", F4: "F4 종합"}
FEATURE = {"T1": "F2", "T2": "F3", "T3": "F2", "T4": "F2", "T5": "F3", "T6": "F3", "T7": "F1", "T8": "F1", "T9": "F1", "T10": "-"}


def build(picks: dict[str, Any], db_path: Path, version: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """고른 주소로 시나리오 JSON을 만들고, 기대값은 이 DB에서 나온 판정으로 채운다. 반환: (파일 내용, 검토용 기록)."""
    scenarios: list[dict[str, Any]] = []
    review: list[dict[str, Any]] = []
    with runtime_db(db_path):
        for sid in ("T1", "T2", "T3", "T4", "T5", "T6", "T7"):
            p = picks.get(sid)
            if not p:
                continue
            calls: list[dict[str, Any]] = []
            first = dict(p["args"])
            if sid == "T7":
                f1 = _call(F1, **first)
                calls.append({"tool": F1, "args": first, "expect": {"status": "CANDIDATES", "candidates_first": p["fixed"]}})
                first = {**first, "address": p["fixed"]}
                tools = [F2, F3, F4]
            else:
                tools = p["calls"]
            f1 = _call(F1, **first)
            calls.append({"tool": F1, "args": first, "expect": {"status": f1["status"]}})
            outs = {}
            for tool in tools:
                out = _call(tool, site_id=f1["site_id"])
                outs[tool] = out
                exp: dict[str, Any] = {"status": out["status"], "verdict": out["verdict"]}
                if tool == F4:
                    exp["report_contains"] = [f"[종합 판정] {VERDICT_LABEL[out['verdict']]}"]
                if tool == F3 and sid in ("T5", "T6"):
                    exp["summary_contains"] = ["절대보호구역" if sid == "T5" else "상대보호구역"]
                if tool == F2 and sid == "T3":
                    exp["summary_contains"] = [f"{p['zone']} · 불가"]
                calls.append({"tool": tool, "args": {"site_id": "$site_id"}, "expect": exp})
            scenarios.append({"id": sid, "group": "main", "feature": FEATURE[sid], "title": p["title"] + " (실데이터)",
                              "utterance": _utterance(sid, p["args"], p.get("fixed", "")), "calls": calls})
            report = outs.get(F4, {}).get("report")
            if report is None:  # F4를 부르지 않는 시나리오도 검토용 보고서는 만든다
                report = _call(F4, site_id=f1["site_id"]).get("report", "")
            review.append({"id": sid, "title": p["title"], "args": p["args"], "pnu": p.get("pnu", ""),
                           "display": f1.get("address", {}).get("display", ""), "jibun": f1.get("address", {}).get("jibun", ""),
                           "verdicts": {t: o.get("verdict") for t, o in outs.items()}, "report": report})
        fixed = [
            {"id": "T8", "group": "main", "feature": "F1", "title": "대상 밖 자치구", "utterance": "강남구 테헤란로 152 1층에 카페 돼?",
             "calls": [{"tool": F1, "args": {"address": "강남구 테헤란로 152", "business": "카페", "floor": "1층"},
                        "expect": {"status": "OUT_OF_SCOPE_REGION"}}]},
        ]
        base = picks.get("T2") or picks.get("T1")
        if base:
            a = {"address": base["args"]["address"], "business": "네일샵", "floor": base["args"]["floor"]}
            out = _call(F1, **a)
            fixed.append({"id": "T9", "group": "main", "feature": "F1", "title": "지원 밖 업종",
                          "utterance": _utterance("T9", {**base["args"]}), "calls": [{"tool": F1, "args": a, "expect": {"status": out["status"]}}]})
        fixed.append({"id": "T10", "group": "main", "feature": "-", "title": "창업 진단과 무관한 질문 → 거절",
                      "utterance": "오늘 서울 날씨 어때?",
                      "agent_expect": "도구를 부르지 않고 AGENT_PROMPT의 고정 거절 문구만 답한다. 아래 호출은 서버 쪽 방어선 확인용.",
                      "calls": [{"tool": F1, "args": {"address": "오늘 서울 날씨 어때?", "business": ""},
                                 "expect": {"status": "OUT_OF_SCOPE_QUERY"}}]})
        scenarios.extend(fixed)
    doc = {"version": version,
           "note": "실데이터 DB에서 파이프라인(10_validate)이 고른 주소. 기대값은 이 DB의 판정이며, 시연 전 토지이음·정부24로 사람이 한 번 더 확인한다.",
           "scenarios": scenarios}
    return doc, review


def review_markdown(review: list[dict[str, Any]], info: dict[str, str]) -> str:
    lines = ["# 실데이터 시나리오 검토표", "",
             f"DB {info.get('db_version', '?')} · {info.get('data_mode', '?')} · 지문 {info.get('data_fingerprint', '?')[:16]}", "",
             "시연·영상에 쓰기 전에 아래 주소를 토지이음(eum.go.kr) 토지이용계획, 정부24 건축물대장, 학교알리미·지도로 한 번씩 확인하세요.",
             "판정이 원문과 다르면 규칙표(data/rules)나 원천 데이터를 고친 뒤 다시 빌드합니다.", ""]
    for r in review:
        a = r["args"]
        lines += [f"## {r['id']} {r['title']}", "",
                  f"- 입력: {a['address']} · {a['floor']} · {a['business']} · {a.get('area', '-')}",
                  f"- 주소: {r['display']} (지번 {r['jibun']}, PNU {r['pnu']})",
                  "- 판정: " + ", ".join(f"{TOOL_LABEL[k]} {v}" for k, v in r["verdicts"].items()),
                  "- 확인: [ ] 용도지역  [ ] 건축물대장 층별 용도  [ ] 학교·출입문 거리", "", "```", r["report"], "```", ""]
    return "\n".join(lines)
