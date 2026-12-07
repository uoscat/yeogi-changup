"""07 출입문: 직접 확인한 좌표(raw/D7_gate/gates_manual.csv)를 넣는다. 시나리오·시연에 쓰는 학교부터 채운다.

    python -m pipeline.07_gates --template   # 학교 목록이 든 입력 양식 만들기(raw/D7_gate/gates_template.csv)

양식을 gates_manual.csv로 복사해 출입문마다 한 줄씩 채운다. 좌표는 위도·경도(구글 지도에서 우클릭하면 복사됨)나
EPSG:5186 x·y 중 하나만 있으면 된다. 출입문이 없는 학교는 경계 50m 안 필지가 '판정 보류'로 나온다(보수적).
"""
from __future__ import annotations

import re
from collections import defaultdict

from startup_check.config import ABSOLUTE_ZONE_M

from . import columns as C
from . import config
from .util import Ctx, StepError, connect, load_overrides, open_table, resolve_columns, set_metric, write_csv

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
GATE_TYPES = ("정문", "후문", "쪽문")


def write_template(ctx: Ctx) -> None:
    con = connect(ctx)
    be = ctx.backend
    # 유치원·대학은 PC방·노래연습장 금지 예외라 출입문이 판정에 쓰이지 않는다
    schools = [r for r in con.execute("""SELECT s.school_id, s.name, s.level, s.road_addr, b.geom_wkt, p.x, p.y
                                         FROM school s JOIN school_boundary b USING (school_id)
                                         JOIN stg_school_point p USING (school_id) ORDER BY s.sgg_code, s.level, s.name""")
               if r["level"] not in config.EXEMPT_FOR_REGULATED]
    if not schools:
        raise StepError("학교가 없어요. 06_schools를 먼저 실행하세요.")
    codes = [r[0] for r in con.execute("SELECT sgg_code FROM sgg_scope WHERE in_scope = 1")]
    parcels = con.execute(f"SELECT geom_wkt FROM parcel WHERE sgg_code IN ({','.join('?' * len(codes))})", codes).fetchall()
    sites = be.from_wkt([r["geom_wkt"] for r in schools])
    near = defaultdict(int)
    for i, _j, _d in be.pairs_within(sites, be.from_wkt([r[0] for r in parcels]), ABSOLUTE_ZONE_M + 10):
        near[i] += 1
    lons, lats = be.xy_to_lonlat([r["x"] for r in schools], [r["y"] for r in schools])
    rows = []
    for i, (r, lon, lat) in enumerate(zip(schools, lons, lats)):
        link = f"https://map.kakao.com/link/map/{r['name']},{lat:.6f},{lon:.6f}"
        rows.append((r["school_id"], r["name"], r["level"], r["road_addr"] or "", near[i], link,
                     "", "", "", "", "", "", "", ""))
    rows = sorted((t for t in rows if t[4] > 0), key=lambda t: (-t[4], t[1]))  # 대상 구 필지가 60m 안에 없으면 판정과 무관
    out = ctx.raw / "D7_gate" / "gates_template.csv"
    write_csv(out, ["school_id", "school_name", "level", "road_addr", "parcels_within_60m", "map_link",
                    "gate_type", "lat", "lon", "x_5186", "y_5186", "source", "verified_at", "memo"], rows)
    con.close()
    ctx.say(f"  양식: {out} (학교 {len(rows)}곳, 60m 안 필지가 많은 학교부터)")
    ctx.say("  gates_manual.csv로 복사해 출입문마다 한 줄씩 채우세요(gate_type: 정문·후문·쪽문, source: 현장확인·로드뷰).")


def run(ctx: Ctx) -> None:
    if ctx.options.get("template"):
        write_template(ctx)
        return
    con = connect(ctx)
    be = ctx.backend
    path = ctx.raw / "D7_gate" / "gates_manual.csv"
    with con:
        con.execute("DELETE FROM school_gate")
    if not path.exists():
        set_metric_and_close(con, 0, 0)
        ctx.say("  gates_manual.csv 없음 → 모든 학교가 '출입문 미확인'(경계 50m 안 PC방·노래연습장은 판정 보류)")
        return
    schools = con.execute("SELECT school_id, name FROM school ORDER BY school_id").fetchall()
    ids = {r[0] for r in schools}
    by_name: dict[str, list[str]] = defaultdict(list)
    for r in schools:
        by_name[r[1]].append(r[0])
    over = load_overrides(ctx.raw)
    header, rows = open_table(path, over)
    col = resolve_columns(header, C.GATE, C.GATE_REQUIRED, "D7_gate", path, over)
    g = lambda r, k: (r[col[k]].strip() if k in col and col[k] < len(r) else "")  # noqa: E731
    problems, gates = [], []
    for n, r in enumerate(rows, 2):
        sid, name = g(r, "school_id"), g(r, "school_name")
        has_xy, has_ll = g(r, "x") and g(r, "y"), g(r, "lat") and g(r, "lon")
        if not (has_xy or has_ll):
            continue  # 아직 안 채운 줄
        if sid not in ids:
            cands = by_name.get(name, [])
            if len(cands) != 1:
                problems.append(f"{n}행: 학교를 특정할 수 없어요(school_id='{sid}', school_name='{name}')")
                continue
            sid = cands[0]
        gt = g(r, "gate_type")
        if gt not in GATE_TYPES:
            problems.append(f"{n}행: gate_type은 정문·후문·쪽문 중 하나여야 해요('{gt}')")
            continue
        if not DATE_RE.match(g(r, "verified_at")):
            problems.append(f"{n}행: verified_at(확인일)을 YYYY-MM-DD로 적어 주세요")
            continue
        try:
            if has_xy:
                x, y = float(g(r, "x")), float(g(r, "y"))
            else:
                (x,), (y,) = be.lonlat_to_xy([float(g(r, "lon"))], [float(g(r, "lat"))])
        except ValueError:
            problems.append(f"{n}행: 좌표가 숫자가 아니에요")
            continue
        gates.append((sid, GATE_TYPES.index(gt), gt, round(x, 3), round(y, 3), g(r, "source"), g(r, "verified_at"), n))
    # 자기 부지에서 너무 먼 출입문은 다른 학교를 찍었을 가능성이 크다
    sites = {r[0]: r[1] for r in con.execute("SELECT school_id, geom_wkt FROM school_boundary")}
    if gates:
        dists = be.distances(be.points([t[3] for t in gates], [t[4] for t in gates]),
                             be.from_wkt([sites[t[0]] for t in gates]))
        for t, d in zip(gates, dists):
            if d > config.GATE_SITE_MAX_M:
                problems.append(f"{t[7]}행: 출입문이 학교 부지에서 {d:.1f}m 떨어져 있어요(학교·좌표 확인)")
    if problems:
        con.close()
        raise StepError("gates_manual.csv 확인이 필요해요:\n- " + "\n- ".join(problems))
    rows_out = []
    counter: dict[str, int] = defaultdict(int)
    for sid, _o, gt, x, y, src, ver, _n in sorted(gates):
        counter[sid] += 1
        rows_out.append((f"{sid}-G{counter[sid]}", sid, x, y, gt, src, ver))
    with con:
        con.executemany("INSERT INTO school_gate VALUES (?,?,?,?,?,?,?)", rows_out)
    set_metric_and_close(con, len(rows_out), len(counter))
    ctx.say(f"  출입문 {len(rows_out)}개(학교 {len(counter)}곳) 반영")


def set_metric_and_close(con, gates: int, schools: int) -> None:
    with con:
        set_metric(con, "gates", {"gates": gates, "schools": schools})
    con.close()


if __name__ == "__main__":
    from .run import main_single

    main_single("07")
