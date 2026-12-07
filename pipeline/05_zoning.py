"""05 용도지역·지구단위계획: 폴리곤을 EPSG:5186으로 바꿔 대상 구 필지와 겹친 면적 비율을 계산한다(1㎡ 미만 조각은 버림).

- 용도지역(D1): 세부 용도지역명 열을 자동으로 찾고, 코드만 있으면 코드표로 이름을 붙인다.
- 지구단위계획(D2): 필지 면적의 5% 이상 겹치면 구역 안으로 본다. raw/D2_plan/manual/ 의 직접 그린 구역과
  plan_rules.csv(법정동·용도지역 조건의 근사 규칙)도 함께 적용한다.
"""
from __future__ import annotations

import csv
import re
from collections import Counter, defaultdict
from typing import Any

from . import config
from .util import Ctx, StepError, clean, connect, in_scope_codes, list_files, load_overrides, set_metric

GEO_SUFFIXES = (".shp", ".gpkg", ".geojson", ".json")
CODE_RE = re.compile(r"^UQA\d{3}$")
NAME_TO_CODE = {v: k for k, v in config.ZONE_CODE_NAMES.items()}


_FIXES = (("재2종", "제2종"), ("제2일반", "제2종일반"), ("자역녹지", "자연녹지"), ("자연녹지지역", "자연녹지지역"))


def normalize_zone_name(text: str) -> str | None:
    """도면명 → 정식 용도지역명. '제2종일반주거지역(7층이하)', '2종일반주거지역', '녹번 제1-2지구 자연녹지지역' 같은
    변형을 정리한다. 정식 이름으로 맞출 수 없으면 None."""
    s = re.sub(r"\s+", "", text or "")
    s = re.sub(r"\([^)]*\)", "", s)               # (7층이하) 같은 괄호 설명
    s = re.sub(r"_?\d+(?:층|충)?(?:이하)?", lambda m: "" if ("층" in m.group(0) or "충" in m.group(0) or m.group(0).startswith("_")) else m.group(0), s)
    for a, b in _FIXES:
        s = s.replace(a, b)
    if not s:
        return None
    for name in sorted(config.ZONE_NAMES, key=len, reverse=True):  # 이름이 문자열 안에 들어 있으면 그것
        if name in s:
            return name
    t = s if not s[0].isdigit() else "제" + s
    if t.endswith("지"):
        t += "역"
    if not t.endswith("지역"):
        t += "지역"
    return t if t in config.ZONE_NAMES else None


def zone_of(raw_name: str, code: str) -> tuple[str | None, str | None, bool]:
    """(정식 용도지역명, 대표 코드, 이름·코드가 서로 다른지). 표준 코드(UQA…)를 먼저 믿고, 모르는 코드면 이름으로."""
    by_code = config.ZONE_CODE_NAMES.get(code)
    by_name = normalize_zone_name(raw_name)
    name = by_code or by_name
    if name is None:
        return None, None, False
    canon = config.CANONICAL_ZONE_CODE.get(code, code) if by_code else NAME_TO_CODE.get(name, name)
    return name, canon, bool(by_code and by_name and by_code != by_name)


def detect_columns(props: list[dict[str, Any]], over: dict[str, str]) -> tuple[str | None, str | None]:
    sample = props[:5000]
    keys = list(sample[0].keys()) if sample else []
    name_col, code_col = over.get("zone_name"), over.get("zone_code")
    if not name_col:
        best, hits_best = None, 0
        for k in keys:
            vals = [clean(p.get(k)) for p in sample]
            hits = sum(1 for v in vals if normalize_zone_name(v))
            if hits > hits_best:
                best, hits_best = k, hits
        if best and hits_best >= 0.5 * len(sample):
            name_col = best
    if not code_col:  # 대분류(LCLAS_CL: UQA100) 말고 세부 코드(ATRB_SE: UQA122) 열을 고른다
        best, hits_best = None, 0
        for k in keys:
            hits = sum(1 for p in sample if clean(p.get(k)) in config.ZONE_CODE_NAMES)
            if hits > hits_best:
                best, hits_best = k, hits
        if best and hits_best >= 0.3 * len(sample):
            code_col = best
    if not name_col and not code_col:
        preview = {k: sorted({clean(p.get(k)) for p in sample[:200]})[:5] for k in keys}
        raise StepError(
            "용도지역 파일에서 세부 용도지역명(예: 제2종일반주거지역)이나 코드(UQA122) 열을 찾지 못했어요.\n"
            f"  열과 값 예시: {preview}\n"
            "  '도시지역' 같은 대분류만 있다면 서울 열린데이터광장 '용도지역(도시지역) 공간정보'(OA-21136)를 받아 D1_zoning에 넣으세요.\n"
            '  열 이름을 알면 raw/columns.json에 {"D1_zoning": {"zone_name": "열이름"}} 처럼 적어 주세요.'
        )
    return name_col, code_col


def load_inscope_parcels(ctx: Ctx, con) -> tuple[list[str], list[Any], list[float]]:
    codes = in_scope_codes(con)
    rows = con.execute(
        f"SELECT pnu, area_m2, geom_wkt FROM parcel WHERE sgg_code IN ({','.join('?' * len(codes))}) ORDER BY pnu",
        codes).fetchall()
    return [r[0] for r in rows], ctx.backend.from_wkt([r[2] for r in rows]), [r[1] for r in rows]


def _extent_filter(be, parcels: list[Any], geoms: list[Any], margin: float = 20.0) -> list[int]:
    pb = be.bounds(parcels)
    x0, y0 = min(b[0] for b in pb) - margin, min(b[1] for b in pb) - margin
    x1, y1 = max(b[2] for b in pb) + margin, max(b[3] for b in pb) + margin
    return [i for i, b in enumerate(be.bounds(geoms)) if not (b[0] > x1 or b[2] < x0 or b[1] > y1 or b[3] < y0)]


def run(ctx: Ctx) -> None:
    con = connect(ctx)
    be = ctx.backend
    over = load_overrides(ctx.raw)
    pnus, parcels, p_area = load_inscope_parcels(ctx, con)
    if not pnus:
        raise StepError("대상 구 필지가 없어요. 02_parcels를 먼저 실행하세요.")

    # ---- 용도지역
    files = list_files(ctx.raw / "D1_zoning", GEO_SUFFIXES)
    if not files:
        raise StepError("raw/D1_zoning 에 용도지역 파일(.shp 등)이 없어요.")
    zone_geoms: list[Any] = []
    zone_keys: list[tuple[str, str]] = []
    unknown_names: set[str] = set()
    conflicts: Counter = Counter()
    for f in files:
        layer = be.read(f, crs=ctx.options.get("d1_crs"))
        name_col, code_col = detect_columns(layer.props, over.get("D1_zoning", {}))
        geoms = be.make_valid_polygonal(layer.geoms)
        keep = set(_extent_filter(be, parcels, [g for g in geoms if g is not None]))
        idx = [i for i, g in enumerate(geoms) if g is not None]
        for k, i in enumerate(idx):
            if k not in keep:
                continue
            props = layer.props[i]
            code = clean(props.get(code_col)) if code_col else ""
            raw_name = clean(props.get(name_col)) if name_col else ""
            name, canon, conflict = zone_of(raw_name, code)
            if conflict:
                conflicts[(raw_name, code, name)] += 1
            if not name:
                if raw_name or code:
                    unknown_names.add(f"{raw_name}({code})" if code else raw_name)
                continue
            zone_geoms.append(geoms[i])
            zone_keys.append((canon, name))
        ctx.say(f"  {f.name}: {layer.source_crs} → EPSG:5186, 대상 범위 구역 {len(keep):,}개(이름 열: {name_col}, 코드 열: {code_col})")

    sums: dict[tuple[str, str, str], float] = defaultdict(float)
    for i, j, a in be.overlay_areas(parcels, zone_geoms, config.MIN_PIECE_M2):
        code, name = zone_keys[j]
        sums[(pnus[i], code, name)] += a
    area_of = dict(zip(pnus, p_area))
    zoning_rows = []
    for (pnu, code, name), a in sorted(sums.items()):
        share = round(min(1.0, a / area_of[pnu]), 4) if area_of[pnu] > 0 else 0.0
        if share > 0:
            zoning_rows.append((pnu, code, name, share))

    # ---- 지구단위계획
    plan_rows: set[tuple[str, str]] = set()
    plan_files = [f for f in list_files(ctx.raw / "D2_plan", GEO_SUFFIXES)]
    for f in plan_files:
        layer = be.read(f, crs=ctx.options.get("d2_crs"))
        o = over.get("D2_plan", {}).get("plan_name")
        keys = list(layer.props[0].keys()) if layer.props else []
        if not o:
            o = next((k for k in keys if sum("지구단위" in clean(p.get(k)) for p in layer.props) >= 0.3 * len(layer.props)), None)
            o = o or next((k for k in keys if k.lower() in ("plan_name", "name", "dgm_nm")), None)
        geoms = be.make_valid_polygonal(layer.geoms)
        idx = [i for i, g in enumerate(geoms) if g is not None]
        names = [clean(layer.props[i].get(o)) if o else "" for i in idx]
        areas = be.overlay_areas(parcels, [geoms[i] for i in idx], config.MIN_PIECE_M2)
        hit = 0
        for pi, zj, a in areas:
            if area_of[pnus[pi]] > 0 and a / area_of[pnus[pi]] >= config.PLAN_SHARE_MIN:
                plan_rows.add((pnus[pi], names[zj] or f"{f.stem} 지구단위계획구역"))
                hit += 1
        ctx.say(f"  {f.relative_to(ctx.raw)}: 구역 {len(idx):,}개, 겹친 필지 {hit:,}건")

    rules_file = ctx.raw / "D2_plan" / "plan_rules.csv"
    rule_hits = 0
    if rules_file.exists():
        dong = {r[0]: r[1] for r in con.execute("SELECT bjdong_code, name FROM stg_bjdong")}
        top: dict[str, tuple[str, float]] = {}
        for pnu, _code, name, share in zoning_rows:
            if pnu not in top or share > top[pnu][1]:
                top[pnu] = (name, share)
        with rules_file.open(encoding="utf-8-sig", newline="") as fh:
            rules = [r for r in csv.DictReader(fh) if (r.get("enabled") or "").strip() == "1"]
        for r in rules:
            for pnu in pnus:
                if dong.get(pnu[:10]) == r["dong_name"].strip() and top.get(pnu, ("", 0))[0] == r["zone_name"].strip():
                    if (pnu, r["plan_name"].strip()) not in plan_rows:
                        plan_rows.add((pnu, r["plan_name"].strip()))
                        rule_hits += 1
        if rules:
            ctx.say(f"  plan_rules.csv 근사 규칙 {len(rules)}개 → 추가 필지 {rule_hits:,}건")

    with con:
        con.execute("DELETE FROM parcel_zoning")
        con.execute("DELETE FROM parcel_plan_area")
        con.executemany("INSERT INTO parcel_zoning VALUES (?,?,?,?)", zoning_rows)
        con.executemany("INSERT INTO parcel_plan_area VALUES (?,?)", sorted(plan_rows))
        zoned = {r[0] for r in zoning_rows}
        top_share: dict[str, float] = defaultdict(float)
        for pnu, _c, _n, share in zoning_rows:
            top_share[pnu] = max(top_share[pnu], share)
        split = sum(1 for v in top_share.values() if v < 0.95)
        set_metric(con, "zoning", {"parcels": len(pnus), "zoned": len(zoned), "split": split,
                                   "unknown_zone_values": sorted(unknown_names)[:20],
                                   "name_code_conflicts": [f"{a}({b})→{c}: {n}" for (a, b, c), n in sorted(conflicts.items())][:20],
                                   "plan_parcels": len({p for p, _ in plan_rows}), "plan_rule_parcels": rule_hits})
    con.close()
    ctx.say(f"  용도지역 매칭 {len(zoned):,}/{len(pnus):,}필지, 걸침(95% 미만) {split:,}필지, 지구단위계획 {len({p for p, _ in plan_rows}):,}필지"
            f"{f', 이름을 모르는 값 {sorted(unknown_names)[:5]}' if unknown_names else ''}")


if __name__ == "__main__":
    from .run import main_single

    main_single("05")
