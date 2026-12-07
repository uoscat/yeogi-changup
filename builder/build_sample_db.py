"""샘플(가상) 데이터로 진단 DB를 만든다.

    python -m builder.build_sample_db            # data/startup_check_sample.sqlite 생성
    python -m builder.build_sample_db --check    # 임시로 다시 빌드해 지문이 같은지 확인

샘플은 구별 원점 기준 상대 좌표(미터)의 사각형 필지로 정의하고, 여기서 EPSG:5186 절대 좌표·
WKT·대표점 위경도를 만든다. 학교 거리(경계·출입문 최단거리)는 빌드 때 계산해 저장하고
런타임은 조회만 한다. 실데이터 파이프라인도 같은 schema.sql과 rules/를 쓴다.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

from startup_check.config import SEARCH_RADIUS_M

from . import geom, tm
from .common import (
    DATA_TABLES,
    RULE_TABLES,
    BuildError,
    file_sha256,
    load_rules,
    none_if_blank,
    read_csv,
    rule_files,
    table_fingerprint,
)

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "data" / "schema.sql"
RULES = ROOT / "data" / "rules"
SAMPLE = ROOT / "data" / "sample"
DEFAULT_OUT = ROOT / "data" / "startup_check_sample.sqlite"
DB_VERSION = "v1.0-sample"
SCHEMA_VERSION = "1"

_HOUSING = ("단독주택", "다가구주택", "다중주택", "공관", "공동주택", "아파트", "연립주택", "다세대주택", "기숙사", "주택")


UseMap = tuple[tuple[str, str, "float | None", "str | None"], ...]


def load_use_map(rules_dir: Path = RULES) -> UseMap:
    """rules/use_class_map.csv(세부 용도명 → 1종·2종 근생, 면적 기준) — 긴 이름부터 맞춘다."""
    path = Path(rules_dir) / "use_class_map.csv"
    if not path.exists():
        return ()
    rows = []
    for r in read_csv(path):
        name = r["name"].replace(" ", "")
        if name:
            split = float(r["split_area_m2"]) if r.get("split_area_m2") else None
            rows.append((name, r["use_class"], split, none_if_blank(r.get("class_at_or_above", ""))))
    return tuple(sorted(rows, key=lambda t: (-len(t[0]), t[0])))


_DEFAULT_USE_MAP: UseMap | None = None


def classify_use(purps_name: str, area_m2: float | None = None, use_map: UseMap | None = None) -> str:
    """건축물대장 층별 용도명 → use_class. 매핑에 없으면 '기타'.

    대분류(제1종·제2종근린생활시설)가 적혀 있으면 그대로 쓰고, 세부 용도명(일반음식점·소매점 등)은
    use_class_map.csv로 나눈다. 휴게음식점·사무소처럼 면적으로 1종·2종이 갈리는 용도는 층 면적으로 근사한다.
    """
    global _DEFAULT_USE_MAP
    p = purps_name.replace(" ", "")
    if "제1종근린생활시설" in p:
        return "1종근생"
    if "제2종근린생활시설" in p:
        return "2종근생"
    if use_map is None:
        if _DEFAULT_USE_MAP is None:
            _DEFAULT_USE_MAP = load_use_map()
        use_map = _DEFAULT_USE_MAP
    for name, cls, split, above in use_map:
        if name in p:
            if split is not None and above and area_m2 is not None and area_m2 >= split:
                return above
            return cls
    if any(k in p for k in _HOUSING):
        return "주택"
    return "기타"


def _number(main: int, sub: int, san: bool = False) -> str:
    return ("산" if san else "") + (f"{main}-{sub}" if sub else f"{main}")


def _load_sample(con: sqlite3.Connection, d: Path, rules_dir: Path) -> list[str]:
    problems: list[str] = []
    origins = {r["sgg_code"]: (float(r["origin_x"]), float(r["origin_y"])) for r in read_csv(d / "origins.csv")}

    # 데이터 출처·기준일·해시(다른 표가 참조하므로 먼저 넣는다)
    for r in sorted(read_csv(d / "dataset_version.csv"), key=lambda r: r["dataset_id"]):
        if r["files"] == "@rules":
            paths = rule_files(rules_dir)
        else:
            paths = [d / f for f in r["files"].split(";") if f]
        rows = sum(len(read_csv(p)) for p in paths)
        con.execute(
            "INSERT INTO dataset_version VALUES (?,?,?,?,?,?,?,?,?,?)",
            (r["dataset_id"], r["name"], r["provider"], r["source_url"], r["license"], none_if_blank(r["source_crs"]),
             r["reference_date"], r["downloaded_at"], rows, file_sha256(paths) if paths else "-"),
        )

    scope = sorted(read_csv(d / "sgg_scope.csv"), key=lambda r: r["sgg_code"])
    gu_name = {r["sgg_code"]: r["sgg_name"] for r in scope}
    for r in scope:
        con.execute("INSERT INTO sgg_scope VALUES (?,?,?)", (r["sgg_code"], r["sgg_name"], int(r["in_scope"])))

    # 필지
    geoms: dict[str, geom.MultiPolygon] = {}
    for r in sorted(read_csv(d / "parcels.csv"), key=lambda r: r["pnu"]):
        pnu, sgg = r["pnu"], r["sgg_code"]
        if len(pnu) != 19 or not pnu.isdigit() or not pnu.startswith(sgg) or pnu[10] not in "12":
            problems.append(f"PNU 형식 오류: {pnu}")
            continue
        ox, oy = origins[sgg]
        mp = [geom.rect(ox + float(r["x_min"]), oy + float(r["y_min"]), ox + float(r["x_max"]), oy + float(r["y_max"]))]
        cx, cy = geom.centroid(mp)
        lon, lat = tm.inverse(cx, cy)
        con.execute(
            "INSERT INTO parcel VALUES (?,?,?,?,?,?,?,?,?)",
            (pnu, sgg, r["jibun_addr"], round(cx, 3), round(cy, 3), round(lon, 7), round(lat, 7),
             round(geom.area(mp), 2), geom.to_wkt(mp)),
        )
        geoms[pnu] = mp

    # 건축물대장
    buildings = sorted(read_csv(d / "buildings.csv"), key=lambda r: r["bld_pk"])
    by_pnu: dict[str, list[str]] = {}
    for r in buildings:
        if r["pnu"] not in geoms:
            problems.append(f"건축물 {r['bld_pk']}: 없는 필지 {r['pnu']}")
            continue
        by_pnu.setdefault(r["pnu"], []).append(r["bld_pk"])
        con.execute(
            "INSERT INTO building VALUES (?,?,?,?,?,?,?,?,?,?)",
            (r["bld_pk"], r["pnu"], r["regstr_kind"], none_if_blank(r["bld_name"]), none_if_blank(r["dong_name"]),
             none_if_blank(r["road_addr"]), none_if_blank(r["main_purps_name"]),
             int(r["grnd_flr_cnt"] or 0), int(r["ugrnd_flr_cnt"] or 0), none_if_blank(r["use_apr_day"])),
        )
    floors = sorted(read_csv(d / "building_floors.csv"),
                    key=lambda r: (r["bld_pk"], r["flr_gb"], int(r["flr_no"]), int(r["seq"])))
    known_bld = {b for blds in by_pnu.values() for b in blds}
    for r in floors:
        if r["bld_pk"] not in known_bld:
            problems.append(f"층별개요: 없는 건축물 {r['bld_pk']}")
            continue
        con.execute(
            "INSERT INTO building_floor VALUES (?,?,?,?,?,?,?,?)",
            (r["bld_pk"], r["flr_gb"], int(r["flr_no"]), int(r["seq"]), r["purps_name"], none_if_blank(r["etc_purps"]),
             classify_use(r["purps_name"], float(r["area_m2"]) if r["area_m2"] else None),
             float(r["area_m2"]) if r["area_m2"] else None),
        )

    # 주소 사전: 도로명은 CSV, 지번은 필지에서 만든다(실데이터 04_address와 같은 규칙)
    addr_rows: list[tuple] = []
    for r in read_csv(d / "addresses.csv"):
        if r["pnu"] not in geoms or (r["bld_pk"] and r["bld_pk"] not in known_bld):
            problems.append(f"주소 {r['name']} {r['main_no']}: 없는 필지·건축물 참조")
            continue
        main, sub = int(r["main_no"]), int(r["sub_no"] or 0)
        key = f"{r['name']} {_number(main, sub)}"
        display = f"서울 {gu_name[r['sgg_code']]} {key}"
        addr_rows.append((key, "road", r["sgg_code"], r["name"], 0, main, sub, r["pnu"], r["bld_pk"], display))
    for pnu in sorted(geoms):
        parcel = con.execute("SELECT sgg_code, jibun_addr FROM parcel WHERE pnu = ?", (pnu,)).fetchone()
        tokens = parcel[1].split()
        dong = tokens[-2]
        san, main, sub = pnu[10] == "2", int(pnu[11:15]), int(pnu[15:19])
        if tokens[-1] != _number(main, sub, san):
            problems.append(f"지번 주소와 PNU 불일치: {parcel[1]} / {pnu}")
        key = f"{dong} {_number(main, sub, san)}"
        display = f"서울 {gu_name[parcel[0]]} {key}"
        for bld_pk in by_pnu.get(pnu, [""]):
            addr_rows.append((key, "jibun", parcel[0], dong, int(san), main, sub, pnu, bld_pk, display))
    for row in sorted(addr_rows, key=lambda t: (t[1], t[0], t[7], t[8])):
        con.execute("INSERT INTO address_index VALUES (?,?,?,?,?,?,?,?,?,?)", row)

    # 용도지역·지구단위계획
    shares: dict[str, float] = {}
    for r in sorted(read_csv(d / "parcel_zoning.csv"), key=lambda r: (r["pnu"], r["zone_code"])):
        if r["pnu"] not in geoms:
            problems.append(f"용도지역: 없는 필지 {r['pnu']}")
            continue
        shares[r["pnu"]] = shares.get(r["pnu"], 0.0) + float(r["share"])
        con.execute("INSERT INTO parcel_zoning VALUES (?,?,?,?)", (r["pnu"], r["zone_code"], r["zone_name"], float(r["share"])))
    for pnu, total in sorted(shares.items()):
        if abs(total - 1.0) > 0.01:
            problems.append(f"용도지역 비율 합이 1이 아님: {pnu} = {total}")
    for r in sorted(read_csv(d / "parcel_plan_area.csv"), key=lambda r: (r["pnu"], r["plan_name"])):
        if r["pnu"] not in geoms:
            problems.append(f"지구단위계획: 없는 필지 {r['pnu']}")
            continue
        con.execute("INSERT INTO parcel_plan_area VALUES (?,?)", (r["pnu"], r["plan_name"]))

    # 학교·경계·출입문
    schools = sorted(read_csv(d / "schools.csv"), key=lambda r: r["school_id"])
    school_geom: dict[str, geom.MultiPolygon] = {}
    school_pnus: dict[str, set[str]] = {}
    for r in schools:
        con.execute(
            "INSERT INTO school VALUES (?,?,?,?,?,?,?)",
            (r["school_id"], r["name"], r["level"], r["sgg_code"], none_if_blank(r["edu_office"]),
             none_if_blank(r["road_addr"]), "D5_school"),
        )
        pnus = sorted(p for p in r["pnu_list"].split(";") if p)
        missing = [p for p in pnus if p not in geoms]
        if missing:
            problems.append(f"학교 {r['school_id']}: 부지 필지 없음 {missing}")
            continue
        mp = [poly for p in pnus for poly in geoms[p]]
        school_geom[r["school_id"]] = mp
        school_pnus[r["school_id"]] = set(pnus)
        con.execute("INSERT INTO school_boundary VALUES (?,?,?)",
                    (r["school_id"], json.dumps(pnus), geom.to_wkt(mp)))
    sgg_of_school = {r["school_id"]: r["sgg_code"] for r in schools}
    gates: dict[str, list[geom.Point]] = {}
    for r in sorted(read_csv(d / "school_gates.csv"), key=lambda r: r["gate_id"]):
        ox, oy = origins[sgg_of_school[r["school_id"]]]
        x, y = ox + float(r["dx"]), oy + float(r["dy"])
        gates.setdefault(r["school_id"], []).append((x, y))
        con.execute("INSERT INTO school_gate VALUES (?,?,?,?,?,?,?)",
                    (r["gate_id"], r["school_id"], x, y, r["gate_type"], r["source"], r["verified_at"]))

    # 거리: 필지 폴리곤 → 학교 경계·출입문 최단거리(소수 2자리). 학교 자기 부지는 뺀다.
    for pnu in sorted(geoms):
        for sid in sorted(school_geom):
            if pnu in school_pnus[sid]:
                continue
            d_b = geom.polygon_distance(geoms[pnu], school_geom[sid])
            if d_b > SEARCH_RADIUS_M:
                continue
            gs = gates.get(sid, [])
            d_g = min(geom.point_distance(g, geoms[pnu]) for g in gs) if gs else None
            con.execute("INSERT INTO parcel_school_distance VALUES (?,?,?,?)",
                        (pnu, sid, round(d_b, 2), None if d_g is None else round(d_g, 2)))

    return problems


def build(out: Path = DEFAULT_OUT, sample_dir: Path = SAMPLE, rules_dir: Path = RULES, mode: str = "SAMPLE") -> dict[str, str]:
    out = out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(suffix=".sqlite", dir=out.parent)
    os.close(fd)
    tmp = Path(tmp_name)
    con = sqlite3.connect(tmp)
    try:
        con.execute("PRAGMA foreign_keys = ON")
        con.executescript(SCHEMA.read_text(encoding="utf-8"))
        try:
            with con:
                problems = load_rules(con, rules_dir, mode)
                problems += _load_sample(con, sample_dir, rules_dir)
        except sqlite3.IntegrityError as exc:  # 스키마 제약 위반도 같은 형식의 빌드 오류로
            raise BuildError([f"스키마 제약 위반: {exc}"]) from exc
        fk = con.execute("PRAGMA foreign_key_check").fetchall()
        if fk:
            problems.append(f"외래키 위반 {len(fk)}건: {[tuple(x) for x in fk[:5]]}")
        if problems:
            raise BuildError(problems)
        info = {
            "db_version": DB_VERSION,
            "data_mode": mode,
            "schema_version": SCHEMA_VERSION,
            "data_fingerprint": table_fingerprint(con, DATA_TABLES + RULE_TABLES),
            "rules_fingerprint": table_fingerprint(con, RULE_TABLES),
            "builder": "builder.build_sample_db",
        }
        with con:
            con.executemany("INSERT INTO build_info VALUES (?,?)", sorted(info.items()))
        con.execute("VACUUM")
        con.close()
        os.replace(tmp, out)
        return info
    except BaseException:
        con.close()
        tmp.unlink(missing_ok=True)
        raise


def _fingerprint_of(path: Path) -> str | None:
    if not path.exists():
        return None
    con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        row = con.execute("SELECT value FROM build_info WHERE key = 'data_fingerprint'").fetchone()
        return row[0] if row else None
    finally:
        con.close()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m builder.build_sample_db")
    p.add_argument("--out", type=Path, default=DEFAULT_OUT)
    p.add_argument("--check", action="store_true", help="임시 파일로 다시 빌드해 기존 DB와 지문 비교")
    args = p.parse_args(argv)
    try:
        if args.check:
            with tempfile.TemporaryDirectory() as td:
                info = build(Path(td) / "check.sqlite")
            current = _fingerprint_of(args.out)
            same = current == info["data_fingerprint"]
            print(f"재빌드 지문 {info['data_fingerprint'][:16]} / 기존 {str(current)[:16]} → {'동일' if same else '다름'}")
            return 0 if same else 1
        info = build(args.out)
    except BuildError as exc:
        print(exc, file=sys.stderr)
        return 1
    con = sqlite3.connect(args.out)
    counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in DATA_TABLES + RULE_TABLES}
    con.close()
    print(f"빌드 완료: {args.out}")
    print(f"  db_version={info['db_version']} mode={info['data_mode']} fingerprint={info['data_fingerprint'][:16]}")
    print("  " + ", ".join(f"{t}={n}" for t, n in counts.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
