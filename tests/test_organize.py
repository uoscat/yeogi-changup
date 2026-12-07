"""다운로드 정리(organize)와 실파일에서 확인한 용도지역 이름·코드 처리."""
from __future__ import annotations

import csv
import importlib
import io
import os
import struct
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

from pipeline import organize as org

zoning = importlib.import_module("pipeline.05_zoning")


def dbf_header(fields: list[tuple[str, str, int]]) -> bytes:
    """레코드 없는 최소 DBF(필드 정의만)."""
    hlen = 32 + 32 * len(fields) + 1
    rlen = 1 + sum(n for _, _, n in fields)
    head = struct.pack("<BBBBIHH20x", 3, 126, 11, 30, 0, hlen, rlen)
    body = b"".join(name.encode("ascii").ljust(11, b"\x00") + t.encode("ascii") + b"\x00" * 4 + bytes([n, 0]) + b"\x00" * 14
                    for name, t, n in fields)
    return head + body + b"\x0d"


def shp_zip(parts: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in parts.items():
            zf.writestr(name, data)
    return buf.getvalue()


def cp949_zip(path: Path, korean_names: dict[str, bytes]) -> None:
    """UTF-8 표시 없이 cp949 바이트로 이름을 적은 zip(국내 포털 zip과 같은 모양)."""
    placeholders = {}
    with zipfile.ZipFile(path, "w") as zf:
        for i, (name, data) in enumerate(korean_names.items()):
            raw = name.encode("cp949")
            ph = (f"P{i}" + "x" * len(raw))[: len(raw)]
            assert len(ph.encode("ascii")) == len(raw)
            placeholders[ph.encode("ascii")] = raw
            zf.writestr(ph, data)
    blob = path.read_bytes()
    for ph, raw in placeholders.items():
        blob = blob.replace(ph, raw)
    path.write_bytes(blob)


class OrganizeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.src, self.raw, self.rules = base / "Downloads", base / "raw", base / "rules"
        self.src.mkdir()
        self.rules.mkdir()
        (self.rules / "zoning_rule.csv").write_text("zone_name,verified_at\n일반상업지역,2026-11-20\n준주거지역,검증 전\n",
                                                    encoding="utf-8")
        self.logs: list[str] = []

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_org(self, **kw):
        return org.organize(self.src, self.raw, self.rules, say=self.logs.append, **kw)

    def manifest(self) -> dict[str, dict[str, str]]:
        with (self.raw / "datasets.csv").open(encoding="utf-8-sig", newline="") as f:
            return {r["dataset_id"]: r for r in csv.DictReader(f)}

    def test_cp949_zip_flattened_and_dates_filled(self) -> None:
        cp949_zip(self.src / "569_UQ111_202609.zip", {
            "569_UQ111_용도지역/shp파일/UPIS_C_UQ111.shp": b"shp",
            "569_UQ111_용도지역/shp파일/UPIS_C_UQ111.dbf": dbf_header([("DGM_NM", "C", 200)]),
            "569_UQ111_용도지역/shp파일/UPIS_C_UQ111.prj": b"PROJCS[]",
            "569_UQ111_용도지역/레이어표_111.xlsx": b"x",
        })
        z = zipfile.ZipFile(self.src / "569_UQ111_202609.zip")
        self.assertFalse(z.infolist()[0].flag_bits & 0x800)
        self.assertIn("용도지역", org.zip_member_name(z.infolist()[0]) + z.infolist()[0].filename.encode("cp437").decode("cp949"))
        z.close()
        res = self.run_org()
        self.assertEqual(sorted(p.name for p in (self.raw / "D1_zoning").iterdir()),
                         ["UPIS_C_UQ111.dbf", "UPIS_C_UQ111.prj", "UPIS_C_UQ111.shp"])
        m = self.manifest()
        self.assertEqual(m["D1_zoning"]["reference_date"], "2026-09-11")  # 포털에서 확인한 날짜(연월 일치)
        self.assertEqual(m["D8_rules"]["reference_date"], "2026-11-20")  # 규칙표의 원문 대조일 최댓값
        self.assertIn("D3_building", res["missing"])

    def test_newest_duplicate_and_hardlink_and_manual_values_kept(self) -> None:
        old = self.src / "서울시 건축물대장 표제부.csv"
        new = self.src / "서울시 건축물대장 표제부 (1).csv"
        old.write_text("대지위치,데이터수집일\n서울특별시 성동구 성수동1가 1,2026-11-30\n", encoding="cp949")
        new.write_text("대지위치,데이터수집일\n서울특별시 성동구 성수동1가 1,2026-12-01\n서울특별시 광진구 자양동 1,2026-11-29\n",
                       encoding="cp949")
        t = time.time()
        os.utime(old, (t - 100, t - 100))
        os.utime(new, (t, t))
        (self.src / "서울시 건축물대장 층별개요.csv").write_text("대지위치\n", encoding="cp949")
        self.raw.mkdir()
        self.run_org()  # 양식 만들기
        rows = self.manifest()
        rows["D3_building"]["license"] = "공공누리 1유형"
        rows["D5_school"]["reference_date"] = "2026-10-01"
        with (self.raw / "datasets.csv").open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows["D1_zoning"].keys()))
            w.writeheader()
            w.writerows(rows.values())
        self.run_org()
        placed = sorted(p.name for p in (self.raw / "D3_building").iterdir())
        self.assertEqual(placed, ["서울시 건축물대장 층별개요.csv", "서울시 건축물대장 표제부 (1).csv"])
        self.assertEqual((self.raw / "D3_building" / "서울시 건축물대장 표제부 (1).csv").read_bytes(), new.read_bytes())
        m = self.manifest()
        self.assertEqual(m["D3_building"]["reference_date"], "2026-12-01")  # 최신 사본의 데이터수집일 최댓값
        self.assertEqual(m["D3_building"]["license"], "공공누리 1유형")  # 사람이 적은 값은 그대로

    def test_parcel_zip_found_by_content_and_filtered_by_gu(self) -> None:
        dbf = dbf_header([("PNU", "C", 19), ("JIBUN", "C", 100)])
        inner_in = shp_zip({"LSMD_CONT_LDREG_11200_202611.shp": b"s", "LSMD_CONT_LDREG_11200_202611.dbf": dbf,
                            "LSMD_CONT_LDREG_11200_202611.prj": b"p"})
        inner_out = shp_zip({"LSMD_CONT_LDREG_11680_202611.shp": b"s", "LSMD_CONT_LDREG_11680_202611.dbf": dbf})
        (self.src / "AL_D002_11_20261108.zip").write_bytes(
            shp_zip({"LSMD_CONT_LDREG_11200_202611.zip": inner_in, "LSMD_CONT_LDREG_11680_202611.zip": inner_out}))
        (self.src / "다른자료.zip").write_bytes(shp_zip({"a.dbf": dbf_header([("NAME", "C", 10)])}))
        (self.src / "미확인 1.crdownload").write_bytes(b"x")
        res = self.run_org()
        self.assertEqual(sorted(p.name for p in (self.raw / "D4_parcel").iterdir()),
                         ["LSMD_CONT_LDREG_11200_202611.dbf", "LSMD_CONT_LDREG_11200_202611.prj",
                          "LSMD_CONT_LDREG_11200_202611.shp"])
        self.assertEqual(self.manifest()["D4_parcel"]["reference_date"], "2026-11-08")  # 파일 이름의 날짜
        self.assertEqual(res["partial"], ["미확인 1.crdownload"])
        self.assertTrue(any("꺼내지 않음" in line for line in self.logs))

    def test_dry_run_writes_nothing(self) -> None:
        (self.src / "전국초중등학교위치표준데이터.csv").write_text("학교ID,데이터기준일자\nB1,2026-10-01\n", encoding="cp949")
        self.run_org(dry=True)
        self.assertFalse(self.raw.exists())


class ZoneNameTest(unittest.TestCase):
    def test_variants_from_real_uq111(self) -> None:
        cases = {
            "제2종일반주거지역(7층이하)": "제2종일반주거지역", "2종일반주거지역(7층)": "제2종일반주거지역",
            "제2종(7층이하)일반주거지역": "제2종일반주거지역", "제2종7층일반주거": "제2종일반주거지역",
            "제2일반주거지역(7층이하)": "제2종일반주거지역", "재2종일반주거지역": "제2종일반주거지역",
            "흑석3구역-제1종일반주거지역": "제1종일반주거지역", "녹번 제1-2지구 자연녹지지역": "자연녹지지역",
            "자역녹지지역": "자연녹지지역", "제3종 일반주거지역": "제3종일반주거지역",
        }
        for raw, want in cases.items():
            self.assertEqual(zoning.normalize_zone_name(raw), want, raw)
        for raw in ("기타 도시지역", "일반주거지역기타", "사회복지시설", "중공업지역", ""):
            self.assertIsNone(zoning.normalize_zone_name(raw), raw)

    def test_code_wins_and_7floor_code_merges(self) -> None:
        self.assertEqual(zoning.zone_of("제2종일반주거지역(7층이하)", "UQA124"), ("제2종일반주거지역", "UQA122", False))
        self.assertEqual(zoning.zone_of("준주거지역", "UQA123"), ("제3종일반주거지역", "UQA123", True))
        self.assertEqual(zoning.zone_of("중공업지역", "UQA330"), ("준공업지역", "UQA330", False))
        self.assertEqual(zoning.zone_of("기타 도시지역", "UQA999"), (None, None, False))

    def test_detailed_code_column_preferred(self) -> None:
        props = [{"LCLAS_CL": "UQA100", "MLSFC_CL": "UQA120", "ATRB_SE": "UQA122", "DGM_NM": "제2종일반주거지역"},
                 {"LCLAS_CL": "UQA200", "MLSFC_CL": "UQA220", "ATRB_SE": "UQA220", "DGM_NM": "일반상업지역"},
                 {"LCLAS_CL": "UQA100", "MLSFC_CL": "UQA120", "ATRB_SE": "UQA124", "DGM_NM": "제2종일반주거지역(7층이하)"}]
        self.assertEqual(zoning.detect_columns(props, {}), ("DGM_NM", "ATRB_SE"))


if __name__ == "__main__":
    unittest.main()
