"""10 검증: 지표를 모아 reports/build_report.md로 남기고, 품질 기준에 못 미치면 멈춘다. 시연 시나리오 주소도 여기서 고른다.

필수 기준(REAL에서 못 넘으면 멈춤, DRAFT에선 경고): 대상 구 필지·건물·학교·도로명 주소가 있고, 용도지역 매칭이 90% 이상.
나머지(규칙 없는 용도지역, 대장 지역지구구역과의 불일치, 출입문이 필요한 학교 등)는 보고서에 목록으로 남긴다.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict

from startup_check.config import ABSOLUTE_ZONE_M

from . import config, scenarios
from .util import Ctx, StepError, connect, in_scope_codes, set_metric, stable_order_key, write_csv

MIN_ZONING_COVERAGE = 0.90
LABELS = {
    "in_scope_parcels": "대상 구 필지", "zoning_coverage": "용도지역 매칭 비율", "buildings": "건축물(주건축물)",
    "road_addresses": "도로명 주소 키", "schools": "학교·유치원", "gates": "출입문 좌표", "zones_without_rules": "규칙 없는 용도지역",
    "ledger_compared": "대장 지역지구구역과 비교한 필지", "ledger_agreement": "대장과 일치 비율",
    "schools_needing_gates": "출입문 좌표가 필요한 학교", "school_point_in_site": "학교 위경도 점이 자기 부지 안인 비율",
    "boundary_candidates": "경계값 후보(출입문 45~55m·경계 48~52m)", "scenario_picks": "고른 시나리오",
}


def run(ctx: Ctx) -> None:
    con = connect(ctx)
    codes = in_scope_codes(con)
    q = ",".join("?" * len(codes))
    one = lambda sql, *p: con.execute(sql, p).fetchone()[0]  # noqa: E731

    n_parcel = one(f"SELECT COUNT(*) FROM parcel WHERE sgg_code IN ({q})", *codes)
    n_zoned = one(f"SELECT COUNT(DISTINCT z.pnu) FROM parcel_zoning z JOIN parcel p USING (pnu) WHERE p.sgg_code IN ({q})", *codes)
    n_bld = one("SELECT COUNT(*) FROM building")
    n_road = one("SELECT COUNT(*) FROM address_index WHERE addr_type = 'road'")
    n_school = one("SELECT COUNT(*) FROM school")
    n_gate = one("SELECT COUNT(*) FROM school_gate")
    coverage = n_zoned / n_parcel if n_parcel else 0.0

    # 규칙이 없는 용도지역(건물 있는 필지 기준)
    top: dict[str, tuple[str, float]] = {}
    for pnu, name, share in con.execute("SELECT pnu, zone_name, share FROM parcel_zoning ORDER BY pnu, share DESC, zone_code"):
        top.setdefault(pnu, (name, share))
    bld_pnus = {r[0] for r in con.execute("SELECT DISTINCT pnu FROM building")}
    rules = {(r[0], r[1]) for r in con.execute("SELECT zone_name, use_class FROM zoning_rule")}
    zone_count = Counter(top[p][0] for p in bld_pnus if p in top)
    missing = sorted(((z, c, n) for z, n in zone_count.items() for c in ("1종근생", "2종근생") if (z, c) not in rules),
                     key=lambda t: (-t[2], t[0], t[1]))
    write_csv(ctx.reports / "rules_missing.csv", ["용도지역", "필요 용도", "건물 있는 필지 수"], missing)

    # 건축물대장 지역지구구역과 비교(있을 때만)
    ledger: dict[str, set[str]] = defaultdict(set)
    for pnu, zone in con.execute("SELECT pnu, zone_name FROM stg_ledger_zone"):
        ledger[pnu].add(zone)
    compared = [p for p in ledger if p in top and top[p][1] >= 0.95]
    agree = sum(1 for p in compared if top[p][0] in ledger[p])
    mismatch = sorted((p for p in compared if top[p][0] not in ledger[p]), key=stable_order_key)[:500]
    write_csv(ctx.reports / "zoning_vs_ledger_mismatch.csv", ["PNU", "용도지역(도면 겹침)", "건축물대장 지역지구구역"],
              [(p, top[p][0], " / ".join(sorted(ledger[p]))) for p in mismatch])

    # 출입문 좌표가 필요한 학교: 경계 50m 안에 건물 있는 필지가 있는데 출입문이 없는 학교(유치원·대학 제외)
    need = Counter()
    for sid, pnu in con.execute("""SELECT d.school_id, d.pnu FROM parcel_school_distance d
                                   JOIN school s ON s.school_id = d.school_id
                                   WHERE d.d_boundary_m <= ? AND d.d_gate_m IS NULL""", (ABSOLUTE_ZONE_M,)):
        if pnu in bld_pnus:
            need[sid] += 1
    info = {r[0]: r for r in con.execute("SELECT school_id, name, level, road_addr FROM school")}
    gates_needed = sorted(((sid, info[sid][1], info[sid][2], info[sid][3] or "", n) for sid, n in need.items()
                           if info[sid][2] not in config.EXEMPT_FOR_REGULATED), key=lambda t: (-t[4], t[1]))
    write_csv(ctx.reports / "gates_needed.csv", ["school_id", "학교명", "학교급", "주소", "경계 50m 안 건물 필지 수"], gates_needed)

    # 학교 위경도 점이 자기 부지 안(1m 이내)에 있는 비율: 낮으면 좌표계·학교 매칭을 의심한다
    be = ctx.backend
    pts = con.execute("""SELECT p.school_id, p.x, p.y, b.geom_wkt FROM stg_school_point p
                         JOIN school_boundary b USING (school_id) WHERE p.matched_by LIKE '%|ll' ORDER BY p.school_id""").fetchall()
    inside = 0
    if pts:
        dists = be.distances(be.points([r[1] for r in pts], [r[2] for r in pts]), be.from_wkt([r[3] for r in pts]))
        inside = sum(1 for d in dists if d <= 1.0)
        write_csv(ctx.reports / "school_point_outside_site.csv", ["school_id", "학교명", "부지까지 거리(m)"],
                  [(r[0], info[r[0]][1], round(d, 1)) for r, d in zip(pts, dists) if d > 1.0])
    point_rate = inside / len(pts) if pts else None

    # 사람이 토지이음으로 대조할 표본 20필지(건물 있는 대상 구 필지, 해시 순서라 매번 같다)
    display = {}
    for pnu, disp, kind in con.execute("SELECT pnu, display_addr, addr_type FROM address_index ORDER BY pnu, addr_type DESC, addr_key"):
        display.setdefault(pnu, disp)
    sample20 = sorted((p for p in bld_pnus if p in top and p[:5] in codes), key=stable_order_key)[:20]
    plans = defaultdict(list)
    for pnu, name in con.execute("SELECT pnu, plan_name FROM parcel_plan_area ORDER BY pnu, plan_name"):
        plans[pnu].append(name)
    write_csv(ctx.reports / "manual_check_20.csv",
              ["주소", "PNU", "용도지역(빌드)", "비율", "지구단위계획", "토지이음 용도지역", "일치(O/X)"],
              [(display.get(p, ""), p, top[p][0], top[p][1], " / ".join(plans.get(p, [])), "", "") for p in sample20])

    # 경계값 후보: 출입문 45~55m 또는 경계 48~52m(유치원·대학 제외, 건물 있는 필지)
    band = []
    for pnu, sid, db_, dg in con.execute("""SELECT d.pnu, d.school_id, d.d_boundary_m, d.d_gate_m FROM parcel_school_distance d
                                            ORDER BY d.pnu, d.school_id"""):
        if pnu not in bld_pnus or info[sid][2] in config.EXEMPT_FOR_REGULATED:
            continue
        near_gate = dg is not None and 45.0 <= dg <= 55.0
        near_bnd = config.BOUNDARY_BAND[0] <= db_ <= config.BOUNDARY_BAND[1]
        if near_gate or near_bnd:
            gap = min(abs((dg if dg is not None else 1e9) - ABSOLUTE_ZONE_M), abs(db_ - ABSOLUTE_ZONE_M))
            band.append((round(gap, 2), display.get(pnu, ""), pnu, info[sid][1], info[sid][2], db_, dg))
    band.sort()
    write_csv(ctx.reports / "boundary_candidates.csv", ["50m와 차이", "주소", "PNU", "학교", "학교급", "경계 거리", "출입문 거리"], band)

    # 시연 시나리오 주소 고르기(런타임 판정 코드를 이 작업 DB에 그대로 돌린다)
    con.close()
    pcon = connect(ctx)
    try:
        picks = scenarios.pick(pcon, ctx.stage_db, ctx.say)
    finally:
        pcon.close()
    con = connect(ctx)

    metrics = {r[0]: json.loads(r[1]) for r in con.execute("SELECT key, value FROM stg_metric ORDER BY key")}
    summary = {
        "in_scope_parcels": n_parcel, "zoning_coverage": round(coverage, 4), "buildings": n_bld, "road_addresses": n_road,
        "schools": n_school, "gates": n_gate, "zones_without_rules": len({m[0] for m in missing}),
        "ledger_compared": len(compared), "ledger_agreement": round(agree / len(compared), 4) if compared else None,
        "schools_needing_gates": len(gates_needed), "school_point_in_site": None if point_rate is None else round(point_rate, 4),
        "boundary_candidates": len(band), "scenario_picks": sorted(picks),
    }
    with con:
        set_metric(con, "summary", summary)
        set_metric(con, "scenario_picks", picks)
    con.close()

    hard = []
    if not n_parcel:
        hard.append("대상 구 필지 0건")
    if not n_bld:
        hard.append("건축물 0건")
    if not n_road:
        hard.append("도로명 주소 0건")
    if not n_school:
        hard.append("학교 0곳")
    if coverage < MIN_ZONING_COVERAGE:
        hard.append(f"용도지역 매칭 {coverage:.1%}(기준 {MIN_ZONING_COVERAGE:.0%})")
    warn = []
    if missing:
        warn.append(f"규칙 없는 용도지역 조합 {len(missing)}개(해당 필지는 '판정 보류(규칙 미등록)') → reports/rules_missing.csv")
    if gates_needed:
        warn.append(f"출입문 좌표가 필요한 학교 {len(gates_needed)}곳(경계 50m 안 PC방·노래연습장은 '판정 보류') → reports/gates_needed.csv")
    if point_rate is not None and point_rate < 0.95:
        warn.append(f"학교 위경도 점이 자기 부지 밖인 학교 {len(pts) - inside}곳(좌표계·학교 매칭 확인) → reports/school_point_outside_site.csv")
    if compared and agree / len(compared) < 0.95:
        warn.append(f"용도지역이 건축물대장 기재와 다른 필지 {len(compared) - agree:,}곳 → reports/zoning_vs_ledger_mismatch.csv")
    missing_t = [t for t in ("T1", "T2", "T3", "T4", "T5", "T6", "T7") if t not in picks]
    if missing_t:
        warn.append(f"실데이터에서 못 고른 시나리오: {', '.join(missing_t)}")

    lines = ["# 빌드 점검 보고서", "", f"모드: {'DRAFT' if ctx.draft else 'REAL'}", "", "| 항목 | 값 |", "| --- | --- |"]
    lines += [f"| {LABELS.get(k, k)} | {v} |" for k, v in summary.items()]
    lines += ["", "## 필수 기준", ""] + ([f"- ✗ {h}" for h in hard] or ["- 모두 통과"])
    lines += ["", "## 확인할 것", ""] + ([f"- {w}" for w in warn] or ["- 없음"])
    lines += ["", "## 단계별 지표", "", "```json", json.dumps(metrics, ensure_ascii=False, indent=1, sort_keys=True), "```", ""]
    (ctx.reports / "build_report.md").write_text("\n".join(lines), encoding="utf-8")

    ctx.say(f"  필지 {n_parcel:,} · 용도지역 매칭 {coverage:.1%} · 건물 {n_bld:,} · 도로명 {n_road:,} · 학교 {n_school} · 출입문 {n_gate}")
    ctx.say(f"  시나리오 주소: {', '.join(sorted(picks)) or '없음'}")
    for w in warn:
        ctx.say(f"  확인: {w}")
    if hard:
        msg = "필수 기준 미달: " + ", ".join(hard) + " (reports/build_report.md)"
        if ctx.draft:
            ctx.say("  경고(DRAFT라 계속): " + msg)
        else:
            raise StepError(msg)


if __name__ == "__main__":
    from .run import main_single

    main_single("10")
