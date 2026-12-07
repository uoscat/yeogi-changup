"""00 범위 고정: 작업 DB를 새로 만들고 sgg_scope에 대상 3개 구(1)와 이웃 구(0)를 넣는다.

raw/ 폴더와 입력 양식(datasets.csv, plan_rules.csv)이 없으면 함께 만든다(있으면 건드리지 않는다).
"""
from __future__ import annotations

import sqlite3

from . import config
from .util import STAGE_DDL, Ctx, write_csv

DATASET_TEMPLATE = [
    ("D1_zoning", "서울시 용도지역(도시지역) UQ111", "서울특별시",
     "https://data.seoul.go.kr/dataList/OA-21136/F/1/datasetView.do", "EPSG:5174"),
    ("D2_plan", "서울시 지구단위계획구역 UQ161", "서울특별시",
     "https://data.seoul.go.kr/dataList/OA-21161/F/1/datasetView.do", "EPSG:5174"),
    ("D3_building", "서울시 건축물대장 표제부·층별개요·지역지구구역", "서울특별시",
     "https://data.seoul.go.kr/dataList/OA-22424/S/1/datasetView.do", ""),
    ("D4_parcel", "연속지적도형정보(서울)", "국토교통부(V-World)", "https://www.vworld.kr/dtmk/dtmk_ntads_s002.do?dsId=23",
     "EPSG:5186"),
    ("D5_school", "전국초중등학교위치표준데이터", "한국교육시설안전원", "https://www.data.go.kr/data/15021148/standard.do", "EPSG:4326"),
    ("D6_kinder", "서울시 유치원 일반현황(성동·광진·동대문)", "서울특별시",
     "https://data.seoul.go.kr/dataList/OA-20582/S/1/datasetView.do", ""),
    ("D7_gate", "학교 출입문 좌표(직접 구축)", "직접 구축", "-", "EPSG:5186"),
    ("D8_rules", "판정 규칙표", "직접 작성(법령·조례 원문)", "data/rules", ""),
]

PLAN_RULES = [
    # 2026-09-03 고시 성수 준공업지역 지구단위계획구역이 D2에 아직 없을 때 쓰는 근사 규칙(보수적으로 '판정 보류').
    # D2 파일에 이 구역이 들어 있으면 enabled를 0으로 바꾸세요.
    ("1", "성수동1가", "준공업지역", "성수 준공업지역 지구단위계획구역(2026-09-03 고시)", "D2 미반영 시 근사"),
    ("1", "성수동2가", "준공업지역", "성수 준공업지역 지구단위계획구역(2026-09-03 고시)", "D2 미반영 시 근사"),
]

RAW_README = """여기 창업해도 될까? — 원천 데이터 넣는 곳

datasets.csv        각 데이터의 기준일(reference_date)·받은 날짜·이용조건을 적는 표(01_fetch가 읽음)
columns.json        (선택) 파일 열 이름이 달라 단계가 멈출 때 직접 연결하는 표
D1_zoning/          서울특별시_용도지역 SHP(.shp·.shx·.dbf·.prj 함께)
D2_plan/            지구단위계획구역 SHP 또는 GeoJSON, plan_rules.csv(근사 규칙), manual/(직접 그린 구역 GeoJSON)
D3_building/        건축물대장 표제부·층별개요 CSV(+ 지역지구구역 CSV가 있으면 검증에 씀)
ref/                (필요할 때만) 법정동코드 전체자료 — 건축물대장에 법정동 코드 없이 이름만 있을 때
D4_parcel/          연속지적도 SHP(대상 3개 구 + 이웃 5개 구, 또는 서울 전체)
D5_school/          전국초중등학교위치표준데이터 CSV(+ 같은 열로 적은 대학 목록 CSV, 선택)
D6_kinder/          서울시 유치원 일반현황 CSV
D7_gate/            gates_manual.csv(07_gates --template로 양식을 만든 뒤 채움)
"""


def init_raw(ctx: Ctx) -> list[str]:
    made: list[str] = []
    ctx.raw.mkdir(parents=True, exist_ok=True)
    for ds_id, *_ in config.DATASETS:
        if ds_id != "D8_rules":
            (ctx.raw / ds_id).mkdir(exist_ok=True)
    (ctx.raw / "ref").mkdir(exist_ok=True)
    (ctx.raw / "D2_plan" / "manual").mkdir(parents=True, exist_ok=True)
    manifest = ctx.raw / "datasets.csv"
    if not manifest.exists():
        write_csv(manifest, ["dataset_id", "name", "provider", "source_url", "license", "source_crs",
                             "reference_date", "downloaded_at"],
                  [(d, n, p, u, "", crs, "", "") for d, n, p, u, crs in DATASET_TEMPLATE])
        made.append(str(manifest))
    rules = ctx.raw / "D2_plan" / "plan_rules.csv"
    if not rules.exists():
        write_csv(rules, ["enabled", "dong_name", "zone_name", "plan_name", "note"], PLAN_RULES)
        made.append(str(rules))
    readme = ctx.raw / "README.txt"
    if not readme.exists():
        readme.write_text(RAW_README, encoding="utf-8")
        made.append(str(readme))
    return made


def run(ctx: Ctx) -> None:
    ctx.work.mkdir(parents=True, exist_ok=True)
    if ctx.stage_db.exists():
        ctx.stage_db.unlink()
    con = sqlite3.connect(ctx.stage_db)
    con.executescript(config.SCHEMA.read_text(encoding="utf-8"))
    con.executescript(STAGE_DDL)
    with con:
        for code, name in sorted({**config.IN_SCOPE, **config.NEIGHBORS}.items()):
            con.execute("INSERT INTO sgg_scope VALUES (?,?,?)", (code, name, 1 if code in config.IN_SCOPE else 0))
    con.close()
    made = init_raw(ctx)
    ctx.say(f"  대상 구 {len(config.IN_SCOPE)}곳 + 이웃 구 {len(config.NEIGHBORS)}곳, 작업 DB: {ctx.stage_db}")
    for m in made:
        ctx.say(f"  양식 생성: {m}")


if __name__ == "__main__":
    from .run import main_single

    main_single("00")
