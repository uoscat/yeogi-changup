"""파이프라인 자가 점검: 샘플(가상) 데이터를 '실제 원천 파일 모양'으로 바꿔 raw/를 만들고, 00~11을 돌려
샘플 빌더(builder/build_sample_db.py)와 같은 DB가 나오는지 확인한다.

    python -m pipeline.selftest                 # 두 가지 원천 모양(codes·names)을 모두 점검
    python -m pipeline.selftest --variant names --keep /tmp/st   # 만든 raw·DB를 남겨서 보기

점검 내용
1) 원천 파일 모양: cp949 한글 헤더 CSV, GeoJSON(EPSG:5186), 학교 위경도, 부속건축물·옥탑·폐교·범위 밖 행 섞기
   - codes: 건축HUB식(시군구코드·법정동코드·대지구분코드·번·지)
   - names: 서울 열린데이터광장식(시군구명·법정동명·대지구분·주지번·부지번) + raw/ref 법정동코드 전체자료
2) 샘플 빌더 DB와 같은 내용: 필지·용도지역·지구단위계획·학교·출입문·필지-학교 거리·건물·층별 용도
3) 샘플 시나리오 29개가 파이프라인 DB에서도 기대 판정 그대로
4) 실데이터 시나리오 고르기(T1~T10)와 두 번 실행 출력 일치(11_package 안에서 확인)
"""
from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

from builder import geom, tm
from builder.build_sample_db import SAMPLE, build as build_sample
from builder.common import read_csv

from .run import run_steps
from .util import Ctx, safe_console

ROOT = Path(__file__).resolve().parents[1]
VARIANTS = ("codes", "names")
SCHOOL_PARCELS = {"1123099900100500000", "1123099900100510000", "1123099900100520000", "1123099900100530000"}
SCHOOL_BUILDINGS = {  # 학교 부지에도 건축물대장이 있어 도로명 주소가 생긴다(학교 주소 매칭에 씀)
    "1123099900100500000": ("11230-T0001", "샘플초등학교", "교육연구시설", "서울특별시 동대문구 샘플학교길 1"),
    "1123099900100510000": ("11230-T0002", "샘플유치원", "교육연구시설", "서울특별시 동대문구 샘플로 22"),
    "1123099900100520000": ("11230-T0003", "샘플중학교", "교육연구시설", "서울특별시 동대문구 샘플로 44"),
    "1123099900100530000": ("11230-T0004", "샘플대학교", "교육연구시설", "서울특별시 동대문구 샘플로 64"),
}


def _write_csv(path: Path, header: list[str], rows: list[list[Any]], encoding: str = "utf-8-sig", delim: str = ",") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding=encoding, newline="") as f:
        w = csv.writer(f, delimiter=delim)
        w.writerow(header)
        w.writerows(rows)


def _geojson(path: Path, feats: list[tuple[dict[str, Any], geom.MultiPolygon]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {"type": "FeatureCollection", "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::5186"}},
           "features": [{"type": "Feature", "properties": p,
                         "geometry": {"type": "MultiPolygon", "coordinates": [[[list(pt) for pt in ring] for ring in poly] for poly in mp]}}
                        for p, mp in feats]}
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def _num(pnu: str) -> str:
    main, sub = int(pnu[11:15]), int(pnu[15:19])
    return f"{main}-{sub}" if sub else str(main)


def make_raw(raw: Path, variant: str) -> None:
    """샘플 CSV → 원천 파일 모양."""
    d = SAMPLE
    origins = {r["sgg_code"]: (float(r["origin_x"]), float(r["origin_y"])) for r in read_csv(d / "origins.csv")}
    gu = {r["sgg_code"]: r["sgg_name"] for r in read_csv(d / "sgg_scope.csv")}
    parcels = read_csv(d / "parcels.csv")
    rect = {}
    for r in parcels:
        ox, oy = origins[r["sgg_code"]]
        rect[r["pnu"]] = (ox + float(r["x_min"]), oy + float(r["y_min"]), ox + float(r["x_max"]), oy + float(r["y_max"]))
    dong = {r["pnu"]: r["jibun_addr"].split()[-2] for r in parcels}

    # D4 연속지적도: 대상 구 + 범위 밖(강남구) + 멀리 있는 이웃 구(중랑구) 필지.
    # names 변형은 V-World '연속지적도형정보'(AL_D002) 열 모양 그대로: A1=PNU, A3=법정동 주소, A5=지번+지목('1-1 도'), A7=시군구
    def d4_props(p: str, jimok: str, i: int) -> dict[str, object]:
        if variant != "names":
            return {"PNU": p, "JIBUN": _num(p) + jimok}
        place = " ".join(x for x in ("서울특별시", gu.get(p[:5], ""), dong.get(p, "")) if x)
        return {"A0": i, "A1": p, "A2": p[:10], "A3": place, "A4": _num(p), "A5": _num(p) + (" " if i % 2 else "") + jimok,
                "A6": "20261105", "A7": p[:5]}

    feats = [(d4_props(p, "학" if p in SCHOOL_PARCELS else "대", i), [geom.rect(*rect[p])]) for i, p in enumerate(sorted(rect))]
    ox, oy = origins["11230"]
    feats.append((d4_props("1168010100100010000", "대", len(feats)), [geom.rect(ox + 5000, oy, ox + 5030, oy + 30)]))
    feats.append((d4_props("1126010100100010000", "대", len(feats)), [geom.rect(ox + 3000, oy + 3000, ox + 3030, oy + 3030)]))
    d4_name = "AL_D002_11_sample.geojson" if variant == "names" else "LSMD_CONT_LDREG_sample.geojson"
    _geojson(raw / "D4_parcel" / d4_name, feats)

    # D1 용도지역(필지와 같은 사각형, 70:30 걸침은 x축으로 나눔) · D2 지구단위계획
    zf = []
    by_pnu: dict[str, list[dict[str, str]]] = {}
    for r in read_csv(d / "parcel_zoning.csv"):
        by_pnu.setdefault(r["pnu"], []).append(r)
    for p, zs in sorted(by_pnu.items()):
        x0, y0, x1, y1 = rect[p]
        cut = x0
        for z in zs:
            w = (x1 - x0) * float(z["share"])
            zf.append(({"DGM_NM": z["zone_name"], "ATRB_SE": z["zone_code"]}, [geom.rect(cut, y0, cut + w, y1)]))
            cut += w
    _geojson(raw / "D1_zoning" / "UQ111_sample.geojson", zf)
    plans = [({"DGM_NM": r["plan_name"]}, [geom.rect(*rect[r["pnu"]])]) for r in read_csv(d / "parcel_plan_area.csv")]
    _geojson(raw / "D2_plan" / "UQ_plan_sample.geojson", plans)

    # D3 건축물대장(cp949): 샘플 건물 + 학교 건물 + 부속건축물(빠져야 함) + 범위 밖 건물
    blds = read_csv(d / "buildings.csv")
    title: list[dict[str, str]] = []
    for b in blds:
        title.append({"pk": b["bld_pk"], "pnu": b["pnu"], "kind": b["regstr_kind"], "name": b["bld_name"], "dong": b["dong_name"],
                      "road": b["road_addr"], "purps": b["main_purps_name"], "grnd": b["grnd_flr_cnt"],
                      "ugrnd": b["ugrnd_flr_cnt"], "apr": b["use_apr_day"], "main": "주건축물"})
    for p, (pk, name, purps, road) in sorted(SCHOOL_BUILDINGS.items()):
        title.append({"pk": pk, "pnu": p, "kind": "일반", "name": name, "dong": "", "road": road, "purps": purps,
                      "grnd": "3", "ugrnd": "0", "apr": "2001-03-01", "main": "주건축물"})
    title.append({"pk": "11230-S0001A", "pnu": "1123099900100200000", "kind": "일반", "name": "샘플빌딩 경비실", "dong": "",
                  "road": "서울특별시 동대문구 샘플로 20", "purps": "제1종근린생활시설", "grnd": "1", "ugrnd": "0",
                  "apr": "2009-03-12", "main": "부속건축물"})
    floors = [[r["bld_pk"], r["flr_gb"], r["flr_no"], r["purps_name"], r["etc_purps"], r["area_m2"]] for r in read_csv(d / "building_floors.csv")]
    floors += [[pk, "지상", "1", purps, "초등학교" if "초" in name else "", "500"] for (pk, name, purps, _) in SCHOOL_BUILDINGS.values()]
    floors.append(["11230-S0001", "옥탑", "1", "제2종근린생활시설", "옥탑(빠져야 함)", "10"])
    floors.append(["11230-S0001A", "지상", "1", "제1종근린생활시설", "경비실", "8"])

    def plat(t: dict[str, str]) -> str:
        return f"서울특별시 {gu[t['pnu'][:5]]} {dong[t['pnu']]} {_num(t['pnu'])}번지"

    d3 = raw / "D3_building"
    if variant == "codes":  # 건축HUB식 열 이름(코드 있음)
        head = ["관리건축물대장PK", "대장구분코드명", "대장종류코드명", "대지위치", "도로명대지위치", "건물명", "시군구코드", "법정동코드",
                "대지구분코드", "번", "지", "동명칭", "주부속구분코드명", "주용도코드명", "지상층수", "지하층수", "사용승인일"]
        rows = [[t["pk"], t["kind"], "일반건축물", plat(t), t["road"], t["name"], t["pnu"][:5], t["pnu"][5:10], "0",
                 t["pnu"][11:15], t["pnu"][15:19], t["dong"], t["main"], t["purps"], t["grnd"], t["ugrnd"], t["apr"].replace("-", "")]
                for t in title]
        rows.append(["11680-X0001", "일반", "일반건축물", "서울특별시 강남구 역삼동 1번지", "서울특별시 강남구 테헤란로 152", "범위밖빌딩",
                     "11680", "10100", "0", "0001", "0000", "", "주건축물", "업무시설", "10", "2", "20000101"])
        _write_csv(d3 / "mart_djy_03_표제부.csv", head, rows, encoding="cp949")
        _write_csv(d3 / "mart_djy_04_층별개요.csv", ["관리건축물대장PK", "층구분코드명", "층번호", "층번호명", "주용도코드명", "기타용도", "면적(㎡)"],
                   [[pk, gb, no, f"{'지' if gb == '지하' else ''}{no}층", purps, etc, area] for pk, gb, no, purps, etc, area in floors],
                   encoding="cp949")
    else:  # 서울 열린데이터광장 OA-22424·22425와 같은 열 이름(코드 없이 이름만, 도로명은 도로명+건물번호, 건물명 없음)
        loc_head = ["대지위치", "시군구코드명", "법정동코드명", "대지구분코드명", "주지번", "부지번", "특수지명", "블록번호", "로트번호",
                    "새주소도로코드명", "새주소법정동코드명", "새주소지상지하구분코드명", "새주소주지번", "새주소부지번"]

        def loc(t: dict[str, str]) -> list[str]:
            road = t["road"].split()
            name, num = road[-2], road[-1]
            main, _, sub = num.partition("-")
            p = t["pnu"]
            return [plat(t).replace("번지", ""), f"서울특별시 {gu[p[:5]]}", dong[p], "대지", p[11:15], p[15:19], "", "", "",
                    name, dong[p], "지상", main, sub]

        head = loc_head + ["건축물대장일련번호", "대장구분코드명", "대장종류코드명", "동명", "주부속구분코드명", "대지면적", "주용도코드명",
                           "기타용도내용", "지상층수", "지하층수", "사용승인일자", "데이터수집일"]
        rows = [loc(t) + [t["pk"], t["kind"], "일반건축물", t["dong"], t["main"], "", t["purps"], "", t["grnd"], t["ugrnd"], t["apr"],
                          "2026-11-30 00:00:00.000"] for t in title]
        rows.append(["서울특별시 강남구 역삼동 1", "서울특별시 강남구", "역삼동", "대지", "0001", "0000", "", "", "", "테헤란로", "역삼동",
                     "지상", "152", "", "11680-X0001", "일반", "일반건축물", "", "주건축물", "", "업무시설", "", "10", "2", "2000-01-01",
                     "2026-11-30 00:00:00.000"])
        _write_csv(d3 / "서울시 건축물대장 표제부.csv", head, rows, encoding="cp949")
        by_pk = {t["pk"]: t for t in title}
        fl_head = loc_head + ["층별개요일련번호", "건축물대장일련번호", "층구분코드명", "층번호", "층번호명", "구조코드명", "기타구조정보",
                              "주용도코드명", "기타용도내용", "면적", "주부속구분코드명", "면적제외여부"]
        fl_rows = []
        for n, (pk, gb, no, purps, etc, area) in enumerate(floors, 1):
            t = by_pk.get(pk)
            fl_rows.append((loc(t) if t else [""] * len(loc_head)) + [str(1000 + n), pk, gb, no, f"{'지' if gb == '지하' else ''}{no}층",
                                                                      "철근콘크리트구조", "", purps, etc, area, "주건축물", ""])
        _write_csv(d3 / "서울시 건축물대장 층별개요.csv", fl_head, fl_rows, encoding="cp949")
        ref = [[f"{s}99900", f"서울특별시 {g} {n}", "존재"] for s, g, n in
               (("11230", "동대문구", "샘플동"), ("11200", "성동구", "샘플성수동"), ("11215", "광진구", "광진샘플동"))]
        ref += [["1123000000", "서울특별시 동대문구", "존재"], ["1123099800", "서울특별시 동대문구 옛샘플동", "폐지"]]
        _write_csv(raw / "ref" / "법정동코드 전체자료.txt", ["법정동코드", "법정동명", "폐지여부"], ref, encoding="cp949", delim="\t")

    # D5 학교·대학, D6 유치원(위경도 없음 → 주소로 매칭)
    schools = read_csv(d / "schools.csv")
    head = ["학교ID", "학교명", "학교급구분", "운영상태", "소재지지번주소", "소재지도로명주소", "교육지원청명", "위도", "경도"]

    def ll(pnu: str) -> tuple[float, float]:
        lon, lat = tm.inverse(*geom.centroid([geom.rect(*rect[pnu])]))
        return round(lat, 7), round(lon, 7)

    rows5, rows_u = [], []
    for s in schools:
        p = s["pnu_list"].split(";")[0]
        lat, lon = ll(p)
        row = [s["school_id"], s["name"], s["level"], "운영", f"서울특별시 {gu[p[:5]]} {dong[p]} {_num(p)}", s["road_addr"],
               s["edu_office"], lat, lon]
        if s["level"] == "대학":
            rows_u.append(row)
        elif s["level"] != "유치원":
            rows5.append(row)
    rows5.append(["B000001", "샘플폐교초등학교", "초등학교", "폐교", "", "서울특별시 동대문구 샘플로 99", "서울특별시동부교육지원청", "", ""])
    rows5.append(["B000002", "부산샘플중학교", "중학교", "운영", "", "부산광역시 중구 중앙대로 1", "부산광역시남부교육지원청", "35.1", "129.03"])
    _write_csv(raw / "D5_school" / "전국초중등학교위치표준데이터.csv", head, rows5)
    _write_csv(raw / "D5_school" / "대학목록.csv", head, rows_u)
    kg = [s for s in schools if s["level"] == "유치원"]
    _write_csv(raw / "D6_kinder" / "서울시 동대문구 유치원 일반현황.csv",  # 서울 열린데이터광장 OA-20584 등과 같은 열 이름
               ["교육청명", "교육지원청명", "유치원코드", "유치원명", "설립유형", "주소", "전화번호"],
               [["서울특별시교육청", s["edu_office"], s["school_id"], s["name"], "공립(병설)", s["road_addr"], ""] for s in kg],
               encoding="cp949")

    # D7 출입문(EPSG:5186 x·y로 입력)
    sgg_of = {s["school_id"]: s["sgg_code"] for s in schools}
    name_of = {s["school_id"]: s["name"] for s in schools}
    gates = []
    for g in read_csv(d / "school_gates.csv"):
        gx, gy = origins[sgg_of[g["school_id"]]]
        gates.append([g["school_id"], name_of[g["school_id"]], g["gate_type"], "", "", gx + float(g["dx"]), gy + float(g["dy"]),
                      g["source"], g["verified_at"]])
    _write_csv(raw / "D7_gate" / "gates_manual.csv",
               ["school_id", "school_name", "gate_type", "lat", "lon", "x_5186", "y_5186", "source", "verified_at"], gates)

    _write_csv(raw / "datasets.csv", ["dataset_id", "name", "provider", "source_url", "license", "source_crs", "reference_date", "downloaded_at"],
               [[ds, f"{ds}(샘플→원천 모양)", "자가 점검", "-", "샘플 데이터", "EPSG:5186", "2026-11-30", "2026-11-30"]
                for ds in ("D1_zoning", "D2_plan", "D3_building", "D4_parcel", "D5_school", "D6_kinder", "D7_gate", "D8_rules")])


COMPARE = {  # 표: 비교할 열(샘플 빌더와 같아야 함)
    "parcel": "pnu, sgg_code, jibun_addr, rep_x, rep_y, lon, lat, area_m2, geom_wkt",
    "parcel_zoning": "pnu, zone_code, zone_name, share",
    "parcel_plan_area": "pnu, plan_name",
    "school": "school_id, name, level, sgg_code, edu_office, road_addr",
    "school_boundary": "school_id, pnu_list, geom_wkt",
    "school_gate": "gate_id, school_id, x, y, gate_type, source, verified_at",
    "parcel_school_distance": "pnu, school_id, d_boundary_m, d_gate_m",
    "building": "bld_pk, pnu, regstr_kind, bld_name, dong_name, road_addr, main_purps_name, grnd_flr_cnt, ugrnd_flr_cnt",
    "building_floor": "bld_pk, flr_gb, flr_no, seq, purps_name, etc_purps, use_class, area_m2",
}


def compare(built: Path, sample: Path, skip: dict[str, set[str]] | None = None) -> list[str]:
    problems = []
    skip = skip or {}
    a = sqlite3.connect(built)
    b = sqlite3.connect(sample)
    sample_pnus = {r[0] for r in b.execute("SELECT pnu FROM parcel")}
    sample_blds = {r[0] for r in b.execute("SELECT bld_pk FROM building")}
    for table, cols in COMPARE.items():
        cols = ", ".join(c.strip() for c in cols.split(",") if c.strip() not in skip.get(table, set()))
        ra = a.execute(f"SELECT {cols} FROM {table} ORDER BY {cols}").fetchall()
        rb = b.execute(f"SELECT {cols} FROM {table} ORDER BY {cols}").fetchall()
        if table == "parcel":
            ra = [r for r in ra if r[0] in sample_pnus]
        if table in ("building", "building_floor"):
            ra = [r for r in ra if r[0] in sample_blds]
        if table == "building":  # 샘플 빌더는 층수 공란을 0으로 둔다
            n = len(ra[0]) if ra else 0
            ra = [r[: n - 2] + tuple(0 if x is None else x for x in r[n - 2:]) for r in ra]

        def norm(rows: list[tuple]) -> list[tuple]:
            return [tuple(round(x, 6) if isinstance(x, float) else x for x in r) for r in rows]

        if norm(ra) != norm(rb):
            diff = sorted(set(norm(ra)) ^ set(norm(rb)), key=str)[:4]
            problems.append(f"{table}: 파이프라인 {len(ra)}행 / 샘플 {len(rb)}행, 차이 예: {diff}")
    a.close()
    b.close()
    return problems


# shapely 백엔드는 대표점을 '필지 안의 점'(point_on_surface)으로, 순수 백엔드는 무게중심으로 잡고 WKT 자릿수도 달라
# 이 열들은 백엔드끼리 같을 수 없다. 면적·비율·거리·판정은 같아야 한다.
GEOMETRY_REPR = {"parcel": {"rep_x", "rep_y", "lon", "lat", "geom_wkt"}, "school_boundary": {"geom_wkt"}}


def run_variant(variant: str, base: Path, say=print, backend: str = "pure") -> list[str]:
    from scripts.scenario_runner import load_scenarios, run_all

    from .scenarios import runtime_db

    raw, work, out = base / "raw", base / "work", base / "out" / "startup_check_v1.sqlite"
    make_raw(raw, variant)
    ctx = Ctx(raw=raw, work=work, out=out, draft=True, backend_name=backend, quiet=True,
              scenario_out=base / "out" / "scenarios_real.json")
    run_steps(ctx)  # 00_scope가 plan_rules.csv 등 양식도 만든다(실사용과 같은 조건)
    problems = []
    sample_db = base / "sample.sqlite"
    build_sample(sample_db)
    skip: dict[str, set[str]] = {"building": {"bld_name"}} if variant == "names" else {}  # 서울 열린데이터광장 표제부에는 건물명이 없다
    if backend != "pure":
        for table, cols in GEOMETRY_REPR.items():
            skip.setdefault(table, set()).update(cols)
    problems += [f"[{variant}] DB 비교 {p}" for p in compare(out, sample_db, skip)]
    with runtime_db(out):
        results = run_all("direct", load_scenarios())
    problems += [f"[{variant}] 샘플 시나리오 {r.id}: {r.problems}" for r in results if not r.ok]
    real = json.loads(ctx.scenario_out.read_text(encoding="utf-8"))
    ids = [s["id"] for s in real["scenarios"]]
    if ids != ["T1", "T2", "T3", "T4", "T5", "T6", "T7", "T8", "T9", "T10"]:
        problems.append(f"[{variant}] 실데이터 시나리오 고르기: {ids}")
    con = sqlite3.connect(out)
    info = dict(con.execute("SELECT key, value FROM build_info"))
    con.close()
    if info.get("data_mode") != "DRAFT":
        problems.append(f"[{variant}] data_mode {info.get('data_mode')}")
    say(f"[{variant}·{ctx.backend.name}] 시나리오 {sum(r.ok for r in results)}/{len(results)} 일치 · 실데이터 시나리오 {len(ids)}개 · "
        f"지문 {info.get('data_fingerprint', '?')[:16]}")
    return problems


def main(argv: list[str] | None = None) -> int:
    safe_console()
    p = argparse.ArgumentParser(prog="python -m pipeline.selftest")
    p.add_argument("--variant", choices=("all",) + VARIANTS, default="all")
    p.add_argument("--keep", type=Path, default=None, help="만든 raw·DB를 남길 폴더")
    p.add_argument("--backend", choices=("pure", "shapely"), default="pure",
                   help="shapely: 실데이터 빌드와 같은 공간 연산(geopandas·shapely·pyproj)으로 점검")
    args = p.parse_args(argv)
    variants = VARIANTS if args.variant == "all" else (args.variant,)
    problems: list[str] = []
    for v in variants:
        if args.keep:
            base = args.keep / v
            base.mkdir(parents=True, exist_ok=True)
            problems += run_variant(v, base, backend=args.backend)
        else:
            with tempfile.TemporaryDirectory() as td:
                problems += run_variant(v, Path(td), backend=args.backend)
    if problems:
        print("자가 점검 실패:\n- " + "\n- ".join(problems), file=sys.stderr)
        return 1
    print("자가 점검 통과")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
