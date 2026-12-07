"""02 필지: 연속지적도에서 대상 구(+이웃 구 일부)의 필지를 골라 EPSG:5186으로 바꾸고, 깨진 폴리곤을 고친 뒤
대표점(필지 안의 점)·면적·위경도를 구해 parcel에 넣는다. 지목(학교용지 '학' 등)은 학교 부지 복원용으로 따로 둔다.
"""
from __future__ import annotations

import math
import re
from typing import Any

from . import bjdong, config
from .util import Ctx, StepError, clean, connect, list_files, load_overrides, set_metric

GEO_SUFFIXES = (".shp", ".gpkg", ".geojson", ".json")
JIMOK_RE = re.compile(r"([가-힣]+)\s*$")
JIBUN_RE = re.compile(r"^(산\s*)?\d+(-\d+)?\s*[가-힣]{1,2}$")  # '685-7대', '1-1 도', '산12임'(지번+지목)
CELL_M = 200.0


def detect_field(props: list[dict[str, Any]], names: tuple[str, ...]) -> str | None:
    if not props:
        return None
    keys = list(props[0].keys())
    lowered = {k.lower(): k for k in keys}
    for n in names:
        if n.lower() in lowered:
            return lowered[n.lower()]
    return None


def detect_pnu_field(props: list[dict[str, Any]]) -> str:
    named = detect_field(props, ("PNU", "pnu", "A1"))
    if named:
        return named
    best, best_hits = None, 0
    sample = props[:500]
    for k in (sample[0].keys() if sample else []):
        hits = sum(1 for p in sample if re.fullmatch(r"\d{19}", clean(p.get(k))))
        if hits > best_hits:
            best, best_hits = k, hits
    if best is None or best_hits < 0.9 * len(sample):
        raise StepError(f"연속지적도에서 PNU(19자리) 열을 찾지 못했어요. 열: {list(sample[0].keys()) if sample else []}\n"
                        '  raw/columns.json에 {"D4_parcel": {"pnu": "열이름"}} 처럼 적어 주세요.')
    return best


def detect_jibun_field(props: list[dict[str, Any]]) -> str | None:
    """지번+지목 열. 이름(JIBUN)이 없으면 값 모양으로 찾는다(V-World 연속지적도형정보는 A0~A7 열이고 A5가 '1-1 도' 꼴)."""
    named = detect_field(props, ("JIBUN", "jibun", "지번"))
    if named:
        return named
    sample = props[:300]
    best, best_hits = None, 0
    for k in (sample[0].keys() if sample else []):
        hits = sum(1 for p in sample if JIBUN_RE.match(clean(p.get(k))))
        if hits > best_hits:
            best, best_hits = k, hits
    return best if sample and best_hits >= 0.8 * len(sample) else None


def detect_addr_field(props: list[dict[str, Any]]) -> str | None:
    """'서울특별시 성동구 성수동1가 685-700' 같은 지번 주소 열(있으면 법정동 이름 사전에 쓴다)."""
    sample = props[:300]
    for k in (sample[0].keys() if sample else []):
        hits = sum(1 for p in sample if bjdong.dong_of(clean(p.get(k))))
        if sample and hits >= 0.8 * len(sample):
            return k
    return None


def cells_of(b: tuple[float, float, float, float], cell: float = CELL_M) -> set[tuple[int, int]]:
    x0, y0, x1, y1 = (int(math.floor(v / cell)) for v in b)
    return {(i, j) for i in range(x0, x1 + 1) for j in range(y0, y1 + 1)}


def dilate(cells: set[tuple[int, int]], k: int) -> set[tuple[int, int]]:
    return {(i + di, j + dj) for i, j in cells for di in range(-k, k + 1) for dj in range(-k, k + 1)}


def run(ctx: Ctx) -> None:
    con = connect(ctx)
    be = ctx.backend
    files = list_files(ctx.raw / "D4_parcel", GEO_SUFFIXES)
    if not files:
        raise StepError("raw/D4_parcel 에 연속지적도 파일(.shp 등)이 없어요.")
    scope = {r["sgg_code"]: r["in_scope"] for r in con.execute("SELECT sgg_code, in_scope FROM sgg_scope")}
    over = load_overrides(ctx.raw).get("D4_parcel", {})

    by_pnu: dict[str, list[Any]] = {}
    jibun: dict[str, str] = {}
    learned: set[tuple[str, str]] = set()
    for f in files:
        # 열 이름(PNU·A1 등)을 먼저 알아야 대상 구만 걸러 읽을 수 있다(못 거르면 서울 전체 90만 필지를 다 읽는다)
        guess = over.get("pnu") or detect_pnu_field(be.read(f, crs=ctx.options.get("d4_crs"), limit=200).props)
        where = " OR ".join(f"{guess} LIKE '{code}%'" for code in sorted(scope))
        layer = be.read(f, crs=ctx.options.get("d4_crs"), where=where)
        if not layer.props:
            ctx.say(f"  {f.name}: 대상 구 필지 없음")
            continue
        field = over.get("pnu") or detect_pnu_field(layer.props)
        jfield = over.get("jibun") or detect_jibun_field(layer.props)
        afield = over.get("addr") or detect_addr_field(layer.props)
        n = 0
        for props, g in zip(layer.props, layer.geoms):
            raw = props.get(field)
            if isinstance(raw, float):
                raise StepError(f"{f.name}: PNU가 실수로 읽혀 자릿수가 깨질 수 있어요. 문자열 열인지 확인하세요.")
            pnu = clean(raw)
            if len(pnu) != 19 or not pnu.isdigit() or pnu[:5] not in scope:
                continue
            by_pnu.setdefault(pnu, []).append(g)
            if jfield and pnu not in jibun:
                jibun[pnu] = clean(props.get(jfield))
            if afield:
                found = bjdong.dong_of(clean(props.get(afield)))
                if found:
                    learned.add((pnu[:10], found[1]))
            n += 1
        ctx.say(f"  {f.name}: {layer.source_crs} → EPSG:5186, 대상 필지 조각 {n:,}개 (PNU 열 {field}, 지번 열 {jfield or '-'}, "
                f"주소 열 {afield or '-'})")
    if not any(scope.get(p[:5]) == 1 for p in by_pnu):
        raise StepError("대상 3개 구(동대문·성동·광진)의 필지를 하나도 찾지 못했어요. D4 파일의 지역을 확인하세요.")

    pnus = sorted(by_pnu)
    merged = [parts[0] if len(parts) == 1 else be.union(parts) for parts in (by_pnu[p] for p in pnus)]
    fixed = be.make_valid_polygonal(merged)
    items = [(p, g) for p, g in zip(pnus, fixed) if g is not None]

    # 이웃 구 필지는 대상 구 필지에서 NEIGHBOR_KEEP_M 안쪽(격자 근사)만 남긴다
    bounds = be.bounds([g for _, g in items])
    core_cells: set[tuple[int, int]] = set()
    for (p, _), b in zip(items, bounds):
        if scope[p[:5]] == 1:
            core_cells |= cells_of(b)
    near = dilate(core_cells, int(math.ceil(config.NEIGHBOR_KEEP_M / CELL_M)))
    kept = [(p, g) for (p, g), b in zip(items, bounds) if scope[p[:5]] == 1 or cells_of(b) & near]

    geoms = [g for _, g in kept]
    areas = be.area(geoms)
    reps = be.rep_point(geoms)
    lons, lats = be.xy_to_lonlat([r[0] for r in reps], [r[1] for r in reps])
    with con:
        con.execute("DELETE FROM parcel")
        con.execute("DELETE FROM stg_parcel_extra")
        for (p, g), a, (x, y), lon, lat in zip(kept, areas, reps, lons, lats):
            con.execute("INSERT INTO parcel VALUES (?,?,?,?,?,?,?,?,?)",
                        (p, p[:5], "", round(x, 3), round(y, 3), round(lon, 7), round(lat, 7), round(a, 2), be.to_wkt(g)))
            raw = jibun.get(p, "")
            m = JIMOK_RE.search(raw)
            con.execute("INSERT INTO stg_parcel_extra VALUES (?,?,?)", (p, m.group(1) if m else "", raw))
        con.execute("DELETE FROM stg_bjdong")
        ref = bjdong.load_reference(ctx, scope)
        conflicts = bjdong.add_pairs(con, ref, "ref") + bjdong.add_pairs(con, learned, "D4")
        counts = {r[0]: r[1] for r in con.execute("SELECT sgg_code, COUNT(*) FROM parcel GROUP BY sgg_code")}
        set_metric(con, "parcel_counts", counts)
        set_metric(con, "parcel_invalid_dropped", len(pnus) - len(items))
    con.close()
    bjdong.report_conflicts(ctx, conflicts)
    inside = sum(v for k, v in counts.items() if scope[k] == 1)
    ctx.say(f"  필지: 대상 구 {inside:,} + 이웃 구 {sum(counts.values()) - inside:,} (공간 백엔드: {be.name})")
    if ref or learned:
        ctx.say(f"  법정동 이름 사전: 코드표 {len(ref)}개 + 지적도 주소 {len(learned)}개")


if __name__ == "__main__":
    from .run import main_single

    main_single("02")
