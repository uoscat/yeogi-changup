"""04 주소 사전: 도로명(건축물대장 도로명대지위치)·지번(필지 PNU + 법정동명)을 정규화 키로 바꿔 address_index에 넣는다.

키 생성은 서버(F1)가 쓰는 함수(startup_check.normalize)를 그대로 써서, 빌드와 조회가 어긋나지 않게 한다.
한 필지의 같은 주소에 건물이 여럿이면(아파트 단지 상가동 등) 대표 건물 하나만 잇는다:
근린생활시설 층이 있는 건물 → 근생 면적 → 연면적 → 건축물대장 PK 순. 사용자가 고를 방법이 없는 '같은 주소 후보'를
내지 않기 위해서다. 고른 결과는 reports/address_multi_building.csv에 남긴다.
"""
from __future__ import annotations

from collections import defaultdict

from startup_check.normalize import address_key, parse_address

from .util import Ctx, connect, gu_names, in_scope_codes, set_metric, write_csv


def number_text(main: int, sub: int, san: bool) -> str:
    return ("산" if san else "") + (f"{main}-{sub}" if sub else f"{main}")


def building_scores(con) -> dict[str, tuple[int, float, float]]:
    """bld_pk → (근생 층 있음, 근생 면적, 전체 면적)."""
    out: dict[str, list[float]] = defaultdict(lambda: [0, 0.0, 0.0])
    for r in con.execute("SELECT bld_pk, use_class, COALESCE(area_m2, 0) FROM building_floor ORDER BY bld_pk, flr_gb, flr_no, seq"):
        s = out[r[0]]
        if r[1] in ("1종근생", "2종근생"):
            s[0] = 1
            s[1] += r[2]
        s[2] += r[2]
    return {k: (int(v[0]), round(v[1], 2), round(v[2], 2)) for k, v in out.items()}


def pick(blds: list[str], scores: dict[str, tuple[int, float, float]]) -> str:
    return sorted(blds, key=lambda b: (-scores.get(b, (0, 0, 0))[0], -scores.get(b, (0, 0, 0))[1],
                                       -scores.get(b, (0, 0, 0))[2], b))[0]


def run(ctx: Ctx) -> None:
    con = connect(ctx)
    gus = gu_names(con)
    scope = set(in_scope_codes(con))
    dong = {r[0]: r[1] for r in con.execute("SELECT bjdong_code, name FROM stg_bjdong")}
    scores = building_scores(con)
    rows: set[tuple] = set()
    multi: list[tuple] = []
    bad_road: list[tuple[str, str]] = []

    # 도로명: 건물마다 키를 만들고, 같은 (키, 필지)에 건물이 여럿이면 대표 하나만
    road_groups: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    road_meta: dict[tuple[str, str, str], tuple] = {}
    for r in con.execute("""SELECT b.bld_pk, b.pnu, a.road_addr FROM building b
                            JOIN stg_building_addr a ON a.bld_pk = b.bld_pk ORDER BY b.bld_pk"""):
        road = r["road_addr"] or ""
        pa = parse_address(road) if road else None
        if pa is None or pa.kind != "road":
            if road:
                bad_road.append((r["bld_pk"], road))
            continue
        sgg = r["pnu"][:5]
        key = address_key("road", pa.name, 0, pa.main_no, pa.sub_no)
        road_groups[(key, sgg, r["pnu"])].append(r["bld_pk"])
        road_meta[(key, sgg, r["pnu"])] = (pa.name, pa.main_no, pa.sub_no)
    for (key, sgg, pnu), blds in sorted(road_groups.items()):
        chosen = pick(blds, scores) if len(blds) > 1 else blds[0]
        if len(blds) > 1:
            multi.append(("road", key, pnu, chosen, " ".join(sorted(b for b in blds if b != chosen))))
        name, main, sub = road_meta[(key, sgg, pnu)]
        rows.add((key, "road", sgg, name, 0, main, sub, pnu, chosen, f"서울 {gus[sgg]} {key}"))

    # 지번: 대상 구 필지마다(건물이 여럿이면 대표 하나만)
    bld_by_pnu: dict[str, list[str]] = defaultdict(list)
    for r in con.execute("SELECT pnu, bld_pk FROM building ORDER BY pnu, bld_pk"):
        bld_by_pnu[r[0]].append(r[1])
    no_dong = 0
    updates = []
    for r in con.execute("SELECT pnu, sgg_code FROM parcel ORDER BY pnu"):
        pnu, sgg = r["pnu"], r["sgg_code"]
        san, main, sub = pnu[10] == "2", int(pnu[11:15]), int(pnu[15:19])
        name = dong.get(pnu[:10])
        if not name:
            updates.append((f"서울특별시 {gus.get(sgg, sgg)} (법정동 {pnu[5:10]}) {number_text(main, sub, san)}", pnu))
            no_dong += sgg in scope
            continue
        num = number_text(main, sub, san)
        updates.append((f"서울특별시 {gus[sgg]} {name} {num}", pnu))
        if sgg not in scope:
            continue
        key = f"{name} {num}"
        blds = bld_by_pnu.get(pnu, [])
        chosen = pick(blds, scores) if len(blds) > 1 else (blds[0] if blds else "")
        if len(blds) > 1:
            multi.append(("jibun", key, pnu, chosen, " ".join(b for b in blds if b != chosen)))
        rows.add((key, "jibun", sgg, name, int(san), main, sub, pnu, chosen, f"서울 {gus[sgg]} {key}"))

    with con:
        con.execute("DELETE FROM address_index")
        con.executemany("INSERT INTO address_index VALUES (?,?,?,?,?,?,?,?,?,?)", sorted(rows))
        con.executemany("UPDATE parcel SET jibun_addr = ? WHERE pnu = ?", updates)
        n_road = sum(1 for x in rows if x[1] == "road")
        same_key = con.execute("""SELECT COUNT(*) FROM (SELECT addr_type, addr_key, sgg_code FROM address_index
                                  GROUP BY 1, 2, 3 HAVING COUNT(DISTINCT pnu) > 1)""").fetchone()[0]
        set_metric(con, "address", {"road": n_road, "jibun": len(rows) - n_road, "road_unparsed": len(bad_road),
                                    "parcel_without_dong": no_dong, "multi_building_keys": len(multi),
                                    "keys_on_several_parcels": same_key})
    con.close()
    write_csv(ctx.reports / "road_address_unparsed.csv", ["bld_pk", "도로명대지위치"], bad_road)
    write_csv(ctx.reports / "address_multi_building.csv", ["종류", "주소 키", "PNU", "대표 건물", "나머지 건물"], multi)
    ctx.say(f"  주소 키: 도로명 {n_road:,}, 지번 {len(rows) - n_road:,}"
            f"{f', 한 주소에 건물 여럿 → 대표 건물 {len(multi):,}건' if multi else ''}"
            f"{f', 도로명 해석 실패 {len(bad_road):,}' if bad_road else ''}"
            f"{f', 법정동명 없는 필지 {no_dong:,}' if no_dong else ''}")


if __name__ == "__main__":
    from .run import main_single

    main_single("04")
