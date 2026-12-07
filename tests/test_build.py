"""DB 빌드: 같은 입력 → 같은 지문, 근거 없는 규칙은 빌드 실패, 기하·좌표 변환 검증."""
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from builder import geom, tm
from builder.build_sample_db import DEFAULT_OUT, RULES, SAMPLE, build, classify_use
from builder.common import BuildError


def fingerprint(path: Path) -> str:
    con = sqlite3.connect(path)
    try:
        return con.execute("SELECT value FROM build_info WHERE key = 'data_fingerprint'").fetchone()[0]
    finally:
        con.close()


class BuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_rebuild_is_identical_to_shipped_db(self):
        a = build(self.tmp / "a.sqlite")["data_fingerprint"]
        b = build(self.tmp / "b.sqlite")["data_fingerprint"]
        self.assertEqual(a, b)
        self.assertEqual(a, fingerprint(DEFAULT_OUT), "data/startup_check_sample.sqlite가 최신 빌드와 다름")

    def _rules_copy(self) -> Path:
        dst = self.tmp / "rules"
        shutil.copytree(RULES, dst)
        return dst

    def test_rule_without_legal_basis_fails(self):
        rules = self._rules_copy()
        p = rules / "zoning_rule.csv"
        p.write_text(p.read_text(encoding="utf-8") + "일반상업지역,1종근생,CAFE,가능,,,https://x,2026-11-30\n", encoding="utf-8")
        with self.assertRaises(BuildError) as ctx:
            build(self.tmp / "x.sqlite", rules_dir=rules)
        self.assertTrue(any("근거 조문" in m for m in ctx.exception.problems))
        self.assertFalse((self.tmp / "x.sqlite").exists())

    def test_real_mode_requires_verified_rules(self):
        rules = self._rules_copy()
        p = rules / "zoning_rule.csv"
        p.write_text(p.read_text(encoding="utf-8") + "생산녹지지역,1종근생,*,가능,,국토계획법 시행령 별표16,https://x,검증 전\n",
                     encoding="utf-8")
        with self.assertRaises(BuildError) as ctx:
            build(self.tmp / "real.sqlite", mode="REAL", rules_dir=rules)
        self.assertTrue(any("원문 대조 전" in m for m in ctx.exception.problems))

    def test_repository_rules_are_all_verified(self):
        """저장소 규칙표는 모두 원문 대조일이 있어 REAL 빌드가 된다(대조 전 행을 더하면 위 테스트처럼 멈춤)."""
        build(self.tmp / "real_ok.sqlite", mode="REAL")
        self.assertTrue((self.tmp / "real_ok.sqlite").exists())

    def test_bad_pnu_fails(self):
        sample = self.tmp / "sample"
        shutil.copytree(SAMPLE, sample)
        p = sample / "parcels.csv"
        p.write_text(p.read_text(encoding="utf-8").replace("1121599900100300000,11215", "112159990010030000,11215", 1),
                     encoding="utf-8")
        with self.assertRaises(BuildError):
            build(self.tmp / "y.sqlite", sample_dir=sample)

    def test_use_class_mapping(self):
        self.assertEqual(classify_use("제1종근린생활시설"), "1종근생")
        self.assertEqual(classify_use("제2종 근린생활시설"), "2종근생")
        self.assertEqual(classify_use("다세대주택"), "주택")
        self.assertEqual(classify_use("업무시설"), "기타")


class GeometryTest(unittest.TestCase):
    def test_distances(self):
        school = [geom.rect(0, 0, 100, 80)]
        parcel = [geom.rect(30, -69, 70, -49)]
        self.assertEqual(geom.polygon_distance(parcel, school), 49.0)
        self.assertEqual(geom.point_distance((50, 0), parcel), 49.0)
        self.assertEqual(geom.polygon_distance([geom.rect(90, 70, 120, 90)], school), 0.0)  # 겹침
        self.assertEqual(geom.point_distance((50, 40), school), 0.0)                        # 안쪽 점
        self.assertAlmostEqual(geom.polygon_distance([geom.rect(130, 120, 140, 130)], school), 50.0)  # 모서리 대각선(30·40·50)

    def test_wkt_round_trip(self):
        mp = [geom.rect(203500, 552700, 203530.5, 552725)]
        self.assertEqual(geom.parse_wkt(geom.to_wkt(mp)), mp)
        self.assertEqual(geom.area(mp), 762.5)

    def test_tm_round_trip_and_origin(self):
        self.assertEqual(tuple(round(v, 6) for v in tm.forward(127.0, 38.0)), (200000.0, 600000.0))
        for x, y in [(203500.0, 552700.0), (204900.0, 549400.0), (207200.0, 548700.0)]:
            lon, lat = tm.inverse(x, y)
            bx, by = tm.forward(lon, lat)
            self.assertLess(abs(bx - x) + abs(by - y), 0.001)
            self.assertTrue(126.7 < lon < 127.3 and 37.4 < lat < 37.8)  # 서울 범위


if __name__ == "__main__":
    unittest.main()
