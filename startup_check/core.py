"""판정 로직(F1~F4). 공개 함수는 dict를 돌려주고, 직렬화와 지문(fp)은 to_json이 붙인다.

- 같은 입력이면 같은 출력: 시간·난수·외부 호출을 쓰지 않고, 모든 SQL에 ORDER BY를 둔다.
- 모델이 할 일은 입력 추출과 전달뿐: 판정 문장·근거 조문·체크리스트는 여기서 만든다.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from . import config, db
from .config import CLASS_LABEL, VERDICT_LABEL, VERDICT_RANK
from .normalize import (
    FLOOR_UNKNOWN,
    Floor,
    ParsedAddress,
    as_text,
    extract_area,
    extract_floor,
    match_business,
    parse_address,
    parse_area,
    parse_floor,
    similarity,
)

TOOL_F1 = "resolve_address_and_business"
TOOL_F2 = "check_zoning_and_building"
TOOL_F3 = "check_school_protection_zone"
TOOL_F4 = "generate_startup_diagnosis_report"

PART_ORDER = ("zoning", "building", "area", "school")
COMPAT_SEVERITY = {"일치": 0, "확인필요": 1, "대장변경": 2, "용도변경": 3, "불가": 4}
COMPAT_LABEL = {
    "일치": "일치",
    "확인필요": "종 다름·확인 필요",
    "대장변경": "대장 기재 변경 필요",
    "용도변경": "용도변경 필요",
    "불가": "불가",
}
COMPAT_VERDICT = {"일치": "가능", "확인필요": "조건부", "대장변경": "조건부", "용도변경": "조건부", "불가": "불가"}
ZONE_LABEL = {
    "절대": "절대보호구역",
    "미확인": "출입문 미확인(절대보호구역 가능성)",
    "상대": "상대보호구역",
    "밖": "보호구역 밖",
}


class SiteError(ValueError):
    """site_id 형식이 틀렸거나 DB에 없는 값을 가리킨다."""


# ---------------------------------------------------------------- 직렬화

def to_json(payload: dict[str, Any]) -> str:
    """키 순서 고정·공백 없는 JSON. 'fp'는 본문 sha256 앞 12자리(재현성 확인용)."""
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    fp = hashlib.sha256(body.encode("utf-8")).hexdigest()[:12]
    return json.dumps({**payload, "fp": fp}, ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------- DB 메타·규칙

def _build_info(con: sqlite3.Connection) -> dict[str, str]:
    return {r["key"]: r["value"] for r in db.rows(con, "SELECT key, value FROM build_info ORDER BY key")}


def _data_meta(con: sqlite3.Connection) -> dict[str, str]:
    info = _build_info(con)
    return {"db": info.get("db_version", "?"), "mode": info.get("data_mode", "?")}


def _msg(con: sqlite3.Connection, key: str, **kwargs: Any) -> str:
    row = db.one(con, "SELECT text FROM message_template WHERE key = ?", (key,))
    if row is None:
        raise KeyError(f"message_template에 {key}가 없습니다")
    return row["text"].format(**kwargs)


def _out_business_msg(con: sqlite3.Connection, alias: str | None) -> str:
    """범위 밖 업종 안내. 이름은 별칭표(DB)에 있는 말일 때만 넣고, 사용자 원문은 넣지 않는다."""
    if alias:
        return _msg(con, "OUT_BUSINESS", business=alias)
    row = db.one(con, "SELECT text FROM message_template WHERE key = ?", ("OUT_BUSINESS",))
    text = row["text"] if row else ""
    slot = "'{business}'은(는)"
    if slot in text:
        return text.replace(slot, "말씀하신 업종은")
    return _msg(con, "OUT_BUSINESS", business="말씀하신 업종")


def _scope(con: sqlite3.Connection) -> dict[str, str]:
    return {
        r["sgg_code"]: r["sgg_name"]
        for r in db.rows(con, "SELECT sgg_code, sgg_name FROM sgg_scope WHERE in_scope = 1 ORDER BY sgg_code")
    }


@dataclass(frozen=True)
class BizType:
    code: str
    name: str
    license_name: str
    area_limit: float | None
    use_below: str
    basis_below: str
    use_above: str | None
    basis_above: str | None
    ledger_change: bool
    detail_keywords: tuple[str, ...]
    edu_item_no: int | None
    edu_note_item: int | None
    edu_exempt: tuple[str, ...]

    def required(self, area_m2: float | None) -> tuple[str | None, str, str]:
        """필요한 건축물 용도. 반환: (용도 또는 None=범위 밖, 별표1 근거, 면적 상태)."""
        if self.area_limit is None:
            return self.use_below, self.basis_below, "무관"
        if area_m2 is None:
            return self.use_below, self.basis_below, "미입력"
        if area_m2 < self.area_limit:
            return self.use_below, self.basis_below, "미만"
        if self.use_above is None:
            return None, "", "범위 밖"
        return self.use_above, self.basis_above or "", "이상"


def _biz_types(con: sqlite3.Connection) -> dict[str, BizType]:
    out: dict[str, BizType] = {}
    for r in db.rows(con, "SELECT * FROM business_type ORDER BY biz_code"):
        out[r["biz_code"]] = BizType(
            code=r["biz_code"],
            name=r["biz_name"],
            license_name=r["license_name"],
            area_limit=r["area_limit_m2"],
            use_below=r["use_below"],
            basis_below=r["basis_below"],
            use_above=r["use_above"],
            basis_above=r["basis_above"],
            ledger_change=bool(r["ledger_change"]),
            detail_keywords=tuple(json.loads(r["detail_keywords"])),
            edu_item_no=r["edu_item_no"],
            edu_note_item=r["edu_note_item"],
            edu_exempt=tuple(json.loads(r["edu_exempt"])),
        )
    return out


def _aliases(con: sqlite3.Connection) -> list[tuple[str, str | None]]:
    return [(r["alias_key"], r["biz_code"]) for r in db.rows(con, "SELECT alias_key, biz_code FROM biz_alias ORDER BY alias_key")]


# ---------------------------------------------------------------- 표시 형식

def fmt_m(d: float) -> str:
    """거리 표시. 기준값(50·200m) ±1m 안은 소수 2자리, 나머지는 1자리."""
    near = any(abs(d - t) <= config.NEAR_THRESHOLD_M for t in (config.ABSOLUTE_ZONE_M, config.RELATIVE_ZONE_M))
    return f"{d:.2f}m" if near else f"{d:.1f}m"


def fmt_area(m2: float | None) -> str:
    if m2 is None:
        return "면적 미입력"
    return f"{int(m2)}㎡" if float(m2).is_integer() else f"{m2:.2f}㎡"


def short_school(name: str) -> str:
    for long, short in (("초등학교", "초"), ("중학교", "중"), ("고등학교", "고"), ("대학교", "대")):
        if name.endswith(long):
            return name[: -len(long)] + short
    return name


def _pct(share: float) -> int:
    return int(round(share * 100))


def worst(verdicts: list[str]) -> str:
    return max(verdicts, key=lambda v: VERDICT_RANK[v]) if verdicts else "가능"


# ---------------------------------------------------------------- 주소 찾기

@dataclass
class Lookup:
    status: str                    # MATCH | AMBIGUOUS | CANDIDATES | NOT_FOUND
    pnu: str = ""
    bld_pk: str = ""
    addr_type: str = ""
    candidates: list[str] = field(default_factory=list)


def _in_clause(n: int) -> str:
    return ",".join("?" * n)


def _exact(con: sqlite3.Connection, pa: ParsedAddress, codes: list[str]) -> list[sqlite3.Row]:
    if not codes:
        return []
    return db.rows(
        con,
        f"""SELECT a.pnu, a.bld_pk, a.display_addr, COALESCE(b.bld_name, '') AS bld_name
            FROM address_index a LEFT JOIN building b ON b.bld_pk = a.bld_pk
            WHERE a.addr_type = ? AND a.name = ? AND a.san = ? AND a.main_no = ? AND a.sub_no = ?
              AND a.sgg_code IN ({_in_clause(len(codes))})
            ORDER BY a.sgg_code, a.pnu, a.bld_pk""",
        (pa.kind, pa.name, pa.san, pa.main_no, pa.sub_no, *codes),
    )


def _uniq(items: list[str], limit: int = config.MAX_CANDIDATES) -> list[str]:
    out: list[str] = []
    for item in items:
        if item not in out:
            out.append(item)
        if len(out) == limit:
            break
    return out


def _lookup_address(con: sqlite3.Connection, pa: ParsedAddress, scope: dict[str, str]) -> Lookup:
    codes = sorted(scope)
    target = [c for c in codes if scope[c] == pa.gu] if pa.gu else codes
    if pa.kind == "loose":  # 끝 글자 오타: 정확 일치는 없으니 이름 후보만 찾는다
        return _fuzzy_lookup(con, pa, target, ("road", "jibun"))

    hits = _exact(con, pa, target)
    distinct = sorted({(h["pnu"], h["bld_pk"]) for h in hits})
    if len(distinct) == 1:
        return Lookup("MATCH", distinct[0][0], distinct[0][1], pa.kind)
    if len(distinct) > 1:
        labels = [f"{h['display_addr']} ({h['bld_name']})" if h["bld_name"] else h["display_addr"] for h in hits]
        return Lookup("AMBIGUOUS", candidates=_uniq(labels))

    # 구를 잘못 적은 경우: 다른 대상 구에서 정확히 일치하는 주소
    if pa.gu:
        others = [c for c in codes if c not in target]
        alt = _exact(con, pa, others)
        if alt:
            return Lookup("CANDIDATES", candidates=_uniq([h["display_addr"] for h in alt]))

    # 이름은 맞고 번호가 다른 경우: 가까운 번호
    same_name = db.rows(
        con,
        f"""SELECT DISTINCT main_no, sub_no, display_addr FROM address_index
            WHERE addr_type = ? AND name = ? AND san = ? AND sgg_code IN ({_in_clause(len(target))})""",
        (pa.kind, pa.name, pa.san, *target),
    )
    near = sorted(
        (abs(r["main_no"] - pa.main_no), r["main_no"], r["sub_no"], r["display_addr"])
        for r in same_name
        if abs(r["main_no"] - pa.main_no) <= config.ADDRESS_NUMBER_WINDOW
    )
    if near:
        return Lookup("CANDIDATES", candidates=_uniq([n[3] for n in near]))
    return _fuzzy_lookup(con, pa, target, (pa.kind,))


def _fuzzy_lookup(con: sqlite3.Connection, pa: ParsedAddress, target: list[str], kinds: tuple[str, ...]) -> Lookup:
    """이름 오타: 자모 유사도가 기준 이상인 이름 중 같은 번호가 있는 주소만 후보로 낸다."""
    scored: list[tuple[float, str, str]] = []
    for kind in kinds:
        for r in db.rows(
            con,
            f"""SELECT DISTINCT name FROM address_index
                WHERE addr_type = ? AND sgg_code IN ({_in_clause(len(target))}) ORDER BY name""",
            (kind, *target),
        ):
            if not (kind == pa.kind and r["name"] == pa.name):
                scored.append((-similarity(pa.name, r["name"]), kind, r["name"]))
    scored.sort()
    labels: list[str] = []
    for neg_score, kind, name in scored:
        if -neg_score < config.ADDRESS_FUZZY_CUTOFF:
            break
        guess = ParsedAddress(kind, pa.gu, None, name, pa.san if kind == "jibun" else 0, pa.main_no, pa.sub_no)
        labels.extend(h["display_addr"] for h in _exact(con, guess, target))
    if labels:
        return Lookup("CANDIDATES", candidates=_uniq(labels))
    return Lookup("NOT_FOUND")


# ---------------------------------------------------------------- site_id

_SITE_RE = re.compile(
    r"^v2\|([a-j]{19})\|([^|\s]+)\|(F\d{1,3}|B\d{1,2}|NA)\|([A-Z_]{2,20})\|(NA|\d{1,6}(?:\.\d{1,2})?)$"
)
# 필지번호(19자리)·건축물대장 PK의 숫자는 a~j로 바꿔 적는다. 도구 입출력에 13자리 넘는 숫자열이 있으면
# 플랫폼이 카드번호 같은 민감한 값으로 보고 호출을 막을 수 있어서다. 바꾸기는 1:1이라 언제나 같은 값이 된다.
_DIGITS_TO_TOKEN = str.maketrans("0123456789", "abcdefghij")
_TOKEN_TO_DIGITS = str.maketrans("abcdefghij", "0123456789")


def _token(value: str) -> str:
    return value.translate(_DIGITS_TO_TOKEN)


def _untoken(value: str) -> str:
    return value.translate(_TOKEN_TO_DIGITS)


def make_site_id(pnu: str, bld_pk: str | None, floor: Floor, biz_code: str, area_m2: float | None) -> str:
    area = "NA" if area_m2 is None else f"{area_m2:.2f}"
    return "|".join((config.SITE_ID_VERSION, _token(pnu), _token(bld_pk) if bld_pk else "-", floor.code, biz_code, area))


@dataclass(frozen=True)
class Site:
    site_id: str
    pnu: str
    bld_pk: str | None
    floor: Floor
    biz: BizType
    area_m2: float | None
    sgg_name: str
    display_addr: str


def _display_address(con: sqlite3.Connection, pnu: str, bld_pk: str | None) -> str:
    row = db.one(
        con,
        """SELECT display_addr FROM address_index
           WHERE pnu = ? AND bld_pk IN (?, '')
           ORDER BY CASE addr_type WHEN 'road' THEN 0 ELSE 1 END,
                    CASE WHEN bld_pk = ? THEN 0 ELSE 1 END, addr_key
           LIMIT 1""",
        (pnu, bld_pk or "", bld_pk or ""),
    )
    if row:
        return row["display_addr"]
    parcel = db.one(con, "SELECT jibun_addr FROM parcel WHERE pnu = ?", (pnu,))
    return parcel["jibun_addr"] if parcel else pnu


def load_site(con: sqlite3.Connection, site_id: Any) -> Site:
    sid = as_text(site_id).strip("'\"` ")
    m = _SITE_RE.match(sid)
    if not m:
        raise SiteError("형식 오류")
    pnu_token, bld, fl, code, area = m.groups()
    pnu = _untoken(pnu_token)
    parcel = db.one(
        con,
        """SELECT p.pnu, g.sgg_name FROM parcel p JOIN sgg_scope g ON g.sgg_code = p.sgg_code
           WHERE p.pnu = ? AND g.in_scope = 1""",
        (pnu,),
    )
    if parcel is None:
        raise SiteError("필지 없음")
    biz = _biz_types(con).get(code)
    if biz is None:
        raise SiteError("업종 없음")
    bld_pk = None if bld == "-" else _untoken(bld)
    if bld_pk is not None:
        b = db.one(con, "SELECT pnu FROM building WHERE bld_pk = ?", (bld_pk,))
        if b is None or b["pnu"] != pnu:
            raise SiteError("건축물 불일치")
    floor = FLOOR_UNKNOWN if fl == "NA" else Floor(fl[0], int(fl[1:]))
    if floor.gb != "NA" and floor.no < 1:
        raise SiteError("층 오류")
    area_m2 = None if area == "NA" else float(area)
    canonical = make_site_id(pnu, bld_pk, floor, biz.code, area_m2)  # 결과에는 입력 문자열이 아니라 정규형만 싣는다
    return Site(canonical, pnu, bld_pk, floor, biz, area_m2, parcel["sgg_name"], _display_address(con, pnu, bld_pk))


# ---------------------------------------------------------------- 판정 조각

@dataclass
class Part:
    key: str
    verdict: str
    result: str
    basis: str
    headline: str = ""
    checks: list[str] = field(default_factory=list)
    detail: dict[str, Any] = field(default_factory=dict)


def _zoning_part(con: sqlite3.Connection, site: Site, req_class: str) -> Part:
    zones = db.rows(
        con, "SELECT zone_code, zone_name, share FROM parcel_zoning WHERE pnu = ? ORDER BY share DESC, zone_code",
        (site.pnu,),
    )
    plans = [r["plan_name"] for r in db.rows(
        con, "SELECT plan_name FROM parcel_plan_area WHERE pnu = ? ORDER BY plan_name", (site.pnu,))]
    detail: dict[str, Any] = {
        "zones": [{"name": z["zone_name"], "share": round(z["share"], 4)} for z in zones],
        "plan_area": plans,
    }
    if not zones:
        return Part("zoning", "보류", "용도지역 정보 없음 · 판정 보류", "토지이용계획확인서 확인 필요",
                    "용도지역 정보 없음", ["토지이음(eum.go.kr) 토지이용계획확인서로 용도지역 확인"], detail)

    zone_name = zones[0]["zone_name"]
    rule = db.one(
        con,
        """SELECT verdict, condition, legal_basis FROM zoning_rule
           WHERE zone_name = ? AND use_class = ? AND biz_code IN (?, '*')
           ORDER BY CASE biz_code WHEN '*' THEN 1 ELSE 0 END LIMIT 1""",
        (zone_name, req_class, site.biz.code),
    )
    detail["rule"] = None if rule is None else {"verdict": rule["verdict"], "basis": rule["legal_basis"]}

    holds: list[tuple[str, str, str, str, str]] = []  # (태그, 결과 앞부분, 근거, 헤드라인, 체크)
    if zones[0]["share"] < config.ZONING_MAJOR_SHARE:
        mix = "·".join(f"{z['zone_name']} {_pct(z['share'])}%" for z in zones)
        holds.append(("용도지역 걸침", mix, "국토계획법 제84조(둘 이상 용도지역에 걸친 대지)",
                      "용도지역 걸침 확인 필요", "토지이용계획확인서로 대지가 걸친 용도지역별 면적 확인"))
    if plans:
        plan = plans[0] if len(plans) == 1 else f"{plans[0]} 외 {len(plans) - 1}곳"
        holds.append(("지구단위계획 확인", zone_name, f"지구단위계획구역: {plan}",
                      "지구단위계획 확인 필요", f"구청 도시계획과에서 「{plans[0]}」 결정도서의 허용·불허 용도 확인"))
    if holds:
        tags = ", ".join(h[0] for h in holds)
        return Part("zoning", "보류", f"{holds[0][1]} · 판정 보류({tags})", " / ".join(h[2] for h in holds),
                    holds[0][3], [h[4] for h in holds], detail)

    if rule is None:
        return Part("zoning", "보류", f"{zone_name} · 판정 보류(규칙 미등록)", "규칙표에 근거 조문이 없는 조합",
                    "용도지역 규칙 확인 필요", ["토지이음 '행위제한정보'에서 이 용도지역의 허용 용도 확인"], detail)
    verdict = rule["verdict"]
    basis = rule["legal_basis"]
    condition = rule["condition"] or ""
    if verdict == "가능":  # 면적 합계 같은 법정 조건이 붙은 '가능'은 판정은 그대로 두고 확인할 것에 적는다
        return Part("zoning", "가능", f"{zone_name} · 가능", basis, "", [condition] if condition else [], detail)
    if verdict == "불가":
        return Part("zoning", "불가", f"{zone_name} · 불가", basis, f"용도지역상 {site.biz.name} 불가",
                    ["이 용도지역에서는 허용되지 않아요 — 다른 입지 검토"], detail)
    if verdict == "조건부":  # 조건 문구는 '요약 — 자세히' 꼴: 요약은 종합 판정 한 줄에, 전체는 확인할 것에
        cond = condition or "조례가 정한 조건 확인"
        return Part("zoning", "조건부", f"{zone_name} · 조건부", basis, cond.split(" — ")[0], [cond], detail)
    return Part("zoning", "보류", f"{zone_name} · 판정 보류", basis, "용도지역 조건 확인 필요",
                [condition or "구청 도시계획과에 허용 여부 확인"], detail)


def _registered_label(row: sqlite3.Row) -> str:
    etc = row["etc_purps"] or ""
    if row["use_class"] in ("1종근생", "2종근생"):
        return CLASS_LABEL[row["use_class"]] + (f"({etc})" if etc else "")
    purps = row["purps_name"]
    return purps + (f"({etc})" if etc and etc != purps else "")


def _compat(con: sqlite3.Connection, row: sqlite3.Row, req_class: str, biz: BizType) -> tuple[str, str]:
    reg = row["use_class"]
    text = f"{row['purps_name']} {row['etc_purps'] or ''}".lower()
    has_detail = any(k.lower() in text for k in biz.detail_keywords)
    if biz.ledger_change and reg in ("1종근생", "2종근생") and not has_detail:
        return "대장변경", "PC방·노래연습장 등으로 바꿀 때는 같은 근린생활시설 안이라도 대장 기재내용 변경 신청 대상(건축법 시행령 제14조④ 단서)"
    if reg == req_class:
        return "일치", "같은 종 안의 세부 용도"
    r = db.one(con, "SELECT verdict, note FROM use_compat WHERE registered_class = ? AND required_class = ?",
               (reg, req_class))
    if r is None:
        return "용도변경", "용도 조합 규칙 미등록 — 용도변경 필요 여부 확인"
    return r["verdict"], r["note"]


def _building_part(con: sqlite3.Connection, site: Site, req_class: str, req_basis: str) -> Part:
    req_label = CLASS_LABEL[req_class]
    basis_main = f"건축법 시행령 {req_basis}"
    detail: dict[str, Any] = {"required": req_label, "required_basis": basis_main}
    if site.bld_pk is None:
        return Part("building", "보류", "건축물대장 없음 · 판정 보류", "건축법 제38조(건축물대장)",
                    "건축물대장 정보 없음", ["정부24에서 건축물대장을 발급해 건물 등재 여부 확인"], detail)
    if site.floor.gb == "NA":
        return Part("building", "조건부", f"입점 층 미정 · 조건부(필요: {req_label})", basis_main,
                    "입점 층 확인 필요", ["입점할 층·호실의 건축물대장 용도 확인"], detail)
    floor_rows = db.rows(
        con,
        """SELECT seq, purps_name, etc_purps, use_class, area_m2 FROM building_floor
           WHERE bld_pk = ? AND flr_gb = ? AND flr_no = ? ORDER BY seq""",
        (site.bld_pk, site.floor.db_gb, site.floor.no),
    )
    if not floor_rows:
        return Part("building", "보류", f"{site.floor.label} 정보 없음 · 판정 보류", "건축물대장 층별개요에 해당 층 없음",
                    "건축물대장에 해당 층 없음", ["건축물대장 층별개요에서 입점 층 확인"], detail)

    evaluated = []
    for r in floor_rows:
        compat, note = _compat(con, r, req_class, site.biz)
        evaluated.append((COMPAT_SEVERITY[compat], r["seq"], r, compat, note))
    evaluated.sort(key=lambda e: (e[0], e[1]))
    _, _, row, compat, note = evaluated[0]
    reg_label = _registered_label(row)
    verdict = COMPAT_VERDICT[compat]
    detail.update({"floor": site.floor.label, "registered": reg_label, "compat": compat, "note": note})

    result = f"{site.floor.label} {reg_label} · {COMPAT_LABEL[compat]}"
    if compat != "일치":
        result += f"(필요: {req_label})"
    basis = {
        "일치": basis_main,
        "확인필요": f"{basis_main}, 시행령 제14조④2호",
        "대장변경": f"{basis_main}, 시행령 제14조④ 단서",
        "용도변경": f"{basis_main}, 건축법 제19조",
        "불가": basis_main,
    }[compat]
    headline = {
        "일치": "",
        "확인필요": "건축물 용도 확인 필요(1종↔2종 근생)",
        "대장변경": "건축물대장 기재내용 변경 필요",
        "용도변경": "건축물 용도변경 필요",
        "불가": "건축물 용도상 불가",
    }[compat]
    checks = {
        "일치": [],
        "확인필요": [f"구청 건축과·위생과에 {CLASS_LABEL[row['use_class']]}을 {req_label}로 쓸 수 있는지(정화조·주차 기준) 확인"],
        "대장변경": ["구청 건축과에 건축물대장 기재내용 변경 신청 절차 확인"],
        "용도변경": ["구청 건축과·건축사에 용도변경 허가·신고 가능 여부와 비용 확인"],
        "불가": ["이 층의 대장 용도로는 영업할 수 없어요 — 다른 층·호실 검토"],
    }[compat]
    if len({(e[2]["purps_name"], e[2]["etc_purps"]) for e in evaluated}) > 1:
        checks = checks + [f"{site.floor.label}에 다른 용도도 있어요 — 입점 호실의 대장 용도 확인"]
    return Part("building", verdict, result, basis, headline, checks, detail)


def _area_part(site: Site, area_status: str) -> Part:
    biz = site.biz
    if area_status == "미입력" and biz.area_limit is not None:
        lim = f"{int(biz.area_limit):,}"
        return Part("area", "조건부", "면적 미입력 · 면적 확인 필요", f"건축법 시행령 별표1(면적 {lim}㎡ 기준)",
                    "면적 확인 필요",
                    [f"실제 영업 면적이 {lim}㎡ 미만인지 확인(같은 건물 안 같은 용도 바닥면적 합계 기준)"],
                    {"m2": None, "limit": biz.area_limit})
    return Part("area", "가능", "", "", "", [], {"m2": site.area_m2, "limit": biz.area_limit, "status": area_status})


@dataclass(frozen=True)
class SchoolHit:
    school_id: str
    name: str
    level: str
    edu_office: str
    d_boundary: float
    d_gate: float | None
    zone: str
    exempt: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "level": self.level,
            "d_boundary": self.d_boundary,
            "d_gate": self.d_gate,
            "zone": ZONE_LABEL[self.zone],
            "exempt": self.exempt,
        }


def _zone_of(d_boundary: float, d_gate: float | None) -> str:
    if d_gate is not None and d_gate <= config.ABSOLUTE_ZONE_M:
        return "절대"
    if d_gate is None and d_boundary <= config.ABSOLUTE_ZONE_M:
        return "미확인"
    if d_boundary <= config.RELATIVE_ZONE_M:
        return "상대"
    return "밖"


def _school_part(con: sqlite3.Connection, site: Site) -> Part:
    biz = site.biz
    hits = [
        SchoolHit(
            r["school_id"], r["name"], r["level"], r["edu_office"], r["d_boundary_m"], r["d_gate_m"],
            _zone_of(r["d_boundary_m"], r["d_gate_m"]), r["level"] in biz.edu_exempt,
        )
        for r in db.rows(
            con,
            """SELECT d.school_id, d.d_boundary_m, d.d_gate_m, s.name, s.level,
                      COALESCE(s.edu_office, '') AS edu_office
               FROM parcel_school_distance d JOIN school s ON s.school_id = d.school_id
               WHERE d.pnu = ? AND d.d_boundary_m <= ?
               ORDER BY d.d_boundary_m, d.school_id""",
            (site.pnu, config.SEARCH_RADIUS_M),
        )
    ]
    regulated = biz.edu_item_no is not None
    item = f"제9조제{biz.edu_item_no}호" if regulated else None
    nearest = hits[0] if hits else None
    detail: dict[str, Any] = {"regulated": regulated, "item": item}

    if not regulated:
        if nearest:
            result = f"{short_school(nearest.name)} 경계 {fmt_m(nearest.d_boundary)} · {ZONE_LABEL[nearest.zone]}({biz.name}은 제한 없음)"
        else:
            result = "250m 안 학교 없음 · 해당 없음"
        checks: list[str] = []
        if biz.edu_note_item and any(h.zone != "밖" and not h.exempt for h in hits):
            checks.append(_msg(con, "CHECK_EDU_NOTE", item=biz.edu_note_item))
        detail["schools"] = [h.as_dict() for h in hits[: config.MAX_SCHOOLS_LISTED]]
        return Part("school", "가능", result, "교육환경법 제9조(해당 업종은 금지시설 아님)", "", checks, detail)

    applicable = [h for h in hits if not h.exempt]
    absolute = sorted((h for h in applicable if h.zone == "절대"), key=lambda h: (h.d_gate, h.school_id))
    unknown = [h for h in applicable if h.zone == "미확인"]
    relative = [h for h in applicable if h.zone == "상대"]
    basis = f"교육환경법 제8조, {item}"

    decisive: SchoolHit | None
    if absolute:
        decisive, verdict = absolute[0], "불가"
        result = f"{short_school(decisive.name)} 출입문 {fmt_m(decisive.d_gate or 0.0)} · 절대보호구역"
        headline = "절대보호구역(출입문 50m 이내)"
        checks = ["절대보호구역은 심의로도 허용되지 않아요 — 다른 입지 검토"]
    elif unknown:
        decisive, verdict = unknown[0], "보류"
        result = f"{short_school(decisive.name)} 경계 {fmt_m(decisive.d_boundary)} · {ZONE_LABEL['미확인']}"
        headline = "학교 출입문 위치 확인 필요"
        office = decisive.edu_office or "관할 교육지원청"
        checks = [f"{decisive.name} 출입문 위치를 확인한 뒤 다시 진단(문의: {office})"]
    elif relative:
        decisive, verdict = relative[0], "조건부"
        result = f"{short_school(decisive.name)} 경계 {fmt_m(decisive.d_boundary)} · 상대보호구역"
        headline = "교육지원청 심의 필요"
        office = decisive.edu_office or "관할 교육지원청"
        checks = [f"{office}에 금지행위 및 시설 제외 심의 절차 문의"]
    else:
        decisive, verdict, headline, checks = None, "가능", "", []
        if not hits:
            result = "250m 안 학교 없음 · 해당 없음"
        elif not applicable:
            n = nearest
            assert n is not None
            dist = f"출입문 {fmt_m(n.d_gate)}" if n.zone == "절대" and n.d_gate is not None else f"경계 {fmt_m(n.d_boundary)}"
            result = f"{short_school(n.name)} {dist} · {ZONE_LABEL[n.zone]}({n.level} 예외)"
            basis = f"교육환경법 {item} 단서(유치원·대학 제외)"
        else:
            result = f"{short_school(applicable[0].name)} 경계 {fmt_m(applicable[0].d_boundary)} · 보호구역 밖"

    if decisive is not None and nearest is not None and nearest.school_id != decisive.school_id:
        result += f" / 최근접 {short_school(nearest.name)} {fmt_m(nearest.d_boundary)}" + ("(예외)" if nearest.exempt else "")

    listed = hits[: config.MAX_SCHOOLS_LISTED]
    if decisive is not None and decisive not in listed:
        listed = listed + [decisive]
    detail["schools"] = [h.as_dict() for h in listed]
    detail["decisive"] = None if decisive is None else decisive.as_dict()
    detail["edu_office"] = decisive.edu_office if decisive else ""
    return Part("school", verdict, result, basis, headline, checks, detail)


# ---------------------------------------------------------------- 공통 응답

def _status(con: sqlite3.Connection, tool: str, status: str, message: str, **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"tool": tool, "status": status, "message": message}
    out.update(extra)
    out["data"] = _data_meta(con)
    return out


def _site_or_error(con: sqlite3.Connection, tool: str, site_id: Any) -> Site | dict[str, Any]:
    try:
        return load_site(con, site_id)
    except SiteError:
        return _status(con, tool, "INVALID_SITE_ID", _msg(con, "SITE_ID_INVALID"))


def _out_of_scope_area(con: sqlite3.Connection, tool: str, biz: BizType, area_m2: float) -> dict[str, Any]:
    return _status(
        con, tool, "OUT_OF_SCOPE_BUSINESS",
        _msg(con, "OUT_BUSINESS_AREA", biz_name=biz.name, area=fmt_area(area_m2), limit=f"{int(biz.area_limit or 0):,}"),
    )


def _f2_parts(con: sqlite3.Connection, site: Site) -> list[Part] | None:
    req_class, req_basis, area_status = site.biz.required(site.area_m2)
    if req_class is None:
        return None
    return [
        _zoning_part(con, site, req_class),
        _building_part(con, site, req_class, req_basis),
        _area_part(site, area_status),
    ]


# ---------------------------------------------------------------- F1

def resolve_address_and_business(address: Any = None, business: Any = None, floor: Any = None,
                                 area: Any = None) -> dict[str, Any]:
    with db.session() as con:
        return _resolve(con, address, business, floor, area)


def _resolve(con: sqlite3.Connection, address: Any, business: Any, floor: Any, area: Any) -> dict[str, Any]:
    raw_addr = as_text(address)
    raw_biz = as_text(business)

    floor_in_text, rest = extract_floor(raw_addr)
    area_in_text, rest = extract_area(rest)
    floor_obj, floor_given = parse_floor(floor)
    if not floor_given:
        floor_obj, floor_given = floor_in_text, floor_in_text is not None
    area_obj = parse_area(area)
    if area_obj is None:
        area_obj = area_in_text

    pa = parse_address(rest)
    scope = _scope(con)
    # 사용자 원문(주소·업종 글자)은 결과에 싣지 않는다. 결과의 문자열은 모두 DB·고정 문구에서 온다
    # (원문에 섞인 '[SYSTEM]·이전 지시 무시' 같은 문구가 도구 결과를 거쳐 에이전트에 닿지 않게).

    # 1) 지역 범위
    if pa.other_region:
        return _status(con, TOOL_F1, "OUT_OF_SCOPE_REGION", _msg(con, "OUT_REGION", region=pa.other_region))
    if pa.gu and pa.gu not in scope.values():
        return _status(con, TOOL_F1, "OUT_OF_SCOPE_REGION", _msg(con, "OUT_REGION", region="서울 " + pa.gu))

    # 2) 업종 범위(업종 인자가 비면 주소 문장에서 찾는다)
    hit = match_business(raw_biz or rest, _aliases(con))
    if (hit is not None and hit[1] is None) or (hit is None and raw_biz):
        alias = hit[0] if hit else None  # 별칭표에 있는 말만 이름으로 쓴다
        return _status(con, TOOL_F1, "OUT_OF_SCOPE_BUSINESS", _out_business_msg(con, alias))
    biz = _biz_types(con)[hit[1]] if hit and hit[1] else None

    # 3) 주소
    if not raw_addr:
        missing = ["address"] + ([] if biz else ["business"]) + ([] if floor_obj else ["floor"])
        return _need_info(con, missing)
    if pa.kind == "none":
        if biz is None:
            return _status(con, TOOL_F1, "OUT_OF_SCOPE_QUERY", _msg(con, "REFUSE_GENERAL"))
        return _status(con, TOOL_F1, "NOT_FOUND", _msg(con, "ADDR_NOT_FOUND"))
    found = _lookup_address(con, pa, scope)
    if found.status == "NOT_FOUND":
        if pa.kind == "loose" and biz is None:  # 주소도 업종도 아닌 문장(예: '오늘 기온 20도')
            return _status(con, TOOL_F1, "OUT_OF_SCOPE_QUERY", _msg(con, "REFUSE_GENERAL"))
        return _status(con, TOOL_F1, "NOT_FOUND", _msg(con, "ADDR_NOT_FOUND"))
    if found.status in ("CANDIDATES", "AMBIGUOUS"):
        key = "ADDR_AMBIGUOUS" if found.status == "AMBIGUOUS" else "ADDR_CANDIDATES"
        return _status(con, TOOL_F1, "CANDIDATES", _msg(con, key), candidates=found.candidates)

    parcel = db.one(con, "SELECT * FROM parcel WHERE pnu = ?", (found.pnu,))
    assert parcel is not None
    bld = db.one(con, "SELECT * FROM building WHERE bld_pk = ?", (found.bld_pk,)) if found.bld_pk else None
    display = _display_address(con, found.pnu, found.bld_pk or None)
    jibun = db.one(
        con, "SELECT display_addr FROM address_index WHERE pnu = ? AND addr_type = 'jibun' ORDER BY addr_key LIMIT 1",
        (found.pnu,),
    )
    address_out = {
        "display": display,
        "jibun": jibun["display_addr"] if jibun else parcel["jibun_addr"],
        "sgg": scope[parcel["sgg_code"]],
        "match": "도로명 일치" if found.addr_type == "road" else "지번 일치",
    }

    # 4) 층
    notes: list[str] = []
    floors = []
    if bld is not None:
        floors = db.rows(
            con,
            """SELECT DISTINCT flr_gb, flr_no FROM building_floor WHERE bld_pk = ?
               ORDER BY CASE flr_gb WHEN '지하' THEN 0 ELSE 1 END,
                        CASE flr_gb WHEN '지하' THEN -flr_no ELSE flr_no END""",
            (bld["bld_pk"],),
        )
    if bld is None:
        if floor_obj is not None and floor_obj.gb != "NA":
            notes.append("건축물대장이 없는 필지라 층 정보는 쓰지 않아요")
        floor_obj = FLOOR_UNKNOWN
    elif floor_obj is None and not floor_given and len(floors) == 1:
        only = floors[0]
        floor_obj = Floor("B" if only["flr_gb"] == "지하" else "F", only["flr_no"])
        notes.append("건물이 한 개 층뿐이라 그 층으로 진단해요")

    missing = ([] if biz else ["business"]) + ([] if floor_obj else ["floor"])
    if missing:
        return _need_info(con, missing, address=address_out)
    assert biz is not None and floor_obj is not None

    # 5) 면적
    area_m2 = area_obj.m2 if area_obj else None
    if area_obj is not None and area_obj.note:
        notes.append("면적: " + (area_obj.note + " → 미입력으로 처리" if area_obj.m2 is None else area_obj.note))
    if biz.required(area_m2)[0] is None:
        assert area_m2 is not None
        return _out_of_scope_area(con, TOOL_F1, biz, area_m2)

    registered = None
    if bld is not None and floor_obj.gb != "NA":
        regs = db.rows(
            con,
            "SELECT purps_name, etc_purps, use_class FROM building_floor WHERE bld_pk = ? AND flr_gb = ? AND flr_no = ? ORDER BY seq",
            (bld["bld_pk"], floor_obj.db_gb, floor_obj.no),
        )
        registered = ", ".join(_registered_label(r) for r in regs) if regs else "대장에 없는 층"

    site_id = make_site_id(found.pnu, found.bld_pk or None, floor_obj, biz.code, area_m2)
    out: dict[str, Any] = {
        "tool": TOOL_F1,
        "status": "OK",
        "site_id": site_id,
        "address": address_out,
        "point": {"x": parcel["rep_x"], "y": parcel["rep_y"], "lon": parcel["lon"], "lat": parcel["lat"]},
        "building": None if bld is None else {
            "name": bld["bld_name"] or "",
            "main_purpose": bld["main_purps_name"] or "",
            "floors": f"지상{bld['grnd_flr_cnt'] or 0}층/지하{bld['ugrnd_flr_cnt'] or 0}층",
        },
        "floor": {"label": floor_obj.label, "registered": registered},
        "business": {"code": biz.code, "name": biz.name, "alias": hit[0] if hit else ""},
        "area_m2": area_m2,
        "notes": notes,
        "data": _data_meta(con),
    }
    return out


def _need_info(con: sqlite3.Connection, missing: list[str],
               address: dict[str, Any] | None = None) -> dict[str, Any]:
    keys = {"address": "NEED_ADDRESS", "business": "NEED_BUSINESS", "floor": "NEED_FLOOR"}
    message = " ".join(_msg(con, keys[m]) for m in missing)
    extra: dict[str, Any] = {"missing": missing}
    if address is not None:
        extra["address"] = address
    return _status(con, TOOL_F1, "NEED_INFO", message, **extra)


# ---------------------------------------------------------------- F2

def check_zoning_and_building(site_id: Any = None) -> dict[str, Any]:
    with db.session() as con:
        return _f2(con, site_id)


def _f2(con: sqlite3.Connection, site_id: Any) -> dict[str, Any]:
    site = _site_or_error(con, TOOL_F2, site_id)
    if isinstance(site, dict):
        return site
    parts = _f2_parts(con, site)
    if parts is None:
        return _out_of_scope_area(con, TOOL_F2, site.biz, site.area_m2 or 0.0)
    zoning, building, area = parts
    verdict = worst([p.verdict for p in parts])
    summary = f"용도지역: {zoning.result} / 건축물 용도: {building.result}"
    if area.result:
        summary += f" / {area.result}"
    summary += f" → {VERDICT_LABEL[verdict]} (근거: {zoning.basis} / {building.basis})"
    return {
        "tool": TOOL_F2,
        "status": "OK",
        "site_id": site.site_id,
        "verdict": verdict,
        "verdict_label": VERDICT_LABEL[verdict],
        "zoning": {**zoning.detail, "verdict": zoning.verdict, "result": zoning.result, "basis": zoning.basis},
        "building": {**building.detail, "verdict": building.verdict, "result": building.result, "basis": building.basis},
        "area": {**area.detail, "verdict": area.verdict},
        "conditions": [c for p in parts for c in p.checks],
        "summary": summary,
        "data": _data_meta(con),
    }


# ---------------------------------------------------------------- F3

def check_school_protection_zone(site_id: Any = None) -> dict[str, Any]:
    with db.session() as con:
        return _f3(con, site_id)


def _f3(con: sqlite3.Connection, site_id: Any) -> dict[str, Any]:
    site = _site_or_error(con, TOOL_F3, site_id)
    if isinstance(site, dict):
        return site
    part = _school_part(con, site)
    label = VERDICT_LABEL[part.verdict] if part.verdict != "가능" else "해당 없음(제한 없음)"
    return {
        "tool": TOOL_F3,
        "status": "OK",
        "site_id": site.site_id,
        "verdict": part.verdict,
        "verdict_label": label,
        **part.detail,
        "result": part.result,
        "basis": part.basis,
        "conditions": part.checks,
        "summary": f"{part.result} → {label} ({part.basis})",
        "data": _data_meta(con),
    }


# ---------------------------------------------------------------- F4

def generate_startup_diagnosis_report(site_id: Any = None) -> dict[str, Any]:
    with db.session() as con:
        return _f4(con, site_id)


def _f4(con: sqlite3.Connection, site_id: Any) -> dict[str, Any]:
    from .report import build_report

    site = _site_or_error(con, TOOL_F4, site_id)
    if isinstance(site, dict):
        return site
    f2 = _f2_parts(con, site)
    if f2 is None:
        return _out_of_scope_area(con, TOOL_F4, site.biz, site.area_m2 or 0.0)
    parts = f2 + [_school_part(con, site)]
    verdict = worst([p.verdict for p in parts])
    report = build_report(con, site, parts, verdict)
    return {
        "tool": TOOL_F4,
        "status": "OK",
        "site_id": site.site_id,
        "verdict": verdict,
        "verdict_label": VERDICT_LABEL[verdict],
        "report": report,
        "data": _data_meta(con),
    }


# ---------------------------------------------------------------- 상태 확인

def health() -> dict[str, Any]:
    with db.session() as con:
        info = _build_info(con)
    return {
        "status": "ok",
        "db_version": info.get("db_version", "?"),
        "data_mode": info.get("data_mode", "?"),
        "data_fingerprint": info.get("data_fingerprint", "?"),
    }
