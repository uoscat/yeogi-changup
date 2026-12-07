"""08 학교 거리: 대상 구 필지 폴리곤 ~ 학교 부지 경계(최단거리)와 ~ 출입문(점) 거리를 미리 계산해 parcel_school_distance에 넣는다.

- 경계 거리 250m 안의 학교만 저장한다(런타임 판정 기준 50m·200m보다 넉넉하게).
- 학교 자기 부지 필지는 뺀다. 출입문이 없는 학교는 d_gate_m = NULL(런타임이 '출입문 미확인'으로 보수 판정).
- 거리는 소수 2자리로 반올림해 저장하고, 런타임은 저장된 값만 비교한다(같은 값은 '이하'로 포함).
"""
from __future__ import annotations

import json
from collections import defaultdict

from . import config
from .util import Ctx, StepError, connect, in_scope_codes, set_metric


def run(ctx: Ctx) -> None:
    con = connect(ctx)
    be = ctx.backend
    codes = in_scope_codes(con)
    parcels = con.execute(
        f"SELECT pnu, geom_wkt FROM parcel WHERE sgg_code IN ({','.join('?' * len(codes))}) ORDER BY pnu", codes).fetchall()
    sites = con.execute("SELECT school_id, pnu_list, geom_wkt FROM school_boundary ORDER BY school_id").fetchall()
    if not parcels:
        raise StepError("대상 구 필지가 없어요. 02_parcels를 먼저 실행하세요.")
    if not sites:
        raise StepError("학교 부지가 없어요. 06_schools를 먼저 실행하세요.")
    gates: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for r in con.execute("SELECT school_id, x, y FROM school_gate ORDER BY school_id, gate_id"):
        gates[r[0]].append((r[1], r[2]))

    pg = be.from_wkt([r["geom_wkt"] for r in parcels])
    sg = be.from_wkt([r["geom_wkt"] for r in sites])
    own = [set(json.loads(r["pnu_list"])) for r in sites]
    pairs = [(i, j, d) for i, j, d in be.pairs_within(pg, sg, config.SEARCH_RADIUS_M)
             if parcels[i]["pnu"] not in own[j]]

    # 출입문 거리: (쌍, 출입문) 목록을 한 번에 계산하고 쌍마다 최솟값
    gate_pts, gate_parcels, owner = [], [], []
    for k, (i, j, _d) in enumerate(pairs):
        for x, y in gates.get(sites[j]["school_id"], []):
            gate_pts.append((x, y))
            gate_parcels.append(pg[i])
            owner.append(k)
    d_gate: dict[int, float] = {}
    if gate_pts:
        dist = be.distances(be.points([p[0] for p in gate_pts], [p[1] for p in gate_pts]), gate_parcels)
        for k, d in zip(owner, dist):
            if k not in d_gate or d < d_gate[k]:
                d_gate[k] = d

    out = sorted((parcels[i]["pnu"], sites[j]["school_id"], round(d, 2), None if k not in d_gate else round(d_gate[k], 2))
                 for k, (i, j, d) in enumerate(pairs))
    with con:
        con.execute("DELETE FROM parcel_school_distance")
        con.executemany("INSERT INTO parcel_school_distance VALUES (?,?,?,?)", out)
        near50 = sum(1 for r in out if r[2] <= 50.0)
        no_gate50 = sum(1 for r in out if r[2] <= 50.0 and r[3] is None)
        set_metric(con, "distances", {"pairs": len(out), "parcels": len({r[0] for r in out}),
                                      "within_50m_boundary": near50, "within_50m_without_gate": no_gate50})
    con.close()
    ctx.say(f"  필지-학교 거리 {len(out):,}쌍(필지 {len({r[0] for r in out}):,}곳), 경계 50m 안 {near50:,}쌍"
            f"{f' 중 출입문 미확인 {no_gate50:,}쌍' if no_gate50 else ''}")


if __name__ == "__main__":
    from .run import main_single

    main_single("08")
